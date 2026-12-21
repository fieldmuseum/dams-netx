'''
Sync EMu multimedia records and NetX assets through their APIs. See netx_emu_sync/cli.py
for the options, or run: python3 sync_emu_netx.py --help
'''

import sys
from netx_emu_sync import cli


if __name__ == '__main__':
    sys.exit(cli.main())
