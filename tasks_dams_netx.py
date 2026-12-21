'''
dams-netx task list

Usage: python3 tasks_dams_netx.py [LIVE/TEST prep env] [YYYY-M-D export date] [LIVE/TEST NetX env]

Each step runs even if an earlier one fails. At the end, how each went is emailed to
REPORT_EMAIL_TO and posted to the Slack webhook in REPORT_SLACK_WEBHOOK, and the script
exits with status 1 if any step failed.

With EMU_SOURCE=api in .env, the first step builds the EMu exports from the EMu REST API,
and media files come from the API too. See emu_api_export.py.
'''

from datetime import datetime
import sys
import emu_api_export
import prep_emu_media
import check_netxio_errors
import prep_emu_xml
import prep_pathadd
import netx_add_folder
import netx_remove_asset
import netx_update_collections
import netx_remove_collection
from utils import run_report
from utils import setup


def main() -> int:
    '''Run through dams-netx sync tasks, and return 1 if any failed'''

    prep_live_or_test, today, netx_live_or_test = setup.get_sys_argv(3)

    if prep_live_or_test is None:
        prep_live_or_test = 'LIVE'

    if netx_live_or_test is None:
        netx_live_or_test = 'LIVE'

    if today is None:
        # EMu's export folders are named without leading zeroes, such as 2026-1-5
        now = datetime.today()
        today = f'{now.year}-{now.month}-{now.day}'

    print(f"Prep env [prep_live_or_test] is:  {prep_live_or_test}")
    print(f"NetX env [netx_live_or_test] is:  {netx_live_or_test}")
    print(f"date ['today' variable] is:  {today}")


    # Start logs
    setup.start_log_dams_netx(config=None, cmd_args=[prep_live_or_test, today])

    config = setup.get_config_dams_netx(prep_live_or_test)

    if netx_live_or_test == 'LIVE':
        netx_io_props = config['NETXIO_PROPS']
        netxio_dss_props = config['NETXIO_DSS_PROPS']
    else:
        netx_io_props = config['TEST_NETXIO_PROPS']
        netxio_dss_props = config['TEST_NETXIO_DSS_PROPS']

    def netx_io(props:str) -> list:
        return ['java', '-Xms512M', '-Xmx2048M', '-cp', config['NETXIO_JAR'],
                'com.netxposure.external.client.io.NetxIO', '-config', props]

    run = run_report.Run(f'dams-netx sync ({prep_live_or_test}, exports of {today})')


    # # # # Start dams-netx steps:

    # 0 - With EMU_SOURCE=api, build the day's EMu exports from the EMu REST API. Every
    # other step reads them, so if this fails, the run stops here.
    if config.get('EMU_SOURCE') == 'api':
        built = run.step('Build EMu exports from the REST API (emu_api_export)',
                         emu_api_export.main, prep_live_or_test, today)
        if built.error is not None:
            run.finish(config)
            setup.stop_log_dams_netx()
            return 1

    # 1 - Prep media files
    run.step('Prep media files (prep_emu_media)',
             prep_emu_media.main, live_or_test=prep_live_or_test, input_date=today)

    # 2 - Run NetXIO to ingest media files. Its folders belong to the user running it, so
    # it needs no sudo, and the lostandfound folder no chown.
    run.command('Ingest media files (NetXIO)', netx_io(netx_io_props))

    # 3 - (dams-netx) Check for NetXIO lostandfound
    run.step('Check NetXIO lostandfound (check_netxio_errors)',
             check_netxio_errors.main, prep_live_or_test)

    # 4 - (dams-netx) Prep XML for DSS
    run.step('Prep XML for DSS (prep_emu_xml)', prep_emu_xml.main, prep_live_or_test, today)

    # 5 - (NetXIO) Run NexIO DSS-xml-file import
    run.command('Import DSS XML (NetXIO DSS)', netx_io(netxio_dss_props))

    # 6 - (dams-netx) Prep pathAdd folder-update
    run.step('Prep pathAdd folders (prep_pathadd)', prep_pathadd.main, prep_live_or_test, today)

    # 7 - (dams-netx) Update folders via NetX API
    run.step('Update folders (netx_add_folder)', netx_add_folder.main, prep_live_or_test)

    # 8 - (dams-netx) Move unpublished/deleted assets to "Remove_from_NetX" folder
    run.step('Remove unpublished and deleted assets (netx_remove_asset)',
             netx_remove_asset.main, prep_live_or_test, today)

    # 9 - (dams-netx) Update Groups via NetX API
    run.step('Update collections (netx_update_collections)',
             netx_update_collections.main, prep_live_or_test, today)

    # 10 (dams-netx) Remove unpublished/deleted collections
    run.step('Remove unpublished and deleted collections (netx_remove_collection)',
             netx_remove_collection.main, prep_live_or_test, today)


    # Email and post how each step went
    run.finish(config)

    # Stop logs
    setup.stop_log_dams_netx()

    return 1 if run.failed() else 0


if __name__ == '__main__':
    sys.exit(main())
