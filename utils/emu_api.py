'''
Functions for using the EMu REST API (emurestapi)
- emurestapi docs - https://help.emu.axiell.com/emurestapi/latest/
- Reminder: set 'EMU' variables in your .env (see '.env.example')

Each public function signs in, makes its requests, and signs out again by deleting only
its own token, so it never ends another program's session (each token holds one of EMu's
licensed sessions). For many requests in a row, use emu_api_session() to share one token:

    with emu_api_session(emu_env='TEST') as emu:
        response = emu_api_send(emu, 'GET', 'emultimedia/1213735')
'''

from __future__ import annotations

import base64
import contextlib
import datetime
import functools
import json
import logging
import os
import re
import urllib.parse
import requests
from utils import setup


LOGGER = logging.getLogger(__name__)

# Seconds to connect, and to wait for a response
REQUEST_TIMEOUT = (30, 300)
# Seconds to connect, and to wait for a media file
MEDIA_TIMEOUT = (30, 900)

RANGE_FIELD_TYPES = ['date', 'time', 'integer', 'float', 'latitude', 'longitude']
MEDIA_CATEGORIES = ['media', 'resolution', 'supplementary']


class EMuApiError(RuntimeError):
    '''The EMu REST API returned an error, or could not be reached'''


def _check(response, doing:str):
    '''Raise EMuApiError if a response is an error'''

    if response.status_code >= 300:
        raise EMuApiError(
            f'Check API & config - {doing} - response status code {response.status_code}'
            f' | {response.reason} | text: {(response.text or "")[:300]}'
            )


def emu_api_resolve_env(config:dict=None, emu_env:str=None) -> str:
    '''The EMu env to use: emu_env if given, else EMU_ENV in .env, else TEST'''

    if emu_env is None and config is not None:
        emu_env = config.get('EMU_ENV')

    return 'LIVE' if emu_env == 'LIVE' else 'TEST'


def emu_api_base_url(config:dict, emu_env:str) -> str:
    '''The API base URL (with tenant) for the LIVE or TEST EMu'''

    prefix = '' if emu_env == 'LIVE' else 'TEST_'
    base_uri = config.get(prefix + 'EMU_API_BASE_URL')
    if not base_uri:
        raise EMuApiError(f'No EMu API URL: check {prefix}EMU_API_BASE_URL in .env')

    return base_uri if base_uri.endswith('/') else base_uri + '/'


def emu_api_get_token(
    config:dict=None,
    user_id:str=None,
    user_pw:str=None,
    emu_env:str=None
    ) -> str:
    '''
    Signs in and returns the "Bearer ..." token from the Authorization header.
    emu_env picks the LIVE or TEST API; when None, EMU_ENV in .env decides.
    '''

    if config is None:
        config = setup.get_config_dams_netx()

    emu_env = emu_api_resolve_env(config, emu_env)
    prefix = '' if emu_env == 'LIVE' else 'TEST_'
    base_uri = emu_api_base_url(config, emu_env)

    credentials = {
        "username": user_id if user_id is not None else config.get(prefix + 'EMU_API_ID'),
        "password": user_pw if user_pw is not None else config.get(prefix + 'EMU_API_PW'),
    }

    try:
        response = requests.post(
            url=base_uri + "tokens",
            headers=emu_api_setup_headers(),
            json=credentials,
            timeout=REQUEST_TIMEOUT,
            )
    except requests.RequestException as err:
        raise EMuApiError(f'Could not reach the EMu API to sign in: {err}') from err

    if response.status_code == 201 and 'Authorization' in response.headers:
        return response.headers['Authorization']

    _check(response, 'signing in')
    raise EMuApiError('The EMu API sign-in returned no token')


def emu_api_token_id(auth_token:str) -> str:
    '''
    A token's id, from its "jti" claim: "emu:/fmnh/tokens/ca34...7a2" gives "ca34...7a2".
    The id stays the same when the token is renewed.
    '''

    try:
        payload = auth_token.split(' ', 1)[-1].split('.')[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
        jti = claims['jti']
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as err:
        raise EMuApiError('The EMu API token has no id (jti claim) to sign out with') from err

    return str(jti).rsplit('/', 1)[-1]


def emu_api_delete_tokens(
        config:dict=None,
        headers:dict=None,
        token_to_delete:str=None,
        emu_env:str=None,
        all_tokens:bool=False,
        ):
    '''
    Signs out: deletes one token -- token_to_delete (an id), or else the token in
    headers['Authorization'].
    https://help.emu.axiell.com/emurestapi/latest/04-Resources-Tokens.html

    Only with all_tokens=True does it call DELETE /{tenant}/tokens, which ends EVERY
    session of the account (for an admin account, everyone's) -- including any other
    sync running at the same time.
    '''

    if config is None:
        config = setup.get_config_dams_netx()

    emu_env = emu_api_resolve_env(config, emu_env)
    base_uri = emu_api_base_url(config, emu_env)

    if headers is None:
        headers = emu_api_setup_headers()

    if all_tokens:
        uri = base_uri + "tokens"
    else:
        if token_to_delete is None:
            token_to_delete = emu_api_token_id(headers.get('Authorization'))
        uri = base_uri + "tokens/" + urllib.parse.quote(token_to_delete, safe='')

    try:
        response = requests.delete(url=uri, headers=headers, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as err:
        raise EMuApiError(f'Could not reach the EMu API to sign out: {err}') from err

    _check(response, 'signing out')


def emu_api_setup_headers(headers:dict=None, emu_api_token:str=None) -> dict:
    '''
    Sets up the required default headers for using the emurestapi.
    Allows for overriding the headers
    '''

    if headers is not None:
        return headers

    headers = {
        'Content-Type': 'application/json',
        'Prefer': 'representation=minimal'
    }

    if emu_api_token is not None:
        headers['Authorization'] = emu_api_token

    return headers


def emu_api_setup_request(config:dict=None, headers:dict=None, emu_env:str=None) -> dict:
    '''
    Signs in. Returns the config, env, base url, and headers (with the token).
    The caller must sign out: use emu_api_session(), or emu_api_delete_tokens().
    '''

    if config is None:
        config = setup.get_config_dams_netx()

    emu_env = emu_api_resolve_env(config, emu_env)
    base_uri = emu_api_base_url(config, emu_env)

    emu_api_token = emu_api_get_token(config=config, emu_env=emu_env)

    headers = emu_api_setup_headers(headers=headers, emu_api_token=emu_api_token)

    return {'config': config, 'emu_env': emu_env, 'base_url': base_uri, 'headers': headers}


@contextlib.contextmanager
def emu_api_session(emu_env:str=None, config:dict=None, headers:dict=None):
    '''
    Sign in, yield the request setup (see emu_api_setup_request), and always sign out
    again, deleting only this session's token.
    '''

    emu = emu_api_setup_request(config=config, headers=headers, emu_env=emu_env)
    try:
        yield emu
    finally:
        try:
            emu_api_delete_tokens(config=emu['config'], headers=emu['headers'],
                                  emu_env=emu['emu_env'])
        except EMuApiError as err:
            # The token times out by itself; don't hide the error that brought us here
            LOGGER.warning('Signing out of the EMu API failed: %s', err)


def emu_api_send(emu:dict, method:str, path:str, **kwargs):
    '''
    Send one request in a session from emu_api_session(), and keep the renewed token
    that EMu returns with each response.
    '''

    kwargs.setdefault('timeout', REQUEST_TIMEOUT)
    headers = dict(emu['headers'])
    headers.update(kwargs.pop('headers', None) or {})

    try:
        response = requests.request(method, emu['base_url'] + path, headers=headers, **kwargs)
    except requests.RequestException as err:
        raise EMuApiError(f'Could not reach the EMu API for {method} {path}: {err}') from err

    renewed = response.headers.get('Authorization', '')
    if renewed.startswith('Bearer '):
        emu['headers']['Authorization'] = renewed

    return response


def emu_api_get_resources(emu_env:str=None):
    '''
    Returns a nested dict where dict['matches'] lists
    the current resources (EMu tables) available on the API.
    '''

    with emu_api_session(emu_env=emu_env) as emu:
        response = emu_api_send(emu, 'GET', 'resources')

    _check(response, 'listing resources')
    return response.json()


def emu_api_check_resource(emu_table:str=None, emu_env:str=None):
    '''Returns True if an input resource exists on the API'''

    if emu_table is None:
        raise ValueError('Check emu_table -- it should be a string (e.g. "ecatalogue"), not None')

    check_resources = emu_api_get_resources(emu_env=emu_env)
    resource_tables = [re.sub(r'(.+/)*', '', resource['id'])
                       for resource in check_resources.get('matches') or []]

    if emu_table not in resource_tables:
        raise EMuApiError(
            f'Check emu_table {emu_table} -- not in list of emurestapi resources {resource_tables}'
            )

    return True


@functools.lru_cache(maxsize=64)
def _cached_schema(emu_table:str, emu_env:str) -> str:
    '''A table's schema as JSON text, fetched once per run'''

    with emu_api_session(emu_env=emu_env) as emu:
        response = emu_api_send(emu, 'GET', 'resources/' + emu_table)

    _check(response, f'getting the schema of {emu_table}')
    return response.text


def emu_api_get_schema(emu_table:str=None, emu_env:str=None):
    '''
    Returns a nested dict with the schema and field-types for a given EMu table.
    Schemas are cached for the rest of the run.
    '''

    if emu_table is None or len(emu_table) < 1:
        raise ValueError(
            'Check emu_table -- enter a valid table-name (e.g. "eparties"), not None or ""'
            )

    return json.loads(_cached_schema(emu_table, emu_env or 'TEST'))


def emu_api_field_type_from_schema(table_schema:dict, emu_field:str, emu_table:str='') -> str:
    '''
    Returns data-type (e.g. 'string' or 'array') or data-format
    (e.g. 'integer' or 'date') for a column, from a table schema
    '''

    emu_field = re.sub(r'_tab$|0$', '', emu_field)
    properties = (table_schema.get('data') or {}).get('properties') or {}

    # Grouped fields are nested in "..._grp" properties
    group_field_dict = {}
    for field, props in properties.items():
        if field.find('_grp') > 0:
            for subgroup_field in ((props.get('items') or {}).get('properties') or {}):
                group_field_dict[subgroup_field] = field

    if emu_field in properties:
        table_field_props = properties[emu_field]

    elif emu_field in group_field_dict:
        group = group_field_dict[emu_field]
        table_field_props = properties[group]['items']['properties'][emu_field]

    else:
        raise EMuApiError(
            f'Check EMu field {emu_field} & table {emu_table} - '
            f'field not found in table or groups {sorted(set(group_field_dict.values()))}.'
            )

    field_type = table_field_props.get('type')
    if 'format' in table_field_props:
        field_type = re.sub(r'^partial\-', '', table_field_props['format'])
        field_type = re.sub(r'^uri$', 'integer', field_type)

    return field_type


def emu_api_check_field_type(
    emu_table:str=None,
    emu_field:str=None,
    emu_env:str=None
    ) -> str:
    '''
    Returns data-type (e.g. 'string' or 'array') and data-format
    (e.g. 'integer' or 'partial-date') for a given table & column
    '''

    table_schema = emu_api_get_schema(emu_table=emu_table, emu_env=emu_env)
    return emu_api_field_type_from_schema(table_schema, emu_field, emu_table)


def emu_api_build_filter(
    search_field:str=None,
    operator:str='contains',
    search_value_single=None,
    search_value_range:list=None,
    ) -> dict:
    '''
    Build an emurestapi search filter.
    https://help.emu.axiell.com/emurestapi/latest/05-Appendices-Query.html
    - search_value_range is [min, max]; use [min, None] or [None, max] for open ranges.
    - Date ranges ("YYYY-MM-DD") get "mode": "date".
    '''

    if search_field is None:
        return {}

    if search_value_range is not None:
        if not isinstance(search_value_range, (list, tuple)) or len(search_value_range) != 2:
            raise ValueError(
                f'Check that search_value_range {search_value_range} is a list: [min, max]'
                )

        minimum, maximum = search_value_range
        if minimum is None and maximum is None:
            raise ValueError(
                f'Check search_value_range {search_value_range} - give a min and/or a max'
                )

        search_range = {}
        if minimum is not None:
            search_range["gte"] = minimum
        if maximum is not None:
            search_range["lte"] = maximum

        check_mode = minimum if minimum is not None else maximum
        if re.match(r'^\d{4}-\d{1,2}-\d{1,2}$', str(check_mode)):
            search_range["mode"] = "date"

        return {"AND": [{f"data.{search_field}": {"range": search_range}}]}

    if search_value_single is not None:
        return {"AND": [{f"data.{search_field}": {operator: {"value": search_value_single}}}]}

    return {}


def emu_api_search(emu:dict, emu_table:str, query:dict, limit:int=None) -> dict:
    '''
    Search a table in a session from emu_api_session(). Uses POST with
    "X-HTTP-Method-Override: GET", as the API docs recommend, so a long filter isn't
    cut off by URL length limits. Returns the response: {"hits": N, "matches": [...]}.
    '''

    form = {'filter': json.dumps(query)}
    if limit is not None:
        form['limit'] = str(limit)

    response = emu_api_send(
        emu, 'POST', emu_table,
        headers={'X-HTTP-Method-Override': 'GET',
                 'Content-Type': 'application/x-www-form-urlencoded'},
        data=form,
        )

    _check(response, f'searching {emu_table}')
    return response.json()


def emu_api_query_text(
    emu_table:str=None,
    search_field:str=None,
    operator:str='contains',
    search_value_single:str=None,
    search_value_range:list=None,
    emu_env:str=None
    ) -> dict:
    '''
    Queries emurestapi for search field/value, and returns a nested dict
    where dict['matches'] is the list of matching records.
    For search_value_range, format input as [min,max].
    - For "greater than" ranges, use [min,None];
    - For "less than" ranges, use [None,max]
    - For date-ranges, format as "YYYY-MM-DD"
    '''

    if search_field is not None and search_value_range is not None:
        search_field_type = emu_api_check_field_type(
            emu_table=emu_table, emu_field=search_field, emu_env=emu_env
            )
        if search_field_type not in RANGE_FIELD_TYPES:
            raise ValueError(
                f'Check search_field {search_field} - for range-search, type '
                f'{search_field_type} is not in allowed types {RANGE_FIELD_TYPES}'
                )

    query = emu_api_build_filter(search_field, operator, search_value_single,
                                 search_value_range)
    LOGGER.info('Searching %s with %s', emu_table, query)

    with emu_api_session(emu_env=emu_env) as emu:
        return emu_api_search(emu, emu_table, query)


def emu_api_query_numeric(
    emu_table:str=None,
    search_field:str=None,
    operator:str='exact',
    search_value_single:str=None,
    search_value_range:str=None,
    emu_env:str=None
    ) -> dict:
    '''
    Queries emurestapi for numeric search field/value, and returns a nested dict
    where dict['matches'] is the list of matching records
    '''

    allowed_ops = ['exact', 'exists', 'range']

    if operator not in allowed_ops:
        raise ValueError(f'Check operator "{operator}" - Must be one of {allowed_ops}')

    return emu_api_query_text(
        emu_table=emu_table,
        search_field=search_field,
        operator=operator,
        search_value_single=search_value_single,
        search_value_range=search_value_range,
        emu_env=emu_env)


def emu_api_get_record_by_irn(
    emu_table:str=None,
    search_field:str='irn',
    operator:str='exact',
    search_value_single:str=None,
    emu_env:str=None
    ) -> dict:
    '''
    Queries emurestapi for an irn in a specified table, and returns a nested dict
    where dict['matches'] is the list of matching records.
    '''

    allowed_ops = ['exact', 'exists', 'range']

    if operator not in allowed_ops:
        raise ValueError(f'Check operator "{operator}" - Must be one of {allowed_ops}')

    return emu_api_query_text(
        emu_table=emu_table,
        search_field=search_field,
        operator=operator,
        search_value_single=search_value_single,
        emu_env=emu_env)


def emu_api_add_record(emu_table:str=None, new_emu_record:dict=None, emu_env:str=None):
    '''Add a new EMu record, given a json dict of EMu fields:values for the given EMu table'''

    if not isinstance(new_emu_record, dict) or not new_emu_record:
        raise ValueError('Check new_emu_record -- it should be a non-empty dict of fields:values')

    with emu_api_session(emu_env=emu_env) as emu:
        response = emu_api_send(emu, 'POST', emu_table, json=new_emu_record)

    _check(response, f'adding a record to {emu_table}')
    return response.json()


def emu_api_patch_operations(emu_record:dict, operation:str='add') -> list:
    '''
    JSON Patch operations to set each {"field": value} in emu_record.
    https://help.emu.axiell.com/emurestapi/latest/05-Appendices-Patch.html
    '''

    allowed_operations = ['add', 'replace', 'remove', 'copy', 'move', 'test']
    if operation not in allowed_operations:
        raise ValueError(f'Check operation "{operation}" - Must be one of {allowed_operations}')

    operations = []
    for field, value in emu_record.items():
        patch = {"op": operation, "path": f'/{field}'}
        if operation != 'remove':
            patch["value"] = value
        operations.append(patch)

    return operations


def emu_api_update_record(
        emu_table:str=None,
        emu_irn:int=None,
        operation:str='add',
        emu_record:dict=None,
        emu_env:str=None
        ):
    '''
    Update EMu record (specified by table + irn).
    For the 'emu_record' arg, provide updated data formatted as:
      {'field1':'new-value1','field2':'new-value2'}
    Give a table (_tab) field's value as a list.

    (from https://help.emu.axiell.com/emurestapi/latest/05-Appendices-Patch.html )
        Allowed 'operation' values include:
            - add, replace, remove, copy, move, test
    '''

    if not emu_record:
        raise ValueError('Check emu_record -- it should be a non-empty dict of fields:values')

    operations = emu_api_patch_operations(emu_record, operation)

    with emu_api_session(emu_env=emu_env) as emu:
        response = emu_api_send(emu, 'PATCH', f'{emu_table}/{emu_irn}', json=operations)

    _check(response, f'updating {emu_table} {emu_irn}')
    return response.json()


def emu_api_media_id(mm_irn, category:str, mime_type:str, mime_format:str,
                     identifier:str) -> str:
    '''The URL path of a media file: "media/{irn}:{category}:{type}:{format}:{identifier}"'''

    if category not in MEDIA_CATEGORIES:
        raise ValueError(f'Check category "{category}" - Must be one of {MEDIA_CATEGORIES}')

    media_id = f'{mm_irn}:{category}:{mime_type}:{mime_format}:{identifier}'
    return 'media/' + urllib.parse.quote(media_id, safe=':')


def emu_api_get_media(mm_irn:str=None, category:str='media', emu_env:str=None,
                      dest_dir:str=None):
    '''
    Retrieve a Multimedia record's main media file and save it in dest_dir (default:
    EMU_FILE_OUT, or TEST_EMU_FILE_OUT for TEST). Returns the saved file's path, or None
    if the record has no file.
    '''

    if category not in MEDIA_CATEGORIES:
        raise ValueError(f'Check category "{category}" - Must be one of {MEDIA_CATEGORIES}')

    with emu_api_session(emu_env=emu_env) as emu:
        response = emu_api_send(emu, 'GET', f'emultimedia/{mm_irn}')
        _check(response, f'getting emultimedia {mm_irn}')
        data = response.json().get('data') or {}

        mul_identifier = data.get('MulIdentifier')
        if mul_identifier is None:
            LOGGER.warning('No file found for IRN %s', mm_irn)
            return None

        path = emu_api_media_id(mm_irn, category, data.get('MulMimeType'),
                                data.get('MulMimeFormat'), mul_identifier)

        if dest_dir is None:
            prefix = '' if emu['emu_env'] == 'LIVE' else 'TEST_'
            dest_dir = emu['config'].get(prefix + 'EMU_FILE_OUT') or '.'

        os.makedirs(dest_dir, exist_ok=True)
        file_path = os.path.join(dest_dir, os.path.basename(mul_identifier))

        with emu_api_send(emu, 'GET', path, stream=True, timeout=MEDIA_TIMEOUT) as media:
            _check(media, f'downloading {path}')
            with open(file_path, 'wb') as file:
                for chunk in media.iter_content(1024 * 1024):
                    file.write(chunk)

    LOGGER.info('%s - saved EMu media %s', datetime.datetime.now(), file_path)
    return file_path


def emu_api_ingest_media(mm_irn:int, media_file_path:str, emu_env:str=None):
    '''
    Attach a media file to an existing EMu Multimedia record. media_file_path is a path
    on the EMu API server, which the server copies the file from.
    https://help.emu.axiell.com/emurestapi/latest/04-Resources-Media.html
    '''

    with emu_api_session(emu_env=emu_env) as emu:
        response = emu_api_send(emu, 'PUT', f'media/{mm_irn}',
                                json={"file": media_file_path}, timeout=MEDIA_TIMEOUT)

    _check(response, f'attaching {media_file_path} to emultimedia {mm_irn}')


def emu_api_ingest_media_http(mm_irn:int, media_path:str, media_name:str, emu_env:str=None):
    '''Upload a local media file (HTTP multipart) to an existing EMu Multimedia record'''

    with emu_api_session(emu_env=emu_env) as emu:
        # requests sets the multipart Content-Type, with its boundary
        emu['headers'].pop('Content-Type', None)

        with open(os.path.join(media_path, media_name), 'rb') as file:
            response = emu_api_send(emu, 'PUT', f'media/{mm_irn}',
                                    files={"file": (media_name, file)},
                                    timeout=MEDIA_TIMEOUT)

    _check(response, f'uploading {media_name} to emultimedia {mm_irn}')
