"""Scrub a list of tracker issues: snapshot each, and explain it with the tree, which
says what to do about it, with the lines it read.

Nothing here uses AI, and nothing is posted: each result is a suggestion for a
person. An issue the tree cannot decide is undecided, for a person, or later a
judge.
"""

import concurrent.futures
import json
import os
from dataclasses import dataclass

from triage_core import learned
from triage_core.tree import Finding

from . import snapshot
from .tree import core

# What the tree's answers say to do, as their action facts name it, in the order the
# list shows them: the most pressing first.
ACTIONS = (
    ('escalate', 'Needs a person now: reports data corruption or loss'),
    ('triage', 'Needs triage: new, and nobody owns it'),
    ('check-upkeep', 'Fix merged, but the status did not move'),
    ('new-fix', 'Fix closed without merging'),
    ('set-pr', 'Fix Under Review, but no PR named'),
    ('review-answer', 'Answered: someone should read the answer'),
    ('ping-or-close', 'No answer to Need More Info'),
    ('ping-pr', 'Fix stalled in review'),
    ('set-status', 'Its status could move on'),
    ('undecided', 'Undecided: the tree could not tell'),
    ('leave', 'Nothing to do now'),
)
TITLES = dict(ACTIONS)
PRIORITIES = ('Immediate', 'Urgent', 'High', 'Normal', 'Low')
# How many issues are read from the tracker and GitHub at once.
AT_ONCE = 8


@dataclass
class Result:
    issue: snapshot.Issue
    finding: Finding
    # The snapshot's directory.
    where: str = ''

    @property
    def action(self):
        """What to do about the issue, as ACTIONS names it."""
        action = self.finding.facts.get('action') if self.finding.conclusive else None
        return action if action in TITLES else 'undecided'

    @property
    def says(self):
        """What the last step of the tree said: why the action."""
        return self.finding.steps[-1].says if self.finding.steps else ''

    def to_json(self):
        i = self.issue
        return {'issue': i.id, 'snapshot': i.snapshot, 'subject': i.subject, 'status': i.status,
                'priority': i.priority, 'assigned': i.assigned, 'updated': i.updated,
                'action': self.action, 'says': self.says, 'where': self.where,
                'tree': self.finding.to_json()}


def order(results):
    """results in the order the list shows them: by action, most pressing first, then
    by priority, then the issue most recently updated."""
    rank = {name: n for n, (name, _) in enumerate(ACTIONS)}
    return sorted(results, key=lambda r: (
        rank[r.action],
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


def scrub(tracker, github, query, cache, names=None, limit=None, progress=None):
    """Snapshot each issue that query lists, in cache, and explain it: [Result].
    progress(done, of), if given, is told as the snapshots are taken."""
    numbers = [i['id'] for i in tracker.issues(query)][:limit]
    names = names or tracker.names()
    taken = []
    with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
        futures = [pool.submit(snapshot.take, tracker, github, n, cache, names)
                   for n in numbers]
        for n, future in enumerate(concurrent.futures.as_completed(futures), 1):
            if progress:
                progress(n, len(numbers))
        for future in futures:
            taken.append(future.result())
    return [Result(issue, core.explain(issue, files), files.root) for issue, files in taken]


def verify(library):
    """[(node file, example, the path it should take, what is wrong)] for each example
    of the node files loaded that does not take its path conclusively, citing a line
    at each step, from its snapshot in the library's snapshots/: empty if all do."""
    wrong = []
    for name, loaded in sorted(learned.FILES.items()):
        for example, want in sorted(loaded.examples.items()):
            where = os.path.join(library, 'snapshots', example)
            if not os.path.exists(os.path.join(where, snapshot.MAIN)):
                wrong.append((name, example, want, 'the library has no snapshot of it'))
                continue
            finding = explain(where).finding
            if finding.where != want or not finding.conclusive:
                wrong.append((name, example, want, f'it takes "{finding.where}"' +
                              ('' if finding.conclusive else ', inconclusive')))
            elif finding.uncited():
                wrong.append((name, example, want, 'a step that decided it cites no line'))
    return wrong


def again(directory):
    """The results saved in directory, explained again from their snapshots, with the
    tree as it is now: nothing is read from the tracker or GitHub."""
    with open(os.path.join(directory, 'results.json')) as f:
        return [explain(r['where']) for r in json.load(f)]


def save(results, directory):
    """Write results.json in directory, and return its path."""
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, 'results.json')
    with open(path, 'w') as f:
        json.dump([r.to_json() for r in order(results)], f, indent=1)
    return path
