"""The problem database: one YAML record per known problem, in problems/, in a
folder for the suite most of its example jobs ran (problems/rados/, problems/fs/, ...).

A record is of a tracker issue, and its id is the issue's number, such as "76295";
or, for a problem nobody filed an issue for, of the pull request that fixed or
caused it, and its id is "PR" and the PR's number, such as "PR68305". People see
them as TR 76295 and PR 68305."""

import os
import re
from dataclasses import dataclass, field

import yaml

from triage_core import places

KINDS = ('product', 'test', 'infra')
MATCH_KEYS = ('description', 'reason')


def record_id(text):
    """The id of the record text names, as people and agents name them: a tracker
    issue's number, URL, "#76295" or "TR 76295"; or a pull request's URL, "PR68305"
    or "PR 68305". Anything else, as it is."""
    text = str(text).strip()
    found = re.fullmatch(r'(?:TR[ -]?|#)?(\d+)|.*/issues/(\d+)/?', text, re.I)
    if found:
        return found.group(1) or found.group(2)
    found = re.fullmatch(rf'PR[ -]?#?(\d+)|.*{places.pull_link().pattern}/?', text, re.I)
    if found:
        return f'PR{found.group(1) or found.group(2)}'
    return text


def link(pid):
    """The tracker issue, or the pull request, that a record's id names."""
    return places.pull_url(pid[2:]) if is_pr(pid) else places.issue_url(pid)


def label(pid):
    """A record's id as people see it: TR 76295, or PR 68305."""
    return f'PR {pid[2:]}' if is_pr(pid) else f'TR {pid}' if str(pid).isdigit() else str(pid)


def is_pr(pid):
    return bool(re.fullmatch(r'PR\d+', str(pid)))


@dataclass
class Check:
    file: str
    pattern: re.Pattern

    def __str__(self):
        return f'{self.file}: /{self.pattern.pattern}/'


@dataclass
class Fix:
    pr: str
    branch: str = 'main'
    # `git describe` of the merge, as in the tracker's "Fixed In" field.
    fixed_in: str = ''


@dataclass
class Problem:
    id: str
    # The tracker issue's URL, or the pull request's for a record of a PR.
    tracker: str
    title: str
    kind: str
    match: dict
    confirm: list
    # Where the record hangs in the tree (tree/): it applies to the jobs whose
    # path is one of these or under one, and whose facts its facts' regexes find.
    # Most hang in one place; a cause that shows first as one symptom in some jobs
    # and as another in others, such as a timeout or a cluster-log warning, hangs
    # in each.
    trees: tuple = ()
    facts: dict = field(default_factory=dict)
    deep: list = field(default_factory=list)
    exclude: list = field(default_factory=list)
    fixes: list = field(default_factory=list)
    notes: str = ''
    examples: list = field(default_factory=list)
    # Other tracker issues that people place the same failures in, such as an older
    # issue for the same problem: a job placed in one of them is placed rightly.
    also: list = field(default_factory=list)
    # The record this one's issue was closed as a duplicate of, '' if it was not, and
    # the day that was settled, '' if not known: a job its checks match is placed in the
    # original's record (original_of), and a job settled here is right there.
    duplicate_of: str = ''
    duplicate_since: str = ''
    # Earlier settlements this record means to take over: [{job: <run>/<job>, why}],
    # jobs people settled in another answer (or in none) whose logs show this failure.
    # Approving the change that adds them re-settles the jobs here and drops the key.
    adopts: list = field(default_factory=list)
    source: str = ''

    def prefilter(self, job, finding=None):
        """True if the tree's finding for the job is at or under the record's path
        and has its facts, and every match key's regex is found in the job's
        pulpito data."""
        if self.trees:
            if not finding or not self.hangs(finding.where):
                return False
            if not all(regex.search(str(finding.facts.get(name, '')))
                       for name, regex in self.facts.items()):
                return False
        return all(regex.search(getattr(job, key))
                   for key, regex in self.match.items())

    def hangs(self, path):
        """True if path is at or under one of the record's places in the tree."""
        return any(under(path, top) for top in self.trees)

    @property
    def label(self):
        return label(self.id)


def under(path, top):
    """True if path is top or below it."""
    return path == top or path.startswith(top + '/')


# What ends the path of a node file's example that the tree is meant to stop at without
# an answer, such as "hung/command?": its walk ends at exactly that path, inconclusive.
UNANSWERED = '?'


def example_path(path):
    """(the path a node file's example gives, without its ?; True if it ends with ?:
    the tree stops at exactly that path for the job, without an answer)."""
    path = str(path)
    if path.endswith(UNANSWERED):
        return path[:-len(UNANSWERED)], True
    return path, False


def examples_wrong(examples):
    """What is wrong with the paths a node file's EXAMPLES give, {<run>/<job>: path},
    in lines: [] if nothing. A ? may only end a path."""
    return [f'its example {example}: "{path}" has a ? that does not end it: a ? may only '
            'end the path of an example the tree stops at without an answer, as '
            '"hung/command?"' for example, path in sorted(examples.items())
            if UNANSWERED in example_path(path)[0]]


def takes(finding, path):
    """True if the tree's finding for a node file's example is where the example's path
    says: conclusive, at or under the path; or, for a path that ends with ?, at exactly
    the path before it, inconclusive."""
    where, unanswered = example_path(path)
    if unanswered:
        return finding.where == where and not finding.conclusive
    return finding.conclusive and under(finding.where, where)


def example_should(path):
    """Where a node file's example should end, in words: "<path>, conclusive", or for a
    path that ends with ?, "<path>, inconclusive"."""
    where, unanswered = example_path(path)
    return f'{where or "the root"}, {"inconclusive" if unanswered else "conclusive"}'


def example_misses(finding, path):
    """Why the tree's finding does not take a node file's example where its path says,
    in a clause, when where the walk ended does not say it all: a ? that should go, or
    one that is missing; '' otherwise."""
    where, unanswered = example_path(path)
    if unanswered and finding.conclusive:
        return f'the tree answers it now, so the ? should go from "{path}"'
    if not unanswered and not finding.conclusive and finding.where == where:
        return (f'the tree stops at {where or "the root"} without an answer: end the path '
                f'with ? ("{where}?") to mark an example that is meant to stop there')
    return ''


def answered_now(old, new):
    """True if new, a node file's example path, only takes the ? off old, as once the
    tree answers the example: new is at or under where old said the tree stops."""
    was, unanswered = example_path(old)
    now, still = example_path(new)
    return unanswered and not still and under(now, was)


# Log lines of several times, and one with the time's digits gone: a check that finds
# one of the first and not the last looks at when the job ran, not at what happened.
DATED = [f'{when} INFO:teuthology.run:x' for when in (
    '2025-03-20T19:28:08.012', '2026-01-01T00:00:00.000', '2026-05-05T05:05:05.555',
    '2026-10-17T15:16:41.890', '2026-12-31T23:59:59.999', '2027-07-07T07:07:07.777')]
UNDATED = re.sub(r'\d', 'x', DATED[0])


def _checks(items, where):
    if not isinstance(items, list):
        raise ValueError(f'{where} must be a list')
    checks = []
    for item in items:
        if set(item) != {'file', 'pattern'}:
            raise ValueError(f'{where}: each check needs exactly "file" and "pattern"')
        pattern = re.compile(item['pattern'])
        if any(pattern.search(line) for line in DATED) and not pattern.search(UNDATED):
            raise ValueError(f'{where}: /{item["pattern"]}/ finds the time a line was '
                             'logged, which tells when a job ran, not what failed: two '
                             'problems are told apart by what the logs show; if they are '
                             'one, they are one record, with the other issues under also')
        checks.append(Check(item['file'], pattern))
    return checks


def _trees(value):
    """A record's places in the tree: its tree key is one path, or a list of them."""
    paths = value if isinstance(value, list) else [value] if value else []
    if not all(isinstance(p, str) and p.strip('/') for p in paths):
        raise ValueError('"tree" must be a path, or a list of paths')
    return tuple(p.strip('/') for p in paths)


def parse(data, source=''):
    try:
        for key in ('id', 'title', 'kind'):
            if not data.get(key):
                raise ValueError(f'missing "{key}"')
        pid = str(data['id'])
        # A record of a tracker issue gives its URL; one of a pull request, the PR's.
        if is_pr(pid):
            pull = rf'{re.escape(places.pulls())}/{pid[2:]}/?'
            if not re.fullmatch(pull, str(data.get('pr', ''))):
                raise ValueError(f'a record of a pull request gives "pr": {link(pid)}')
        elif not pid.isdigit():
            raise ValueError(f'its id is its tracker issue\'s number, or PR and the number '
                             f'of a pull request, such as PR68305; not "{pid}"')
        elif not data.get('tracker'):
            raise ValueError('missing "tracker"')
        # A record placed in the tree is found by its path and facts; one that is
        # not needs match keys and confirm checks.
        for key in () if data.get('tree') else ('match', 'confirm'):
            if not data.get(key):
                raise ValueError(f'missing "{key}" (or "tree")')
        if data.get('facts') and not data.get('tree'):
            raise ValueError('"facts" needs "tree"')
        if data['kind'] not in KINDS:
            raise ValueError(f'kind must be one of {", ".join(KINDS)}')
        unknown = set(data.get('match') or {}) - set(MATCH_KEYS)
        if unknown:
            raise ValueError(f'unknown match keys {sorted(unknown)}')
        return Problem(
            id=pid,
            tracker=data['pr'] if is_pr(pid) else data['tracker'],
            title=data['title'],
            kind=data['kind'],
            match={k: re.compile(v) for k, v in (data.get('match') or {}).items()},
            confirm=_checks(data.get('confirm') or [], 'confirm'),
            trees=_trees(data.get('tree')),
            facts={k: re.compile(str(v)) for k, v in (data.get('facts') or {}).items()},
            deep=_checks(data.get('deep', []), 'deep'),
            exclude=_checks(data.get('exclude', []), 'exclude'),
            fixes=[Fix(**f) for f in data.get('fixes', [])],
            notes=data.get('notes', ''),
            examples=[str(e) for e in data.get('examples') or []],
            also=[str(a) for a in data.get('also') or []],
            duplicate_of=record_id(data['duplicate_of']) if data.get('duplicate_of') else '',
            duplicate_since=str(data.get('duplicate_since') or ''),
            adopts=list(data['adopts']) if isinstance(data.get('adopts'), list) else
            ([data['adopts']] if data.get('adopts') else []),
            source=source)
    except (ValueError, TypeError, re.error) as e:
        raise ValueError(f'{source or "record"}: {e}') from e


def original_of(problems, pid):
    """The id of the record at the end of the duplicate_of chain from pid: the one that
    is not a duplicate, or the last one with a record if a link points at none. A cycle,
    which lint refuses, ends where it would come round again, so this never loops."""
    by_id = {p.id: p for p in problems}
    seen = {pid}
    while pid in by_id and by_id[pid].duplicate_of:
        after = by_id[pid].duplicate_of
        if after in seen or after not in by_id:
            break
        pid = after
        seen.add(pid)
    return pid


def duplicate_errors(problems):
    """[what is wrong, in a line each] with the records' duplicate_of keys: a target no
    record has, a record that is a duplicate of itself, and a cycle."""
    by_id = {p.id: p for p in problems}
    wrong = []
    for p in problems:
        if not p.duplicate_of:
            continue
        if p.duplicate_of == p.id:
            wrong.append(f'{label(p.id)} is a duplicate of itself: duplicate_of must name '
                         'the record it is a duplicate of')
        elif p.duplicate_of not in by_id:
            wrong.append(f'{label(p.id)} is a duplicate of {label(p.duplicate_of)}, which has '
                         'no record in the library: add that record, or drop duplicate_of')
        else:
            ring, at = [p.id], p.duplicate_of
            while at in by_id and at not in ring and by_id[at].duplicate_of:
                ring.append(at)
                at = by_id[at].duplicate_of
            # Said once, by the ring's lowest id, not by each record in it.
            if at == p.id and len(ring) > 1 and p.id == min(ring):
                wrong.append('duplicate_of goes round in a circle: ' +
                             ' -> '.join(label(i) for i in ring + [p.id]))
    return wrong


def adopts_errors(problems, settled):
    """[what is wrong, in a line each] with the records' adopts entries: each must be a
    mapping with a job and a why, the job settled in the labels (settled: {<run>/<job>:
    its problem id or None}), and not already settled in the record."""
    wrong = []
    for p in problems:
        for entry in p.adopts:
            if not isinstance(entry, dict) or not str(entry.get('job') or '').strip() or \
                    not str(entry.get('why') or '').strip():
                wrong.append(f'{label(p.id)}: each adopts entry needs a job (<run>/<job>) '
                             f'and a why, a sentence; got {entry!r}')
                continue
            job = str(entry['job']).strip()
            if job not in settled:
                wrong.append(f'{label(p.id)}: adopts {job}, which no label settles: a '
                             'record adopts only a job that is settled')
            elif settled[job] is not None and str(settled[job]) == p.id:
                wrong.append(f'{label(p.id)}: adopts {job}, which is settled in it already')
    return wrong


# The folder of problems/ for a record no example job of which is known yet.
NO_SUITE = 'no-suite'


def files(directory):
    """{path in directory: path} of the record files in directory: in a folder of its
    own for each suite (problems/rados/76295-....yaml), or, as before, at its top."""
    found = {}
    for top, dirs, names in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if not d.startswith('.'))
        for name in sorted(names):
            if name.endswith('.yaml'):
                path = os.path.join(top, name)
                found[os.path.relpath(path, directory)] = path
    return found


def load(directory):
    problems = []
    for path in files(directory).values():
        with open(path) as f:
            problems.append(parse(yaml.safe_load(f), path))
    ids = [p.id for p in problems]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise ValueError(f'duplicate problem ids: {sorted(dupes)}')
    return problems


def suites(problem):
    """{suite: example jobs} of the suites the record's example jobs ran, from their
    runs' names."""
    from .score import suite_of
    found = {}
    for example in problem.examples:
        name = suite_of(example.split('/')[0])
        found[name] = found.get(name, 0) + 1
    return found


def suite(problem):
    """The suite most of the record's example jobs ran (the first by name of those
    tied), or None if it has none."""
    found = suites(problem)
    if not found:
        return None
    return min(found, key=lambda name: (-found[name], name))


def folder(problem):
    """The folder of problems/ a record is kept in: the suite most of its example jobs
    ran, such as rados, or NO_SUITE."""
    name = re.sub(r'[^a-z0-9_.-]+', '-', (suite(problem) or '').lower()).strip('-.')
    return name or NO_SUITE


def where(directory, problem):
    """The path in problems/ (directory) of a record kept there, such as
    rados/76295-....yaml."""
    return os.path.relpath(problem.source, directory)


def misplaced(directory, problems):
    """[(record, the folders it belongs in)] of the records not in the folder of a
    suite their example jobs ran (or NO_SUITE's, with none)."""
    wrong = []
    for p in problems:
        place = os.path.dirname(os.path.relpath(p.source, directory))
        names = {re.sub(r'[^a-z0-9_.-]+', '-', s.lower()).strip('-.') for s in suites(p)}
        if place not in (names or {NO_SUITE}):
            wrong.append((p, sorted(names or {NO_SUITE})))
    return wrong


def tidy(directory, problems):
    """Move each record not in the folder of a suite its example jobs ran to its
    suite's folder (git mv, in a git checkout): [(old path, new path)] in directory."""
    import subprocess
    moved = []
    for p, _ in misplaced(directory, problems):
        old = where(directory, p)
        new = os.path.join(folder(p), os.path.basename(p.source))
        os.makedirs(os.path.join(directory, folder(p)), exist_ok=True)
        done = subprocess.run(['git', '-C', directory, 'mv', '--', old, new],
                              capture_output=True).returncode == 0
        if not done:
            os.rename(os.path.join(directory, old), os.path.join(directory, new))
        moved.append((old, new))
    return moved
