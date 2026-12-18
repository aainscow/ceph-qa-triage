"""qa_triage review: work through a run, and spend AI only when asked.

The run is triaged with the tree and the records alone when the review starts.
Then each command either looks at what they found, which is free, or asks an
agent, which costs: the judge about a group (judge), the analyst to learn from a
group (learn), to answer a doubt about a job (doubt), or to talk it over, in the
analyst's own program (talk) or here (discuss).

Nothing paid for is thrown away. Every answer an agent gives is kept, with how
it got there, what it cost and its session, in review.json in the output
directory, as soon as it is given; a review of the same run, with the same
output directory, starts from it. Asking the judge or the analyst about a group
again shows the answer it gave before, unless asked again on purpose; a
discussion continues the analyst's last session about the job, and so knows what
was said in it.
"""

import cmd
import concurrent.futures
import contextlib
import datetime
import fcntl
import getpass
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import urllib.error
from collections import Counter

import yaml

from triage_core import places

from . import (approve, baseline, breadth, config, db, editor, memory, pack, report, setup,
               share, verify)
from .agents import JudgeError, Stopped, each_at_once, installed, make_agent, readable, units
from .fingerprint import to_regex
from .graph import FOUND, describe, placed
from .learn import (LESSON, LIBRARY, MARKS, NOT_BEGUN, SPLIT_BUDGET, Doubt, answer_of,
                    by_person, held_writes, holding, keep_account, label_entry, learn_from_run,
                    lessons, next_tag, problem_id, recorded, run_tests, settled_when)
from .sources import (ArchiveError, Job, comment_issue, comment_pr,
                      pr_title, tracker_key, update_issue, use_tracker_key)
from .sources import tracker_issue as read_issue
from .tree import learned

MAX_HITS = 20
# The settings the review cannot take up while it is open: the run was triaged with
# them, or they are for when it opens.
LATER = ('archive', 'git', 'db', 'problems', 'nodes', 'labels', 'cache', 'worktrees',
         'deep', 'at_once', 'corpus', 'judge_on_open')
STATE = 'review.json'
LOCK = 'review.lock'
KINDS = {'judge': 'the judge', 'lesson': 'a lesson', 'doubt': 'a doubt',
         'discussion': 'a discussion', 'track': 'tracking', 'proposal': 'a proposal',
         'filed': 'filing', 'posted': 'posting', 'opened': 'opening a link',
         'revision': 'a revision'}
# The commands that change the results: once each is done, the report, the drafts and
# results.json are written as they are then.
CHANGES = ('judge', 'learn', 'doubt', 'propose', 'retriage', 'file', 'track', 'approve',
           'revise', 'post', 'sightings', 'qa')
# The tracker's status of a QA batch the reviewers approved.
QA_APPROVED = 25
# Why a review of several runs does not approve them on their QA tracker yet.
QA_WAITS = ('the QA tracker is approved once every run of the review that is not ignored '
            'is done (every group agreed with), and these are not:')
# The ways to update the records outside qa_triage about a failure (see Review.ways).
WAYS = {'pr': 'a comment on a PR', 'jobs': 'a comment on a tracker issue: only its jobs',
        'tracker': 'a comment on a tracker issue', 'issue': 'a new tracker issue'}
DISCUSS = ('A person is reviewing this failed job and wants to discuss it with you. Answer '
           'their questions in plain text, not JSON, and briefly; quote the log lines you '
           'rely on, with the file each is in. The files in the current directory are the '
           'evidence. You can also change how the tool decides about jobs like this one, '
           'its records and its tree of questions, as the instructions say; but give such '
           'an answer, the JSON object they describe, only when the person asks for your '
           'proposal. Until then, discuss.')
LIVE = ('The person will now talk with you in your own program, in this directory. When '
        'they ask for your proposal, write it, the JSON object that the instructions '
        'describe, to proposal.json in this directory, and tell them it is written: the '
        'tool checks it when they leave you, and keeps it only if it passes the checks. '
        'Change no other file. To begin, say in a few lines what you make of this failure '
        'so far, and what you would look at next; then, in a line or two, how they can have '
        'you change how the tool decides about jobs like it: ' + approve.HOWTO)
# The analyst, asked to make a change that waits for approval again, for the library
# as others have changed it since.
REVISE = ('Your change to the tool\'s records and tree waited for a person\'s approval, and '
          'meanwhile others changed the library. Checked again, against the library as it '
          'is now, it cannot be kept:\n{why}\n\nRead the records and nodes it changes as they '
          'are now, and make your change again for them: keep what others changed, unless '
          'the logs show it is wrong. Then reply with the JSON object the instructions '
          'describe, as before.')
# The analyst, asked to make again a change kept and committed here, never pushed,
# that did not go onto the library without the changes the person chose not to push,
# or failed its checks there.
REMAKE = ('Your change to the tool\'s records and tree was kept, and committed here, but not '
          'pushed. {dropped}Without them, on the library as it is now, it cannot be kept as '
          'it is:\n{why}\n\nIt was this commit:\n\n{commit}\n\nRead the records and nodes '
          'it changes as they are now, and make your change again for them. Do not make again '
          'what the person chose not to push: if your change cannot be made without it, say '
          'so, as unsure. Then reply with the JSON object the instructions describe, as before.')
# What push says of a change it set aside, for the analyst to make again.
SET_ASIDE = 'set aside, not pushed'
# The analyst, once a person who doubted a result has read its response, and wants to
# discuss it in the analyst's own program; and when they leave it.
RESPONSE_TALK = ('The person who doubted the result has read your response, and wants to '
                 'discuss it with you, in your own program, in this directory, where all '
                 'the evidence still is, with the records and the tree. Discuss it: answer '
                 'their questions and their objections from what you found, briefly, quoting '
                 'the log lines you rely on, with the file each is in. Do not start a new '
                 'analysis, or read further, unless they ask you to. Write no JSON answer '
                 'and change no file: when they leave, you will be asked once more for your '
                 'final answer, with any change the discussion calls for. To begin, say in '
                 'two or three lines what you concluded, and what you are least sure of; '
                 'then wait for them.')
DIGEST = ('The person has finished discussing your response with you. From what you found '
          'and what was discussed, reply now with only the JSON object that the '
          'instructions describe: your final answer, with the changes to the records '
          '("changes") or to the tree ("nodes") that it needs, including any the discussion '
          'called for. If they convinced you, answer as they say; if not, answer what the '
          'logs show, and say why in the summary. It is checked as before, and the person '
          'decides whether it is kept.')
PROPOSAL = 'proposal.json'
PROPOSE = ('The person asks for your proposal. From what you found and what was discussed, '
           'reply now with only the JSON object that the instructions describe: your '
           'assessment, the problem this job should be placed in, or null, and the changes to '
           'the records ("changes") or to the tree ("nodes") that make the tool get jobs like '
           'this one right by itself. They are checked as the instructions say before they '
           'are kept.')


# The line an analyst's answer begins with, in a lesson's or a doubt's analysis.md (see
# learn.Doubt._show).
ANSWER = re.compile(r'\S+: (the result is|it cannot tell|it needs more)')


def analysis(workdir):
    """The analyst's last answer in a lesson's or a doubt's analysis.md: what it
    found, its changes and the checks'."""
    try:
        with open(os.path.join(workdir, 'analysis.md')) as f:
            lines = f.read().rstrip('\n').split('\n')
    except OSError:
        return []
    starts = [i for i, line in enumerate(lines) if ANSWER.match(line)]
    return lines[starts[-1]:] if starts else lines


# A unified diff's hunk header: how many lines of the old file it has, and of the new.
HUNK = re.compile(r'@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@')


def diff_end(lines, at):
    """Where the unified diff that begins at lines[at], with its --- and +++ lines,
    ends: after the lines its hunks count. at, if none begins there."""
    if not (lines[at].startswith('--- ') and lines[at + 1:at + 2] and
            lines[at + 1].startswith('+++ ')):
        return at
    end = at + 2
    while end < len(lines) and HUNK.match(lines[end]):
        hunk = HUNK.match(lines[end])
        old, new = (1 if n is None else int(n) for n in hunk.groups())
        end += 1
        while (old > 0 or new > 0) and end < len(lines) and \
                lines[end][:1] in (' ', '-', '+', '\\'):
            kind = lines[end][:1]
            old -= kind in (' ', '-')
            new -= kind in (' ', '+')
            end += 1
    return end


def analysts_lines(said):
    """What an analyst said, of the lines a lesson, a doubt or a discussion kept, a
    line each, without the lesson's work. As learn.Doubt._show lays out an answer,
    that is the diff of each file it changes (by the diff's own counts), and the
    report of its checks: from the line Checks: to the end of the text, as the answer
    is kept when said at once, or, of analysis.md's lines kept one each, to the next
    answer (ANSWER). A line of a report said apart, which begins with one of its
    marks (learn.MARKS), goes too, with the indented lines under it."""
    lines, ends = [], []
    for text in said:
        part = text.split('\n')
        lines += part
        ends += [False] * (len(part) - 1) + [True]
    kept, at = [], 0
    while at < len(lines):
        line, end = lines[at], diff_end(lines, at)
        if line == 'Checks:':
            at += 1
            if ends[at - 1]:
                # A line each, as analysis.md has it.
                while at < len(lines) and not ANSWER.match(lines[at]):
                    at += 1
            else:
                while not ends[at - 1]:
                    at += 1
        elif end > at:
            at = end
        elif line.startswith(MARKS):
            at += 1
            while at < len(lines) and lines[at].startswith('      '):
                at += 1
        else:
            kept.append(line)
            at += 1
    return kept


def last_checks(workdir):
    """The report of the checks of the analyst's last answer in workdir's analysis.md,
    a line each; [] if there is none."""
    lines = analysis(workdir)
    at = max((i for i, line in enumerate(lines) if line == 'Checks:'), default=None)
    return [] if at is None else lines[at + 1:]


def expand(answer):
    """An answer that only points at an analysis, as one kept before a lesson's
    answer was, with the analysis and its summary."""
    pointer = re.search(r' see (\S+)/analysis\.md$', answer['lines'][-1]) \
        if len(answer['lines']) == 1 else None
    if not pointer:
        return answer
    workdir = pointer.group(1)
    summary = answer.get('summary')
    try:
        with open(os.path.join(workdir, 'lesson.json')) as f:
            summary = summary or json.load(f).get('summary')
    except (OSError, ValueError):
        pass
    return dict(answer, lines=answer['lines'] + analysis(workdir), summary=summary,
                workdir=answer.get('workdir') or workdir)


def hold(out, who='terminal'):
    """Take the lock of the review in out, the one place that writes its review.json,
    results.json and posted.json: the open file, which keeps it for as long as it stays
    open, with who holds it written in it; None if another review of it holds it.
    OSError if out cannot be written."""
    os.makedirs(out, exist_ok=True)
    lock = open(os.path.join(out, LOCK), 'a+')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return None
    lock.seek(0)
    lock.truncate()
    json.dump({'pid': os.getpid(), 'who': who,
               'when': datetime.datetime.now().isoformat(timespec='seconds')}, lock)
    lock.flush()
    return lock


def holder(out):
    """{pid, who, when} of whoever holds the review in out, as hold wrote it; {} if it
    did not say."""
    try:
        with open(os.path.join(out, LOCK)) as f:
            found = json.load(f)
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def held_by(out):
    """Who holds the review in out, and since when, in words, for a person told it is
    open elsewhere."""
    found = holder(out)
    who = {'browser': 'in the browser, in qa_triage serve', 'terminal': 'in a terminal'}.get(
        found.get('who'), 'in another qa_triage')
    return f'{who}, process {found.get("pid", "?")}, since {found.get("when", "?")}'


def short_line(text, limit=120):
    text = ' '.join(text.split())
    return text if len(text) <= limit else text[:limit - 3] + '...'


class State:
    """What the review has paid for, kept in a file: {job id: [answer]}, where an
    answer is {kind, agent, when, cost, lines, steps, session, workdir}; every
    cost, [{kind, agent, cost, jobs}]; the jobs whose groups were judged; and each
    job's discussion, {agent, session, workdir, turns: [{who, text}]}. A workdir
    is kept relative to the file's directory."""

    def __init__(self, path):
        self.path = path
        self.base = os.path.dirname(os.path.abspath(path)) if path else None
        data = {}
        if path and os.path.exists(path):
            with open(path) as f:
                data = json.load(f)
        self.answers = data.get('answers', {})
        self.spent = data.get('spent', [])
        self.judged = data.get('judged', [])
        # {job id: the judge's answer about its group}, as it gave it.
        self.verdicts = data.get('verdicts', {})
        # {job id: [discussion]}, the one going on last.
        self.discussions = {job: talks if isinstance(talks, list) else [talks]
                            for job, talks in data.get('discussions', {}).items()}
        for item in self._items(self.answers, self.discussions):
            item['workdir'] = self._used(item.get('workdir'))
        # {job id: {result, by, when}}: the jobs a person agreed with the result of, as
        # it was then: a tick of theirs, to remember where they got to.
        self.agreed = data.get('agreed', {})
        # {job id: the number of its group}, as the review numbered it, and the number
        # the next group not numbered yet is given: see Review.numbered.
        self.numbers = data.get('numbers', {})
        self.next_number = data.get('next_number', 1)
        # {by, when} if a person ignored the run, as not valid, in the review of several
        # runs it is one of (watch's): it no longer counts there; else None.
        self.ignored = data.get('ignored')
        # How many of the costs were before this review began.
        self.before = len(self.spent)

    @staticmethod
    def _items(*kept):
        return [item for jobs in kept for items in jobs.values() for item in items]

    def _used(self, workdir):
        """A workdir as kept, as a path, if it is in the review's directory. One
        elsewhere, as in a review copied from another directory, is not used: an
        agent's session continued there would change the review copied."""
        if not (workdir and self.base):
            return workdir
        path = os.path.normpath(os.path.join(self.base, workdir))
        return path if path.startswith(self.base + os.sep) else None

    def save(self):
        if not self.path:
            return
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        answers, discussions = json.loads(json.dumps([self.answers, self.discussions]))
        for item in self._items(answers, discussions):
            if item.get('workdir'):
                item['workdir'] = os.path.relpath(item['workdir'], self.base)
        with open(self.path + '.new', 'w') as f:
            json.dump({'answers': answers, 'spent': self.spent, 'judged': self.judged,
                       'verdicts': self.verdicts, 'discussions': discussions,
                       'agreed': self.agreed, 'numbers': self.numbers,
                       'next_number': self.next_number, 'ignored': self.ignored}, f, indent=1)
        os.replace(self.path + '.new', self.path)

    def keep(self, rs, kind, agent, cost, lines, steps=(), session=None, workdir=None,
             paid=True, unit=None, summary=None, account=None, response=None):
        """Keep an answer about the jobs of rs, with its summary, and, if paid, what
        it cost, in unit; and account, the analyst's account of the failure, as
        keep_account gave it, if it gave one; and response, what a doubt came to, for
        the person who doubted (see Review.response_lines)."""
        answer = {'kind': kind, 'agent': agent, 'cost': cost or 0, 'lines': list(lines),
                  'steps': list(steps), 'session': session, 'workdir': workdir,
                  'summary': summary,
                  'when': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
                  **({'account': account} if account else {}),
                  **({'response': response} if response else {})}
        for r in rs:
            self.answers.setdefault(r.job.id, []).append(answer)
        if paid:
            self.spent.append({'kind': kind, 'agent': agent, 'cost': cost or 0,
                               'unit': unit, 'jobs': [r.job.id for r in rs]})
        self.save()

    def latest(self, job_id, *kinds):
        found = [a for a in self.answers.get(job_id, []) if a['kind'] in kinds]
        if not found:
            return None
        answer = expand(found[-1])
        # Its pointer may name another review's directory, as a copy's does.
        return dict(answer, workdir=self._used(answer.get('workdir')))


class Review(cmd.Cmd):
    """session is what cli.start gives: the run, its jobs, triage and results.
    learning() gives what learn_from_run needs besides the results and the
    analyst; retriage(results) triages the jobs again with the records and the
    tree as they are now, with no AI; agents() makes the judge and the analyst again,
    as the settings now say."""

    intro = ('Each group of jobs has a number. show, files and grep look at the first '
             'job in a group and are free; judge, learn, doubt and discuss ask an agent, '
             'which has a cost. Type help to list the commands.')

    def __init__(self, session, judge=None, analyst=None, learning=None, retriage=None,
                 units=None, args=None, stdout=None, progress=None, agents=None):
        super().__init__(stdout=stdout)
        self.session, self.judge, self.analyst = session, judge, analyst
        self.learning, self.retriage, self.agents = learning, retriage, agents
        self.units, self.args = units or {}, args
        # The day each tracker issue the run saw was resolved, if after the run began.
        self._resolved = {}
        # {tracker issue: its own title}, as the tracker gave it, for the wiki; and
        # when it was opened, as the wiki lists those opened since the run began apart.
        self._titles, self._created = {}, {}
        self.state = State(os.path.join(session.out, STATE) if session.out else None)
        # Where a command done on another thread, while the screen is in use, says
        # what it says.
        self._local = threading.local()
        # Held while lessons and judges at once keep what they found.
        self._keeping = threading.Lock()
        # Held while the report and results.json are written.
        self._writing = threading.Lock()
        # Held while the groups are numbered.
        self._numbering = threading.Lock()
        # While judge all asks about several groups at once: {job id: what was said
        # about its group so far}, for each group the judge works on now.
        self.at_work = None
        # {judge or analyst: the turns of the AI}, as watch's runs share them, or None
        # for no limit but the review's own; and the first jobs of the groups that wait
        # for a turn, or for the groups before them, to be asked about.
        self.turns, self.waiting_for_ai = None, set()
        # {PR number: [how it is known]} of the PRs a watch of PRs found the run tests.
        self.followed = {}
        # In a review of several runs (watch's): a function that gives the reviews of the
        # other runs one approval on the run's QA tracker covers (see qa_waits); None
        # for a review of one run.
        self.together = None
        # True in a review of the runs of a branch or a QA tracker issue (watch --review),
        # where W finishes the runs of the QA tracker together (batch.py); False in a
        # review of one run, and in the watchers' watch, where W finishes each run alone.
        self.batch = False
        # {job id: what the judge has written so far, as it is} for each group it is
        # asked about now: what a screen shows while it works.
        self.writing = {}
        # Whether the report is written as the results are now.
        self.saved = False
        # Whether show gives the history too (history): what the agents said before,
        # and, where an agent has explained the failure, what the tree and the records
        # found.
        self.history = False
        # How many times the jobs were triaged again: an agent at work meanwhile kept its
        # answer for the jobs as they were (see catch_up).
        self.generation = 0
        # A run still being triaged, as on a screen that opens at once, is restored
        # once it is.
        if getattr(session, 'triaged', True):
            self.restore(progress)

    # The state of the review.

    @property
    def results(self):
        return self.session.results

    def restore(self, progress=None):
        """Give the groups judged before the judge's verdicts, from those kept by
        their evidence: without asking the judge again; and the groups an analyst
        found the cause of their accounts of it. progress, if given, hears how far it
        has got."""
        self.restore_accounts()
        if not (self.judge and self.state.judged):
            return
        triage = self.session.triage
        triage.judge, triage.kept_only = self.judge, True
        # The answers as they were kept: taken as they are, with no evidence
        # gathered again.
        triage.answers = dict(self.kept_answers(set(self.state.judged)),
                              **self.state.verdicts)
        try:
            for n, job_id in enumerate(self.state.judged, 1):
                if progress:
                    progress(f'Reading the judge\'s verdicts from the cache: {n} of '
                             f'{len(self.state.judged)}')
                for _, rs in report.groups(self.results):
                    if any(r.job.id == job_id for r in rs) and not (rs[0].agent or
                                                                    rs[0].opinion):
                        if rs[0].sure:
                            triage.check_group(rs, self.session.files[rs[0].job.id])
                        else:
                            triage.judge_group(rs, self.session.files[rs[0].job.id])
        finally:
            triage.judge, triage.kept_only, triage.answers = None, False, {}

    def restore_accounts(self):
        """Give each job an analyst found the cause of the failure of its account of
        it, as the review kept it, or, for a lesson kept before the review kept
        accounts, as the lesson's directory has it: without asking the analyst
        again."""
        for r in self.results:
            latest = self.state.latest(r.job.id, 'lesson', 'doubt', 'proposal')
            if r.analysis or not latest:
                continue
            account = latest.get('account') or self.recovered(latest)
            if not account:
                continue
            r.analysis = account
            if latest.get('summary') and FOUND + latest['summary'] not in r.notes:
                r.notes.append(FOUND + latest['summary'])
            # The PR under test it found caused it, once its change is kept.
            pr = account.get('pr')
            if pr and self.standing(account) is None and pr not in (b[0] for b in r.blamed):
                r.blamed.append((pr, f'the analyst ({account.get("analyst")})',
                                 account.get('summary', '')))

    @staticmethod
    def recovered(latest):
        """The analyst's account in the directory of a lesson or a doubt kept as
        latest, if its answer passed the checks, or its change waited for approval
        (and so passed them); None if not."""
        workdir = latest.get('workdir')
        if not (workdir and os.path.isdir(workdir)):
            return None
        said = '\n'.join(latest.get('lines') or [])
        try:
            with open(os.path.join(workdir, LESSON)) as f:
                outcome = json.load(f).get('outcome')
        except (OSError, ValueError):
            outcome = None
        held = re.search(r'the change waits for approval.*?--proposal (\S+\.json)', said)
        if not (outcome in ('learned', 'nothing') or ', settled' in said or held):
            return None
        try:
            analyst = make_agent(latest['agent'])
        except (ValueError, KeyError):
            analyst = None
        answer = answer_of(workdir, analyst)
        if not pack.told(answer):
            return None
        # Where each line it quotes is in the logs, as its evidence says.
        pack.locate(workdir, answer)
        settled = outcome in ('learned', 'nothing') or ', settled' in said
        return dict(answer, analyst=latest['agent'], job=os.path.basename(workdir),
                    **({'held': held.group(1)} if held and not settled else {}))

    def standing(self, account):
        """What became of the change of the analyst whose account this is, if it is
        not kept yet, in a line; None if it is kept, or it changed nothing."""
        held = account.get('held')
        if not held:
            return None
        if os.path.exists(held):
            return 'Its change to the records or the tree waits for your approval (press A to review it).'
        cache = getattr(self.args, 'cache', None)
        if cache and os.path.exists(os.path.join(approve.rejected(cache),
                                                 os.path.basename(held))):
            return 'Its change to the records or the tree was rejected. This is what it found.'
        return None

    def kept_answers(self, jobs):
        """{job id: the judge's answer} of jobs, as the run's results.json kept them
        when the review last wrote it."""
        path = os.path.join(self.session.out or '', 'results.json')
        try:
            with open(path) as f:
                entries = json.load(f)
        except (OSError, ValueError):
            return {}
        return {e['job']: e.get('judge') or e.get('check') for e in entries
                if e.get('job') in jobs and (e.get('judge') or e.get('check'))}

    def spent(self):
        """What the agents have cost: in all, and in this review."""
        totals, counts, now = {}, {}, {}
        for n, entry in enumerate(self.state.spent):
            if not entry['cost'] and entry['kind'] in ('lesson', 'track'):
                continue
            unit = entry.get('unit') or self.units.get(entry['agent'], 'of its own unit')
            key = (entry['agent'], unit)
            totals[key] = totals.get(key, 0) + entry['cost']
            counts.setdefault(key, {}).setdefault(entry['kind'], 0)
            counts[key][entry['kind']] += 1
            if n >= self.state.before:
                now[unit] = now.get(unit, 0) + entry['cost']
        if not totals:
            return 'Cost: nothing; no judge or analyst was asked.'
        parts = []
        for (agent, unit), total in totals.items():
            what = ', '.join(f'{n} {kind}{"" if n == 1 else "s"}'
                             for kind, n in counts[(agent, unit)].items())
            parts.append(f'{readable(agent)} {total:.2f} {unit} ({what})')
        in_all = {}
        for (agent, unit), total in totals.items():
            in_all[unit] = in_all.get(unit, 0) + total
        return ('Cost: ' + '; '.join(parts) + '. In all: ' +
                ', '.join(f'{total:.2f} {unit}' for unit, total in in_all.items()) +
                ('; in this review: ' + ', '.join(f'{c:.2f} {u}' for u, c in now.items())
                 if now else '') + '.')

    def total(self):
        """What the agents have cost in all, in a few words, for the prompt."""
        found = re.search(r'In all: (.*?)(?:; in this review|\.$)', self.spent())
        return found.group(1) if found else 'no AI yet'

    @property
    def prompt(self):
        tag = self.session.run.split('-distro-')[0][-40:]
        return f'{tag} [{self.total()}]> '

    def say(self, *lines):
        out = getattr(self._local, 'stdout', None) or self.stdout
        for line in lines:
            print(line, file=out)

    def in_background(self, line, out):
        """Do a command on this thread, saying what it says to out: for one done
        while the screen is in use."""
        self._local.stdout = out
        try:
            return self.onecmd(line)
        finally:
            self._local.stdout = None

    def calling(self, do, out):
        """Do do() on this thread, saying what it says to out, as in_background does for
        a command: for what a command line cannot say, such as the text of a post that a
        person edited. What a command says of its errors, it says of do's."""
        self._local.stdout = out
        try:
            do()
            if not self.saved and getattr(self.session, 'triaged', True):
                self.write()
        except (ArchiveError, JudgeError, ValueError, OSError, re.error) as e:
            self.say(f'error: {e}')
        finally:
            self._local.stdout = None

    def onecmd(self, line):
        try:
            done = super().onecmd(line)
            # The report, the drafts and results.json, as each change is done.
            if not self.saved and getattr(self.session, 'triaged', True) and \
                    line.split(' ', 1)[0] in CHANGES:
                self.write()
            return done
        except Stopped:
            self.say('Stopped. Nothing it was doing was kept, but what it had cost by then '
                     'is spent.')
            return False
        except (ArchiveError, JudgeError, ValueError, OSError, re.error) as e:
            self.say(f'error: {e}')
            return False

    def emptyline(self):
        return False

    def default(self, line):
        self.say(f'No command "{line.split()[0]}". Type help to list the commands.')

    def group(self, arg):
        """The results a command's first argument names: a group's number, or a job
        id (job:ID is always a job's); and the rest of the arguments."""
        words = arg.split(None, 1)
        if not words:
            raise ValueError('give a group number or a job id')
        which, rest = words[0], words[1] if len(words) > 1 else ''
        if which.startswith('job:'):
            which = which[len('job:'):]
        elif which.isdigit():
            found = self.numbered_group(int(which))
            if found is not None:
                return found, rest
        jobs = [r for r in self.results if r.job.id == which]
        if not jobs:
            raise ValueError(f'no group or job "{which}"; summary lists them')
        return jobs, rest

    def numbered(self):
        """[(number, (section, rs))] of the groups, in the summary's order. A group keeps
        the number it was first given for the whole review, as lessons and judges move
        it in the list, so that a number said once goes on naming the same group: the
        groups are numbered from 1 as first listed, and a group made later is given the
        next number not given yet. A number goes to the group that has most of the jobs
        that had it; a group made of jobs of two groups has the lower number of the
        two, and one split off a group a new number."""
        found = report.groups(self.results)
        with self._numbering:
            # Changed in a copy, as the state may be being saved on another thread; the
            # next save keeps it.
            kept = dict(self.state.numbers)
            claims = {}
            for at, (_, rs) in enumerate(found):
                for r in rs:
                    if r.job.id in kept:
                        claims.setdefault(kept[r.job.id], Counter())[at] += 1
            won = {}
            for number, by in claims.items():
                won.setdefault(max(by, key=lambda at: (by[at], -at)), []).append(number)
            out, changed = [], False
            for at, group in enumerate(found):
                if at in won:
                    number = min(won[at])
                else:
                    number = max(self.state.next_number, max(kept.values(), default=0) + 1)
                    self.state.next_number = number + 1
                for r in group[1]:
                    if kept.get(r.job.id) != number:
                        kept[r.job.id], changed = number, True
                out.append((number, group))
            if changed:
                self.state.numbers = kept
        return out

    def numbered_group(self, number):
        """The results of group number, as numbered gives it; None if no group has it."""
        return next((rs for n, (_, rs) in self.numbered() if n == number), None)

    def number_of(self, rs):
        """The number of the group rs is, or the group its first job is in; None if none."""
        job = rs[0].job.id if rs else None
        return next((n for n, (_, group) in self.numbered()
                     if any(r.job.id == job for r in group)), None)

    def group_of(self, r):
        """The results of the group r is in: [r] if it is in none."""
        return next((rs for _, rs in report.groups(self.results) if r in rs), [r])

    def listening(self, say=None):
        """([lines], a function that keeps a line in them and says it)."""
        lines = []

        def listen(line):
            lines.append(line)
            (say or self.say)(line)
        return lines, listen

    def again(self):
        """Triage the jobs again with what the records and the tree are now: while an
        agent works too, but not while a lesson checks or writes a change, which it
        tries in the tree's nodes, the whole process's (learn.holding): it waits for
        that. What an agent at work meanwhile says is given to the jobs as triaged
        again once it is done (catch_up)."""
        if LIBRARY.acquire(blocking=False):
            LIBRARY.release()
        else:
            self.say('Waiting for the analyst\'s change to finish being checked against '
                     'the earlier runs (it is trying the tree\'s nodes). Then the jobs will '
                     'be triaged again.')
        with holding(self.args.problems, self.say):
            self.session.triage.problems = db.load(self.args.problems)
            learned.load(self.args.nodes)
            said = learned.outdated()
            if said and said != getattr(self, '_outdated', None):
                # Once, until it changes: the library has nodes for a newer qa_triage.
                self.say(said)
            self._outdated = said
            self.session.results = self.retriage(self.results)
            self.generation += 1
            self.saved = False
            self.restore()

    def catch_up(self, since):
        """Give the jobs, if they were triaged again since generation since, what the
        agents said of them meanwhile, as it was kept: an agent at work then gave its
        answer to the jobs as they were before. True if they were."""
        if self.generation == since:
            return False
        with holding(self.args.problems):
            self.restore()
            self.saved = False
            if getattr(self.session, 'triaged', True):
                self.write()
        return True

    def asked(self, rs, kind, word):
        """Say the answer kept from asking about rs before, if there is one: so
        that it is not paid for again."""
        before = self.state.latest(rs[0].job.id, kind)
        if not before:
            return False
        self.say(f'Asked before, at {before["when"]}, for {before["cost"]:.2f}. The earlier '
                 f'answer follows; to ask again, type "{word} {rs[0].job.id} again".', '',
                 *before['lines'])
        return True

    # Free: what the tree and the records found, and what the agents said.

    # Agreeing: a person's tick on each group whose result they agree with.

    @staticmethod
    def result_of(r):
        """What a tick agrees with of r: its verdict, the record it places it in, and the
        PR under test found to cause it: a tick is lost once that changes."""
        return ' '.join(str(part) for part in (r.verdict, placed(r) or '',
                                                r.blamed[0][0] if r.blamed else '') if part)

    def agreed(self, rs):
        """True if the person agreed with the result of every job of rs, as it is."""
        return all((self.state.agreed.get(r.job.id) or {}).get('result') == self.result_of(r)
                   for r in rs)

    def unagreed(self):
        """The numbers of the groups the person has not agreed with yet."""
        return [n for n, (_, rs) in self.numbered() if not self.agreed(rs)]

    def agree(self, rs, on=True):
        """Tick rs as agreed with, as it is now; or not, with on false."""
        for r in rs:
            if on:
                self.state.agreed[r.job.id] = {
                    'result': self.result_of(r), 'by': getpass.getuser(),
                    'when': datetime.datetime.now().isoformat(timespec='seconds')}
            else:
                self.state.agreed.pop(r.job.id, None)
        self.state.save()

    def done(self):
        """True once the run is triaged and the person agreed with every group: what W
        waits for before it wraps the run up."""
        return bool(getattr(self.session, 'triaged', True)) and not self.unagreed()

    # Ignoring: a run the person found not valid, in a review of several runs.

    def ignored(self):
        """True if the person ignored the run in the review of several runs it is one
        of."""
        return bool(self.state.ignored)

    def ignore(self, on=True):
        """Ignore the run in the review of several runs it is one of, as not valid: its
        failures leave the summary of the runs, and the approval on their QA tracker no
        longer waits for it; or, with on false, count it again. Kept with the review."""
        self.state.ignored = {'by': getpass.getuser(),
                              'when': datetime.datetime.now().isoformat(timespec='seconds')
                              } if on else None
        self.state.save()

    def qa_waits(self):
        """[(run, why)] of the runs the approval on the run's QA tracker waits for, in a
        review of several runs: of the runs one approval covers, this one and those
        together gives, each that is neither ignored nor done. [] in a review of one
        run, whose QA tracker is approved when the person says."""
        if not self.together:
            return []
        left = []
        for review in [self, *self.together()]:
            if review.ignored() or review.done():
                continue
            if not getattr(review.session, 'triaged', True):
                why = 'still being triaged'
            else:
                n = len(review.unagreed())
                why = f'{n} group{"" if n == 1 else "s"} not agreed with yet'
            left.append((review.session.run, why))
        return left

    def qa_posted(self):
        """(where, when) of the approval posted on the run's QA tracker: from this run's
        review or, in a review of several runs, from another run's that one approval
        covers; None if it was not."""
        for review in [self, *(self.together() if self.together else [])]:
            found = review.posted_for_run().get('qa')
            if found:
                return found
        return None

    def do_agree(self, arg):
        """agree N [off]: tick group N as agreed with, its result as it is now, to
        remember where you got to; off takes the tick off. A tick goes when the
        group's result changes. done (W on the full screen) waits for every group's."""
        rs, rest = self.group(arg)
        on = rest.strip() != 'off'
        self.agree(rs, on)
        left = len(self.unagreed())
        self.say(f'Group {arg.split()[0]}: ' + ('agreed' if on else 'not agreed') +
                 f'; {left} group{"" if left == 1 else "s"} not agreed yet.')

    def do_summary(self, arg):
        """summary: the groups of jobs, numbered, and what the agents have cost."""
        lines = report.summary(self.session.run, self.results, self.session.header,
                               numbered={r.job.id: n for n, (_, rs) in self.numbered()
                                         for r in rs})
        self.say(*lines[:-1], self.spent())
        if self.session.known:
            self.say('', *report.compared(self.results, self.session.known,
                                          'Against the known answers'))

    do_s = do_summary

    def answers(self, job_id):
        """The lines for what the agents said about a job, newest first, and the
        discussion of it."""
        lines = []
        for talk in reversed(self.state.discussions.get(job_id, [])):
            if not talk['turns']:
                continue
            lines += [f'The discussion with {readable(talk["agent"])}:', '']
            for turn in talk['turns']:
                lines += [f'{turn["who"]}:', *[f'  {line}' for line in turn['text'].split('\n')],
                          '']
        for answer in reversed(self.state.answers.get(job_id, [])):
            if answer['kind'] == 'discussion':
                continue
            answer = expand(answer)
            lines += [f'From {KINDS[answer["kind"]]} ({readable(answer["agent"])}), '
                      f'{answer["when"]}, '
                      f'for {answer["cost"]:.2f}:', '', *answer['lines']]
            if answer['steps']:
                lines += ['', 'How it got there:', *answer['steps']]
            lines.append('')
        return lines

    def do_history(self, arg):
        """history [on|off]: whether show gives the history too: what the agents said
        before, and the discussions, and, where the analyst or the judge has explained
        the failure, what the tree and the records found. Off at first; without on or
        off, it turns it the other way."""
        word = arg.strip().lower()
        if word not in ('', 'on', 'off'):
            self.say('history on, history off, or history to turn it the other way.')
            return
        self.history = word == 'on' if word else not self.history
        self.say('History on: show gives what the agents said before, and what the tree '
                 'and the records found.' if self.history else
                 'History off: show gives the latest explanation, or, where no agent has '
                 'given one, what the tree and the records found.')

    def do_show(self, arg):
        """show N: group N's first job: first what it failed on, in a line, and why, as
        the analyst or the judge last told it, step by step; then where its logs are.
        Where no agent has told it, what the tree and the records decided, with the
        lines they read. With history on, also what the agents said before, and what
        the tree and the records decided where an agent told it. N can also be a job
        id."""
        rs, _ = self.group(arg)
        r = rs[0]
        self.say(report.headline(r), '')
        if r.suspects and not r.blamed:
            pr, path = r.suspects[0]
            placed = r.problem.label if r.problem else r.verdict
            self.say(f'Maybe caused by {pr}, a PR under test: it changes {path}, which '
                     f'{"this job" if len(rs) == 1 else "these jobs"} ran. Otherwise '
                     f'{"it is" if len(rs) == 1 else "they are"} {placed}, as above.',
                     f'Once you have checked that {pr} did not cause '
                     f'{"it" if len(rs) == 1 else "them"}, press space ("not the PR"). '
                     f'{"It" if len(rs) == 1 else "They"} will stay {placed}, and the wiki '
                     f'will list {pr} as unrelated.', '')
        told = next((a for a in (r.analysis, r.agent, r.opinion)
                     if pack.told(a) or (a or {}).get('summary')), None)
        if told:
            standing = self.standing(told) if told is r.analysis else None
            self.say(f'Why, according to the analyst ({readable(told.get("analyst"))}):'
                     if told is r.analysis else
                     f'Why, according to the judge ({readable(told.get("judge"))}):',
                     *([standing] if standing else []), *report.told_text(told), '')
        else:
            self.say('Run judge (j) for a step-by-step explanation of why it is this.', '')
        self.say(*self.advice(rs))
        start = report.start(r).strip(' ()')
        self.say('─' * 40, '',
                 f'Jobs: {", ".join(o.job.id for o in rs)}',
                 f'Description: {r.job.description}',
                 f'Failure: {r.job.reason or r.job.status}',
                 f'Archive: {places.archive()}/{self.session.run}/{r.job.id}/',
                 *([f'Start reading at {start}'] if start else []), '')
        said = self.answers(r.job.id)
        if said and self.history:
            self.say('What the agents said, newest first:', *said, '─' * 40, '')
        if self.history or not told:
            if r.finding:
                self.say('What the tree found:', *r.finding.lines(200), '')
            # What the records decided, with the lines their checks found: after the
            # tree's answers, which the explanation has given.
            decided = report.decisions(r)
            first = next((i for i, line in enumerate(decided)
                          if line.startswith(('  record', '  no record', '  =>'))),
                         len(decided))
            self.say(*decided[first:])
        # The rest is history: the explanation above stands for it.
        hidden = [] if self.history else \
            (['what the agents said before'] if said else []) + \
            (['what the tree and the records found'] if told else [])
        if hidden:
            self.say(f'Left out: {" and ".join(hidden)}. Press h (or type history) to show '
                     'them.', '')
        self.say(*[f'Note: {n}' for n in r.notes])

    def advice(self, rs):
        """The lines that say what the agents recommend doing next about group rs, and how:
        asking the analyst, if the judge recommends it, and the tracker issue the analyst
        suggests raising; [] for neither. A blank line ends each."""
        number = self.number_of(rs)
        lines = []
        why = report.recommended_analyst(rs[0])
        if why:
            lines += [*report.analyst_advice(why, number), '']
        raising = self.raising(rs)
        if raising:
            lines += [*report.raise_advice(raising, number), '']
        return lines

    def do_files(self, arg):
        """files N [glob]: the files in the archive of group N's first job, such as
        files 3 remote/*/log/*. Without a glob, the top and the daemons' logs."""
        rs, pattern = self.group(arg)
        files = self.session.files[rs[0].job.id]
        for glob in [pattern] if pattern else ['*', 'remote/*/log/*']:
            self.say(*[f'{rel}  {size}' for rel, size in files.glob(glob)])

    def do_grep(self, arg):
        """grep N REGEX [glob]: the lines of the files of group N's first job that
        REGEX finds (teuthology.log, or the files glob matches), up to 20 a file."""
        rs, rest = self.group(arg)
        words = shlex.split(rest)
        if not words:
            raise ValueError('give a regex to look for')
        regex, glob = re.compile(words[0]), words[1] if len(words) > 1 else 'teuthology.log'
        hits = self.session.files[rs[0].job.id].search(glob, regex, MAX_HITS)
        self.say(*[f'{h.file}:{h.line}: {h.text[:300]}' for h in hits] or ['nothing found'])

    def opening(self, arg):
        """The command that opens group N's first job's FILE at LINE in the editor, from
        "N [FILE:LINE]": by default, where its result starts."""
        rs, rest = self.group(arg)
        r = rs[0]
        words = shlex.split(rest)
        where = words[0] if words else report.start(r).strip(' ()')
        if not where:
            raise ValueError('give the file and line, such as teuthology.log:1234')
        found = re.fullmatch(r'(.+):(\d+)', where)
        rel, line = (found.group(1), int(found.group(2))) if found else (where, 1)
        files = self.session.files[r.job.id]
        if not files.glob(rel):
            raise ValueError(f'{rel} is not in the archive of job {r.job.id}: files '
                             f'{arg.split()[0]} lists its files')
        settings = getattr(self.args, 'settings', None) or {}
        return editor.argv(files, r.job, rel, line, settings.get('editor'),
                           settings.get('edit_on') == 'here',
                           getattr(self.args, 'cache', None) or self.session.out)

    def do_open(self, arg):
        """open N [FILE:LINE]: open group N's first job's FILE at LINE in your editor,
        as the details cite them, such as open 3 teuthology.log:1234; by default
        where its result starts. The editor setting says which, and where."""
        subprocess.run(self.opening(arg))

    def do_comment(self, arg):
        """comment: the draft comment for the run's QA tracker."""
        self.say(report.qa_comment(self.session.run,
                                   report.unsuspected(self.results, self.checked())))

    def do_cost(self, arg):
        """cost: what the judge and the analyst have cost, in all and in this
        review."""
        self.say(self.spent())

    def found(self, rs):
        """What is known of the failure of a group's jobs: what the analyst said of
        it last, or else what the tree found; and the lines that show it."""
        r = rs[0]
        latest = self.state.latest(r.job.id, 'lesson', 'doubt', 'discussion')
        summary = (latest or {}).get('summary') or report.what(r)
        if summary.startswith('the analyst found: '):
            summary = summary[len('the analyst found: '):]
        elif r.finding and summary.startswith(f'{r.finding.where}: '):
            summary = summary[len(r.finding.where) + 2:]
        evidence = [f'{h.file}:{h.line}: {h.text}' for step in (r.finding.steps if r.finding
                                                                 else [])
                    for h in step.evidence]
        return summary, latest, evidence

    def issue_text(self, rs, seen=False):
        """(subject, description) of a tracker issue for a group's failure, the
        description in the tracker's Textile; with seen, the description is a
        comment for the issue it is, that it was seen again. Anyone can read the
        tracker: it names no agent, and has no costs or local paths."""
        summary, latest, evidence = self.found(rs)
        r, run = rs[0], self.session.run
        suggested = None if seen else self.raising(rs)
        if suggested:
            # The analyst's own, checked: its text for the tracker, as it wrote it.
            return (self.public(rs, short_line(str(suggested['subject']).strip(), 255)),
                    self.public(rs, '_Analyzed by the qa_triage tool, with an AI analysis that '
                                    'a person checked before filing it._\n\n' +
                                str(suggested['description']).strip()))
        # What the analyst said, not the diff of the change a lesson made, nor the report
        # of its checks (with the note of what was wrong before the change too, which is
        # about keeping the library), nor what the tool said of its work.
        said = analysts_lines((latest or {}).get('lines', []))
        found = [line for line in said if line.strip() and not (
            line.startswith(('Asking ', 'Settled ', 'Wrote ', f'{r.job.id}: ')) or
            '(cost ' in line or 'analysis.md' in line)]
        told = next((a for a in (r.analysis, r.agent, r.opinion) if pack.told(a)), None)
        judged = '\n'.join(report.told_text(told)) if told else None
        # Said first, as people asked: what wrote it, a tool, and with an AI's analysis
        # where one is in it; which AI is not named, as the tool names none.
        analyzed = ('_Analyzed by the qa_triage tool' +
                    (', with an AI analysis that a person checked before filing it._'
                     if found or judged else '._'))
        runs = list(dict.fromkeys(o.job.run for o in rs))
        if len(runs) > 1:
            # The jobs of several runs, finished together (batch.py): each names its run.
            seen_in, links = f'{len(runs)} runs', [f'* {places.pulpito()}/{o.job.run}/{o.job.id}/'
                                                   for o in rs]
        else:
            seen_in, links = run, [f'* {places.pulpito()}/{run}/{o.job.id}/' for o in rs]
        lines = [analyzed, '',
                 f'Seen {"again " if seen else ""}in {len(rs)} '
                 f'job{"" if len(rs) == 1 else "s"} of {seen_in}:',
                 *links, '',
                 f'Failure: {r.job.reason or r.job.status}', '']
        if found or judged:
            # The account of the failure, if there is one: the lines a lesson said
            # before its answer are its work, not what it found.
            lines += ['What the analysis found:', '', *([judged] if judged else found), '']
        if r.finding:
            lines += ['What qa_triage\'s checks found:', '', '<pre>', *r.finding.lines(300),
                      '</pre>', '']
        if evidence:
            lines += ['The lines that show it:', '', '<pre>', *evidence, '</pre>', '']
        return self.public(rs, short_line(summary)), self.public(rs, '\n'.join(lines))

    @staticmethod
    def raising(rs):
        """The tracker issue the analyst suggested raising for rs's failure, as it was kept
        once it passed the checks (see learn.raise_faults): {subject, description,
        ...}; None if it suggested none."""
        raising = (rs[0].analysis or {}).get('raise')
        return raising if isinstance(raising, dict) and str(raising.get('subject') or '') \
            .strip() and str(raising.get('description') or '').strip() else None

    def public(self, rs, text):
        """text, for anyone to read: naming no agent that said it."""
        r, latest = rs[0], self.state.latest(rs[0].job.id, 'lesson', 'doubt', 'discussion')
        names = {n for n in ((latest or {}).get('agent'), (r.agent or {}).get('judge'),
                             (r.opinion or {}).get('judge'), (r.analysis or {}).get('analyst'),
                             self.analyst and self.analyst.name,
                             self.judge and self.judge.name) if n}
        for name in sorted(names, key=len, reverse=True):
            text = text.replace(name, 'the analysis')
        return text

    # Updating the records outside qa_triage: the PRs and the tracker.

    def ways(self, rs):
        """The ways to update the records outside qa_triage about the failure of rs's
        jobs, the recommended one first: [{way, number, says, recommended, posted}],
        way pr (a comment on a PR under test), tracker (a comment on a tracker issue,
        that it was seen again) or issue (a new tracker issue); number the PR's or the
        issue's, or None for one the person names; posted, when it was posted, if it
        was. A PR the analyst found caused it is told first; then the tracker issue it
        is, and for a new failure, a new issue."""
        r, found = rs[0], []
        pr = self.blamed_pr(r)
        if pr:
            found.append({'way': 'pr', 'number': pr, 'says': f'Comment on PR #{pr}, which '
                          'the analyst found caused it, to explain the failure to its developer'})
        if r.problem and db.is_pr(r.problem.id):
            found.append({'way': 'pr', 'number': r.problem.id[2:],
                          'says': f'Comment on PR #{r.problem.id[2:]}, whose record placed it: '
                                  'to say it was seen again, and why'})
        issue = self.tracker_issue(r)
        if issue:
            # As people mostly write it: the jobs, as /a/ paths; or with what was found.
            found.append({'way': 'jobs', 'number': issue,
                          'says': f'Comment on tracker issue {issue}, which this failure matches: just '
                                  'the jobs, as /a/ paths'})
            found.append({'way': 'tracker', 'number': issue,
                          'says': f'Comment on tracker issue {issue}, which this failure matches: the '
                                  'jobs and what was found (the analysis, the checks and the lines)'})
        if not r.problem:
            found.append({'way': 'issue', 'number': None,
                          'says': 'Open a new tracker issue in '
                                  f'{self.tracker_project()}, filled in, to create there'})
        if not any(w['way'] == 'pr' for w in found) and self.under_test():
            found.append({'way': 'pr', 'number': None,
                          'says': 'Comment on a PR under test (you choose which)'})
        if not issue:
            found.append({'way': 'tracker', 'number': None,
                          'says': 'Comment on a tracker issue (you name it)'})
        posted = {a.get('summary'): a['when'] for a in self.state.answers.get(r.job.id, [])
                  if a['kind'] in ('posted', 'filed')}
        opened = next((a['when'] for a in reversed(self.state.answers.get(r.job.id, []))
                       if a['kind'] == 'opened'), None)
        for w in found:
            # Either comment on a tracker issue is the comment on it.
            w['posted'] = posted.get(f'{"tracker" if w["way"] == "jobs" else w["way"]} '
                                     f'{w["number"]}') or \
                (posted.get('issue None') if w['way'] == 'issue' else None)
            # The link of a new issue was opened: not posted, as nothing is made until the
            # person creates it on the tracker.
            w['opened'] = opened if w['way'] == 'issue' else None
        # The first not posted already, of those for a PR or an issue it names; where the
        # analyst suggested a new issue, that one.
        first = next((w for w in found if w['number'] or w['way'] == 'issue'), None)
        if self.raising(rs):
            first = next((w for w in found if w['way'] == 'issue'), first)
        for w in found:
            w['recommended'] = w is first and not w['posted']
        return found

    def blamed_pr(self, r):
        """The number of the PR under test an analyst found caused r's failure, or None."""
        for pr, _, _ in r.blamed:
            number = re.search(r'(\d+)', str(pr))
            if number:
                return number.group(1)
        pr = (r.analysis or {}).get('pr')
        number = re.search(r'(\d+)', str(pr)) if pr and not self.standing(r.analysis) else None
        return number.group(1) if number else None

    def tracker_issue(self, r):
        """The number of the tracker issue r's failure is, as its record or an analyst
        says; None if none is known."""
        if r.problem and str(r.problem.id).isdigit():
            return r.problem.id
        said = str((r.analysis or r.agent or {}).get('problem') or '')
        return said if said.isdigit() else None

    def draft(self, rs, way, number=None):
        """(subject, text) of way's update about rs's failure (see ways), to post:
        subject only for a new issue."""
        if way == 'issue':
            return self.issue_text(rs)
        if way == 'tracker':
            return None, self.issue_text(rs, seen=True)[1]
        if way == 'jobs':
            return None, self.jobs_text(rs)
        if way == 'pr':
            return None, self.pr_text(rs, number)
        raise ValueError(f'the ways are {", ".join(WAYS)}')

    def pr_text(self, rs, number):
        """A comment for PR number about rs's failure, for its developer, in GitHub's
        Markdown: what failed in the run, why, and how to check it, with the lines of
        the logs that show it."""
        r, run = rs[0], self.session.run
        caused = number and number == self.blamed_pr(r)

        def jobs(run, rs):
            shown = ', '.join(f'[{o.job.id}]({places.pulpito()}/{run}/{o.job.id}/)'
                              for o in rs[:5])
            return (f'{len(rs)} job{"" if len(rs) == 1 else "s"} ({shown}'
                    f'{", ..." if len(rs) > 5 else ""})')
        runs = list(dict.fromkeys(o.job.run for o in rs))
        if len(runs) > 1:
            # The jobs of several runs, finished together (batch.py): each run's own.
            lines = [('QA runs that test this PR failed, and the failure looks like it was '
                      'caused by this PR' if caused else 'QA runs that test this PR failed in '
                      'a way that may be related to it') + ':', '',
                     *[f'- [{each}]({places.pulpito()}/{each}/): '
                       f'{jobs(each, [o for o in rs if o.job.run == each])}' for each in runs],
                     '']
            run = r.job.run
        else:
            lines = [(f'A QA run that tests this PR failed, and the failure looks like it was '
                      'caused by this PR' if caused else 'A QA run that tests this PR failed in '
                      'a way that may be related to it') + f': [{run}]({places.pulpito()}/{run}/), '
                     f'{jobs(run, rs)}.', '']
        lines += [f'**The failure:** `{r.job.reason or r.job.status}`', '']
        told = next((a for a in (r.analysis, r.agent, r.opinion) if pack.told(a)), None)
        if told:
            lines += ['**Why:**', '', str(told.get('explanation') or told.get('summary') or
                                          '').strip(), '']
            steps = pack.steps(told)
            if steps:
                lines += ['**How to check it:**', '']
            for n, step in enumerate(steps, 1):
                title = str(step.get('title') or '').strip().rstrip('.')
                lines.append(f'{n}. ' + (f'**{title}.** ' if title else '') + ' '.join(
                    t for t in (str(step.get('do') or '').strip(),
                                str(step.get('finds') or '').strip()) if t))
                quoted = []
                for q in step.get('evidence') or []:
                    if isinstance(q, dict):
                        rows = q.get('lines') or []
                        where = q.get('at') or (f'{rows[0][0]}:{rows[0][1]}' if rows
                                                else q.get('file'))
                        quoted.append(f'{where}: {short_line(rows[0][2] if rows else str(q.get("text", "")), 300)}')
                if quoted:
                    lines += ['   ```', *[f'   {q}' for q in quoted], '   ```']
            lines.append('')
        else:
            summary, _, _ = self.found(rs)
            lines += [f'**What was found:** {summary}', '']
        lines += [f'The job\'s logs: {places.archive()}/{run}/{r.job.id}/', '',
                  '_Found by qa_triage\'s automated triage of the run. Please check the lines '
                  'it quotes in the logs._']
        return self.public(rs, '\n'.join(lines))

    def post(self, rs, way, number=None, text=None, subject=None, kind='product',
             parts=None):
        """Post way's update about rs's failure (see ways), where anyone can read it:
        its draft, or text (and subject, for a new issue) if given. A line that says
        where it went. parts, for the jobs of several runs finished together (batch.py):
        [(a run's review, its results)], each kept as posted in its own review."""
        if way == 'issue':
            # Nothing is created through the API: a link to the tracker's new-issue form.
            return self.file(rs, kind, subject, text, parts)
        number = str(number or '').lstrip('#')
        if not number.isdigit():
            raise ValueError(f'give the number of the {"PR" if way == "pr" else "tracker issue"}')
        text = text or self.draft(rs, way, number)[1]
        if way == 'pr':
            try:
                url = self.comment_pr(number, text)
            except (urllib.error.URLError, OSError, subprocess.SubprocessError) as e:
                raise ValueError(f'GitHub did not take it: {e}') from e
            line = f'Commented on PR #{number}: {url}'
        elif way in ('tracker', 'jobs'):
            key = self.tracker_key()
            if not key:
                raise ValueError('no API key for the tracker: set REDMINE_API_KEY, set the '
                                 'tracker_key setting to a file containing it, or put it in '
                                 '~/.redmine_key')
            try:
                url = self.comment_issue(key, number, text)
            except (urllib.error.URLError, OSError) as e:
                raise ValueError(f'the tracker did not take it: {e}') from e
            line = f'Commented on tracker issue {number}: {url}'
        else:
            raise ValueError(f'the ways are {", ".join(WAYS)}')
        self.say(line)
        for review, its in parts or [(self, rs)]:
            review.state.keep(its, 'posted', 'a reviewer', 0, [line], paid=False,
                              summary=f'{"tracker" if way == "jobs" else way} {number}')
        return line

    def do_update(self, arg):
        """update N: the ways to update the records outside qa_triage about group N's
        failure, the recommended one first: a comment on the PR under test that caused
        it, explaining it to its developer; a comment on the tracker issue it is, that
        it was seen again, and why; or a new tracker issue. draft N WAY [NUMBER] shows
        each, and post N WAY [NUMBER] posts it. Free."""
        rs, _ = self.group(arg)
        self.say(f'Ways to update the records about group {arg.split()[0]}, the '
                 'recommended one first:')
        for w in self.ways(rs):
            self.say(f'  {w["way"]}{" " + w["number"] if w["number"] else ""}: {w["says"]}' +
                     (' (recommended)' if w['recommended'] else '') +
                     (f' (posted {w["posted"]})' if w['posted'] else '') +
                     (f' (link opened {w["opened"]})' if w.get('opened') else ''))

    def do_draft(self, arg):
        """draft N pr|tracker|issue [NUMBER]: what that update about group N's failure
        says (see update), as it would be posted: to the PR or the tracker issue
        NUMBER, by default the one update names. Free."""
        rs, way, number = self._way(arg)
        subject, text = self.draft(rs, way, number)
        self.say(*([f'Subject: {subject}', ''] if subject else []), *text.split('\n'))

    def do_post(self, arg):
        """post N pr|tracker|issue [NUMBER]: post that update about group N's failure
        (see update and draft), where anyone can read it: a comment on the PR on GitHub
        (with gh, signed in, or a GitHub token), or on the tracker issue (with the
        tracker's API key). For issue, nothing is posted: it gives the link to the
        tracker's new-issue form, filled in, as file does."""
        rs, way, number = self._way(arg)
        self.post(rs, way, number)

    def _way(self, arg):
        """(results, way, number) that "N WAY [NUMBER]" names: by default the number
        update names for the way."""
        rs, rest = self.group(arg)
        words = rest.split()
        if not words or words[0] not in WAYS:
            raise ValueError(f'give the way: {", ".join(WAYS)} (update lists them)')
        way = words[0]
        number = next((w.lstrip('#') for w in words[1:] if w.lstrip('#').isdigit()), None) or \
            next((w['number'] for w in self.ways(rs) if w['way'] == way and w['number']), None)
        if way != 'issue' and not number:
            raise ValueError(f'give the number of the {"PR" if way == "pr" else "tracker issue"}')
        return rs, way, number

    # The whole run's updates at once: every known issue it saw again, and the PRs.

    def seen_issues(self):
        """The tracker issues the run's groups are placed in, apart from those a PR under
        test caused, each once, in the groups' order: those sightings asks the tracker
        about (see resolved_after_run)."""
        seen = []
        for _, (_, rs) in self.numbered():
            issue = self.tracker_issue(rs[0])
            if issue and not self.blamed_pr(rs[0]) and issue not in seen:
                seen.append(issue)
        return seen

    def sightings(self, news=False):
        """[(tracker issue, [the groups' numbers], their results, the comment, when it
        was posted or None)] of the tracker issues the run's failures are, apart from
        those a PR under test was found to cause: a comment for each, that the run saw
        it again, with its jobs as /a/ paths, as people write them. With news, those
        resolved after the run began are left out too: it saw them before their fix,
        which tells their people nothing (see resolved_after_run)."""
        issues = {}
        for n, (_, rs) in self.numbered():
            r = rs[0]
            issue = self.tracker_issue(r)
            if issue and not self.blamed_pr(r) and not (news and
                                                        self.resolved_after_run(issue)):
                issues.setdefault(issue, []).append((n, rs))
        found = []
        for issue, groups in issues.items():
            text = self.jobs_text([r for _, rs in groups for r in rs])
            posted = next((a['when'] for _, rs in groups
                           for a in self.state.answers.get(rs[0].job.id, [])
                           if a['kind'] == 'posted' and a.get('summary') == f'tracker {issue}'),
                          None)
            found.append((issue, [n for n, _ in groups], [rs for _, rs in groups], text,
                          posted))
        return found

    def resolved_after_run(self, issue):
        """The day tracker issue was resolved (closed), if that was after the run
        began, so that the run saw it before its fix; None if it is open, was closed
        before the run, or the tracker cannot say. Asked once a review. Only a run of
        main: an issue's fix is merged to main first, and a release's run, of its
        backports, may lack it still, so that its people want the sighting."""
        if issue not in self._resolved:
            began, day = self.began(), None
            try:
                got = self.read_issue(issue) if began and \
                    self.wiki_page_name() == 'MAIN' else None
                closed = got and (got.get('status') or {}).get('is_closed') and \
                    got.get('closed_on')
                if closed and closed[:10] + 'T' + closed[11:19] > began:
                    day = closed[:10]
            except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError):
                pass
            self._resolved[issue] = day
        return self._resolved[issue]

    def jobs_text(self, results):
        """A comment for the tracker issue results' failure is, that the run saw it
        again: only its jobs, as /a/ paths, as people write them, and if it was seen
        again after its fix, that. The jobs of several runs, finished together
        (batch.py), each name their own run."""
        several = len({r.job.run for r in results}) > 1
        lines = [f'/a/{r.job.run if several else self.session.run}/{r.job.id}' for r in results]
        after = next((r for r in results if r.verdict == 'seen-after-fix' and r.notes), None)
        if after:
            lines += ['', after.notes[-1][0].upper() + after.notes[-1][1:] if after.uncovered
                      else f'Seen again after its fix: {after.notes[-1]}']
        return '\n'.join(lines)

    def do_sightings(self, arg):
        """sightings [post]: the comment for each tracker issue the run's failures are,
        apart from those a PR under test caused: that the run saw it again, with its
        jobs, as /a/ paths. With post, each not posted yet is posted, where anyone can
        read it, with the tracker's API key. Free."""
        found = self.sightings()
        if not found:
            self.say('No group is placed in a tracker issue, other than any caused by a PR '
                     'under test.')
            return
        if arg.strip() != 'post':
            for issue, numbers, _, text, posted in found:
                before = self.resolved_after_run(issue)
                self.say(f'Tracker issue {issue}, group{"" if len(numbers) == 1 else "s"} '
                         f'{", ".join(map(str, numbers))}' +
                         (f': posted {posted}' if posted else
                          f': left out. It was resolved on {before}, after the run began, so '
                          'the run saw it before its fix' if before else ':'), *(
                             f'    {line}' for line in text.split('\n')), '')
            self.say('Run "sightings post" to post those not yet posted.')
            return
        found = self.sightings(news=True)
        key = self.tracker_key()
        if not key:
            raise ValueError('no API key for the tracker: enter one on the setup page (o), '
                             'which explains how to make it')
        done, failed = 0, []
        todo = [f for f in found if not f[4]]
        for k, (issue, _, groups, text, _) in enumerate(todo, 1):
            # How far it has got, for the review's screen while it posts.
            self.say(f'Comment {k} of {len(todo)}: tracker issue {issue}')
            try:
                url = self.comment_issue(key, issue, text)
            except (urllib.error.URLError, OSError, ValueError) as e:
                failed.append(f'Tracker issue {issue}: the tracker did not take it: {e}')
                continue
            line = f'Commented on tracker issue {issue}: {url}'
            self.say(line)
            for rs in groups:
                self.state.keep(rs, 'posted', 'a reviewer', 0, [line], paid=False,
                                summary=f'tracker {issue}')
            done += 1
        self.say(*failed, f'Posted {done} of {len(todo)} comments on tracker issues the run '
                          'saw again.')

    def approval(self):
        """(the comment, [(PR, why it is approved or not, True if it is)]) for the PRs
        the run tests, "Rados approved", with a link to the run's section of the RADOS
        wiki, as people write it: those merged into the build it ran, if the ceph clone
        shows them, else those its QA tracker lists, apart from any an analysis found
        caused a failure."""
        return f'{places.approved()}: {self.wiki_link()}', self.approval_rows()

    def approval_rows(self):
        """[(PR, why it is approved or not, True if it is)] of the PRs the run tests (see
        approval)."""
        prs = self.under_test()
        merged = {n for n, how in prs.items() if any(h.startswith('merged into') for h in how)}
        caused = {}
        for n, (_, rs) in self.numbered():
            pr = self.blamed_pr(rs[0])
            if pr:
                caused.setdefault(pr, []).append(n)
        suspected, rows = self.suspected(), []
        for number, how in prs.items():
            if merged and number not in merged:
                rows.append((number, 'its QA tracker lists it, but it is not merged into the '
                                     'build the run tested, so it is left out', False))
            elif number in caused:
                groups = caused[number]
                rows.append((number, f'an analysis found it caused group'
                                     f'{"" if len(groups) == 1 else "s"} '
                                     f'{", ".join(map(str, groups))}, so it is left out', False))
            else:
                ran = [g for g in suspected.get(number, []) if g not in caused.get(number, [])]
                rows.append((number, '; '.join(how) + (
                    f'; the jobs of group{"" if len(ran) == 1 else "s"} '
                    f'{", ".join(map(str, ran))} ran a file it changes' if ran else ''), True))
        return rows

    def wiki_page_name(self):
        """The RADOS wiki's page for the run's base branch: MAIN, TENTACLE, ..."""
        found = baseline.parts(self.session.run)
        return places.wiki_page(baseline.base_of(found[2] if found else 'main'))

    def wiki_link(self):
        """The link to the run's section of the RADOS wiki, as people write it: the
        section is headed by the run's QA tracker."""
        qa = self.qa_tracker()
        if not qa:
            raise ValueError('no QA tracker is known for this run, and its section of '
                             'the RADOS wiki is titled with the QA tracker')
        return f'{places.wiki()}/{self.wiki_page_name()}#{places.wiki_anchor(qa)}'

    def posted_for_run(self):
        """{what: (where it was posted, when)} of the run's own updates, posted once
        each: the approval on a PR ("pr N"), and its QA tracker's approval ("qa")."""
        try:
            with open(os.path.join(self.session.out, 'posted.json')) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _posted(self, what, where):
        done = self.posted_for_run()
        done[what] = (where, datetime.datetime.now().isoformat(timespec='seconds'))
        os.makedirs(self.session.out, exist_ok=True)
        with open(os.path.join(self.session.out, 'posted.json'), 'w') as f:
            json.dump(done, f, indent=1)

    def approved(self):
        """{PR: (where the approval was posted, when)} of those posted for this run."""
        return {what[3:]: done for what, done in self.posted_for_run().items()
                if what.startswith('pr ')}

    def do_approvals(self, arg):
        """approvals [post]: "Rados approved", with a link to the run's section of the
        RADOS wiki, for each PR the run tests: those merged into the build it ran,
        apart from any an analysis found caused a failure. With post, it is posted on
        each not posted yet, where anyone can read it, with gh or a GitHub token. Post
        the run's wiki section (wiki) first: the link goes to it. Free."""
        text, rows = self.approval()
        done = self.approved()
        if arg.strip() != 'post':
            self.say(f'The comment: {text}', '')
            for number, why, ok in rows:
                self.say(f'#{number}  {"approve" if ok else "leave out"}: {why}' +
                         (f' (posted {done[number][1]})' if number in done else ''))
            self.say('', 'Run "approvals post" to post it on the PRs to approve that have '
                         'not been posted yet. The link goes to the run\'s wiki section, so '
                         'post that first (wiki).')
            return
        posted, failed = 0, []
        todo = [number for number, _, ok in rows if ok and number not in done]
        for k, number in enumerate(todo, 1):
            self.say(f'Approval {k} of {len(todo)}: PR #{number}')
            try:
                url = self.comment_pr(number, text)
            except (urllib.error.URLError, OSError, ValueError,
                    subprocess.SubprocessError) as e:
                failed.append(f'PR #{number}: GitHub did not take it: {e}')
                continue
            self._posted(f'pr {number}', url)
            self.say(f'Approved PR #{number}: {url}')
            posted += 1
        self.say(*failed, f'Posted the approval on {posted} of the {len(todo)} PRs to approve.')

    def do_issue(self, arg):
        """issue N: a draft tracker issue for group N's failure: its subject, what
        failed and why, as the analyst suggested or, without its suggestion, as the
        analysis or the tree found it, the lines that show it, and the jobs. file N
        gives the link to create it with."""
        rs, _ = self.group(arg)
        subject, description = self.issue_text(rs)
        self.say(f'Subject: {subject}', '', 'Description:', '', *description.split('\n'))

    # Filing it.
    comment_issue = staticmethod(comment_issue)
    comment_pr = staticmethod(comment_pr)

    def tracker_key(self):
        settings = getattr(self.args, 'settings', None) or {}
        return tracker_key(settings.get('tracker_key'))

    def tracker_project(self):
        return (getattr(self.args, 'settings', None) or {}).get('tracker_project') or \
            places.tracker_project()

    def do_file(self, arg):
        """file N: a new tracker issue for group N's failure (see issue): its subject and
        description in full, then a link that opens the tracker's new-issue form in the
        project the tracker_project setting names (default: rados), filled in with
        them. Nothing is created by qa_triage: you create the issue on the tracker, which
        needs you signed in there, not an API key. Then keep a record for it with
        track N NUMBER."""
        rs, _ = self.group(arg)
        self.file(rs)

    def new_issue(self, rs, subject=None, description=None):
        """The new tracker issue for the failure of rs's jobs, its draft (see issue), or
        subject and description if given, as {subject, description, link, shown, cut,
        project}: link opens the tracker's new-issue form filled in (None where the tracker
        is not a Redmine), shown is the description it fills in, and cut says whether that
        is less than the whole description (the person has the rest to paste). Nothing is
        made on the tracker, and nothing kept."""
        if rs[0].problem:
            raise ValueError(f'it is placed in {rs[0].problem.id} already')
        drafted = self.issue_text(rs)
        subject, description = subject or drafted[0], description or drafted[1]
        project = self.tracker_project()
        link, shown, cut = places.new_issue_link(subject, description, project)
        return {'subject': subject, 'description': description, 'link': link,
                'shown': shown, 'cut': cut, 'project': project}

    def mark_opened(self, rs):
        """Keep that the link of a new issue for rs's failure was given to the person:
        the way is not marked posted, as nothing is made until they create the issue."""
        line = f'Opened the tracker\'s new-issue form for it, in {self.tracker_project()}'
        self.state.keep(rs, 'opened', 'a reviewer', 0, [line], paid=False,
                        summary='issue None')

    def record_how(self, rs):
        """The lines that say how to keep a record for the issue made from the link."""
        group = self.number_of(rs) if rs and len(rs) == len(self.group_of(rs[0])) else None
        return [f'Once you have created it, keep a record for it, so the tool places these '
                f'jobs itself: {"track " + str(group) + " NUMBER" if group else "track N NUMBER"}'
                ' in the terminal review; i, then "Keep a record for a tracker issue you '
                'filed by hand", in the full-screen review; "Keep a record for the issue you '
                'filed", beside "Open the new-issue form", in the web review.']

    def file(self, rs, kind=None, subject=None, description=None, parts=None):
        """Give the person a new issue for the failure of rs's jobs, its draft (see
        issue), or subject and description if given: the whole text, and a link that
        opens the tracker's new-issue form filled in. Nothing is created through the
        tracker's API; kind is no longer used. A line that says where the link goes.
        parts, for the jobs of several runs (see post), each kept in its own review."""
        info = self.new_issue(rs, subject, description)
        self.say(f'Subject: {info["subject"]}', '', 'Description:', '',
                 *info['description'].split('\n'), '')
        if not info['link']:
            line = (f'No link can be made for a {places.tracker_kind()} tracker: copy the '
                    f'subject and description above into a new issue in {info["project"]}.')
            self.say(line)
            return line
        if info['cut']:
            self.say('The link is too long for the whole description: the form is filled in '
                     'with the first part, ending with a line that says to paste the rest. '
                     'Copy the whole description above and paste it there.')
        line = f'Open this to create the issue, filled in: {info["link"]}'
        self.say(line, *self.record_how(rs))
        for review, its in parts or [(self, rs)]:
            review.mark_opened(its)
        return line

    def do_wiki(self, arg):
        """wiki: the run's section for the RADOS team's wiki of reviewed runs
        (https://tracker.ceph.com/projects/rados/wiki/MAIN, or the page of the run's
        base branch), in its Textile, to paste there, at the top of its runs; it is in
        drafts/wiki.textile too."""
        titles = self.tracker_titles()
        self.say(*report.wiki(self.session.run,
                              report.unsuspected(self.results, self.checked()),
                              self.session.header, titles, self.opened()).split('\n'))

    def broad_leaf(self, rs):
        """A phrase for how broad the leaf of the tree rs's first job ends at is, if it
        is a broad one (breadth.py), for the person to know a lesson there splits it and
        costs more; '' if it is not."""
        r = rs[0] if rs else None
        where = r.finding.where if r is not None and r.finding else None
        return breadth.describe(where, self.session.triage.problems) if where else ''

    def lesson_cost(self, rs=None):
        """What one lesson of the analyst's may cost at most, for the question that asks
        before it spends: the learn_budget setting, in the analyst's unit; and, for the
        group rs, if its tree ends at a broad leaf, that the lesson is asked to split it,
        reading earlier jobs' logs, and may cost twice that."""
        budget = getattr(self.args, 'learn_budget', None)
        unit = self.units.get(self.analyst.name, 'of its own unit') if self.analyst \
            else 'of its own unit'
        broad = self.broad_leaf(rs) if rs else ''
        if broad:
            return (f'{broad[0].upper()}{broad[1:]}. The analyst is asked to split it, '
                    'reading earlier jobs\' logs, which costs more' +
                    (f', up to {budget * SPLIT_BUDGET:g} {unit}.' if budget else '.'))
        return (f'Each lesson costs up to {budget:g} {unit}.' if budget else
                f'There is no limit on what a lesson costs, in {unit}. Set one with the '
                'learn_budget setting.')

    def checked(self):
        """The ids of the jobs a PR under test may have failed that the person agreed
        with as placed: they checked that the PR did not, and the wiki and the QA comment
        list them as unrelated."""
        return {r.job.id for r in self.results
                if r.suspects and not r.blamed and self.agreed([r])}

    def began(self, run=None):
        """When the run, or run, began, as the tracker writes times
        ('2026-11-02T06:28:21'), from its name; None if its name does not say."""
        m = re.search(r'-(\d{4}-\d{2}-\d{2})_(\d{2}:\d{2}:\d{2})-', run or self.session.run)
        return f'{m.group(1)}T{m.group(2)}' if m else None

    def opened(self, runs=None, created=None):
        """The ids of the records whose tracker issues were opened after the run began,
        of those tracker_titles read, but those the memory says people placed another
        run's jobs in: the problems the run found, for the wiki; None if the tracker
        gave none, or the run's name does not say when it began. For the section of
        several runs finished together (batch.py): runs, and created, {record id: when
        its issue was opened} of their records; an issue opened after the first of them
        began, and with no jobs of other runs."""
        runs = runs or [self.session.run]
        created = self._created if created is None else created
        began = min(filter(None, map(self.began, runs)), default=None)
        if not began or not any(created.values()):
            return None
        elsewhere = self.seen_elsewhere(runs)
        return {pid for pid, when in created.items()
                if when and when[:10] + 'T' + when[11:19] > began and
                str(pid) not in elsewhere}

    def memory_dir(self):
        """The library's memory, beside its labels; None without them."""
        labels = getattr(self.args, 'labels', None)
        return labels and os.path.join(os.path.dirname(os.path.abspath(labels)), 'memory')

    def seen_elsewhere(self, runs=None):
        """The tracker issues the memory says people placed jobs of runs other than
        this one, or than runs, in."""
        runs = runs or [self.session.run]
        try:
            found = memory.sightings(self.memory_dir())
        except (OSError, ValueError, yaml.YAMLError):
            return set()
        return {issue for issue, theirs in found.items()
                if any(run not in runs for run in theirs)}

    def tracker_titles(self):
        """{record id: its tracker issue's own title} of the records the run's jobs are
        placed in, read from the tracker once a review; a record's own title where the
        tracker cannot say."""
        for r in self.results:
            pid = r.problem.id if r.problem else None
            if not pid or not str(pid).isdigit() or pid in self._titles:
                continue
            try:
                got = self.read_issue(pid) or {}
                self._titles[pid] = got.get('subject') or None
                self._created[pid] = got.get('created_on')
            except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError):
                self._titles[pid] = None
        return {pid: title for pid, title in self._titles.items() if title}

    # The tracker's issues, as the review changes them: for tests to fake.
    update_issue = staticmethod(update_issue)
    read_issue = staticmethod(read_issue)

    def needs_tracker_key(self):
        key = self.tracker_key()
        if not key:
            raise ValueError('no API key for the tracker: enter one on the setup page (o), '
                             'which explains how to make it')
        return key

    def qa_approval(self):
        """(the run's QA tracker issue, its author: (id, name) or None, the comment, and
        the PRs an analysis found caused a failure): to approve the run on it, as
        people do, "Rados approved", with a link to the run's wiki section; set QA
        Approved; and assigned back to its author, who built the batch."""
        qa = self.qa_tracker()
        text = f'{places.approved()}: {self.wiki_link()}'
        try:
            author = (self.read_issue(qa) or {}).get('author') or {}
        except (urllib.error.URLError, OSError, ValueError):
            author = {}
        caused = sorted({self.blamed_pr(rs[0]) for _, rs in report.groups(self.results)} -
                        {None}, key=int)
        return qa, ((author['id'], author.get('name')) if author.get('id') else None), text, \
            caused

    def do_qa(self, arg):
        """qa [approve|comment]: what approving the run on its QA tracker does: a
        comment, "Rados approved", with a link to the run's section of the RADOS wiki;
        its status set to QA Approved; and assigned back to its author, who built the
        batch. With approve, that is done; with comment, the comment alone is posted.
        Paste the wiki section (wiki) in first. Needs the tracker's API key."""
        qa, author, text, caused = self.qa_approval()
        how = arg.strip()
        left = self.qa_waits()
        if how not in ('approve', 'comment'):
            self.say(f'QA tracker {places.tracker()}/issues/{qa}:', f'    the comment: {text}',
                     '    its status: QA Approved',
                     f'    assigned to: {author[1] if author else "(its author is not known)"}',
                     *([f'PRs under test an analysis found caused a failure: '
                        f'{", ".join("#" + n for n in caused)}'] if caused else []),
                     'qa approve does all of that; qa comment posts only the comment.',
                     *([f'Not yet: {QA_WAITS}', *(f'    {run}: {why}' for run, why in left)]
                       if left else []))
            return
        if left:
            raise ValueError(f'not yet: {QA_WAITS} ' + '; '.join(f'{run}: {why}'
                                                                for run, why in left))
        key = self.needs_tracker_key()
        try:
            url = self.update_issue(
                key, qa, notes=text, status_id=QA_APPROVED if how == 'approve' else None,
                assigned_to_id=author[0] if how == 'approve' and author else None)
        except (urllib.error.URLError, OSError) as e:
            raise ValueError(f'the tracker did not take it: {e}') from e
        line = (f'Approved the run on its QA tracker: {url}' if how == 'approve' else
                f'Commented on the QA tracker: {url}')
        self._posted('qa', url)
        self.say(line)

    def do_finish(self, arg):
        """finish [sightings|approvals [post] | qa [approve|comment]]: in a review of
        several runs (watch --review), what W does once every run of the QA tracker that
        is not ignored is done: each update once for all of them, with the jobs of every
        run (see batch.py). Alone, the runs it finishes together; sightings, the comment
        on each known tracker issue they saw again; approvals, "Rados approved" for each
        PR under test; qa, the approval on the QA tracker. With post, approve or comment,
        it is posted, where anyone can read it, but what was posted already, and kept as
        posted for every run. W on the screen asks about each first. Free."""
        from .batch import Batch
        found, words = Batch(self), arg.split()
        if not found.every:
            raise ValueError(found.lines()[0])
        what, how = (words + ['', ''])[:2]
        if what == 'sightings':
            if how == 'post':
                found.post_sightings(self.say)
                return
            for issue, parts, text in found.sightings():
                self.say(f'Tracker issue {issue}, of {len(parts)} '
                         f'run{"" if len(parts) == 1 else "s"}:',
                         *(f'    {line}' for line in text.split('\n')), '')
        elif what == 'approvals':
            if how == 'post':
                found.post_approvals(self.say)
                return
            text, rows, done = found.approval()
            self.say(f'The comment: {text}', '', *(
                f'#{number}  {"approve" if ok else "leave out"}: {why}' +
                (f' (posted {done[number][1]})' if number in done else '')
                for number, why, ok in rows))
        elif what == 'qa':
            if how in ('approve', 'comment'):
                found.approve_qa(how, self.say)
                return
            qa, author, text, caused = found.qa_approval()
            self.say(f'QA tracker {places.tracker()}/issues/{qa}:', f'    the comment: {text}',
                     '    its status: QA Approved',
                     f'    assigned to: {author[1] if author else "(its author is not known)"}',
                     *([f'PRs under test an analysis found caused a failure: '
                        f'{", ".join("#" + n for n in caused)}'] if caused else []))
        elif what:
            raise ValueError('finish takes sightings, approvals or qa')
        else:
            self.say(*found.lines())

    def do_track(self, arg):
        """track N TRACKER [product|test|infra]: once a tracker issue is filed for
        group N's failure, a record for it, hung where the tree explains the failure,
        with the group's jobs as its examples. It is kept only if it passes the checks
        that every change to the records passes. No AI. Where the tree does not explain
        the failure, it says how to ask the analyst to place the group in the issue."""
        rs, rest = self.group(arg)
        words = rest.split()
        if not words or not words[0].lstrip('#').isdigit():
            raise ValueError('give the number of the tracker issue filed for it')
        number, kind = words[0].lstrip('#'), words[1] if len(words) > 1 else 'product'
        if kind not in ('product', 'test', 'infra'):
            raise ValueError('the kind is product, test or infra')
        self._track(rs, number, kind)

    @staticmethod
    def explained(rs):
        """True if the tree explains the failure of rs's first job, so that a record
        can be kept for it without the analyst (see track)."""
        r = rs[0] if rs else None
        return bool(r and r.finding and r.finding.conclusive)

    def _track(self, rs, number, kind):
        r, context = rs[0], self.learning()
        if not self.explained(rs):
            group = self.number_of(rs) if len(rs) == len(self.group_of(r)) else None
            raise ValueError(
                'the tree does not explain it, so a record for it needs the analyst: '
                f'"doubt {group or "job:" + r.job.id} --says {number} WHY" asks it to place '
                f'the jobs in {number}, which costs AI')
        issue = context['tracker'](number)
        summary, latest, _ = self.found(rs)
        facts = {name: to_regex(str(value)) for name, value in r.finding.facts.items()
                 if name in report.TELLING and value}
        record = {'id': number, 'tracker': places.issue_url(number),
                  'title': issue.get('subject', ''), 'kind': kind, 'tree': r.finding.where}
        if facts:
            record['facts'] = facts
        record['notes'] = summary + '\n'
        record['examples'] = [r.job.path for r in rs]
        doubt = Doubt(r.job, self.session.files[r.job.id], context['problems_dir'],
                      context['labels_dir'], None, f'{context["workdir"]}/track-{r.job.id}',
                      context['files_for'], context['jobs_for'], context['tracker'],
                      expected=number, by='a reviewer', said_by_people=True, corpus=context['corpus'],
                      say=self.say, nodes_dir=context['nodes_dir'],
                      history=context['history'],
                      holdout=context.get('holdout', ()), **self.approving(asked=True))
        doubt.setup()
        text = yaml.safe_dump(record, sort_keys=False, width=100, allow_unicode=True)
        answer = {'assessment': 'wrong', 'problem': number, 'summary': summary,
                  'explanation': 'a tracker issue was filed for it',
                  'evidence': [{'file': 'explanation.txt', 'text': r.finding.steps[-1].says}],
                  'changes': [{'id': number, 'yaml': text}]}
        ok, lines, writes = doubt.check(answer)
        self.say(text, 'Checks:', *lines)
        if not ok:
            self.say('Not kept: the record did not pass the checks.')
            return
        doubt._apply(answer, writes)
        if doubt.publish and doubt.library and doubt.write:
            # Shared at once, as a lesson's change is, under its own name: not left for
            # the next lesson to take with it.
            try:
                self.say(share.publish(doubt.library, f'Tracked {r.job.path} as {number}: '
                                       f'{record["title"][:100]}\n\nKept by '
                                       f'{getpass.getuser()}, who named the tracker issue.',
                                       self.say, own=doubt.written))
            except (OSError, subprocess.SubprocessError, RuntimeError) as e:
                self.say(f'Kept here, but could not be shared: {e}')
        self.state.keep(rs, 'track', 'a reviewer', 0, [f'Tracked as {number}: '
                                                         f'{record["title"]}', *lines],
                        paid=False)
        self.again()

    def unpushed(self):
        """The commits in the library here of changes kept and never pushed, as when a
        push failed or qa_triage ended first: see share.unpushed."""
        library = getattr(self.args, 'library', None)
        return share.unpushed(library) if library and share.root(library) else []

    def unpushed_lines(self, commit):
        """What a change kept here and not pushed yet is, in lines, the first a
        line of its own: its commit and job, what the analyst said, and what it
        changes."""
        library = getattr(self.args, 'library', None)
        if commit['job']:
            head = [f'{commit["commit"][:8]}  job {commit["job"]}: '
                    f'{commit["subject"].split(": ", 1)[-1]}', f'of {commit["run"]}']
        else:
            head = [f'{commit["commit"][:8]}  {commit["subject"]}', 'made by hand, not by a lesson']
        return head + ['', 'It changes ' + ', '.join(share.touched(library, commit['sha']))] + \
            (['', commit['alone']] if commit.get('alone') else [])

    def commit_lines(self, commit):
        """A change kept here and not pushed yet, whole, as git show says it."""
        return share.shown(getattr(self.args, 'library', None), commit['sha']).splitlines()

    def do_push(self, arg):
        """push [without COMMIT...]: push the changes kept in the library here and never
        pushed, as when a push failed or qa_triage ended first, but those named, by
        the start of their commits, as unpushed lists them: those are not pushed, and
        are kept to inspect. Unless none is named and no one pushed since, the rest are
        put onto the library as others have it, one at a time; each then on a library
        it was not made on is checked there, as qa_triage lint and verify check what it
        changes, and the tool's tests if it changes the tree's nodes. One that does not
        go on, or fails, is set aside: remake asks the analyst to make it again, as
        this does at the prompt. Free, but for remake, which costs AI."""
        library = getattr(self.args, 'library', None)
        words = arg.split()
        drop = words[1:] if words[:1] == ['without'] else []
        if words and not drop:
            raise ValueError('use push, or push without COMMIT...; unpushed lists the commits')
        commits = self.unpushed()
        if not commits:
            self.say('Nothing to push: every change kept here is pushed.')
            return
        unknown = [d for d in drop if not any(c['sha'].startswith(d) for c in commits)]
        if unknown:
            raise ValueError(f'no unpushed change matches {", ".join(unknown)}; '
                             'unpushed lists them')
        context = {}

        def test(commit):
            if 'learning' not in context:
                context['learning'] = self.learning() if self.learning else None
            self.say(f'Checking {self._named(commit)}, on the library as it is now')
            return self.still_right(library, commit, context['learning'])
        with holding(self.args.problems, self.say):
            done = share.push_kept(library, drop, test, self.say)
        self.say(done['said'])
        for c, why in done['failed']:
            self._set_aside(c, why, done['dropped'])
            self.say(f'{self._named(c)}: {SET_ASIDE}:',
                     *(f'    {line}' for line in why))
        if done['failed']:
            self.say('Run "remake N" to ask the analyst to remake each one for the library '
                     'as it is now (costs AI). unapplied lists them.' if self.analyst else
                     'With an analyst, "remake N" asks it to remake each one (costs AI). '
                     'unapplied lists them.')
        if done['pushed'] or done['dropped'] or done['failed']:
            self.again()
        if done['failed'] and self.analyst and getattr(self.args, 'plain', False):
            for c, _ in done['failed']:
                if c['job']:
                    self.do_remake(c['sha'])

    @staticmethod
    def _named(commit):
        """A change kept here, by its commit, and its job and what the analyst said,
        for a lesson's."""
        return f'{commit["commit"][:8]} ' + (
            f'job {commit["job"]}: {commit["subject"].split(": ", 1)[-1]}' if commit['job']
            else commit['subject'])

    def still_right(self, library, commit, learning=None):
        """What fails of commit, in lines, now that it is on a library it was not made
        on, which has it: [] if nothing does. The library is checked as qa_triage lint
        checks it; the records and nodes the commit changes, against the jobs they
        were learned from, as verify does, if learning, what learning gives, says how
        to read their logs; and the tool's tests, if it changes the tree's nodes."""
        try:
            problems = db.load(self.args.problems)
        except ValueError as e:
            return [f'the records do not load: {e}']
        nodes = getattr(self.args, 'nodes', None)
        try:
            if nodes:
                learned.load(nodes)
        except learned.LearnedError as e:
            return [f'the nodes do not load: {e}']
        # Nodes that need a newer qa_triage stop the push, rather than set every change
        # aside for the analyst to make again.
        learned.require()
        labels = getattr(self.args, 'labels', None)
        wrong, _ = verify.lint(problems, nodes, labels, self.memory_dir(),
                               problems_dir=self.args.problems)
        if wrong:
            return wrong
        touched = share.touched(library, commit['sha'])
        if learning:
            def found(example):
                run, _, jid = example.rpartition('/')
                job = learning['jobs_for'](run).get(jid) or Job(run, jid, '', '', '')
                try:
                    files = learning['files_for'](job)
                    return (job, files) if files.glob('teuthology.log') else None
                except ArchiveError:
                    return None
            records = {f'problems/{db.where(self.args.problems, p)}': p
                       for p in problems}
            for p in (records[path] for path in touched if path in records):
                for example in p.examples:
                    got = found(example)
                    if got and not verify.record(p, *got, problems=problems)[0]:
                        wrong.append(f'record {p.id} no longer places its example {example}')
            for path in touched:
                name = path[len('nodes/'):]
                f = learned.FILES.get(name) if path.startswith('nodes/') else None
                for example, where in (f.examples.items() if f else ()):
                    got = found(example)
                    ok, finding, _ = verify.node(f, where, *got) if got else (True, None, [])
                    if not ok:
                        why = db.example_misses(finding, where)
                        wrong.append(f'{path} no longer explains its example {example}, '
                                     f'under {where}' + (f': {why}' if why else ''))
        if nodes and any(path.startswith('nodes/') and path.endswith('.py')
                         for path in touched):
            wrong += run_tests(nodes)
        return wrong

    def _set_aside(self, commit, why, dropped):
        """Keep what remake needs of commit, which push set aside."""
        directory = self._unapplied_dir()
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, f'{commit["sha"]}.json'), 'w') as f:
            json.dump(dict(commit, why=list(why), dropped=[c['subject'] for c in dropped]), f,
                      indent=1)

    def _unapplied_dir(self):
        return os.path.join(approve.pending(getattr(self.args, 'cache', None) or '.'),
                            'unapplied')

    def unapplied(self):
        """[(path, commit)] of the changes kept here that push set aside, as they did
        not go onto the library without those the person chose not to push, or
        failed its checks there, for the analyst to make again: the oldest first."""
        found = []
        for path, kept in approve.held_in(self._unapplied_dir()):
            found.append((os.path.getmtime(path), path, kept))
        return [(path, kept) for _, path, kept in sorted(found, key=lambda f: f[:2])]

    def do_unapplied(self, arg):
        """unapplied: the changes kept here that push set aside, numbered, and why:
        remake N asks the analyst to make one again. Free."""
        found = self.unapplied()
        if not found:
            self.say('No change kept here is set aside.')
            return
        for n, (_, kept) in enumerate(found, 1):
            self.say(f'[{n}] {self._named(kept)}',
                     *(f'    {line}' for line in kept.get('why') or []), '')

    def do_remake(self, arg):
        """remake N | COMMIT: ask the analyst to make again change N of those push set
        aside, as unapplied lists them, or the one whose commit begins so: a change
        kept here, never pushed, that did not go onto the library without the changes
        the person chose not to push, or failed its checks there. Made for the library
        as it is now, it is checked, and asked about, as any change is. Costs AI."""
        found, word = self.unapplied(), arg.strip()
        chosen = [found[int(word) - 1]] if word.isdigit() and 1 <= int(word) <= len(found) \
            else [(p, k) for p, k in found if word and k['sha'].startswith(word)]
        if len(chosen) != 1:
            raise ValueError('give the number of a change that push set aside, or the start '
                             'of its commit ID; unapplied lists them')
        [(path, kept)] = chosen
        library = getattr(self.args, 'library', None)
        if not kept.get('job'):
            raise ValueError(f'{kept["commit"][:8]} was made by hand, not by a lesson. To try '
                             f'it again, run: git -C {library} cherry-pick {kept["sha"]}')
        if not self.analyst:
            raise ValueError('no analyst: give --analyst, or set analyst in a config file')
        run, jid = kept['run'], kept['job']
        labels = yaml.safe_load(share.file_at(library, kept['sha'],
                                              f'labels/{run.replace(":", "_")}.yaml') or '')
        jobs = (labels or {}).get('jobs') or {}
        label = jobs.get(jid) or jobs.get(int(jid)) or {}
        by = str(label.get('by') or '')
        # What people said the job is, if they did; an analyst's answer is its own.
        held = {'job': f'{run}/{jid}', 'by': by, 'expected': label.get('problem'),
                'why': label.get('why') or ''} if by and not by.startswith('qa_triage') \
            else {'job': f'{run}/{jid}', 'by': getpass.getuser()}
        context = self.learning()
        doubt = self._doubting(held, context, asked=False)
        # Its own session, if this analyst made it; else a new one, told the doubt first.
        made = self.state.latest(jid, 'lesson', 'doubt') or {}
        resumable = made.get('session') and made.get('agent') == self.analyst.name and \
            made.get('workdir') and os.path.isdir(made['workdir'])
        doubt.session = made['session'] if resumable else None
        doubt.workdir = made['workdir'] if resumable else \
            f'{doubt.workdir.rstrip(os.sep)}-remade'
        dropped = kept.get('dropped') or []
        note = REMAKE.format(
            dropped=('The person chose not to push other changes made with it:\n' +
                     ''.join(f'- {s}\n' for s in dropped) + '\n') if dropped else
            'Others changed the library since it was made. ',
            why='\n'.join(kept.get('why') or []), commit=share.shown(library, kept['sha']))
        try:
            with self.turn('analyst', jid):
                settled = doubt.run(note if resumable else
                                    (lambda: f'{doubt.instructions()}\n\n{note}'))
        except JudgeError as e:
            self.say(f'Not remade: {e}. Run "remake {kept["commit"][:8]}" to try again.')
            return
        # Tried: what it made, if anything, takes the place of the commit.
        os.remove(path)
        if settled or doubt.held:
            share.forget_unapplied(library, kept['sha'])
        cost = doubt.cost() or 0
        line = (f'{run}/{jid}: ' + (
            'remade; its new change waits for your approval (press A to review it)' if doubt.held
            else 'remade, and kept' if settled else
            'not remade: the analyst\'s answer does not pass the checks, so nothing is '
            f'kept. The commit is still there: git -C {library} show {kept["sha"][:12]}') +
            f' (cost {cost:.2f}); see {doubt.workdir}/analysis.md')
        self.say(line)
        rs = [r for r in self.results if r.job.path == f'{run}/{jid}']
        if rs:
            self.state.keep(rs, 'revision', self.analyst.name, cost, [line], (), doubt.session,
                            doubt.workdir, unit=self.units.get(self.analyst.name),
                            summary=(doubt.answer or {}).get('summary'))
        if settled:
            self.again()

    def do_retriage(self, arg):
        """retriage: triage the jobs again with the records and the tree as they are
        now, brought up to date with the library's remote first, such as after others
        taught it, or after editing a record by hand; and say which jobs' results
        changed. No AI."""
        before = {r.job.id: describe(r) for r in self.results}
        library = getattr(self.args, 'library', None)
        moved = bool(library) and share.sync(library, self.say)
        self.again()
        changed = [f'  {r.job.id}: {before.get(r.job.id, "?")} -> {describe(r)}'
                   for r in self.results if before.get(r.job.id) != describe(r)]
        self.say(f'Triaged the {len(self.results)} jobs again with the current records '
                 'and tree' + (' (after updating the library)' if moved else '') + ': ' +
                 (f'{len(changed)} changed.' if changed else 'no results changed.'),
                 *changed, '')
        self.do_summary('')

    def write(self):
        """Write the report, the drafts and results.json to the output directory:
        results.json makes the run one that later changes are checked against."""
        if not getattr(self.session, 'triaged', True):
            # Not a run of some of its jobs.
            raise ValueError('the run is still being triaged; it will be written when that finishes')
        # An agent's command and a retriage may end at once.
        with self._writing:
            report.write(self.session.out, self.session.run, self.results,
                         skipped=getattr(self.session, 'skipped', ()),
                         header=self.session.header,
                         titles={k: v for k, v in self._titles.items() if v},
                         opened=self.opened(), checked=self.checked())
            self.saved = True

    # Costs: the agents.

    def unjudged(self):
        """The groups that have no verdict of the judge's: those the tree and the
        records could not decide, and those they did, for it to check. A verdict
        given before is one, if it was on the same evidence."""
        return [rs for _, rs in report.groups(self.results)
                if not (rs[0].agent or rs[0].opinion)]

    def to_learn(self):
        """[(group, why)] for the groups the analyst could learn from and has not:
        those that needed the judge, or that it disagrees about, or new ones nobody
        has looked for the cause of; the likeliest to teach something first."""
        found = []
        for r, _, why, _ in lessons(self.results, self.session.known):
            if self.state.latest(r.job.id, 'lesson'):
                continue
            rs = next((rs for _, rs in report.groups(self.results) if r in rs), [r])
            found.append((rs, why))
        return found

    def recommend(self):
        """What the analyst could learn from, in a few lines; [] for nothing."""
        todo = self.to_learn()
        if not todo:
            return []
        numbers = {id(rs[0]): n for n, (_, rs) in self.numbered()}
        return [f'The analyst could learn from {len(todo)} group'
                f'{"" if len(todo) == 1 else "s"}, so that the tree and the records can decide '
                'jobs like them without help next time. Run "learn all" to ask it about '
                'each, or "learn N" for one. Each lesson costs more than a judge call.',
                *[f'  [{numbers.get(id(rs[0]), "?")}] {rs[0].job.id}: {short_line(why, 160)}'
                  for rs, why in todo]]

    def do_judge(self, arg):
        """judge N [again]: the judge's verdict on group N. Costs a judge call, the
        first time: after that, it shows the verdict it gave, unless again.
        judge all: the judge's verdict on each group that the tree and the records
        could not decide, and it was not asked about. Costs a judge call each. The
        judges_at_once setting says how many groups are judged at once."""
        if not self.judge:
            raise ValueError('no judge: give --judge, or set judge in a config file')
        if arg.strip() == 'all':
            todo = self.unjudged()
            if not todo:
                self.say('Every group has been judged.')
            at_once = getattr(self.args, 'judges_at_once', None) or 1
            at_once = min(len(todo), len(todo) if at_once == 'all' else at_once)
            if at_once > 1:
                self.say(f'{len(todo)} groups, {at_once} at a time. Each line starts '
                         'with the ID of its job.')
                self.at_work = {}
            out = getattr(self._local, 'stdout', None)
            begun = iter(range(1, len(todo) + 1))
            queued = {rs[0].job.id for rs in todo}
            self.waiting_for_ai |= queued

            def judge(rs):
                # Said where the command's own lines go.
                self._local.stdout = out
                job_id = rs[0].job.id
                with self._keeping:
                    if self.at_work is not None:
                        self.at_work[job_id] = []
                    self.say(f'Group {next(begun)} of {len(todo)}, job {job_id}:')
                try:
                    self._judge(rs, False, before=False,
                                tag=f'{job_id}: ' if at_once > 1 else '')
                finally:
                    if self.at_work is not None:
                        self.at_work.pop(job_id, None)

            try:
                each_at_once(judge, todo, at_once)
            finally:
                self.at_work = None
                self.waiting_for_ai -= queued
            self.say('', *self.recommend())
            return
        rs, rest = self.group(arg)
        self._judge(rs, rest.strip() == 'again')

    @contextlib.contextmanager
    def turn(self, kind, job_id):
        """Wait for a turn of the AI, the judge's or the analyst's, as watch's runs share
        them: the group of job_id waits for it meanwhile, and a person's stop stops the
        wait."""
        slots = (self.turns or {}).get(kind)
        agent = self.judge if kind == 'judge' else self.analyst
        if slots:
            self.waiting_for_ai.add(job_id)
            try:
                while not slots.acquire(timeout=0.5):
                    if getattr(agent, 'stopped', False):
                        raise Stopped(f'{agent.name}: stopped')
            finally:
                self.waiting_for_ai.discard(job_id)
        self.waiting_for_ai.discard(job_id)
        try:
            yield
        finally:
            if slots:
                slots.release()

    @contextlib.contextmanager
    def heard(self, agent, say=None, written=None):
        """While it works, what agent says it does, for one that says, is said, by say
        if given: as it thinks, and what it reads; and what it writes, as it is, is
        added to written, a list, if given, for one that streams it."""
        agents = getattr(agent, 'judges', [agent])
        before = [(getattr(a, 'progress', None), getattr(a, 'written', None)) for a in agents]
        for a in agents:
            a.progress, a.written = say or self.say, written
        try:
            yield
        finally:
            for a, (progress, was) in zip(agents, before):
                a.progress, a.written = progress, was

    def _judge(self, rs, again, before=True, tag=''):
        """Ask the judge about rs; if it was asked before, and not again, show what it
        said then, if before. With tag, as groups judged at once are, each line it
        says begins with it, and is kept in at_work too."""
        say = self.say
        if tag:
            kept = (self.at_work or {}).get(rs[0].job.id, [])

            def say(*lines):
                lines = [line for text in lines for line in str(text).split('\n')]
                kept.extend(lines)
                self.say(*(tag + line for line in lines))
        if before and not again and self.asked(rs, 'judge', 'judge'):
            return
        triage = self.session.triage.judging(self.judge, fresh=again)
        # The tree and the records decided it: the judge checks that, and explains.
        decided = rs[0].sure and not rs[0].agent
        writing = self.writing[rs[0].job.id] = []
        try:
            with self.turn('judge', rs[0].job.id), \
                    self.heard(self.judge, say, writing):
                if decided:
                    triage.check_group(rs, self.session.files[rs[0].job.id])
                else:
                    triage.judge_group(rs, self.session.files[rs[0].job.id])
        finally:
            self.writing.pop(rs[0].job.id, None)
            self.session.triage.spent.extend(triage.spent)
        r = rs[0]
        a = r.opinion if decided else r.agent
        cost = sum(c for _, c in triage.spent)
        ids = ','.join(o.job.id for o in rs)
        # For a person: what the judge explains first, then the verdicts.
        answer = [*report.told_text(a), ''] if a else []
        if decided:
            said = ('gave no answer' if not a else
                    {True: 'agrees', None: 'is not sure'}.get(
                        a.get('agrees'), f'disagrees: it says {a.get("verdict")} '
                                         f'{a.get("problem") or ""}'.rstrip()))
            answer.append(f'{ids}: {describe(r).split(" (")[0]}, as the tree and the records '
                          f'decided; the judge {said} (cost {cost:.2f})')
        else:
            answer.append(f'{ids}: {r.verdict}{" " + r.problem.label if r.problem else ""}, '
                          f'{"matched" if r.sure else "unmatched"} (cost {cost:.2f})')
        if a:
            answer += [f'The judge ({readable(a.get("judge"))}) said {a.get("verdict")} '
                       f'{a.get("problem") or ""}: {a.get("summary", "")}']
            answer += [f'  {q.get("file")}: {str(q.get("text", ""))[:300]}'
                       for q in pack.quotes(a)]
        answer += [f'Note: {n}' for n in r.notes]
        with self._keeping:
            say(*answer)
            if r.job.id not in self.state.judged:
                self.state.judged.append(r.job.id)
            if a:
                self.state.verdicts[r.job.id] = a
            self.state.keep(rs, 'judge', self.judge.name, cost, answer,
                            unit=self.units.get(self.judge.name),
                            summary=(a or {}).get('summary'))
            self.saved = False

    def do_learn(self, arg):
        """learn N [again]: ask the analyst to learn from group N: to place it, to
        teach the tree to explain it, or, for a new failure, to find its cause. Its
        changes are kept only if they pass the checks. Costs a lesson, the first
        time: after that, it shows what it learned, unless again.
        learn all: a lesson from each group that judge all recommends. Costs a lesson
        each. The lessons_at_once setting says how many ask the analyst at once."""
        if not self.analyst:
            raise ValueError('no analyst: give --analyst, or set analyst in a config file')
        if arg.strip() == 'all':
            todo = self.to_learn()
            if not todo:
                self.say('Nothing to learn from: every group the analyst could learn from '
                         'has a lesson.')
            at_once = getattr(self.args, 'lessons_at_once', None) or 1
            at_once = min(len(todo), len(todo) if at_once == 'all' else at_once)
            queued = {rs[0].job.id for rs, _ in todo}
            self.waiting_for_ai |= queued
            if at_once <= 1:
                try:
                    for n, (rs, _) in enumerate(todo, 1):
                        self.say(f'Group {n} of {len(todo)}, job {rs[0].job.id}:')
                        self._learn(rs, False)
                finally:
                    self.waiting_for_ai -= queued
                return
            self.say(f'{len(todo)} lessons, {at_once} at a time. Each line starts with '
                     'the ID of its job. Changes are checked and kept one at a time.')
            out = getattr(self._local, 'stdout', None)

            def learn(rs):
                # Said where the command's own lines go.
                self._local.stdout = out
                self._learn(rs, False, tag=f'{rs[0].job.id}: ', retriage=False)

            try:
                with concurrent.futures.ThreadPoolExecutor(at_once) as pool:
                    done = [pool.submit(learn, rs) for rs, _ in todo]
            finally:
                self.waiting_for_ai -= queued
            # The jobs triaged again once, with what all of them learned.
            self.again()
            failed = [f.exception() for f in done if f.exception()]
            if failed:
                raise next((e for e in failed if isinstance(e, Stopped)), failed[0])
            return
        rs, rest = self.group(arg)
        self._learn(rs, rest.strip() == 'again')

    def stop(self):
        """Stop the judge and the analyst, from another thread, while they work."""
        for agent in (self.judge, self.analyst):
            getattr(agent, 'stop', lambda: None)()

    def go(self):
        """Let them work again, once stopped."""
        for agent in (self.judge, self.analyst):
            getattr(agent, 'go', lambda: None)()

    def _learn(self, rs, again, tag='', retriage=True):
        """A lesson from the jobs of rs; with tag, each line it says begins with it,
        as lessons at once do, and, unless retriage, the jobs are not triaged again
        after it."""
        say = self.say if not tag else lambda *lines: self.say(*(
            '\n'.join(line if line.startswith(tag) else tag + line
                      for line in str(text).split('\n')) for text in lines))
        if not again and self.asked(rs, 'lesson', 'learn'):
            return
        context = dict(self.learning(), limit=1, relearn=again, approving=self.approving(),
                       person=True)
        answer, show = self.listening(say)
        steps, progress = self.listening(say)
        account = rs[0].analysis
        with self.turn('analyst', rs[0].job.id):
            lines = learn_from_run(rs, analyst=self.analyst, say=say, show=show,
                                   progress=progress, **context)
        # Its account of the failure, if it gave one.
        account = rs[0].analysis if rs[0].analysis is not account else None
        if not lines:
            say('Nothing to learn from it: the tree and the records decided it, and not as '
                'new. To question that, use doubt.')
            return
        if NOT_BEGUN in lines[-1]:
            # Kept only for a lesson begun: one that was not is asked again.
            return
        costs = [float(c) for line in lines for c in re.findall(r'\(cost (-?[\d.]+)\)', line)]
        workdir = os.path.join(context['workdir'], rs[0].job.id)
        before = re.search(r' see (\S+)/analysis\.md$', lines[-1]) if not answer else None
        if before:
            # Taught before: what it found then, not a pointer to it.
            workdir = before.group(1)
            answer = analysis(workdir)
            say(*answer)
        with self._keeping:
            self.state.keep(rs, 'lesson', self.analyst.name, sum(costs), [*lines, *answer],
                            steps, self._session(workdir), workdir, paid=not before,
                            unit=self.units.get(self.analyst.name),
                            summary=self._summary(workdir), account=account)
        if retriage:
            self.again()

    @staticmethod
    def _summary(workdir):
        try:
            with open(os.path.join(workdir, 'lesson.json')) as f:
                return json.load(f).get('summary') or None
        except (OSError, ValueError):
            return None

    @staticmethod
    def _session(workdir):
        try:
            with open(os.path.join(workdir, 'lesson.json')) as f:
                return json.load(f).get('session')
        except (OSError, ValueError):
            return None

    @staticmethod
    def _session_cost(answer):
        """What the session an answer came from had cost by then, for an agent that
        reports a session's costs so far."""
        try:
            with open(os.path.join(answer['workdir'], 'lesson.json')) as f:
                return json.load(f).get('session_cost') or answer['cost']
        except (OSError, ValueError):
            return answer['cost']

    def settlement(self, job_id):
        """What a person settled the job job_id of this run as, in words for the one who
        doubts it, who is then re-settling it; '' if no person settled it."""
        labels = getattr(self.args, 'labels', None)
        run = self.session.run
        entry = labels and label_entry(labels, f'{run}/{job_id}')
        if not entry or not by_person(f'settled by {entry.get("by", "?")}'):
            return ''
        when = settled_when(labels, f'{run}/{job_id}')
        return (f'Job {job_id} is already settled: {entry.get("by", "?")} settled it as '
                f'{entry.get("problem") or "no record"}' + (f' on {when[:10]}' if when else '') +
                '. If the analyst agrees with your answer, approving its change settles it '
                'again, and keeps their answer with it.')

    def do_doubt(self, arg):
        """doubt N [--says ID|new] [-i] WHY: ask the analyst whether the result for
        group N's first job is right, and to change the records or the tree if not.
        --says gives the answer you expect; -i lets you talk with the analyst before
        anything is kept. Costs an analyst conversation."""
        if not self.analyst:
            raise ValueError('no analyst: give --analyst, or set analyst in a config file')
        rs, rest = self.group(arg)
        words, says, interactive = shlex.split(rest), None, False
        while words and words[0] in ('--says', '-i'):
            if words.pop(0) == '-i':
                interactive = True
            elif words:
                says = words.pop(0)
        self._doubt(rs, says, ' '.join(words), interactive)
        if not interactive:
            self.say(f'Read its response with "response {rs[0].job.id}". You can then accept '
                     'it, dismiss it, or discuss it with the analyst ("talk ... response").')

    def _doubt(self, rs, says, why, interactive=False, talk=None):
        """Ask the analyst about the doubt of a person who says the job is says (or
        says nothing), and why; and keep what it came to, its response, for them. With
        talk, its discussion of the response, the analyst gives its final answer, in
        the session they talked in."""
        context, r = self.learning(), rs[0]
        answer, show = self.listening()
        steps, progress = self.listening()
        doubt = Doubt(r.job, self.session.files[r.job.id], context['problems_dir'],
                      context['labels_dir'], self.analyst,
                      talk['workdir'] if talk else f'{context["workdir"]}/doubt-{r.job.id}',
                      context['files_for'], context['jobs_for'], context['tracker'],
                      expected=says, why=why, by='a reviewer', said_by_people=True, firm=True,
                      doubted=True,
                      recorded=recorded(r),
                      corpus=context['corpus'], interactive=interactive, say=show,
                      search=context['search'], source=context['source'],
                      nodes_dir=context['nodes_dir'], history=context['history'],
                      holdout=context.get('holdout', ()),
                      budget=context['budget'], progress=progress,
                      session=talk['session'] if talk else None,
                      **self.approving(asked=interactive))
        try:
            with self.turn('analyst', r.job.id):
                settled = doubt.run(DIGEST if talk else None)
        except Stopped:
            # Nothing was done to keep.
            raise
        except JudgeError as e:
            settled = False
            show(f'Not settled: {e}')
        account = self._account(r, doubt, settled)
        cost = doubt.cost() or 0
        if talk and self.analyst.cumulative_cost:
            cost, talk['paid'] = max(0, cost - (talk.get('paid') or 0)), cost
        if talk:
            talk['session'] = doubt.session or talk['session']
        line = (f'{r.job.id}: {"its final answer" if talk else "doubted"}, ' +
                ('settled' if settled else 'its change waits for your approval' if doubt.held
                 else 'not settled') +
                (f', wrote {", ".join(doubt.written)}' if doubt.written else '') +
                self._blame(rs, doubt, settled) +
                f' (cost {cost:.2f}); see {doubt.workdir}/analysis.md')
        self.say(line)
        given = doubt.answer or {}
        response = {'says': says, 'why': why, 'settled': bool(settled), 'held': doubt.held,
                    'alone': doubt.alone if settled else None,
                    'kept': doubt.kept, 'disputed': getattr(doubt, 'disputed', None),
                    'problem': given.get('problem'), 'assessment': given.get('assessment'),
                    'written': list(doubt.written), 'answer': given or None,
                    'final': bool(talk)}
        self.state.keep(rs, 'doubt', self.analyst.name, cost, [line, *answer], steps,
                        doubt.session, doubt.workdir, unit=self.units.get(self.analyst.name),
                        summary=given.get('summary'), account=account, response=response)
        if doubt.written:
            self.again()

    def response_of(self, job_id):
        """(the doubt about job_id that has a response, its response); None if none."""
        latest = self.state.latest(job_id, 'doubt')
        if not (latest and latest.get('response')):
            return None
        return latest, latest['response']

    def response_lines(self, job_id):
        """(lines, what the person can do with it: some of accept and dismiss) of the
        analyst's response to the doubt about job_id, for the person who doubted it;
        None if there is none."""
        found = self.response_of(job_id)
        if not found:
            return None
        latest, got = found
        name = readable(latest.get('agent') or 'the analyst')
        problems = {p.id: p for p in self.session.triage.problems}

        def named(pid):
            if not pid or str(pid).lower() in ('new', 'none'):
                return 'new (no record has this problem)'
            pid = db.record_id(pid)
            p = problems.get(pid)
            return db.label(pid) + (f', {p.title}' if p else '')
        says, problem = got.get('says'), got.get('problem')
        lines = [f'Here is the response from {name}'
                 f'{" after your discussion" if got.get("final") else ""}:', '',
                 str(latest.get('summary') or 'It gave no summary.').strip(), '',
                 f'It says the job is {named(problem)}.' if got.get('answer') else
                 'It gave no answer that could be checked.']
        if says:
            agrees = got.get('answer') and str(db.record_id(says)) == str(problem) or \
                str(says).lower() == 'new' and not problem and got.get('answer')
            lines.append(f'You said {named(says)}: it ' +
                         ('agrees with you.' if agrees else 'disagrees with you.'))
        suggested = (latest.get('account') or {}).get('raise')
        if isinstance(suggested, dict) and suggested.get('subject'):
            lines += ['', *report.raise_advice(suggested, self.number_of(
                [r for r in self.results if r.job.id == job_id]))]
        can = []
        held = got.get('held') if got.get('held') and os.path.exists(got['held']) else None
        kept = got.get('kept') if got.get('kept') and os.path.exists(got['kept']) else None
        if got.get('accepted'):
            lines += ['', 'You accepted it.']
        elif got.get('dismissed'):
            lines += ['', 'You dismissed it.']
        elif held:
            with open(held) as f:
                change = json.load(f)
            lines += ['', 'Its change waits for your approval:',
                      *self.held_lines(held, change)[4:]]
            can = ['accept', 'dismiss']
        elif got.get('disputed') is not None and got.get('answer'):
            lines += ['', 'It disagrees with you, and its answer passed the checks. If it '
                          'convinced you, accept it and the job will be settled as it says' +
                          (', with its change (held until then).' if kept else
                           '. It changed nothing.')]
            can = ['accept', 'dismiss']
        elif got.get('settled'):
            lines += ['', 'It is kept: ' + (f'it wrote {", ".join(got["written"])}.'
                                            if got.get('written') else 'it changed nothing.')]
            if got.get('alone'):
                lines += ['', got['alone']]
        else:
            failed = approve.failing(last_checks(latest.get('workdir') or ''))
            if failed:
                # Even where it agrees with the person, nothing is kept until the records
                # place the job themselves: what stops them is what to discuss.
                lines += ['', 'Nothing is kept: its answer failed these checks:', '',
                          *failed, '', 'Discuss it with the analyst so that it fixes what failed, or '
                          'dismiss it and doubt it again.']
            else:
                lines += ['', 'Its answer did not pass the checks, or it was not sure, so '
                              'nothing is kept. Discuss it, or dismiss it and doubt it again.']
            can = ['dismiss']
        return lines, can

    def response_whole(self, job_id):
        """The analyst's response to the doubt about job_id, whole: what it said, what it
        found, as analysis.md has it, and the change that waits, if one does."""
        latest, got = self.response_of(job_id)
        lines = [*self.response_lines(job_id)[0], '', 'What it found:', '',
                 *analysis(latest.get('workdir') or '')]
        held = got.get('held') or got.get('kept')
        if held and os.path.exists(held):
            with open(held) as f:
                lines += ['', *self.change_lines(held, json.load(f))]
        return lines

    def do_response(self, arg):
        """response N: the analyst's response to your doubt about group N's first job:
        what it says, whether it agrees with you, and what waits for you. Free."""
        rs, _ = self.group(arg)
        found = self.response_lines(rs[0].job.id)
        if not found:
            raise ValueError(f'{rs[0].job.id}: there is no response to a doubt about it')
        lines, can = found
        self.say(*lines, '', ' '.join(f'{c} {rs[0].job.id}' for c in can) +
                 ('; ' if can else '') + f'talk {rs[0].job.id} response discusses it')

    def do_accept(self, arg):
        """accept N: take the analyst's response to your doubt about group N's first
        job: its change, if one waits for approval, is checked again and kept; if it
        answered otherwise than you, the job is settled as it says, by you, with its
        change. Free: no agent is asked."""
        rs, _ = self.group(arg)
        r, found = rs[0], self.response_of(rs[0].job.id)
        latest, got = found or (None, {})
        if not found or not got.get('answer') or got.get('accepted') or got.get('dismissed'):
            raise ValueError(f'{r.job.id}: there is no response to accept')
        path = next((p for p in (got.get('held'), got.get('kept')) if p and os.path.exists(p)),
                    None)
        if path:
            with open(path) as f:
                held = json.load(f)
            if got.get('kept') == path:
                # The person agrees with the analyst: the job is theirs, as it says.
                held.update(by=getpass.getuser(), why=f'agreed with {latest["agent"]}\'s '
                                                      'response to their doubt')
        elif got.get('disputed') is not None:
            # It changed nothing: the job is settled as it says, by the person.
            held = dict(got['answer'], job=r.job.path, expected=got.get('problem') or 'new',
                        by=getpass.getuser(), why=f'agreed with {latest["agent"]}\'s response '
                                                  'to their doubt',
                        session=latest.get('session'), workdir=latest.get('workdir'))
        else:
            raise ValueError(f'{r.job.id}: its response has already been kept')
        doubt = self._doubting(held)
        settled, _ = doubt.settle(held)
        if settled:
            if path:
                approve.approved(path, held)
            got['accepted'] = True
            self.state.save()
        if not settled:
            raise ValueError(f'{r.job.id}: its answer no longer passes the checks, so nothing '
                             'was kept; dismiss drops it')
        self.say(f'Kept the response to the doubt about {r.job.id}' +
                 (f': wrote {", ".join(doubt.written)}' if doubt.written else '') + '.')
        self.again()

    def do_dismiss(self, arg):
        """dismiss N: drop the analyst's response to your doubt about group N's first
        job: its change, if it made one, is set aside in the cache, and the library is
        left as it is. Free."""
        rs, _ = self.group(arg)
        r, found = rs[0], self.response_of(rs[0].job.id)
        if not found or found[1].get('accepted') or found[1].get('dismissed'):
            raise ValueError(f'{r.job.id}: there is no response to dismiss')
        got, cache = found[1], getattr(self.args, 'cache', None) or '.'
        for path in (got.get('held'), got.get('kept')):
            if path and os.path.exists(path):
                approve.reject(path, cache)
        got['dismissed'] = True
        self.state.save()
        self.say(f'{r.job.id}: its response is dismissed, and nothing it made is kept')

    def do_digest(self, arg):
        """digest N: once you have discussed the analyst's response to your doubt about
        group N's first job (talk N response), ask it once more, in that discussion,
        for its final answer, with any change the discussion called for; it is checked
        and kept, or waits for you, as the doubt's was. Costs a turn of the
        analyst's."""
        rs, _ = self.group(arg)
        r = rs[0]
        found, talk = self.response_of(r.job.id), self._talk(r.job.id)
        if not (found and talk and talk.get('response')):
            raise ValueError(f'{r.job.id}: discuss its response first, with talk {r.job.id} '
                             'response')
        got = found[1]
        if not (got.get('accepted') or got.get('dismissed')):
            # What it answered before gives way to its final answer.
            for path in (got.get('held'), got.get('kept')):
                if path and os.path.exists(path):
                    approve.reject(path, getattr(self.args, 'cache', None) or '.')
        self._doubt(rs, got.get('says'), got.get('why') or '', talk=talk)

    def do_discuss(self, arg):
        """discuss N MESSAGE: say MESSAGE to the analyst about group N's first job, and
        show its reply. The discussion continues the analyst's last session about the
        job, if it can, so it knows what it found; otherwise the first message gives
        it what was said so far. Costs a turn of the analyst's."""
        if not self.analyst:
            raise ValueError('no analyst: give --analyst, or set analyst in a config file')
        rs, message = self.group(arg)
        if not message.strip():
            raise ValueError('say something to the analyst')
        self._discuss(rs, message)

    def _discuss(self, rs, message, who='you', shown=None):
        """Say message to the analyst about rs's first job; who said it, and what
        the discussion shows of it, if not message."""
        r, analyst = rs[0], self.analyst
        talks = self.state.discussions.setdefault(r.job.id, [])
        talk = talks[-1] if talks and talks[-1]['agent'] == analyst.name else None
        prompt = message
        if not talk:
            before = self.state.latest(r.job.id, 'lesson', 'doubt')
            # Only the analyst's own session goes on: another agent's, such as Bob's for
            # a job Claude is asked about now, is not one it can resume; it is given the
            # job's evidence afresh, and what was said before.
            if before and before.get('session') and before.get('workdir') and \
                    before.get('agent') == analyst.name and analyst.resumes and \
                    os.path.isdir(before['workdir']):
                # The analyst's own session: it knows what it found.
                talk = {'agent': analyst.name, 'session': before['session'],
                        'workdir': before['workdir'], 'turns': [],
                        'paid': self._session_cost(before)}
                prompt = f'{DISCUSS}\n\n{message}'
            else:
                context = self.learning()
                workdir = os.path.join(context['workdir'], f'discuss-{r.job.id}')
                doubt = Doubt(r.job, self.session.files[r.job.id], context['problems_dir'],
                              context['labels_dir'], analyst, workdir, context['files_for'],
                              context['jobs_for'], context['tracker'], say=lambda line: None,
                              source=context['source'], nodes_dir=context['nodes_dir'])
                said = self.answers(r.job.id)
                doubt.setup()
                prompt = '\n\n'.join([DISCUSS, doubt.instructions()] +
                                     (['What was said about it before:\n' + '\n'.join(said)]
                                      if said else []) + [message])
                talk = {'agent': analyst.name, 'session': None, 'workdir': workdir,
                        'turns': []}
            talks.append(talk)
        elif not analyst.resumes:
            # An agent that cannot continue a session hears the conversation again.
            prompt = '\n\n'.join([DISCUSS] + [f'{t["who"]}: {t["text"]}' for t in talk['turns']]
                                 + [f'{who}: {message}'])
        steps, progress = self.listening()
        before, analyst.progress = getattr(analyst, 'progress', None), progress
        try:
            reply = analyst.chat(talk['workdir'], prompt, talk['session'],
                                 tag=next_tag(talk['workdir'], 'discuss'))
        finally:
            analyst.progress = before
        talk['session'] = reply.get('session') or talk['session']
        talk['turns'] += [{'who': who, 'text': shown or message},
                          {'who': analyst.name, 'text': reply['text']}]
        cost = reply.get('cost') or 0
        if analyst.cumulative_cost and talk.get('paid') is not None and reply.get('cost'):
            cost = max(0, reply['cost'] - talk['paid'])
        if analyst.cumulative_cost and reply.get('cost') is not None:
            talk['paid'] = reply['cost']
        self.say('', f'{readable(analyst.name)}:',
                 *[f'  {line}' for line in reply['text'].split('\n')])
        self.state.keep(rs, 'discussion', analyst.name, cost, [reply['text']], steps,
                        talk['session'], talk['workdir'], unit=self.units.get(analyst.name))

    def do_propose(self, arg):
        """propose N [NOTE]: ask the analyst, in its discussion of group N's first job,
        for the change to the records or the tree that the discussion found, with
        NOTE if given. It is kept only if it passes the checks, as a lesson's is; if
        not, the analyst is told why, and asked again, as many times as for a doubt.
        Costs a turn of the analyst's, or a few."""
        if not self.analyst:
            raise ValueError('no analyst: give --analyst, or set analyst in a config file')
        rs, note = self.group(arg)
        r, analyst = rs[0], self.analyst
        talk = self._talk(r.job.id)
        if not (talk and talk.get('session')):
            raise ValueError(f'discuss it with {analyst.name} first; propose asks for the '
                             'change the discussion found')
        answer, show = self.listening()
        steps, progress = self.listening()
        doubt = self._proposing(r, talk, show, progress)
        try:
            with self.turn('analyst', r.job.id):
                settled = doubt.run(PROPOSE + (f'\n\nThe person adds: {note}' if note else ''))
        except JudgeError as e:
            settled = False
            show(f'Not settled: {e}')
        cost = doubt.cost() or 0
        if analyst.cumulative_cost:
            cost, talk['paid'] = max(0, cost - (talk.get('paid') or 0)), cost
        talk['session'] = doubt.session or talk['session']
        line = self._proposed(r, doubt, settled, 'proposed') + f' (cost {cost:.2f})'
        self.say(line)
        # The whole answer is kept once, as the proposal's.
        talk['turns'].append({'who': 'you', 'text': '/propose' + (f' {note}' if note else '')})
        self._keep_proposal(rs, talk, doubt, line, answer, steps, cost)

    def _talk(self, job_id):
        """The analyst's discussion of a job, if it has one."""
        talks = self.state.discussions.get(job_id, [])
        if talks and self.analyst and talks[-1]['agent'] == self.analyst.name:
            return talks[-1]
        return None

    def _proposing(self, r, talk, show, progress):
        """A doubt that checks the analyst's proposal from its discussion of r's job."""
        context, analyst = self.learning(), self.analyst
        return Doubt(r.job, self.session.files[r.job.id], context['problems_dir'],
                     context['labels_dir'], analyst, talk['workdir'], context['files_for'],
                     context['jobs_for'], context['tracker'], why='what was discussed',
                     # The analyst's answer, not the reviewer's: a lesson's label.
                     by=f'qa_triage ({analyst.name})', label_none=False,
                     recorded=recorded(r), corpus=context['corpus'],
                     say=show, search=context['search'], source=context['source'],
                     nodes_dir=context['nodes_dir'], history=context['history'],
                     holdout=context.get('holdout', ()),
                     budget=context['budget'], progress=progress, session=talk['session'],
                     **self.approving())

    def approving(self, asked=False):
        """What a doubt needs to ask before changing the library and to publish the
        change: on the full screen, which cannot ask in the middle, each change
        waits for approval (qa_triage pending); at the prompt, the person is asked.
        asked is True when the person asked for the change themselves."""
        args = getattr(self, 'args', None)
        found = approve.doubting(getattr(args, 'settings', None) or {},
                                 getattr(args, 'cache', '.'), getattr(args, 'library', None),
                                 None if getattr(args, 'plain', False) else False)
        return dict(found, approve=None, approve_edits=None) if asked else found

    def _blame(self, rs, doubt, settled):
        """Give the group the PR under test that the analyst found caused it, if its
        answer passed the checks; what to add to the line that says so."""
        pr = (doubt.answer or {}).get('pr') if settled else None
        if not pr:
            return ''
        for r in rs:
            if pr not in (b[0] for b in r.blamed):
                r.blamed.append((pr, f'the analyst ({self.analyst.name})',
                                 doubt.answer.get('summary', '')))
        return f'; {pr}, under test, caused it'

    def _account(self, r, doubt, settled):
        """Give r's group the analyst's account of the failure, if its answer passed
        the checks: kept, or waiting for approval; the account, or None."""
        if not (settled or doubt.held):
            return None
        before = r.analysis
        keep_account(self.results, r, doubt.answer, self.analyst.name, doubt.files,
                     doubt.workdir, None if settled else doubt.held)
        return r.analysis if r.analysis is not before else None

    def _proposed(self, r, doubt, settled, how):
        self._account(r, doubt, settled)
        return f'{r.job.id}: {how}, ' + (
            f'kept, wrote {", ".join(doubt.written)}' if settled and doubt.written else
            'no change to the records or the tree' if settled else 'not kept') + \
            self._blame(self.group_of(r), doubt, settled)

    def _keep_proposal(self, rs, talk, doubt, line, said, steps=(), cost=None):
        analyst, summary = self.analyst, (doubt.answer or {}).get('summary')
        talk['turns'].append({'who': analyst.name,
                              'text': '\n'.join([line] + ([summary] if summary else []))})
        said = [s for s in said if not s.startswith(f'Asking {analyst.name}')]
        account = rs[0].analysis if rs[0].analysis and \
            rs[0].analysis.get('summary') == summary else None
        self.state.keep(rs, 'proposal', analyst.name, cost, [line, *said], steps,
                        talk['session'], talk['workdir'], paid=cost is not None,
                        unit=self.units.get(analyst.name), summary=summary, account=account)
        if doubt.written:
            self.again()

    # The PRs the run tests.

    def qa_tracker(self):
        """The number of the run's QA tracker issue, or None."""
        found = next((re.search(r'/issues/(\d+)', h) for h in self.session.header
                      if h.startswith('QA tracker')), None)
        return found.group(1) if found else None

    def under_test(self):
        """{PR number: how it is known to be under test} of the PRs the run tests, in
        their order: those its QA tracker lists, those merged into its branch, as the
        ceph clone shows them, and those a watch of PRs found it tests; {} for a run of
        a base branch, or before they are found."""
        triage = self.session.triage
        found = {n: ['its QA tracker lists it']
                 for n in sorted(getattr(triage, 'batch_prs', None) or (), key=int)}
        for merged in list((getattr(triage, 'branches', None) or {}).values()):
            for what, _, _, files in merged:
                pr = re.match(r'PR #(\d+)$', what)
                if pr:
                    found.setdefault(pr.group(1), []).append(
                        f'merged into its branch, changing {len(files)} '
                        f'file{"" if len(files) == 1 else "s"}')
        for number, how in dict(self.followed).items():
            found.setdefault(number, []).extend(h for h in how if h not in found[number])
        return dict(sorted(found.items(), key=lambda item: int(item[0])))

    def suspected(self):
        """{PR number: [group numbers]} of the groups whose jobs ran a file a PR under
        test changes, or that an analyst found it caused."""
        found = {}
        for n, (_, rs) in self.numbered():
            for r in rs:
                for what in [pr for pr, _, _ in r.blamed] + [what for what, _ in r.suspects]:
                    pr = re.search(r'#(\d+)', str(what))
                    if pr and n not in found.setdefault(pr.group(1), []):
                        found[pr.group(1)].append(n)
        return found

    def do_prs(self, arg):
        """prs: the PRs the run tests, from its QA tracker and its branch, each with its
        title, from GitHub, and the groups whose jobs ran a file it changes. Free."""
        prs = self.under_test()
        if not prs:
            self.say('No PRs under test. The run is of a base branch, its QA tracker '
                     'and branch name none, or they have not been found yet.')
            return
        tracker = self.qa_tracker()
        self.say(f'{len(prs)} PR{"" if len(prs) == 1 else "s"} under test' +
                 (f', of QA tracker {places.tracker()}/issues/{tracker}' if tracker else '')
                 + ':', '')
        if not (self.args and getattr(self.args, 'settings', None) or {}).get('git'):
            from .cli import NO_CLONE
            self.say(NO_CLONE, '')
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            titles = dict(zip(prs, pool.map(pr_title, prs)))
        suspected = self.suspected()
        for number, how in prs.items():
            title = titles.get(number)
            groups = suspected.get(number)
            self.say(f'#{number}  ' + (f'{title[0]} ({title[1]})' if title else
                                       '(GitHub did not say its title)'),
                     f'    {"; ".join(how)}: {places.pull_url(number)}',
                     *([f'    the jobs of group{"" if len(groups) == 1 else "s"} '
                        f'{", ".join(map(str, groups))} ran a file it changes'] if groups else []))

    # The changes that wait for a person's approval.

    def waiting(self):
        """[(path, change)] of the changes to the records and the tree that wait for
        a person's approval, as qa_triage pending lists them."""
        return approve.waiting(getattr(self.args, 'cache', None) or '.')

    def held_lines(self, path, held):
        """What a change that waits for approval is, for a person deciding whether to
        keep it: what failed, as the analyst found it; what the change does; and the
        commit to inspect its code in."""
        problems = self.args.problems
        library, writes = approve.library_of(problems), held_writes(held, problems)
        added = [n for n in writes if not os.path.exists(os.path.join(library, n))]
        edited = [n for n in writes if n not in added]
        problem = held.get('problem')
        title = next((p.title for p in self.session.triage.problems if p.id == str(problem)),
                     None) if problem else None
        for change in held.get('changes') or []:
            if str(change.get('id')) == str(problem):
                with contextlib.suppress(yaml.YAMLError, AttributeError):
                    title = yaml.safe_load(change.get('yaml', '')).get('title') or title
        does = ((f'It places this job, and those that fail the same way, in {problem}' +
                 (f': {title}' if title else '')) if problem else
                'It decides this job, and those that fail the same way, as new, because '
                'no record has its problem yet')
        if held.get('alone'):
            # It settles the job, but the tool would not place jobs like it so itself.
            does = held['alone'].rstrip('.')
        made = approve.commit_of(path, held, problems)
        lines = [*self.held_whose(held), '',
                 str(held.get('summary') or 'The analyst gave no summary.').strip(), '',
                 f'{does}.' + (f' It adds {", ".join(added)}.' if added else '') +
                 (f' It changes {", ".join(edited)}.' if edited else '')]
        if held.get('what_changes'):
            lines += ['', 'What it changes (in the analyst\'s words):',
                      *[f'  {line}' for line in str(held['what_changes']).strip().splitlines()]]
        if held.get('scope'):
            lines += ['', 'How far it reaches beyond this job:',
                      *[f'  {line}' for line in held['scope']]]
        if held.get('resettles'):
            lines += ['', 'Jobs people settled earlier, which keeping this settles again (their '
                          'old answers are kept with them):',
                      *[f'  {line}' for line in held['resettles']]]
        if 'moved' in held:
            moved = held.get('moved') or []
            lines += ['', 'Effect on jobs triaged before:',
                      *([f'  {line}' for line in moved[:12]] or
                        ['  nothing: no other job changes'])]
            if len(moved) > 12:
                lines.append(f'  ... and {len(moved) - 12} more (the change command lists them all)')
        return lines + [
            '', 'Its checks passed when the analyst made it. Keeping it runs the checks '
                'again against the library as it is now, then pushes it to the shared '
                'library.',
            '', f'To inspect the code: git -C {made[0]} show {made[1][:12]}' if made else
            'No commit could be made for you to inspect; the change command shows it.']

    def held_whose(self, held):
        """Which job a change that waits for approval is for, for a person to know it:
        its group in this run, and what the tool says of it now, or the run it is of."""
        run, _, jid = str(held.get('job') or '').rpartition('/')
        if run != self.session.run:
            return [f'Job {jid} of run {run}, not this one. Open the review of that run '
                    'to see it.']
        for n, (_, rs) in self.numbered():
            mine = next((r for r in rs if r.job.id == jid), None)
            if mine is not None:
                return [f'Group {n} of this run, job {jid}' +
                        (f' (one of its {len(rs)} jobs)' if len(rs) > 1 else '') +
                        f': {report.headline(mine)}']
        return [f'Job {jid} of this run (it is in no group now)']

    def change_lines(self, path, held):
        """A change that waits for approval, whole: what the analyst found, and the
        commit of what it writes, as git shows it."""
        made = approve.commit_of(path, held, self.args.problems)
        shown = []
        if made:
            p = subprocess.run(['git', '-C', made[0], 'show', '--stat', '--patch', made[1]],
                               capture_output=True, text=True, timeout=120)
            shown = p.stdout.splitlines() if p.returncode == 0 else \
                [f'git show {made[1]}: {p.stderr.strip()}']
        else:
            for name, text in held_writes(held, self.args.problems).items():
                shown += [f'{name}:', *text.splitlines(), '']
        moved = held.get('moved') or []
        return [*self.held_lines(path, held), '', 'What the analyst found:', '',
                str(held.get('explanation') or '').strip(), '',
                *(['Every job whose result it changes:', *[f'  {m}' for m in moved], '']
                  if len(moved) > 12 else []), *shown]

    def _held(self, arg):
        """[(path, change)] of the changes that wait for approval that arg names: their
        numbers, as pending lists them, or all."""
        held, words = self.waiting(), arg.split()
        if not held:
            raise ValueError('No change waits for approval.')
        if words == ['all']:
            return held
        if not words or not all(w.isdigit() and 1 <= int(w) <= len(held) for w in words):
            raise ValueError(f'give the numbers of waiting changes (1 to {len(held)}) '
                             'or all; pending lists them')
        return [held[int(w) - 1] for w in dict.fromkeys(words)]

    def do_pending(self, arg):
        """pending: the changes to the records and the tree that wait for your
        approval, numbered: change N shows one, approve N keeps it, reject N drops it;
        and those kept here and never pushed, as when a push failed, which push
        pushes. Free."""
        held, kept = self.waiting(), self.unpushed()
        if not held:
            self.say('No change waits for approval.')
        for n, (path, change) in enumerate(held, 1):
            lines = self.held_lines(path, change)
            self.say(f'[{n}] {change.get("job")}', *(f'    {line}' for line in lines[2:]
                                                     if line), '')
        if held:
            self.say('change N shows one in full. approve N (or all) checks it again and '
                     'keeps it. reject N drops it.')
        if kept:
            self.say('', f'{len(kept)} change{"" if len(kept) == 1 else "s"} kept here and '
                         'never pushed, as when a push failed: no one else has them. push '
                         'pushes them; push without COMMIT... leaves out those named.',
                     *(f'    {self.unpushed_lines(c)[0]}' for c in kept))

    def do_change(self, arg):
        """change N: the change N that waits for approval, whole: what the analyst
        found, and the commit of what it writes. Free."""
        for path, held in self._held(arg):
            self.say(*self.change_lines(path, held))

    def do_approve(self, arg):
        """approve N... | all: keep the changes that wait for approval, numbered as
        pending lists them: each is made again onto the library as others have
        changed it meanwhile, keeping what both did, checked again, and if it still
        passes, written and pushed to the shared library. Free: no agent is asked."""
        todo, kept = self._held(arg), 0
        # One context for them all: making it reads every run triaged before.
        context = self.learning() if todo else None
        for path, held in todo:
            doubt, took = self._doubting(held, context), []
            settled, report, clash = self._settle_again(doubt, held, context, took)
            if settled:
                approve.approved(path, held)
                kept += 1
                self.say(f'{held.get("job")}: kept' +
                         (f' (remade on top of what others changed meanwhile: '
                          f'{", ".join(took)})' if took else '') +
                         (f', wrote {", ".join(doubt.written)}' if doubt.written else ''))
                continue
            failing = approve.failing(report)
            needless = self._needless(doubt, held)
            number = next((n for n, (p, _) in enumerate(self.waiting(), 1) if p == path), None)
            self.say(f'{held.get("job")}: {approve.NOT_KEPT}, so it is still waiting; '
                     'reject drops it. ' + needless + (
                         'Others have changed the same files meanwhile, in ways that clash '
                         'with it:' if clash else
                         'Checked again against the library as it is now, it fails these '
                         'checks, which stop a change from undoing what the library already '
                         'gets right:' if failing
                         else 'It passed the checks, but the library kept changing while it '
                              'was checked. Press A to try again.'),
                     *(f'    {line}' for line in clash or failing))
            if (clash or failing) and number:
                self.say(f'Run "revise {number}" to ask the analyst to remake it for the '
                         'library as it is now (costs AI).')
            self.say('')
        self.say(f'Kept {kept} of the {len(todo)} change{"" if len(todo) == 1 else "s"}.')
        if kept:
            self.again()

    def _settle_again(self, doubt, held, context, took):
        """(settled, the checks' report, what clashes) of a change that waits, checked
        again and kept if it passes: made again onto what others changed meanwhile.
        One that does not know what it was made on, kept before changes did, is
        merged only where the two sides do not clash; where they do, it is checked as
        it was, and what clashes is said only if that fails too."""
        def rebased(answer):
            return self._rebase(answer, context, took)
        try:
            settled, report = doubt.settle(held, rebase=rebased)
            return settled, report, []
        except approve.Clash as e:
            if held.get('before') is not None:
                return False, [], e.clashes
            clash = e.clashes
        settled, report = doubt.settle(held)
        return settled, report, [] if settled else clash

    @staticmethod
    def _rebase(answer, context, took):
        change, found = approve.rebase(answer, context['problems_dir'], context['nodes_dir'])
        took.extend(found)
        return change

    @staticmethod
    def _needless(doubt, held):
        """What to say of a change that waits, if the library as it is now places its
        job as the change would: it may not be needed any more; else ''."""
        want = problem_id(held.get('problem'))
        result = getattr(doubt, 'result', None)
        if want and result is not None and placed(result) == want:
            return (f'The library already places the job in {want}, as the change would, '
                    'so the change may not be needed any more. ')
        return ''

    def do_revise(self, arg):
        """revise N | <run>/<job>: ask the analyst to make change N again, numbered as pending lists
        them, for the library as others have changed it since: one that no longer
        passes the checks. Its new change waits for approval in place of the old; if
        it does not pass either, the old one still waits. Costs AI."""
        found = [(p, h) for p, h in self.waiting() if h.get('job') == arg.strip()] or \
            self._held(arg)
        if len(found) != 1:
            raise ValueError('give the number of a waiting change, or its job; pending '
                             'lists them')
        [(path, held)] = found
        context, took = self.learning(), []
        doubt = self._doubting(held, context, asked=False)
        doubt.setup()
        answer = dict(held, problem=problem_id(held.get('problem')))
        try:
            change = self._rebase(answer, context, took)
            ok, report, _ = doubt.check(change)
            why = approve.failing(report)
        except approve.Clash as e:
            # As approve decides: one that knows what it was made on clashes; one that
            # does not is checked as it was.
            ok, why = False, e.clashes
            if held.get('before') is None:
                ok, report, _ = doubt.check(answer)
                why += approve.failing(report)
        if ok:
            self.say(f'{held.get("job")}: it passes the checks against the library as it is '
                     'now, so approve can keep it without asking the analyst.')
            return
        note = REVISE.format(why='\n'.join(why))
        run, _, jid = str(held.get('job')).rpartition('/')
        # Its own session, if the analyst is the one that made it; else a new one, told
        # the doubt first, in a directory of its own: the change that waits keeps the
        # evidence it quotes.
        made_by = held.get('analyst') or (self.state.latest(jid, 'lesson', 'doubt') or {}).get(
            'agent')
        resumable = held.get('session') and made_by == self.analyst.name
        doubt.session = held['session'] if resumable else None
        if not resumable:
            doubt.workdir = f'{doubt.workdir.rstrip(os.sep)}-revised'
        doubt.held = None
        try:
            with self.turn('analyst', jid):
                settled = doubt.run(note if resumable else
                                    (lambda: f'{doubt.instructions()}\n\n{note}'))
        except JudgeError as e:
            settled = False
            self.say(f'Not revised: {e}')
        if doubt.held or settled:
            approve.superseded(path, held, doubt.held)
        cost = doubt.cost() or 0
        line = (f'{held.get("job")}: revised, ' + (
            'its new change waits for your approval and replaces the old one '
            '(press A to review it)'
            if doubt.held else 'kept' if settled else
            'but its revision does not pass the checks either, so the old change is '
            'still waiting; reject drops it') + f' (cost {cost:.2f}); see {doubt.workdir}/analysis.md')
        self.say(line)
        rs = [r for r in self.results if r.job.path == held.get('job')]
        if rs:
            self.state.keep(rs, 'revision', self.analyst.name, cost, [line], (), doubt.session,
                            doubt.workdir, unit=self.units.get(self.analyst.name),
                            summary=(doubt.answer or {}).get('summary'))
        if settled:
            self.again()

    def do_reject(self, arg):
        """reject N... | all: drop changes that wait for approval, numbered as pending
        lists them: the library is left as it is, and each is set aside in the cache,
        its commit still there to inspect. Free."""
        cache = getattr(self.args, 'cache', None) or '.'
        for path, held in self._held(arg):
            approve.reject(path, cache)
            self.say(f'{held.get("job")}: rejected; it is set aside in '
                     f'{approve.rejected(cache)}')

    def _doubting(self, held, context=None, asked=True):
        """A doubt that checks again a change kept for approval, and keeps it: the
        person approved it; without asked, one whose change waits for approval again,
        as a new change does. context is what learning gives, if made already."""
        if not self.analyst:
            raise ValueError('no analyst: give --analyst, or set analyst in a config file '
                             '(approving checks the change again with the analyst)')
        context = context or self.learning()
        run, _, jid = str(held.get('job')).rpartition('/')
        job = context['jobs_for'](run).get(jid) or Job(run, jid, '', '', '')
        by = held.get('by') or getpass.getuser()
        doubt = Doubt(job, context['files_for'](job), context['problems_dir'],
                      context['labels_dir'], self.analyst,
                      held.get('workdir') or os.path.join(context['workdir'], jid),
                      context['files_for'], context['jobs_for'], context['tracker'],
                      expected=held.get('expected'), why=held.get('why') or '', by=by,
                      corpus=context['corpus'], say=self.say, search=context['search'],
                      source=context['source'], nodes_dir=context['nodes_dir'],
                      history=context['history'], holdout=context.get('holdout', ()),
                      said_by_people=not str(by).startswith('qa_triage'),
                      doubted=bool(held.get('doubted')),
                      **dict(self.approving(asked=asked),
                             **({'scope_hold': None} if asked else {})))
        # Its session, for the evidence it kept: revise goes on with it only if the
        # analyst asked is the one that made it.
        doubt.session = held.get('session') or doubt.session
        return doubt

    # Talking with the analyst in its own program.

    def program(self, job_id):
        """(the command that opens the analyst's own program on its discussion of a
        job, the directory it runs in), once the discussion is ready for it; or
        None."""
        talk = self._talk(job_id)
        if not (talk and talk.get('live') and talk.get('session')):
            return None
        workdir = os.path.abspath(talk['workdir'])
        return self.analyst.interactive(workdir, talk['session']), workdir

    def do_ready(self, arg):
        """ready N: get the analyst's discussion of group N's first job ready to go on
        in the analyst's own program, as talk does, without opening it; and say the
        command that opens it. Costs a turn of the analyst's, unless it is ready."""
        rs, rest = self.group(arg)
        self._ready(rs, response=rest.strip() == 'response')

    def _ready(self, rs, response=False):
        """Get the analyst's discussion of rs's first job ready for its own program;
        with response, to discuss its response to the person's doubt, going on from
        the doubt's own session."""
        if response:
            self.respond(rs, live=bool(self.analyst and self.analyst.program))
            if not self.analyst.program:
                self.say(f'Ready. Use "discuss {rs[0].job.id} MESSAGE" to talk with it here, '
                         f'then "digest {rs[0].job.id}" to ask for its final answer.')
                return
        elif not (self.analyst and self.analyst.program):
            raise ValueError(f'{self.analyst.name if self.analyst else "no analyst"} has no '
                             'program of its own to talk in; use discuss to talk with it here')
        job_id = rs[0].job.id
        if not self.program(job_id):
            self._discuss(rs, LIVE, who='qa_triage',
                          shown=f'(Asked it to get ready to talk in {self.analyst.program}, '
                                f'and to write its proposal to {PROPOSAL}.)')
            self._talk(job_id)['live'] = True
            self.state.save()
        argv, workdir = self.program(job_id)
        self.say(f'Ready: {shlex.join(argv)}  (in {workdir})')

    def respond(self, rs, live=True):
        """Begin a discussion of the analyst's response to the person's doubt about
        rs's first job: in the doubt's own session, which has all it found, told to
        discuss rather than look further. live, for its own program; otherwise here,
        with discuss. Costs a turn of the analyst's."""
        r, analyst = rs[0], self.analyst
        found = self.response_of(r.job.id)
        if not (analyst and found):
            raise ValueError(f'{r.job.id}: there is no response to discuss')
        latest = found[0]
        if latest['agent'] != analyst.name or not (latest.get('session') and analyst.resumes):
            raise ValueError(f'the response is {latest["agent"]}\'s, and {analyst.name} cannot '
                             f'continue its session; choose {latest["agent"]} as the analyst (o)')
        talk = {'agent': analyst.name, 'session': latest['session'],
                'workdir': latest['workdir'], 'turns': [], 'paid': self._session_cost(latest),
                'response': True}
        self.state.discussions.setdefault(r.job.id, []).append(talk)
        self._discuss(rs, RESPONSE_TALK, who='qa_triage',
                      shown='(Asked it to discuss its response with you' +
                            (f', in {analyst.program}.)' if live else '.)'))
        talk['live'] = bool(live)
        self.state.save()

    def do_talk(self, arg):
        """talk N: talk with the analyst about group N's first job in the analyst's own
        interactive program, if it has one, on this terminal, until you leave it. It goes on
        from the discussion of the job, with the evidence and the instructions; when
        you leave, the proposal it wrote, if any, is checked, as back says. Getting
        ready costs a turn of the analyst's, and what is said there costs too."""
        rs, rest = self.group(arg)
        response = rest.strip() == 'response'
        self._ready(rs, response=response)
        argv, workdir = self.program(rs[0].job.id)
        since = time.time()
        subprocess.run(argv, cwd=workdir, env=getattr(self.analyst, 'env', lambda: None)())
        if response:
            # Then the analyst gives its final answer, from the discussion.
            self.do_digest(rs[0].job.id)
        else:
            self._back(rs, since)

    def do_back(self, arg):
        """back N SINCE: what talk does when you leave the analyst's program, SINCE
        (seconds since 1970) being when you went to it: check the proposal it wrote
        there, in proposal.json, and keep it if it passes the checks, as propose does.
        Asks the analyst nothing."""
        rs, since = self.group(arg)
        self._back(rs, float(since or 0))

    def _back(self, rs, since):
        r, analyst = rs[0], self.analyst
        talk = self._talk(r.job.id)
        if not talk:
            raise ValueError(f'{r.job.id} has no discussion with '
                             f'{analyst.name if analyst else "an analyst"}')
        talk['turns'].append({'who': 'you', 'text': f'(Talked with it in {analyst.program}' +
                              (f', {max(1, round((time.time() - since) / 60))} min' if since
                               else '') + '.)'})
        path = os.path.join(talk['workdir'], PROPOSAL)
        if not (os.path.exists(path) and os.path.getmtime(path) >= since):
            line = f'{r.job.id}: talked in {analyst.program}; it wrote no proposal'
            self.say(line)
            talk['turns'].append({'who': 'qa_triage', 'text': line})
            self.state.keep(rs, 'discussion', analyst.name, None, [line], (), talk['session'],
                            talk['workdir'], paid=False)
            return
        # Checked once: the next one it writes is new.
        kept = os.path.join(talk['workdir'], next_tag(talk['workdir'], 'proposal', '.json') +
                            '.json')
        os.replace(path, kept)
        said, show = self.listening()
        doubt = self._proposing(r, talk, show, None)
        try:
            with open(kept) as f:
                answer = json.load(f)
            if not isinstance(answer, dict):
                raise ValueError('not a JSON object')
        except ValueError as e:
            line = (f'{r.job.id}: proposed in {analyst.program}, not kept: its {PROPOSAL} '
                    f'does not load ({e}). The file is {kept}')
        else:
            settled, _ = doubt.settle(answer)
            line = self._proposed(r, doubt, settled, f'proposed in {analyst.program}') + (
                '' if settled else f'; the checks are at the end of {talk["workdir"]}/'
                                   'analysis.md, if you want to tell it about them')
        self.say(line)
        self._keep_proposal(rs, talk, doubt, line, said)

    def choices(self):
        """The analysts to choose from: the config's agents, and each kind of agent
        installed here, with its own default model."""
        agents = (getattr(self.args, 'settings', None) or {}).get('agents', {})
        return list(dict.fromkeys([*agents, *(spec for spec, _ in installed())]))

    def described(self):
        """[(name, the name of the analyst it makes, its own program or None)] for the
        analysts to choose from, the one asked now among them."""
        agents = (getattr(self.args, 'settings', None) or {}).get('agents', {})
        found = []
        for name in self.choices():
            try:
                agent = make_agent(name, agents, files=True)
            except ValueError:
                continue
            found.append((name, agent.name, agent.program))
        now = self.analyst
        if now and now.name not in [made for _, made, _ in found]:
            found.insert(0, (now.name, now.name, getattr(now, 'program', None)))
        return found

    def do_analyst(self, arg):
        """analyst [NAME]: the analyst that learn, doubt, talk, discuss and propose
        ask: one of the config's agents, or any agent, as --analyst takes. With no
        name, the analyst now, and the ones to choose from."""
        if not arg.strip():
            found = self.described()
            width = max(len(name) for name, _, _ in found)
            self.say(f'The analyst is {self.analyst.name if self.analyst else "none"}. '
                     'To choose another, type analyst NAME, where NAME is one of:',
                     *[f'  {name:<{width}}  talk: {program or "here, with discuss"}'
                       for name, _, program in found])
            return
        settings = getattr(self.args, 'settings', None) or {}
        self.analyst = make_agent(arg.strip(), settings.get('agents', {}), files=True)
        self.units.update(units(self.analyst))
        self.say(f'The analyst is now {readable(self.analyst.name)}.')

    # Settings changed while it is open.

    def do_settings(self, arg):
        """settings: the setup page, as qa_triage setup shows it, to change the settings
        in your config file; what is saved there, the review takes up at once where it
        can."""
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise ValueError('the setup page needs a terminal')
        page = setup.Setup()
        setup.run(page=page)
        self.say(self.take(page.since()))

    def take(self, changed):
        """Take up settings saved while the review is open, {setting: its value, None
        for its default}, as config.load gives them: those it can, from now on; the
        rest are the triage's, done with the ones it had, for the next run. What was
        taken up and what was not, in a sentence. The verdicts given stay."""
        if not changed:
            return 'No settings were changed.'
        args, settings = self.args, self.args.settings
        titles = dict(setup.TITLES, agents='agent keys')
        now, later, notes = [], [], []
        for name, value in changed.items():
            value = config.DEFAULTS.get(name) if value is None else value
            if name in LATER or name not in config.DEFAULTS:
                later.append(titles.get(name, name))
                continue
            if name == 'agents':
                # Each agent's settings, as they are now.
                value = dict(settings.get('agents') or {}, **value)
            settings[name] = value
            if name in ('judge', 'analyst', 'learn_max', 'learn_budget', 'lessons_at_once',
                        'judges_at_once'):
                setattr(args, name, value)
            if name == 'cited_lines':
                self.session.triage.cited_lines = value
            if name == 'tracker_key':
                try:
                    use_tracker_key(tracker_key(value))
                except ValueError as e:
                    notes.append(f'Not using the tracker key: {e}.')
            now.append(titles.get(name, name))
        if {'judge', 'analyst', 'agents'} & set(changed) and self.agents:
            judge, analyst = self.agents()
            if {'judge', 'agents'} & set(changed):
                self.judge = judge
            if {'analyst', 'agents'} & set(changed):
                self.analyst = analyst
            self.units.update(units(self.judge, self.analyst))
        said = [f'Applied now: {", ".join(now)}.' if now else '',
                f'Applied from the next review: {", ".join(later)}.' if later else '']
        if {'judge', 'analyst'} & set(changed):
            said.append(f'The judge is {readable(self.judge.name) if self.judge else "none"}, '
                        'the analyst '
                        f'{readable(self.analyst.name) if self.analyst else "none"}.')
        return ' '.join(part for part in said + notes if part)

    # Leaving.

    def do_quit(self, arg):
        """quit: leave the review, writing the report as it is now. What the agents
        said is kept already."""
        if not self.saved:
            self.write()
        self.say(f'Report: {self.session.out}/report.md', self.spent())
        return True

    do_exit = do_quit

    def do_EOF(self, arg):
        self.say('')
        return self.do_quit(arg)
