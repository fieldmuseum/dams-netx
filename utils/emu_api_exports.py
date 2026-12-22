'''
EMu's NetX exports, rebuilt from the EMu REST API

dams-netx's steps read EMu's scheduled XML exports: one file per export and day, such as
NetX_emultimedia/2026-12-21/xml61801-062423.000001. This module writes the same files from
the REST API, so those steps run unchanged.

Each export below lists its columns the way EMu's export does. The <?schema ?> block at the
top of each file in data/xml_good_examples shows them. In the XML, a column is one of:
- an atom: <atom name="MulTitle">...</atom>
- a table of values: <table name="SecDepartment_tab"><tuple><atom name="SecDepartment">
- a reference: <tuple name="DetMediaRightsRef"> holding columns of the record it refers to
- a group, named in EMu's export (e.g. "Creator"): <table name="Creator">, a <tuple> a row
- a reverse attachment: <table name="MulMultiMediaRef_tab">, with a <tuple> for each record
  in another module whose column refers to this record

The API returns a reference as an id only, and a group's rows as a "..._grp" list. So
building the XML takes more requests: one per referenced record (each fetched once a run),
and one per multimedia record for the records that attach to it.

THE SEARCH CRITERIA ARE NOT CONFIRMED. Each export's `query` is inferred from the sample
exports in data/xml_good_examples, not read from EMu's scheduled export definitions. Until
someone checks an export's query against EMu's, and sets its `confirmed` to True, a LIVE run
refuses to start. `python3 emu_api_export.py TEST <date> --compare <folder>` compares the
records each query finds with EMu's own export of the same day.
'''

import re
import xml.etree.ElementTree as ET
from utils.emu_rest import irn_from_id


# The module of exhibition objects, whose InsMultimediaRef_tab and MulMultiMediaRef_tab
# refer to multimedia. Not confirmed: the sample API schemas don't include it.
EXHIBIT_OBJECTS = 'eexhibitobjects'


class Tab:
    '''A table of values, e.g. SecDepartment_tab, written with atoms named SecDepartment.
    If the record has no such list, the values come from the group rows that hold the
    atom's column, as AdmGUIDValue does in AdmGUIDIsPreferred_grp.'''

    def __init__(self, name:str):
        self.name = name
        self.atom = re.sub(r'(_tab|0)$', '', name)


class As:
    '''An atom named `name`, holding the value of another column, `source`'''

    def __init__(self, name:str, source:str):
        self.name = name
        self.source = source


class Ref:
    '''A reference to one record of `module`, written as a tuple of its columns'''

    def __init__(self, name:str, module:str, columns:list):
        self.name = name
        self.module = module
        self.columns = columns


class RefTab(Ref):
    '''A table of references to records of `module`, written with a tuple each'''


class Group:
    '''Rows of a nested table, written as a table named `name` with a tuple a row. The API
    returns them as the "..._grp" list whose rows have the `key` column.'''

    def __init__(self, name:str, key:str, columns:list):
        self.name = name
        self.key = key
        self.columns = columns


class Inline:
    '''In a group row: columns of the record that the row's `column` refers to, written
    straight into the row, as EMu's export does for Creator and RelatedMedia'''

    def __init__(self, column:str, module:str, columns:list):
        self.column = column
        self.module = module
        self.columns = columns


class Attached:
    '''Records of `module` whose `column` refers to this record, written as a table named
    `name` with a tuple each'''

    def __init__(self, name:str, module:str, column:str, columns:list):
        self.name = name
        self.module = module
        self.column = column
        self.columns = columns


class Export:
    '''One of EMu's scheduled exports: the folder it's written to, the module its records
    come from, its columns, and either a query or the export whose records it reuses'''

    def __init__(self, folder:str, module:str, columns:list, query=None,
                 records_of:str=None, confirmed:bool=False):
        self.folder = folder
        self.module = module
        self.columns = columns
        self.query = query
        self.records_of = records_of
        self.confirmed = confirmed

    def irn_column(self) -> str:
        '''The column holding the irn of the record an export row is about: AudKey in
        the audit exports, which list the irns of deleted or unpublished records there'''

        names = [column.name if isinstance(column, As) else column
                 for column in self.columns if isinstance(column, (str, As))]
        return 'AudKey' if 'AudKey' in names else 'irn'


# Search filters: https://help.emu.axiell.com/emurestapi/latest/05-Appendices-Query.html

def date_range(column:str, since:str, until:str) -> dict:
    '''Records whose date column is from since to until (YYYY-MM-DD), inclusive'''
    return {f'data.{column}': {'range': {'gte': since, 'lte': until, 'mode': 'date'}}}


def exact(column:str, value:str) -> dict:
    '''Records whose column, or one of the values in a _tab column, is value'''
    return {f'data.{column}': {'exact': {'value': value}}}


def published_multimedia(since, until):
    '''Multimedia changed in the window and published to the DAMS. Inferred: every record
    in the sample export has AdmPublishWebPassword "Yes".'''
    return {'AND': [date_range('AdmDateModified', since, until),
                    exact('AdmPublishWebPassword', 'Yes')]}


def unpublished_multimedia(since, until):
    '''Multimedia changed in the window and not published to the DAMS. EMu's own export
    reads the audit log instead. This finds more: a record that was never published turns
    up too, and removing an asset NetX doesn't have changes nothing.'''
    return {'AND': [date_range('AdmDateModified', since, until),
                    exact('AdmPublishWebPassword', 'No')]}


def static_groups(since, until):
    '''Static groups changed in the window. Inferred: the sample export holds only static
    groups, from many departments, with no other field in common.'''
    return {'AND': [date_range('AdmDateModified', since, until),
                    exact('GroupType', 'Static')]}


def unpublished_groups(since, until):
    '''Groups changed in the window and not published. Inferred, as for multimedia.'''
    return {'AND': [date_range('AdmDateModified', since, until),
                    exact('AdmPublishWebPassword', 'No')]}


def deleted(module:str):
    '''A filter for audit-log entries of records of `module` deleted in the window'''

    def query(since, until):
        return {'AND': [date_range('AdmDateInserted', since, until),
                        exact('AudTable', module),
                        exact('AudOperation', 'delete')]}
    return query


# Columns, in the order of EMu's exports. Leave out a column EMu's export doesn't have:
# prep_emu_xml fails on some that utils/emu_netx_map.py maps but the DSS schema lacks,
# such as AdmAssetSourceDAMS and AudAssociatedObservations.

PARTY_SUMMARY = ['SummaryData', 'AdmPublishWebNoPassword', 'irn']
MEDIA_SUMMARY = ['AudIdentifier', 'AdmPublishWebNoPassword', 'irn', 'SummaryData']

MULTIMEDIA_COLUMNS = [
    'AudIdentifier', 'irn', 'MulTitle', 'MulDescription',
    Tab('DetSubject_tab'),
    Ref('DetMediaRightsRef', 'erights', [
        'irn', 'SummaryData', 'RigType', 'RigOtherNumber', 'Rig1WebLink',
        RefTab('RigOwnershipRef_tab', 'eparties', ['SummaryData'])]),
    Group('Creator', 'MulMultimediaCreatorRef', [
        Inline('MulMultimediaCreatorRef', 'eparties', PARTY_SUMMARY),
        'MulMultimediaCreatorRole']),
    Group('Supplementary', 'SupIdentifier', [
        'SupIdentifier', 'SupHeight', 'SupWidth', 'SupFileSize']),
    Tab('SecDepartment_tab'),
    Ref('RelParentMediaRef', 'emultimedia', MEDIA_SUMMARY),
    'MulIdentifier', 'ChaMd5Sum', 'MulMimeType', 'MulMimeFormat', 'MulDocumentType',
    Ref('DetPublisherRef', 'eparties', ['AdmPublishWebNoPassword', 'irn']),
    Group('Contributor', 'DetContributorRef', [
        'DetContributorRole',
        Inline('DetContributorRef', 'eparties', PARTY_SUMMARY)]),
    Group('Dates', 'DetResourceDetailsDate', [
        'DetResourceDetailsDate', 'DetResourceDetailsDescription']),
    'DetResourceType', 'DetCoverage', 'DetSource', 'ChaMediaForm', 'ChaFileSize',
    'ChaImageResolution', 'ChaImageHeight', 'ChaImageWidth', 'ChaImageColorDepth',
    'ChaVideoFilmLength',
    Tab('SupMimeType_tab'), Tab('SupMimeFormat_tab'), Tab('SupFileSize_tab'),
    Tab('SupMD5Checksum_tab'),
    Group('RelatedMedia', 'RelRelatedMediaRef', [
        Inline('RelRelatedMediaRef', 'emultimedia', MEDIA_SUMMARY),
        'RelRelationship']),
    'AdmDateInserted', 'AdmDateModified', 'AdmInsertedBy', 'AdmModifiedBy',
    'AudAccessURI', 'AudACDescription', 'AudAssociatedObservation',
    'AudAssociatedSpecimen', 'AudCaptureDevice',
    'AudCitation', 'AudDerivedFrom', 'AudFundingAttribution', 'AudLifeStage', 'AudNumbers',
    'AudRelatedGeography', 'AudRelatedResourceID', 'AudSex', 'AudSubjectOrientation',
    Tab('AudSubjectOrientation_tab'), Tab('AudSubjectPart_tab'),
    'AudTaxonCoverage', 'AudTemporalCoverage', 'AudVernacularName',
    'SecRecordStatus', 'AdmPublishWebNoPassword', 'AdmPublishWebPassword', 'RelNotes',
    Tab('ChaRepository_tab'),
    Group('OtherNumbers', 'MulOtherNumber', ['MulOtherNumber', 'MulOtherNumberSource']),
]

MULTIMEDIA_IDS = ['AudIdentifier', 'MulIdentifier', 'irn']

EXHIBIT_OBJECT_COLUMNS = [
    'StaEventCatalogueNumber',
    Ref('StaEventRef', 'eevents', ['SummaryData']),
    'MeaConfirmedDepth', 'MeaConfirmedWidth', 'MeaConfirmedHeight', 'MeaConfirmedWeight',
]

AUDIT_COLUMNS = ['irn', 'AudKey', 'AdmDateInserted']
# For the unpublished exports, built from the records themselves rather than the audit log
UNPUBLISHED_COLUMNS = ['irn', As('AudKey', 'irn'), As('AdmDateInserted', 'AdmDateModified')]

EXPORTS = [
    Export('NetX_emultimedia', 'emultimedia', MULTIMEDIA_COLUMNS,
           query=published_multimedia),
    Export('NetX_mm_catalogue', 'emultimedia', MULTIMEDIA_IDS + [
        Attached('MulMultiMediaRef_tab', 'ecatalogue', 'MulMultiMediaRef_tab',
                 ['CatDepartment', 'CatCatalog'])],
           records_of='NetX_emultimedia'),
    Export('NetX_mm_events', 'emultimedia', MULTIMEDIA_IDS + [
        Attached('MulMultiMediaRef_tab', 'eevents', 'MulMultiMediaRef_tab', [
            'EveTypeOfEvent', 'EveEventNumber', 'EveShortName', 'EveEventTitle',
            Tab('AdmGUIDValue_tab'), 'AdmPublishWebPassword'])],
           records_of='NetX_emultimedia'),
    Export('NetX_mm_exhobj_mm', 'emultimedia', MULTIMEDIA_IDS + [
        Attached('MulMultiMediaRef_tab', EXHIBIT_OBJECTS, 'MulMultiMediaRef_tab',
                 EXHIBIT_OBJECT_COLUMNS)],
           records_of='NetX_emultimedia'),
    Export('NetX_mm_exhobj_install', 'emultimedia', MULTIMEDIA_IDS + [
        Attached('InsMultimediaRef_tab', EXHIBIT_OBJECTS, 'InsMultimediaRef_tab',
                 EXHIBIT_OBJECT_COLUMNS)],
           records_of='NetX_emultimedia'),
    Export('NetX_groups', 'egroups', [
        'irn', 'GroupName', 'GroupType', 'Query', 'UserId',
        Tab('Keys_tab'), Tab('SecDepartment_tab')],
           query=static_groups),
    Export('NetX_audit_unpublished_MM', 'emultimedia', UNPUBLISHED_COLUMNS,
           query=unpublished_multimedia),
    Export('NetX_audit_deleted_MM', 'eaudit', AUDIT_COLUMNS, query=deleted('emultimedia')),
    Export('NetX_audit_unpublished_groups', 'egroups', UNPUBLISHED_COLUMNS,
           query=unpublished_groups),
    Export('NetX_audit_deleted_groups', 'eaudit', AUDIT_COLUMNS, query=deleted('egroups')),
]


def modules_used(exports:list=None) -> set:
    '''Every module the exports read, to check the API serves them all'''

    found = set()

    def walk(columns):
        for column in columns:
            if isinstance(column, (Ref, Inline, Attached)):
                found.add(column.module)
                walk(column.columns)
            elif isinstance(column, Group):
                walk(column.columns)

    for export in exports or EXPORTS:
        found.add(export.module)
        walk(export.columns)
    return found


def text(value):
    '''A value as the text of an atom: None when empty, and an irn for a reference'''

    if value is None or value == '' or value == []:
        return None
    if isinstance(value, dict):
        return irn_from_id(value) or None
    return str(value)


def group_rows(data:dict, key:str, columns:list) -> list:
    '''The rows of a group: the "..._grp" list whose rows have the key column. With the
    API's legacy markup, a group comes as separate "_tab" lists instead.'''

    for name, rows in data.items():
        if name.endswith('_grp') and isinstance(rows, list) and any(
                isinstance(row, dict) and key in row for row in rows):
            return [row for row in rows if isinstance(row, dict)]

    names = [c.column if isinstance(c, Inline) else c for c in columns
             if isinstance(c, (str, Inline))]
    lists = {name: data.get(name + '_tab', data.get(name + '0')) for name in names}
    lists = {name: values for name, values in lists.items() if isinstance(values, list)}
    length = max((len(values) for values in lists.values()), default=0)
    return [{name: values[i] if i < len(values) else None for name, values in lists.items()}
            for i in range(length)]


def tab_values(data:dict, tab:Tab) -> list:
    '''The values of a table column, from its list or from the group rows that hold it'''

    values = data.get(tab.name)
    if isinstance(values, list):
        return values

    for name, rows in data.items():
        if name.endswith('_grp') and isinstance(rows, list) and any(
                isinstance(row, dict) and tab.atom in row for row in rows):
            return [row.get(tab.atom) for row in rows if isinstance(row, dict)]
    return []


class Builder:
    '''Builds export rows for EMu records, fetching what they refer to'''

    def __init__(self, emu):
        self.emu = emu
        self._attached = {}

    def row(self, record:dict, export:Export) -> ET.Element:
        '''One export row (a top-level tuple) for an API record'''

        row = ET.Element('tuple')
        self.add(row, record.get('data') or {}, export.columns,
                 (export.module, irn_from_id(record.get('id'))))
        return row

    def add(self, parent:ET.Element, data:dict, columns:list, owner:tuple):
        '''Write columns of data into parent. owner, (module, irn), is the record the
        columns belong to, for finding what attaches to it.'''

        for column in columns:
            if isinstance(column, str):
                ET.SubElement(parent, 'atom', name=column).text = text(data.get(column))

            elif isinstance(column, As):
                ET.SubElement(parent, 'atom', name=column.name).text = text(
                    data.get(column.source))

            elif isinstance(column, Tab):
                values = tab_values(data, column)
                if any(text(value) is not None for value in values):
                    table = ET.SubElement(parent, 'table', name=column.name)
                    for value in values:
                        row = ET.SubElement(table, 'tuple')
                        ET.SubElement(row, 'atom', name=column.atom).text = text(value)

            elif isinstance(column, RefTab):
                refs = [ref for ref in data.get(column.name) or [] if irn_from_id(ref)]
                if refs:
                    table = ET.SubElement(parent, 'table', name=column.name)
                    for ref in refs:
                        self.add_record(ET.SubElement(table, 'tuple'), column.module, ref,
                                        column.columns)

            elif isinstance(column, Ref):
                # EMu writes an empty reference as a tuple of empty atoms
                self.add_record(ET.SubElement(parent, 'tuple', name=column.name),
                                column.module, data.get(column.name), column.columns)

            elif isinstance(column, Group):
                rows = group_rows(data, column.key, column.columns)
                if rows:
                    table = ET.SubElement(parent, 'table', name=column.name)
                    for row in rows:
                        self.add(ET.SubElement(table, 'tuple'), row, column.columns, owner)

            elif isinstance(column, Inline):
                self.add_record(parent, column.module, data.get(column.column),
                                column.columns)

            elif isinstance(column, Attached):
                irns = self.attached(owner, column.module, column.column)
                if irns:
                    table = ET.SubElement(parent, 'table', name=column.name)
                    for irn in irns:
                        self.add_record(ET.SubElement(table, 'tuple'), column.module, irn,
                                        column.columns)

            else:
                raise TypeError(f'Unknown kind of export column: {column!r}')

    def add_record(self, parent:ET.Element, module:str, ref, columns:list):
        '''Write columns of the record that ref refers to; empty atoms if there's none'''

        record = self.emu.record(module, ref) if irn_from_id(ref) else None
        data = (record or {}).get('data') or {}
        self.add(parent, data, columns, (module, irn_from_id(ref)))

    def attached(self, owner:tuple, module:str, column:str) -> list:
        '''The irns of the records of module whose column refers to the owner record'''

        if owner not in self._attached:
            self._attached[owner] = self.emu.attachments(*owner)
        return [irn for found in self._attached[owner]
                if found['resource'] == module and found['column'] == column
                for irn in found['irns']]


def export_tree(module:str, rows:list) -> ET.ElementTree:
    '''A whole export file, laid out as EMu writes it. The indents matter: some steps
    check a table's text to see whether it has rows.'''

    root = ET.Element('table', name=module)
    root.extend(rows)
    ET.indent(root, space='  ')
    return ET.ElementTree(root)
