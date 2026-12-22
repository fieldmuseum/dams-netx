'''Stand-ins for HTTP responses and sessions, so API code can be tested offline'''

import base64
import json as jsonlib


class FakeResponse:
    '''Enough of a requests.Response for the API clients'''

    def __init__(self, status_code=200, json_data=None, headers=None, content=b'',
                 reason='OK'):
        self.status_code = status_code
        self._json = json_data
        self.headers = headers or {}
        self.content = content
        self.reason = reason
        self.text = jsonlib.dumps(json_data) if json_data is not None else (
            content.decode('utf-8', 'replace'))

    def json(self):
        '''The JSON body, or ValueError like requests when there is none'''
        if self._json is None:
            raise ValueError('No JSON in response')
        return self._json

    def iter_content(self, chunk_size=1):
        '''The body in chunks'''
        for start in range(0, len(self.content), chunk_size):
            yield self.content[start:start + chunk_size]

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


class FakeSession:
    '''Records each request and answers from a queue of FakeResponses (or a function
    of (method, url, kwargs) that returns one)'''

    def __init__(self, responses=None):
        self.responses = responses if callable(responses) else list(responses or [])
        self.calls = []

    def _answer(self, method, url, kwargs):
        self.calls.append({'method': method.upper(), 'url': url, **kwargs})
        responder = self.responses
        if callable(responder):
            return responder(method.upper(), url, kwargs)  # pylint: disable=not-callable
        if not self.responses:
            raise AssertionError(f'Unexpected request: {method} {url}')
        answer = self.responses.pop(0)
        return answer(method.upper(), url, kwargs) if callable(answer) else answer

    def request(self, method, url, **kwargs):
        '''Any request'''
        return self._answer(method, url, kwargs)

    def post(self, url, **kwargs):
        '''A POST'''
        return self._answer('POST', url, kwargs)

    def get(self, url, **kwargs):
        '''A GET'''
        return self._answer('GET', url, kwargs)

    def delete(self, url, **kwargs):
        '''A DELETE'''
        return self._answer('DELETE', url, kwargs)


def fake_jwt(jti='emu:/fmnh/tokens/abc123') -> str:
    '''An unsigned JWT with a jti claim, as an Authorization header value'''

    def part(data):
        return base64.urlsafe_b64encode(jsonlib.dumps(data).encode()).decode().rstrip('=')

    return f"Bearer {part({'alg': 'none'})}.{part({'jti': jti})}.sig"
