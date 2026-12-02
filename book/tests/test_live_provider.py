import base64
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from live_provider import IMAGE_MODEL, PROXY_MODEL, MiniMax, ProviderError


class MiniMaxTransportTests(unittest.TestCase):
    def setUp(self):
        with patch.dict(os.environ, {
            'CODE_CRAWL_LLM_PROXY_URL': 'http://127.0.0.1:9090/v1/',
            'LLM_PROXY_AUTH_TOKEN': 'proxy-test-token',
            'MINIMAX_API_KEY': 'direct-test-key',
        }, clear=True):
            self.provider = MiniMax()
        self.provider.opener = Mock()

    def respond(self, value):
        self.provider.opener.open.return_value = io.BytesIO(json.dumps(value).encode())

    def test_proxy_uses_exact_model_and_returns_visible_content_only(self):
        self.respond({'model': PROXY_MODEL, 'status': 'completed', 'output': [
            {'type': 'reasoning', 'content': [{'type': 'output_text', 'text': 'private thinking'}]},
            {'type': 'message', 'content': [{'type': 'output_text', 'text': '{"ok":true}'}]},
        ]})
        self.assertEqual(self.provider.complete('Writing rules', 'Chapter input'), '{"ok":true}')
        request = self.provider.opener.open.call_args.args[0]
        self.assertEqual(request.full_url, 'http://127.0.0.1:9090/v1/responses')
        self.assertEqual(request.get_header('Authorization'), 'Bearer proxy-test-token')
        self.assertEqual(json.loads(request.data)['model'], PROXY_MODEL)

    def test_image_uses_minimax_and_returns_verified_local_bytes(self):
        data = b'\xff\xd8\xffdemo\xff\xd9'
        self.respond({'data': [{'b64_json': base64.b64encode(data).decode()}]})
        self.assertEqual(self.provider.image('A blue shape'), (data, 'image/jpeg'))
        request = self.provider.opener.open.call_args.args[0]
        self.assertEqual(request.full_url, 'https://api.minimax.io/v1/images/generations')
        self.assertEqual(request.get_header('Authorization'), 'Bearer direct-test-key')
        self.assertEqual(json.loads(request.data)['model'], IMAGE_MODEL)

    def test_image_failure_does_not_retry_or_expose_provider_body(self):
        self.provider.opener.open.side_effect = HTTPError(
            'https://api.minimax.io/v1/images/generations', 502, 'private text', {},
            io.BytesIO(b'private provider response'),
        )
        with self.assertRaisesRegex(ProviderError, r'^MiniMax image generation returned HTTP 502\.$') as error:
            self.provider.image('A blue shape')
        self.assertFalse(error.exception.retryable)
        self.provider.opener.open.assert_called_once()


if __name__ == '__main__':
    unittest.main()
