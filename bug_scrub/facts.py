"""What is known of an issue besides what it needs: how often teuthology saw it, how
many issues duplicate it, whether it reports data corruption, whether its reporter is
new to the tracker, what area of the code it is in and whether it is said to be a
regression. The tags bug_scrub keeps (see tags.py), its summary of each issue and its
AI summaries are made from these; none uses AI.

Each is read from the issue's snapshot, and counted to when it was taken, so that a
snapshot says the same whenever it is read.
"""

import datetime
import json
import os
import re
from dataclasses import dataclass, field

from . import snapshot
from .tree.common import teuthology

# The issues updated within this many days of a scrub are its recent ones, which it
# shows, and an AI summarises, first; as the RADOS scrub's list has them.
RECENT_DAYS = 21
# The windows sightings are counted in: the hit list ranks by the longer.
WEEK, WINDOW = 7, 28
# The date in a QA run's name: someone-2026-11-20_10:00:00-rados-...
RUN_DATE = re.compile(r'-(\d{4}-\d\d-\d\d)_\d\d:\d\d:\d\d-')
# A run that counts as teuthology seeing an issue: a QA batch's (its branch is
# wip-<someone>-testing-...) or a release branch's, as the nightlies are; not someone's
# run of their own branch, which shows only that they reproduced it.
QA_RUN = re.compile(r'-testing|-(?:main|squid|tentacle|reef|umbrella)-distro-')


def _day(text):
    m = re.match(r'\d{4}-\d\d-\d\d', text or '')
    return datetime.date.fromisoformat(m.group(0)) if m else None


@dataclass
class Facts:
    issue: int
    # {QA run: the day it was scheduled} of the QA runs (see QA_RUN) it was seen in.
    runs: dict = field(default_factory=dict)
    # How many of them were in the last WEEK and WINDOW days before the snapshot.
    week: int = 0
    window: int = 0
    first_seen: str = ''
    last_seen: str = ''
    # The issues related to it as duplicating it.
    duplicated_by: list = field(default_factory=list)
    # The words of its subject or description that say data was corrupted or lost, if
    # the tree escalated it for them.
    corruption: str = ''
    # How many issues its reporter has reported, if the scrub counted them.
    reporter: str = ''
    reported: int = None
    created: str = ''
    updated: str = ''
    # True if it was made, or updated, within RECENT_DAYS of the snapshot.
    new: bool = False
    recent: bool = False
    area: str = ''
    # What its Regression field says, or the words that call it one.
    regression: str = ''
    tags: list = field(default_factory=list)

    def seen(self):
        """How often it was seen, as a line, or ''."""
        if not self.runs:
            return ''
        return (f'seen in {len(self.runs)} QA run{"" if len(self.runs) == 1 else "s"}: '
                f'{self.window} in the last {WINDOW} days, {self.week} in the last {WEEK}; '
                f'first {self.first_seen}, last {self.last_seen}')

    def lines(self):
        """What is known of it, as lines for a person."""
        out = []
        if self.corruption:
            out.append(f'Data integrity: it reports "{self.corruption}"')
        if self.runs:
            out.append(self.seen()[0].upper() + self.seen()[1:])
        if self.duplicated_by:
            out.append(f'{len(self.duplicated_by)} issue{"" if len(self.duplicated_by) == 1 else "s"}'
                       f' duplicate it: ' + ', '.join(f'#{n}' for n in self.duplicated_by[:10]))
        if self.reported is not None:
            out.append(f'Reported by {self.reporter}: '
                       f'{"their first issue" if self.reported <= 1 else f"{self.reported} issues of theirs"}')
        if self.area:
            out.append(f'Area: {self.area}')
        if self.regression:
            out.append(f'Regression: {self.regression}')
        out.append(f'Made {self.created[:10]}, updated {self.updated[:10]}' +
                   (' (recent)' if self.recent else ''))
        return out


def area(issue):
    """What area of the code the issue is in: its category, or its Component(RADOS), or
    the part of its subject before a colon, as "osd" of "osd: ..."."""
    if (issue.get('category') or {}).get('name'):
        return issue['category']['name']
    for f in issue.get('custom_fields', []):
        if f.get('name') == 'Component(RADOS)' and f.get('value'):
            value = f['value']
            return ', '.join(value) if isinstance(value, list) else str(value)
    m = re.match(r'\s*([\w./+-]{2,40}):\s', issue.get('subject') or '')
    return m.group(1) if m else ''


def regression(issue):
    for f in issue.get('custom_fields', []):
        if f.get('name') == 'Regression' and str(f.get('value')) in ('1', 'Yes', 'yes'):
            return 'its Regression field says so'
    m = re.search(r'(?i)\b(regress(?:ion|ed)|started (?:failing|happening) (?:after|since)|'
                  r'worked (?:before|in)|since (?:commit|pr|the merge))\b',
                  (issue.get('subject') or '') + '\n' + (issue.get('description') or ''))
    return f'it says "{m.group(1)}"' if m else ''


def of(result):
    """The Facts of a Result's issue, from its snapshot."""
    where = result.where
    issue = {}
    if where:
        with open(os.path.join(where, 'raw', 'issue.json')) as f:
            issue = json.load(f)
    context = {}
    if where and os.path.exists(os.path.join(where, 'raw', 'context.json')):
        with open(os.path.join(where, 'raw', 'context.json')) as f:
            context = json.load(f)
    files = snapshot.read(where)[1] if where else None
    taken = None
    if files:
        found = files.search(snapshot.MAIN, re.compile(r'^snapshot: '), max_hits=1)
        taken = _day(found[0].text.partition(': ')[2]) if found else None
    taken = taken or datetime.date.today()
    facts = Facts(result.issue.id, created=issue.get('created_on', ''),
                  updated=issue.get('updated_on', ''), area=area(issue),
                  regression=regression(issue),
                  tags=snapshot.known_tags(issue, [*context.get('tags', ()),
                                                    *snapshot.field_tags(issue)]))
    runs = {}
    texts = [issue.get('description') or ''] + [j.get('notes') or ''
                                                for j in issue.get('journals', [])]
    found = [run for text in texts for run in re.findall(teuthology(), text)]
    found += [str(s[1]).rsplit('/', 1)[0] for s in context.get('seen', []) if len(s) > 1]
    for run in found:
        m = RUN_DATE.search(run)
        if m and QA_RUN.search(run):
            runs[run] = m.group(1)
    facts.runs = runs
    days = [(taken - datetime.date.fromisoformat(d)).days for d in runs.values()]
    facts.week = sum(1 for d in days if 0 <= d <= WEEK)
    facts.window = sum(1 for d in days if 0 <= d <= WINDOW)
    if runs:
        facts.first_seen, facts.last_seen = min(runs.values()), max(runs.values())
    facts.duplicated_by = sorted(r['issue_id'] for r in issue.get('relations', [])
                                 if r.get('relation_type') == 'duplicates' and
                                 r.get('issue_to_id') == issue.get('id'))
    root = result.findings.get('')
    if root and root.conclusive and root.facts.get('action') == 'escalate':
        step = root.steps[-1] if root.steps else None
        quoted = next((h for h in (step.evidence if step else [])), None)
        facts.corruption = quoted.text[quoted.match[0]:quoted.match[1]] \
            if quoted and quoted.match else 'data corruption or loss'
    reporter = context.get('reporter')
    if reporter:
        facts.reporter, facts.reported = reporter.get('name', ''), reporter.get('issues')
    for name, when in (('new', facts.created), ('recent', facts.updated)):
        day = _day(when)
        setattr(facts, name, bool(day and (taken - day).days <= RECENT_DAYS))
    return facts
