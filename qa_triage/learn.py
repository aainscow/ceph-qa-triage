"""Doubts: someone questions a result, and the records learn from the answer.

An analyst agent gets the evidence a judge would get, every record, and a way to
search the rest of the job's archive. It says what the right answer is, and
changes the records to give it. The changes are kept only if, with them,

- every line the analyst quotes is in the evidence,
- the doubted job gets the analyst's answer, and
- every example of a record, and every job settled before (labels/), that a
  changed record could apply to still gets its own answer, and
- every other job triaged before (the corpus: results.json files) whose result
  the change would alter failed the same way as the doubted job or one of the
  record's examples: the same failure reason, with its variables masked.

The doubted job is then settled: it is added to labels/, so that every later
change is checked against it as well. In interactive mode a person sees each
answer and the results of the checks, and can tell the analyst what is wrong
before accepting it.

A run learns the same way: each group of jobs that the log checks could not place
is doubted, with what the judge said as the reason, so that the checks place jobs
like them by themselves from then on.
"""

import difflib
import json
import os
import re
import shutil
import string
import tempfile
import urllib.error

import yaml

from . import db, pack
from .agents import PROMPTS, JudgeError, schema
from .fingerprint import fingerprint
from .graph import Triage, describe, misses, placed
from .sources import QA_PROJECT, Job

ROUNDS = 3              # of requests for more of the archive, and of revisions
MAX_REQUESTS = 6        # per round
MAX_FILES = 8           # per request
MAX_HITS = 200
COPY_LIMIT = 20 << 20
LINE_LIMIT = 400
ARCHIVE = ('*', 'remote/*/*', 'remote/*/log/*', 'remote/*/log/*/*')
RELATIONS = {'copied_to': ('copied to', 'copied from'),
             'duplicates': ('duplicates', 'duplicated by'),
             'blocks': ('blocks', 'blocked by'), 'precedes': ('precedes', 'follows')}
# The source the job ran, as linked into the evidence, and what the prompt says
# of each.
SOURCES = {
    'source': '- source/: the ceph source the job ran, at {sha1}: the code of its daemons, '
              'tests and qa tasks, to read where the logs point. It is the whole tree, so '
              'read only the files you need.\n',
    'suite': '- suite/: the qa suite the job ran, at {sha1}, which differs from source/: '
             'its qa/ is the tasks and yaml the job used.\n',
}
ASSESSMENTS = {'right': 'the result is right', 'wrong': 'the result is wrong',
               'unsure': 'it cannot tell', 'need-more': 'it needs more of the archive'}


def _label_file(directory, run):
    # Run names have colons, which some systems do not allow in file names.
    return os.path.join(directory, run.replace(':', '_') + '.yaml')


def load_labels(directory):
    """[(Job, its problem id or None, who settled it)] for every settled job."""
    labels = []
    if not os.path.isdir(directory):
        return labels
    for name in sorted(os.listdir(directory)):
        if not name.endswith('.yaml'):
            continue
        with open(os.path.join(directory, name)) as f:
            data = yaml.safe_load(f) or {}
        for jid, e in (data.get('jobs') or {}).items():
            job = Job(data['run'], str(jid), e.get('status', ''),
                      e.get('description', ''), e.get('reason', ''))
            labels.append((job, e.get('problem'), f'settled by {e.get("by", "?")}'))
    return labels


def save_label(directory, job, problem, by, why, summary):
    path = _label_file(directory, job.run)
    data = {'run': job.run, 'jobs': {}}
    if os.path.exists(path):
        with open(path) as f:
            data = yaml.safe_load(f) or data
    data['jobs'][job.id] = {'problem': problem, 'by': by, 'why': why, 'summary': summary,
                            'status': job.status, 'description': job.description,
                            'reason': job.reason}
    os.makedirs(directory, exist_ok=True)
    with open(path, 'w') as f:
        yaml.safe_dump(data, f, sort_keys=False, width=1000, allow_unicode=True)
    return path


def load_corpus(paths):
    """The jobs in the results.json files of earlier triage runs, which are in
    triage/<run>/."""
    jobs = {}
    for path in paths:
        run = os.path.basename(os.path.dirname(os.path.abspath(path)))
        with open(path) as f:
            for e in json.load(f):
                job = Job(run, e['job'], e['status'], e['description'], e['reason'])
                jobs[job.path] = job
    return list(jobs.values())


def tracker_text(issue):
    """A tracker issue as text for the analyst."""
    fields = ''.join(f'{c["name"]}: {c["value"]}\n' for c in issue.get('custom_fields', [])
                     if c.get('value') and isinstance(c['value'], str))
    related = ''
    for rel in issue.get('relations', []):
        mine = rel['issue_id'] == issue.get('id')
        forward, backward = RELATIONS.get(rel['relation_type'], ('related to',) * 2)
        related += (f'{forward if mine else backward} '
                    f'#{rel["issue_to_id"] if mine else rel["issue_id"]}\n')
    return (f'{issue.get("tracker", {}).get("name", "Issue")} #{issue.get("id")}: '
            f'{issue["subject"]}\nstatus: {issue["status"]["name"]}\n'
            f'project: {issue["project"]["name"]}\n{fields}{related}\n'
            f'{(issue.get("description") or "")[:8000]}\n')


def original(issue):
    """For a backport, or an issue closed as a duplicate: (what it is, the number
    of the issue it names, or None). None for other issues."""
    me, relations = issue.get('id'), issue.get('relations', [])
    if issue.get('tracker', {}).get('name') == 'Backport':
        found = [r['issue_id'] for r in relations
                 if r['relation_type'] == 'copied_to' and r['issue_to_id'] == me]
        return 'a backport', found[0] if found else None
    if issue['status']['name'] == 'Duplicate':
        found = [r['issue_to_id'] for r in relations
                 if r['relation_type'] == 'duplicates' and r['issue_id'] == me]
        return 'a duplicate', found[0] if found else None
    return None


def problem_id(value):
    """A problem id from an answer or --says; None for no record."""
    if value is None or str(value).strip().lower() in ('', 'new', 'none', 'null'):
        return None
    return str(value).strip()


def _slug(title):
    return '-'.join(re.findall(r'[a-z0-9]+', title.lower())[:5])


class Doubt:
    """One doubted result, and the conversation with the analyst about it.

    files_for(job) and jobs_for(run) give a job's archive and a run's jobs by id;
    tracker(number) gives a tracker issue, and search(words) the [(number, title)]
    of the issues that have them. source(files, say) gives {name: directory} of
    the source the job ran (see checkout.py), which the analyst can read. corpus
    is the jobs triaged before. ask and say talk to the person. Unless label_none,
    a job is settled only if a record places it.
    """

    def __init__(self, job, files, problems_dir, labels_dir, analyst, workdir,
                 files_for, jobs_for, tracker, expected=None, why='', by='',
                 recorded=None, corpus=(), interactive=False, write=True, ask=input,
                 say=print, search=None, label_none=True, source=None):
        self.job, self.files = job, files
        self.problems_dir, self.labels_dir = problems_dir, labels_dir
        self.analyst, self.workdir = analyst, workdir
        self.files_for, self.jobs_for, self.tracker = files_for, jobs_for, tracker
        self.expected, self.why, self.by, self.recorded = expected, why, by, recorded
        self.interactive, self.write = interactive, write
        self.ask, self.say = ask, say
        self.search, self.label_none, self.source = search, label_none, source
        self.labels = load_labels(labels_dir)
        self.corpus = corpus
        self.session, self.history, self.costs = None, [], []
        self.requests = 0
        self.answer, self.written = None, []

    def run(self):
        """Talk to the analyst until the job is settled or given up on; returns
        True if it was settled."""
        self.problems = db.load(self.problems_dir)
        self.result = Triage(self.problems).run(self.job, self.files)
        self._prepare()
        with open(os.path.join(PROMPTS, 'doubt.md')) as f:
            prompt = string.Template(f.read()).substitute(how=pack.HOW['files'],
                                                          schema=schema('doubt'),
                                                          source=self._link_source())
        answer = self._ask(prompt)
        revisions = 0
        while True:
            answer = self._fetch_more(answer)
            ok, report, writes = self.check(answer)
            self._show(answer, report, writes)
            if self.interactive:
                try:
                    reply = self.ask('[a]ccept, [q]uit, or tell the analyst what is '
                                     'wrong: ').strip()
                except EOFError:
                    reply = 'q'
                if reply.lower() in ('q', 'quit'):
                    return False
                if reply.lower() in ('a', 'accept'):
                    if ok:
                        self._apply(answer, writes)
                        return True
                    self.say('It cannot be accepted until the checks pass: tell the '
                             'analyst what to change, or quit.')
                elif reply:
                    answer = self._ask(
                        f'{self.by} replies (they can be wrong too; go by the logs):\n'
                        f'{reply}\n\nThe checks of your last answer gave:\n' +
                        '\n'.join(report) + '\n\nReconsider, and reply with a JSON '
                        'object as before.')
                continue
            if ok and (self.expected is None or
                       problem_id(self.expected) == answer['problem']):
                self._apply(answer, writes)
                return True
            if ok:
                self.say(f'{self.by} expected {self.expected}, the analyst says '
                         f'{answer["problem"] or "no record"}: a person needs to decide, '
                         f'with qa_triage doubt {self.job.path} --interactive')
                return False
            if answer.get('assessment') == 'unsure' or revisions == ROUNDS:
                self.say('Not settled: a person needs to look at this job.')
                return False
            revisions += 1
            answer = self._ask('Your answer did not pass the checks:\n' +
                               '\n'.join(report) + '\n\nFix the records or your answer, '
                               'and reply with a JSON object as before.')

    def cost(self):
        """What the analyst says it cost, in its own unit, or None."""
        sessions = {}
        for session, cost in self.costs:
            if cost is not None:
                sessions.setdefault(session, []).append(cost)
        if not sessions:
            return None
        if self.analyst.cumulative_cost:
            return sum(costs[-1] for costs in sessions.values())
        return sum(sum(costs) for costs in sessions.values())

    def _prepare(self):
        os.makedirs(self.workdir, exist_ok=True)
        for old in ('requested', 'records'):
            shutil.rmtree(os.path.join(self.workdir, old), ignore_errors=True)
        pack.gather(self.workdir, self.files, self.result, self.problems)
        shutil.copytree(self.problems_dir, os.path.join(self.workdir, 'records'))
        archive = sorted({found for pattern in ARCHIVE for found in self.files.glob(pattern)})
        self._write('archive.txt', ''.join(f'{rel} {size}\n' for rel, size in archive))
        r = self.result
        doubt = {'job': self.job.path,
                 'result': {'verdict': r.verdict, 'problem': placed(r), 'path': r.path,
                            'notes': r.notes},
                 'doubted_by': self.by, 'why': self.why, 'expected': self.expected}
        if self.recorded:
            doubt['result_in_the_run'] = self.recorded
        self._write('doubt.yaml', yaml.safe_dump(doubt, sort_keys=False, width=1000))
        number = problem_id(self.expected)
        if number and number.isdigit():
            try:
                self._write(f'tracker-{number}.txt', tracker_text(self.tracker(number)))
            except (urllib.error.URLError, OSError, KeyError) as e:
                self.say(f'Could not read tracker {number}: {e}')
        self._write('analysis.md', f'# Doubt about {self.job.path}\n\n')

    def _link_source(self):
        """Link the source the job ran into the evidence; the lines that tell the
        analyst about it."""
        found = self.source(self.files, self.say) if self.source else {}
        lines = []
        for name in SOURCES:
            link = os.path.join(self.workdir, name)
            if os.path.islink(link):
                os.remove(link)
            if name in found:
                os.symlink(found[name], link)
                lines.append(SOURCES[name].format(sha1=os.path.basename(found[name])))
        return ''.join(lines)

    def _write(self, name, text, mode='w'):
        with open(os.path.join(self.workdir, name), mode) as f:
            f.write(text)

    def _ask(self, prompt):
        full = prompt
        if self.history and not (self.analyst.resumes and self.session):
            full = '\n\n'.join(self.history + [prompt])
        self.say(f'Asking {self.analyst.name}...')
        answer = self.analyst.ask(self.workdir, full, kind='doubt', session=self.session,
                                  tag=f'doubt-{len(self.costs) + 1}')
        session = answer.pop('session', None)
        self.costs.append((session, answer.pop('cost', None)))
        self.session = session or self.session
        answer.pop('judge', None)
        self.history += [prompt, 'Your answer was:\n' + json.dumps(answer)]
        answer['problem'] = problem_id(answer.get('problem'))
        return answer

    def _fetch_more(self, answer):
        while answer.get('assessment') == 'need-more' and answer.get('requests'):
            if self.requests == ROUNDS:
                return self._ask('You have had all your requests: answer from the files '
                                 'you have, with a JSON object as before.')
            self.requests += 1
            done = self._fulfil(answer['requests'])
            self.say('Fetched for the analyst:\n' + '\n'.join(f'  {d}' for d in done))
            answer = self._ask('The results of your requests are in requested/:\n' +
                               '\n'.join(done) +
                               '\n\nContinue, and reply with a JSON object as before.')
        return answer

    def _fulfil(self, requests):
        os.makedirs(os.path.join(self.workdir, 'requested'), exist_ok=True)
        done = []
        for i, req in enumerate(requests[:MAX_REQUESTS], 1):
            name = f'requested/{self.requests}-{i}.txt'
            if req.get('search') or req.get('tracker'):
                done.append(self._ask_tracker(req, name))
                continue
            glob, pattern = str(req.get('file', '')), req.get('pattern')
            try:
                regex = re.compile(pattern) if pattern else None
            except re.error as e:
                done.append(f'{glob}: bad pattern ({e})')
                continue
            found = self.files.glob(glob)[:MAX_FILES]
            if not found:
                done.append(f'{glob}: no such file')
                continue
            hits = self.files.search_files(found, regex, max_hits=MAX_HITS) if regex else []
            with open(os.path.join(self.workdir, name), 'w') as out:
                for rel, size in found:
                    if regex:
                        mine = [h for h in hits if h.file == rel]
                        out.write(f'# {rel}: {len(mine)} lines matching /{pattern}/ '
                                  f'(at most {MAX_HITS})\n')
                        out.writelines(f'{h.line}: {h.text[:LINE_LIMIT]}\n' for h in mine)
                        continue
                    out.write(f'# {rel}\n')
                    written = 0
                    for line in self.files.lines(rel, size):
                        written += len(line) + 1
                        if written > COPY_LIMIT:
                            out.write('[... cut by qa_triage at 20 MB: ask with a '
                                      'pattern ...]\n')
                            break
                        out.write(line + '\n')
            done.append(f'{glob}{f" /{pattern}/" if pattern else ""}: {name} '
                        f'({len(found)} files)')
        return done

    def _ask_tracker(self, req, name):
        words, number = str(req.get('search') or ''), str(req.get('tracker') or '')
        what = f'search "{words}"' if words else f'tracker {number}'
        if words and not self.search:
            return f'{what}: searching is not available'
        if not words and not number.isdigit():
            return f'{what}: not a number'
        try:
            if words:
                hits = self.search(words)
                text = ''.join(f'#{n} {title}\n' for n, title in hits) or 'no issues\n'
                what += f' ({len(hits)} issues)'
            else:
                text = tracker_text(self.tracker(number))
        except (urllib.error.URLError, OSError, KeyError, ValueError) as e:
            return f'{what}: failed ({e})'
        self._write(name, text)
        return f'{what}: {name}'

    def check(self, answer):
        """(ok, report lines, {record file name: text}) for an answer."""
        report, writes = [], {}
        ok = True

        def result(good, line):
            nonlocal ok
            ok = ok and good
            report.append(('ok    ' if good else 'FAIL  ') + line)

        if answer.get('assessment') not in ('right', 'wrong'):
            result(False, f'no answer: {ASSESSMENTS.get(answer.get("assessment"), "?")}')
            return ok, report, writes
        quotes = [q for q in answer.get('evidence') or [] if isinstance(q, dict)]
        found = [q for q in quotes if pack.quote_found(self.workdir, q)]
        result(bool(quotes) and len(found) == len(quotes),
               f'{len(found)} of {len(quotes)} quoted lines found in the evidence')
        for q in quotes:
            if q not in found:
                report.append(f'      not found in {q.get("file")}: '
                              f'"{str(q.get("text"))[:150]}"')

        old = {p.id: p for p in self.problems}
        for change in answer.get('changes') or []:
            pid, text = str(change.get('id')), str(change.get('yaml', ''))
            try:
                p = db.parse(yaml.safe_load(text))
            except (yaml.YAMLError, ValueError, TypeError, AttributeError) as e:
                result(False, f'record {pid} does not load: {e}')
                continue
            if p.id != pid or not pid.isdigit():
                result(False, f'record {pid}: its id must be its tracker\'s number')
                continue
            if pid in old:
                name = os.path.basename(old[pid].source)
                lost = set(old[pid].examples) - set(p.examples)
                if lost:
                    result(False, f'record {pid} loses examples: {", ".join(sorted(lost))}')
            else:
                name = f'{pid}-{_slug(p.title)}.yaml'
                result(*self._tracker_ok(pid, p))
            writes[name] = text.rstrip('\n') + '\n'

        tmp = tempfile.mkdtemp(prefix='qa_triage-doubt-')
        try:
            for name in os.listdir(self.problems_dir):
                if name.endswith('.yaml'):
                    shutil.copy(os.path.join(self.problems_dir, name), tmp)
            for name, text in writes.items():
                with open(os.path.join(tmp, name), 'w') as f:
                    f.write(text)
            try:
                new = db.load(tmp)
            except ValueError as e:
                result(False, f'the records do not load: {e}')
                return ok, report, writes
            self._regressions(answer['problem'], new, writes, old, result, report)
        finally:
            shutil.rmtree(tmp)
        return ok, report, writes

    def _regressions(self, want, new, writes, old, result, report):
        changed = [p for p in new if os.path.basename(p.source) in writes]
        # A job either version of a changed record could apply to may change.
        touched = changed + [old[p.id] for p in changed if p.id in old]
        ids = {p.id for p in new}
        if want is not None and want not in ids:
            result(False, f'there is no record {want}: add one in "changes"')
        r = Triage(new).run(self.job, self.files)
        result(placed(r) == want, f'{self.job.path} (doubted): {describe(r)}; '
                                  f'should be {want or "no record"}')
        if placed(r) != want and want in ids:
            record = next(p for p in new if p.id == want)
            report += [f'      {line}' for line in misses(record, r)]

        settled = list(self.labels)
        for p in new:
            for example in p.examples:
                run, _, jid = example.rpartition('/')
                job = self.jobs_for(run).get(jid) or Job(run, jid, '', '', '')
                settled.append((job, p.id, f'example of {p.id}'))
        changed_ids = {p.id for p in changed}
        for job, expected, where in settled:
            if job.path == self.job.path:
                continue
            if expected not in changed_ids and not any(p.prefilter(job) for p in touched):
                continue
            files = self.files_for(job)
            if not files.glob('teuthology.log'):
                report.append(f'skip  {job.path} ({where}): its archive is gone')
                continue
            r = Triage(new).run(job, files)
            result(placed(r) == expected, f'{job.path} ({where}): {describe(r)}; '
                                          f'should be {expected or "no record"}')

        # Nobody has settled the other jobs, so a change to their results is
        # accepted only for jobs that failed the way the record's jobs did.
        same = {fingerprint(self.job)} | {fingerprint(job) for job, expected, _ in settled
                                          if expected in changed_ids}
        known = {job.path for job, _, _ in settled} | {self.job.path}
        moved = 0
        for job in self.corpus:
            if job.path in known or not any(p.prefilter(job) for p in touched):
                continue
            files = self.files_for(job)
            if not files.glob('teuthology.log'):
                continue
            before = placed(Triage(self.problems).run(job, files))
            after = placed(Triage(new).run(job, files))
            if before == after:
                continue
            moved += 1
            alike = fingerprint(job) in same
            result(alike, f'{job.path} (not settled): {before or "no record"} -> '
                          f'{after or "no record"}' +
                          ('' if alike else f', but it failed differently: '
                                            f'"{job.reason[:160]}"'))
        if self.corpus:
            report.append(f'      {moved} of the {len(self.corpus)} jobs triaged before '
                          f'change result')

    def _tracker_ok(self, number, record):
        try:
            issue = self.tracker(number)
        except urllib.error.HTTPError:
            return False, f'tracker {number} does not exist'
        except (urllib.error.URLError, OSError) as e:
            return True, f'tracker {number} could not be read ({e}): check it by hand'
        if issue['project']['id'] == QA_PROJECT:
            return False, f'tracker {number} lists a QA batch; it is not a problem'
        line = f'tracker {number}: {issue["subject"]} ({issue["status"]["name"]})'
        other = original(issue)
        if other:
            return False, (f'{line}: it is {other[0]}; give the record the number of the '
                           f'issue it names' + (f' (#{other[1]})' if other[1] else ''))
        fields = {c['name']: c.get('value') for c in issue.get('custom_fields', [])}
        # The fix check needs the merge's version, so that a problem seen again
        # after its fix is escalated instead of called a duplicate.
        fixed_in = fields.get('Fixed In')
        if fixed_in and fixed_in not in [f.fixed_in for f in record.fixes]:
            return False, f'{line}; it was fixed in {fixed_in} (PR ' \
                          f'{fields.get("Pull request ID")}), which the record\'s fixes ' \
                          f'must give as fixed_in'
        return True, line

    def _show(self, answer, report, writes):
        a = self.answer = answer
        lines = ['', f'{self.analyst.name}: {ASSESSMENTS.get(a.get("assessment"), "?")}. '
                     f'{a.get("summary", "")}',
                 f'Its answer: {a["problem"] or "no record"}. The result was '
                 f'{describe(self.result)}.', '', str(a.get('explanation', '')).strip()]
        quotes = [q for q in a.get('evidence') or [] if isinstance(q, dict)]
        if quotes:
            lines += ['', 'Quoted:'] + [f'  {q.get("file")}: {q.get("text")}' for q in quotes]
        for name, text in writes.items():
            path = os.path.join(self.problems_dir, name)
            before = []
            if os.path.exists(path):
                with open(path) as f:
                    before = f.read().splitlines()
            lines += [''] + list(difflib.unified_diff(
                before, text.splitlines(), f'a/problems/{name}', f'b/problems/{name}',
                lineterm=''))
        if a.get('tool_suggestions'):
            lines += ['', f'Suggestions for the tool: {a["tool_suggestions"]}']
        lines += ['', 'Checks:'] + report
        text = '\n'.join(lines)
        self.say(text)
        self._write('analysis.md', text + '\n', 'a')

    def _apply(self, answer, writes):
        if not self.write:
            self.say('Nothing written (--dry-run).')
            return
        for name, text in writes.items():
            with open(os.path.join(self.problems_dir, name), 'w') as f:
                f.write(text)
        self.written = [f'problems/{n}' for n in writes]
        if answer['problem'] is None and not self.label_none:
            self.say(f'{self.job.path}: no record should place it' +
                     (f'. Wrote {", ".join(self.written)}' if self.written else ''))
            return
        label = save_label(self.labels_dir, self.job, answer['problem'], self.by, self.why,
                           answer.get('summary', ''))
        self.written.append(os.path.relpath(label, os.path.dirname(self.labels_dir)))
        self.say(f'Settled {self.job.path} as {answer["problem"] or "no record"}. Wrote ' +
                 ', '.join(self.written))


def recorded(r):
    """A triage result as doubt.yaml gives it."""
    entry = {'verdict': r.verdict, 'problem': placed(r), 'path': r.path, 'notes': r.notes}
    if r.agent:
        entry['judge'] = {k: r.agent.get(k) for k in ('judge', 'verdict', 'problem', 'summary')}
    return entry


def lessons(results):
    """What a run's results can teach the records: [(result, expected problem id or
    None for any, why, group size)] for one job of each group the log checks did
    not place, the likeliest to teach something first."""
    found, seen = [], set()
    for r in results:
        key = r.group or fingerprint(r.job)
        if key in seen:
            continue
        size = sum(1 for o in results if (o.group or fingerprint(o.job)) == key)
        if r.verdict == 'ambiguous':
            found.append((1, r, None, f'The checks of more than one record matched this '
                                      f'job ({"; ".join(r.notes)}). Decide which problem it '
                                      'is, and change the records so that only its '
                                      'record matches.', size))
        elif r.agent and r.group == r.job.id:
            said = (f'the judge ({r.agent.get("judge")}) said {r.agent.get("verdict")} '
                    f'{r.agent.get("problem") or ""}: {r.agent.get("summary", "")}')
            if r.problem:
                found.append((0, r, r.problem.id, f'No record\'s log checks placed this job, '
                              f'but {said}. If the judge is right, change the records so '
                              'that the checks place it.', size))
            else:
                found.append((2, r, None, f'No record placed this job, and {said}. If a '
                              'tracker issue already describes this failure, find it and '
                              'add a record for it, so that the checks place jobs like this '
                              'one. If none does, say so: a person will file one.', size))
        else:
            continue
        seen.add(key)
    found.sort(key=lambda lesson: (lesson[0], -lesson[4]))
    return [lesson[1:] for lesson in found]


def learn_from_run(results, files_for, jobs_for, problems_dir, labels_dir, analyst, workdir,
                   tracker, search, corpus, limit, say=print, source=None):
    """Doubt up to limit of a run's lessons, one after the other, so that each
    starts from the records the ones before it changed. Returns a line for each.

    For a new problem, the tracker is first searched with the judge's searches:
    if they find nothing, there is nothing to learn yet, and the analyst is not
    asked; if they do, the analyst is told what they found."""
    lines, left, asked = [], 0, 0
    for r, expected, why, size in lessons(results):
        jobs = r.job.id + (f' and {size - 1} like it' if size > 1 else '')
        searches = [str(s) for s in (r.agent or {}).get('searches') or [] if str(s).strip()]
        if r.verdict != 'ambiguous' and expected is None and search and searches:
            hits, failed = {}, False
            for words in searches[:3]:
                try:
                    hits.update(search(words))
                except (urllib.error.URLError, OSError, ValueError, KeyError):
                    failed = True
            if not hits and not failed:
                line = (f'{jobs}: no tracker issue found by searching for ' +
                        ', '.join(f'"{w}"' for w in searches[:3]) + '; a person should '
                        'file one')
                say(line)
                lines.append(line)
                continue
            if hits:
                why += (' Searching the tracker for ' +
                        ', '.join(f'"{w}"' for w in searches[:3]) + ' found: ' +
                        '; '.join(f'#{n} {title}' for n, title in list(hits.items())[:10]) +
                        '.')
        if asked == limit:
            left += 1
            continue
        asked += 1
        heard = []
        doubt = Doubt(r.job, files_for(r.job), problems_dir, labels_dir, analyst,
                      os.path.join(workdir, r.job.id), files_for, jobs_for, tracker,
                      expected=expected, why=why, by=f'qa_triage ({analyst.name})',
                      recorded=recorded(r), corpus=corpus, search=search, label_none=False,
                      say=heard.append, source=source)
        try:
            settled = doubt.run()
        except JudgeError as e:
            settled, heard = False, [f'not settled: {e}']
        if doubt.written:
            outcome = f'learned {doubt.answer["problem"] or "no record"}, ' \
                      f'wrote {", ".join(doubt.written)}'
        else:
            outcome = 'no record should place it' if settled else \
                heard[-1].strip().splitlines()[-1] if heard else 'no answer'
            if doubt.answer and doubt.answer.get('summary'):
                outcome += f': {doubt.answer["summary"]}'
        cost = doubt.cost()
        line = f'{jobs}: {outcome}' + (f' (cost {cost:.2f})' if cost is not None else '') + \
               f'; see {os.path.join(doubt.workdir, "analysis.md")}'
        say(line)
        lines.append(line)
    if left:
        lines.append(f'{left} more groups left for later runs (--learn-max)')
    return lines
