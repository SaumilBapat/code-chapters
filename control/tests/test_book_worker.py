"""Qualification of the durable native-crawl to MiniMax book handoff."""

from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest

from control.book_worker import BOOK_SCHEMA, BookWorker, book_status, book_worker_ready
from control.github import CrawlError
from control.store import PUBLIC_OWNER, Store

REPO = 'test-owner/example'
COMMIT = 'a' * 40
SNAPSHOT = 'b' * 64
KEY = REPO.encode().hex()
CREDS = {
    'CODE_CRAWL_LLM_PROXY_URL': 'http://127.0.0.1:9090',
    'LLM_PROXY_AUTH_TOKEN': 'trusted-test-proxy-token',
    'CODE_CRAWL_MINIMAX_IMAGE_API_KEY': 'trusted-test-image-token',
}


class BookWorkerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.release = self.root / 'releases' / 'candidate'
        self.bundle = self.release / 'repositories' / KEY
        (self.release / 'data').mkdir(parents=True)
        (self.bundle / 'data').mkdir(parents=True)
        (self.release / 'publication').mkdir()
        (self.root / 'preview').symlink_to(self.release)
        self.config = {'database': str(self.root / 'jobs.sqlite3'), 'bookEnabledAt': 100,
                       'channel': 'preview', 'deployRoot': str(self.root), 'projectRoot': str(self.root),
                       'bookWorkerRoot': str(self.root / 'book-worker'),
                       'liveBooksRoot': str(self.root / 'live-books/preview'),
                       'limits': {'minFreeDiskBytes':32*1024*1024, 'maxWorkBytes':64*1024*1024}}
        self.now = 100
        self.store = Store(self.config['database'], clock=lambda: self.now)
        self.out = Path(self.config['liveBooksRoot']) / KEY / 'book.json'
        self.calls = []
        self.entry = {'key': KEY, 'repository': REPO, 'sourceCommit': COMMIT, 'snapshotSha256': SNAPSHOT,
                      'storagePrefix': 'repositories/' + KEY, 'displayName': 'Example'}
        self.write_registry()
        self.write_json(self.bundle / 'data/meta.json', {
            'repo': REPO, 'commit': COMMIT, 'snapshotSha256': SNAPSHOT,
            'sourceUrl': 'https://github.com/' + REPO,
        })
        self.write_json(self.release / 'publication/public-github-repositories.json', {
            'schema': 'code-crawl-public-github-provenance-v1',
            'repositories': [{'repository': REPO, 'githubId': 23, 'sourceCommit': COMMIT,
                              'snapshotSha256': SNAPSHOT, 'visibility': 'public',
                              'acquisition': 'anonymous-github-https'}],
        })

    @staticmethod
    def write_json(path, value):
        path.write_text(json.dumps(value))

    def write_registry(self):
        self.write_json(self.release / 'data/repositories.json', {
            'defaultRepositoryKey': 'default', 'repositories': [self.entry],
        })

    def job(self, user='owner', *, ready=True):
        job, _ = self.store.admit_job(user, REPO, 23, 'request-id-' + user.replace(':', '').ljust(16, 'x'))
        if ready:
            job = self.store.update_job(job['id'], status='ready', commit=COMMIT,
                                        snapshot_sha256=SNAPSHOT, release_id='candidate', result_url='/example')
        return job

    def book(self, status='complete', *, snapshot=SNAPSHOT, revision=3, resume_reason=None):
        self.out.parent.mkdir(parents=True, exist_ok=True)
        document = {'schema': BOOK_SCHEMA, 'runId': 'same-run', 'revision': revision, 'status': status,
                    'updatedAt': datetime.fromtimestamp(self.now, timezone.utc).isoformat(),
                    'sourceRepository': REPO, 'sourceCommit': COMMIT, 'snapshotSha256': snapshot,
                    'title': 'Example', 'introduction': ['Existing work'], 'chapters': [], 'history': []}
        if resume_reason is not None:
            document['resumeReason'] = resume_reason
        self.write_json(self.out, document)

    def worker(self, runner=None, resolver=None):
        def default_runner(command, **kwargs):
            self.calls.append((command, kwargs))
            kwargs['progress']()
            self.book()
        return BookWorker(self.config, clock=lambda: self.now,
                          runner=runner or default_runner,
                          resolver=resolver or (lambda repo: {'repository': repo, 'github_id': 23, 'visibility': 'public'}),
                          environment={**CREDS, 'UNRELATED_BEARER_SECRET': 'should not be passed'})

    def status(self, job):
        return book_status(self.config['database'], job['id'])

    def test_new_native_job_hands_off_without_blocking_and_is_deduplicated(self):
        self.now = 99
        historical = self.job('historical')
        self.now = 100
        queued = self.job('current', ready=False)
        self.assertIsNone(self.status(queued))
        self.assertFalse(book_worker_ready(self.config['database'], now=self.now))
        worker = self.worker()
        self.assertFalse(worker.run_once())
        self.assertIsNone(self.status(historical))
        self.assertIsNone(self.status(queued))
        self.assertTrue(book_worker_ready(self.config['database'], now=self.now))
        self.assertTrue(book_worker_ready(self.config['database'], now=self.now + 30))
        self.assertFalse(book_worker_ready(self.config['database'], now=self.now + 31))
        self.now += 5
        self.store.update_job(queued['id'], status='ready', commit=COMMIT,
                              snapshot_sha256=SNAPSHOT, release_id='candidate', result_url='/example')
        self.assertTrue(worker.run_once())
        self.assertEqual(self.status(queued), 'ready')
        self.assertEqual(len(self.calls), 1)
        args, options = self.calls[0]
        self.assertEqual(args[args.index('--bundle') + 1], self.bundle.resolve())
        self.assertEqual(args[args.index('--root') + 1], Path(self.config['liveBooksRoot']))
        self.assertTrue(set(CREDS) <= options['env'].keys())
        self.assertNotIn('UNRELATED_BEARER_SECRET', options['env'])
        duplicate = self.job('other-owner')
        self.now += 5
        self.assertFalse(worker.run_once())
        self.assertEqual(self.status(duplicate), 'ready')
        self.assertEqual(len(self.calls), 1)

    def test_failed_authoring_resumes_same_pin_automatically(self):
        job = self.job()
        calls = []

        def run(command, **kwargs):
            calls.append(command)
            if len(calls) == 1:
                self.book('paused')
                raise CrawlError('process_failed', 'writer paused')
            self.assertEqual(json.loads(self.out.read_bytes())['runId'], 'same-run')
            self.book()

        worker = self.worker(runner=run)
        self.assertTrue(worker.run_once())
        self.assertEqual(self.status(job), 'retrying')
        self.assertEqual(self.store.get_job(job['id'])['status'], 'ready')
        self.now += 29
        self.assertFalse(worker.run_once())
        self.now += 1
        self.assertTrue(worker.run_once())
        self.assertEqual(self.status(job), 'ready')
        self.assertEqual(len(calls), 2)

    def test_recovers_completed_book_after_worker_death_without_provider_call(self):
        self.config['bookMaxAttempts'] = 1
        job = self.job()
        worker = self.worker()
        worker.queue.discover()
        claimed = worker.queue.next_due()
        worker.queue.update(claimed, 'running', attempt_delta=1)
        self.book()
        self.worker().run(once=True)
        self.assertEqual(self.status(job), 'ready')
        self.assertEqual(self.calls, [])

    def test_public_jobs_enter_author_queue_even_if_saved_before_cutoff(self):
        self.now -= 1
        job = self.job(PUBLIC_OWNER)
        self.assertTrue(self.worker().run_once())
        self.assertEqual(self.status(job), 'ready')

    def test_progressing_work_slices_yield_without_spending_attempts(self):
        self.config['bookMaxAttempts'] = 1
        job = self.job()
        revisions = iter((3, 4, 5, 6))

        def run(_command, **_kwargs):
            revision = next(revisions)
            if revision < 6:
                self.book('paused', revision=revision, resume_reason='work_slice')
                raise CrawlError('process_failed', 'writer reached its call budget')
            self.book(revision=revision)

        worker = self.worker(runner=run)
        for _ in range(3):
            self.assertTrue(worker.run_once())
            self.assertEqual(self.status(job), 'retrying')
            self.assertFalse(worker.run_once())
            self.now += 1
            self.assertEqual(worker.queue.next_due()['attempts'], 0)
        self.assertTrue(worker.run_once())
        self.assertEqual(self.status(job), 'ready')

    def test_stale_work_slice_marker_does_not_refund_attempt(self):
        self.config['bookMaxAttempts'] = 1
        job = self.job()
        self.book('paused', resume_reason='work_slice')

        def run(_command, **_kwargs):
            raise CrawlError('process_failed', 'writer failed before new progress')

        self.assertTrue(self.worker(runner=run).run_once())
        self.assertEqual(self.status(job), 'failed')
        self.assertNotIn('resumeReason', json.loads(self.out.read_bytes()))

    def test_exhausted_retry_retains_partial_book_and_clears_running_state(self):
        self.config['bookMaxAttempts'] = 1
        job = self.job()

        def fail(*_args, **_kwargs):
            self.book('paused')
            raise CrawlError('process_failed', 'private provider detail')

        worker = self.worker(runner=fail)
        self.assertTrue(worker.run_once())
        self.assertEqual(self.status(job), 'failed')
        book = json.loads(self.out.read_bytes())
        self.assertEqual(book['status'], 'failed')
        self.assertEqual(book['introduction'], ['Existing work'])
        self.assertEqual(book['runId'], 'same-run')
        self.assertNotIn('private provider detail', self.out.read_text())

    def test_different_registry_or_book_pin_never_reaches_provider(self):
        job = self.job()
        self.entry['snapshotSha256'] = 'c' * 64
        self.write_registry()
        worker = self.worker()
        self.assertTrue(worker.run_once())
        self.assertEqual(self.status(job), 'failed')
        self.assertEqual(self.calls, [])
        job = self.job('other-owner')
        worker.queue.discover()
        self.assertEqual(self.status(job), 'failed')
        self.assertFalse(self.out.exists())

    def test_existing_output_for_another_snapshot_is_preserved(self):
        job = self.job()
        self.book(snapshot='c' * 64)
        old = self.out.read_bytes()
        self.assertTrue(self.worker().run_once())
        self.assertEqual(self.status(job), 'failed')
        self.assertEqual(self.out.read_bytes(), old)
        self.assertEqual(self.calls, [])

    def test_private_or_retargeted_repository_cannot_start_writer(self):
        job = self.job()
        worker = self.worker(resolver=lambda repo: {'repository': repo, 'github_id': 23, 'visibility': 'private'})
        self.assertTrue(worker.run_once())
        self.assertEqual(self.status(job), 'failed')
        self.assertEqual(self.calls, [])
        self.assertFalse(self.out.exists())


if __name__ == '__main__':
    unittest.main()
