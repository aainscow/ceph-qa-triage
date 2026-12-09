"""A quick look at a run, from pulpito alone: how many of its jobs passed, failed, died
or are still to run; and for each failed or dead job, what its failure reason and
description say, with no job's logs read.

Each failed job is compared with the base branch's runs near it, as a full triage
does (baseline.compare): whether they failed the same test the same way, another
way, passed it, or did not run it. A record whose match keys (regexes of the job's
description and failure reason) all find it may be the job's known problem; its log
checks are not run, so it is only probable. The jobs are given as results.json gives
them, for runpage to show; the full triage, which reads the logs, is qa_triage run."""

from collections import Counter

from . import baseline
from .fingerprint import template

STATUSES = ('pass', 'fail', 'dead', 'running', 'queued', 'waiting')
NOTE = 'matched by its failure reason alone: the logs were not read'


def statuses(jobs):
    """{status: how many jobs}, in STATUSES' order, then any other status."""
    found = Counter(j.status for j in jobs)
    return {status: found[status] for status in
            [s for s in STATUSES if found[s]] + sorted(set(found) - set(STATUSES))}


def matching(problems, job):
    """The records whose match keys all find job: [records]. A record with none, which
    the tree's facts place, cannot be found without the logs."""
    return [p for p in problems if p.match and
            all(regex.search(getattr(job, key) or '') for key, regex in p.match.items())]


def look(run, problems, list_jobs, list_runs, cache=None):
    """(the run's jobs by status, [results.json entries of its failed and dead jobs],
    the base branch's runs it was compared with)."""
    jobs = list_jobs(run)
    failed = [j for j in jobs if j.status in ('fail', 'dead')]
    near = baseline.runs(run, list_runs)
    base_failed = baseline.failures(near, list_jobs, cache)
    base_passed = baseline.passes(near, list_jobs, cache)
    entries = []
    for job in failed:
        test = baseline.test_of(job.description)
        mine = template(job.reason or '')
        compared = [[r, jid, template(reason or '') == mine]
                    for r, jid, reason in base_failed.get(test, [])]
        found = matching(problems, job)
        notes = []
        same = [f'{r}/{jid}' for r, jid, alike in compared if alike]
        if same:
            notes.append(f'main failed this test the same way: {same[0]}' +
                         (f' and {len(same) - 1} more' if len(same) > 1 else ''))
        elif compared:
            notes.append(f'main also failed this test, another way: '
                         f'{compared[0][0]}/{compared[0][1]}')
        elif base_passed.get(test):
            notes.append(f'main passed this test {base_passed[test]} times')
        elif near:
            notes.append('main did not run this test')
        if len(found) > 1:
            notes.append('several records match: ' + ', '.join(p.label for p in found))
        if found:
            notes.append(NOTE)
        entries.append({
            'run': run, 'job': job.id, 'status': job.status,
            'description': job.description, 'reason': job.reason,
            'verdict': ('probable-duplicate' if len(found) == 1 else
                        'ambiguous' if found else 'new'),
            'problem': found[0].id if len(found) == 1 else None,
            'notes': notes, 'suspects': [], 'blamed': [], 'baseline': compared,
            'main_passed': base_passed.get(test, 0), 'quick': True, 'tree': None})
    return statuses(jobs), entries, near
