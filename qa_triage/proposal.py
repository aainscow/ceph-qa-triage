"""The marks people give failed jobs on serve's pages (marks.py), as changes to the
library: each mark settles its jobs in labels/, as qa_triage settle does, and is
committed at once, on a branch of its own in a worktree of the library's repository,
which starts from its remote's main branch. Nothing is pushed until a person asks
(push): then the branch is pushed, to the repository or else to the person's fork of
it on GitHub, and proposed as a pull request; the next mark starts a new branch.

The checkout the library is read from is left as it is: its branch, and any change
in it not committed, are the person's."""

import datetime
import getpass
import json
import os
import re
import subprocess

import yaml

from . import marks, share

NUMBER = re.compile(r'/(issues|pull)/(\d+)')


def _git(directory, *args, check=True):
    p = subprocess.run(['git', '-C', directory, *args], capture_output=True, text=True,
                       timeout=300)
    if check and p.returncode:
        raise RuntimeError(f'git {" ".join(args)}: {(p.stderr or p.stdout).strip()}')
    return p.stdout.strip()


def problem_of(mark, problems):
    """The record a known problem's mark names by its links: one whose id, or an id it
    lists under also, is a linked tracker issue's number, or PR and a linked PR's.
    None if no record has it, as a mark of a new problem or a regression is."""
    if mark.get('what') != 'known':
        return None
    ids = {}
    for p in problems:
        for i in (p.id, *map(str, p.also)):
            ids.setdefault(str(i), p.id)
    for link in mark.get('links') or []:
        found = NUMBER.search(link['url'])
        if not found:
            continue
        key = found.group(2) if found.group(1) == 'issues' else f'PR{found.group(2)}'
        if key in ids:
            return key
    return None


def pr_of(mark):
    """The number of the PR a regression's mark names: its first PR link's."""
    if mark.get('what') != 'regression':
        return None
    for link in mark.get('links') or []:
        if link['kind'] == 'pr':
            return int(NUMBER.search(link['url']).group(2))
    return None


def short_run(run):
    """A run's name as far as its suite: vshankar-2026-12-07_17:48:43-fs."""
    return '-'.join(run.split('-')[:5])


LISTED = re.compile(r"^\[\s*'((?:[^'\\]|\\.)*)'")


def summary_of(reason, most=200):
    """A failure reason in one short line: pulpito gives some dead jobs' reasons as the
    text of a Python list of ssh's lines, of which the first says what happened."""
    reason = (reason or '').strip()
    found = LISTED.match(reason)
    if found:
        reason = found.group(1)
    reason = ' '.join(reason.split())
    return reason if len(reason) <= most else reason[:most - 1].rstrip() + '…'


def subject(run, entries, mark):
    jobs = ', '.join(str(e['job']) for e in entries[:4]) + \
        (f' and {len(entries) - 4} more' if len(entries) > 4 else '')
    what = {'known': 'a known problem', 'new': 'a new problem',
            'regression': 'a regression'}.get((mark or {}).get('what'), 'not settled')
    return f'labels: {short_run(run)} {jobs}: {what}'


def message(run, entries, mark, problem):
    """The commit message of a mark of entries, the jobs of run (None takes it away)."""
    lines = [subject(run, entries, mark), '']
    if mark is None:
        lines.append(f'A person took back what they said of these jobs of {run}.')
    else:
        lines.append(f'{mark.get("by")} looked at these jobs of {run} and found them to be '
                     f'{PHRASES[mark["what"]]}' +
                     (f', which record {problem} has.' if problem else '.'))
        if mark.get('note'):
            lines += ['', mark['note']]
        if mark.get('links'):
            lines += [''] + [f'{marks.LINK_NAMES[link["kind"]]}: {link["url"]}'
                             for link in mark['links']]
    lines += ['', 'Jobs:'] + [f'  {e["run"]}/{e["job"]}' for e in entries]
    return '\n'.join(lines)


PHRASES = {'known': 'a known problem', 'new': 'a new problem, which no PR under test '
            'caused', 'regression': 'a regression, which a PR under test caused'}
JOB_LINE = re.compile(r'^  (\S+/\d+)$', re.M)


class Proposal:
    """The branch the marks are committed on, in a worktree of the library's
    repository, and what became of it."""

    def __init__(self, labels, cache):
        # labels/, in the library's repository; the worktree has it at the same place.
        # git names the repository's top with its links resolved (/tmp is /private/tmp
        # on macOS), so labels is resolved too before the one is taken from the other.
        self.repository = share.root(labels)
        self.part = os.path.relpath(os.path.realpath(labels), os.path.realpath(self.repository)) \
            if self.repository else None
        self.tree = os.path.join(cache, 'proposal')
        self.state_file = os.path.join(cache, 'proposal.json')

    def state(self):
        try:
            with open(self.state_file) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _keep(self, state):
        os.makedirs(os.path.dirname(self.state_file), exist_ok=True)
        with open(self.state_file, 'w') as f:
            json.dump(state, f, indent=1)

    def base(self):
        """The remote's main branch, as origin/main."""
        found = _git(self.repository, 'rev-parse', '--abbrev-ref', 'origin/HEAD', check=False)
        return found if found.startswith('origin/') else 'origin/main'

    def _branch(self):
        """The worktree, on the branch marks are committed on now: a new one, from the
        remote's main branch, if there is none yet or the last was pushed."""
        state = self.state()
        if state.get('branch') and not state.get('pushed') and os.path.isdir(self.tree):
            return state['branch']
        name = f'triage/{getpass.getuser()}-{datetime.datetime.now():%Y%m%d-%H%M%S}'
        branch, n = name, 1
        while _git(self.repository, 'rev-parse', '--verify', '-q', f'refs/heads/{branch}',
                   check=False):
            n += 1
            branch = f'{name}-{n}'
        _git(self.repository, 'fetch', '-q', 'origin', check=False)
        if os.path.isdir(self.tree):
            _git(self.repository, 'worktree', 'remove', '--force', self.tree, check=False)
        _git(self.repository, 'worktree', 'prune', check=False)
        _git(self.repository, 'worktree', 'add', '-q', '-b', branch, self.tree, self.base())
        self._keep({'branch': branch, 'base': self.base(), 'pushed': False,
                    'history': state.get('history') or []})
        return branch

    def commit(self, run, entries, mark, problems):
        """Settle entries, jobs of run, as mark says (None: unsettle them), in labels/
        of the branch, and commit it. The commit's id, or None if nothing changed."""
        if not self.repository:
            raise RuntimeError('the library is not in a git repository')
        self._branch()
        labels = os.path.join(self.tree, self.part)
        path = os.path.join(labels, run.replace(':', '_') + '.yaml')
        data = {'run': run, 'jobs': {}}
        if os.path.exists(path):
            with open(path) as f:
                data = yaml.safe_load(f) or data
        data.setdefault('jobs', {})
        problem = problem_of(mark or {}, problems)
        for e in entries:
            if mark is None:
                data['jobs'].pop(str(e['job']), None)
                continue
            pr = pr_of(mark)
            data['jobs'][str(e['job'])] = {
                'problem': problem, 'by': mark['by'],
                'why': mark.get('note') or marks.WHAT[mark['what']],
                'summary': summary_of(e.get('reason')),
                **({'pr': pr} if pr else {}),
                'what': mark['what'],
                'links': [link['url'] for link in mark.get('links') or []],
                'status': e.get('status', ''), 'description': e.get('description', ''),
                'reason': e.get('reason') or ''}
        os.makedirs(labels, exist_ok=True)
        relative = os.path.relpath(path, self.tree)
        if data['jobs']:
            with open(path, 'w') as f:
                yaml.safe_dump(data, f, sort_keys=False, width=1000, allow_unicode=True)
        elif os.path.exists(path):
            os.remove(path)
        _git(self.tree, 'add', '-A', '--', relative)
        if not _git(self.tree, 'diff', '--cached', '--name-only', check=False):
            return None
        said = message(run, entries, mark, problem)
        if self._same_jobs_on_top(entries):
            # The same jobs marked again before the push: one commit says what they are.
            if not _git(self.tree, 'diff', '--cached', '--name-only', 'HEAD~1', check=False):
                # Taken back: the commit would change nothing any more.
                _git(self.tree, 'reset', '-q', '--hard', 'HEAD~1')
                return None
            _git(self.tree, 'commit', '-q', '--amend', '-s', '-m', said)
        else:
            _git(self.tree, 'commit', '-q', '-s', '-m', said)
        return _git(self.tree, 'rev-parse', '--short', 'HEAD')

    def _same_jobs_on_top(self, entries):
        """True if the newest commit is not pushed and marked these jobs, and no other."""
        base = self.state().get('base') or self.base()
        if _git(self.tree, 'rev-list', '--count', f'{base}..HEAD', check=False) in ('', '0'):
            return False
        body = _git(self.tree, 'log', '-1', '--format=%B')
        return set(JOB_LINE.findall(body)) == {f'{e["run"]}/{e["job"]}' for e in entries}

    def commits(self):
        """[{id, subject, body, diff}] of the commits not pushed yet, the newest first."""
        state = self.state()
        if not state.get('branch') or state.get('pushed') or not os.path.isdir(self.tree):
            return []
        found = []
        for sha in _git(self.tree, 'rev-list', f'{state.get("base", "origin/main")}..HEAD',
                        check=False).split():
            found.append({'id': sha[:9],
                          'subject': _git(self.tree, 'log', '-1', '--format=%s', sha),
                          'body': _git(self.tree, 'log', '-1', '--format=%b', sha),
                          'when': _git(self.tree, 'log', '-1', '--format=%ci', sha),
                          'diff': _git(self.tree, 'show', '--format=', '--stat', '-p', sha)})
        return found

    def status(self):
        """What the branch has, for the home page: {branch, commits: [(id, subject)],
        jobs: ['run/job' the commits mark], pushed, said}."""
        state = self.state()
        commits, jobs = [], []
        if state.get('branch') and not state.get('pushed') and os.path.isdir(self.tree):
            mine = f'{state.get("base", "origin/main")}..HEAD'
            log = _git(self.tree, 'log', '--format=%h %s', mine, check=False)
            commits = [line.split(' ', 1) for line in log.splitlines() if line.strip()]
            if commits:
                jobs = sorted(set(JOB_LINE.findall(
                    _git(self.tree, 'log', '--format=%B', mine, check=False))))
        return {'branch': state.get('branch'), 'commits': commits, 'jobs': jobs,
                'tree': self.tree,
                'base': state.get('base'), 'pushed': bool(state.get('pushed')),
                'said': state.get('said'), 'history': state.get('history') or []}

    def push(self, gh=None):
        """Push the branch and propose it as a pull request (share's way). What was
        done."""
        state = self.state()
        found = self.status()
        if not found['commits']:
            return 'Nothing to push: no failure was triaged since the last push.'
        paths = _git(self.tree, 'diff', '--name-only', f'{state["base"]}...HEAD').splitlines()
        title = (f'labels: {len(found["commits"])} '
                 f'{"change" if len(found["commits"]) == 1 else "changes"} from triage')
        said = share._push_and_propose(self.tree, state['branch'], title,
                                       {self.part: paths}, gh)
        if 'Pushed' in said:
            state.update(pushed=True, said=said)
            state['history'] = [{'branch': state['branch'], 'said': said, 'changes':
                                 len(found['commits']),
                                 'when': f'{datetime.datetime.now():%Y-%m-%d %H:%M}'}] + \
                (state.get('history') or [])[:19]
            self._keep(state)
        return said
