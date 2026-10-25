"""The decision graph that triages one failed job.

    prefilter --(no record's match keys fit)------> agent
        |
     confirm --(no record's checks all pass)------> agent
        |------(several records' checks pass)-----> ambiguous
        |
    fix-check --(the fix is in this build, or is a PR under test)--> seen-after-fix
        |
     duplicate

    agent --(no judge, or the judge says new/unsure)--> new
        |
    verify-quotes --(a quote is not in the evidence)--> new
        |
    fix-check --> probable-duplicate (or seen-after-fix)

Escalated verdicts (ambiguous, seen-after-fix, new) need a human or a stronger
agent; the others are duplicates of a known problem.
"""

import os
from dataclasses import dataclass, field

import yaml

from . import pack
from .agents import JudgeError
from .checkout import SHA1, CheckoutError, fetch
from .fixcheck import VERSION, applies, fix_in_build, parse_version, pr_number
from .sources import Job

VERDICTS = {
    'duplicate': 'a known problem: all of its record\'s checks matched',
    'probable-duplicate': 'a known problem according to the judge, whose quoted '
                          'evidence was verified',
    'seen-after-fix': 'a known problem whose fix is already in this build, or is '
                      'one of the PRs under test',
    'ambiguous': 'the checks of more than one record matched',
    'new': 'no known problem matched',
}
ESCALATED = ('seen-after-fix', 'ambiguous', 'new')


@dataclass
class Result:
    job: Job
    verdict: str = ''
    problem: object = None
    path: list = field(default_factory=list)
    # (problem id, 'confirm' | 'deep' | 'exclude', Check, [Hit])
    checks: list = field(default_factory=list)
    candidates: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    agent: dict = None
    workdir: str = ''
    # The job whose evidence the judge saw, for jobs with the same failure reason.
    group: str = ''

    @property
    def escalated(self):
        return self.verdict in ESCALATED


class Triage:
    def __init__(self, problems, judge=None, deep=False, git_dir=None, workdir='.',
                 batch_prs=()):
        self.problems = problems
        # The numbers of the PRs the run tests, from its QA tracker.
        self.batch_prs = set(batch_prs)
        self.judge = judge
        self.deep = deep
        self.git_dir = git_dir
        self.workdir = workdir

    def run(self, job, files):
        return self.resume(Result(job), files, 'prefilter')

    def resume(self, r, files, node):
        self.files = files
        while node:
            r.path.append(node)
            node = getattr(self, node.replace('-', '_'))(r)
        return r

    def judge_group(self, group, files):
        """Judge the first of several unplaced jobs with the same failure
        reason, and give the others the same verdict."""
        first = group[0]
        first.path.pop()
        self.resume(first, files, 'agent')
        for r in group:
            r.group = first.job.id
        for r in group[1:]:
            r.verdict, r.problem, r.agent = first.verdict, first.problem, first.agent
            r.workdir = first.workdir
            r.path.append(f'same-as-{first.job.id}')
            r.notes.append(f'same failure reason as {first.job.id}, which was judged')

    def prefilter(self, r):
        r.candidates = [p for p in self.problems if p.prefilter(r.job)]
        return 'confirm' if r.candidates else 'agent'

    def confirm(self, r):
        confirmed = [p for p in r.candidates if self._checks_pass(r, p)]
        if len(confirmed) > 1:
            r.verdict = 'ambiguous'
            r.notes.append('matched ' + ', '.join(p.id for p in confirmed))
            return None
        if confirmed:
            r.problem = confirmed[0]
            r.verdict = 'duplicate'
            return 'fix-check'
        return 'agent'

    def _checks_pass(self, r, p):
        checks = [('confirm', c) for c in p.confirm]
        if self.deep:
            checks += [('deep', c) for c in p.deep]
        for kind, check in checks:
            hits = self.files.search(check.file, check.pattern)
            r.checks.append((p.id, kind, check, hits))
            if not hits:
                return False
        for check in p.exclude:
            hits = self.files.search(check.file, check.pattern)
            r.checks.append((p.id, 'exclude', check, hits))
            if hits:
                return False
        return True

    def fix_check(self, r):
        fixes = r.problem.fixes
        for fix in fixes:
            if pr_number(fix.pr) in self.batch_prs:
                r.verdict = 'seen-after-fix'
                r.notes.append(f'the fix {fix.pr} is one of the PRs under test')
                return None
        if not any(f.fixed_in for f in fixes):
            return None
        config = yaml.safe_load(self.files.text('orig.config.yaml')) or {}
        branch = config.get('branch', '')
        found = self.files.search('teuthology.log', VERSION, max_hits=1)
        build, what = parse_version(found[0].text) if found else None, 'this build'
        suite = str(config.get('suite_sha1') or '')
        if r.problem.kind == 'test' and SHA1.fullmatch(suite) and \
                not (build and suite.startswith(build[2])):
            # A test's fix is in qa/, which the job ran from its suite's commit, not
            # from the build's.
            build, what = (None, None, suite), 'the qa suite this job ran'
            if self.git_dir:
                try:
                    fetch(self.git_dir, suite, str(config.get('suite_repo') or ''),
                          say=lambda line: None)
                except CheckoutError:
                    pass
        for fix in fixes:
            if not fix.fixed_in:
                continue
            if not applies(fix, branch):
                r.notes.append(f'{fix.pr} is on {fix.branch}, not on {branch}')
                continue
            inside = fix_in_build(fix, build, self.git_dir)
            if inside:
                r.verdict = 'seen-after-fix'
                r.notes.append(f'the fix {fix.pr} ({fix.fixed_in}) is in {what}')
                return None
            r.notes.append(f'the fix {fix.pr} is not in {what}' if inside is False else
                           f'could not tell whether the fix {fix.pr} is in {what}')
        return None

    def agent(self, r):
        if not self.judge:
            r.verdict = 'new'
            return None
        r.workdir = os.path.join(self.workdir, r.job.id)
        prompts = pack.build(r.workdir, self.files, r, self.problems)
        try:
            r.agent = self.judge(r.workdir, prompts)
        except JudgeError as e:
            r.notes.append(str(e))
            r.verdict = 'new'
            return None
        return 'verify-quotes'

    def verify_quotes(self, r):
        v = r.agent
        r.verdict = 'new'
        if v.get('verdict') != 'duplicate':
            return None
        problem = next((p for p in self.problems if p.id == str(v.get('problem'))), None)
        if not problem:
            r.notes.append(f'the judge named an unknown problem {v.get("problem")}')
            return None
        quotes = v.get('evidence') or []
        missing = [q for q in quotes if not pack.quote_found(r.workdir, q)]
        if not quotes or missing:
            r.notes.append(f'the judge said {problem.id}, but {len(missing)} of '
                           f'{len(quotes)} quotes were not found in the evidence')
            return None
        r.problem = problem
        r.verdict = 'probable-duplicate'
        return 'fix-check'


def placed(r):
    """The id of the problem a result names: None if none, 'ambiguous' if several."""
    if r.verdict == 'ambiguous':
        return 'ambiguous'
    return r.problem.id if r.problem else None


def describe(r):
    return f'{r.verdict}{" " + r.problem.id if r.problem else ""} ({" -> ".join(r.path)})'


def misses(p, r):
    """Why record p did not place r.job: its match keys that do not fit the job,
    and its checks that found a line they should not have, or none."""
    lines = []
    for name, regex in p.match.items():
        value = getattr(r.job, name)
        if not regex.search(value):
            lines.append(f'match {name} /{regex.pattern}/ does not fit "{value[:200]}"'
                         if value else
                         f'match {name} /{regex.pattern}/: the job has no {name}; its '
                         f'description is "{r.job.description[:200]}"')
    for pid, kind, check, hits in r.checks:
        if pid == p.id and bool(hits) == (kind == 'exclude'):
            lines.append(f'{kind} {check}: {"found" if hits else "not found"}')
    return lines
