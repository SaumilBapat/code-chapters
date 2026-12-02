#!/usr/bin/env python3
"""Run a standalone native reader, guest API and durable crawl worker."""
import argparse
import http.client
import ipaddress
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import signal
import ssl
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from control.server import ControlServer, CrawlApplication
from control.worker import Worker
from control.http_limits import BoundedHTTPServer
from deploy.publication_lock import current_release

MAX_BODY = 4096
MAX_RESPONSE = 64 * 1024 * 1024
HOP = {'connection', 'transfer-encoding', 'keep-alive', 'proxy-authenticate',
       'proxy-authorization', 'te', 'trailer', 'upgrade'}
IDENTITY_HEADERS = {'cf-connecting-ip', 'x-forwarded-for', 'x-real-ip', 'forwarded', 'x-repo-client-ip'}


class FrontHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *_args):
        pass

    def dispatch(self):
        self.close_connection = True
        if self.command not in ('GET', 'HEAD', 'POST'):
            self.send_error(405); return
        lengths = self.headers.get_all('Content-Length', [])
        if self.headers.get_all('Transfer-Encoding') or len(lengths) > 1:
            self.send_error(400); return
        try:
            length = int(lengths[0]) if lengths else 0
            if not 0 <= length <= MAX_BODY: raise ValueError()
        except ValueError:
            self.send_error(413); return
        if self.command in ('GET', 'HEAD') and length:
            self.send_error(400); return
        body = self.rfile.read(length) if length else None
        if body is not None and len(body) != length:
            self.send_error(400); return
        control = self.path == '/api/crawl' or self.path.startswith('/api/crawl/')
        port = self.server.control_port if control else self.server.reader_port
        connection = http.client.HTTPConnection('127.0.0.1', port, timeout=30)
        address = self.client_address[0]
        if self.server.proxy_address_header:
            values = self.headers.get_all(self.server.proxy_address_header, [])
            try:
                if len(values) != 1: raise ValueError()
                address = str(ipaddress.ip_address(values[0]))
            except ValueError:
                self.send_error(400, 'Expected one verified proxy address.'); return
        headers = {key: value for key, value in self.headers.items()
                   if key.lower() not in HOP | IDENTITY_HEADERS}
        headers['X-Repo-Client-IP'] = address
        try:
            connection.request(self.command, self.path, body=body, headers=headers)
            reply = connection.getresponse()
            payload = reply.read(MAX_RESPONSE + 1)
            if len(payload) > MAX_RESPONSE: raise ValueError('response too large')
            self.send_response(reply.status)
            for key, value in reply.getheaders():
                if key.lower() not in HOP | {'content-length', 'server', 'date'}:
                    self.send_header(key, value)
            # HEAD must retain the representation length, even with no body.
            size = reply.getheader('Content-Length') if self.command == 'HEAD' else str(len(payload))
            self.send_header('Content-Length', size or '0')
            self.send_header('Connection', 'close')
            self.end_headers()
            if self.command != 'HEAD': self.wfile.write(payload)
        except (OSError, ValueError, http.client.HTTPException):
            self.send_error(503, 'The local reader is starting or restarting.')
        finally:
            connection.close()

    do_GET = dispatch
    do_HEAD = dispatch
    do_POST = dispatch


class NativeReader:
    def __init__(self, config):
        self.config = config
        self.child = None
        self.active = None
        self.stop = threading.Event()

    def run(self):
        while not self.stop.is_set():
            selected = current_release(self.config['deployRoot'], 'current')
            if selected != self.active or self.child is None or self.child.poll() is not None:
                self.retire()
                env = dict(os.environ, CODE_CRAWL_LIVE_BOOK_ROOT=self.config['liveBooksRoot'])
                self.child = subprocess.Popen([
                    str(selected/'bin/code-crawl-service'), str(self.config['publicationPort']),
                    str(selected), str(selected/'source')], env=env)
                self.active = selected
            self.stop.wait(0.2)
        self.retire()

    def retire(self):
        if self.child is not None and self.child.poll() is None:
            self.child.terminate()
            try: self.child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.child.kill(); self.child.wait()


def configuration(state, origin, write_books=False):
    state = state.resolve()
    for directory in ['receipts', 'work', 'book-work', 'live-books/current']:
        (state/directory).mkdir(parents=True, exist_ok=True, mode=0o700)
    return {
        'publicOrigin': origin, 'guestOnly': True, 'allowLoopbackHttp': True,
        'bookGenerationEnabled': write_books, 'trustedClientIpHeader': 'X-Repo-Client-IP',
        'database': str(state/'control.sqlite3'), 'projectRoot': str(ROOT),
        'deployRoot': str(state), 'channel': 'current', 'publicationPort': 4060,
        'port': 4063, 'workerRoot': str(state/'work'),
        'bookWorkerRoot': str(state/'book-work'), 'liveBooksRoot': str(state/'live-books/current'),
        'bookEnabledAt': time.time() if write_books else None, 'runtimeBinary': str(ROOT/'.local/bin/code-crawl-truss-runtime'),
        'hierarchyBinary': str(ROOT/'.local/bin/code-crawl-truss-hierarchy'),
        'limits': {'minFreeDiskBytes': 512*1024*1024, 'maxWorkBytes': 512*1024*1024},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', type=Path, default=ROOT/'.state')
    parser.add_argument('--port', type=int, default=8080)
    parser.add_argument('--origin', help='External HTTPS origin when using a reverse proxy')
    parser.add_argument('--tls-cert', type=Path)
    parser.add_argument('--tls-key', type=Path)
    parser.add_argument('--proxy-address-header', choices=['X-Real-IP'], help='Trust one address that your loopback HTTPS proxy overwrites; see self-hosting docs')
    parser.add_argument('--write-books', action='store_true', help='Enable optional paid provider calls using your own credentials')
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535: parser.error('Choose an unprivileged port.')
    if bool(args.tls_cert) != bool(args.tls_key): parser.error('Supply both TLS files.')
    origin = args.origin or ('https' if args.tls_cert else 'http') + '://localhost:' + str(args.port)
    parsed = urlsplit(origin)
    if (parsed.scheme not in ('http', 'https') or parsed.path not in ('', '/')
            or parsed.query or parsed.fragment or parsed.username or not parsed.hostname
            or (parsed.scheme == 'http' and parsed.hostname not in ('localhost', '127.0.0.1'))):
        parser.error('Use HTTPS for an external origin, or HTTP only on loopback.')
    if args.proxy_address_header and (not args.origin or parsed.scheme != 'https'):
        parser.error('A trusted proxy address requires an explicit external HTTPS origin.')
    os.umask(0o077)
    args.state = args.state.resolve()
    # Validate all configuration before binding services or spawning children.
    current_release(args.state, 'current')
    provider_env = None
    if args.write_books:
        from control.book_host import provider_environment
        provider_env = provider_environment()
    context = None
    if args.tls_cert:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(args.tls_cert, args.tls_key)
    config = configuration(args.state, origin.rstrip('/'), args.write_books)
    config_path = args.state/'config.json'
    config_path.write_text(json.dumps(config, indent=2)+'\n')
    app = CrawlApplication(config)
    worker = Worker(config)
    native = NativeReader(config)
    servers, threads = [], []
    author = None
    try:
        control = ControlServer(('127.0.0.1', 4063), app)
        servers.append(control)
        front = BoundedHTTPServer(('127.0.0.1', args.port), FrontHandler)
        servers.append(front)
        front.reader_port, front.control_port = 4060, 4063
        front.proxy_address_header = args.proxy_address_header
        if context:
            front.socket = context.wrap_socket(front.socket, server_side=True, do_handshake_on_connect=False)
        threads = [threading.Thread(target=fn, daemon=True) for fn in
                   [control.serve_forever, worker.run, native.run]]
        for thread in threads: thread.start()
        if provider_env is not None:
            author = subprocess.Popen([sys.executable, '-m', 'control.book_worker', '--config', str(config_path)],
                                      cwd=ROOT, env=provider_env)
        print('Reader: '+origin+' — press Ctrl+C to stop.', flush=True)
        signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
        front.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        worker.stop.set(); native.stop.set()
        if threads and threads[0].is_alive(): control.shutdown()
        for server in servers: server.server_close()
        if author is not None and author.poll() is None:
            author.terminate()
            try: author.wait(timeout=10)
            except subprocess.TimeoutExpired: author.kill(); author.wait()
        for thread in threads: thread.join(timeout=7)
        native.retire()


if __name__ == '__main__': main()
