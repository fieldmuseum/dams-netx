'''Offline tests for utils.emu_api'''

import json
import urllib.parse
import pytest
from utils import emu_api
from tests.fakes import FakeResponse, FakeSession, fake_jwt


TOKEN = fake_jwt('emu:/fmnh/tokens/tok-1')


@pytest.fixture
def fake_emu(monkeypatch, fake_config):
    '''Route emu_api's HTTP calls to a FakeSession, with a fake config'''

    session = FakeSession()
    monkeypatch.setattr(emu_api.setup, 'get_config_dams_netx', lambda *a, **k: fake_config)
    monkeypatch.setattr(emu_api.requests, 'post', session.post)
    monkeypatch.setattr(emu_api.requests, 'delete', session.delete)
    monkeypatch.setattr(emu_api.requests, 'request', session.request)
    emu_api._cached_schema.cache_clear()  # pylint: disable=protected-access
    return session


def signed_in():
    '''The sign-in response'''
    return FakeResponse(status_code=201, json_data={}, headers={'Authorization': TOKEN})


def signed_out():
    '''The sign-out response'''
    return FakeResponse(status_code=200, json_data={})


def test_token_id_reads_the_jti_claim():
    '''The token id comes from the JWT's jti claim'''

    assert emu_api.emu_api_token_id(TOKEN) == 'tok-1'


def test_token_id_without_jti():
    '''A token with no jti is an error, so we never fall back to deleting every token'''

    with pytest.raises(emu_api.EMuApiError):
        emu_api.emu_api_token_id('Bearer not-a-jwt')


@pytest.mark.parametrize('env_arg, env_in_config, expected', [
    ('LIVE', 'TEST', 'LIVE'),
    ('TEST', 'LIVE', 'TEST'),
    (None, 'LIVE', 'LIVE'),
    (None, None, 'TEST'),
])
def test_resolve_env(env_arg, env_in_config, expected):
    '''An explicit emu_env wins over EMU_ENV in .env'''

    assert emu_api.emu_api_resolve_env({'EMU_ENV': env_in_config}, env_arg) == expected


def test_get_token_uses_the_requested_env(fake_emu):
    '''The token comes from the same env as the request (it used to always follow EMU_ENV)'''

    fake_emu.responses = [signed_in()]

    token = emu_api.emu_api_get_token(emu_env='LIVE')

    call = fake_emu.calls[0]
    assert token == TOKEN
    assert call['url'] == 'https://emu-live.example.org:8080/fmnh/tokens'
    assert call['json'] == {'username': 'live-user', 'password': 'live-pw'}
    assert call['timeout'] == emu_api.REQUEST_TIMEOUT


def test_get_token_failure(fake_emu):
    '''A failed sign-in raises EMuApiError'''

    fake_emu.responses = [FakeResponse(status_code=401, json_data={}, reason='Unauthorized')]

    with pytest.raises(emu_api.EMuApiError, match='401'):
        emu_api.emu_api_get_token(emu_env='TEST')


def test_session_signs_out_only_its_own_token(fake_emu):
    '''Signing out deletes this token only -- never DELETE /tokens, which ends every
    session of the account'''

    fake_emu.responses = [signed_in(), signed_out()]

    with emu_api.emu_api_session(emu_env='TEST'):
        pass

    sign_out = fake_emu.calls[-1]
    assert sign_out['method'] == 'DELETE'
    assert sign_out['url'] == 'https://emu-test.example.org:8080/fmnh/tokens/tok-1'


def test_session_signs_out_after_an_error(fake_emu):
    '''The session signs out even when the work inside it fails'''

    fake_emu.responses = [signed_in(), signed_out()]

    with pytest.raises(RuntimeError):
        with emu_api.emu_api_session(emu_env='TEST'):
            raise RuntimeError('boom')

    assert fake_emu.calls[-1]['method'] == 'DELETE'


def test_delete_all_tokens_only_when_asked(fake_emu):
    '''DELETE /tokens needs all_tokens=True'''

    fake_emu.responses = [signed_out()]

    emu_api.emu_api_delete_tokens(emu_env='TEST', all_tokens=True)

    assert fake_emu.calls[0]['url'] == 'https://emu-test.example.org:8080/fmnh/tokens'


def test_send_keeps_the_renewed_token(fake_emu):
    '''Each response's renewed token is used for the next request'''

    renewed = fake_jwt('emu:/fmnh/tokens/tok-1')[:-3] + 'new'
    fake_emu.responses = [
        signed_in(),
        FakeResponse(json_data={}, headers={'Authorization': renewed}),
        FakeResponse(json_data={}),
        signed_out(),
    ]

    with emu_api.emu_api_session(emu_env='TEST') as emu:
        emu_api.emu_api_send(emu, 'GET', 'emultimedia/1')
        emu_api.emu_api_send(emu, 'GET', 'emultimedia/2')

    assert fake_emu.calls[2]['headers']['Authorization'] == renewed


def test_build_filter_single_value():
    '''A single value makes an AND clause with the operator'''

    assert emu_api.emu_api_build_filter('AudIdentifier', 'exact', 'abc') == {
        'AND': [{'data.AudIdentifier': {'exact': {'value': 'abc'}}}]}


@pytest.mark.parametrize('value_range, expected', [
    (['2024-01-01', '2024-01-31'],
     {'gte': '2024-01-01', 'lte': '2024-01-31', 'mode': 'date'}),
    (['2024-1-1', None], {'gte': '2024-1-1', 'mode': 'date'}),
    ([None, 50], {'lte': 50}),
])
def test_build_filter_ranges(value_range, expected):
    '''Ranges can be open-ended; dates get mode "date"; numbers don't break it'''

    query = emu_api.emu_api_build_filter('AdmDateModified', search_value_range=value_range)
    assert query == {'AND': [{'data.AdmDateModified': {'range': expected}}]}


def test_build_filter_rejects_empty_ranges():
    '''A range needs at least one end'''

    with pytest.raises(ValueError):
        emu_api.emu_api_build_filter('irn', search_value_range=[None, None])


def test_build_filter_survives_apostrophes():
    '''The filter is real JSON, so a value with an apostrophe is fine (the old encoding
    turned every quote character into a double quote)'''

    query = emu_api.emu_api_build_filter('MulTitle', 'contains', "O'Brien's moth")
    assert json.loads(json.dumps(query)) == query


def test_query_text_searches_by_post_override_and_signs_out(fake_emu):
    '''A search is a POST with X-HTTP-Method-Override: GET and a JSON filter'''

    matches = {'hits': 1, 'matches': [{'id': 'emu:/fmnh/emultimedia/1'}]}
    fake_emu.responses = [signed_in(), FakeResponse(json_data=matches), signed_out()]

    result = emu_api.emu_api_query_text('emultimedia', 'AudIdentifier', 'exact', "a'b",
                                         emu_env='TEST')

    search = fake_emu.calls[1]
    assert result == matches
    assert search['method'] == 'POST'
    assert search['url'] == 'https://emu-test.example.org:8080/fmnh/emultimedia'
    assert search['headers']['X-HTTP-Method-Override'] == 'GET'
    assert json.loads(search['data']['filter']) == {
        'AND': [{'data.AudIdentifier': {'exact': {'value': "a'b"}}}]}
    assert fake_emu.calls[2]['method'] == 'DELETE'


def test_query_range_checks_field_type_from_a_cached_schema(fake_emu, data_dir):
    '''A range search checks the column type once per table, and signs out each time'''

    schema = json.loads(
        (data_dir / 'sample_emurestapi_json' / 'fmnh_schema_2024_emultimedia.json').read_text())
    matches = {'hits': 0, 'matches': []}
    fake_emu.responses = [
        signed_in(), FakeResponse(json_data=schema), signed_out(),    # schema
        signed_in(), FakeResponse(json_data=matches), signed_out(),   # 1st search
        signed_in(), FakeResponse(json_data=matches), signed_out(),   # 2nd search
    ]

    for _ in range(2):
        emu_api.emu_api_query_text('emultimedia', 'AdmDateModified',
                                   search_value_range=['2024-01-01', None], emu_env='TEST')

    deletes = [call for call in fake_emu.calls if call['method'] == 'DELETE']
    sign_ins = [call for call in fake_emu.calls if call['url'].endswith('/tokens')]
    assert len(deletes) == len(sign_ins) == 3


def test_query_range_rejects_text_fields(fake_emu, data_dir):
    '''Range searches need a date, time or number column'''

    schema = json.loads(
        (data_dir / 'sample_emurestapi_json' / 'fmnh_schema_2024_emultimedia.json').read_text())
    fake_emu.responses = [signed_in(), FakeResponse(json_data=schema), signed_out()]

    with pytest.raises(ValueError, match='range-search'):
        emu_api.emu_api_query_text('emultimedia', 'MulTitle',
                                   search_value_range=['a', 'b'], emu_env='TEST')


def test_field_type_from_schema(data_dir):
    '''Column types come from the schema, including columns nested in groups'''

    schema = json.loads(
        (data_dir / 'sample_emurestapi_json' / 'fmnh_schema_2024_emultimedia.json').read_text())

    assert emu_api.emu_api_field_type_from_schema(schema, 'AdmDateModified') == 'date'
    assert emu_api.emu_api_field_type_from_schema(schema, 'MulTitle') == 'string'
    with pytest.raises(emu_api.EMuApiError):
        emu_api.emu_api_field_type_from_schema(schema, 'NoSuchColumn')


def test_patch_operations():
    '''Updates become JSON Patch operations with /Column paths'''

    assert emu_api.emu_api_patch_operations({'MulTitle': 'A', 'DetSubject_tab': ['x']}) == [
        {'op': 'add', 'path': '/MulTitle', 'value': 'A'},
        {'op': 'add', 'path': '/DetSubject_tab', 'value': ['x']},
    ]
    assert emu_api.emu_api_patch_operations({'MulTitle': None}, 'remove') == [
        {'op': 'remove', 'path': '/MulTitle'}]
    with pytest.raises(ValueError):
        emu_api.emu_api_patch_operations({'a': 1}, 'upsert')


def test_update_record_patches_and_signs_out(fake_emu):
    '''update_record sends PATCH /{table}/{irn}'''

    fake_emu.responses = [signed_in(), FakeResponse(json_data={'id': 'x'}), signed_out()]

    emu_api.emu_api_update_record('emultimedia', 12, emu_record={'MulTitle': 'A'},
                                  emu_env='TEST')

    patch = fake_emu.calls[1]
    assert patch['method'] == 'PATCH'
    assert patch['url'].endswith('/fmnh/emultimedia/12')
    assert patch['json'] == [{'op': 'add', 'path': '/MulTitle', 'value': 'A'}]


def test_add_record_rejects_empty_records():
    '''An empty record is refused before signing in'''

    with pytest.raises(ValueError):
        emu_api.emu_api_add_record('emultimedia', '', emu_env='TEST')


def test_media_id_is_url_quoted():
    '''Media identifiers with spaces are quoted in the URL'''

    path = emu_api.emu_api_media_id(347, 'media', 'video', 'mp4', 'Alvinella pompejana.mp4')
    assert path == 'media/347:media:video:mp4:' + urllib.parse.quote('Alvinella pompejana.mp4')


def test_get_media_saves_the_file(tmp_path, fake_emu):
    '''get_media downloads the main file into dest_dir'''

    record = {'data': {'MulIdentifier': 'V035.jpg', 'MulMimeType': 'image',
                       'MulMimeFormat': 'jpeg'}}
    fake_emu.responses = [signed_in(), FakeResponse(json_data=record),
                          FakeResponse(content=b'jpeg-bytes'), signed_out()]

    path = emu_api.emu_api_get_media('1213735', emu_env='TEST', dest_dir=str(tmp_path))

    assert path == str(tmp_path / 'V035.jpg')
    assert (tmp_path / 'V035.jpg').read_bytes() == b'jpeg-bytes'
    assert fake_emu.calls[2]['url'].endswith('media/1213735:media:image:jpeg:V035.jpg')
