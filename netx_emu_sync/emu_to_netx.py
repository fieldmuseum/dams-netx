'''
EMu → NetX: set each NetX asset's attributes from its EMu multimedia record and, with
media on, import the files NetX doesn't have yet

For each EMu record:
1. skip it if it isn't published to the DAMS or has no file (as prep_emu_xml does);
2. work out its DSS fields (emu_records.dss_fields), so the attributes are those the
   nightly DSS run would set;
3. find its NetX asset by file name (DSS's key) or, failing that, by its IRN attribute.
   More than one asset, or an asset whose IRN is another record's, is a conflict;
4. compare the asset's attributes with the DSS values and, with apply on, set the ones
   that differ. Attributes in the write-back map are NetX's, so they are left alone;
5. with media on, import a missing asset's file into its department's folder, and, for
   records named with reimport on, replace the asset's file.

Nothing changes unless apply is on: a dry run reports what would change.
'''

from __future__ import annotations

import contextlib
import logging
import os
import tempfile

import prep_emu_media
from utils import emu_api_exports as exports
from utils import emu_netx_map
from utils.emu_rest import EMuRestError, irn_from_id
from utils.netx_api import NetXApiError, exact_clause
from netx_emu_sync import emu_records, mapping
from netx_emu_sync import report as rpt


# What to get with each asset: its id, file name, file details and attributes
ASSET_DATA = ['asset.id', 'asset.base', 'asset.file', 'asset.attributes']

IRN_ATTRIBUTE = 'IRN'

# The value of AdmPublishWebPassword for records published to the DAMS. Inferred, as in
# PR #99's published_multimedia filter: every record in the sample export has it.
PUBLISHED = 'Yes'


def first_department(data:dict) -> str:
    '''The record's first SecDepartment_tab value, as prep_emu_media uses'''

    values = data.get('SecDepartment_tab') or []
    if isinstance(values, str):
        values = [values]
    for value in values:
        if value is not None and str(value).strip():
            return str(value).strip()
    return ''


def folder_path(data:dict, dept_csv:str, root_folder:str='') -> str:
    '''
    The NetX folder a record's new asset goes in: its department's folder, under
    root_folder if given. Department names are matched as prep_emu_media.pathmove does.
    '''

    department = first_department(data).title()
    if not department:
        raise ValueError('The record has no SecDepartment_tab, so no NetX folder')
    if department.startswith('Amphibian'):
        department = 'Amphibians and Reptiles'

    hierarchy = emu_netx_map.get_folder_hierarchy(department, dept_csv)
    if not hierarchy:
        raise ValueError(f'No NetX folder for department {department} in {dept_csv}')

    return '/'.join(part for part in (root_folder.strip('/'), hierarchy.strip('/')) if part)


def imported_asset_id(response):
    '''The new asset's id from NetX's import response, if it gives one'''

    if not isinstance(response, dict):
        return None
    for key in ('assetId', 'id'):
        if response.get(key):
            return response[key]
    result = response.get('result')
    if isinstance(result, dict):
        return result.get('assetId') or result.get('id')
    return None


class EmuToNetx:  # pylint: disable=too-many-instance-attributes
    '''
    Syncs EMu multimedia records to NetX assets.

    emu: a signed-in utils.emu_rest.EMuRestClient
    netx: a utils.netx_api.NetXClient
    attribute_map: {DSS column: NetX attribute}, from mapping.load_attribute_map
    conditions: from utils.emu_netx_map.get_emu_netx_conditions
    dept_csv: the department → folder CSV (DEPARTMENT_CSV), needed to import files
    apply: change NetX; otherwise only report what would change
    media: import files NetX doesn't have yet
    reimport: replace the files of assets NetX already has (only for named records)
    work_dir: where files are downloaded to on their way to NetX (a temporary folder
        inside it, removed after each file)
    root_folder: the NetX folder that department folders are in, if not the top level
    '''

    def __init__(self, emu, netx, attribute_map:dict, conditions:list, *,  # pylint: disable=too-many-arguments
                 dept_csv:str=None, apply:bool=False, media:bool=False,
                 reimport:bool=False, work_dir:str=None, root_folder:str=''):
        self.emu = emu
        self.netx = netx
        self.attribute_map = attribute_map
        self.conditions = conditions
        self.dept_csv = dept_csv
        self.apply = apply
        self.media = media
        self.reimport = reimport
        self.work_dir = work_dir
        self.root_folder = root_folder or ''
        self.builder = exports.Builder(emu)
        self._netx_attributes = None
        self._netx_attributes_read = False

    def run(self, records, report:rpt.SyncReport=None) -> rpt.SyncReport:
        '''Sync every record, adding a result for each to the report'''

        report = report or rpt.SyncReport()
        for record in records:
            report.add(self.sync_record(record))
        return report

    def sync_record(self, record:dict) -> rpt.SyncResult:
        '''Sync one record. An API or data error is the record's result, not raised, so
        one bad record doesn't stop the rest.'''

        data = record.get('data') or {}
        result = rpt.SyncResult(rpt.EMU_TO_NETX, rpt.UNCHANGED,
                                irn=irn_from_id(record.get('id') or data.get('irn')))
        try:
            return self._sync(record, data, result)
        except (EMuRestError, NetXApiError, mapping.MappingError, ValueError,
                OSError) as err:
            result.action = rpt.ERROR
            result.message = f'{type(err).__name__}: {err}'
            return result

    def netx_attributes(self):
        '''
        The names of the custom attributes NetX has, read once per run; None if NetX
        won't list them. The DSS map can name attributes a NetX doesn't have (TEST NetX
        has no IRN), and setting or searching one is an error.
        '''

        if not self._netx_attributes_read:
            self._netx_attributes_read = True
            try:
                names = {definition.get('name') for definition in self.netx.get_attributes()}
            except NetXApiError as err:
                logging.warning('NetX would not list its attributes, so the sync cannot '
                                'leave out attributes NetX lacks: %s', err)
                names = set()
            # An empty list means NetX didn't say, not that it has no attributes
            self._netx_attributes = frozenset(names) if names else None

            if self._netx_attributes is not None:
                lacking = sorted(set(self.attribute_map.values()) - self._netx_attributes)
                if lacking:
                    logging.warning('The DSS map names attributes NetX does not have, so the '
                                    'sync leaves them out: %s', ', '.join(lacking))
        return self._netx_attributes

    def has_attribute(self, name:str) -> bool:
        '''Whether NetX has an attribute; True when NetX won't say'''

        names = self.netx_attributes()
        return names is None or name in names

    def desired_attributes(self, dss:dict) -> dict:
        '''{NetX attribute: [values]} as the nightly DSS run would set them, leaving out
        attributes NetX doesn't have'''

        return {attribute: mapping.dss_value_to_netx(dss[column])
                for column, attribute in self.attribute_map.items()
                if column in dss and self.has_attribute(attribute)}

    def find_assets(self, file_name:str, irn:str) -> list:
        '''The NetX assets for a record: by file name, or else by IRN attribute (if NetX
        has one)'''

        assets = []
        if file_name:
            assets = list(self.netx.iter_query([exact_clause('fileName', file_name)],
                                               data=ASSET_DATA))
        if not assets and irn and self.has_attribute(IRN_ATTRIBUTE):
            try:
                assets = list(self.netx.iter_query([exact_clause(IRN_ATTRIBUTE, irn)],
                                                   data=ASSET_DATA))
            except NetXApiError as err:
                if err.code != 101:
                    raise
                # NetX gives "101 Invalid parameter" for an attribute it doesn't have
                raise NetXApiError(f'NetX refused a search on the {IRN_ATTRIBUTE} attribute, '
                                   f'which it may not have ({err})', code=err.code) from err
        return assets

    def _sync(self, record:dict, data:dict, result:rpt.SyncResult) -> rpt.SyncResult:

        if str(data.get('AdmPublishWebPassword') or '') != PUBLISHED:
            result.action = rpt.SKIPPED
            result.message = 'not published to the DAMS (AdmPublishWebPassword)'
            return result

        missing = emu_records.missing_required(data)
        if missing:
            result.action = rpt.SKIPPED
            result.message = f'no {", ".join(missing)}, so no file for NetX'
            return result

        dss = emu_records.dss_fields(self.emu, record, self.conditions, builder=self.builder)
        result.file_name = dss.get(mapping.DSS_KEY_COLUMN) or ''
        desired = self.desired_attributes(dss)

        assets = self.find_assets(result.file_name, result.irn)
        if len(assets) > 1:
            result.action = rpt.CONFLICT
            result.asset_id = ','.join(str(asset.get('id')) for asset in assets)
            result.message = f'NetX has {len(assets)} assets for this record'
            return result

        if not assets:
            return self._import(data, desired, result)

        return self._update(assets[0], data, desired, result)

    def _update(self, asset:dict, data:dict, desired:dict,
                result:rpt.SyncResult) -> rpt.SyncResult:
        '''Update an asset NetX already has'''

        asset_id = asset.get('id')
        result.asset_id = str(asset_id)

        current = asset.get('attributes')
        if current is None:
            current = self.netx.get_asset_attributes(asset_id)

        netx_irn = mapping.normalize_netx_values(current.get(IRN_ATTRIBUTE))
        if netx_irn and netx_irn != [result.irn]:
            result.action = rpt.CONFLICT
            result.message = (f'the asset with this file name has IRN {", ".join(netx_irn)}, '
                              f'not {result.irn}')
            return result

        result.changes = mapping.attribute_changes(desired, current)
        replace_file = self.media and self.reimport

        if not result.changes and not replace_file:
            return result

        if not self.apply:
            result.action = rpt.WOULD_REIMPORT if replace_file else rpt.WOULD_UPDATE
            return result

        if replace_file:
            with self._emu_file(result.irn, data, result.file_name) as path:
                self.netx.reimport_asset(asset_id, path, result.file_name)
            result.action = rpt.REIMPORTED
            # A new file may bring new embedded metadata, so compare again
            current = self.netx.get_asset_attributes(asset_id)
            result.changes = mapping.attribute_changes(desired, current)
        else:
            result.action = rpt.UPDATED

        if result.changes:
            self.set_attributes(asset_id, current, result.changes)
        return result

    def set_attributes(self, asset_id, current:dict, changes:dict):
        '''
        Set the changed attributes. NetX's documentation doesn't say whether
        setAssetAttributes replaces every attribute or only those given, so the asset's
        other attributes are sent back unchanged with them: right either way.
        '''

        attributes = {name: mapping.normalize_netx_values(values)
                      for name, values in current.items()}
        attributes.update(changes)
        self.netx.set_asset_attributes(asset_id, attributes)

    def _import(self, data:dict, desired:dict, result:rpt.SyncResult) -> rpt.SyncResult:
        '''Import the file of a record NetX has no asset for, with media on'''

        if not self.media:
            result.action = rpt.MISSING
            searched = f'named {result.file_name}'
            if result.irn and self.has_attribute(IRN_ATTRIBUTE):
                searched += f' or with {IRN_ATTRIBUTE} {result.irn}'
            elif result.irn:
                searched += f' (NetX has no {IRN_ATTRIBUTE} attribute to search by)'
            result.message = f'NetX has no asset {searched}; --media would import it'
            return result

        folder = folder_path(data, self.dept_csv, self.root_folder)
        result.message = f'into {folder}'
        if not self.apply:
            result.action = rpt.WOULD_IMPORT
            return result

        folder_info = self.netx.get_folder_by_path(folder) or {}
        folder_id = folder_info.get('id')
        if not folder_id:
            raise NetXApiError(f'NetX has no folder {folder}')

        with self._emu_file(result.irn, data, result.file_name) as path:
            response = self.netx.import_asset(folder_id, path, result.file_name)

        result.action = rpt.IMPORTED
        asset_id = imported_asset_id(response)
        if not asset_id:
            found = self.find_assets(result.file_name, '')
            asset_id = found[0].get('id') if len(found) == 1 else None

        if not asset_id:
            result.message += ('; NetX has not listed the new asset yet, so its attributes '
                               'will be set by the next run')
            return result

        result.asset_id = str(asset_id)
        result.changes = {name: values for name, values in desired.items() if values}
        self.netx.set_asset_attributes(asset_id, result.changes)
        return result

    @contextlib.contextmanager
    def _emu_file(self, irn:str, data:dict, file_name:str):
        '''
        Download a record's file from EMu as file_name, prepared as the nightly run
        prepares it (prep_emu_media embeds the identifier in image files), and remove it
        afterwards
        '''

        if self.work_dir:
            os.makedirs(self.work_dir, exist_ok=True)

        with tempfile.TemporaryDirectory(dir=self.work_dir) as folder:
            path = os.path.join(folder, file_name)
            prep_record = {'irn': irn,
                           'AudIdentifier': data.get('AudIdentifier'),
                           'MulIdentifier': data.get('MulIdentifier'),
                           'MulMimeType': data.get('MulMimeType'),
                           'MulMimeFormat': data.get('MulMimeFormat')}
            prep_emu_media.copy_file_to_staging(prep_emu_media.api_fetcher(self.emu),
                                                prep_record, data.get('MulIdentifier'),
                                                path)
            if not os.path.isfile(path) or os.path.getsize(path) == 0:
                raise OSError(f'Could not get the file of multimedia {irn} from EMu '
                              '(see the log above)')
            logging.debug('Downloaded multimedia %s to %s', irn, path)
            yield path
