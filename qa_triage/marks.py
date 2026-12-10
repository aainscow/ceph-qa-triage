"""What a person found a run's failed jobs to be, after looking at them on the run's page
(serve.py): a known problem, a new problem, or a regression a PR under test caused,
each with its links (tracker issues, PRs, mailing list threads).

The marks are kept beside the run's triage, in marks.json of its folder, as
{job: mark}, and each is committed to the library's settled jobs on a branch of its
own (proposal.py), which is pushed only when a person asks. Nothing is posted."""

import datetime
import json
import os
import re

FILE = 'marks.json'
WHAT = {
    'known': 'Known problem',
    'new': 'New problem',
    'regression': 'Regression from a PR',
}
# What a link is, from its URL: the first that finds it.
KINDS = [
    ('tracker', re.compile(r'^https?://tracker\.ceph\.com/issues/\d+')),
    ('pr', re.compile(r'^https?://github\.com/[^/]+/[^/]+/pull/\d+')),
    ('mail', re.compile(r'^https?://(lists\.[^/]+|lore\.kernel\.org|www\.mail-archive\.com|'
                        r'marc\.info|www\.spinics\.net|[^/]*mailman[^/]*)/')),
]
LINK_NAMES = {'tracker': 'Tracker', 'pr': 'PR', 'mail': 'Mailing list', 'other': 'Link'}
URL = re.compile(r'^https?://[^\s<>"]+$')
NUMBER = re.compile(r'/(?:issues|pull)/(\d+)')


def kind_of(url):
    """What a link is: tracker, pr, mail or other."""
    return next((kind for kind, regex in KINDS if regex.search(url)), 'other')


def short(link):
    """A link's few words: #12345 for a tracker issue or a PR, else its host."""
    found = NUMBER.search(link['url'])
    if found and link['kind'] in ('tracker', 'pr'):
        return f'#{found.group(1)}'
    return re.sub(r'^https?://([^/]+).*$', r'\1', link['url'])


def check(what, urls, note='', by=''):
    """(the mark, []) of what a person said, or (None, [what is wrong])."""
    wrong = []
    if what not in WHAT:
        wrong.append('Choose what the failure is')
    urls = [u.strip() for u in urls if u and u.strip()]
    bad = [u for u in urls if not URL.match(u)]
    if bad:
        wrong.append('Not a web link: ' + ', '.join(bad))
    links = [{'kind': kind_of(u), 'url': u} for u in dict.fromkeys(urls) if URL.match(u)]
    if what == 'regression' and not any(link['kind'] == 'pr' for link in links):
        wrong.append('A regression needs the link of the PR that caused it')
    if what == 'known' and not links:
        wrong.append('A known problem needs a link: its tracker issue, PR or mail thread')
    if not by.strip() or 'qa_triage' in by:
        wrong.append('Say who you are (By): the change is committed in your name')
    if wrong:
        return None, wrong
    return {'what': what, 'links': links, 'note': note.strip()[:2000],
            'by': by.strip()[:100],
            'when': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M')
            }, []


def load(folder):
    """{job: mark} of the run whose triage is in folder."""
    try:
        with open(os.path.join(folder, FILE)) as f:
            found = json.load(f)
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def save(folder, jobs, mark):
    """Mark jobs (their ids) of the run in folder; a mark of None takes theirs away."""
    marks = load(folder)
    for job in jobs:
        if mark is None:
            marks.pop(str(job), None)
        else:
            marks[str(job)] = dict(mark, jobs=[str(j) for j in jobs])
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, FILE + '.new'), 'w') as f:
        json.dump(marks, f, indent=1)
    os.replace(os.path.join(folder, FILE + '.new'), os.path.join(folder, FILE))
    return marks


def attach(entries, marks):
    """entries, each with its job's mark, if it has one, as 'mark'."""
    return [dict(e, mark=marks[str(e['job'])]) if str(e.get('job')) in marks else e
            for e in entries]
