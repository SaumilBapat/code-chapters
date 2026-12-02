"""One durable crawl worker; target repositories are data, never executable projects."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid

from .github import CrawlError, Limits, directory_bytes, fetch_snapshot, resolve_public_repository, run_bounded
from .publication import Publisher, _remove_candidate
from .store import Store, StoreError


class Worker:
    def __init__(self, config, *, store=None, publisher=None):
        self.config = config
        self.limits = Limits.from_config(config.get('limits', {}))
        self.store = store or Store(config['database'], book_enabled_at=config.get('bookEnabledAt'), book_generation_enabled=config.get('bookGenerationEnabled', True))
        self.publisher = publisher or Publisher(config)
        self.root = Path(config['workerRoot']).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.worker_id = 'worker-' + uuid.uuid4().hex
        self.stop = threading.Event(); self.lost_lease = threading.Event()
        self.active_job = None; self.deadline = None

    def pulse(self):
        if self._disk_ready(): self.store.touch_worker(self.worker_id)
        if self.active_job and not self.store.heartbeat(self.active_job, self.worker_id):
            self.lost_lease.set()

    def _disk_ready(self):
        return shutil.disk_usage(self.root).free >= self.limits.minFreeDiskBytes + self.limits.maxWorkBytes

    def _heartbeats(self):
        while not self.stop.wait(5):
            try: self.pulse()
            except Exception:
                # Fail closed. A later pulse cannot resurrect an expired ownership lease.
                if self.active_job: self.lost_lease.set()

    def _check(self):
        if self.stop.is_set(): raise CrawlError('worker_stopping', 'The crawl worker is restarting.')
        if self.lost_lease.is_set(): raise CrawlError('lease_lost', 'The crawl worker no longer owns this attempt.')
        if not self._disk_ready(): raise CrawlError('resource_limit', 'The crawl host is below its free storage reserve.')
        rss = int(subprocess.check_output(['/bin/ps','-p',str(os.getpid()),'-o','rss='],text=True,timeout=3).strip()) * 1024
        if rss > self.limits.maxRssBytes: raise CrawlError('resource_limit', 'The crawl worker exceeded its memory limit.')
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise CrawlError('job_timeout', 'The crawl exceeded its time limit.')

    def _update(self, job, **values):
        self._check()
        return self.store.update_job(job['id'], worker_id=self.worker_id, **values)

    def _reconcile(self, job):
        published = self.publisher.find(job['repository'])
        if published is None: return None
        if job.get('snapshot_sha256') and (published['snapshotSha256'] != job['snapshot_sha256'] or published['sourceCommit'] != job['commit']):
            raise CrawlError('publication_changed', 'A different repository snapshot was published while this crawl was interrupted.')
        return self.publisher.verify(published)

    def run_once(self):
        # A crash after activation must reconcile even on the final allowed attempt.
        # The Store CAS refuses a renewed lease or a changed persisted source identity.
        for expired in self.store.expired_jobs():
            if not all(expired.get(key) for key in ['commit', 'snapshot_sha256', 'release_id']): continue
            try:
                result = self._reconcile(expired)
                if result:
                    self.store.reconcile_expired_job(expired['id'], commit=result['sourceCommit'],
                        snapshot_sha256=result['snapshotSha256'], result_url=result['resultUrl'], release_id=result['releaseId'])
            except Exception:
                # Unverified/absent publications use the ordinary bounded recovery path.
                pass
        self.store.recover_expired_jobs()
        if not self._disk_ready(): return False
        job = self.store.claim_next_job(self.worker_id)
        if job is None: return False
        self.active_job = job['id']; self.lost_lease.clear()
        self.deadline = time.monotonic() + self.limits.maxWallSeconds
        workspace = self.root / (job['id'] + '-attempt-' + str(job['attempts']))
        try:
            self.pulse()
            result = self._reconcile(job)
            if result is None:
                workspace.mkdir(mode=0o700)
                self._update(job, status='running', phase='fetching', error_code=None, error_message=None)
                repository = resolve_public_repository(job['repository'])
                if repository['repository'] != job['repository'] or str(repository['github_id']) != str(job['github_id']):
                    raise CrawlError('repository_changed', 'The public GitHub repository identity changed before the crawl started.')
                pinned = fetch_snapshot(repository, workspace / 'checkout.git', work_root=workspace, limits=self.limits, progress=self._check,
                                        timeout=min(self.limits.fetchSeconds, self.deadline-time.monotonic()))
                self._update(job, commit=pinned['commit'], phase='scanning')
                bundle = workspace / 'repository'; phase_file = workspace / 'phase'; last_phase = ['scanning']
                def progress():
                    self._check()
                    if phase_file.exists():
                        phase = phase_file.read_text()[:32].strip()
                        if phase in ['scanning', 'projecting', 'validating'] and phase != last_phase[0]:
                            self._update(job, phase=phase); last_phase[0] = phase
                command = [str(Path(self.config['projectRoot']) / 'scripts/prepare-repository.sh'), workspace / 'checkout.git', bundle]
                environment = {
                    'CODE_CRAWL_RUNTIME': self.config['runtimeBinary'],
                    'CODE_CRAWL_HIERARCHY': self.config['hierarchyBinary'],
                    'CODE_CRAWL_PYTHON': sys.executable, 'CODE_CRAWL_PROGRESS_FILE': str(phase_file),
                }
                run_bounded(command, work_root=workspace, limits=self.limits,
                            timeout=self.deadline-time.monotonic(), progress=progress, env=environment)
                self._check()
                snapshot = bundle / 'data/snapshot.ndjson'
                if snapshot.stat().st_size > self.limits.maxSnapshotBytes or directory_bytes(bundle, self.limits.maxBundleBytes) > self.limits.maxBundleBytes:
                    raise CrawlError('resource_limit', 'The native repository artifacts exceeded the publication size limits.')
                digest = hashlib.sha256(snapshot.read_bytes()).hexdigest()
                self._update(job, status='publishing', phase='publishing', snapshot_sha256=digest)
                def checkpoint(result):
                    self._update(job, release_id=result['releaseId'], commit=result['sourceCommit'], snapshot_sha256=result['snapshotSha256'])
                result = self.publisher.publish(bundle, pinned, job['id'], checkpoint=checkpoint, guard=self._check)
            self._update(job, status='ready', phase='ready', result_url=result['resultUrl'], release_id=result['releaseId'],
                         commit=result['sourceCommit'], snapshot_sha256=result['snapshotSha256'], error_code=None, error_message=None)
        except (CrawlError, StoreError) as error:
            if error.code not in ['lease_lost', 'worker_stopping']:
                try:
                    self.store.update_job(job['id'], worker_id=self.worker_id, status='failed', phase='failed', error_code=error.code, error_message=error.message)
                except StoreError: pass
        except Exception:
            # Operational logs and paths stay private. Public state contains a bounded classification.
            try:
                self.store.update_job(job['id'], worker_id=self.worker_id, status='failed', phase='failed',
                    error_code='crawl_failed', error_message='The crawl could not be completed. The published library was not replaced.')
            except StoreError: pass
            private_logs = self.root / 'logs'; private_logs.mkdir(mode=0o700, exist_ok=True)
            private_log = private_logs / (job['id'] + '-attempt-' + str(job['attempts']) + '.error.log')
            private_log.write_text(traceback.format_exc()[-8192:]); private_log.chmod(0o600)
        finally:
            self.active_job = None; self.deadline = None
            if workspace.exists(): _remove_candidate(workspace)
        return True

    def run(self, once=False):
        lock = os.open(self.root / 'worker.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(lock); raise SystemExit('another crawl worker owns this workspace')
        thread = threading.Thread(target=self._heartbeats, name='crawl-worker-heartbeat', daemon=True)
        self.pulse(); thread.start()
        try:
            while not self.stop.is_set():
                did_work = self.run_once()
                if once: break
                if not did_work: self.stop.wait(2)
        finally:
            self.stop.set(); thread.join(timeout=6); os.close(lock)


def main():
    parser = argparse.ArgumentParser(description=__doc__); parser.add_argument('--config', required=True); parser.add_argument('--once', action='store_true')
    args = parser.parse_args(); config = json.loads(Path(args.config).read_bytes()); worker = Worker(config)
    for number in [signal.SIGTERM, signal.SIGINT]: signal.signal(number, lambda *_: worker.stop.set())
    worker.run(once=args.once)


if __name__ == '__main__': main()
