'''
Which EMu columns map to which NetX attributes, and how values convert between them

EMu → NetX uses the DSS mapping in syncedMetadata.xml, the same one NetX's own DSS job
reads, so the API sync writes the attributes the nightly DSS run would.

NetX → EMu (write-back) uses a short, explicit list of NetX-owned fields: a CSV with the
columns netx_attribute,emu_column. Only plain text columns and value tables may be written
back; identifiers, file names, publishing and security fields, record status, audit
columns and columns whose value is transformed on the way to NetX are refused.
'''

from __future__ import annotations

import csv
import datetime
import io
import os
from utils import emu_netx_map


# The DSS key column; NetX matches it to the asset's file name, not an attribute
DSS_KEY_COLUMN = 'NetxFilename'

# EMu columns that NetX must never write back to
PROTECTED_EMU_COLUMNS = frozenset({
    'irn', 'AudIdentifier', 'MulIdentifier', 'AudAccessURI',
    'AudAssociatedSpecimen',          # prefixed with a URL on the way to NetX
    'AdmDateInserted', 'AdmDateModified', 'AdmInsertedBy', 'AdmModifiedBy',
    'AdmPublishWebNoPassword', 'AdmPublishWebPassword', 'AdmAssetSourceDAMS',
    'SecRecordStatus', 'SecDepartment_tab',
})

# EMu value tables that may be written back (NetX multi-value attribute ↔ _tab list)
WRITABLE_EMU_TABLES = frozenset({
    'DetSubject_tab', 'AudSubjectOrientation_tab', 'AudSubjectPart_tab',
})


class MappingError(ValueError):
    '''A field mapping is missing or not allowed'''


def load_attribute_map(dss_xml_path:str, exclude_attributes=()) -> dict:
    '''
    {DSS column: NetX attribute} from syncedMetadata.xml, without the file-name key and
    without any attribute in exclude_attributes (e.g. the NetX-owned write-back fields).
    '''

    dss_map = emu_netx_map.get_dss_xml(dss_xml_path)
    if not dss_map:
        raise MappingError(f'No EMu→NetX field map found in DSS_XML: {dss_xml_path}')

    excluded = set(exclude_attributes)
    return {column: attribute for column, attribute in dss_map.items()
            if column != DSS_KEY_COLUMN and attribute not in excluded}


def writable_emu_columns() -> set:
    '''The EMu columns that a NetX attribute may be written back to'''

    atoms = set(emu_netx_map.emu_netx_atoms().values())
    return (atoms | set(WRITABLE_EMU_TABLES)) - set(PROTECTED_EMU_COLUMNS)


def load_writeback_map(csv_path:str) -> dict:
    '''
    {NetX attribute: EMu column} for the NetX-owned fields written back to EMu, from a CSV
    with the columns netx_attribute,emu_column. A missing or empty file means no
    write-back. Refuses columns not in writable_emu_columns().
    '''

    if not csv_path or not os.path.isfile(csv_path):
        return {}

    with open(csv_path, encoding='utf-8', newline='') as csv_file:
        rows = list(csv.DictReader(
            line for line in csv_file if line.strip() and not line.startswith('#')))

    allowed = writable_emu_columns()
    writeback = {}
    for row in rows:
        attribute = (row.get('netx_attribute') or '').strip()
        column = (row.get('emu_column') or '').strip()
        if not attribute or not column:
            raise MappingError(f'Check {csv_path}: each row needs netx_attribute and '
                               f'emu_column ({row})')
        if column not in allowed:
            raise MappingError(f'Check {csv_path}: EMu column {column} may not be written '
                               'from NetX (it is protected, transformed, or not mapped)')
        writeback[attribute] = column

    return writeback


def dss_value_to_netx(text) -> list:
    '''
    A DSS value as a NetX attribute's list of values. A table comes out of
    prep_emu_xml as '"a","b"' and becomes ["a", "b"]; any other text is one value;
    an empty value is [] (DSS maps with skip_null="false", so it clears the attribute).
    '''

    if text is None:
        return []

    text = str(text).strip()
    if not text:
        return []

    if len(text) >= 2 and text.startswith('"') and text.endswith('"'):
        values = next(csv.reader(io.StringIO(text), skipinitialspace=True))
        return [value.strip() for value in values if value.strip()]

    return [text]


def normalize_netx_values(values) -> list:
    '''A NetX attribute's values, stripped, empties dropped, for comparing'''

    if values is None:
        return []
    if isinstance(values, str):
        values = [values]
    return [str(value).strip() for value in values if str(value).strip()]


# How dates are written: YYYY-MM-DD by EMu and the DSS file, MM/DD/YYYY by NetX when it
# returns a DATE attribute
DATE_FORMATS = ('%Y-%m-%d', '%m/%d/%Y')


def as_date(text):
    '''A value written as a date in one of DATE_FORMATS, as a date; else None'''

    for date_format in DATE_FORMATS:
        try:
            return datetime.datetime.strptime(str(text).strip(), date_format).date()
        except ValueError:
            continue
    return None


def same_dates(first:list, second:list) -> bool:
    '''Whether two lists of values match item by item, with dates compared as days
    however each is written'''

    if not first or len(first) != len(second):
        return False
    return all(one == other or (as_date(one) is not None and as_date(one) == as_date(other))
               for one, other in zip(first, second))


def same_values(first, second) -> bool:
    '''
    Whether two attribute values hold the same text. ["a, b"] and ["a", "b"] count as
    the same: unquoted text with commas is one DSS value, but NetX may store it split
    into several if the attribute takes many values. Dates count as the same when they
    are the same day, so EMu's 2013-11-26 matches NetX's 11/26/2013.
    '''

    first = normalize_netx_values(first)
    second = normalize_netx_values(second)
    return (first == second or ', '.join(first) == ', '.join(second)
            or same_dates(first, second))


def attribute_changes(desired:dict, current:dict) -> dict:
    '''The attributes in desired whose values differ from current ({name: [values]})'''

    return {name: values for name, values in desired.items()
            if not same_values(values, current.get(name))}


def emu_value_as_list(value) -> list:
    '''An EMu value (an atom, a _tab list, or a reference) as a list of strings'''

    if value is None or value == '':
        return []
    if isinstance(value, list):
        return normalize_netx_values([item.get('id') if isinstance(item, dict) else item
                                      for item in value])
    if isinstance(value, dict):
        return normalize_netx_values([value.get('id')])
    return normalize_netx_values([value])


def netx_values_to_emu(emu_column:str, values:list):
    '''
    NetX values as the EMu value to write: a list for a _tab column, text for an atom.
    Raises MappingError when an atom would get more than one value.
    '''

    values = normalize_netx_values(values)

    if emu_column.endswith('_tab'):
        return values

    if len(values) > 1:
        raise MappingError(f'EMu column {emu_column} holds one value, but NetX has '
                           f'{len(values)}: {values}')
    return values[0] if values else None
