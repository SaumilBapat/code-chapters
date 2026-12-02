"""A loopback Git transport that forwards only anonymous requests to one public repo.

Git/libcurl may consult a user's netrc even with credential helpers disabled.
The loopback bridge strips all identity headers, uses urllib without netrc or
environment proxies, and fixes the upstream host/repository before Git starts.
"""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
import re
import threading
import urllib.error
import urllib.request
from .http_limits import BoundedHTTPServer


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        return None


@contextmanager
def anonymous_transport(repository, max_bytes, timeout):
    if not re.fullmatch(r'https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\.git', repository):
        raise ValueError('Expected one fixed public GitHub repository URL.')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args): pass

        def transfer(self):
            expected = {'GET':'/repository.git/info/refs?service=git-upload-pack',
                        'POST':'/repository.git/git-upload-pack'}
            self.close_connection = True
            if self.path != expected.get(self.command):
                self.send_error(404); return
            lengths = self.headers.get_all('Content-Length', [])
            if len(lengths) > 1 or self.headers.get('Transfer-Encoding'):
                self.send_error(400); return
            try:
                length = int(lengths[0]) if lengths else 0
                if not 0 <= length <= 1024*1024: raise ValueError()
            except ValueError:
                self.send_error(413); return
            body = self.rfile.read(length) if length else None
            if body is not None and len(body) != length:
                self.send_error(400); return
            headers = {'User-Agent':'git/2.40', 'Accept':'*/*'}
            # Never copy Authorization, Cookie, proxy headers, or client user info.
            if self.command == 'POST': headers['Content-Type'] = 'application/x-git-upload-pack-request'
            protocol = self.headers.get('Git-Protocol')
            if protocol in ('version=1', 'version=2'): headers['Git-Protocol'] = protocol
            suffix = self.path[len('/repository.git'):]
            request = urllib.request.Request(repository+suffix, body, headers, method=self.command)
            try:
                with opener.open(request, timeout=timeout) as reply:
                    content = reply.read(max_bytes+1)
                    if len(content) > max_bytes: raise ValueError('Git response exceeds the acquisition limit.')
                    content_type = reply.headers.get_content_type()
                    wanted = 'application/x-git-upload-pack-advertisement' if self.command == 'GET' else 'application/x-git-upload-pack-result'
                    if content_type != wanted: raise ValueError('Unexpected Git response type.')
                self.send_response(200)
                self.send_header('Content-Type', wanted)
                self.send_header('Content-Length', str(len(content)))
                self.send_header('Connection', 'close')
                self.end_headers(); self.wfile.write(content)
            except (OSError, ValueError): self.send_error(502, 'Anonymous GitHub acquisition failed.')

        do_GET = transfer
        do_POST = transfer

    server = BoundedHTTPServer(('127.0.0.1', 0), Handler, max_connections=8, read_timeout=10)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try: yield f'http://127.0.0.1:{server.server_port}/repository.git'
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=3)
