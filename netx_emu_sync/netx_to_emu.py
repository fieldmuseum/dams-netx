'''
NetX → EMu: write the NetX-owned attributes back to their EMu multimedia records

Only the attributes in the write-back map (mapping.load_writeback_map) are written, each to
its one EMu column. For each NetX asset:
1. find its EMu record: by the asset's IRN attribute or, failing that, by its identifier
   (the Identifier attribute, or the file name without its extension) as AudIdentifier.
   An IRN whose record has another AudIdentifier, or an identifier on more than one
   record, is a conflict; an asset with no EMu record is reported, never created;
2. compare each write-back attribute with its EMu column and, with apply on, PATCH the
   ones that differ in one request. An empty NetX value never clears an EMu column.

Nothing changes unless apply is on: a dry run reports what would change.
'''

from __future__ import annotations

import datetime
import os

from utils import emu_api_exports as exports
from utils.emu_rest import EMuRestError, check, irn_from_id
from utils.netx_api import NetXApiError, range_clause
from netx_emu_sync import mapping
from netx_emu_sync import report as rpt
from netx_emu_sync.emu_to_netx import ASSET_DATA, IRN_ATTRIBUTE


IDENTIFIER_ATTRIBUTE = 'Identifier'
MULTIMEDIA = 'emultimedia'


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


def asset_identifier(asset:dict, attributes:dict) -> str:
    '''The asset's EMu AudIdentifier: its Identifier attribute, or its file name without
    the extension (DSS names files AudIdentifier + extension)'''

    identifier = mapping.normalize_netx_values(attributes.get(IDENTIFIER_ATTRIBUTE))
    if identifier:
        return identifier[0]
    return os.path.splitext(asset.get('fileName') or asset.get('name') or '')[0]


class NetxToEmu:
    '''
    Writes NetX-owned attributes back to EMu multimedia records.

    emu: a signed-in utils.emu_rest.EMuRestClient
    netx: a utils.netx_api.NetXClient
    writeback_map: {NetX attribute: EMu column}, from mapping.load_writeback_map
    apply: change EMu; otherwise only report what would change
    '''

    def __init__(self, emu, netx, writeback_map:dict, apply:bool=False):
        self.emu = emu
        self.netx = netx
        self.writeback_map = writeback_map
        self.apply = apply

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

        if not self.apply:
            result.action = rpt.WOULD_UPDATE
            return result

        response = self.emu.request('PATCH', f'{MULTIMEDIA}/{result.irn}', json=operations)
        check(response, f'updating {MULTIMEDIA} {result.irn}')
        result.action = rpt.UPDATED
        return result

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
