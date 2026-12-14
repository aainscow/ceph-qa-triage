"""The release review: which failures of a run of a release's own branch a person
must review before the release, as they may be regressions; and which are known
problems seen in many runs before, which need no one.

The run is triaged as any run is, and compared with the last release's own runs
(baseline.last_release), or with the runs a person names. Then the judge is asked,
for each group of jobs that failed the same way, whether it is a known problem seen
in many runs before this one, and how sure it is. An AI's own word for how sure it
is says little, so a group needs no person only if all of these hold:

- the judge says it is a known problem, and is highly sure;
- every line it quotes is in the job's logs, and a job of the run that passed does
  not log them all too;
- the tree, the records or the memory placed it in the same problem by themselves:
  the judge is not told what they decided (blind), so that it cannot simply agree;
- the tool's track record for that problem, where people answered its jobs, is
  good (RIGHT);
- the problem was seen in at least MANY runs before this one, by people's answers or
  the tool's triage of other runs, and in one of them from before the runs compared
  with ended; or those runs failed this job's test the same way;
- its fix is not in the build: a problem seen after its fix may be the fix failing.

Every other group is for a person, with why: a new problem, one only the judge
places, one the judge is not highly sure of, or one first seen since the runs
compared with. With no judge, every group is.
"""

import datetime
import json
import os
from collections import Counter
from dataclasses import dataclass

from triage_core import places

from . import memory, pack
from .agents import AgentUnusable, each_at_once
from .baseline import scheduled, test_of
from .db import label, link
from .graph import named
from .report import PRECISION, groups

# A known problem has been seen in many runs before when it was placed in at least
# MANY earlier runs; history.txt lists at most LISTED of each problem's.
MANY, LISTED = 3, 8
# The least share of the jobs it placed in a problem that the tool placed rightly, as
# people answered them, for its placement there to count.
RIGHT = 0.9


@dataclass
class Sighting:
    """A run before the reviewed one in which failed jobs were placed in a problem:
    when it was scheduled (None if its name does not say), who placed them, people
    or the tool, and how many jobs."""
    run: str
    when: datetime.datetime
    who: str
    jobs: int


def sightings(memory_dir, results_files, run):
    """{issue: [Sighting]} of the runs scheduled before run, newest first: those
    people answered (the library's memory, memory_dir) and those triaged on this
    computer (results_files, their results.json), one for each run and issue, with
    people's answer where both have one."""
    until = scheduled(run)
    found = {}

    def add(issue, other, who, jobs):
        when = scheduled(other or '')
        if not other or other == run or (until and when and when >= until):
            return
        found.setdefault(str(issue), {}).setdefault(other, Sighting(other, when, who, jobs))

    for issue, runs in memory.sightings(memory_dir).items():
        for other, jobs in runs.items():
            add(issue, other, 'people', jobs)
    for path in results_files:
        try:
            with open(path) as f:
                entries = json.load(f)
        except (OSError, ValueError):
            continue
        placed = Counter((e.get('run'), e.get('problem')) for e in entries
                         if isinstance(e, dict) and e.get('problem') and
                         e.get('verdict') != 'ambiguous')
        for (other, issue), jobs in placed.items():
            add(issue, other, 'the tool', jobs)
    oldest = datetime.datetime.min
    return {issue: sorted(per.values(), key=lambda s: s.when or oldest, reverse=True)
            for issue, per in found.items()}


def seen(found, problem):
    """The Sightings of problem, a record or an issue's id, in found (sightings),
    with those of the issues its record lists under also, one for each run, newest
    first."""
    if problem is None:
        return []
    ids = [problem] if isinstance(problem, str) else [problem.id, *problem.also]
    runs = {}
    for pid in ids:
        for s in found.get(str(pid), []):
            runs.setdefault(s.run, s)
    oldest = datetime.datetime.min
    return sorted(runs.values(), key=lambda s: s.when or oldest, reverse=True)


def before(sighted, until):
    """Those of sighted from before until, a datetime; all of them if until is None."""
    return [s for s in sighted if until is None or (s.when and s.when <= until)]


def day(when):
    return when.date().isoformat() if when else 'an unknown day'


def history_text(problems, found, since, until):
    """history.txt: for each of problems, [(id, title)], the runs before in which
    people or the tool placed failed jobs in it, newest first, and how many of them
    came before since, the runs compared with, which ended at until."""
    lines = ['# For each problem, the earlier runs in which failed jobs were placed in it, '
             'newest first.',
             '# "people" placed them in reviewing the run (the RADOS wiki, the tracker); '
             '"the tool" is',
             '# qa_triage\'s own triage of runs on this computer, which can be wrong.']
    for pid, title in problems:
        sighted = seen(found, pid)
        early = before(sighted, until)
        lines += ['', f'{pid} "{title}": {len(sighted)} earlier runs, {len(early)} of them '
                      f'before {since}' + (':' if sighted else '.')]
        lines += [f'  {day(s.when)}  {s.who:<8}  {s.run} ({s.jobs} '
                  f'{"job" if s.jobs == 1 else "jobs"})' for s in sighted[:LISTED]]
        if len(sighted) > LISTED:
            lines.append(f'  and {len(sighted) - LISTED} more')
    return '\n'.join(lines) + '\n'


def comparison_text(r, whose, passed):
    """comparison.txt: how r's job's test did in the runs compared with, as whose
    names them: the jobs that failed it, and whether the same way, and how many
    passed it (passed)."""
    lines = [f'# How this job\'s test did in {whose}.']
    same = [f'{run}/{jid}' for run, jid, alike in r.baseline if alike]
    other = [f'{run}/{jid}' for run, jid, alike in r.baseline if not alike]
    lines.append(f'Passed it: {passed} times.' if passed else 'Passed it: never.')
    lines.append(f'Failed it the same way: {", ".join(same)}' if same else
                 'Failed it the same way: never.')
    if other:
        lines.append(f'Failed it another way: {", ".join(other)}')
    if not (passed or r.baseline):
        lines.append('They did not run this test.')
    return '\n'.join(lines) + '\n'


def candidates(r, problems):
    """[(id, title)] of the problems the judge is given the history of for r: the
    records of candidates.yaml and the issue the tree, the records or the memory
    placed it in, sorted, so that the order tells nothing of which that was."""
    chosen = {p.id: p.title for p in r.candidates + pack.near(r.finding, problems) +
              pack.similar(r.job, problems)}
    if r.problem:
        chosen[r.problem.id] = r.problem.title
    return sorted(chosen.items())


def track_record(pid):
    """(right, placed) of the jobs people answered that the tool placed in pid; None
    if not known."""
    known = PRECISION.get(str(pid)) or {}
    return (known.get('right', 0), known['placed']) if known.get('placed') else None


def decide(rs, answer, found, since, until, judged=True):
    """(True if no person need review the group of results rs, [why a person must]),
    as the module's docstring says: answer is the judge's (Triage.release_check), found
    the sightings, since what the run is compared with, and until when those runs
    ended; judged is False if no judge was asked."""
    r = rs[0]
    why = []
    if not judged:
        return False, ['no AI was asked (the judge is none)']
    if not answer:
        return False, ['the AI gave no answer' +
                       (f': {r.notes[-1]}' if r.notes else '')]
    said, sure = answer.get('verdict'), answer.get('confidence') or 'not'
    if said == 'new':
        return False, ['the AI says it is new: no known problem fits']
    if said != 'duplicate':
        return False, ['the AI cannot tell what it is']
    theirs = label(named(answer.get('problem')))
    if sure != 'high':
        why.append(f'the AI is only {sure} sure it is {theirs}')
    if not answer.get('quotes_found'):
        why.append('a line the AI quotes is not in the logs')
    elif answer.get('passed_too'):
        why.append('a job of the run that passed logs every line the AI quotes too')
    if not r.problem or r.verdict == 'ambiguous':
        why.append(f'only the AI places it in {theirs}: the tree, the records and the '
                   'memory did not')
        return False, why
    if answer.get('agrees') is not True:
        why.append(f'the AI says {theirs}, but the tree and the records say '
                   f'{r.problem.label}')
    record = track_record(r.problem.id)
    if record and record[0] < RIGHT * record[1]:
        why.append(f'the tool placed jobs in {r.problem.label} rightly only {record[0]} of '
                   f'the {record[1]} times people answered')
    if any(o.verdict == 'seen-after-fix' and not o.uncovered for o in rs):
        why.append('its fix is in this build, yet it failed: the fix may not work')
    same = any(alike for o in rs for *_, alike in o.baseline)
    sighted = seen(found, r.problem)
    if not same:
        if len(sighted) < MANY:
            why.append(f'seen in only {len(sighted)} earlier '
                       f'{"run" if len(sighted) == 1 else "runs"}')
        elif not before(sighted, until):
            why.append(f'first seen after {since}, on {day(sighted[-1].when)}: it may be '
                       f'new since then')
    return not why, why


def judge_groups(triage, results, files, found, since, whose, say, at_once=1):
    """Ask the judge about each group of results (report.groups), at_once at a time,
    and give each result its group's release: the answer, whether a person must
    review it, and why."""
    task = pack.releasing(since, whose)
    every = [rs for _, rs in groups(results, apart=False)]

    def one(rs):
        r = rs[0]
        extra = {'history.txt': history_text(candidates(r, triage.problems), found, since,
                                             triage.base_until),
                 'comparison.txt': comparison_text(
                     r, whose, (triage.base_passes or {}).get(test_of(r.job.description), 0))}
        judging = triage.judging(triage.judge)
        try:
            answer = judging.release_check(rs, files[r.job.id], extra, task)
        except AgentUnusable as e:
            # Every group would fail the same way; the others are not asked (UNUSABLE).
            r.notes.append(str(e))
            answer = None
        finally:
            triage.spent.extend(judging.spent)
        cleared, why = decide(rs, answer, found, since, triage.base_until,
                              judged=bool(triage.judge))
        release = {'answer': answer, 'cleared': cleared, 'why': why,
                   'seen': len(seen(found, r.problem)),
                   'before': len(before(seen(found, r.problem), triage.base_until))}
        for o in rs:
            o.release, o.group = release, o.group or r.job.id
        say(f'{",".join(o.job.id for o in rs)}: ' +
            ('known, seen in many runs before' if cleared else
             'for a person: ' + '; '.join(why)))

    each_at_once(one, every, at_once)
    return every


def headline(rs):
    """What a group is, in a few words: its problem and title, or what it is not."""
    r = rs[0]
    if r.problem and r.verdict != 'ambiguous':
        return f'{r.problem.label} "{r.problem.title}"'
    answer = (r.release or {}).get('answer') or {}
    return {'ambiguous': 'several known problems fit'}.get(
        r.verdict, 'not a known problem') + \
        (f': {answer["summary"]}' if answer.get('summary') else '')


def facts(rs, since):
    """What the comparison and the history say of a group, in a phrase."""
    r = rs[0]
    out = []
    new = [o.job.id for o in rs if o.new_since]
    if new:
        out.append(f'new since {since}' + ('' if len(new) == len(rs) else
                                          f' for {", ".join(new)}'))
    if any(alike for o in rs for *_, alike in o.baseline):
        out.append(f'failed the same way in {since}\'s runs' if since.startswith('v') else
                   f'failed the same way in {since}')
    release = r.release or {}
    if r.problem:
        out.append(f'seen in {release.get("seen", 0)} earlier runs, '
                   f'{release.get("before", 0)} of them before {since}')
    return '; '.join(out)


def lines(run, every, since, link_jobs=False):
    """The review's text: the groups for a person, then the others; with link_jobs,
    in Markdown, with links."""
    def jobs(rs):
        ids = [o.job.id for o in rs]
        if link_jobs:
            ids = [f'[{i}]({places.pulpito()}/{run}/{i}/)' for i in ids]
        return ', '.join(ids)

    def what(rs):
        r = rs[0]
        text = headline(rs)
        if link_jobs and r.problem and r.verdict != 'ambiguous':
            text = f'[{r.problem.label}]({link(r.problem.id)}) "{r.problem.title}"'
        return text

    person = [rs for rs in every if not (rs[0].release or {}).get('cleared')]
    cleared = [rs for rs in every if (rs[0].release or {}).get('cleared')]
    # Those new since the runs compared with first: the likeliest regressions.
    person.sort(key=lambda rs: (not any(o.new_since for o in rs), not rs[0].problem))
    out = []
    if person:
        out += [f'For a person to review: {len(person)} '
                f'{"group" if len(person) == 1 else "groups"} '
                f'({sum(len(rs) for rs in person)} jobs)', '']
        for n, rs in enumerate(person, 1):
            release = rs[0].release or {}
            answer = release.get('answer') or {}
            out.append(f'{n}. {jobs(rs)}: {what(rs)}')
            said = facts(rs, since)
            if said:
                out.append(f'   {said}')
            out.append(f'   Why a person: {"; ".join(release.get("why") or ["not checked"])}')
            if answer.get('doubts'):
                out.append(f'   The AI\'s doubts: {answer["doubts"]}')
        out.append('')
    if cleared:
        out += [f'Known problems seen in many runs before, which need no one: {len(cleared)} '
                f'{"group" if len(cleared) == 1 else "groups"} '
                f'({sum(len(rs) for rs in cleared)} jobs)', '']
        out += [f'- {jobs(rs)}: {what(rs)}; {facts(rs, since)}' for rs in cleared]
        out.append('')
    return out


def verdict_line(every):
    """The review's answer, in one line."""
    person = [rs for rs in every if not (rs[0].release or {}).get('cleared')]
    jobs = sum(len(rs) for rs in every)
    if not every:
        return 'No failed or dead jobs: nothing to review.'
    if not person:
        return (f'No regressions found: all {jobs} failed or dead jobs are known problems '
                'seen in many runs before. This says nothing of the tests that did not run.')
    return (f'{len(person)} of {len(every)} groups of failures '
            f'({sum(len(rs) for rs in person)} of {jobs} jobs) need a person, as they may be '
            'regressions.')


def write(out, run, every, header, since, judge_name):
    """Write the review to out: drafts/release-review.md, for a person, and
    release-review.json; the paths written."""
    os.makedirs(os.path.join(out, 'drafts'), exist_ok=True)
    md = [f'# Release review of {run}', '', f'{places.pulpito()}/{run}/', '', *header,
          verdict_line(every), '',
          f'The AI ({judge_name}) was asked about each group of failures.' if judge_name else
          'No AI was asked, so every failure is left for a person.', '',
          *lines(run, every, since, link_jobs=True),
          'A group needs no one only if the AI is highly sure it is a known problem, every '
          'line it quotes is in the logs, the tree, the records or the memory placed it in '
          f'the same problem without the AI, and it was seen in at least {MANY} runs before '
          f'this one, one of them before {since}.']
    paths = [os.path.join(out, 'drafts', 'release-review.md'),
             os.path.join(out, 'release-review.json')]
    with open(paths[0], 'w') as f:
        f.write('\n'.join(md) + '\n')
    with open(paths[1], 'w') as f:
        json.dump({'run': run, 'compared_with': since, 'judge': judge_name,
                   'verdict': verdict_line(every),
                   'groups': [{
                       'jobs': [o.job.id for o in rs],
                       'problem': rs[0].problem.id if rs[0].problem else None,
                       'verdict': rs[0].verdict,
                       'new_since': [o.job.id for o in rs if o.new_since],
                       'needs_a_person': not (rs[0].release or {}).get('cleared'),
                       'why': (rs[0].release or {}).get('why') or [],
                       'seen_in_runs': (rs[0].release or {}).get('seen', 0),
                       'seen_before': (rs[0].release or {}).get('before', 0),
                       'ai': {k: ((rs[0].release or {}).get('answer') or {}).get(k)
                              for k in ('verdict', 'problem', 'confidence', 'doubts',
                                        'summary', 'quotes_found', 'agrees', 'judge')},
                   } for rs in every]}, f, indent=1)
    return paths
