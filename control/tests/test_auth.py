"""Wire-contract tests of Code Crawl's fixed central-auth client; no network."""
import base64
from datetime import datetime, timezone
from email.message import Message
import hashlib
import hmac
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from control.auth import AuthError, HubAuth, identity, read_secret


USER = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
NOW = 1796100000
OPAQUE = "A" * 43


def expiry(seconds=600):
    return datetime.fromtimestamp(NOW + seconds, timezone.utc).isoformat()


def response_identity(**overrides):
    return {"user": {"id": USER, "name": "Owned QA"},
            "expiresAt": expiry(), "binding": "B" * 43, **overrides}


class Response:
    def __init__(self, value=None, *, body=None, status=200, content_type="application/json"):
        self.body = json.dumps(value).encode() if body is None else body
        self.status = status
        self.headers = Message()
        self.headers["Content-Type"] = content_type
        self.read_limits = []

    def read(self, limit):
        self.read_limits.append(limit)
        return self.body[:limit]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass


class ErrorBody(io.BytesIO):
    def __init__(self, body):
        super().__init__(body)
        self.read_limits = []

    def read(self, limit=-1):
        self.read_limits.append(limit)
        return super().read(limit)


def upstream_error(status, body=b'{"error":"Code Crawl sign-in unavailable"}',
                   content_type="application/json"):
    headers = Message()
    if content_type is not None:
        headers["Content-Type"] = content_type
    stream = ErrorBody(body)
    error = urllib.error.HTTPError("https://koa.coach/code-crawl/session/validate",
                                  status, "private upstream details must not escape", headers, stream)
    return error, stream


class Opener:
    def __init__(self):
        self.response = Response(response_identity())
        self.error = None
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        if self.error is not None:
            raise self.error
        return self.response


class HubAuthContractTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="code-crawl-auth-qa-")
        self.addCleanup(self.directory.cleanup)
        self.key = bytes(range(32))
        self.secret = Path(self.directory.name) / "workload.key"
        self.encoded = base64.urlsafe_b64encode(self.key).decode().rstrip("=")
        self.secret.write_text(self.encoded + "\n")
        self.secret.chmod(0o600)
        self.config = {"publicOrigin": "https://code-preview.koa.coach",
                       "clientId": "code-crawl-preview", "centralOrigin": "https://koa.coach",
                       "secretFile": str(self.secret)}
        self.opener = Opener()
        self.auth = HubAuth(self.config, opener=self.opener, clock=lambda: NOW)

    def saved(self):
        return {"user_id": USER, "binding": "B" * 43,
                "native_bearer_do_not_send": "owned-fixture-not-a-credential"}

    def assert_auth_error(self, action, status):
        with self.assertRaises(AuthError) as error:
            action()
        self.assertEqual(error.exception.status, status)

    def test_only_registered_origin_client_issuer_combinations_are_accepted(self):
        for patch in [{"publicOrigin": "https://attacker.invalid"},
                      {"centralOrigin": "http://koa.coach"},
                      {"centralOrigin": "https://koa.coach.attacker.invalid"},
                      {"clientId": "code-crawl"},
                      {"publicOrigin": "https://code-preview.koa.coach/"}]:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                HubAuth({**self.config, **patch}, opener=self.opener)
        production = HubAuth({**self.config, "publicOrigin": "https://code.koa.coach",
                              "clientId": "code-crawl"}, opener=self.opener)
        self.assertEqual(production.callback, "https://code.koa.coach/api/crawl/callback")
        self.assertEqual(self.opener.requests, [])

    def test_workload_secret_requires_private_regular_canonical_key_material(self):
        self.assertEqual(read_secret(self.secret), self.key)
        self.secret.chmod(0o644)
        with self.assertRaises(ValueError):
            read_secret(self.secret)
        self.secret.chmod(0o600)
        link = self.secret.with_name("linked.key")
        link.symlink_to(self.secret)
        with self.assertRaises(ValueError):
            read_secret(link)
        for invalid in [self.encoded + "=", "A" * 42, "A" * 44,
                        self.encoded[:-1] + "x", "!" * 43]:
            self.secret.write_text(invalid)
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                read_secret(self.secret)

    def test_authorization_sends_only_challenge_in_pinned_fragment(self):
        intent = {"state": "S" * 43, "verifier": "V" * 43}
        url = urllib.parse.urlsplit(self.auth.authorize_url(intent))
        self.assertEqual((url.scheme, url.netloc, url.path, url.query),
                         ("https", "koa.coach", "/code-crawl/authorize", ""))
        fields = dict(urllib.parse.parse_qsl(url.fragment))
        expected = base64.urlsafe_b64encode(hashlib.sha256(intent["verifier"].encode()).digest()).decode().rstrip("=")
        self.assertEqual(fields, {"protocol": "koa-code-crawl-v1", "client_id": "code-crawl-preview",
            "redirect_uri": "https://code-preview.koa.coach/api/crawl/callback", "state": intent["state"],
            "code_challenge": expected, "code_challenge_method": "S256"})
        self.assertNotIn(intent["verifier"], url.fragment)
        self.assertEqual(self.opener.requests, [])

    def assert_signed_request(self, request, expected_path, expected_fields):
        self.assertEqual(request.full_url, "https://koa.coach" + expected_path)
        self.assertEqual(request.method, "POST")
        self.assertEqual(json.loads(request.data), expected_fields)
        headers = {name.lower(): value for name, value in request.header_items()}
        stamp, nonce = headers["x-code-crawl-timestamp"], headers["x-code-crawl-nonce"]
        self.assertEqual(stamp, str(NOW))
        self.assertRegex(nonce, r"^[A-Za-z0-9_-]{43}$")
        signed = "\n".join(["POST", expected_path, stamp, nonce,
                              hashlib.sha256(request.data).hexdigest()]).encode()
        self.assertEqual(headers["x-code-crawl-signature"], hmac.new(self.key, signed, hashlib.sha256).hexdigest())
        self.assertEqual(headers["user-agent"], "CodeCrawl/1.0 (+https://code.koa.coach)")
        self.assertNotIn("authorization", headers)
        self.assertNotIn("cookie", headers)
        self.assertNotIn(self.saved()["native_bearer_do_not_send"].encode(), request.data)

    def test_redeem_and_validation_sign_exact_bodies_and_different_endpoint_paths(self):
        redeemed = self.auth.redeem("C" * 43, "S" * 43, "V" * 43)
        self.assertEqual(redeemed["user_id"], USER)
        self.assertEqual(redeemed["binding"], "B" * 43)
        first, timeout = self.opener.requests[-1]
        self.assertEqual(timeout, 8)
        self.assert_signed_request(first, "/code-crawl/redeem", {"protocol": "koa-code-crawl-v1",
            "client_id": "code-crawl-preview", "redirect_uri": self.auth.callback,
            "code": "C" * 43, "state": "S" * 43, "code_verifier": "V" * 43})
        self.assertEqual(self.auth.validate(self.saved())["user_id"], USER)
        second, _ = self.opener.requests[-1]
        self.assert_signed_request(second, "/code-crawl/session/validate", {
            "protocol": "koa-code-crawl-v1", "client_id": "code-crawl-preview", "binding": "B" * 43})
        self.assertNotEqual(first.get_header("X-code-crawl-nonce"), second.get_header("X-code-crawl-nonce"))
        self.assertTrue(all(limit <= 8193 for limit in self.opener.response.read_limits))

    def test_redeem_rejects_malformed_code_state_verifier_without_network(self):
        for values in [("short", OPAQUE, OPAQUE), (OPAQUE, None, OPAQUE),
                       (OPAQUE, OPAQUE, "V" * 44), (OPAQUE, "!" * 43, OPAQUE)]:
            with self.subTest(values=values):
                self.assert_auth_error(lambda: self.auth.redeem(*values), 401)
        self.assertEqual(self.opener.requests, [])

    def test_identity_rejects_null_invalid_subject_and_unzoned_expiry(self):
        for value in [None, [], {}, {"user": None, "expiresAt": expiry()},
                      response_identity(user={"id": None}),
                      response_identity(user={"id": "auth-row-not-a-user"}),
                      response_identity(user={"id": "00000000-0000-0000-0000-000000000000"}),
                      response_identity(expiresAt="2026-12-01T10:30:00"),
                      response_identity(expiresAt="not-a-date"),
                      response_identity(user={"id": USER, "name": "bad\nname"})]:
            with self.subTest(value=value):
                self.assert_auth_error(lambda: identity(value), 503)
        value = identity(response_identity(user={"id": USER, "name": "Q" * 150}))
        self.assertEqual(value["user_id"], USER)
        self.assertEqual(value["name"], "Q" * 100)

    def test_validation_never_caches_success_and_refuses_revoked_or_changed_identity(self):
        self.auth.validate(self.saved())
        self.opener.error, stream = upstream_error(400)
        self.addCleanup(self.opener.error.close)
        self.assert_auth_error(lambda: self.auth.validate(self.saved()), 401)
        self.assertEqual(stream.read_limits, [8193])
        self.assertTrue(stream.closed)
        self.assertEqual(len(self.opener.requests), 2)
        self.opener.error = None
        for value in [response_identity(user={"id": OTHER, "name": "Other"}),
                      response_identity(expiresAt=expiry(0)), response_identity(expiresAt=expiry(-1))]:
            self.opener.response = Response(value)
            self.assert_auth_error(lambda: self.auth.validate(self.saved()), 401)

    def test_edge_or_malformed_4xx_is_unavailability_without_identity_revocation(self):
        cases = [
            (b"<html>edge denied</html>", "text/html"),
            (b"Forbidden", "text/plain"),
            (b'{"success":false,"errors":[{"code":1010,"message":"edge denied"}]}', "application/json"),
            (b'{"error":"Code Crawl sign-in unavailable"}', None),
            (b'{"error":"Code Crawl sign-in unavailable"}', "text/plain"),
            (b"", "application/json"),
            (b"{malformed", "application/json"),
            (b"null", "application/json"),
            (b"[]", "application/json"),
            (b'{"error":"other"}', "application/json"),
            (b'{"error":"Code Crawl sign-in unavailable","error":"Code Crawl sign-in unavailable"}', "application/json"),
            (b'{"error":{"message":"Code Crawl sign-in unavailable"}}', "application/json"),
            (b'{"error":"Code Crawl sign-in unavailable","edge":true}', "application/json"),
            (b'{"error":"Code Crawl sign-in unavailable"}' + b" " * 8192, "application/json"),
        ]
        for index, (body, content_type) in enumerate(cases):
            with self.subTest(case=index):
                self.opener.error, stream = upstream_error(403, body, content_type)
                self.addCleanup(self.opener.error.close)
                before = len(self.opener.requests)
                self.assert_auth_error(lambda: self.auth.validate(self.saved()), 503)
                self.assertEqual(len(self.opener.requests), before + 1)
                self.assertEqual(stream.read_limits, [8193])
                self.assertTrue(stream.closed)
                request, _ = self.opener.requests[-1]
                self.assert_signed_request(request, "/code-crawl/session/validate", {
                    "protocol": "koa-code-crawl-v1", "client_id": "code-crawl-preview", "binding": "B" * 43})


    def test_upstream_failures_are_closed_bounded_and_do_not_fallback(self):
        for status, expected in [(400, 401), (401, 401), (403, 401), (404, 401), (410, 401),
                                 (302, 503), (429, 503), (500, 503)]:
            self.opener.error, stream = upstream_error(status)
            self.addCleanup(self.opener.error.close)
            before = len(self.opener.requests)
            with self.subTest(status=status):
                self.assert_auth_error(lambda: self.auth.validate(self.saved()), expected)
                self.assertEqual(len(self.opener.requests), before + 1)
                self.assertEqual(stream.read_limits, [8193])
                self.assertTrue(stream.closed)
        for error in [TimeoutError("private transport details"), OSError("private transport details")]:
            self.opener.error = error
            self.assert_auth_error(lambda: self.auth.validate(self.saved()), 503)
        self.opener.error = None
        for response in [Response(body=b"null"), Response(body=b"[]"), Response(body=b"{bad"),
                         Response(body=b"x" * 8193), Response(response_identity(), content_type="text/html"),
                         Response(response_identity(), status=201)]:
            self.opener.response = response
            self.assert_auth_error(lambda: self.auth.validate(self.saved()), 503)
        for invalid in [None, "short", "!" * 43]:
            self.opener.response = Response(response_identity(binding=invalid))
            self.assert_auth_error(lambda: self.auth.redeem(OPAQUE, OPAQUE, OPAQUE), 503)


if __name__ == "__main__":
    unittest.main()
