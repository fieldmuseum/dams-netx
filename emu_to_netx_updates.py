'''
Sync EMu (via the EMu REST API) to NetX. Deprecated: use "sync_emu_netx.py emu-to-netx".

Kept so existing commands still work:
  python3 emu_to_netx_updates.py LIVE|TEST [options]
runs
  python3 sync_emu_netx.py emu-to-netx --env LIVE|TEST [options]
over the last 2 days, as this script did. It changes nothing without --apply.
'''

import sys
from netx_emu_sync import cli


def main(argv:list=None) -> int:
    '''Run the sync with this script's old arguments'''

    argv = list(sys.argv[1:] if argv is None else argv)
    env = argv.pop(0) if argv and argv[0] in ('LIVE', 'TEST') else 'TEST'
    return cli.main(['emu-to-netx', '--env', env] + argv)


if __name__ == '__main__':
    sys.exit(main())
