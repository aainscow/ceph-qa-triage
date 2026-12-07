"""The review's tracker pane (T): on the right of the list and the lower pane, the
tracker issue the group chosen is placed in, as the tracker shows it, as bug_scrub's
review shows an issue: its fields, its description, its history, and the PRs its Pull
request ID field names, with whether each is merged.

An issue is read from the tracker as it is first shown in a review, on a thread of its
own, and kept in the cache as bug_scrub keeps one, as a snapshot (bug_scrub.snapshot).
If the tracker cannot be read, the pane shows the last snapshot kept, and says so. A
group placed in a PR, as a record of a PR is, or that an analysis found a PR under test
caused, shows the PR, from GitHub.
"""

import json
import os
import re
import tempfile
import threading
from types import SimpleNamespace

from bug_scrub import snapshot
from bug_scrub.screen import tracker_view
from triage_core import web

ISSUE = re.compile(r'tracker\.ceph\.com/issues/(\d+)')
PULL = re.compile(r'github\.com/[\w.-]+/[\w.-]+/pull/(\d+)')
NUMBER = re.compile(r'\d+')
PULL_URL = 'https://github.com/ceph/ceph/pull/{}'
# The fewest columns of the screen the pane is shown on, and its share of them, in
# percent.
WIDTH, SHARE = 120, 45
# The directory of the cache the snapshots are kept in, and the file there of what the
# ids in an issue's history name.
DIRECTORY, NAMES = 'tracker', 'names.json'
# What the pane says while it reads.
READING = 'Reading it from the tracker...'


def _of(url):
    """('issue' or 'pr', its number) of a record's tracker URL, or None."""
    url = str(url or '')
    found = ISSUE.search(url)
    if found:
        return 'issue', int(found[1])
    found = PULL.search(url)
    return ('pr', int(found[1])) if found else None


def shown_for(rs):
    """[(kind, number, why)] of what the pane can show for rs, a group's results or a
    job's, the one it shows first: the tracker issue or PR they are placed in; the PR
    under test an analysis found caused them; the other issues their record says
    people place the same failures in; or, where they are placed in nothing, the
    records that nearly fit them."""
    out = []

    def add(found, why):
        if found and not any(found == (kind, number) for kind, number, _ in out):
            out.append((*found, why))
    r = rs[0] if rs else None
    if r is None:
        return out
    problem = r.problem
    if problem:
        add(_of(getattr(problem, 'tracker', '')), 'the group is placed in it')
    for pr, who, _ in r.blamed or []:
        number = NUMBER.search(str(pr))
        add(('pr', int(number[0])) if number else None, f'{who} found that it caused the failure')
    if problem:
        for other in getattr(problem, 'also', None) or []:
            number = NUMBER.search(str(other))
            add(('issue', int(number[0])) if number else None,
                'its record says people place these failures in it too')
    else:
        for candidate in r.candidates or []:
            add(_of(getattr(candidate, 'tracker', '')),
                'a record that nearly fits, which its checks did not confirm')
    return out


def name(kind, number):
    return f'TR {number}' if kind == 'issue' else f'PR {number}'


class Reader:
    """What the pane shows, each issue or PR read once a review, on a thread of its
    own: lines() says READING until it is in."""

    def __init__(self, cache=None, tracker=None, github=None):
        self.directory = os.path.join(cache or tempfile.mkdtemp(prefix='qa_triage-tracker-'),
                                      DIRECTORY)
        self.tracker, self.github = tracker or web.Tracker(), github or web.GitHub()
        self.got, self.threads, self.names = {}, {}, None
        self.lock, self.names_lock = threading.Lock(), threading.Lock()

    def reading(self):
        """True while anything is being read."""
        with self.lock:
            return any(t.is_alive() for t in self.threads.values())

    def lines(self, kind, number):
        """The lines of the issue or PR, [text or (text, colour, fold)], starting it
        being read if it is not yet."""
        key = (kind, number)
        with self.lock:
            got = self.got.get(key)
            if got is None and key not in self.threads:
                self.threads[key] = threading.Thread(target=self._read, args=key, daemon=True)
                self.threads[key].start()
        return got if got is not None else [(READING, 'section')]

    def _read(self, kind, number):
        try:
            got = self.issue(number) if kind == 'issue' else self.pr(number)
        except Exception as e:  # noqa: BLE001 - whatever stops it is said in its place
            got = [(f'{name(kind, number)}: it could not be read: {type(e).__name__}: {e}',
                    'unsure'),
                   f'  {self.tracker.link(number) if kind == "issue" else PULL_URL.format(number)}']
        with self.lock:
            self.got[(kind, number)] = got

    def issue(self, number):
        """The lines of tracker issue number, as bug_scrub shows it."""
        said = []
        try:
            issue = self.tracker.issue(number)
            pulls = {}
            for pr in snapshot.pr_numbers(issue):
                try:
                    pulls[str(pr)] = self.github.pull(pr)
                except Exception as e:  # noqa: BLE001 - a PR that cannot be read is said so
                    pulls[str(pr)] = {'error': f'GitHub could not say: {type(e).__name__}: {e}'}
            path = snapshot.write(self.directory, issue, pulls, self.ids())
        except (OSError, ValueError, KeyError) as e:
            path = self.kept(number)
            if not path:
                raise
            taken = next((line.partition(': ')[2] for line in snapshot.read(path)[1]
                          .lines(snapshot.MAIN) if line.startswith('snapshot: ')), '')
            when = f', {taken[:16].replace("T", " ")}' if taken else ''
            said = [(f'The tracker could not be read now ({type(e).__name__}: {e}). This is '
                     f'the issue as it was when it was read before{when}.', 'unsure'), '']
        found, files = snapshot.read(path)
        # The comments are open, and the last entries; the rest, which only change
        # fields, fold to a line each, which says what they changed.
        commented = {rel for rel, _ in files.glob('journal/*.md')
                     if any(text.strip() and not text.startswith(('# ', '- '))
                            for text in files.lines(rel))}
        return said + tracker_view(SimpleNamespace(where=path, issue=found, findings={}),
                                   self.tracker, legend=False,
                                   is_open=lambda issue, entry, cites, last:
                                   entry in commented or last)

    def kept(self, number):
        """The newest snapshot of issue number kept, or None."""
        where = os.path.join(self.directory, str(number))
        try:
            kept = sorted(d for d in os.listdir(where) if not d.endswith('.part'))
        except OSError:
            return None
        return os.path.join(where, kept[-1]) if kept else None

    def ids(self):
        """What the ids in an issue's history name: read from the tracker once, and kept,
        for when it cannot be read."""
        with self.names_lock:
            if self.names is not None:
                return self.names
            path = os.path.join(self.directory, NAMES)
            try:
                self.names = self.tracker.names()
                os.makedirs(self.directory, exist_ok=True)
                with open(path, 'w') as f:
                    json.dump(self.names, f)
            except (OSError, ValueError, KeyError):
                try:
                    with open(path) as f:
                        kept = json.load(f)
                    self.names = {table: {int(k): v for k, v in ids.items()}
                                  for table, ids in kept.items()}
                except (OSError, ValueError, AttributeError):
                    self.names = {}
            return self.names

    def pr(self, number):
        """The lines of pull request number: what GitHub says of it, and its description."""
        pr = self.github.pull(number)
        lines = [(f'PR {number} {pr["title"]}', 'section'), f'  {PULL_URL.format(number)}', '']
        lines += [f'  {text}' for text in snapshot.pr_lines(pr) if text.partition(': ')[2].strip()]
        body = (pr.get('body') or '').replace('\r', '').strip()
        if body:
            lines += ['', ('Description', 'section')] + [f'  {text}' for text in body.split('\n')]
        return lines
