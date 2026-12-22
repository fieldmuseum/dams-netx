'''Tests for netx_add_folder.py, with the NetX API calls replaced'''

import pytest
import netx_add_folder


@pytest.fixture
def netx_calls(monkeypatch):
    '''Replace the NetX API calls netx_add_folder makes, and record them'''

    calls = []
    asset = {'result': {'results': [{'id': 11, 'folders': [{'id': 1}]}]}}

    def get_asset_by_filename(file_name, data_to_get=None, netx_env=None):
        calls.append(('get_asset_by_filename', file_name, netx_env))
        return asset if file_name == 'abc.jpg' else {'result': {'results': []}}

    def add_asset_to_folder(asset_id, folder_id, netx_env=None):
        calls.append(('add_asset_to_folder', asset_id, folder_id, netx_env))
        return {'result': {'folders': [{'path': 'Botany'}], 'file': {'name': 'abc.jpg'}}}

    def get_folder_by_path(folder_path, data_to_get=None, netx_env=None):
        calls.append(('get_folder_by_path', folder_path, netx_env))
        return {'result': {'id': len(folder_path)}} if folder_path else {'error': 'x'}

    monkeypatch.setattr(netx_add_folder.time, 'sleep', lambda _: None)
    monkeypatch.setattr(netx_add_folder.un, 'netx_get_asset_by_filename',
                        get_asset_by_filename)
    monkeypatch.setattr(netx_add_folder.un, 'netx_add_asset_to_folder', add_asset_to_folder)
    monkeypatch.setattr(netx_add_folder.un, 'netx_get_folder_by_path', get_folder_by_path)
    return calls


def test_add_to_folder_adds_the_asset(netx_calls):
    '''An asset not yet in the folder is added'''

    netx_add_folder.add_to_folder({'file': 'abc.jpg', 'pathAdd': 'Botany'}, {'Botany': 5},
                                  'TEST')

    assert ('add_asset_to_folder', 11, 5, 'TEST') in netx_calls


def test_add_to_folder_skips_assets_already_there(netx_calls):
    '''An asset already in the folder is left alone'''

    netx_add_folder.add_to_folder({'file': 'abc.jpg', 'pathAdd': 'Botany'}, {'Botany': 1},
                                  'TEST')

    assert not [call for call in netx_calls if call[0] == 'add_asset_to_folder']


def test_add_to_folder_skips_missing_assets_and_folders(netx_calls):
    '''A missing asset or folder is logged, not added'''

    netx_add_folder.add_to_folder({'file': 'missing.jpg', 'pathAdd': 'Botany'},
                                  {'Botany': 5}, 'TEST')
    netx_add_folder.add_to_folder({'file': 'abc.jpg', 'pathAdd': 'Nowhere'},
                                  {'Botany': 5}, 'TEST')

    assert not [call for call in netx_calls if call[0] == 'add_asset_to_folder']


def test_get_unique_folder_id_list(netx_calls):
    '''Each folder is looked up once; a failed lookup is left out'''

    rows = [{'pathAdd': 'Botany'}, {'pathAdd': 'Botany'}, {'pathAdd': 'Zoology/Birds'},
            {'pathAdd': ''}]

    folder_ids = netx_add_folder.get_unique_folder_id_list(rows, 'TEST')

    assert folder_ids == {'Botany': 6, 'Zoology/Birds': 13}
    assert len([call for call in netx_calls if call[0] == 'get_folder_by_path']) == 3
