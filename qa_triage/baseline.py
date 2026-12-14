"""Whether a job's test fails on the branch the PRs under test were made against:
in the runs of that branch's own suite, near the run's date.

A failure the base branch has too, the same way, is not the doing of the PRs under
test, whatever it is; one it does not have may be. The base branch's runs are
found on pulpito, by the run's suite and the base its testing branch names, and a
job's test is told by its suite's path and the facets that name tests, since the
others are chosen at random for each run.

A run of a release's own branch (umbrella-release) is compared with the last
release instead: with the runs of the same branch that validated it, from before it
was tagged. A failure those runs had too is not new since that release; one of a
test they passed is.
"""

import datetime
import json
import os
import re
import urllib.parse

from triage_core import places

from .fingerprint import template

# A run's name: <who>-<date>_<time>-<suite>-<branch>-<kernel>-<flavor>-<machine>.
RUN = re.compile(r'^.+?-(\d{4}-\d\d-\d\d)_\d\d:\d\d:\d\d-([\w:]+?)-(.+)-[\w]+-[\w]+-(\w+)$')
BASES = ('main', 'umbrella', 'tentacle', 'squid', 'reef')
# The facets that say what a job tests, and not how.
TEST = re.compile(r'\b(?:all|tasks?|workloads?|workunits?|test|tests|thrashers?)/[\w.$-]+')
# The base branch's runs looked at, and how many days either side of the run's.
RUNS, DAYS = 6, 21
# When a run was scheduled, in its name.
WHEN = re.compile(r'-(\d{4}-\d\d-\d\d_\d\d:\d\d:\d\d)-')


def parts(run):
    """(date, suite, branch, machine) of a run's name, or None."""
    m = RUN.match(run)
    if not m:
        return None
    date, suite, rest, machine = m.groups()
    return datetime.date.fromisoformat(date), suite, rest, machine


def base_of(branch):
    """The branch a testing branch was made from: the one its name ends with, or
    main; a branch that is a base is its own, and a release's branch, as
    umbrella-release, is its release's."""
    for base in BASES:
        if branch == base or branch.endswith(f'-{base}') or f'-{base}-' in branch or \
                branch.startswith(f'{base}-'):
            return base
    return 'main'


def scheduled(run):
    """When run was scheduled, from its name; None if its name does not say."""
    m = WHEN.search(run)
    return datetime.datetime.strptime(m.group(1), '%Y-%m-%d_%H:%M:%S') if m else None


def release_branch(branch):
    """The release whose own branch branch is, as umbrella for umbrella-release, whose
    builds become its next version; None for any other branch."""
    return next((base for base in BASES if branch == f'{base}-release'), None)


def last_release(run, list_builds, release_of):
    """For a run of a release's own branch: (the version its build was made after, as
    v21.2.0, and that version's own runs of the suite): the runs of the branch, on the
    same machines, from before the version was tagged, within DAYS of the last of
    them, newest first, at most RUNS. list_builds(page) gives the runs a pulpito page
    lists, each with its build's sha1 (sources.list_builds); release_of(sha1) gives
    (the version a build was made after, when that was tagged, as a datetime in UTC)
    or None. None for a run of any other branch, or one whose build's version cannot
    be told."""
    found = parts(run)
    if not found or not release_branch(found[2]):
        return None
    _, suite, branch, machine = found
    builds = list_builds(f'{places.pulpito()}/?branch={urllib.parse.quote(branch)}'
                         f'&suite={urllib.parse.quote(suite)}')
    sha1 = next((b['sha1'] for b in builds if b['run'] == run), None)
    told = release_of(sha1) if sha1 else None
    if not told:
        return None
    version, tagged = told
    before = []
    for b in builds:
        theirs, when = parts(b['run']), scheduled(b['run'])
        if theirs and theirs[3] == machine and when and when < tagged:
            before.append((when, b['run']))
    before.sort(reverse=True)
    return version, [other for when, other in before
                     if (before[0][0] - when).days <= DAYS][:RUNS]


def test_of(description):
    """What a job tests, from its description: its suite's path and the facets that
    name tests, or the whole description if none does."""
    named = sorted(set(TEST.findall(description)))
    if not named:
        return description
    return description.split('{', 1)[0] + ' ' + ' '.join(named)


def runs(run, list_runs):
    """The base branch's runs of run's suite, on the same machines, newest first,
    within DAYS of run's date: at most RUNS of them."""
    found = parts(run)
    if not found:
        return []
    date, suite, branch, machine = found
    base = base_of(branch)
    listed = list_runs(f'{places.pulpito()}/?branch={urllib.parse.quote(base)}'
                       f'&suite={urllib.parse.quote(suite)}')
    near = []
    for other in listed:
        theirs = parts(other)
        if other != run and theirs and theirs[3] == machine and \
                abs((theirs[0] - date).days) <= DAYS:
            near.append(other)
    return near[:RUNS]


def jobs_of(run, list_jobs, cache=None):
    """[[job id, status, description, failure reason]] of run's jobs, or None if they
    cannot be read; kept in cache, a directory, as a finished run's do not change."""
    path = cache and os.path.join(cache, run.replace(':', '_') + '.json')
    if path and os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    try:
        jobs = [[j.id, j.status, j.description, j.reason] for j in list_jobs(run)]
    except (OSError, ValueError):
        return None
    if path:
        os.makedirs(cache, exist_ok=True)
        with open(path, 'w') as f:
            json.dump(jobs, f)
    return jobs


def failures(runs_, list_jobs, cache=None):
    """{test: [(run, job id, failure reason)]} of the failed and dead jobs of runs;
    a run's jobs are kept in cache (jobs_of)."""
    found = {}
    for run in runs_:
        for jid, status, description, reason in jobs_of(run, list_jobs, cache) or []:
            if status in ('fail', 'dead'):
                found.setdefault(test_of(description), []).append((run, jid, reason))
    return found


def passes(runs_, list_jobs, cache=None):
    """{test: how many of the jobs of runs that ran it passed}; a run's jobs are kept
    in cache (jobs_of)."""
    found = {}
    for run in runs_:
        for _, status, description, _ in jobs_of(run, list_jobs, cache) or []:
            if status == 'pass':
                test = test_of(description)
                found[test] = found.get(test, 0) + 1
    return found


def compare(r, failed, base, passed=None, whose=None):
    """Note on r the base branch's jobs that ran its job's test and failed: the same
    way, if their failure reasons match its; r.baseline is [(run, job, same)]. With
    passed, {test: how many times it passed} (passes), base is the last release, as
    v21.2.0, and its own runs are what r is compared with: whether r's failure is new
    since then (r.new_since); or, with whose, the runs a person named, as whose names
    them, such as "the runs of 2026-11-13"."""
    mine = template(r.job.reason or '')
    r.baseline = [(run, jid, template(reason or '') == mine)
                  for run, jid, reason in failed.get(test_of(r.job.description), [])]
    same = [f'{run}/{jid}' for run, jid, alike in r.baseline if alike]
    if passed is not None:
        since_release(r, same, base, passed.get(test_of(r.job.description), 0), whose)
    elif same:
        r.notes.append(f'{base} failed this test the same way, so the PRs under test did '
                       f'not cause it: {same[0]}' +
                       (f' and {len(same) - 1} more' if len(same) > 1 else ''))
    elif r.baseline:
        run, jid, _ = r.baseline[0]
        r.notes.append(f'{base} also failed this test, but in a different way: {run}/{jid}')


def since_release(r, same, version, passed, whose=None):
    """Note on r whether its failure is new since the last release, version, whose own
    runs failed its test the same way (same, ['run/job']), or another way
    (r.baseline), or passed it passed times; or, with whose, since the runs it names."""
    if whose:
        since_runs(r, same, passed, whose)
        return
    if same:
        r.notes.append(f"{version}'s own runs failed this test the same way, so it is not "
                       f'new since {version}: {same[0]}' +
                       (f' and {len(same) - 1} more' if len(same) > 1 else ''))
    elif r.baseline:
        run, jid, _ = r.baseline[0]
        r.notes.append(f"{version}'s own runs also failed this test, but in a different way: "
                       f'{run}/{jid}')
    elif passed:
        r.new_since = version
        r.notes.append(f'new since {version}: its own runs passed this test '
                       f'{"once" if passed == 1 else f"{passed} times"}')
    else:
        r.notes.append(f"{version}'s own runs did not run this test, so whether it is new "
                       'since then is not known')


def since_runs(r, same, passed, whose):
    """since_release's notes, for runs a person named to compare r with, as whose
    names them."""
    if same:
        r.notes.append(f'{whose} failed this test the same way, so it is not new since '
                       f'them: {same[0]}' +
                       (f' and {len(same) - 1} more' if len(same) > 1 else ''))
    elif r.baseline:
        run, jid, _ = r.baseline[0]
        r.notes.append(f'{whose} also failed this test, but in a different way: {run}/{jid}')
    elif passed:
        r.new_since = whose
        r.notes.append(f'new since {whose}: they passed this test '
                       f'{"once" if passed == 1 else f"{passed} times"}')
    else:
        r.notes.append(f'{whose} did not run this test, so whether it is new since them '
                       'is not known')


def named_runs(runs_):
    """What to call runs a person named, by their days: the runs of 2026-11-13, or of
    2026-11-12 to 2026-11-13."""
    days = sorted({d.date().isoformat() for d in map(scheduled, runs_) if d})
    if not days:
        return 'the runs named with --since'
    return f'the runs of {days[0]}' + (f' to {days[-1]}' if len(days) > 1 else '')
