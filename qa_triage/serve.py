"""qa_triage serve: the library's index (index.py) as a web site on this computer, with
a box to triage a run.

The run, as a person names it (a QA tracker issue, a pulpito run or branch URL, or a
run's name), is triaged by qa_triage run in a process of its own, with the settings
serve was given: the config's judge, or serve's --judge (none for no AI). Its page
shows how it goes, and then the run's page (runpage.py).

The server listens on this computer only (127.0.0.1), but any page open in the same
browser can send it requests. It takes those that triage, write or push only from its
own pages: each serve makes a token as it starts, puts it in every page it serves, and
takes no POST without it; what does any of those is a POST; and a request that names
another host (DNS rebinding) or comes from another site's page is refused."""

import glob
import hmac
import html
import secrets
import shutil
import itertools
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import index, marks, quick, runpage, webreview
from .sources import list_jobs, list_runs

# The most runs triaged at once; the others wait for a turn.
AT_ONCE = 2
REPORT = re.compile(r'^Report: (.+)/report\.md$', re.M)
TYPES = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8'}
TOP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# What qa_triage run says as it goes, which shows how far it got.
TOTAL = re.compile(r'^(\d+) [a-z ]+ jobs in (\S+)$', re.M)
FROM_ISSUE = re.compile(r'^Tracker issue \d+ .*: (\S+), from ', re.M)
COMPARED = re.compile(r'^(Compared with|Could not find|Comparing with|No runs of)', re.M)
VERDICT = re.compile(r'^(\d+) (duplicate|probable-duplicate|seen-after-fix|ambiguous|new)\b',
                     re.M)
ERROR = re.compile(r'^(error: .*|[\w.]+(?:Error|Exception): .*)$', re.M)
# What stopped a triage, as people read it: (kind, a few words), the first that finds
# its error. The error itself is in the log.
FAILURES = [
    ('network', re.compile(r'URLError|SSL|EOF|Connection|timed out|Timeout|HTTP Error 5\d\d|'
                           r'does not answer|unreachable', re.I),
     'Network: the lab\'s servers did not answer'),
    ('several', re.compile(r'has \d+ runs|points at \d+ runs|lists \d+ runs'),
     'Several runs: name one of them'),
    ('missing', re.compile(r'names no run|points at no run|no runs|HTTP Error 404|'
                           r'not a run name|cannot read tracker issue', re.I),
     'Run not found'),
]


def failure(error):
    """(kind, a few words) of what stopped a triage, from its error (FAILURES)."""
    for kind, regex, words in FAILURES:
        if regex.search(error or ''):
            return kind, words
    return 'stopped', 'The triage stopped'


# The statuses of a job that has not finished yet.
UNFINISHED = ('running', 'queued', 'waiting')

STEPS = ['Find the run', 'List its failed jobs', 'Compare with main',
         'Read the logs and triage', 'Sort the failures']


class Task:
    """A run being triaged: what the person gave, its log, and how it went."""

    def __init__(self, number, arg, log):
        self.number, self.arg, self.log = number, arg, log
        self.started = time.time()
        self.ended = None
        self.state = 'waiting'
        self.run = None
        self.code = None
        # When the progress was first asked for with jobs triaged, and how many: the
        # pace from then on says how long the rest take.
        self.paced = None
        self.error = None
        # The quick look's: {status: jobs}, and the failed jobs' entries.
        self.statuses, self.entries = None, None
        # How many jobs the last deep triage read, of those that failed since the one
        # before; None if it read them all.
        self.fresh = None

    def text(self):
        try:
            with open(self.log, errors='replace') as f:
                return f.read()
        except OSError:
            return ''

    def tail(self, lines=40):
        return ''.join(self.text().splitlines(True)[-lines:])

    def progress(self):
        """How far the triage got, from what it said: for its page."""
        text = self.text()
        total = TOTAL.findall(text)
        run = self.run or (total[-1][1] if total else None) or \
            next(iter(FROM_ISSUE.findall(text)), None)
        verdicts = [v for _, v in VERDICT.findall(text)]
        counts = {}
        for verdict in verdicts:
            counts[verdict] = counts.get(verdict, 0) + 1
        found = [bool(run), bool(total), bool(COMPARED.search(text) or verdicts),
                 bool(total) and len(verdicts) >= int(total[-1][0]),
                 self.state == 'done']
        step = found.index(False) if False in found else len(STEPS)
        took = (self.ended or time.time()) - self.started
        left = None
        if total and verdicts and step == 3:
            if not self.paced:
                self.paced = (time.time(), len(verdicts))
            since, then = self.paced
            if len(verdicts) > then and time.time() > since:
                rate = (len(verdicts) - then) / (time.time() - since)
                left = int((int(total[-1][0]) - len(verdicts)) / rate)
        errors = ERROR.findall(text)
        error = self.error or (errors[-1] if errors and self.state == 'failed' else None)
        kind, words = failure(error) if self.state == 'failed' else (None, None)
        return {'failure': kind, 'failure_words': words,'state': self.state, 'step': step, 'steps': STEPS, 'run': run,
                'total': int(total[-1][0]) if total else None, 'done': len(verdicts),
                'counts': counts, 'took': int(took), 'left': left,
                'error': error,
                'page': f'runs/{runpage.page_name(self.run)}' if self.run else None}


def finished(statuses):
    """True if every job of a run ({status: jobs}) has finished: no more can fail."""
    return bool(statuses) and not any(statuses.get(s) for s in UNFINISHED)


def quick_file():
    return 'quick.json'


def _load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


class Site:
    """The site's files in a directory, and the runs triaged and being triaged."""

    def __init__(self, problems, directory, runs_dir, command, source=index.SOURCE,
                 baseline=None, proposal=None, review_args=None):
        self.problems, self.directory, self.runs_dir = problems, directory, runs_dir
        # Where the base branch's runs' jobs are kept, as a full triage keeps them.
        self.baseline = baseline
        # Where the marks are committed, to be pushed and proposed (proposal.py).
        self.proposal = proposal
        # qa_triage's command line before its command, as run takes it.
        self.command = command
        self.source = source
        # The args of the qa_triage that serves, after its setup, which a run's review
        # is made from (webreview.review_args); None: no review can be opened.
        self.review_args = review_args
        # {run: its ReviewHost}, for each run opened for review; and how a host builds
        # its review and its agents (webreview.ReviewHost), None for as qa_triage review.
        self.reviews, self.review_build, self.review_agents = {}, None, None
        self.closed_ai = None
        self.reviews_lock = threading.Lock()
        self.tasks = {}
        self.numbers = itertools.count(1)
        self.turns = threading.Semaphore(AT_ONCE)
        self.lock = threading.Lock()

    def triaged(self):
        """[(run, its entries, {status: jobs} or None)] of every run looked at or
        triaged here: its full triage's results.json if it has one, else its quick
        look's quick.json."""
        found = []
        for folder in sorted(glob.glob(os.path.join(self.runs_dir, '*'))):
            looked = _load(os.path.join(folder, quick_file()))
            results = _load(os.path.join(folder, 'results.json'))
            if results is None and looked is None:
                continue
            entries = results if results is not None else looked['entries']
            deep = results is not None
            if deep and looked:
                # Read in full only if every job failed when it was looked at was read.
                read = {str(e['job']) for e in results}
                if any(str(e['job']) not in read for e in looked.get('entries') or []):
                    deep = 'partly'
            found.append((os.path.basename(folder), marks.attach(entries, marks.load(folder)),
                          (looked or {}).get('statuses'), deep))
        return found

    def folder_of(self, run):
        """The folder of a run triaged here, or None."""
        if not run or '/' in run or run.startswith('.'):
            return None
        folder = os.path.join(self.runs_dir, run)
        return folder if os.path.isdir(folder) else None

    def entries_of(self, run):
        """The entries of a run triaged here, with their marks: its full triage's, else
        its quick look's."""
        folder = self.folder_of(run)
        if not folder:
            return []
        found = _load(os.path.join(folder, 'results.json'))
        if found is None:
            found = (_load(os.path.join(folder, quick_file())) or {}).get('entries') or []
        return marks.attach(found, marks.load(folder))

    def mark(self, run, jobs, said):
        """Mark jobs of run as a person said ({what, links, note, by}, or {clear}):
        ([], the run page's address), or ([what is wrong], None)."""
        folder = self.folder_of(run)
        known = {str(e['job']) for e in self.entries_of(run)}
        jobs = [str(j) for j in jobs if str(j) in known]
        if not folder or not jobs:
            return ['No such run or jobs'], None
        if said.get('clear'):
            mark = None
        else:
            mark, wrong = marks.check(said.get('what'), said.get('links') or [],
                                      said.get('note') or '', said.get('by') or '')
            if wrong:
                return wrong, None
        chosen = [e for e in self.entries_of(run) if str(e['job']) in jobs]
        with self.lock:
            marks.save(folder, jobs, mark)
            if self.proposal:
                try:
                    self.proposal.commit(run, chosen, mark, self.problems)
                except (RuntimeError, OSError) as e:
                    return [f'Kept here, but not committed: {e}'], None
        self.make()
        return [], f'/runs/{urllib.parse.quote(runpage.page_name(run))}#job-{jobs[0]}'

    def fill(self):
        """Look quickly at the runs triaged here before with no look kept, for their
        jobs by status: in the background, then make the site again."""
        def look():
            for folder in sorted(glob.glob(os.path.join(self.runs_dir, '*'))):
                if os.path.exists(os.path.join(folder, 'results.json')) and \
                        not os.path.exists(os.path.join(folder, quick_file())):
                    try:
                        self._keep(os.path.basename(folder),
                                   *quick.look(os.path.basename(folder), self.problems,
                                               list_jobs, list_runs, self.baseline))
                    except Exception:  # noqa: BLE001 - the run is listed without them
                        continue
            self.make()
        threading.Thread(target=look, daemon=True).start()

    def _keep(self, run, statuses, entries, near):
        folder = os.path.join(self.runs_dir, run)
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, quick_file()), 'w') as f:
            json.dump({'statuses': statuses, 'entries': entries, 'near': near}, f, indent=1)

    def task_of_run(self, run):
        """The task of run: the newest one, or a new one for a run looked at before
        this server started, with its quick look."""
        with self.lock:
            mine = [t for t in self.tasks.values() if t.run == run]
            if mine:
                return mine[-1]
            number = next(self.numbers)
            task = Task(number, run, os.path.join(self.directory, 'tasks', f'{number}.log'))
            task.run = run
            looked = _load(os.path.join(self.runs_dir, run, quick_file())) or {}
            task.statuses, task.entries = looked.get('statuses'), looked.get('entries')
            task.state = 'looked'
            self.tasks[number] = task
        os.makedirs(os.path.dirname(task.log), exist_ok=True)
        open(task.log, 'w').close()
        return task

    # The review of a run, in the browser (webreview.py).

    def review_open(self, run):
        """The host of run's review, if it is open or loading; else None."""
        host = self.reviews.get(run)
        return host if host and host.busy() else None

    def reviewing(self, run):
        """True if run is open for review here: its deep triage is the review's Retriage."""
        return bool(self.review_open(run))

    def review_info(self):
        """What the page of a review that is not open says of the settings: whether the
        judge is asked as a review opens."""
        settings = getattr(self.review_args, 'settings', None) or {}
        return {'judge_on_open': bool(settings.get('judge_on_open'))}

    def review_host(self, run):
        """The host of run's review, made if there is none: it is not opened until it
        is told to. HostError if no review can be made, or no run has the name."""
        if not self.folder_of(run):
            raise webreview.HostError(f'No such run: {run}', 404)
        if self.review_args is None:
            raise webreview.HostError('This server has no settings to review a run with.', 501)
        with self.reviews_lock:
            if run not in self.reviews:
                self.reviews[run] = webreview.ReviewHost(
                    run, self.review_args, self.problems, self.review_build,
                    self.review_agents, mark=lambda jobs, said: self.mark(run, jobs, said),
                    folder=self.folder_of(run))
            return self.reviews[run]

    def review_status(self, run):
        """The status of run's review: closed, if no host has it."""
        if not self.folder_of(run):
            raise webreview.HostError(f'No such run: {run}', 404)
        host = self.reviews.get(run)
        if host:
            return host.status()
        if self.closed_ai is None:
            # The settings' agents, as a review of any run would have them: made once.
            self.closed_ai = {'judge': None, 'analyst': None}
            if self.review_args is not None:
                try:
                    made = webreview.review_args(self.review_args, run)
                    self.closed_ai = dict(zip(('judge', 'analyst'), map(
                        webreview.name_of,
                        (self.review_agents or webreview.default_agents)(made))))
                except (ValueError, KeyError, TypeError, AttributeError):
                    pass
        return dict(self.closed_ai, run=run, state='closed', groups=0, agreed=0)

    def close_review(self, run):
        """Close run's review, if it is open: HostError if it is at work."""
        host = self.reviews.get(run)
        if host:
            host.close()
            with self.reviews_lock:
                self.reviews.pop(run, None)

    def close_reviews(self):
        """Close every review, as serve stops: the locks go with the process anyway."""
        for host in list(self.reviews.values()):
            host.shutdown()

    def make(self):
        with self.lock:
            index.write(self.problems, self.directory, self.source, triage='local',
                        runs=self.triaged())

    def start(self, arg):
        """The task that triages the run arg names: one already at it, or a new one."""
        with self.lock:
            for task in self.tasks.values():
                if task.arg == arg and task.state in ('waiting', 'running'):
                    return task
            number = next(self.numbers)
            task = Task(number, arg, os.path.join(self.directory, 'tasks', f'{number}.log'))
            self.tasks[number] = task
        os.makedirs(os.path.dirname(task.log), exist_ok=True)
        # A log of an earlier server's task of the same number is not this one's.
        open(task.log, 'w').close()
        threading.Thread(target=self._look, args=(task,), daemon=True).start()
        return task

    def _look(self, task):
        """Look at the run quickly, from pulpito (quick.py), and keep what it found."""
        from .cli import the_run
        task.state = 'looking'
        try:
            # Of a branch's or an issue's several runs, the newest.
            task.run = the_run(task.arg, lambda runs: runs[0], say=lambda *a: None)
            statuses, entries, near = quick.look(task.run, self.problems, list_jobs,
                                                 list_runs, self.baseline)
        except Exception as e:  # noqa: BLE001 - shown on the page, as the triage's are
            task.error, task.state = f'{type(e).__name__}: {e}', 'failed'
            return
        self._keep(task.run, statuses, entries, near)
        task.statuses, task.entries = statuses, entries
        task.state = 'looked'
        self.make()

    def deep(self, task, again=False):
        """Triage the task's run in full, reading its jobs' logs: only the jobs that
        failed since its last triage, or, again, every failed job, with the library as it
        is now (the logs read before are in the cache, and not downloaded again)."""
        with self.lock:
            if task.state not in ('looked', 'failed', 'done'):
                return task
            task.state, task.started, task.ended, task.paced = 'waiting', time.time(), None, None
            task.again = again
            task.error = None
        threading.Thread(target=self._triage, args=(task,), daemon=True).start()
        return task

    def describe(self, task):
        """A task, as the home page's table of runs shows it."""
        sections = runpage.summary(task.entries) if task.entries else {}
        return dict(task.progress(), number=task.number, arg=task.arg,
                    statuses=task.statuses, sections=sections, fresh=task.fresh,
                    finished=finished(task.statuses),
                    page=f'runs/{runpage.page_name(task.run)}' if task.run and
                    task.statuses is not None else None)

    def _fresh(self, task):
        """Look at the task's run again on pulpito, for the jobs that failed since:
        [ids of its failed and dead jobs its full triage has not read yet], or None if
        it has none yet (all are to be read)."""
        statuses, entries, near = quick.look(task.run, self.problems, list_jobs,
                                             list_runs, self.baseline)
        self._keep(task.run, statuses, entries, near)
        task.statuses, task.entries = statuses, entries
        done = _load(os.path.join(self.runs_dir, task.run, 'results.json'))
        if done is None:
            return None
        read = {str(e['job']) for e in done}
        return [str(e['job']) for e in entries if str(e['job']) not in read]

    def _triage(self, task):
        with self.turns:
            task.state = 'running'
            with open(task.log, 'w') as log:
                jobs, out = None, None
                if task.run:
                    try:
                        jobs = self._fresh(task)
                    except Exception as e:  # noqa: BLE001 - the triage finds it again
                        log.write(f'Could not look at the run again: {e}\n')
                if getattr(task, 'again', False):
                    log.write('Every failed job is triaged again, with the library as it '
                              'is now.\n')
                    jobs = None
                if jobs == []:
                    log.write('No job failed since the last triage.\n')
                    task.code, task.ended, task.state = 0, time.time(), 'done'
                    task.fresh = 0
                    return
                command = [sys.executable, '-m', 'qa_triage', *self.command, 'run',
                           task.run or task.arg]
                if jobs:
                    # Only the jobs that failed since: those triaged before are not read
                    # again, and their results are kept.
                    out = os.path.join(self.directory, 'tasks', f'{task.number}.out')
                    shutil.rmtree(out, ignore_errors=True)
                    command += ['--jobs', ','.join(jobs), '--out', out]
                    log.write(f'{len(jobs)} jobs failed since the last triage: '
                              f'{", ".join(jobs)}\n')
                    log.flush()
                try:
                    task.code = subprocess.call(
                        command, cwd=TOP, stdout=log, stderr=subprocess.STDOUT,
                        stdin=subprocess.DEVNULL, env=dict(os.environ, PYTHONUNBUFFERED='1'))
                except OSError as e:
                    log.write(f'error: {e}\n')
                    task.code = 1
        task.ended = time.time()
        found = REPORT.findall(task.text())
        if task.code == 0 and found:
            if out:
                self._merge(task.run, os.path.join(out, 'results.json'))
            else:
                task.run = os.path.basename(found[-1])
            task.fresh = len(jobs) if jobs else None
            task.state = 'done'
            self.make()
        else:
            task.state = 'failed'

    def _merge(self, run, path):
        """Add the results at path, of the jobs that failed since, to the run's."""
        added = _load(path) or []
        where = os.path.join(self.runs_dir, run, 'results.json')
        with self.lock:
            kept = {str(e['job']): e for e in _load(where) or []}
            kept.update({str(e['job']): e for e in added})
            with open(where + '.new', 'w') as f:
                json.dump(list(kept.values()), f, indent=1)
            os.replace(where + '.new', where)


PROGRESS_STYLE = """
.stepper{display:flex;margin:28px 0 8px}
.step{flex:1;text-align:center;position:relative;color:var(--muted);font-size:13px}
.step:before{content:'';position:absolute;top:15px;left:-50%;width:100%;height:3px;background:var(--line);z-index:-1}
.step:first-child:before{display:none}
.step .dot{display:flex;width:32px;height:32px;border-radius:50%;align-items:center;justify-content:center;
  background:#fff;border:3px solid var(--line);font-weight:600;margin:0 auto 6px;color:var(--muted)}
.step.done .dot{background:#1a7f37;border-color:#1a7f37;color:#fff}.step.done:before{background:#1a7f37}
.step.now .dot{border-color:#0969da;color:#0969da;animation:pulse 1.2s infinite}.step.now{color:var(--fg);font-weight:600}
.step.fail .dot{background:#cf222e;border-color:#cf222e;color:#fff}
@keyframes pulse{0%{box-shadow:0 0 0 0 rgba(9,105,218,.5)}100%{box-shadow:0 0 0 10px rgba(9,105,218,0)}}
.progress{height:22px;background:var(--bg);border-radius:11px;overflow:hidden;margin:24px 0 8px;border:1px solid var(--line)}
.progress div{height:100%;background:linear-gradient(90deg,#0969da,#54aeff);transition:width .6s;width:0}
.meta{display:flex;justify-content:space-between;color:var(--muted)}
.live{display:flex;gap:12px;margin:20px 0}
.live div{flex:1;border:1px solid var(--line);border-radius:8px;padding:10px 14px}
.live .big{font-size:26px}
.failbox{border:1px solid #cf222e;background:#ffebe9;border-radius:8px;padding:12px 16px;margin:16px 0}
.failbox svg{vertical-align:middle;margin-right:6px}
pre#log{display:none;background:#0d1117;color:#e6edf3;padding:12px;border-radius:6px;white-space:pre-wrap;
  max-height:480px;overflow:auto;font-size:12px}
"""

PROGRESS_SCRIPT = """
(function () {
  var n = NUMBER, steps = document.querySelectorAll('.step'), shown = false;
  var colours = {duplicate: '#1a7f37', 'probable-duplicate': '#1a7f37', 'seen-after-fix': '#8250df',
                 ambiguous: '#bf8700', 'new': '#e16f24'};
  function time(s) { return s >= 60 ? Math.floor(s / 60) + ' min ' + (s % 60) + ' s' : s + ' s'; }
  function set(id, text) { document.getElementById(id).textContent = text; }
  function log() {
    fetch('/task/' + n + '.log').then(function (r) { return r.text(); }).then(function (t) {
      var pre = document.getElementById('log'); pre.textContent = t; pre.scrollTop = pre.scrollHeight;
    });
  }
  document.getElementById('showlog').addEventListener('click', function () {
    shown = !shown;
    document.getElementById('log').style.display = shown ? 'block' : 'none';
    this.querySelector('.lbl').textContent = shown ? 'Hide the detailed log' :
        'Show the detailed log';
    this.classList.toggle('on', shown);
    if (shown) log();
  });
  function tick() {
    fetch('/task/' + n + '.json').then(function (r) { return r.json(); }).then(function (p) {
      steps.forEach(function (el, i) {
        el.className = 'step' + (i < p.step ? ' done' : i === p.step ?
            (p.state === 'failed' ? ' fail' : ' now') : '');
      });
      if (p.run) set('run', p.run);
      var total = p.total || 0, done = p.done || 0;
      var part = p.state === 'done' ? 100 : total ? Math.round(100 * done / total) : 0;
      document.querySelector('.progress div').style.width = part + '%';
      set('jobs', total ? done + ' of ' + total + ' jobs triaged' : (p.state === 'failed' ? '' : 'Finding the failed jobs...'));
      set('time', time(p.took) + (p.left != null ? ', about ' + time(p.left) + ' left' : ''));
      var known = (p.counts.duplicate || 0) + (p.counts['probable-duplicate'] || 0);
      set('known', known); set('fresh', p.counts['new'] || 0);
      set('after', p.counts['seen-after-fix'] || 0); set('waiting', Math.max(total - done, 0));
      var bar = document.getElementById('mix');
      bar.innerHTML = Object.keys(p.counts).map(function (k) {
        return '<span title="' + k + ' ' + p.counts[k] + '" style="flex:' + p.counts[k] +
            ';background:' + (colours[k] || '#8c959f') + '"></span>';
      }).join('');
      if (shown) log();
      if (p.state === 'done' && p.page) { location.href = '/' + p.page; return; }
      if (p.state === 'failed') {
        var box = document.getElementById('fail'); box.style.display = 'block';
        document.getElementById('failicon').innerHTML = ICONS[p.failure] || ICONS.stopped;
        set('why', p.failure_words || 'The triage stopped');
        box.title = p.error || '';
        return;
      }
      setTimeout(tick, 2000);
    }).catch(function () { setTimeout(tick, 4000); });
  }
  tick();
})();
"""


def _served(title, heading, body, script, style, active):
    """A page serve makes as it is asked for, in the site's frame."""
    page = index._page(title, heading, body, '', script, root='/', active=active)
    return page.replace('</style>', style + '</style>', 1)


CHANGES_STYLE = """
.branchbox{display:flex;gap:18px;align-items:center;border:1px solid var(--line);border-radius:10px;padding:14px 18px;
  background:linear-gradient(90deg,#f1f8ff,#fff)}
.branchbox .n{font-size:34px;font-weight:700;color:#0550ae;min-width:48px;text-align:center}
.branchbox .meta div{margin:2px 0}.branchbox .pushbtn{margin-left:auto}
.timeline{position:relative;margin:22px 0 0 10px;padding-left:24px;border-left:2px solid var(--line)}
.commit{position:relative;border:1px solid var(--line);border-radius:8px;margin:0 0 14px;background:#fff}
.commit:before{content:'';position:absolute;left:-32px;top:14px;width:12px;height:12px;border-radius:50%;
  background:#fff;border:3px solid #0550ae}
.commit>summary{list-style:none;cursor:pointer;padding:10px 14px;display:flex;gap:10px;align-items:center}
.commit>summary::-webkit-details-marker{display:none}.commit>summary code{color:var(--muted)}
.commit>summary .when{margin-left:auto;color:var(--muted);font-size:12px;white-space:nowrap}
.commit .cbody{padding:0 14px 12px}.commit pre.msg{white-space:pre-wrap;font-size:13px;background:var(--bg);padding:10px;border-radius:6px}
pre.diff{font-size:12px;line-height:1.45;overflow:auto;border:1px solid var(--line);border-radius:6px;padding:8px 0;max-height:520px}
pre.diff span{display:block;padding:0 12px}pre.diff .add{background:#e6ffec;color:#116329}
pre.diff .del{background:#ffebe9;color:#82071e}pre.diff .hunk{color:#0550ae;background:#ddf4ff}
.empty{border:2px dashed var(--line);border-radius:10px;padding:40px;text-align:center;color:var(--muted)}
.history td{font-size:13px}.said{margin:12px 0;padding:10px 14px;border-radius:8px;background:#dafbe1;border:1px solid #1a7f37;
  animation:rise .35s ease-out both}.said.warn{background:#fff8c5;border-color:#d4a72c}
.empty svg{display:block;margin:0 auto 10px;color:#8c959f}
"""

CHANGES_SCRIPT = """
(function () {
  var push = document.getElementById('push');
  if (!push) return;
  push.addEventListener('click', function () {
    if (!confirm('Push ' + push.dataset.n + ' change(s) as ' + push.dataset.branch +
                 ' and open a pull request?')) return;
    push.disabled = true; push.classList.add('busy');
    push.querySelector('.lbl').textContent = 'Pushing...';
    fetch('/push', {method: 'POST'}).then(function (r) { return r.json(); }).then(function () {
      location.reload();
    });
  });
})();
"""


def _diff(text):
    rows = []
    for line in text.splitlines():
        kind = ('hunk' if line.startswith('@@') else
                'add' if line.startswith('+') and not line.startswith('+++') else
                'del' if line.startswith('-') and not line.startswith('---') else '')
        rows.append(f'<span class="{kind}">{html.escape(line) or " "}</span>')
    return f'<pre class="diff">{"".join(rows)}</pre>'


def _linked(text):
    return re.sub(r'https://[^\s<]+', lambda m: f'<a href="{m.group(0)}">{m.group(0)}</a>',
                  html.escape(text))


def changes_page(proposal):
    """The changes the marks made, committed and not pushed yet, with their diffs; the
    button that pushes them and opens a pull request; and what was pushed before."""
    status = proposal.status()
    commits = proposal.commits()
    if commits:
        top = (f'<div class="branchbox"><div class="n">{len(commits)}</div><div class="meta">'
               f'<div><b>{"change" if len(commits) == 1 else "changes"} not pushed yet</b></div>'
               f'<div class="muted">branch <code>{html.escape(status["branch"])}</code>, from '
               f'<code>{html.escape(status.get("base") or "")}</code></div>'
               f'<div class="muted">in <code>{html.escape(status["tree"])}</code></div></div>'
               f'<button class="btn blue lg pushbtn" id="push" type="button" data-n="{len(commits)}" '
               f'data-branch="{html.escape(status["branch"])}">{index.UI_ICONS["push"]}'
               '<span class="lbl">Push and open a PR</span></button></div>')
        items = ''.join(
            f'<details class="commit"{" open" if n == 0 else ""}><summary><code>'
            f'{html.escape(c["id"])}</code><b>{html.escape(c["subject"])}</b>'
            f'<span class="when">{html.escape(c["when"])}</span></summary><div class="cbody">'
            f'<pre class="msg">{_linked(c["body"])}</pre>{_diff(c["diff"])}</div></details>'
            for n, c in enumerate(commits))
        top += f'<div class="timeline">{items}</div>'
    else:
        top = ('<div class="empty"><svg width="40" height="40" viewBox="0 0 24 24" fill="none" '
               'stroke="currentColor" stroke-width="1.6" stroke-linecap="round" '
               'stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/>'
               '<path d="M8 12.5l2.5 2.5L16 9.5"/></svg><b>No change waits to be pushed.</b><br>Mark a failure with '
               'Triage on a run\'s page: each mark is committed here.</div>')
    if status.get('said') and status.get('pushed'):
        warn = ' warn' if 'Could not' in status['said'] else ''
        top = f'<div class="said{warn}">{_linked(status["said"])}</div>' + top
    history = status.get('history') or []
    if history:
        top += ('<h2>Pushed before</h2><table class="history"><tr><th>When</th><th>Branch</th>'
                '<th>Changes</th><th>What was done</th></tr>' + ''.join(
                    f'<tr><td class="nowrap">{html.escape(h["when"])}</td><td><code>'
                    f'{html.escape(h["branch"])}</code></td><td class="n">{h.get("changes", "")}'
                    f'</td><td>{_linked(h["said"])}</td></tr>' for h in history) + '</table>')
    heading = ('<h1>Changes</h1><p>What people found the failed jobs to be, as commits to the '
               'library\'s settled jobs, for a pull request.</p>')
    return _served('Changes: qa_triage', heading, top, CHANGES_SCRIPT, CHANGES_STYLE, 'changes')


START_SCRIPT = """
document.getElementById('start').addEventListener('click', function (e) {
  e.target.disabled = true;
  fetch('/triage?run=' + encodeURIComponent(RUN),
        {method: 'POST', headers: {Accept: 'application/json'}})
    .then(function (r) { return r.json(); })
    .then(function (t) { location.href = '/task/' + t.number; })
    .catch(function () { e.target.disabled = false; });
});
"""


def start_page(arg):
    """The page a link to /triage?run=arg opens: the run, and a button that triages it.
    A link (from a bookmark, another page or another site) triages nothing by itself."""
    heading = '<h1><a href="/index.html#runs">Runs</a> / triage a run</h1>'
    body = (f'<p>Triage <b>{html.escape(arg)}</b>?</p>'
            f'<p class="muted">It is looked at first from pulpito alone, in seconds; then its '
            'failed jobs\' logs can be read, with the settings serve was started with.</p>'
            f'<div class="actions"><button class="btn green lg" id="start" type="button">'
            f'{index.UI_ICONS["play"]}Triage run</button>'
            '<a class="btn lg" href="/">Cancel</a></div>')
    script = f'var RUN = {json.dumps(arg)};'.replace('</', '<\\/') + START_SCRIPT
    return _served(f'Triage {arg}', heading, body, script, PROGRESS_STYLE, 'runs')


# Put in every page serve serves: its token, and fetch() sending it with each request
# to serve itself (and none to another site), so that serve's own pages can do, and
# read through the review's API, what other pages cannot. Each start of serve makes a
# new token, so a page left open across a restart is refused: it then says so, with a
# button to load it again, rather than leave the person with "Forbidden".
GUARD = ('<meta name="qa-token" content="{token}"><script>(function () {{'
         'var t = document.querySelector(\'meta[name="qa-token"]\').content, f = window.fetch;'
         'function stale() {{ if (document.getElementById("qa-stale")) return;'
         'var d = document.createElement("div"); d.id = "qa-stale"; d.setAttribute("role", "alert");'
         'd.style.cssText = "position:fixed;top:14px;left:50%;transform:translateX(-50%);'
         'z-index:1000;display:flex;gap:14px;align-items:center;padding:10px 16px;'
         'border-radius:10px;background:#fff8c5;border:1px solid #d4a72c;color:#4d2d00;'
         'box-shadow:0 8px 24px rgba(0,0,0,.2);font:14px -apple-system,Segoe UI,sans-serif";'
         'd.textContent = "serve was started again since this page was loaded, so it no '
         'longer takes this page\'s requests. Load the page again to go on.";'
         'var b = document.createElement("button"); b.textContent = "Reload";'
         'b.className = "btn sm blue"; b.onclick = function () {{ location.reload(); }};'
         'd.appendChild(b); document.body.appendChild(d); }}'
         'window.qaStale = function (r, text) {{ return r.status === 403 &&'
         ' text.indexOf("only serve\'s own pages") >= 0; }};'
         'window.fetch = function (u, o) {{ o = o || {{}};'
         'var ours = new URL(String(u), location.href).origin === location.origin;'
         'if (ours) {{'
         'if (o.headers instanceof Headers) o.headers.set(\'X-QA-Token\', t);'
         'else o.headers = Object.assign({{}}, o.headers || {{}}, {{\'X-QA-Token\': t}}); }}'
         'var p = f.call(this, u, o);'
         'if (ours && p && p.then) p.then(function (r) {{'
         'if (r && r.status === 403) r.clone().text().then(function (x) {{'
         'if (window.qaStale(r, x)) stale(); }}, function () {{}}); }}, function () {{}});'
         'return p; }}; }})();</script>')


# What serve says to a request to triage in full a run that is open for review.
REVIEWING = 'This run is open for review: use Retriage there.'


def task_page(task):
    """The page of a run being triaged: its steps, how many of its jobs are triaged
    and what they were found to be, as it goes; and its log, on a click."""
    steps = ''.join(f'<div class="step"><div class="dot">{n + 1}</div>{html.escape(step)}</div>'
                    for n, step in enumerate(STEPS))
    again = f'/triage?run={urllib.parse.quote(task.arg)}'
    body = (f'<div class="stepper">{steps}</div>'
            '<div class="progress"><div></div></div>'
            '<div class="meta"><span id="jobs"></span><span id="time"></span></div>'
            '<div class="bar" id="mix" style="height:10px;margin-top:10px"></div>'
            '<div class="live">'
            '<div><div class="big" style="color:#1a7f37" id="known">0</div>'
            '<div class="muted">known problems</div></div>'
            '<div><div class="big" style="color:#e16f24" id="fresh">0</div>'
            '<div class="muted">new</div></div>'
            '<div><div class="big" style="color:#8250df" id="after">0</div>'
            '<div class="muted">seen after a fix</div></div>'
            '<div><div class="big" style="color:#59636e" id="waiting">0</div>'
            '<div class="muted">still to triage</div></div></div>'
            '<div class="failbox" id="fail" style="display:none"><span id="failicon"></span> '
            '<b id="why"></b><div class="muted">The detailed log says more.</div>'
            '<div class="actions">'
            f'<a class="btn red" href="{html.escape(again)}">{index.UI_ICONS["again"]}Try again</a>'
            '</div></div>'
            f'<div class="actions"><button class="btn" id="showlog" type="button">'
            f'{index.UI_ICONS["log"]}<span class="lbl">Show the detailed log</span></button>'
            f'<a class="btn ghost" href="/index.html#runs">{index.UI_ICONS["back"]}Runs</a></div>'
            '<pre id="log"></pre>')
    heading = (f'<h1><a href="/index.html#runs">Runs</a> / deep triage</h1>'
               f'<p id="run">{html.escape(task.arg)}</p>')
    script = (f'var ICONS = {json.dumps(index.FAILURE_ICONS)};' +
              PROGRESS_SCRIPT.replace("NUMBER", str(task.number)))
    return _served(f'Triage of {task.arg}', heading, body, script, PROGRESS_STYLE, 'runs')


MARK_STYLE = """
.failure{border:1px solid var(--line);border-radius:10px;padding:14px 18px;margin:8px 0 20px;background:var(--bg)}
.failure .headline{font-size:16px;font-weight:600;margin-bottom:8px}
.jobchips{display:flex;flex-wrap:wrap;gap:6px}
.jobchip{padding:1px 9px;border-radius:12px;font-size:12px;border:1px solid var(--line);background:#fff}
.q{font-size:15px;font-weight:600;margin:22px 0 10px}
.choices{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}
.choice{display:flex;gap:12px;align-items:flex-start;border:2px solid var(--line);border-radius:10px;padding:14px;cursor:pointer}
.choice input{display:none}.choice svg{flex:none;margin-top:2px}
.choice b{display:block;font-size:15px}.choice span{color:var(--muted);font-size:13px}
.choice.known{color:#1a7f37}.choice.new{color:#0550ae}.choice.regression{color:#82071e}
.choice.on{background:#fff;box-shadow:0 0 0 3px currentColor inset}.choice b{color:var(--fg)}
.choice:hover{border-color:currentColor}
.linkrow{display:flex;gap:8px;align-items:center;margin:6px 0}
.linkrow .kind{display:inline-flex;align-items:center;gap:4px;width:118px;font-size:12px;color:var(--muted)}
.linkrow input{flex:1;padding:7px 10px;border:1px solid var(--line);border-radius:6px;font-size:14px}
#hint{color:var(--muted);font-size:13px;margin:-4px 0 6px}
textarea,input.by{width:100%;padding:8px 10px;border:1px solid var(--line);border-radius:6px;font:inherit}
.errors{display:none;border:1px solid #cf222e;background:#ffebe9;border-radius:8px;padding:8px 14px;margin:14px 0}
.rec{margin:8px 0;padding:6px 12px;border-radius:6px;background:#fff8c5;font-size:13px}
.rec.ok{background:#dafbe1}.rec svg{vertical-align:middle}
"""

MARK_SCRIPT = """
(function () {
  var kinds = [['tracker', /^https?:\\/\\/tracker\\.ceph\\.com\\/issues\\/\\d+/],
               ['pr', /^https?:\\/\\/github\\.com\\/[^\\/]+\\/[^\\/]+\\/pull\\/\\d+/],
               ['mail', /^https?:\\/\\/(lists\\.[^\\/]+|lore\\.kernel\\.org|www\\.mail-archive\\.com|marc\\.info|www\\.spinics\\.net|[^\\/]*mailman[^\\/]*)\\//]];
  var hints = {known: 'Its tracker issue, PR or mailing list thread: at least one.',
               'new': 'If you opened a tracker issue or a thread for it, its link.',
               regression: 'The PR that caused it (needed), and any tracker issue or thread.'};
  var what = MARK.what || '', rows = document.getElementById('links');
  function kindOf(url) {
    for (var i = 0; i < kinds.length; i++) if (kinds[i][1].test(url)) return kinds[i][0];
    return url ? 'other' : '';
  }
  function choose(w) {
    what = w;
    document.querySelectorAll('.choice').forEach(function (c) {
      c.classList.toggle('on', c.dataset.what === w);
    });
    document.getElementById('hint').textContent = hints[w] || '';
    if (rows.children.length) record();
  }
  function record() {
    var found = null, box = document.getElementById('record');
    rows.querySelectorAll('input').forEach(function (i) {
      var m = /\\/(issues|pull)\\/(\\d+)/.exec(i.value);
      if (m && !found) found = RECORDS[m[1] === 'issues' ? m[2] : 'PR' + m[2]];
    });
    if (what !== 'known') { box.innerHTML = ''; return; }
    box.className = found ? 'rec ok' : 'rec';
    box.innerHTML = found ? ICONS.tracker + ' Record <b>' + found[0] + '</b>: ' +
        found[1].replace(/[<&]/g, '') : 'No record has these links yet: the jobs are settled ' +
        'with their links, and no record.';
  }
  function row(url) {
    var div = document.createElement('div'); div.className = 'linkrow';
    div.innerHTML = '<span class="kind"></span><input type="url" placeholder="https://...">' +
                    '<button class="iconbtn" type="button" title="Remove">' + CLOSE + '</button>';
    var input = div.querySelector('input'), kind = div.querySelector('.kind');
    function show() {
      var k = kindOf(input.value.trim());
      kind.innerHTML = k ? ICONS[k] + ' ' + NAMES[k] : '';
      record();
    }
    input.value = url || ''; input.addEventListener('input', show); show();
    div.querySelector('button').addEventListener('click', function () {
      div.remove(); if (!rows.children.length) row('');
    });
    rows.appendChild(div);
    return input;
  }
  document.querySelectorAll('.choice').forEach(function (c) {
    c.addEventListener('click', function () { choose(c.dataset.what); });
  });
  document.getElementById('add').addEventListener('click', function () { row('').focus(); });
  (MARK.links || []).forEach(function (l) { row(l.url); });
  if (!rows.children.length) row('');
  var by = document.getElementById('by');
  by.value = MARK.by || localStorage.getItem('qa_triage.by') || '';
  document.getElementById('note').value = MARK.note || '';
  choose(what);
  function send(body, button) {
    body.run = RUN; body.jobs = JOBS;
    button.disabled = true; button.classList.add('busy');
    fetch('/mark', {method: 'POST', headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify(body)})
      .then(function (r) { return r.json(); }).then(function (a) {
        if (a.page) { location.href = a.page; return; }
        button.disabled = false; button.classList.remove('busy');
        var box = document.getElementById('errors'); box.style.display = 'block';
        box.classList.remove('shake'); void box.offsetWidth; box.classList.add('shake');
        box.innerHTML = a.errors.map(function (e) {
          return '<div>' + e.replace(/[<&]/g, function (c) { return c === '<' ? '&lt;' : '&amp;'; }) + '</div>';
        }).join('');
      });
  }
  document.getElementById('save').addEventListener('click', function () {
    var links = Array.prototype.map.call(rows.querySelectorAll('input'),
                                         function (i) { return i.value.trim(); });
    localStorage.setItem('qa_triage.by', by.value.trim());
    send({what: what, links: links, note: document.getElementById('note').value, by: by.value},
         this);
  });
  var clear = document.getElementById('clear');
  if (clear) clear.addEventListener('click', function () { send({clear: true}, clear); });
})();
"""

CHOICE_WORDS = {
    'known': 'A record or a tracker issue has it already',
    'new': 'Nobody has seen it before, and no PR under test caused it',
    'regression': 'A PR under test broke it',
}


def mark_page(run, entries, problems=()):
    """The page where a person says what a group of a run's failed jobs is."""
    first = entries[0]
    mark = next((e['mark'] for e in entries if e.get('mark')), {})
    back = f'/runs/{urllib.parse.quote(runpage.page_name(run))}#job-{first["job"]}'
    chips = ''.join(f'<a class="jobchip" href="{html.escape(runpage._job_link(e))}">'
                    f'{html.escape(str(e["job"]))} {html.escape(e.get("status", ""))}</a>'
                    for e in entries)
    choices = ''.join(
        f'<label class="choice {key}" data-what="{key}">{runpage.MARK_ICONS[key]}'
        f'<div><b>{html.escape(words)}</b><span>{html.escape(CHOICE_WORDS[key])}</span></div>'
        f'</label>' for key, words in marks.WHAT.items())
    body = (f'<div class="failure"><div class="headline">'
            f'{html.escape(runpage._headline(entries))}</div>'
            f'<div class="jobchips">{chips}</div></div>'
            f'<div class="q">What is it?</div><div class="choices">{choices}</div>'
            f'<div class="q">Links</div><div id="hint"></div><div id="links"></div>'
            f'<div id="record"></div>'
            f'<button class="btn dashed sm" id="add" type="button">{index.UI_ICONS["plus"]}'
            'Add a link</button>'
            f'<div class="q">Note <span class="muted">(optional)</span></div>'
            f'<textarea id="note" rows="3"></textarea>'
            f'<div class="q">By</div><input class="by" id="by" placeholder="Your name">'
            f'<div class="errors" id="errors"></div>'
            f'<div class="actions"><button class="btn green lg" id="save" type="button">'
            f'{index.UI_ICONS["save"]}<span class="lbl">Save</span></button>'
            f'<a class="btn lg" href="{html.escape(back)}">Cancel</a>'
            + (f'<button class="btn danger end" id="clear" type="button">{index.UI_ICONS["trash"]}'
               'Remove the mark</button>' if mark else '') + '</div>')
    heading = (f'<h1><a href="/index.html#runs">Runs</a> / <a href="{html.escape(back)}">'
               f'{html.escape(run.split("-")[0])}</a> / triage a failure</h1>'
               f'<p>{html.escape(run)}</p>')
    records = {}
    for p in problems:
        for i in (p.id, *map(str, p.also)):
            records.setdefault(str(i), [p.id, p.title])
    data = {'MARK': mark, 'RUN': run, 'JOBS': [str(e['job']) for e in entries],
            'RECORDS': records,
            'ICONS': runpage.LINK_ICONS, 'NAMES': marks.LINK_NAMES,
            'CLOSE': index.UI_ICONS['close']}
    script = ''.join(f'var {k} = {json.dumps(v)};'.replace('</', '<\\/')
                     for k, v in data.items()) + MARK_SCRIPT
    return _served(f'Triage a failure of {run}', heading, body, script,
                   PROGRESS_STYLE + MARK_STYLE, 'runs')


def handler(site, token=None):
    """The requests' handler of site. token, which serve's pages send with each POST
    and each request of a review's API; a new one if not given."""
    token = token or secrets.token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def names(self):
            """The names this server answers to: 127.0.0.1 and localhost, on its port."""
            port = self.server.server_address[1]
            return {f'127.0.0.1:{port}', f'localhost:{port}', f'[::1]:{port}'}

        def ours(self):
            """True if the request names this server (not another host, as a site that
            makes its name resolve to 127.0.0.1 would) and comes from no other site."""
            if self.headers.get('Host', '') not in self.names():
                return False
            origin = self.headers.get('Origin')
            return origin is None or origin in {f'http://{n}' for n in self.names()}

        def send(self, code, body, kind='text/html; charset=utf-8', where=None):
            if kind.startswith('text/html'):
                body = body.replace('<head>', '<head>' + GUARD.format(token=token), 1)
            data = body.encode()
            self.send_response(code)
            if where:
                self.send_header('Location', where)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            # Only serve's own pages may hold its pages in a frame (as the run's page holds
            # its review): another site's frame could have a person click, unseen, a button
            # that posts or pushes.
            self.send_header('Content-Security-Policy', "frame-ancestors 'self'")
            self.send_header('X-Frame-Options', 'SAMEORIGIN')
            self.end_headers()
            self.wfile.write(data)

        def plain(self, code, text):
            return self.send(code, text, 'text/plain; charset=utf-8')

        def json_of(self, data):
            return self.send(200, json.dumps(data), 'application/json; charset=utf-8')

        def refuse(self, code, text, **more):
            """What a review's API says when it cannot do what it is asked: {error}, and
            more, such as what is wrong with an answer."""
            return self.send(code, json.dumps(dict(more, error=text)),
                             'application/json; charset=utf-8')

        def review_get(self, run, rest, query):
            """A read of a run's review (webreview.py): the page of it, or its API."""
            if rest is None:
                entries = site.entries_of(run)
                statuses = (_load(os.path.join(site.folder_of(run), quick_file())) or
                            {}).get('statuses')
                return self.send(200, webreview.review_page(
                    run, site.review_info(), runpage.overview(entries, statuses),
                    runpage.overview_facts(entries, statuses),
                    embed=(query.get('embed') or [''])[0] == '1'))
            if rest == 'status':
                return self.json_of(site.review_status(run))
            host = site.review_open(run)
            if not host:
                raise webreview.HostError('The review is not open: open it first.')
            found = re.fullmatch(r'(group|files|walk|link|jobfiles|file)/(\d+)', rest)
            if rest == 'read':
                return self.json_of(host.look(self.said(query, 'line')))
            if rest == 'groups':
                return self.json_of(host.groups())
            if found and found.group(1) == 'group':
                history = (query.get('history') or [''])[0] == '1'
                return self.json_of(host.group_text(int(found.group(2)), history))
            if found and found.group(1) == 'files':
                return self.json_of(host.files(int(found.group(2))))
            if found:
                return self.json_of(self.walking(host, found.group(1), int(found.group(2)),
                                                 query))
            if rest in ('lines', 'find', 'filter'):
                return self.json_of(self.looking(host, rest, query))
            if rest == 'wiki':
                return self.json_of(host.wiki())
            if rest == 'prs':
                return self.json_of(host.prs())
            found = re.fullmatch(r'(answer|tracker)/(\d+)(?:/(\d+))?', rest)
            if found and found.group(1) == 'answer' and not found.group(3):
                return self.json_of(host.answer_plan(int(found.group(2)), {
                    'what': self.said(query, 'what'), 'links': query.get('links') or [],
                    'note': self.said(query, 'note'), 'by': self.said(query, 'by')}))
            if found and found.group(1) == 'tracker':
                if found.group(3):
                    return self.json_of(host.tracker_lines(int(found.group(2)),
                                                           int(found.group(3))))
                return self.json_of(host.tracker(int(found.group(2))))
            if rest == 'finish':
                return self.json_of(host.finish())
            found = re.fullmatch(r'draft/(\d+)', rest)
            if found:
                return self.json_of(host.draft(int(found.group(1)), self.said(query, 'way'),
                                               self.said(query, 'number') or None))
            return self.reading_ai(host, rest, query)

        def reading_ai(self, host, rest, query):
            """A read of what the AI's actions would do, the changes that wait for approval,
            or the analyst's response to a doubt: it asks the agents nothing."""
            found = re.fullmatch(r'ai/(\d+)', rest)
            if found:
                return self.json_of(host.ai_plan(int(found.group(1)), self.said(query, 'what')))
            if rest == 'pending':
                return self.json_of(host.pending())
            found = re.fullmatch(r'(pending|response)/([^/]+)', rest)
            if found and found.group(1) == 'pending':
                return self.json_of(host.pending_change(found.group(2)))
            if found:
                return self.json_of(host.response(found.group(2),
                                                  self.said(query, 'whole') == '1'))
            return self.refuse(404, 'Not found')

        @staticmethod
        def said(query, name, default=''):
            return (query.get(name) or [default])[0]

        def number(self, query, name, default=None):
            """The integer a query gives under name; a 400 if it is not one."""
            text = self.said(query, name)
            if text == '' and default is not None:
                return default
            try:
                return int(text)
            except ValueError:
                raise webreview.HostError(f'{name} is not a number: {text}', 400)

        def walking(self, host, what, n, query):
            """The answer to a read of the walk-through of group n: its steps, a file a
            link of them is of, the files of a job, another file of it."""
            job = self.said(query, 'job')
            if what == 'walk':
                return host.walk(n, job or None)
            if not job:
                raise webreview.HostError('Say which job.', 400)
            if what == 'link':
                return host.open_link(n, job, self.number(query, 'step'),
                                      self.number(query, 'link'))
            if what == 'jobfiles':
                return host.job_files(n, job, self.said(query, 'glob'))
            return host.open_file(n, job, self.said(query, 'path'))

        def looking(self, host, what, query):
            """The answer to a read of a file the walk-through has open: lines of it, a
            search of it, a filter of it."""
            doc = self.number(query, 'doc')
            pattern, ignore_case = self.said(query, 'pattern'), self.said(query, 'i') == '1'
            if what == 'lines':
                return host.lines(doc, self.number(query, 'start', 1),
                                  self.number(query, 'count', 300), pattern, ignore_case)
            if what == 'find':
                return host.find(doc, pattern, ignore_case, self.number(query, 'start', 1),
                                 self.said(query, 'back') == '1')
            return host.filter(doc, pattern, ignore_case, self.number(query, 'offset', 0))

        def answering(self, host):
            """A person's answer for a group of a review, or the clearing of it."""
            try:
                said = json.loads(self.rfile.read(
                    min(int(self.headers.get('Content-Length') or 0), 1 << 20)))
                assert isinstance(said, dict)
                group = said['group']
                assert isinstance(group, int) and not isinstance(group, bool)
                track = said.get('track')
                assert track is None or isinstance(track, str)
                doubt = said.get('doubt', False)
                assert isinstance(doubt, bool)
                if said.get('clear') is True:
                    said = {'clear': True}
                else:
                    links = said.get('links') or []
                    assert isinstance(links, list) and all(isinstance(u, str) for u in links)
                    said = {key: said.get(key, '') for key in ('what', 'note', 'by')}
                    said['links'] = links
                    assert all(isinstance(said[key], str) for key in ('what', 'note', 'by'))
            except (ValueError, TypeError, KeyError, AssertionError):
                return self.refuse(400, 'Say the group, and what it is, its links, note and by, '
                                        'or clear: true')
            return self.json_of(host.answer(group, said, track, doubt))

        def asking_ai(self, host, rest):
            """What a person asks of the AI's actions or the changes that wait for approval,
            by a button or a dialog: ai {what, group, doubt: {why, says, job}}, approve
            {ids}, reject {id}, accept {job}, dismiss {job}."""
            try:
                said = json.loads(self.rfile.read(
                    min(int(self.headers.get('Content-Length') or 0), 1 << 20)))
                assert isinstance(said, dict)
                if rest == 'ai':
                    group = said.get('group')
                    assert isinstance(said['what'], str)
                    assert group is None or isinstance(group, int) and not isinstance(group, bool)
                    assert said.get('doubt') is None or isinstance(said['doubt'], dict)
                elif rest == 'approve':
                    ids = said['ids']
                    assert isinstance(ids, list) and 0 < len(ids) <= 500
                    assert all(isinstance(i, str) and i for i in ids)
                else:
                    key = 'id' if rest == 'reject' else 'job'
                    assert isinstance(said[key], str) and said[key]
            except (ValueError, TypeError, KeyError, AssertionError):
                return self.refuse(400, {
                    'ai': 'Say what (judge, judge-again, learn, learn-again, judge-all or '
                          'doubt), and the group (a number); for a doubt, why, says and job',
                    'approve': 'Say the ids of the changes to keep: ids, a list of ids',
                    'reject': 'Say the id of the change to reject',
                    'accept': 'Say the job whose response to accept',
                    'dismiss': 'Say the job whose response to dismiss'}[rest])
            if rest == 'ai':
                return self.json_of(host.ai_do(said['what'], said.get('group'),
                                               said.get('doubt')))
            if rest == 'approve':
                return self.json_of(host.approve(said['ids']))
            if rest == 'reject':
                return self.json_of(host.reject(said['id']))
            if rest == 'accept':
                return self.json_of(host.accept(said['job']))
            return self.json_of(host.dismiss(said['job']))

        def finishing(self, host, rest):
            """What a person posts in the Finish panel, by a button beside the text: post
            {group, way, number, subject, text, kind}, sightings, approvals, qa {how}, push
            {drop: [ids]}."""
            try:
                said = json.loads(self.rfile.read(
                    min(int(self.headers.get('Content-Length') or 0), 1 << 20)))
                assert isinstance(said, dict)
                if rest == 'post':
                    group = said['group']
                    assert isinstance(group, int) and not isinstance(group, bool)
                    assert isinstance(said['way'], str) and isinstance(said['text'], str)
                    for key in ('number', 'subject', 'kind'):
                        assert said.get(key) is None or isinstance(said[key], (str, int)) \
                            and not isinstance(said[key], bool)
                else:
                    # What the page showed of what it posts or pushes: see ReviewHost._seen.
                    assert isinstance(said['seen'], str)
                if rest == 'qa':
                    assert isinstance(said['how'], str)
                elif rest == 'push':
                    drop = said.get('drop', [])
                    assert isinstance(drop, list) and len(drop) <= 500
                    assert all(isinstance(i, str) and i for i in drop)
            except (ValueError, TypeError, KeyError, AssertionError):
                return self.refuse(400, {
                    'post': 'Say the group (a number), way and text, and the number of the PR '
                            'or issue, the subject and the kind where they apply',
                    'sightings': 'Say seen', 'approvals': 'Say seen',
                    'qa': 'Say how (approve, or comment) and seen',
                    'push': 'Say seen, and drop: the ids of the changes to drop'}[rest])
            if rest == 'post':
                return self.json_of(host.post(
                    said['group'], said['way'], said.get('number'), said.get('subject'),
                    said['text'], said.get('kind')))
            if rest == 'sightings':
                return self.json_of(host.sightings_post(said['seen']))
            if rest == 'approvals':
                return self.json_of(host.approvals_post(said['seen']))
            if rest == 'qa':
                return self.json_of(host.qa_post(said['how'], said['seen']))
            return self.json_of(host.push(said.get('drop', []), said['seen']))

        def review_post(self, run, rest):
            """What changes a run's review (webreview.py), asked by one of serve's pages."""
            if rest == 'open':
                host = site.review_host(run)
                host.open()
                return self.json_of(host.status())
            if rest == 'close':
                site.close_review(run)
                return self.json_of(site.review_status(run))
            host = site.review_open(run)
            if not host:
                raise webreview.HostError('The review is not open: open it first.')
            if rest in ('retriage', 'stop'):
                if rest == 'retriage':
                    host.retriage()
                else:
                    host.stop()
                return self.json_of(host.status())
            if rest == 'answer':
                return self.answering(host)
            if rest in ('ai', 'approve', 'reject', 'accept', 'dismiss'):
                return self.asking_ai(host, rest)
            if rest in ('post', 'sightings', 'approvals', 'qa', 'push'):
                return self.finishing(host, rest)
            if rest not in ('agree', 'notpr'):
                return self.refuse(404, 'Not found')
            try:
                said = json.loads(self.rfile.read(
                    min(int(self.headers.get('Content-Length') or 0), 1 << 20)))
                assert isinstance(said, dict)
                group = int(said['group']) if said.get('group') is not None else None
                job = str(said['job']) if said.get('job') is not None else None
                assert (group is None) != (job is None) and (job is None or rest == 'agree')
                on = said.get('on', True)
                assert isinstance(on, bool)
            except (ValueError, TypeError, KeyError, AssertionError):
                return self.refuse(400, 'Say which group or job, and on: true or false')
            if rest == 'notpr':
                return self.json_of(host.not_pr(group, on))
            return self.json_of(host.agree(group, job, on))

        def review_route(self, method, path, query):
            """True if path is a review's, which is then answered. A request that
            asks what the review cannot do is answered with why."""
            found = re.fullmatch(r'/review/([^/]+)', path)
            api = re.fullmatch(r'/api/review/([^/]+)/(.+)', path)
            if not (found or api):
                return False
            run = (found or api).group(1)
            if api and not hmac.compare_digest(self.headers.get('X-QA-Token', ''), token):
                # Its reads too: a page of another site could not read their answers, but
                # could make serve read a log of a GB, or run a regex that never ends.
                self.refuse(403, 'Forbidden: only serve\'s own pages can ask this')
                return True
            if not site.folder_of(run):
                self.refuse(404, f'No such run: {run}')
                return True
            try:
                if method == 'GET':
                    self.review_get(run, api.group(2) if api else None, query)
                elif api:
                    self.review_post(run, api.group(2))
                else:
                    self.refuse(405, 'Use GET')
            except webreview.HostError as e:
                self.refuse(e.code, str(e), **({'wrong': e.wrong} if e.wrong else {}))
            return True

        def do_POST(self):
            url = urllib.parse.urlparse(self.path)
            where = urllib.parse.unquote(url.path)
            if not self.ours() or not hmac.compare_digest(
                    self.headers.get('X-QA-Token', ''), token):
                return self.send(403, 'Forbidden: only serve\'s own pages can do this')
            if self.review_route('POST', where, urllib.parse.parse_qs(url.query)):
                return
            if where == '/triage':
                arg = (urllib.parse.parse_qs(url.query).get('run') or [''])[0].strip()
                if not arg:
                    return self.send(400, 'No run')
                task = site.start(arg)
                if 'application/json' in self.headers.get('Accept', ''):
                    return self.send(200, json.dumps(site.describe(task)),
                                     'application/json; charset=utf-8')
                return self.send(303, '', where=f'/task/{task.number}')
            if where == '/deep':
                run = (urllib.parse.parse_qs(url.query).get('run') or [''])[0]
                if not run:
                    return self.send(404, 'No run')
                if site.reviewing(run):
                    return self.plain(409, REVIEWING)
                task = site.deep(site.task_of_run(run), again=_again(url))
                return self.send(200, json.dumps(site.describe(task)),
                                 'application/json; charset=utf-8')
            found = re.fullmatch(r'/deep/(\d+)', where)
            if found:
                task = site.tasks.get(int(found.group(1)))
                if not task:
                    return self.send(404, 'No such triage')
                if task.run and site.reviewing(task.run):
                    return self.plain(409, REVIEWING)
                site.deep(task, again=_again(url))
                return self.send(200, json.dumps(site.describe(task)),
                                 'application/json; charset=utf-8')
            if where == '/push':
                if not site.proposal:
                    return self.send(404, 'Not found')
                try:
                    said = site.proposal.push()
                except (RuntimeError, OSError, subprocess.SubprocessError) as e:
                    said = f'Could not push: {e}'
                return self.send(200, json.dumps(dict(site.proposal.status(), said=said)),
                                 'application/json; charset=utf-8')
            if where != '/mark':
                return self.send(404, 'Not found')
            try:
                said = json.loads(self.rfile.read(
                    min(int(self.headers.get('Content-Length') or 0), 1 << 20)))
                assert isinstance(said, dict)
            except (ValueError, AssertionError):
                return self.send(400, 'Not JSON')
            wrong, page = site.mark(str(said.get('run') or ''), said.get('jobs') or [], said)
            return self.send(200 if page else 400, json.dumps({'errors': wrong, 'page': page}),
                             'application/json; charset=utf-8')

        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(url.path)
            if not self.ours():
                return self.send(403, 'Forbidden')
            if self.review_route('GET', path, urllib.parse.parse_qs(url.query)):
                return
            if path == '/mark':
                query = urllib.parse.parse_qs(url.query)
                run = (query.get('run') or [''])[0]
                jobs = set((query.get('jobs') or [''])[0].split(','))
                entries = [e for e in site.entries_of(run) if str(e['job']) in jobs]
                if not entries:
                    return self.send(404, 'No such run or jobs')
                return self.send(200, mark_page(run, entries, site.problems))
            if path == '/triage':
                # A link triages nothing: it shows the run, and a button that does.
                arg = (urllib.parse.parse_qs(url.query).get('run') or [''])[0].strip()
                if not arg:
                    return self.send(303, '', where='/')
                return self.send(200, start_page(arg))
            if path == '/deep' or re.fullmatch(r'/deep/(\d+)', path):
                return self.send(405, 'Use POST, from serve\'s own pages')
            if path == '/changes':
                if not site.proposal:
                    return self.send(404, 'Not found')
                return self.send(200, changes_page(site.proposal))
            if path == '/proposal.json':
                found = site.proposal.status() if site.proposal else {}
                return self.send(200, json.dumps(found), 'application/json; charset=utf-8')
            if path == '/tasks.json':
                return self.send(200, json.dumps([site.describe(t) for t in
                                                  list(site.tasks.values())]),
                                 'application/json; charset=utf-8')
            found = re.fullmatch(r'/task/(\d+)(\.json|\.log)?', path)
            if found:
                task = site.tasks.get(int(found.group(1)))
                if not task:
                    return self.send(404, 'No such triage')
                if found.group(2) == '.json':
                    return self.send(200, json.dumps(task.progress()),
                                     'application/json; charset=utf-8')
                if found.group(2) == '.log':
                    return self.send(200, task.text(), 'text/plain; charset=utf-8')
                if task.state == 'done' and task.run:
                    return self.send(
                        303, '', where=f'/runs/{urllib.parse.quote(runpage.page_name(task.run))}')
                return self.send(200, task_page(task))
            name = 'index.html' if path in ('', '/') else path.lstrip('/')
            full = os.path.realpath(os.path.join(site.directory, name))
            if not full.startswith(os.path.realpath(site.directory) + os.sep) or \
                    not os.path.isfile(full) or name.startswith('tasks/'):
                return self.send(404, 'Not found')
            with open(full, errors='replace') as f:
                self.send(200, f.read(), TYPES.get(os.path.splitext(full)[1], 'text/plain'))

    return Handler


def _again(url):
    """True if a request to triage deeply asks for every failed job again."""
    return (urllib.parse.parse_qs(url.query).get('again') or [''])[0] == '1'


def running(port):
    """True if a qa_triage serve already answers on port, on this computer."""
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/proposal.json', timeout=3) as r:
            return r.status == 200
    except (OSError, ValueError):
        return False


def serve(site, port, say=print, browse=False):
    """Serve site on port until control-C. With browse, open its home page in the
    browser once it answers; if a serve answers on port already, only open it."""
    url = f'http://127.0.0.1:{port}/'
    if browse and running(port):
        say(f'qa_triage serve already answers at {url}: opening it')
        webbrowser.open(url)
        return 0
    site.make()
    site.fill()
    server = ThreadingHTTPServer(('127.0.0.1', port), handler(site, secrets.token_urlsafe(24)))
    url = f'http://127.0.0.1:{server.server_address[1]}/'
    say(f'Serving the known problems, and triage of runs, at {url} (control-C to stop)')
    sys.stdout.flush()
    if browse:
        threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        site.close_reviews()
    return 0


ICON = ('<svg xmlns="http://www.w3.org/2000/svg" width="128" height="128" viewBox="0 0 32 32">'
        '<rect width="32" height="32" rx="7" fill="#0b1f3a"/>' +
        index.LOGO.split('aria-hidden="true">', 1)[1])


def install_launcher(argv, port, judge=None, home=None):
    """An entry in the desktop's applications, qa_triage, that starts serve with argv
    (the settings before serve) in the background, or finds it running, and opens its
    home page: [the files written]."""
    home = home or os.path.expanduser('~')
    data = os.environ.get('XDG_DATA_HOME') or os.path.join(home, '.local', 'share')
    folder = os.path.join(data, 'qa_triage')
    os.makedirs(folder, exist_ok=True)
    os.makedirs(os.path.join(data, 'applications'), exist_ok=True)
    script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          'qa_triage.sh')
    launch = os.path.join(folder, 'launch.sh')
    log = os.path.join(folder, 'serve.log')
    command = ' '.join(shlex.quote(a) for a in
                       [script, *argv, 'serve', '--port', str(port), '--open',
                        *(['--judge', judge] if judge else [])])
    with open(launch, 'w') as f:
        f.write('#!/bin/sh\n# Start qa_triage serve, or find it running, and open it.\n'
                f'exec {command} >> {shlex.quote(log)} 2>&1\n')
    os.chmod(launch, 0o755)
    icon = os.path.join(folder, 'icon.svg')
    with open(icon, 'w') as f:
        f.write(ICON)
    entry = os.path.join(data, 'applications', 'qa-triage.desktop')
    with open(entry, 'w') as f:
        f.write('[Desktop Entry]\nType=Application\nName=qa_triage\n'
                'Comment=Triage Ceph QA runs: the known problems and runs, in the browser\n'
                f'Exec={launch}\nIcon={icon}\nTerminal=false\nCategories=Development;\n')
    return [entry, launch, icon]
