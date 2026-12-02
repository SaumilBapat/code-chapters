"""Real loopback HTTP + SQLite acceptance with injected hub/GitHub boundaries.

No endpoint in this suite contacts Koa, GitHub, a worker or a public deployment.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass
import http.client
from http.cookies import SimpleCookie
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.parse

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from control.auth import AuthError
from control.book_worker import BookQueue
from control.github import CrawlError
from control.server import CrawlApplication, ControlServer
from control.store import PUBLIC_OWNER, Store


ORIGIN = "https://code-preview.koa.coach"
USER_A = "11111111-1111-4111-8111-111111111111"
USER_B = "22222222-2222-4222-8222-222222222222"
COOKIE = "__Host-code_crawl_session"
BOOTSTRAP = "__Host-code_crawl_bootstrap"
REPO = "octocat/hello-world"
KEY = "owned-local-http-request"


@dataclass
class Result:
    status: int
    headers: list
    raw: bytes

    @property
    def body(self):
        return json.loads(self.raw)

    def values(self, name):
        return [value for key, value in self.headers if key.lower() == name.lower()]


class Hub:
    def __init__(self):
        self.revoked = set()
        self.unavailable = False
        self.null_identity = False
        self.intents = []
        self.redemptions = []
        self.validations = []
        self.expiry = time.time() + 600

    def validate(self, saved):
        self.validations.append(saved["binding"])
        if self.unavailable:
            raise AuthError("Owned hub unavailable", 503)
        if saved["binding"] in self.revoked:
            raise AuthError("Owned session revoked", 401)
        if self.null_identity:
            return None
        return {"user_id": saved["user_id"], "name": saved["name"],
                "expires_at": saved["expires_at"]}

    def authorize_url(self, intent):
        self.intents.append(intent)
        return "https://koa.coach/code-crawl/authorize#" + urllib.parse.urlencode({"state": intent["state"]})

    def redeem(self, code, state, verifier):
        self.redemptions.append((code, state, verifier))
        if self.unavailable:
            raise AuthError("Owned hub unavailable", 503)
        return {"user_id": USER_A, "name": "Owned QA", "binding": "R" * 43,
                "expires_at": self.expiry}


class ControlHTTPTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="code-crawl-http-qa-")
        self.addCleanup(self.directory.cleanup)
        self.store = Store(str(Path(self.directory.name) / "control.sqlite"))
        self.hub = Hub()
        self.resolve_calls = []
        self.published_calls = []
        self.published = {}
        self.worker_ready = True
        self.resolve_behavior = lambda repository: {
            "repository": repository, "github_id": 1296269, "default_branch": "main", "visibility": "public"}
        self.app = CrawlApplication({"publicOrigin": ORIGIN}, store=self.store, auth=self.hub,
            resolver=self.resolve, published=self.find_published,
            worker_ready=lambda: self.worker_ready)
        self.server = ControlServer(("127.0.0.1", 0), self.app)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        self.a = self.session(USER_A, "A" * 43)
        self.a2 = self.session(USER_A, "C" * 43)
        self.b = self.session(USER_B, "B" * 43)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def session(self, user, binding):
        return {**self.store.create_session(user, "Owned QA", binding, time.time() + 600),
                "user_id": user, "binding": binding}

    def resolve(self, repository):
        self.resolve_calls.append(repository)
        return self.resolve_behavior(repository)

    def find_published(self, repository):
        self.published_calls.append(repository)
        return self.published.get(repository)

    def request(self, method, path, *, session=None, value=None, body=None, headers=None):
        outgoing = {}
        if session:
            outgoing["Cookie"] = COOKIE + "=" + session["token"]
            if method == "POST":
                outgoing.update({"Origin": ORIGIN, "X-CSRF-Token": session["csrf_token"]})
        if value is not None:
            body = json.dumps(value).encode()
        if body is not None:
            outgoing["Content-Type"] = "application/json"
        outgoing.update(headers or {})
        outgoing = {key: value for key, value in outgoing.items() if value is not None}
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        try:
            connection.request(method, path, body=body, headers=outgoing)
            response = connection.getresponse()
            return Result(response.status, response.getheaders(), response.read())
        finally:
            connection.close()

    def submit(self, session=None, repository=REPO, key=KEY, **options):
        headers = {"Origin": ORIGIN, **options.pop("headers", {})}
        return self.request("POST", "/api/crawl/jobs", session=session, headers=headers,
                            value={"repository": repository, "idempotencyKey": key}, **options)

    def assert_no_admission(self):
        self.assertEqual(self.store.list_jobs(PUBLIC_OWNER), [])

    def assert_private(self, response):
        self.assertEqual(response.values("Cache-Control"), ["no-store"])
        self.assertEqual(response.values("Referrer-Policy"), ["no-referrer"])
        self.assertEqual(response.values("Connection"), ["close"])

    def raw(self, headers, body=b"", *, path="/api/crawl/jobs", method="POST"):
        head = f"{method} {path} HTTP/1.1\r\nHost: code-preview.koa.coach\r\n".encode()
        head += b"".join(f"{key}: {value}\r\n".encode() for key, value in headers) + b"\r\n"
        received = b""
        with socket.create_connection(self.server.server_address, timeout=3) as connection:
            connection.settimeout(3)
            connection.sendall(head + body)
            connection.shutdown(socket.SHUT_WR)
            while True:
                try:
                    chunk = connection.recv(65536)
                except ConnectionResetError:
                    break
                if not chunk:
                    break
                received += chunk
        first, _, payload = received.partition(b"\r\n\r\n")
        lines = first.decode().split("\r\n")
        self.assertTrue(lines[0].startswith("HTTP/1.1 "), received)
        pairs = [tuple(line.split(": ", 1)) for line in lines[1:]]
        length = int(next(value for key, value in pairs if key.lower() == "content-length"))
        self.assertEqual(len(payload), length, "Rejected framing must still yield one complete HTTP response")
        self.assertEqual(received.count(b"HTTP/1.1 "), 1)
        return Result(int(lines[0].split()[1]), pairs, payload)

    def raw_credentials(self):
        return [("Content-Type", "application/json"), ("Cookie", COOKIE + "=" + self.a["token"]),
                ("Origin", ORIGIN), ("X-CSRF-Token", self.a["csrf_token"])]

    def test_anonymous_visitor_can_submit_and_read_one_job_but_not_list_jobs(self):
        response = self.request("GET", "/api/crawl/session")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.body, {"authenticated": False, "signInUrl": "/api/crawl/login"})
        self.assert_private(response)
        self.assertEqual(self.request("GET", "/api/crawl/jobs").status, 401)
        posted = self.submit()
        self.assertEqual(posted.status, 202)
        self.assertEqual(set(posted.body), {"job", "replayed"})
        job_id = posted.body["job"]["id"]
        polled = self.request("GET", "/api/crawl/jobs/" + job_id)
        self.assertEqual(polled.body, {"job": posted.body["job"]})
        self.assert_private(polled)
        self.assertEqual(self.hub.validations, [])

    def test_session_payload_contains_no_binding_cookie_or_account_identifier(self):
        response = self.request("GET", "/api/crawl/session", session=self.a)
        self.assertEqual(response.status, 200)
        self.assertEqual(set(response.body), {"authenticated", "user", "csrfToken", "jobs"})
        self.assertEqual(response.body["user"], {"name": "Owned QA"})
        for private in [self.a["token"], self.a["binding"], USER_A]:
            self.assertNotIn(private.encode(), response.raw)
        self.assertEqual(response.body["csrfToken"], self.a["csrf_token"])
        self.assert_private(response)

    def test_admission_requires_the_public_same_origin(self):
        for headers in [{"Origin": None}, {"Origin": "null"}, {"Origin": "https://attacker.invalid"},
                        {"Origin": ORIGIN + "/"}]:
            with self.subTest(headers=headers):
                response = self.submit(headers=headers)
                self.assertEqual(response.status, 403)
                self.assertEqual(response.body["error"]["code"], "request_origin")
        self.assertEqual(self.resolve_calls, [])
        self.assert_no_admission()

    def test_revoked_or_unavailable_hub_cannot_access_account_but_public_crawl_still_works(self):
        self.assertEqual(self.request("GET", "/api/crawl/session", session=self.a).status, 200)
        self.hub.revoked.add(self.a["binding"])
        response = self.request("GET", "/api/crawl/session", session=self.a)
        self.assertEqual(response.status, 401)
        self.assertIsNone(self.store.get_session(self.a["token"]))
        self.assertIsNotNone(self.store.get_session(self.a2["token"]))
        self.assert_no_admission()
        self.hub.unavailable = True
        response = self.request("GET", "/api/crawl/session", session=self.a2)
        self.assertEqual(response.status, 503)
        self.assertIsNotNone(self.store.get_session(self.a2["token"]))
        self.assertEqual(self.resolve_calls, [])
        self.assertEqual(self.submit(self.a2).status, 202)
        self.assertEqual(self.resolve_calls, [REPO])

    def test_null_identity_cannot_become_an_authenticated_request(self):
        self.hub.null_identity = True
        response = self.request("GET", "/api/crawl/session", session=self.a)
        self.assertEqual(response.status, 503)
        self.assertEqual(self.resolve_calls, [])
        self.assert_no_admission()

    def test_anonymous_request_cannot_mutate_account_session(self):
        response = self.request("POST", "/api/crawl/logout", value={}, headers={"Origin": ORIGIN})
        self.assertEqual(response.status, 401)
        self.assertIsNotNone(self.store.get_session(self.a["token"]))
        self.assert_no_admission()

    def test_normalized_admission_and_replay_precede_capacity_and_network_lookup(self):
        self.store.max_queue = 1
        first = self.submit(repository="https://github.com/Octocat/Hello-World.git/")
        self.assertEqual(first.status, 202)
        self.assertEqual(first.body["job"]["repository"], REPO)
        self.assertFalse(first.body["replayed"])
        self.assertEqual(self.resolve_calls, [REPO])
        self.resolve_behavior = lambda _: self.fail("Replay must not fetch GitHub")
        replay = self.submit(repository="OCTOCAT/HELLO-WORLD")
        self.assertEqual(replay.status, 202)
        self.assertTrue(replay.body["replayed"])
        self.assertEqual(replay.body["job"]["id"], first.body["job"]["id"])
        by_repository = self.submit(repository="OCTOCAT/HELLO-WORLD", key="owned-local-duplicate-key")
        self.assertEqual(by_repository.body, replay.body)
        conflict = self.submit(repository="example/different")
        self.assertEqual(conflict.status, 409)
        self.assertEqual(conflict.body["error"]["code"], "idempotency_conflict")
        spent = self.submit(repository="example/different", key="owned-other-local-request")
        self.assertEqual(spent.status, 429)
        self.assertEqual(spent.body["error"]["code"], "queue_full")
        self.assertEqual(len(self.store.list_jobs(PUBLIC_OWNER)), 1)

    def test_existing_published_repository_opens_without_lookup_worker_or_charge(self):
        self.published["finiteloop/truss"] = {"repository": "finiteloop/truss", "resultUrl": "/truss"}
        self.worker_ready = False
        self.resolve_behavior = lambda _: self.fail("Existing publication must not fetch GitHub")
        response = self.submit(repository="https://github.com/finiteloop/truss")
        self.assertEqual(response.status, 200)
        self.assertTrue(response.body["existing"])
        self.assertEqual(response.body["resultUrl"], "/truss")
        self.assert_no_admission()

    def test_invalid_private_moved_or_unavailable_worker_inputs_do_not_charge(self):
        for repository in ["https://github.com.attacker.invalid/o/r", "https://github.com@127.0.0.1/o/r",
                           "file:///tmp/repo", "git@github.com:o/r", "o/r/tree/main", "o/%2e%2e"]:
            with self.subTest(repository=repository):
                self.assertEqual(self.submit(repository=repository).status, 400)
                self.assert_no_admission()
        self.assertEqual(self.resolve_calls, [])
        self.worker_ready = False
        self.assertEqual(self.submit().status, 503)
        self.assertEqual(self.resolve_calls, [])
        self.worker_ready = True
        def private(_):
            raise CrawlError("repository_unavailable", "Only available public GitHub repositories can be crawled.")
        self.resolve_behavior = private
        self.assertEqual(self.submit().status, 400)
        self.assert_no_admission()
        self.resolve_behavior = lambda _: {"repository": REPO, "github_id": 4, "visibility": "private"}
        self.assertEqual(self.submit().status, 400)
        self.assert_no_admission()
        self.resolve_behavior = lambda _: {"repository": "example/moved", "github_id": 4, "visibility": "public"}
        moved = self.submit()
        self.assertEqual(moved.body["error"]["code"], "repository_moved")
        self.assert_no_admission()

    def test_concurrent_anonymous_requests_share_one_job(self):
        barrier = threading.Barrier(2)
        def lookup(repository):
            barrier.wait(timeout=10)
            return {"repository": repository, "github_id": 1296269, "visibility": "public"}
        self.resolve_behavior = lookup
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.submit, None, REPO, "owned-http-concurrent-one")
            second = pool.submit(self.submit, None, REPO, "owned-http-concurrent-two")
            results = [first.result(timeout=15), second.result(timeout=15)]
        self.assertEqual([result.status for result in results], [202, 202])
        self.assertEqual(sum(not result.body["replayed"] for result in results), 1)
        self.assertEqual(len({result.body["job"]["id"] for result in results}), 1)
        self.assertEqual(len(self.store.list_jobs(PUBLIC_OWNER)), 1)

    def test_account_history_is_owner_scoped_and_public_status_redacts_errors(self):
        admitted, _ = self.store.admit_job(USER_A, REPO, 1296269, KEY)
        job_id = admitted["id"]
        listed = self.request("GET", "/api/crawl/jobs", session=self.b)
        self.assertEqual(listed.body["jobs"], [])
        owner = self.request("GET", "/api/crawl/jobs", session=self.a)
        self.assertEqual([job["id"] for job in owner.body["jobs"]], [job_id])
        private = "/srv/private-fixture/private.log " + self.a["token"] + " " + self.a["binding"]
        self.store.update_job(job_id, status="failed", error_code="unknown_private_worker_error",
                              error_message=private * 200, release_id="/private/owned-release")
        result = self.request("GET", "/api/crawl/jobs/" + job_id)
        job = result.body["job"]
        self.assertEqual(set(job), {"id", "repository", "status", "phase", "createdAt",
                                    "updatedAt", "resultUrl", "error"})
        for secret in [USER_A, self.a["token"], self.a["binding"], "/srv/private-fixture", "/private/owned-release"]:
            self.assertNotIn(secret.encode(), result.raw)
        self.assertLessEqual(len(job["error"]["code"]), 24)
        self.assertLessEqual(len(job["error"]["message"]), 200)
        self.hub.revoked.add(self.a["binding"])
        self.assertEqual(self.request("GET", "/api/crawl/jobs/" + job_id, session=self.a).status, 200)
        self.assertEqual(self.request("GET", "/api/crawl/jobs/j_" + "0" * 32).status, 404)

    def test_book_status_follows_the_public_ready_crawl(self):
        admitted = self.submit()
        job = admitted.body["job"]
        self.assertEqual(job["status"], "queued")
        self.assertNotIn("bookStatus", job)
        path = "/api/crawl/jobs/" + job["id"]
        self.store.update_job(job["id"], status="ready", result_url="/hello-world",
                              commit="a" * 40, snapshot_sha256="b" * 64)
        with patch("control.server.book_status", return_value=None):
            self.assertEqual(self.request("GET", path).body["job"]["bookStatus"], "queued")
        with patch("control.server.book_status", return_value="retrying") as status:
            payload = self.request("GET", path).body["job"]
            self.assertEqual(payload["bookStatus"], "retrying")
            self.assertEqual(payload["status"], "ready")
            self.assertEqual(payload["resultUrl"], "/hello-world")
            status.assert_called_once_with(self.store.path, job["id"])

    def test_public_book_status_is_scoped_to_the_published_cohort(self):
        base = "/api/crawl/book-status/"
        path = base + REPO.encode().hex()
        self.assertEqual(self.request("GET", path).status, 404)
        for key in ["", "f", "FF", "ff", (REPO + ".git").encode().hex(), REPO.upper().encode().hex()]:
            with self.subTest(key=key):
                self.assertEqual(self.request("GET", base + key).status, 404)

        commit, digest = "a" * 40, "b" * 64
        cutoff = self.app.book_enabled_at = time.time() + 100
        legacy, _ = self.store.admit_job(USER_A, REPO, 1296269, "owned-legacy-request")
        self.store.update_job(legacy["id"], status="ready", commit=commit, snapshot_sha256=digest)
        published = {"repository": REPO, "resultUrl": "/hello-world",
                     "sourceCommit": commit, "snapshotSha256": digest}
        self.published[REPO] = published
        ineligible = self.request("GET", path)
        self.assertEqual((ineligible.status, ineligible.raw), (204, b""))
        self.assert_private(ineligible)

        del self.published[REPO]
        admitted = self.submit().body["job"]
        self.published[REPO] = published
        self.assertEqual(self.request("GET", path).status, 204)
        self.store.update_job(admitted["id"], status="ready", commit=commit, snapshot_sha256=digest)
        expected = {"status": "queued", "sourceCommit": commit, "snapshotSha256": digest}
        pending = self.request("GET", path)
        self.assertEqual((pending.status, pending.body), (200, expected))
        self.assert_private(pending)

        queue = BookQueue(self.store.path, cutoff)
        queue.discover()
        job = queue.next_due()
        for status in ["running", "retrying", "ready", "failed"]:
            with self.subTest(status=status):
                queue.update(job, status)
                self.assertEqual(self.request("GET", path).body, {**expected, "status": status})

        for field, changed in [("sourceCommit", "c" * 40), ("snapshotSha256", "d" * 64)]:
            with self.subTest(field=field):
                self.published[REPO] = {**published, field: changed}
                response = self.request("GET", path)
                self.assertEqual((response.status, response.raw), (204, b""))
        del self.published[REPO]
        self.assertEqual(self.request("GET", path).status, 404)
        self.assertEqual(self.hub.validations, [])
        self.assertEqual(self.resolve_calls, [REPO])

    def test_book_worker_health_is_separate_from_source_worker_health(self):
        self.app.book_enabled_at = 0
        with patch("control.server.book_worker_ready", return_value=False):
            payload = self.request("GET", "/api/crawl/healthz").body
        self.assertEqual(payload, {"ready": True, "workerReady": True, "bookGenerationEnabled": True, "bookWorkerReady": False})

    def test_logout_requires_origin_csrf_and_only_deletes_its_app_session(self):
        self.assertEqual(self.request("POST", "/api/crawl/logout", session=self.a, value={},
                                      headers={"Origin": "https://attacker.invalid"}).status, 403)
        self.assertIsNotNone(self.store.get_session(self.a["token"]))
        response = self.request("POST", "/api/crawl/logout", session=self.a, value={})
        self.assertEqual(response.status, 200)
        self.assertFalse(response.body["authenticated"])
        cleared = response.values("Set-Cookie")[0]
        self.assertIn("Max-Age=0", cleared)
        for attribute in ["Secure", "HttpOnly", "SameSite=Lax", "Path=/"]:
            self.assertIn(attribute, cleared)
        self.assertNotIn("Domain=", cleared)
        self.assertIsNone(self.store.get_session(self.a["token"]))
        self.assertIsNotNone(self.store.get_session(self.a2["token"]))
        self.assertEqual(self.hub.revoked, set())

    def test_login_callback_is_host_bound_one_use_and_credential_free(self):
        response = self.request("GET", "/api/crawl/login")
        self.assertEqual(response.status, 303)
        self.assert_private(response)
        bootstrap = SimpleCookie(); bootstrap.load(response.values("Set-Cookie")[0])
        token = bootstrap[BOOTSTRAP].value
        self.assertIn("https://koa.coach/code-crawl/authorize#", response.values("Location")[0])
        self.assertNotIn("Domain=", response.values("Set-Cookie")[0])
        intent = self.hub.intents[-1]
        query = urllib.parse.urlencode({"state": intent["state"], "code": "K" * 43})
        path = "/api/crawl/callback?" + query
        missing = self.request("GET", path)
        self.assertEqual(missing.values("Location"), ["/?crawlSignIn=expired#crawl"])
        self.assertEqual(self.hub.redemptions, [])
        completed = self.request("GET", path, headers={"Cookie": BOOTSTRAP + "=" + token})
        self.assertEqual(completed.status, 303)
        self.assertEqual(completed.values("Location"), ["/#crawl"])
        cookies = SimpleCookie()
        for value in completed.values("Set-Cookie"):
            cookies.load(value)
        opaque = cookies[COOKIE].value
        active_cookie = next(value for value in completed.values("Set-Cookie") if value.startswith(COOKIE + "="))
        for attribute in ["Secure", "HttpOnly", "SameSite=Lax", "Path=/"]:
            self.assertIn(attribute, active_cookie)
        self.assertNotIn("Domain=", active_cookie)
        self.assertGreater(int(cookies[COOKIE]["max-age"]), 0)
        self.assertIsNotNone(self.store.get_session(opaque))
        self.assertEqual(self.hub.redemptions, [("K" * 43, intent["state"], intent["verifier"])])
        self.assertNotIn(opaque.encode(), completed.raw)
        replay = self.request("GET", path, headers={"Cookie": BOOTSTRAP + "=" + token})
        self.assertEqual(replay.values("Location"), ["/?crawlSignIn=expired#crawl"])
        self.assertEqual(len(self.hub.redemptions), 1)
        self.assertEqual(self.request("GET", "/api/crawl/login?returnTo=https://attacker.invalid").status, 400)

    def test_callback_failures_strip_query_credentials_and_return_to_safe_page(self):
        for unavailable, expires_at, store_failure, reason in [
            (False, time.time() - 1, False, "expired"),
            (True, time.time() + 600, False, "unavailable"),
            (False, time.time() + 600, True, "unavailable"),
        ]:
            with self.subTest(reason=reason, store_failure=store_failure):
                self.hub.unavailable = False
                login = self.request("GET", "/api/crawl/login")
                cookies = SimpleCookie(); cookies.load(login.values("Set-Cookie")[0])
                intent = self.hub.intents[-1]
                self.hub.expiry, self.hub.unavailable = expires_at, unavailable
                callback = "/api/crawl/callback?" + urllib.parse.urlencode({
                    "state": intent["state"], "code": "K" * 43})
                fault = patch.object(self.store, "create_session", side_effect=OSError("owned private storage failure")) if store_failure else nullcontext()
                with fault:
                    response = self.request("GET", callback, headers={
                        "Cookie": BOOTSTRAP + "=" + cookies[BOOTSTRAP].value})
                self.assertEqual(response.status, 303)
                self.assertEqual(response.values("Location"), ["/?crawlSignIn=" + reason + "#crawl"])
                self.assertFalse(any(value.startswith(COOKIE + "=") for value in response.values("Set-Cookie")))
                self.assertNotIn(intent["state"].encode(), response.raw)
                self.assert_private(response)

    def test_bad_json_fields_duplicate_keys_and_direct_bearers_do_not_admit(self):
        for body in [b'[]', b'null', b'{bad', b'{"repository":"a/b","repository":"c/d","idempotencyKey":"owned-local-http-request"}',
                     b'{"repository":"octocat/hello-world","idempotencyKey":3}',
                     b'{"repository":"octocat/hello-world","idempotencyKey":"owned-local-http-request","userId":"forged"}']:
            with self.subTest(body=body):
                self.assertEqual(self.request("POST", "/api/crawl/jobs", session=self.a, body=body).status, 400)
        self.assertEqual(self.submit(headers={"Authorization": "Bearer owned-not-a-credential"}).status, 400)
        self.assert_no_admission()
        self.assertEqual(self.resolve_calls, [])

    def test_duplicate_security_headers_and_ambiguous_cookie_are_rejected(self):
        body = json.dumps({"repository": REPO, "idempotencyKey": KEY}).encode()
        response = self.raw(self.raw_credentials() + [("Content-Length", len(body)), ("Origin", ORIGIN)], body)
        self.assertEqual(response.status, 403)
        for extra, status in [([("X-CSRF-Token", self.a["csrf_token"])], 403),
                              ([("Cookie", COOKIE + "=" + self.a["token"])], 401)]:
            response = self.raw(self.raw_credentials() + [("Content-Length", 2)] + extra, b"{}", path="/api/crawl/logout")
            self.assertEqual(response.status, status)
        self.assert_no_admission()

    def test_ambiguous_or_oversized_http_framing_has_no_effect_and_complete_reply(self):
        body = b'{}'
        cases = [([("Content-Length", 2), ("Transfer-Encoding", "chunked")], body, 400),
                 ([("Content-Length", 2), ("Content-Length", 2)], body, 400),
                 ([("Transfer-Encoding", "chunked"), ("Transfer-Encoding", "chunked")], b'0\r\n\r\n', 400),
                 ([("Transfer-Encoding", "chunked")], b'2;x=y\r\n{}\r\n0\r\n\r\n', 400),
                 ([("Transfer-Encoding", "chunked")], b'0\r\nX-Trailer: value\r\n\r\n', 400),
                 ([("Content-Length", 5)], b'{}', 400),
                 ([("Content-Length", 4097)], b'x' * 4097, 413),
                 ([("Transfer-Encoding", "chunked")], b'1001\r\n' + b'x' * 4097 + b'\r\n0\r\n\r\n', 413)]
        for framing, payload, status in cases:
            with self.subTest(framing=framing, payload=payload[:20]):
                response = self.raw(self.raw_credentials() + framing, payload)
                self.assertEqual(response.status, status)
                self.assert_private(response)
                self.assert_no_admission()
        self.assertEqual(self.resolve_calls, [])

    def test_bounded_chunked_json_is_admitted_once(self):
        body = json.dumps({"repository": REPO, "idempotencyKey": KEY}).encode()
        first, second = body[:15], body[15:]
        chunks = b''.join(f"{len(part):x}\r\n".encode() + part + b'\r\n' for part in [first, second]) + b'0\r\n\r\n'
        response = self.raw(self.raw_credentials() + [("Transfer-Encoding", "chunked")], chunks)
        self.assertEqual(response.status, 202)
        self.assertEqual(response.body["job"]["repository"], REPO)
        self.assertEqual(len(self.store.list_jobs(PUBLIC_OWNER)), 1)

    def test_routes_do_not_fallback_to_native_or_accept_alternate_selectors(self):
        for path in ["/truss", "/api/crawl/%6aobs", "/api/crawl/jobs/../session", "/api/crawl/unknown"]:
            with self.subTest(path=path):
                self.assertEqual(self.request("GET", path, session=self.a).status, 404)
        self.assertEqual(self.request("GET", "/api/crawl/jobs?userId=forged", session=self.a).status, 400)
        response = self.request("OPTIONS", "/api/crawl/jobs")
        self.assertEqual(response.status, 405)
        self.assertEqual(response.values("Access-Control-Allow-Origin"), [])


if __name__ == "__main__":
    unittest.main()
