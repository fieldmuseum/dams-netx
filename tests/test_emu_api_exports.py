"""
Tests for building EMu's exports from the EMu REST API, with a fake API that serves the
sample records in data/sample_emurestapi_json. The steps then read what was built.

python3 -m pytest tests/test_emu_api_exports.py
"""

import glob
import json
import os
import shutil
import xml.etree.ElementTree as ET
import pytest
import emu_api_export
import prep_emu_media
import prep_emu_xml
import prep_pathadd
import tasks_dams_netx
from utils import emu_api_exports as exports
from utils import emu_rest
from utils import setup
from utils.emu_rest import irn_from_id


SAMPLES = 'data/sample_emurestapi_json/'
DAY = '2026-12-21'


def sample(name:str) -> dict:
    with open(SAMPLES + name, encoding='utf-8') as file:
        return json.load(file)


MM_1 = sample('fmnh_2024_mm_1213735.json')
MM_2 = sample('fmnh_2024_mm_2019480.json')
EVENT = sample('fmnh_2024_event_963.json')
CATALOGUE = sample('fmnh_2024_cat_393606.json')


def party(irn:str) -> dict:
    return {'id': f'emu:/fmnh/eparties/{irn}',
            'data': {'irn': {'id': f'emu:/fmnh/eparties/{irn}'},
                     'SummaryData': f'Party {irn}', 'AdmPublishWebNoPassword': 'Yes'}}


class FakeEMu:
    '''Serves the sample records, as EMuRestClient would'''

    def __init__(self):
        self.queries = []
        self.downloads = []

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def resources(self):
        return ['emultimedia', 'ecatalogue', 'eevents', 'eparties', 'erights', 'egroups',
                'eaudit']

    def search(self, module, query):
        self.queries.append((module, query))
        text = json.dumps(query)
        if module == 'emultimedia':
            return iter([MM_1, MM_2] if '"Yes"' in text else [])
        if module == 'egroups' and 'Static' in text:
            return iter([{'id': 'emu:/fmnh/egroups/13173', 'data': {
                'irn': {'id': 'emu:/fmnh/egroups/13173'}, 'GroupName': 'RI-31 Birds Photos',
                'GroupType': 'Static', 'Keys_tab': ['1213735', '2019480'],
                'SecDepartment_tab': ['Zoology']}}])
        if module == 'eaudit' and 'emultimedia' in text:
            return iter([{'id': 'emu:/fmnh/eaudit/545347671', 'data': {
                'irn': {'id': 'emu:/fmnh/eaudit/545347671'}, 'AudKey': '1716824',
                'AdmDateInserted': '2026-12-20'}}])
        return iter([])

    def record(self, module, ref):
        irn = irn_from_id(ref)
        if module == 'eparties':
            return party(irn)
        if module == 'erights':
            return {'id': f'emu:/fmnh/erights/{irn}', 'data': {
                'irn': {'id': f'emu:/fmnh/erights/{irn}'},
                'SummaryData': '(c) Field Museum of Natural History', 'RigType': 'Copyright',
                'RigOwnershipRef_tab': [{'id': 'emu:/fmnh/eparties/1'}]}}
        if (module, irn) == ('ecatalogue', '393606'):
            return CATALOGUE
        if (module, irn) == ('eevents', '963'):
            return EVENT
        return None

    def attachments(self, module, irn):
        return {
            ('emultimedia', '1213735'): [{'resource': 'ecatalogue',
                                          'column': 'MulMultiMediaRef_tab',
                                          'irns': ['393606']}],
            ('emultimedia', '2019480'): [{'resource': 'eevents',
                                          'column': 'MulMultiMediaRef_tab',
                                          'irns': ['963']}],
        }.get((module, irn_from_id(irn)), [])

    def download_media(self, irn, mime_type, mime_format, identifier, dest_path):
        self.downloads.append((irn, mime_type, mime_format, identifier))
        with open(dest_path, 'wb') as file:
            file.write(b'image bytes')
        return 11


def first_row(folder:str, out_dir) -> ET.Element:
    path = glob.glob(os.path.join(str(out_dir), folder, DAY, 'xml*'))[0]
    return ET.parse(path).getroot().findall('./tuple')[0]


def atom(element:ET.Element, path:str):
    found = element.find(path)
    assert found is not None, f'{path} is missing'
    return found.text


@pytest.fixture(name='built')
def fixture_built(tmp_path):
    '''Every export, built from the fake API into tmp_path'''
    emu = FakeEMu()
    counts = emu_api_export.build(emu, DAY, '2026-12-20', '2026-12-20', str(tmp_path))
    return tmp_path, emu, counts


def test_every_export_is_written(built):
    out_dir, emu, counts = built

    assert counts == {
        'NetX_emultimedia': 2, 'NetX_mm_catalogue': 2, 'NetX_mm_events': 2,
        'NetX_mm_exhobj_mm': 2, 'NetX_mm_exhobj_install': 2, 'NetX_groups': 1,
        'NetX_audit_unpublished_MM': 0, 'NetX_audit_deleted_MM': 1,
        'NetX_audit_unpublished_groups': 0, 'NetX_audit_deleted_groups': 0}
    for export in exports.EXPORTS:
        assert os.path.exists(os.path.join(out_dir, export.folder, DAY, 'xml-emu-api.xml'))

    # Searches cover the window, and the multimedia records are searched for once
    modules = [module for module, _ in emu.queries]
    assert modules.count('emultimedia') == 2  # published, and unpublished
    assert '"gte": "2026-12-20", "lte": "2026-12-20"' in json.dumps(emu.queries[0][1])


def test_multimedia_rows_are_laid_out_as_emu_exports_them(built):
    out_dir, _, _ = built
    row = first_row('NetX_emultimedia', out_dir)

    # Every column EMu's own export has is there, except the tables it leaves out when
    # empty (a record with no Contributor has no Contributor table)
    sample_export = glob.glob('data/xml_good_examples/NetX_emultimedia/*/*')[0]
    emu_row = ET.parse(sample_export).getroot().findall('./tuple')[0]
    ours = {child.get('name') for child in row}
    tables = {child.get('name') for child in emu_row if child.tag == 'table'}
    missing = {child.get('name') for child in emu_row} - ours
    assert missing <= tables
    assert {child.get('name') for child in emu_row if child.tag != 'table'} <= ours

    assert atom(row, "atom[@name='irn']") == '1213735'
    assert atom(row, "atom[@name='ChaMd5Sum']") == '31327a1a29ac617be33b204ed8d9a08a'
    assert atom(row, "atom[@name='MulMimeFormat']") == 'jpeg'
    assert atom(row, "tuple[@name='DetMediaRightsRef']/atom[@name='irn']") == '46'
    assert atom(row, "tuple[@name='DetMediaRightsRef']/atom[@name='RigType']") == 'Copyright'
    assert atom(row, "tuple[@name='DetMediaRightsRef']/table[@name='RigOwnershipRef_tab']"
                     "/tuple/atom[@name='SummaryData']") == 'Party 1'
    assert atom(row, "table[@name='Creator']/tuple/atom[@name='MulMultimediaCreatorRole']") \
        == 'Creator'
    assert atom(row, "table[@name='Creator']/tuple/atom[@name='SummaryData']").startswith(
        'Party ')
    assert atom(row, "table[@name='Supplementary']/tuple/atom[@name='SupIdentifier']") \
        == 'V0359485F.dng'
    assert atom(row, "table[@name='Supplementary']/tuple/atom[@name='SupFileSize']") \
        == '78813402'
    assert atom(row, "table[@name='Dates']/tuple/atom[@name='DetResourceDetailsDescription']") \
        == 'Created'
    assert atom(row, "table[@name='SecDepartment_tab']/tuple/atom[@name='SecDepartment']") \
        == 'Botany'
    # A reference with nothing in it is still written, as a tuple of empty atoms
    parent = row.find("tuple[@name='RelParentMediaRef']")
    assert [(a.get('name'), a.text) for a in parent] == [
        ('AudIdentifier', None), ('AdmPublishWebNoPassword', None), ('irn', None),
        ('SummaryData', None)]

    second = ET.parse(glob.glob(os.path.join(out_dir, 'NetX_emultimedia', DAY, 'xml*'))[0]
                      ).getroot().findall('./tuple')[1]
    assert atom(second, "table[@name='OtherNumbers']/tuple/atom[@name='MulOtherNumber']") \
        == 'CSZ73838'


def test_attached_records_and_groups(built):
    out_dir, _, _ = built

    catalogue = first_row('NetX_mm_catalogue', out_dir)
    assert atom(catalogue, "table[@name='MulMultiMediaRef_tab']/tuple/atom[@name='CatDepartment']"
                ) == 'Botany'

    events = ET.parse(glob.glob(os.path.join(out_dir, 'NetX_mm_events', DAY, 'xml*'))[0]
                      ).getroot().findall('./tuple')
    assert events[0].find("table[@name='MulMultiMediaRef_tab']") is None
    event = events[1].find("table[@name='MulMultiMediaRef_tab']/tuple")
    assert atom(event, "atom[@name='EveEventNumber']") == 'MM-100.111'
    # AdmGUIDValue comes from the API's AdmGUIDIsPreferred_grp rows
    assert atom(event, "table[@name='AdmGUIDValue_tab']/tuple/atom[@name='AdmGUIDValue']") \
        == 'e92227f9-29a7-4b69-9f8a-ac9d72b9fae8'

    group = first_row('NetX_groups', out_dir)
    assert [a.text for a in group.findall("table[@name='Keys_tab']/tuple/atom")] == [
        '1213735', '2019480']
    # netx_update_collections checks a table's text to see whether it has rows
    assert group.find("table[@name='Keys_tab']").text.strip() == ''
    assert group.find("table[@name='Keys_tab']").text

    deleted = first_row('NetX_audit_deleted_MM', out_dir)
    assert atom(deleted, "atom[@name='AudKey']") == '1716824'


def test_legacy_markup_groups():
    data = {'MulOtherNumber_tab': ['A1', 'B2'], 'MulOtherNumberSource_tab': ['Photo', None]}
    assert exports.group_rows(data, 'MulOtherNumber', ['MulOtherNumber',
                                                        'MulOtherNumberSource']) == [
        {'MulOtherNumber': 'A1', 'MulOtherNumberSource': 'Photo'},
        {'MulOtherNumber': 'B2', 'MulOtherNumberSource': None}]


@pytest.fixture(name='config')
def fixture_config(tmp_path, monkeypatch):
    '''A TEST config whose folders are in tmp_path, and an API that's FakeEMu'''
    config = {
        'EMU_SOURCE': 'api', 'EMU_ENV': 'TEST', 'NETX_ENV': 'TEST',
        'LOG_OUTPUT': str(tmp_path / 'logs') + '/',
        'TEST_ORIGIN_PATH_XML': str(tmp_path / 'exports') + '/',
        'TEST_DESTIN_PATH_XML': str(tmp_path / 'dss') + '/',
        'TEST_DESTIN_PATH_MEDIA': str(tmp_path / 'media') + '/',
        'TEST_ORIGIN_PATH_MEDIA': '', 'ORIGIN_PATH_XML': '', 'DESTIN_PATH_XML': '',
        'ORIGIN_PATH_MEDIA': '', 'DESTIN_PATH_MEDIA': '',
        'DEPARTMENT_CSV': 'data/config/SecDepartment_hierarchy.csv',
        'CONDITIONS_CSV': 'data/config/emu_netx_conditions.csv',
        'PATHADD_CSV': str(tmp_path / 'pathAdd.csv'),
    }
    os.makedirs(config['LOG_OUTPUT'])
    # The log file is named after the script that runs
    monkeypatch.setattr('sys.argv', ['tasks_dams_netx.py'])
    monkeypatch.setattr(setup, 'get_config_dams_netx', lambda *args, **kwargs: config)
    fake = FakeEMu()
    monkeypatch.setattr(emu_rest.EMuRestClient, 'from_config', lambda config: fake)
    config['fake'] = fake
    return config


def test_the_steps_read_what_is_built(config):
    counts = emu_api_export.main('TEST', DAY, '2026-12-20', '2026-12-20')
    assert counts['NetX_emultimedia'] == 2

    # The DSS XML for NetXIO has both records
    prep_emu_xml.main('TEST', DAY)
    dss = ET.parse(config['TEST_DESTIN_PATH_XML'] + 'dss_prepped.xml').getroot()
    assert len(dss) == 2
    assert 'V0359485F' in ET.tostring(dss, encoding='unicode')

    # pathAdd lists both files, each in its departments' folders
    prep_pathadd.main('TEST', DAY)
    with open(config['PATHADD_CSV'], encoding='utf-8') as file:
        rows = [line.split(',') for line in file.read().strip().splitlines()[1:]]
    assert {row[0] for row in rows} == {MM_1['data']['AudIdentifier'] + '.jpg',
                                        MM_2['data']['AudIdentifier'] + '.jpg'}
    assert [MM_1['data']['AudIdentifier'] + '.jpg', 'Portal/Museum Media/Botany/'] in rows


class FakeExifTool:
    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def get_tags(self, *args, **kwargs):
        return []

    def set_tags(self, *args, **kwargs):
        return None


def test_media_files_download_from_the_api(config, monkeypatch):
    monkeypatch.setattr(prep_emu_media, 'ExifToolHelper', FakeExifTool)
    emu_api_export.main('TEST', DAY, '2026-12-20', '2026-12-20')

    prep_emu_media.main('TEST', DAY)

    assert config['fake'].downloads == [('1213735', 'image', 'jpeg', 'V0359485F.jpg'),
                                        ('2019480', 'image', 'jpeg', 'CSZ73838.jpg')]
    copied = sorted(os.path.basename(path) for path in glob.glob(
        config['TEST_DESTIN_PATH_MEDIA'] + '**/*.*', recursive=True))
    assert copied == sorted([MM_1['data']['AudIdentifier'] + '.jpg',
                             MM_2['data']['AudIdentifier'] + '.jpg'])


def test_the_window_and_its_limits(monkeypatch):
    monkeypatch.delenv('DAMS_NETX_SINCE', raising=False)
    monkeypatch.delenv('DAMS_NETX_UNTIL', raising=False)
    assert emu_api_export.window('2026-1-5') == ('2026-01-04', '2026-01-04')
    assert emu_api_export.window('2026-1-5', '2025-12-30') == ('2025-12-30', '2026-01-04')

    monkeypatch.setenv('DAMS_NETX_SINCE', '2026-01-01')
    assert emu_api_export.window('2026-1-5') == ('2026-01-01', '2026-01-04')

    with pytest.raises(ValueError):
        emu_api_export.window('2026-1-5', '2026-01-05', '2026-01-04')
    with pytest.raises(ValueError):
        emu_api_export.window('2026-3-5', '2026-01-01')


def test_live_needs_confirmed_criteria(config):
    with pytest.raises(RuntimeError, match='confirmed=True'):
        emu_api_export.main('LIVE', DAY)


def test_it_wont_mix_with_emus_own_export(config):
    folder = config['TEST_ORIGIN_PATH_XML'] + f'NetX_emultimedia/{DAY}/'
    os.makedirs(folder)
    shutil.copy(glob.glob('data/xml_good_examples/NetX_emultimedia/*/*')[0], folder)

    with pytest.raises(FileExistsError):
        emu_api_export.main('TEST', DAY, '2026-12-20', '2026-12-20')


def test_compare(built, tmp_path):
    out_dir, _, _ = built
    emu_dir = tmp_path / 'emu'
    for export in exports.EXPORTS:
        shutil.copytree(os.path.join(out_dir, export.folder),
                        os.path.join(emu_dir, export.folder))
    assert emu_api_export.compare(str(out_dir), str(emu_dir), DAY)

    # EMu's export has a record the API search didn't find
    path = glob.glob(os.path.join(emu_dir, 'NetX_emultimedia', DAY, 'xml*'))[0]
    tree = ET.parse(path)
    tree.getroot().find("tuple/atom[@name='irn']").text = '999'
    tree.write(path)
    assert not emu_api_export.compare(str(out_dir), str(emu_dir), DAY)


def test_the_run_stops_if_the_exports_cant_be_built(config, monkeypatch):
    monkeypatch.setattr(setup, 'get_sys_argv', lambda *args: ('TEST', DAY, 'TEST'))
    config.update({'TEST_NETXIO_PROPS': 'x', 'TEST_NETXIO_DSS_PROPS': 'x', 'NETXIO_JAR': 'x'})

    def fail(*args, **kwargs):
        raise RuntimeError('EMu API down')

    called = []
    monkeypatch.setattr(emu_api_export, 'main', fail)
    monkeypatch.setattr(prep_emu_media, 'main', lambda *a, **k: called.append('media'))
    monkeypatch.setattr(tasks_dams_netx.run_report.Run, 'finish', lambda self, config: None)

    assert tasks_dams_netx.main() == 1
    assert called == []
