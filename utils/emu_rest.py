'''
A client for the EMu REST API, for the sync's own use

It follows https://github.com/fieldmuseum/emurestapi-examples:
- The token comes back in the Authorization header of the sign-in response, and every
  later response carries a renewed one. Each request sends the latest.
- A search is a POST with "X-HTTP-Method-Override: GET" and a form-encoded body.
- A session must always be signed out, since each token holds one of EMu's licensed
  sessions. Sign out by the token's id (its jti claim). DELETE /{tenant}/tokens with no id
  signs out every token of the account, and for the admin account, everyone's.

API docs: https://help.emu.axiell.com/emurestapi/latest/
'''

import base64
import json
import logging
import os
import urllib.parse
import requests


# Seconds to connect, and to wait for a response
REQUEST_TIMEOUT = (30, 300)
# The API server's own requestTimeout is 10 minutes by default
MEDIA_TIMEOUT = (30, 900)
MEDIA_CHUNK = 1024 * 1024


class EMuRestError(RuntimeError):
    '''The EMu REST API returned an error, or something it can't have meant'''


def irn_from_id(value) -> str:
    '''The irn in a record id or reference: "emu:/fmnh/emultimedia/1213735",
    {"id": "emu:/fmnh/emultimedia/1213735", ...} or 1213735 give "1213735"'''

    if isinstance(value, dict):
        value = value.get('id')
    if value is None:
        return ''
    return str(value).rsplit('/', 1)[-1]


def token_id(auth_token:str) -> str:
    '''A token's id, from its jti claim, e.g. "emu:/fmnh/tokens/ca34...7a2" gives
    "ca34...7a2". The id stays the same when the token is renewed.'''

    try:
        payload = auth_token.split(' ', 1)[-1].split('.')[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
        jti = claims['jti']
    except (IndexError, KeyError, TypeError, ValueError) as err:
        raise EMuRestError('The EMu API token has no id (jti claim) to sign out with') from err

    return str(jti).rsplit('/', 1)[-1]


class EMuRestClient:
    '''One signed-in session with the EMu REST API. Use it in a with-block, so it always
    signs out:

        with EMuRestClient.from_config(config) as emu:
            for record in emu.search('emultimedia', {...}):
                ...
    '''

    def __init__(self, base_url:str, username:str, password:str, session=None):
        # base_url includes the tenant, e.g. "http://emu-api.example.org:8084/fmnh/"
        self.base_url = base_url if base_url.endswith('/') else base_url + '/'
        self.username = username
        self.password = password
        self.session = session or requests.Session()
        self.token = None
        self._records = {}

    @classmethod
    def from_config(cls, config:dict):
        '''A client for the EMu API that EMU_ENV names in .env: LIVE, or else TEST'''

        prefix = '' if config.get('EMU_ENV') == 'LIVE' else 'TEST_'
        return cls(config[prefix + 'EMU_API_BASE_URL'],
                   config[prefix + 'EMU_API_ID'],
                   config[prefix + 'EMU_API_PW'])

    def __enter__(self):
        self.sign_in()
        return self

    def __exit__(self, *exc_info):
        self.sign_out()

    def sign_in(self):
        '''Get a token. Leave out a timeout, so the tenant's own idle timeout applies.'''

        response = self.session.post(
            self.base_url + 'tokens',
            json={'username': self.username, 'password': self.password, 'renew': True},
            headers={'Content-Type': 'application/json', 'Prefer': 'representation=minimal'},
            timeout=REQUEST_TIMEOUT)
        check(response, 'signing in to the EMu API')

        token = response.headers.get('Authorization', '')
        if not token.startswith('Bearer '):
            raise EMuRestError('The EMu API sign-in gave no Bearer token')
        self.token = token

    def sign_out(self):
        '''End the session, freeing its EMu licence. A failure is only logged: it's
        called on the way out, and the token times out by itself anyway.'''

        if self.token is None:
            return
        token, self.token = self.token, None

        try:
            response = self.session.delete(
                self.base_url + 'tokens/' + urllib.parse.quote(token_id(token), safe=''),
                headers={'Authorization': token, 'Prefer': 'representation=minimal'},
                timeout=REQUEST_TIMEOUT)
            if response.status_code >= 300:
                logging.warning('Signing out of the EMu API failed: HTTP %s',
                                response.status_code)
        except (requests.RequestException, EMuRestError) as err:
            logging.warning('Signing out of the EMu API failed: %s', type(err).__name__)

    def request(self, method:str, path:str, headers:dict=None, **kwargs):
        '''Send one request with the latest token, and keep the renewed one it returns'''

        if self.token is None:
            raise EMuRestError('Not signed in to the EMu API')

        all_headers = {'Authorization': self.token, 'Prefer': 'representation=minimal'}
        all_headers.update(headers or {})
        kwargs.setdefault('timeout', REQUEST_TIMEOUT)

        response = self.session.request(method, self.base_url + path,
                                        headers=all_headers, **kwargs)

        renewed = response.headers.get('Authorization', '')
        if renewed.startswith('Bearer '):
            self.token = renewed

        return response

    def search(self, resource:str, query:dict, page_size:int=200):
        '''Yield every record in a module that matches a filter, e.g.
        {"AND": [{"data.AdmDateModified": {"range": {"gte": "2026-12-01", "mode": "date"}}}]}

        Pages come one at a time: each response's Next-Search header asks for the next.
        '''

        headers = {'X-HTTP-Method-Override': 'GET',
                   'Content-Type': 'application/x-www-form-urlencoded'}
        form = {'filter': json.dumps(query), 'limit': str(page_size)}

        while True:
            response = self.request('POST', resource, headers=headers, data=form)
            check(response, f'searching {resource}')

            matches = response.json().get('matches') or []
            for match in matches:
                yield match

            # "server:{cursor}:{offset}" or "file:{file}:{offset}"; offset 0 is the end
            next_search = response.headers.get('Next-Search', '')
            if not matches or not next_search or next_search.rsplit(':', 1)[-1] == '0':
                return

            headers = dict(headers, **{'Next-Search': next_search})
            form = {'limit': str(page_size)}

    def record(self, resource:str, irn) -> dict:
        '''One whole record, or None if there's no such record or this account can't see
        it. Records are kept, so a record many others refer to is fetched once.'''

        irn = irn_from_id(irn)
        if not irn:
            return None

        key = (resource, irn)
        if key not in self._records:
            response = self.request('GET', f'{resource}/{irn}')
            if response.status_code == 404:
                logging.warning('EMu %s %s not found, or not visible to the API account',
                                resource, irn)
                self._records[key] = None
            else:
                check(response, f'getting {resource} {irn}')
                self._records[key] = response.json()

        return self._records[key]

    def attachments(self, resource:str, irn) -> list:
        '''The records in other modules that refer to a record, as a list of
        {"resource": "ecatalogue", "column": "MulMultiMediaRef_tab", "irns": [...]}'''

        irn = irn_from_id(irn)
        response = self.request('GET', f'attachments/{irn}:{resource}?keys')
        check(response, f'getting what attaches to {resource} {irn}')

        found = []
        for module in (response.json().get('data') or {}).get('attachments') or []:
            for column in module.get('columns') or []:
                irns = [irn_from_id(key) for key in column.get('keys') or []]
                if irns:
                    found.append({'resource': module.get('resource'),
                                  'column': column.get('column'),
                                  'irns': irns})
        return found

    def resources(self) -> list:
        '''The names of the modules (Texpress tables) the API serves'''

        response = self.request('GET', 'resources')
        check(response, 'listing the EMu API resources')
        return [irn_from_id(match.get('id')) for match in response.json().get('matches') or []]

    def download_media(self, irn, mime_type:str, mime_format:str, identifier:str,
                       dest_path:str, category:str='media') -> int:
        '''Save a multimedia record's file to dest_path, and return its size. The file
        streams to disk, so a large one never has to fit in memory.'''

        media_id = f'{irn_from_id(irn)}:{category}:{mime_type}:{mime_format}:{identifier}'
        path = 'media/' + urllib.parse.quote(media_id, safe=':')
        part_path = dest_path + '.part'

        try:
            with self.request('GET', path, stream=True, timeout=MEDIA_TIMEOUT) as response:
                check(response, f'downloading {media_id}')
                size = 0
                with open(part_path, 'wb') as part:
                    for chunk in response.iter_content(MEDIA_CHUNK):
                        part.write(chunk)
                        size += len(chunk)
        except BaseException:
            # A half-downloaded file mustn't stay where NetXIO would upload it
            if os.path.exists(part_path):
                os.remove(part_path)
            raise

        os.replace(part_path, dest_path)
        return size


def check(response, doing:str):
    '''Raise EMuRestError if a response is an error'''

    if response.status_code >= 300:
        detail = (response.text or '')[:300]
        raise EMuRestError(f'EMu API error {doing}: HTTP {response.status_code} '
                           f'{response.reason}: {detail}')
