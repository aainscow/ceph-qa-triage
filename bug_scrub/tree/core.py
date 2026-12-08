"""The tree that explains what a tracker issue needs, before any agent looks at it:
triage_core.tree, the engine, as bug_scrub's nodes use it.

A person scrubbing the tracker asks of each issue one question after another, as
the bug scrub's criteria say: does it report data corruption, which a person must
see now? If it is Fix Under Review, where is its fix: merged, closed, or waiting?
If it is Need More Info, did anyone answer? Each node is one such question (see
triage_core.tree, which says how the tree is walked and grows). What an issue adds
to the engine is here: its main file, issue.txt, one field a line, whose landmarks
one pass finds for every node, and the issue itself, as ctx.issue.

The node files, in the library's nodes/, import from here and from common, the only
modules besides re that learned lets them import. A node's answer says, as its
action fact, what to do about the issue (see scrub.ACTIONS).
"""

import os

from triage_core import learned, tree
from triage_core.tree import (FIELD, LANDMARKS, MAX_STEPS, NODES, WORDING,  # noqa: F401
                              Answer, EvidenceError, Finding, Node, Step, code, done, go,
                              judge, landmarks, node, unknown, worded)

from .. import snapshot

MAIN = snapshot.MAIN
# How many of each landmark's first and last lines a scan keeps: a field is one line.
FIRST = LAST = 5
# The fields of issue.txt that most nodes read, by the name ctx.first gives them.
MARKS = {name: (f'^{field}: ', f'{field}: ') for name, field in (
    ('issue', 'issue'), ('subject', 'subject'), ('tracker', 'tracker'), ('status', 'status'),
    ('priority', 'priority'), ('assigned', 'assigned to'), ('prs', snapshot.PR_FIELD),
    ('backport', 'Backport'), ('severity', 'Severity'), ('created', 'created'),
    ('updated', 'updated'), ('last scrub', 'last scrub'), ('snapshot', 'snapshot'))}
# The questions the tree asks of every issue, each a branch of its own, by the path of
# its first node: what it needs first (the root), then each the bug scrub asks besides.
CHECKS = ('', 'seen', 'duplicate', 'fields', 'pr', 'owner')

_HERE = os.path.dirname(os.path.abspath(__file__))


class Context(tree.Context):
    """What a node reads: the issue, its fields' landmarks, its snapshot's files, and
    the facts the nodes before it found."""

    main = MAIN

    @property
    def issue(self):
        return self.item


def use(nodes):
    """Make the process's tree bug_scrub's: its landmarks, the modules its nodes may
    import, the code that decides where an issue goes, and the node files in the
    directory nodes; [Learned] for the files that loaded."""
    learned.MODULES.update(f'{__package__}.{name}' for name in ('core', 'common'))
    tree.decides(*[os.path.join(_HERE, name) for name in sorted(os.listdir(_HERE))
                   if name.endswith('.py')], os.path.abspath(snapshot.__file__))
    landmarks(**{name: mark for name, mark in MARKS.items() if name not in LANDMARKS})
    return learned.load(nodes)


def explain(issue, files, checks=CHECKS):
    """{check: Finding} for an issue: the tree's path through each of the questions
    it asks (CHECKS) that a node asks yet, and why."""
    marks = files.scan(MAIN, dict(LANDMARKS), FIRST, LAST) if files.glob(MAIN) else {}
    return {start: tree.walk(Context(issue, files, marks), start)
            for start in checks if not start or start in NODES}
