"""What code an issue names, and who wrote it: for an issue from teuthology that
nobody owns, as the RADOS scrub gives each to a developer on the team who knows the
code it failed in, by the code's history (https://pad.ceph.com/p/bug_scrub_brainstorm).

An issue from teuthology says where it failed: the file and line of a failed assert
("/build/ceph-20.3.0/src/osd/PeeringState.cc: 1234: FAILED ceph_assert(...)"), the
functions of a backtrace ("PrimaryLogPG::do_op"), the script a test ran
("qa/standalone/erasure-code/test-erasure-eio.sh", "workunit rados/test.sh"). Each is
a file of ceph's: a path is its own, a function's class is the file named after it
(src/osd/PrimaryLogPG.cc), as ceph names its files. The harness itself
(qa/tasks/ceph_manager.py and the like) is named by every failure, and tells nothing.

Who wrote a file is who committed to it on main in the last HISTORY_DAYS, not merges:
GitHub's history of the file, kept in the cache a week, as the repository's list of
files is.
"""

import collections
import datetime
import json
import os
import re

from .tree.common import teuthology

HISTORY_DAYS = 365
KEEP_DAYS = 7
# How many of the files an issue names are looked up: the most telling first.
MOST = 3
# A path of ceph's, after whatever the build or the test machine put before it.
PATH = re.compile(r'(?:^|[\s/"\'(=])((?:src|qa)/[\w.+-]+(?:/[\w.+-]+)*\.(?:cc|cpp|h|hpp|c|py|sh))\b')
# A failed assert's file, which says most: "src/osd/PeeringState.cc: 1234: FAILED".
ASSERT = re.compile(r'((?:src|qa)/[\w./+-]+\.(?:cc|cpp|h|hpp|c)):?\s*(?:In function|\d+:?\s*'
                    r'FAILED|:\s*\d+)')
# A function of a backtrace or an assert: Class::method.
FUNCTION = re.compile(r'\b([A-Z][A-Za-z0-9_]{2,})::(~?[A-Za-z_][A-Za-z0-9_]*)\b')
# A workunit a test ran, as teuthology names it: "workunit rados/test.sh".
WORKUNIT = re.compile(r'\bworkunits?[ /:]+((?:[\w.-]+/)*[\w.-]+\.(?:sh|py))\b')
# The files every failure names, of the harness, not of what failed.
HARNESS = re.compile(r'^qa/tasks/(?:ceph_manager|ceph|workunit|cephadm|vip|util/\w+|'
                     r'ceph_test_case|run_tasks|install\w*)\.py$|^src/(?:vstart\.sh|'
                     r'common/assert\.cc|common/ceph_abort\w*|include/ceph_assert\.h|'
                     r'global/signal_handler\.cc)$')
# The classes of the standard library and of the harness, which name no file of ceph's.
NOT_CEPH = ('std', 'boost', 'ceph', 'Test', 'TestInfo', 'TestSuite', 'UnitTest',
            'ThreadPool', 'ThreadPoolImpl', 'Thread', 'Finisher', 'Context', 'Mutex',
            'CephContext', 'TrackedOp', 'Throttle', 'MonClient', 'C_SaferCond')


def named(subject, description, files=None):
    """[(path, how it is named, its line of the description or 0 for the subject)] of the
    files of ceph's the issue names, the most telling first: a failed assert's, then
    the paths and workunits it names, then its functions' classes' files, of files (the
    repository's paths), if given; once each, but the harness's."""
    found = []

    def add(path, how, line):
        if path and not HARNESS.match(path) and all(p != path for p, _, _ in found):
            found.append((path, how, line))
    texts = [(0, subject or '')] + list(enumerate((description or '').splitlines(), 1))
    for n, text in texts:
        for m in ASSERT.finditer(text):
            add(m.group(1), 'the file of a failed assert', n)
    for n, text in texts:
        for m in PATH.finditer(text):
            add(m.group(1), 'a file it names', n)
        for m in WORKUNIT.finditer(text):
            add(f'qa/workunits/{m.group(1)}', 'a workunit it ran', n)
    if files is not None:
        by_stem = stems(files)
        for n, text in texts:
            for m in FUNCTION.finditer(text):
                if m.group(1) in NOT_CEPH:
                    continue
                for path in by_stem.get(m.group(1), [])[:1]:
                    add(path, f'the file of {m.group(1)}, whose {m.group(1)}::{m.group(2)} it '
                              'names', n)
    if files is not None:
        known = set(files)
        found = [f for f in found if f[0] in known]
    # A header of utilities, as interval_set.h, asserts for whoever called it wrongly:
    # the files of the functions that did tell more.
    return sorted(found, key=lambda f: f[0].startswith('src/include/'))


def from_teuthology(issue):
    """True if the issue came from teuthology: its Source says Q/A, or its description
    links to a QA run."""
    source = next((f.get('value') for f in issue.get('custom_fields', [])
                   if f.get('name') == 'Source'), '')
    return source == 'Q/A' or bool(re.search(teuthology(), issue.get('description') or ''))


def stems(files):
    """{a file's name without its extension: [its paths, .cc first]} of ceph's source
    files, as a class's file is found by its name."""
    out = collections.defaultdict(list)
    for path in files:
        base, dot, ext = os.path.basename(path).rpartition('.')
        if path.startswith('src/') and ext in ('cc', 'cpp', 'h', 'hpp'):
            out[base].append(path)
    for paths in out.values():
        paths.sort(key=lambda p: (not p.endswith(('.cc', '.cpp')), len(p)))
    return out


def authors(commits):
    """[(login, how many commits)] of commits, the most first; a commit with no GitHub
    user is its author's name."""
    count = collections.Counter(c.get('login') or c.get('name') or '?' for c in commits)
    return sorted(count.items(), key=lambda a: (-a[1], a[0].lower()))


def _kept(path, days=KEEP_DAYS, today=None):
    today = today or datetime.date.today()
    try:
        with open(path) as f:
            kept = json.load(f)
        if (today - datetime.date.fromisoformat(kept['read'])).days < days:
            return kept['value']
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _keep(path, value, today=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + '.new', 'w') as f:
        json.dump({'read': (today or datetime.date.today()).isoformat(), 'value': value}, f)
    os.replace(path + '.new', path)
    return value


class History:
    """The repository's files, and who committed to each, as GitHub says, kept in cache
    (a directory) for KEEP_DAYS."""

    def __init__(self, github, cache, today=None):
        self.github, self.cache, self.today = github, cache, today or datetime.date.today()
        self._files = None

    def files(self):
        if self._files is None:
            where = os.path.join(self.cache, 'files.json')
            self._files = _kept(where, today=self.today) or \
                _keep(where, self.github.files(), self.today)
        return self._files

    def since(self):
        return (self.today - datetime.timedelta(days=HISTORY_DAYS)).isoformat()

    def authors(self, path):
        """[(login, commits)] of who committed to path on main since since()."""
        where = os.path.join(self.cache, 'history', re.sub(r'[^\w.-]', '_', path) + '.json')
        kept = _kept(where, today=self.today)
        if kept is None:
            kept = _keep(where, authors(self.github.commits(path, self.since())), self.today)
        return [tuple(a) for a in kept]

    def context(self, subject, description):
        """What the snapshot of an issue keeps of the code it names (see snapshot's
        code/history.txt): {'named': [[path, how, line]], 'since': day, 'authors':
        {path: [[login, commits]]}}; None if it names none."""
        found = named(subject, description, self.files())[:MOST]
        if not found:
            return None
        return {'named': [list(f) for f in found], 'since': self.since(),
                'authors': {path: [list(a) for a in self.authors(path)] for path, _, _ in found}}
