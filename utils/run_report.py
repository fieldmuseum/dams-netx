'''Run the dams-netx steps one by one, and report how each went by email and to Slack'''

import datetime
import logging
import os
import smtplib
import subprocess
import time
from email.message import EmailMessage

import requests

# How many of a step's warnings and errors the email lists
MAX_PROBLEMS = 10
# The longest log line or error kept; longer ones are cut
MAX_LINE_LEN = 500
# The longest error the Slack message shows
MAX_SLACK_ERR_LEN = 300


class ProblemCounter(logging.Handler):
    '''Counts the warnings and errors logged while a step runs, keeping the first few'''

    def __init__(self):
        super().__init__(level=logging.WARNING)
        self.count = 0
        self.first = []

    def emit(self, record):
        self.count += 1
        if len(self.first) < MAX_PROBLEMS:
            self.first.append(cut(f'{record.levelname} {record.getMessage()}', MAX_LINE_LEN))


class Step:
    '''One step of a run: how long it took, its error if it failed, and what it logged'''

    def __init__(self, name:str):
        self.name = name
        self.took = 0.0
        self.error = None
        self.problems = []
        self.num_problems = 0


class Run:
    '''A run of several steps. A step that fails doesn't stop the ones after it.'''

    def __init__(self, name:str):
        self.name = name
        self.start = datetime.datetime.now()
        self.took = 0.0
        self.steps = []
        # Where the run's whole log is: the GitLab job's page
        self.log_url = os.environ.get('CI_JOB_URL', '')

    def step(self, name:str, func, *args, **kwargs) -> Step:
        '''Run func as one step. It fails if it raises an exception.'''

        logging.info(' - - %s - - -', name)
        step = Step(name)
        counter = ProblemCounter()
        logging.getLogger().addHandler(counter)
        began = time.monotonic()
        error = None
        try:
            func(*args, **kwargs)
        except Exception as err:  # pylint: disable=broad-except
            error = err
        finally:
            step.took = time.monotonic() - began
            logging.getLogger().removeHandler(counter)

        # Logged after the counter is removed, since the report shows the error anyway
        if error is not None:
            step.error = cut(f'{type(error).__name__}: {error}', MAX_LINE_LEN)
            logging.error('%s failed', name, exc_info=error)
        step.num_problems = counter.count
        step.problems = counter.first
        self.steps.append(step)
        return step

    def command(self, name:str, args:list) -> Step:
        '''Run a command as one step. It fails if the command exits with an error.'''

        def run():
            logging.info('Running: %s', ' '.join(args))
            result = subprocess.run(args, check=False)
            if result.returncode != 0:
                raise RuntimeError(f'{args[0]} exited with status {result.returncode}')

        return self.step(name, run)

    def failed(self) -> list:
        '''The names of the steps that failed'''
        return [step.name for step in self.steps if step.error]

    def subject(self) -> str:
        '''Whether the run succeeded, and if not, which steps failed'''
        date = f'{self.start:%B} {self.start.day}, {self.start.year}'
        if not self.failed():
            return f'{self.name} on {date} succeeded'
        return f'{self.name} on {date} FAILED: {", ".join(self.failed())}'

    def body(self) -> str:
        '''The email's text: each step, how it went, how long it took, and its warnings and errors'''
        failed = self.failed()
        lines = [f'The {self.name} on {self.start:%A}, {self.start:%B} {self.start.day}, '
                 f'{self.start.year} took {duration(self.took)}. ' +
                 (f'{len(failed)} of its {len(self.steps)} steps failed.' if failed
                  else f'All {len(self.steps)} of its steps succeeded.')]
        if self.log_url:
            lines += ['', f'Whole log: {self.log_url}']
        lines.append('')
        for step in self.steps:
            lines.append(f'- {step.name}: {outcome(step)}')
            if step.error:
                lines.append(f'  {step.error}')
            if step.num_problems:
                lines.append(f'  {problem_count(step.num_problems, len(step.problems))}:')
                lines += [f'    {line}' for line in step.problems]
        return '\n'.join(lines) + '\n'

    def slack_message(self) -> dict:
        '''A summary for a Slack incoming webhook, styled as GitLab's own pipeline messages
        are: a bar, green if every step succeeded and red if not, beside the email's
        subject, linked to the log, and a line for each step'''
        failed = self.failed()
        lines = [f'It took {duration(self.took)}, and ' +
                 (f'{len(failed)} of its {len(self.steps)} steps failed.' if failed
                  else f'all {len(self.steps)} of its steps succeeded.')]
        for step in self.steps:
            emoji = ':x:' if step.error else ':white_check_mark:'
            line = f'{emoji} *{slack_escape(step.name)}* {outcome(step)}'
            if step.num_problems:
                line += f', with {problem_count(step.num_problems, step.num_problems)}'
            lines.append(line)
            if step.error:
                lines.append(f'      • {slack_escape(cut(" ".join(step.error.split()), MAX_SLACK_ERR_LEN))}')

        subject = slack_escape(self.subject())
        attachment = {
            'fallback': subject,
            'color': 'danger' if failed else 'good',
            'title': subject,
            'text': '\n'.join(lines),
            'mrkdwn_in': ['text'],
            'footer': slack_escape(self.name),
            'ts': int(self.start.timestamp()),
        }
        if self.log_url:
            attachment['title_link'] = self.log_url
        return {'attachments': [attachment]}

    def finish(self, config:dict):
        '''Record how long the run took, then email the report to REPORT_EMAIL_TO and post
        its summary to REPORT_SLACK_WEBHOOK. Failing to send either is only logged.'''
        self.took = (datetime.datetime.now() - self.start).total_seconds()
        email_report(self, config)
        post_report(self)


def email_report(run:Run, config:dict):
    '''Email the report to REPORT_EMAIL_TO, one address or several separated by commas, from
    the Gmail account in .env: GMAIL_FROM and GMAIL_APP_PASSWORD'''

    to = [addr.strip() for addr in os.environ.get('REPORT_EMAIL_TO', '').split(',') if addr.strip()]
    if not to:
        logging.info('Not emailing the report: REPORT_EMAIL_TO is not set')
        return

    msg = EmailMessage()
    msg['From'] = config.get('GMAIL_FROM')
    msg['To'] = ', '.join(to)
    msg['Subject'] = run.subject()
    msg.set_content(run.body())
    try:
        with smtplib.SMTP('smtp.gmail.com', 587, timeout=60) as smtp:
            smtp.starttls()
            smtp.login(config.get('GMAIL_FROM'), config.get('GMAIL_APP_PASSWORD'))
            smtp.send_message(msg)
    except Exception as err:  # pylint: disable=broad-except
        logging.error('Could not email the report: %s', err)
        return
    logging.info('Emailed the report to %s', ', '.join(to))


def post_report(run:Run):
    '''Post the report's summary to the Slack incoming webhook in REPORT_SLACK_WEBHOOK'''

    webhook = os.environ.get('REPORT_SLACK_WEBHOOK', '').strip()
    if not webhook:
        logging.info('Not posting the report to Slack: REPORT_SLACK_WEBHOOK is not set')
        return
    try:
        resp = requests.post(webhook, json=run.slack_message(), timeout=30)
    except requests.RequestException as err:
        # requests' errors quote the webhook's URL, which is a secret: keep only the kind
        logging.error('Could not post the report to Slack: %s', type(err).__name__)
        return
    if resp.status_code != 200:
        logging.error('Slack refused the report: %s %s', resp.status_code, resp.text[:200])
        return
    logging.info('Posted the report to Slack')


def outcome(step:Step) -> str:
    '''How a step went, and how long it took'''
    if step.error:
        return f'FAILED after {duration(step.took)}'
    return f'succeeded in {duration(step.took)}'


def problem_count(total:int, listed:int) -> str:
    '''How many warnings and errors a step logged, and how many are listed'''
    if total == 1:
        return '1 warning or error'
    if listed < total:
        return f'{total} warnings and errors, the first {listed}'
    return f'{total} warnings and errors'


def duration(seconds:float) -> str:
    '''A duration such as 1h2m3s'''
    seconds = round(seconds)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f'{hours}h{minutes}m{secs}s'
    if minutes:
        return f'{minutes}m{secs}s'
    return f'{secs}s'


def cut(text:str, length:int) -> str:
    '''Text cut to length, with an ellipsis if it was longer'''
    return text if len(text) <= length else text[:length] + '…'


def slack_escape(text:str) -> str:
    '''Escape the characters Slack's message formatting gives a meaning to'''
    return text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
