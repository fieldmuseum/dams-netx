"""
Tests for the EMu REST API client, against a fake HTTP session: no EMu needed

python3 -m pytest tests/test_emu_rest.py
"""

import base64
import json
import pytest
from utils.emu_rest import EMuRestClient, EMuRestError, irn_from_id, token_id


BASE = 'http://emu-api.example.org:8084/fmnh/'


def jwt(jti:str) -> str:
    '''A token shaped like the API's: header.payload.signature'''
    payload = base64.urlsafe_b64encode(json.dumps({'jti': jti}).encode()).decode().rstrip('=')
    return f'Bearer xxx.{payload}.yyy'


TOKEN = jwt('emu:/fmnh/tokens/first-token')
RENEWED = jwt('emu:/fmnh/tokens/first-token')[:-3] + 'zzz'


class FakeResponse:
    def __init__(self, status=200, data=None, headers=None, chunks=None):
        self.status_code = status
        self.reason = 'OK' if status < 300 else 'Error'
        self._data = data
        self.headers = headers or {}
        self._chunks = chunks or []

    def json(self):
        return self._data

    @property
    def text(self):
        return json.dumps(self._data) if self._data is not None else ''

    def iter_content(self, _size):
        for chunk in self._chunks:
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


class FakeSession:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, **kwargs):
        return self.request('POST', url, **kwargs)

    def delete(self, url, **kwargs):
        return self.request('DELETE', url, **kwargs)

    def request(self, method, url, **kwargs):
        self.calls.append({'method': method, 'url': url, **kwargs})
        return self.responses.pop(0)


def signed_in(*responses):
    '''A client and its session, signed in, with the responses to come'''
    session = FakeSession(FakeResponse(201, headers={'Authorization': TOKEN}), *responses)
    client = EMuRestClient(BASE, 'user', 'secret', session=session)
    client.sign_in()
    return client, session


def test_ids():
    assert irn_from_id('emu:/fmnh/emultimedia/1213735') == '1213735'
    assert irn_from_id({'id': 'emu:/fmnh/erights/46', '@controls': {}}) == '46'
    assert irn_from_id(1213735) == '1213735'
    assert irn_from_id(None) == ''
    assert token_id(TOKEN) == 'first-token'
    with pytest.raises(EMuRestError):
        token_id('Bearer not-a-jwt')


def test_signs_out_by_the_token_id():
    session = FakeSession(FakeResponse(201, headers={'Authorization': TOKEN}),
                          FakeResponse(200))
    with EMuRestClient(BASE, 'user', 'secret', session=session):
        pass

    sign_in, sign_out = session.calls
    assert sign_in['url'] == BASE + 'tokens'
    assert sign_in['json'] == {'username': 'user', 'password': 'secret', 'renew': True}
    # Never DELETE /tokens with no id: that signs out every token of the account
    assert sign_out['method'] == 'DELETE'
    assert sign_out['url'] == BASE + 'tokens/first-token'
    assert sign_out['headers']['Authorization'] == TOKEN


def test_sign_in_needs_a_bearer_token():
    session = FakeSession(FakeResponse(201, headers={}))
    with pytest.raises(EMuRestError):
        EMuRestClient(BASE, 'user', 'secret', session=session).sign_in()


def test_search_posts_pages_and_renews_the_token():
    client, session = signed_in(
        FakeResponse(200, {'hits': 3, 'matches': [{'id': 'a'}, {'id': 'b'}]},
                     headers={'Next-Search': 'server:0:3', 'Authorization': RENEWED}),
        FakeResponse(200, {'hits': 3, 'matches': [{'id': 'c'}]},
                     headers={'Next-Search': 'server:0:0'}))

    query = {'AND': [{'data.AdmDateModified': {'range': {'gte': '2026-12-20'}}}]}
    found = [match['id'] for match in client.search('emultimedia', query, page_size=2)]

    assert found == ['a', 'b', 'c']
    first, second = session.calls[1:]
    assert first['method'] == 'POST'
    assert first['url'] == BASE + 'emultimedia'
    assert first['headers']['X-HTTP-Method-Override'] == 'GET'
    assert first['headers']['Authorization'] == TOKEN
    assert json.loads(first['data']['filter']) == query
    assert first['data']['limit'] == '2'
    # The next page: the cursor in a header, and the token the last response renewed
    assert second['headers']['Next-Search'] == 'server:0:3'
    assert second['headers']['Authorization'] == RENEWED
    assert client.token == RENEWED


def test_a_record_is_fetched_once_and_a_missing_one_is_none():
    client, session = signed_in(
        FakeResponse(200, {'id': 'emu:/fmnh/erights/46', 'data': {'SummaryData': 'x'}}),
        FakeResponse(404))

    assert client.record('erights', {'id': 'emu:/fmnh/erights/46'})['data'] == {'SummaryData': 'x'}
    assert client.record('erights', '46')['data'] == {'SummaryData': 'x'}
    assert client.record('eparties', '7') is None
    assert [call['url'] for call in session.calls[1:]] == [BASE + 'erights/46',
                                                           BASE + 'eparties/7']


def test_attachments():
    client, session = signed_in(FakeResponse(200, {'data': {'attachments': [
        {'resource': 'ecatalogue', 'columns': [
            {'column': 'MulMultiMediaRef_tab', 'count': 1,
             'keys': [{'id': 'emu:/fmnh/ecatalogue/393606'}]},
            {'column': 'Empty_tab', 'count': 0, 'keys': []}]}]}}))

    assert client.attachments('emultimedia', '1213735') == [
        {'resource': 'ecatalogue', 'column': 'MulMultiMediaRef_tab', 'irns': ['393606']}]
    assert session.calls[1]['url'] == BASE + 'attachments/1213735:emultimedia?keys'


def test_download_media_streams_to_disk(tmp_path):
    client, session = signed_in(FakeResponse(200, chunks=[b'abc', b'def']))
    dest = tmp_path / 'file.jpg'

    size = client.download_media('1213735', 'image', 'jpeg', 'V0359485F 1.jpg', str(dest))

    assert size == 6
    assert dest.read_bytes() == b'abcdef'
    assert session.calls[1]['url'] == BASE + 'media/1213735:media:image:jpeg:V0359485F%201.jpg'
    assert session.calls[1]['stream'] is True


def test_a_failed_download_leaves_no_file(tmp_path):
    client, _ = signed_in(FakeResponse(200, chunks=[b'abc', ConnectionError('dropped')]),
                          FakeResponse(404))
    dest = tmp_path / 'file.jpg'

    with pytest.raises(ConnectionError):
        client.download_media('1', 'image', 'jpeg', 'a.jpg', str(dest))
    with pytest.raises(EMuRestError):
        client.download_media('1', 'image', 'jpeg', 'a.jpg', str(dest))
    assert list(tmp_path.iterdir()) == []


def test_from_config_uses_test_unless_live():
    config = {'EMU_ENV': 'TEST', 'EMU_API_BASE_URL': 'live/', 'EMU_API_ID': 'l',
              'EMU_API_PW': 'l', 'TEST_EMU_API_BASE_URL': 'test', 'TEST_EMU_API_ID': 't',
              'TEST_EMU_API_PW': 't'}
    assert EMuRestClient.from_config(config).base_url == 'test/'
    assert EMuRestClient.from_config(dict(config, EMU_ENV='LIVE')).base_url == 'live/'
