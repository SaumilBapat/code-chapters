"""Real HTTP and isolated durable state acceptance for guest publication interactions."""
from concurrent.futures import ThreadPoolExecutor
import secrets
import unittest

from control.engagement import COOKIE, PREFIX, EngagementStore
from control.tests import test_server as server_tests
ORIGIN, REPO = server_tests.ORIGIN, server_tests.REPO


class EngagementHTTPTests(unittest.TestCase):
    stop = server_tests.ControlHTTPTests.stop
    session = server_tests.ControlHTTPTests.session
    resolve = server_tests.ControlHTTPTests.resolve
    find_published = server_tests.ControlHTTPTests.find_published
    request = server_tests.ControlHTTPTests.request

    def setUp(self):
        server_tests.ControlHTTPTests.setUp(self)
        self.published[REPO] = {'repository': REPO, 'resultUrl': '/hello-world'}
        self.path = PREFIX + '/' + REPO.encode().hex()

    def reader(self):
        response = self.request('GET', self.path)
        self.assertEqual(response.status, 200)
        cookie = response.values('Set-Cookie')[0].split(';')[0]
        self.assertIn('HttpOnly', response.values('Set-Cookie')[0])
        self.assertIn('Secure', response.values('Set-Cookie')[0])
        return {'Cookie': cookie, 'Origin': ORIGIN, 'X-Reader-CSRF': response.body['csrfToken'],
                'User-Agent': 'Mozilla/5.0 Chrome/158.0.0.0 Safari/537.36'}

    def act(self, reader, action, value=None):
        return self.request('POST', self.path + '/' + action, headers=reader, value=value or {})

    def comment(self, reader, body='A useful source-linked explanation.', key=None):
        return self.act(reader, 'comments', {'name': 'Reader', 'body': body, 'website': '', 'requestId': key or secrets.token_hex(16)})

    def test_guest_reactions_are_idempotent_and_persist_after_reopen(self):
        reader = self.reader()
        for _ in range(2):
            response = self.act(reader, 'reaction', {'kind': 'like', 'active': True})
            self.assertEqual(response.status, 200)
            self.assertEqual(response.body['publication']['likes'], 1)
        self.act(reader, 'reaction', {'kind': 'star', 'active': True})
        self.app.engagement = EngagementStore(self.app.engagement.path)
        response = self.request('GET', self.path, headers=reader)
        self.assertTrue(response.body['publication']['starred'])
        self.assertTrue(response.body['publication']['liked'])
        self.assertEqual(self.act(reader, 'reaction', {'kind': 'like', 'active': False}).body['publication']['likes'], 0)

    def test_concurrent_duplicate_likes_count_once(self):
        reader = self.reader()
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda _: self.act(reader, 'reaction', {'kind': 'like', 'active': True}), range(6)))
        self.assertTrue(all(result.status == 200 for result in results))
        self.assertEqual(self.request('GET', self.path, headers=reader).body['publication']['likes'], 1)

    def test_views_and_shares_deduplicate_and_qa_does_not_inflate_views(self):
        reader = self.reader()
        for _ in range(2):
            self.assertEqual(self.act(reader, 'view').body['publication']['views'], 1)
            self.assertEqual(self.act(reader, 'share').body['publication']['shares'], 1)
        other = self.reader() | {'User-Agent': 'HeadlessChrome/145 CodeCrawlVerifier'}
        self.assertEqual(self.act(other, 'view').body['publication']['views'], 1)
        self.assertEqual(self.act(other, 'share').body['publication']['shares'], 2)

    def test_csrf_foreign_origin_and_cookie_are_required(self):
        reader = self.reader()
        for headers in ({**reader, 'Origin': 'https://other.example'}, {**reader, 'X-Reader-CSRF': 'wrong'}, {**reader, 'Cookie': ''}):
            self.assertEqual(self.act(headers, 'reaction', {'kind': 'like', 'active': True}).status, 403)
        self.assertEqual(self.request('GET', self.path, headers=reader).body['publication']['likes'], 0)

    def test_comments_are_plain_text_idempotent_and_owner_removable(self):
        reader, other = self.reader(), self.reader()
        key = secrets.token_hex(16)
        text = '<img src=x onerror=alert(1)> A correction to chapter one.'
        for _ in range(2):
            response = self.comment(reader, text, key)
            self.assertEqual(response.status, 200)
            self.assertEqual(response.body['publication']['comments'], 1)
        comment = response.body['items'][0]
        self.assertEqual(comment['body'], text)
        self.assertTrue(comment['isOwn'])
        self.assertEqual(self.act(other, 'comments/' + str(comment['id'])).status, 404)
        self.assertEqual(self.act(reader, 'comments/' + str(comment['id'])).body['publication']['comments'], 0)

    def test_comment_rate_limits_and_input_bounds(self):
        reader = self.reader()
        self.assertEqual(self.comment(reader, 'x' * 1001).status, 400)
        for _ in range(3):
            self.assertEqual(self.comment(reader).status, 200)
        self.assertEqual(self.comment(reader).status, 429)

    def test_unknown_publication_and_repository_isolation(self):
        reader = self.reader()
        self.act(reader, 'reaction', {'kind': 'star', 'active': True})
        other = 'another/project'
        path = PREFIX + '/' + other.encode().hex()
        self.assertEqual(self.request('GET', path, headers=reader).status, 404)
        self.published[other] = {'repository': other, 'resultUrl': '/other'}
        self.assertEqual(self.request('GET', path, headers=reader).body['publication']['stars'], 0)
        library = self.request('GET', PREFIX, headers=reader).body['publications']
        self.assertTrue(library[REPO.encode().hex()]['starred'])
        self.assertNotIn('csrf', str(library))

    def test_comment_pagination_returns_every_comment_once(self):
        reader = self.reader()
        ticks = [100000.0]
        self.app.engagement.clock = lambda: ticks[0]
        for _ in range(23):
            self.assertEqual(self.comment(reader).status, 200)
            ticks[0] += 4000
        latest = self.request('GET', self.path, headers=reader).body
        self.assertEqual(len(latest['items']), 20)
        self.assertTrue(latest['hasMore'])
        earlier = self.request('GET', self.path + '/comments?before=' + str(latest['items'][0]['id']), headers=reader).body
        self.assertEqual(len(earlier['items']), 3)
        self.assertFalse(earlier['hasMore'])
        self.assertEqual(len({c['id'] for c in latest['items'] + earlier['items']}), 23)


if __name__ == '__main__':
    unittest.main()
