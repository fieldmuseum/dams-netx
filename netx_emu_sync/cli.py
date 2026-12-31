'''
Sync EMu multimedia records and NetX assets through their APIs

Usage:
  python3 sync_emu_netx.py emu-to-netx|netx-to-emu|both [--env TEST|LIVE]
      [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--days N]
      [--irn IRN ...] [--asset-id ID ...] [--media] [--reimport] [--apply] [--report CSV]

emu-to-netx sets NetX assets' attributes from their EMu records (as the nightly DSS run
does), and with --media imports the files NetX doesn't have yet. netx-to-emu writes the
NetX-owned attributes listed in NETX_EMU_WRITEBACK_CSV back to EMu. both runs
netx-to-emu, then emu-to-netx.

Records and assets are those changed from --since to --until (by default the last
--days days, today included; 2 unless given). --irn (EMu → NetX) and --asset-id
(NetX → EMu) name them instead; with both, a direction with no ids named is skipped.

It changes nothing without --apply. --env picks the TEST (default) or LIVE EMu and NetX.
On LIVE, --apply needs either --irn or PR #99's NetX_emultimedia export marked confirmed,
since its search criteria decide which records a date window finds.

Exit status: 0 when done, 1 if any record had a conflict or error, 2 for bad arguments.
'''

from __future__ import annotations

import argparse
import datetime
import logging
import os
import sys

from emu_api_export import MAX_DAYS
from utils import emu_api_exports as exports
from utils import emu_netx_map
from utils import setup
from utils.emu_rest import EMuRestClient, EMuRestError, check, irn_from_id
from utils.netx_api import NetXApiError, NetXClient
from netx_emu_sync import emu_records, mapping
from netx_emu_sync import report as rpt
from netx_emu_sync.emu_to_netx import EmuToNetx
from netx_emu_sync.netx_to_emu import MULTIMEDIA, NetxToEmu


EMU_TO_NETX = 'emu-to-netx'
NETX_TO_EMU = 'netx-to-emu'
BOTH = 'both'
DEFAULT_DAYS = 2
DEFAULT_WRITEBACK_CSV = os.path.join('data', 'config', 'netx_to_emu_fields.csv')


def resolve_window(since:str=None, until:str=None, days:int=DEFAULT_DAYS,
                   today:datetime.date=None) -> tuple:
    '''The first and last day (YYYY-MM-DD) of the changes to sync'''

    if days < 1:
        raise ValueError('--days must be 1 or more')

    last = datetime.date.fromisoformat(until) if until else (today or datetime.date.today())
    first = (datetime.date.fromisoformat(since) if since
             else last - datetime.timedelta(days=days - 1))

    if first > last:
        raise ValueError(f'The window starts ({first}) after it ends ({last})')

    max_days = int(os.environ.get('DAMS_NETX_MAX_DAYS') or MAX_DAYS)
    if (last - first).days + 1 > max_days:
        raise ValueError(f'{first} to {last} is more than {max_days} days. If that is '
                         'meant, set DAMS_NETX_MAX_DAYS to allow it.')

    return first.isoformat(), last.isoformat()


def runs_emu_to_netx(args) -> bool:
    '''Whether this run syncs EMu → NetX'''

    named = bool(args.irn or args.asset_ids)
    return args.direction in (EMU_TO_NETX, BOTH) and (not named or bool(args.irn))


def runs_netx_to_emu(args) -> bool:
    '''Whether this run syncs NetX → EMu'''

    named = bool(args.irn or args.asset_ids)
    return args.direction in (NETX_TO_EMU, BOTH) and (not named or bool(args.asset_ids))


def check_live_guard(args):
    '''Refuse to change LIVE from a date-window search whose criteria aren't confirmed'''

    if args.env != 'LIVE' or not args.apply or args.irn or not runs_emu_to_netx(args):
        return

    export = emu_records.exports_by_folder()[emu_records.MULTIMEDIA_EXPORT]
    if not export.confirmed:
        raise ValueError(
            f'The {export.folder} search criteria have not been checked against EMu\'s own '
            'export, so a date window could find the wrong records. Name records with '
            '--irn, or confirm the criteria as utils/emu_api_exports.py describes.')


def parse_args(argv:list=None) -> argparse.Namespace:
    '''The command-line arguments, checked, with the window resolved'''

    parser = argparse.ArgumentParser(
        prog='sync_emu_netx.py',
        description='Sync EMu multimedia records and NetX assets through their APIs')
    parser.add_argument('direction', choices=[EMU_TO_NETX, NETX_TO_EMU, BOTH])
    parser.add_argument('--env', choices=['TEST', 'LIVE'], default='TEST',
                        help='the EMu and NetX to use (default TEST)')
    parser.add_argument('--since', help='YYYY-MM-DD, the first day of changes to sync')
    parser.add_argument('--until', help='YYYY-MM-DD, the last day of changes to sync')
    parser.add_argument('--days', type=int, default=DEFAULT_DAYS,
                        help=f'without --since, sync the last N days (default '
                             f'{DEFAULT_DAYS})')
    parser.add_argument('--irn', action='append', default=[],
                        help='an EMu multimedia irn to sync to NetX (repeatable)')
    parser.add_argument('--asset-id', action='append', default=[], dest='asset_ids',
                        help='a NetX asset id to sync to EMu (repeatable)')
    parser.add_argument('--media', action='store_true',
                        help='import the files of records NetX has no asset for')
    parser.add_argument('--reimport', action='store_true',
                        help='with --media and --irn, replace the assets\' files too')
    parser.add_argument('--apply', action='store_true',
                        help='make the changes (without it, only report them)')
    parser.add_argument('--report', metavar='CSV', help='write every result to a CSV file')
    args = parser.parse_args(argv)

    if args.direction == NETX_TO_EMU and (args.irn or args.media or args.reimport):
        parser.error('--irn, --media and --reimport are for emu-to-netx')
    if args.direction == EMU_TO_NETX and args.asset_ids:
        parser.error('--asset-id is for netx-to-emu')
    if args.reimport and not (args.media and args.irn):
        parser.error('--reimport needs --media and --irn: it replaces named records\' files')
    if any(not irn.isdigit() for irn in args.irn):
        parser.error('--irn takes EMu irns, which are numbers')
    if any(not asset_id.isdigit() for asset_id in args.asset_ids):
        parser.error('--asset-id takes NetX asset ids, which are numbers')

    try:
        args.since, args.until = resolve_window(args.since, args.until, args.days)
        check_live_guard(args)
    except ValueError as err:
        parser.error(str(err))

    return args


def fetch_record(emu, irn:str):
    '''A multimedia record, fetched afresh (not from the client's cache, which a
    NetX → EMu update earlier in the run may have made stale), or None if not found'''

    response = emu.request('GET', f'{MULTIMEDIA}/{irn_from_id(irn)}')
    if response.status_code == 404:
        return None
    check(response, f'getting {MULTIMEDIA} {irn}')
    return response.json()


def named_records(emu, irns:list, report:rpt.SyncReport):
    '''The named multimedia records; one EMu has no record for is reported missing'''

    for irn in irns:
        record = fetch_record(emu, irn)
        if record is None:
            report.add(rpt.SyncResult(rpt.EMU_TO_NETX, rpt.MISSING, irn=irn,
                                      message='EMu has no such multimedia record, or the '
                                              'API account cannot see it'))
        else:
            yield record


def run(args, config:dict, emu, netx, report:rpt.SyncReport=None) -> rpt.SyncReport:
    '''Sync in the direction(s) args name, with signed-in clients'''

    report = report or rpt.SyncReport()
    writeback_csv = config.get('NETX_EMU_WRITEBACK_CSV') or DEFAULT_WRITEBACK_CSV
    writeback = mapping.load_writeback_map(writeback_csv)

    if runs_netx_to_emu(args):
        if not writeback:
            logging.info('No NetX attributes are listed to write back to EMu in %s, so '
                         'NetX → EMu has nothing to do', writeback_csv)
        else:
            to_emu = NetxToEmu(emu, netx, writeback, apply=args.apply,
                               human_group=config.get('NETX_HUMAN_GROUP') or None,
                               emu_time_zone=config.get('EMU_TIME_ZONE') or None)
            assets = (to_emu.assets_by_id(args.asset_ids) if args.asset_ids
                      else to_emu.changed_assets(args.since, args.until))
            to_emu.run(assets, report)

    if runs_emu_to_netx(args):
        to_netx = EmuToNetx(
            emu, netx,
            attribute_map=mapping.load_attribute_map(config['DSS_XML'],
                                                     exclude_attributes=writeback),
            conditions=emu_netx_map.get_emu_netx_conditions(config['CONDITIONS_CSV']),
            dept_csv=config.get('DEPARTMENT_CSV'),
            apply=args.apply, media=args.media, reimport=args.reimport,
            work_dir=config.get('SYNC_WORK_DIR') or None,
            root_folder=config.get('NETX_MEDIA_ROOT_FOLDER') or '')
        # The whole search is read first, as emu_api_export.py does: syncing a record
        # makes more API requests, and a slow run mustn't outlive the search's cursor
        records = (named_records(emu, args.irn, report) if args.irn
                   else list(emu.search(MULTIMEDIA,
                                        exports.published_multimedia(args.since,
                                                                     args.until))))
        to_netx.run(records, report)

    return report


def main(argv:list=None) -> int:
    '''Run from the command line; returns the exit status'''

    args = parse_args(argv)
    config = setup.get_config_dams_netx()
    setup.start_log_dams_netx(config=config, cmd_args=['sync_emu_netx.py'] + (
        argv if argv is not None else sys.argv[1:]))

    logging.info('%s on %s, changes from %s to %s%s', args.direction, args.env,
                 args.since, args.until, '' if args.apply else ' (dry run: no changes)')

    config = dict(config, EMU_ENV=args.env)
    report = rpt.SyncReport()
    try:
        netx = NetXClient.from_config(config, netx_env=args.env)
        with EMuRestClient.from_config(config) as emu:
            run(args, config, emu, netx, report)
    except (EMuRestError, NetXApiError, mapping.MappingError, KeyError) as err:
        # The run itself failed (sign-in, a search, the config), not one record
        logging.error('The sync stopped: %s: %s', type(err).__name__, err)
        report.add(rpt.SyncResult(args.direction, rpt.ERROR, message=str(err)))

    logging.info('Summary:\n%s', report.summary())
    if args.report:
        report.write_csv(args.report)
        logging.info('Wrote every result to %s', args.report)

    setup.stop_log_dams_netx()
    return 1 if report.needs_attention() else 0
