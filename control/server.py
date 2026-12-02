"""Public job API and account callbacks; repository content stays on native Truss."""
import argparse
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import socket
import threading
import time
import urllib.parse

from .auth import AuthError, GuestAuth, HubAuth, OPAQUE
from .book_worker import book_status, book_worker_ready, published_book_status
from .github import CrawlError, normalize_repository, resolve_public_repository
from .store import MAX_ACTIVE_CRAWLS, PUBLIC_OWNER, Store, StoreError, timestamp
from .engagement import EngagementError, EngagementStore, PREFIX as ENGAGEMENT_PATH, handle as handle_engagement

SESSION = '__Host-code_crawl_session'
BOOTSTRAP = '__Host-code_crawl_bootstrap'
MAX_BODY = 4096
BOOK_STATUS_PATH = '/api/crawl/book-status/'
JOB_ERRORS = {
    'invalid_repository': 'Enter an available public GitHub repository.',
    'repository_unavailable': 'This public GitHub repository could not be found or is no longer available.',
    'github_unavailable': 'GitHub is temporarily unavailable. Please try again later.',
    'github_redirect': 'GitHub returned an unsupported repository redirect.',
    'github_response_limit': 'GitHub repository metadata exceeded the supported limit.',
    'repository_changed': 'The repository changed identity or visibility while it was being crawled.',
    'invalid_commit': 'The repository did not provide a supported source commit.',
    'unsupported_tree': 'This repository contains an unsupported Git tree entry.',
    'unsupported_path': 'This repository contains source paths the public reader cannot yet serve.',
    'source_identity': 'The source did not match the pinned GitHub commit.',
    'resource_limit': 'This repository exceeds the current crawl file, size or memory limits.',
    'job_timeout': 'This repository exceeded the crawl time limit.',
    'process_failed': 'This repository could not be processed within the supported crawl limits.',
    'publication_changed': 'The published repository changed while this crawl was being checked.',
    'publication_verification': 'The new public snapshot could not be verified.',
    'publication_activation': 'The new snapshot could not be activated.',
    'interrupted': 'This crawl was interrupted repeatedly. Please try again.',
    'crawl_failed': 'This crawl could not be completed. Please try again.',
}


class RequestError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def public_job(row):
    code = row['error_code'] if row['error_code'] in JOB_ERRORS else 'crawl_failed'
    return {'id': row['id'], 'repository': row['repository'], 'status': row['status'], 'phase': row['phase'],
            'createdAt': timestamp(row['accepted_at']), 'updatedAt': timestamp(row['updated_at']),
            'resultUrl': row['result_url'],
            'error': {'code': code, 'message': JOB_ERRORS[code]} if row['error_code'] else None}


def cookie(name, value, max_age):
    return f'{name}={value}; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age={max(0, int(max_age))}'


def parse_cookie(headers, name):
    raw = headers.get_all('Cookie', [])
    if len(raw) != 1:
        return ''
    values = [part.strip().partition('=')[2] for part in raw[0].split(';') if part.strip().partition('=')[0] == name]
    return values[0] if len(values) == 1 and OPAQUE.fullmatch(values[0]) else ''


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON key')
        result[key] = value
    return result


class CrawlApplication:
    def __init__(self, config, *, store=None, auth=None, resolver=None, published=None, worker_ready=None):
        self.config = config
        self.origin = config['publicOrigin']
        self.book_enabled_at = config.get('bookEnabledAt')
        self.store = store or Store(config['database'], max_queue=config.get('maxQueue', MAX_ACTIVE_CRAWLS),
                                   book_enabled_at=self.book_enabled_at, book_generation_enabled=config.get('bookGenerationEnabled', True))
        self.auth = auth or (GuestAuth() if config.get('guestOnly', False) else HubAuth(config))
        self.engagement = EngagementStore(self.store.path.with_name('engagement.sqlite3'))
        self.resolve = resolver or resolve_public_repository
        if published is None:
            from .publication import find_published
            published = lambda repository: find_published(config, repository)
        self.published = published
        self.worker_ready = worker_ready or self.store.worker_ready

    def job_view(self, row):
        result = public_job(row)
        if row['status'] == 'ready' and self.config.get('bookGenerationEnabled', True):
            status = book_status(self.store.path, row['id'])
            after_cutoff = self.book_enabled_at is not None and row['accepted_at'] >= self.book_enabled_at
            if status:
                result['bookStatus'] = status
            elif row['user_id'] == PUBLIC_OWNER or after_cutoff:
                result['bookStatus'] = 'queued' if row['commit'] and row['snapshot_sha256'] else 'failed'
        return result

    def repository_book_status(self, key):
        missing = RequestError('repository_missing', 'Repository not found.', 404)
        if not re.fullmatch(r'(?:[0-9a-f]{2}){1,140}', key):
            raise missing
        try:
            repository = bytes.fromhex(key).decode('ascii')
            if normalize_repository(repository) != repository:
                raise missing
        except (CrawlError, UnicodeDecodeError):
            raise missing from None
        published = self.published(repository)
        if not published:
            raise missing
        commit, digest = published.get('sourceCommit'), published.get('snapshotSha256')
        if commit and digest:
            status = published_book_status(self.store.path, repository, commit, digest, self.book_enabled_at)
            if status:
                return {'status': status, 'sourceCommit': commit, 'snapshotSha256': digest}
        return None

    def health(self):
        result = {'ready': True, 'workerReady': self.worker_ready(), 'bookGenerationEnabled': self.config.get('bookGenerationEnabled', True)}
        if self.book_enabled_at is not None:
            result['bookWorkerReady'] = book_worker_ready(self.store.path)
        return result


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'CodeCrawl'
    sys_version = ''

    def setup(self):
        super().setup()
        self.body_expired = threading.Event()
        def expire():
            self.body_expired.set()
            try:
                self.connection.shutdown(socket.SHUT_RD)
            except OSError:
                pass
        self.body_timer = threading.Timer(8, expire)
        self.body_timer.daemon = True
        self.body_timer.start()

    def finish(self):
        self.body_timer.cancel()
        super().finish()

    @property
    def app(self):
        return self.server.app

    def log_message(self, *args):
        # The standard logger includes callback query codes. Operational health
        # and job state are recorded separately; credentials never enter logs.
        pass

    def handle_expect_100(self):
        self._json(417, {'error': {'code': 'expectation_not_supported', 'message': 'Send a bounded JSON request.'}})
        return False

    def _reply(self, status, body=b'', *, headers=(), content_type='application/json; charset=utf-8'):
        self.close_connection = True
        self.send_response(status)
        for key, value in [('Content-Type', content_type), ('Content-Length', str(len(body))),
            ('Cache-Control', 'no-store'), ('Pragma', 'no-cache'), ('Referrer-Policy', 'no-referrer'),
            ('X-Content-Type-Options', 'nosniff'), ('Content-Security-Policy', "default-src 'none'; frame-ancestors 'none'"),
            ('Connection', 'close'), *headers]:
            self.send_header(key, value)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)
        self.wfile.flush()

    def _json(self, status, value, headers=()):
        self._reply(status, json.dumps(value, ensure_ascii=True, separators=(',', ':')).encode(), headers=headers)

    def _redirect(self, location, cookies=()):
        self._reply(303, headers=[('Location', location), *(('Set-Cookie', item) for item in cookies)])

    def _callback_failure(self, status):
        if self.path.partition('?')[0] != '/api/crawl/callback':
            return False
        code = 'unavailable' if status >= 500 else 'expired'
        self._redirect('/?crawlSignIn=' + code + '#crawl', [cookie(BOOTSTRAP, '', 0)])
        return True

    def _body(self):
        if self.headers.get_all('Content-Encoding') or self.headers.get('Content-Type') != 'application/json':
            raise RequestError('invalid_request', 'Send a JSON request.')
        lengths, transfers = self.headers.get_all('Content-Length', []), self.headers.get_all('Transfer-Encoding', [])
        if len(lengths) > 1 or len(transfers) > 1 or lengths and transfers:
            raise RequestError('invalid_request', 'The request framing is invalid.')
        if transfers:
            if transfers != ['chunked']:
                raise RequestError('invalid_request', 'The request framing is invalid.')
            parts, total = [], 0
            for _ in range(MAX_BODY + 1):
                line = self.rfile.readline(12)
                if not re.fullmatch(rb'[0-9A-Fa-f]{1,4}\r\n', line):
                    raise RequestError('invalid_request', 'The request framing is invalid.')
                length = int(line[:-2], 16)
                if total + length > MAX_BODY:
                    raise RequestError('request_too_large', 'The repository request is too large.', 413)
                if length == 0:
                    if self.rfile.readline(3) != b'\r\n':
                        raise RequestError('invalid_request', 'Request trailers are unsupported.')
                    raw = b''.join(parts)
                    break
                part = self.rfile.read(length)
                if len(part) != length or self.rfile.read(2) != b'\r\n':
                    raise RequestError('invalid_request', 'The request body is incomplete.')
                total += length
                parts.append(part)
            else:
                raise RequestError('invalid_request', 'The request framing is invalid.')
        else:
            if len(lengths) != 1 or not re.fullmatch(r'[1-9][0-9]{0,4}', lengths[0]):
                raise RequestError('invalid_request', 'A bounded request body is required.')
            length = int(lengths[0])
            if length > MAX_BODY:
                raise RequestError('request_too_large', 'The repository request is too large.', 413)
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise RequestError('invalid_request', 'The request body is incomplete.')
        try:
            value = json.loads(raw, object_pairs_hook=unique_object)
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except (ValueError, UnicodeError):
            raise RequestError('invalid_request', 'The repository request is invalid.') from None

    def _session(self, *, required=True, mutate=False):
        token = parse_cookie(self.headers, SESSION)
        saved = self.app.store.get_session(token)
        if not saved:
            if required:
                raise AuthError()
            return None
        if mutate:
            origins = self.headers.get_all('Origin', [])
            csrf = self.headers.get_all('X-CSRF-Token', [])
            if origins != [self.app.origin] or len(csrf) != 1 or not hmac.compare_digest(csrf[0], saved['csrf_token']):
                raise RequestError('request_origin', 'This action must start from Code Crawl.', 403)
        try:
            user = self.app.auth.validate(saved)
        except AuthError as error:
            if error.status == 401:
                self.app.store.delete_session(token)
            raise
        return {**saved, **user, 'token': token}

    def _session_payload(self, saved):
        return {'authenticated': True, 'user': {'name': saved['name']}, 'csrfToken': saved['csrf_token'],
                'jobs': [self.app.job_view(row) for row in self.app.store.list_jobs(saved['user_id'])]}

    def _get(self, path, query):
        if path == '/api/crawl/healthz':
            self._json(200, self.app.health())
        elif path == '/api/crawl/login':
            if query:
                raise RequestError('invalid_request', 'Start sign-in from Code Crawl.')
            intent = self.app.store.create_intent()
            self._redirect(self.app.auth.authorize_url(intent), [cookie(BOOTSTRAP, intent['token'], 300)])
        elif path == '/api/crawl/callback':
            fields = urllib.parse.parse_qs(query, keep_blank_values=True)
            if set(fields) != {'state', 'code'} or any(len(value) != 1 or not OPAQUE.fullmatch(value[0]) for value in fields.values()):
                raise AuthError('This sign-in link has expired. Please start sign-in again.')
            token = parse_cookie(self.headers, BOOTSTRAP)
            intent = self.app.store.consume_intent(token, fields['state'][0]) if token else None
            if not intent:
                raise AuthError('This sign-in link has expired. Please start sign-in again.')
            identity = self.app.auth.redeem(fields['code'][0], fields['state'][0], intent['verifier'])
            saved = self.app.store.create_session(identity['user_id'], identity['name'], identity['binding'], identity['expires_at'])
            self._redirect('/#crawl', [cookie(BOOTSTRAP, '', 0), cookie(SESSION, saved['token'], saved['expires_at'] - time.time())])
        elif query:
            raise RequestError('invalid_request', 'This API does not accept query selectors.')
        elif path == '/api/crawl/session':
            saved = self._session(required=False)
            self._json(200, self._session_payload(saved) if saved else {'authenticated': False, 'signInUrl': '/api/crawl/login'})
        elif path == '/api/crawl/jobs':
            saved = self._session()
            self._json(200, {'jobs': [self.app.job_view(row) for row in self.app.store.list_jobs(saved['user_id'])]})
        elif re.fullmatch(r'/api/crawl/jobs/j_[0-9a-f]{32}', path):
            job = self.app.store.get_job(path.rsplit('/', 1)[1])
            if not job:
                raise RequestError('job_missing', 'Crawl not found.', 404)
            self._json(200, {'job': self.app.job_view(job)})
        elif path.startswith(BOOK_STATUS_PATH):
            status = self.app.repository_book_status(path.removeprefix(BOOK_STATUS_PATH))
            if status:
                self._json(200, status)
            else:
                self._reply(204)
        else:
            raise RequestError('not_found', 'This crawl API route does not exist.', 404)

    def _post(self, path, query):
        value = self._body()
        self.body_timer.cancel()
        if query or self.headers.get('Authorization'):
            raise RequestError('invalid_request', 'This request is invalid.')
        if path not in ('/api/crawl/jobs', '/api/crawl/logout'):
            raise RequestError('not_found', 'This crawl API route does not exist.', 404)
        if path == '/api/crawl/logout':
            saved = self._session(mutate=True)
            if value:
                raise RequestError('invalid_request', 'This request is invalid.')
            self.app.store.delete_session(saved['token'])
            self._json(200, {'authenticated': False}, [('Set-Cookie', cookie(SESSION, '', 0))])
            return
        if self.headers.get_all('Origin', []) != [self.app.origin]:
            raise RequestError('request_origin', 'Send crawl requests from Code Crawl.', 403)
        if set(value) != {'repository', 'idempotencyKey'} or not isinstance(value['repository'], str) or not isinstance(value['idempotencyKey'], str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}', value['idempotencyKey']):
            raise RequestError('invalid_request', 'Enter a public GitHub repository and try again.')
        repository = normalize_repository(value['repository'])
        key = value['idempotencyKey']
        replay = self.app.store.reuse_public_job(key, repository)
        if replay:
            self._json(202, {'job': self.app.job_view(replay), 'replayed': True})
            return
        existing = self.app.published(repository)
        if existing:
            self._json(200, {'existing': True, 'resultUrl': existing['resultUrl'], 'repository': existing['repository']})
            return
        replay = self.app.store.reuse_public_job(key, repository, require_slot=True)
        if replay:
            self._json(202, {'job': self.app.job_view(replay), 'replayed': True})
            return
        if not self.app.worker_ready():
            raise RequestError('worker_unavailable', 'The crawler is temporarily unavailable. Please try again.', 503)
        metadata = self.app.resolve(repository)
        if metadata.get('visibility') != 'public':
            raise CrawlError('repository_unavailable', 'Only available public GitHub repositories can be crawled.')
        if metadata['repository'] != repository:
            raise RequestError('repository_moved', 'This repository has moved. Enter its current GitHub repository name.')
        job, created = self.app.store.admit_job(PUBLIC_OWNER, repository, metadata['github_id'], key)
        self._json(202, {'job': self.app.job_view(job), 'replayed': not created})

    def _dispatch(self):
        try:
            if self.body_expired.is_set():
                raise RequestError('request_timeout', 'The request timed out. Please try again.', 408)
            if len(self.path) > 2048 or sum(len(key) + len(value) for key, value in self.headers.items()) > 16384:
                raise RequestError('request_too_large', 'The request is too large.', 413)
            target = urllib.parse.urlsplit(self.path)
            if target.scheme or target.netloc or target.fragment or '%' in target.path or not target.path.startswith('/api/crawl/'):
                raise RequestError('not_found', 'This crawl API route does not exist.', 404)
            if target.path == ENGAGEMENT_PATH or target.path.startswith(ENGAGEMENT_PATH + '/'):
                if self.command == 'GET':
                    self.body_timer.cancel()
                handle_engagement(self, target.path, target.query)
            elif self.command == 'GET':
                self.body_timer.cancel()
                self._get(target.path, target.query)
            elif self.command == 'POST':
                self._post(target.path, target.query)
            else:
                self.body_timer.cancel()
                self._json(405, {'error': {'code': 'method_not_allowed', 'message': 'This method is not supported.'}}, [('Allow', 'GET, POST')])
        except EngagementError as error:
            self._json(error.status, {'error': {'code': error.code, 'message': error.message}})
        except AuthError as error:
            if not self._callback_failure(error.status):
                self._json(error.status, {'error': {'code': 'unauthenticated' if error.status == 401 else 'auth_unavailable', 'message': error.message}},
                           [('Set-Cookie', cookie(SESSION, '', 0))] if error.status == 401 else [])
        except StoreError as error:
            if self._callback_failure(error.status):
                return
            self._json(error.status, {'error': {'code': error.code, 'message': error.message}})
        except RequestError as error:
            if self._callback_failure(error.status):
                return
            if self.body_expired.is_set():
                self._json(408, {'error': {'code': 'request_timeout', 'message': 'The request timed out. Please try again.'}})
            else:
                self._json(error.status, {'error': {'code': error.code, 'message': error.message}})
        except CrawlError as error:
            code = error.code if error.code in JOB_ERRORS else 'repository_unavailable'
            self._json(503 if code == 'github_unavailable' else 400, {'error': {'code': code, 'message': JOB_ERRORS[code]}})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (TimeoutError, socket.timeout):
            self._json(408, {'error': {'code': 'request_timeout', 'message': 'The request timed out. Please try again.'}})
        except Exception:
            if not self._callback_failure(503):
                self._json(503, {'error': {'code': 'service_unavailable', 'message': 'The crawler is temporarily unavailable. Please try again shortly.'}})
        finally:
            self.body_timer.cancel()

    do_GET = _dispatch
    do_POST = _dispatch
    do_HEAD = _dispatch
    do_OPTIONS = _dispatch
    do_PUT = _dispatch
    do_DELETE = _dispatch


class ControlServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32

    def __init__(self, address, app):
        self.app, self.slots = app, threading.BoundedSemaphore(32)
        super().__init__(address, Handler)

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(8)
        return connection, address

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            try:
                body = b'{"error":{"code":"busy","message":"Please try again shortly."}}'
                request.sendall(b'HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json\r\nCache-Control: no-store\r\nConnection: close\r\nContent-Length: ' + str(len(body)).encode() + b'\r\n\r\n' + body)
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', required=True, type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    config = json.loads(args.config.read_text())
    if config['port'] not in (4063, 4064):
        raise ValueError('The control service must use its dedicated loopback port')
    app = CrawlApplication(config)
    ControlServer(('127.0.0.1', config['port']), app).serve_forever(poll_interval=0.5)


if __name__ == '__main__':
    main()
