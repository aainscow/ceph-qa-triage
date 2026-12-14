"""A run's review, in qa_triage serve: the review of review.py, held open in serve's
process for a person to work through in the browser (see docs/web-review.md).

A ReviewHost is one run's review. It builds the same Review that qa_triage review does,
without a terminal, and keeps it as long as it is open: the Review is never made again
for a click, as that would triage the run again. It holds the lock of the run's review
(review.hold) while it is open, so that no terminal review writes the same files.

What changes the review, such as a retriage, is done one at a time on the host's own
worker thread, through Review.in_background, as the terminal's background work is; the
page asks for the host's status as it goes. What only looks at it is done on the
request's thread, with its own output.

The walk-through (walk, open_link, lines, find, filter) reads the job's files through
the viewer's Documents and Readers, which the host keeps, a few at a time, for the page
to ask for by an id it gives: the page never names a path of this machine."""

import argparse
import cmd
import collections
import dataclasses
import hashlib
import io
import json
import os
import posixpath
import queue
import re
import shlex
import threading
import time
import traceback
import urllib.parse

from triage_core import places, web
from triage_core.screen import parts

from . import (approve, archive_host, marks, report, review as review_mod, runpage, sources,
               trackerpane, viewer, walk)
from .sources import ArchiveError, github_token, tracker_key

# How many finished actions the host remembers.
HISTORY = 20
# The most of an action's or a load's output that its status says.
TAIL = 6000
# The most files and readers (an ssh process each, for a job on the archive's host) the
# host keeps open for the walk-through; the oldest unused are closed for newer ones.
MOST_DOCS, MOST_READERS = 40, 6
# The most lines one request answers, the most of a line it sends, and the most of a
# line's matches it marks.
MOST_LINES, CUT, MOST_SPANS = 500, 4000, 200
# How long a request waits for lines being fetched, for a search to land, and for a
# filter to find something, before it answers with what it has.
WAIT_LINES, WAIT_FIND, WAIT_FILTER = 5.0, 3.0, 2.0
# The most hits of a filter, and files of a glob, one answer says.
MOST_HITS, MOST_FILES = 500, 500
# The review commands a read of a command line may run (host.look): each only says what it
# finds. None writes a file, asks an agent (so none spends), posts, pushes, changes the
# review's state or opens a program, and each was read in review.py to check it.
LOOKS = (
    'show',       # a group's first job, as the tree and the agents explained it
    'summary',    # the numbered groups and what the agents have cost
    'files',      # the files of a job's archive, by glob
    'grep',       # lines of a job's archive files that a regex finds
    'prs',        # the PRs under test, with their titles from GitHub (free)
    'cost',       # what the judge and the analyst have cost
    'pending',    # the changes that wait for approval, and the kept ones not pushed
    'change',     # one waiting change, whole (git show of its commit)
    'response',   # the analyst's response to a doubt
    'unapplied',  # the changes kept here that push set aside
    'help',       # the list of these commands: said here, as the Review's own help
                  # writes to the terminal, not to the request
)
# Left out on purpose: history (it toggles the review's flag), wiki and comment (the
# Finish steps hold them), open, settings, talk, ready, draft and everything that posts,
# pushes, approves or asks an agent.


class HostError(Exception):
    """What a request asks of a host that it cannot do, and the HTTP code that says so; for
    an answer that is not right, what is wrong with it."""

    def __init__(self, message, code=409, wrong=None):
        super().__init__(message)
        self.code, self.wrong = code, list(wrong or [])


class Buffer:
    """Where a command says what it says, to be read by another thread while it works."""

    def __init__(self):
        self._lines, self._lock = [], threading.Lock()

    def write(self, text):
        with self._lock:
            self._lines.append(text)
        return len(text)

    def flush(self):
        pass

    def getvalue(self):
        with self._lock:
            return ''.join(self._lines)

    def tail(self, limit=TAIL):
        text = self.getvalue()
        return text if len(text) <= limit else '...' + text[-limit:]


class Action:
    """What the worker does for a person: a command line of the review, with a title,
    its output, and the error it ended with, if it did. group is the number of the group
    it is for, if it is for one. resolve(), if given, gives the line once the action's
    turn comes, as the review is then (None: nothing is left to do), where the line a
    person asked for may not name what they meant by then. call(review), if given, is done
    in place of the line (which then only says what it is): for what a command line cannot
    carry, such as the text of a post that a person edited."""

    def __init__(self, title, line, resolve=None, group=None, call=None):
        self.title, self.line, self.out = title, line, Buffer()
        self.resolve, self.group, self.call = resolve, group, call
        self.error = self.started = self.ended = None
        self.when = time.strftime('%Y-%m-%d %H:%M:%S')

    def describe(self, full=False):
        """The action as the page shows it."""
        output = self.out.getvalue() if full else self.out.tail()
        took = (self.ended or time.time()) - self.started if self.started else None
        return {'title': self.title, 'output': output, 'error': self.error, 'when': self.when,
                'seconds': round(took, 1) if took is not None else None}


def review_args(base, run):
    """The args of the review of run, as qa_triage review takes them, from those of the
    qa_triage that serves (whose setup, the settings and the library, is done): the run
    by its exact name, all its failed and dead jobs, and the output in the cache's
    folder for the run, which its run page reads."""
    return argparse.Namespace(**dict(
        vars(base), run=run, out=None, jobs=None, status='fail,dead', known=None, check=None,
        qa_tracker=None, relearn=False, since=None, quiet=True, plain=False))


def default_agents(args):
    """(the judge, the analyst) of args, as qa_triage review makes them. ValueError, saying
    why, if they cannot be made or cannot run here."""
    from . import cli
    judge = cli.make_judge(args.judge, args.settings['agents'])
    # The analyst is asked only when the person says, so it can be the judge's agent.
    analyst = cli.make_analyst(args, fallback=True)
    why = cli.unready(judge, analyst)
    if why:
        raise ValueError(why)
    return judge, analyst


def default_build(args, problems, judge, analyst):
    """(the review, load(say)) of args, as cli.reviewing makes them."""
    from . import cli
    return cli.reviewing(args, problems, judge, analyst)


def name_of(agent):
    return getattr(agent, 'name', None) or str(agent) if agent else None


def _archived(run, job_id, rel):
    """The URL of a file of a job's archive, at qa-proxy."""
    return f'{places.archive()}/{run}/{job_id}/{rel}'


def _said(step, job_id):
    """step as it is said to a person, to read or to copy: its evidence directories, which
    are on this machine, left out."""
    links = [dataclasses.replace(link, file=f'{link.file} (the evidence the judge saw)',
                                 evidence='', job=job_id) if link.evidence else link
             for link in step.links]
    return dataclasses.replace(step, links=links)


class Opened:
    """A file the page has open in the walk-through: its viewer Document, the key of the
    Reader that has it, the job it is of, and the finds and filters running on it."""

    def __init__(self, ident, document, key, root, rel, job):
        self.id, self.document, self.key = ident, document, key
        self.root, self.rel, self.job = root, rel, job
        self.dropped = False
        self.searches = {}


class Search:
    """A find or a filter of a file, as the host keeps it so that the page, asking again,
    is told how far it has got. going() is true until it is cancelled, or its file is
    dropped."""

    def __init__(self, opened):
        self.opened, self.cancelled = opened, False
        self.said, self.line, self.text, self.error = '', None, None, None
        self.finished = threading.Event()
        self.hits, self.done = [], [False]

    def going(self):
        return not (self.cancelled or self.opened.dropped)

    def say(self, text):
        """A find's word of how far it has got; an error ends it."""
        self.said = text
        if text.startswith('error:'):
            self.error = text
            self.finished.set()

    def land(self, line, text):
        """A find's end: the line it found, None if none."""
        self.line, self.text = line, text
        self.finished.set()


def regex_of(pattern, ignore_case):
    """The compiled pattern, as the viewer's host compiles it; a 400 if it is not one."""
    if not pattern:
        raise HostError('No regex to look for.', 400)
    try:
        return re.compile(pattern, re.I if ignore_case else 0)
    except re.error as e:
        raise HostError(f'Not a regex: {e}', 400)


def shown(text):
    """A line of a log as the page shows it, cut if it is very long."""
    text = viewer.printable(text)
    if len(text) <= CUT:
        return text, text
    return text[:CUT], f'{text[:CUT]} ... [the line is {len(text):,} characters long]'


def spans_of(regex, text):
    """[start, end] of each match of regex in text, for the page to mark."""
    found = []
    for m in regex.finditer(text) if regex else ():
        if m.end() > m.start():
            found.append([m.start(), m.end()])
            if len(found) >= MOST_SPANS:
                break
    return found


# What the AI's actions are: the terminal's j, J, l, L, u and d.
AI_WHATS = ('judge', 'judge-again', 'learn', 'learn-again', 'judge-all', 'doubt')
# The most characters of a doubt's why, and the start of the line of a change that says
# where its commit is on this machine, which the page is not told.
MOST_WHY, INSPECT = 4000, 'To inspect the code: git -C'

# The kinds of record `track` keeps, the first its default.
TRACK_KINDS = ['product', 'test', 'infra']
# The most characters of the text of a post, and the addresses of the tracker's issues and
# of its wiki (as the terminal's W says them).
MOST_POST = 60000
# What a post or a push of the Finish panel says when what it would post or push is not what
# the page showed (the review changed meanwhile).
CHANGED = ('It changed since the page showed it, so nothing was posted or pushed: look at it '
           'again.')


def github_ready():
    """True if a comment can be posted on GitHub: gh is signed in, or a token is set."""
    from . import setup as setup_page
    return bool(setup_page._gh_user() or sources._token())


def _ref(url):
    """('issue' or 'pr', its number) of a tracker issue's or a PR's URL, else None."""
    kind, found = marks.kind_of(str(url or '')), marks.NUMBER.search(str(url or ''))
    if found and kind in ('tracker', 'pr'):
        return ('issue' if kind == 'tracker' else 'pr'), int(found[1])
    return None


def _named(ident):
    """('issue' or 'pr', number) of a record's id or an issue it names (12345, #12345,
    PR 123, or a URL of either), else None."""
    found = re.fullmatch(r'(PR)?\s*#?(\d+)', str(ident).strip(), re.I)
    if found:
        return ('pr' if found[1] else 'issue'), int(found[2])
    return _ref(ident)


def record_refs(problem):
    """{('issue' or 'pr', number)} that a record is: its id, what its tracker URL names,
    and the issues it says people place the same failures in too (also), as
    graph.agrees takes them."""
    refs = {_named(problem.id), _ref(getattr(problem, 'tracker', ''))}
    refs |= {_named(other) for other in getattr(problem, 'also', None) or []}
    refs.discard(None)
    return refs


def answer_agrees(what, links, r, blamed_pr=None):
    """True if a person's answer (what, and its links, [{kind, url}]) is what the review's
    result r already is: known, and a link is the record r is placed in, its PR, or an
    issue the record says people place these failures in too; new, and r's verdict is
    new (as graph.agrees has it for the judge), in no record, and no PR under test is
    blamed; a regression, and a PR link is one r blames. blamed_pr is the number of the PR an analyst found caused it, if
    one did."""
    refs = {_ref(link['url']) for link in links} - {None}
    if what == 'known':
        return bool(r.problem and refs & record_refs(r.problem))
    blamed = {int(n[0]) for n in (re.search(r'\d+', str(b[0])) for b in r.blamed or []) if n}
    if blamed_pr:
        blamed.add(int(blamed_pr))
    if what == 'new':
        return r.verdict == 'new' and not r.problem and not blamed
    if what == 'regression':
        return any(kind == 'pr' and number in blamed for kind, number in refs)
    return False


def relative(rel):
    """rel, as the archive's host takes it: relative to the job's directory, and not out
    of it; HostError 400 if it is not."""
    rel = str(rel or '')
    try:
        archive_host._path('/', rel)
    except ValueError:
        raise HostError(f'{rel} is not a file of the job.', 400)
    return posixpath.normpath(rel)


class ReviewHost:
    """The review of one run, held open for the browser. build(args, problems, judge,
    analyst) gives the review and the load(say) that triages the run into it; agents(args)
    the judge and the analyst. mark(jobs, said) keeps a person's answer for jobs of the run
    as serve's Site does (it gives ([what is wrong], the run page's address)); folder is
    where the run's marks are kept."""

    def __init__(self, run, args, problems, build=None, agents=None, mark=None, folder=None):
        self.run, self.problems = run, problems
        self.mark, self.folder = mark, folder
        # What reads the tracker pane's issues and PRs, made as it is first asked.
        self.reader, self._reader_lock = None, threading.Lock()
        self.args = review_args(args, run)
        self.build, self.agents = build or default_build, agents or default_agents
        self.out = self.args.out or os.path.join(self.args.cache, 'runs', run)
        # closed, loading, ready, failed, or elsewhere: the run's review is open in
        # another qa_triage, whose lock we could not take.
        self.state, self.error, self.elsewhere = 'closed', None, None
        self.review = self.lock = self.worker = None
        self.judge = self.analyst = None
        self.loading = Buffer()
        self.waiting, self.current = [], None
        self.history = collections.deque(maxlen=HISTORY)
        self.finished = 0
        self.actions = queue.Queue()
        self._lock = threading.Lock()
        # Held while a read gives the review its history flag, which is the review's.
        self._reading = threading.Lock()
        # The walk-through's: the steps made of each job's result, {job id: (the result
        # they were made from, [Step])}; the files open, {id: Opened}, and the readers
        # that have them, {key: Reader}, each the least recently used first; the files
        # of each job that a listing has named, {job id: {path}}, the only ones a page
        # may open besides a link's. _keep guards them all.
        self.most_docs, self.most_readers = MOST_DOCS, MOST_READERS
        self._walks, self._docs, self._readers = {}, collections.OrderedDict(), \
            collections.OrderedDict()
        self._listed, self._made = {}, 0
        self._keep = threading.RLock()

    # Opening and closing.

    def open(self):
        """Take the lock of the run's review and load it, on a thread of its own: its
        state says how that goes. Nothing happens if it is open or loading already."""
        with self._lock:
            if self.state in ('loading', 'ready'):
                return
            self.error = self.elsewhere = None
            try:
                lock = review_mod.hold(self.out, 'browser')
            except OSError as e:
                self.state, self.error = 'failed', f'cannot write {self.out}: {e}'
                return
            if lock is None:
                self.state, self.elsewhere = 'elsewhere', review_mod.held_by(self.out)
                return
            self.lock, self.state = lock, 'loading'
            self.loading = Buffer()
        threading.Thread(target=self._load, daemon=True).start()

    def _load(self):
        try:
            self.judge, self.analyst = self.agents(self.args)
            review, load = self.build(self.args, self.problems, self.judge, self.analyst)
            self.review = review
            load(lambda line: print(line, file=self.loading))
        except Exception as e:  # noqa: BLE001 - shown on the page, as a triage's error is
            self.loading.write(traceback.format_exc())
            self._release()
            self.review = None
            self.state, self.error = 'failed', f'{type(e).__name__}: {e}'
            return
        self.worker = threading.Thread(target=self._work, daemon=True)
        self.worker.start()
        self.state = 'ready'

    def _release(self):
        lock, self.lock = self.lock, None
        if lock:
            lock.close()

    def close(self):
        """Close the review: the lock is let go, and the review forgotten. It is not
        closed while it loads or works."""
        with self._lock:
            if self.state == 'loading':
                raise HostError('The review is still loading: close it once it has.')
            if self.current or self.waiting:
                raise HostError('The review is at work: stop it, or wait, before closing.')
            self.shutdown()

    def shutdown(self):
        """Close the review, whatever it is doing: serve stops."""
        if self.worker:
            self.actions.put(None)
            self.worker = None
        self._release()
        self.close_files()
        self.reader = None
        self.review, self.state, self.error, self.elsewhere = None, 'closed', None, None

    def busy(self):
        """True if the review is open, loading or not."""
        return self.state in ('loading', 'ready')

    # The worker: one action at a time.

    def act(self, title, line, resolve=None, group=None, call=None):
        """Have the worker do the review's command line (or call(review)), once the
        actions before it are done."""
        self._ready()
        action = Action(title, line, resolve, group, call)
        with self._lock:
            self.waiting.append(action)
        self.actions.put(action)
        return action

    def _work(self):
        while True:
            action = self.actions.get()
            if action is None:
                return
            with self._lock:
                if action not in self.waiting:
                    # Stopped while it waited.
                    continue
                self.waiting.remove(action)
                self.current = action
            self._do(action)
            with self._lock:
                self.current = None
                self.history.append(action)
                self.finished += 1

    def _do(self, action):
        """Do an action, and give the review what agents said meanwhile, as the screen
        does (Screen.finished): whatever it raises is its error."""
        review = self.review
        action.started = time.time()
        since = getattr(review, 'generation', 0)
        try:
            review.go()
            line = action.resolve() if action.resolve else action.line
            if action.call:
                review.calling(lambda: action.call(review), action.out)
            elif line is None:
                action.out.write('error: nothing is left to do: it was done meanwhile\n')
            else:
                review.in_background(line, action.out)
            review.catch_up(since)
        except Exception as e:  # noqa: BLE001 - the page shows it as the action's error
            action.error = f'{type(e).__name__}: {e}'
            action.out.write(traceback.format_exc())
        finally:
            action.ended = time.time()
        if not action.error:
            action.error = next((line for line in action.out.getvalue().split('\n')
                                 if line.startswith(('error:', 'Traceback'))), None)

    def retriage(self):
        """Triage the jobs again with the records and the tree as they are now: no AI."""
        return self.act('Retriage', 'retriage')

    def stop(self):
        """Stop what the review's agents do, and the actions that wait: what the work
        in hand does that no agent does is done."""
        review = self._ready()
        with self._lock:
            dropped, self.waiting = len(self.waiting), []
        review.stop()
        return dropped

    # Looking: on the request's thread, with the output of its own.

    def _ready(self):
        if self.state != 'ready' or not self.review:
            raise HostError('The review is not open: open it first.')
        return self.review

    def read(self, line, history=False):
        """What the review's command line says, which only looks. With history, as show
        says it with the review's history on."""
        review = self._ready()
        out = Buffer()
        with self._reading:
            kept, review.history = review.history, history
            try:
                review.in_background(line, out)
            finally:
                review.history = kept
        return out.getvalue().rstrip('\n')

    def look(self, line):
        """{line, text}: what one of the review's commands that only looks says, from the
        command line `line`. HostError, 400, naming LOOKS, for any other command, or a
        line that does not parse: nothing is run for it."""
        if '\n' in line or '\r' in line:
            # One command: a second line is not one this checks.
            raise HostError(f'Give one command a line. Commands: {", ".join(LOOKS)}.', 400)
        try:
            words = shlex.split(line)
        except ValueError as e:
            raise HostError(f'That line does not parse ({e}). Commands: '
                            f'{", ".join(LOOKS)}.', 400)
        # The command the review would run is the one cmd.Cmd parses out of the line (the
        # Review keeps cmd.Cmd's parsing), which is not always shlex's first word:
        # 'file"s" 1' is files to shlex but file (which files a tracker issue) to cmd.
        # Both must name the same command, and it must be one that looks.
        if not words or words[0] not in LOOKS or cmd.Cmd().parseline(line)[0] != words[0]:
            raise HostError(f'Only commands that look are read: {", ".join(LOOKS)}.', 400)
        self._ready()
        if words[0] == 'help':
            docs = (' '.join((getattr(review_mod.Review, f'do_{word}').__doc__ or word).split())
                    for word in LOOKS if word != 'help')
            # Each command's usage and the first sentence of what it does.
            return {'line': line, 'text': '\n'.join(
                re.split(r'(?<=[.;]) ', doc, maxsplit=1)[0] for doc in docs)}
        return {'line': line, 'text': self.read(line)}

    def rs_of(self, number):
        """The results of group number; HostError, not found, if no group has it."""
        review = self._ready()
        found = review.numbered_group(number)
        if found is None:
            raise HostError(f'No group {number} in this review.', 404)
        return found

    def group_text(self, number, history=False):
        """What show says of group number."""
        self.rs_of(number)
        text = self.read(f'show {number}', history)
        for terminal, browser in IN_THE_BROWSER:
            text = text.replace(terminal, browser)
        return {'number': number, 'text': text, 'history': history}

    def files(self, number):
        """The files of the archive of group number's first job: {job, files: [{path,
        size, url}]}, or the text it said instead."""
        rs = self.rs_of(number)
        job = rs[0].job.id
        text = self.read(f'files {number}')
        files = []
        for line in text.split('\n'):
            path, _, size = line.rpartition('  ')
            if path and size:
                files.append({'path': path, 'size': size,
                              'url': f'{places.archive()}/{self.run}/{job}/{path}'})
        return {'number': number, 'job': job, 'files': files,
                'text': '' if files else text}

    def wiki(self):
        """The run's section of the RADOS team's wiki: its Textile, to copy."""
        return {'text': self.read('wiki')}

    def prs(self):
        """The PRs the run tests: {text, prs: [{number, how, url}]}."""
        review = self._ready()
        return {'text': self.read('prs'),
                'prs': [{'number': n, 'how': how, 'url': places.pull_url(n)}
                        for n, how in review.under_test().items()]}

    # The walk-through: why a job's result is what it is, a step at a time, each step's
    # lines of the logs a click away (walk.py, viewer.py). It only reads.

    def _group(self, number, job=None):
        """(the group's results, the result of job, the first if None); 404 if job is not
        one of the group's."""
        rs = self.rs_of(number)
        if job in (None, ''):
            return rs, rs[0]
        found = next((r for r in rs if r.job.id == str(job)), None)
        if found is None:
            raise HostError(f'No job {job} in group {number}.', 404)
        return rs, found

    def _steps_of(self, r):
        """The steps of the result r, made again if a retriage has made a new result."""
        with self._keep:
            kept = self._walks.get(r.job.id)
            if kept is None or kept[0] is not r:
                kept = self._walks[r.job.id] = (r, walk.steps(r))
            return kept[1]

    def _named_job(self, number, job):
        """job, if it is a job of the group or one that a link of its steps names; 404 if
        not."""
        rs = self.rs_of(number)
        job = str(job)
        if job in [r.job.id for r in rs]:
            return job
        with self._keep:
            named = {link.job for r in rs for step in self._walks.get(r.job.id, (0, []))[1]
                     for link in step.links}
        if job not in named:
            raise HostError(f'No job {job} in group {number}.', 404)
        return job

    def walk(self, number, job=None):
        """The walk-through of the result of job of group number, the group's first if
        None: {number, job, jobs, title, parts, steps, markdown}, each step {part, title,
        text, node, links, copy}, each link {where, file, line, last, shows, text, job,
        evidence, other_job}. What the page opens, it opens by the indexes of the steps and
        links here: no path of this machine is said."""
        rs, r = self._group(number, job)
        steps = self._steps_of(r)
        at = rs.index(r)
        title = (f'Walk through group {number}, job {r.job.id}' +
                 (f' ({at + 1} of {len(rs)})' if len(rs) > 1 else '') +
                 ': ' + report.headline(r).replace('\n', ' '))
        said = [_said(step, r.job.id) for step in steps]
        return {
            'number': number, 'job': r.job.id, 'jobs': [x.job.id for x in rs], 'title': title,
            'parts': walk.PARTS,
            'steps': [{'part': step.part, 'title': step.title, 'text': step.text,
                       'node': step.node, 'copy': '\n'.join(
                           walk.step_lines(n, one, r.job.id)),
                       'links': [{
                           'where': link.where, 'file': link.file, 'line': link.line,
                           'last': link.line == walk.LAST, 'shows': link.shows,
                           'text': link.text[:CUT], 'job': link.job or r.job.id,
                           'evidence': bool(link.evidence),
                           'other_job': bool(link.job and link.job != r.job.id and
                                             not link.evidence)} for link in step.links]}
                      for n, (step, one) in enumerate(zip(steps, said), 1)],
            'markdown': walk.markdown(said, self.run, r.job.id, places.archive())}

    def _files_of(self, job_id):
        """The files of a job of the run, as the triage read them or, for a job it did
        not, such as one a judge's quote is from, the archive's (as Walk.files_of)."""
        review = self._ready()
        with self._keep:
            files = review.session.files
            if job_id not in files:
                args = getattr(review, 'args', None) or self.args
                files[job_id] = sources.job_files(
                    sources.Job(self.run, job_id, '', '', ''),
                    getattr(args, 'archive', None) or 'trial200:/a',
                    self.args.cache or review.session.out or '.')
            return files[job_id]

    def _glob(self, job_id, pattern):
        """[(path, size)] of the job's files that pattern matches."""
        try:
            return self._files_of(job_id).glob(pattern)
        except (ArchiveError, OSError) as e:
            raise HostError(f'Could not list the files of job {job_id}: {e}', 502)

    def job_files(self, number, job, glob=''):
        """The files of a job of the group that glob matches, as o asks them in the
        terminal: '*' and 'remote/*/log/*' if it is empty. {job, glob, files: [{path,
        size}]}. These are the files open_file will open."""
        job = self._named_job(number, job)
        glob = str(glob or '').strip()
        if glob:
            relative(glob)
        found = {}
        for pattern in [glob] if glob else ['*', 'remote/*/log/*']:
            for path, size in self._glob(job, pattern):
                found.setdefault(posixpath.normpath(path), size)
        files = [{'path': path, **({'size': size} if size is not None else {})}
                 for path, size in sorted(found.items())[:MOST_FILES]]
        with self._keep:
            self._listed.setdefault(job, set()).update(f['path'] for f in files)
        return {'number': number, 'job': job, 'glob': glob, 'files': files,
                'more': len(found) > MOST_FILES}

    def _opened(self, key, shelf, root, rel, job):
        """The Opened for the file rel under root, read by the reader of key (made from
        shelf() if there is none): the one open already, if it is; the oldest files and
        readers beyond the host's limits are closed."""
        closing = []
        with self._keep:
            reader = self._readers.get(key)
            if reader is None:
                reader = self._readers[key] = viewer.Reader(shelf())
            self._readers.move_to_end(key)
            found = next((o for o in self._docs.values()
                          if (o.key, o.root, o.rel) == (key, root, rel)), None)
            if found is None:
                self._made += 1
                found = self._docs[self._made] = Opened(
                    self._made, viewer.Document(reader, root, rel), key, root, rel, job)
            self._docs.move_to_end(found.id)
            while len(self._readers) > max(1, self.most_readers):
                old, reader = self._readers.popitem(last=False)
                for ident in [i for i, o in self._docs.items() if o.key == old]:
                    self._docs.pop(ident).dropped = True
                closing.append(reader)
            while len(self._docs) > max(1, self.most_docs):
                self._docs.popitem(last=False)[1].dropped = True
        for reader in closing:
            reader.close()
        return found

    def _answer_open(self, found, **more):
        """What the page is told of a file it has opened."""
        doc = found.document
        evidence = found.key[0] == 'evidence'
        return dict({'doc': found.id, 'name': doc.name, 'job': found.job,
                     'url': None if evidence else _archived(self.run, found.job, doc.name),
                     'target': None, 'pattern': '', 'ignore_case': False, 'find': None,
                     'glob': None}, **more)

    def _file(self, job, rel):
        """The Opened of rel, a file of job's archive."""
        rel = relative(rel)
        files = self._files_of(job)
        root = files.root if isinstance(files, sources.SshJobFiles) else ''
        return self._opened(job, lambda: viewer.shelf_for(files), root, rel, job)

    def open_link(self, number, job, step, link):
        """Open the file a link of the steps of job's walk (indexes into walk()'s) is of:
        {doc, name, job, url, target (its line, if it has one), pattern, ignore_case,
        find ({back, start}: where to look for the line, as it has none), glob (how many
        files a glob matched, if more than one)}."""
        r = self._group(number, job)[1]
        steps = self._steps_of(r)
        try:
            one = steps[step].links[link]
            assert step >= 0 and link >= 0
        except (IndexError, AssertionError):
            raise HostError(f'No link {link} in step {step}.', 404)
        glob = None
        if one.evidence:
            # Evidence is only the directory the steps name: its files are not listed.
            found = self._opened(('evidence', one.evidence),
                                 lambda: viewer.LocalShelf(opener=archive_host.open_here),
                                 one.evidence, relative(one.file), one.job or r.job.id)
        else:
            rel, who = one.file, one.job or r.job.id
            if any(c in rel for c in '*?['):
                relative(rel)
                matches = self._glob(who, rel)
                if not matches:
                    raise HostError(f'No file of job {who} matches {rel}.', 404)
                rel = matches[0][0]
                glob = len(matches) if len(matches) > 1 else None
            found = self._file(who, rel)
        look = None
        if one.line <= 0 and one.pattern:
            # The first line its regex finds, or the last, from the end back.
            back = one.line == walk.LAST
            look = {'back': back, 'start': viewer.END if back else 1}
        return self._answer_open(
            found, target=one.line if one.line > 0 else None, pattern=one.pattern,
            ignore_case=bool(one.flags & re.I), find=look, glob=glob)

    def open_file(self, number, job, rel):
        """Open another file of a job of the group: one a job_files listing named."""
        job = self._named_job(number, job)
        rel = relative(rel)
        with self._keep:
            listed = rel in self._listed.get(job, ())
        if not listed:
            raise HostError(f'{rel} is not one of the files listed for job {job}.', 400)
        return self._answer_open(self._file(job, rel))

    def _entry(self, doc):
        """The Opened of the id doc, used now; 404 if there is none (it may have been
        closed for newer ones)."""
        with self._keep:
            found = self._docs.get(doc)
            if found is None:
                raise HostError(f'No file {doc} is open: it may have been closed for newer '
                                'ones. Open it again.', 404)
            self._docs.move_to_end(doc)
            if found.key in self._readers:
                self._readers.move_to_end(found.key)
            return found

    def lines(self, doc, start, count, pattern='', ignore_case=False):
        """Up to count lines of doc from start, as they are fetched in the background:
        it waits for them a few seconds, then says what it has. {lines: [{n, text,
        spans}], pending, end, total, known, name, url, error}; spans are where pattern
        matches in text."""
        found = self._entry(doc)
        regex = regex_of(pattern, ignore_case) if pattern else None
        d, reader = found.document, found.document.reader
        start, count = max(1, int(start)), max(1, min(int(count), MOST_LINES))
        deadline = time.time() + WAIT_LINES
        while True:
            reader.changed.clear()
            out, pending, end = [], False, False
            for n in range(start, start + count):
                if d.total is not None and n > d.total:
                    end = True
                    break
                text = d.line(n)
                if text is None:
                    block = d.blocks.get((n - 1) // viewer.BLOCK)
                    if block is not None:
                        # Fetched, and the file ends before it.
                        end = True
                        break
                    if d.error is not None:
                        break
                    pending = True
                    continue
                kept, whole = shown(text)
                out.append({'n': n, 'text': whole, 'spans': spans_of(regex, kept)})
            if not pending or time.time() >= deadline:
                break
            reader.changed.wait(min(0.25, max(0.0, deadline - time.time())))
        return {'lines': out, 'pending': pending, 'end': end, 'total': d.total,
                'known': d.last(), 'name': d.name,
                'url': None if found.key[0] == 'evidence' else
                _archived(self.run, found.job, d.name), 'error': d.error}

    def _search(self, found, key, make):
        """(the search of key on found, whether it is new): a search of a kind, such as a
        find, cancels the one of that kind before it."""
        with self._keep:
            search = found.searches.get(key)
            if search is not None:
                return search, False
            for other in [k for k in found.searches if k[0] == key[0]]:
                found.searches.pop(other).cancelled = True
            search = found.searches[key] = Search(found)
        make(search)
        return search, True

    def find(self, doc, pattern, ignore_case=False, start=1, back=False):
        """The first line from start that pattern matches, or the last before it with
        back: {done, line, text, said, error}. A search is kept as asked: asking again
        gives how far it has got, and the page asks again while it is not done."""
        regex_of(pattern, ignore_case)
        found = self._entry(doc)
        flags, start, back = int(re.I if ignore_case else 0), max(1, int(start)), bool(back)

        def begin(search):
            search.said = f'searching for /{pattern}/...'
            found.document.find(pattern, flags, start, back, search.going, search.say,
                                search.land)
        search, _ = self._search(found, ('find', pattern, flags, start, back), begin)
        search.finished.wait(WAIT_FIND)
        done = search.finished.is_set()
        text = shown(search.text)[1] if done and search.text is not None else None
        return {'done': done, 'line': search.line if done else None, 'text': text,
                'said': search.said, 'error': search.error}

    def filter(self, doc, pattern, ignore_case=False, offset=0):
        """The lines pattern matches, as they are found, from the offset'th hit:
        {hits: [[n, text, spans]], count (so far), done, error}."""
        regex = regex_of(pattern, ignore_case)
        found = self._entry(doc)
        flags, offset = int(re.I if ignore_case else 0), max(0, int(offset))

        def begin(search):
            search.done = found.document.filter(pattern, flags, search.hits, search.going)
        search, _ = self._search(found, ('filter', pattern, flags), begin)
        deadline = time.time() + WAIT_FILTER
        while not search.done[0] and len(search.hits) <= offset and time.time() < deadline:
            time.sleep(0.05)
        done, hits = search.done[0], list(search.hits)
        error = next((text for n, text in hits if n == 0), None)
        out = []
        for n, text in hits[offset:offset + MOST_HITS]:
            if n:
                kept, whole = shown(text)
                out.append([n, whole, spans_of(regex, kept)])
        return {'hits': out, 'count': len([h for h in hits if h[0]]), 'done': done or
                error is not None, 'error': error}

    def close_files(self):
        """Close every file and reader the walk-through has open: its ssh sessions end."""
        with self._keep:
            readers, self._readers = list(self._readers.values()), collections.OrderedDict()
            for found in self._docs.values():
                found.dropped = True
            self._docs.clear()
            self._walks.clear()
            self._listed.clear()
        for reader in readers:
            reader.close()

    # Agreeing: the review's own methods, as the terminal's keys call them.

    def agree(self, group=None, job=None, on=True):
        """Tick group, or a job, as agreed with, or not."""
        review = self._ready()
        if job is not None:
            rs = [r for r in review.results if r.job.id == str(job)]
            if not rs:
                raise HostError(f'No job {job} in this review.', 404)
        else:
            rs = self.rs_of(group)
        review.agree(rs, bool(on))
        return self.status()

    def not_pr(self, group, on=True):
        """Say that the PR under test a group may have been caused by did not cause it:
        the group is ticked, and the wiki lists the PR as unrelated (Review.checked)."""
        review = self._ready()
        rs = self.rs_of(group)
        if not any(r.suspects and not r.blamed for r in rs):
            raise HostError(f'No PR under test may have caused group {group}.', 400)
        review.agree(rs, bool(on))
        return self.status()

    # Answering: what a person says a group is, kept as their mark; and, where it fits, a
    # record kept for the tracker issue they name.

    def _blamed_pr(self, review, r):
        found = getattr(review, 'blamed_pr', None)
        return found(r) if found else None

    def answer_plan(self, number, said):
        """What answering group number as said ({what, links, note, by}) would do, and
        nothing done: {wrong, mark, jobs, agree, track, doubt, does, later}. track is None,
        or {issue, kinds, publish, does}: a record that can be kept now for the tracker
        issue, which the page asks about. doubt is None, or {issue (a number, or 'new'),
        asks, does}: the analyst can be asked to place the group there, which costs AI;
        the tree does not explain the failure, so a record needs it."""
        review = self._ready()
        rs = self.rs_of(number)
        r = rs[0]
        what = said.get('what')
        links = said.get('links') or []
        mark, wrong = marks.check(what, links if isinstance(links, list) else [],
                                  str(said.get('note') or ''), str(said.get('by') or ''))
        plan = {'wrong': wrong, 'mark': mark, 'jobs': [x.job.id for x in rs], 'agree': False,
                'track': None, 'doubt': None, 'does': [], 'later': ''}
        if wrong:
            return plan
        agree = answer_agrees(what, mark['links'], r, self._blamed_pr(review, r))
        plan['agree'] = agree
        words = marks.WHAT[what] + ''.join(f', {marks.short(link)}' for link in mark['links'])
        count = len(rs)
        plan['does'].append(
            f'Keep it as your answer for the {count} job{"" if count == 1 else "s"} of '
            f'group {number}: {words}. It is committed to the proposal\'s branch of the '
            'library, and pushed only from the Changes page.')
        if agree:
            plan['does'].append('Agree with the group, as the review\'s result is already that.')
        tracker = next((link for link in mark['links'] if link['kind'] == 'tracker'), None)
        explained = bool(review.explained(rs))
        with self._lock:
            busy = bool(self.current or self.waiting)
        if what == 'known' and tracker and not agree and explained and not busy:
            issue = str(_ref(tracker['url'])[1])
            library = getattr(getattr(review, 'args', None) or self.args, 'library', None)
            does = [f'Keep a record for TR {issue} now, with no AI: a record hung where the '
                    'tree explains the failure, with the group\'s jobs as examples. It is kept '
                    'only if it passes the checks every change passes.']
            if library:
                does.append('The record is then shared with everyone at once: pushed to the '
                            'library.')
            plan['track'] = {'issue': issue, 'kinds': TRACK_KINDS, 'publish': bool(library),
                             'does': does}
        if not agree and not plan['track']:
            plan['later'] = 'The training learns it from your answer later.'
            if what == 'known' and tracker and explained and busy:
                plan['later'] += (' A record for it cannot be kept now: the review is at work.')
            if not explained and review.analyst and (what == 'new' or what == 'known' and tracker):
                plan['doubt'] = self._doubt_plan(review, rs, what, tracker)
        return plan

    def _doubt_plan(self, review, rs, what, tracker):
        """What asking the analyst to place the group where a person says it is would do,
        as plan's doubt says."""
        issue = str(_ref(tracker['url'])[1]) if what == 'known' else 'new'
        cost = review.lesson_cost(rs)
        place = f'in TR {issue}' if what == 'known' else 'as new, if no record has its problem'
        return {'issue': issue, 'asks': cost, 'does': [
            f'Ask the analyst ({name_of(review.analyst)}) to place the group\'s jobs {place} '
            f'(costs AI: {cost})']}

    def answer(self, number, said, track_kind=None, doubt=False):
        """Answer group number as said, or clear its answer ({clear: true}): the mark kept
        through the mark callable, the group agreed if the review's result is what was said,
        and, if track_kind is given and a record can be kept, `track` queued; or, with
        doubt, and where the analyst can be asked to place it, `doubt` (not both). {done,
        agreed, tracking, doubting, page}; HostError 400, with what is wrong, if the answer
        is not right."""
        if not self.mark:
            raise HostError('This server cannot keep answers.', 501)
        rs = self.rs_of(number)
        jobs = [r.job.id for r in rs]
        if said.get('clear'):
            wrong, page = self.mark(jobs, {'clear': True})
            if wrong:
                raise HostError('; '.join(wrong), 400, wrong)
            return {'done': [f'Cleared your answer for group {number}.'], 'agreed': False,
                    'tracking': None, 'doubting': None, 'page': page}
        plan = self.answer_plan(number, said)
        if plan['wrong']:
            raise HostError('; '.join(plan['wrong']), 400, plan['wrong'])
        if doubt and track_kind is not None:
            raise HostError('Keep a record, or ask the analyst: not both.', 400)
        if doubt and not plan['doubt']:
            raise HostError('The analyst cannot be asked to place this group now.', 400)
        if track_kind is not None:
            if not plan['track']:
                raise HostError('No record can be kept for this answer now.', 400)
            if track_kind not in plan['track']['kinds']:
                raise HostError(f'The kind is {", ".join(plan["track"]["kinds"])}.', 400)
        wrong, page = self.mark(jobs, {key: said.get(key) for key in ('what', 'links', 'note',
                                                                      'by')})
        if wrong:
            raise HostError('; '.join(wrong), 400, wrong)
        done = [f'Kept your answer for group {number}: {marks.WHAT[said["what"]]}.']
        if plan['agree']:
            self.agree(group=number)
            done.append(f'Agreed with group {number}.')
        tracking = None
        if track_kind is not None:
            issue = plan['track']['issue']
            action = self.act(f'Keep a record for TR {issue}',
                              f'track {number} {issue} {track_kind}')
            tracking = {'title': action.title, 'issue': issue, 'kind': track_kind}
            done.append(f'Keeping a record for TR {issue} ({track_kind}): see the bar below.')
        doubting = None
        if doubt:
            doubting = self._ask_to_place(number, plan['doubt']['issue'])
            where = 'as new' if doubting['issue'] == 'new' else f'in TR {doubting["issue"]}'
            done.append(f'Asking the analyst to place group {number} {where}: see the bar '
                        'below.')
        return {'done': done, 'agreed': plan['agree'], 'tracking': tracking,
                'doubting': doubting, 'page': page}

    def _ask_to_place(self, number, issue):
        """Queue the analyst's placing of group number in the tracker issue (or 'new'), as
        the terminal's track by hand asks it; {title, issue}."""
        where = 'a new failure that no record has' if issue == 'new' else \
            f'tracker issue {issue}'
        title = ('The analyst checking that group %d is new' % number if issue == 'new' else
                 f'The analyst placing group {number} in {issue}')
        self.act(title, f'doubt {number} --says {issue} ' + shlex.quote(
            f'A person answered that this is {where}: place its jobs there.'), group=number)
        return {'title': title, 'issue': issue}

    # The tracker pane: the issue or PR a group is placed in, as the terminal's T shows it.

    def _reader(self):
        """What reads the tracker's issues and PRs, made once for the host, as the
        terminal's screen makes its own."""
        with self._reader_lock:
            if self.reader is None:
                settings = getattr(self.args, 'settings', None) or {}
                self.reader = trackerpane.Reader(
                    self.args.cache, web.Tracker(key=tracker_key(settings.get('tracker_key'))),
                    web.GitHub(token=github_token(settings.get('github_key'))))
            return self.reader

    def tracker(self, number):
        """What the tracker pane can show for group number: {number, items: [{kind,
        number, name, why, url}]}, the first the one it shows first."""
        items = [{'kind': kind, 'number': n, 'name': trackerpane.name(kind, n), 'why': why,
                  'url': places.issue_url(n) if kind == 'issue' else places.pull_url(n)}
                 for kind, n, why in trackerpane.shown_for(self.rs_of(number))]
        return {'number': number, 'items': items}

    def tracker_lines(self, number, item):
        """The lines of the item'th thing group number can show: {item, reading, lines:
        [{text, colour, fold}]}. It is read from the tracker on a thread of its own: reading
        is true, and the lines say so, until it is in; the page asks again."""
        shown = trackerpane.shown_for(self.rs_of(number))
        if not 0 <= item < len(shown):
            raise HostError(f'No item {item} to show for group {number}.', 404)
        kind, n, _ = shown[item]
        out, reading = [], False
        for line in self._reader().lines(kind, n):
            text, colour, fold = parts(line)
            reading = reading or text == trackerpane.READING
            out.append({'text': str(text), 'colour': colour or '',
                        'fold': list(fold) if isinstance(fold, (tuple, list)) else None})
        return {'number': number, 'item': item, 'reading': reading, 'lines': out}

    # The AI's actions: what the terminal's AI keys do, asked of the worker as the retriage
    # is, each only on a request that names it (a POST of a button or a confirmed dialog).

    def _actions(self):
        """The actions at work or waiting, the one at work first."""
        with self._lock:
            return ([self.current] if self.current else []) + list(self.waiting)

    def _agent(self, what):
        """The review, if it has the agent that what asks; else a HostError, 409."""
        review = self._ready()
        if what in ('judge', 'judge-again', 'judge-all') and not review.judge:
            raise HostError('No judge is set: set one with qa_triage setup.', 409)
        if what not in ('judge', 'judge-again', 'judge-all') and not review.analyst:
            raise HostError('No analyst is set: set one with qa_triage setup.', 409)
        return review

    def ai_plan(self, number, what):
        """What the AI action what (one of AI_WHATS) would do for group number, and
        nothing done: {what, number, title, line (the review's command), asks (the
        question the terminal asks before it spends, that the page asks too: '' where the
        agent answered before, so that it is shown for nothing), cost (what a lesson may
        cost, for the analyst's), answered (whether the agent answered about the group
        before), jobs}. HostError 404 for no such group, 409 for an agent that is not set."""
        if what not in AI_WHATS:
            raise HostError(f'what is one of {", ".join(AI_WHATS)}.', 400)
        if what == 'judge-all':
            review = self._agent(what)
            todo = len(review.unjudged())
            groups = f'{todo} group{"" if todo == 1 else "s"}'
            return {'what': what, 'number': None, 'title': f'The judge on {groups}',
                    'line': 'judge all', 'cost': '', 'answered': False, 'jobs': [],
                    'asks': f'Ask the judge ({name_of(review.judge)}) about {groups} not '
                            'judged yet, in the background? This costs AI.'}
        if not isinstance(number, int) or isinstance(number, bool):
            raise HostError('Say the group, by its number.', 400)
        rs = self.rs_of(number)
        review = self._agent(what)
        job = rs[0].job.id
        kind = {'judge': 'judge', 'judge-again': 'judge', 'learn': 'lesson',
                'learn-again': 'lesson'}.get(what)
        answered = bool(kind and review.state.latest(job, kind))
        cost = review.lesson_cost(rs) if what.startswith(('learn', 'doubt')) else ''
        judge = f'Ask the judge ({name_of(review.judge)}) about group {number}'
        title, line, asks = {
            'judge': (f'The judge on group {number}', f'judge {number}', '' if answered else
                      f'{judge}? This costs AI: a judge call costs little.'),
            'judge-again': (f'The judge on group {number}', f'judge {number} again',
                            f'{judge} again? This costs AI: a judge call costs little.'),
            'learn': (f'The analyst on group {number}', f'learn {number}', '' if answered else
                      f'Ask the analyst about group {number}? {cost}'),
            'learn-again': (f'The analyst on group {number}', f'learn {number} again',
                            f'Ask the analyst to learn from group {number} again? {cost}'),
            'doubt': (f'The analyst on a doubt about group {number}',
                      f'doubt {number} [--says ISSUE|new] WHY',
                      f'Ask the analyst about group {number}? {cost}')}[what]
        return {'what': what, 'number': number, 'title': title, 'line': line, 'asks': asks,
                'cost': cost, 'answered': answered, 'jobs': [r.job.id for r in rs],
                # The jobs a person settled already, which a doubt re-settles: {job: words}.
                'settled': {r.job.id: said for r in rs for said in
                            [getattr(review, 'settlement', lambda j: '')(r.job.id)]
                            if said} if what == 'doubt' else {}}

    def _doubt_said(self, number, doubt):
        """(the job, 'job:ID' or the group's number to name it by, the said --says, why) of
        a doubt as the page gives it ({why, says, job}); HostError 400 if it is not right,
        404 for a job that is not the group's."""
        if not isinstance(doubt, dict):
            raise HostError('Say why you doubt it: {why, says, job}.', 400)
        why = doubt.get('why')
        if not isinstance(why, str) or not why.strip():
            raise HostError('Say why you doubt the result.', 400)
        why = ' '.join(why.split())
        if len(why) > MOST_WHY:
            raise HostError(f'Say why in {MOST_WHY} characters or fewer.', 400)
        says = doubt.get('says')
        says = '' if says is None else says
        if not isinstance(says, str):
            raise HostError('What you think it is: a tracker number, new, or nothing.', 400)
        says = says.strip().lower()
        if says not in ('', 'new') and not (says.isascii() and says.isdigit()):
            raise HostError('What you think it is: a tracker number, new, or nothing.', 400)
        job = doubt.get('job')
        if job not in (None, '') and not isinstance(job, str):
            raise HostError('job is a job id.', 400)
        rs, found = self._group(number, job)
        job = found.job.id
        return job, (f'job:{job}' if job != rs[0].job.id else str(number)), says, why

    def ai_do(self, what, number=None, doubt=None):
        """Queue the AI action what for group number (doubt, {why, says, job}, for a doubt):
        the terminal's j, J, l, L, u and d. The status, as retriage gives it. HostError 409
        for an agent that is not set, for judge all where it is queued or at work already
        or every group is judged, and for a doubt where the response to the one before
        waits; 400 for what is not right."""
        plan = self.ai_plan(number, what)
        review = self._ready()
        if what == 'judge-all':
            if not review.unjudged():
                raise HostError('Every group has been judged.', 409)
            if any(a.line == 'judge all' for a in self._actions()):
                raise HostError('The judge is already being asked about every group not yet '
                                'judged.', 409)
            self.act(plan['title'], plan['line'])
            return self.status()
        title, line = plan['title'], plan['line']
        if what == 'doubt':
            job, named, says, why = self._doubt_said(number, doubt)
            if review.response_lines(job):
                raise HostError('The analyst\'s response to your doubt waits: accept or '
                                'dismiss it first.', 409)
            line = (f'doubt {named} ' + (f'--says {says} ' if says else '') + shlex.quote(why))
            if named != str(number):
                title = f'The analyst on a doubt about job {job} of group {number}'
        self.act(title, line, group=number)
        return self.status()

    # The changes the analyst made that wait for a person's approval.

    @staticmethod
    def change_id(path):
        """The id the page names the change kept at path by: it never says the path."""
        return hashlib.sha256(path.encode()).hexdigest()[:16]

    def _held(self):
        """[(id, number, path, change)] of the changes that wait, numbered as the review's
        approve, change and reject number them."""
        return [(self.change_id(path), n, path, held)
                for n, (path, held) in enumerate(self._ready().waiting(), 1)]

    def _found(self, ident):
        """(number, path, change) of the change that waits under ident; 404 if none does."""
        found = next((x for x in self._held() if x[0] == str(ident)), None)
        if found is None:
            raise HostError('That change is not waiting any more: it was kept or set aside '
                            'meanwhile.', 404)
        return found[1:]

    @staticmethod
    def _no_paths(lines):
        """lines without the one that says where on this machine a change's commit is."""
        return [line for line in lines if not line.lstrip().startswith(INSPECT)]

    def pending(self):
        """[{id, n, job, group, lines, why}] of the changes that wait for approval: n is the
        number the review's pending lists it by, group the group of this run it is for, if
        it is; lines say what it is (the terminal's box). A change is named by its id."""
        review = self._ready()
        out = []
        for ident, n, path, held in self._held():
            run, _, job = str(held.get('job') or '').rpartition('/')
            group = next((number for number, (_, rs) in review.numbered()
                          if any(r.job.id == job for r in rs)), None) if run == self.run \
                else None
            try:
                lines = review.held_lines(path, held)
            except Exception as e:  # noqa: BLE001 - said in its place: the rest still show
                lines = [f'Could not read the change: {type(e).__name__}: {e}']
            out.append({'id': ident, 'n': n, 'job': job, 'group': group,
                        'lines': self._no_paths(lines),
                        'why': 'It waits for your approval. Approving it checks it again and '
                               'pushes it to the shared library.'})
        return out

    def pending_change(self, ident):
        """The change that waits under ident, whole, as text: what the analyst found and the
        commit of what it writes (the terminal's change)."""
        _, path, held = self._found(ident)
        try:
            lines = self._ready().change_lines(path, held)
        except Exception as e:  # noqa: BLE001 - git or the files failed: said, not raised
            raise HostError(f'Could not show the change: {type(e).__name__}: {e}', 500)
        return {'id': str(ident), 'text': '\n'.join(self._no_paths(lines))}

    def approve(self, ids):
        """Queue the keeping of the changes under ids: the review's `approve N ...`, which
        checks each again and pushes it to the shared library. The numbers are those the
        review lists the changes by when the worker gets to it, as others may have kept or
        rejected some meanwhile. The status, and in gone how many of ids wait no more;
        HostError 404 if none does, 409 if changes are being kept already."""
        review = self._ready()
        ids = list(dict.fromkeys(ids))
        now = {x[0]: x[1] for x in self._held()}
        found = [i for i in ids if i in now]
        if not found:
            raise HostError('None of those changes is waiting any more: they were kept or '
                            'set aside meanwhile.', 404)
        if any(a.line.startswith('approve') for a in self._actions()):
            raise HostError('Changes are being kept now: wait for that to finish.', 409)

        def line():
            mine = set(found)
            numbers = [str(n) for n, (path, _) in enumerate(review.waiting(), 1)
                       if self.change_id(path) in mine]
            return 'approve ' + ' '.join(numbers) if numbers else None
        self.act(f'Keeping {len(found)} change{"" if len(found) == 1 else "s"}',
                 'approve ' + ' '.join(str(now[i]) for i in found), resolve=line)
        return dict(self.status(), gone=len(ids) - len(found))

    def reject(self, ident):
        """Set aside the change under ident, as the terminal does, on this thread: nothing
        in the library changes. The changes that wait now."""
        review = self._ready()
        _, path, _ = self._found(ident)
        approve.reject(path, getattr(review.args, 'cache', None) or '.')
        return self.pending()

    # The analyst's response to a person's doubt.

    def _response(self, job):
        """(the review, the group's number, lines, what can be done) of the response to the
        doubt about job; 404 if the job is not the review's or has no response."""
        review = self._ready()
        job = str(job)
        mine = next((r for r in review.results if r.job.id == job), None)
        found = review.response_lines(job) if mine is not None else None
        if not found:
            raise HostError(f'There is no response to a doubt about job {job}.', 404)
        number = next((n for n, (_, rs) in review.numbered()
                       if any(r.job.id == job for r in rs)), None)
        return review, number, found[0], list(found[1])

    def response(self, job, whole=False):
        """The analyst's response to the person's doubt about job: {job, group, lines, can
        (some of accept and dismiss)}, and with whole, all it found, and the change, as
        text."""
        review, number, lines, can = self._response(job)
        out = {'job': str(job), 'group': number, 'lines': self._no_paths(lines), 'can': can}
        if whole:
            out['whole'] = '\n'.join(self._no_paths(review.response_whole(str(job))))
        return out

    def accept(self, job):
        """Queue the keeping of the analyst's response about job (the review's accept: its
        change is checked again and pushed to the shared library). The status."""
        _, number, _, can = self._response(job)
        if 'accept' not in can:
            raise HostError('That response cannot be accepted: dismiss it, or discuss it in '
                            'the terminal.', 409)
        self.act(f'Accepting the analyst\'s response on group {number}', f'accept job:{job}',
                 group=number)
        return self.status()

    def dismiss(self, job):
        """Drop the analyst's response about job, as the terminal does, on this thread: what
        it made is set aside. {said, status}."""
        _, _, _, can = self._response(job)
        if 'dismiss' not in can:
            raise HostError('That response cannot be dismissed.', 409)
        out = Buffer()
        self._ready().in_background(f'dismiss job:{job}', out)
        said = out.getvalue().strip()
        if said.startswith('error:'):
            raise HostError(said, 409)
        return dict(self.status(), said=said)

    # Finishing: what the terminal's W goes through, a step at a time (tui.wrap_up). The
    # steps are worked out from the review each time they are asked for; what is posted is
    # posted only by the post methods, each on a request of its own, on the worker.

    def _need(self, number, way, n):
        """(the review, the group's results, n as digits or None for a new issue) of a
        post or a draft of way for group number, with what is wrong with it said as a
        HostError: 404 for no such group, 400 for a way or a number that group does not
        have. n None, for a way that has no number of its own, is left None."""
        review = self._ready()
        rs = self.rs_of(number)
        mine = [w for w in review.ways(rs) if w['way'] == way]
        if not mine:
            raise HostError(f'Group {number} has no way {way}: its ways are '
                            f'{", ".join(sorted({w["way"] for w in review.ways(rs)}))}.', 400)
        if way == 'issue':
            return review, rs, None
        n = str(n if n is not None else '').strip().lstrip('#')
        named = [str(w['number']) for w in mine if w['number']]
        if not n:
            return review, rs, named[0] if named else None
        if not n.isdigit() or len(n) > 10:
            raise HostError(f'{n[:20]} is not a number.', 400)
        free = any(not w['number'] for w in mine)
        if n not in named and not (free and (way != 'pr' or n in map(str, review.under_test()))):
            raise HostError(f'Group {number} cannot be posted to '
                            f'{"PR" if way == "pr" else "tracker issue"} {n}: that is not one '
                            'of its ways.', 400)
        return review, rs, n

    def _where(self, review, way, n):
        """(where it is posted, in the terminal's words, the page to do it by hand at)."""
        if way == 'pr':
            return f'PR #{n}, on GitHub', places.pull_url(n)
        if way == 'issue':
            project = review.tracker_project()
            return (f'a new issue on the tracker, in {project}',
                    f'{places.tracker()}/projects/{project}/issues/new')
        return f'tracker issue {n}', f'{places.issues()}{n}'

    def draft(self, number, way, n=None):
        """What the update `way` about group number's failure would post, whole, and
        nothing posted: {number, way, n, subject (None unless a new issue), text, where,
        url (to do it by hand), can_post}. For a PR or a tracker issue that a number is
        needed for (the way names none): {number, way, need ('pr' or 'issue'), choices:
        [{number, how, url}]}, the PRs under test for a PR."""
        review, rs, n = self._need(number, way, n)
        if way != 'issue' and not n:
            choices = [{'number': str(pr), 'how': '; '.join(how), 'url': places.pull_url(pr)}
                       for pr, how in review.under_test().items()] if way == 'pr' else []
            return {'number': number, 'way': way, 'need': 'pr' if way == 'pr' else 'issue',
                    'choices': choices}
        try:
            subject, text = review.draft(rs, way, n)
        except ValueError as e:
            raise HostError(str(e), 409)
        where, url = self._where(review, way, n)
        return {'number': number, 'way': way, 'n': n, 'subject': subject, 'text': text,
                'where': where, 'url': url, 'can_post': self._can_post(review, way)}

    @staticmethod
    def _can_post(review, way):
        """True if posting `way` can be done: the key it needs is set (GitHub's for a PR,
        else the tracker's); a new issue needs none, as its form is opened for a person to
        create it in."""
        if way == 'issue':
            return True
        return github_ready() if way == 'pr' else bool(review.tracker_key())

    def _busy(self):
        with self._lock:
            return bool(self.current or self.waiting)

    def _queued(self, line):
        """True if an action with this line is at work or waits."""
        return any(a.line == line for a in self._actions())

    def post(self, number, way, n, subject, text, kind):
        """Queue the posting of text, as it is given, as the update `way` about group
        number's failure: review.post, on the worker, where anyone can read it. A new
        issue is not posted: it needs a subject, and answers at once with the status and
        {open, copy, cut, how} (see _open_issue), the link of the tracker's new-issue form,
        filled in, to open in a new tab; kind is no longer used. The status. HostError 400
        for what is not right, 404 for no such group, 409 for no key and for a post that
        waits already."""
        review, rs, n = self._need(number, way, n)
        if way != 'issue' and not n:
            raise HostError('Say the number of the '
                            f'{"PR" if way == "pr" else "tracker issue"}.', 400)
        if not isinstance(text, str) or not text.strip() or len(text) > MOST_POST:
            raise HostError(f'The text to post is empty or longer than {MOST_POST} characters.',
                            400)
        if way == 'issue':
            if not isinstance(subject, str) or not subject.strip() or len(subject) > MOST_WHY:
                raise HostError('A new issue needs a subject (not empty, and not long).', 400)
            return self._open_issue(review, rs, subject, text)
        else:
            subject, kind = None, kind if kind in TRACK_KINDS else 'product'
        where, _ = self._where(review, way, n)
        if not self._can_post(review, way):
            raise HostError('Posting to GitHub needs gh signed in, or a token.' if way == 'pr'
                            else f'Posting to {places.tracker_host()} needs your API key, and '
                                 'none is set.', 409)
        line = f'post {number} {way} {n or ""}'.rstrip()
        if self._queued(line):
            raise HostError('That is being posted already: wait for it to finish.', 409)
        job = rs[0].job.id

        def do(review):
            now = next((found for _, (_, found) in review.numbered()
                        if any(r.job.id == job for r in found)), None)
            if now is None:
                raise ValueError('the group is not in the review any more')
            review.post(now, way, n, text, subject, kind)
        self.act(f'Posting it to {where}', line, call=do)
        return self.status()

    def _open_issue(self, review, rs, subject, text):
        """The link that opens the tracker's new-issue form for group rs, filled in with
        subject and text, as the status with {open: the link, or None where the tracker
        cannot make one; copy: the text for the clipboard (the whole description, where
        the link had to cut it; else None, or the whole text where there is no link);
        cut; how: how to keep a record of the issue}. Nothing is made on the tracker:
        the person creates the issue there. Kept as opened, not posted."""
        try:
            info = review.new_issue(rs, subject.strip(), text)
        except ValueError as e:
            raise HostError(str(e), 409)
        if info['link']:
            with review._keeping:
                review.mark_opened(rs)
        copy = (f'{info["subject"]}\n\n{info["description"]}' if not info['link'] else
                info['description'] if info['cut'] else None)
        return dict(self.status(), open=info['link'], copy=copy, cut=info['cut'],
                    how=review.record_how(rs))

    @staticmethod
    def _shown(review, key):
        """What the Finish step key shows of what it would post or push, from the review as
        it is now: the comments, the PRs and the commits, as their digest is made of."""
        if key == 'sightings':
            return [[f[0], f[3]] for f in review.sightings(news=True) if not f[4]]
        if key == 'approvals':
            text, rows = review.approval()
            done = review.approved()
            return [text, [number for number, _, ok in rows if ok and number not in done]]
        if key == 'qa':
            return [review.qa_tracker(), f'{places.approved()}: {review.wiki_link()}']
        return sorted(c['sha'] for c in review.unpushed())

    def _seen(self, review, key):
        """The digest of what the Finish step key shows of what it would post or push: the
        page sends it back with the click, and nothing is posted or pushed unless what it
        would post or push is still what was shown."""
        try:
            shown = self._shown(review, key)
        except ValueError:
            shown = None
        return hashlib.sha256(json.dumps(shown, sort_keys=True).encode()).hexdigest()[:16]

    def _checked(self, key, seen, line):
        """A call for act that does line on the worker only if the Finish step key still
        shows what the page showed (seen): the review may change while the action waits its
        turn. HostError 409 now if it has changed already."""
        if seen is not None and self._seen(self._ready(), key) != seen:
            raise HostError(CHANGED, 409)

        def do(review):
            if seen is not None and self._seen(review, key) != seen:
                raise ValueError(CHANGED)
            review.onecmd(line)
        return do

    def sightings_post(self, seen=None):
        """Queue `sightings post`: a comment on each tracker issue the run saw again that
        has none, if they are what the page showed (seen: see _seen). The status; HostError
        409 for no tracker key, nothing to post, the posting already queued, or what it
        would post changed."""
        review = self._ready()
        todo = [f for f in review.sightings(news=True) if not f[4]]
        if not todo:
            raise HostError('Every tracker issue the run saw again already has its comment.', 409)
        if not review.tracker_key():
            raise HostError(f'Posting to {places.tracker_host()} needs your API key, and none '
                            'is set.', 409)
        if self._queued('sightings post'):
            raise HostError('The comments are being posted: wait for that to finish.', 409)
        self.act(f'Commenting on {len(todo)} tracker issue{"" if len(todo) == 1 else "s"}',
                 'sightings post', call=self._checked('sightings', seen, 'sightings post'))
        return self.status()

    def approvals_post(self, seen=None):
        """Queue `approvals post`: "Rados approved" on each PR the run tests that it
        approves, if they are what the page showed (seen). The status; HostError 409 for no
        GitHub access, no PR to approve, the posting already queued, or what it would post
        changed."""
        review = self._ready()
        try:
            _, rows = review.approval()
        except ValueError as e:
            raise HostError(f'No approval: {e}.', 409)
        done = review.approved()
        todo = [number for number, _, ok in rows if ok and number not in done]
        if not todo:
            raise HostError('No PRs are left to approve.', 409)
        if not github_ready():
            raise HostError('Posting to GitHub needs gh signed in, or a token.', 409)
        if self._queued('approvals post'):
            raise HostError('The approvals are being posted: wait for that to finish.', 409)
        self.act(f'Approving {len(todo)} PR{"" if len(todo) == 1 else "s"}', 'approvals post',
                 call=self._checked('approvals', seen, 'approvals post'))
        return self.status()

    def qa_post(self, how, seen=None):
        """Queue `qa approve` (the comment, the status QA Approved and the assignment) or
        `qa comment` (the comment alone) on the run's QA tracker issue, if it is the issue
        and the comment the page showed (seen). The status; HostError 400 for another how,
        409 for no tracker key, an approval posted already, one queued, or what it would
        post changed."""
        review = self._ready()
        if how not in ('approve', 'comment'):
            raise HostError('Say how: approve, or comment.', 400)
        try:
            review.wiki_link()
        except ValueError as e:
            raise HostError(str(e), 409)
        if 'qa' in review.posted_for_run():
            raise HostError('The run is approved on its QA tracker already.', 409)
        if not review.tracker_key():
            raise HostError(f'Posting to {places.tracker_host()} needs your API key, and none '
                            'is set.',
                            409)
        if any(a.line.startswith('qa ') for a in self._actions()):
            raise HostError('The QA tracker is being posted to: wait for that to finish.', 409)
        self.act('Approving the run on its QA tracker', f'qa {how}',
                 call=self._checked('qa', seen, f'qa {how}'))
        return self.status()

    def push(self, drop, seen=None):
        """Queue the push of the changes kept here and not pushed yet, but those under
        the ids in drop, which are dropped: not pushed, and kept to inspect (`push`, or
        `push without ...`), if the changes are those the page showed (seen): a change
        kept since is not pushed unseen. The status; HostError 404 for an id that is not
        waiting to be pushed any more, 409 for a push queued already, no change to push, or
        a change kept since the page showed them."""
        review = self._ready()
        commits = review.unpushed()
        if not commits:
            raise HostError('Nothing to push: every change kept here is pushed.', 409)
        found = {self.change_id(c['sha']): c for c in commits}
        drop = list(dict.fromkeys(drop))
        if any(i not in found for i in drop):
            raise HostError('One of those changes is not waiting to be pushed any more: look '
                            'at the list again.', 404)
        if any(a.line.startswith('push') for a in self._actions()):
            raise HostError('Changes are being pushed: wait for that to finish.', 409)
        keep = len(commits) - len(drop)
        count = lambda n: f'{n} change{"" if n == 1 else "s"}'  # noqa: E731
        title = (f'Pushing {count(keep)}' + (f', dropping {len(drop)}' if drop else '')
                 if keep else f'Dropping {count(len(drop))}')
        line = 'push' + (' without ' + ' '.join(found[i]['sha'] for i in drop) if drop else '')
        self.act(title, line, call=self._checked('unpushed', seen, line))
        return self.status()

    def finish(self):
        """The steps of W that are left, in W's order, each only if W would show it:
        [{key, title, body (lines), ...}], by key look, waiting, unpushed, tracker, github,
        sightings, wiki, approvals and qa (see _finish_*). They are worked out from the
        review each time, so that what was done is not among them."""
        review = self._ready()
        groups = {n: rs for n, (_, rs) in review.numbered()}
        look = [n for n, rs in groups.items()
                if not rs[0].problem and not rs[0].sure and not review.blamed_pr(rs[0])]
        ways = {n: review.ways(rs) for n, rs in groups.items()}
        new = [n for n, rs in groups.items()
               if not rs[0].problem and not review.blamed_pr(rs[0]) and not any(
                   w['posted'] for w in ways[n] if w['way'] in ('issue', 'tracker'))]
        caused = [n for n, rs in groups.items() if review.blamed_pr(rs[0]) and
                  not any(w['posted'] for w in ways[n] if w['way'] == 'pr')]
        try:
            review.wiki_link()
            qa = True
        except ValueError:
            qa = False
        done = review.posted_for_run()
        keys = {'tracker': bool(review.tracker_key()), 'github': None}

        def can(way):
            if way == 'issue':
                # Its form is opened for the person to create it in: no key.
                return True
            if way == 'pr':
                if keys['github'] is None:
                    keys['github'] = github_ready()
                return keys['github']
            return keys['tracker']

        def groups_of(numbers):
            return [{'number': n, 'headline': report.headline(groups[n][0]), 'ways': [
                {key: w[key] for key in ('way', 'number', 'says', 'recommended', 'posted',
                                         'opened')} |
                {'can_post': can(w['way'])} for w in ways[n]]} for n in numbers if n in groups]
        steps = []
        if look:
            steps.append(self._finish_look(groups_of(look)))
        if review.waiting():
            steps.append(self._finish_waiting(review))
        commits = review.unpushed()
        if commits:
            steps.append(dict(self._finish_unpushed(review, commits),
                              seen=self._seen(review, 'unpushed')))
        if new:
            steps.append(self._finish_groups('tracker', groups_of(new)))
        if caused:
            steps.append(self._finish_groups('github', groups_of(caused)))
        todo = [f for f in review.sightings(news=True) if not f[4]]
        if todo:
            steps.append(dict(self._finish_sightings(review, todo, can('tracker')),
                              seen=self._seen(review, 'sightings')))
        if qa:
            steps.append(self._finish_wiki(review))
            if review.under_test():
                steps += [dict(s, seen=self._seen(review, 'approvals'))
                          for s in self._finish_approvals(review, can('pr'))]
            if 'qa' not in done:
                steps.append(dict(self._finish_qa(review, can('tracker')),
                                  seen=self._seen(review, 'qa')))
        return steps

    @staticmethod
    def _finish_look(found):
        count = len(found)
        return {'key': 'look', 'title': f'{count} group{"" if count == 1 else "s"} still to '
                                        'look into',
                'body': [f'{g["number"]}: {g["headline"]}' for g in found], 'groups': found,
                'about': 'Continue (they go in the wiki under "Still to look into")'}

    @staticmethod
    def _finish_waiting(review):
        waiting = review.waiting()
        count = len(waiting)
        return {'key': 'waiting', 'count': count,
                'title': f'{count} change{"" if count == 1 else "s"} to the records and the '
                         f'tree {"is" if count == 1 else "are"} waiting for your approval',
                'body': [str(held.get('summary') or held.get('job')) for _, held in waiting]}

    def _finish_unpushed(self, review, commits):
        count = len(commits)
        alone = sum(1 for c in commits if c.get('alone'))
        body = ['You are asked about each: push it or drop it. Changes you push are applied on '
                'top of the library as it is now. If one was made against a different version '
                'of the library (because you dropped another change, or others have pushed '
                'since), it is checked there first.']
        if alone:
            body.append(('One of them settles its job only' if alone == 1 else
                         f'{alone} of them settle their jobs only') +
                        ': it does not teach the tool to place other runs\' jobs that fail the '
                        'same way. ' + ('Its box says why.' if alone == 1 else
                                        'Their boxes say why.'))
        return {'key': 'unpushed', 'count': count, 'body': body,
                'title': f'{count} change{"" if count == 1 else "s"} kept here and not pushed '
                         'yet (push to share with everyone)',
                'commits': [{'id': self.change_id(c['sha']),
                             'lines': self._no_paths(review.unpushed_lines(c))}
                            for c in commits]}

    @staticmethod
    def _finish_groups(where, found):
        what = 'new failure' if where == 'tracker' else 'failure a PR under test caused'
        count = len(found)
        return {'key': where, 'groups': found,
                'title': f'{count} {what}{"" if count == 1 else "s"}: ' + (
                    'a tracker issue for each' if where == 'tracker' else
                    'a comment on each PR, for its developer'),
                'body': [f'{g["number"]}: {g["headline"]}' for g in found]}

    @staticmethod
    def _finish_sightings(review, todo, can_post):
        found = review.sightings()
        news = {f[0] for f in review.sightings(news=True)}
        before = [f[0] for f in found if f[0] not in news and not f[4]]
        count = len(todo)
        return {'key': 'sightings', 'can_post': can_post,
                'title': f'{count} known tracker issue{"" if count == 1 else "s"} the run saw '
                         'again: a comment on each, listing its jobs',
                'body': [f'#{issue}: {text.count("/a/")} job'
                         f'{"" if text.count("/a/") == 1 else "s"}'
                         for issue, _, _, text, _ in todo],
                'items': [{'issue': issue, 'groups': numbers, 'jobs': text.count('/a/'),
                           'text': text, 'url': f'{places.issues()}{issue}'}
                          for issue, numbers, _, text, _ in todo],
                'left_out': [{'issue': i, 'why': 'resolved after the run began, so the run '
                                                 'saw it before its fix'} for i in before],
                'already': len(found) - len(todo) - len(before)}

    def _finish_wiki(self, review):
        page = review.wiki_page_name()
        return {'key': 'wiki', 'page': page, 'section': self.read('wiki'),
                'url': f'{places.wiki()}/{page}',
                'title': f'the run\'s section of the RADOS wiki, page {page}, to paste in',
                'body': [f'Paste it at {places.wiki()}/{page} (Edit), at the top of the runs, '
                         'under "Summaries are ordered latest --> oldest.", or in place of the '
                         'run\'s section if it already has one. The approvals that follow '
                         'link to it.', 'The tool never edits the wiki: you paste it in.']}

    @staticmethod
    def _finish_approvals(review, can_post):
        """[the approvals step], or [] if no PR is left to approve."""
        try:
            text, rows = review.approval()
        except ValueError:
            return []
        done = review.approved()
        todo = [number for number, _, ok in rows if ok and number not in done]
        if not todo:
            return []
        count = len(todo)
        return [{'key': 'approvals', 'can_post': can_post, 'comment': text, 'todo': todo,
                 'title': f'"Rados approved" on {count} PR{"" if count == 1 else "s"}',
                 'body': ['Paste the wiki section in first.'],
                 'rows': [{'number': number, 'why': why, 'ok': bool(ok),
                           'posted': done[number][1] if number in done else None,
                           'url': places.pull_url(number)} for number, why, ok in rows]}]

    @staticmethod
    def _finish_qa(review, can_post):
        qa, author, text, caused = review.qa_approval()
        who = author[1] if author else 'its author'
        return {'key': 'qa', 'can_post': can_post, 'issue': qa, 'url': f'{places.issues()}{qa}',
                'comment': text, 'status': 'QA Approved', 'assigned': who, 'caused': caused,
                'title': f'approve the run on its QA tracker, issue {qa}',
                'body': ([f'An analysis found PRs under test caused failures: '
                          f'{", ".join("#" + c for c in caused)}.'] if caused else [])}

    # What the page shows.

    def ai(self):
        """What AI the review has: {judge, analyst (their names, or None), can: {judge,
        learn, doubt}, unjudged (how many groups the judge has not been asked about),
        spent (what the agents have cost, in words), budget (what a lesson may cost)}."""
        review = self.review if self.state == 'ready' else None
        judge = self.review.judge if self.review else self.judge
        analyst = self.review.analyst if self.review else self.analyst
        return {'judge': name_of(judge), 'analyst': name_of(analyst),
                'can': {'judge': bool(judge), 'learn': bool(analyst), 'doubt': bool(analyst)},
                'unjudged': len(review.unjudged()) if review and judge else 0,
                'spent': review.spent() if review and (judge or analyst) else '',
                'budget': review.lesson_cost() if review and analyst else ''}

    def status(self):
        """The host's state, for the page: what it is doing, and how far the person is."""
        review = self.review if self.state == 'ready' else None
        with self._lock:
            current, waiting = self.current, len(self.waiting)
            last = self.history[-1] if self.history else None
            history = [a.describe() for a in self.history]
            finished = self.finished
        agreed = total = 0
        if review:
            numbered = review.numbered()
            total = len(numbered)
            agreed = sum(1 for _, (_, rs) in numbered if review.agreed(rs))
        return dict(
            self.ai(), run=self.run, state=self.state, error=self.error,
            elsewhere=self.elsewhere,
            loading=self.loading.tail() if self.state in ('loading', 'failed') else '',
            action=current.describe() if current else None, queued=waiting,
            last=last.describe() if last else None, finished=finished, history=history,
            at_work=sorted(review.at_work or ()) if review else [],
            changes=self._changes(review), ai_groups=self._ai_groups(),
            writing=sorted(review.writing or ()) if review else [],
            waiting_for_ai=sorted(review.waiting_for_ai or ()) if review else [],
            agreed=agreed, groups=total)

    def _changes(self, review):
        """How many changes wait for a person's approval, without reading them."""
        cache = getattr(getattr(review, 'args', None), 'cache', None)
        return approve.count_waiting(cache) if review and cache else 0

    def _ai_groups(self):
        """{group number: 'running' or 'waiting'} of the groups an AI action is for now."""
        with self._lock:
            now = [(self.current, 'running')] if self.current else []
            now += [(action, 'waiting') for action in self.waiting]
        found = {}
        for action, how in reversed(now):
            if action.group is not None:
                found[str(action.group)] = how
        return found

    def groups(self):
        """[{number, ...}] of the review's groups, as the terminal numbers them and in the
        order it lists them (see describe_group)."""
        review = self._ready()
        answers = marks.load(self.folder) if self.folder else {}
        return [describe_group(review, number, section, rs, answers)
                for number, (section, rs) in review.numbered()]


# The runpage's sections, by key: the colours and words of what a group is.
KINDS = {key: (title, colour) for key, title, colour, _ in runpage.SECTIONS}
# What each is, in a word, for the badge of a row.
SHORT = {'caused': 'PR caused', 'suspected': 'PR maybe', 'regression': 'new', 'changed': 'new',
         'untested': 'new', 'confirmed-new': 'new', 'known': 'known', 'after-fix': 'known, fixed',
         'on-main': 'on main', 'elsewhere': 'elsewhere', 'often': 'often fails'}
# What show says in the terminal's words, said for the page's buttons.
IN_THE_BROWSER = (
    ('Press h (or type history) to show them.', 'Tick History to show them.'),
    ('press space ("not the PR")', 'use Not the PR'),
    ('Run judge (j) for a step-by-step explanation of why it is this.',
     'No agent has explained why it is this.'))
SECTION_TITLES = dict(report.SECTIONS)


def describe_answer(mark):
    """A person's mark as the page shows it: {what, what_title, links: [{kind, url,
    short}], note, by, when}."""
    what = mark.get('what')
    return {'what': what, 'what_title': marks.WHAT.get(what, what),
            'links': [{'kind': link.get('kind'), 'url': link.get('url'),
                       'short': marks.short(link)} for link in mark.get('links') or []],
            'note': mark.get('note') or '', 'by': mark.get('by') or '',
            'when': mark.get('when') or ''}


def describe_group(review, number, section, rs, answers=None):
    """A group of the review as the page shows it: its number, the section of the
    terminal's list it is in, what it is (kind, as the run page's colours say: a PR's,
    known, new...), its headline and row, its record, the PR under test that may have
    caused it, its jobs and whether they are agreed with, and the answer a person gave it
    (their mark of its first job, in answers, {job: mark}), if they did."""
    r = rs[0]
    entries = [{'blamed': x.blamed, 'suspects': x.suspects, 'verdict': x.verdict,
                'baseline': x.baseline} for x in rs]
    kind = runpage.group_section(entries)
    problem = r.problem
    record = None
    if problem:
        link = problem.tracker or (f'{places.tracker()}/issues/{problem.id}' if problem.id.isdigit()
                                   else '')
        record = {'id': problem.id, 'label': problem.label, 'title': problem.title,
                  'link': link, 'kind': problem.kind}
    suspect = None
    if r.suspects and not r.blamed:
        suspect = {'pr': r.suspects[0][0], 'path': r.suspects[0][1],
                   'placed': problem.label if problem else r.verdict}
    agreed = [review.agreed([x]) for x in rs]
    state = review.state
    return {
        'number': number, 'section': section, 'section_title': SECTION_TITLES.get(section, ''),
        'kind': kind, 'kind_title': KINDS[kind][0], 'kind_short': SHORT[kind],
        'colour': KINDS[kind][1],
        'headline': report.headline(r), 'row': report.row(section, rs), 'record': record,
        'blamed': r.blamed[0][0] if r.blamed else None, 'suspect': suspect,
        'to_look': not problem and not r.sure and not review.blamed_pr(r),
        'jobs': [{'id': x.job.id, 'status': x.job.status, 'description': x.job.description,
                  'agreed': ok} for x, ok in zip(rs, agreed)],
        'agreed': all(agreed),
        'answer': describe_answer(answers[r.job.id]) if (answers or {}).get(r.job.id) else None,
        'told': any(x.agent or x.opinion or x.analysis or state.answers.get(x.job.id)
                    for x in rs),
        # Whether the judge, or the analyst (a lesson), has answered about it before, and
        # whether the analyst's response to a doubt waits for the person.
        'answered': {'judge': bool(state.latest(r.job.id, 'judge')),
                     'analyst': bool(state.latest(r.job.id, 'lesson'))},
        'response': bool((review.response_lines(r.job.id) or (None, None))[1])}


def pulpito_link(run):
    return f'{places.pulpito()}/{urllib.parse.quote(run)}/'


# The page.

STYLE = """
.rv-head{display:flex;flex-wrap:wrap;gap:10px 18px;align-items:center;margin-bottom:12px}
.rv-head .grow{flex:1 1 220px;min-width:200px}
.rv-ai{color:var(--muted);cursor:default}
.rv-prog{height:8px;background:var(--bg);border:1px solid var(--line);border-radius:5px;
  overflow:hidden;margin-top:4px}
.rv-prog div{height:100%;background:#2da44e;width:0;transition:width .4s}
.rv-cols{display:flex;gap:18px;align-items:flex-start}
.rv-list{flex:0 0 40%;min-width:0;border:1px solid var(--line);border-radius:8px;
  overflow:hidden}
.rv-detail{flex:1;min-width:0;border:1px solid var(--line);border-radius:8px;
  padding:14px 18px}
.rv-filters{display:flex;gap:6px;padding:8px;border-bottom:1px solid var(--line);
  background:var(--bg)}
.rv-filters button{border:1px solid var(--line);background:#fff;border-radius:14px;
  padding:2px 12px;cursor:pointer;font:inherit}
.rv-filters button.on{background:#0969da;border-color:#0969da;color:#fff}
.rv-rows{max-height:calc(100vh - 290px);overflow:auto}
.rv-row{display:flex;gap:8px;align-items:center;padding:6px 10px;
  border-bottom:1px solid var(--line);cursor:pointer}
.rv-row:hover{background:#f6f8fa}.rv-row.sel{background:#ddf4ff}
.rv-row .num{color:var(--muted);min-width:2.4em;text-align:right}
.rv-row .head{flex:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.rv-row .jobs{color:var(--muted);white-space:nowrap}
.rv-job{display:flex;gap:8px;align-items:center;padding:3px 10px 3px 56px;
  border-bottom:1px solid var(--line);font-size:13px;color:var(--muted)}
.rv-job .d{flex:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.rv-badge{display:inline-block;color:#fff;border-radius:10px;padding:0 8px;font-size:12px;
  white-space:nowrap}
.rv-tabs{display:flex;gap:4px;border-bottom:1px solid var(--line);margin:12px 0}
.rv-tabs button{border:0;background:none;padding:6px 14px;cursor:pointer;font:inherit;
  border-bottom:3px solid transparent}
.rv-tabs button.on{border-bottom-color:#0969da;font-weight:600}
.rv-detail pre{white-space:pre-wrap;font-size:12.5px;max-height:calc(100vh - 380px);
  overflow:auto;background:var(--bg);padding:10px;border-radius:6px;margin:0}
.rv-acts{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.rv-note{color:var(--muted);margin:6px 0 0;font-size:13px}
.rv-bar{position:fixed;left:0;right:0;bottom:0;background:#0b1f3a;color:#e6edf3;
  padding:8px 32px;z-index:5}
.rv-bar pre{margin:4px 0 0;max-height:110px;overflow:auto;font-size:12px;white-space:pre-wrap}
.rv-bar .t{display:flex;gap:12px;align-items:center}.rv-bar .t b{flex:1}
.rv-panel{border:1px solid var(--line);border-radius:8px;padding:18px 22px;max-width:760px}
.rv-panel pre{max-height:300px;overflow:auto;background:var(--bg);padding:8px;
  border-radius:6px;font-size:12px}
dialog{border:1px solid var(--line);border-radius:10px;max-width:900px;width:90%}
.rv-fin{border:1px solid var(--line);border-radius:8px;padding:14px 18px}
.fin-top{display:flex;gap:14px;align-items:center;margin-bottom:12px}
.fin-top h2{margin:0}
.fin-cols{display:flex;gap:18px;align-items:flex-start}
.fin-steps{flex:0 0 260px;margin:0;padding:0;list-style:none;border:1px solid var(--line);
  border-radius:8px;overflow:hidden}
.fin-steps li{padding:8px 12px;border-bottom:1px solid var(--line);cursor:pointer}
.fin-steps li.on{background:#ddf4ff}
.fin-steps li small{display:block;color:var(--muted)}
.fin-steps li.done,.fin-steps li.skipped{color:var(--muted)}
.fin-body{flex:1;min-width:0}
.fin-body h3{margin-top:0}
.fin-body pre{white-space:pre-wrap;max-height:45vh;overflow:auto;background:var(--bg);
  padding:10px;border-radius:6px;font-size:12.5px}
.fin-body textarea,.fin-body input.sub{width:100%;box-sizing:border-box;font:12.5px monospace}
.fin-way{display:block;padding:3px 0}
.fin-commit{border:1px solid var(--line);border-radius:6px;padding:4px 10px;margin:8px 0}
.fin-said{border:1px solid var(--line);border-radius:6px;padding:6px 10px;margin:8px 0}
.fin-rows td{padding:2px 12px 2px 0;vertical-align:top}
dialog pre{max-height:60vh;overflow:auto;white-space:pre-wrap;background:var(--bg);
  padding:10px;border-radius:6px}
body.rv-padded{padding-bottom:150px}
.rv-keys{color:var(--muted);font-size:12px;margin-top:10px}
.rv-cols{position:relative}
.rv-strip{display:none}
.rv-cols.walk .rv-strip{display:flex;flex:0 0 34px;flex-direction:column;align-items:center;
  border:1px solid var(--line);border-radius:8px;padding-top:6px;background:var(--bg)}
.rv-cols.walk .rv-list{display:none}
.rv-cols.walk.over .rv-list{display:block;position:absolute;left:0;top:0;z-index:4;
  width:min(540px,92%);background:#fff;box-shadow:0 8px 24px rgba(0,0,0,.3)}
.rv-cols.walk .rv-detail{padding:10px 12px}
.wk-top{display:flex;flex-wrap:wrap;gap:6px 12px;align-items:center;margin-bottom:8px}
.wk-desc,.wk-msg{color:var(--muted);font-size:13px}
.wk-cols{display:flex;gap:12px;align-items:stretch}
.wk-steps{flex:0 0 40%;min-width:0;height:calc(100vh - 380px);min-height:320px;overflow:auto;
  border:1px solid var(--line);border-radius:6px;padding:4px 10px 10px}
.wk-log{flex:1;min-width:0;height:calc(100vh - 380px);min-height:320px;display:flex;
  flex-direction:column;border:1px solid var(--line);border-radius:6px;overflow:hidden}
.wk-part{margin:12px 0 2px;font-size:12px;font-weight:600;text-transform:uppercase;
  letter-spacing:.04em;color:var(--muted)}
.wk-step{padding:4px 0;border-bottom:1px solid var(--line)}
.wk-step.sel,.wk-link.sel{background:#ddf4ff}
.wk-step[data-item]{cursor:pointer}
.wk-text{white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px}
.wk-node{color:var(--muted);font-size:11px}
.wk-link{display:flex;flex-wrap:wrap;gap:0 8px;padding:2px 6px;margin:2px 0;cursor:pointer;
  border-left:3px solid transparent;font-size:12.5px}
.wk-link:hover{background:#f6f8fa}.wk-link.sel{border-left-color:#0969da}
.wk-link .w{font-weight:600}.wk-link .s{color:var(--muted)}
.wk-link .x{flex:1 0 100%;min-width:0;white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis;font:12px ui-monospace,Menlo,monospace}
.wk-head{padding:6px 10px;border-bottom:1px solid var(--line);font-size:13px}
.wk-head a{margin-left:6px}.wk-said{color:#9a6700}
.wk-tools{display:flex;flex-wrap:wrap;gap:4px 8px;align-items:center;padding:6px 10px;
  border-bottom:1px solid var(--line);background:var(--bg);font-size:13px}
.wk-tools input[type=text],.wk-tools input:not([type]){font:inherit;padding:1px 6px;
  border:1px solid var(--line);border-radius:4px}
.wk-flist{max-height:120px;overflow:auto;font:12px ui-monospace,Menlo,monospace;
  border-bottom:1px solid var(--line)}
.wk-flist:empty{display:none}.wk-file{padding:1px 10px;cursor:pointer}
.wk-file:hover{background:#ddf4ff}
.wk-lines,.wk-hits{position:relative;flex:1;min-height:0;overflow:auto;
  font:12px/1.5 ui-monospace,Menlo,monospace}
.ln{display:flex}
.ln .g{flex:0 0 auto;min-width:5.5em;text-align:right;padding:0 8px;color:var(--muted);
  background:var(--bg);user-select:none;cursor:pointer}
.ln .t{white-space:pre;padding:0 12px 0 8px}
.wrap .ln .t{white-space:pre-wrap;overflow-wrap:anywhere}
.ln.target{box-shadow:inset 4px 0 0 #bf8700;background:#fff8c5}
.ln.sel{background:#ddf4ff}.ln.target.sel{background:#e6f0c2}
.ln.wait .t{color:var(--muted);font-style:italic}
.wk-hits .ln{cursor:pointer}.wk-err{padding:10px;color:#cf222e}
mark{background:#ffd33d;color:inherit}
.rv-flash{display:none;background:#dafbe1;border:1px solid #2da44e;border-radius:6px;
  padding:6px 12px;margin-bottom:10px}
.rv-ans{margin:0 0 10px;padding:6px 10px;border-left:3px solid #2da44e;background:var(--bg);
  border-radius:0 6px 6px 0}
.rv-ans .by{color:var(--muted)}.rv-ans button{margin-left:8px}
#ans{max-width:760px}
#ans textarea,#ans input.by{width:100%;box-sizing:border-box;padding:6px 8px;
  border:1px solid var(--line);border-radius:6px;font:inherit}
.an-q{font-weight:600;margin:14px 0 6px}
.an-choices{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px}
.an-choice{display:flex;gap:10px;align-items:flex-start;border:2px solid var(--line);
  border-radius:10px;padding:10px;cursor:pointer}
.an-choice svg{flex:none;margin-top:2px}.an-choice b{display:block}
.an-choice span{color:var(--muted);font-size:13px}
.an-choice.known{color:#1a7f37}.an-choice.new{color:#0550ae}.an-choice.regression{color:#82071e}
.an-choice b{color:var(--fg)}
.an-choice.on{background:#fff;box-shadow:0 0 0 3px currentColor inset}
.an-wrong{border:1px solid #cf222e;background:#ffebe9;color:#82071e;border-radius:6px;
  padding:6px 12px}
.an-does{margin:4px 0;padding-left:20px}.an-does li{margin:3px 0}
.an-track{margin-top:8px;padding:8px 12px;border:1px solid var(--line);border-radius:6px;
  background:var(--bg)}
.an-btns{margin-top:14px;display:flex;gap:8px;justify-content:flex-end}
.tl-top{display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center;margin-bottom:8px}
.tl-top button{border:1px solid var(--line);background:#fff;border-radius:14px;
  padding:2px 12px;cursor:pointer;font:inherit}
.tl-top button.on{background:#0969da;border-color:#0969da;color:#fff}
.tl-block{font:12.5px/1.45 ui-monospace,Menlo,monospace;background:var(--bg);padding:10px;
  border-radius:6px;max-height:calc(100vh - 400px);overflow:auto}
.tl-block .tl{white-space:pre-wrap;overflow-wrap:anywhere;min-height:1.45em}
.tl-block details>summary{cursor:pointer}.tl-block summary>.tl{display:inline}
.tc-section{font-weight:600;color:#0550ae}.tc-sure{color:#1a7f37}
.tc-unsure{color:#9a6700}.tc-suggest,.tc-cost{color:#8250df}.tc-regression{color:#cf222e}
.tc-warning{color:#cf222e;font-weight:600}.tc-note,.tc-muted{color:var(--muted)}
.rv-airow{display:flex;flex-wrap:wrap;gap:6px 8px;align-items:center;margin:12px 0 4px;
  padding:6px 10px;border:1px solid var(--line);border-radius:8px}
.rv-airow .tag{font-size:11px;font-weight:700;letter-spacing:.05em;color:#8250df;
  border:1px solid #8250df;border-radius:4px;padding:0 5px}
.rv-airow .rv-note{margin:0;font-size:12px}.rv-airow .busy{color:#9a6700;font-size:13px}
.rv-mark{font-size:11px;font-weight:600;border:1px solid var(--line);border-radius:4px;
  padding:0 4px;color:#8250df;white-space:nowrap}
.rv-mark.wait{color:#9a6700;border-color:#9a6700}
.rv-resp{margin:0 0 12px;padding:10px 14px;border:2px solid #8250df;border-radius:8px}
.rv-resp pre{margin:6px 0 8px}.rv-resp .rv-acts{margin-top:6px}
#aiq,#apr{max-width:760px}
#aiq textarea,#aiq input,#aiq select{width:100%;box-sizing:border-box;padding:6px 8px;
  border:1px solid var(--line);border-radius:6px;font:inherit}
.aq-text{white-space:pre-wrap;margin:10px 0}
.ap-item{border:1px solid var(--line);border-radius:8px;padding:8px 12px;margin:10px 0}
.ap-item pre{max-height:240px}.ap-item .rv-acts{margin-top:6px}
.ap-note{color:var(--muted);font-size:13px;margin:4px 0}
/* Look and feel: cards, the progress, the list and the group's header. */
.rv-head{padding:14px 18px;border:1px solid var(--line);border-radius:12px;
  background:linear-gradient(120deg,#f6fbff 0%,#fff 55%,#f7f4ff 100%);
  box-shadow:0 1px 2px rgba(31,35,40,.06),0 6px 18px -10px rgba(9,105,218,.25)}
.rv-head #counts{font-size:15px;display:flex;align-items:baseline;gap:6px}
.rv-head #counts b{font-size:20px;color:#0550ae}
.rv-head .pct{margin-left:auto;font-weight:700;color:#1a7f37;font-variant-numeric:tabular-nums}
.rv-prog{height:10px;border:0;border-radius:999px;background:#e8ecf0;margin-top:8px;
  box-shadow:inset 0 1px 2px rgba(31,35,40,.12)}
.rv-prog div{border-radius:999px;background:linear-gradient(90deg,#4ac26b,#1a7f37);
  background-size:200% 100%;animation:rv-flow 3s linear infinite;
  transition:width .6s cubic-bezier(.2,.8,.2,1)}
@keyframes rv-flow{to{background-position:-200% 0}}
.rv-sep{width:1px;align-self:stretch;background:var(--line);margin:0 2px}
.rv-list,.rv-detail,.rv-fin,.rv-panel{border-radius:12px;background:#fff;
  box-shadow:0 1px 2px rgba(31,35,40,.06),0 8px 24px -16px rgba(31,35,40,.35)}
.rv-filters{position:sticky;top:0;z-index:1;gap:8px;padding:10px;
  background:linear-gradient(#fbfcfd,#f3f5f8)}
.rv-filters button{padding:3px 12px;transition:background .2s,color .2s,border-color .2s,box-shadow .2s}
.rv-filters button:hover{border-color:#0969da;color:#0969da}
.rv-filters button.on{background:linear-gradient(135deg,#2f81f7,#0550ae);border-color:transparent;
  color:#fff;box-shadow:0 2px 8px -2px rgba(9,105,218,.6)}
.rv-filters button .n{display:inline-block;min-width:1.6em;margin-left:3px;padding:0 6px;
  border-radius:999px;background:rgba(31,35,40,.08);font-size:12px;text-align:center}
.rv-filters button.on .n{background:rgba(255,255,255,.25)}
.rv-row{position:relative;padding:8px 12px;transition:background .15s,box-shadow .15s}
.rv-row:nth-child(even of .rv-row){background:#fcfdfe}
.rv-row:hover{background:#f3f8ff}
.rv-row.sel{background:linear-gradient(90deg,#ddf4ff,#f3faff);box-shadow:inset 3px 0 0 #0969da}
.rv-row.agreed .head{color:var(--muted)}
.rv-row.agreed .num{background:#dafbe1;color:#1a7f37}
.rv-row .num{min-width:1.9em;height:1.9em;line-height:1.9em;border-radius:999px;text-align:center;
  background:#eef1f4;font-size:12px;font-weight:600;font-variant-numeric:tabular-nums}
.rv-row .jobs{font-size:12px;padding:0 8px;border-radius:999px;background:#eef1f4;
  font-weight:600}
.rv-row button.jobs{border:0;font-family:inherit;color:inherit;cursor:pointer;line-height:1.6}
.rv-row button.jobs:hover{background:#dde3ea}
.rv-row input[type=checkbox],.rv-job input[type=checkbox]{accent-color:#1a7f37;
  width:15px;height:15px;cursor:pointer}
.rv-row a{font-size:12.5px;white-space:nowrap}
.rv-job{background:#fafbfc;padding-left:64px}
.rv-badge{padding:1px 9px;font-weight:600;letter-spacing:.02em;
  box-shadow:0 1px 2px rgba(0,0,0,.18),inset 0 1px 0 rgba(255,255,255,.25)}
.rv-rows::-webkit-scrollbar,.rv-detail pre::-webkit-scrollbar{width:8px;height:8px}
.rv-rows::-webkit-scrollbar-thumb,.rv-detail pre::-webkit-scrollbar-thumb{background:#c9d1d9;
  border-radius:8px}
.rv-detail{padding:18px 22px}
.rv-gtitle{display:flex;align-items:center;gap:10px}
.rv-gtitle .gnum{font-size:18px;font-weight:700}
.rv-gtitle .gjobs{margin-left:auto;color:var(--muted);font-size:13px}
.rv-gline{margin:8px 0 14px;padding:10px 14px;border-radius:8px;background:#f6f8fa;
  border-left:4px solid #0969da;font-size:14.5px}
.rv-tabs{gap:2px;margin:16px 0 12px}
.rv-tabs button{position:relative;padding:8px 16px;color:var(--muted);border-radius:8px 8px 0 0;
  border-bottom:0;transition:color .2s,background .2s}
.rv-tabs button:hover{color:var(--fg);background:#f6f8fa}
.rv-tabs button:after{content:'';position:absolute;left:12px;right:12px;bottom:-1px;height:3px;
  border-radius:3px 3px 0 0;background:#0969da;transform:scaleX(0);transition:transform .25s}
.rv-tabs button.on{color:var(--fg)}.rv-tabs button.on:after{transform:scaleX(1)}
#tabbody{animation:rv-in .25s ease-out both}
@keyframes rv-in{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}
.rv-detail pre{border:1px solid #e6eaef;background:#fbfcfd;line-height:1.55;padding:12px 14px}
.rv-ans{border-radius:0 8px 8px 0;background:#f0fbf3}
.rv-bar{margin:0 16px;border-radius:12px 12px 0 0;background:rgba(11,31,58,.94);
  backdrop-filter:blur(6px);box-shadow:0 -8px 24px rgba(0,0,0,.25);animation:rv-up .3s ease-out}
@keyframes rv-up{from{transform:translateY(100%)}to{transform:none}}
.rv-keys{text-align:center}
dialog{border:0;border-radius:14px;box-shadow:0 20px 60px rgba(0,0,0,.35);padding:22px 26px}
dialog[open]{animation:rv-pop .2s ease-out}
dialog::backdrop{background:rgba(15,23,42,.45);backdrop-filter:blur(2px)}
@keyframes rv-pop{from{opacity:0;transform:scale(.97)}to{opacity:1;transform:none}}
.an-choice{transition:border-color .15s,box-shadow .15s,transform .15s}
.an-choice:hover{transform:translateY(-1px);box-shadow:0 4px 12px -6px rgba(31,35,40,.35)}
.fin-steps li{transition:background .15s}.fin-steps li:hover{background:#f6f8fa}
.fin-steps li.on{box-shadow:inset 3px 0 0 #0969da}
@media(prefers-reduced-motion:reduce){.rv-prog div,#tabbody,.rv-bar,dialog[open]{animation:none}}
/* The panel that stands for the review while it is not open. */
.rv-panel{padding:0;overflow:hidden;max-width:820px;animation:rv-in .35s ease-out both}
.pn-hero{display:flex;gap:18px;align-items:flex-start;padding:24px 28px;color:#fff;
  background:linear-gradient(120deg,#0b1f3a 0%,#0550ae 60%,#2f81f7 100%)}
.pn-hero.failed{background:linear-gradient(120deg,#4c0519,#a40e26 60%,#f85149)}
.pn-hero.elsewhere{background:linear-gradient(120deg,#3d2a00,#9a6700 60%,#d4a72c)}
.pn-hero h2{margin:0 0 4px;font-size:22px;color:#fff}
.pn-sub{margin:0;color:rgba(255,255,255,.85);max-width:620px}
.pn-icon{flex:none;width:56px;height:56px;border-radius:16px;display:grid;place-items:center;
  background:rgba(255,255,255,.15);box-shadow:inset 0 0 0 1px rgba(255,255,255,.25)}
.pn-hero.loading .pn-icon svg{animation:btnspin 1s linear infinite}
.rv-panel>p,.rv-panel>.pn-steps,.rv-panel>.pn-go,.rv-panel>.pn-out,.rv-panel>.pn-shimmer{
  margin-left:28px;margin-right:28px}
.pn-steps{list-style:none;padding:0;margin-top:22px;margin-bottom:6px;display:grid;
  grid-template-columns:repeat(3,1fr);gap:12px}
.pn-steps li{display:flex;gap:10px;align-items:flex-start;padding:12px;border:1px solid var(--line);
  border-radius:10px;background:#fbfcfd;transition:border-color .3s,background .3s}
.pn-steps li b{display:block;font-size:13.5px}.pn-steps li span{color:var(--muted);font-size:12.5px}
.pn-steps .pn-n{flex:none;width:24px;height:24px;border-radius:50%;display:grid;place-items:center;
  font-size:12px;font-weight:700;background:#ddf4ff;color:#0550ae}
.pn-steps li.done{border-color:#4ac26b;background:#f0fbf3}
.pn-steps li.done .pn-n{background:#1a7f37;color:#fff}
.pn-steps li.now{border-color:#2f81f7;background:#f3f8ff;box-shadow:0 0 0 3px rgba(47,129,247,.15)}
.pn-steps li.now .pn-n{background:#0969da;color:#fff;animation:pn-pulse 1.4s ease-in-out infinite}
@keyframes pn-pulse{50%{box-shadow:0 0 0 6px rgba(9,105,218,.18)}}
.pn-go{display:flex;flex-wrap:wrap;gap:14px;align-items:center;margin-top:20px;margin-bottom:26px}
.pn-chip{font-size:12.5px;font-weight:600;padding:3px 12px;border-radius:999px}
.pn-chip.free{background:#dafbe1;color:#116329}.pn-chip.ai{background:#fbefff;color:#6639ba}
.pn-shimmer+.pn-out{margin-top:-12px}
.pn-out{margin-top:12px;margin-bottom:26px;max-height:300px;overflow:auto;padding:12px 14px;
  border-radius:10px;background:#0d1117;color:#c9d1d9;font-size:12px;line-height:1.5}
.pn-out:empty{display:none}
.pn-shimmer{height:4px;margin-top:18px;margin-bottom:26px;border-radius:4px;
  background:linear-gradient(90deg,#ddf4ff 0%,#2f81f7 50%,#ddf4ff 100%);background-size:200% 100%;
  animation:rv-flow 1.2s linear infinite}
@media(max-width:700px){.pn-steps{grid-template-columns:1fr}}
@media(prefers-reduced-motion:reduce){.rv-panel,.pn-steps .pn-n,.pn-shimmer,.pn-hero .pn-icon svg{animation:none}}
/* The run's overview, from its page, folded to a line above the review. */
.rv-over{margin:0 0 14px;border:1px solid var(--line);border-radius:12px;background:#fff;
  box-shadow:0 1px 2px rgba(31,35,40,.06)}
.rv-over>summary{list-style:none;cursor:pointer;display:flex;align-items:center;gap:14px;
  padding:9px 16px;border-radius:12px;transition:background .15s}
.rv-over>summary::-webkit-details-marker{display:none}
.rv-over>summary:hover{background:#f6f8fa}
.rv-over>summary:before{content:'\\25b8';color:var(--muted);transition:transform .2s}
.rv-over[open]>summary:before{transform:rotate(90deg)}
.ov-title{font-weight:700;white-space:nowrap}
.ov-facts{display:flex;flex-wrap:wrap;gap:4px 14px;flex:1;min-width:0;font-size:13px;
  color:var(--muted)}
.ov-fact{display:inline-flex;align-items:center;gap:6px;white-space:nowrap}
.ov-fact i{width:8px;height:8px;border-radius:50%;flex:none}
.ov-more:after{content:'Show the charts';font-size:12px;color:var(--link);white-space:nowrap}
.rv-over[open] .ov-more:after{content:'Hide'}
.ov-body{padding:4px 16px 14px;animation:rv-in .25s ease-out both}
.ov-body .status,.ov-body .overview{margin:8px 0}
.ov-body .charts{grid-template-columns:repeat(auto-fit,minmax(360px,1fr))}
@media(max-width:900px){.rv-cols{flex-direction:column}.rv-list{flex:none;width:100%}
  .wk-cols{flex-direction:column}.wk-steps{flex:none;height:260px}}
"""

BODY = """
<div id="panel" class="rv-panel" style="display:none"></div>
<div id="main" style="display:none">
 <div class="rv-flash" id="flash"></div>
 <div class="rv-head">
  <div class="grow"><div id="counts"></div><div class="rv-prog"><div id="prog"></div></div></div>
  <span id="ai" class="rv-ai"></span>
  <span id="aispent" class="rv-note" style="display:none;margin:0"></span>
  <button class="btn sm" id="jallbtn" type="button" style="display:none"></button>
  <button class="btn sm" id="chbtn" type="button" style="display:none"></button>
  <button class="btn sm" id="wikibtn" type="button">Wiki text</button>
  <button class="btn sm purple" id="libbtn" type="button" style="display:none"
   title="Push the marks that wait on the library's branch">Submit to library</button>
  <button class="btn sm green" id="finbtn" type="button"
   title="Done with the run, once every group is agreed with: the updates owed (W)">Finish</button>
  <button class="btn sm" id="retriage" type="button">Retriage</button>
  <span class="rv-sep"></span>
  <button class="btn sm danger" id="close" type="button">Close review</button>
 </div>
 <div class="rv-cols" id="cols">
  <div class="rv-strip"><button class="btn sm" id="unfold" type="button"
   title="Show the list of groups">&#9776;</button></div>
  <div class="rv-list">
   <div class="rv-filters" id="filters"></div>
   <div class="rv-rows" id="rows"></div>
  </div>
  <div class="rv-detail" id="detail"></div>
 </div>
 <div class="rv-fin" id="fin" style="display:none">
  <div class="fin-top"><button class="btn sm" id="finback" type="button">Back to the review
   </button><h2>Done with the run</h2></div>
  <div class="fin-cols"><ol class="fin-steps" id="finsteps"></ol>
   <div class="fin-body" id="finbody"></div></div>
 </div>
 <div class="rv-keys" id="keys"></div>
</div>
<div class="rv-bar" id="bar" style="display:none"></div>
<dialog id="dlg"><div id="dlgtitle" style="font-weight:600;margin-bottom:8px"></div>
 <pre id="dlgtext"></pre>
 <div style="margin-top:10px;display:flex;gap:8px;justify-content:flex-end">
  <button class="btn sm" id="dlgcopy" type="button">Copy</button>
  <button class="btn sm" id="dlgclose" type="button">Close</button></div></dialog>
<dialog id="aiq"><div id="aiqtitle" style="font-weight:600;font-size:17px"></div>
 <div class="aq-text" id="aiqtext"></div>
 <div id="aiqdoubt" style="display:none">
  <div class="an-q">Which job</div><select id="aiqjob"></select>
  <div class="an-q">Why do you doubt the result?</div><textarea id="aiqwhy" rows="3"></textarea>
  <div class="an-q">What do you think it is?
   <span class="rv-note">(a tracker number, new, or empty to let the analyst find out)</span></div>
  <input id="aiqsays" placeholder="A tracker number, or new">
 </div>
 <p class="rv-note">AI can make mistakes: check it.</p>
 <div class="an-wrong" id="aiqwrong" style="display:none"></div>
 <div class="an-btns"><button class="btn green" id="aiqok" type="button">Confirm</button>
  <button class="btn" id="aiqcancel" type="button">Cancel</button></div></dialog>
<dialog id="apr"><div style="font-weight:600;font-size:17px">Changes to approve</div>
 <p class="ap-note">The analyst made these changes to the records and the tree. Approving
  one checks it again and then pushes it to the shared library, where everyone gets it.
  Rejecting sets it aside: the library is left as it is.</p>
 <div id="aprlist"></div>
 <div class="an-btns"><button class="btn green" id="aprall" type="button">Approve all</button>
  <button class="btn" id="aprclose" type="button">Close</button></div></dialog>
<dialog id="ans"><div id="anstitle" style="font-weight:600;font-size:17px"></div>
 <p class="rv-note" id="anshead" style="margin-top:4px"></p>
 <div class="an-choices" id="anschoices"></div>
 <div class="an-q">Links <span class="rv-note" id="anshint"></span></div>
 <textarea id="anslinks" rows="3" placeholder="One link per line"></textarea>
 <div class="an-q">Note <span class="rv-note">(optional)</span></div>
 <textarea id="ansnote" rows="2"></textarea>
 <div class="an-q">By</div><input class="by" id="ansby" placeholder="Your name">
 <div class="an-q">What this does</div>
 <div class="an-wrong" id="answrong" style="display:none"></div>
 <ul class="an-does" id="ansdoes"></ul>
 <div class="an-track" id="anstrack" style="display:none">
  <label><input type="checkbox" id="anstick"> <span id="anstracktext"></span></label>
  <select id="anskind" title="What needs fixing"></select>
 </div>
 <div class="an-track" id="ansdoubt" style="display:none">
  <label><input type="checkbox" id="ansdoubttick"> <span id="ansdoubttext"></span></label>
 </div>
 <div class="an-btns"><button class="btn green" id="ansok" type="button" disabled>Confirm</button>
  <button class="btn" id="anscancel" type="button">Cancel</button></div></dialog>
"""

# The review's own page: it asks the host's status as it goes (every second while
# something is at work, else every ten), and draws the list and the group chosen.
SCRIPT = r"""
(function () {
  var base = '/api/review/' + encodeURIComponent(RUN);
  var S = {status: null, groups: [], filter: 'all', chosen: null, open: {}, tab: 'summary',
           history: false, text: {}, finished: -1, barGone: -1};
  var $ = function (id) { return document.getElementById(id); };
  // Text made safe in HTML, in an element or an attribute's quotes alike: what it shows
  // comes from the jobs' logs, which the code under test writes.
  function esc(t) {
    return String(t == null ? '' : t).replace(/&/g, '&amp;').replace(/</g, '&lt;')
        .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  // Text with its web addresses, tracker issues (TR 123) and PRs (PR 123, #123) as links.
  var LINKS = new RegExp('(https?://[^\\s<>"\')]+)|\\bTR (\\d+)\\b|\\bPR #?(\\d+)\\b|' +
                         '(?<![\\w&])#(\\d+)\\b', 'g');
  function link(text) {
    return esc(text).replace(LINKS, function (m, url, tr, pr, hash) {
      var to = url || (tr ? SITE.issues + tr : SITE.pulls + (pr || hash));
      return '<a href="' + to + '" target="_blank" rel="noopener">' + m + '</a>';
    });
  }
  // A web address that a link may go to: only http and https ones.
  function safeUrl(u) {
    u = String(u == null ? '' : u);
    return /^https?:\/\//i.test(u) ? u : null;
  }
  function anchor(url, text) {
    var u = safeUrl(url);
    return u ? '<a href="' + esc(u) + '" target="_blank" rel="noopener">' + esc(text) + '</a>' :
               esc(text);
  }
  // The colours of the terminal's tracker pane that the page has a class for.
  var COLOURS = ['section', 'sure', 'unsure', 'suggest', 'cost', 'regression', 'warning',
                 'note', 'muted'];
  // The lines of the tracker pane ([{text, colour, fold}]) as HTML: each line's colour a
  // class, its web addresses, tracker issues and PRs links (link() escapes it all), and an
  // entry of the history, with the lines of it that follow, in a <details>: open if the
  // pane has it open (a fold's line says so with its arrow).
  function trackerHtml(lines) {
    var out = '', i = 0;
    function one(l) {
      var c = COLOURS.indexOf(l.colour) >= 0 ? ' tc-' + l.colour : '';
      return '<div class="tl' + c + '">' + link(l.text) + '</div>';
    }
    while (i < lines.length) {
      var l = lines[i];
      if (!l.fold) { out += one(l); i++; continue; }
      var arrow = /[▾▸]/.exec(l.text), body = '', j = i + 1;
      while (j < lines.length && !lines[j].fold && lines[j].colour !== 'section' &&
             lines[j].text !== '') body += one(lines[j++]);
      out += '<details' + (arrow && arrow[0] === '▾' ? ' open' : '') + '><summary>' +
        one(l) + '</summary>' + body + '</details>';
      i = j;
    }
    return out;
  }
  // An answer's JSON; an error of the host is {error: text}.
  function json(r) {
    return r.text().then(function (t) {
      var d = {};
      try { d = t ? JSON.parse(t) : {}; } catch (e) { d = {error: t}; }
      if (!r.ok) {
        var err = new Error(d.error || r.statusText);
        // A page left open across a restart of serve: the frame says so, once.
        err.stale = !!(window.qaStale && window.qaStale(r, t));
        throw err;
      }
      return d;
    });
  }
  function call(method, path, body) {
    var o = {method: method};
    if (body) { o.body = JSON.stringify(body); o.headers = {'Content-Type': 'application/json'}; }
    return fetch(base + path, o).then(json);
  }
  function fail(e) { if (!(e && e.stale)) alert(e.message || e); }
  var flashTimer = null;
  // Say something on the line at the top, for a while.
  function flash(text) {
    var f = $('flash');
    f.textContent = text; f.style.display = text ? 'block' : 'none';
    clearTimeout(flashTimer);
    if (text) flashTimer = setTimeout(function () { flash(''); }, 9000);
  }
  function group(n) { return S.groups.filter(function (g) { return g.number === n; })[0]; }
  // The run's overview strip stays as the person left it.
  (function () {
    var over = document.getElementById('over');
    if (!over) return;
    try { over.open = localStorage.getItem('qa-review-over') === '1'; } catch (e) {}
    over.addEventListener('toggle', function () {
      try { localStorage.setItem('qa-review-over', over.open ? '1' : '0'); } catch (e) {}
    });
  })();
  function wanted(g, f) { return f === 'all' || (f === 'open' ? !g.agreed : g.to_look); }
  function visible() { return S.groups.filter(function (g) { return wanted(g, S.filter); }); }
  function dialog(title, text) {
    $('dlgtitle').textContent = title; $('dlgtext').textContent = text; $('dlg').showModal();
  }
  $('unfold').onclick = function () { $('cols').classList.toggle('over'); };
  $('dlgclose').onclick = function () { $('dlg').close(); };
  $('dlgcopy').onclick = function () {
    var t = $('dlgtext').textContent, b = this;
    function done() {
      b.textContent = 'Copied'; setTimeout(function () { b.textContent = 'Copy'; }, 1500);
    }
    if (navigator.clipboard) navigator.clipboard.writeText(t).then(done, function () {});
    else {
      var r = document.createRange(), s = getSelection();
      r.selectNodeContents($('dlgtext')); s.removeAllRanges(); s.addRange(r);
      document.execCommand('copy'); done();
    }
  };

  // What stands for the review while it is not open.
  var ICONS = {
    review: '<path d="M9 5H7a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-2"/>' +
      '<rect x="9" y="3" width="6" height="4" rx="1"/><path d="m9 14 2 2 4-4"/>',
    loading: '<path d="M21 12a9 9 0 1 1-6.2-8.6"/>',
    failed: '<circle cx="12" cy="12" r="9"/><path d="M12 7v6M12 16.5v.5"/>',
    elsewhere: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>'
  };
  function hero(kind, title, sub) {
    return '<div class="pn-hero ' + kind + '"><div class="pn-icon"><svg viewBox="0 0 24 24" ' +
      'width="30" height="30" fill="none" stroke="currentColor" stroke-width="2" ' +
      'stroke-linecap="round" stroke-linejoin="round">' + ICONS[kind] + '</svg></div><div>' +
      '<h2>' + title + '</h2>' + (sub ? '<p class="pn-sub">' + sub + '</p>' : '') +
      '</div></div>';
  }
  function steps(at) {
    return '<ol class="pn-steps">' + [
      ['Read the logs', 'From the cache, for the jobs read before; a run not read before can ' +
       'take minutes.'],
      ['Triage the failed jobs', 'With the tree and the records, and group the jobs that ' +
       'failed the same way.'],
      ['Review them here', 'The review stays open on this page until you close it.']
    ].map(function (x, i) {
      var now = at === i || (at === 'both' && i < 2);
      return '<li class="' + (at > i ? 'done' : now ? 'now' : '') + '"><span class="pn-n">' +
        (i + 1) + '</span><div><b>' + x[0] + '</b><span>' + x[1] + '</span></div></li>';
    }).join('') + '</ol>';
  }
  function panel(st) {
    var html = '', on = aiOn(st);
    if (st.state === 'closed') {
      html = hero('review', 'Review this run', 'Opening reads the run\'s logs (from the ' +
          'cache, for those read before: it can take minutes for a run not read before), ' +
          'triages its failed jobs with the tree and the records, and keeps the review open ' +
          'here until you close it.') + steps(-1);
      if (st.judge && JUDGE_ON_OPEN)
        html += '<p class="rv-note">Your settings ask the judge (' + esc(st.judge) +
          ') about the groups the tree cannot decide when a review opens, as the terminal ' +
          'does. The review in the browser does not ask it as it opens: those groups stay as ' +
          'the tree and the records found them, until you ask the judge, from the review, ' +
          'about one group or all of them (asking about all says what it costs, and asks ' +
          'first).</p>';
      html += '<div class="pn-go"><button class="btn blue lg" id="openbtn" type="button">' +
        'Open the review</button><span class="pn-chip ' + (on ? 'ai' : 'free') + '">' +
        (on ? 'AI on: its buttons ask first' : 'No AI: opening costs nothing') +
        '</span></div>';
    } else if (st.state === 'loading') {
      html = hero('loading', 'Opening the review...', 'Reading the logs and triaging the ' +
          'failed jobs. This page follows it as it goes.') + steps('both') +
        '<div class="pn-shimmer"></div><pre id="out" class="pn-out"></pre>';
    } else if (st.state === 'failed') {
      html = hero('failed', 'The review could not be opened', esc(st.error)) +
        '<pre class="pn-out">' + esc(st.loading) + '</pre>' +
        '<div class="pn-go"><button class="btn blue" id="openbtn" type="button">Try again' +
        '</button></div>';
    } else if (st.state === 'elsewhere') {
      html = hero('elsewhere', 'This review is open elsewhere', 'It is open ' +
          esc(st.elsewhere) + '.') + '<p>Only one place at a time can work on a run\'s ' +
        'review. Close it there first (leave the terminal review with q, or press Close ' +
        'review in the other page), then try again.</p>' +
        '<div class="pn-go"><button class="btn blue" id="openbtn" type="button">Try again' +
        '</button></div>';
    }
    $('panel').innerHTML = html;
    if (st.state === 'loading') $('out').textContent = st.loading;
    var b = $('openbtn');
    if (b) b.onclick = function () {
      b.disabled = true;
      call('POST', '/open').then(function (s) { S.status = s; poll(0); }, fail);
    };
  }

  // The list of the groups.
  function badge(g) {
    return '<span class="rv-badge" style="background:' + g.colour + '" title="' +
        esc(g.kind_title) + '">' + esc(g.kind_short) + '</span>';
  }
  // The headline of a row, without the record it starts with: the record has its own column.
  function rowHeadline(g) {
    var lead = g.record ? g.record.label + ': ' : '';
    return lead && g.headline.indexOf(lead) === 0 ? g.headline.slice(lead.length) : g.headline;
  }
  function drawRows() {
    var html = '';
    visible().forEach(function (g) {
      html += '<div class="rv-row' + (g.number === S.chosen ? ' sel' : '') +
        (g.agreed ? ' agreed' : '') + '" data-n="' +
        g.number + '"><input type="checkbox" data-agree="' + g.number + '"' +
        (g.agreed ? ' checked' : '') + ' title="Agree with this result">' +
        '<span class="num">' + g.number + '</span>' + badge(g) +
        '<span class="head" title="' + esc(g.headline) + '">' + esc(rowHeadline(g)) + '</span>' +
        '<button type="button" class="jobs" data-unfold="' + g.number + '" title="' +
        (S.open[g.number] ? 'Hide the jobs' : 'Show the jobs, to agree with each one') + '">' +
        (S.open[g.number] ? '\u25be ' : '\u25b8 ') + g.jobs.length + ' job' +
        (g.jobs.length === 1 ? '' : 's') + '</button>' + rowMarks(g, S.status) + (g.record ? '<a href="' + esc(g.record.link) +
          '" target="_blank" rel="noopener" title="' + esc(g.record.title) + '">' +
          esc(g.record.label) + '</a>' : '') + '</div>';
      if (S.open[g.number]) g.jobs.forEach(function (j) {
        html += '<div class="rv-job"><input type="checkbox" data-job="' + esc(j.id) + '"' +
          (j.agreed ? ' checked' : '') + '><span>' + esc(j.id) + '</span><span>' +
          esc(j.status) + '</span><span class="d">' + esc(j.description) + '</span></div>';
      });
    });
    if (!html) html = '<div style="padding:14px;color:var(--muted)">No group here.</div>';
    var rows = $('rows'), top = rows.scrollTop;
    rows.innerHTML = html; rows.scrollTop = top;
    var f = '';
    [['all', 'All'], ['open', 'Not agreed'], ['look', 'To look at']].forEach(function (x) {
      var n = S.groups.filter(function (g) { return wanted(g, x[0]); }).length;
      f += '<button data-f="' + x[0] + '" class="' + (S.filter === x[0] ? 'on' : '') + '">' +
        x[1] + ' <span class="n">' + n + '</span></button>';
    });
    $('filters').innerHTML = f;
  }
  $('filters').onclick = function (e) {
    var f = e.target.dataset.f;
    if (f) { S.filter = f; drawRows(); }
  };
  $('rows').onclick = function (e) {
    var t = e.target;
    if (t.dataset.agree) { tick({group: +t.dataset.agree, on: t.checked}); return; }
    if (t.dataset.job) { tick({job: t.dataset.job, on: t.checked}); return; }
    // The jobs pill shows and hides the group's jobs, each with its own tick, as + and - do.
    var unfold = t.closest('[data-unfold]');
    if (unfold) {
      var n = +unfold.dataset.unfold;
      if (S.open[n]) delete S.open[n]; else S.open[n] = true;
      drawRows(); return;
    }
    if (t.tagName === 'A') return;
    var row = t.closest('.rv-row');
    if (row) { $('cols').classList.remove('over'); choose(+row.dataset.n); }
  };
  function tick(body) {
    call('POST', '/agree', body).then(function (s) { S.status = s; reload(); },
                                      function (e) { fail(e); reload(); });
  }

  // The group chosen.
  function choose(n) {
    S.chosen = n; drawRows(); drawDetail();
    var row = document.querySelector('.rv-row.sel');
    if (row) row.scrollIntoView({block: 'nearest'});
  }
  function drawDetail() {
    var g = group(S.chosen), d = $('detail');
    if (!g) {
      d.innerHTML = '<p style="color:var(--muted)">Choose a group in the list.</p>'; return;
    }
    var on = aiOn(S.status);
    var h = (on ? '<div id="resp"></div>' : '') +
      '<div class="rv-gtitle"><span class="gnum">Group ' + g.number + '</span>' + badge(g) +
      '<span class="gjobs">' + g.jobs.length + ' job' + (g.jobs.length === 1 ? '' : 's') +
      '</span></div><p class="rv-gline">' + link(g.headline) + '</p>' + answerLine(g, false) +
      '<div class="rv-acts"><button class="btn ' + (g.agreed ? '' : 'green') +
      '" id="agree" type="button">' + (g.agreed ? 'Not agreed after all' : 'Agree') +
      '</button><button class="btn" id="answer" type="button" title="Say what this group is (a)">' +
      (g.answer ? 'Change your answer' : 'Answer') + '</button>';
    if (g.suspect)
      h += '<button class="btn" id="notpr" type="button">' +
        (g.agreed ? 'Back to maybe the PR' : 'Not the PR') + '</button>';
    h += '</div>';
    if (on) h += '<div class="rv-airow" id="airow"></div>';
    if (g.suspect)
      h += '<p class="rv-note">' + esc(g.suspect.pr) + ', a PR under test, changes ' +
        esc(g.suspect.path) + ', which these jobs ran. Not the PR says you checked that it ' +
        'did not cause them: they stay ' + esc(g.suspect.placed) + ', and the wiki lists ' +
        esc(g.suspect.pr) + ' as unrelated.</p>';
    h += '<div class="rv-tabs">';
    [['summary', 'Summary'], ['walk', 'Walk-through'], ['tracker', 'Tracker'],
     ['files', 'Files'], ['prs', 'PRs']].forEach(function (t) {
      h += '<button data-tab="' + t[0] + '" class="' + (S.tab === t[0] ? 'on' : '') + '">' +
        t[1] + '</button>';
    });
    d.innerHTML = h + '</div><div id="tabbody"></div>';
    // The walk-through is wide: the list of groups folds to a strip beside it.
    $('cols').classList.toggle('walk', S.tab === 'walk');
    if (S.tab !== 'walk') $('cols').classList.remove('over');
    $('agree').onclick = function () { tick({group: g.number, on: !g.agreed}); };
    $('answer').onclick = function () { openAnswer(g); };
    wireAnswerLine(g);
    if (on) { drawAi(g); drawResponse(g); }
    var np = $('notpr');
    if (np) np.onclick = function () {
      call('POST', '/notpr', {group: g.number, on: !g.agreed})
        .then(function (s) { S.status = s; reload(); }, fail);
    };
    d.querySelectorAll('[data-tab]').forEach(function (b) {
      b.onclick = function () { S.tab = b.dataset.tab; drawDetail(); };
    });
    drawTab(g);
  }
  function drawTab(g) {
    var body = $('tabbody'), key = S.tab + ':' + g.number + ':' + S.history;
    function show(html) { if ($('tabbody') === body) body.innerHTML = html; }
    function now() { return S.chosen === g.number; }
    function get(path, then) {
      show('<p>Reading...</p>');
      fetch(base + path).then(json).then(then, function (e) {
        show('<p>' + esc(e.message) + '</p>');
      });
    }
    if (S.tab === 'summary') {
      var draw = function (text) {
        show('<label style="display:block;margin-bottom:6px"><input type="checkbox" id="hist"' +
             (S.history ? ' checked' : '') + '> History: what the agents said before</label>' +
             '<pre>' + link(text) + '</pre>');
        $('hist').onchange = function () { S.history = this.checked; drawTab(g); };
      };
      if (S.text[key] != null) return draw(S.text[key]);
      get('/group/' + g.number + (S.history ? '?history=1' : ''), function (found) {
        S.text[key] = found.text;
        if (now() && S.tab === 'summary') draw(found.text);
      });
    } else if (S.tab === 'walk') {
      if (W.n !== g.number || W.stale) startWalk(g.number, null);
      body.innerHTML = '';
      body.appendChild(W.el);
      W.restoring = true;
      q('.wk-steps').scrollTop = W.tops.steps;
      q('.wk-lines').scrollTop = W.tops.lines;
      if (W.doc && W.doc.center != null) centerOn(W.doc.center);
      setTimeout(function () { W.restoring = false; }, 100);
    } else if (S.tab === 'tracker') {
      trackerTab(g, body);
    } else if (S.tab === 'files') {
      get('/files/' + g.number, function (f) {
        if (!now() || S.tab !== 'files') return;
        show('<p class="rv-note" style="margin-top:0">Job ' + esc(f.job) +
          ', in the archive:</p><pre>' + (f.files.length ? f.files.map(function (x) {
            return '<a href="' + esc(x.url) + '" target="_blank" rel="noopener">' +
              esc(x.path) + '</a>  ' + esc(x.size);
          }).join('\n') : esc(f.text)) + '</pre>');
      });
    } else {
      get('/prs', function (p) {
        if (now() && S.tab === 'prs') show('<pre>' + link(p.text) + '</pre>');
      });
    }
  }

  // What a person said the group is: a line, with Clear (which asks first).
  function linkLabel(l) {
    var n = String(l.short || '').replace('#', '');
    return l.kind === 'tracker' ? 'TR ' + n : l.kind === 'pr' ? 'PR ' + n : l.short;
  }
  function answerLine(g, asking) {
    var a = g.answer;
    if (!a) return '';
    var links = a.links.map(function (l) { return anchor(l.url, linkLabel(l)); }).join(', ');
    var who = [a.by, a.when].filter(Boolean).map(esc).join(', ');
    return '<div class="rv-ans" id="ansline">Your answer: <b>' + esc(a.what_title) + '</b>' +
      (links ? ', ' + links : '') + (who ? ' <span class="by">(by ' + who + ')</span>' : '') +
      (asking ? ' Remove it? <button class="btn sm danger" id="ansyes" type="button">Remove' +
                '</button><button class="btn sm" id="ansno" type="button">Keep</button>' :
                '<button class="btn sm" id="ansclear" type="button">Clear</button>') +
      (a.note ? '<div class="rv-note">' + esc(a.note) + '</div>' : '') + '</div>';
  }
  function wireAnswerLine(g) {
    var clear = $('ansclear'), line = $('ansline');
    if (clear) clear.onclick = function () {
      line.outerHTML = answerLine(g, true); wireAnswerLine(g);
    };
    if ($('ansno')) $('ansno').onclick = function () {
      line.outerHTML = answerLine(g, false); wireAnswerLine(g);
    };
    if ($('ansyes')) $('ansyes').onclick = function () {
      this.disabled = true;
      call('POST', '/answer', {group: g.number, clear: true}).then(function (d) {
        flash(d.done.join(' ')); reload();
      }, function (e) { fail(e); reload(); });
    };
  }

  // The answer: a dialog where a person says what the group is. What it would do is asked
  // of the host as they choose and type, and shown before they confirm.
  var A = {n: null, what: '', seq: 0, timer: null, plan: null};
  var HINTS = {known: 'Its tracker issue, PR or mailing list thread: at least one.',
               'new': 'If you opened a tracker issue or a thread for it, its link.',
               regression: 'The PR that caused it (needed), and any tracker issue or thread.'};
  function stored() {
    try { return localStorage.getItem('qa_triage.by') || ''; } catch (e) { return ''; }
  }
  function answerSaid() {
    return {what: A.what, note: $('ansnote').value, by: $('ansby').value,
            links: $('anslinks').value.split('\n').map(function (u) { return u.trim(); })
              .filter(Boolean)};
  }
  function chooseWhat(what) {
    A.what = what;
    document.querySelectorAll('.an-choice').forEach(function (c) {
      c.classList.toggle('on', c.dataset.what === what);
    });
    $('anshint').textContent = HINTS[what] || '';
  }
  function openAnswer(g) {
    if (!g || $('dlg').open || $('ans').open) return;
    var a = g.answer || {};
    A.n = g.number; A.plan = null;
    $('anstitle').textContent = 'What is group ' + g.number + '?';
    $('anshead').innerHTML = link(g.headline);
    $('anschoices').innerHTML = CHOICES.map(function (c) {
      return '<label class="an-choice ' + esc(c.key) + '" data-what="' + esc(c.key) + '">' +
        c.icon + '<div><b>' + esc(c.words) + '</b><span>' + esc(c.about) + '</span></div></label>';
    }).join('');
    $('anslinks').value = (a.links || []).map(function (l) { return l.url; }).join('\n');
    $('ansnote').value = a.note || '';
    $('ansby').value = a.by || stored();
    $('anstick').checked = $('ansdoubttick').checked = false;
    chooseWhat(a.what || '');
    $('ans').showModal();
    askPlan(0);
  }
  function askPlan(delay) {
    clearTimeout(A.timer);
    A.plan = null; drawPlan();
    A.timer = setTimeout(function () {
      var s = answerSaid(), seq = ++A.seq, p = new URLSearchParams();
      p.set('what', s.what); p.set('note', s.note); p.set('by', s.by);
      s.links.forEach(function (u) { p.append('links', u); });
      fetch(base + '/answer/' + A.n + '?' + p.toString()).then(json).then(function (plan) {
        if (seq === A.seq && $('ans').open) { A.plan = plan; drawPlan(); }
      }, function (e) {
        if (seq === A.seq && $('ans').open) { A.plan = {wrong: [e.message], does: []}; drawPlan(); }
      });
    }, delay == null ? 300 : delay);
  }
  function drawPlan() {
    var p = A.plan, wrong = $('answrong'), does = $('ansdoes'), tr = $('anstrack');
    var dt = $('ansdoubt');
    function item(text) {
      var li = document.createElement('li'); li.textContent = text; does.appendChild(li);
    }
    does.innerHTML = ''; wrong.style.display = tr.style.display = dt.style.display = 'none';
    $('ansok').disabled = true;
    if (!p) { item('Working out what it does...'); return; }
    if (p.wrong.length) {
      wrong.textContent = ''; wrong.style.display = 'block';
      p.wrong.forEach(function (w) {
        var d = document.createElement('div'); d.textContent = w; wrong.appendChild(d);
      });
      return;
    }
    p.does.forEach(item);
    if (p.track) {
      tr.style.display = 'block';
      $('anstracktext').textContent = 'Also keep a record for TR ' + p.track.issue +
        ' now (no AI), of kind';
      var kinds = $('anskind');
      if (kinds.options.length !== p.track.kinds.length) {
        kinds.innerHTML = p.track.kinds.map(function (k) {
          return '<option>' + esc(k) + '</option>';
        }).join('');
      }
      if ($('anstick').checked) p.track.does.forEach(item);
    }
    // The analyst can be asked to place it, where the tree explains nothing: it costs AI.
    if (p.doubt && aiOn(S.status)) {
      dt.style.display = 'block';
      $('ansdoubttext').textContent = 'Also ask the analyst to place it ' +
        (p.doubt.issue === 'new' ? 'as new' : 'in TR ' + p.doubt.issue) + ' (costs AI: ' +
        p.doubt.asks + ')';
      if ($('ansdoubttick').checked) p.doubt.does.forEach(item);
    }
    if (p.later) item(p.later);
    $('ansok').disabled = false;
  }
  $('anschoices').onclick = function (e) {
    var c = e.target.closest('.an-choice');
    if (c) { chooseWhat(c.dataset.what); askPlan(); }
  };
  ['anslinks', 'ansnote', 'ansby'].forEach(function (id) {
    $(id).oninput = function () { askPlan(); };
  });
  // A record kept now, or the analyst asked to place it: not both.
  $('anstick').onchange = function () {
    if (this.checked) $('ansdoubttick').checked = false;
    drawPlan();
  };
  $('ansdoubttick').onchange = function () {
    if (this.checked) $('anstick').checked = false;
    drawPlan();
  };
  $('anscancel').onclick = function () { $('ans').close(); };
  $('ans').onclose = function () { clearTimeout(A.timer); A.seq++; };
  $('ansok').onclick = function () {
    var s = answerSaid(), p = A.plan, b = this;
    if (!p || p.wrong.length) return;
    try { localStorage.setItem('qa_triage.by', s.by.trim()); } catch (e) { /* not kept */ }
    b.disabled = true;
    call('POST', '/answer', {group: A.n, what: s.what, links: s.links, note: s.note, by: s.by,
                             track: p.track && $('anstick').checked ? $('anskind').value : null,
                             doubt: !!(p.doubt && aiOn(S.status) && $('ansdoubttick').checked)})
      .then(function (d) {
        $('ans').close(); flash(d.done.join(' ')); poll(0); reload();
      }, function (e) {
        A.plan = {wrong: [e.message], does: []}; drawPlan(); reload();
      });
  };

  // The AI's part of the page: the judge and the analyst, as the terminal's AI keys ask them.
  // All of it is for a review that has a judge or an analyst (aiOn), and says or draws
  // nothing for one that has not. What it draws comes from the host: the agents' words are
  // the models' and the logs', so it is all escaped (esc, link).
  var AI_OFF = 'AI is off: set a judge or an analyst with qa_triage setup';
  function aiOn(st) { return !!(st && (st.judge || st.analyst)); }
  function aiBtn(id, text, title, off) {
    return '<button class="btn sm" id="' + id + '" type="button" title="' + esc(title) + '"' +
      (off ? ' disabled' : '') + '>' + esc(text) + '</button>';
  }
  // The row of AI actions under a group's own, as HTML ('' without AI). A first judge's call
  // is made on the click, as the terminal's is (it costs little); the others ask first.
  function aiRow(g, st) {
    if (!aiOn(st) || !g) return '';
    var busy = (st.ai_groups || {})[g.number], a = g.answered || {};
    var h = '<span class="tag" title="These ask an AI agent, which costs">AI</span>';
    if (st.judge) {
      if (a.judge) h += aiBtn('aishowjudge', 'Show the judge\'s answer',
                              'What the judge said before: it costs nothing to read', false) +
        aiBtn('aijudgeagain', 'Judge again (J)', 'Asks the judge again: this costs AI; you are ' +
              'asked first', !!busy);
      else h += aiBtn('aijudge', 'Judge (j)', 'Asks the judge about this group: this costs AI ' +
                      '(a judge call costs little)', !!busy);
    }
    if (st.analyst) {
      if (a.analyst) h += aiBtn('aishowlearn', 'Show what the analyst learned',
                                'What it learned before: it costs nothing to read', false) +
        aiBtn('ailearnagain', 'Learn again (L)', 'Asks the analyst again: this costs AI; ' +
              'you are asked first', !!busy);
      else h += aiBtn('ailearn', 'Learn (l)', 'Asks the analyst to learn from this group, ' +
                      'to place it or teach the tree to explain it: this costs AI; you are ' +
                      'asked first', !!busy);
      h += aiBtn('aidoubt', 'Doubt (d)', g.response ?
                 'Its response to your doubt waits above: accept or dismiss it first' :
                 'Tell the analyst you doubt the result, and why: this costs AI; you are ' +
                 'asked first', !!busy || !!g.response);
    }
    h += '<span class="rv-note">AI can make mistakes: check it.</span>';
    if (busy) h += '<span class="busy">' + (busy === 'waiting' ? 'Waiting for its turn' :
                                            'Being asked now') + ': see the bar below.</span>';
    if (st.analyst) h += '<span class="rv-note" style="flex:1 0 100%">To talk with the ' +
      'analyst about it, use the terminal (t).</span>';
    return h;
  }
  // The small marks on a group's row in the list: the judge or the analyst answered it,
  // a response to a doubt waits, it is being asked ('' without AI).
  function rowMarks(g, st) {
    if (!aiOn(st) || !g) return '';
    var a = g.answered || {}, busy = (st.ai_groups || {})[g.number], h = '';
    if (a.judge) h += '<span class="rv-mark" title="The judge answered about this group">' +
      'J</span>';
    if (a.analyst) h += '<span class="rv-mark" title="The analyst learned from this group">' +
      'L</span>';
    if (g.response) h += '<span class="rv-mark wait" title="The analyst\'s response to your ' +
      'doubt waits for you">response</span>';
    if (busy) h += '<span class="rv-mark wait" title="An AI action is ' + esc(busy) +
      ' for this group">' + (busy === 'waiting' ? 'waiting' : 'asking') + '</span>';
    return h;
  }
  // The AI line of the header, {text, title, spent}.
  function aiLine(st) {
    if (!aiOn(st)) return {text: 'AI off: set a judge or an analyst with qa_triage setup',
                           title: AI_OFF, spent: ''};
    var ai = [st.judge ? 'judge ' + st.judge : '', st.analyst ? 'analyst ' + st.analyst : '']
      .filter(Boolean).join(', ');
    return {text: 'AI: ' + ai, spent: st.spent || '',
            title: 'The review\'s agents. Each action says what it costs, and asks first.' +
              (st.spent ? ' ' + st.spent : '')};
  }
  // The texts of the header's two AI buttons: '' for one that is not drawn.
  function aiButtons(st) {
    return {judgeAll: aiOn(st) && st.judge && st.unjudged > 0 ?
              'Judge all (' + st.unjudged + ')' : '',
            changes: aiOn(st) && st.changes > 0 ? 'Changes to approve (' + st.changes + ')' : ''};
  }
  // The keys under the page, with the AI's where there is AI: the terminal's j moves nothing.
  function keysText(st) {
    var on = aiOn(st);
    return 'Keys: ' + (on ? 'up/down move' : 'up/down or j/k move') + ', space agrees, enter ' +
      'shows the summary, + and - (or the jobs button on its row) show and hide a group\'s ' +
      'jobs, to agree with each, ? shows all the jobs, a ' +
      'answers (says what the group is), T shows the Tracker tab, W is done with the run ' +
      '(the updates to post).' +
      (on ? ' AI: ' + (st.judge ? 'j judges, J judges again, u judges all, ' : '') +
        (st.analyst ? 'l learns, L learns again, d doubts, ' : '') + 'A shows the changes to ' +
        'approve.' : '') + ' In the Walk-through, ? lists its keys.';
  }
  // What an AI key does, for the group g: {ask: the action}, {approvals: true}, {say: words}
  // for a key that cannot act, or null for a key that is not an AI's. Without AI the keys
  // only say so, except j, which moves down the list there as it did.
  function aiKey(k, st, g) {
    var what = {j: 'judge', J: 'judge-again', l: 'learn', L: 'learn-again', d: 'doubt',
                u: 'judge-all'}[k];
    if (!what && k !== 'A') return null;
    if (!aiOn(st)) return k === 'j' ? null : {say: AI_OFF};
    if (k === 'A') return {approvals: true};
    if (what.indexOf('judge') === 0 && !st.judge)
      return {say: 'No judge is set: set one with qa_triage setup'};
    if (what.indexOf('judge') !== 0 && !st.analyst)
      return {say: 'No analyst is set: set one with qa_triage setup'};
    if (what !== 'judge-all' && !g) return {say: 'Choose a group first.'};
    return {ask: what};
  }
  // The analyst's response to a doubt, from the host ({lines, can}), as HTML.
  function responseHtml(r) {
    var can = r.can || [], h = '<div class="rv-resp"><b>The analyst\'s response to your doubt' +
      '</b><pre>' + link((r.lines || []).join('\n')) + '</pre><div class="rv-acts">';
    if (can.indexOf('accept') >= 0)
      h += '<button class="btn green" id="raccept" type="button" title="Keeps its answer and ' +
        'any change it made; the change is checked again and pushed to the shared library">' +
        'Accept</button>';
    if (can.indexOf('dismiss') >= 0)
      h += '<button class="btn danger" id="rdismiss" type="button" title="Keeps nothing it ' +
        'made">Dismiss</button>';
    h += '<button class="btn" id="rwhole" type="button">Show all</button></div>';
    if (can.indexOf('accept') >= 0)
      h += '<div class="rv-note">Accept keeps its answer and any change it made: the change is ' +
        'checked again and pushed to the shared library.</div>';
    return h + '<div class="rv-note">Dismiss keeps nothing it made. To discuss it with the ' +
      'analyst, use the terminal (qa_triage review, d on the group).</div></div>';
  }
  // The changes the analyst made that wait for approval ([{id, n, job, group, lines, why}],
  // from the host), as HTML: each with Approve, Reject and a way to see it whole.
  function approvalsHtml(list) {
    if (!list.length) return '<p class="ap-note">No change waits for approval.</p>';
    return list.map(function (c) {
      return '<div class="ap-item" data-id="' + esc(c.id) + '"><b>' + esc(c.n) + '. Job ' +
        esc(c.job) + '</b>' + (c.group ? ' (group ' + esc(c.group) + ')' : '') + '<pre>' +
        link((c.lines || []).join('\n')) + '</pre><div class="ap-note">' + esc(c.why) +
        '</div><div class="rv-acts"><button class="btn sm green" data-do="approve" ' +
        'type="button" title="Checks it again and pushes it to the shared library">Approve' +
        '</button><button class="btn sm danger" data-do="reject" type="button" title="Sets ' +
        'it aside: the library is left as it is">Reject</button><button class="btn sm" ' +
        'data-do="see" type="button">See the change</button></div><pre class="ap-whole" ' +
        'style="display:none"></pre></div>';
    }).join('');
  }
  // End of the AI's part that draws.

  // The Finish panel: what the terminal's W goes through, a step at a time (from the host's
  // finish). Each step says what it would do and shows whole what it would post, where
  // anyone can read it; it posts only on a click of the button beside that text. All of it is
  // the logs' and the agents' words, so it is escaped (esc, link, anchor), and what a person
  // may edit is set as a value, never as HTML.
  var FIN_ORDER = ['look', 'waiting', 'unpushed', 'tracker', 'github', 'sightings', 'wiki',
                   'approvals', 'qa'];
  function plural(n, word) { return n + ' ' + word + (n === 1 ? '' : 's'); }
  // Finish waits, as the terminal's W does, until every group is agreed with: what to say
  // while some are not, the first of them chosen; null once all are.
  function finUnagreed(groups) {
    var left = (groups || []).filter(function (g) { return !g.agreed; });
    if (!left.length) return null;
    return {first: left[0].number,
            say: 'You have not agreed with ' + plural(left.length, 'group') + ' yet. Tick ' +
                 'the one chosen, group ' + left[0].number + ', the first. Finish wraps the ' +
                 'run up once you have agreed with every group.'};
  }
  function joined(list) { return (list || []).join('\n'); }
  // The steps down the left, in W's order: those the host gives, and those seen before that it
  // does not give now (done): [{key, title, state: todo, done or skipped}]. passed says what
  // a person did with a step: done or skipped.
  function finList(steps, seen, passed) {
    var now = {}, all = {};
    steps.forEach(function (s) { now[s.key] = s; all[s.key] = s.title; });
    seen.forEach(function (s) { if (!(s.key in all)) all[s.key] = s.title; });
    return FIN_ORDER.filter(function (k) { return k in all; }).map(function (k) {
      var state = passed[k] || (k in now ? 'todo' : 'done');
      return {key: k, title: all[k], state: state};
    });
  }
  // The index of the group at in groups: it, or else the first after it, or the first.
  function finIndex(groups, at) {
    var i = groups.findIndex(function (g) { return g.number === at; });
    if (i >= 0) return i;
    i = groups.findIndex(function (g) { return g.number > at; });
    return i >= 0 ? i : 0;
  }
  // The body of a POST of a post: the text exactly as given.
  function finPostBody(d, subject, text, kind) {
    return {group: d.number, way: d.way, number: d.n == null ? null : d.n,
            subject: d.way === 'issue' ? subject : null, text: text,
            kind: d.way === 'issue' ? (kind || null) : null};
  }
  // What a person can copy to do a post by hand: a new issue's subject, then its text.
  function finCopy(d) { return (d.subject != null ? d.subject + '\n\n' : '') + d.text; }
  // What an action said when it ended, as HTML.
  function finSaid(l) {
    if (!l) return '';
    if (l.waiting) return '<div class="fin-said"><b>Working on it: see the bar below.</b></div>';
    return '<div class="fin-said"><b>' + esc(l.title) + ': ' +
      (l.error ? 'failed: ' + esc(l.error) : 'done') + '</b><pre>' + link(l.output || '') +
      '</pre></div>';
  }
  function finBtn(act, text, more, cls) {
    return '<button class="btn sm ' + (cls || '') + '" type="button" data-act="' + act + '"' +
      (more || '') + '>' + esc(text) + '</button>';
  }
  var FIN_KINDS = ['product', 'test', 'infra'];
  // The draft of the way chosen, as HTML (d from the host's draft; can: whether the key it
  // needs is set; kind: what needs fixing, for a new issue; waiting: a post is on its way).
  // The subject and the text are filled in by finFill, as values.
  function finDraftHtml(d, can, kind, waiting) {
    if (!d) return '<p class="rv-note">Reading the draft...</p>';
    if (d.need === 'pr') {
      return '<p><b>Comment on which PR under test?</b></p>' + (d.choices.length ? d.choices.map(
        function (c) {
          return '<div>' + finBtn('needn', '#' + c.number, ' data-n="' + esc(c.number) + '"') +
            ' ' + esc(c.how) + '</div>';
        }).join('') : '<p class="rv-note">No PR under test is known.</p>');
    }
    if (d.need) {
      return '<p><b>The number of the tracker issue:</b> <input id="finnum" size="8"> ' +
        finBtn('needn', 'Show the draft') + '</p>';
    }
    var h = '';
    if (!can) {
      h = '<p><b>Do it by hand.</b> ' + (d.way === 'pr' ? 'Posting to GitHub needs gh signed ' +
        'in, or a token, and you have neither.' : 'Posting to ' + SITE.tracker +
        ' needs your API key, and none is set.') + ' Copy the text, open the page, and post it there.</p>' +
        (d.subject != null ? '<p>Subject: <b>' + esc(d.subject) + '</b></p>' : '') +
        '<pre>' + esc(d.text) + '</pre><div class="rv-acts">' +
        finBtn('copy', 'Copy', ' data-what="draft"') + ' ' + anchor(d.url, 'Open the page') +
        (d.way === 'issue' ? ' ' + finBtn('record', 'Keep a record for the issue you filed') :
                             '') +
        '</div>';
      return h;
    }
    h = d.way === 'issue' ?
      '<p><b>Open the tracker\'s new-issue form, filled in with this?</b> It is for ' +
        esc(d.where) + '. You create the issue there: nothing is made until you press ' +
        'Create, and you need only be ' +
        'signed in on the tracker. If the description is too long for a link, the form has ' +
        'its first part and the whole of it is copied for you to paste.</p>' :
      '<p><b>Post this to ' + esc(d.where) + '? Anyone can read it.</b></p>';
    if (d.subject != null) h += '<div class="an-q">Subject</div><input id="fsub" class="sub">';
    h += '<div class="an-q">Text</div><textarea id="ftext" rows="18"></textarea>';
    return h + '<div class="rv-acts" style="margin-top:8px">' +
      finBtn('post', d.way === 'issue' ? 'Open the new-issue form' : 'Post it',
             ' id="fpost"' + (waiting ? ' disabled' : ''), 'green') +
      // Once the person has created the issue there, its record is kept from here too.
      (d.way === 'issue' ? ' ' + finBtn('record', 'Keep a record for the issue you filed') :
                           '') + '</div>';
  }
  // Put the draft's subject and text into their inputs, as they are.
  function finFill(d, sub, txt) {
    if (sub && d.subject != null) sub.value = d.subject;
    if (txt) txt.value = d.text;
  }
  // The group of a tracker or GitHub step shown, as HTML: its place in the step, its
  // headline, its ways to choose from, and the draft of the one chosen.
  function finGroupHtml(step, ui) {
    var gs = step.groups, i = finIndex(gs, ui.at), g = gs[i];
    var w = Math.min(ui.way == null ? Math.max(0, g.ways.findIndex(function (x) {
      return x.recommended;
    })) : ui.way, g.ways.length - 1);
    var last = i === gs.length - 1;
    return '<p class="rv-note">Group ' + (i + 1) + ' of ' + gs.length + '</p><p><b>Group ' +
      esc(g.number) + ':</b> ' + link(g.headline) + '</p><div id="finways">' +
      g.ways.map(function (x, j) {
        return '<label class="fin-way"><input type="radio" name="finway" value="' + j + '"' +
          (j === w ? ' checked' : '') + '> ' + link(x.says) +
          (x.recommended ? ' (recommended)' : '') +
          (x.posted ? ' (posted ' + esc(x.posted) + ')' : '') +
          (x.opened ? ' (link opened ' + esc(x.opened) + ')' : '') + '</label>';
      }).join('') + '</div><div id="findraft">' + finDraftHtml(ui.draft, ui.can, ui.kind,
                                                                  ui.waiting) + '</div>' +
      '<div class="rv-acts" style="margin-top:10px">' +
      finBtn('nextgroup', last ? 'Next step' : 'Next group') + '</div>';
  }
  // A step's own part, as HTML. ui: {at, way, draft, can, kind, drop, waiting}.
  function finStepHtml(step, ui) {
    var k = step.key, h = '';
    var body = (step.body || []).map(function (b) { return '<p>' + link(b) + '</p>'; }).join('');
    if (k === 'look') {
      return '<ul>' + step.groups.map(function (g) {
        return '<li><a href="#" data-act="goto" data-group="' + esc(g.number) + '">Group ' +
          esc(g.number) + '</a>: ' + link(g.headline) + '</li>';
      }).join('') + '</ul>' + finBtn('continue', step.about, '', 'green');
    }
    if (k === 'waiting') {
      return '<ul>' + step.body.map(function (b) { return '<li>' + link(b) + '</li>'; })
        .join('') + '</ul>' + finBtn('approvals', 'Review them now', '', 'green');
    }
    if (k === 'unpushed') {
      var drops = step.commits.filter(function (c) { return ui.drop[c.id]; }).length;
      var keep = step.commits.length - drops;
      h = body + step.commits.map(function (c) {
        return '<div class="fin-commit"><pre>' + link(joined(c.lines)) + '</pre><label>' +
          '<input type="radio" name="push-' + esc(c.id) + '" data-id="' + esc(c.id) +
          '" value="push"' + (ui.drop[c.id] ? '' : ' checked') + '> Push</label> <label>' +
          '<input type="radio" name="push-' + esc(c.id) + '" data-id="' + esc(c.id) +
          '" value="drop"' + (ui.drop[c.id] ? ' checked' : '') + '> Drop</label></div>';
      }).join('');
      return h + '<p class="rv-note">Pushing shares them with everyone. Dropped changes are ' +
        'not pushed, but their commits are kept so you can inspect them.</p>' +
        finBtn('push', keep ? 'Push ' + keep + (drops ? ', drop ' + drops : '') :
                              'Drop ' + drops, ui.waiting ? ' disabled' : '', 'green');
    }
    if (k === 'tracker' || k === 'github') return finGroupHtml(step, ui);
    if (k === 'sightings') {
      h = step.items.map(function (x) {
        return '<div class="fin-item"><b>Tracker issue ' + anchor(x.url, x.issue) + '</b> (' +
          (x.groups.length === 1 ? 'group ' : 'groups ') + esc(x.groups.join(', ')) + ', ' +
          plural(x.jobs, 'job') + ')<pre>' + esc(x.text) + '</pre></div>';
      }).join('');
      if (step.already) h += '<p class="rv-note">' + step.already + ' already posted: not ' +
        'posted again.</p>';
      step.left_out.forEach(function (x) {
        h += '<p class="rv-note">Left out: #' + esc(x.issue) + ', ' + esc(x.why) + '.</p>';
      });
      if (step.can_post) {
        return h + '<div class="rv-acts">' + finBtn('sightings', 'Post them', ui.waiting ?
          ' disabled' : '', 'green') + '</div><p class="rv-note">Anyone can read them.</p>';
      }
      return h + '<p><b>Do it by hand.</b> Posting to ' + SITE.tracker + ' needs your API key, ' +
        'and none is set. Paste each issue\'s lines as a comment on it.</p><div class="rv-acts">' +
        finBtn('copy', 'Copy all', ' data-what="sightings"') + '</div>';
    }
    if (k === 'wiki') {
      return body + '<pre>' + esc(step.section) + '</pre><div class="rv-acts">' +
        finBtn('copy', 'Copy', ' data-what="section"') + ' ' + anchor(step.url, 'The wiki page ' +
        step.page) + ' ' + finBtn('continue', 'Done: I pasted it', '', 'green') + '</div>';
    }
    if (k === 'approvals') {
      h = '<p>The comment: <b>' + esc(step.comment) + '</b></p><table class="fin-rows">' +
        step.rows.map(function (r) {
          return '<tr><td>' + anchor(r.url, '#' + r.number) + '</td><td>' + (r.posted ?
            'posted before (' + esc(r.posted) + ')' : r.ok ? 'approve' : 'leave out') +
            '</td><td>' + link(r.why) + '</td></tr>';
        }).join('') + '</table>' + body;
      if (step.can_post) {
        return h + '<div class="rv-acts">' + finBtn('approvalspost', 'Post it on ' +
          plural(step.todo.length, 'PR'), ui.waiting ? ' disabled' : '', 'green') + '</div>' +
          '<p class="rv-note">Anyone can read it.</p>';
      }
      return h + '<p><b>Do it by hand.</b> Posting to GitHub needs gh signed in, or a token. ' +
        'Post the comment on each of these PRs: ' + step.todo.map(function (n) {
          return anchor(SITE.pulls + n, '#' + n);
        }).join(' ') + '</p><div class="rv-acts">' +
        finBtn('copy', 'Copy', ' data-what="approvals"') + '</div>';
    }
    if (k === 'qa') {
      h = '<p>' + anchor(step.url, 'Tracker issue ' + step.issue) + '</p><p>The comment: <b>' +
        esc(step.comment) + '</b></p><p>Its status: ' + esc(step.status) + '<br>Assigned back ' +
        'to: ' + esc(step.assigned) + '</p>' + body;
      if (step.can_post) {
        return h + '<div class="rv-acts">' + finBtn('qa', 'Approve it', ' data-how="approve"' +
          (ui.waiting ? ' disabled' : ''), 'green') + ' ' + finBtn('qa', 'Comment only',
          ' data-how="comment"' + (ui.waiting ? ' disabled' : '')) + '</div><p class="rv-note">' +
          'Approve it: the comment, the status set to QA Approved, and assigned back to ' +
          esc(step.assigned) + '. Anyone can read it.</p>';
      }
      return h + '<p><b>Do it by hand.</b> Posting to ' + SITE.tracker + ' needs your API key, ' +
        'and none is set. Post it as a comment, set its status to QA Approved, and assign it ' +
        'to ' + esc(step.assigned) + '.</p><div class="rv-acts">' + finBtn('copy', 'Copy',
        ' data-what="qa"') + '</div>';
    }
    return body;
  }
  // The text that Copy copies for a step's what.
  function finCopyText(step, what, draft) {
    if (what === 'draft') return finCopy(draft);
    if (what === 'section') return step.section;
    if (what === 'sightings') {
      return step.items.map(function (x) { return x.url + '\n' + x.text + '\n'; }).join('\n');
    }
    return step.comment;
  }
  // End of the Finish panel's part that draws.

  // The AI's actions: each is a POST made by a click on a button that names it, or on a
  // dialog that says what it costs and is confirmed. Nothing here asks an agent otherwise.
  var Q = {what: null, plan: null, g: null};
  function anyDialog() {
    return $('dlg').open || $('ans').open || $('aiq').open || $('apr').open;
  }
  // Show what an agent said about the group before, from the Summary's history.
  function showHistory(g) {
    S.history = true; S.tab = 'summary'; drawDetail();
  }
  // Ask for the AI action what on the group g (null for judge all): the first judge's call is
  // made at once; the others ask in a dialog first, saying what it costs.
  function aiAct(what, g) {
    var a = (g && g.answered) || {};
    if (!aiOn(S.status) || anyDialog()) return;
    if (what === 'judge' && a.judge) {
      showHistory(g); flash('The judge answered before: its answer is in the History. ' +
                            'Press J to ask again (costs AI).'); return;
    }
    if (what === 'learn' && a.analyst) {
      showHistory(g); flash('The analyst learned from it before: what it learned is in the ' +
                            'History. Press L to ask again (costs AI).'); return;
    }
    if (what === 'doubt' && g.response) {
      flash('The analyst\'s response to your doubt waits, above: accept or dismiss it first.');
      return;
    }
    if (what === 'judge-all' && !S.status.unjudged) {
      flash('Every group has been judged.'); return;
    }
    if (what === 'judge') { aiPost({what: 'judge', group: g.number}, 'The judge on group ' +
                                   g.number); return; }
    call('GET', '/ai/' + (g ? g.number : 0) + '?what=' + what).then(function (plan) {
      Q = {what: what, plan: plan, g: g};
      var doubt = what === 'doubt';
      $('aiqtitle').textContent = plan.title;
      $('aiqtext').textContent = doubt ? 'Ask the analyst about group ' + g.number + '? ' +
        plan.cost + '\nThis costs AI.' + Object.keys(plan.settled || {}).map(function (j) {
          return '\n\n' + plan.settled[j]; }).join('') : plan.asks;
      $('aiqdoubt').style.display = doubt ? 'block' : 'none';
      $('aiqwrong').style.display = 'none';
      if (doubt) {
        $('aiqjob').innerHTML = plan.jobs.map(function (j) {
          return '<option value="' + esc(j) + '">' + esc(j) + '</option>';
        }).join('');
        $('aiqwhy').value = ''; $('aiqsays').value = '';
      }
      $('aiqok').disabled = false;
      $('aiq').showModal();
      if (doubt) $('aiqwhy').focus();
    }, function (e) { flash(e.message); });
  }
  // Make an AI action's request; the bar below says how it goes.
  function aiPost(body, what, then) {
    call('POST', '/ai', body).then(function (s) {
      S.status = s; flash(what + ': see the bar below.'); poll(0);
      if (then) then();
    }, function (e) { flash(e.message); if (then) then(e); });
  }
  $('aiqcancel').onclick = function () { $('aiq').close(); };
  $('aiqok').onclick = function () {
    var body = {what: Q.what, group: Q.g ? Q.g.number : null}, b = this;
    if (Q.what === 'doubt') {
      var why = $('aiqwhy').value.trim();
      if (!why) {
        $('aiqwrong').textContent = 'Say why you doubt the result.';
        $('aiqwrong').style.display = 'block'; return;
      }
      body.doubt = {why: why, says: $('aiqsays').value.trim(), job: $('aiqjob').value};
    }
    b.disabled = true;
    aiPost(body, Q.plan.title, function (e) {
      if (!e) { $('aiq').close(); return; }
      $('aiqwrong').textContent = e.message; $('aiqwrong').style.display = 'block';
      b.disabled = false;
    });
  };
  // The group's row of AI actions, and the response to a doubt that waits.
  function drawAi(g) {
    var row = $('airow');
    if (!row) return;
    row.innerHTML = aiRow(g, S.status);
    var go = {aijudge: 'judge', aijudgeagain: 'judge-again', ailearn: 'learn',
              ailearnagain: 'learn-again', aidoubt: 'doubt'};
    Object.keys(go).forEach(function (id) {
      if ($(id)) $(id).onclick = function () { aiAct(go[id], g); };
    });
    if ($('aishowjudge')) $('aishowjudge').onclick = function () { showHistory(g); };
    if ($('aishowlearn')) $('aishowlearn').onclick = function () { showHistory(g); };
  }
  function drawResponse(g) {
    var box = $('resp');
    if (!box) return;
    box.innerHTML = '';
    if (!aiOn(S.status) || !g.response) return;
    var job = g.jobs[0].id;
    fetch(base + '/response/' + enc(job)).then(json).then(function (r) {
      if (S.chosen !== g.number || $('resp') !== box) return;
      box.innerHTML = responseHtml(r);
      if ($('raccept')) $('raccept').onclick = function () {
        this.disabled = true;
        call('POST', '/accept', {job: job}).then(function (s) {
          S.status = s; flash('Accepting the analyst\'s response: see the bar below.'); poll(0);
        }, function (e) { fail(e); drawResponse(g); });
      };
      if ($('rdismiss')) $('rdismiss').onclick = function () {
        if (!confirm('Dismiss the analyst\'s response? Nothing it made is kept.')) return;
        call('POST', '/dismiss', {job: job}).then(function (d) {
          flash(d.said); reload();
        }, function (e) { fail(e); reload(); });
      };
      $('rwhole').onclick = function () {
        fetch(base + '/response/' + enc(job) + '?whole=1').then(json).then(function (w) {
          dialog('The analyst\'s response to your doubt, whole', w.whole);
        }, fail);
      };
    }, function (e) { if ($('resp') === box) box.textContent = e.message; });
  }
  // The changes that wait for approval, in a dialog.
  var P = {list: []};
  function drawApprovals(list) {
    P.list = list;
    $('aprlist').innerHTML = approvalsHtml(list);
    $('aprall').style.display = list.length > 1 ? '' : 'none';
  }
  function openApprovals() {
    if (!aiOn(S.status) || anyDialog()) return;
    call('GET', '/pending').then(function (list) {
      if (!list.length) { flash('No change waits for approval.'); return; }
      drawApprovals(list); $('apr').showModal();
    }, fail);
  }
  function approving(ids) {
    call('POST', '/approve', {ids: ids}).then(function (s) {
      $('apr').close(); S.status = s;
      flash('Keeping ' + ids.length + ' change' + (ids.length === 1 ? '' : 's') + ': see the ' +
            'bar below.' + (s.gone ? ' ' + s.gone + ' no longer waiting.' : ''));
      poll(0);
    }, function (e) { fail(e); });
  }
  $('aprclose').onclick = function () { $('apr').close(); };
  $('chbtn').onclick = openApprovals;
  $('jallbtn').onclick = function () { aiAct('judge-all', null); };
  $('aprall').onclick = function () {
    if (!confirm('Check all ' + P.list.length + ' changes again, and push those that pass to ' +
                 'the shared library?')) return;
    approving(P.list.map(function (c) { return c.id; }));
  };
  $('aprlist').onclick = function (e) {
    var b = e.target.closest('[data-do]'), item = b && b.closest('.ap-item');
    if (!item) return;
    var id = item.dataset.id, what = b.dataset.do;
    if (what === 'approve') approving([id]);
    else if (what === 'reject') {
      if (!confirm('Set this change aside? The library is left as it is.')) return;
      call('POST', '/reject', {id: id}).then(function (list) {
        drawApprovals(list); poll(0);
        if (!list.length) $('apr').close();
      }, function (e2) { fail(e2); });
    } else if (what === 'see') {
      var pre = item.querySelector('.ap-whole');
      if (pre.style.display !== 'none') { pre.style.display = 'none'; return; }
      pre.style.display = 'block'; pre.textContent = 'Reading...';
      fetch(base + '/pending/' + enc(id)).then(json).then(function (d) {
        pre.textContent = d.text;
      }, function (e2) { pre.textContent = e2.message; });
    }
  };
  // What the status says of the AI as it changes: the rows and the group's actions show it;
  // a change that waits is said once.
  function aiWatch(before, st) {
    if (!aiOn(st)) return;
    var now = JSON.stringify(st.ai_groups || {});
    if (before && JSON.stringify(before.ai_groups || {}) !== now) {
      drawRows(); drawAi(group(S.chosen));
    }
    if (before && before.state === 'ready' && st.changes > (before.changes || 0))
      flash(st.changes + ' change' + (st.changes === 1 ? '' : 's') + ' the analyst made wait ' +
            'for your approval: press A, or use Changes to approve above.');
  }

  // The Tracker tab: the issue or PR the group is placed in, as the terminal's T pane shows
  // it, and the other things that pane can show for it to choose from.
  var T = {token: 0, timer: null};
  function trackerTab(g, body) {
    var tok = ++T.token;
    clearTimeout(T.timer);
    function mine() {
      return T.token === tok && S.tab === 'tracker' && S.chosen === g.number &&
        $('tabbody') === body;
    }
    function lines(items, i) {
      fetch(base + '/tracker/' + g.number + '/' + i).then(json).then(function (d) {
        if (!mine()) return;
        var block = $('trlines');
        if (!block) return;
        block.innerHTML = d.reading ? '<div class="tl tc-section">Reading it from the tracker...' +
          '</div>' : trackerHtml(d.lines);
        if (d.reading) T.timer = setTimeout(function () { if (mine()) lines(items, i); }, 1000);
      }, function (e) { if (mine()) $('trlines').textContent = e.message; });
    }
    function show(items, i) {
      var it = items[i], h = '<div class="tl-top">';
      if (items.length > 1) items.forEach(function (x, n) {
        h += '<button type="button" data-i="' + n + '" title="' + esc(x.why) + '" class="' +
          (n === i ? 'on' : '') + '">' + esc(x.name) + '</button>';
      });
      h += '<span class="rv-note" style="margin:0">' + esc(it.name) + ': ' + esc(it.why) +
        '. ' + anchor(it.url, it.kind === 'issue' ? 'Open it on the tracker' :
                      'Open it on GitHub') + '</span></div>' +
        '<div class="tl-block" id="trlines"></div>';
      body.innerHTML = h;
      body.querySelectorAll('[data-i]').forEach(function (b) {
        b.onclick = function () {
          clearTimeout(T.timer); tok = ++T.token; show(items, +b.dataset.i);
        };
      });
      lines(items, i);
    }
    body.innerHTML = '<p>Reading...</p>';
    fetch(base + '/tracker/' + g.number).then(json).then(function (t) {
      if (!mine()) return;
      if (!t.items.length) {
        body.innerHTML = '<p class="rv-note">This group is placed in no tracker issue or PR.</p>';
        return;
      }
      show(t.items, 0);
    }, function (e) { if (mine()) body.innerHTML = '<p>' + esc(e.message) + '</p>'; });
  }

  // The header and the bar of the work in hand.
  function drawStatus() {
    var st = S.status;
    $('counts').innerHTML = '<b>' + st.agreed + '</b> of <b>' + st.groups +
      '</b> groups agreed<span class="pct">' +
      (st.groups ? Math.round(100 * st.agreed / st.groups) : 0) + '%</span>';
    $('prog').style.width = (st.groups ? 100 * st.agreed / st.groups : 0) + '%';
    var line = aiLine(st), b = aiButtons(st);
    $('ai').textContent = line.text; $('ai').title = line.title;
    $('aispent').textContent = line.spent; $('aispent').title = line.spent;
    $('aispent').style.display = line.spent ? '' : 'none';
    [['jallbtn', b.judgeAll], ['chbtn', b.changes]].forEach(function (x) {
      $(x[0]).textContent = x[1]; $(x[0]).style.display = x[1] ? '' : 'none';
    });
    $('keys').textContent = keysText(st);
    var busy = !!(st.action || st.queued);
    $('retriage').disabled = busy; $('close').disabled = busy;
  }
  function drawBar() {
    var st = S.status, bar = $('bar'), a = st.action, l = st.last;
    if (a) {
      bar.style.display = 'block'; document.body.classList.add('rv-padded');
      bar.innerHTML = '<div class="t"><b>' + esc(a.title) + ' ... ' +
        Math.round(a.seconds || 0) + ' s' + (st.queued ? ' (' + st.queued + ' waiting)' : '') +
        '</b><button class="btn sm" id="stop" type="button">Stop</button></div>' +
        '<pre id="barout"></pre>';
      var pre = $('barout'); pre.textContent = a.output; pre.scrollTop = pre.scrollHeight;
      $('stop').onclick = function () {
        call('POST', '/stop').then(function (s) { S.status = s; poll(0); }, fail);
      };
    } else if (l && S.barGone !== st.finished) {
      bar.style.display = 'block'; document.body.classList.add('rv-padded');
      bar.innerHTML = '<div class="t"><b>' + esc(l.title) + ': ' +
        (l.error ? 'failed: ' + esc(l.error) : 'done') + '</b>' +
        '<button class="btn sm" id="seeout" type="button">Output</button>' +
        '<button class="btn sm" id="gone" type="button">Dismiss</button></div>';
      $('seeout').onclick = function () { dialog(l.title, l.output); };
      $('gone').onclick = function () { S.barGone = st.finished; drawBar(); };
    } else { bar.style.display = 'none'; document.body.classList.remove('rv-padded'); }
  }

  // The groups, loaded again whenever what the review did may have changed them; and the
  // status, polled.
  // The marks that wait on the library's branch, which a person can submit from here,
  // as from the run's page.
  var libWaiting = null;
  function library() {
    qaLibrary.pending().then(function (p) {
      libWaiting = p;
      var b = $('libbtn');
      b.style.display = p ? '' : 'none';
      if (p) b.textContent = 'Submit to library (' + p.commits.length + ')';
    });
  }
  $('libbtn').onclick = function () { if (libWaiting) qaLibrary.open(libWaiting); };
  window.addEventListener('focus', library);

  // The run's page links to a group, #group=N, and to its answer, #group=N&answer=1: once
  // the review is open, the group is chosen, and the Answer dialog opened. The run's page
  // that holds the review in a frame changes only the hash, so it is followed as it changes.
  function parseLink() {
    var m = /^#group=(\d+)(&answer=1)?$/.exec(location.hash);
    return m ? {n: +m[1], answer: !!m[2]} : null;
  }
  var linked = parseLink();
  function followLink(want) {
    S.chosen = want.n; S.filter = 'all'; S.tab = 'summary';
    history.replaceState(null, '', location.pathname + location.search);
    drawRows(); drawDetail();
    var row = document.querySelector('.rv-row.sel');
    if (row) row.scrollIntoView({block: 'center'});
    if (want.answer) openAnswer(group(want.n));
  }
  window.addEventListener('hashchange', function () {
    var want = parseLink();
    if (!want) return;
    if (S.groups.length && group(want.n)) followLink(want); else linked = want;
  });
  function reload() {
    return fetch(base + '/groups').then(function (r) { return r.json(); }).then(function (gs) {
      S.groups = gs;
      var want = linked && group(linked.n) ? linked : null;
      linked = want ? null : linked;
      if (S.chosen == null || !group(S.chosen)) S.chosen = gs.length ? gs[0].number : null;
      S.text = {}; drawRows(); drawDetail(); library();
      if (want) followLink(want);
      return call('GET', '/status').then(function (s) { S.status = s; drawStatus(); });
    });
  }
  var timer = null;
  function poll(delay) {
    clearTimeout(timer);
    timer = setTimeout(function () {
      call('GET', '/status').then(function (st) {
        var before = S.status, ready = st.state === 'ready';
        S.status = st;
        $('panel').style.display = ready ? 'none' : 'block';
        $('main').style.display = ready ? 'block' : 'none';
        if (ready) {
          drawStatus(); drawBar(); aiWatch(before, st);
          if (!before || before.state !== 'ready' || S.finished !== st.finished) {
            S.finished = st.finished; W.stale = true; reload(); finRefresh();
          }
        } else { panel(st); $('bar').style.display = 'none'; }
        poll(st.state === 'loading' || st.action || st.queued ? 1000 : 10000);
      }, function () { poll(10000); });
    }, delay);
  }
  $('wikibtn').onclick = function () {
    fetch(base + '/wiki').then(function (r) { return r.json(); })
      .then(function (w) { dialog('Wiki text', w.text); });
  };
  $('retriage').onclick = function () {
    if (!confirm('Triage the jobs again with the records and the tree as they are now? ' +
                 'No AI is asked.')) return;
    call('POST', '/retriage').then(function (s) { S.status = s; poll(0); }, fail);
  };
  $('close').onclick = function () {
    call('POST', '/close').then(function () {
      finClose(); S.groups = []; S.chosen = null; poll(0);
    }, fail);
  };

  // The walk-through: why the group's result is what it is, a step at a time, and the
  // lines of the logs each step rests on, beside it. The host reads the logs; the page asks
  // for about 300 lines at a time, around where it is, and more as the person scrolls.
  var W = {el: null, n: null, job: null, data: null, items: [], sel: -1, doc: null, token: 0,
           docToken: 0, findSeq: 0, wrap: true, stale: false, restoring: false,
           tops: {steps: 0, lines: 0}};
  var AT_A_TIME = 300, MOST_SHOWN = 5000;
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function q(sel) { return W.el.querySelector(sel); }
  function enc(x) { return encodeURIComponent(x); }
  // text, made safe, with the stretches spans ([start, end], from the host, which found them
  // with the regex: the page never uses a regex of the logs') in <mark>.
  function marked(text, spans) {
    text = String(text == null ? '' : text);
    var out = '', at = 0;
    (spans || []).forEach(function (s) {
      var a = Math.max(at, +s[0] || 0), b = Math.min(text.length, +s[1] || 0);
      if (b <= a) return;
      out += esc(text.slice(at, a)) + '<mark>' + esc(text.slice(a, b)) + '</mark>';
      at = b;
    });
    return out + esc(text.slice(at));
  }
  function copyText(text, done) {
    if (navigator.clipboard) {
      navigator.clipboard.writeText(text).then(done, function () {});
      return;
    }
    var t = document.createElement('textarea');
    t.value = text; document.body.appendChild(t); t.select();
    try { document.execCommand('copy'); done(); } catch (e) { /* no clipboard */ }
    document.body.removeChild(t);
  }
  function note(text) {
    var m = q('.wk-msg');
    m.textContent = text;
    clearTimeout(W.noteTimer);
    W.noteTimer = setTimeout(function () { m.textContent = ''; }, 3000);
  }
  function buildWalk() {
    var w = W.el = el('div', 'wk');
    w.innerHTML = '<div class="wk-top"><b class="wk-job"></b><span class="wk-desc"></span>' +
      '<span class="wk-jobs"><button class="btn sm" data-do="prev" type="button" ' +
      'title="The previous job of the group ([)">&lt;</button> <span class="wk-which"></span> ' +
      '<button class="btn sm" data-do="next" type="button" ' +
      'title="The next job of the group (])">&gt;</button></span>' +
      '<button class="btn sm" data-do="copy" type="button" title="The walk-through in ' +
      'Markdown, to paste beside an agent or into an issue">Copy</button>' +
      '<span class="wk-msg"></span></div>' +
      '<div class="wk-cols"><div class="wk-steps"></div><div class="wk-log">' +
      '<div class="wk-head"></div><div class="wk-tools">' +
      '<input class="wk-find" placeholder="Find (empty: the step\'s regex)" size="24"> ' +
      '<label title="Ignore case"><input type="checkbox" class="wk-ic"> Aa</label> ' +
      '<button class="btn sm" data-do="fprev" type="button">Prev</button>' +
      '<button class="btn sm" data-do="fnext" type="button">Next</button> ' +
      '<input class="wk-filter" placeholder="Filter (empty: the step\'s)" size="20"> ' +
      '<input class="wk-goto" placeholder="Go to line" size="9"> ' +
      '<label><input type="checkbox" class="wk-wrap" checked> Wrap</label> ' +
      '<input class="wk-glob" placeholder="Other file: glob" size="22">' +
      '<button class="btn sm" data-do="files" type="button">Files</button></div>' +
      '<div class="wk-flist"></div><div class="wk-lines wrap"></div>' +
      '<div class="wk-hits wrap" style="display:none"></div></div></div>';
    w.onclick = function (e) {
      var t = e.target, d = t.closest('[data-do]');
      if (d) { walkDo(d.dataset.do); return; }
      var row = t.closest('[data-item]');
      if (row && row.closest('.wk-steps')) { chooseItem(+row.dataset.item, true); return; }
      var file = t.closest('.wk-file');
      if (file) {
        q('.wk-flist').textContent = '';
        openFile(file.dataset.job, file.dataset.path);
        return;
      }
      var ln = t.closest('.wk-lines .ln, .wk-hits .ln');
      if (!ln || !W.doc) return;
      if (ln.parentNode.classList.contains('wk-hits')) { leaveFilter(); goTo(+ln.dataset.n); }
      else { W.doc.chosen = +ln.dataset.n; paint(); }
    };
    function key(sel, fn) {
      q(sel).onkeydown = function (e) {
        if (e.key === 'Enter') { e.preventDefault(); fn(e); }
        else if (e.key === 'Escape') {
          if (sel === '.wk-filter') leaveFilter();
          if (sel === '.wk-glob') q('.wk-flist').textContent = '';
          this.blur();
        }
      };
    }
    key('.wk-find', function (e) { findNext(e.shiftKey); });
    key('.wk-filter', function () { startFilter(q('.wk-filter').value, q('.wk-ic').checked); });
    key('.wk-goto', function () {
      var n = parseInt(q('.wk-goto').value, 10);
      if (n > 0 && W.doc) { leaveFilter(); goTo(n); q('.wk-goto').blur(); }
    });
    key('.wk-glob', function () { listFiles(q('.wk-glob').value.trim()); });
    q('.wk-wrap').onchange = function () { setWrap(this.checked); };
    q('.wk-steps').onscroll = function () { W.tops.steps = this.scrollTop; };
    q('.wk-lines').onscroll = function () {
      W.tops.lines = this.scrollTop;
      if (W.restoring || !W.doc) return;
      if (this.scrollTop < 200) more(true);
      else if (this.scrollTop + this.clientHeight > this.scrollHeight - 200) more(false);
    };
  }
  function walkDo(what) {
    if (what === 'prev') otherJob(-1);
    else if (what === 'next') otherJob(1);
    else if (what === 'copy' && W.data) copyText(W.data.markdown, function () {
      note('Copied the walk-through');
    });
    else if (what === 'fprev') findNext(true);
    else if (what === 'fnext') findNext(false);
    else if (what === 'files') listFiles(q('.wk-glob').value.trim());
  }
  function setWrap(on) {
    W.wrap = on;
    q('.wk-wrap').checked = on;
    ['.wk-lines', '.wk-hits'].forEach(function (s) { q(s).classList.toggle('wrap', on); });
  }
  function otherJob(by) {
    var jobs = W.data ? W.data.jobs : [];
    if (jobs.length < 2) return;
    startWalk(W.n, jobs[(jobs.indexOf(W.job) + by + jobs.length) % jobs.length]);
  }

  // The steps.
  function startWalk(n, job) {
    var token = ++W.token;
    W.n = n; W.job = job; W.data = null; W.items = []; W.sel = -1; W.stale = false;
    closeDoc();
    q('.wk-steps').textContent = 'Reading...';
    q('.wk-job').textContent = '';
    fetch(base + '/walk/' + n + (job ? '?job=' + enc(job) : '')).then(json).then(function (d) {
      if (token !== W.token) return;
      W.data = d; W.job = d.job;
      d.steps.forEach(function (step, i) {
        if (!step.links.length) W.items.push([i, null]);
        step.links.forEach(function (l, j) { W.items.push([i, j]); });
      });
      drawSteps(); drawTop();
      var first = W.items.findIndex(function (it) { return it[1] != null; });
      chooseItem(first < 0 ? 0 : first, true);
    }, function (e) {
      if (token === W.token) q('.wk-steps').textContent = e.message;
    });
  }
  function drawTop() {
    var d = W.data, g = group(W.n), j = g && g.jobs.filter(function (x) {
      return x.id === d.job;
    })[0];
    q('.wk-job').textContent = 'Job ' + d.job;
    q('.wk-desc').textContent = j ? j.description : '';
    var several = d.jobs.length > 1;
    q('.wk-jobs').style.display = several ? '' : 'none';
    q('.wk-which').textContent = 'job ' + (d.jobs.indexOf(d.job) + 1) + ' of ' + d.jobs.length;
  }
  function drawSteps() {
    var box = q('.wk-steps'), part = null, k = 0;
    box.textContent = '';
    W.data.steps.forEach(function (step) {
      if (step.part !== part) {
        part = step.part;
        box.appendChild(el('div', 'wk-part', W.data.parts[part] || part));
      }
      var s = el('div', 'wk-step');
      s.appendChild(el('b', null, step.title));
      if (step.text) s.appendChild(el('div', 'wk-text', step.text));
      if (step.node) s.appendChild(el('div', 'wk-node', 'tree node ' + step.node));
      if (!step.links.length) { s.dataset.item = k; k++; }
      step.links.forEach(function (l) {
        var r = el('div', 'wk-link');
        r.dataset.item = k; k++;
        r.appendChild(el('span', 'w', l.where + (l.other_job ? ' of job ' + l.job : '')));
        if (l.shows) r.appendChild(el('span', 's', l.shows));
        if (l.text) {
          var x = el('span', 'x', l.text);
          x.title = l.text;
          r.appendChild(x);
        }
        s.appendChild(r);
      });
      box.appendChild(s);
    });
  }
  function chooseItem(k, open) {
    if (!W.items.length) return;
    W.sel = Math.max(0, Math.min(W.items.length - 1, k));
    var cur = null;
    q('.wk-steps').querySelectorAll('[data-item]').forEach(function (r) {
      var on = +r.dataset.item === W.sel;
      r.classList.toggle('sel', on);
      if (on) cur = r;
    });
    if (cur) cur.scrollIntoView({block: 'nearest'});
    var it = W.items[W.sel];
    if (open && it[1] != null) openLink(it[0], it[1]);
  }

  // The log.
  function closeDoc() {
    W.doc = null; ++W.docToken; ++W.findSeq;
    if (W.el) {
      q('.wk-lines').textContent = ''; q('.wk-hits').textContent = '';
      q('.wk-head').textContent = ''; q('.wk-flist').textContent = '';
      showHits(false);
    }
  }
  function openLink(step, link) {
    var token = ++W.docToken;
    q('.wk-head').textContent = 'Opening...';
    fetch(base + '/link/' + W.n + '?job=' + enc(W.job) + '&step=' + step + '&link=' + link)
      .then(json).then(function (d) {
        if (token === W.docToken) useDoc(d);
      }, function (e) { if (token === W.docToken) logError(e.message); });
  }
  function openFile(job, path) {
    var token = ++W.docToken;
    q('.wk-head').textContent = 'Opening...';
    fetch(base + '/file/' + W.n + '?job=' + enc(job) + '&path=' + enc(path))
      .then(json).then(function (d) {
        if (token === W.docToken) useDoc(d);
      }, function (e) { if (token === W.docToken) logError(e.message); });
  }
  function logError(text) {
    W.doc = null; ++W.findSeq;
    q('.wk-head').textContent = '';
    q('.wk-hits').textContent = ''; showHits(false);
    var lines = q('.wk-lines');
    lines.textContent = '';
    lines.appendChild(el('div', 'wk-err', text));
  }
  function useDoc(r) {
    ++W.findSeq;
    var d = W.doc = {id: r.doc, name: r.name, url: r.url, job: r.job, pattern: r.pattern,
                     ic: r.ignore_case, target: r.target, chosen: r.target, rows: {}, lo: 1, hi: 0,
                     last: null, total: null, known: 0, end: false, busy: false, center: null,
                     filter: null, said: '', error: null};
    q('.wk-find').value = ''; q('.wk-filter').value = '';
    q('.wk-hits').textContent = ''; showHits(false);
    if (r.glob) d.said = 'The step\'s file matches ' + r.glob + ' files: this is the first. ' +
      'Press o to open another.';
    drawHead();
    if (r.target) loadAround(r.target);
    else if (r.find) {
      // Nothing to show until the line is found (from the end of a GB log, back).
      d.chosen = null;
      doFind(d.pattern, d.ic, r.find.start, r.find.back, true);
    } else { d.chosen = 1; loadAround(1); }
    countLoop(d, 0);
  }
  // How many lines it has, while it is not counted: asked again for a while.
  function countLoop(d, tries) {
    if (W.doc !== d || d.total != null || tries > 60) return;
    setTimeout(function () {
      if (W.doc !== d || d.total != null) return;
      fetch(base + '/lines?doc=' + d.id + '&start=1&count=1').then(json).then(function (r) {
        learn(d, r); countLoop(d, tries + 1);
      }, function () {});
    }, 2000);
  }
  function learn(d, r) {
    if (W.doc !== d) return;
    d.total = r.total; d.known = r.known; d.name = r.name || d.name; d.url = r.url || d.url;
    if (r.total != null) d.last = r.total;
    d.error = r.error;
    drawHead();
  }
  function drawHead() {
    var d = W.doc, h = q('.wk-head');
    h.textContent = '';
    if (!d) return;
    h.appendChild(el('b', null, d.name));
    var count = d.total != null ? d.total.toLocaleString() + ' lines' :
      'at least ' + d.known.toLocaleString() + ' lines';
    h.appendChild(document.createTextNode(' of job ' + d.job + ': ' + count + ' '));
    if (d.url) {
      var a = el('a', null, 'at qa-proxy');
      a.href = d.url; a.target = '_blank'; a.rel = 'noopener';
      h.appendChild(a);
    }
    if (d.filter) {
      var f = d.filter;
      h.appendChild(el('div', null, 'Filter /' + f.pattern + '/: ' + f.count.toLocaleString() +
        ' line' + (f.count === 1 ? '' : 's') + (f.done ? '' : ' so far') +
        (f.capped ? ' (the first ' + MOST_SHOWN.toLocaleString() + ' shown)' : '') + '. '));
      var b = el('a', null, 'Show all the lines');
      b.href = '#'; b.onclick = function (e) { e.preventDefault(); leaveFilter(); };
      h.lastChild.appendChild(b);
    }
    if (d.said) h.appendChild(el('div', 'wk-said', d.said));
  }
  function showHits(on) {
    q('.wk-hits').style.display = on ? '' : 'none';
    q('.wk-lines').style.display = on ? 'none' : '';
  }
  function rowEl(n) {
    var r = el('div', 'ln wait');
    r.dataset.n = n;
    r.appendChild(el('span', 'g', n));
    r.appendChild(el('span', 't', 'fetching...'));
    return r;
  }
  function fillRow(r, x) {
    r.classList.remove('wait');
    r.lastChild.innerHTML = marked(x.text, x.spans);
  }
  function lineUrl(d, a, count) {
    return base + '/lines?doc=' + d.id + '&start=' + a + '&count=' + count +
      (d.pattern ? '&pattern=' + enc(d.pattern) + (d.ic ? '&i=1' : '') : '');
  }
  // The lines a to a + count - 1, asked for until they are all here: the rows are made.
  function request(d, a, count, done) {
    fetch(lineUrl(d, a, count)).then(json).then(function (r) {
      if (W.doc !== d) return;
      var seen = a - 1;
      r.lines.forEach(function (x) {
        if (d.rows[x.n]) fillRow(d.rows[x.n], x);
        seen = Math.max(seen, x.n);
      });
      learn(d, r);
      if (r.error && !r.lines.length) { logError(r.error); return; }
      if (r.end && !r.pending) cut(d, r.total != null ? r.total : seen);
      else if (r.end && r.total != null) cut(d, r.total);
      if (d.center != null) centerOn(d.center);
      if (r.pending) {
        setTimeout(function () { if (W.doc === d) request(d, a, count, done); }, 700);
      } else {
        d.center = null;
        if (done) done();
      }
    }, function (e) {
      if (W.doc === d) { d.said = e.message; drawHead(); if (done) done(); }
    });
  }
  // The file ends at line last: no rows beyond.
  function cut(d, last) {
    d.last = last; d.end = true; d.hi = Math.min(d.hi, last);
    Object.keys(d.rows).forEach(function (n) {
      if (+n > last) { d.rows[n].remove(); delete d.rows[n]; }
    });
  }
  function loadAround(n) {
    var d = W.doc, lines = q('.wk-lines');
    var a = Math.max(1, n - AT_A_TIME / 2), b = a + AT_A_TIME - 1;
    if (d.last) b = Math.min(b, d.last);
    lines.textContent = ''; d.rows = {}; d.lo = a; d.hi = b; d.end = false;
    var frag = document.createDocumentFragment();
    for (var i = a; i <= b; i++) { d.rows[i] = rowEl(i); frag.appendChild(d.rows[i]); }
    lines.appendChild(frag);
    d.center = n;
    paint(); centerOn(n);
    request(d, a, b - a + 1);
  }
  // More lines above or below the ones here, as the person scrolls to an end.
  function more(up) {
    var d = W.doc, lines = q('.wk-lines'), a, b;
    if (!d || d.busy) return;
    if (up) {
      if (d.lo <= 1) return;
      b = d.lo - 1; a = Math.max(1, b - AT_A_TIME + 1);
    } else {
      if (d.end || (d.last && d.hi >= d.last)) return;
      a = d.hi + 1; b = a + AT_A_TIME - 1;
      if (d.last) b = Math.min(b, d.last);
    }
    var frag = document.createDocumentFragment();
    for (var i = a; i <= b; i++) { d.rows[i] = rowEl(i); frag.appendChild(d.rows[i]); }
    if (up) {
      var was = lines.scrollHeight;
      lines.insertBefore(frag, lines.firstChild);
      lines.scrollTop += lines.scrollHeight - was;
      d.lo = a;
    } else { lines.appendChild(frag); d.hi = b; }
    d.busy = true;
    paint();
    request(d, a, b - a + 1, function () { d.busy = false; });
  }
  function centerOn(n) {
    var d = W.doc, lines = q('.wk-lines'), row = d && d.rows[n];
    if (row) {
      lines.scrollTop = row.offsetTop -
        Math.max(0, (lines.clientHeight - row.offsetHeight) / 2);
    }
  }
  // The line chosen is shaded, the step's own has a bar.
  function paint() {
    var d = W.doc;
    if (!d) return;
    q('.wk-lines').querySelectorAll('.sel,.target').forEach(function (r) {
      r.classList.remove('sel'); r.classList.remove('target');
    });
    if (d.target && d.rows[d.target]) d.rows[d.target].classList.add('target');
    if (d.chosen && d.rows[d.chosen]) d.rows[d.chosen].classList.add('sel');
  }
  function goTo(n, target) {
    var d = W.doc;
    if (!d) return;
    n = Math.max(1, d.last ? Math.min(n, d.last) : n);
    d.chosen = n;
    if (target) d.target = n;
    if (d.rows[n]) { paint(); centerOn(n); } else { loadAround(n); }
  }
  // Highlight something else: the lines loaded are asked for again.
  function highlight(pattern, ic) {
    var d = W.doc;
    if (!d || (d.pattern === pattern && d.ic === ic)) return;
    d.pattern = pattern; d.ic = ic;
    for (var a = d.lo; a <= d.hi; a += 500) request(d, a, Math.min(500, d.hi - a + 1));
  }

  // Search, filter, other files.
  function findNext(back) {
    var d = W.doc;
    if (!d) return;
    var typed = q('.wk-find').value, pattern = typed || d.pattern;
    var ic = typed ? q('.wk-ic').checked : d.ic || q('.wk-ic').checked;
    if (!pattern) { d.said = 'No regex to search for. Type one in Find.'; drawHead(); return; }
    if (d.filter) leaveFilter();
    highlight(pattern, ic);
    var at = d.chosen || 1;
    doFind(pattern, ic, back ? at : at + 1, back, false);
  }
  function doFind(pattern, ic, start, back, asLink) {
    var d = W.doc, token = ++W.findSeq;
    d.said = 'searching for /' + pattern + '/...'; drawHead();
    (function ask() {
      fetch(base + '/find?doc=' + d.id + '&pattern=' + enc(pattern) + (ic ? '&i=1' : '') +
            '&start=' + start + (back ? '&back=1' : '')).then(json).then(function (r) {
        if (token !== W.findSeq || W.doc !== d) return;
        if (r.error) { d.said = r.error; drawHead(); return; }
        if (!r.done) { d.said = r.said; drawHead(); setTimeout(ask, 100); return; }
        if (r.line == null) {
          d.said = asLink ? 'No line matches /' + pattern + '/.' : 'No line ' +
            (back ? 'before' : 'after') + ' line ' + (back ? start : start - 1).toLocaleString() +
            ' matches /' + pattern + '/.';
          if (asLink && !d.chosen) { d.chosen = 1; loadAround(1); }
        } else { d.said = ''; goTo(r.line, asLink); }
        drawHead();
      }, function (e) {
        if (token === W.findSeq && W.doc === d) { d.said = e.message; drawHead(); }
      });
    })();
  }
  function startFilter(typed, typedIc) {
    var d = W.doc;
    if (!d) return;
    var pattern = typed || d.pattern, ic = typed ? typedIc : d.ic || typedIc;
    if (!pattern) { d.said = 'No regex to filter by. Type one in Filter.'; drawHead(); return; }
    var f = d.filter = {pattern: pattern, ic: ic, count: 0, offset: 0, done: false, capped: false};
    d.said = '';
    var hits = q('.wk-hits');
    hits.textContent = ''; showHits(true);
    drawHead();
    (function ask() {
      if (W.doc !== d || d.filter !== f) return;
      fetch(base + '/filter?doc=' + d.id + '&pattern=' + enc(pattern) + (ic ? '&i=1' : '') +
            '&offset=' + f.offset).then(json).then(function (r) {
        if (W.doc !== d || d.filter !== f) return;
        var frag = document.createDocumentFragment();
        r.hits.forEach(function (h) {
          var row = el('div', 'ln');
          row.dataset.n = h[0];
          row.appendChild(el('span', 'g', h[0]));
          var t = el('span', 't');
          t.innerHTML = marked(h[1], h[2]);
          row.appendChild(t);
          frag.appendChild(row);
        });
        hits.appendChild(frag);
        f.offset += r.hits.length; f.count = r.count;
        f.done = r.done && f.offset >= r.count;
        if (r.error) d.said = r.error;
        if (f.offset >= MOST_SHOWN) { f.capped = true; f.done = true; }
        drawHead();
        if (!f.done) setTimeout(ask, r.hits.length ? 0 : 100);
      }, function (e) { if (W.doc === d && d.filter === f) { d.said = e.message; drawHead(); } });
    })();
  }
  function leaveFilter() {
    var d = W.doc;
    if (!d || !d.filter) return;
    d.filter = null;
    q('.wk-hits').textContent = ''; showHits(false);
    drawHead(); paint();
    if (d.chosen) centerOn(d.chosen);
  }
  function listFiles(glob) {
    var job = W.doc ? W.doc.job : W.job, list = q('.wk-flist');
    list.textContent = 'Listing...';
    fetch(base + '/jobfiles/' + W.n + '?job=' + enc(job) + '&glob=' + enc(glob))
      .then(json).then(function (r) {
        list.textContent = '';
        if (!r.files.length) {
          list.textContent = 'No file of job ' + job + ' matches ' +
            (glob || 'the usual listing') + '.';
        } else if (r.files.length === 1) {
          openFile(job, r.files[0].path);
        } else r.files.forEach(function (f) {
          var size = f.size != null ? '  ' + f.size.toLocaleString() : '';
          var row = el('div', 'wk-file', f.path + size);
          row.dataset.job = job; row.dataset.path = f.path;
          list.appendChild(row);
        });
      }, function (e) { list.textContent = e.message; });
  }

  var WALK_KEYS = 'up / down: the previous and next line of a step\n[ ]: the previous and ' +
    'next job of the group\n/: Find (Enter: next, Shift-Enter: back; empty: the step\'s ' +
    'regex)\nn N: the next and previous match\nf: Filter (Escape leaves it)\n:: go to a line\n' +
    'w: wrap or not\no: another file of the job (a glob; empty: the usual ones)\n' +
    'y: copy the step\na: answer (say what the group is)\nT: the Tracker tab\n' +
    'Escape: back to the summary\n?: this';
  // Keys of the walk-through, when no box is being typed in: true if one was used.
  function walkKey(e) {
    var k = e.key;
    if (k === 'ArrowDown') chooseItem(W.sel + 1, true);
    else if (k === 'ArrowUp') chooseItem(W.sel - 1, true);
    else if (k === '[') otherJob(-1);
    else if (k === ']') otherJob(1);
    else if (k === '/') { q('.wk-find').focus(); q('.wk-find').select(); }
    else if (k === 'n') findNext(false);
    else if (k === 'N') findNext(true);
    else if (k === 'f') q('.wk-filter').focus();
    else if (k === ':') q('.wk-goto').focus();
    else if (k === 'w') setWrap(!W.wrap);
    else if (k === 'o') q('.wk-glob').focus();
    else if (k === 'y') {
      var it = W.items[W.sel];
      if (W.data && it) copyText(W.data.steps[it[0]].copy, function () {
        note('Copied step ' + (it[0] + 1));
      });
    }
    else if (k === 'Escape') { S.tab = 'summary'; drawDetail(); }
    else if (k === 'a') openAnswer(group(S.chosen));
    else if (k === 'T') { S.tab = 'tracker'; drawDetail(); }
    else if (k === '?') dialog('Keys of the walk-through', WALK_KEYS);
    else return false;
    return true;
  }
  buildWalk();

  // The Finish panel's own state and what its clicks do. A step's draft is asked for when
  // it is shown, and only a click of Post it (or of the button of another step) posts.
  var F = {on: false, steps: [], seen: [], passed: {}, key: null, at: {}, way: {}, pick: {},
           drop: {}, kind: '', draft: null, draftKey: null, token: 0, waiting: false,
           said: null, json: '', edits: {}};
  function finStep() {
    return F.steps.filter(function (s) { return s.key === F.key; })[0];
  }
  // The steps the host gives now: kept, and the step chosen kept if it is still there, else
  // the next not passed, else the first.
  function finTake(steps) {
    F.steps = steps;
    steps.forEach(function (s) {
      if (!F.seen.some(function (x) { return x.key === s.key; }))
        F.seen.push({key: s.key, title: s.title});
    });
    var open = steps.filter(function (s) { return !F.passed[s.key]; });
    var here = F.key && steps.some(function (s) { return s.key === F.key; }) && !F.passed[F.key];
    if (!here) {
      var after = open.filter(function (s) {
        return FIN_ORDER.indexOf(s.key) > FIN_ORDER.indexOf(F.key);
      })[0];
      F.key = (after || open[0] || {}).key || null;
    }
  }
  function finClose() {
    F.on = false; F.token++;
    $('fin').style.display = 'none'; $('cols').style.display = '';
  }
  function finOpen() {
    if (anyDialog() || F.on) return;
    var left = finUnagreed(S.groups);
    if (left) {
      if (!wanted(group(left.first), S.filter)) S.filter = 'open';
      choose(left.first); flash(left.say);
      return;
    }
    call('GET', '/finish').then(function (steps) {
      F.on = true; F.seen = []; F.passed = {}; F.key = null; F.at = {}; F.way = {};
      F.pick = {}; F.drop = {}; F.kind = ''; F.draft = F.draftKey = null; F.said = null;
      F.waiting = false; F.json = ''; F.edits = {};
      finTake(steps);
      $('cols').style.display = 'none'; $('fin').style.display = 'block'; finDraw();
    }, fail);
  }
  // Ask the host for the steps again, as an action ends: what was done drops out.
  function finRefresh() {
    if (!F.on) return;
    call('GET', '/finish').then(function (steps) {
      if (!F.on) return;
      var before = F.waiting;
      if (F.waiting) {
        F.waiting = false; F.kind = '';
        F.said = S.status && S.status.last ? S.status.last : null;
      }
      finTake(steps);
      var json = JSON.stringify([F.key, steps]);
      if (json !== F.json || before) finDraw(); else finSide();
    }, fail);
  }
  function finMove(key) {
    F.passed[F.key] = key; F.said = null; finTake(F.steps); finDraw();
  }
  function finSide() {
    var list = finList(F.steps, F.seen, F.passed);
    $('finsteps').innerHTML = list.map(function (x, i) {
      return '<li data-key="' + x.key + '" class="' + x.state + (x.key === F.key ? ' on' : '') +
        '"><small>Step ' + (i + 1) + ' of ' + list.length + (x.state === 'done' ? ' (done)' :
        x.state === 'skipped' ? ' (skipped)' : '') + '</small><b>' + esc(x.title) + '</b></li>';
    }).join('');
    return list;
  }
  function finUi(step) {
    var ui = {at: F.at[step.key], way: F.way[step.key], draft: null, can: false, kind: F.kind,
              drop: F.drop, waiting: F.waiting};
    if (step.key !== 'tracker' && step.key !== 'github') return ui;
    var gs = step.groups, g = gs[finIndex(gs, ui.at)];
    ui.at = F.at[step.key] = g.number;
    var j = Math.min(ui.way == null ? Math.max(0, g.ways.findIndex(function (x) {
      return x.recommended;
    })) : ui.way, g.ways.length - 1);
    ui.way = j; ui.can = g.ways[j].can_post;
    var key = finKey(g, g.ways[j]);
    ui.draft = F.draftKey === key ? F.draft : null;
    return ui;
  }
  function finKey(g, w) {
    return g.number + '/' + w.way + '/' + (F.pick[g.number + '/' + w.way] || w.number || '');
  }
  function finDraw() {
    if (!F.on) return;
    var list = finSide(), step = finStep(), body = $('finbody');
    F.json = JSON.stringify([F.key, F.steps]);
    if (!step) {
      body.innerHTML = '<h3>Nothing left to do</h3><p>Every update for this run has been ' +
        'posted or passed over. Closing this and opening it again asks for what is left.</p>' +
        finSaid(F.said);
      return;
    }
    var at = list.findIndex(function (x) { return x.key === F.key; });
    body.innerHTML = '<h3>Step ' + (at + 1) + ' of ' + list.length + ': ' + esc(step.title) +
      '</h3><div id="finsaid">' + finSaid(F.said) + '</div>' + finStepHtml(step, finUi(step)) +
      '<div class="rv-acts" style="margin-top:14px">' + finBtn('skip', 'Skip this step') +
      '</div>';
    finDrawDraft();
  }
  // The draft of the group's way chosen, asked for if it is not here, and put into its inputs.
  function finDrawDraft() {
    var step = finStep(), box = $('findraft');
    if (!step || !box) return;
    var ui = finUi(step), gs = step.groups, g = gs[finIndex(gs, ui.at)], w = g.ways[ui.way];
    var key = finKey(g, w);
    box.innerHTML = finDraftHtml(F.draftKey === key ? F.draft : null, ui.can, F.kind, F.waiting);
    if (F.draftKey === key && F.draft && !F.draft.need) {
      // A person's edits, if they made any, are kept when the panel is drawn again.
      finFill(F.edits[key] || F.draft, $('fsub'), $('ftext'));
      finEnable();
      return;
    }
    if (F.draftKey === key) return;
    var tok = ++F.token, n = F.pick[g.number + '/' + w.way];
    fetch(base + '/draft/' + g.number + '?way=' + enc(w.way) + (n ? '&number=' + enc(n) : ''))
      .then(json).then(function (d) {
        if (tok !== F.token || !F.on) return;
        F.draft = d; F.draftKey = key; finDrawDraft();
      }, function (e) {
        if (tok === F.token && $('findraft')) $('findraft').textContent = e.message;
      });
  }
  // Post it is enabled only while the text is shown (and, for a new issue, its subject).
  function finEnable() {
    var b = $('fpost'), t = $('ftext'), d = F.draft;
    if (!b || !t || !d) return;
    b.disabled = F.waiting || !t.value.trim() ||
      (d.subject != null && !$('fsub').value.trim());
  }
  // A post, or another step's: an action on the worker, which its bar shows; when it ends the
  // steps are asked for again and what it said is shown.
  function finSend(path, body, what) {
    var buttons = $('finbody').querySelectorAll('button[data-act]');
    F.waiting = true; F.said = {waiting: true};
    $('finsaid').innerHTML = finSaid(F.said);
    buttons.forEach(function (b) { b.disabled = true; });
    call('POST', path, body).then(function (s) {
      S.status = s; flash(what + ': see the bar below.'); poll(0);
    }, function (e) {
      F.waiting = false; F.said = null; $('finsaid').innerHTML = '';
      buttons.forEach(function (b) { b.disabled = false; });
      // What it would post may have changed: show it as it is now.
      finEnable(); fail(e); finRefresh();
    });
  }
  // A new issue: the tracker's form, filled in, opened in a new tab (made at once, as a click
  // may open one), and, where the link had to cut the description, the whole copied. Nothing
  // is made on the tracker until the person presses Create there.
  function finOpenIssue(d, subject, text) {
    var tab = window.open('', '_blank');
    call('POST', '/post', finPostBody(d, subject, text, null)).then(function (r) {
      S.status = r;
      var out = [];
      if (r.open && tab) { tab.location = r.open; out.push('Opened the tracker\'s new-issue form ' +
        'in a new tab, filled in. Nothing is made until you press Create there.'); }
      else if (r.open) out.push('Your browser blocked the new tab: open ' + r.open);
      else { if (tab) tab.close(); out.push('No link can be made for this tracker: create the ' +
        'issue by hand, with the text that was copied.'); }
      if (r.copy) copyText(r.copy, function () { flash('Copied.'); });
      if (r.cut) out.push('The description was too long for the link: the whole of it was ' +
        'copied. Paste it where the form says so.');
      F.said = {title: 'A new issue', output: out.concat([''], r.how || []).join('\n')};
      $('finsaid').innerHTML = finSaid(F.said);
      finRefresh();
    }, function (e) { if (tab) tab.close(); fail(e); });
  }
  $('finbtn').onclick = finOpen;
  $('finback').onclick = finClose;
  $('finsteps').onclick = function (e) {
    var li = e.target.closest('li[data-key]');
    if (!li || F.waiting || !F.steps.some(function (s) { return s.key === li.dataset.key; }))
      return;
    delete F.passed[li.dataset.key]; F.key = li.dataset.key; F.said = null; finDraw();
  };
  $('finbody').onchange = function (e) {
    var t = e.target, step = finStep();
    if (!step) return;
    if (t.name === 'finway') {
      F.way[step.key] = +t.value; F.kind = ''; F.said = null; finDraw();
    } else if (t.name === 'finkind') { F.kind = t.value; finEnable(); }
    else if (t.dataset && t.dataset.id) {
      if (t.value === 'drop') F.drop[t.dataset.id] = true; else delete F.drop[t.dataset.id];
      finDraw();
    }
  };
  $('finbody').oninput = function (e) {
    if (e.target.id !== 'ftext' && e.target.id !== 'fsub') return;
    F.edits[F.draftKey] = {subject: $('fsub') ? $('fsub').value : null,
                           text: $('ftext').value};
    finEnable();
  };
  $('finbody').onclick = function (e) {
    var b = e.target.closest('[data-act]'), step = finStep();
    if (!b || !step || b.disabled) return;
    var act = b.dataset.act;
    if (act === 'goto') {
      e.preventDefault(); finClose(); choose(+b.dataset.group);
    } else if (act === 'skip') finMove('skipped');
    else if (act === 'continue') finMove('done');
    else if (act === 'approvals') openApprovals();
    else if (act === 'nextgroup') {
      var gs = step.groups, i = finIndex(gs, F.at[step.key]);
      F.said = null; F.kind = '';
      if (i + 1 < gs.length) {
        F.at[step.key] = gs[i + 1].number; delete F.way[step.key]; finDraw();
      } else finMove('done');
    } else if (act === 'needn') {
      var gs2 = step.groups, g = gs2[finIndex(gs2, F.at[step.key])], w = g.ways[F.way[step.key]];
      var n = b.dataset.n || ($('finnum') ? $('finnum').value.trim().replace(/^#/, '') : '');
      if (!/^\d+$/.test(n)) { flash('Give the number as digits.'); return; }
      F.pick[g.number + '/' + w.way] = n; F.draftKey = null; finDrawDraft();
    } else if (act === 'copy') {
      copyText(finCopyText(step, b.dataset.what, F.draft), function () { flash('Copied.'); });
    } else if (act === 'record') {
      var rg = group(F.draft.number);
      if (rg) { openAnswer(rg); chooseWhat('known'); askPlan(); }
    } else if (act === 'post') {
      var d = F.draft, sub = $('fsub');
      if (!d || !$('ftext')) return;
      if (d.way === 'issue') { finOpenIssue(d, sub ? sub.value : null, $('ftext').value); return; }
      finSend('/post', finPostBody(d, sub ? sub.value : null, $('ftext').value, F.kind),
              'Posting it to ' + d.where);
    } else if (act === 'sightings') {
      finSend('/sightings', {seen: step.seen}, 'Commenting on the issues');
    } else if (act === 'approvalspost') {
      finSend('/approvals', {seen: step.seen}, 'Approving the PRs');
    } else if (act === 'qa') {
      finSend('/qa', {how: b.dataset.how, seen: step.seen}, 'Posting to the QA tracker');
    } else if (act === 'push') {
      finSend('/push', {drop: Object.keys(F.drop), seen: step.seen}, 'Pushing');
    }
  };

  // Do what an AI key says (aiKey): true if it was one.
  function aiDo(a) {
    if (a.say) flash(a.say);
    else if (a.approvals) openApprovals();
    else aiAct(a.ask, a.ask === 'judge-all' ? null : group(S.chosen));
    return true;
  }

  // Keys, unless a person is typing, or a dialog is open.
  document.addEventListener('keydown', function (e) {
    var t = e.target, tag = t && t.tagName;
    if (tag === 'INPUT' && t.type !== 'checkbox' || tag === 'TEXTAREA' || tag === 'SELECT' ||
        e.ctrlKey || e.metaKey || e.altKey || anyDialog() ||
        $('main').style.display === 'none') return;
    if (F.on) {
      if (e.key === 'Escape') { finClose(); e.preventDefault(); }
      return;
    }
    var ai = aiKey(e.key, S.status, group(S.chosen));
    if (S.tab === 'walk') {
      // The walk-through has the keys: the list's do not act, but the AI's may.
      if (walkKey(e)) e.preventDefault();
      else if (ai && aiDo(ai)) e.preventDefault();
      return;
    }
    var vis = visible(), at = vis.findIndex(function (g) { return g.number === S.chosen; });
    var k = e.key, g = group(S.chosen), on = aiOn(S.status);
    if (ai && aiDo(ai)) { e.preventDefault(); return; }
    if (k === 'ArrowDown' || k === 'j') { if (at < vis.length - 1) choose(vis[at + 1].number); }
    else if (k === 'ArrowUp' || k === 'k' && !on) { if (at > 0) choose(vis[at - 1].number); }
    else if (k === ' ' && g) tick({group: g.number, on: !g.agreed});
    else if (k === 'Enter') { S.tab = 'summary'; drawDetail(); }
    else if (k === 'a' && g) openAnswer(g);
    else if (k === 'W') finOpen();
    else if (k === 'T' || k === 't') { S.tab = 'tracker'; drawDetail(); }
    else if (k === 'Escape' && S.tab !== 'summary') { S.tab = 'summary'; drawDetail(); }
    else if (k === '+' && g) { S.open[g.number] = true; drawRows(); }
    else if (k === '-' && g) { delete S.open[g.number]; drawRows(); }
    else if (k === '?') {
      var all = S.groups.every(function (x) { return S.open[x.number]; });
      S.groups.forEach(function (x) {
        if (all) delete S.open[x.number]; else S.open[x.number] = true;
      });
      drawRows();
    } else return;
    e.preventDefault();
  });
  poll(0);
})();
"""


def review_page(run, info, overview='', facts=(), embed=False):
    """The page of the review of run, whatever state it is in: it asks the host's
    status as it goes. info, {judge_on_open}, is from the settings; overview, the top of
    the run's page (runpage.overview), shown folded to its facts, [(colour, text)]. With
    embed, the page is for a frame of the run's page, which has the site's header and
    the overview: it has neither, and its links to other pages open in the whole window."""
    import html
    import json

    from . import serve
    short = html.escape(run.split('-')[0])
    page = f'/runs/{urllib.parse.quote(runpage.page_name(run))}'
    heading = (f'<h1><a href="/index.html#runs">Runs</a> / <a href="{page}">{short}</a> / '
               f'review</h1><p><a href="{html.escape(pulpito_link(run))}" target="_blank" '
               f'rel="noopener">{html.escape(run)}</a> &middot; <a href="{page}">the run\'s '
               'report</a></p>')
    # What a person can say a group is, with the words and icons of the mark page's.
    choices = [{'key': key, 'words': words, 'about': serve.CHOICE_WORDS[key],
                'icon': runpage.MARK_ICONS[key]} for key, words in marks.WHAT.items()]
    where = {'issues': places.issues(), 'pulls': f'{places.pulls()}/',
             'tracker': places.tracker_host()}
    data = (f'var RUN = {json.dumps(run)}; var SITE = {json.dumps(where)}; var JUDGE_ON_OPEN = '
            f'{json.dumps(bool(info.get("judge_on_open")))}; var CHOICES = '
            f'{json.dumps(choices)};').replace('</', '<\\/')
    strip = ''
    if overview and not embed:
        line = ''.join(f'<span class="ov-fact"><i style="background:'
                       f'{html.escape(colour)}"></i>{html.escape(text)}</span>'
                       for colour, text in facts)
        strip = (f'<details class="rv-over" id="over"><summary><span class="ov-title">'
                 f'The run</span><span class="ov-facts">{line}</span><span class="ov-more">'
                 f'</span></summary><div class="ov-body">{overview}</div></details>')
    return serve._served(f'Review of {run}', heading, strip + BODY,
                         data + runpage.LIBRARY_SCRIPT + SCRIPT + (EMBED_SCRIPT if embed else ''),
                         STYLE + runpage.STYLE + runpage.LIBRARY_STYLE +
                         (EMBED_STYLE if embed else ''), 'runs')


# The review in a frame of the run's page (review_page's embed).
EMBED_STYLE = """
body>header,main>footer,#totop{display:none!important}
body{background:transparent}main{max-width:none;padding:14px 4px 20px;animation:none}
.rv-panel{margin:8px auto}
"""
EMBED_SCRIPT = """
document.addEventListener('click', function (e) {
  var a = e.target.closest && e.target.closest('a[href]');
  if (!a || a.target || a.getAttribute('href').charAt(0) === '#') return;
  if (new URL(a.href, location.href).pathname !== location.pathname) a.target = '_top';
}, true);
"""
