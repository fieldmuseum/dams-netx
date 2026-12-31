'''
A client and helper functions for the NetX JSON-RPC API
- NetX API docs - https://developer.netx.net

New code should use NetXClient, which keeps one HTTP session, applies timeouts, pages
through searches and raises NetXApiError when NetX reports an error:

    netx = NetXClient.from_config(netx_env='TEST')
    for asset in netx.iter_query([exact_clause('fileName', 'abc.jpg')], ['asset.id']):
        ...

The module-level netx_* functions are kept, with their signatures, for the existing scripts.
They return NetX's whole JSON-RPC response, so a JSON-RPC error comes back as a dict with an
"error" key, as before. They raise NetXApiError only when NetX can't be reached or answers
with an HTTP error.
'''

from __future__ import annotations

import datetime
import logging
import os
import re
from typing import Iterator, Optional
import requests
from utils import setup


LOGGER = logging.getLogger(__name__)

# Seconds to connect, and to wait for a response
REQUEST_TIMEOUT = (30, 300)
# Seconds to connect, and to wait for a file to upload or download
FILE_TIMEOUT = (30, 1800)
FILE_CHUNK = 1024 * 1024

# JSON-RPC request id; NetX echoes it back
REQUEST_ID = '1234'

# Rows per page when paging through a search
DEFAULT_PAGE_SIZE = 100

# System fields that getAssetsByQuery searches with "field"; any other name is a custom
# "attribute". See https://developer.netx.net/#search
NETX_SYSTEM_FIELDS = (
    "assetId", "creationDate", "fileChecksum", "fileHeight", "fileName", "fileSize",
    "fileType", "fileWidth", "importDate", "keywords", "modDate", "name",
    )

# URL suffixes for file retrieval; see https://developer.netx.net/#file-retrieval-methods
FILE_VARIANTS = {
    "original": "",
    "zoom": "/zoom",
    "preview": "/preview",
    "thumbnail": "/thumbnail",
    }

DEFAULT_ASSET_DATA = ["asset.id", "asset.base", "asset.file", "asset.folders"]


class NetXApiError(RuntimeError):
    '''NetX could not be reached, answered with an HTTP error, or returned a JSON-RPC
    error. `code` and `data` hold the JSON-RPC error's fields, when there is one.'''

    def __init__(self, message:str, code:Optional[int]=None, data=None):
        super().__init__(message)
        self.code = code
        self.data = data


def netx_api_setup_headers(headers:dict=None, netx_api_token:str=None) -> dict:
    '''
    Sets up the required default headers for using the NetX API.
    Allows for overriding the headers
    '''

    if headers is not None:
        return headers

    if not netx_api_token:
        raise NetXApiError('No NetX API token: check NETX_API_TOKEN / TEST_NETX_API_TOKEN')

    return {'Authorization': 'apiToken ' + netx_api_token}


def netx_api_setup_request_body(method:str=None, params:list=None) -> dict:
    '''Sets up the JSON-RPC 2.0 request object for the NetX API.'''

    request_object = {
        'jsonrpc': '2.0',
        'id': REQUEST_ID,
        }

    if method is not None:
        # JSON-RPC requires a string here (an earlier version sent a 1-item tuple)
        request_object['method'] = method

    request_object['params'] = params

    return request_object


def netx_api_setup_request(config:dict=None, headers:dict=None, netx_env:str=None) -> dict:
    '''Performs initial checks on a request. Returns the config, base url, and headers.'''

    if config is None:
        config = setup.get_config_dams_netx()

    if netx_env is None:
        netx_env = "TEST"

    prefix = '' if netx_env == "LIVE" else 'TEST_'

    netx_base_url = config.get(prefix + 'NETX_API_BASE_URL')
    if not netx_base_url:
        raise NetXApiError(f'No NetX API URL: check {prefix}NETX_API_BASE_URL in .env')

    headers = netx_api_setup_headers(
        headers=headers,
        netx_api_token=config.get(prefix + 'NETX_API_TOKEN'),
        )

    return {'config': config, 'base_url': netx_base_url, 'headers': headers}


def _response_json(response) -> dict:
    '''A response's JSON, or its HTTP status and text when it has none'''

    try:
        return response.json()
    except ValueError:
        return {'status_code': response.status_code, 'text': response.text}


def _check_http(response, doing:str):
    '''Raise NetXApiError if a response is an HTTP error'''

    if response.status_code >= 400:
        payload = _response_json(response)
        error = payload.get('error') if isinstance(payload, dict) else None
        if isinstance(error, dict):
            raise NetXApiError(
                f"NetX API error {doing}: HTTP {response.status_code}: "
                f"{error.get('code')} {error.get('message')}",
                code=error.get('code'), data=error.get('data'))
        raise NetXApiError(
            f'NetX API error {doing}: HTTP {response.status_code}: '
            f'{(response.text or "")[:300]}')


def exact_clause(field_or_attribute:str, value, operator:str='and') -> dict:
    '''A getAssetsByQuery clause for an exact match on a system field or custom attribute'''

    key = 'field' if field_or_attribute in NETX_SYSTEM_FIELDS else 'attribute'
    return {'operator': operator, 'exact': {key: field_or_attribute, 'value': value}}


def range_clause(field_or_attribute:str, minimum=None, maximum=None,
                 include_min:bool=False, include_max:bool=False,
                 operator:str='and') -> dict:
    '''A getAssetsByQuery clause for a range. Give dates as epoch milliseconds (see
    convert_date_for_netx).'''

    key = 'field' if field_or_attribute in NETX_SYSTEM_FIELDS else 'attribute'
    return {'operator': operator,
            'range': {key: field_or_attribute, 'min': minimum, 'max': maximum,
                      'includeMin': include_min, 'includeMax': include_max}}


class NetXClient:
    '''One NetX API connection: a base URL, an API token and an HTTP session'''

    def __init__(self, base_url:str, api_token:str=None, headers:dict=None,
                 session=None, timeout=REQUEST_TIMEOUT):
        self.base_url = base_url if base_url.endswith('/') else base_url + '/'
        self.headers = netx_api_setup_headers(headers=headers, netx_api_token=api_token)
        self.session = session or requests.Session()
        self.timeout = timeout

    @classmethod
    def from_config(cls, config:dict=None, netx_env:str=None, headers:dict=None,
                    session=None):
        '''A client for the LIVE or (by default) TEST NetX that .env describes'''

        info = netx_api_setup_request(config=config, headers=headers, netx_env=netx_env)
        return cls(info['base_url'], headers=info['headers'], session=session)

    # # # JSON-RPC

    def call(self, method:str, params:list, raise_on_error:bool=True) -> dict:
        '''Call a JSON-RPC method and return NetX's whole response. With raise_on_error,
        a JSON-RPC error raises NetXApiError; otherwise it is returned.'''

        body = netx_api_setup_request_body(method=method, params=params)

        try:
            response = self.session.post(self.base_url + 'rpc/', json=body,
                                         headers=self.headers, timeout=self.timeout)
        except requests.RequestException as err:
            raise NetXApiError(f'Could not reach the NetX API for {method}: {err}') from err

        _check_http(response, f'calling {method}')
        payload = _response_json(response)

        error = payload.get('error') if isinstance(payload, dict) else None
        if raise_on_error and error:
            if isinstance(error, dict):
                raise NetXApiError(
                    f"NetX API error calling {method}: {error.get('code')} "
                    f"{error.get('message')}",
                    code=error.get('code'), data=error.get('data'))
            raise NetXApiError(f'NetX API error calling {method}: {error}')

        return payload

    def result(self, method:str, params:list):
        '''Call a JSON-RPC method and return its "result", raising on any error'''

        return self.call(method, params).get('result')

    def query_page(self, query:list, data:list=None, start:int=0,
                   size:int=DEFAULT_PAGE_SIZE, sort:dict=None,
                   raise_on_error:bool=True) -> dict:
        '''One page of getAssetsByQuery. `query` is a list of clauses, as made by
        exact_clause and range_clause.'''

        options = {'page': {'startIndex': start, 'size': size},
                   'data': data or ['asset.id']}
        if sort:
            options['sort'] = sort

        return self.call('getAssetsByQuery', [{'query': query}, options],
                         raise_on_error=raise_on_error)

    def iter_query(self, query:list, data:list=None, page_size:int=DEFAULT_PAGE_SIZE,
                   sort:dict=None, max_results:int=None) -> Iterator[dict]:
        '''Yield every asset a search finds, a page at a time. An asset seen on an
        earlier page (as can happen if assets change mid-search) is not yielded again.'''

        seen = set()
        start = 0
        yielded = 0

        while True:
            result = self.query_page(query, data=data, start=start, size=page_size,
                                     sort=sort).get('result') or {}
            assets = result.get('results') or []

            for asset in assets:
                key = asset.get('id', id(asset))
                if key in seen:
                    continue
                seen.add(key)
                yield asset
                yielded += 1
                if max_results is not None and yielded >= max_results:
                    return

            start += len(assets)
            total = result.get('size')
            if not assets or (total is not None and start >= total):
                return

    def query(self, query:list, data:list=None, page_size:int=DEFAULT_PAGE_SIZE,
              sort:dict=None, max_results:int=None) -> dict:
        '''Every asset a search finds, in getAssetsByQuery's response shape:
        {"result": {"results": [...], "size": N}}. A JSON-RPC error is returned, as the
        module-level functions always have.'''

        first = self.query_page(query, data=data, start=0, size=page_size, sort=sort,
                                raise_on_error=False)
        if first.get('error') or not isinstance(first.get('result'), dict):
            return first

        total = first['result'].get('size')
        results = list(first['result'].get('results') or [])

        if total is None or len(results) < total:
            results = list(self.iter_query(query, data=data, page_size=page_size,
                                           sort=sort, max_results=max_results))
        elif max_results is not None:
            results = results[:max_results]

        return {'result': {'results': results, 'size': total}}

    def get_assets(self, asset_ids:list, data:list=None) -> list:
        '''Assets by id; see https://developer.netx.net/#getassets'''

        return self.result('getAssets', [list(asset_ids), {'data': data or ['asset.base']}])

    def get_asset_attributes(self, asset_id:int) -> dict:
        '''An asset's custom attributes, as {"Name": ["value", ...]}'''

        return self.result('getAssetAttributes', [asset_id]) or {}

    def set_asset_attributes(self, asset_id:int, attributes:dict) -> dict:
        '''Set custom attributes, given as {"Name": ["value", ...]}. NetX's updateAsset
        changes only an asset's name and file name; attributes need this method.
        See https://developer.netx.net/#setassetattributes'''

        return self.result('setAssetAttributes', [asset_id, attributes])

    def _all_pages(self, method:str, params:list, page_size:int=DEFAULT_PAGE_SIZE) -> list:
        '''Every item of a paged method whose last parameter is {"page": ...} and whose
        result is {"results": [...], "size": total}'''

        items = []
        while True:
            page = {'page': {'startIndex': len(items), 'size': page_size}}
            result = self.result(method, params + [page]) or {}
            found = result.get('results') or []
            items.extend(found)
            if not found or len(items) >= (result.get('size') or 0):
                return items

    def get_attributes(self) -> list:
        '''Every custom attribute's definition: name, type (TEXT, DATE, NUMERIC, ...),
        isMultivalue and so on. NetX allows this to Producers and above.
        See https://developer.netx.net/#getattributes'''

        return self._all_pages('getAttributes', [])

    def get_groups_by_user(self, user_id:int) -> list:
        '''The groups a NetX user is in, as {"groupId": ..., "name": ...}.
        See https://developer.netx.net/#getgroupsbyuser'''

        return self._all_pages('getGroupsByUser', [int(user_id)])

    def get_folder_by_path(self, folder_path:str, data:list=None) -> dict:
        '''A folder, by its path; see https://developer.netx.net/#getfolderbypath'''

        return self.result('getFolderByPath',
                           [folder_path, {'data': data or ['folder.id', 'folder.base']}])

    # # # Files

    def send(self, http_method:str, uri_suffix:str, data:dict=None, file_path:str=None,
             json:dict=None) -> dict:
        '''Send a non-JSON-RPC request, such as a file import, and return its JSON (or its
        status and text if NetX returns none)'''

        url = self.base_url + uri_suffix.lstrip('/')
        doing = f'{http_method} {uri_suffix}'

        try:
            if file_path is not None:
                with open(file_path, 'rb') as file:
                    files = {'file': (os.path.basename(file_path), file)}
                    response = self.session.request(http_method, url, data=data,
                                                    files=files, headers=self.headers,
                                                    timeout=FILE_TIMEOUT)
            else:
                response = self.session.request(http_method, url, data=data, json=json,
                                                headers=self.headers,
                                                timeout=self.timeout)
        except requests.RequestException as err:
            raise NetXApiError(f'Could not reach the NetX API for {doing}: {err}') from err

        _check_http(response, doing)
        return _response_json(response)

    def import_asset(self, folder_id:int, file_path:str, file_name:str=None) -> dict:
        '''Upload a new asset to a folder; see https://developer.netx.net/#import-asset'''

        file_name = file_name or os.path.basename(file_path)
        return self.send('POST', 'import/asset',
                         data={'folderId': folder_id, 'fileName': file_name},
                         file_path=file_path)

    def reimport_asset(self, asset_id:int, file_path:str, file_name:str=None) -> dict:
        '''Replace an asset's file; see https://developer.netx.net/#reimport-asset'''

        file_name = file_name or os.path.basename(file_path)
        return self.send('PUT', f'import/asset/{asset_id}',
                         data={'fileName': file_name}, file_path=file_path)

    def download_file(self, asset_id:int, dest_path:str, variant:str='original') -> int:
        '''Save an asset's file to dest_path and return its size in bytes. It streams to
        a ".part" file first, so a failed download never leaves a partial file at
        dest_path. See https://developer.netx.net/#file-retrieval-methods'''

        if variant not in FILE_VARIANTS:
            raise ValueError(f'Check variant "{variant}": must be one of {list(FILE_VARIANTS)}')

        url = f'{self.base_url}file/asset/{asset_id}{FILE_VARIANTS[variant]}'
        part_path = dest_path + '.part'

        try:
            with self.session.get(url, headers=self.headers, stream=True,
                                  timeout=FILE_TIMEOUT) as response:
                _check_http(response, f'downloading asset {asset_id}')
                size = 0
                with open(part_path, 'wb') as part:
                    for chunk in response.iter_content(FILE_CHUNK):
                        part.write(chunk)
                        size += len(chunk)
        except requests.RequestException as err:
            _remove_quietly(part_path)
            raise NetXApiError(f'Could not download NetX asset {asset_id}: {err}') from err
        except BaseException:
            _remove_quietly(part_path)
            raise

        os.replace(part_path, dest_path)
        return size


def _remove_quietly(path:str):
    '''Remove a file if it exists'''

    if os.path.exists(path):
        os.remove(path)


# # # Module-level functions, kept for the existing scripts

def netx_api_make_request(
        method:str=None,
        params:list=None,
        headers=None,
        netx_env:str=None,
        uri_suffix:str=None,
        request:str=None,
        body:dict=None,
        file=None
        ) -> dict:
    '''
    Makes a request to the NetX API, and returns NetX's JSON response.
    - With no uri_suffix, calls JSON-RPC `method` with `params`.
    - With a uri_suffix (e.g. 'import/asset'), sends `body` as form fields and `file`
      (a path) as the upload, with POST or `request` ('put').
    '''

    client = NetXClient.from_config(netx_env=netx_env, headers=headers)

    if uri_suffix is None:
        return client.call(method, params, raise_on_error=False)

    http_method = (request or 'post').upper()
    return client.send(http_method, uri_suffix, data=body, file_path=file)


def netx_api_try_request(method:str, params:dict, headers:dict=None, netx_env:str=None) -> int:
    '''Tries a JSON-RPC request to the NetX API, and returns the HTTP status code'''

    netx_request = netx_api_setup_request(headers=headers, netx_env=netx_env)
    body = netx_api_setup_request_body(method, params)

    try:
        # NetX accepts JSON-RPC calls by POST only
        response = requests.post(netx_request['base_url'] + 'rpc/', json=body,
                                 headers=netx_request['headers'], timeout=(45, 90))
    except requests.RequestException as err:
        raise NetXApiError(f'Could not reach the NetX API for {method}: {err}') from err

    return response.status_code


def netx_remove_asset_from_folder(
        asset_id:int,
        folder_id:int,
        data_to_get:list=None,
        netx_env:str=None
        ) -> dict:
    '''
    In NetX, Removes an asset from a folder via the NetX API
    - Also returns the asset's id, name, filename, and folders.
    - See method help: https://developer.netx.net/#removeassetfromfolder
    '''

    params = [asset_id, folder_id, {"data": data_to_get or DEFAULT_ASSET_DATA}]

    return netx_api_make_request('removeAssetFromFolder', params, netx_env=netx_env)


def netx_add_asset_to_folder(
        asset_id:int,
        folder_id:int,
        data_to_get:list=None,
        netx_env:str=None
        ) -> dict:
    '''
    In NetX, Adds an asset to a folder via the NetX API
    - Also returns the asset's id, name, filename, and folders.
    - See method help: https://developer.netx.net/#addassettofolder
    '''

    params = [asset_id, folder_id, {"data": data_to_get or DEFAULT_ASSET_DATA}]

    return netx_api_make_request(method='addAssetToFolder', params=params, netx_env=netx_env)


def netx_get_folder_by_path(folder_path:str, data_to_get:list=None, netx_env:str=None) -> dict:
    '''
    Returns a dict that includes the NetX folder-id for a given NetX folder-path.
    - Also returns the folder name, description, path and child-folders.
    - See method help: https://developer.netx.net/#getfolderbypath
    '''

    if data_to_get is None:
        data_to_get = ["folder.id", "folder.base", "folder.children"]

    params = [folder_path, {"data": data_to_get}]

    return netx_api_make_request(method='getFolderByPath', params=params, netx_env=netx_env)


def netx_create_collection(
        collection_title:str,
        asset_id_list:list,
        data_to_get:list=None,
        netx_env:str=None
        ) -> dict:
    '''
    In NetX, create a collection of listed assets via the NetX API
    - Also returns the collections's id, name, and number of assets.
    - See method help: https://developer.netx.net/#createcollection
    '''

    if data_to_get is None:
        data_to_get = ["collection.id", "collection.base", "collection.permissions"]

    params = [{"title": collection_title}, asset_id_list, {"data": data_to_get}]

    return netx_api_make_request(method='createCollection', params=params, netx_env=netx_env)


def netx_delete_collection(collection_id:str=None, netx_env:str=None) -> dict:
    '''
    In NetX, delete ONE collection by its ID via the NetX API
    - See method help: https://developer.netx.net/#deletecollection
    '''

    return netx_api_make_request(method='deleteCollection', params=[collection_id],
                                 netx_env=netx_env)


def netx_get_collection(collection_id:str=None, data_to_get:list=None, netx_env:str=None) -> dict:
    '''
    In NetX, get ONE collection by its ID via the NetX API
    - Also returns the collections's id, name, and number of assets.
    - See method help: https://developer.netx.net/#getcollection
    '''

    if data_to_get is None:
        data_to_get = ["collection.id", "collection.base", "collection.permissions"]

    params = [collection_id, {"data": data_to_get}]

    return netx_api_make_request(method='getCollection', params=params, netx_env=netx_env)


def netx_get_collections(data_to_get:list=None, netx_env:str=None, size:int=None) -> dict:
    '''
    In NetX, get a page of a user's readable collections via the NetX API
    - Also returns the collections's id, name, and number of assets.
    - See method help: https://developer.netx.net/#getcollections
    '''

    if data_to_get is None:
        data_to_get = ["collection.id", "collection.base"]

    params = [{"page": {"startIndex": 0, "size": size or 8}, "data": data_to_get}]

    return netx_api_make_request(method='getCollections', params=params, netx_env=netx_env)


def netx_get_collections_by_user(user_id:int, netx_env:str=None) -> dict:
    '''
    In NetX, get collections to which a user has at least Viewer access
    - Also returns the collections's id, name, number of assets, permissions.
    - See method help: https://developer.netx.net/#getcollectionsbyuser
    '''

    return netx_api_make_request(method='getCollectionsByUser', params=[user_id, None],
                                 netx_env=netx_env)


def netx_update_collection(
        collection_id:int,
        collection_title:str,
        asset_id_list:list,
        data_to_get:list=None,
        netx_env:str=None
        ) -> dict:
    '''
    In NetX, update a collection via the NetX API
    - Also returns the collections's id, name, and number of assets.
    - See method help: https://developer.netx.net/#updatecollection
    '''

    if data_to_get is None:
        data_to_get = ["collection.id", "collection.base"]

    params = [
        {"id": collection_id, "title": collection_title},
        asset_id_list,
        {"data": data_to_get}
        ]

    return netx_api_make_request(method='updateCollection', params=params, netx_env=netx_env)


def netx_get_assets_by_collection(
        collection_id:int,
        data_to_get:list=None,
        netx_env:str=None
        ) -> dict:
    '''
    In NetX, get the assets in a collection via the NetX API
    - See method help: https://developer.netx.net/#getassetsbycollection
    '''

    params = [collection_id, {"data": data_to_get or ["asset.id"]}]

    return netx_api_make_request(method='getAssetsByCollection', params=params,
                                 netx_env=netx_env)


def netx_get_asset_by_id(
        id_list:list,
        data_to_get:list=None,
        netx_env:str=None
        ) -> dict:
    '''
    For a list of NetX asset IDs, returns a dict that includes NetX asset.base (default).
    Other asset-data can be returned also/instead -- see https://developer.netx.net/#getassets .

    - NOTE - NetX getAssetsByQuery is more flexible, if NetX asset ID is unknown.
    '''

    params = [id_list, {"data": data_to_get or ["asset.base"]}]

    return netx_api_make_request(method='getAssets', params=params, netx_env=netx_env)


def netx_get_asset_by_filename(
        file_name:str,
        data_to_get:list=None,
        netx_env:str=None
        ) -> dict:
    '''
    For a given filename, returns a dict that includes NetX asset.id (default).
    Other asset-data can be returned also/instead -- see https://developer.netx.net/#search.
    '''

    params = [
        {"query": [exact_clause("fileName", file_name)]},
        {"data": data_to_get or ["asset.id"]}
        ]

    return netx_api_make_request(method='getAssetsByQuery', params=params, netx_env=netx_env)


def netx_get_asset_by_field(
    search_field:str="fileChecksum",
    search_value:str=None,
    data_to_get:list=None,
    netx_test:str=None,
    criteria:str='exact',
    netx_env:str=None,
    max_results:int=None,
    ) -> dict:
    '''
    For a given basic/system field and value, returns a dict that includes NetX asset.id (default).
     - To search by a NetX system field, use camel case, e.g. "assetId" or "fileName"
     - To search by a custom attribute, match the frontend case, e.g. "IRN" or "Other Number"
    Other asset-data can be returned also/instead -- see https://developer.netx.net/#search.

    Every matching asset is returned (paged), unless max_results is set.
    `netx_test` is the old name for `netx_env`, kept for the scripts that use it.
    '''

    netx_env = netx_env or netx_test

    if criteria not in ("exact", "contains"):
        raise ValueError(f'Check search criteria "{criteria}": use "exact" or "contains"')

    key = "field" if search_field in NETX_SYSTEM_FIELDS else "attribute"
    if key == "field" and search_field.endswith("Date"):
        search_value = convert_date_for_netx(search_value)

    query = [{"operator": "and", criteria: {key: search_field, "value": search_value}}]

    client = NetXClient.from_config(netx_env=netx_env)
    return client.query(query, data=data_to_get or ["asset.id"], max_results=max_results)


def netx_get_asset_by_range(
    search_field:str="modDate",
    search_min:str=None,
    search_max:str=None,
    data_to_get:list=None,
    netx_test:str=None,
    netx_env:str=None,
    max_results:int=None,
    ) -> dict:
    '''
    For a given basic/system range-field and value,
    returns a dict that includes NetX asset.id (default).
    Other asset-data can be returned also/instead -- see https://developer.netx.net/#search.

    Leave the 'search_max' / 'search_min' value blank for greater than / less than searches.
    Every matching asset is returned (paged), unless max_results is set.
    `netx_test` is the old name for `netx_env`, kept for the scripts that use it.
    '''

    netx_env = netx_env or netx_test

    if search_field not in NETX_SYSTEM_FIELDS:
        LOGGER.warning('Searching custom attribute %s by range', search_field)
    elif search_field.endswith("Date"):
        if search_min is not None:
            search_min = convert_date_for_netx(search_min)
        if search_max is not None:
            search_max = convert_date_for_netx(search_max)

    query = [range_clause(search_field, search_min, search_max)]

    client = NetXClient.from_config(netx_env=netx_env)
    return client.query(query, data=data_to_get or ["asset.id"], max_results=max_results)


def netx_get_asset_attributes(
        id_list:list,
        netx_env:str=None
        ) -> dict:
    '''
    For a given NetX asset ID (list of int), returns a dict that includes all custom attributes.
    see https://developer.netx.net/#getassetattributes .
    '''

    return netx_api_make_request(method='getAssetAttributes', params=id_list,
                                 netx_env=netx_env)


def netx_set_asset_attributes(
        asset_id:int,
        attributes:dict,
        netx_env:str=None
        ) -> dict:
    '''
    Set an asset's custom attributes, given as {"Name": ["value", ...]}.
    see https://developer.netx.net/#setassetattributes .
    '''

    if not isinstance(attributes, dict):
        raise ValueError('Check attributes: should be a dict of {"Name": ["value", ...]}')

    return netx_api_make_request(method='setAssetAttributes', params=[asset_id, attributes],
                                 netx_env=netx_env)


def netx_update_asset(
        data_to_update:dict,
        data_to_get:list=None,
        netx_env:str=None
        ) -> dict:
    '''
    In NetX, Update an asset's name and/or file name via the NetX API
    - For custom attributes, use netx_set_asset_attributes; updateAsset doesn't set them.
    - Also returns the asset's id, name, filename, and folders.
    - See method help: https://developer.netx.net/#updateasset
    '''

    if data_to_update is None or not isinstance(data_to_update, dict):
        raise ValueError(
            f'Check data_to_update {data_to_update} - Input should be dict of netx-fields:values'
            )

    if 'id' not in data_to_update:
        raise ValueError(
            f'Check data_to_update {data_to_update} - it needs an "id": [netx-asset-id]'
            )

    params = [data_to_update, {"data": data_to_get or DEFAULT_ASSET_DATA}]

    return netx_api_make_request(method='updateAsset', params=params, netx_env=netx_env)


def netx_delete_asset(asset_id:int, netx_env:str=None) -> dict:
    '''
    CAREFUL: In NetX, Deletes an asset via the NetX API
    - Returns an empty object.
    - See method help: https://developer.netx.net/#deleteasset
    '''

    return netx_api_make_request('deleteAsset', [asset_id], netx_env=netx_env)


def convert_date_for_netx(date_string_raw:str) -> str:
    '''
    Convert a date-string from a "YYYY-M-D" (optionally "YYYY-M-D H:M:S") format,
    read as UTC, to NetX's milliseconds-since-epoch
    '''

    epoch = datetime.datetime.fromtimestamp(0, tz=datetime.timezone.utc)
    date_string_raw = str(date_string_raw)

    # parse H:M:S from date-string, if present
    time_pattern = r'(.*)(\s+)(\d{1,2}:\d{1,2}(:\d{1,2})*)(.*)'
    if re.match(time_pattern, date_string_raw) is not None:
        time_string_raw = re.sub(time_pattern, r'\g<3>', date_string_raw)
        date_string_raw = re.sub(time_pattern, r'\g<1>', date_string_raw)
        if time_string_raw.count(':') == 1:
            time_string_raw += ':00'
    else:
        time_string_raw = '00:00:00'

    if not re.match(r'^\d{4}-\d{1,2}-\d{1,2}$', date_string_raw):
        raise ValueError(f'Input date {date_string_raw} is not formatted in "YYYY-MM-DD"')

    date_ymd = datetime.datetime.strptime(f'{date_string_raw} {time_string_raw}+00:00',
                                          '%Y-%m-%d %H:%M:%S%z')
    LOGGER.debug('NetX date: %s', date_ymd)

    return str(int((date_ymd - epoch).total_seconds() * 1000))


def netx_import_asset(folder_id:int,
                      filepath:str,
                      filename:str,
                      netx_env:str=None
                      ) -> dict:
    '''
    In NetX, Imports a new asset to a folder via the NetX API.
    - See method help: https://developer.netx.net/#import-asset
    '''

    client = NetXClient.from_config(netx_env=netx_env)
    return client.import_asset(folder_id, filepath + filename, file_name=filename)


def netx_reimport_asset(
        asset_id:int,
        filepath:str,
        filename:str,
        data_to_get:list=None,
        netx_env:str=None
        ) -> dict:
    '''
    In NetX, Reimports (replaces the file of) an existing asset via the NetX API
    - data_to_get is ignored: the import endpoints don't take one. It is kept for callers.
    - See method help: https://developer.netx.net/#reimport-asset
    '''

    del data_to_get
    client = NetXClient.from_config(netx_env=netx_env)
    return client.reimport_asset(asset_id, filepath + filename, file_name=filename)


def netx_version_asset(
        asset_id:int,
        filename:str,
        data_to_get:list=None,
        netx_env:str=None
        ) -> dict:
    '''
    In NetX, checks in a previously uploaded file as a new version of an existing asset.
    - NetX's docs: the file "MUST have already been uploaded"; this call sends no file.
    - data_to_get is ignored: the import endpoints don't take one. It is kept for callers.
    - See method help: https://developer.netx.net/#version-asset
    '''

    del data_to_get
    return netx_api_make_request(netx_env=netx_env,
                                 uri_suffix=f'import/asset/{asset_id}/version',
                                 body={'fileName': filename})


def netx_import_view(asset_id:int,
                     filepath:str,
                     filename:str,
                     viewname:str=None,
                     description:str=None,
                     netx_env:str=None) -> dict:
    '''
    In NetX, Imports a new view and adds it to an existing asset via the NetX API.
    - See method help: https://developer.netx.net/#import-view
    '''

    file_data = {'fileName': filename, 'viewName': viewname, 'description': description}

    return netx_api_make_request(netx_env=netx_env,
                                 uri_suffix=f'import/asset/{asset_id}/view',
                                 body=file_data,
                                 file=filepath + filename)


def netx_get_groups_by_user(user_id:str, paging:list=None, netx_env:str=None) -> dict:
    '''
    For a given user ID, returns a list of NetX group IDs and names.
    The 'paging' argument should be a list of start-number, and results per page
    e.g. [0,30] starts for the first (0) result, and includes 30 results per page.
    See https://developer.netx.net/#getgroupsbyuser
    '''

    paging = paging or [0, 30]
    params = [user_id, {"page": {"startIndex": paging[0], "size": paging[1]}}]

    return netx_api_make_request(method='getGroupsByUser', params=params, netx_env=netx_env)


def netx_get_users_by_group(group_id:str, paging:list=None, netx_env:str=None) -> dict:
    '''
    For a given group ID, returns a list of NetX user IDs, levels, and names.
    The 'paging' argument should be a list of start-number, and results per page
    e.g. [0,70] starts for the first (0) result, and includes 70 results per page.
    See https://developer.netx.net/#getusersbygroup
    '''

    paging = paging or [0, 70]
    params = [group_id, {"page": {"startIndex": paging[0], "size": paging[1]}}]

    return netx_api_make_request(method='getUsersByGroup', params=params, netx_env=netx_env)


def netx_get_self(netx_env:str=None) -> dict:
    '''
    In NetX, gets user id of current api user
    - See method help: https://developer.netx.net/#getself
    '''

    return netx_api_make_request(method='getSelf', params=[None], netx_env=netx_env)


def netx_get_attributes(
        list_size:int=200,
        netx_env:str=None
        ) -> dict:
    '''
    In NetX, returns a dict that includes all custom attributes.
    see https://developer.netx.net/#getattributes .
    '''

    params = [{"page": {"startIndex": 0, "size": list_size}}]

    return netx_api_make_request(method='getAttributes', params=params, netx_env=netx_env)


def netx_get_view_id(
        asset_id:int=None,
        data_to_get:list=None,
        netx_env:str=None
        ):
    '''
    For a given NetX asset ID, returns the view id(s).
    See https://developer.netx.net/#getviewsbyasset .
    '''

    if data_to_get is None:
        data_to_get = ["view.id", "view.base", "view.file"]

    params = [asset_id, {"data": data_to_get}]

    return netx_api_make_request(method='getViewsByAsset', params=params, netx_env=netx_env)


def netx_retrieve_asset_file(
        asset_id:str=None,
        file_to_get:str=None,
        netx_env:str=None,
        dest_path:str=None,
        ):
    '''
    For a given NetX asset ID, download the "original" (default), "zoom", "preview" or
    "thumbnail" file. With dest_path, the file is saved there and its path returned;
    without it, the file's bytes are returned.
    See https://developer.netx.net/#file-retrieval-methods .
    '''

    file_to_get = file_to_get or "original"
    client = NetXClient.from_config(netx_env=netx_env)

    if dest_path is not None:
        client.download_file(asset_id, dest_path, variant=file_to_get)
        return dest_path

    if file_to_get not in FILE_VARIANTS:
        raise ValueError(f'Check file_to_get "{file_to_get}": must be one of '
                         f'{list(FILE_VARIANTS)}')

    url = f'{client.base_url}file/asset/{asset_id}{FILE_VARIANTS[file_to_get]}'
    try:
        response = client.session.get(url, headers=client.headers, timeout=FILE_TIMEOUT)
    except requests.RequestException as err:
        raise NetXApiError(f'Could not download NetX asset {asset_id}: {err}') from err

    _check_http(response, f'downloading asset {asset_id}')
    return response.content
