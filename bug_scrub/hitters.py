"""The hitters: the issues that fail the most QA batches, whatever their project, which
keep the runs from going green.

A batch is what a QA run tests: a wip-<someone>-testing branch, or a branch of ceph's
own (main, umbrella-release) on a day. It counts once, whatever its reruns, and an
issue hits it or does not: the rate is of batches, not of jobs, as one bad batch can
fail an issue's job a hundred times. The batches are told apart by the branch they were
made from (main, umbrella, tentacle, ...), as an issue gone from main may still fail
every batch of a stable branch.

Where an issue hit is said by:

- the RADOS team's wiki of reviewed runs (https://tracker.ceph.com/projects/rados/wiki/MAIN,
  and a page for each stable branch), which has a section for each batch, headed by its
  QA tracker, that lists the issues its jobs failed on. Only someone signed in may read
  it, so it is read with the person's tracker key, if they have one;
- the jobs qa_triage's library settled (see sightings);
- the jobs that the issues' own descriptions and comments link to.

The batches with a section of the wiki are the ones reviewed, whose every failure is
known, so the rates are of those; of a branch with none, of every batch known of.
A duplicate's hits are its original's, and a backport's the issue's it backports.

read() reads all this, and what the tracker and GitHub say of the issues, and gives it
as data, {'batches', 'issues', ...}, which is kept as JSON in the person's own cache, and
not in a scrub they share, which holds only what anyone can read (see shared): the rest
of this module works from that alone, reading nothing. Nothing here uses AI, or changes
the tracker.
"""

import collections
import concurrent.futures
import datetime
import json
import os
import re
import urllib.error
import urllib.parse
from dataclasses import dataclass, field

from triage_core import places

from . import profile, sightings, snapshot

# The branches a batch can be made from, as their wiki pages' names have them, main
# first.
BRANCHES = ('main', 'umbrella', 'tentacle', 'squid', 'reef')
# How many days the hits are counted over, unless told otherwise; those of the trend,
# which compares the last of these with the one before; and how many issues are shown.
DAYS, FORTNIGHT, TOP = 28, 14, 10
# The file the data is kept in, of the cache's hitters/.
FILE = 'hitters.json'
# What tracker.ceph.com calls an issue whose fix is in main, besides what the profile
# does: it has both this and Pending Backport, and people use this.
BACKPORTING = 'Backporting'
# How many issues are read from the tracker at once, and listed by one request.
AT_ONCE, PAGE = 8, 100

# A run's name: <who>-<date>_<time>-<suite>-<branch>-<kernel>-<flavor>-<machine>.
RUN = re.compile(r'^.+?-(\d{4}-\d\d-\d\d)_\d\d:\d\d:\d\d-(crimson-rados|[\w:]+?)-(.+)'
                 r'-\w+-\w+-\w+$')
# A run, or a job of one, as an issue's text links to it.
def link():
    """A regex for a run, or a job of one, as an issue's text links to it, on the page of
    the runs (also its newer, pulpito-ng, form) or the archive."""
    return re.compile(rf'(?:{_host(places.pulpito(), True)}/(?:#?/?runs/)?|'
                      rf'{_host(places.archive())}/|/a/)'
                      r'([\w.:%+-]+?-\d{4}-\d\d-\d\d_[\w.:%+-]+)(?:/(\d{4,8})\b)?')


# A line of an issue that names a job that passed, which is no hit.
PASSED = re.compile(r'\bpass(?:ed|es)?\b|\bgreen\b|\bsucceed', re.I)
# The day in a testing branch's name: wip-yuri16-testing-20261203.213558-main, or, as
# they were named before, wip-bharath2-testing-2026-06-05-1542.
BRANCH_DAY = re.compile(r'-testing-(\d{4})-?(\d\d)-?(\d\d)\b')
# The wiki: a section's heading, which names a QA tracker, or one run; any other
# heading; a line that lists a failure, the issue it names, and the jobs before it.


def _host(url, ng=False):
    """url's address without its scheme, as a regex; with ng, the host also as its -ng form
    (pulpito-ng.ceph.com) names it."""
    found = re.escape(places.bare(url))
    return re.sub(r'^(\w+)', r'\1(?:-ng)?', found) if ng else found


def section():
    return re.compile(rf'h3\.\s*(?:"[^"]*":)?https?://{_host(places.tracker())}/issues/(\d+)')


def run_section():
    return re.compile(rf'h3\.\s*https?://{_host(places.pulpito(), True)}/(?:runs/)?'
                      r'([\w.:%-]+?)/?\s*$')


HEADING = re.compile(r'h[1-3]\.\s')
ITEM = re.compile(r'^(?:[#*-]+\s|\d+[.)]\s|\[)')


def issue_link():
    host = re.sub(r'^(tracker)', r'\1(?:-origin)?', _host(places.tracker()))
    return re.compile(rf'https?://{host}/issues/(\d+)|\{{\{{issue\((\d+)\)\}}\}}')
JOB = re.compile(r'(?<![#/])\b(\d{5,7})\b')


# Which batch a run is of.

def base_of(branch):
    """The branch of BRANCHES that branch was made from: the one it names, or main."""
    for base in BRANCHES:
        if branch == base or branch.endswith(f'-{base}') or f'-{base}-' in branch or \
                branch.startswith(f'{base}-'):
            return base
    return 'main'


def batch_of(run):
    """(name, base, suite, day) of the batch a run, by its name, is of; None if it is of
    none, as someone's run of their own branch, which shows only that they reproduced
    it."""
    m = RUN.match(run or '')
    if not m:
        return None
    day, suite, branch = m.groups()
    base, suite = base_of(branch), suite.split(':')[0]
    if '-testing' in branch:
        return branch, base, suite, branch_day(branch) or day
    if branch in BRANCHES or branch == f'{base}-release':
        return f'{branch} {day}', base, suite, day
    return None


def branch_day(branch):
    """The day a testing branch's name says it was made, or ''."""
    m = BRANCH_DAY.search(branch)
    return '-'.join(m.groups()) if m else ''


class Batches:
    """The batches known of, as what says where issues hit is read."""

    def __init__(self):
        self.all = {}

    def get(self, name, base, suite, day):
        return self.all.setdefault((name, suite), {
            'name': name, 'base': base, 'suite': suite, 'day': day, 'qa': None,
            'reviewed': False, 'issues': {}})

    def run(self, run):
        """The batch run is of, or None."""
        found = batch_of(run)
        return self.get(*found) if found else None

    def listed(self, since):
        """[batch] from since on, the oldest first, as JSON has them."""
        return sorted((dict(b, issues={str(n): sorted(jobs) for n, jobs in
                                       sorted(b['issues'].items())})
                       for b in self.all.values() if b['day'] >= since),
                      key=lambda b: (b['day'], b['name'], b['suite']))


def hit(batch, issue, jobs=()):
    batch['issues'].setdefault(int(issue), set()).update(jobs)


# What says where issues hit.

def sections(text):
    """[(the QA tracker, or the run, a section of a wiki page is of, {issue: {jobs}})]:
    in each section, each line that lists a failure is of the first issue it names,
    with the jobs it names before it."""
    out, found = [], None
    for line in text.splitlines():
        line = line.strip()
        heading = section().match(line) or run_section().match(line)
        if heading:
            found = {}
            out.append((urllib.parse.unquote(heading.group(1)), found))
            continue
        if HEADING.match(line):
            found = None
        if found is None or not ITEM.match(line):
            continue
        m = issue_link().search(line)
        if m and (m.group(1) or m.group(2)) != out[-1][0]:
            found.setdefault(int(m.group(1) or m.group(2)), set()).update(
                JOB.findall(line[:m.start()]))
    return out


def links(issue):
    """{(run, job or '')} of the runs that the description and comments of issue, as the
    tracker gives it with its history, link to as examples of it."""
    out = set()
    for text in [issue.get('description') or ''] + [j.get('notes') or ''
                                                    for j in issue.get('journals', [])]:
        for line in text.splitlines():
            if not PASSED.search(line):
                out |= {(urllib.parse.unquote(run), job or '') for run, job in link().findall(line)}
    return out


def listed(tracker, numbers):
    """{number: the issue as a list of the tracker's has it} of the issues numbers."""
    out, numbers = {}, sorted({int(n) for n in numbers})
    for at in range(0, len(numbers), PAGE):
        some = numbers[at:at + PAGE]
        found = tracker.get('issues.json', issue_id=','.join(map(str, some)), status_id='*',
                            limit=PAGE)
        out.update({i['id']: i for i in found.get('issues', [])})
    return out


def _field(issue, name):
    value = next((f.get('value') for f in issue.get('custom_fields', [])
                  if f.get('name') == name), None)
    return ' '.join(map(str, value)) if isinstance(value, list) else str(value or '')


def read_wiki(tracker, batches, since, project='rados', suite='rados'):
    """Add to batches those that the project's wiki says were reviewed since the day
    since, with the issues that hit them. tracker has a key. [why what could not be
    read was not]."""
    pages, notes = {}, []
    for base in BRANCHES:
        try:
            text = tracker.get(f'projects/{project}/wiki/{base.upper()}.json')['wiki_page']['text']
            pages[base] = sections(text)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                return [f'the RADOS wiki of reviewed runs was not read: the tracker refused '
                        f'your key (HTTP {e.code})']
            if e.code != 404:
                notes.append(f'the wiki\'s {base} page was not read: HTTP {e.code}')
        except (OSError, ValueError, KeyError, TypeError) as e:
            notes.append(f'the wiki\'s {base} page was not read: {type(e).__name__}')
    qa = listed(tracker, [w for found in pages.values() for w, _ in found if w.isdigit()])
    for base, found in pages.items():
        met = set()
        for where, issues in found:
            # A page has its newest section first. A QA tracker whose batch was built again
            # names its last build alone, so a section of it further down is of a build
            # whose day nothing says, and is left out.
            if where in met:
                continue
            met.add(where)
            if where.isdigit():
                named = qa.get(int(where))
                if not named:
                    continue
                branches = re.findall(r'[\w.-]*-[\w.-]+', _field(named, 'QA Runs'))
                branch = max(branches, key=branch_day, default=f'QA {where}')
                day = branch_day(branch) or (named.get('created_on') or '')[:10]
                if day < since:
                    continue
                batch = batches.get(branch, base, suite, day)
                batch.update(base=base, qa=int(where), reviewed=True)
            else:
                batch = batches.run(where)
                if not batch or batch['day'] < since:
                    continue
                batch['reviewed'] = True
            for issue, jobs in issues.items():
                hit(batch, issue, jobs)
    return notes


# What is said of each issue.

def about(issue):
    """What the hitters keep of issue, as the tracker gives it."""
    relations = issue.get('relations', [])
    n, status = issue['id'], (issue.get('status') or {}).get('name', '')
    kind = (issue.get('tracker') or {}).get('name', '')
    original = None
    if status == 'Duplicate':
        original = next((r['issue_to_id'] for r in relations
                         if r.get('relation_type') == 'duplicates' and r.get('issue_id') == n), None)
    elif kind == 'Backport':
        original = next((r['issue_id'] for r in relations
                         if r.get('relation_type') == 'copied_to' and
                         r.get('issue_to_id') == n), None)
    return {'subject': ' '.join((issue.get('subject') or '').split()), 'status': status,
            'kind': kind, 'closed': (issue.get('closed_on') or '')[:10],
            'project': (issue.get('project') or {}).get('name', ''),
            'priority': (issue.get('priority') or {}).get('name', ''),
            'assigned': (issue.get('assigned_to') or {}).get('name', ''),
            'original': original, 'prs': snapshot.pr_numbers(issue),
            'asked': re.findall(r'[a-z]+', _field(issue, 'Backport').lower()),
            'copies': [r['issue_to_id'] for r in relations
                       if r.get('relation_type') == 'copied_to' and r.get('issue_id') == n]}


class Issues:
    """The tracker's issues, each read whole once, and kept in directory until it is
    updated; those of raws are read already."""

    def __init__(self, tracker, directory=None, raws=()):
        self.tracker, self.directory = tracker, directory
        self.read = {i['id']: i for i in raws if isinstance(i.get('id'), int)}

    def _path(self, n):
        return os.path.join(self.directory, f'{n}.json') if self.directory else None

    def _one(self, n, updated):
        path = self._path(n)
        if path and os.path.exists(path):
            try:
                with open(path) as f:
                    issue = json.load(f)
                if issue.get('updated_on') == updated:
                    return issue
            except ValueError:
                pass
        issue = self.tracker.issue(n)
        if path:
            os.makedirs(self.directory, exist_ok=True)
            with open(path, 'w') as f:
                json.dump(issue, f)
        return issue

    def get(self, numbers):
        """{number: issue} of those of numbers that could be read, several at once."""
        wanted = sorted({n for n in numbers if n not in self.read})
        known = listed(self.tracker, wanted) if wanted else {}

        def one(n):
            try:
                return self._one(n, known[n].get('updated_on')) if n in known else None
            except (OSError, ValueError, KeyError):
                return known[n]
        with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
            self.read.update({n: i for n, i in zip(wanted, pool.map(one, wanted)) if i})
        return {n: self.read[n] for n in numbers if n in self.read}


def _stands_for(n, issues):
    """The issue that n's hits are of: its original, if it duplicates or backports one,
    and that one's."""
    met = set()
    while n not in met and n in issues and issues[n]['original']:
        met.add(n)
        n = issues[n]['original']
    return n


def read(tracker, github, since=None, today=None, qa_library=None, directory=None, raws=(),
         key=None, suite='rados', most=2 * TOP, say=None):
    """The hitters' data, of the batches since the day since: {'made', 'since', 'until',
    'notes': [what could not be read, and why], 'batches': [{'name', 'base', 'suite',
    'day', 'qa', 'reviewed', 'issues': {issue: [job]}}], 'issues': {issue: what about()
    says, and 'fixes': {PR: ...}, 'backports': {release: ...}}}.

    tracker is read, with the person's key for the wiki; qa_library is qa_triage's
    library, directory where the issues read are kept, and raws issues read already (a
    scrub's, whole). The PRs of the first most issues of suite are read from GitHub."""
    say = say or (lambda line: None)
    today = today or datetime.date.today()
    since = since or (today - datetime.timedelta(days=DAYS)).isoformat()
    batches, notes = Batches(), []
    if key:
        say('Reading the RADOS wiki of reviewed runs ...')
        signed = tracker.with_key(key) if hasattr(tracker, 'with_key') else tracker
        notes += read_wiki(signed, batches, since)
    else:
        notes.append('the RADOS wiki of reviewed runs was not read, as it needs your tracker '
                     'key: the batches are only those that comments and qa_triage name')
    for issue, seen in (sightings.index(qa_library) if qa_library else {}).items():
        for when, job, _ in seen:
            batch = batches.run(job.rpartition('/')[0]) if when[:10] >= since else None
            if batch:
                hit(batch, issue, [job.rpartition('/')[2]])
    whole = Issues(tracker, directory, raws)
    candidates = {n for b in batches.all.values() if b['day'] >= since for n in b['issues']}
    say(f'Reading {len(candidates)} issues seen in {len(batches.all)} QA batches ...')
    whole.get(candidates)
    # A duplicate's original, and what that duplicates, are issues to say something of.
    issues = {n: about(i) for n, i in whole.read.items()}
    for _ in range(3):
        more = {i['original'] for i in issues.values() if i['original']} - set(issues)
        if not more:
            break
        issues.update({n: about(i) for n, i in whole.get(more).items()})
    for n, issue in sorted(whole.read.items()):
        for run, job in links(issue):
            batch = batches.run(run)
            if batch:
                hit(batch, n, [job] if job else [])
    for batch in batches.all.values():
        for n in list(batch['issues']):
            to = _stands_for(n, issues)
            if to != n:
                hit(batch, to, batch['issues'].pop(n))
    found = {'made': today.isoformat(), 'since': since, 'until': today.isoformat(),
             'notes': notes, 'batches': batches.listed(since)}
    seen = {int(n) for b in found['batches'] for n in b['issues']}
    copies = listed(tracker, {c for n in seen & set(issues) for c in issues[n]['copies']})
    found['issues'] = {}
    for n in sorted(seen & set(issues)):
        kept = {k: v for k, v in issues[n].items() if k not in ('original', 'copies')}
        kept['backports'] = {}
        for c in issues[n]['copies']:
            copy = copies.get(c) or {}
            release = _field(copy, 'Release').lower() or \
                copy.get('subject', '').partition(':')[0].strip().lower()
            if release in BRANCHES:
                kept['backports'][release] = {
                    'issue': c, 'status': (copy.get('status') or {}).get('name', '')}
        found['issues'][str(n)] = kept
    for h in rank(found, suite=suite)[:most]:
        kept = found['issues'].get(str(h.issue))
        if not kept:
            continue
        kept['fixes'] = {}
        for pr in kept['prs']:
            try:
                got = github.pull(pr)
                kept['fixes'][str(pr)] = {k: got.get(k, '') for k in
                                          ('title', 'state', 'draft', 'base', 'merged', 'author')}
            except Exception as e:  # noqa: BLE001 - a PR that cannot be read is said so
                kept['fixes'][str(pr)] = {'error': f'{type(e).__name__}'}
    return found


def save(found, directory):
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, FILE)
    with open(path + '.new', 'w') as f:
        json.dump(found, f, indent=1)
    os.replace(path + '.new', path)
    return path


def load(directory):
    """The data kept in directory, or None."""
    try:
        with open(os.path.join(directory, FILE)) as f:
            found = json.load(f)
        return found if isinstance(found, dict) and 'batches' in found else None
    except (OSError, ValueError):
        return None


# What the data says.

@dataclass
class Hitter:
    issue: int
    # The batches it hit, and of how many, of those that count; and in all, and by the
    # branch they were made from, as {base: (hit, of)}, and of the last fortnight and
    # the one before it.
    hits: int = 0
    of: int = 0
    branches: dict = field(default_factory=dict)
    fortnight: tuple = (0, 0)
    before: tuple = (0, 0)
    # How many more it hit that do not count, as the wiki has no review of them.
    besides: int = 0
    jobs: int = 0
    first: str = ''
    last: str = ''
    about: dict = field(default_factory=dict)

    @property
    def rate(self):
        return self.hits / self.of if self.of else 0

    def name(self):
        return f'{snapshot.label(self.issue)} {self.about.get("subject", "")}'.strip()


def of_suite(batches, suite):
    return [b for b in batches if not suite or suite == 'all' or b['suite'] == suite]


def counted(batches):
    """Those of batches that rates are of: those the wiki says were reviewed, whose
    every failure is known, or, of a branch with none, all of them."""
    reviewed = {b['base'] for b in batches if b['reviewed']}
    return [b for b in batches if b['reviewed'] or b['base'] not in reviewed]


def rank(found, branch=None, suite='rados'):
    """[Hitter] of the issues that hit the batches in found, of branch, if given, and
    suite, those that hit the most of them first."""
    batches = [b for b in of_suite(found['batches'], suite) if not branch or b['base'] == branch]
    counts = counted(batches)
    start = (datetime.date.fromisoformat(found['until']) -
             datetime.timedelta(days=FORTNIGHT)).isoformat()
    earlier = (datetime.date.fromisoformat(found['until']) -
               datetime.timedelta(days=2 * FORTNIGHT)).isoformat()
    of = collections.Counter(b['base'] for b in counts)
    lately = [b for b in counts if b['day'] > start]
    # Nothing is known of the days before since.
    before = [b for b in counts if earlier < b['day'] <= start] \
        if found['since'] <= earlier else []
    out = []
    for n in sorted({n for b in counts for n in b['issues']}, key=int):
        mine = [b for b in counts if n in b['issues']]
        by = collections.Counter(b['base'] for b in mine)
        days = [b['day'] for b in batches if n in b['issues']]
        out.append(Hitter(
            int(n), len(mine), len(counts), {base: (by[base], of[base]) for base in BRANCHES
                                             if of[base]},
            (sum(n in b['issues'] for b in lately), len(lately)),
            (sum(n in b['issues'] for b in before), len(before)),
            sum(n in b['issues'] for b in batches) - len(mine),
            len({job for b in batches for job in b['issues'].get(n, ())}),
            min(days), max(days), found['issues'].get(n, {})))
    return sorted(out, key=lambda h: (-h.rate, -h.jobs, tuple(-ord(c) for c in h.last), h.issue))


def trend(h):
    """How often it hit this fortnight against the one before, in words; '' if there
    were no batches in one of them."""
    (a, b), (c, d) = h.fortnight, h.before
    if not b or not d:
        return ''
    change = a / b - c / d
    word = 'gone' if not a else 'new' if not c else 'up' if change > 0.1 else \
        'down' if change < -0.1 else 'steady'
    return f'{word}: {a} of {b} this fortnight, {c} of {d} the one before'


def fixed(h):
    """(how, day) if its fix is in main: a PR of its that merged there, with none of
    them still open, or the tracker's status, which says no day; None if it is not."""
    prs = [(n, pr) for n, pr in h.about.get('fixes', {}).items()
           if pr.get('base', 'main') == 'main']
    if any(pr.get('state') == 'open' for _, pr in prs):
        return None
    merged = sorted((pr['merged'][:10], n) for n, pr in prs if pr.get('merged'))
    if merged:
        day, n = merged[-1]
        return f'PR {n} merged {day}', day
    status = h.about.get('status')
    if status and status == profile.current.status('resolved'):
        day = h.about.get('closed') or ''
        return f'it is {status}' + (f' since {day}' if day else ''), day
    if status and status in (profile.current.status('backport'), BACKPORTING):
        return f'it is {status}', ''
    return None


def backports(h, found, suite='rados'):
    """Lines that say where the branches it hits differ: a fix in main that a stable
    branch it still fails lacks, and which backport is missing; a fix that did not
    hold on main; or an issue main no longer has."""
    batches = counted(of_suite(found['batches'], suite))
    n, out = str(h.issue), []
    last = {}
    for b in batches:
        if n in b['issues']:
            last[b['base']] = max(b['day'], last.get(b['base'], ''))
    done = fixed(h)
    stable = [base for base in BRANCHES if base in last and base != 'main']
    for base in stable if done else ():
        how, day = done
        if last[base] < day:
            continue
        kept = h.about.get('backports', {}).get(base)
        if kept:
            says = f'its backport to {base}, #{kept["issue"]}, is {kept["status"] or "made"}'
        elif base in h.about.get('asked', ()):
            says = f'its backport to {base} is asked for, but no issue of it is made'
        else:
            says = f'no backport to {base} is asked for'
        out.append(f'Fixed on main ({how}), but still fails {base}, last {last[base]}: {says}')
    if done and done[1] and last.get('main', '') > done[1]:
        out.append(f'Seen on main on {last["main"]}, after its fix ({done[0]})')
    on_main, of_main = h.branches.get('main', (0, 0))
    worse = [base for base in stable if h.branches[base][0] >= h.branches[base][1] / 2]
    if not done and worse and of_main >= 3 and 5 * on_main <= of_main:
        out.append('Still fails ' + ' and '.join(
            f'{base} ({h.branches[base][0]} of {h.branches[base][1]} batches)' for base in worse) +
            f', but {"hardly" if on_main else "not"} main ({on_main} of {of_main})')
    return out


def fix(h):
    """Its fix PRs, in words."""
    said = []
    for n in h.about.get('prs', ()):
        pr = h.about.get('fixes', {}).get(str(n), {})
        state = 'draft' if pr.get('draft') and pr.get('state') == 'open' else pr.get('state', '')
        when = f' {pr["merged"][:10]}' if pr.get('merged') else ''
        base = f', to {pr["base"]}' if pr.get('base') not in (None, '', 'main') else ''
        said.append(f'PR {n}' + (f' ({state}{when}{base})' if state else ''))
    return ', '.join(said) or 'no fix PR named'


def says(h):
    """How often it hit, as a line."""
    many = len(h.branches) > 1
    return (f'{h.hits} of {h.of} batches ({round(100 * h.rate)}%)' +
            (': ' + ', '.join(f'{base} {a}/{b}' for base, (a, b) in h.branches.items())
             if many else f' of {next(iter(h.branches), "main")}') +
            (f'; and {h.besides} not reviewed yet' if h.besides else ''))


def lines(h, found, suite='rados'):
    """What is known of one hitter, as lines after its name."""
    out = [says(h)]
    if trend(h):
        out.append(trend(h)[0].upper() + trend(h)[1:])
    out.append(f'{h.jobs or "No"} job{"" if h.jobs == 1 else "s"} named; first seen {h.first}, '
               f'last {h.last}')
    if h.about:
        out.append(f'{h.about.get("project") or "?"}, {h.about.get("status") or "?"}, '
                   f'{h.about.get("assigned") or "nobody"}; {fix(h)}')
    else:
        out.append('The tracker did not say what it is.')
    return out + backports(h, found, suite)


def heading(found, branch=None, suite='rados'):
    """What the batches are, as a line."""
    batches = counted([b for b in of_suite(found['batches'], suite)
                       if not branch or b['base'] == branch])
    of = collections.Counter(b['base'] for b in batches)
    said = ', '.join(f'{base} {of[base]}' for base in BRANCHES if of[base])
    return (f'{len(batches)} QA batch{"" if len(batches) == 1 else "es"}' +
            (f' of {suite}' if suite and suite != 'all' else '') +
            f' from {found["since"]} to {found["until"]}' + (f' ({said})' if said else ''))


def report(found, branch=None, suite='rados', most=TOP):
    """The hitters, as lines: for bug_scrub hitters, and run."""
    hitters = rank(found, branch, suite)
    out = [f'The issues that fail the most QA batches: {heading(found, branch, suite)}']
    for n, h in enumerate(hitters[:most], 1):
        out += ['', f'{n:3}  {h.name()[:110]}'] + [f'     {line}' for line in
                                                   lines(h, found, suite)]
    if not hitters:
        out.append('None was seen.')
    if len(hitters) > most:
        out += ['', f'{len(hitters) - most} more hit at least one.']
    return out + ([''] + [f'Note: {note}.' for note in found['notes']] if found['notes'] else [])
