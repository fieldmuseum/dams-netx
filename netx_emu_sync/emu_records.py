'''
One EMu multimedia record, as the DSS fields that NetX attributes are set from

This reuses the nightly pipeline rather than re-implementing it:
1. PR #99's export Builder (utils/emu_api_exports.py) writes the record as the rows EMu's
   NetX exports would hold for it: the multimedia row, and its catalogue, event and
   exhibit-object rows (following references and reverse attachments through the API);
2. prep_emu_xml.parse_emu_to_dss turns those rows into the DSS record, exactly as for
   the nightly DSS file.
So a value set through the API matches the one the nightly DSS run would set.
'''

from __future__ import annotations

import xml.etree.ElementTree as ET
import prep_emu_xml
from utils import emu_api_exports as exports
from utils import xml_tools


MULTIMEDIA_EXPORT = 'NetX_emultimedia'
CATALOGUE_EXPORT = 'NetX_mm_catalogue'
EVENTS_EXPORT = 'NetX_mm_events'
EXHIBIT_MM_EXPORT = 'NetX_mm_exhobj_mm'
EXHIBIT_INSTALL_EXPORT = 'NetX_mm_exhobj_install'

# The columns a record needs before it can go to NetX (prep_emu_xml skips the rest)
REQUIRED_COLUMNS = ('AudIdentifier', 'MulIdentifier', 'ChaMd5Sum')


def exports_by_folder() -> dict:
    '''PR #99's export definitions, by folder name'''

    return {export.folder: export for export in exports.EXPORTS}


def missing_required(data:dict) -> list:
    '''The REQUIRED_COLUMNS a record's data lacks'''

    return [column for column in REQUIRED_COLUMNS if not data.get(column)]


def _export_row(builder, record:dict, export, linebreaks_to_commas:bool=False) -> ET.Element:
    '''One export row for the record, with EMu's column names moved into the tags'''

    table = ET.Element('table', name=export.module)
    table.append(builder.row(record, export))
    rows = xml_tools.fix_emu_xml_tags(table)
    if linebreaks_to_commas:
        rows = xml_tools.convert_linebreaks_to_commas(rows)
    return rows[0]


def dss_fields(emu, record:dict, conditions:list, builder=None) -> dict:
    '''
    {DSS column: text} for one emultimedia record from the EMu REST API. `emu` is an
    EMuRestClient (or anything with its record() and attachments()); `conditions` come
    from utils.emu_netx_map.get_emu_netx_conditions. Pass one builder for many records,
    so referenced records are fetched once.
    '''

    data = record.get('data') or {}
    missing = missing_required(data)
    if missing:
        raise ValueError(f'The record has no {", ".join(missing)}: it has no file for NetX')

    builder = builder or exports.Builder(emu)
    definitions = exports_by_folder()

    multimedia = _export_row(builder, record, definitions[MULTIMEDIA_EXPORT],
                             linebreaks_to_commas=True)
    attached = {folder: _export_row(builder, record, definitions[folder])
                for folder in (CATALOGUE_EXPORT, EVENTS_EXPORT, EXHIBIT_MM_EXPORT,
                               EXHIBIT_INSTALL_EXPORT)}

    dss_record = prep_emu_xml.parse_emu_to_dss(
        multimedia,
        attached[EVENTS_EXPORT],
        attached[CATALOGUE_EXPORT],
        attached[EXHIBIT_MM_EXPORT],
        attached[EXHIBIT_INSTALL_EXPORT],
        conditions,
        )

    return {child.tag: child.text for child in dss_record}
