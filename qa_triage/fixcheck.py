"""Is a problem's fix already in the build a job tested?"""

import json
import os
import re
import subprocess
import threading
import time

# 21.3.0-4162-gf64c8d74 (git describe) or 21.3.0-4162.gf64c8d74 (rpm).
VERSION = re.compile(r'v?(\d+\.\d+\.\d+)-(\d+)[-.]g([0-9a-f]{7,40})')


def parse_version(text):
    """(tag, commits since tag, sha) from the first version string in text."""
    m = VERSION.search(text or '')
    return (m.group(1), int(m.group(2)), m.group(3)) if m else None


def pr_number(url):
    m = re.search(r'/pull/(\d+)', url)
    return m.group(1) if m else None


def applies(fix, branch):
    """A fix on 'main' applies to main and to QA branches ending in '-main'."""
    return branch == fix.branch or branch.endswith('-' + fix.branch)


def fix_in_build(fix, build, git_dir=None):
    """True, False, or None if it cannot be told.

    If the build has fewer commits since the same tag than the fix's merge, it
    cannot contain the merge. Otherwise ask a local git clone if there is one.
    """
    fixed = parse_version(fix.fixed_in)
    if not fixed or not build:
        return None
    if fixed[0] == build[0] and build[1] < fixed[1]:
        return False
    if git_dir:
        rc = subprocess.run(['git', '-C', git_dir, 'merge-base', '--is-ancestor',
                             fixed[2], build[2]], capture_output=True).returncode
        if rc in (0, 1):
            return rc == 0
    return None


# How long a tracker issue kept on disk is trusted: a backport gets merged, and gets
# its "Fixed In", after it was first read.
ISSUE_AGE = 6 * 3600
BACKPORT = re.compile(r'^\s*(?:Backport\s+)?([\w.-]+)\s*:', re.I)


def release_of(issue):
    """The release a Backport issue is for ("squid"), from its Ceph Release field,
    else from its subject ("squid: ..." or "Backport squid: ..."); '' if it says
    none."""
    for c in issue.get('custom_fields') or []:
        if c.get('name') in ('Ceph Release', 'Release') and c.get('value'):
            return str(c['value']).lower()
    found = BACKPORT.match(issue.get('subject') or '')
    return found.group(1).lower() if found else ''


class Lookups:
    """What the fix check asks of the tracker and GitHub, each asked once for the
    process and kept on disk under cache: tracker(number) gives a tracker issue, as
    sources.tracker_issue does, and pull(number) a pull request, as
    sources.pull_request does. Whatever cannot be read is None."""

    def __init__(self, cache, tracker, pull, now=time.time):
        self.cache, self.tracker, self.pull, self.now = cache, tracker, pull, now
        self.lock = threading.RLock()
        self.issues, self.files = {}, {}

    def _path(self, name):
        return os.path.join(self.cache, 'fixcheck', name) if self.cache else None

    def _kept(self, name, age=None):
        path = self._path(name)
        try:
            if path and (age is None or self.now() - os.path.getmtime(path) < age):
                with open(path) as f:
                    return json.load(f)
        except (OSError, ValueError):
            pass
        return None

    def _keep(self, name, value):
        path = self._path(name)
        try:
            if path:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, 'w') as f:
                    json.dump(value, f)
        except (OSError, TypeError):
            pass

    def issue(self, number):
        """The tracker issue, with its relations and fields, or None."""
        number = str(number)
        with self.lock:
            if number not in self.issues:
                got = self._kept(f'issue-{number}.json', ISSUE_AGE)
                if got is None:
                    try:
                        got = self.tracker(number)
                    except (OSError, ValueError, KeyError, TypeError):
                        got = None
                    if got is not None:
                        self._keep(f'issue-{number}.json', got)
                self.issues[number] = got
            return self.issues[number]

    def backport(self, number, release):
        """{issue, pr, fixed_in} of the tracker issue's Backport issue for the release,
        as its pull request and "Fixed In" give them (empty if it has none yet); None
        if it has no such issue, or the tracker cannot be read."""
        issue = self.issue(number)
        if not issue:
            return None
        for rel in issue.get('relations') or []:
            if rel.get('relation_type') != 'copied_to' or \
                    str(rel.get('issue_id')) != str(issue.get('id', number)):
                continue
            other = self.issue(rel.get('issue_to_id'))
            if not other or (other.get('tracker') or {}).get('name') != 'Backport' or \
                    release_of(other) != release:
                continue
            fields = {c.get('name'): c.get('value') or ''
                      for c in other.get('custom_fields') or []}
            pr = re.search(r'\d+', str(fields.get('Pull request ID') or ''))
            return {'issue': str(other.get('id', rel.get('issue_to_id'))),
                    'pr': pr.group(0) if pr else '',
                    'fixed_in': str(fields.get('Fixed In') or '')}
        return None

    def pr_files(self, number):
        """The names of the files the pull request changed, or None."""
        number = str(number)
        with self.lock:
            if number not in self.files:
                got = self._kept(f'pr-{number}.json')
                if got is None:
                    try:
                        got = [name for name, _ in self.pull(number)['files']]
                    except (OSError, ValueError, KeyError, TypeError):
                        got = None
                    if got is not None:
                        self._keep(f'pr-{number}.json', got)
                self.files[number] = got
            return self.files[number]
