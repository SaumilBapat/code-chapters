"""MiniMax transport for the live book writer. Credentials stay in the worker."""

from __future__ import annotations

import base64
import json
import os
import re
import time
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


TEXT_MODEL = 'MiniMax-M3.1-Flash'
PROXY_MODEL = 'minimax-3.1-flash'
IMAGE_MODEL = 'MiniMax-H3-Image'
API = 'https://api.minimax.io/v1'
EFFORTS = {'low', 'medium', 'high', 'xhigh', 'max'}
TEXT_LIMIT = 2 * 1024 * 1024
IMAGE_LIMIT = 12 * 1024 * 1024


class ProviderError(RuntimeError):
    """A safe error that can be persisted in a crawl status record."""

    def __init__(self, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, target):
        return None


def proxy_endpoint(base: str) -> str:
    try:
        url = urlsplit(base)
    except ValueError:
        raise ProviderError('MiniMax text proxy URL is invalid.') from None
    if (url.scheme not in {'http', 'https'} or not url.hostname or url.username is not None
            or url.query or url.fragment):
        raise ProviderError('MiniMax text proxy URL is invalid.')
    path = url.path.rstrip('/')
    if not path.endswith('/v1'):
        path += '/v1'
    return urlunsplit((url.scheme, url.netloc, path + '/responses', '', ''))


class MiniMax:
    text_model = TEXT_MODEL
    image_model = IMAGE_MODEL

    def __init__(self):
        self.proxy_url = os.environ.get('CODE_CRAWL_LLM_PROXY_URL', '').strip()
        self.proxy_token = os.environ.get('LLM_PROXY_AUTH_TOKEN', '').strip()
        self.image_key = os.environ.get('CODE_CRAWL_MINIMAX_IMAGE_API_KEY', '').strip()
        self.direct_key = os.environ.get('MINIMAX_API_KEY', '').strip()
        self.effort = os.environ.get('CODE_CRAWL_MINIMAX_EFFORT', 'low').strip()
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def _post(self, endpoint: str, token: str, payload: dict, *, purpose: str,
              timeout: int, limit: int, attempts: int) -> dict:
        if not token:
            raise ProviderError(f'MiniMax {purpose} credentials are unavailable.')
        request = Request(endpoint, method='POST', data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                          headers={'Authorization': f'Bearer {token}',
                                   'Content-Type': 'application/json', 'Accept': 'application/json'})
        if len(request.data) > TEXT_LIMIT:
            raise ProviderError(f'MiniMax {purpose} request exceeds the worker input limit.')
        for attempt in range(attempts):
            try:
                with self.opener.open(request, timeout=timeout) as response:
                    body = response.read(limit + 1)
                break
            except HTTPError as error:
                status = error.code
                error.close()
                problem = ProviderError(f'MiniMax {purpose} returned HTTP {status}.',
                                        retryable=status in {408, 429} or 500 <= status <= 599)
            except (URLError, OSError, HTTPException):
                problem = ProviderError(f'MiniMax {purpose} could not be reached.', retryable=True)
            if not problem.retryable or attempt + 1 == attempts:
                # A timed out image POST may already have generated a charge.
                if purpose == 'image generation':
                    problem.retryable = False
                raise problem from None
            time.sleep(2 ** attempt)
        if len(body) > limit:
            raise ProviderError(f'MiniMax {purpose} response exceeds the worker output limit.')
        try:
            result = json.loads(body)
        except (ValueError, RecursionError):
            raise ProviderError(f'MiniMax {purpose} returned invalid JSON.') from None
        if not isinstance(result, dict) or 'error' in result:
            raise ProviderError(f'MiniMax {purpose} returned an error response.')
        status_info = result.get('base_resp')
        if isinstance(status_info, dict) and status_info.get('status_code', 0) != 0:
            raise ProviderError(f'MiniMax {purpose} rejected the request.')
        return result

    def complete(self, system: str, user: str, *, max_tokens: int = 8192) -> str:
        if self.effort not in EFFORTS:
            raise ProviderError('MiniMax reasoning effort configuration is invalid.')
        if self.proxy_url:
            result = self._post(proxy_endpoint(self.proxy_url), self.proxy_token, {
                'model': PROXY_MODEL, 'instructions': system, 'input': user,
                'max_output_tokens': max_tokens, 'reasoning': {'effort': self.effort},
                'stream': False, 'store': False,
            }, purpose='text generation', timeout=330, limit=TEXT_LIMIT, attempts=2)
            if result.get('model') != PROXY_MODEL or result.get('status') != 'completed':
                raise ProviderError('MiniMax text generation did not complete with the requested model.')
            output = result.get('output')
            message = ''.join(
                item['text'] for record in output
                if isinstance(record, dict) and record.get('type') == 'message'
                and isinstance(record.get('content'), list)
                for item in record['content']
                if isinstance(item, dict) and item.get('type') == 'output_text'
                and isinstance(item.get('text'), str)
            ) if isinstance(output, list) else ''
        else:
            result = self._post(f'{API}/chat/completions', self.direct_key, {
                'model': TEXT_MODEL, 'messages': [{'role': 'system', 'content': system},
                                                    {'role': 'user', 'content': user}],
                'max_tokens': max_tokens, 'reasoning_effort': self.effort, 'stream': False,
            }, purpose='text generation', timeout=330, limit=TEXT_LIMIT, attempts=2)
            try:
                choice = result['choices'][0]
                if choice['finish_reason'] != 'stop' or result['model'] != TEXT_MODEL:
                    raise ProviderError('MiniMax text generation did not complete with the requested model.')
                message = choice['message']['content']
            except (KeyError, IndexError, TypeError):
                raise ProviderError('MiniMax text generation returned an invalid response.') from None
        if not isinstance(message, str) or not message.strip():
            raise ProviderError('MiniMax text generation returned an empty answer.')
        return message

    def image(self, prompt: str, *, aspect_ratio: str = '16:9') -> tuple[bytes, str]:
        if not 0 < len(prompt.strip()) <= 32_000:
            raise ProviderError('MiniMax image prompt length is invalid.')
        if not re.fullmatch(r'[1-9][0-9]{0,2}:[1-9][0-9]{0,2}', aspect_ratio):
            raise ProviderError('MiniMax image aspect ratio is invalid.')
        width, height = map(int, aspect_ratio.split(':'))
        if max(width, height) > 300 or max(width, height) > 3 * min(width, height):
            raise ProviderError('MiniMax image aspect ratio is invalid.')
        result = self._post(f'{API}/images/generations', self.image_key or self.direct_key, {
            'model': IMAGE_MODEL, 'prompt': prompt, 'aspect_ratio': aspect_ratio, 'area': '1K',
            'n': 1, 'output_format': 'jpeg', 'response_format': 'b64_json',
        }, purpose='image generation', timeout=180, limit=IMAGE_LIMIT, attempts=1)
        try:
            encoded = result['data'][0]['b64_json']
            image = base64.b64decode(encoded, validate=True)
        except (KeyError, IndexError, TypeError, ValueError):
            raise ProviderError('MiniMax image generation returned no usable image.') from None
        if not image.startswith(b'\xff\xd8\xff') or not image.endswith(b'\xff\xd9'):
            raise ProviderError('MiniMax image generation returned an invalid JPEG.')
        return image, 'image/jpeg'
