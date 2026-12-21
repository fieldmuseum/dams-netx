'''Tests for utils.xml_tools, on the sample exports in data/xml_good_examples'''

import glob
import xml.etree.ElementTree as ET
import pytest
from utils.xml_tools import (convert_linebreaks_to_commas, convert_pipe_to_unique_commas,
                             fix_emu_xml_tags)


@pytest.fixture
def emu_records_raw() -> ET.Element:
    '''The sample emultimedia export, as EMu writes it'''

    path = glob.glob('data/xml_good_examples/NetX_emultimedia/2022-12-22/xml*')[0]
    return ET.parse(path).getroot()


def test_fix_emu_xml_tags(emu_records_raw):
    """fix_emu_xml_tags makes EMu column names the tag names"""

    test_xml = fix_emu_xml_tags(emu_records_raw)

    for child_node in test_xml:
        assert child_node.tag == 'data'
        for emu_column in child_node:
            assert emu_column.tag != "atom"
            assert len(emu_column.attrib) == 0


def test_convert_linebreaks_to_commas(emu_records_raw):
    """Table values become one quoted, comma-delimited value"""

    test_xml = convert_linebreaks_to_commas(fix_emu_xml_tags(emu_records_raw))

    departments = [record.find('SecDepartment_tab').text for record in test_xml]
    assert '"Library","Photo Archives"' in departments
    for value in departments:
        assert value.startswith('"') and value.endswith('"')


@pytest.mark.parametrize('piped, expected', [
    ('a | b | a', '"a","b"'),
    ('a', '"a"'),
])
def test_convert_pipe_to_unique_commas(piped, expected):
    '''Pipe-delimited values become unique, quoted, comma-delimited values'''

    assert convert_pipe_to_unique_commas(piped) == expected
