'''
Build EMu's NetX exports from the EMu REST API

Usage:
  python3 emu_api_export.py LIVE|TEST YYYY-M-D [--since YYYY-MM-DD] [--until YYYY-MM-DD]
  python3 emu_api_export.py TEST YYYY-M-D --compare FOLDER

Writes each export to <ORIGIN_PATH_XML>/<export>/<YYYY-M-D>/xml-emu-api.xml (for TEST, under
TEST_ORIGIN_PATH_XML), where the other steps read EMu's own exports.
utils/emu_api_exports.py lists the exports.

The records are those changed from --since to --until. Without them, DAMS_NETX_SINCE and
DAMS_NETX_UNTIL in the environment set the dates. Without those, both are the day before
YYYY-M-D, since EMu's nightly exports hold the day before's changes.

--compare FOLDER checks the exports' search criteria. It builds the exports in a temporary
folder, and compares their records with EMu's own exports of the same day in FOLDER, a
folder laid out like ORIGIN_PATH_XML. It exits with status 1 if any differ.
'''

import argparse
import datetime
import glob
import logging
import os
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from utils import emu_api_exports as exports
from utils import setup
from utils.emu_rest import EMuRestClient, EMuRestError


FILE_NAME = 'xml-emu-api.xml'
# A longer window is likelier a mistake, such as an old DAMS_NETX_SYNCED_THROUGH
MAX_DAYS = 31


def window(input_date:str, since:str=None, until:str=None) -> tuple:
    '''The first and last day (YYYY-MM-DD) of the changes to export'''

    folder_day = datetime.date(*(int(part) for part in input_date.split('-')))
    day_before = (folder_day - datetime.timedelta(days=1)).isoformat()

    since = since or os.environ.get('DAMS_NETX_SINCE') or day_before
    until = until or os.environ.get('DAMS_NETX_UNTIL') or day_before
    first = datetime.date.fromisoformat(since)
    last = datetime.date.fromisoformat(until)

    if first > last:
        raise ValueError(f'The window starts ({since}) after it ends ({until})')

    max_days = int(os.environ.get('DAMS_NETX_MAX_DAYS') or MAX_DAYS)
    if (last - first).days + 1 > max_days:
        raise ValueError(f'{since} to {until} is more than {max_days} days. If that is '
                         'meant, set DAMS_NETX_MAX_DAYS to allow it.')

    return first.isoformat(), last.isoformat()


def build(emu, input_date:str, since:str, until:str, out_dir:str) -> dict:
    '''Write every export, and return how many records each has'''

    try:
        missing = exports.modules_used() - set(emu.resources())
        if missing:
            logging.warning('The EMu API serves no %s, so the exports that read them will '
                            'fail', ', '.join(sorted(missing)))
    except EMuRestError as err:
        logging.warning('Could not list the modules the EMu API serves: %s', err)

    builder = exports.Builder(emu)
    records = {}
    counts = {}

    for export in exports.EXPORTS:
        if export.records_of:
            found = records[export.records_of]
        else:
            found = list(emu.search(export.module, export.query(since, until)))
            records[export.folder] = found

        rows = [builder.row(record, export) for record in found]
        path = write(out_dir, export, input_date, rows)
        counts[export.folder] = len(rows)
        logging.info('%s: %s records, written to %s', export.folder, len(rows), path)

    return counts


def write(out_dir:str, export, input_date:str, rows:list) -> str:
    '''Write one export where the steps look for it'''

    folder = os.path.join(out_dir, export.folder, input_date)
    os.makedirs(folder, exist_ok=True)

    # The steps read the first xml* file in the folder
    others = [path for path in glob.glob(os.path.join(folder, 'xml*'))
              if os.path.basename(path) != FILE_NAME]
    if others:
        raise FileExistsError(f'{folder} already holds an export from EMu '
                              f'({os.path.basename(others[0])}), which the steps would '
                              'read instead of, or mixed up with, this one')

    path = os.path.join(folder, FILE_NAME)
    exports.export_tree(export.module, rows).write(path, encoding='UTF-8',
                                                   xml_declaration=True)
    return path


def main(live_or_test:str=None, input_date:str=None, since:str=None, until:str=None,
         out_dir:str=None) -> dict:
    '''Build the exports for the steps to read, and return how many records each has'''

    if live_or_test is None and input_date is None:
        live_or_test, input_date = setup.get_sys_argv(2)
    if not input_date or not re.match(r'^\d{4}-\d{1,2}-\d{1,2}$', input_date):
        raise ValueError(f'Expected a YYYY-M-D date for the export folders, not {input_date}')

    setup.start_log_dams_netx(config=None, cmd_args=[str(live_or_test), input_date])
    config = setup.get_config_dams_netx()
    since, until = window(input_date, since, until)

    if live_or_test == 'LIVE':
        unconfirmed = [export.folder for export in exports.EXPORTS if not export.confirmed]
        if unconfirmed:
            raise RuntimeError(
                'These exports\' search criteria have not been checked against EMu\'s own '
                f'exports: {", ".join(unconfirmed)}. Compare them with "python3 '
                'emu_api_export.py TEST <date> --compare <folder>", then set confirmed=True '
                'in utils/emu_api_exports.py.')

    if out_dir is None:
        out_dir = setup.get_path_from_env(live_or_test, config['ORIGIN_PATH_XML'],
                                          config['TEST_ORIGIN_PATH_XML'])

    logging.info('Building the EMu exports of records changed from %s to %s', since, until)
    with EMuRestClient.from_config(config) as emu:
        counts = build(emu, input_date, since, until, out_dir)

    setup.stop_log_dams_netx()
    return counts


def export_irns(folder:str, export):
    '''The irns of the records in the export in folder, or None if there's no export'''

    files = sorted(glob.glob(os.path.join(folder, 'xml*')))
    if not files:
        return None

    root = ET.parse(files[0]).getroot()
    return {atom.text for atom in root.findall(f"./tuple/atom[@name='{export.irn_column()}']")
            if atom.text}


def compare(built_dir:str, emu_dir:str, input_date:str) -> bool:
    '''Log how the exports built from the API differ from EMu's own, and return whether
    every export EMu has for the day holds the same records'''

    same = True
    for export in exports.EXPORTS:
        ours = export_irns(os.path.join(built_dir, export.folder, input_date), export) or set()
        theirs = export_irns(os.path.join(emu_dir, export.folder, input_date), export)

        if theirs is None:
            logging.warning('%s: EMu has no export for %s to compare with',
                            export.folder, input_date)
        elif ours == theirs:
            logging.info('%s: the same %s records', export.folder, len(ours))
        else:
            same = False
            logging.warning('%s: %s records from the API, %s in EMu\'s export. Only from the '
                            'API: %s. Only in EMu\'s: %s', export.folder, len(ours),
                            len(theirs), sorted(ours - theirs)[:20],
                            sorted(theirs - ours)[:20])
    return same


def cli() -> int:
    '''Run from the command line'''

    parser = argparse.ArgumentParser(description='Build EMu\'s NetX exports from the API')
    parser.add_argument('live_or_test', choices=['LIVE', 'TEST'])
    parser.add_argument('input_date', help='YYYY-M-D, the date the steps read exports for')
    parser.add_argument('--since', help='YYYY-MM-DD, the first day of changes to export')
    parser.add_argument('--until', help='YYYY-MM-DD, the last day of changes to export')
    parser.add_argument('--compare', metavar='FOLDER',
                        help='compare with EMu\'s own exports of the day in FOLDER')
    args = parser.parse_args()

    if not args.compare:
        main(args.live_or_test, args.input_date, args.since, args.until)
        return 0

    # Builds in a temporary folder, so it's safe whatever the criteria
    with tempfile.TemporaryDirectory() as built_dir:
        main('TEST', args.input_date, args.since, args.until, out_dir=built_dir)
        return 0 if compare(built_dir, args.compare, args.input_date) else 1


if __name__ == '__main__':
    sys.exit(cli())
