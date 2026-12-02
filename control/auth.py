"""Audience-specific Koa handoff. Native Koa bearer credentials stay on Koa."""
import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
import stat
import time
import urllib.error
import urllib.parse
import urllib.request

PROTOCOL = 'koa-code-crawl-v1'
WORKLOAD_USER_AGENT = 'CodeCrawl/1.0 (+https://code.koa.coach)'
CENTRAL_REJECTION = {'error': 'Code Crawl sign-in unavailable'}
CLIENTS = {'https://code.koa.coach': 'code-crawl', 'https://code-preview.koa.coach': 'code-crawl-preview'}
OPAQUE = re.compile(r'[A-Za-z0-9_-]{43}')
USER = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')


class AuthError(Exception):
    def __init__(self, message='Please sign in to crawl a repository.', status=401):
        super().__init__(message)
        self.message, self.status = message, status


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_secret(path):
    path = Path(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
        raise ValueError('The workload key must be a private regular file')
    raw = path.read_text()
    encoded = raw[:-1] if raw.endswith('\n') else raw
    if not OPAQUE.fullmatch(encoded):
        raise ValueError('The workload key must contain 32 base64url-encoded bytes')
    key = base64.urlsafe_b64decode(encoded + '=')
    if len(key) != 32 or base64.urlsafe_b64encode(key).decode().rstrip('=') != encoded:
        raise ValueError('The workload key has invalid encoding')
    return key


def challenge(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')


def identity(value):
    try:
        user, expiry = value['user'], value['expiresAt']
        if not isinstance(user, dict) or not USER.fullmatch(user.get('id', '')) or user['id'] == '00000000-0000-0000-0000-000000000000':
            raise ValueError()
        if not isinstance(expiry, str) or len(expiry) > 40:
            raise ValueError()
        date = datetime.fromisoformat(expiry.replace('Z', '+00:00'))
        if date.tzinfo is None:
            raise ValueError()
        expires_at = date.astimezone(timezone.utc).timestamp()
        name = user.get('name') or ''
        if not isinstance(name, str) or any(ord(c) < 32 for c in name):
            raise ValueError()
        return {'user_id': user['id'], 'name': name[:100], 'expires_at': expires_at}
    except (TypeError, KeyError, ValueError, OverflowError):
        raise AuthError('Koa sign-in could not be verified.', 503) from None


class HubAuth:
    def __init__(self, config, *, opener=None, clock=time.time):
        self.origin = config['publicOrigin']
        if CLIENTS.get(self.origin) != config['clientId'] or config.get('centralOrigin') != 'https://koa.coach':
            raise ValueError('The Koa issuer, client and callback must match their registered origins')
        self.client = config['clientId']
        self.central = config['centralOrigin']
        self.callback = self.origin + '/api/crawl/callback'
        self.key = read_secret(config['secretFile'])
        self.opener = opener or urllib.request.build_opener(NoRedirect())
        self.clock = clock

    def authorize_url(self, intent):
        fields = {'protocol': PROTOCOL, 'client_id': self.client, 'redirect_uri': self.callback,
                  'state': intent['state'], 'code_challenge': challenge(intent['verifier']), 'code_challenge_method': 'S256'}
        return self.central + '/code-crawl/authorize#' + urllib.parse.urlencode(fields)

    def _post(self, path, fields):
        body = json.dumps(fields, separators=(',', ':'), ensure_ascii=True).encode()
        stamp, nonce = str(int(self.clock())), secrets.token_urlsafe(32)
        signing = '\n'.join(('POST', path, stamp, nonce, hashlib.sha256(body).hexdigest())).encode()
        request = urllib.request.Request(self.central + path, body, method='POST', headers={
            'Content-Type': 'application/json', 'Accept': 'application/json',
            'User-Agent': WORKLOAD_USER_AGENT,
            'X-Code-Crawl-Timestamp': stamp, 'X-Code-Crawl-Nonce': nonce,
            'X-Code-Crawl-Signature': hmac.new(self.key, signing, hashlib.sha256).hexdigest(),
        })
        try:
            with self.opener.open(request, timeout=8) as response:
                raw = response.read(8193)
                if response.status != 200 or len(raw) > 8192 or response.headers.get_content_type() != 'application/json':
                    raise AuthError('Koa sign-in is temporarily unavailable.', 503)
                value = json.loads(raw)
                if not isinstance(value, dict):
                    raise ValueError()
                return value
        except urllib.error.HTTPError as error:
            # Edge failures can also be JSON and must not revoke a valid local
            # session. Only the issuer's fixed rejection envelope means expiry.
            rejected = False
            try:
                raw = error.read(8193)
                rejected = (error.code in (400, 401, 403, 404, 410)
                            and error.headers.get_content_type() == 'application/json'
                            and len(raw) <= 8192
                            and json.loads(raw, object_pairs_hook=tuple) == tuple(CENTRAL_REJECTION.items()))
            except (OSError, ValueError, AttributeError, TypeError):
                pass
            finally:
                error.close()
            if rejected:
                raise AuthError('Your Koa session has expired. Please sign in again.') from None
            raise AuthError('Koa sign-in is temporarily unavailable. Please try again shortly.', 503) from None
        except (OSError, ValueError, TimeoutError):
            raise AuthError('Koa sign-in is temporarily unavailable. Please try again shortly.', 503) from None

    def redeem(self, code, state, verifier):
        if not all(isinstance(value, str) and OPAQUE.fullmatch(value) for value in (code, state, verifier)):
            raise AuthError('This sign-in link has expired. Please start sign-in again.')
        value = self._post('/code-crawl/redeem', {'protocol': PROTOCOL, 'client_id': self.client,
            'redirect_uri': self.callback, 'code': code, 'code_verifier': verifier, 'state': state})
        result = identity(value)
        binding = value.get('binding')
        if not isinstance(binding, str) or not OPAQUE.fullmatch(binding):
            raise AuthError('Koa sign-in could not be verified.', 503)
        result['binding'] = binding
        return result

    def validate(self, saved):
        result = identity(self._post('/code-crawl/session/validate', {
            'protocol': PROTOCOL, 'client_id': self.client, 'binding': saved['binding']}))
        if result['user_id'] != saved['user_id'] or result['expires_at'] <= self.clock():
            raise AuthError('Your Koa session has expired. Please sign in again.')
        return result


class GuestAuth:
    """Standalone mode has no dependency on a hosted identity issuer."""
    def _unavailable(self, *args):
        raise AuthError("This installation uses guest access. Account sign-in is not configured.", 503)
    authorize_url = _unavailable
    redeem = _unavailable
    validate = _unavailable
