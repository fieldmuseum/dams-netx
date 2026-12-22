'''
Sync NetX-owned fields from NetX back to EMu. Deprecated: use "sync_emu_netx.py netx-to-emu".

Kept so existing commands still work:
  python3 netx_to_emu_updates.py LIVE|TEST [options]
runs
  python3 sync_emu_netx.py netx-to-emu --env LIVE|TEST [options]
over the last 2 days, as this script did. It changes nothing without --apply.
'''

import sys
from netx_emu_sync import cli


def main(argv:list=None) -> int:
    '''Run the sync with this script's old arguments'''

    argv = list(sys.argv[1:] if argv is None else argv)
    env = argv.pop(0) if argv and argv[0] in ('LIVE', 'TEST') else 'TEST'
    return cli.main(['netx-to-emu', '--env', env] + argv)


if __name__ == '__main__':
    sys.exit(main())
