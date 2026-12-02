"""Independent durable admission and worker-lifecycle contract tests.

Run from the project root: python3 -m unittest discover -s control/tests -p test_store.py -v
These tests use real temporary SQLite databases, independent Store instances and
processes. GitHub validation and HTTP authentication belong to their own layers.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import multiprocessing
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from control.book_worker import BookQueue
from control.store import PUBLIC_OWNER, Store, StoreError


START = datetime(2026, 11, 30, 23, 59, 30, tzinfo=timezone.utc).timestamp()
REPO = "octocat/hello-world"
KEY_A = "owned-qa-request-a"
KEY_B = "owned-qa-request-b"


class Clock:
    def __init__(self, now=START):
        self.now = now

    def __call__(self):
        return self.now


def process_admission(database, barrier, output, number):
    """A separate interpreter owns its own Store, as a second adapter would."""
    try:
        store = Store(database)
        barrier.wait(timeout=15)
        try:
            job, created = store.admit_job(
                PUBLIC_OWNER, REPO, 1296269, f"owned-process-request-{number}", now=START
            )
            output.put(("accepted", job["id"], created))
        except StoreError:
            output.put(("refused", None, None))
    except Exception as error:
        output.put(("unexpected", type(error).__name__, str(error)))


class StoreContractTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="code-crawl-store-qa-")
        self.addCleanup(self.directory.cleanup)
        self.database = str(Path(self.directory.name) / "control.sqlite")
        self.clock = Clock()
        self.store = Store(self.database, clock=self.clock)

    def admit(self, user="account-a", repository=REPO, key=KEY_A, now=None):
        return self.store.admit_job(user, repository, 1296269, key, now=now)

    def test_database_is_private_even_with_permissive_process_umask(self):
        other = Path(self.directory.name) / "private.sqlite"
        previous = os.umask(0)
        try:
            Store(str(other), clock=self.clock)
        finally:
            os.umask(previous)
        self.assertEqual(other.stat().st_mode & 0o077, 0)

    def test_admission_is_durable_without_an_account_or_daily_allowance(self):
        first, created = self.admit(PUBLIC_OWNER)
        self.assertTrue(created)
        self.assertEqual(first["status"], "queued")
        self.assertEqual(first["phase"], "queued")
        restarted = Store(self.database, clock=self.clock)
        self.assertEqual(restarted.get_job(first["id"])["id"], first["id"])
        second, created = restarted.admit_job(
            PUBLIC_OWNER, "example/second", 2, KEY_B
        )
        self.assertTrue(created)
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(len(restarted.list_jobs(PUBLIC_OWNER)), 2)

    def test_idempotency_replay_survives_restart(self):
        first, _ = self.admit()
        restarted = Store(self.database, clock=self.clock)
        found = restarted.lookup_replay("account-a", KEY_A, REPO)
        self.assertEqual(found["id"], first["id"])
        replay, created = restarted.admit_job(
            "account-a", REPO, 1296269, KEY_A, now=START + 500
        )
        self.assertFalse(created)
        self.assertEqual(replay["id"], first["id"])
        self.assertEqual(replay["accepted_at"], first["accepted_at"])
        self.assertEqual(len(restarted.list_jobs("account-a")), 1)
        with self.assertRaises(StoreError) as conflict:
            restarted.lookup_replay("account-a", KEY_A, "example/different")
        self.assertEqual(conflict.exception.code, "idempotency_conflict")
        with self.assertRaises(StoreError) as conflict:
            restarted.admit_job("account-a", "example/different", 3, KEY_A)
        self.assertEqual(conflict.exception.code, "idempotency_conflict")
        self.assertEqual(restarted.get_job(first["id"])["repository"], REPO)

    def test_accounts_and_owner_scoped_lookups_are_independent(self):
        first, _ = self.admit()
        second, created = self.admit("account-b", "example/other", KEY_A)
        self.assertTrue(created)
        self.assertNotEqual(first["id"], second["id"])
        self.assertIsNone(self.store.get_job(first["id"], "account-b"))
        self.assertIsNone(self.store.get_job("missing-job", "account-a"))
        self.assertIsNone(self.store.lookup_replay("account-c", KEY_A, REPO))
        self.assertEqual([j["id"] for j in self.store.list_jobs("account-a")], [first["id"]])
        self.assertEqual([j["id"] for j in self.store.list_jobs("account-b")], [second["id"]])
        self.assertEqual(self.store.list_jobs("account-c"), [])

    def test_two_adapter_instances_have_one_admission_winner(self):
        count = 8
        stores = [Store(self.database, clock=self.clock) for _ in range(count)]
        barrier = threading.Barrier(count)

        def submit(number):
            barrier.wait(timeout=15)
            try:
                job, created = stores[number].admit_job(
                    PUBLIC_OWNER, REPO, 1296269, f"owned-concurrent-request-{number}"
                )
                return "accepted", job["id"], created
            except StoreError:
                return "refused", None, None

        with ThreadPoolExecutor(max_workers=count) as pool:
            results = list(pool.map(submit, range(count)))
        self.assertTrue(all(row[0] == "accepted" for row in results))
        winners = [r for r in results if r[2]]
        self.assertEqual(len(winners), 1, results)
        self.assertEqual(len({row[1] for row in results}), 1)
        self.assertEqual(len(self.store.list_jobs(PUBLIC_OWNER)), 1)

    def test_simultaneous_same_key_requests_all_replay_the_single_winner(self):
        stores = [Store(self.database, clock=self.clock) for _ in range(4)]
        barrier = threading.Barrier(len(stores))

        def submit(store):
            barrier.wait(timeout=10)
            return store.admit_job("same-account", REPO, 1296269, KEY_A)

        with ThreadPoolExecutor(max_workers=len(stores)) as pool:
            results = list(pool.map(submit, stores))
        self.assertEqual(sum(created for _, created in results), 1)
        self.assertEqual(len({job["id"] for job, _ in results}), 1)
        self.assertEqual(len(self.store.list_jobs("same-account")), 1)

    def test_public_replay_of_legacy_active_job_preserves_ownership_and_id_after_finish(self):
        first, _ = self.admit()
        replay, created = self.admit(PUBLIC_OWNER, REPO, KEY_B)
        self.assertEqual(replay["id"], first["id"])
        self.assertFalse(created)
        self.assertEqual(self.store.list_jobs(PUBLIC_OWNER), [])
        self.store.update_job(first["id"], status="failed")
        recovered = Store(self.database, clock=self.clock)
        self.assertEqual(recovered.reuse_public_job(KEY_B, REPO)["id"], first["id"])
        with self.assertRaises(StoreError) as refusal:
            recovered.reuse_public_job(KEY_B, "example/other")
        self.assertEqual(refusal.exception.code, "idempotency_conflict")

    def test_independent_processes_all_share_one_repository_job(self):
        context = multiprocessing.get_context("spawn")
        count = 3
        barrier = context.Barrier(count + 1)
        output = context.Queue()
        processes = [context.Process(target=process_admission, args=(
            self.database, barrier, output, number
        )) for number in range(count)]
        try:
            for process in processes:
                process.start()
            barrier.wait(timeout=20)
            results = [output.get(timeout=20) for _ in processes]
            for process in processes:
                process.join(timeout=10)
                self.assertEqual(process.exitcode, 0)
            self.assertTrue(all(row[0] == "accepted" for row in results), results)
            self.assertEqual(sum(row[2] for row in results), 1)
            self.assertEqual(len({row[1] for row in results}), 1)
            self.assertEqual(len(self.store.list_jobs(PUBLIC_OWNER)), 1)
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=5)
            output.close()
            output.join_thread()

    def test_replay_also_precedes_full_queue_and_native_failure_releases_slot(self):
        store = Store(self.database, max_queue=1, clock=self.clock)
        first, _ = store.admit_job("account-a", REPO, 1296269, KEY_A)
        replay, created = store.admit_job("account-a", REPO, 1296269, KEY_A)
        self.assertFalse(created)
        self.assertEqual(replay["id"], first["id"])
        with self.assertRaises(StoreError) as refusal:
            store.admit_job("account-b", "example/other", 2, KEY_B)
        self.assertEqual(refusal.exception.code, "queue_full")
        self.assertEqual(refusal.exception.status, 429)
        self.assertEqual(store.list_jobs("account-b"), [])
        claimed = store.claim_next_job("worker-a", now=START)
        store.update_job(claimed["id"], worker_id="worker-a", now=START + 1,
                         status="failed", phase="failed", error_code="fixture_failure",
                         error_message="Owned deterministic failure")
        _, created = store.admit_job("account-b", "example/other", 2, KEY_B)
        self.assertTrue(created)

    def test_distinct_concurrent_submissions_never_cross_ten(self):
        count = 16
        stores = [Store(self.database, max_queue=20, clock=self.clock) for _ in range(count)]
        barrier = threading.Barrier(count)

        def submit(number):
            barrier.wait(timeout=15)
            try:
                _, created = stores[number].admit_job(
                    PUBLIC_OWNER, f"example/repo-{number}", number + 1, f"public-capacity-limit-{number}")
                return "accepted" if created else "duplicate"
            except StoreError as error:
                return error.code

        with ThreadPoolExecutor(max_workers=count) as pool:
            results = list(pool.map(submit, range(count)))
        self.assertEqual(results.count("accepted"), 10, results)
        self.assertEqual(results.count("queue_full"), 6, results)
        self.assertEqual(len(self.store.list_jobs(PUBLIC_OWNER)), 10)

    def test_legacy_cutoff_and_author_terminal_states_control_capacity(self):
        for terminal in ("ready", "failed"):
            with self.subTest(terminal=terminal):
                database = self.database + "-" + terminal
                store = Store(database, max_queue=1, clock=self.clock, book_enabled_at=START)
                historical, _ = store.admit_job("legacy", "example/old", 1, KEY_A, now=START - 1)
                store.update_job(historical["id"], status="ready", commit="a" * 40, snapshot_sha256="b" * 64)
                first, _ = store.admit_job(PUBLIC_OWNER, REPO, 2, KEY_A)
                store.update_job(first["id"], status="ready", commit="c" * 40, snapshot_sha256="d" * 64)

                def assert_full():
                    with self.assertRaises(StoreError) as failure:
                        store.admit_job(PUBLIC_OWNER, "example/new", 3, KEY_B)
                    self.assertEqual(failure.exception.code, "queue_full")

                assert_full()  # The atlas is ready even before the author queue discovers it.
                queue = BookQueue(database, START, clock=self.clock)
                queue.discover()
                book = queue.next_due()
                self.assertEqual(book["repository"], REPO)
                assert_full()
                for status in ("running", "retrying"):
                    queue.update(book, status)
                    assert_full()
                reused = store.reuse_public_job("another-request-key", REPO, require_slot=True)
                self.assertEqual(reused["id"], first["id"])
                queue.update(book, terminal)
                _, created = store.admit_job(PUBLIC_OWNER, "example/new", 3, KEY_B)
                self.assertTrue(created)

    def test_migration_preserves_legacy_account_rows_and_counts_pending_book(self):
        first, _ = self.admit()
        self.store.update_job(first["id"], status="ready", commit="a" * 40, snapshot_sha256="b" * 64)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DROP TABLE public_crawl_requests")
            db.execute("DROP TABLE book_jobs")
            db.execute("INSERT INTO quota VALUES (?, ?)", ("account-a", START + 86400))
        migrated = Store(self.database, max_queue=1, clock=self.clock, book_enabled_at=START)
        self.assertEqual(migrated.get_job(first["id"], "account-a")["status"], "ready")
        self.assertEqual(migrated.reuse_public_job(KEY_B, REPO)["id"], first["id"])
        with self.assertRaises(StoreError) as failure:
            migrated.admit_job(PUBLIC_OWNER, "example/new", 3, "migration-next-request")
        self.assertEqual(failure.exception.code, "queue_full")
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("SELECT user_id FROM quota").fetchall(), [("account-a",)])

    def test_a_discovered_book_before_current_cutoff_still_counts(self):
        first, _ = self.admit()
        self.store.update_job(first["id"], status="ready", commit="a" * 40, snapshot_sha256="b" * 64)
        queue = BookQueue(self.database, START, clock=self.clock)
        queue.discover()
        upgraded = Store(self.database, max_queue=1, clock=self.clock, book_enabled_at=START + 60)
        with self.assertRaises(StoreError) as failure:
            upgraded.admit_job(PUBLIC_OWNER, "example/new", 3, KEY_B)
        self.assertEqual(failure.exception.code, "queue_full")

    def test_an_old_ready_job_without_a_book_pin_cannot_reserve_capacity(self):
        store = Store(self.database, max_queue=1, clock=self.clock, book_enabled_at=START)
        old, _ = store.admit_job("legacy", REPO, 1, KEY_A)
        store.update_job(old["id"], status="ready")
        _, created = store.admit_job(PUBLIC_OWNER, "example/new", 2, KEY_B)
        self.assertTrue(created)

    def test_worker_claim_order_and_live_lease_authority(self):
        first, _ = self.admit(now=START)
        second, _ = self.admit("account-b", "example/other", KEY_B, now=START + 1)
        claimed = self.store.claim_next_job("worker-a", lease_seconds=30, now=START + 2)
        self.assertEqual(claimed["id"], first["id"])
        self.assertEqual(claimed["status"], "running")
        self.assertEqual(claimed["attempts"], 1)
        self.assertEqual(claimed["lease_owner"], "worker-a")
        self.assertEqual(self.store.claim_next_job("worker-b", now=START + 3)["id"], second["id"])
        self.assertIsNone(self.store.claim_next_job("worker-c", now=START + 4))
        self.assertFalse(self.store.heartbeat(first["id"], "wrong-worker", now=START + 5))
        with self.assertRaises(StoreError):
            self.store.update_job(first["id"], worker_id="wrong-worker", now=START + 5,
                                  status="ready", phase="ready")
        self.assertTrue(self.store.heartbeat(first["id"], "worker-a", lease_seconds=30, now=START + 10))
        self.assertGreater(self.store.get_job(first["id"])["lease_until"], claimed["lease_until"])
        with self.assertRaises(StoreError):
            self.store.update_job(first["id"], worker_id="worker-a", now=START + 40,
                                  phase="scanning")
        self.assertFalse(self.store.heartbeat(first["id"], "worker-a", now=START + 40))
        self.assertEqual(self.store.get_job(first["id"])["status"], "running")

    def test_terminal_jobs_release_the_lease_and_are_not_claimed_again(self):
        first, _ = self.admit()
        self.store.claim_next_job("worker-a", now=START)
        with self.assertRaises((StoreError, ValueError)):
            self.store.update_job(first["id"], worker_id="worker-a", now=START + 1,
                                  user_id="account-b")
        publishing = self.store.update_job(
            first["id"], worker_id="worker-a", now=START + 2,
            status="publishing", phase="publishing", commit="a" * 40,
            snapshot_sha256="b" * 64, release_id="owned-release"
        )
        self.assertEqual(publishing["status"], "publishing")
        ready = self.store.update_job(
            first["id"], worker_id="worker-a", now=START + 3,
            status="ready", phase="ready", result_url="/hello-world/explore"
        )
        self.assertFalse(ready["lease_owner"])
        self.assertFalse(ready["lease_until"])
        self.assertEqual(ready["result_url"], "/hello-world/explore")
        self.assertFalse(self.store.heartbeat(first["id"], "worker-a", now=START + 4))
        self.assertIsNone(self.store.claim_next_job("worker-b", now=START + 5))
        self.assertEqual(self.store.recover_expired_jobs(now=START + 1000), [])

    def test_expired_work_retries_same_job_without_forgetting_publication(self):
        first, _ = self.admit()
        for attempt in range(1, 4):
            now = START + (attempt - 1) * 100
            worker = f"worker-{attempt}"
            restarted = Store(self.database, clock=self.clock)
            claimed = restarted.claim_next_job(worker, lease_seconds=30, now=now)
            self.assertEqual(claimed["id"], first["id"])
            self.assertEqual(claimed["attempts"], attempt)
            if attempt == 1:
                restarted.update_job(first["id"], worker_id=worker, now=now + 1,
                                     status="publishing", phase="publishing",
                                     commit="a" * 40, snapshot_sha256="b" * 64,
                                     release_id="owned-staged-release")
            recovered = Store(self.database, clock=self.clock).recover_expired_jobs(now=now + 31)
            self.assertEqual([job["id"] for job in recovered], [first["id"]])
            row = self.store.get_job(first["id"])
            self.assertEqual(row["status"], "queued" if attempt < 3 else "failed")
            self.assertEqual(row["accepted_at"], first["accepted_at"])
            self.assertEqual(row["commit"], "a" * 40)
            self.assertEqual(row["snapshot_sha256"], "b" * 64)
            self.assertEqual(row["release_id"], "owned-staged-release")
            self.assertFalse(row["lease_owner"])
            self.assertFalse(row["lease_until"])
            self.assertEqual(self.store.recover_expired_jobs(now=now + 32), [])
        self.assertTrue(row["error_code"])
        self.assertEqual(row["phase"], "failed")
        self.assertIsNone(self.store.claim_next_job("worker-final", now=START + 500))
        replay, created = self.admit(now=START + 500)
        self.assertFalse(created)
        self.assertEqual(replay["id"], first["id"])
        self.assertEqual(replay["status"], "failed")

    def test_login_intent_requires_its_bound_cookie_and_state_and_is_one_use(self):
        intent = self.store.create_intent()
        other = self.store.create_intent()
        self.assertIsNone(self.store.consume_intent(other["token"], intent["state"]))
        self.assertIsNone(self.store.consume_intent(intent["token"], other["state"]))
        consumed = Store(self.database, clock=self.clock).consume_intent(
            intent["token"], intent["state"]
        )
        self.assertEqual(consumed["verifier"], intent["verifier"])
        self.assertEqual(consumed["state"], intent["state"])
        self.assertIsNone(self.store.consume_intent(intent["token"], intent["state"]))
        self.assertIsNotNone(self.store.consume_intent(other["token"], other["state"]))

    def test_login_intent_has_one_winner_and_expires_at_five_minutes(self):
        intent = self.store.create_intent()
        stores = [Store(self.database, clock=self.clock) for _ in range(4)]
        barrier = threading.Barrier(len(stores))

        def consume(store):
            barrier.wait(timeout=10)
            return store.consume_intent(intent["token"], intent["state"])

        with ThreadPoolExecutor(max_workers=len(stores)) as pool:
            consumed = list(pool.map(consume, stores))
        self.assertEqual(sum(row is not None for row in consumed), 1)
        expiring = self.store.create_intent()
        self.clock.now = START + 300
        self.assertIsNone(self.store.consume_intent(expiring["token"], expiring["state"]))

    def test_app_session_absolute_expiry_is_bounded_without_idle_refresh(self):
        session = self.store.create_session("account-a", "Owned QA", "binding-a", START + 90000)
        self.assertEqual(session["expires_at"], START + 43200)
        self.assertNotEqual(session["token"], session["csrf_token"])
        row = self.store.get_session(session["token"])
        self.assertEqual(row["user_id"], "account-a")
        self.assertEqual(row["binding"], "binding-a")
        self.assertNotIn(session["token"], row.values())
        self.clock.now = START + 43199
        row = Store(self.database, clock=self.clock).get_session(session["token"])
        self.assertEqual(row["expires_at"], START + 43200)
        self.clock.now = START + 43200
        self.assertIsNone(self.store.get_session(session["token"]))

    def test_original_session_deadline_and_exact_local_logout_are_preserved(self):
        first = self.store.create_session("account-a", "Owned QA", "binding-a", START + 60)
        second = self.store.create_session("account-a", "Owned QA", "binding-b", START + 120)
        third = self.store.create_session("account-b", "Other QA", "binding-c", START + 120)
        self.assertEqual(first["expires_at"], START + 60)
        self.store.delete_session(first["token"])
        self.assertIsNone(self.store.get_session(first["token"]))
        self.assertIsNotNone(self.store.get_session(second["token"]))
        self.assertIsNotNone(self.store.get_session(third["token"]))
        self.assertIsNone(self.store.get_session("not-a-session"))
        self.clock.now = START + 120
        self.assertIsNone(self.store.get_session(second["token"]))
        self.assertIsNone(self.store.get_session(third["token"]))
        with self.assertRaises(StoreError):
            self.store.create_session("account-a", "Owned QA", "expired-binding", START + 120)


if __name__ == "__main__":
    unittest.main()
