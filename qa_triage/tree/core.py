"""The decision tree that explains a failed job, before any record or agent
looks at it: triage_core.tree, the engine, as qa_triage's nodes use it.

A person triaging a job asks one question after another: what went wrong
first? If a daemon crashed, which one, and on what assert? If it was an assert
seen before, what else must be true for it to be the same problem? Each node is
one such question (see triage_core.tree, which says how the tree is walked and
grows). What a job adds to the engine is here: its main file, teuthology.log,
whose landmarks one pass finds for every node (marks.py registers them), with
those that its failure reason gives; the time teuthology logged a line at; and
the job itself, as ctx.job, its pulpito data.

The library's node files import from here, and from common and marks: the only
modules besides re that learned lets them import.
"""

import os
import re
from datetime import datetime

from triage_core import learned, tree

from ..fingerprint import fingerprint, template
from triage_core.tree import (FIELD, LANDMARKS, MAX_STEPS, NODES, WORDING,  # noqa: F401
                              Answer, EvidenceError, Finding, Node, Step, code, done, go,
                              judge, landmarks, node, unknown, worded)

LOG = 'teuthology.log'
# How many of each landmark's first and last lines a scan keeps.
FIRST = LAST = 40
# The landmark "reason" is where the log gives this much of the failure reason.
REASON = 80

_HERE = os.path.dirname(os.path.abspath(__file__))
# Where a job goes depends on these too: the landmarks and helpers the nodes use, and
# the program on the archive's host that searches the job's files for them.
tree.decides(*[os.path.join(_HERE, name) for name in sorted(os.listdir(_HERE))
               if name.endswith('.py')],
             os.path.join(os.path.dirname(_HERE), 'archive_host.py'))
learned.MODULES.update(f'{__package__}.{name}' for name in ('core', 'common', 'marks'))

_TIME = re.compile(r'^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?)')


def when(hit):
    """The time teuthology logged hit at, or None."""
    m = _TIME.match(hit.text) if hit else None
    return datetime.fromisoformat(m.group(1)) if m else None


class Context(tree.Context):
    """What a node reads: the job's pulpito data, its landmarks, its files, and
    the facts the nodes before it found."""

    main = LOG

    @property
    def job(self):
        return self.item


def explain(job, files):
    """The Finding for a job: the tree's path through it, and why."""
    patterns = dict(LANDMARKS)
    reason = job.reason.strip().splitlines()[0][:REASON] if job.reason.strip() else ''
    if reason:
        patterns['reason'] = (re.escape(reason), [reason])
    # The cluster log's line that a reason quotes, where teuthology.log has it, without
    # the quotes, and with its runs of spaces, which the reason has as one: the line the
    # check of the cluster log found. Its time, to the microsecond, is the literal.
    logged = re.match(r'"([^\n]+?)" in cluster log', job.reason.strip())
    words = logged.group(1)[:REASON].split() if logged else []
    if words:
        patterns['cluster_line'] = (r'\s+'.join(map(re.escape, words)), [words[0]])
    marks = files.scan(LOG, patterns, FIRST, LAST) if files.glob(LOG) else {}
    return tree.walk(Context(job, files, marks))


def signature(finding, job):
    """What groups the jobs that failed the same way: the path, and what the
    nodes said that tells it apart, with numbers, hosts and hashes masked;
    with the failure reason too if the nodes said nothing that does."""
    return finding.signature(template, lambda: fingerprint(job))
