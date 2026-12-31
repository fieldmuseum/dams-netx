'''
NetX → EMu: write the NetX-owned attributes back to their EMu multimedia records

Only the attributes in the write-back map (mapping.load_writeback_map) are written, each to
its one EMu column. For each NetX asset:
1. find its EMu record: by the asset's IRN attribute or, failing that, by its identifier
   (the Identifier attribute, or the file name without its extension) as AudIdentifier.
   An IRN whose record has another AudIdentifier, or an identifier on more than one
   record, is a conflict; an asset with no EMu record is reported, never created;
2. compare each write-back attribute with its EMu column. An empty NetX value never
   clears an EMu column;
3. copy the differences only if NetX changed the asset after EMu last changed the record
   (modDate against AdmDateModified + AdmTimeModified), and only if the last edit was by a
   member of NetX's Human group, so the sync's own and other API updates never flow back.
   NetX's API doesn't say who last edited an asset, so until something supplies it
   (`last_editor`), nothing is copied: each asset with differences is skipped, saying so;
4. with apply on, PATCH the differences in one request.

Nothing changes unless apply is on: a dry run reports what would change.
'''

from __future__ import annotations

import datetime
import os
import zoneinfo

from utils import emu_api_exports as exports
from utils.emu_rest import EMuRestError, check, irn_from_id
from utils.netx_api import NetXApiError, range_clause
from netx_emu_sync import mapping
from netx_emu_sync import report as rpt
from netx_emu_sync.emu_to_netx import ASSET_DATA, IRN_ATTRIBUTE


IDENTIFIER_ATTRIBUTE = 'Identifier'
MULTIMEDIA = 'emultimedia'
# Only edits by members of this NetX group are copied to EMu
HUMAN_GROUP = 'Human'


def day_bounds_ms(since:str, until:str) -> tuple:
    '''
    The first and last millisecond of the days from since to until (YYYY-MM-DD) in this
    machine's time zone, as NetX's epoch milliseconds. PR #99's Docker image sets
    TZ=America/Chicago, EMu's time zone.
    '''

    first = datetime.datetime.combine(datetime.date.fromisoformat(since),
                                      datetime.time.min).astimezone()
    last = datetime.datetime.combine(datetime.date.fromisoformat(until),
                                     datetime.time.max).astimezone()
    return int(first.timestamp() * 1000), int(last.timestamp() * 1000)


def modified_query(since:str, until:str) -> list:
    '''A getAssetsByQuery query for assets modified from since to until'''

    first, last = day_bounds_ms(since, until)
    return [range_clause('modDate', str(first), str(last),
                         include_min=True, include_max=True)]


def netx_modified(asset:dict):
    '''When NetX last changed the asset (its modDate, epoch milliseconds), or None'''

    mod_date = asset.get('modDate')
    if mod_date in (None, ''):
        return None
    return datetime.datetime.fromtimestamp(int(mod_date) / 1000, tz=datetime.timezone.utc)


def emu_modified(data:dict, time_zone:str=None):
    '''
    When EMu last changed the record: AdmDateModified and AdmTimeModified, read in
    time_zone (an IANA name such as America/Chicago; by default this machine's), or None
    without a date. With no time, the end of that day, so that NetX counts as newer only
    if it changed after anything that day.
    '''

    day = mapping.as_date(data.get('AdmDateModified') or '')
    if day is None:
        return None
    try:
        moment = datetime.time.fromisoformat(str(data.get('AdmTimeModified') or '').strip())
    except ValueError:
        moment = datetime.time.max
    modified = datetime.datetime.combine(day, moment)
    if time_zone:
        return modified.replace(tzinfo=zoneinfo.ZoneInfo(time_zone))
    return modified.astimezone()


def asset_identifier(asset:dict, attributes:dict) -> str:
    '''The asset's EMu AudIdentifier: its Identifier attribute, or its file name without
    the extension (DSS names files AudIdentifier + extension)'''

    identifier = mapping.normalize_netx_values(attributes.get(IDENTIFIER_ATTRIBUTE))
    if identifier:
        return identifier[0]
    return os.path.splitext(asset.get('fileName') or asset.get('name') or '')[0]


class NetxToEmu:  # pylint: disable=too-many-instance-attributes
    '''
    Writes NetX-owned attributes back to EMu multimedia records.

    emu: a signed-in utils.emu_rest.EMuRestClient
    netx: a utils.netx_api.NetXClient
    writeback_map: {NetX attribute: EMu column}, from mapping.load_writeback_map
    apply: change EMu; otherwise only report what would change
    human_group: the NetX group whose members' edits are copied to EMu
    last_editor: a function that, given an asset, returns the NetX user id of whoever
        last edited its attributes, or None if unknown. NetX's API doesn't report it, so
        by default it is unknown and nothing is copied.
    emu_time_zone: the time zone of EMu's AdmTimeModified (an IANA name); by default
        this machine's
    '''

    def __init__(self, emu, netx, writeback_map:dict, apply:bool=False, *,  # pylint: disable=too-many-arguments
                 human_group:str=HUMAN_GROUP, last_editor=None, emu_time_zone:str=None):
        self.emu = emu
        self.netx = netx
        self.writeback_map = writeback_map
        self.apply = apply
        self.human_group = human_group or HUMAN_GROUP
        self.last_editor = last_editor
        if emu_time_zone:
            try:
                zoneinfo.ZoneInfo(emu_time_zone)
            except (zoneinfo.ZoneInfoNotFoundError, ValueError) as err:
                raise ValueError(f'Unknown EMU_TIME_ZONE {emu_time_zone!r}') from err
        self.emu_time_zone = emu_time_zone or None
        self._groups = {}

    def changed_assets(self, since:str, until:str):
        '''The assets modified from since to until (YYYY-MM-DD)'''

        return self.netx.iter_query(modified_query(since, until), data=ASSET_DATA)

    def assets_by_id(self, asset_ids:list) -> list:
        '''Assets by id'''

        return self.netx.get_assets([int(asset_id) for asset_id in asset_ids],
                                    data=ASSET_DATA) or []

    def run(self, assets, report:rpt.SyncReport=None) -> rpt.SyncReport:
        '''Sync every asset, adding a result for each to the report'''

        report = report or rpt.SyncReport()
        for asset in assets:
            report.add(self.sync_asset(asset))
        return report

    def sync_asset(self, asset:dict) -> rpt.SyncResult:
        '''Sync one asset. An API or data error is the asset's result, not raised.'''

        result = rpt.SyncResult(rpt.NETX_TO_EMU, rpt.UNCHANGED,
                                asset_id=str(asset.get('id', '')),
                                file_name=asset.get('fileName') or '')
        try:
            return self._sync(asset, result)
        except (EMuRestError, NetXApiError, mapping.MappingError, ValueError) as err:
            result.action = rpt.ERROR
            result.message = f'{type(err).__name__}: {err}'
            return result

    def _sync(self, asset:dict, result:rpt.SyncResult) -> rpt.SyncResult:

        attributes = asset.get('attributes')
        if attributes is None:
            attributes = self.netx.get_asset_attributes(asset.get('id'))

        record = self.find_record(asset, attributes, result)
        if record is None:
            return result

        data = record.get('data') or {}
        result.irn = irn_from_id(record.get('id') or data.get('irn'))
        operations, result.changes = self.patch_operations(data, attributes)

        if not operations:
            return result

        reason = self.not_copied_because(asset, data)
        if reason:
            result.action = rpt.SKIPPED
            result.message = reason
            return result

        if not self.apply:
            result.action = rpt.WOULD_UPDATE
            return result

        response = self.emu.request('PATCH', f'{MULTIMEDIA}/{result.irn}', json=operations)
        check(response, f'updating {MULTIMEDIA} {result.irn}')
        result.action = rpt.UPDATED
        return result

    def not_copied_because(self, asset:dict, data:dict):
        '''
        Why the asset's differences must not be copied to its EMu record, or None if they
        may: NetX must have changed the asset after EMu last changed the record, and the
        last edit must be by a member of the Human group.
        '''

        netx_time = netx_modified(asset)
        if netx_time is None:
            return 'NetX gave no modification date for the asset, so nothing is copied'

        emu_time = emu_modified(data, self.emu_time_zone)
        if emu_time is not None and netx_time <= emu_time:
            netx_local = netx_time.astimezone(emu_time.tzinfo)
            return (f'EMu changed the record ({emu_time:%Y-%m-%d %H:%M}) after NetX last '
                    f'changed the asset ({netx_local:%Y-%m-%d %H:%M}), so nothing is copied')

        user_id = self.last_editor(asset) if self.last_editor else None
        if user_id is None:
            return (f"NetX doesn't report who last edited the asset, and only edits by its "
                    f"{self.human_group} group are copied, so nothing is copied")

        if not self.in_group(user_id):
            return (f'NetX user {user_id} last edited the asset and is not in the '
                    f'{self.human_group} group, so nothing is copied')
        return None

    def in_group(self, user_id) -> bool:
        '''Whether a NetX user is in the Human group (asked once per user)'''

        if user_id not in self._groups:
            names = {group.get('name') for group in self.netx.get_groups_by_user(user_id)}
            self._groups[user_id] = self.human_group in names
        return self._groups[user_id]

    def find_record(self, asset:dict, attributes:dict,  # pylint: disable=too-many-return-statements
                    result:rpt.SyncResult):
        '''
        The asset's EMu record, or None with the reason in result (missing, conflict or
        skipped)
        '''

        identifier = asset_identifier(asset, attributes)
        irns = mapping.normalize_netx_values(attributes.get(IRN_ATTRIBUTE))

        if len(irns) > 1:
            result.action = rpt.CONFLICT
            result.message = f'the asset has more than one IRN: {", ".join(irns)}'
            return None

        if irns:
            result.irn = irns[0]
            record = self.emu.record(MULTIMEDIA, irns[0])
            if record is None:
                result.action = rpt.MISSING
                result.message = 'EMu has no such multimedia record, or the API account ' \
                                 'cannot see it'
                return None

            emu_identifier = (record.get('data') or {}).get('AudIdentifier')
            if identifier and emu_identifier and emu_identifier != identifier:
                result.action = rpt.CONFLICT
                result.message = (f'the asset is {identifier}, but EMu {MULTIMEDIA} '
                                  f'{irns[0]} is {emu_identifier}')
                return None
            return record

        if not identifier:
            result.action = rpt.SKIPPED
            result.message = 'the asset has no IRN, Identifier or file name to match EMu by'
            return None

        query = {'AND': [exports.exact('AudIdentifier', identifier)]}
        records = list(self.emu.search(MULTIMEDIA, query))
        if len(records) > 1:
            result.action = rpt.CONFLICT
            result.irn = ','.join(irn_from_id(record.get('id')) for record in records)
            result.message = f'{len(records)} EMu records have AudIdentifier {identifier}'
            return None
        if not records:
            result.action = rpt.MISSING
            result.message = f'no EMu record has AudIdentifier {identifier}'
            return None
        return records[0]

    def patch_operations(self, data:dict, attributes:dict) -> tuple:
        '''
        The JSON Patch operations that set the record's write-back columns to the
        asset's values, and {EMu column: new value}. "add" sets a column whether or not
        the record has a value yet; a _tab column is set whole.
        '''

        operations = []
        changes = {}

        for attribute, column in self.writeback_map.items():
            if attribute not in attributes:
                continue
            values = mapping.normalize_netx_values(attributes[attribute])
            if not values:
                continue
            if mapping.same_values(mapping.emu_value_as_list(data.get(column)), values):
                continue

            value = mapping.netx_values_to_emu(column, values)
            operations.append({'op': 'add', 'path': f'/{column}', 'value': value})
            changes[column] = value

        return operations, changes
