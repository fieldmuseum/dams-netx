'''
What a sync run did, record by record, and a summary of it

Each record or asset the sync looks at gets one SyncResult. Conflicts and errors are
logged as warnings, so utils/run_report.py counts them in the run's email and Slack
report.
'''

from __future__ import annotations

import collections
import csv
import json
import logging
from dataclasses import dataclass, field


EMU_TO_NETX = 'emu-to-netx'
NETX_TO_EMU = 'netx-to-emu'

# What happened to a record or asset
UPDATED = 'updated'
WOULD_UPDATE = 'would-update'
IMPORTED = 'imported'
WOULD_IMPORT = 'would-import'
REIMPORTED = 'reimported'
WOULD_REIMPORT = 'would-reimport'
UNCHANGED = 'unchanged'
SKIPPED = 'skipped'
MISSING = 'missing'
CONFLICT = 'conflict'
ERROR = 'error'

# The actions a person needs to look at
NEEDS_ATTENTION = (CONFLICT, ERROR)

CSV_COLUMNS = ['direction', 'action', 'irn', 'asset_id', 'file_name', 'changes', 'message']


@dataclass
class SyncResult:
    '''What the sync did, or would do, for one EMu record or NetX asset'''

    direction: str
    action: str
    irn: str = ''
    asset_id: str = ''
    file_name: str = ''
    changes: dict = field(default_factory=dict)
    message: str = ''

    def describe(self) -> str:
        '''One line for the log'''

        parts = [f'{self.direction} {self.action}']
        if self.irn:
            parts.append(f'irn {self.irn}')
        if self.asset_id:
            parts.append(f'asset {self.asset_id}')
        if self.file_name:
            parts.append(self.file_name)
        if self.changes:
            parts.append('changes: ' + ', '.join(sorted(self.changes)))
        if self.message:
            parts.append(self.message)
        return ' | '.join(parts)


class SyncReport:
    '''Every SyncResult of a run'''

    def __init__(self):
        self.results = []

    def add(self, result:SyncResult) -> SyncResult:
        '''Keep a result and log it'''

        self.results.append(result)
        level = logging.WARNING if result.action in NEEDS_ATTENTION else logging.INFO
        logging.log(level, result.describe())
        return result

    def counts(self) -> dict:
        '''{(direction, action): how many}'''

        return dict(collections.Counter((result.direction, result.action)
                                        for result in self.results))

    def needs_attention(self) -> list:
        '''The conflicts and errors'''

        return [result for result in self.results if result.action in NEEDS_ATTENTION]

    def summary(self) -> str:
        '''A few lines: how many records had each outcome, by direction'''

        if not self.results:
            return 'Nothing to sync'

        lines = []
        for (direction, action), count in sorted(self.counts().items()):
            lines.append(f'{direction}: {count} {action}')
        return '\n'.join(lines)

    def write_csv(self, path:str):
        '''Write every result to a CSV file'''

        with open(path, 'w', encoding='utf-8', newline='') as csv_file:
            writer = csv.DictWriter(csv_file, fieldnames=CSV_COLUMNS)
            writer.writeheader()
            for result in self.results:
                writer.writerow({
                    'direction': result.direction,
                    'action': result.action,
                    'irn': result.irn,
                    'asset_id': result.asset_id,
                    'file_name': result.file_name,
                    'changes': json.dumps(result.changes, ensure_ascii=False)
                               if result.changes else '',
                    'message': result.message,
                    })
