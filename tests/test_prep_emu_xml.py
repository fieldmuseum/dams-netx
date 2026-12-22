'''Tests for prep_emu_xml.py, on the sample exports in data/xml_good_examples'''

import glob
import xml.etree.ElementTree as ET
import pytest
import prep_emu_xml
from utils import emu_netx_map
from utils import xml_tools


EXAMPLES = 'data/xml_good_examples/'
EXPORT_DATE = '2022-12-22'


def load_export(folder:str) -> ET.Element:
    '''Load a sample export and move EMu's column names into the tags'''

    path = glob.glob(f'{EXAMPLES}{folder}/{EXPORT_DATE}/xml*')[0]
    return xml_tools.fix_emu_xml_tags(ET.parse(path).getroot())


@pytest.fixture(scope='module')
def dss_records() -> dict:
    '''The sample multimedia records, parsed to DSS records, by irn'''

    records = xml_tools.convert_linebreaks_to_commas(load_export('NetX_emultimedia'))
    catalogue = load_export('NetX_mm_catalogue')
    events = load_export('NetX_mm_events')
    conditions = emu_netx_map.get_emu_netx_conditions('data/config/emu_netx_conditions.csv')

    def match(export, aud_identifier):
        found = [row for row in export if row.find('AudIdentifier').text == aud_identifier]
        return found[0] if found else None

    parsed = {}
    for record in records:
        aud_identifier = record.find('AudIdentifier').text
        dss = prep_emu_xml.parse_emu_to_dss(record, match(events, aud_identifier),
                                            match(catalogue, aud_identifier), None, None,
                                            conditions)
        parsed[record.find('irn').text] = {child.tag: child.text for child in dss}
    return parsed


def test_xml_file_can_be_parsed():
    '''The sample EMu export is well formed'''

    records = load_export('NetX_emultimedia')
    assert isinstance(records, ET.Element)
    assert len(records) == 10


def test_netx_filename_is_aud_identifier_plus_extension(dss_records):
    '''NetX file names are the AudIdentifier with the EMu file's extension'''

    record = dss_records['1320900']
    assert record['NetxFilename'] == '5eab6a0f-21be-405f-b8a6-812145083938.jpg'


def test_dss_fields(dss_records):
    '''Atoms, tables, references, groups and reverse attachments are all mapped'''

    record = dss_records['1716824']
    assert record['MulTitle'] == 'Wild Ass on camel'
    assert record['DetSubject_tab'] == '"NHPRC2004","Elliot_book"'
    assert record['DetMediaRightsRef_Summary'] == '(c) Field Museum of Natural History'
    assert record['MulMultimediaCreatorRole_tab'] == 'Photographer'
    assert record['CatDepartment'] == '"Botany"'


def test_conditional_date_field(dss_records):
    '''A "Created" date is mapped to DetResourceDetailDate_Created by the conditions CSV'''

    assert dss_records['1716824']['DetResourceDetailDate_Created'] == '1896-05-'
