"""Durable public crawl admission and worker state, outside immutable read releases."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time

PUBLIC_OWNER = ':public-crawl:'
MAX_ACTIVE_CRAWLS = 10
MAX_PUBLIC_ALIASES_PER_JOB = 64
MAX_PUBLIC_REQUESTS = 4096
PUBLIC_REQUEST_RETENTION_SECONDS = 86400
ACTIVE = ('queued', 'running', 'publishing')
PHASES = {'queued', 'fetching', 'scanning', 'projecting', 'explaining', 'validating', 'publishing', 'ready', 'failed'}
BOOK_JOBS_SCHEMA = '''
    CREATE TABLE IF NOT EXISTS book_jobs (
        repository TEXT NOT NULL, github_id TEXT NOT NULL, source_commit TEXT NOT NULL,
        snapshot_sha256 TEXT NOT NULL, queued_at REAL NOT NULL, updated_at REAL NOT NULL,
        next_attempt_at REAL NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
        error_code TEXT, PRIMARY KEY (repository, source_commit, snapshot_sha256)
    );
    CREATE INDEX IF NOT EXISTS book_jobs_due ON book_jobs(status, next_attempt_at, queued_at);
'''
CRAWL_WITH_BOOK = '''
    FROM jobs j LEFT JOIN book_jobs b ON b.repository=j.repository
        AND b.source_commit=j."commit" AND b.snapshot_sha256=j.snapshot_sha256
'''
UNFINISHED_CRAWL = '''
    j.status IN ('queued','running','publishing') OR (
        j.status='ready' AND :books_enabled=1 AND j."commit" IS NOT NULL AND j.snapshot_sha256 IS NOT NULL
        AND (b.status IS NOT NULL OR j.user_id=:public_owner OR j.accepted_at>=:book_enabled_at)
        AND (b.status IS NULL OR b.status NOT IN ('ready','failed'))
    )
'''


def timestamp(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def token_hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


class StoreError(Exception):
    def __init__(self, code, message, status=409):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


class Store:
    def __init__(self, database, max_queue=MAX_ACTIVE_CRAWLS, clock=time.time, book_enabled_at=None, book_generation_enabled=True):
        self.path = Path(database).absolute()
        if self.path.is_symlink():
            raise ValueError('Control database must be a regular private file')
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.max_queue = min(max_queue, MAX_ACTIVE_CRAWLS)
        self.clock = clock
        self.book_enabled_at = book_enabled_at
        self.book_generation_enabled = book_generation_enabled
        with self._connection() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                -- Keep the former quota table for rollback to the prior release.
                CREATE TABLE IF NOT EXISTS quota (
                    user_id TEXT PRIMARY KEY, next_available_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, repository TEXT NOT NULL,
                    github_id TEXT NOT NULL, idempotency_key TEXT NOT NULL,
                    accepted_at REAL NOT NULL, updated_at REAL NOT NULL,
                    status TEXT NOT NULL, phase TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                    lease_owner TEXT, lease_until REAL, "commit" TEXT, snapshot_sha256 TEXT,
                    result_url TEXT, release_id TEXT, error_code TEXT, error_message TEXT,
                    UNIQUE(user_id, idempotency_key)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS jobs_active_repository
                    ON jobs(repository) WHERE status IN ('queued','running','publishing');
                CREATE INDEX IF NOT EXISTS jobs_owner ON jobs(user_id, accepted_at DESC);
                CREATE INDEX IF NOT EXISTS jobs_status_repository ON jobs(status, repository, accepted_at);
                CREATE TABLE IF NOT EXISTS public_crawl_requests (
                    idempotency_key TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id)
                );
                CREATE INDEX IF NOT EXISTS public_crawl_requests_job ON public_crawl_requests(job_id);
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, name TEXT NOT NULL,
                    binding TEXT NOT NULL, csrf_token TEXT NOT NULL,
                    created_at REAL NOT NULL, expires_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS intents (
                    token_hash TEXT PRIMARY KEY, state TEXT NOT NULL UNIQUE,
                    verifier TEXT NOT NULL, expires_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS worker_health (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    worker_id TEXT NOT NULL, seen_at REAL NOT NULL
                );
            ''' + BOOK_JOBS_SCHEMA)

    @contextmanager
    def _connection(self, write=False):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        os.chmod(self.path, 0o600)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA busy_timeout=5000')
        db.execute('PRAGMA foreign_keys=ON')
        try:
            if write:
                db.execute('BEGIN IMMEDIATE')
            yield db
            if write:
                db.execute('COMMIT')
        except BaseException:
            if write and db.in_transaction:
                db.execute('ROLLBACK')
            raise
        finally:
            db.close()

    def _now(self, now):
        return self.clock() if now is None else now

    @staticmethod
    def _replay(db, user_id, key, repository):
        if user_id == PUBLIC_OWNER:
            row = db.execute('''SELECT j.* FROM public_crawl_requests r JOIN jobs j ON j.id=r.job_id
                                WHERE r.idempotency_key=?''', (key,)).fetchone()
        else:
            row = db.execute('SELECT * FROM jobs WHERE user_id=? AND idempotency_key=?', (user_id, key)).fetchone()
        if row and row['repository'] != repository:
            raise StoreError('idempotency_conflict', 'This request key was used for a different repository.')
        return dict(row) if row else None

    def lookup_replay(self, user_id, idempotency_key, repository):
        with self._connection() as db:
            return self._replay(db, user_id, idempotency_key, repository)

    def _active_params(self, **params):
        return {'public_owner': PUBLIC_OWNER, 'book_enabled_at': self.book_enabled_at, 'books_enabled': int(self.book_generation_enabled), **params}

    def _active_repository(self, db, repository):
        row = db.execute(f'''SELECT j.* {CRAWL_WITH_BOOK} WHERE j.repository=:repository
            AND ({UNFINISHED_CRAWL}) ORDER BY j.accepted_at DESC, j.id LIMIT 1''',
            self._active_params(repository=repository)).fetchone()
        return dict(row) if row else None

    def _remember_public_request(self, db, idempotency_key, job):
        # Preserve accepted replays; retire old mappings only after their job ended.
        db.execute('''DELETE FROM public_crawl_requests WHERE job_id IN
            (SELECT id FROM jobs WHERE status IN ('ready','failed') AND updated_at<?)''',
            (self.clock()-PUBLIC_REQUEST_RETENTION_SECONDS,))
        aliases = db.execute('SELECT count(*) FROM public_crawl_requests WHERE job_id=?', (job['id'],)).fetchone()[0]
        total = db.execute('SELECT count(*) FROM public_crawl_requests').fetchone()[0]
        if aliases >= MAX_PUBLIC_ALIASES_PER_JOB or total >= MAX_PUBLIC_REQUESTS:
            raise StoreError('request_limit', 'This crawl has received too many join requests. Follow its existing progress link.', 429)
        db.execute('INSERT INTO public_crawl_requests(idempotency_key,job_id) VALUES (?,?)',
                   (idempotency_key, job['id']))

    def _reuse_job(self, db, user_id, idempotency_key, repository):
        job = self._replay(db, user_id, idempotency_key, repository)
        if job:
            return job
        job = self._active_repository(db, repository)
        if job and user_id == PUBLIC_OWNER:
            self._remember_public_request(db, idempotency_key, job)
        return job

    def reuse_public_job(self, idempotency_key, repository, *, require_slot=False):
        with self._connection(write=True) as db:
            job = self._reuse_job(db, PUBLIC_OWNER, idempotency_key, repository)
            if not job and require_slot:
                self._require_capacity(db)
            return job

    def _require_capacity(self, db):
        count = db.execute(f'SELECT count(*) {CRAWL_WITH_BOOK} WHERE {UNFINISHED_CRAWL}',
                           self._active_params()).fetchone()[0]
        if count >= self.max_queue:
            raise StoreError('queue_full', f'The crawl queue is full ({self.max_queue} active). Please try again when one finishes.', 429)

    def admit_job(self, user_id, repository, github_id, idempotency_key, now=None):
        if not isinstance(user_id, str) or not 1 <= len(user_id) <= 128:
            raise ValueError('A bounded job owner value is required')
        if not isinstance(repository, str) or not re.fullmatch(r'[a-z0-9-]{1,39}/[a-z0-9_.-]{1,100}', repository):
            raise ValueError('A canonical repository is required')
        if not isinstance(idempotency_key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}', idempotency_key):
            raise ValueError('A bounded idempotency key is required')
        now = self._now(now)
        with self._connection(write=True) as db:
            old = self._reuse_job(db, user_id, idempotency_key, repository)
            if old:
                return old, False
            self._require_capacity(db)
            job_id = 'j_' + secrets.token_hex(16)
            db.execute('''INSERT INTO jobs
                (id,user_id,repository,github_id,idempotency_key,accepted_at,updated_at,status,phase)
                VALUES (?,?,?,?,?,?,?,'queued','queued')''',
                (job_id, user_id, repository, str(github_id), idempotency_key, now, now))
            job = dict(db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone())
            if user_id == PUBLIC_OWNER:
                self._remember_public_request(db, idempotency_key, job)
            return job, True

    def get_job(self, job_id, user_id=None):
        with self._connection() as db:
            row = db.execute('SELECT * FROM jobs WHERE id=?' + (' AND user_id=?' if user_id is not None else ''),
                             (job_id, user_id) if user_id is not None else (job_id,)).fetchone()
            return dict(row) if row else None

    def list_jobs(self, user_id, limit=20):
        with self._connection() as db:
            return [dict(row) for row in db.execute('SELECT * FROM jobs WHERE user_id=? ORDER BY accepted_at DESC LIMIT ?', (user_id, max(1, min(50, limit))))]

    def claim_next_job(self, worker_id, lease_seconds=180, now=None):
        now = self._now(now)
        with self._connection(write=True) as db:
            row = db.execute("SELECT id FROM jobs WHERE status='queued' ORDER BY accepted_at,id LIMIT 1").fetchone()
            if not row:
                return None
            db.execute("UPDATE jobs SET status='running',phase='fetching',attempts=attempts+1,lease_owner=?,lease_until=?,updated_at=? WHERE id=?", (worker_id, now + lease_seconds, now, row[0]))
            return dict(db.execute('SELECT * FROM jobs WHERE id=?', (row[0],)).fetchone())

    def heartbeat(self, job_id, worker_id, lease_seconds=180, now=None):
        now = self._now(now)
        with self._connection(write=True) as db:
            return db.execute("UPDATE jobs SET lease_until=? WHERE id=? AND lease_owner=? AND lease_until>? AND status IN ('running','publishing')", (now + lease_seconds, job_id, worker_id, now)).rowcount == 1

    def update_job(self, job_id, *, worker_id=None, now=None, **fields):
        allowed = {'status','phase','error_code','error_message','result_url','release_id','commit','snapshot_sha256'}
        if not fields or not set(fields) <= allowed:
            raise ValueError('Unsupported job update')
        if 'status' in fields and fields['status'] not in (*ACTIVE, 'ready', 'failed'):
            raise ValueError('Unsupported job status')
        if 'phase' in fields and fields['phase'] not in PHASES:
            raise ValueError('Unsupported job phase')
        now = self._now(now)
        with self._connection(write=True) as db:
            row = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
            if not row:
                raise StoreError('job_missing', 'Crawl not found.', 404)
            if worker_id is not None and (row['lease_owner'] != worker_id or row['lease_until'] is None or row['lease_until'] <= now):
                raise StoreError('lease_lost', 'The worker no longer owns this crawl.')
            if row['status'] in ('ready', 'failed'):
                if any(row[k] != v for k, v in fields.items()):
                    raise StoreError('job_terminal', 'This crawl has already finished.')
                return dict(row)
            if fields.get('status') in ('ready', 'failed'):
                fields.setdefault('phase', fields['status'])
                fields.update(lease_owner=None, lease_until=None)
            fields['updated_at'] = now
            assignments = ','.join('"' + name + '"=?' for name in fields)
            db.execute('UPDATE jobs SET ' + assignments + ' WHERE id=?', (*fields.values(), job_id))
            return dict(db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone())

    def recover_expired_jobs(self, now=None):
        now = self._now(now)
        recovered = []
        with self._connection(write=True) as db:
            rows = db.execute("SELECT * FROM jobs WHERE status IN ('running','publishing') AND lease_until<=?", (now,)).fetchall()
            for row in rows:
                failed = row['attempts'] >= 3
                status = 'failed' if failed else 'queued'
                db.execute('UPDATE jobs SET status=?,phase=?,updated_at=?,lease_owner=NULL,lease_until=NULL,error_code=?,error_message=? WHERE id=?',
                    (status, status, now, 'interrupted' if failed else None,
                     'The crawl was interrupted repeatedly. Please try again.' if failed else None, row['id']))
                recovered.append(dict(db.execute('SELECT * FROM jobs WHERE id=?', (row['id'],)).fetchone()))
        return recovered

    def expired_jobs(self, limit=20, now=None):
        with self._connection() as db:
            return [dict(row) for row in db.execute("SELECT * FROM jobs WHERE status IN ('running','publishing') AND lease_until<=? ORDER BY accepted_at LIMIT ?", (self._now(now), max(1, min(50, limit))))]

    def reconcile_expired_job(self, job_id, commit, snapshot_sha256, result_url, release_id, now=None):
        """An exact verified publication may finish even the last expired attempt.

        The CAS cannot overwrite a renewed lease, a new claim or a terminal job.
        """
        if not commit or not snapshot_sha256:
            return False
        now = self._now(now)
        with self._connection(write=True) as db:
            return db.execute('''UPDATE jobs SET status='ready',phase='ready',updated_at=?,
                result_url=?,release_id=?,error_code=NULL,error_message=NULL,lease_owner=NULL,lease_until=NULL
                WHERE id=? AND status IN ('running','publishing') AND lease_until<=?
                    AND "commit"=? AND snapshot_sha256=?''',
                (now, result_url, release_id, job_id, now, commit, snapshot_sha256)).rowcount == 1

    def create_intent(self):
        now = self.clock()
        token, state, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        with self._connection(write=True) as db:
            db.execute('DELETE FROM intents WHERE expires_at<=?', (now,))
            db.execute('INSERT INTO intents VALUES (?,?,?,?)', (token_hash(token), state, verifier, now + 300))
        return {'token': token, 'state': state, 'verifier': verifier}

    def consume_intent(self, token, state):
        with self._connection(write=True) as db:
            row = db.execute('SELECT * FROM intents WHERE token_hash=? AND state=? AND expires_at>?', (token_hash(token), state, self.clock())).fetchone()
            if not row:
                return None
            db.execute('DELETE FROM intents WHERE token_hash=?', (row['token_hash'],))
            return dict(row)

    def create_session(self, user_id, name, binding, expires_at):
        now, token, csrf = self.clock(), secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        expires_at = min(expires_at, now + 43200)
        if expires_at <= now:
            raise StoreError('unauthenticated', 'Please sign in again.', 401)
        with self._connection(write=True) as db:
            db.execute('DELETE FROM sessions WHERE expires_at<=?', (now,))
            db.execute('INSERT INTO sessions VALUES (?,?,?,?,?,?,?)', (token_hash(token), user_id, name[:100], binding, csrf, now, expires_at))
        return {'token': token, 'csrf_token': csrf, 'expires_at': expires_at}

    def get_session(self, token):
        if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
            return None
        with self._connection() as db:
            row = db.execute('SELECT * FROM sessions WHERE token_hash=? AND expires_at>?', (token_hash(token), self.clock())).fetchone()
            return dict(row) if row else None

    def delete_session(self, token):
        with self._connection(write=True) as db:
            db.execute('DELETE FROM sessions WHERE token_hash=?', (token_hash(token),))

    def touch_worker(self, worker_id, now=None):
        with self._connection(write=True) as db:
            db.execute('INSERT INTO worker_health VALUES (1,?,?) ON CONFLICT(singleton) DO UPDATE SET worker_id=excluded.worker_id,seen_at=excluded.seen_at', (worker_id, self._now(now)))

    def worker_ready(self, max_age=30, now=None):
        with self._connection() as db:
            row = db.execute('SELECT seen_at FROM worker_health WHERE singleton=1').fetchone()
        age = self._now(now) - row[0] if row else None
        return age is not None and 0 <= age <= max_age
