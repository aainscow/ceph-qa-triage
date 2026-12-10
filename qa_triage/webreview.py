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
import collections
import dataclasses
import io
import os
import posixpath
import queue
import re
import threading
import time
import traceback
import urllib.parse

from . import archive_host, report, review as review_mod, runpage, sources, viewer, walk
from .sources import PULPITO, QA_PROXY, TRACKER, ArchiveError

# How many finished actions the host remembers.
HISTORY = 20
# The most of an action's or a load's output that its status says.
TAIL = 6000
PR_URL = 'https://github.com/ceph/ceph/pull/{}'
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


class HostError(Exception):
    """What a request asks of a host that it cannot do, and the HTTP code that says so."""

    def __init__(self, message, code=409):
        super().__init__(message)
        self.code = code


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
    its output, and the error it ended with, if it did."""

    def __init__(self, title, line):
        self.title, self.line, self.out = title, line, Buffer()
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
    return f'{QA_PROXY}/{run}/{job_id}/{rel}'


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
    the judge and the analyst."""

    def __init__(self, run, args, problems, build=None, agents=None):
        self.run, self.problems = run, problems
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
        self.review, self.state, self.error, self.elsewhere = None, 'closed', None, None

    def busy(self):
        """True if the review is open, loading or not."""
        return self.state in ('loading', 'ready')

    # The worker: one action at a time.

    def act(self, title, line):
        """Have the worker do the review's command line, once the actions before it
        are done."""
        self._ready()
        action = Action(title, line)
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
            review.in_background(action.line, action.out)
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
                              'url': f'{QA_PROXY}/{self.run}/{job}/{path}'})
        return {'number': number, 'job': job, 'files': files,
                'text': '' if files else text}

    def wiki(self):
        """The run's section of the RADOS team's wiki: its Textile, to copy."""
        return {'text': self.read('wiki')}

    def prs(self):
        """The PRs the run tests: {text, prs: [{number, how, url}]}."""
        review = self._ready()
        return {'text': self.read('prs'),
                'prs': [{'number': n, 'how': how, 'url': PR_URL.format(n)}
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
            'markdown': walk.markdown(said, self.run, r.job.id, QA_PROXY)}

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

    # What the page shows.

    def ai(self):
        """{judge, analyst}: the names of the agents the review has, or None."""
        judge = self.review.judge if self.review else self.judge
        analyst = self.review.analyst if self.review else self.analyst
        return {'judge': name_of(judge), 'analyst': name_of(analyst)}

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
            writing=sorted(review.writing or ()) if review else [],
            waiting_for_ai=sorted(review.waiting_for_ai or ()) if review else [],
            agreed=agreed, groups=total)

    def groups(self):
        """[{number, ...}] of the review's groups, as the terminal numbers them and in the
        order it lists them (see describe_group)."""
        review = self._ready()
        return [describe_group(review, number, section, rs)
                for number, (section, rs) in review.numbered()]


# The runpage's sections, by key: the colours and words of what a group is.
KINDS = {key: (title, colour) for key, title, colour, _ in runpage.SECTIONS}
# What each is, in a word, for the badge of a row.
SHORT = {'caused': 'PR caused', 'suspected': 'PR maybe', 'regression': 'new', 'changed': 'new',
         'untested': 'new', 'confirmed-new': 'new', 'known': 'known', 'after-fix': 'known, fixed',
         'on-main': 'on main'}
# What show says in the terminal's words, said for the page's buttons.
IN_THE_BROWSER = (
    ('Press h (or type history) to show them.', 'Tick History to show them.'),
    ('press space ("not the PR")', 'use Not the PR'),
    ('Run judge (j) for a step-by-step explanation of why it is this.',
     'No agent has explained why it is this.'))
SECTION_TITLES = dict(report.SECTIONS)


def describe_group(review, number, section, rs):
    """A group of the review as the page shows it: its number, the section of the
    terminal's list it is in, what it is (kind, as the run page's colours say: a PR's,
    known, new...), its headline and row, its record, the PR under test that may have
    caused it, its jobs and whether they are agreed with."""
    r = rs[0]
    entries = [{'blamed': x.blamed, 'suspects': x.suspects, 'verdict': x.verdict,
                'baseline': x.baseline} for x in rs]
    kind = runpage.group_section(entries)
    problem = r.problem
    record = None
    if problem:
        link = problem.tracker or (f'{TRACKER}/issues/{problem.id}' if problem.id.isdigit()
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
        # For the AI's actions, in a later step: whether an agent has said anything of it.
        'told': any(x.agent or x.opinion or x.analysis or state.answers.get(x.job.id)
                    for x in rs)}


def pulpito_link(run):
    return f'{PULPITO}/{urllib.parse.quote(run)}/'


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
dialog pre{max-height:60vh;overflow:auto;white-space:pre-wrap;background:var(--bg);
  padding:10px;border-radius:6px}
body.rv-padded{padding-bottom:150px}
.rv-keys{color:var(--muted);font-size:12px;margin-top:10px}
@media(max-width:900px){.rv-cols{flex-direction:column}.rv-list{flex:none;width:100%}}
"""

BODY = """
<div id="panel" class="rv-panel" style="display:none"></div>
<div id="main" style="display:none">
 <div class="rv-head">
  <div class="grow"><div id="counts"></div><div class="rv-prog"><div id="prog"></div></div></div>
  <span id="ai" class="rv-ai"></span>
  <button class="btn sm" id="wikibtn" type="button">Wiki text</button>
  <button class="btn sm" id="retriage" type="button">Retriage</button>
  <button class="btn sm danger" id="close" type="button">Close review</button>
 </div>
 <div class="rv-cols">
  <div class="rv-list">
   <div class="rv-filters" id="filters"></div>
   <div class="rv-rows" id="rows"></div>
  </div>
  <div class="rv-detail" id="detail"></div>
 </div>
 <div class="rv-keys">Keys: up/down or j/k move, space agrees, enter shows the summary,
  + and - show and hide a group's jobs, ? shows all the jobs.</div>
</div>
<div class="rv-bar" id="bar" style="display:none"></div>
<dialog id="dlg"><div id="dlgtitle" style="font-weight:600;margin-bottom:8px"></div>
 <pre id="dlgtext"></pre>
 <div style="margin-top:10px;display:flex;gap:8px;justify-content:flex-end">
  <button class="btn sm" id="dlgcopy" type="button">Copy</button>
  <button class="btn sm" id="dlgclose" type="button">Close</button></div></dialog>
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
      var to = url || (tr ? 'https://tracker.ceph.com/issues/' + tr :
                       'https://github.com/ceph/ceph/pull/' + (pr || hash));
      return '<a href="' + to + '" target="_blank" rel="noopener">' + m + '</a>';
    });
  }
  function call(method, path, body) {
    var o = {method: method};
    if (body) { o.body = JSON.stringify(body); o.headers = {'Content-Type': 'application/json'}; }
    return fetch(base + path, o).then(function (r) {
      return r.text().then(function (t) {
        if (!r.ok) throw new Error(t || r.statusText);
        return t ? JSON.parse(t) : {};
      });
    });
  }
  function fail(e) { alert(e.message || e); }
  function group(n) { return S.groups.filter(function (g) { return g.number === n; })[0]; }
  function wanted(g, f) { return f === 'all' || (f === 'open' ? !g.agreed : g.to_look); }
  function visible() { return S.groups.filter(function (g) { return wanted(g, S.filter); }); }
  function dialog(title, text) {
    $('dlgtitle').textContent = title; $('dlgtext').textContent = text; $('dlg').showModal();
  }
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
  function panel(st) {
    var html = '';
    if (st.state === 'closed') {
      html = '<h2 style="margin-top:0">Review this run</h2>' +
        '<p>Opening reads the run\'s logs (from the cache, for those read before: it can ' +
        'take minutes for a run not read before), triages its failed jobs with the tree and ' +
        'the records, and keeps the review open here until you close it.</p>';
      if (st.judge && JUDGE_ON_OPEN)
        html += '<p class="rv-note">Your settings ask the judge (' + esc(st.judge) +
          ') about the groups the tree cannot decide when a review opens, as the terminal ' +
          'does. The review in the browser does not ask any AI yet: those groups stay as the ' +
          'tree and the records found them.</p>';
      html += '<button class="btn blue lg" id="openbtn" type="button">Open the review</button>';
    } else if (st.state === 'loading') {
      html = '<h2 style="margin-top:0">Opening the review...</h2><pre id="out"></pre>';
    } else if (st.state === 'failed') {
      html = '<h2 style="margin-top:0">The review could not be opened</h2><p>' + esc(st.error) +
        '</p><pre>' + esc(st.loading) + '</pre>' +
        '<button class="btn blue" id="openbtn" type="button">Try again</button>';
    } else if (st.state === 'elsewhere') {
      html = '<h2 style="margin-top:0">This review is open elsewhere</h2><p>It is open ' +
        esc(st.elsewhere) + '.</p><p>Only one place at a time can work on a run\'s review. ' +
        'Close it there first (leave the terminal review with q, or press Close review in ' +
        'the other page), then try again.</p>' +
        '<button class="btn blue" id="openbtn" type="button">Try again</button>';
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
  function drawRows() {
    var html = '';
    visible().forEach(function (g) {
      html += '<div class="rv-row' + (g.number === S.chosen ? ' sel' : '') + '" data-n="' +
        g.number + '"><input type="checkbox" data-agree="' + g.number + '"' +
        (g.agreed ? ' checked' : '') + ' title="Agree with this result">' +
        '<span class="num">' + g.number + '</span>' + badge(g) +
        '<span class="head" title="' + esc(g.headline) + '">' + esc(g.headline) + '</span>' +
        '<span class="jobs">' + g.jobs.length + ' job' + (g.jobs.length === 1 ? '' : 's') +
        '</span>' + (g.record ? '<a href="' + esc(g.record.link) + '" target="_blank" ' +
          'rel="noopener" title="' + esc(g.record.title) + '">' + esc(g.record.label) +
          '</a>' : '') + '</div>';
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
        x[1] + ' ' + n + '</button>';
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
    if (t.tagName === 'A') return;
    var row = t.closest('.rv-row');
    if (row) choose(+row.dataset.n);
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
    var h = '<div><b>Group ' + g.number + '</b> ' + badge(g) + '</div>' +
      '<p style="margin:6px 0 12px">' + link(g.headline) + '</p><div class="rv-acts">' +
      '<button class="btn ' + (g.agreed ? '' : 'green') + '" id="agree" type="button">' +
      (g.agreed ? 'Not agreed after all' : 'Agree') + '</button>';
    if (g.suspect)
      h += '<button class="btn" id="notpr" type="button">' +
        (g.agreed ? 'Back to maybe the PR' : 'Not the PR') + '</button>';
    h += '</div>';
    if (g.suspect)
      h += '<p class="rv-note">' + esc(g.suspect.pr) + ', a PR under test, changes ' +
        esc(g.suspect.path) + ', which these jobs ran. Not the PR says you checked that it ' +
        'did not cause them: they stay ' + esc(g.suspect.placed) + ', and the wiki lists ' +
        esc(g.suspect.pr) + ' as unrelated.</p>';
    h += '<div class="rv-tabs">';
    [['summary', 'Summary'], ['files', 'Files'], ['prs', 'PRs']].forEach(function (t) {
      h += '<button data-tab="' + t[0] + '" class="' + (S.tab === t[0] ? 'on' : '') + '">' +
        t[1] + '</button>';
    });
    d.innerHTML = h + '</div><div id="tabbody"></div>';
    $('agree').onclick = function () { tick({group: g.number, on: !g.agreed}); };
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
      fetch(base + path).then(function (r) {
        return r.ok ? r.json() : r.text().then(function (t) { throw new Error(t); });
      }).then(then, function (e) { show('<p>' + esc(e.message) + '</p>'); });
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

  // The header and the bar of the work in hand.
  function drawHead() {
    var st = S.status;
    $('counts').innerHTML = '<b>' + st.agreed + '</b> of <b>' + st.groups +
      '</b> groups agreed';
    $('prog').style.width = (st.groups ? 100 * st.agreed / st.groups : 0) + '%';
    var ai = [st.judge ? 'judge ' + st.judge : '', st.analyst ? 'analyst ' + st.analyst : '']
      .filter(Boolean).join(', ');
    $('ai').textContent = ai ? 'AI: ' + ai : 'AI off';
    $('ai').title = ai ? 'The review\'s agents. This page does not ask them yet.' :
      'Set a judge or an analyst with qa_triage setup';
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
  function reload() {
    return fetch(base + '/groups').then(function (r) { return r.json(); }).then(function (gs) {
      S.groups = gs;
      if (S.chosen == null || !group(S.chosen)) S.chosen = gs.length ? gs[0].number : null;
      S.text = {}; drawRows(); drawDetail();
      return call('GET', '/status').then(function (s) { S.status = s; drawHead(); });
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
          drawHead(); drawBar();
          if (!before || before.state !== 'ready' || S.finished !== st.finished) {
            S.finished = st.finished; reload();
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
    call('POST', '/close').then(function () { S.groups = []; S.chosen = null; poll(0); }, fail);
  };

  // Keys, unless a person is typing, or a dialog is open.
  document.addEventListener('keydown', function (e) {
    var t = e.target, tag = t && t.tagName;
    if (tag === 'INPUT' && t.type !== 'checkbox' || tag === 'TEXTAREA' || tag === 'SELECT' ||
        e.ctrlKey || e.metaKey || e.altKey || $('dlg').open ||
        $('main').style.display === 'none') return;
    var vis = visible(), at = vis.findIndex(function (g) { return g.number === S.chosen; });
    var k = e.key, g = group(S.chosen);
    if (k === 'ArrowDown' || k === 'j') { if (at < vis.length - 1) choose(vis[at + 1].number); }
    else if (k === 'ArrowUp' || k === 'k') { if (at > 0) choose(vis[at - 1].number); }
    else if (k === ' ' && g) tick({group: g.number, on: !g.agreed});
    else if (k === 'Enter') { S.tab = 'summary'; drawDetail(); }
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


def review_page(run, info):
    """The page of the review of run, whatever state it is in: it asks the host's
    status as it goes. info, {judge_on_open}, is from the settings."""
    import html
    import json

    from . import serve
    short = html.escape(run.split('-')[0])
    page = f'/runs/{urllib.parse.quote(runpage.page_name(run))}'
    heading = (f'<h1><a href="/index.html#runs">Runs</a> / <a href="{page}">{short}</a> / '
               f'review</h1><p><a href="{html.escape(pulpito_link(run))}" target="_blank" '
               f'rel="noopener">{html.escape(run)}</a> &middot; <a href="{page}">the run\'s '
               'report</a></p>')
    data = (f'var RUN = {json.dumps(run)}; var JUDGE_ON_OPEN = '
            f'{json.dumps(bool(info.get("judge_on_open")))};').replace('</', '<\\/')
    return serve._served(f'Review of {run}', heading, BODY, data + SCRIPT, STYLE, 'runs')
