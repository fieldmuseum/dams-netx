'''
Tests for netx_emu_sync: field mapping, both sync directions and the command line,
offline, with fake EMu and NetX clients serving PR #99's sample EMu records
'''

import copy
import csv
import datetime
import os
import pytest

import emu_to_netx_updates
import netx_to_emu_updates
import prep_emu_media
from netx_emu_sync import cli, emu_records, mapping
from netx_emu_sync import report as rpt
from netx_emu_sync.emu_to_netx import EmuToNetx, folder_path, imported_asset_id
from netx_emu_sync.netx_to_emu import NetxToEmu, day_bounds_ms, modified_query
from utils import emu_netx_map
from utils.emu_rest import irn_from_id
from utils.netx_api import NetXApiError
from tests.fakes import FakeResponse
from tests.test_emu_api_exports import MM_1, MM_2, FakeEMu, FakeExifTool


DSS_XML = os.path.join('data', 'config', 'syncedMetadata.xml')
CONDITIONS_CSV = os.path.join('data', 'config', 'emu_netx_conditions.csv')
DEPARTMENT_CSV = os.path.join('data', 'config', 'SecDepartment_hierarchy.csv')

FILE_1 = 'cd382b6e-9045-4727-8581-86b2ad2bdb0b.jpg'
FILE_2 = 'e0e197ee-03c7-4d1d-a248-fceec06e8f66.jpg'


# # # Fakes

class SyncFakeEMu(FakeEMu):
    '''PR #99's fake EMu, plus fetching and updating multimedia records'''

    def __init__(self, multimedia=None):
        super().__init__()
        self.multimedia = {irn_from_id(rec['id']): copy.deepcopy(rec)
                           for rec in (multimedia if multimedia is not None else [MM_1, MM_2])}
        self.requests = []

    def search(self, module, query):
        if module == 'emultimedia' and 'data.AudIdentifier' in str(query):
            wanted = query['AND'][0]['data.AudIdentifier']['exact']['value']
            self.queries.append((module, query))
            return iter([rec for rec in self.multimedia.values()
                         if rec['data'].get('AudIdentifier') == wanted])
        return super().search(module, query)

    def record(self, module, ref):
        if module == 'emultimedia':
            return self.multimedia.get(irn_from_id(ref))
        return super().record(module, ref)

    def request(self, method, path, headers=None, **kwargs):
        self.requests.append((method, path, kwargs.get('json')))
        irn = path.rsplit('/', 1)[-1]
        if method == 'GET':
            record = self.multimedia.get(irn)
            return FakeResponse(200, record) if record else FakeResponse(404, reason='Not Found')
        if method == 'PATCH':
            for operation in kwargs['json']:
                self.multimedia[irn]['data'][operation['path'].lstrip('/')] = operation['value']
            return FakeResponse(200, self.multimedia[irn])
        raise AssertionError(f'Unexpected EMu request {method} {path}')


class FakeNetX:
    '''Enough of utils.netx_api.NetXClient for the sync, holding assets in memory'''

    def __init__(self, assets=None, folders=None):
        self.assets = {asset['id']: copy.deepcopy(asset) for asset in assets or []}
        self.folders = folders if folders is not None else {'Botany': 11, 'Zoology': 12}
        self.set_calls = []
        self.imports = []
        self.reimports = []
        self.next_id = 9000
        self.fail_on = set()

    def iter_query(self, query, data=None):
        clause = query[0]
        if 'range' in clause:
            return iter(list(self.assets.values()))
        exact = clause['exact']
        name = exact.get('field') or exact.get('attribute')
        if name in self.fail_on:
            raise NetXApiError('NetX is down')
        if name == 'fileName':
            return iter([a for a in self.assets.values() if a['fileName'] == exact['value']])
        return iter([a for a in self.assets.values()
                     if exact['value'] in a['attributes'].get(name, [])])

    def get_assets(self, asset_ids, data=None):
        return [self.assets[asset_id] for asset_id in asset_ids if asset_id in self.assets]

    def get_asset_attributes(self, asset_id):
        return copy.deepcopy(self.assets[asset_id]['attributes'])

    def set_asset_attributes(self, asset_id, attributes):
        self.set_calls.append((asset_id, copy.deepcopy(attributes)))
        self.assets[asset_id]['attributes'].update(copy.deepcopy(attributes))
        return {}

    def get_folder_by_path(self, folder_path_):
        if folder_path_ not in self.folders:
            raise NetXApiError(f'No folder {folder_path_}')
        return {'id': self.folders[folder_path_], 'path': folder_path_}

    def import_asset(self, folder_id, file_path, file_name=None):
        with open(file_path, 'rb') as file:
            content = file.read()
        self.next_id += 1
        self.imports.append((folder_id, os.path.basename(file_path), file_name, content))
        self.assets[self.next_id] = {'id': self.next_id, 'fileName': file_name,
                                     'attributes': {}}
        return {'assetId': self.next_id}

    def reimport_asset(self, asset_id, file_path, file_name=None):
        self.reimports.append((asset_id, file_name, os.path.isfile(file_path)))
        return {}


def asset(asset_id, file_name, **attributes):
    '''A NetX asset as getAssetsByQuery returns it with asset.attributes'''
    return {'id': asset_id, 'fileName': file_name,
            'attributes': {name: list(values) for name, values in attributes.items()}}


def conditions():
    return emu_netx_map.get_emu_netx_conditions(CONDITIONS_CSV)


def emu_to_netx(emu, netx, writeback=(), **options):
    return EmuToNetx(emu, netx,
                     attribute_map=mapping.load_attribute_map(DSS_XML,
                                                              exclude_attributes=writeback),
                     conditions=conditions(), dept_csv=DEPARTMENT_CSV, **options)


def write_csv(path, rows):
    with open(path, 'w', encoding='utf-8', newline='') as csv_file:
        csv.writer(csv_file).writerows(rows)
    return str(path)


@pytest.fixture(name='no_exiftool', autouse=True)
def fixture_no_exiftool(monkeypatch):
    '''prep_emu_media tags image files with exiftool, which CI doesn't have'''
    monkeypatch.setattr(prep_emu_media, 'ExifToolHelper', FakeExifTool)


# # # mapping

@pytest.mark.parametrize('text, values', [
    ('"Seed Plants","vascular plant"', ['Seed Plants', 'vascular plant']),
    ('"Botany"', ['Botany']),
    ('Brazil, Rio Grande do Sul', ['Brazil, Rio Grande do Sul']),
    ('Party 64 | Party 177101', ['Party 64 | Party 177101']),
    ('', []),
    ('   ', []),
    (None, []),
])
def test_dss_values_become_netx_value_lists(text, values):
    assert mapping.dss_value_to_netx(text) == values


def test_same_values_ignores_how_netx_split_text_with_commas():
    assert mapping.same_values(['Brazil, Rio Grande do Sul'], ['Brazil', 'Rio Grande do Sul'])
    assert mapping.same_values([' a '], 'a')
    assert mapping.same_values([], None)
    assert not mapping.same_values(['a'], ['b'])
    assert not mapping.same_values(['a', 'b'], ['b', 'a'])


def test_attribute_changes_lists_only_differences():
    desired = {'Title': ['New'], 'Subjects': ['a', 'b'], 'Source': []}
    current = {'Title': ['Old'], 'Subjects': ['a', 'b']}
    assert mapping.attribute_changes(desired, current) == {'Title': ['New']}


def test_netx_values_to_emu_tables_and_atoms():
    assert mapping.netx_values_to_emu('DetSubject_tab', ['a', ' b ', '']) == ['a', 'b']
    assert mapping.netx_values_to_emu('MulTitle', ['A title']) == 'A title'
    assert mapping.netx_values_to_emu('MulTitle', []) is None
    with pytest.raises(mapping.MappingError):
        mapping.netx_values_to_emu('MulTitle', ['one', 'two'])


def test_emu_values_as_lists():
    assert mapping.emu_value_as_list(None) == []
    assert mapping.emu_value_as_list('x') == ['x']
    assert mapping.emu_value_as_list(['a', '', 'b']) == ['a', 'b']
    assert mapping.emu_value_as_list({'id': 'emu:/fmnh/eparties/1'}) == ['emu:/fmnh/eparties/1']


def test_attribute_map_leaves_out_the_file_key_and_netx_owned_attributes():
    attribute_map = mapping.load_attribute_map(DSS_XML, exclude_attributes={'Subjects'})
    assert mapping.DSS_KEY_COLUMN not in attribute_map
    assert attribute_map['MulTitle'] == 'Title'
    assert attribute_map['irn'] == 'IRN'
    assert 'DetSubject_tab' not in attribute_map


def test_attribute_map_needs_the_dss_file(tmp_path):
    with pytest.raises(mapping.MappingError):
        mapping.load_attribute_map(str(tmp_path / 'missing.xml'))


def test_writeback_map_reads_allowed_columns(tmp_path):
    path = write_csv(tmp_path / 'wb.csv', [['netx_attribute', 'emu_column'],
                                           ['Subjects', 'DetSubject_tab'],
                                           ['Title', 'MulTitle']])
    assert mapping.load_writeback_map(path) == {'Subjects': 'DetSubject_tab',
                                                'Title': 'MulTitle'}


@pytest.mark.parametrize('column', ['irn', 'AudIdentifier', 'SecDepartment_tab',
                                    'AdmPublishWebPassword', 'NotAColumn'])
def test_writeback_map_refuses_protected_or_unknown_columns(tmp_path, column):
    path = write_csv(tmp_path / 'wb.csv', [['netx_attribute', 'emu_column'], ['X', column]])
    with pytest.raises(mapping.MappingError):
        mapping.load_writeback_map(path)


def test_writeback_map_needs_both_columns(tmp_path):
    path = write_csv(tmp_path / 'wb.csv', [['netx_attribute', 'emu_column'], ['Title', '']])
    with pytest.raises(mapping.MappingError):
        mapping.load_writeback_map(path)


def test_the_repos_writeback_csv_writes_nothing_back(tmp_path):
    assert mapping.load_writeback_map(cli.DEFAULT_WRITEBACK_CSV) == {}
    assert mapping.load_writeback_map(str(tmp_path / 'missing.csv')) == {}
    assert mapping.load_writeback_map('') == {}


# # # emu_records

def test_dss_fields_from_an_api_record():
    dss = emu_records.dss_fields(SyncFakeEMu(), MM_1, conditions())
    assert dss['NetxFilename'] == FILE_1
    assert dss['irn'] == '1213735'
    assert dss['SecDepartment_tab'] == '"Botany"'
    assert dss['CatDepartment'] == '"Botany"'  # from the attached catalogue record


def test_dss_fields_needs_a_file():
    record = copy.deepcopy(MM_1)
    del record['data']['ChaMd5Sum']
    with pytest.raises(ValueError, match='ChaMd5Sum'):
        emu_records.dss_fields(SyncFakeEMu(), record, conditions())


# # # EMu → NetX

def test_emu_to_netx_dry_run_reports_changes_without_making_them():
    netx = FakeNetX([asset(1, FILE_1, IRN=['1213735'], Title=['Old title'])])
    result = emu_to_netx(SyncFakeEMu(), netx).sync_record(MM_1)

    assert result.action == rpt.WOULD_UPDATE
    assert result.asset_id == '1'
    assert result.changes['Title'] == ['V0359485F']
    assert result.changes['Subjects'] == ['Seed Plants', 'vascular plant', 'Dried specimen',
                                          'herbarium sheet']
    assert not netx.set_calls


def test_emu_to_netx_apply_keeps_other_attributes_and_is_idempotent():
    netx = FakeNetX([asset(1, FILE_1, IRN=['1213735'], Title=['Old title'],
                           Workflow=['Reviewed'])])
    sync = emu_to_netx(SyncFakeEMu(), netx, apply=True)

    first = sync.sync_record(MM_1)
    assert first.action == rpt.UPDATED
    (asset_id, sent), = netx.set_calls
    assert asset_id == 1
    assert sent['Title'] == ['V0359485F']
    assert sent['Workflow'] == ['Reviewed']   # NetX's own attribute is sent back unchanged

    second = sync.sync_record(MM_1)
    assert second.action == rpt.UNCHANGED
    assert len(netx.set_calls) == 1


def test_emu_to_netx_leaves_writeback_attributes_to_netx():
    netx = FakeNetX([asset(1, FILE_1, IRN=['1213735'], Subjects=['Edited in NetX'])])
    result = emu_to_netx(SyncFakeEMu(), netx, writeback={'Subjects'}).sync_record(MM_1)
    assert 'Subjects' not in result.changes


def test_emu_to_netx_finds_an_asset_by_irn_when_the_file_name_differs():
    netx = FakeNetX([asset(7, FILE_1.upper(), IRN=['1213735'])])
    result = emu_to_netx(SyncFakeEMu(), netx).sync_record(MM_1)
    assert result.asset_id == '7'
    assert result.action == rpt.WOULD_UPDATE


def test_emu_to_netx_conflict_when_two_assets_match():
    netx = FakeNetX([asset(1, FILE_1), asset(2, FILE_1)])
    result = emu_to_netx(SyncFakeEMu(), netx, apply=True).sync_record(MM_1)
    assert result.action == rpt.CONFLICT
    assert result.asset_id == '1,2'
    assert not netx.set_calls


def test_emu_to_netx_conflict_when_the_asset_has_another_irn():
    netx = FakeNetX([asset(1, FILE_1, IRN=['999'])])
    result = emu_to_netx(SyncFakeEMu(), netx, apply=True).sync_record(MM_1)
    assert result.action == rpt.CONFLICT
    assert '999' in result.message
    assert not netx.set_calls


def test_emu_to_netx_skips_unpublished_records_and_records_without_files():
    unpublished = copy.deepcopy(MM_1)
    unpublished['data']['AdmPublishWebPassword'] = 'No'
    no_file = copy.deepcopy(MM_2)
    del no_file['data']['MulIdentifier']

    report = emu_to_netx(SyncFakeEMu(), FakeNetX()).run([unpublished, no_file])
    assert [result.action for result in report.results] == [rpt.SKIPPED, rpt.SKIPPED]
    assert 'MulIdentifier' in report.results[1].message


def test_emu_to_netx_without_media_reports_missing_assets():
    result = emu_to_netx(SyncFakeEMu(), FakeNetX()).sync_record(MM_1)
    assert result.action == rpt.MISSING
    assert result.file_name == FILE_1


def test_emu_to_netx_media_dry_run_names_the_folder():
    netx = FakeNetX()
    sync = emu_to_netx(SyncFakeEMu(), netx, media=True, root_folder='/Multimedia/')
    result = sync.sync_record(MM_1)
    assert result.action == rpt.WOULD_IMPORT
    assert result.message == 'into Multimedia/Botany'
    assert not netx.imports


def test_emu_to_netx_media_imports_the_file_and_sets_attributes(tmp_path):
    emu = SyncFakeEMu()
    netx = FakeNetX()
    work_dir = tmp_path / 'work'
    result = emu_to_netx(emu, netx, media=True, apply=True,
                         work_dir=str(work_dir)).sync_record(MM_1)

    assert result.action == rpt.IMPORTED
    assert emu.downloads == [('1213735', 'image', 'jpeg', 'V0359485F.jpg')]
    (folder_id, uploaded_name, file_name, content), = netx.imports
    assert (folder_id, uploaded_name, file_name, content) == (11, FILE_1, FILE_1,
                                                              b'image bytes')
    (asset_id, attributes), = netx.set_calls
    assert str(asset_id) == result.asset_id
    assert attributes['IRN'] == ['1213735']
    assert attributes['Title'] == ['V0359485F']
    assert all(attributes.values())          # empty attributes aren't sent for a new asset
    assert os.listdir(work_dir) == []        # the downloaded file is removed


def test_emu_to_netx_media_error_when_netx_has_no_folder():
    netx = FakeNetX(folders={})
    result = emu_to_netx(SyncFakeEMu(), netx, media=True, apply=True).sync_record(MM_1)
    assert result.action == rpt.ERROR
    assert 'Botany' in result.message
    assert not netx.imports


def test_emu_to_netx_reimport_replaces_the_file():
    netx = FakeNetX([asset(1, FILE_1, IRN=['1213735'])])
    result = emu_to_netx(SyncFakeEMu(), netx, media=True, reimport=True,
                         apply=True).sync_record(MM_1)
    assert result.action == rpt.REIMPORTED
    assert netx.reimports == [(1, FILE_1, True)]
    assert netx.set_calls


def test_emu_to_netx_an_error_on_one_record_does_not_stop_the_rest():
    netx = FakeNetX([asset(1, FILE_1, IRN=['1213735'])])
    netx.fail_on = {'IRN'}   # FILE_2 isn't in NetX, so its IRN lookup fails
    report = emu_to_netx(SyncFakeEMu(), netx).run([MM_2, MM_1])
    assert [result.action for result in report.results] == [rpt.ERROR, rpt.WOULD_UPDATE]
    assert report.needs_attention() == [report.results[0]]


def test_folder_path_matches_prep_emu_media():
    assert folder_path({'SecDepartment_tab': ['botany']}, DEPARTMENT_CSV) == 'Botany'
    assert folder_path({'SecDepartment_tab': ['', 'Zoology']}, DEPARTMENT_CSV) == 'Zoology'
    with pytest.raises(ValueError):
        folder_path({}, DEPARTMENT_CSV)
    with pytest.raises(ValueError):
        folder_path({'SecDepartment_tab': ['No Such Department']}, DEPARTMENT_CSV)


def test_imported_asset_id_from_import_responses():
    assert imported_asset_id({'assetId': 5}) == 5
    assert imported_asset_id({'result': {'id': 6}}) == 6
    assert imported_asset_id({'status': 'ok'}) is None
    assert imported_asset_id(None) is None


# # # NetX → EMu

WRITEBACK = {'Subjects': 'DetSubject_tab', 'Title': 'MulTitle'}


def test_netx_to_emu_dry_run_builds_the_patch():
    emu = SyncFakeEMu()
    sync = NetxToEmu(emu, FakeNetX(), WRITEBACK)
    result = sync.sync_asset(asset(1, FILE_1, IRN=['1213735'], Subjects=['Seed Plants', 'New'],
                                   Title=['V0359485F']))

    assert result.action == rpt.WOULD_UPDATE
    assert result.irn == '1213735'
    assert result.changes == {'DetSubject_tab': ['Seed Plants', 'New']}
    assert not emu.requests


def test_netx_to_emu_apply_patches_only_the_changed_columns():
    emu = SyncFakeEMu()
    sync = NetxToEmu(emu, FakeNetX(), WRITEBACK, apply=True)
    result = sync.sync_asset(asset(1, FILE_1, IRN=['1213735'], Subjects=['Seed Plants', 'New'],
                                   Title=['V0359485F']))

    assert result.action == rpt.UPDATED
    assert emu.requests == [('PATCH', 'emultimedia/1213735',
                             [{'op': 'add', 'path': '/DetSubject_tab',
                               'value': ['Seed Plants', 'New']}])]
    again = sync.sync_asset(asset(1, FILE_1, IRN=['1213735'], Subjects=['Seed Plants', 'New']))
    assert again.action == rpt.UNCHANGED


def test_netx_to_emu_never_clears_emu_from_an_empty_value():
    emu = SyncFakeEMu()
    result = NetxToEmu(emu, FakeNetX(), WRITEBACK, apply=True).sync_asset(
        asset(1, FILE_1, IRN=['1213735'], Subjects=[], Title=['']))
    assert result.action == rpt.UNCHANGED
    assert not emu.requests


def test_netx_to_emu_matches_by_identifier_without_an_irn():
    result = NetxToEmu(SyncFakeEMu(), FakeNetX(), WRITEBACK).sync_asset(
        asset(1, FILE_2, Title=['A new title']))
    assert result.irn == '2019480'
    assert result.changes == {'MulTitle': 'A new title'}


def test_netx_to_emu_conflict_when_irn_and_identifier_disagree():
    emu = SyncFakeEMu()
    result = NetxToEmu(emu, FakeNetX(), WRITEBACK, apply=True).sync_asset(
        asset(1, FILE_2, IRN=['1213735'], Title=['x']))
    assert result.action == rpt.CONFLICT
    assert not emu.requests


def test_netx_to_emu_conflict_when_an_identifier_is_on_two_records():
    twin = copy.deepcopy(MM_2)
    twin['id'] = 'emu:/fmnh/emultimedia/5'
    emu = SyncFakeEMu([MM_1, MM_2, twin])
    result = NetxToEmu(emu, FakeNetX(), WRITEBACK).sync_asset(asset(1, FILE_2, Title=['x']))
    assert result.action == rpt.CONFLICT
    assert result.irn == '2019480,5'


@pytest.mark.parametrize('attributes, reason', [
    ({'IRN': ['42']}, 'no such multimedia record'),
    ({'Identifier': ['no-such-identifier']}, 'no EMu record'),
])
def test_netx_to_emu_reports_assets_with_no_emu_record(attributes, reason):
    result = NetxToEmu(SyncFakeEMu(), FakeNetX(), WRITEBACK).sync_asset(
        asset(1, 'x.jpg', **attributes))
    assert result.action == rpt.MISSING
    assert reason in result.message


def test_netx_to_emu_error_when_an_atom_gets_many_values():
    result = NetxToEmu(SyncFakeEMu(), FakeNetX(), WRITEBACK).sync_asset(
        asset(1, FILE_1, IRN=['1213735'], Title=['one', 'two']))
    assert result.action == rpt.ERROR


def test_netx_window_covers_whole_days():
    first, last = day_bounds_ms('2026-12-20', '2026-12-21')
    assert last - first == 2 * 24 * 3600 * 1000 - 1
    clause, = modified_query('2026-12-20', '2026-12-21')
    assert clause['range']['field'] == 'modDate'
    assert clause['range']['min'] == str(first)
    assert clause['range']['includeMax'] is True


# # # Report

def test_report_summary_and_csv(tmp_path):
    report = rpt.SyncReport()
    report.add(rpt.SyncResult(rpt.EMU_TO_NETX, rpt.UPDATED, irn='1', asset_id='2',
                              changes={'Title': ['é']}))
    report.add(rpt.SyncResult(rpt.NETX_TO_EMU, rpt.CONFLICT, asset_id='3', message='why'))

    assert report.counts() == {(rpt.EMU_TO_NETX, rpt.UPDATED): 1,
                               (rpt.NETX_TO_EMU, rpt.CONFLICT): 1}
    assert 'netx-to-emu: 1 conflict' in report.summary()
    assert rpt.SyncReport().summary() == 'Nothing to sync'

    path = tmp_path / 'report.csv'
    report.write_csv(str(path))
    with open(path, encoding='utf-8', newline='') as csv_file:
        rows = list(csv.DictReader(csv_file))
    assert rows[0]['changes'] == '{"Title": ["é"]}'
    assert rows[1]['action'] == rpt.CONFLICT


# # # Command line

def test_window_defaults_to_today_and_yesterday():
    today = datetime.date(2026, 12, 21)
    assert cli.resolve_window(today=today) == ('2026-12-20', '2026-12-21')
    assert cli.resolve_window(days=1, today=today) == ('2026-12-21', '2026-12-21')
    assert cli.resolve_window('2026-12-01', '2026-12-02') == ('2026-12-01', '2026-12-02')


@pytest.mark.parametrize('since, until, days', [
    ('2026-12-21', '2026-12-20', 2),
    ('2026-01-01', '2026-12-31', 2),
    (None, None, 0),
])
def test_window_refuses_bad_ranges(since, until, days):
    with pytest.raises(ValueError):
        cli.resolve_window(since, until, days)


@pytest.mark.parametrize('argv', [
    ['netx-to-emu', '--irn', '1'],
    ['netx-to-emu', '--media'],
    ['emu-to-netx', '--asset-id', '1'],
    ['emu-to-netx', '--reimport', '--media'],
    ['emu-to-netx', '--irn', 'abc'],
    ['emu-to-netx', '--since', '2026-12-21', '--until', '2026-12-01'],
    ['emu-to-netx', '--env', 'LIVE', '--apply'],
    ['both', '--env', 'LIVE', '--apply'],
])
def test_bad_or_unsafe_arguments_are_refused(argv):
    with pytest.raises(SystemExit) as exit_info:
        cli.parse_args(argv)
    assert exit_info.value.code == 2


@pytest.mark.parametrize('argv', [
    ['emu-to-netx', '--env', 'LIVE'],                      # a dry run
    ['emu-to-netx', '--env', 'LIVE', '--apply', '--irn', '1213735'],
    ['netx-to-emu', '--env', 'LIVE', '--apply'],
    ['both', '--env', 'LIVE', '--apply', '--asset-id', '5'],
])
def test_safe_live_arguments_are_accepted(argv):
    assert cli.parse_args(argv).env == 'LIVE'


def test_named_ids_pick_the_directions():
    both_irn = cli.parse_args(['both', '--irn', '1'])
    assert cli.runs_emu_to_netx(both_irn) and not cli.runs_netx_to_emu(both_irn)
    both_window = cli.parse_args(['both'])
    assert cli.runs_emu_to_netx(both_window) and cli.runs_netx_to_emu(both_window)


def sync_config(tmp_path, writeback_rows=None):
    config = {'DSS_XML': DSS_XML, 'CONDITIONS_CSV': CONDITIONS_CSV,
              'DEPARTMENT_CSV': DEPARTMENT_CSV, 'LOG_OUTPUT': str(tmp_path) + os.sep}
    if writeback_rows is not None:
        config['NETX_EMU_WRITEBACK_CSV'] = write_csv(
            tmp_path / 'wb.csv', [['netx_attribute', 'emu_column']] + writeback_rows)
    return config


def test_run_both_directions_over_a_window(tmp_path):
    emu = SyncFakeEMu()
    netx = FakeNetX([asset(1, FILE_1, IRN=['1213735'], Subjects=['Edited in NetX'])])
    args = cli.parse_args(['both', '--since', '2026-12-20', '--until', '2026-12-21'])

    report = cli.run(args, sync_config(tmp_path, [['Subjects', 'DetSubject_tab']]), emu, netx)

    by_direction = {(r.direction, r.irn): r for r in report.results}
    assert by_direction[(rpt.NETX_TO_EMU, '1213735')].action == rpt.WOULD_UPDATE
    assert 'Subjects' not in by_direction[(rpt.EMU_TO_NETX, '1213735')].changes
    assert by_direction[(rpt.EMU_TO_NETX, '2019480')].action == rpt.MISSING
    assert ('emultimedia', {'AND': [
        {'data.AdmDateModified': {'range': {'gte': '2026-12-20', 'lte': '2026-12-21',
                                            'mode': 'date'}}},
        {'data.AdmPublishWebPassword': {'exact': {'value': 'Yes'}}}]}) in emu.queries


def test_run_with_no_writeback_skips_netx_to_emu(tmp_path):
    netx = FakeNetX([asset(1, FILE_1, IRN=['1213735'])])
    report = cli.run(cli.parse_args(['netx-to-emu']), sync_config(tmp_path), SyncFakeEMu(),
                     netx)
    assert report.results == []


def test_run_named_irns_fetches_them_afresh(tmp_path):
    emu = SyncFakeEMu()
    report = cli.run(cli.parse_args(['emu-to-netx', '--irn', '1213735', '--irn', '42']),
                     sync_config(tmp_path), emu, FakeNetX())
    assert ('GET', 'emultimedia/1213735', None) in emu.requests
    assert [(r.irn, r.action) for r in report.results] == [('1213735', rpt.MISSING),
                                                           ('42', rpt.MISSING)]


def test_main_runs_end_to_end_and_writes_the_report(tmp_path, monkeypatch):
    emu = SyncFakeEMu()
    netx = FakeNetX([asset(1, FILE_1, IRN=['1213735'], Title=['Old'])])
    seen = {}

    def emu_from_config(config):
        seen['emu_env'] = config['EMU_ENV']
        return emu

    def netx_from_config(config, netx_env=None):
        seen['netx_env'] = netx_env
        return netx

    monkeypatch.setattr(cli.setup, 'get_config_dams_netx', lambda: sync_config(tmp_path))
    monkeypatch.setattr(cli.setup, 'start_log_dams_netx', lambda **kwargs: None)
    monkeypatch.setattr(cli.EMuRestClient, 'from_config', staticmethod(emu_from_config))
    monkeypatch.setattr(cli.NetXClient, 'from_config', staticmethod(netx_from_config))

    report_path = tmp_path / 'out.csv'
    status = cli.main(['emu-to-netx', '--apply', '--report', str(report_path)])

    assert status == 0
    assert seen == {'emu_env': 'TEST', 'netx_env': 'TEST'}
    assert netx.assets[1]['attributes']['Title'] == ['V0359485F']
    with open(report_path, encoding='utf-8', newline='') as csv_file:
        actions = sorted(row['action'] for row in csv.DictReader(csv_file))
    assert actions == [rpt.MISSING, rpt.UPDATED]


def test_main_exits_1_when_a_record_needs_attention(tmp_path, monkeypatch):
    netx = FakeNetX([asset(1, FILE_1, IRN=['999'])])
    monkeypatch.setattr(cli.setup, 'get_config_dams_netx', lambda: sync_config(tmp_path))
    monkeypatch.setattr(cli.setup, 'start_log_dams_netx', lambda **kwargs: None)
    monkeypatch.setattr(cli.EMuRestClient, 'from_config',
                        staticmethod(lambda config: SyncFakeEMu()))
    monkeypatch.setattr(cli.NetXClient, 'from_config',
                        staticmethod(lambda config, netx_env=None: netx))
    assert cli.main(['emu-to-netx', '--irn', '1213735']) == 1


@pytest.mark.parametrize('module, argv, expected', [
    (emu_to_netx_updates, ['LIVE'], ['emu-to-netx', '--env', 'LIVE']),
    (emu_to_netx_updates, ['TEST', '--apply'], ['emu-to-netx', '--env', 'TEST', '--apply']),
    (netx_to_emu_updates, [], ['netx-to-emu', '--env', 'TEST']),
])
def test_old_scripts_run_the_new_sync(module, argv, expected, monkeypatch):
    calls = []
    monkeypatch.setattr(cli, 'main', lambda args: calls.append(args) or 0)
    assert module.main(argv) == 0
    assert calls == [expected]
