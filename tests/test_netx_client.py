'''Offline tests for utils.netx_api: the NetXClient and the module-level functions'''

import pytest
from utils import netx_api
from tests.fakes import FakeResponse, FakeSession


@pytest.fixture
def fake_netx(monkeypatch, fake_config):
    '''Point the module-level functions at a fake config and a FakeSession'''

    session = FakeSession()
    monkeypatch.setattr(netx_api.setup, 'get_config_dams_netx', lambda *a, **k: fake_config)
    monkeypatch.setattr(netx_api.requests, 'Session', lambda: session)
    return session


def rpc_result(result):
    '''A JSON-RPC success response'''
    return FakeResponse(json_data={'jsonrpc': '2.0', 'id': '1234', 'result': result})


def test_request_body_method_is_a_string():
    '''JSON-RPC needs "method" as a string -- it was once sent as a 1-item tuple'''

    body = netx_api.netx_api_setup_request_body(method='getAssets', params=[1, 2])

    assert body == {'jsonrpc': '2.0', 'id': '1234', 'method': 'getAssets', 'params': [1, 2]}
    assert isinstance(body['method'], str)


def test_request_body_without_method():
    '''Import calls send no method'''

    body = netx_api.netx_api_setup_request_body(params=[1])
    assert 'method' not in body


def test_setup_headers():
    '''The token goes in the Authorization header; given headers are used as they are'''

    assert netx_api.netx_api_setup_headers(netx_api_token='abc') == {
        'Authorization': 'apiToken abc'}
    custom = {'X': 'y'}
    assert netx_api.netx_api_setup_headers(headers=custom) is custom


def test_setup_headers_without_token():
    '''A missing token is a clear error, not a TypeError'''

    with pytest.raises(netx_api.NetXApiError, match='token'):
        netx_api.netx_api_setup_headers()


@pytest.mark.parametrize('netx_env, url, token', [
    ('LIVE', 'https://netx-live.example.org/api/', 'apiToken live-netx-token'),
    ('TEST', 'https://netx-test.example.org/api/', 'apiToken test-netx-token'),
    (None, 'https://netx-test.example.org/api/', 'apiToken test-netx-token'),
])
def test_setup_request_picks_env(fake_config, netx_env, url, token):
    '''LIVE uses the live URL and token; anything else uses TEST'''

    info = netx_api.netx_api_setup_request(config=fake_config, netx_env=netx_env)
    assert info['base_url'] == url
    assert info['headers']['Authorization'] == token


def test_setup_request_missing_url():
    '''A missing base URL names the .env key to check'''

    with pytest.raises(netx_api.NetXApiError, match='TEST_NETX_API_BASE_URL'):
        netx_api.netx_api_setup_request(config={'TEST_NETX_API_TOKEN': 'x'})


def test_call_posts_json_rpc_with_timeout():
    '''A call POSTs to rpc/ with the token and a timeout'''

    session = FakeSession([rpc_result({'id': 5})])
    client = netx_api.NetXClient('https://netx.example.org/api', 'tok', session=session)

    assert client.result('getAssets', [[5], {'data': ['asset.id']}]) == {'id': 5}

    call = session.calls[0]
    assert call['url'] == 'https://netx.example.org/api/rpc/'
    assert call['json']['method'] == 'getAssets'
    assert call['headers'] == {'Authorization': 'apiToken tok'}
    assert call['timeout'] == netx_api.REQUEST_TIMEOUT


def test_call_raises_on_json_rpc_error():
    '''A JSON-RPC error raises NetXApiError with its code'''

    error = {'jsonrpc': '2.0', 'error': {'code': 1000, 'message': 'Server error'}}
    client = netx_api.NetXClient('https://n/api/', 'tok',
                                 session=FakeSession([FakeResponse(json_data=error)]))

    with pytest.raises(netx_api.NetXApiError) as err:
        client.call('removeAssetFromFolder', [1, 2])
    assert err.value.code == 1000


def test_call_can_return_json_rpc_error():
    '''raise_on_error=False returns the error, as the old functions did'''

    error = {'jsonrpc': '2.0', 'error': {'code': 1000, 'message': 'Server error'}}
    client = netx_api.NetXClient('https://n/api/', 'tok',
                                 session=FakeSession([FakeResponse(json_data=error)]))

    assert client.call('x', [], raise_on_error=False) == error


def test_call_raises_on_http_error():
    '''An HTTP error raises NetXApiError with the status'''

    client = netx_api.NetXClient('https://n/api/', 'tok', session=FakeSession(
        [FakeResponse(status_code=401, content=b'Unauthorized', reason='Unauthorized')]))

    with pytest.raises(netx_api.NetXApiError, match='401'):
        client.call('getSelf', [None])


def test_call_wraps_connection_errors():
    '''A connection error raises NetXApiError (it used to leave `r` unbound)'''

    def refuse(*_):
        raise netx_api.requests.ConnectionError('refused')

    client = netx_api.NetXClient('https://n/api/', 'tok', session=FakeSession(refuse))

    with pytest.raises(netx_api.NetXApiError, match='Could not reach'):
        client.call('getSelf', [None])


def test_iter_query_pages_through_every_result():
    '''iter_query keeps asking for pages until it has them all'''

    pages = [
        rpc_result({'results': [{'id': 1}, {'id': 2}], 'size': 5}),
        rpc_result({'results': [{'id': 3}, {'id': 4}], 'size': 5}),
        rpc_result({'results': [{'id': 4}, {'id': 5}], 'size': 5}),
    ]
    session = FakeSession(pages)
    client = netx_api.NetXClient('https://n/api/', 'tok', session=session)

    assets = list(client.iter_query([netx_api.exact_clause('IRN', '1')], page_size=2))

    # asset 4 came back on two pages, and is yielded once
    assert [asset['id'] for asset in assets] == [1, 2, 3, 4, 5]
    starts = [call['json']['params'][1]['page']['startIndex'] for call in session.calls]
    assert starts == [0, 2, 4]


def test_iter_query_max_results():
    '''max_results stops early'''

    session = FakeSession([rpc_result({'results': [{'id': 1}, {'id': 2}], 'size': 9})])
    client = netx_api.NetXClient('https://n/api/', 'tok', session=session)

    assert len(list(client.iter_query([], page_size=2, max_results=1))) == 1


def test_query_clauses():
    '''System fields use "field"; custom attributes use "attribute"'''

    assert netx_api.exact_clause('fileName', 'a.jpg') == {
        'operator': 'and', 'exact': {'field': 'fileName', 'value': 'a.jpg'}}
    assert netx_api.exact_clause('IRN', '12')['exact'] == {'attribute': 'IRN', 'value': '12'}
    assert netx_api.range_clause('modDate', '1', None)['range']['field'] == 'modDate'


def test_get_asset_by_field_returns_all_pages(fake_netx):
    '''Results beyond the first page are no longer cut off at 200'''

    fake_netx.responses = [
        rpc_result({'results': [{'id': n} for n in range(100)], 'size': 250}),
        rpc_result({'results': [{'id': n} for n in range(100)], 'size': 250}),
        rpc_result({'results': [{'id': n} for n in range(100, 200)], 'size': 250}),
        rpc_result({'results': [{'id': n} for n in range(200, 250)], 'size': 250}),
    ]

    found = netx_api.netx_get_asset_by_field('IRN', '123', netx_test='TEST')

    assert found['result']['size'] == 250
    assert len(found['result']['results']) == 250
    query = fake_netx.calls[0]['json']['params'][0]['query'][0]
    assert query == {'operator': 'and', 'exact': {'attribute': 'IRN', 'value': '123'}}


def test_get_asset_by_field_returns_json_rpc_errors(fake_netx):
    '''A JSON-RPC error still comes back as a dict, for scripts that check for it'''

    fake_netx.responses = [FakeResponse(json_data={'error': {'code': 1000}})]

    assert netx_api.netx_get_asset_by_field('IRN', '1') == {'error': {'code': 1000}}


def test_get_asset_by_range_converts_dates(fake_netx):
    '''Date fields are sent as epoch milliseconds'''

    fake_netx.responses = [rpc_result({'results': [], 'size': 0})]

    netx_api.netx_get_asset_by_range('modDate', search_min='2024-01-01', netx_env='LIVE')

    call = fake_netx.calls[0]
    assert call['url'].startswith('https://netx-live.example.org/')
    assert call['json']['params'][0]['query'][0]['range']['min'] == '1704067200000'


def test_set_asset_attributes(fake_netx):
    '''Attributes are set with setAssetAttributes'''

    fake_netx.responses = [rpc_result({})]

    netx_api.netx_set_asset_attributes(7, {'Title': ['A']}, netx_env='TEST')

    body = fake_netx.calls[0]['json']
    assert body['method'] == 'setAssetAttributes'
    assert body['params'] == [7, {'Title': ['A']}]


def test_update_asset_needs_an_id():
    '''updateAsset input is checked before any request'''

    with pytest.raises(ValueError):
        netx_api.netx_update_asset({'name': 'x'})


def test_import_asset_uploads_the_file(tmp_path, fake_netx):
    '''The upload is multipart, with folderId and fileName, and the file is closed'''

    media = tmp_path / 'abc.jpg'
    media.write_bytes(b'jpeg')
    fake_netx.responses = [FakeResponse(json_data={'assetId': 9})]

    result = netx_api.netx_import_asset(3, str(tmp_path) + '/', 'abc.jpg', netx_env='TEST')

    call = fake_netx.calls[0]
    assert result == {'assetId': 9}
    assert call['method'] == 'POST'
    assert call['url'] == 'https://netx-test.example.org/api/import/asset'
    assert call['data'] == {'folderId': 3, 'fileName': 'abc.jpg'}
    assert call['files']['file'][1].closed


def test_reimport_asset_puts_the_file(tmp_path, fake_netx):
    '''Reimport is a multipart PUT (it used to put a file object into the JSON)'''

    media = tmp_path / 'abc.jpg'
    media.write_bytes(b'jpeg')
    fake_netx.responses = [FakeResponse(status_code=200, content=b'')]

    netx_api.netx_reimport_asset(4, str(tmp_path) + '/', 'abc.jpg')

    call = fake_netx.calls[0]
    assert call['method'] == 'PUT'
    assert call['url'].endswith('import/asset/4')
    assert 'file' in call['files']


def test_download_file_streams_to_disk(tmp_path):
    '''download_file GETs the file and writes it, leaving no .part file'''

    session = FakeSession([FakeResponse(content=b'x' * 10)])
    client = netx_api.NetXClient('https://n/api/', 'tok', session=session)
    dest = tmp_path / 'out.jpg'

    assert client.download_file(5, str(dest), variant='preview') == 10
    assert dest.read_bytes() == b'x' * 10
    assert not (tmp_path / 'out.jpg.part').exists()
    assert session.calls[0]['method'] == 'GET'
    assert session.calls[0]['url'] == 'https://n/api/file/asset/5/preview'


def test_download_file_failure_leaves_no_file(tmp_path):
    '''A failed download leaves nothing behind'''

    session = FakeSession([FakeResponse(status_code=404, content=b'nope')])
    client = netx_api.NetXClient('https://n/api/', 'tok', session=session)
    dest = tmp_path / 'out.jpg'

    with pytest.raises(netx_api.NetXApiError):
        client.download_file(5, str(dest))
    assert not dest.exists()
    assert not (tmp_path / 'out.jpg.part').exists()


@pytest.mark.parametrize('date_in, millis', [
    ('1970-01-01', '0'),
    ('2024-01-01', '1704067200000'),
    ('2024-1-2 03:04:05', '1704164645000'),
    ('2024-01-02 03:04', '1704164640000'),
    ('2024-01-02 03:04:05.123456', '1704164645000'),
])
def test_convert_date_for_netx(date_in, millis):
    '''Dates (read as UTC) become epoch milliseconds'''

    assert netx_api.convert_date_for_netx(date_in) == millis


def test_convert_date_for_netx_rejects_bad_dates():
    '''A malformed date is a ValueError'''

    with pytest.raises(ValueError):
        netx_api.convert_date_for_netx('01/02/2024')


def test_get_attributes_reads_every_page():
    '''get_attributes asks getAttributes for pages until it has every definition'''

    session = FakeSession([
        rpc_result({'results': [{'name': 'Title', 'type': 'TEXT'}] * 100, 'size': 101}),
        rpc_result({'results': [{'name': 'Date Created', 'type': 'DATE'}], 'size': 101}),
    ])
    client = netx_api.NetXClient('https://n/api/', 'tok', session=session)

    definitions = client.get_attributes()

    assert len(definitions) == 101
    assert [call['json']['method'] for call in session.calls] == ['getAttributes'] * 2
    assert [call['json']['params'][0]['page']['startIndex']
            for call in session.calls] == [0, 100]


def test_get_groups_by_user_names_the_user():
    '''get_groups_by_user sends the user id, then the page'''

    session = FakeSession([rpc_result({'results': [{'groupId': 3, 'name': 'Human'}],
                                       'size': 1})])
    client = netx_api.NetXClient('https://n/api/', 'tok', session=session)

    assert client.get_groups_by_user('42') == [{'groupId': 3, 'name': 'Human'}]
    call, = session.calls
    assert call['json']['method'] == 'getGroupsByUser'
    assert call['json']['params'][0] == 42
    assert call['json']['params'][1]['page']['startIndex'] == 0
