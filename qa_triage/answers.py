"""qa_triage answers: the answers people gave for the failed jobs of the runs they
reviewed, for qa_triage run --known to learn from.

The RADOS team's wiki of reviewed runs
(https://tracker.ceph.com/projects/rados/wiki/MAIN) has a section for each run,
headed by its QA tracker, which lists the run's failed jobs with the tracker issue
each was placed in. The QA tracker names the branch the run tested, pulpito the
branch's runs, and their jobs which run each job is in. A run's answers are written
to <directory>/<run>.yaml, as job id: issue number.
"""

import json
import os
import re
import urllib.parse
import urllib.request

import yaml

from .sources import PULPITO, TIMEOUT, TRACKER

SECTION = re.compile(r'h3\.\s*https://tracker\.ceph\.com/issues/(\d+)')
ISSUE = re.compile(r'https://tracker\.ceph\.com/issues/(\d+)')
# Job ids, as the wiki gives them: ['631086', '631262'], or 597567, 597303.
JOB = re.compile(r'\b(\d{6,7})\b')


def wiki_text(key, project='rados', page='MAIN', url=TRACKER):
    """A tracker wiki page's text, which only a signed-in user may read."""
    req = urllib.request.Request(f'{url}/projects/{project}/wiki/{page}.json',
                                 headers={'X-Redmine-API-Key': key, 'User-Agent': 'qa_triage'})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.load(r)['wiki_page']['text']


def parse(text):
    """{QA tracker number: {job id: issue number}}: in each section, the jobs named
    on a line before its first tracker link are placed in that issue."""
    sections, qa = {}, None
    for line in text.splitlines():
        heading = SECTION.match(line.strip())
        if heading:
            qa = heading.group(1)
            continue
        first = ISSUE.search(line)
        if qa and first:
            for job in JOB.findall(line[:first.start()]):
                sections.setdefault(qa, {}).setdefault(job, first.group(1))
    return sections


def branches(issue):
    """The branches a QA tracker issue's "QA Runs" field names."""
    fields = {c['name']: c.get('value') or '' for c in issue.get('custom_fields', [])}
    return str(fields.get('QA Runs', '')).split()


def gather(sections, tracker, list_runs, list_jobs, say=print):
    """{run: {job id: issue number}} for the sections' jobs, found in the runs of
    each QA tracker's branches; jobs not found in them are said, and left out."""
    found = {}
    for qa, answers in sections.items():
        left = dict(answers)
        try:
            names = branches(tracker(qa))
        except (OSError, ValueError, KeyError) as e:
            say(f'QA tracker {qa}: cannot read it ({e})')
            continue
        for branch in names:
            try:
                runs = list_runs(f'{PULPITO}/?branch={urllib.parse.quote(branch)}')
            except (OSError, ValueError) as e:
                say(f'QA tracker {qa}: cannot list the runs of {branch} ({e})')
                continue
            for run in runs:
                if not left:
                    break
                try:
                    ids = {job.id for job in list_jobs(run)}
                except (OSError, ValueError):
                    continue
                mine = {job: issue for job, issue in left.items() if job in ids}
                if mine:
                    found.setdefault(run, {}).update(mine)
                    for job in mine:
                        del left[job]
        say(f'QA tracker {qa}: {len(answers) - len(left)} of {len(answers)} jobs found in '
            f'the runs of {", ".join(names) or "no branch"}')
    return found


def write(found, directory):
    """Write each run's answers to <directory>/<run>.yaml, and index.yaml, which
    names each run's file; the files written."""
    os.makedirs(directory, exist_ok=True)
    written, index = [], {}
    for run, answers in sorted(found.items()):
        path = os.path.join(directory, run.replace(':', '_') + '.yaml')
        with open(path, 'w') as f:
            f.write(f'# The answers the RADOS wiki gives for {run}: job id: tracker issue.\n')
            yaml.safe_dump({int(job): int(issue) for job, issue in sorted(answers.items())}, f,
                           sort_keys=True)
        written.append(path)
        index[run] = os.path.basename(path)
    with open(os.path.join(directory, 'index.yaml'), 'w') as f:
        yaml.safe_dump(index, f, sort_keys=True, width=1000)
    return written
