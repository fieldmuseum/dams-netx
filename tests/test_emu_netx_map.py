'''Tests for utils.emu_netx_map'''

import pytest
from utils import emu_netx_map


DSS_XML = 'data/config/syncedMetadata.xml'
DEPARTMENT_CSV = 'data/config/SecDepartment_hierarchy.csv'


def test_get_dss_xml_maps_emu_columns_to_netx_attributes():
    '''syncedMetadata.xml gives {EMu/DSS column: NetX attribute} (it used to give {})'''

    dss_map = emu_netx_map.get_dss_xml(DSS_XML)

    assert dss_map['MulTitle'] == 'Title'
    assert dss_map['irn'] == 'IRN'
    assert dss_map['SecDepartment_tab'] == 'Security Department'
    assert dss_map['NetxFilename'] == 'file'
    assert len(dss_map) > 60


def test_get_dss_xml_missing_file():
    '''A missing file gives an empty map, not a NameError'''

    assert emu_netx_map.get_dss_xml('no/such/file.xml') == {}


def test_get_emu_netx_map_matches_get_dss_xml(fake_config):
    '''The two readers of syncedMetadata.xml agree'''

    pairs = emu_netx_map.get_emu_netx_map(fake_config)
    dss_map = emu_netx_map.get_dss_xml(DSS_XML)

    for pair in pairs:
        (netx_attribute, emu_column), = pair.items()
        assert dss_map[emu_column] == netx_attribute


@pytest.mark.parametrize('department, folder', [
    ('Botany', 'Botany/'),
    (' Botany ', 'Botany/'),
])
def test_get_folder_hierarchy(department, folder):
    '''A department maps to its NetX folder path'''

    assert emu_netx_map.get_folder_hierarchy(department, DEPARTMENT_CSV) == folder


def test_get_folder_hierarchy_level_2():
    '''A level-2 department is nested under its parent'''

    rows = [line.split(',') for line in open(DEPARTMENT_CSV, encoding='utf-8')]
    level_2 = [row for row in rows[1:] if len(row) > 2 and row[2].strip().strip('"')]
    if not level_2:
        pytest.skip('No level-2 departments in the CSV')

    parent = level_2[0][1].strip('"')
    child = level_2[0][2].strip().strip('"')
    assert emu_netx_map.get_folder_hierarchy(child, DEPARTMENT_CSV) == f'{parent}/{child}/'


def test_get_folder_hierarchy_unknown():
    '''An unknown department gives None'''

    assert emu_netx_map.get_folder_hierarchy('Not a department', DEPARTMENT_CSV) is None


def test_get_emu_netx_conditions():
    '''The conditions CSV loads as a list of dicts; a missing file gives []'''

    conditions = emu_netx_map.get_emu_netx_conditions('data/config/emu_netx_conditions.csv')
    assert conditions[0]['then_field'] == 'DetResourceDetailDate_Created'
    assert emu_netx_map.get_emu_netx_conditions('nope.csv') == []
    assert emu_netx_map.get_condition_field_list(conditions) == [
        'DetResourceDetailDate_Created']


@pytest.mark.parametrize('raw, clean', [
    ('my file (1).jpg', 'my_file_1.jpg'),
    ('plain.tif', 'plain.tif'),
])
def test_clean_emu_filename(raw, clean):
    '''Spaces and special characters become underscores; the extension stays'''

    assert emu_netx_map.clean_emu_filename(raw) == clean
