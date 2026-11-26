"""Scrub a list of tracker issues: snapshot each, and explain it with the tree, which
asks of each issue what it needs first, and then each question the bug scrub asks
besides (core.CHECKS): was it seen in teuthology since the last scrub, does another
issue report the same failure, and are its fields and its PRs in order? Each answer
says what to do, with the lines it read.

Nothing here uses AI, and nothing is posted: each result is a suggestion for a
person. An issue whose first question the tree cannot answer is undecided, for a
person, or later a judge.
"""

import concurrent.futures
import datetime
import json
import os
import re
from dataclasses import dataclass, field

from triage_core import learned

from . import facts, snapshot
from .tree import core

# What the tree's answers say to do, as their action facts name it, in the order the
# list shows them: the most pressing first.
ACTIONS = (
    ('escalate', 'Needs a person now: a bug that reports data corruption or loss'),
    ('bump', 'Seen in teuthology since the last scrub'),
    ('triage', 'Needs triage: new, and nobody owns it'),
    ('check-duplicate', 'May duplicate another issue'),
    ('check-upkeep', 'Fix merged, but the status did not move'),
    ('new-fix', 'Fix closed without merging'),
    ('set-pr', 'Fix Under Review, but no PR named'),
    ('fix-fields', 'Fields or PR links to put right'),
    ('review-answer', 'Answered: someone should read the answer'),
    ('ask-info', 'Needs more information from whoever reported it'),
    ('ping-or-close', 'No answer to Need More Info'),
    ('close', 'Could be closed'),
    ('ping-pr', 'Fix stalled in review'),
    ('set-status', 'Its status could move on'),
    ('lower', 'Its priority could go down'),
    ('undecided', 'Undecided: the tree could not tell'),
    ('leave', 'Nothing to do now'),
)
TITLES = dict(ACTIONS)
RANK = {name: n for n, (name, _) in enumerate(ACTIONS)}
QUESTIONS = {'': 'What it needs first', 'seen': 'Seen in teuthology',
             'duplicate': 'Duplicates', 'fields': 'Fields and PRs'}
PRIORITIES = ('Immediate', 'Urgent', 'High', 'Normal', 'Low')
# How many issues are read from the tracker and GitHub at once.
AT_ONCE = 8


@dataclass
class Result:
    issue: snapshot.Issue
    # {check: Finding}: the root's, '', and each other question's.
    findings: dict = field(default_factory=dict)
    # The snapshot's directory.
    where: str = ''

    @property
    def finding(self):
        """The answer to what it needs first."""
        return self.findings.get('')

    def suggestions(self):
        """[(action, check, what the tree said)] of what to do about the issue, the most
        pressing first: what each question's answer says to do, but nothing for a
        question beside the first whose answer was that there is nothing to say."""
        out = []
        for check, finding in self.findings.items():
            action = finding.facts.get('action') if finding.conclusive else None
            if action not in TITLES:
                if check:
                    continue
                action = 'undecided'
            if action != 'leave' or not check:
                out.append((action, check, finding.steps[-1].says if finding.steps else ''))
        return sorted(out, key=lambda s: RANK[s[0]])

    @property
    def action(self):
        """What to do about the issue first, as ACTIONS names it."""
        found = self.suggestions()
        return found[0][0] if found else 'leave'

    @property
    def says(self):
        """Why: what the tree said for that action."""
        found = self.suggestions()
        return found[0][2] if found else ''

    def to_json(self):
        i = self.issue
        return {'issue': i.id, 'snapshot': i.snapshot, 'subject': i.subject, 'status': i.status,
                'priority': i.priority, 'assigned': i.assigned, 'updated': i.updated,
                'action': self.action, 'says': self.says, 'where': self.where,
                'suggestions': [{'action': a, 'question': c, 'says': s}
                                for a, c, s in self.suggestions()],
                'tree': {check or 'root': f.to_json() for check, f in self.findings.items()}}


def details(r, tracker):
    """What one result says, as lines: the issue, what to do about it, and each
    question's answer, with the steps of the tree and the lines each read, and where
    its snapshot is."""
    i = r.issue
    lines = [f'#{i.id} {i.subject}', f'{tracker.link(i.id)}',
             f'{i.status}, {i.priority}, assigned to {i.assigned or "nobody"}; '
             f'updated {i.updated}', '', 'What it needs:']
    lines += [f'  {TITLES[action]}: {says}' for action, _, says in r.suggestions()]
    for check, finding in r.findings.items():
        lines += ['', f'{QUESTIONS.get(check, check)}:']
        lines += [f'  {line}' for line in finding.lines()]
    lines += ['', f'Snapshot: {r.where}']
    return lines


def order(results):
    """results in the order the list shows them: by action, most pressing first, then
    by priority, then the issue most recently updated."""
    return sorted(results, key=lambda r: (
        RANK[r.action],
        PRIORITIES.index(r.issue.priority) if r.issue.priority in PRIORITIES else len(PRIORITIES),
        tuple(-ord(c) for c in r.issue.updated)))


def groups(results):
    """[(action, [Result])], in the order the list shows them."""
    out = []
    for r in order(results):
        if not out or out[-1][0] != r.action:
            out.append((r.action, []))
        out[-1][1].append(r)
    return out


def explain(where):
    """The Result for the snapshot at where."""
    issue, files = snapshot.read(where)
    return Result(issue, core.explain(issue, files), where)


def scrub(tracker, github, query, cache, names=None, limit=None, progress=None, since=None,
          seen=None, held=None, reuse=True):
    """Snapshot each issue that query lists, in cache, and explain it: [Result].
    since is when the list was last scrubbed, seen {issue: [(when, job, by)]} where
    qa_triage saw each in teuthology (see sightings), and held {tag: [issue]} the
    issues the tracker says have each tag bug_scrub keeps (see tags.held), for the
    snapshots. With reuse, an issue not updated lately whose last snapshot is of it as
    it is now, and less than REUSE_DAYS old, is not read again (see reusable).
    progress(done, of), if given, is told as the snapshots are taken."""
    listed = list(tracker.issues(query))[:limit]
    names = names or tracker.names()
    holding = {}
    for tag, issues in (held or {}).items():
        for n in issues:
            holding.setdefault(n, []).append(tag)
    reporters = reporters_of(tracker, listed)

    def one(item):
        n = item['id']
        extra = {}
        if held is not None:
            extra['tags'] = sorted(holding.get(n, []))
        if n in reporters:
            extra['reporter'] = reporters[n]
        sighted = None if seen is None else [list(s) for s in seen.get(n, [])]
        found = reusable(cache, item, sighted, extra) if reuse else None
        if found:
            return snapshot.read(found)
        return snapshot.take(tracker, github, n, cache, names, since, sighted, extra)
    taken = []
    with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
        futures = [pool.submit(one, item) for item in listed]
        for n, future in enumerate(concurrent.futures.as_completed(futures), 1):
            if progress:
                progress(n, len(listed))
        for future in futures:
            taken.append(future.result())
    return [Result(issue, core.explain(issue, files), files.root) for issue, files in taken]


# How old a snapshot of an issue not updated lately can be, and still be used again.
REUSE_DAYS = 7


def _ago(when, days):
    return (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)) \
        .strftime('%Y-%m-%dT%H:%M:%SZ') > (when or '')


def reusable(cache, item, seen, extra):
    """The directory of the last snapshot of the issue the list's item is, if it can be
    used again rather than the issue read again: the issue was not updated in the last
    facts.RECENT_DAYS, the snapshot is of it as it is now (updated when it was), less
    than REUSE_DAYS old, and of the same sightings and tags; else None. A recent issue
    is always read again, as its PRs and the scrub's last date matter to it."""
    updated = item.get('updated_on', '')
    if not _ago(updated, facts.RECENT_DAYS):
        return None
    directory = os.path.join(cache, str(item['id']))
    prefix = re.sub(r'\D', '', updated)[:14]
    try:
        names = sorted((d for d in os.listdir(directory) if d.startswith(prefix + '-')),
                       reverse=True)
    except OSError:
        return None
    for name in names:
        where = os.path.join(directory, name)
        try:
            with open(os.path.join(where, 'raw', 'context.json')) as f:
                context = json.load(f)
            taken = snapshot.read(where)[1].search(snapshot.MAIN, re.compile(r'^snapshot: '),
                                                   max_hits=1)
        except (OSError, ValueError):
            continue
        if not taken or _ago(taken[0].text.partition(': ')[2], REUSE_DAYS):
            continue
        if seen is not None and context.get('seen') != seen:
            continue
        if any(context.get(k) != v for k, v in extra.items()):
            continue
        return where
    return None


def reporters_of(tracker, listed):
    """{issue: {'name': its reporter, 'issues': how many they have reported}} of the
    issues of listed that are New and were made in the last facts.RECENT_DAYS: the
    tracker is asked once for each reporter."""
    counts, out = {}, {}
    for item in listed:
        author = item.get('author') or {}
        if (item.get('status') or {}).get('name') != 'New' or not author.get('id') or \
                _ago(item.get('created_on', ''), facts.RECENT_DAYS):
            continue
        if author['id'] not in counts:
            try:
                counts[author['id']] = tracker.count(
                    f'issues.json?author_id={author["id"]}&status_id=*')
            except Exception:  # noqa: BLE001 - not known, and not said
                counts[author['id']] = None
        if counts[author['id']] is not None:
            out[item['id']] = {'name': author.get('name', ''), 'issues': counts[author['id']]}
    return out


def verify(library):
    """[(node file, example, the path it should take, what is wrong)] for each example
    of the node files loaded that does not take its path conclusively, citing a line
    at each step, from its snapshot in the library's snapshots/: empty if all do. An
    example's path begins with the question it answers, as "fields/no-backport"."""
    wrong = []
    for name, loaded in sorted(learned.FILES.items()):
        for example, want in sorted(loaded.examples.items()):
            where = os.path.join(library, 'snapshots', example)
            if not os.path.exists(os.path.join(where, snapshot.MAIN)):
                wrong.append((name, example, want, 'the library has no snapshot of it'))
                continue
            check = want.split('/')[0] if want.split('/')[0] in core.CHECKS else ''
            finding = explain(where).findings.get(check)
            if finding is None:
                wrong.append((name, example, want, f'no node asks "{check}"'))
            elif finding.where != want or not finding.conclusive:
                wrong.append((name, example, want, f'it takes "{finding.where}"' +
                              ('' if finding.conclusive else ', inconclusive')))
            elif finding.uncited():
                wrong.append((name, example, want, 'a step that decided it cites no line'))
    return wrong


def again(directory):
    """The results saved in directory, explained again from their snapshots, with the
    tree as it is now: nothing is read from the tracker or GitHub."""
    with open(os.path.join(directory, 'results.json')) as f:
        return [explain(r['where']) for r in json.load(f)['results']]


def last(directory):
    """When the list whose results are kept in directory was last scrubbed, or None."""
    try:
        with open(os.path.join(directory, 'results.json')) as f:
            return json.load(f).get('scrubbed')
    except (OSError, ValueError, AttributeError):
        return None


def held(directory):
    """{tag: [issue]} the tracker said had each tag bug_scrub keeps, when the list whose
    results are kept in directory was last scrubbed; {} if it was not asked."""
    try:
        with open(os.path.join(directory, 'results.json')) as f:
            return json.load(f).get('held') or {}
    except (OSError, ValueError, AttributeError):
        return {}


def save(results, directory, scrubbed=None, held=None):
    """Write results.json in directory, saying when the list was scrubbed (scrubbed,
    or now) and what the tracker said was tagged then (held), and return its path."""
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, 'results.json')
    scrubbed = scrubbed or datetime.datetime.now(datetime.timezone.utc).strftime(
        '%Y-%m-%dT%H:%M:%SZ')
    with open(path + '.new', 'w') as f:
        json.dump({'scrubbed': scrubbed, 'held': held or {},
                   'results': [r.to_json() for r in order(results)]}, f, indent=1)
    os.replace(path + '.new', path)
    return path
