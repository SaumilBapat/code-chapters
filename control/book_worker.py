"""Supervise book writing separately from native crawl jobs."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import sys
import tempfile
import threading
import time
from uuid import uuid4

from deploy.publication_lock import current_release

from .github import CrawlError, Limits, normalize_repository, resolve_public_repository, run_bounded
from .publication import _atomic
from .store import BOOK_JOBS_SCHEMA, CRAWL_WITH_BOOK, PUBLIC_OWNER

BOOK_SCHEMA = 'code-crawl-live-book-v1'
BOOK_STATUS = {'queued', 'running', 'retrying', 'ready', 'failed'}
BOOK_LIMIT = 8 * 1024 * 1024
BOOK_OUTPUT_LIMIT = 64 * 1024 * 1024
CREDENTIAL_KEYS = (
    'CODE_CRAWL_LLM_PROXY_URL', 'LLM_PROXY_AUTH_TOKEN', 'MINIMAX_API_KEY',
    'CODE_CRAWL_MINIMAX_IMAGE_API_KEY', 'CODE_CRAWL_MINIMAX_EFFORT',
)
PIN = re.compile(r'[0-9a-f]{40}|[0-9a-f]{64}')
DIGEST = re.compile(r'[0-9a-f]{64}')
PAUSE_DELAYS = (30, 120)


def _lookup(database, sql, args=()):
    path = Path(database)
    if not path.is_file() or path.is_symlink():
        return None
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + '?mode=ro', uri=True, timeout=5)) as db:
            return db.execute(sql, args).fetchone()
    except sqlite3.OperationalError as exc:
        if 'no such table:' in str(exc):
            # The reader can start before the author initializes the queue.
            return None
        raise


def book_status(database, job_id):
    row = _lookup(database, '''
        SELECT b.status FROM jobs j JOIN book_jobs b
        ON b.repository=j.repository AND b.source_commit=j."commit" AND b.snapshot_sha256=j.snapshot_sha256
        WHERE j.id=? AND j.status='ready'
    ''', (job_id,))
    return row[0] if row and row[0] in BOOK_STATUS else None


def published_book_status(database, repository, source_commit, snapshot_sha256, enabled_at):
    row = _lookup(database, '''
        SELECT b.status, MAX(j.user_id=? OR COALESCE(j.accepted_at>=?,0))
    ''' + CRAWL_WITH_BOOK + '''
        WHERE j.repository=? AND j."commit"=? AND j.snapshot_sha256=? AND j.status='ready'
        GROUP BY b.status
    ''', (PUBLIC_OWNER, enabled_at, repository, source_commit, snapshot_sha256))
    if row:
        status, eligible = row
        if status in BOOK_STATUS:
            return status
        if eligible:
            return 'queued'
    return None


def book_worker_ready(database, max_age=30, now=None):
    row = _lookup(database, 'SELECT seen_at FROM book_worker_health WHERE singleton=1')
    age = (time.time() if now is None else now) - row[0] if row else None
    return age is not None and 0 <= age <= max_age


class BookQueue:
    def __init__(self, database, enabled_at, *, clock=time.time, max_attempts=3):
        self.database = Path(database).absolute()
        if self.database.is_symlink():
            raise ValueError('Book worker database must not be a symlink')
        self.enabled_at, self.clock, self.max_attempts = enabled_at, clock, max_attempts
        with self.connect() as db, db:
            db.executescript(BOOK_JOBS_SCHEMA + '''
                CREATE TABLE IF NOT EXISTS book_worker_health (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), seen_at REAL NOT NULL
                );
            ''')

    def connect(self):
        # The crawl server owns creation and WAL configuration of this shared database.
        return closing(sqlite3.connect(self.database.absolute().as_uri() + '?mode=rw', uri=True, timeout=5))

    def discover(self):
        now = self.clock()
        with self.connect() as db, db:
            db.execute('''
                INSERT INTO book_jobs (repository,github_id,source_commit,snapshot_sha256,
                                      queued_at,updated_at,next_attempt_at,status)
                SELECT repository,github_id,"commit",snapshot_sha256,MIN(updated_at),?,?,'queued'
                FROM jobs WHERE status='ready' AND (accepted_at>=? OR user_id=?)
                    AND "commit" IS NOT NULL AND snapshot_sha256 IS NOT NULL
                GROUP BY repository,"commit",snapshot_sha256
                ON CONFLICT(repository,source_commit,snapshot_sha256) DO NOTHING
            ''', (now, now, self.enabled_at, PUBLIC_OWNER))

    def heartbeat(self):
        with self.connect() as db, db:
            db.execute('INSERT INTO book_worker_health VALUES (1,?) ON CONFLICT(singleton) DO UPDATE SET seen_at=excluded.seen_at', (self.clock(),))

    def recover(self):
        with self.connect() as db, db:
            now = self.clock()
            db.execute("UPDATE book_jobs SET status='retrying',updated_at=?,next_attempt_at=? WHERE status='running'", (now, now))

    def next_due(self):
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            row = db.execute('''
                SELECT * FROM book_jobs WHERE status IN ('queued','retrying') AND next_attempt_at<=?
                ORDER BY next_attempt_at,queued_at,repository LIMIT 1
            ''', (self.clock(),)).fetchone()
            return dict(row) if row else None

    def update(self, job, status, *, attempt_delta=0, delay=0, error=None):
        if status not in BOOK_STATUS:
            raise ValueError('Unsupported book state')
        now = self.clock()
        with self.connect() as db, db:
            row = db.execute('''
                UPDATE book_jobs SET status=?,attempts=attempts+?,updated_at=?,next_attempt_at=?,error_code=?
                WHERE repository=? AND source_commit=? AND snapshot_sha256=? AND status=? AND attempts=?
            ''', (status, attempt_delta, now, now + delay, error, job['repository'],
                  job['source_commit'], job['snapshot_sha256'], job['status'], job['attempts']))
            if row.rowcount != 1:
                raise RuntimeError('Book job ownership changed')
        job.update(status=status, attempts=job['attempts'] + attempt_delta,
                   updated_at=now, next_attempt_at=now + delay, error_code=error)


class BookWorker:
    def __init__(self, config, *, clock=time.time, resolver=resolve_public_repository, runner=run_bounded, environment=None):
        self.config, self.clock, self.resolver, self.runner = config, clock, resolver, runner
        enabled_at = config['bookEnabledAt']
        if isinstance(enabled_at, bool) or not isinstance(enabled_at, (int, float)) or not math.isfinite(enabled_at) or enabled_at <= 0:
            raise ValueError('Book worker requires a valid activation cutoff')
        self.root = Path(config['bookWorkerRoot'])
        self.books = Path(config['liveBooksRoot'])
        deployment = Path(config['deployRoot'])
        if (config['channel'] not in ('current', 'preview')
                or not self.root.is_absolute() or not deployment.is_absolute()
                or self.books != deployment / 'live-books' / config['channel']
                or self.root.is_symlink() or self.books.is_symlink()):
            raise ValueError('Book worker requires isolated channel roots')
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.books.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.limits = Limits.from_config(config.get('limits', {}))
        self.minimum_free = self.limits.minFreeDiskBytes + self.limits.maxWorkBytes + BOOK_OUTPUT_LIMIT
        self.max_seconds = self._bound('bookMaxSeconds', 7200, 3600 * 3)
        self.max_calls = self._bound('bookMaxCalls', 100, 120)
        self.queue = BookQueue(config['database'], enabled_at, clock=clock,
                               max_attempts=self._bound('bookMaxAttempts', 3, 3))
        source = os.environ if environment is None else environment
        self.environment = {name: source[name] for name in CREDENTIAL_KEYS if source.get(name)}
        if not (self.environment.get('MINIMAX_API_KEY') or (self.environment.get('CODE_CRAWL_LLM_PROXY_URL') and self.environment.get('LLM_PROXY_AUTH_TOKEN') and self.environment.get('CODE_CRAWL_MINIMAX_IMAGE_API_KEY'))):
            raise ValueError('Book worker requires direct MiniMax credentials or a text proxy and image credentials')
        self.environment['PYTHONDONTWRITEBYTECODE'] = '1'
        self.stop = threading.Event()
        self.last_pulse = -math.inf

    def _bound(self, name, default, maximum):
        value = self.config.get(name, default)
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError('Unsupported book worker limit')
        return value

    def _pulse(self, force=False):
        if self.stop.is_set():
            raise CrawlError('worker_stopping', 'The book worker is restarting.')
        now = self.clock()
        if not force and 0 <= now - self.last_pulse < 5:
            return
        if shutil.disk_usage(self.root).free < self.minimum_free:
            return
        self.queue.discover()
        self.queue.heartbeat()
        _atomic(self.root / 'health.json', {'ready': True, 'pid': os.getpid(), 'seenAt': now})
        self.last_pulse = now

    def _cohort(self, job):
        coordinate = normalize_repository(job['repository'])
        commit, digest = job['source_commit'], job['snapshot_sha256']
        if coordinate != job['repository'] or not PIN.fullmatch(commit) or not DIGEST.fullmatch(digest):
            raise CrawlError('book_source', 'Book source identity is invalid.')
        key = coordinate.encode().hex()
        active = current_release(self.config['deployRoot'], self.config['channel'])
        registry = json.loads((active / 'data/repositories.json').read_bytes())
        matching = [row for row in registry['repositories'] if row['key'] == key]
        if len(matching) != 1:
            raise CrawlError('book_source', 'Book source is no longer registered.')
        entry = matching[0]
        prefix = '' if registry['defaultRepositoryKey'] == key else 'repositories/' + key
        if (entry['repository'] != coordinate or entry['sourceCommit'] != commit
                or entry['snapshotSha256'] != digest or entry['storagePrefix'] != prefix):
            raise CrawlError('book_source', 'The registered snapshot changed before writing.')
        cohort = (active / prefix).resolve(strict=True)
        if cohort != active / prefix:
            raise CrawlError('book_source', 'Book source escapes its immutable release.')
        proof = json.loads((active / 'publication/public-github-repositories.json').read_bytes())
        if (proof.get('schema') != 'code-crawl-public-github-provenance-v1'
                or not any(row.get('repository') == coordinate and str(row.get('githubId')) == job['github_id']
                           and row.get('sourceCommit') == commit and row.get('snapshotSha256') == digest
                           and row.get('visibility') == 'public' and row.get('acquisition') == 'anonymous-github-https'
                           for row in proof.get('repositories', []))):
            raise CrawlError('book_source', 'The source has no matching public acquisition receipt.')
        meta = json.loads((cohort / 'data/meta.json').read_bytes())
        if (meta.get('repo') != coordinate or meta.get('commit') != commit or meta.get('snapshotSha256') != digest
                or meta.get('sourceUrl', '').rstrip('/').lower() != ('https://github.com/' + coordinate)):
            raise CrawlError('book_source', 'Book source metadata differs from the approved snapshot.')
        return cohort, self.books / key, entry.get('displayName') or coordinate.split('/')[-1]

    def _snapshot(self, folder, job):
        path = folder / 'book.json'
        if folder.is_symlink() or path.is_symlink():
            raise CrawlError('book_source', 'Book output is not a regular repository document.')
        if not path.is_file():
            return None
        with path.open('rb') as stream:
            raw = stream.read(BOOK_LIMIT + 1)
        if len(raw) > BOOK_LIMIT:
            raise CrawlError('book_source', 'The book exceeds its supported document budget.')
        document = json.loads(raw)
        if (not isinstance(document, dict) or document.get('schema') != BOOK_SCHEMA
                or document.get('sourceRepository', '').lower() != job['repository']
                or document.get('sourceCommit') != job['source_commit']
                or document.get('snapshotSha256') != job['snapshot_sha256']):
            raise CrawlError('book_source', 'An existing book has a different source snapshot.')
        return document

    def _finish(self, job, folder, title, error):
        # The writer is supervised to exit before finalization. A separately
        # launched writer may also be present, so honor its same output lock.
        folder.mkdir(mode=0o700, exist_ok=True)
        lock = os.open(folder / 'writer.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            book = self._snapshot(folder, job)
            if book and book.get('status') == 'complete':
                self.queue.update(job, 'ready')
                return
            if not book:
                book = {'schema': BOOK_SCHEMA, 'runId': uuid4().hex, 'revision': 0,
                        'sourceRepository': job['repository'], 'sourceCommit': job['source_commit'],
                        'snapshotSha256': job['snapshot_sha256'], 'title': title,
                        'introduction': [], 'chapters': [], 'history': []}
            now = datetime.fromtimestamp(self.clock(), timezone.utc).isoformat(timespec='seconds')
            activity = {'label': 'Book writing could not finish',
                        'detail': 'The repository source and architecture are still available.', 'at': now}
            book.pop('resumeReason', None)
            book.update(status='failed', updatedAt=now, revision=book['revision'] + 1, activity=activity,
                        history=[activity, *book.get('history', [])[:35]])
            # Preserve the private writer checkpoint for possible operator recovery.
            # This status is only the public view of exhausted automated attempts.
            _atomic(folder / 'book.json', book)
            self.queue.update(job, 'failed', error=error)
        finally:
            os.close(lock)

    def _resume_work_slice(self, job, folder, existing):
        try:
            current = self._snapshot(folder, job)
        except (CrawlError, OSError, ValueError, TypeError, KeyError):
            return False
        revision = current.get('revision') if current else None
        previous = (existing or {}).get('revision', 0)
        if (not current or current.get('status') != 'paused' or current.get('resumeReason') != 'work_slice'
                or type(revision) is not int or type(previous) is not int or revision <= previous):
            return False
        # Yield to other due books without charging a provider-failure attempt.
        self.queue.update(job, 'retrying', attempt_delta=-1, delay=1)
        return True

    def run_once(self):
        self._pulse()
        if shutil.disk_usage(self.root).free < self.minimum_free:
            return False
        job = self.queue.next_due()
        if job is None:
            return False
        try:
            cohort, folder, title = self._cohort(job)
            existing = self._snapshot(folder, job)
        except (CrawlError, OSError, ValueError, TypeError, KeyError):
            self.queue.update(job, 'failed', error='book_source')
            return True
        if existing and existing.get('status') == 'complete':
            self.queue.update(job, 'ready')
            return True
        if job['attempts'] >= self.queue.max_attempts:
            self._finish(job, folder, title, job.get('error_code') or 'book_interrupted')
            return True

        self.queue.update(job, 'running', attempt_delta=1)
        try:
            repo = self.resolver(job['repository'])
            if repo.get('visibility') != 'public' or repo['repository'] != job['repository'] or str(repo['github_id']) != job['github_id']:
                raise CrawlError('book_source', 'Repository identity or visibility changed.')
            project = Path(self.config['projectRoot'])
            command = [sys.executable, project / 'book/live_book.py', '--bundle', cohort,
                       '--root', self.books, '--max-calls', str(self.max_calls)]
            active = current_release(self.config['deployRoot'], self.config['channel'])

            def progress():
                nonlocal active
                self._pulse()
                latest = current_release(self.config['deployRoot'], self.config['channel'])
                if latest != active:
                    self._cohort(job)
                    active = latest

            self._cohort(job)
            with tempfile.TemporaryDirectory(prefix='book-attempt-', dir=self.root) as work:
                self.runner(command, work_root=work, limits=self.limits, timeout=self.max_seconds, env=self.environment,
                            progress=progress, budget_root=folder, budget_bytes=BOOK_OUTPUT_LIMIT)
            progress()
            book = self._snapshot(folder, job)
            if not book or book.get('status') != 'complete':
                raise CrawlError('book_incomplete', 'The book did not reach its completed state.')
        except CrawlError as exc:
            if exc.code == 'worker_stopping' or self.stop.is_set():
                # Recovery checks the durable snapshot before spending another attempt.
                return True
            if exc.code == 'process_failed' and self._resume_work_slice(job, folder, existing):
                return True
            permanent = exc.code in ('book_source', 'repository_changed', 'repository_unavailable', 'resource_limit')
            if permanent or job['attempts'] >= self.queue.max_attempts:
                if exc.code in ('book_source', 'repository_changed', 'repository_unavailable'):
                    self.queue.update(job, 'failed', error=exc.code)
                else:
                    self._finish(job, folder, title, exc.code)
            else:
                self.queue.update(job, 'retrying', delay=PAUSE_DELAYS[job['attempts'] - 1], error=exc.code)
            return True
        except (OSError, ValueError, TypeError, KeyError):
            self.queue.update(job, 'failed', error='book_source')
            return True
        self.queue.update(job, 'ready')
        return True

    def run(self, once=False):
        lock = os.open(self.root / 'worker.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.queue.recover()
            self._pulse(force=True)
            while not self.stop.is_set():
                did_work = self.run_once()
                if once:
                    break
                if not did_work:
                    self.stop.wait(2)
        finally:
            os.close(lock)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    worker = BookWorker(json.loads(args.config.read_bytes()))
    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, lambda *_: worker.stop.set())
    worker.run(once=args.once)


if __name__ == '__main__':
    main()
