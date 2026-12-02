"""Exercise the real loopback bridge while replacing only GitHub's network hop."""
import http.client
import io
import unittest
from unittest.mock import patch
from email.message import Message
from control.anonymous_git import anonymous_transport
from urllib.parse import urlsplit


class Reply(io.BytesIO):
    def __init__(self, value, content_type):
        super().__init__(value)
        self.headers = Message()
        self.headers['Content-Type'] = content_type


class Bridge(unittest.TestCase):
    def test_credentials_never_reach_fixed_upstream_and_unknown_paths_do_not_fetch(self):
        seen = []
        class Opener:
            def open(self, request, timeout):
                seen.append(request)
                return Reply(b'refs', 'application/x-git-upload-pack-advertisement')
        with patch('control.anonymous_git.urllib.request.build_opener', return_value=Opener()):
            with anonymous_transport('https://github.com/octocat/Spoon-Knife.git', 1024, 3) as url:
                host = urlsplit(url)
                client = http.client.HTTPConnection(host.hostname, host.port, timeout=3)
                client.request('GET', '/repository.git/info/refs?service=git-upload-pack', headers={
                    'Authorization':'Basic synthetic-test-secret', 'Cookie':'session=synthetic',
                    'Proxy-Authorization':'Bearer synthetic', 'Git-Protocol':'version=2'})
                self.assertEqual(client.getresponse().read(), b'refs'); client.close()
                client = http.client.HTTPConnection(host.hostname, host.port, timeout=3)
                client.request('GET', '/repository.git/../../other.git/info/refs')
                self.assertEqual(client.getresponse().status, 404); client.close()
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].full_url, 'https://github.com/octocat/Spoon-Knife.git/info/refs?service=git-upload-pack')
        headers = {key.lower():value for key,value in seen[0].header_items()}
        self.assertEqual(headers['git-protocol'], 'version=2')
        for name in ('authorization', 'cookie', 'proxy-authorization'): self.assertNotIn(name, headers)

    def test_response_limit_and_body_limit(self):
        class Opener:
            def open(self, request, timeout):
                return Reply(b'x'*17, 'application/x-git-upload-pack-advertisement')
        with patch('control.anonymous_git.urllib.request.build_opener', return_value=Opener()):
            with anonymous_transport('https://github.com/octocat/Spoon-Knife.git', 16, 3) as url:
                host = urlsplit(url)
                for method, path, headers, expected in [
                    ('GET','/repository.git/info/refs?service=git-upload-pack',{},502),
                    ('POST','/repository.git/git-upload-pack',{'Content-Length':str(1024*1024+1)},413),
                    ('POST','/repository.git/git-upload-pack',{'Transfer-Encoding':'chunked'},400)]:
                    client = http.client.HTTPConnection(host.hostname, host.port, timeout=3)
                    client.request(method, path, headers=headers)
                    reply = client.getresponse(); self.assertEqual(reply.status, expected); reply.read(); client.close()

    def test_private_host_and_url_user_info_rejected(self):
        for url in ['http://github.com/a/b.git','https://evil.invalid/a/b.git','https://user@github.com/a/b.git','https://github.com/a/b.git?token=x']:
            with self.assertRaises(ValueError):
                with anonymous_transport(url, 1024, 3): pass


if __name__ == '__main__': unittest.main()
