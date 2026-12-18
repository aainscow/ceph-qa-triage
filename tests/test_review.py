import io
import json
import os
import shlex
import shutil
import subprocess
import tempfile
import time
import types
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest import mock

import yaml

from fakes import RUN, FakeFiles, FakeJudge, job
from test_learn import ARCHIVES, ISSUE, LEAK, OP_REPLY, FakeAnalyst, answer, record, text

from qa_triage import approve, db, learn, report, setup, share, sources, tui, walkscreen, watch
from qa_triage.cli import judge_unplaced, quiet, retriage
from qa_triage.graph import Triage
from qa_triage.review import DIGEST, DISCUSS, LIVE, RESPONSE_TALK, REVISE, Review, State
from qa_triage.sources import SshJobFiles


class Talker(FakeAnalyst):
    """An analyst that can discuss: it says what it was told, and how often."""

    def chat(self, workdir, prompt, session=None, tag=None):
        self.prompts.append((prompt, session))
        return {'text': f'reply {len(self.prompts)}', 'session': 'c1', 'cost': 0.1}


class Program(Talker):
    """An analyst with a program of its own, where it writes the proposal it is
    given, if any."""

    program = 'its program'
    proposal = None

    def interactive(self, workdir, session):
        self.opened = (workdir, session)
        return ['cp', self.proposal, 'proposal.json'] if self.proposal else ['true']


class Reviewing(unittest.TestCase):
    """A review of a run of three jobs, with a judge and an analyst that talks."""

    def setUp(self):
        learn._FINDINGS.clear()
        root = self.root = tempfile.mkdtemp(prefix='qa_triage-review-')
        self.problems = os.path.join(root, 'problems')
        os.makedirs(os.path.join(self.problems, 'rados'))
        with open(os.path.join(self.problems, 'rados', '100-op-reply.yaml'), 'w') as f:
            f.write(text(record(examples=[f'{RUN}/2'])))
        self.verdicts = os.path.join(root, 'verdicts')
        self.judge = FakeJudge({'verdict': 'new', 'summary': 'an unstable write', 'cost': 0.25},
                               'cheap')
        self.analyst = Talker([])
        self.review = self.start()

    extra = {}

    def start(self):
        """A review of the run, as it begins: anew, or again after quitting."""
        root = self.root
        files = {jid: FakeFiles(archive) for jid, archive in ARCHIVES.items() if jid != '5'}
        jobs = [job(jid) for jid in files]
        for jid, (reason, archive) in self.extra.items():
            files[jid] = FakeFiles(archive)
            jobs.append(job(jid, reason=reason))
        triage = Triage(db.load(self.problems), verdicts=self.verdicts,
                        workdir=os.path.join(root, 'judge'))
        results = [triage.run(j, files[j.id]) for j in jobs]
        judge_unplaced(triage, results, files, None)
        self.session = SimpleNamespace(run=RUN, jobs=jobs, out=os.path.join(root, 'out'),
                                       header=[], known={}, triage=triage, results=results,
                                       files=files)
        # Changes are kept once they pass the checks, edits too;
        # test_a_change_waits_for_approval asks first.
        args = SimpleNamespace(problems=self.problems, nodes=os.path.join(root, 'nodes'),
                               settings={'approve': 'always', 'approve_edits': 'always'},
                               cache=os.path.join(root, 'cache'))

        def learning():
            return dict(files_for=lambda j: files[j.id], jobs_for=lambda run: {j.id: j for j in jobs},
                        problems_dir=self.problems, labels_dir=os.path.join(root, 'labels'),
                        workdir=os.path.join(root, 'out', 'learn'), tracker=lambda n: ISSUE,
                        search=None, corpus=[], limit=5, source=None, nodes_dir=None,
                        history={}, relearn=False, known={}, budget=None, earlier=[])

        self.out = io.StringIO()
        review = Review(self.session, self.judge, self.analyst, learning,
                        lambda rs: retriage(triage, rs, files, None, quiet),
                        {'cheap': 'coins', 'fake': 'coins'}, args, stdout=self.out)
        # The tracker is not asked: its issues are open, as far as a test knows.
        review.read_issue = lambda number: {}
        return review

    def run_command(self, line):
        self.out.seek(0)
        self.out.truncate()
        stop = self.review.onecmd(line)
        return self.out.getvalue(), stop

    def run_with_a_qa_tracker(self):
        self.session.header = ['QA tracker https://tracker.ceph.com/issues/82144, PRs under '
                               'test: #300']
        self.session.triage.batch_prs = {'300'}
        self.session.triage.branches = {'b': [('PR #300', 'c1', 'p1', ['src/a.cc'])]}

    def wrapping_screen(self, answer, review=None):
        """The screen of review (by default the run's), with what the person answers each
        box scripted by answer(title, options), and what it starts, shows and copies
        kept."""
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.bg, screen.offered, screen.flash = \
            tui.Model(review or self.review), None, set(), None
        screen.queued = []
        self.started, self.shown, self.asked = [], [], []
        screen.draw = lambda *a, **k: None
        screen.choose = lambda title, options, chosen=0, body=(), **k: self.asked.append(
            title) or answer(title, options)
        screen.background = lambda title, line, kind='judge', **k: self.started.append(
            (line, kind))
        screen.pager = lambda title, lines: self.shown.append((title, list(lines)))
        screen.ask = lambda *a, **k: ''
        return screen


class TestReview(Reviewing):
    def test_lessons_at_once(self):
        # learn all, with lessons_at_once: each lesson asks the analyst before either
        # has an answer, and the jobs are triaged again once, after them all.
        import threading
        self.run_command('judge all')
        both = threading.Barrier(2, timeout=10)

        class Together(Talker):
            def ask(self, workdir, prompt, kind='verdict', session=None, tag=None):
                both.wait()
                return super().ask(workdir, prompt, kind, session, tag)

        self.review.analyst = Together([answer(None, assessment='unsure') for _ in range(2)])
        self.review.args.lessons_at_once = 'all'
        again, retriaged = self.review.again, []
        self.review.again = lambda: retriaged.append(True) or again()
        said, _ = self.run_command('learn all')
        self.assertIn('2 lessons, 2 at a time. Each line starts with the ID of its job', said)
        self.assertIn('1: 1 and 1 like it: asking fake', said)
        self.assertIn('\n3: asking fake', said)
        # Each line of what a lesson says begins with its job.
        self.assertIn('3: Checks:\n3: FAIL  no answer: it cannot tell', said)
        self.assertEqual(retriaged, [True])
        self.assertEqual(self.review.to_learn(), [])

    def test_looking_is_free(self):
        said, _ = self.run_command('summary')
        self.assertIn('  [1]    TR 100  1, 2  problem 100', said)
        self.assertIn('  [2] new, unmatched: 3', said)
        self.assertIn('Cost: nothing; no judge or analyst was asked.', said)
        said, _ = self.run_command('show 2')
        self.assertIn('1. What went wrong first? workunit', said)
        self.assertIn('  record TR 100: confirm /objecter.op_reply/ not found', said)
        said, _ = self.run_command('grep 3 bouncing remote/*/log/*')
        self.assertIn('remote/h1/log/ceph-osd.0.log:1: unstable write', said)
        said, _ = self.run_command('files 3 remote/*/log/*')
        self.assertIn('remote/h1/log/ceph-osd.0.log', said)
        argv = self.review.opening('3 remote/h1/log/ceph-osd.0.log:1')
        self.assertEqual(argv[-2:], ['+1', os.path.join(self.review.args.cache, 'opened', RUN,
                                                        '3', 'remote/h1/log/ceph-osd.0.log')])
        # By default, where its result starts, if it cites a line.
        with self.assertRaisesRegex(ValueError, 'give the file and line'):
            self.review.opening('1')
        with mock.patch('qa_triage.report.start', lambda r: ' (teuthology.log:1)'):
            self.assertEqual(self.review.opening('1')[-2], '+1')
        self.assertIn('problem 100', self.run_command('comment')[0])
        self.assertEqual(self.review.prompt, f'{RUN.split("-distro-")[0][-40:]} [no AI yet]> ')

    def test_mistakes(self):
        self.assertIn('no group or job "9"', self.run_command('show 9')[0])
        self.assertIn('No command "frobnicate"', self.run_command('frobnicate')[0])
        self.assertIn('give a regex', self.run_command('grep 1')[0])
        self.assertIn('is not in the archive of job 3',
                      self.run_command('open 3 remote/h9/log/ceph-osd.0.log:1')[0])

    def test_show_leaves_the_history_out_at_first(self):
        self.run_command('judge 2')
        said, _ = self.run_command('show 2')
        # The latest explanation, and none of what came before it.
        self.assertIn('Why, according to the judge (cheap):', said)
        self.assertNotIn('From the judge (cheap)', said)
        self.assertNotIn('What the tree found:', said)
        self.assertIn('Left out: what the agents said before and what the tree and the records '
                      'found. Press h (or type history) to show them.', said)
        self.assertIn('History on', self.run_command('history')[0])
        said, _ = self.run_command('show 2')
        self.assertIn('From the judge (cheap)', said)
        self.assertIn('What the tree found:', said)
        self.assertNotIn('Left out', said)
        self.assertIn('History off', self.run_command('history off')[0])
        self.assertIn('history on, history off', self.run_command('history maybe')[0])
        self.assertFalse(self.review.history)
        # A group no agent has explained: what the tree and the records found.
        said, _ = self.run_command('show 1')
        self.assertIn('What the tree found:', said)
        self.assertNotIn('Left out', said)

    def test_the_judge_costs(self):
        said, _ = self.run_command('judge 2')
        self.assertIn('3: new, unmatched (cost 0.25)', said)
        self.assertIn('an unstable write', said)
        # What it failed on, then why, come first in show, and so in the full screen's
        # lower pane; then where the logs are, and what was said and found.
        # What was said before is history, which show leaves out at first.
        self.run_command('history on')
        said, _ = self.run_command('show 2')
        self.assertTrue(said.startswith('New issue: the judge said: an unstable write (new, '
                                        'unmatched)\n\nWhy, according to the judge (cheap):\n'
                                        'an unstable write\n\n' + '─' * 40), said)
        self.assertIn('Jobs: 3\nDescription: rados/basic/', said)
        self.assertRegex(said, r'From the judge \(cheap\), [-\d :]+, for 0.25:\n\nan unstable '
                               r'write\n\n3: new, unmatched \(cost 0.25\)\nThe judge \(cheap\) said '
                               r'new : an unstable write')
        self.assertIn('[0.25 coins]', self.review.prompt)
        # Asking again shows what it said, for nothing, unless asked again on purpose.
        said, _ = self.run_command('judge 2')
        self.assertIn('Asked before', said)
        self.assertIn('The judge (cheap) said new : an unstable write', said)
        self.assertEqual(len(self.judge.calls), 1)
        self.run_command('judge 2 again')
        self.assertEqual(len(self.judge.calls), 2)

    def test_judges_at_once(self):
        # judge all, with judges_at_once: each group asks the judge before either has
        # an answer; each line of one begins with its job, and every cost is kept.
        import threading
        both = threading.Barrier(2, timeout=10)
        judge, seen = self.judge, []

        class Together(FakeJudge):
            def __call__(self, workdir, prompts):
                both.wait()
                seen.append(dict(review.at_work))
                # Neither answers, and leaves the groups at work, until both have looked.
                both.wait()
                return judge(workdir, prompts)

        review = self.review
        review.judge = Together({}, 'cheap')
        review.args.judges_at_once = 4
        said, _ = self.run_command('judge all')
        self.assertIn('2 groups, 2 at a time. Each line starts with the ID of its job', said)
        self.assertIn('Group 1 of 2, job ', said)
        self.assertIn('Group 2 of 2, job ', said)
        self.assertIn('1: 1,2: duplicate 100, as the tree and the records decided; the judge '
                      'disagrees: it says new (cost 0.25)', said)
        self.assertIn('3: 3: new, unmatched (cost 0.25)', said)
        # While they worked, both groups were at work; then neither is.
        self.assertEqual([sorted(s) for s in seen], [['1', '3'], ['1', '3']])
        self.assertIsNone(review.at_work)
        self.assertEqual(review.unjudged(), [])
        self.assertEqual(sum(c for _, c in self.session.triage.spent), 0.5)
        self.assertEqual(len(review.state.spent), 2)

    def test_the_ai_is_shared_by_turns(self):
        # One turn of the judge, as watch's runs share them: the groups are judged one
        # at a time, though judges_at_once is more, and the one waiting is said to.
        import threading
        review, judge, at_once, seen = self.review, self.judge, [], []
        lock = threading.Lock()

        class Counting(FakeJudge):
            def __call__(self, workdir, prompts):
                with lock:
                    at_once.append(1)
                    seen.append((len(at_once), set(review.waiting_for_ai)))
                try:
                    import time
                    time.sleep(0.2)
                    return judge(workdir, prompts)
                finally:
                    with lock:
                        at_once.pop()

        review.judge = Counting({}, 'cheap')
        review.args.judges_at_once = 4
        review.turns = {'judge': threading.BoundedSemaphore(1)}
        self.run_command('judge all')
        self.assertEqual([n for n, _ in seen], [1, 1])
        # While the first was judged, the other waited.
        self.assertEqual(len(seen[0][1]), 1)
        self.assertEqual(seen[1][1], set())
        self.assertEqual(review.waiting_for_ai, set())
        self.assertEqual(review.unjudged(), [])

    def test_the_prs_under_test(self):
        triage = self.session.triage
        self.assertIn('No PRs under test', self.run_command('prs')[0])
        self.session.header = ['QA tracker https://tracker.ceph.com/issues/555, PRs under '
                               'test: #100, #200']
        triage.batch_prs = {'200', '100'}
        triage.branches = {'abc': [('PR #200', 'c', 'p', ['src/osd/a.cc', 'b.cc']),
                                   ('PR #300', 'c', 'p', ['qa/x.sh'])]}
        self.review.results[0].suspects = [('PR #300', 'qa/x.sh')]
        self.assertEqual(self.review.qa_tracker(), '555')
        self.assertEqual(list(self.review.under_test()), ['100', '200', '300'])
        titles = {'100': ('osd: a fix', 'open'), '300': ('qa: a test', 'merged')}
        with mock.patch('qa_triage.review.pr_title', titles.get):
            said, _ = self.run_command('prs')
        self.assertIn('3 PRs under test, of QA tracker https://tracker.ceph.com/issues/555:',
                      said)
        self.assertIn('#100  osd: a fix (open)\n    its QA tracker lists it: '
                      'https://github.com/ceph/ceph/pull/100', said)
        self.assertIn('#200  (GitHub did not say its title)\n    its QA tracker lists it; '
                      'merged into its branch, changing 2 files', said)
        self.assertIn('#300  qa: a test (merged)\n    merged into its branch, changing 1 '
                      'file: https://github.com/ceph/ceph/pull/300\n    the jobs of group 1 '
                      'ran a file it changes', said)

    def test_judging_all_the_groups_left(self):
        # Those the tree and the records decided too: the judge checks them.
        self.assertEqual(len(self.review.unjudged()), 2)
        self.judge.verdict = dict(self.judge.verdict, explanation='The OSD bounced a write.')
        said, _ = self.run_command('judge all')
        # What it explains comes first.
        self.assertIn('Group 1 of 2, job 1:\nThe OSD bounced a write.\n\n1,2: duplicate 100, '
                      'as the tree and the records decided; the judge disagrees: it says new '
                      '(cost 0.25)', said)
        self.assertIn('Group 2 of 2, job 3:\nThe OSD bounced a write.\n\n3: new, unmatched (cost '
                      '0.25)', said)
        # A decision the judge disagrees with stands, and is for the analyst.
        self.assertEqual([r.verdict for r in self.review.results[:2]], ['duplicate'] * 2)
        self.assertIs(self.review.results[0].opinion['agrees'], False)
        self.assertIn('The analyst could learn from 2 groups, so that the tree and the '
                      'records can decide jobs like them without help next time', said)
        self.assertIn('  [1] 1: The tool decided this job by itself: duplicate 100', said)
        self.assertIn('Its judge (cheap), asked to check that, disagrees', said)
        self.assertIn('  [2] 3: No record placed this job, and the judge (cheap) said new',
                      said)
        self.assertEqual(self.review.unjudged(), [])
        self.assertIn('Every group has been judged.', self.run_command('judge all')[0])
        self.assertEqual(len(self.judge.calls), 2)
        # The analyst learns from each, the disagreement first; then from none.
        self.analyst.answers = [answer(None, assessment='unsure') for _ in range(2)]
        said, _ = self.run_command('learn all')
        self.assertIn('Group 1 of 2, job 1:', said)
        self.assertIn('Group 2 of 2, job 3:', said)
        self.assertIn('Its judge (cheap), asked to check', self.analyst.prompts[0][0])
        self.assertEqual(self.review.to_learn(), [])
        self.assertIn('Nothing to learn from', self.run_command('learn all')[0])
        # Starting again: the judge's answers, from those kept by their evidence.
        self.review = self.start()
        self.assertIs(self.review.results[0].opinion['agrees'], False)
        self.assertEqual(len(self.judge.calls), 2)

    def test_the_analyst_learns(self):
        new = record(id='200', pattern='bouncing to primary', examples=[f'{RUN}/3'])
        new['confirm'][0]['file'] = 'remote/*/log/ceph-osd.*.log'
        self.analyst.answers = [answer('200', [new], quotes=(('teuthology.log', 'FAILED test'),))]
        # Not judged yet, and not new for sure: there is nothing to learn from it.
        said, _ = self.run_command('learn 2')
        self.assertIn('Nothing to learn from it', said)
        self.run_command('judge 2')
        said, _ = self.run_command('learn 2')
        self.assertIn('3: learned 200', said)
        # The analyst's answer, its change and the checks, not a pointer to them.
        # What was said before is history, which show leaves out at first.
        self.run_command('history on')
        said, _ = self.run_command('show 2')
        self.assertRegex(said, r'From a lesson \(fake\), [-\d :]+, for 0.50:')
        self.assertIn('fake: the result is wrong. a summary', said)
        self.assertIn('+++ b/problems/rados/200-problem-200.yaml', said)
        self.assertIn('Checks:', said)
        said, _ = self.run_command('summary')
        self.assertIn('  [2]    TR 200  3  problem 200', said)
        self.assertIn('Cost: cheap 0.25 coins (1 judge); fake 0.50 coins (1 lesson). In all: '
                      '0.75 coins; in this review: 0.75 coins.', said)
        # The lesson is not paid for again.
        said, _ = self.run_command('learn 2')
        self.assertIn('Asked before', said)
        self.assertEqual(len(self.analyst.prompts), 1)

    def test_a_judge_that_cannot_answer_anything_says_so(self):
        # A judge whose every request would fail the same way, as one whose license is
        # not accepted: the review says why, rather than a note on each group.
        from qa_triage import agents

        class Broken(type(self.review.judge)):
            def __call__(self, workdir, prompts):
                raise agents.AgentUnusable('cheap cannot answer anything: Bob Shell says a '
                                           'license agreement is required')
        self.review.judge.__class__ = Broken
        said, _ = self.run_command('judge 2')
        self.assertIn('error: cheap cannot answer anything: Bob Shell says a license '
                      'agreement is required', said)
        self.assertNotIn('Note: cheap cannot answer', said)

    def test_a_lesson_not_begun_or_stopped_is_asked_again(self):
        self.run_command('judge 2')
        # An analyst that gives nothing at all, as one out of credit does: nothing kept.
        self.analyst.ask = lambda *args, **kwargs: (_ for _ in ()).throw(
            learn.JudgeError('fake gave no answer (exit 1): out of credit'))
        said, _ = self.run_command('learn 2')
        self.assertIn(learn.NOT_BEGUN + 'fake gave no answer', said)
        self.assertIsNone(self.review.state.latest(self.review.results[1].job.id, 'lesson'))
        # Stopped by a person, from the screen: nothing kept either.
        self.analyst.ask = lambda *args, **kwargs: (_ for _ in ()).throw(
            learn.Stopped('fake: stopped'))
        said, _ = self.run_command('learn 2')
        self.assertIn('Stopped. Nothing it was doing was kept', said)
        self.assertIsNone(self.review.state.latest(self.review.results[1].job.id, 'lesson'))
        self.assertNotIn('Asked before', self.run_command('learn 2')[0])

    def test_starting_again_keeps_what_was_paid_for(self):
        self.run_command('judge 2')
        self.run_command('discuss 2 why did it fail?')
        self.review = self.start()
        # What was said before is history, which show leaves out at first.
        self.run_command('history on')
        said, _ = self.run_command('show 2')
        self.assertIn('The discussion with fake:', said)
        self.assertIn('you:\n  why did it fail?\n\nfake:\n  reply 1', said)
        self.assertIn('From the judge (cheap)', said)
        # Its verdict is back, from the one kept, without asking the judge, and
        # without gathering its evidence again.
        self.assertEqual((self.session.results[2].verdict, self.session.results[2].agent['verdict']),
                         ('new', 'new'))
        self.assertEqual(len(self.judge.calls), 1)
        self.assertIn("cheap's earlier verdict, read from the cache",
                      self.session.results[2].notes)
        self.assertIn('Cost: cheap 0.25 coins (1 judge); fake 0.10 coins (1 discussion). In '
                      'all: 0.35 coins.', self.run_command('cost')[0])

    def test_retriage_says_what_changed(self):
        said, _ = self.run_command('retriage')
        self.assertIn('Triaged the 3 jobs again with the current records and tree: no '
                      'results changed.', said)
        # A record edited by hand no longer places job 1.
        with open(os.path.join(self.problems, 'rados', '100-op-reply.yaml'), 'w') as f:
            f.write(text(record(examples=[f'{RUN}/2'], exclude=[
                {'file': 'teuthology.log', 'pattern': 'Leak_DefinitelyLost'}])))
        said, _ = self.run_command('retriage')
        self.assertIn('1 changed.', said)
        self.assertRegex(said, r'  1: duplicate 100 \(.*\) -> new')

    def test_a_discussion(self):
        said, _ = self.run_command('discuss 2 is it a race?')
        self.assertIn('fake:\n  reply 1', said)
        prompt, session = self.analyst.prompts[0]
        # A first message gives it the evidence, what the tree found, and the question.
        self.assertIsNone(session)
        self.assertIn('A person is reviewing this failed job', prompt)
        self.assertIn('What the tool did with this job before you:', prompt)
        self.assertTrue(prompt.endswith('is it a race?'))
        self.assertTrue(os.path.exists(os.path.join(self.root, 'out', 'learn', 'discuss-3',
                                                    'explanation.txt')))
        # Then it continues the session.
        self.run_command('discuss 2 and then?')
        self.assertEqual(self.analyst.prompts[1], ('and then?', 'c1'))
        self.assertIn('give a group', self.run_command('discuss')[0])

    def test_a_discussion_after_another_agents_lesson(self):
        # Bob learned from the job; Claude, asked now, cannot go on with Bob's session:
        # it is given the job's evidence afresh, and what Bob said.
        r = self.review.results[2]
        self.analyst.resumes = True
        workdir = os.path.join(self.root, 'out', 'learn', 'bobs')
        os.makedirs(workdir)
        self.review.state.keep([r], 'lesson', 'bob', 0.5, ['Bob found it leaked.'],
                               session='b1', workdir=workdir)
        self.run_command('discuss 2 is it a race?')
        prompt, session = self.analyst.prompts[0]
        self.assertIsNone(session)
        self.assertIn('A person is reviewing this failed job', prompt)
        self.assertIn('Bob found it leaked.', prompt)
        self.assertTrue(os.path.exists(os.path.join(self.root, 'out', 'learn',
                                                    f'discuss-{r.job.id}', 'explanation.txt')))

    def test_a_doubt(self):
        self.analyst.answers = [answer(None, [record(examples=[f'{RUN}/2'], exclude=[
            {'file': 'teuthology.log', 'pattern': 'Leak_DefinitelyLost'}])])]
        said, _ = self.run_command('doubt 1 --says new it leaked')
        self.assertIn('1: doubted, settled, wrote problems/rados/100-op-reply.yaml', said)
        self.assertIn('Why you are asked: it leaked', self.analyst.prompts[0][0])

    def hold_a_doubt(self):
        """A doubt whose change waits for approval, as on the full screen."""
        self.review.args.settings = {'approve': 'ask'}
        self.analyst.answers = [answer(None, [record(examples=[f'{RUN}/2'], exclude=[
            {'file': 'teuthology.log', 'pattern': 'Leak_DefinitelyLost'}])],
            summary='The monitor leaked a buffer at exit.')]
        said, _ = self.run_command('doubt 1 --says new it leaked')
        self.assertIn('the change waits for approval', said)

    def record_text(self):
        with open(os.path.join(self.problems, 'rados', '100-op-reply.yaml')) as f:
            return f.read()

    def number(self, job_id):
        """The number of the group job_id is in now."""
        return next(n for n, (_, rs) in enumerate(report.groups(self.review.results), 1)
                    if any(r.job.id == job_id for r in rs))

    def test_a_doubts_response_agrees_and_is_accepted_or_dismissed(self):
        self.hold_a_doubt()
        said, _ = self.run_command('response 1')
        self.assertIn('Here is the response from fake:\n\nThe monitor leaked a buffer '
                      'at exit.', said)
        self.assertIn('It says the job is new (no record has this problem).\nYou said new '
                      '(no record has this problem): it agrees with you.', said)
        self.assertIn('Its change waits for your approval:', said)
        self.assertIn('It changes problems/rados/100-op-reply.yaml.', said)
        self.assertIn('accept 1 dismiss 1; talk 1 response discusses it', said)
        self.assertEqual(self.review.response_lines('1')[1], ['accept', 'dismiss'])
        said, _ = self.run_command('accept 1')
        self.assertIn('Kept the response to the doubt about 1: wrote '
                      'problems/rados/100-op-reply.yaml, labels/', said)
        self.assertIn('Leak_DefinitelyLost', self.record_text())
        self.assertEqual(self.review.waiting(), [])
        lines, can = self.review.response_lines('1')
        self.assertIn('You accepted it.', lines)
        self.assertEqual(can, [])
        self.assertIn('there is no response to accept',
                      self.run_command(f'accept {self.number("1")}')[0])
        # Dismissed, nothing it made is kept.
        self.setUp()
        self.hold_a_doubt()
        said, _ = self.run_command('dismiss 1')
        self.assertIn('1: its response is dismissed, and nothing it made is kept', said)
        self.assertNotIn('Leak_DefinitelyLost', self.record_text())
        self.assertEqual(self.review.waiting(), [])
        self.assertIn('You dismissed it.', self.review.response_lines('1')[0])

    def test_a_doubts_response_that_kept_nothing_says_what_failed(self):
        # It agrees with the person, but the records still place the job: nothing is
        # kept, and the response says which check stopped it, for the person to discuss.
        self.analyst.answers = [answer(None, summary='It is new.')] * 10
        self.run_command('doubt 1 --says new it is not 100')
        lines, can = self.review.response_lines('1')
        text = '\n'.join(lines)
        self.assertIn('You said new (no record has this problem): it agrees with you.', text)
        self.assertIn('Nothing is kept: its answer failed these checks:', text)
        self.assertIn('would be placed in 100, not new.', text)
        self.assertEqual(can, ['dismiss'])

    def test_a_doubts_response_that_disagrees_is_accepted(self):
        # The person says job 1 is 100, as the tool does; the analyst says it is new,
        # with an exclude: it disagrees, and its change is kept aside, for the person.
        self.analyst.answers = [answer(None, [record(examples=[f'{RUN}/2'], exclude=[
            {'file': 'teuthology.log', 'pattern': 'Leak_DefinitelyLost'}])],
            summary='The monitor leaked a buffer at exit.')]
        self.run_command('doubt 1 --says 100 it is 100')
        self.assertNotIn('Leak_DefinitelyLost', self.record_text())
        lines, can = self.review.response_lines('1')
        self.assertIn('You said TR 100, problem 100: it disagrees with you.', lines)
        self.assertIn('It disagrees with you, and its answer passed the checks. If it '
                      'convinced you, accept it and the job will be settled as it says, with '
                      'its change (held until then).', lines)
        self.assertEqual(can, ['accept', 'dismiss'])
        said, _ = self.run_command('accept 1')
        self.assertIn('Kept the response to the doubt about 1: wrote', said)
        self.assertIn('Leak_DefinitelyLost', self.record_text())
        # The job is the person's now, as the analyst said.
        [(j, problem, who)] = learn.load_labels(os.path.join(self.root, 'labels'))
        self.assertEqual((j.id, problem), ('1', None))
        self.assertNotIn('qa_triage', who)

    def test_a_doubts_response_is_discussed_in_the_analysts_program(self):
        self.analyst = Program([])
        self.review = self.start()
        self.review.args.settings = {'approve': 'ask'}
        change = [record(examples=[f'{RUN}/2'], exclude=[
            {'file': 'teuthology.log', 'pattern': 'Leak_DefinitelyLost'}])]
        self.analyst.answers = [answer(None, change, summary='It leaked.'),
                                answer(None, change, summary='As we said, it leaked.')]
        self.run_command('doubt 1 --says new it leaked')
        [(before, _)] = self.review.waiting()
        said, _ = self.run_command('talk 1 response')
        # It goes on from the doubt's own session, told to discuss, not to look further;
        # then, once the person leaves its program, it gives its final answer there.
        self.assertEqual(self.analyst.prompts[1], (RESPONSE_TALK, 's1'))
        self.assertEqual(self.analyst.opened[1], 'c1')
        prompt, session = self.analyst.prompts[2]
        self.assertEqual(session, 'c1')
        self.assertIn(DIGEST, prompt)
        self.assertIn('1: its final answer, its change waits for your approval', said)
        lines, can = self.review.response_lines('1')
        self.assertIn('Here is the response from fake after your discussion:', lines)
        self.assertIn('As we said, it leaked.', lines)
        self.assertEqual(can, ['accept', 'dismiss'])
        # What it answered before gave way to its final answer.
        [(after, _)] = self.review.waiting()
        self.assertEqual(after, before)
        self.assertIn('discuss its response first',
                      self.run_command('digest 2')[0])

    def test_a_change_that_waits_is_approved(self):
        self.hold_a_doubt()
        said, _ = self.run_command('pending')
        self.assertIn(f'[1] {RUN}/1', said)
        self.assertIn('    The monitor leaked a buffer at exit.', said)
        # It settles the job as new, but record 100 nearly fits it: jobs like it are not
        # called new by the tool alone, and the person who approves it is told so.
        self.assertIn('It settles this job only: it is new, but the tool cannot tell that by '
                      'itself, as record 100 nearly fits it, so jobs that fail the same way are '
                      'left for a judge (costs AI) or a person. It changes '
                      'problems/rados/100-op-reply.yaml.', said)
        self.assertIn('Leak_DefinitelyLost', self.run_command('change 1')[0])
        self.assertNotIn('Leak_DefinitelyLost', self.record_text())
        self.assertIn('give the numbers of waiting changes (1 to 1) or all',
                      self.run_command('approve 2')[0])
        said, _ = self.run_command('approve 1')
        self.assertIn(f'{RUN}/1: kept, wrote problems/rados/100-op-reply.yaml', said)
        self.assertIn('Kept 1 of the 1 change.', said)
        self.assertIn('Leak_DefinitelyLost', self.record_text())
        self.assertEqual(self.review.waiting(), [])
        self.assertIn('No change waits for approval.', self.run_command('pending')[0])

    def test_a_change_that_waits_says_why_it_is_not_kept(self):
        self.hold_a_doubt()
        # Meanwhile, the record gained an example, which it places, whose log has the
        # leak too: the change, made again with it, does not place it.
        self.change_record(examples=[f'{RUN}/2', f'{RUN}/3'])
        self.session.files['3'] = FakeFiles({'teuthology.log': [OP_REPLY, LEAK]})
        said, _ = self.run_command('approve 1')
        failing = (f'    With this change, {RUN}/3, an example of record 100, would be new, '
                   'placed in no record, not 100.')
        line = (f'{RUN}/1: not kept, so it is still waiting; reject drops it. Checked '
                'again against the library as it is now, it fails these checks, which stop a '
                'change from undoing what the library already gets right:')
        self.assertIn(f'{line}\n{failing}\nRun "revise 1" to ask the analyst', said)
        self.assertIn('Kept 0 of the 1 change.', said)
        self.assertEqual(len(self.review.waiting()), 1)
        # The screen shows that, not only how many were kept.
        self.assertEqual(tui.not_kept(said.split('\n')), [line, failing])

    def git_library(self):
        """The library in a git repository, as the shared one is: a change that waits
        is a commit on it, made on the library as it was."""
        patcher = mock.patch.dict(os.environ, {
            'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't',
            'GIT_COMMITTER_EMAIL': 't@t', 'GIT_CONFIG_GLOBAL': os.devnull,
            'GIT_CONFIG_NOSYSTEM': '1'})
        patcher.start()
        self.addCleanup(patcher.stop)
        for args in (['init', '-q', '-b', 'main'], ['add', 'problems'],
                     ['commit', '-q', '-m', 'library']):
            subprocess.run(['git', '-C', self.root, *args], check=True, capture_output=True)

    def change_record(self, **changed):
        """Change the record as another's lesson would, meanwhile."""
        data = dict(yaml.safe_load(self.record_text()), **changed)
        with open(os.path.join(self.problems, 'rados', '100-op-reply.yaml'), 'w') as f:
            yaml.safe_dump(data, f, sort_keys=False)

    def test_a_change_that_waits_is_made_again_onto_the_library_as_it_is(self):
        self.hold_a_doubt()
        self.change_record(also=['200'])
        said, _ = self.run_command('approve 1')
        self.assertIn(f'{RUN}/1: kept (remade on top of what others changed meanwhile: '
                      'record 100 (also)), wrote problems/rados/100-op-reply.yaml', said)
        data = yaml.safe_load(self.record_text())
        self.assertEqual(data['also'], ['200'])
        self.assertEqual(data['exclude'], [{'file': 'teuthology.log',
                                            'pattern': 'Leak_DefinitelyLost'}])
        self.assertEqual(self.review.waiting(), [])

    def test_a_change_kept_before_what_it_was_made_on_was_is_made_again_too(self):
        # From its commit, on the library as it was.
        self.git_library()
        self.hold_a_doubt()
        [(path, held)] = self.review.waiting()
        self.assertTrue(held['commit'])
        with open(path, 'w') as f:
            json.dump({k: v for k, v in held.items() if k not in ('before', 'writes')}, f)
        self.change_record(also=['200'])
        said, _ = self.run_command('approve 1')
        self.assertIn('Kept 1 of the 1 change.', said)
        data = yaml.safe_load(self.record_text())
        self.assertEqual((data['also'], len(data['exclude'])), (['200'], 1))

    def forget_what_it_was_made_on(self):
        """The change that waits, as one kept before changes kept the files they were
        made on, and the analyst that made them."""
        [(path, held)] = self.review.waiting()
        with open(path, 'w') as f:
            json.dump({k: v for k, v in held.items() if k not in ('before', 'analyst')}, f)
        return path

    def test_a_change_that_does_not_know_what_it_was_made_on(self):
        # As a change kept before others wrote the same record differently: the two
        # clash, and it no longer passes as it was.
        self.hold_a_doubt()
        self.forget_what_it_was_made_on()
        self.change_record(title='another title', examples=[f'{RUN}/2', f'{RUN}/3'])
        said, _ = self.run_command('approve 1')
        self.assertIn('    record 100: another lesson may have changed it meanwhile, with a '
                      'different title\nRun "revise 1" to ask the analyst', said)
        # Where they clash but it passes as it was, it is kept as it was.
        self.change_record(examples=[f'{RUN}/2'])
        said, _ = self.run_command('approve 1')
        self.assertIn('Kept 1 of the 1 change.', said)
        self.assertEqual(yaml.safe_load(self.record_text())['title'], 'problem 100')

    def test_a_revision_in_a_new_session_keeps_the_old_evidence(self):
        self.hold_a_doubt()
        path = self.forget_what_it_was_made_on()
        with open(path) as f:
            held = json.load(f)
        held['analyst'] = 'another'
        with open(path, 'w') as f:
            json.dump(held, f)
        self.change_record(exclude=[{'file': 'teuthology.log', 'pattern': 'never seen'}],
                           examples=[f'{RUN}/2', f'{RUN}/3'])
        quoted = os.path.join(held['workdir'], 'requested', '1-1.txt')
        os.makedirs(os.path.dirname(quoted), exist_ok=True)
        with open(quoted, 'w') as f:
            f.write('what the lesson requested\n')
        self.analyst.answers = [answer(None, assessment='unsure', summary='Not sure.')]
        self.run_command('revise 1')
        prompt, session = self.analyst.prompts[-1]
        self.assertIsNone(session)
        self.assertIn(REVISE.split('{why}')[0], prompt)
        self.assertTrue(os.path.exists(quoted))
        self.assertTrue(os.path.exists(held['workdir'].rstrip(os.sep) + '-revised'))

    def test_the_screen_says_what_a_revision_came_to(self):
        screen = self.wrapping_screen(lambda title, options: None)
        offered = []
        screen.offer_changes = lambda: offered.append(True)
        for said, shown in ((f'{RUN}/1: revised, but its revision does not pass the checks '
                             'either, so the old change still waits: reject drops it (cost '
                             '1.00); see x/analysis.md', True),
                            (f'{RUN}/1: revised, its new change waits for your approval in '
                             'place of the old: A asks about it (cost 1.00); see x', False)):
            self.shown.clear()
            screen.finished({'kind': 'analyst', 'line': f'revise {RUN}/1', 'job': '1',
                             'title': 'Revising the change', 'out': io.StringIO(said + '\n')})
            self.assertEqual(screen.flash, said)
            self.assertEqual(bool(self.shown), shown)
        self.assertEqual(offered, [True])

    def test_a_change_that_clashes_is_made_again_by_the_analyst(self):
        self.hold_a_doubt()
        theirs = [{'file': 'teuthology.log', 'pattern': 'never seen'}]
        self.change_record(exclude=theirs)
        said, _ = self.run_command('approve 1')
        self.assertIn(f'{RUN}/1: not kept, so it is still waiting; reject drops it. Others '
                      'have changed the same files meanwhile, in ways that clash with it:\n'
                      '    record 100: another lesson changed it meanwhile too, with a '
                      'different exclude\n'
                      'Run "revise 1" to ask the analyst to remake it for the library as '
                      'it is now (costs AI).', said)
        both = theirs + [{'file': 'teuthology.log', 'pattern': 'Leak_DefinitelyLost'}]
        self.analyst.answers = [answer(None, [record(examples=[f'{RUN}/2'], exclude=both)],
                                       summary='The monitor leaked; both excluded.')]
        said, _ = self.run_command(f'revise {RUN}/1')
        # In the session it made the change in, told why it cannot be kept now.
        self.assertEqual(self.analyst.prompts[-1], (
            REVISE.format(why='record 100: another lesson changed it meanwhile too, with a '
                              'different exclude'), 's1'))
        self.assertIn(f'{RUN}/1: revised, its new change waits for your approval and '
                      'replaces the old one (press A to review it)', said)
        [(_, held)] = self.review.waiting()
        self.assertEqual(held['summary'], 'The monitor leaked; both excluded.')
        said, _ = self.run_command('approve 1')
        self.assertIn('Kept 1 of the 1 change.', said)
        self.assertEqual(yaml.safe_load(self.record_text())['exclude'], both)

    def test_a_change_the_library_has_made_already(self):
        # Its job is placed as it would place it: it may not be needed any more.
        r = next(r for r in self.review.results if r.job.id == '2')
        self.assertIn('The library already places the job in 100',
                      self.review._needless(SimpleNamespace(result=r), {'problem': '100'}))
        self.assertEqual(self.review._needless(SimpleNamespace(result=r), {'problem': None}),
                         '')

    def test_the_screen_offers_to_revise_a_change_not_kept(self):
        self.hold_a_doubt()
        [(path, _)] = self.review.waiting()
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.bg, screen.offered, screen.flash = tui.Model(self.review), None, \
            {path}, None
        asked, started = [], []
        screen.draw = lambda: None
        screen.choose = lambda title, options, chosen=0, body=(): asked.append(
            (title, options, body)) or 0
        screen.background = lambda title, line, kind, job=None: started.append(
            (title, line, kind, job))
        line = (f'{RUN}/1: not kept, so it still waits: reject drops it. Checked again, '
                'against the library as it is now, it fails these checks:')
        screen.not_kept_box([line, '    record 100 loses examples: x', 'Kept 0 of the 1 change.'])
        [(title, options, body)] = asked
        self.assertEqual(title, f'Not kept: the change for {RUN}/1')
        self.assertEqual(options, [tui.REVISE, tui.SHOW_CHECKS, 'Reject it', tui.LATER])
        self.assertEqual(body, [line, '    record 100 loses examples: x'])
        self.assertEqual(started, [(f'Revising the change for {RUN}/1', f'revise {RUN}/1',
                                    'analyst', '1')])
        # Its revision is offered once it waits.
        self.assertNotIn(path, screen.offered)

    def test_a_change_that_waits_is_rejected(self):
        self.hold_a_doubt()
        said, _ = self.run_command('reject all')
        self.assertIn(f'{RUN}/1: rejected; it is set aside in ', said)
        self.assertEqual(self.review.waiting(), [])
        self.assertNotIn('Leak_DefinitelyLost', self.record_text())
        self.assertEqual(len(os.listdir(os.path.join(self.root, 'cache', 'pending',
                                                     'rejected'))), 1)

    def test_rejecting_a_change_that_is_gone(self):
        # The box was open while another qa_triage kept or set the change aside: it is
        # skipped, or, rejected then, said to be gone, rather than end the review.
        self.hold_a_doubt()
        [(path, _)] = self.review.waiting()
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.bg, screen.offered, screen.flash = tui.Model(self.review), None, \
            set(), None
        screen.draw = lambda: None

        def choose(title, options, chosen=0, body=()):
            os.remove(path)
            return 2
        screen.choose = choose
        screen.approvals()
        self.assertEqual(screen.flash, '1 no longer waiting (kept or set aside meanwhile)')
        self.assertFalse(approve.reject(path, os.path.join(self.root, 'cache')))
        # One gone before its box: not asked about.
        self.hold_a_doubt()
        [(path, held)] = self.review.waiting()
        asked = []
        screen.choose = lambda *a, **kw: asked.append(a) or 3
        with mock.patch.object(self.review, 'waiting',
                               return_value=[(path + '.gone', held), (path, held)]):
            screen.approvals()
        self.assertEqual(len(asked), 1)

    def test_ctrl_c_is_the_handed_over_programs(self):
        # Ctrl-C reaches both the program and the review: the review waits on for it.
        waits = iter([KeyboardInterrupt(), 0])

        class Program:
            def __init__(self, argv, **kw):
                pass

            def wait(self):
                got = next(waits)
                if isinstance(got, BaseException):
                    raise got
                return got
        with mock.patch.object(tui.subprocess, 'Popen', Program):
            self.assertEqual(tui.run_through_interrupts(['bob', 'chat']), 0)

    def test_the_analysts_account_of_a_change_that_waits(self):
        # Its answer passed the checks: its account is the group's, saying that its
        # change waits; once kept, it is the group's as another's is; and the review
        # keeps it, for when it starts again.
        self.hold_a_doubt()
        job_id = report.groups(self.review.results)[0][1][0].job.id

        def shown():
            number = next(n for n, (_, rs) in enumerate(report.groups(self.review.results), 1)
                          if any(r.job.id == job_id for r in rs))
            return self.run_command(f'show {number}')[0]

        self.assertIn('Why, according to the analyst (fake):\nIts change to the records or the '
                      'tree waits for your approval (press A to review it).\nan '
                      'explanation\n', shown())
        self.run_command('approve 1')
        self.assertIn('Why, according to the analyst (fake):\nan explanation\n', shown())
        self.review = self.start()
        self.assertIn('Why, according to the analyst (fake):\nan explanation\n', shown())
        r = next(r for r in self.review.results if r.job.id == job_id)
        self.assertIn('The analyst found: The monitor leaked a buffer at exit.', r.notes)
        # And the PR under test it found caused it, once its change is kept.
        r.analysis = None
        self.review.state.answers[job_id][-1]['account']['pr'] = 'PR #300'
        self.review.restore_accounts()
        self.assertEqual(r.blamed, [('PR #300', 'the analyst (fake)',
                                     'The monitor leaked a buffer at exit.')])

    def test_an_account_kept_before_accounts_were(self):
        # A lesson's directory has what the analyst printed: its last answer is its
        # account, if it passed the checks or its change waited for approval.
        workdir = os.path.join(self.root, 'learn', '7')
        os.makedirs(workdir)
        for n, said in ((1, {'assessment': 'unsure', 'summary': 'first', 'explanation': 'x'}),
                        (2, answer('100', summary='at last'))):
            with open(os.path.join(workdir, f'doubt-{n}.out'), 'w') as f:
                f.write(f'Thinking.\n{json.dumps(said)}\n')
        with open(os.path.join(workdir, 'lesson.json'), 'w') as f:
            json.dump({'outcome': 'unsettled'}, f)
        latest = {'agent': 'cmd:cat', 'workdir': workdir, 'lines': [
            f'7: {RUN}/7: the change waits for approval: qa_triage doubt {RUN}/7 --proposal '
            '/cache/pending/7.json; to inspect it, git show abc']}
        account = Review.recovered(latest)
        self.assertEqual((account['summary'], account['explanation'], account['problem']),
                         ('at last', 'an explanation', '100'))
        self.assertEqual((account['analyst'], account['job'], account['held']),
                         ('cmd:cat', '7', '/cache/pending/7.json'))
        self.assertEqual(self.review.standing(account), None)
        # One whose answer did not pass the checks has none.
        self.assertIsNone(Review.recovered(dict(latest, lines=['7: not settled'])))
        with open(os.path.join(workdir, 'lesson.json'), 'w') as f:
            json.dump({'outcome': 'learned'}, f)
        self.assertNotIn('held', Review.recovered(dict(latest, lines=['7: learned 100'])))

    def test_updating_the_records_outside(self):
        # A known problem: a comment on its tracker issue, that it was seen again.
        groups = report.groups(self.review.results)
        known = next(rs for _, rs in groups if rs[0].problem)
        new = next(rs for _, rs in groups if not rs[0].problem)
        # Only its jobs, as /a/ paths, as people mostly write it, first; or with what was
        # found.
        ways = self.review.ways(known)
        self.assertEqual([(w['way'], w['number'], w['recommended']) for w in ways][:2],
                         [('jobs', known[0].problem.id, True),
                          ('tracker', known[0].problem.id, False)])
        _, text = self.review.draft(known, 'jobs', known[0].problem.id)
        self.assertEqual(text, '\n'.join(f'/a/{RUN}/{r.job.id}' for r in known))
        _, text = self.review.draft(known, 'tracker', known[0].problem.id)
        # Said first: that the tool analysed it.
        self.assertTrue(text.startswith('_Analyzed by the qa_triage tool'))
        self.assertIn(f'\nSeen again in {len(known)} job', text)
        # A new failure: a new issue; once an analyst found a PR under test caused it,
        # a comment on that PR, for its developer.
        self.assertEqual([(w['way'], w['recommended']) for w in self.review.ways(new)][0],
                         ('issue', True))
        new[0].analysis = {'analyst': 'fake', 'job': new[0].job.id, 'pr': 'PR #300',
                           'summary': 'it drops messages', 'explanation': 'fake broke it.',
                           'walkthrough': [{'title': 'The failure', 'do': 'Open the log.',
                                            'finds': 'It times out.', 'evidence': [
                                                {'file': 'teuthology.log', 'text': 'timed out',
                                                 'at': 'teuthology.log:12'}]}]}
        ways = self.review.ways(new)
        self.assertEqual([(w['way'], w['number'], w['recommended']) for w in ways][:2],
                         [('pr', '300', True), ('issue', None, False)])
        _, text = self.review.draft(new, 'pr', '300')
        self.assertIn('the failure looks like it was caused by this PR', text)
        self.assertIn('**Why:**\n\nthe analysis broke it.', text)
        self.assertIn('1. **The failure.** Open the log. It times out.\n   ```\n'
                      '   teuthology.log:12: timed out\n   ```', text)
        self.assertNotIn('fake', text)
        # Posted, it is kept, and not recommended again.
        posted = []
        self.review.comment_pr = lambda number, body: posted.append((number, body)) or \
            'https://github.com/ceph/ceph/pull/300#issuecomment-1'
        said, _ = self.run_command(f'post {new[0].job.id} pr')
        self.assertIn('Commented on PR #300: https://github.com/ceph/ceph/pull/300#issuecomment-1',
                      said)
        self.assertEqual(posted, [('300', text)])
        ways = self.review.ways(new)
        self.assertTrue(ways[0]['posted'])
        self.assertFalse(any(w['recommended'] for w in ways if w['way'] == 'pr'))
        said, _ = self.run_command(f'update {new[0].job.id}')
        self.assertIn('  pr 300: Comment on PR #300, which the analyst found caused it', said)
        # A tracker issue needs its key.
        self.review.tracker_key = lambda: None
        said, _ = self.run_command(f'post {known[0].job.id} tracker')
        self.assertIn('error: no API key for the tracker', said)
        noted = []
        self.review.tracker_key = lambda: 'key'
        self.review.comment_issue = lambda key, number, notes: noted.append(number) or \
            f'https://tracker.ceph.com/issues/{number}'
        said, _ = self.run_command(f'post {known[0].job.id} jobs')
        self.assertEqual(noted, [known[0].problem.id])
        self.assertIn(f'Commented on tracker issue {known[0].problem.id}', said)
        # Either is the comment on the issue: neither is recommended again, nor is the
        # issue in the run's comments still to post.
        self.assertTrue(all(w['posted'] for w in self.review.ways(known)
                            if w['way'] in ('jobs', 'tracker')))
        self.assertTrue(all(f[4] for f in self.review.sightings()))

    def test_an_issue_resolved_after_the_run_began_is_not_news(self):
        known = next(rs for _, rs in report.groups(self.review.results) if rs[0].problem)
        issue = known[0].problem.id
        asked = []

        def read_issue(number):
            asked.append(number)
            return {'status': {'name': 'Resolved', 'is_closed': True},
                    'closed_on': '2099-01-01T00:00:00Z'}
        self.review.read_issue = read_issue
        self.assertEqual(self.review.resolved_after_run(issue), '2099-01-01')
        self.assertEqual(self.review.sightings(news=True), [])
        self.assertEqual(len(self.review.sightings()), 1)
        said, _ = self.run_command('sightings')
        self.assertIn('left out. It was resolved on 2099-01-01, after the run began', said)
        # Asked once a review.
        self.review.sightings(news=True)
        self.assertEqual(asked, [issue])
        # Resolved before the run, it was seen again after: news.
        self.review._resolved = {}
        self.review.read_issue = lambda number: {'status': {'is_closed': True},
                                                 'closed_on': '2001-01-01T00:00:00Z'}
        self.assertEqual(len(self.review.sightings(news=True)), 1)
        # Open, or not to be read: news.
        self.review._resolved = {}
        self.review.read_issue = lambda number: {'status': {'is_closed': False},
                                                 'closed_on': None}
        self.assertEqual(len(self.review.sightings(news=True)), 1)
        # A release's run, of its backports, may lack a fix merged to main: news.
        self.review._resolved = {}
        self.review.read_issue = read_issue
        self.review.wiki_page_name = lambda: 'UMBRELLA'
        self.assertIsNone(self.review.resolved_after_run(issue))
        self.assertEqual(len(self.review.sightings(news=True)), 1)

    def test_the_wiki_lists_as_new_the_issues_opened_since_the_run_began(self):
        known = next(rs for _, rs in report.groups(self.review.results) if rs[0].problem)
        issue = known[0].problem.id
        began = self.review.began()
        self.assertTrue(began)
        # A record learned from this run alone, of an issue opened long before: known.
        self.review.read_issue = lambda number: {'subject': 'Its own title',
                                                 'created_on': '2001-01-01T00:00:00Z'}
        said, _ = self.run_command('wiki')
        self.assertNotIn('New failures', said)
        self.assertIn('Its own title', said)
        self.review._titles, self.review._created = {}, {}
        self.review.read_issue = lambda number: {'subject': 'Its own title',
                                                 'created_on': '2099-01-01T00:00:00Z'}
        said, _ = self.run_command('wiki')
        self.assertIn('New failures, unrelated:', said)
        self.assertEqual(self.review.opened(), {issue})
        # Opened since, but people placed another run's jobs in it, as when a run is
        # reviewed weeks after it ran: known.
        self.review.args.labels = os.path.join(self.root, 'library', 'labels')
        os.makedirs(os.path.join(self.root, 'library', 'memory'))
        with open(os.path.join(self.root, 'library', 'memory', 'other.yaml'), 'w') as f:
            yaml.safe_dump({'run': 'another-run', 'signatures': {'a way': {issue: 2}}}, f)
        self.assertEqual(self.review.opened(), set())
        said, _ = self.run_command('wiki')
        self.assertNotIn('New failures', said)
        self.assertIn('Its own title', said)
        # Opened since, but its record has an example from another run: known.
        os.unlink(os.path.join(self.root, 'library', 'memory', 'other.yaml'))
        self.assertEqual(self.review.opened(), {issue})
        known[0].problem.examples.append('another-run/9')
        said, _ = self.run_command('wiki')
        self.assertNotIn('New failures', said)
        self.assertIn('Its own title', said)

    def test_a_group_keeps_its_number_for_the_whole_review(self):
        def numbers():
            return [(n, [r.job.id for r in rs]) for n, (_, rs) in self.review.numbered()]
        self.assertEqual(numbers(), [(1, ['1', '2']), (2, ['3'])])
        one, two, three = sorted(self.review.results, key=lambda r: r.job.id)
        # Group 2 is placed in a tracker issue, as a lesson places it, and group 1 needs
        # a person now: the list puts group 2 first, and it is still group 2.
        three.verdict, three.problem = 'duplicate', replace(one.problem, id='50')
        for r in (one, two):
            r.verdict, r.problem, r.sure, r.group = 'new', None, False, 'g'
        self.assertEqual(numbers(), [(2, ['3']), (1, ['1', '2'])])
        rs, _ = self.review.group('1')
        self.assertEqual([r.job.id for r in rs], ['1', '2'])
        said, _ = self.run_command('summary')
        self.assertLess(said.index('[2] '), said.index('[1] '))
        self.assertEqual(list(tui.Model(self.review).by_number()), [2, 1])
        # A job split off a group has a number never given before; a group made of
        # two has the lower of theirs, and the other is not given again.
        two.group = 'h'
        self.assertEqual(numbers(), [(2, ['3']), (1, ['1']), (3, ['2'])])
        two.group = 'g'
        self.assertEqual(numbers(), [(2, ['3']), (1, ['1', '2'])])
        two.group = 'h'
        self.assertEqual(numbers(), [(2, ['3']), (1, ['1']), (4, ['2'])])
        self.assertIsNone(self.review.numbered_group(3))
        # The numbers are the review's, as it is quit and begun again.
        self.review.state.save()
        self.assertEqual(State(self.review.state.path).numbers, {'1': 1, '2': 4, '3': 2})
        self.assertEqual(State(self.review.state.path).next_number, 5)

    def test_every_tracker_issue_the_run_saw_again(self):
        known = next(rs for _, rs in report.groups(self.review.results) if rs[0].problem)
        [(issue, numbers, groups, text, posted)] = self.review.sightings()
        self.assertEqual((issue, groups, posted), (known[0].problem.id, [known], None))
        self.assertEqual(text, '\n'.join(f'/a/{RUN}/{r.job.id}' for r in known))
        self.review.tracker_key = lambda: 'key'
        noted = []
        self.review.comment_issue = lambda key, number, notes: noted.append(
            (number, notes)) or f'https://tracker.ceph.com/issues/{number}'
        self.assertEqual(self.review.seen_issues(), [issue])
        said, _ = self.run_command('sightings post')
        self.assertEqual(noted, [(issue, text)])
        # How far it has got, before each, for the screen while it posts.
        self.assertIn(f'Comment 1 of 1: tracker issue {issue}', said)
        self.assertIn('Posted 1 of 1 comments on tracker issues the run saw again.',
                      said)
        # Not again; and kept as the group's update, as i posts it.
        said, _ = self.run_command('sightings post')
        self.assertEqual(len(noted), 1)
        self.assertTrue(self.review.sightings()[0][4])
        self.assertTrue(next(w for w in self.review.ways(known)
                             if w['way'] == 'tracker')['posted'])
        # A failure a PR under test caused is the PR's to hear of.
        known[0].blamed.append(('PR #300', 'the analyst (fake)', 'it broke it'))
        self.assertEqual(self.review.sightings(), [])
        self.assertEqual(self.review.seen_issues(), [])

    def test_approving_the_prs_under_test(self):
        self.session.header = ['QA tracker https://tracker.ceph.com/issues/82144, PRs under '
                               'test: #300, #301, #302']
        triage = self.session.triage
        triage.batch_prs = {'300', '301', '302'}
        triage.branches = {'b': [('PR #300', 'c1', 'p1', ['src/a.cc']),
                                 ('PR #301', 'c2', 'p2', ['src/b.cc'])]}
        new = next(rs for _, rs in report.groups(self.review.results) if not rs[0].problem)
        new[0].blamed.append(('PR #301', 'the analyst (fake)', 'it drops messages'))
        text, rows = self.review.approval()
        self.assertEqual(text, 'Rados approved: https://tracker.ceph.com/projects/rados/wiki/'
                               'MAIN#httpstrackercephcomissues82144')
        self.assertEqual([(n, ok) for n, _, ok in rows],
                         [('300', True), ('301', False), ('302', False)])
        self.assertIn('not merged into the build the run tested', rows[2][1])
        self.assertIn('an analysis found it caused group', rows[1][1])
        posted = []
        self.review.comment_pr = lambda number, body: posted.append((number, body)) or \
            f'https://github.com/ceph/ceph/pull/{number}#issuecomment-1'
        said, _ = self.run_command('approvals post')
        self.assertEqual(posted, [('300', text)])
        self.assertIn('Approval 1 of 1: PR #300', said)
        self.assertIn('Posted the approval on 1 of the 1 PRs to approve.', said)
        said, _ = self.run_command('approvals post')
        self.assertEqual(len(posted), 1)
        self.assertIn('#300  approve: ', self.run_command('approvals')[0])
        self.assertIn('(posted ', self.run_command('approvals')[0])
        # With no QA tracker, there is no wiki section to link to.
        self.session.header = []
        self.assertIn('error: no QA tracker is known', self.run_command('approvals')[0])

    def test_the_run_is_approved_on_its_qa_tracker(self):
        self.run_with_a_qa_tracker()
        self.review.read_issue = lambda number: {'author': {'id': 10897, 'name': 'A Builder'}}
        said, _ = self.run_command('qa')
        self.assertIn('    the comment: Rados approved: https://tracker.ceph.com/projects/rados/'
                      'wiki/MAIN#httpstrackercephcomissues82144', said)
        self.assertIn('    assigned to: A Builder', said)
        changed = []
        self.review.tracker_key = lambda: 'key'
        self.review.update_issue = lambda key, number, **change: changed.append(
            (number, change)) or f'https://tracker.ceph.com/issues/{number}'
        said, _ = self.run_command('qa approve')
        self.assertEqual(changed, [('82144', {
            'notes': 'Rados approved: https://tracker.ceph.com/projects/rados/wiki/MAIN'
                     '#httpstrackercephcomissues82144', 'status_id': 25,
            'assigned_to_id': 10897})])
        self.assertIn('Approved the run on its QA tracker: https://tracker.ceph.com/issues/82144',
                      said)
        self.assertIn('qa', self.review.posted_for_run())

    def test_done_with_the_run_with_the_keys(self):
        self.run_with_a_qa_tracker()
        self.review.tracker_key = lambda: 'key'
        self.review.read_issue = lambda number: {'author': {'id': 10897, 'name': 'A Builder'}}

        def answer(title, options):
            if title.startswith('Done with the run'):
                return 0
            if title.startswith(('Comment on the', 'Post the approval')):
                return options.index('Not now')
            return None
        screen = self.wrapping_screen(answer)
        copied = []
        with mock.patch.object(setup, '_gh_user', return_value='someone'), \
                mock.patch.object(tui, 'copy', lambda text: copied.append(text) or 'pbcopy'):
            screen.wrap_up()
        # The wiki is not edited: its section is copied, to paste in.
        self.assertEqual(self.started, [('qa approve', 'post')])
        self.assertTrue(copied[0].startswith('h3. https://tracker.ceph.com/issues/82144'))
        title, said = self.shown[-1]
        self.assertEqual(title, 'Done with the run: what was done')
        self.assertIn("The wiki: the run's section is copied, ready to paste in.", said)
        self.assertIn('The QA tracker: approved, and assigned to A Builder.', said)

    def test_done_with_the_run_by_hand(self):
        self.run_with_a_qa_tracker()
        self.review.tracker_key = lambda: None
        self.review.read_issue = lambda number: {'author': {'id': 10897, 'name': 'A Builder'}}

        def answer(title, options):
            if title.startswith('Done with the run'):
                return 0
            if title.startswith('Posting to tracker.ceph.com'):
                return next(i for i, o in enumerate(options) if o.startswith('Do these'))
            if title.startswith('Posting to GitHub'):
                return next(i for i, o in enumerate(options) if o.startswith('Skip'))
            return None
        screen = self.wrapping_screen(answer)
        copied, opened = [], []
        # No GitHub token: not $GITHUB_TOKEN, nor the one the tool keeps, which a test
        # of qa_triage's command run before this one may have taken from it.
        with mock.patch.object(setup, '_gh_user', return_value=None), \
                mock.patch.dict(os.environ), \
                mock.patch.object(sources, '_github_key', None), \
                mock.patch.object(tui.shutil, 'which', return_value=None), \
                mock.patch.object(tui, 'copy', lambda text: copied.append(text) or 'pbcopy'), \
                mock.patch.object(setup, 'open_page', lambda url: opened.append(url) or True):
            os.environ.pop('GITHUB_TOKEN', None)
            screen.wrap_up()
        self.assertEqual(self.started, [])
        # Asked once for the tracker's key, though several steps post there.
        self.assertEqual(sum(t.startswith('Posting to tracker') for t in self.asked), 1)
        self.assertNotIn('https://tracker.ceph.com/projects/rados/wiki/MAIN/edit', opened)
        self.assertIn('https://tracker.ceph.com/issues/82144', opened)
        self.assertTrue(any(text.startswith('h3. https://tracker.ceph.com/issues/82144')
                            for text in copied))
        self.assertIn('Rados approved: https://tracker.ceph.com/projects/rados/wiki/MAIN'
                      '#httpstrackercephcomissues82144', copied)
        said = self.shown[-1][1]
        self.assertIn("The wiki: the run's section is copied, ready to paste in.", said)
        self.assertIn('The PRs: left for now; press P to approve them.', said)

    def test_done_with_the_run_skipping_the_tracker(self):
        # Skipped once, the steps that post to the tracker ask nothing more.
        self.run_with_a_qa_tracker()
        self.review.tracker_key = lambda: None

        def answer(title, options):
            if title.startswith('Done with the run'):
                return 0
            if title.startswith('Posting to'):
                return len(options) - 1
            return None
        screen = self.wrapping_screen(answer)
        copied = []
        # The wiki's step copies the run's section: not to the clipboard of whoever runs
        # the tests, which, with no clipboard command found, the terminal would be given
        # (OSC 52), as a reviewer's was while a doubt ran the tests.
        with mock.patch.object(setup, '_gh_user', return_value=None), \
                mock.patch.dict(os.environ), mock.patch.object(tui.shutil, 'which',
                                                               return_value=None), \
                mock.patch.object(sources, '_github_key', None), \
                mock.patch.object(tui, 'copy', lambda text: copied.append(text) or 'a test'):
            os.environ.pop('GITHUB_TOKEN', None)
            screen.wrap_up()
        self.assertTrue(copied and copied[-1].startswith('h3. '), copied)
        self.assertEqual(sum(t.startswith('Posting to tracker') for t in self.asked), 1)
        after = self.asked[next(i for i, t in enumerate(self.asked)
                                if t.startswith('Posting to tracker')):]
        # Only the wiki's step, which needs no key: its section is copied.
        self.assertEqual([t.split(': ', 1)[1] for t in after
                          if t.startswith('Done with the run')],
                         ["the run's section of the RADOS wiki, page MAIN, to paste in"])
        said = self.shown[-1][1]
        self.assertIn('The known issues seen again: left for now; press I to comment on them.', said)
        self.assertIn('The QA tracker: left for now; qa approve, at the prompt, approves it.', said)

    def test_done_with_the_run_pushes_what_was_kept_and_not_pushed(self):
        # Each change kept here and not pushed is asked about in turn: the first
        # pushed, the second dropped, after a look at it; then, as one is dropped, the
        # person is asked to go ahead, and it is remembered for the next time.
        self.run_with_a_qa_tracker()
        commits = [{'commit': 'abcdef1234', 'sha': 'abcdef1234' + '0' * 30,
                    'subject': 'Learned from r/5: it is 300', 'run': 'r', 'job': '5'},
                   {'commit': 'bcdef12345', 'sha': 'bcdef12345' + '0' * 30,
                    'subject': 'Learned from r/6: it is 400', 'run': 'r', 'job': '6'}]
        self.review.unpushed = lambda: commits
        self.review.unpushed_lines = lambda c: [f'{c["commit"][:8]}  job {c["job"]} of r: x']
        self.review.commit_lines = lambda c: ['the whole commit']
        bodies, picks = {}, {}

        def answer(title, options):
            if 'kept here and not pushed yet (push to share' in title:
                return 0
            if title.startswith('Change 2 of 2'):
                # A look at it first, then dropped.
                picks[title] = picks.get(title, 0) + 1
                return 2 if picks[title] == 1 else 1
            if title.startswith('Change 1 of 2'):
                return 0
            if title.startswith('Push 1 change, and drop 1 change?'):
                return 0
            return len(options) - 2 if title.startswith('Done with the run') else None
        screen = self.wrapping_screen(answer)
        choose = screen.choose

        def keeping(title, options, chosen=0, body=(), **k):
            bodies[title] = (list(body), chosen)
            return choose(title, options, chosen, body, **k)
        screen.choose = keeping
        with mock.patch.object(setup, '_gh_user', return_value=None):
            screen.wrap_up()
        title = next(t for t in self.asked if 'kept here and not pushed yet' in t)
        self.assertTrue(title.endswith('step 2 of 7: 2 changes kept here and not pushed yet '
                                       '(push to share with everyone)'), title)
        self.assertEqual(bodies[title][0][:2], ['abcdef12  job 5: it is 300',
                                                'bcdef123  job 6: it is 400'])
        self.assertIn(('The change bcdef123', ['the whole commit']), self.shown)
        body = bodies['Push 1 change, and drop 1 change?'][0]
        self.assertEqual(body[:4], ['To push:', '  abcdef12  job 5 of r: x', 'To drop:',
                                    '  bcdef123  job 6 of r: x'])
        self.assertIn('the analyst (fake) is asked to make it again (costs AI)', body[-1])
        self.assertEqual(self.started, [(f'push without {commits[1]["sha"]}', 'approve')])
        self.assertIn('The 2 changes not pushed yet: pushing 1 change, dropping 1, in the '
                      'background.', self.shown[-1][1])
        # Asked again, what was chosen is chosen at first.
        self.assertEqual(screen.pushing, {commits[0]['sha']: True, commits[1]['sha']: False})
        bodies.clear()
        screen.choose = lambda title, options, chosen=0, body=(), **k: \
            bodies.setdefault(title, chosen) and None
        self.assertIsNone(screen.choose_pushes(commits[1:]))
        self.assertEqual(bodies, {'Change 1 of 1 kept here and not pushed yet': 1})

    def test_a_pushes_what_was_kept_and_not_pushed(self):
        # As when a push failed: the line above the keys says how many changes are kept
        # here and not pushed yet, the prompt's pending lists them, and A, with none
        # waiting for approval, asks about each in turn and pushes them, without
        # waiting for the person to be done with the run.
        commits = [{'commit': 'abcdef1234', 'sha': 'abcdef1234' + '0' * 30,
                    'subject': 'Learned from r/5: it is 300', 'run': 'r', 'job': '5'},
                   {'commit': 'bcdef12345', 'sha': 'bcdef12345' + '0' * 30,
                    'subject': 'Learned from r/6: it is 400', 'run': 'r', 'job': '6'}]
        self.review.unpushed = lambda: list(commits)
        self.review.unpushed_lines = lambda c: [f'{c["commit"][:8]}  job {c["job"]} of r: x']
        screen = self.wrapping_screen(lambda title, options: 0)
        screen.waiting_count = lambda: 0
        self.assertEqual(screen.pending_status(),
                         '   [A] 2 changes to the tree are kept here and not pushed yet')
        screen.waiting_count = lambda: 1
        self.assertEqual(screen.pending_status(', in a run'),
                         '   [A] 1 change to the tree is waiting for your approval; 2 are kept '
                         'here and not pushed yet, in a run')
        # git is not asked each time the screen is drawn.
        self.review.unpushed = lambda: []
        self.assertEqual(screen.unpushed_count(), 2)
        self.review.unpushed = lambda: list(commits)
        said, _ = self.run_command('pending')
        self.assertIn('No change waits for approval.', said)
        self.assertIn('2 changes kept here and never pushed, as when a push failed: no one '
                      'else has them. push pushes them', said)
        self.assertIn('    bcdef123  job 6 of r: x', said)
        self.assertEqual(self.review.waiting(), [])
        screen.approve_or_push()
        self.assertEqual(self.asked, ['Change 1 of 2 kept here and not pushed yet',
                                      'Change 2 of 2 kept here and not pushed yet'])
        self.assertEqual(self.started, [('push', 'approve')])
        self.assertEqual(screen.flash, 'The 2 changes not pushed yet: pushing 2 changes, in '
                                       'the background.')
        # Pushed, the count is asked of git again.
        commits.clear()
        self.assertEqual(screen.unpushed_count(), 0)
        screen.approve_or_push()
        self.assertEqual(screen.flash, 'No change is waiting for your approval, and none is '
                                       'kept here and not pushed yet.')

    def test_changes_kept_here_pushed_without_one_and_one_made_again(self):
        # Three lessons' commits, never pushed: a record (300) for job 3, an edit of
        # it, and a new title for record 100. Pushed without the first: the edit does
        # not go on, and is set aside; the last, checked on the library without the
        # first, is pushed. Then the analyst makes the edit again, as remake asks.
        self.git_library()
        root = self.root

        def git(*args):
            return subprocess.run(['git', '-C', root, *args], check=True, capture_output=True,
                                  text=True).stdout.strip()
        with open(os.path.join(root, '.gitignore'), 'w') as f:
            f.write('/*\n!/.gitignore\n!/problems/\n!/labels/\n')
        git('add', '.gitignore')
        git('commit', '-q', '-m', 'only the library')
        remote = os.path.join(root, 'remote.git')
        subprocess.run(['git', 'clone', '-q', '--bare', root, remote], check=True,
                       capture_output=True)
        git('remote', 'add', 'origin', remote)
        git('fetch', '-q', 'origin')
        git('branch', '-q', '-u', 'origin/main')
        self.review.args.library = root
        self.review.args.labels = os.path.join(root, 'labels')
        os.makedirs(self.review.args.labels)
        new = record('300', reason='rados/test', pattern='FAILED test', examples=[f'{RUN}/3'])

        def lesson(job_id, summary, writes):
            for name, data in writes.items():
                with open(os.path.join(root, name), 'w') as f:
                    f.write(text(data))
            return share.commit_here(root, list(writes), f'Learned from {RUN}/{job_id}: '
                                     f'{summary}\n\n{share.TRAILER}: {RUN}/{job_id}')
        label = f'labels/{RUN.replace(":", "_")}.yaml'
        first = lesson(3, 'it is 300', {'problems/300-new.yaml': new, label: {
            'run': RUN, 'jobs': {'3': {'problem': '300', 'by': 'qa_triage (fake)'}}}})
        lesson(3, 'it is 300, by its OSD log', {'problems/300-new.yaml': dict(new, title='x')})
        lesson(2, 'a better title', {'problems/rados/100-op-reply.yaml': record(
            examples=[f'{RUN}/2'], title='op_reply wrong')})
        said, _ = self.run_command(f'push without {first[:8]}')
        self.assertIn(f'Pushed 1 change to {remote}.', said)
        self.assertIn('job 3: it is 300, by its OSD log: set aside, not pushed:\n    it does '
                      'not apply to the library as it is now: git cannot merge its changes '
                      'to problems/300-new.yaml with what is there', said)
        self.assertIn('Run "remake N" to ask the analyst to remake each one', said)
        self.assertIn('Checking ', said)
        self.assertEqual(subprocess.run(['git', '-C', remote, 'log', '--format=%s', '-2'],
                                        capture_output=True, text=True).stdout.split('\n')[:2],
                         [f'Learned from {RUN}/2: a better title', 'only the library'])
        [(path, kept)] = self.review.unapplied()
        said, _ = self.run_command('unapplied')
        self.assertIn(f'[1] {kept["commit"][:8]} job 3: it is 300, by its OSD log', said)
        # Made again: in a new session, told what was dropped, why it could not be
        # kept, and what it was.
        self.analyst.answers = [answer('300', [dict(new, title='x')],
                                       quotes=(('teuthology.log', 'FAILED test'),),
                                       summary='It is 300 again.')]
        said, _ = self.run_command('remake 1')
        prompt, session = self.analyst.prompts[-1]
        self.assertIsNone(session)
        self.assertIn(f'The person chose not to push other changes made with it:\n- Learned '
                      f'from {RUN}/3: it is 300\n', prompt)
        self.assertIn('+title: x', prompt)
        self.assertIn(f'{RUN}/3: remade, and kept', said)
        self.assertEqual(self.review.unapplied(), [])
        self.assertEqual(git('for-each-ref', share.UNAPPLIED_REFS), '')
        self.assertEqual(subprocess.run(['git', '-C', remote, 'log', '--format=%s', '-1'],
                                        capture_output=True, text=True).stdout.strip(),
                         f'Learned from {RUN}/3: It is 300 again.')

    def test_the_screen_has_the_analyst_make_again_what_push_set_aside(self):
        screen = self.wrapping_screen(lambda title, options: None)
        kept = {'commit': 'bcdef12345', 'sha': 'b' * 40, 'job': '6', 'run': 'r'}
        self.review.unapplied = lambda: [('x.json', kept)]
        screen.finished({'kind': 'approve', 'line': 'push without abc', 'job': None,
                         'title': 'Pushing 1 change, dropping 1',
                         'out': io.StringIO('Pushed 1 change to there. Set aside: 1 change\n')})
        self.assertEqual(self.started, [(f'remake {"b" * 40}', 'analyst')])
        self.assertEqual(screen.flash, 'Pushed 1 change to there. Set aside: 1 change The '
                                       'analyst is remaking the 1 change set aside, in the '
                                       'background.')

    def test_the_report_is_written_as_each_change_is_done(self):
        written = os.path.join(self.root, 'out', 'results.json')
        self.assertFalse(os.path.exists(written))
        self.run_command('show 1')
        self.assertFalse(os.path.exists(written))
        self.run_command('judge 1')
        self.assertTrue(os.path.exists(written))

    def test_a_draft_edited(self):
        self.assertEqual(tui.parse_draft('Subject: a new one\n\nthe text\n', True),
                         ('a new one', 'the text'))
        self.assertEqual(tui.parse_draft('\nthe text\n\n', False), (None, 'the text'))

    def test_the_screen_asks_about_a_change_that_waits_once(self):
        self.hold_a_doubt()
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.bg, screen.offered, screen.flash = tui.Model(self.review), None, \
            set(), None
        asked, started = [], []
        screen.draw = lambda: None
        screen.choose = lambda title, options, chosen=0, body=(): asked.append((title, body)) or 0
        screen.background = lambda title, line, kind: started.append((title, line, kind))
        self.assertEqual(screen.waiting_count(), 1)
        self.assertTrue(screen.offer_changes())
        [(title, body)] = asked
        self.assertEqual(title, 'A change to the tree is waiting for your approval')
        self.assertIn('The monitor leaked a buffer at exit.', body)
        # Which group of the run it is for, and what the tool says of it now; and what
        # the checks found it changes of what the tool decided before.
        number = self.number('1')
        self.assertTrue(body[0].startswith(f'Group {number} of this run, job 1'), body[0])
        self.assertIn('Effect on jobs triaged before:',
                      body)
        self.assertEqual(started, [('Keeping 1 change', 'approve 1', 'approve')])
        self.assertFalse(screen.offer_changes())

    def test_a_change_that_waits_says_what_it_changes(self):
        self.review.args.settings = {'approve': 'ask'}
        self.analyst.answers = [answer(None, [record(examples=[f'{RUN}/2'], exclude=[
            {'file': 'teuthology.log', 'pattern': 'Leak_DefinitelyLost'}])],
            summary='The monitor leaked a buffer at exit.',
            what_changes='TR 100: it placed jobs that leaked too; now its exclude rules '
                         'them out.\nSafe: only jobs whose log has Leak_DefinitelyLost move.')]
        self.run_command('doubt 1 --says new it leaked')
        [(path, held)] = self.review.waiting()
        lines = self.review.held_lines(path, held)
        at = lines.index('What it changes (in the analyst\'s words):')
        self.assertEqual(lines[at + 1:at + 3], [
            '  TR 100: it placed jobs that leaked too; now its exclude rules them out.',
            '  Safe: only jobs whose log has Leak_DefinitelyLost move.'])
        # A change of another run's job says so.
        self.assertEqual(self.review.held_whose({'job': 'another-run/7'}),
                         ['Job 7 of run another-run, not this one. Open the review of that '
                          'run to see it.'])

    def test_a_change_that_waits_says_how_far_it_reaches(self):
        self.review.args.settings = {'approve': 'ask'}
        self.analyst.answers = [answer(None, [record(examples=[f'{RUN}/2'], exclude=[
            {'file': 'teuthology.log', 'pattern': 'Leak_DefinitelyLost'}])],
            summary='The monitor leaked a buffer at exit.')]
        self.run_command('doubt 1 --says new it leaked')
        [(path, held)] = self.review.waiting()
        reach = 'Also changes lines 160-190 of hung-command.py (the host-drain branch), ' \
                'which this job never ran'
        lines = self.review.held_lines(path, dict(held, scope=[reach]))
        at = lines.index('How far it reaches beyond this job:')
        self.assertEqual(lines[at + 1], f'  {reach}')

    def test_the_screen_shows_a_doubts_response_and_discusses_it(self):
        self.analyst = Program([])
        self.review = self.start()
        self.review.args.settings = {'approve': 'ask'}
        change = [record(examples=[f'{RUN}/2'], exclude=[
            {'file': 'teuthology.log', 'pattern': 'Leak_DefinitelyLost'}])]
        self.analyst.answers = [answer(None, change, summary='It leaked.'),
                                answer(None, change, summary='As we said, it leaked.')]
        self.run_command('doubt 1 --says new it leaked')
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.bg, screen.offered, screen.flash, screen.queued = \
            tui.Model(self.review), None, set(), None, []
        asked, shown, handed, started = [], [], [], []
        picks = iter([2, 1, 0])
        screen.draw = lambda: None
        screen.choose = lambda title, options, body=(): \
            asked.append((title, options, body)) or next(picks)
        screen.pager = lambda title, lines: shown.append((title, lines))
        screen.wait = lambda title, line, render, hint, stops=True: screen.model.command(line)
        screen.hand_over = lambda argv, workdir, program, said: handed.append(said) or 1.0
        screen.background = lambda title, line=None, kind='judge', load=None, job=None: \
            started.append((title, line, kind, job))
        # Once the doubt is done, its response, whatever it says, in a box.
        screen.finished({'kind': 'analyst', 'line': 'doubt 1 --says new it leaked', 'job': '1',
                         'title': 'The analyst on a doubt about group 1', 'out': io.StringIO()})
        title, options, body = asked[0]
        self.assertEqual(title, "fake's response to your doubt about group 1")
        self.assertEqual(body[0], 'Here is the response from fake:')
        self.assertEqual(options, [
            'Accept it (keep its answer and any change it made; the change is checked again and '
            'pushed to the shared library)', 'Discuss it with fake in its program (when you '
            'leave, it gives its final answer)', 'Show everything it found, and its change',
            'Dismiss it (keep nothing it made)',
            'Leave it for now (press d on the group to see it again)'])
        # Shown whole, then discussed in its program, going on from the doubt's session;
        # then its final answer is asked for, in the background.
        self.assertEqual(shown[0][0], "fake's full response")
        self.assertIn('What it found:', shown[0][1])
        self.assertEqual(self.analyst.prompts[1], (RESPONSE_TALK, 's1'))
        self.assertIn('It continues from its response, with all the evidence it had. Ask it what '
                      'you like, and tell', handed[0])
        self.assertEqual(started, [("fake's final answer on group 1", 'digest 1', 'analyst', '1')])
        # Once it gives that, the box shows it, to accept.
        self.run_command('digest 1')
        screen.finished({'kind': 'analyst', 'line': 'digest 1', 'job': '1',
                         'title': "fake's final answer on group 1", 'out': io.StringIO()})
        self.assertEqual(asked[-1][2][0], 'Here is the response from fake after your discussion:')
        self.assertEqual(started[-1], ("Accepting fake's response on group 1", 'accept 1',
                                       'approve', '1'))
        # Its change was asked about there, not again as a lesson's.
        self.assertFalse(screen.offer_changes())

    def test_the_screen_asks_as_it_opens_about_the_changes_that_wait(self):
        self.hold_a_doubt()
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.bg, screen.offered, screen.flash = tui.Model(self.review), None, \
            set(), None
        asked, shown = [], []
        screen.draw = lambda: None
        screen.confirm = lambda question: asked.append(question) or True
        screen.approvals = lambda paths: shown.append(paths)
        screen.offer_waiting()
        self.assertEqual(asked, ['The analyst made 1 change to the tree earlier, and it is waiting '
                                 'for your approval. Review it now?'])
        self.assertEqual(len(shown[0]), 1)
        screen.offer_waiting()
        self.assertEqual(len(asked), 1)

    def test_background_work_waits_for_what_is_there(self):
        import threading
        import time
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.offered, screen.queued, screen.flash = tui.Model(self.review), \
            set(), [], None
        screen.chosen = lambda: None
        busy = threading.Event()
        screen.bg = {'title': 'The judge on 2 groups', 'thread': mock.Mock(is_alive=busy.is_set),
                     'out': io.StringIO(), 'kind': 'judge', 'line': 'judge all', 'done': 0}
        busy.set()
        screen.background('Keeping 1 change', 'summary', kind='approve')
        self.assertEqual(screen.queued, [{'title': 'Keeping 1 change', 'line': 'summary',
                                          'kind': 'approve', 'load': None, 'job': None}])
        self.assertEqual(screen.flash, 'Keeping 1 change: waiting (…) for the judge on 2 '
                                       'groups to finish, then it will start.')
        # A lesson asked for meanwhile waits too, and its group says so.
        groups = screen.model.groups()
        first, second = groups[0][1][0].job.id, groups[1][1][0].job.id
        screen.background('The analyst on group 2', 'learn 2', kind='analyst')
        self.assertEqual(screen.queued[1]['job'], second)
        self.assertEqual(screen.queued_groups(), {2})
        self.assertEqual(screen.waits(2), '… The analyst on group 2 is waiting for the judge on 2 '
                                          'groups to finish, then it will start. x stops both.')
        self.assertIsNone(screen.waits(1))
        # Stopped, what waits for it and asks an agent is not begun; a change kept is.
        self.assertEqual(screen.unqueued(), ' The work waiting for it will not be started either: the '
                                            'analyst on group 2.')
        screen.unqueue()
        self.assertEqual([t['title'] for t in screen.queued], ['Keeping 1 change'])
        # Begun, it is for its group under its number then.
        begun = []
        with mock.patch.object(screen, 'background',
                               lambda *a, **k: begun.append((a, k))):
            screen.number_of = {second: 1, first: 2}.get
            screen.begin({'title': 'The analyst on group 2', 'line': 'learn 2 again',
                          'kind': 'analyst', 'load': None, 'job': second})
            del screen.number_of
        self.assertEqual(begun, [(('The analyst on group 1', 'learn 1 again', 'analyst', None),
                                  {'job': second})])
        # Once that is done, it starts.
        busy.clear()
        screen.suggest_learning = lambda: None
        screen.watch()
        self.assertEqual((screen.queued, screen.bg['title']), ([], 'Keeping 1 change'))
        screen.bg['thread'].join(10)
        self.assertIn('[2]', screen.bg['out'].getvalue())

    def test_a_proposal_from_a_discussion(self):
        self.assertIn('discuss it with fake first', self.run_command('propose 2')[0])
        self.run_command('discuss 2 the OSD log says bouncing')
        new = record(id='200', pattern='bouncing to primary', examples=[f'{RUN}/3'])
        new['confirm'][0]['file'] = 'remote/*/log/ceph-osd.*.log'
        self.analyst.answers = [answer('200', [new], quotes=(('teuthology.log', 'FAILED test'),))]
        said, _ = self.run_command('propose 2 use the OSD log')
        self.assertIn('3: proposed, kept, wrote problems/rados/200-problem-200.yaml', said)
        # In the discussion's session, told what to give.
        prompt, session = self.analyst.prompts[-1]
        self.assertEqual(session, 'c1')
        self.assertTrue(prompt.startswith('The person asks for your proposal.'))
        self.assertTrue(prompt.endswith('The person adds: use the OSD log'))
        said, _ = self.run_command('summary')
        self.assertIn('  [2]    TR 200  3  problem 200', said)
        # What was said before is history, which show leaves out at first.
        self.run_command('history on')
        said, _ = self.run_command('show 2')
        self.assertIn('you:\n  /propose use the OSD log', said)

    def test_a_proposal_that_changes_nothing(self):
        self.run_command('discuss 2 is the judge right?')
        workdir = self.review.state.discussions['3'][-1]['workdir']
        with open(os.path.join(workdir, 'doubt.yaml')) as f:
            began = f.read()
        self.analyst.answers = [answer(None, assessment='right',
                                       quotes=(('teuthology.log', 'FAILED test'),))]
        said, _ = self.run_command('propose 2')
        self.assertIn('3: proposed, no change to the records or the tree', said)
        # The analyst's answer is not a reviewer's: no label says so.
        self.assertFalse(os.path.exists(os.path.join(self.root, 'labels')))
        self.analyst.answers = [answer(None, assessment='right',
                                       quotes=(('teuthology.log', 'FAILED test'),))]
        self.run_command('propose 2 again')
        # Each turn's output is kept, and the doubt the session began with.
        self.assertEqual(self.analyst.tags, ['doubt-1', 'doubt-2'])
        with open(os.path.join(workdir, 'doubt.yaml')) as f:
            self.assertEqual(f.read(), began)
        # What was said before is history, which show leaves out at first.
        self.run_command('history on')
        said, _ = self.run_command('show 2')
        # Twice as it said it, and first as why: it passed the checks.
        self.assertEqual(said.count('an explanation'), 3)
        self.assertIn('Why, according to the analyst (fake):\nan explanation', said)

    def test_a_copied_review_leaves_the_original_alone(self):
        self.run_command('discuss 2 is the judge right?')
        out = os.path.join(self.root, 'out')
        with open(os.path.join(out, 'review.json')) as f:
            kept = json.load(f)
        self.assertEqual(kept['discussions']['3'][0]['workdir'], 'learn/discuss-3')
        self.assertEqual(State(os.path.join(out, 'review.json')).discussions['3'][0]['workdir'],
                         os.path.join(out, 'learn', 'discuss-3'))
        copied = os.path.join(self.root, 'copy')
        shutil.copytree(out, copied)
        self.assertEqual(State(os.path.join(copied, 'review.json')).discussions['3'][0]['workdir'],
                         os.path.join(copied, 'learn', 'discuss-3'))
        # One kept by an older review, as a whole path, is the original's; so is
        # the one an answer that only points at its analysis names.
        lesson = os.path.join(out, 'learn', '3')
        kept['discussions']['3'][0]['workdir'] = os.path.join(out, 'learn', 'discuss-3')
        kept['answers']['3'] = [{'kind': 'lesson', 'agent': 'fake', 'cost': 0, 'steps': [],
                                 'lines': [f'3: learned (cost 1.00); see {lesson}/analysis.md'],
                                 'session': 's1', 'workdir': lesson, 'when': ''}]
        with open(os.path.join(copied, 'review.json'), 'w') as f:
            json.dump(kept, f)
        state = State(os.path.join(copied, 'review.json'))
        self.assertIsNone(state.discussions['3'][0]['workdir'])
        self.assertIsNone(state.latest('3', 'lesson')['workdir'])
        with open(os.path.join(out, 'review.json'), 'w') as f:
            json.dump(kept, f)
        self.assertEqual(State(os.path.join(out, 'review.json')).latest('3', 'lesson')['workdir'],
                         lesson)

    def test_choosing_the_analyst(self):
        # Each kind of agent installed here, with its own default model.
        with mock.patch('qa_triage.review.installed',
                        return_value=[('claude', 'Claude Code'), ('goose', 'goose')]):
            said, _ = self.run_command('analyst')
            self.assertEqual(self.review.described()[1],
                             ('claude', 'claude+files', 'Claude Code'))
        self.assertIn('The analyst is fake.', said)
        # Each with where a person talks with it.
        self.assertIn('  fake    talk: here, with discuss\n'
                      '  claude  talk: Claude Code\n'
                      '  goose   talk: here, with discuss', said)
        # Or any agent, with its model.
        said, _ = self.run_command('analyst claude:opus')
        # By its proper name, and not "+files": an analyst always reads them.
        self.assertIn('The analyst is now Claude (opus).', said)
        self.assertEqual(self.review.units['claude:opus+files'], 'dollars')

    def test_talking_in_the_analysts_program(self):
        self.assertIn('fake has no program of its own to talk in; use discuss to talk with it here',
                      self.run_command('talk 2')[0])
        self.analyst = Program([])
        self.review = self.start()
        said, _ = self.run_command('ready 2')
        # Its first turn: the evidence and the instructions, and what comes next.
        [(prompt, session)] = self.analyst.prompts
        self.assertIsNone(session)
        self.assertTrue(prompt.startswith(DISCUSS))
        self.assertIn('A record is YAML', prompt)
        self.assertTrue(prompt.endswith(LIVE))
        workdir = os.path.join(self.root, 'out', 'learn', 'discuss-3')
        self.assertIn(f'Ready: true  (in {workdir})', said)
        self.assertIn('reply 1', said)
        # Ready once: going back asks nothing first.
        said, _ = self.run_command('talk 2')
        self.assertEqual(len(self.analyst.prompts), 1)
        self.assertEqual(self.analyst.opened, (workdir, 'c1'))
        self.assertIn('3: talked in its program; it wrote no proposal', said)
        # What it proposes there is checked, asking it nothing, and kept.
        new = record(id='200', pattern='bouncing to primary', examples=[f'{RUN}/3'])
        new['confirm'][0]['file'] = 'remote/*/log/ceph-osd.*.log'
        self.analyst.proposal = os.path.join(self.root, 'proposal')
        with open(self.analyst.proposal, 'w') as f:
            json.dump(answer('200', [new], quotes=(('teuthology.log', 'FAILED test'),)), f)
        said, _ = self.run_command('talk 2')
        self.assertIn('3: proposed in its program, kept, wrote problems/rados/200-problem-200.yaml',
                      said)
        self.assertEqual(len(self.analyst.prompts), 1)
        self.assertTrue(os.path.exists(os.path.join(workdir, 'proposal-1.json')))
        self.assertFalse(os.path.exists(os.path.join(workdir, 'proposal.json')))
        said, _ = self.run_command('summary')
        self.assertIn('  [2]    TR 200  3  problem 200', said)
        self.assertIn('Cost: fake 0.10 coins (1 discussion)', said)
        # One that fails the checks is not kept, and says where they are.
        with open(self.analyst.proposal, 'w') as f:
            json.dump(answer('300', quotes=(('teuthology.log', 'not in the log'),)), f)
        said, _ = self.run_command('talk 2')
        self.assertIn(f'3: proposed in its program, not kept; the checks are at the end of '
                      f'{workdir}/analysis.md', said)
        self.assertIn('FAIL  0 of 1 quoted lines found in the evidence', said)
        with open(self.analyst.proposal, 'w') as f:
            f.write('{"assessment": ')
        self.assertIn('not kept: its proposal.json does not load',
                      self.run_command('talk 2')[0])
        # The discussion says what happened, for the screen and a later review.
        # What was said before is history, which show leaves out at first.
        self.run_command('history on')
        said, _ = self.run_command('show 2')
        self.assertIn('qa_triage:\n  (Asked it to get ready to talk in its program', said)
        self.assertIn('you:\n  (Talked with it in its program, 1 min.)', said)

    def test_leaving(self):
        said, stop = self.run_command('quit')
        self.assertTrue(stop)
        self.assertIn('Cost: nothing', said)
        # With the report written, as it is now.
        self.assertIn(f'Report: {self.root}/out/report.md', said)
        self.assertTrue(os.path.exists(os.path.join(self.root, 'out', 'results.json')))


class TestTracking(Reviewing):
    """A new problem the tree explains: a draft issue, then a record once filed."""

    extra = {'7': ('valgrind error: Leak_DefinitelyLost malloc',
                   {'teuthology.log': ['valgrind found leaks']})}

    def test_issue_then_track(self):
        # On the screen, the heading says they are new for sure.
        self.assertIn((2, '  2 [ ] 1 job    valgrind/Leak_DefinitelyLost: valgrind reported '
                          'Leak_DefinitelyLost in malloc'), tui.Model(self.review).rows())
        said, _ = self.run_command('summary')
        self.assertIn('New problems the tree explains (each needs a tracker issue filed) (1 job):\n'
                      '  [2] new, matched: 7', said)
        self.assertIn('For a person to investigate (1 job):\n  [3] new, unmatched: 3', said)
        said, _ = self.run_command('issue 2')
        self.assertIn('Subject: valgrind reported Leak_DefinitelyLost in malloc', said)
        self.assertIn(f'* https://pulpito.ceph.com/{RUN}/7/', said)
        self.assertIn("What qa_triage's checks found:\n\n<pre>\n1. What went wrong first?", said)
        self.assertIn('give the number', self.run_command('track 2')[0])
        self.assertIn('the kind is', self.run_command('track 2 300 broken')[0])
        # The tree does not explain group 3's failure: a record needs the analyst, and
        # track says how to ask it.
        self.assertIn('"doubt 3 --says 400 WHY" asks it to place the jobs in 400, which costs AI',
                      self.run_command('track 3 400')[0])
        said, _ = self.run_command('track 2 300 test')
        self.assertIn('tree: valgrind/Leak_DefinitelyLost', said)
        self.assertIn('ok    tracker 300: a problem (New)', said)
        said, _ = self.run_command('summary')
        self.assertIn('  [2]    TR 300  7  a problem', said)
        self.assertIn('Cost: nothing', said)
        self.assertTrue(os.path.exists(os.path.join(self.problems, 'rados', '300-a-problem.yaml')))


    def test_an_issue_leaves_out_what_a_lessons_checks_found_wrong_before(self):
        # A lesson's checks end with a note of the library's examples and settled jobs
        # that were wrong before its change too: that is the library's upkeep, not what
        # was found of the failure, and the issue, which anyone reads, leaves it out.
        # Group 2 has no judge's account, so the issue says what the lesson said.
        rs = self.review.group('2')[0]
        tests = ["note  the tool's tests that fail without the change too, so not held "
                 "against it (the tool's own problem, or where it runs):",
                 '      ERROR: test_b (test_share.TestShare.test_b)']
        said = ['', 'fake: the result is right. A leak at exit.', '',
                'The monitor leaked a buffer at exit.', '', 'Checks:',
                'ok    1 of 1 quoted lines found in the evidence', *tests,
                learn.WRONG_BEFORE,
                f'      {RUN}/5 (example of nodes/hung-elsewhere.py): timeout/unexplained, '
                'inconclusive; should be workunit/unexplained/pruned, conclusive',
                '      A person mends one by doubting its job (qa_triage doubt <job>).']
        # As the lesson says its analysis, at once; and as analysis.md has it, a line each.
        for lines in (['\n'.join(said)], said):
            self.review.state.keep(rs, 'lesson', 'fake', 0, [*lines, 'Settled it as 300.'])
            _, description = self.review.issue_text(rs)
            self.assertIn('The monitor leaked a buffer at exit.', description)
            for gone in ('wrong before the change too', f'{RUN}/5', 'A person mends one',
                         *tests):
                self.assertNotIn(gone, description)

    def test_an_issue_leaves_out_a_lessons_work_said_at_once(self):
        # A lesson in the review keeps the analysis it said, its change and its checks
        # with it, as one text: the issue leaves out the lines of its work from that as
        # it does from analysis.md's lines, one each, and keeps what it found whole.
        rs = self.review.group('2')[0]
        prose = ('The monitor leaked a buffer at exit,\nwhich valgrind reported as definitely '
                 'lost\nwhen the daemon shut down.')
        work = ['--- a/problems/rados/300-a-problem.yaml',
                '+++ b/problems/rados/300-a-problem.yaml', '@@ -0,0 +1,2 @@', '+id: 300',
                '+title: a problem', '', 'Checks:',
                'ok    1 of 1 quoted lines found in the evidence',
                f'FAIL  {RUN}/2 (example of 100): new; should be 100']
        said = ['', 'fake: the result is right. A leak at exit.', '', prose, '', *work]
        self.review.state.keep(rs, 'lesson', 'fake', 0, ['\n'.join(said), 'Settled it.'])
        _, description = self.review.issue_text(rs)
        self.assertIn('the analysis: the result is right. A leak at exit.', description)
        self.assertIn(prose, description)
        for line in work[:5] + work[6:]:
            self.assertNotIn(line, description)
        # The same as from its lines one each, which it was before.
        self.review.state.keep(rs, 'lesson', 'fake', 0,
                               [*'\n'.join(said).split('\n'), 'Settled it.'])
        self.assertEqual(self.review.issue_text(rs)[1], description)

    def test_an_issue_keeps_only_what_the_analyst_said_of_a_lesson(self):
        # An answer is laid out as the lesson says it: the analyst's prose, the diff of
        # each file it changes, then Checks: and the report of the checks to the end.
        # The issue keeps the prose, a line of it that begins with a dash or a space
        # too, and nothing of the diff or the report, whatever their lines begin with;
        # nor of the next answer's, whose prose it keeps.
        rs = self.review.group('2')[0]
        prose = ['', 'fake: the result is right. A leak at exit.',
                 'Its answer: 300. The result was new (explain -> agent).', '',
                 'The monitor leaked a buffer at exit:',
                 '- valgrind reported it as definitely lost,', ' when the daemon shut down.',
                 '', 'Quoted:', '  teuthology.log: valgrind found leaks']
        work = ['', '--- a/nodes/valgrind.py', '+++ b/nodes/valgrind.py', '@@ -1,3 +1,4 @@',
                ' from qa_triage.tree.core import done', '-OLD = 1', '+NEW = 1', '+', ' ',
                '', 'Checks:', 'ok    1 of 1 quoted lines found in the evidence',
                f'FAIL  {RUN}/2 (example of 100): new; should be 100',
                f'skip  {RUN}/3 (settled by a person): new; should be 100; it was new before '
                'the change too',
                "note  the tool's tests that fail without the change too, so not held "
                "against it (the tool's own problem, or where it runs):",
                '      ERROR: test_b (test_share.TestShare.test_b)',
                f'scope It moves {RUN}/4 from crash to valgrind, which nobody answered']
        again = ['', 'fake: the result is right. It is the leak of 300 after all.', '',
                 'Checks:', "ok    the tool's tests pass with the change"]
        said = [line.replace('fake: ', 'the analysis: ') for line in prose + again[:2]
                if line.strip()]
        # As the review keeps a lesson's answers, a text each; and as analysis.md has
        # them, a line each.
        for lines in (['\n'.join(prose + work), '\n'.join(again)],
                      '\n'.join(prose + work + again).split('\n')):
            self.review.state.keep(rs, 'lesson', 'fake', 0, [*lines, 'Settled it.'])
            _, description = self.review.issue_text(rs)
            found = description.split('What the analysis found:\n\n')[1].split(
                "\n\nWhat qa_triage's checks found:")[0]
            self.assertEqual(found.split('\n'), said)

    def test_filing_and_the_wiki(self):
        # A new issue is not made through the API: file gives the link of the tracker's
        # form, filled in, and the person creates the issue there; track keeps the record.
        # A problem seen in another run before.
        with open(os.path.join(self.problems, 'rados', '100-op-reply.yaml'), 'w') as f:
            f.write(text(record(examples=[f'{RUN}/2', 'another-run/1'])))
        self.review.again()
        self.review.args.settings = {'tracker_project': 'rados', 'approve': 'always',
                                     'approve_edits': 'always'}
        # The judge's explanation, for the issue; but not its name.
        self.judge.verdict = dict(self.judge.verdict, explanation='A write bounced on cheap.')
        self.run_command('judge 3')
        with mock.patch.dict(os.environ, {'REDMINE_API_KEY': ''}):
            self.assertIn('it is placed in 100 already', self.run_command('file 1')[0])
            said, _ = self.run_command('file 2')
        self.assertIn('Open this to create the issue, filled in: https://tracker.ceph.com/'
                      'projects/rados/issues/new?issue[tracker_id]=1&issue[subject]=valgrind',
                      said)
        self.assertNotIn('Filed ', said)
        self.assertIn('track 2 NUMBER', said)
        said, _ = self.run_command('track 2 300 test')
        self.assertIn('ok    tracker 300: a problem (New)', said)
        said, _ = self.run_command('summary')
        self.assertIn('  [2]    TR 300  7  a problem', said)
        _, description = self.review.issue_text(self.review.group('3')[0])
        self.assertIn('A write bounced on the analysis.', description)
        self.assertNotIn('cheap', description)
        # The wiki's section: the problem filed is new, the others known, and the
        # job nobody has placed is for the reviewer.
        said, _ = self.run_command('wiki')
        self.assertEqual(said, f'h3. https://pulpito.ceph.com/{RUN}/\n\n'
                               'New failures, unrelated:\n'
                               "# ['7'] - https://tracker.ceph.com/issues/300 - a problem\n\n"
                               'Failures, unrelated:\n'
                               "# ['1', '2'] - https://tracker.ceph.com/issues/100 - problem 100"
                               '\n\nStill to look into:\n'
                               "# ['3'] - new, unmatched - the judge said: an unstable write\n\n")
        self.session.header = ['QA tracker https://tracker.ceph.com/issues/81636, PRs under '
                               'test: #1', '']
        self.assertTrue(self.run_command('wiki')[0].startswith(
            'h3. https://tracker.ceph.com/issues/81636\n'))
        self.review.write()
        with open(os.path.join(self.root, 'out', 'drafts', 'wiki.textile')) as f:
            self.assertTrue(f.read().startswith('h3. https://tracker.ceph.com/issues/81636'))


class TestScreen(Reviewing):
    """What the full screen shows, without curses."""

    def test_rows_details_and_commands(self):
        model = tui.Model(self.review)
        self.assertEqual(model.rows(), [
            (None, 'Known problems, placed by their records'),
            (1, '  1 [ ]    TR 100  2 jobs   problem 100'),
            (None, 'For a person to investigate'),
            (2, '  2 [ ] new       unmatched 1 job    workunit/unexplained: the log shows no TEST_ '
                'function, gtest or traced command that failed; the last lines the workunit '
                'wrote are shown')])
        self.assertIn('1. What went wrong first? workunit: the workunit rados/test.sh failed',
                      model.detail(2))
        self.assertIs(model.detail(2), model.detail(2))
        self.assertEqual(model.command('judge 2')[:3], ['an unstable write', '',
                                                         '3: new, unmatched (cost 0.25)'])
        self.assertEqual(model.details, {})
        self.assertIn('In all: 0.25 coins', model.status())

    def test_the_judge_disagrees(self):
        # The judge, asked to check group 1, which the records placed in TR 100, says it
        # is new: the group moves to a section of its own, saying so.
        rs = tui.Model(self.review).groups()[0][1]
        self.review._judge(rs, False)
        model = tui.Model(self.review)
        rows = model.rows()
        self.assertEqual(rows[:3], [
            (None, 'The judge disagrees with these (please check them)'),
            (1, '  1 [ ]    TR 100  2 jobs   Judge disagrees: it says new. problem 100'),
            (None, 'For a person to investigate')])
        said, _ = self.run_command('summary')
        self.assertIn('The judge disagrees with these (please check them) (2 jobs):\n'
                      '  [1]    TR 100  1, 2  judge disagrees: it says new', said)
        # Sorted a row a job, each says so.
        model.order = 'jobs'
        self.assertIn('Judge disagrees: it says new', model.entries()[1][1])
        # The wiki is not the review's: the group is where the records placed it.
        self.assertNotIn('disagree', '\n'.join(report.wiki(RUN, self.review.results)))
        self.assertEqual(tui.row_colour(rs[0]), 'unsure')
        self.assertEqual(tui.row_colour(tui.Model(self.review).groups()[-1][1][0]), 'unsure')
        # An analysis found that a PR under test caused group 2's failure: a regression,
        # first, in red, and group 2 still.
        other = tui.Model(self.review).groups()[1][1][0]
        other.blamed.append(('PR #61202', 'the analyst (fake)', 'ceph-mgr asserts at startup'))
        model.order = 'groups'
        self.assertEqual(model.rows()[:2], [
            (None, 'Regressions: an analysis found that a PR under test caused these'),
            (2, '  2 [ ] PR #61202  1 job    Regression: ceph-mgr asserts at startup')])
        self.assertEqual(tui.row_colour(other), 'regression')
        said, _ = self.run_command('summary')
        self.assertIn('  [2] PR #61202  3  a regression, as the analyst (fake) found', said)
        # A PR under test changes a file another group's job ran: it is listed apart, as
        # the wiki lists it, with where it would go otherwise.
        maybe = tui.Model(self.review).groups()[-1][1][0]
        maybe.suspects.append(('PR #72810', 'qa/standalone/mon/misc.sh'))
        rows = model.rows()
        self.assertEqual(rows[2][1], dict(report.SECTIONS)['suspected'])
        # Split off group 1, as half of it, and first in the list: group 1 still.
        self.assertEqual(rows[3][1], '  1 [ ]    TR 100  1 job    PR #72810 changes misc.sh; '
                                     'otherwise problem 100')
        self.assertIn('changes qa/standalone/mon/misc.sh', self.run_command('wiki')[0])
        self.assertIn('changes qa/standalone/mon/misc.sh', self.run_command('comment')[0])
        # Agreed with as placed, it was checked that the PR did not cause it: the wiki
        # and the QA comment list it as unrelated, and the review apart still.
        self.review.agree([maybe])
        self.assertEqual(self.review.checked(), {maybe.job.id})
        said = self.run_command('wiki')[0]
        self.assertNotIn('misc.sh', said)
        self.assertIn(f"# ['{maybe.job.id}'", said)
        self.assertNotIn('misc.sh', self.run_command('comment')[0])
        self.assertEqual(model.rows()[2][1], dict(report.SECTIONS)['suspected'])

    def test_a_record_for_an_issue_filed_by_hand_the_tree_does_not_explain(self):
        # The analyst is asked to place the group in it, once the person agrees.
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.bg, screen.flash = tui.Model(self.review), None, None
        n = next(n for n, (_, rs) in screen.model.numbered() if not self.review.explained(rs))
        asked, worked = [], []
        screen.ask = lambda question: '#400'
        screen.asking = lambda question: asked.append(question) or True
        screen.most = lambda n=None: ''
        screen.work = lambda title, line, job=None: worked.append(line)
        screen.track_by_hand(n)
        self.assertIn(f"The tree does not explain group {n}'s failure", asked[0])
        self.assertEqual(worked, [f"doubt {n} --says 400 'A person filed tracker issue 400 for "
                                  "this failure by hand: place its jobs there.'"])
        self.assertEqual(shlex.split(worked[0])[2:4], ['--says', '400'])
        # Without an analyst, it says to choose one; and a number is needed.
        self.review.analyst, worked[:] = None, []
        screen.track_by_hand(n)
        self.assertEqual(worked, [])
        self.assertIn('choose one with o', screen.flash)
        screen.ask = lambda question: 'soon'
        screen.track_by_hand(n)
        self.assertIn('Give the number of the tracker issue', screen.flash)

    def test_a_group_a_pr_may_have_caused_says_space_is_not_the_pr(self):
        # space on it says the PR did not cause it, not that the PR did.
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.offered, screen.queued, screen.flash, screen.kept, screen.bg = \
            tui.Model(self.review), set(), [], None, None, None
        screen.stdscr = mock.Mock(getmaxyx=lambda: (40, 120))
        screen.selecting = lambda key: False
        self.assertEqual(dict(screen.free_keys())['space'], 'agree')
        maybe = screen.model.groups()[-1][1][0]
        maybe.suspects.append(('PR #72810', 'qa/standalone/mon/misc.sh'))
        n = next(n for n, (_, rs) in screen.model.numbered() if rs[0] is maybe)
        keys = [k for k, _, row in screen.model.entries() if row is not None]
        screen.model.selected = keys.index(n)
        self.assertEqual(dict(screen.free_keys())['space'], 'not the PR')
        placed = maybe.problem.label if maybe.problem else maybe.verdict
        said = self.run_command(f'show {n}')[0]
        self.assertIn('Maybe caused by PR #72810, a PR under test: it changes '
                      f'qa/standalone/mon/misc.sh, which this job ran. Otherwise it is {placed}',
                      said)
        self.assertIn('press space ("not the PR")', said)
        screen.handle(ord(' '))
        self.assertIn(f'Group {n}: not caused by PR #72810, so it stays {placed}, and the wiki '
                      'lists PR #72810 as unrelated', screen.flash)
        screen.handle(ord(' '))
        self.assertIn(f'Group {n}: back to possibly caused by PR #72810', screen.flash)

    def test_the_walkthrough_goes_through_each_job_of_the_group(self):
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.stdscr = tui.Model(self.review), mock.Mock()
        n, rs = next((n, rs) for n, (_, rs) in enumerate(screen.model.groups(), 1)
                     if len(rs) > 1)
        screen.chosen, screen.chosen_key = (lambda: n), (lambda: n)
        walked, went = [], iter(['next', 'next', 'previous', None])

        class Walk:
            def __init__(self, s, r, title, others=False):
                walked.append((r.job.id, title, others))

            def run(self):
                return next(went)

        with mock.patch.object(walkscreen, 'Walk', Walk):
            screen.walkthrough()
        ids = [r.job.id for r in rs]
        self.assertEqual([job for job, _, _ in walked],
                         [ids[0], ids[1], ids[2 % len(ids)], ids[1]])
        self.assertIn(f'job {ids[0]} (1 of {len(rs)}; [ ] for the others): ', walked[0][1])
        self.assertTrue(all(others for _, _, others in walked))
        # From a job's own row, it starts at that job.
        walked.clear()
        went = iter([None])
        screen.chosen_key = lambda: ids[-1]
        with mock.patch.object(walkscreen, 'Walk', Walk):
            screen.walkthrough()
        self.assertEqual(walked[0][0], ids[-1])

    def test_agreeing_with_each_group(self):
        # space ticks the group chosen as agreed with; W waits for every group's tick.
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.offered, screen.queued, screen.flash, screen.kept, screen.bg = \
            tui.Model(self.review), set(), [], None, None, None
        screen.stdscr = mock.Mock(getmaxyx=lambda: (40, 120))
        screen.selecting = lambda key: False
        wrapped = []
        screen.wrap_up = lambda: wrapped.append(True)
        screen.handle(ord('W'))
        self.assertEqual(wrapped, [])
        self.assertIn('You have not agreed with 2 groups yet', screen.flash)
        self.assertEqual(screen.chosen(), 1)
        screen.handle(ord(' '))
        self.assertIn('Group 1: agreed; 1 group not agreed yet.', screen.flash)
        self.assertEqual(screen.model.rows()[1], (1, '  1 [✓]    TR 100  2 jobs   problem 100'))
        # Kept with the review, for when it starts again.
        self.assertEqual(sorted(State(self.review.state.path).agreed), ['1', '2'])
        screen.model.selected = 1
        screen.handle(ord(' '))
        self.assertIn('0 groups not agreed yet. Press W to wrap the run up.', screen.flash)
        screen.handle(ord('W'))
        self.assertEqual(wrapped, [True])
        # A tick goes once the group's result changes.
        r = screen.model.groups()[0][1][0]
        r.blamed.append(('PR #1', 'the analyst', 'it did'))
        self.assertEqual(self.review.unagreed(), [1])
        said, _ = self.run_command('agree 1')
        self.assertIn('Group 1: agreed; 0 groups not agreed yet.', said)
        said, _ = self.run_command('agree 1 off')
        self.assertIn('Group 1: not agreed', said)

    def test_a_step_of_the_walkthrough_doubted(self):
        # d on a step of the walkthrough asks the analyst about it, naming the tree's
        # node that asked it; the job's result stands unless the person says otherwise.
        import shlex
        from qa_triage import walk
        worked, asked = [], []
        answers = iter(['the program is ceph_test_objectstore, which it should know', ''])
        screen = SimpleNamespace(
            flash=None, chosen=lambda: 1, most=lambda n=None: '',
            ask=lambda question, secret=False: asked.append(question) or next(answers),
            asking=lambda question: True,
            work=lambda title, line, job=None: worked.append((title, line, job)))
        w = walkscreen.Walk.__new__(walkscreen.Walk)
        w.s, w.r = screen, tui.Model(self.review).groups()[0][1][0]
        w.steps = [walk.Step('tree', 'Which program crashed?',
                             'unknown: none of the programs this node knows crashed here',
                             node='crash/client/unnamed')]
        w.items, w.item = [(0, None)], 0
        w.doubt_step()
        jid = w.r.job.id
        self.assertEqual(asked[0], 'What is wrong with step 1, "Which program crashed?"?')
        self.assertIn('Leave empty to keep its result as it is (TR 100)', asked[1])
        title, line, job = worked[0]
        self.assertEqual((title, job), (f'The analyst on a doubt about step 1 of job {jid}', jid))
        words = shlex.split(line)
        self.assertEqual(words[:4], ['doubt', f'job:{jid}', '--says', '100'])
        self.assertEqual(words[4], 'Step 1 of the walkthrough, of The tree\'s questions (the '
                                   'tree\'s node at "crash/client/unnamed" asked it): "Which '
                                   'program crashed?", which says: unknown: none of the '
                                   'programs this node knows crashed here. The job\'s result is '
                                   'right, but this step is not: the program is '
                                   'ceph_test_objectstore, which it should know')

    def test_links_are_hyperlinks(self):
        # The tracker issues and PRs a screen names, and its URLs, are links: drawn
        # again over the screen, between OSC 8's escapes, the URL hidden.
        found = [(m.group(0), tui.link_of(m)) for m in tui.LINK.finditer(
            'duplicate TR 82976, issue 82976 and PR #61202; see '
            'https://tracker.ceph.com/issues/82053. Not 12345 alone.')]
        self.assertEqual(found, [
            ('TR 82976', 'https://tracker.ceph.com/issues/82976'),
            ('issue 82976', 'https://tracker.ceph.com/issues/82976'),
            ('PR #61202', 'https://github.com/ceph/ceph/pull/61202'),
            ('https://tracker.ceph.com/issues/82053', 'https://tracker.ceph.com/issues/82053')])
        screen = tui.Screen.__new__(tui.Screen)
        screen.stdscr = mock.Mock(getmaxyx=lambda: (40, 120))
        screen.shadow, screen.links, screen.linking = {}, [], True
        screen.put(3, 2, 'duplicate TR 82976 and PR #61202')
        self.assertEqual([link[:3] for link in screen.links],
                         [(3, 12, 'TR 82976'), (3, 25, 'PR #61202')])
        # What is drawn over a link takes it away.
        screen.put(3, 10, 'something else')
        self.assertEqual([link[:3] for link in screen.links], [(3, 25, 'PR #61202')])
        self.assertEqual(tui.hyperlinks([(3, 12, 'TR 82976', 'https://t/82976', 0)], 1, 0),
                         b'\x1b7\x1b[5;13H\x1b[0;4m\x1b]8;;https://t/82976\x1b\\TR 82976'
                         b'\x1b]8;;\x1b\\\x1b[0m\x1b8')
        self.assertEqual(tui.hyperlinks([]), b'')
        # The title is a link to the run's QA tracker issue: its words, not its padding.
        screen.colours = {}
        screen.headline(' qa_triage review  r1 ', 'https://tracker.ceph.com/issues/81845')
        self.assertIn((0, 1, 'qa_triage review  r1', 'https://tracker.ceph.com/issues/81845'),
                      [link[:4] for link in screen.links])
        # Without a QA tracker issue, or where links are off, the title is not one.
        for url, linking in ((None, True), ('https://t/1', False)):
            screen.shadow, screen.links, screen.linking = {}, [], linking
            screen.headline(' qa_triage review  r1 ', url)
            self.assertEqual([link for link in screen.links if link[0] == 0], [])
        # A job's row: its number is a link to its page on pulpito, after the marker.
        for linking, links in ((True, [(5, 13, '719689', 'https://pulpito.ceph.com/r1/719689/',
                                        7)]), (False, [])):
            screen.links, screen.linking = [], linking
            screen.link_job(5, '      [ ]   719689  fail  rados/cephadm/workunits', '719689',
                            'r1', 7)
            self.assertEqual(screen.links, links)

    def test_the_keys_line_ends_with_what_opens_a_link(self):
        def opens(env, mouse=True, platform='darwin'):
            return tui.link_click(mouse, env, platform)
        self.assertEqual(opens({'TERM_PROGRAM': 'iTerm.app'}), '(Cmd-click to open links)')
        # iTerm2's own variable, which ssh and tmux pass on.
        self.assertEqual(opens({'TERM_PROGRAM': 'tmux', 'LC_TERMINAL': 'iTerm2'}, platform='linux'),
                         '(Cmd-click to open links)')
        self.assertEqual(opens({'TERM_PROGRAM': 'Apple_Terminal'}), '')
        self.assertEqual(opens({'TERM': 'linux'}, platform='linux'), '')
        # Shift keeps the click from qa_triage while it has the mouse.
        self.assertEqual(opens({'TERM_PROGRAM': 'WezTerm'}), '(Shift-click to open links)')
        self.assertEqual(opens({'TERM': 'xterm-kitty'}, mouse=False), '(Click to open links)')
        self.assertEqual(opens({'TERM_PROGRAM': 'ghostty'}), '(Shift-Cmd-click to open links)')
        self.assertEqual(opens({'TERM_PROGRAM': 'ghostty'}, False, 'linux'),
                         '(Ctrl-click to open links)')
        self.assertEqual(opens({'VTE_VERSION': '7600'}, platform='linux'),
                         '(Ctrl-click to open links)')
        self.assertEqual(opens({'TERM': 'xterm-256color'}, platform='linux'),
                         '(Cmd-click or Ctrl-click to open links)')
        screen = tui.Screen.__new__(tui.Screen)
        screen.colours, screen.mouse_on, screen.linking = {}, True, True
        with mock.patch.dict(os.environ, {'TERM_PROGRAM': 'iTerm.app'}):
            lines = screen.footer(200)
        text = [''.join(t for t, _ in pieces) for pieces, _ in lines]
        self.assertTrue(text[-2].endswith(' (Cmd-click to open links)'))
        self.assertEqual(len(text[-2]), 199)
        self.assertTrue(text[-1].startswith(' Costs AI: '))
        # Where the free keys fill their line, it ends the line of those that cost.
        with mock.patch.dict(os.environ, {'TERM_PROGRAM': 'iTerm.app'}):
            lines = screen.footer(246)
        text = [''.join(t for t, _ in pieces) for pieces, _ in lines]
        self.assertEqual(len(text), 2)
        self.assertTrue(text[1].startswith(' Costs AI: ') and
                        text[1].endswith(' (Cmd-click to open links)'))
        screen.linking = False
        self.assertNotIn('links', ''.join(t for pieces, _ in screen.footer(200) for t, _ in pieces))

    def test_a_click_on_the_list_anywhere_goes_into_it(self):
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.offered, screen.queued, screen.flash, screen.kept, screen.bg = \
            tui.Model(self.review), set(), [], None, None, None
        screen.stdscr = mock.Mock(getmaxyx=lambda: (40, 120))
        screen.selecting = lambda key: False
        screen.resize = lambda: False
        screen.rows_at, screen.pane_at, screen.focus = {}, (20, 38), 'pane'
        screen.mouse = lambda: ('click', 12)
        screen.handle(tui.curses.KEY_MOUSE)
        self.assertEqual(screen.focus, 'list')
        screen.mouse = lambda: ('click', 25)
        screen.handle(tui.curses.KEY_MOUSE)
        self.assertEqual(screen.focus, 'pane')

    def test_a_job_of_a_group_doubted_alone(self):
        # d on a job's own row doubts that job, not the group's first.
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.offered, screen.queued, screen.flash, screen.kept, screen.bg = \
            tui.Model(self.review), set(), [], None, None, None
        screen.stdscr = mock.Mock(getmaxyx=lambda: (40, 120))
        screen.selecting = lambda key: False
        asked, worked = [], []
        answers = iter(['it leaked', '', 'it leaked', ''])
        screen.ask = lambda question, secret=False: asked.append(question) or next(answers)
        screen.asking = lambda question: True
        screen.most = lambda n=None: ''
        screen.work = lambda title, line, job=None: worked.append((title, line, job))
        screen.handle(ord('+'))
        screen.model.selected = 2
        self.assertEqual(screen.chosen_key(), '2')
        screen.handle(ord('d'))
        self.assertEqual(asked[0], 'Why do you doubt the result of job 2 of group 1?')
        self.assertEqual(worked[-1], ('The analyst on a doubt about job 2 of group 1',
                                      "doubt job:2 'it leaked'", '2'))
        # The group's row, its first job.
        screen.model.selected = 0
        screen.handle(ord('d'))
        self.assertEqual(worked[-1], ('The analyst on a doubt about group 1',
                                      "doubt 1 'it leaked'", None))

    def test_a_groups_jobs_each_agreed(self):
        # + shows a group's jobs, each with its own tick; the group's box follows them.
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.offered, screen.queued, screen.flash, screen.kept, screen.bg = \
            tui.Model(self.review), set(), [], None, None, None
        screen.stdscr = mock.Mock(getmaxyx=lambda: (40, 120))
        screen.selecting = lambda key: False
        screen.handle(ord('+'))
        rows = screen.model.rows()
        self.assertEqual(rows[1:4], [
            (1, '  1 [ ]    TR 100  2 jobs   problem 100'),
            (1, '      [ ]        1  fail  rados/basic rados_api_tests'),
            (1, '      [ ]        2  fail  rados/basic rados_api_tests')])
        # Agreeing with one job: the group is partly agreed.
        screen.model.selected = 1
        self.assertEqual(screen.chosen_key(), '1')
        screen.handle(ord(' '))
        self.assertIn('Job 1: agreed (group 1: 1 of 2 jobs)', screen.flash)
        self.assertEqual(screen.model.rows()[1][1][:7], '  1 [-]')
        self.assertIn(1, self.review.unagreed())
        # With the other, the whole group.
        screen.model.selected = 2
        screen.handle(ord(' '))
        self.assertEqual(screen.model.rows()[1][1][:7], '  1 [✓]')
        self.assertNotIn(1, self.review.unagreed())
        # The group's own row takes every tick off, and on again.
        screen.model.selected = 0
        screen.handle(ord(' '))
        self.assertEqual([row[1][:10] for row in screen.model.rows()[1:4]],
                         ['  1 [ ]   ', '      [ ] ', '      [ ] '])
        # + on a job's row hides the jobs, and chooses their group.
        screen.model.selected = 2
        screen.handle(ord('+'))
        self.assertEqual((screen.chosen_key(), len(screen.model.rows())), (1, 4))

    def keyed_screen(self, keys=None):
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.offered, screen.queued, screen.flash, screen.kept, screen.bg = \
            tui.Model(self.review), set(), [], None, None, None
        screen.stdscr = mock.Mock(getmaxyx=lambda: (40, 120))
        screen.selecting = lambda key: False
        screen.colours, screen.mouse_on, screen.linking = {}, True, False
        screen.settings = {'keys': keys} if keys is not None else {}
        screen.keymap, screen.key_names = tui.keymap(keys)
        return screen

    def test_your_own_keys(self):
        # Walk through on enter and details on v, as the keys setting has them.
        screen = self.keyed_screen({'walkthrough': 'enter', 'details': 'v'})
        walked, paged = [], []
        screen.walkthrough = lambda: walked.append(screen.chosen())
        screen.pager = lambda title, lines: paged.append((title, lines))
        screen.handle(10)
        self.assertEqual((walked, paged), ([1], []))
        screen.handle(ord('v'))
        self.assertEqual(len(walked), 1)
        self.assertEqual(paged[-1][1], screen.model.detail(screen.chosen_key()))
        # The key hints, the help and what the screen says to press name them.
        text = ''.join(t for pieces, _ in screen.footer(200) for t, _ in pieces)
        self.assertIn(' v details │ enter walk through │', text)
        screen.handle(ord('?'))
        self.assertEqual(paged[-1][1][:3], [
            'Your keys setting changes these keys: details is v; walk through is enter. The',
            'help below gives the keys as they are without it.', ''])
        self.assertEqual(screen.keyed('Press v to walk, or press enter. [A] press A.'),
                         'Press enter to walk, or press v. [A] press A.')
        # A key that an action had before does nothing, and says why.
        screen = self.keyed_screen({'quit': 'Q', 'approve': 'a'})
        self.assertIsNone(screen.handle(ord('q')))
        self.assertEqual(screen.flash, 'q does nothing here now: your keys setting gives quit '
                                       'the key Q.')
        self.assertEqual(screen.keyed('[A] press A, or q'), '[a] press a, or q')
        self.assertEqual(screen.handle(ord('Q')), 'quit')
        # Without the setting, nothing changes.
        screen = self.keyed_screen()
        self.assertEqual((screen.keymap, screen.key_names), ({}, {}))
        self.assertEqual(screen.keyed('Press v.'), 'Press v.')

    def test_h_shows_the_history_in_the_lower_pane(self):
        screen = self.keyed_screen()
        screen.model.detail(1)
        screen.handle(ord('h'))
        self.assertTrue(screen.model.review.history)
        self.assertTrue(screen.flash.startswith('History on: the lower pane also shows'))
        # The lower pane is shown again, as it now is.
        self.assertEqual(screen.model.details, {})
        screen.handle(ord('h'))
        self.assertFalse(screen.model.review.history)
        self.assertTrue(screen.flash.startswith('History off'))

    def test_minus_hides_a_groups_jobs(self):
        screen = self.keyed_screen()
        hidden = len(screen.model.rows())
        screen.handle(ord('-'))
        self.assertEqual(len(screen.model.rows()), hidden)
        screen.handle(ord('+'))
        self.assertEqual(len(screen.model.rows()), hidden + 2)
        screen.handle(ord('+'))
        self.assertEqual(len(screen.model.rows()), hidden)
        # - hides them, on a job's row too, and chooses their group.
        screen.handle(ord('+'))
        screen.model.selected = 2
        self.assertEqual(screen.chosen_key(), '2')
        screen.handle(ord('-'))
        self.assertEqual((screen.chosen_key(), len(screen.model.rows())), (1, hidden))

    def test_the_keys_page(self):
        screen = self.keyed_screen()
        rows = len(tui.config.REVIEW_KEYS)
        walk = list(tui.config.REVIEW_KEYS).index('walk through')
        boxes, picks = [], iter([walk, rows + 1])
        screen.choose = lambda title, options, chosen=0, body=(), keys=None, hint=None: \
            boxes.append((title, options, list(body))) or next(picks)
        pressed, asked = iter([10]), []
        screen.press = lambda question: asked.append(question) or next(pressed)
        screen.confirm = lambda question: asked.append(question) or True
        self.assertEqual(screen.edit_keys(None), {'details': 'v', 'walk through': 'enter'})
        self.assertEqual(boxes[0][0], "The keys of the review's list: choose one to change it")
        self.assertEqual(boxes[0][1][walk].split(), ['walk', 'through', 'v'])
        self.assertEqual(boxes[0][1][rows:], ['Every key as it comes', 'Done'])
        self.assertEqual(asked, [
            'Press the key for walk through, now v: a letter, a digit or a symbol, or enter, '
            'space, tab, backspace or delete.',
            'enter is the key for details. Give details v instead, and walk through enter?'])
        # A key it cannot have, and escape: as it was.
        picks, pressed = iter([walk, None]), iter([1])
        self.assertIsNone(screen.edit_keys({'walk through': 'enter', 'details': 'v'}))
        self.assertEqual(boxes[-1][2], ['ctrl-a cannot be a key here: walk through still has enter.'])
        # Every key as it comes.
        picks = iter([rows, rows + 1])
        self.assertEqual(screen.edit_keys({'walk through': 'enter', 'details': 'v'}), {})
        # Saved in your config file, from the options, and used at once.
        home = tempfile.mkdtemp(prefix='qa_triage-keys-')
        self.addCleanup(shutil.rmtree, home, True)
        picks, pressed = iter([walk, rows + 1]), iter([10])
        with mock.patch.dict(os.environ, {'XDG_CONFIG_HOME': home}):
            screen.change_keys()
        with open(os.path.join(home, 'qa_triage', 'config.yaml')) as f:
            self.assertEqual(yaml.safe_load(f), {'keys': {'details': 'v',
                                                          'walk through': 'enter'}})
        self.assertEqual(screen.key_names, {'enter': 'v', 'v': 'enter'})
        self.assertTrue(screen.flash.startswith('Saved the keys to '))
        self.assertTrue(screen.flash.endswith(': details v, walk through enter.'))

    def test_a_long_choice_scrolls(self):
        # More options than the box has room for: the one chosen stays in sight.
        screen = self.keyed_screen()
        screen.stdscr = mock.Mock(getmaxyx=lambda: (12, 80))
        drawn = {}

        class Box:
            def getmaxyx(self):
                return 12, 60
            erase = border = refresh = keypad = lambda self, *a: None

            def addnstr(self, y, x, text, n, attr=0):
                drawn[y] = (text.strip(), attr)
        screen.dialog = lambda h, w: (Box(), 0, 0)
        keys = iter([tui.curses.KEY_DOWN] * 12 + [tui.curses.KEY_NPAGE, 10])
        screen.key = lambda window=None: next(keys)
        options = [f'option {i}' for i in range(30)]
        self.assertEqual(screen.choose('Pick', options), 12 + 8)
        chosen = [text for text, attr in drawn.values() if attr == tui.curses.A_REVERSE]
        self.assertEqual(chosen, ['option 20'])
        self.assertEqual(drawn[0][0], '14-21 of 30')

    def test_a_row_a_job(self):
        # Sorted by job number, a row is a job, with its group; the keys act on its group,
        # and the lower pane shows the job itself.
        model = tui.Model(self.review)
        model.order = 'jobs'
        self.assertEqual(model.entries(), [
            (None, 'By job number: job, its group and what it is', None),
            (1, '       1   1 [ ]    TR 100  problem 100', '1'),
            (1, '       2   1 [ ]    TR 100  problem 100', '2'),
            (2, '       3   2 [ ]       new  workunit/unexplained: the log shows no TEST_ '
                'function, gtest or traced command that failed; the last lines the workunit '
                'wrote are shown', '3')])
        self.assertIn('Jobs: 2', model.detail('2'))
        screen = tui.Screen.__new__(tui.Screen)
        screen.model = model
        screen.select('2')
        self.assertEqual((screen.chosen(), screen.chosen_key()), (1, '2'))
        self.assertEqual(screen.title_of('2'), 'Job 2, in group 1')
        # Sorted back by group, the job chosen keeps its group chosen.
        screen.held, screen.draw = '2', lambda: None
        screen.choose = lambda title, options, chosen=0, body=(): 0
        screen.sort()
        self.assertEqual((model.order, screen.chosen(), screen.chosen_key()), ('groups', 1, 1))
        self.assertEqual(tui.short_test('rados/thrash-erasure-code-isa/{arch/x86_64 '
                                        'thrashers/default_host workloads/ec-rados-plugin=isa-'
                                        'k=2-m=1}'),
                         'rados/thrash-erasure-code-isa default_host ec-rados-plugin=isa-k=2-m=1')

    def test_walkthrough(self):
        # v: the steps of a result down the left, each with the lines it rests on; the
        # first opens in the viewer on the right, read in the background.
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.settings, screen.flash, screen.bg = \
            tui.Model(self.review), {}, None, None
        cache = tempfile.mkdtemp(prefix='qa_triage-walk-')
        self.addCleanup(shutil.rmtree, cache)
        screen.cache = lambda: cache
        r = screen.model.groups()[0][1][0]
        walk = walkscreen.Walk(screen, r, 'Walk through group 1')
        self.addCleanup(walk.close)
        rows = walk.step_rows(70)
        texts = [text for text, *_ in rows]
        self.assertEqual(texts[0], 'The failure')
        self.assertIn('The tree\'s questions', texts)
        verdict = texts.index('The verdict')
        self.assertEqual(texts[verdict + 1], f'{len(walk.steps):>2}. Conclusion')
        links = [row for row in rows if row[1] == 'link']
        self.assertTrue(links and all(item is not None for _, _, item, _ in links))
        # A line a record's check found.
        walk.choose_item(next(n for n, (i, j) in enumerate(walk.items) if j is not None and
                              walk.steps[i].links[j].line > 0))
        i, j = walk.items[walk.item]
        link = walk.steps[i].links[j]
        deadline = time.time() + 20
        while walk.view.chosen_line()[1] is None and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual((walk.view.cursor, walk.view.target), (link.line, link.line))
        self.assertEqual(walk.view.chosen_line()[1], r.checks[0][3][0].text)
        self.assertEqual(walk.view.pattern, r.checks[0][2].pattern.pattern)
        # Where the person is, for an agent beside them; and the agent, in a pane.
        opened = []
        self.review.analyst.fresh = lambda workdir: ['its-program', workdir]
        self.review.analyst.program, self.review.analyst.key_env = 'Its Program', None
        with mock.patch.object(walkscreen.panes, 'chosen', return_value='tmux'), \
                mock.patch.object(walkscreen.panes, 'open_beside',
                                  lambda how, argv, cwd, **kw: opened.append((argv, cwd)) or
                                  (True, 'opened in a tmux pane beside this one')):
            walk.agent_beside()
        [(argv, directory)] = opened
        self.assertEqual(argv, ['its-program', directory])
        self.assertEqual(directory, os.path.join(self.session.out, 'walk', r.job.id))
        with open(os.path.join(directory, 'AGENTS.md')) as f:
            brief = f.read()
        self.assertIn('focus.md', brief)
        self.assertIn(f'trial200:/a'.split(':')[0], brief)
        with open(os.path.join(directory, 'focus.md')) as f:
            focus = f.read()
        self.assertIn(f'on step {i + 1} of {len(walk.steps)}', focus)
        self.assertIn(f'line {link.line}', focus)
        self.assertEqual(screen.flash, 'Its Program: opened in a tmux pane beside this one; it '
                                       'reads focus.md, which follows you')
        # It follows the person.
        walk.choose_item(len(walk.items) - 1)
        walk.tell_agent()
        with open(os.path.join(directory, 'focus.md')) as f:
            self.assertIn(f'on step {len(walk.steps)} of {len(walk.steps)}', f.read())

    def test_the_walkthrough_shows_the_tracker_issue_below_the_steps(self):
        # t: the tracker issue of the result's record, below the steps; enter on a line
        # that names a job opens that job's teuthology.log, to set beside this one's.
        issue = {'subject': 'OSD crashed in PrimaryLogPG', 'status': {'name': 'New'},
                 'author': {'name': 'A Person'}, 'created_on': '2026-10-01T10:00:00Z',
                 'description': 'Seen in <pre>\r\nFAILED ceph_assert(r == 0)\r\n</pre>',
                 'journals': [{'user': {'name': 'B Person'}, 'created_on': '2026-11-02T09:00Z',
                               'notes': '/a/yuriw-2026-11-01_10:00:00-rados-main-distro-default-'
                                        'trial/700123'},
                              {'user': {'name': 'C'}, 'notes': ''}]}
        lines = walkscreen.tracker_lines(issue)
        self.assertEqual(lines[0], ('New; opened by A Person on 2026-10-01', 'note'))
        self.assertIn(('FAILED ceph_assert(r == 0)', 'text'), lines)
        self.assertIn(('B Person, 2026-11-02:', 'part'), lines)
        self.assertNotIn(('C, :', 'part'), lines)
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.settings, screen.flash, screen.bg = \
            tui.Model(self.review), {}, None, None
        screen.stdscr = mock.Mock(getmaxyx=lambda: (40, 160), getbegyx=lambda: (0, 0))
        screen.colours, screen.mouse_on, screen.linking = {}, False, False
        screen.shadow, screen.links, screen.columns = {}, [], []
        screen.anchor = screen.extent = screen.kept = screen.event = None
        cache = tempfile.mkdtemp(prefix='qa_triage-walk-')
        self.addCleanup(shutil.rmtree, cache)
        screen.cache = lambda: cache
        r = screen.model.groups()[0][1][0]
        walk = walkscreen.Walk(screen, r, 'Walk through group 1')
        self.addCleanup(walk.close)
        self.assertEqual(walk.issue, r.problem.tracker.rsplit('/', 1)[1])
        with mock.patch.object(walkscreen, 'tracker_issue', lambda number: issue):
            walk.draw()
            walk.reading.join(5)
            walk.draw()
        tt, tl, th, tw = walk.tracker_box
        self.assertTrue(screen.shadow[tt - 1].startswith(
            f' Tracker #{walk.issue}: OSD crashed in PrimaryLogPG'))
        self.assertIn('New; opened by A Person', screen.shadow[tt])
        # The steps keep the upper half; tab goes from them into the tracker.
        self.assertEqual(walk.layout_[1][2], (tt - 1) - walk.layout_[1][0])
        walk.focus = 'steps'
        walk.handle(9)
        self.assertEqual(walk.focus, 'tracker')
        # Enter on a line that names no job says so; on one that does, opens its log.
        self.assertIsNone(walk.handle(10))
        self.assertIn('names no job', screen.flash)
        walk.tracker_row = next(n for n, (text, _) in enumerate(walk.tracker) if '/a/' in text)
        opened = []
        with mock.patch.object(walk, 'open_link', opened.append):
            walk.handle(10)
        [link] = opened
        self.assertEqual((link.file, link.job), ('teuthology.log', '700123'))
        self.assertEqual(walk.job_runs['700123'],
                         'yuriw-2026-11-01_10:00:00-rados-main-distro-default-trial')
        self.assertEqual(walk.focus, 'file')
        # t hides it, and the steps have the whole side again.
        walk.focus = 'tracker'
        walk.handle(ord('t'))
        self.assertEqual((walk.show_tracker, walk.focus), (False, 'steps'))
        walk.draw()
        self.assertIsNone(walk.tracker_box)
        # A result with no tracker issue has none to show.
        walk.issue, walk.show_tracker = None, False
        self.assertIsNone(walk.handle(ord('t')))

    def test_the_arrows_in_either_form_the_terminal_sends_them(self):
        curses = tui.curses
        # Jon's terminal sends the up arrow as ESC [ A where its description says ESC O A:
        # ncurses gave escape, [ and A, so the arrows went nowhere in a review (A is
        # approve) and changed the run in watch's pane ([ is the run before).
        for sent, key in (('[A', curses.KEY_UP), ('OA', curses.KEY_UP), ('[B', curses.KEY_DOWN),
                          ('OB', curses.KEY_DOWN), ('[C', curses.KEY_RIGHT),
                          ('[D', curses.KEY_LEFT), ('[H', curses.KEY_HOME), ('OF', curses.KEY_END),
                          ('[5~', curses.KEY_PPAGE), ('[6~', curses.KEY_NPAGE),
                          ('[1~', curses.KEY_HOME), ('[3~', curses.KEY_DC), ('[Z', curses.KEY_BTAB),
                          ('[1;2A', curses.KEY_SR), ('[1;2D', curses.KEY_SLEFT),
                          ('[1;5B', curses.KEY_DOWN)):
            self.assertEqual(tui.escaped(sent), key, sent)
        for other in ('', 'x', '[', '[<0;5;3M', '[2;2A', '[99~', '[1;3~'):
            self.assertIsNone(tui.escaped(other), other)

        class Window:
            def __init__(self, codes):
                self.codes = list(codes)

            def getch(self):
                return self.codes.pop(0) if self.codes else -1

            def timeout(self, _):
                pass

            def getbegyx(self):
                return 0, 0

        for mouse in (True, False):
            screen = tui.Screen.__new__(tui.Screen)
            screen.mouse_on, screen.event = mouse, None
            window = screen.stdscr = Window([27, *b'[A', 27, *b'OB', 27, *b'[1;2C', 27, *b'x',
                                             27])
            with mock.patch.object(tui.curses, 'ungetch',
                                   side_effect=lambda c: window.codes.insert(0, c)):
                got = [screen.key() for _ in range(6)]
            # Escape before another key, as alt and a letter, and escape alone, stay so.
            self.assertEqual(got, [curses.KEY_UP, curses.KEY_DOWN, curses.KEY_SRIGHT, 27,
                                   ord('x'), 27], mouse)
        # A report of the mouse's still comes as one, where the screen reads them.
        screen.mouse_on = True
        screen.stdscr = Window([27, *b'[<0;5;3M'])
        self.assertEqual((screen.key(), screen.event), (curses.KEY_MOUSE,
                                                        tui.Pointer(0, 2, 4, True)))

    def test_a_click_beside_watchs_pane_gives_the_keys_back_to_the_run(self):
        # After a run was chosen in watch's pane, the arrows were the pane's even when the
        # person clicked into the run's review beside it.
        watching = tui.Watching.__new__(tui.Watching)
        watching.dragging, watching.focus = False, 'pane'
        screen = types.SimpleNamespace(event=tui.Pointer(0, 5, 10, False))
        self.assertFalse(watching.pane_mouse(screen))
        self.assertEqual(watching.focus, 'pane')
        screen.event = tui.Pointer(0, 5, 10, True)
        self.assertFalse(watching.pane_mouse(screen))
        self.assertEqual(watching.focus, 'main')
        # The click itself is the run's, to choose what it was on.
        self.assertIsNotNone(screen.event)

    def test_the_mouse(self):
        # The terminal's reports, in SGR's form: a press, a drag, letting go, the wheel.
        self.assertEqual(tui.sgr('[<0;5;3M'), tui.Pointer(0, 2, 4, True))
        self.assertEqual(tui.sgr('[<32;9;4M'), tui.Pointer(0, 3, 8, True, motion=True))
        self.assertEqual(tui.sgr('[<0;9;4m'), tui.Pointer(0, 3, 8, False))
        self.assertEqual(tui.sgr('[<65;1;1M').wheel, 1)
        self.assertIsNone(tui.sgr('[A'))
        screen = tui.Screen.__new__(tui.Screen)
        screen.event = screen.anchor = screen.extent = screen.clicked = screen.flash = None
        screen.shadow = {2: ' first line of it', 3: ' second line', 4: ' third'}

        def report(*pointer):
            screen.event = tui.Pointer(*pointer)
            return screen.mouse()

        # A drag selects what the screen shows, copied as it is let go.
        copied = []
        with mock.patch.object(tui, 'copy', lambda text: copied.append(text) or 'pbcopy'):
            self.assertEqual(report(0, 2, 7, True), (None, 2))
            self.assertEqual(report(0, 3, 4, True, True), ('drag', 3))
            self.assertEqual(report(0, 3, 4, False), ('copied', 3))
        # To the column the drag ends on, as a terminal selects.
        self.assertEqual(copied, ['line of it\n seco'])
        self.assertEqual(screen.flash, 'Copied 16 characters with pbcopy.')
        # A click is pressing and letting go in one place; two at once, a double click,
        # which selects the word it is on, and copies it; three, the line.
        copied.clear()
        with mock.patch.object(tui, 'copy', lambda text: copied.append(text) or 'pbcopy'):
            report(0, 2, 9, True)
            self.assertEqual(report(0, 2, 9, False), ('click', 2))
            report(0, 2, 9, True)
            self.assertEqual(report(0, 2, 9, False), ('double', 2))
            report(0, 2, 9, True)
            self.assertEqual(report(0, 2, 9, False), ('triple', 2))
        self.assertEqual(copied, ['line', 'first line of it'])
        self.assertEqual(screen.kept, ((2, 1), (2, 16)))
        self.assertEqual(report(0, 4, 1, True, False, -1), ('up', 4))
        # Panes side by side: a drag keeps to the one it began in, and so does what it
        # copies; a double click selects a word of that pane's alone.
        screen.columns, screen.clicked = [(0, 8), (10, 30)], None
        screen.shadow = {2: 'steps 1 │ teuthology.log:4468', 3: 'steps 2 │ second line'}
        copied.clear()
        with mock.patch.object(tui, 'copy', lambda text: copied.append(text) or 'pbcopy'):
            report(0, 2, 10, True)
            report(0, 3, 2, True, True)
            # Dragged into the other pane, it stops at its own edge.
            self.assertEqual(screen.extent, (3, 10))
            report(0, 3, 25, True, True)
            self.assertEqual(report(0, 3, 25, False), ('copied', 3))
            report(0, 2, 2, True)
            report(0, 2, 2, False)
            report(0, 2, 2, True)
            report(0, 2, 2, False)
        self.assertEqual(copied, ['teuthology.log:4468\nsecond line', 'steps'])

    def test_what_an_analyst_may_cost(self):
        screen = tui.Screen.__new__(tui.Screen)
        screen.model = tui.Model(self.review)
        self.review.units['fake'] = 'coins'
        self.assertEqual(screen.most(), 'There is no limit on what a lesson costs, in coins. Set one '
                                        'with the learn_budget setting.')
        self.review.args.learn_budget = 12
        self.assertEqual(screen.most(), 'Each lesson costs up to 12 coins.')
        # The screen says what the review says.
        self.assertEqual(screen.most(), self.review.lesson_cost())
        self.assertEqual(screen.most(1), self.review.lesson_cost(screen.model.group(1)))
        # A group whose tree ends at a broad leaf: the lesson splits it, and costs more.
        with mock.patch.object(self.review, 'broad_leaf', lambda rs: 'the leaf is broad'):
            said = self.review.lesson_cost(screen.model.group(1))
            self.assertEqual(said, 'The leaf is broad. The analyst is asked to split it, '
                                   'reading earlier jobs\' logs, which costs more, up to '
                                   f'{12 * learn.SPLIT_BUDGET:g} coins.')
            self.assertEqual(screen.most(1), said)
            self.assertEqual(self.review.lesson_cost(), 'Each lesson costs up to 12 coins.')

    def test_retriage_while_an_agent_works(self):
        # The judge was asked to check group 1, which the records decided, before a
        # retriage; it answers for the jobs as they were, and its answer is given to them
        # as triaged again.
        rs = tui.Model(self.review).groups()[0][1]
        self.review.again()
        self.assertFalse(any(o is rs[0] for o in self.review.results))
        self.review._judge(rs, False)
        again = next(o for o in self.review.results if o.job.id == rs[0].job.id)
        self.assertIsNone(again.agent or again.opinion)
        self.assertTrue(self.review.catch_up(0))
        again = next(o for o in self.review.results if o.job.id == rs[0].job.id)
        self.assertEqual((again.agent or again.opinion)['summary'], 'an unstable write')
        # Nothing since: nothing to catch up.
        self.assertFalse(self.review.catch_up(self.review.generation))
        # r is refused only while the run is first triaged.
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.offered, screen.queued, screen.flash, screen.kept = \
            tui.Model(self.review), set(), [], None, None
        screen.stdscr = mock.Mock(getmaxyx=lambda: (40, 120))
        screen.selecting = lambda key: False
        screen.progress = lambda: (1, 3)
        asked = []
        screen.wait = lambda title, line, *a, **kw: asked.append(line) or ['done']
        screen.pager = lambda title, lines: None
        alive = mock.Mock(is_alive=lambda: True)
        screen.bg = {'kind': 'triage', 'title': 'Triaging the run', 'thread': alive,
                     'done': 0, 'working': frozenset()}
        screen.watch = lambda: None
        screen.handle(ord('r'))
        self.assertEqual(asked, [])
        self.assertIn('once it is done', screen.flash)
        screen.bg = dict(screen.bg, kind='judge', title='The judge on group 2')
        screen.handle(ord('r'))
        self.assertEqual(asked, ['retriage'])

    def test_what_the_agent_at_work_is_doing_holds_still_while_text_is_selected(self):
        # How far the checks have got is one line, that says it now.
        said = ['Looking at the evidence',
                '  checks: 1 of 849 jobs settled before triaged with the change',
                '  checks: 2 of 849 jobs settled before triaged with the change; 8 at work',
                '  checks: 1 of 4 examples of the nodes walked with the change',
                '  checks: 3 of 849 jobs settled before triaged with the change']
        self.assertEqual(tui.collapsed(said), [said[0], said[2], said[3], said[4]])
        screen = tui.Screen.__new__(tui.Screen)
        screen.anchor = screen.extent = screen.kept = None
        live = [f'step {n}' for n in range(10)]
        self.assertEqual(screen.live_view(live, 80, 3, 20), (live[-3:], False))
        # Text selected in it, on rows 20 to 22: it shows what it showed, as more come.
        screen.kept = ((21, 0), (21, 5))
        self.assertEqual(screen.live_view(live + ['step 10'], 80, 3, 20), (live[-3:], True))
        # Selected elsewhere, or no more: it goes on.
        screen.kept = ((5, 0), (5, 5))
        self.assertEqual(screen.live_view(live + ['step 10'], 80, 3, 20),
                         (['step 8', 'step 9', 'step 10'], False))

    def test_what_the_agent_at_work_is_doing_is_shown_with_its_group(self):
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.bg, screen.queued = tui.Model(self.review), None, []
        groups = screen.model.groups()
        first, second = groups[0][1][0].job.id, groups[1][1][0].job.id
        self.assertIsNone(screen.at_work(1))
        working = mock.Mock(is_alive=lambda: True)
        screen.bg = {'out': io.StringIO('Looking at the evidence\n'), 'job': first,
                     'thread': working, 'kind': 'analyst'}
        self.assertEqual(screen.at_work(1), ['Looking at the evidence'])
        self.assertIsNone(screen.at_work(2))
        # Of several groups, the one it has begun last.
        screen.bg['out'] = io.StringIO(f'Group 1 of 2, job {first}:\nan answer\n'
                                       f'Group 2 of 2, job {second}:\n  read_file: x\n')
        self.assertIsNone(screen.at_work(1))
        self.assertEqual(screen.at_work(2), [f'Group 2 of 2, job {second}:', '  read_file: x'])
        # Of groups judged at once, each it works on, with what it said of it.
        self.review.at_work = {first: ['reading'], second: ['thinking']}
        self.assertEqual(screen.busy(), {1, 2})
        self.assertEqual((screen.at_work(1), screen.at_work(2)), (['reading'], ['thinking']))
        self.assertEqual(screen.progress(), (0, 2))
        self.review.at_work = {second: ['thinking']}
        self.assertEqual((screen.busy(), screen.progress()), ({2}, (1, 2)))
        self.review.at_work = None
        # Of comments or approvals posted, the one it is posting.
        screen.bg['out'] = io.StringIO('Comment 1 of 3: tracker issue 7\nCommented on tracker '
                                       'issue 7: u\nComment 2 of 3: tracker issue 8\n')
        self.assertEqual(screen.progress(), (2, 3))
        screen.bg['out'] = io.StringIO('Approval 1 of 2: PR #300\n')
        self.assertEqual(screen.progress(), (1, 2))
        # A group that waits for a turn of the AI.
        self.review.waiting_for_ai = {second}
        self.assertEqual(screen.waiting_for_ai(), {2})
        self.assertEqual(screen.waits(2), '… This group is waiting for its turn with the analyst. '
                                          'The groups before it are being done first.')
        self.review.waiting_for_ai = set()
        working.is_alive = lambda: False
        self.assertIsNone(screen.at_work(2))

    def test_a_doubt_about_one_job_turns_its_row_alone(self):
        # With a group's jobs listed under it (+), a doubt about one of them turns that
        # job's row and the group's, not the rest of the group's jobs.
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.queued = tui.Model(self.review), []
        rs = screen.model.groups()[0][1]
        first, other = rs[0].job.id, 'another'
        working = mock.Mock(is_alive=lambda: True)
        screen.bg = {'out': io.StringIO(), 'job': first, 'thread': working, 'kind': 'analyst',
                     'line': f"doubt job:{first} 'it is not this'"}
        alone = screen.working_alone()
        self.assertEqual(alone, {first})
        busy = screen.busy()
        self.assertEqual(busy, {1})
        self.assertTrue(screen.turns(1, 1, busy, alone))
        self.assertTrue(screen.turns(1, first, busy, alone))
        self.assertFalse(screen.turns(1, other, busy, alone))
        # A doubt about the group, by its number, turns every row of the group.
        screen.bg['line'] = "doubt 1 'it is not this'"
        alone = screen.working_alone()
        self.assertEqual(alone, set())
        self.assertTrue(screen.turns(1, other, busy, alone))
        # Nothing turns once the work is done.
        working.is_alive = lambda: False
        self.assertEqual(screen.working_alone(), set())

    def test_what_the_judge_writes_is_shown_as_it_writes_it(self):
        screen = tui.Screen.__new__(tui.Screen)
        screen.model = tui.Model(self.review)
        review, judge, seen = self.review, self.judge, []

        class Writing(FakeJudge):
            streams = True

            def __call__(self, workdir, prompts):
                self.written += ['{\n  "verdict": ', '"new",\n  "explanation": "the OSD']
                job_id = next(iter(review.writing))
                screen.bg = {'kind': 'judge', 'job': job_id, 'out': io.StringIO(),
                             'thread': mock.Mock(is_alive=lambda: True)}
                seen.append((screen.written(1), screen.working_on(1, True)))
                return judge(workdir, prompts)

        review.judge = Writing({}, 'cheap')
        self.run_command('judge 1')
        job_id = screen.model.groups()[0][1][0].job.id
        self.assertEqual(seen, [(['{', '  "verdict": "new",', '  "explanation": "the OSD'],
                                 f' The judge (cheap) on group 1, job {job_id}: what it '
                                 'writes, as it writes it ')])
        # Once it is done, its answer is with its group's.
        self.assertEqual(review.writing, {})
        self.assertIsNone(screen.written(1))
        # One that writes nothing until it is done says so.
        review.judge = FakeJudge({}, 'quiet')
        self.assertIn('it gives its answer all at once', screen.working_on(1))

    def test_the_text_selected_is_kept_and_extended(self):
        screen = tui.Screen.__new__(tui.Screen)
        screen.stdscr = mock.Mock(getmaxyx=lambda: (10, 20))
        screen.shadow = {2: 'the first line', 3: 'and the second'}
        screen.kept, screen.flash = ((2, 4), (2, 8)), None
        with mock.patch.object(tui, 'copy', return_value='pbcopy') as copied:
            # Shift and an arrow move its far end, and copy it again.
            self.assertTrue(screen.selecting(tui.curses.KEY_SRIGHT))
            self.assertEqual(screen.kept, ((2, 4), (2, 9)))
            copied.assert_called_with('first')
            self.assertTrue(screen.selecting(tui.curses.KEY_SF))
            self.assertEqual(screen.kept, ((2, 4), (3, 9)))
            copied.assert_called_with('first line\nand the se')
            self.assertEqual(screen.flash, 'Copied 21 characters with pbcopy.')
        # The mouse's reports and none at all leave it; another key does not.
        for key in (-1, tui.curses.KEY_MOUSE):
            self.assertFalse(screen.selecting(key))
            self.assertIsNotNone(screen.kept)
        self.assertFalse(screen.selecting(ord('j')))
        self.assertIsNone(screen.kept)
        # With nothing selected, shift and up or down scroll the pane as before.
        self.assertFalse(screen.selecting(tui.curses.KEY_SR))

    def test_settings_saved_while_it_is_open(self):
        review = self.review
        other = FakeJudge({'verdict': 'new', 'summary': 'x', 'cost': 0.1}, 'other')
        review.agents = lambda: (other, self.analyst)
        said = review.take({'judge': 'other', 'editor': 'less -N +{line} {file}',
                            'cited_lines': 3, 'learn_budget': 12, 'archive': 'https',
                            'mouse': False})
        self.assertIs(review.judge, other)
        self.assertEqual((review.args.judge, review.args.learn_budget), ('other', 12))
        self.assertEqual(review.args.settings['editor'], 'less -N +{line} {file}')
        self.assertEqual(review.session.triage.cited_lines, 3)
        self.assertIs(review.args.settings['mouse'], False)
        # The run was triaged with the job files it had.
        self.assertNotIn('archive', review.args.settings)
        self.assertEqual(said, 'Applied now: Judge, Editor, Lines shown, Lesson budget, '
                               'Mouse. Applied from the next review: Job files. The judge is other, '
                               'the analyst fake.')
        # A setting back to its default.
        review.take({'editor': None})
        self.assertIsNone(review.args.settings['editor'])
        self.assertEqual(review.take({}), 'No settings were changed.')

    def test_wrap(self):
        self.assertEqual(tui.wrap(['  a b c d'], 5), ['  a b', '    c', '    d'])
        self.assertEqual(tui.wrap([''], 5), [''])

    def test_what_is_typed_in_a_box_and_yes_or_no(self):
        import curses
        screen, pending = tui.Screen.__new__(tui.Screen), []

        def get_wch():
            if not pending:
                raise curses.error('no input')
            return pending.pop(0)

        window, came = mock.Mock(get_wch=get_wch), []
        self.assertEqual(screen.typed('a', '', came, window), ('a', False))
        # The lines of a paste are one answer.
        pending.append('b')
        self.assertEqual(screen.typed('\n', 'a', came, window), ('a ', False))
        self.assertEqual(screen.typed(came.pop(), 'a ', came, window), ('a b', False))
        self.assertEqual(screen.typed('\x7f', 'a b', came, window), ('a ', False))
        self.assertEqual(screen.typed('\r', 'a b', came, window), ('a b', True))
        # Escape alone cancels; the escape sequence that begins a paste does not.
        self.assertEqual(screen.typed('\x1b', 'a', came, window), ('a', None))
        pending.extend('[200~')
        self.assertEqual(screen.typed('\x1b', 'a', came, window), ('a', False))
        self.assertEqual(pending, [])
        # Yes or no: no unless yes is chosen; y and n choose them, for enter.
        asked = []
        screen.choose = lambda question, options, chosen, **kw: asked.append(
            (question, options, chosen, kw['keys'])) or answers.pop(0)
        answers = [0, 1, None]
        with mock.patch.object(tui.curses, 'flushinp'):
            self.assertEqual([screen.confirm('Stop it?') for _ in range(3)], [True, False, False])
        self.assertEqual(asked[0][:3], ('Stop it?', ['Yes', 'No'], 1))
        self.assertEqual((asked[0][3][ord('y')], asked[0][3][ord('n')]), (0, 1))



class Window:
    """A curses window, for watch's screen without curses: its size and where it is, the
    windows made in it, and the text drawn in them all, by row of the terminal."""

    def __init__(self, height=40, width=140, y=0, x=0, rows=None):
        self.size, self.at = (height, width), (y, x)
        self.rows = {} if rows is None else rows

    def getmaxyx(self):
        return self.size

    def getbegyx(self):
        return self.at

    def derwin(self, height, width, y, x):
        return Window(height, width, y, x, self.rows)

    def addnstr(self, y, x, text, n, attr=0):
        y, x, text = y + self.at[0], x + self.at[1], text[:n]
        row = self.rows.get(y, '').ljust(x)
        self.rows[y] = row[:x] + text + row[x + len(text):]

    def addstr(self, y, x, text, attr=0):
        self.addnstr(y, x, text, len(text), attr)

    def keypad(self, on):
        pass

    clear = erase = refresh = noutrefresh = lambda self: None


class Keys(Window):
    """A window the keys come from, as the terminal sent them."""

    def __init__(self, codes):
        super().__init__()
        self.codes = list(codes)

    def getch(self):
        return self.codes.pop(0) if self.codes else -1

    def timeout(self, _):
        pass


class TestReviewOfSeveralRuns(Reviewing):
    """watch's screen as a review of several runs, a QA batch's: a run the reviewer
    ignores, the approval on the QA tracker, which waits until every run is done, the
    pane of runs hidden, and the keys."""

    OTHER = RUN.replace('23:32:34', '23:59:00')

    def other(self):
        """The review of another run of the batch, with the same jobs, as watch has it."""
        session = SimpleNamespace(**dict(vars(self.session), run=self.OTHER,
                                         out=os.path.join(self.root, 'out2')))
        review = Review(session, self.judge, self.analyst, args=self.review.args,
                        stdout=io.StringIO())
        review.read_issue = lambda number: {}
        return review

    def watch(self, *reviews):
        """watch's screen of the runs of reviews, each added as watch adds it, as a
        review of them: without curses, and without triaging them."""
        self.session.triaged = True
        cache = self.review.args.cache
        by_run = {review.session.run: review for review in reviews}
        state = dict(watch.kept(cache), given=list(by_run), review=True)
        with mock.patch.object(tui.curses, 'curs_set'), \
                mock.patch.object(tui.curses, 'has_colors', return_value=False), \
                mock.patch.object(tui.Screen, 'set_mouse'), mock.patch.object(tui.Screen, 'start'):
            watching = tui.Watching(Window(), state, lambda run: (by_run[run], None), None,
                                    cache, 'main')
            watching.place()
            watching.summary = tui.Summary(watching.main, tui.SummaryModel(watching), watching)
            for run in watching.runs:
                watching.add(run)
        watching.summary.linking = False
        return watching

    def agree_all(self, review):
        for _, (_, rs) in review.numbered():
            review.agree(rs)

    def test_a_run_ignored_is_kept_with_its_review(self):
        self.assertFalse(self.review.ignored())
        self.review.ignore()
        self.assertEqual(set(State(self.review.state.path).ignored), {'by', 'when'})
        # The run's review, started again, has it ignored; and what else it keeps
        # keeps it.
        self.assertTrue(self.start().ignored())
        self.agree_all(self.review)
        self.assertTrue(self.start().ignored())
        self.review.ignore(False)
        self.assertIsNone(State(self.review.state.path).ignored)
        self.assertFalse(self.start().ignored())

    def test_x_ignores_the_run_shown_and_counts_it_again(self):
        other = self.other()
        watching = self.watch(self.review, other)
        self.assertEqual(watching.runs, [self.OTHER, RUN])
        jobs = len(self.review.results)
        self.assertEqual(sum(len(f.results) for f in watching.summary.model.failures()),
                         2 * jobs)
        # On the summary, there is no run to ignore.
        watching.take(watching.current(), ord('X'))
        self.assertEqual(watching.summary.flash, 'Choose a run first: X ignores the run shown.')
        watching.chosen = 2
        screen = watching.current()
        self.assertIs(screen, watching.screens[RUN])
        self.assertIn(('X', 'ignore run'), screen.free_keys())
        self.assertIsNone(watching.take(screen, ord('X')))
        self.assertTrue(self.review.ignored())
        self.assertFalse(other.ignored())
        self.assertIn('10-12 23:32 wip-test-main someone is ignored in this review', screen.flash)
        # The screen shows it: in the pane, on the run's own screen, and in the summary,
        # whose failures are those of the other run alone.
        self.assertTrue(watching.entry(RUN).endswith(' ignored'))
        self.assertIn(('X', 'count run'), screen.free_keys())
        screen.linking = False
        screen.draw()
        self.assertTrue(watching.stdscr.rows[1][tui.PANE:].startswith(
            ' Ignored in this review: press X to count it again. 3 failed or dead jobs'),
            watching.stdscr.rows[1])
        self.assertEqual(sum(len(f.results) for f in watching.summary.model.failures()), jobs)
        self.assertIn('Ignored: 10-12 23:32 wip-test-main someone (X in a run counts it again).',
                      watching.notes())
        # And again: it counts again.
        watching.take(screen, ord('X'))
        self.assertFalse(self.review.ignored())
        self.assertIsNone(State(self.review.state.path).ignored)
        self.assertEqual(screen.flash, '10-12 23:32 wip-test-main someone counts in this review '
                                       'again.')
        self.assertFalse(watching.entry(RUN).endswith(' ignored'))

    def test_the_qa_tracker_is_approved_once_every_run_is_done(self):
        self.run_with_a_qa_tracker()
        other = self.other()
        watching = self.watch(self.review, other)
        name = watching.name(self.OTHER)
        self.assertEqual(name, '10-12 23:59 wip-test-main someone')
        # One approval covers both runs: each review knows the other.
        self.assertEqual(self.review.together(), [other])
        self.assertEqual(other.together(), [self.review])
        self.assertEqual(self.review.qa_waits(), [(RUN, '2 groups not agreed with yet'),
                                                  (self.OTHER, '2 groups not agreed with yet')])
        self.agree_all(self.review)
        self.assertTrue(watching.done(RUN))
        self.assertTrue(watching.entry(RUN).endswith(' ✓ 3 failed'), watching.entry(RUN))
        self.assertEqual(self.review.qa_waits(), [(self.OTHER, '2 groups not agreed with yet')])
        self.assertEqual(watching.notes(), [
            f'1 of 2 runs done. W finishes the runs of QA tracker 82144 together, and approves '
            f'it, once every run is done; left: {name}, 2 groups not agreed with yet.'])
        # Not at the prompt either: it says which runs are left.
        changed = []
        self.review.tracker_key = lambda: 'key'
        self.review.update_issue = lambda key, number, **change: changed.append(number) or \
            f'https://tracker.ceph.com/issues/{number}'
        said, _ = self.run_command('qa approve')
        self.assertIn('error: not yet: the QA tracker is approved once every run of the review '
                      'that is not ignored is done', said)
        self.assertIn(f'{self.OTHER}: 2 groups not agreed with yet', said)
        self.assertEqual(changed, [])
        said, _ = self.run_command('qa')
        self.assertIn(f'    {self.OTHER}: 2 groups not agreed with yet', said)
        # W, done with the run, does the rest, and says which runs the approval waits for.

        def answer(title, options):
            if title.startswith('Done with the run'):
                return 0
            if title.startswith(('Comment on the', 'Post the approval')):
                return options.index('Not now')
            return None

        def wrap_up(review):
            screen = self.wrapping_screen(answer, review)
            screen.watching = watching
            with mock.patch.object(setup, '_gh_user', return_value='someone'), \
                    mock.patch.object(tui, 'copy', lambda text: 'pbcopy'):
                screen.wrap_up()
            return self.shown[-1][1]
        said = wrap_up(self.review)
        self.assertNotIn(('qa approve', 'post'), self.started)
        self.assertIn('The QA tracker: not yet. Issue 82144 is approved once every run of the '
                      f'review that is not ignored is done; left: {name}, 2 groups not agreed '
                      'with yet.', said)
        # Once the other run is ignored, as not valid, it waits for none.
        other.ignore()
        self.assertEqual(self.review.qa_waits(), [])
        self.assertEqual(watching.notes()[0], 'Every run is done: W finishes the runs of QA '
                                              'tracker 82144 together, and approves it.')
        wrap_up(self.review)
        self.assertIn(('qa approve', 'post'), self.started)
        self.run_command('qa approve')
        self.assertEqual(changed, ['82144'])
        # Approved from one run, it is not offered again in the other's.
        other.ignore(False)
        self.agree_all(other)
        self.assertEqual(other.qa_posted(), self.review.posted_for_run()['qa'])
        self.assertEqual(watching.notes()[0], 'QA tracker 82144 is approved.')
        wrap_up(other)
        self.assertNotIn(('qa approve', 'post'), self.started)
        # A review of one run is approved when the person says, done or not.
        self.review.together = None
        self.assertEqual(self.review.qa_waits(), [])

    def test_the_runs_left_out_of_the_review(self):
        # A reviewer saw runs that had nothing to do with their review: only the runs of
        # its suite are watched, and the others are shown, with why.
        fs = RUN.replace('-rados-', '-fs-')
        watching = self.watch(self.review)
        watching.state['left'] = [[fs, 'other suite, fs']]
        self.assertIn('Left out of the review: 1 run (other suite, fs).', watching.notes())
        watching.draw_pane()
        pane = [watching.stdscr.rows.get(y, '')[:watching.width - 1].rstrip()
                for y in range(40)]
        self.assertIn(' Left out of the review:', pane)
        self.assertIn('   other suite, fs: 10-12 wip-tes', pane)
        self.assertEqual(pane[-3:], [' X ignore run, R hide pane', ' ← → pane or run, [ ] runs',
                                     ' drag this edge to resize'])
        # The summary says so under its counts, and what the review waits for, above
        # the failures.
        watching.summary.draw()
        summary = [watching.stdscr.rows.get(y, '')[tui.PANE:].rstrip() for y in range(6)]
        self.assertEqual(summary[2:5], [
            ' 0 of 1 runs done. W finishes the runs of the QA tracker together, and approves '
            'it, once every run is', '   done; left: 10-12 wip-test-main someone, 2 groups not '
            'agreed with yet.', ' Left out of the review: 1 run (other suite, fs).'])
        self.assertTrue(summary[5].startswith('>  1 TR 100'), summary[5])
        self.assertEqual(watching.summary.list_top, 5)
        # More than the pane has room for: the rest are counted, and the keys at the
        # bottom stay as they are.
        watching.state['left'] = [[fs, 'other suite, fs']] * 40
        watching.state['found_at'] = '2026-12-17T10:00:00'
        watching.stdscr.rows.clear()
        watching.draw_pane()
        pane = [watching.stdscr.rows.get(y, '')[:watching.width - 1].rstrip()
                for y in range(40)]
        self.assertEqual(pane[-10:], [
            '   other suite, fs: 10-12 wip-tes', '   14 more below', '─' * (watching.width - 1),
            ' F find the runs again', '   of the 7 days to now', ' D other dates',
            '   found 12-17 10:00', ' X ignore run, R hide pane', ' ← → pane or run, [ ] runs',
            ' drag this edge to resize'])

    def test_r_hides_the_pane_of_runs_and_it_is_remembered(self):
        watching = self.watch(self.review)
        cache = self.review.args.cache
        self.assertEqual((watching.main.at, watching.main.size),
                         ((0, tui.PANE), (40, 140 - tui.PANE)))
        watching.chosen = 1
        self.assertIn(('R', 'runs pane'), watching.current().free_keys())
        watching.take(watching.current(), ord('R'))
        # The run has the whole screen.
        self.assertFalse(watching.pane_on)
        self.assertEqual((watching.main.at, watching.main.size), ((0, 0), (40, 140)))
        self.assertIs(watching.current().stdscr, watching.main)
        self.assertIs(watching.summary.stdscr, watching.main)
        self.assertIn('press R to show it again', watching.current().flash)
        self.assertFalse(tui.layout(cache)['runs_pane'])
        # ← cannot go into it; a click is the run's; [ and ] still go to another run.
        watching.take(watching.current(), tui.curses.KEY_LEFT)
        self.assertEqual(watching.focus, 'main')
        self.assertEqual(watching.current().flash, 'The pane of runs is hidden: press R to show '
                                                   'it.')
        screen = SimpleNamespace(event=tui.Pointer(0, 1, 5, True))
        self.assertFalse(watching.pane_mouse(screen))
        watching.take(watching.current(), ord('['))
        self.assertEqual(watching.chosen, 0)
        # The next watch starts with it hidden, until R shows it again.
        watching = self.watch(self.review)
        self.assertFalse(watching.pane_on)
        self.assertEqual(watching.main.at, (0, 0))
        watching.take(watching.current(), ord('R'))
        self.assertTrue(watching.pane_on)
        self.assertEqual(watching.main.at, (0, tui.PANE))
        self.assertTrue(tui.layout(cache)['runs_pane'])

    def test_beside_the_pane_the_arrows_are_the_runs(self):
        # A reviewer found the arrows moved the pane of runs, not the pane of the run they
        # had chosen with tab: their terminal sent the arrows as ESC [ A, which came as
        # escape, [ (the run before) and A. Beside the pane, the arrows are the run's.
        other = self.other()
        watching = self.watch(self.review, other)
        watching.chosen, watching.focus = 2, 'main'
        screen = watching.current()
        screen.mouse_on, scrolled = False, []
        screen.scroll_pane = scrolled.append
        handled = []
        handle = screen.handle
        screen.handle = lambda key: handled.append(key) or handle(key)
        screen.stdscr = Keys([27, *b'[B', 27, *b'[A', 27, *b'OB'])
        with mock.patch.object(tui.curses, 'ungetch',
                               side_effect=lambda c: screen.stdscr.codes.insert(0, c)):
            for _ in range(3):
                watching.take(screen, screen.key())
        curses = tui.curses
        self.assertEqual(handled, [curses.KEY_DOWN, curses.KEY_UP, curses.KEY_DOWN])
        self.assertEqual((watching.chosen, watching.focus), (2, 'main'))
        self.assertEqual(screen.model.selected, 1)
        # Tab, in the run, chooses its lower pane, which the arrows then scroll.
        for key in (9, curses.KEY_DOWN, curses.KEY_UP):
            watching.take(screen, key)
        self.assertEqual((screen.focus, scrolled, watching.chosen), ('pane', [1, -1], 2))
        # From the pane of runs, tab gives the keys to the run.
        watching.focus = 'pane'
        watching.take(screen, curses.KEY_UP)
        self.assertEqual((watching.chosen, watching.focus), (1, 'pane'))
        watching.take(screen, 9)
        self.assertEqual(watching.focus, 'main')
        screen = watching.current()
        screen.scroll_pane = scrolled.append
        screen.focus = 'pane'
        watching.take(screen, curses.KEY_DOWN)
        self.assertEqual((watching.chosen, scrolled[-1]), (1, 1))


class TestFinishingSeveralRuns(Reviewing):
    """W in a review of several runs, a QA batch's: the runs of its QA tracker finished
    together, after a first pane that names them, each update posted once with the jobs
    of every run; and W in a review of one run, and in the watchers' watch, as before."""

    extra = {'7': ('valgrind error: Leak_DefinitelyLost malloc',
                   {'teuthology.log': ['valgrind found leaks']})}
    # A rerun of the batch, later, whose jobs fail as the first run's jobs of the same
    # archives do, but for the valgrind job, which passed; and a run the reviewer ignores.
    RERUN = RUN.replace('23:32:34', '23:59:00')
    IGNORED = RUN.replace('23:32:34', '23:45:00')

    def another(self, run, jobs, out):
        """The review of another run of the batch, triaged, as watch has it: jobs is {its
        job's id: the id of the first run's job whose archive it has}."""
        files = {jid: FakeFiles(ARCHIVES[src]) for jid, src in jobs.items()}
        found = [replace(job(jid), run=run) for jid in files]
        triage = self.session.triage
        results = [triage.run(j, files[j.id]) for j in found]
        judge_unplaced(triage, results, files, None)
        session = SimpleNamespace(run=run, jobs=found, out=os.path.join(self.root, out),
                                  header=list(self.session.header), known={}, triage=triage,
                                  results=results, files=files, triaged=True)
        review = Review(session, self.judge, self.analyst, args=self.review.args,
                        stdout=io.StringIO())
        review.read_issue = lambda number: {}
        return review

    def watch(self, *reviews, review=True):
        """watch's screen of the runs of reviews, each added as watch adds it, without
        curses: a review of them (watch --review), or else the watchers' watch."""
        self.session.triaged = True
        cache = self.review.args.cache
        by_run = {each.session.run: each for each in reviews}
        state = dict(watch.kept(cache), given=list(by_run), review=review)
        with mock.patch.object(tui.curses, 'curs_set'), \
                mock.patch.object(tui.curses, 'has_colors', return_value=False), \
                mock.patch.object(tui.Screen, 'set_mouse'), mock.patch.object(tui.Screen, 'start'):
            watching = tui.Watching(Window(), state, lambda run: (by_run[run], None), None,
                                    cache, 'main')
            watching.place()
            watching.summary = tui.Summary(watching.main, tui.SummaryModel(watching), watching)
            for run in watching.runs:
                watching.add(run)
        watching.summary.linking = False
        return watching

    def batch(self, ignored=True, review=True):
        """watch's screen of the run, its rerun and, with ignored, a run the reviewer
        ignored, all of QA tracker 82144 and done, with the tracker and GitHub faked."""
        self.run_with_a_qa_tracker()
        self.rerun = self.another(self.RERUN, {'11': '1', '12': '2', '13': '3'}, 'out2')
        reviews = [self.review, self.rerun]
        if ignored:
            self.ignored = self.another(self.IGNORED, {'21': '1', '22': '2', '23': '3'}, 'out3')
            self.ignored.ignore()
            reviews.append(self.ignored)
        watching = self.watch(*reviews, review=review)
        self.reviews = reviews
        self.agree_every()
        # The tracker and GitHub: what each is given is kept, whichever review gives it.
        self.commented, self.pr_comments, self.changed = [], [], []
        for each in reviews:
            each.tracker_key = lambda: 'key'
            each.read_issue = lambda number: {'author': {'id': 10897, 'name': 'A Builder'}}
            each.comment_issue = lambda key, number, notes: self.commented.append(
                (number, notes)) or f'https://tracker.ceph.com/issues/{number}'
            each.comment_pr = lambda number, body: self.pr_comments.append(
                (number, body)) or f'https://github.com/ceph/ceph/pull/{number}#issuecomment-1'
            each.update_issue = lambda key, number, **change: self.changed.append(
                (number, change)) or f'https://tracker.ceph.com/issues/{number}'
        self.watching = watching
        self.asked, self.shown, self.started, self.copied, self.opened = [], [], [], [], []
        return watching

    def agree_every(self):
        """Agree with every group of every run, as it is now."""
        for each in self.reviews:
            for _, (_, rs) in each.numbered():
                each.agree(rs)

    @staticmethod
    def post_all(title, options):
        """The person's answers that finish the runs, posting every update: the first
        option of every box, but a new tracker issue for each new failure."""
        if title.startswith('New failure'):
            return next(i for i, o in enumerate(options) if o.startswith('Open a new tracker'))
        return 0

    def press_w(self, run, answer=None):
        """W, as a terminal sends it, in run's screen, or on the summary if run is None,
        with what the person answers each box scripted by answer(title, options): what
        they are asked and shown, what is started in the background (done at once), what
        is copied, and the pages opened, are kept. The screen W was pressed in."""
        watching, answer = self.watching, answer or self.post_all

        def background(screen):
            def start(title, line, kind='judge', **k):
                out = io.StringIO()
                screen.model.review.in_background(line, out)
                self.started.append((line, kind, out.getvalue()))
            return start
        for screen in [watching.summary, *watching.screens.values()]:
            screen.draw = lambda *a, **k: None
            screen.choose = lambda title, options, chosen=0, body=(), **k: self.asked.append(
                (title, list(options), list(body))) or answer(title, options)
            screen.pager = lambda title, lines: self.shown.append((title, list(lines)))
            screen.ask = lambda *a, **k: ''
            screen.background = background(screen)
        watching.chosen = watching.runs.index(run) + 1 if run else 0
        watching.focus = 'main'
        screen = watching.current()
        with mock.patch.object(setup, '_gh_user', return_value='someone'), \
                mock.patch.object(tui, 'copy', lambda text: self.copied.append(text) or 'a test'), \
                mock.patch.object(setup, 'open_page', lambda url: self.opened.append(url) or True):
            watching.take(screen, ord('W'))
        return screen

    def everything(self):
        """All the text the finish posted, copied, opened and showed."""
        return '\n'.join([*(text for _, text in self.commented),
                          *(text for _, text in self.pr_comments),
                          *(str(change) for _, change in self.changed), *self.copied,
                          *self.opened, *(line for _, lines in self.shown for line in lines)])

    def test_w_first_names_the_runs_it_finishes_together(self):
        watching = self.batch()
        rerun, ignored, first = map(watching.name, (self.RERUN, self.IGNORED, RUN))
        # Going back does nothing.
        screen = self.press_w(RUN, lambda title, options: options.index('Go back, to change '
                                                                         'them'))
        [(title, options, body)] = self.asked
        self.assertEqual(title, 'Done with the runs of QA tracker 82144: finish them together?')
        self.assertEqual(options, ['Finish these 2 runs together', 'Go back, to change them'])
        at = body.index('To finish together, 2 runs:')
        self.assertEqual(body[at + 1:at + 3], [f'  {rerun}', f'  {first}'])
        at = body.index('Left out, as ignored, 1 run: none of its jobs are posted')
        self.assertEqual(body[at + 1], f'  {ignored}')
        self.assertIn('X on a run, in the pane of runs or in the run\'s own screen, ignores it',
                      body[-1])
        self.assertIn('Nothing was done.', screen.flash)
        self.assertEqual((self.started, self.commented, self.pr_comments, self.changed),
                         ([], [], [], []))
        # X on the rerun, in the pane of runs, ignores it: W then finishes the first run,
        # and leaves both others out.
        watching.focus, watching.chosen = 'pane', watching.runs.index(self.RERUN) + 1
        watching.take(watching.current(), ord('X'))
        self.assertTrue(self.rerun.ignored())
        self.press_w(RUN, lambda title, options: 1)
        _, options, body = self.asked[-1]
        self.assertEqual(options[0], 'Finish this run')
        self.assertEqual(body[body.index('To finish together, 1 run:') + 1], f'  {first}')
        at = body.index('Left out, as ignored, 2 runs: none of their jobs are posted')
        self.assertEqual(body[at + 1:at + 3], [f'  {rerun}', f'  {ignored}'])
        # On the summary, with the runs of one QA tracker, W does the same, in the newest
        # run counted.
        self.rerun.ignore(False)
        self.press_w(None, lambda title, options: 1)
        self.assertEqual(self.asked[-1][0], 'Done with the runs of QA tracker 82144: finish '
                                            'them together?')
        self.assertEqual(watching.current_run(), self.RERUN)

    def test_w_waits_until_every_run_of_the_qa_tracker_is_done(self):
        watching = self.batch()
        rerun = watching.name(self.RERUN)
        [(number, (_, rs))] = [g for g in self.rerun.numbered() if g[1][0] == 'other']
        self.rerun.agree(rs, False)
        said = (f'Not yet: W finishes the runs of QA tracker 82144 together once every one that '
                f'is not ignored is done; left: {rerun}, 1 group not agreed with yet.')
        self.assertEqual(self.press_w(RUN).flash, said)
        # In the run that is not done, its group not agreed with is chosen.
        screen = self.press_w(self.RERUN)
        self.assertEqual(screen.flash, said + f' Here, group {number}, chosen, is the first not '
                                              'agreed with: space ticks it.')
        self.assertEqual(screen.chosen(), number)
        self.assertEqual(self.press_w(None).flash, said)
        self.assertEqual(watching.current_run(), None)
        self.assertEqual((self.asked, self.started), ([], []))
        # Done, it goes on; and so it does once the run is ignored.
        self.rerun.agree(rs)
        self.press_w(RUN, lambda title, options: 1)
        self.assertEqual(self.asked[-1][0], 'Done with the runs of QA tracker 82144: finish '
                                            'them together?')
        self.rerun.agree(rs, False)
        self.rerun.ignore()
        self.press_w(RUN, lambda title, options: 1)
        self.assertEqual(len(self.asked), 2)

    def test_a_failure_of_two_runs_is_one_new_tracker_issue(self):
        self.batch()
        self.press_w(RUN)
        # The failure of jobs 3 and 13, of both runs, is one; the valgrind leak of job 7
        # is told of too, though its job passed in the rerun.
        boxes = [(title, body) for title, _, body in self.asked
                 if title.startswith('New failure')]
        self.assertEqual([title for title, _ in boxes],
                         ['New failure 1 of 2: update the records',
                          'New failure 2 of 2: update the records'])
        rerun, first = map(self.watching.name, (self.RERUN, RUN))
        self.assertEqual(boxes[1][1][1], f'2 jobs of 2 runs: {first} (3); {rerun} (13)')
        issues = [lines for title, lines in self.shown
                  if title == 'A new issue for the failure of the runs']
        self.assertEqual(len(issues), 2)
        self.assertEqual(len(self.opened), 2)
        valgrind, both = issues
        self.assertIn(f'Seen in 1 job of {RUN}:', valgrind)
        self.assertIn(f'* https://pulpito.ceph.com/{RUN}/7/', valgrind)
        at = both.index('Seen in 2 jobs of 2 runs:')
        self.assertEqual(both[at + 1:at + 3], [f'* https://pulpito.ceph.com/{RUN}/3/',
                                               f'* https://pulpito.ceph.com/{self.RERUN}/13/'])
        # The form opened is kept for each run's jobs, as a run's own is.
        self.assertEqual(self.review.state.answers['3'][-1]['kind'], 'opened')
        self.assertEqual(self.rerun.state.answers['13'][-1]['kind'], 'opened')
        # Nothing of the ignored run's.
        self.assertNotIn(self.IGNORED, self.everything())
        self.assertNotIn('/23/', self.everything())

    def test_one_comment_on_each_known_issue_with_every_runs_jobs(self):
        self.batch()
        self.press_w(RUN)
        self.assertEqual(self.commented, [('100', f'/a/{RUN}/1\n/a/{RUN}/2\n'
                                                  f'/a/{self.RERUN}/11\n/a/{self.RERUN}/12')])
        self.assertIn(('finish sightings post', 'post'), [s[:2] for s in self.started])
        # Kept as posted for each run, as a run's own comment is: no W posts it again.
        self.assertTrue(self.review.sightings()[0][4])
        self.assertTrue(self.rerun.sightings()[0][4])
        self.assertFalse(self.ignored.sightings()[0][4])

    def test_one_wiki_section_with_every_runs_jobs(self):
        self.batch()
        # Record 100 was learned from the jobs of the two runs: the runs found it, as a
        # run alone finds one learned from its jobs.
        [problem] = {id(r.problem): r.problem for r in self.review.results if r.problem}.values()
        problem.examples[:] = [f'{RUN}/2', f'{self.RERUN}/12']
        self.press_w(RUN)
        look = ("Still to look into:\n# ['3', '13'] - new, unmatched - workunit/unexplained: the "
                'log shows no TEST_ function, gtest or traced command that failed; the last lines '
                'the workunit wrote are shown\n')
        self.assertEqual(self.copied[-1], 'h3. https://tracker.ceph.com/issues/82144\n\n'
                                          'New failures, unrelated:\n'
                                          "# ['1', '2', '11', '12'] - https://tracker.ceph.com/"
                                          'issues/100 - problem 100\n'
                                          "# ['7'] - no tracker yet - valgrind/Leak_DefinitelyLost: "
                                          'valgrind reported Leak_DefinitelyLost in malloc\n\n' +
                         look)
        self.assertIn("The wiki: the runs' section is copied, ready to paste in.",
                      self.shown[-1][1])
        # Seen in another run before: a known problem.
        problem.examples.append('another-run/9')
        self.press_w(RUN)
        self.assertEqual(self.copied[-1], 'h3. https://tracker.ceph.com/issues/82144\n\n'
                                          'New failures, unrelated:\n'
                                          "# ['7'] - no tracker yet - valgrind/Leak_DefinitelyLost: "
                                          'valgrind reported Leak_DefinitelyLost in malloc\n\n'
                                          'Failures, unrelated:\n'
                                          "# ['1', '2', '11', '12'] - https://tracker.ceph.com/"
                                          'issues/100 - problem 100\n\n' + look)

    def test_each_pr_is_approved_once_and_one_a_run_found_caused_is_left_out(self):
        triage = self.session.triage
        self.batch()
        triage.batch_prs = {'300', '301'}
        triage.branches = {'b': [('PR #300', 'c1', 'p1', ['src/a.cc']),
                                 ('PR #301', 'c2', 'p2', ['src/b.cc'])]}
        # An analysis found PR 301 caused job 3's failure, in the first run only.
        [three] = [r for r in self.review.results if r.job.id == '3']
        three.blamed.append(('PR #301', 'the analyst (fake)', 'it drops messages'))
        self.agree_every()
        self.press_w(RUN)
        approval = ('Rados approved: https://tracker.ceph.com/projects/rados/wiki/MAIN'
                    '#httpstrackercephcomissues82144')
        self.assertEqual([number for number, body in self.pr_comments if body == approval],
                         ['300'])
        # PR 301 hears of the failure it caused, with its job.
        [(number, text)] = [c for c in self.pr_comments if c[1] != approval]
        self.assertEqual(number, '301')
        self.assertTrue(text.startswith(
            'A QA run that tests this PR failed, and the failure looks like it was caused by '
            f'this PR: [{RUN}](https://pulpito.ceph.com/{RUN}/), 1 job ([3](https://pulpito'
            f'.ceph.com/{RUN}/3/)).'), text)
        [body] = [body for title, _, body in self.asked if title.startswith('Post the approval')]
        self.assertEqual(body[2:], ['#300  approve: its QA tracker lists it; merged into its '
                                    'branch, changing 1 file',
                                    '#301  leave out: an analysis found it caused a failure in '
                                    f'{self.watching.name(RUN)}, so it is left out'])
        # Kept as posted for each run.
        self.assertIn('pr 300', self.review.posted_for_run())
        self.assertIn('pr 300', self.rerun.posted_for_run())
        # Found later to cause the rerun's failure too, W tells PR 301 of the rerun's job
        # alone, and posts nothing else again.
        [thirteen] = [r for r in self.rerun.results if r.job.id == '13']
        thirteen.blamed.append(('PR #301', 'the analyst (fake)', 'it drops messages'))
        self.agree_every()
        before = len(self.pr_comments)
        self.press_w(RUN)
        [(number, text)] = self.pr_comments[before:]
        self.assertEqual(number, '301')
        self.assertIn(f'[{self.RERUN}](https://pulpito.ceph.com/{self.RERUN}/), 1 job ([13]', text)
        self.assertNotIn(f'{RUN}/3/', text)
        self.assertEqual(len(self.commented), 1)
        self.assertEqual(len(self.changed), 1)

    def test_the_qa_tracker_is_approved_once(self):
        self.batch()
        self.press_w(RUN)
        self.assertEqual(self.changed, [('82144', {
            'notes': 'Rados approved: https://tracker.ceph.com/projects/rados/wiki/MAIN'
                     '#httpstrackercephcomissues82144', 'status_id': 25,
            'assigned_to_id': 10897})])
        self.assertIn('The QA tracker: approved, and assigned to A Builder.', self.shown[-1][1])
        # Kept as approved for every run: W in the rerun does not approve it again, nor
        # would the rerun's W in a review of it alone.
        self.assertIn('qa', self.review.posted_for_run())
        self.assertIn('qa', self.rerun.posted_for_run())
        before = len(self.asked)
        self.press_w(self.RERUN)
        self.assertEqual(len(self.changed), 1)
        self.assertFalse(any('QA tracker, issue' in title for title, _, _ in self.asked[before:]))

    def test_an_ignored_runs_jobs_are_in_none_of_it(self):
        self.batch()
        self.press_w(RUN)
        self.assertTrue(self.commented and self.pr_comments and self.changed and self.copied)
        said = self.everything()
        self.assertIn(self.RERUN, said)
        self.assertNotIn(self.IGNORED, said)
        for jid in ('21', '22', '23'):
            self.assertNotIn(f"'{jid}'", said)
            self.assertNotIn(f'/{jid}', said)
        self.assertFalse(self.ignored.posted_for_run())

    def test_what_a_runs_own_w_posted_is_not_posted_again(self):
        self.batch()
        # The first run's own comment on issue 100, and its approval of PR 300, posted
        # before.
        self.run_command('sightings post')
        self.run_command('approvals post')
        self.assertEqual([number for number, _ in self.commented + self.pr_comments],
                         ['100', '300'])
        self.press_w(RUN)
        # The comment on 100 has the rerun's jobs alone, and PR 300 is not approved again.
        self.assertEqual(self.commented[1:], [('100', f'/a/{self.RERUN}/11\n'
                                                      f'/a/{self.RERUN}/12')])
        self.assertEqual(len(self.pr_comments), 1)
        # W again posts none of it again: none is left to post.
        self.press_w(self.RERUN)
        self.assertEqual((len(self.commented), len(self.pr_comments), len(self.changed)),
                         (2, 1, 1))
        # Nor would the rerun's W in a review of it alone post what the finish posted.
        self.rerun.batch, self.rerun.together = False, None
        self.assertTrue(all(f[4] for f in self.rerun.sightings()))
        self.assertIn('qa', self.rerun.posted_for_run())

    def test_w_in_one_run_and_in_the_watchers_watch_finishes_the_run_alone(self):
        # The watchers' watch of the runs: W in a run is a run's W, with no first pane.
        self.batch(ignored=False, review=False)
        self.press_w(RUN)
        titles = [title for title, _, _ in self.asked]
        self.assertTrue(titles[0].startswith('Done with the run, step 1 of '), titles)
        self.assertFalse(any(title.startswith('Done with the runs') for title in titles))
        self.assertNotIn('finish', ' '.join(line for line, _, _ in self.started))
        self.assertEqual(self.commented, [('100', f'/a/{RUN}/1\n/a/{RUN}/2')])
        # A review of one run: W wraps it up, as before.
        review = Review(self.session, self.judge, self.analyst, args=self.review.args,
                        stdout=io.StringIO())
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.offered, screen.queued, screen.flash, screen.kept, screen.bg = \
            tui.Model(review), set(), [], None, None, None
        screen.stdscr = mock.Mock(getmaxyx=lambda: (40, 120))
        screen.selecting = lambda key: False
        wrapped = []
        screen.wrap_up = lambda: wrapped.append(True)
        screen.handle(ord('W'))
        self.assertEqual((wrapped, screen.flash), ([True], None))


class TestOpen(unittest.TestCase):
    """qa_triage open: a file of a job's archive at a line, in the person's editor."""

    def setUp(self):
        self.cache = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.cache)
        self.files = FakeFiles({'teuthology.log': [f'line {n}' for n in range(1, 101)],
                                'remote/h1/log/ceph-osd.0.log': ['an osd line']})

    def open(self, where='teuthology.log', files=None, environ=None, **settings):
        from qa_triage import cli
        ran, err = [], io.StringIO()
        with mock.patch.object(cli, 'files_of', lambda args, job: files or self.files), \
                mock.patch.object(cli.subprocess, 'run',
                                  lambda argv: ran.append(argv) or SimpleNamespace(returncode=0)), \
                mock.patch.dict(os.environ, dict({'VISUAL': '', 'EDITOR': ''},
                                                 **(environ or {}))), \
                mock.patch('sys.stderr', err):
            code = cli.cmd_open(SimpleNamespace(job=f'{RUN}/1', where=where, cache=self.cache,
                                                settings=settings), [])
        return code, ran, err.getvalue()

    def test_here_in_vim_by_default_on_a_copy(self):
        code, ran, _ = self.open('teuthology.log:50')
        copy = os.path.join(self.cache, 'opened', RUN, '1', 'teuthology.log')
        self.assertEqual((code, ran), (0, [['vim', '+50', copy]]))
        with open(copy) as f:
            self.assertEqual(f.read().splitlines()[49], 'line 50')

    def test_the_editor_the_settings_or_the_environment_say(self):
        copy = os.path.join(self.cache, 'opened', RUN, '1', 'teuthology.log')
        self.assertEqual(self.open('teuthology.log:7', environ={'EDITOR': 'emacs -nw'})[1],
                         [['emacs', '-nw', '+7', copy]])
        self.assertEqual(self.open('teuthology.log:7', editor="lnav -c ':goto {line}' {file}")[1],
                         [['lnav', '-c', ':goto 7', copy]])
        # lnav counts lines from 0.
        self.assertEqual(self.open('teuthology.log:7', editor="lnav -c ':goto {line0}' {file}")[1],
                         [['lnav', '-c', ':goto 6', copy]])
        self.assertEqual(self.open()[1], [['vim', '+1', copy]])

    def test_on_the_archive_host_where_the_file_is(self):
        files = SshJobFiles(job(), 'trial200', '/a', ssh=['ssh', '-o', 'BatchMode=yes'])
        # The archive has gzipped the log since.
        files._files = {'teuthology.log.gz': 1000}
        code, ran, _ = self.open('teuthology.log:50', files=files)
        self.assertEqual(ran, [['ssh', '-o', 'BatchMode=yes', '-t', 'trial200',
                                f'${{VISUAL:-${{EDITOR:-vim}}}} +50 /a/{RUN}/1/teuthology.log.gz']])
        self.assertEqual(self.open('teuthology.log:50', files=files,
                                   editor='lnav {file}')[1][0][-1],
                         f'lnav /a/{RUN}/1/teuthology.log.gz')

    def test_a_file_not_in_the_archive(self):
        code, ran, err = self.open('remote/h2/log/ceph-osd.0.log:3')
        self.assertEqual((code, ran), (1, []))
        self.assertIn('not in the archive', err)


if __name__ == '__main__':
    unittest.main()


class TestPlain(unittest.TestCase):
    def test_failed_checks_in_plain_words(self):
        self.assertEqual(approve.plain('record 7 loses examples: r/1'), (
            "It removes r/1 from record 7's examples. The record must place those jobs; "
            'another lesson may have added them since this change was made.'))
        self.assertEqual(approve.plain(
            'r/2 (settled by qa_triage (bob+files)): new (explain -> prefilter -> explained); '
            'should be 7, or a record that lists it under also'),
            'With this change, r/2, which qa_triage (bob+files) settled as 7, would be new, '
            'placed in no record, not 7.')
        self.assertEqual(approve.plain(
            'r/1 (doubted): duplicate 100 (explain -> confirm), matched; should be no record'),
            'With this change, r/1, the job this change is about, would be placed in 100, not '
            'new.')
        self.assertEqual(approve.plain('0 of 3 quoted lines found'), '0 of 3 quoted lines found')


class TestMergeRecord(unittest.TestCase):
    BASE = 'id: "1"\ntitle: t\nexamples:\n  - a/1\nnotes: |\n  one\n  two\n'

    def test_each_sides_jobs_are_kept(self):
        now = self.BASE.replace('  - a/1\n', '  - a/1\n  - a/2\n')
        theirs = self.BASE.replace('  - a/1\n', '  - a/3\n') + 'confirm:\n- {file: x, pattern: y}\n'
        text, took = approve.merge_record(self.BASE, now, theirs)
        data = yaml.safe_load(text)
        # a/1, which the change dropped, stays dropped; a/2, which others added, is added.
        self.assertEqual(data['examples'], ['a/3', 'a/2'])
        self.assertEqual(data['confirm'], [{'file': 'x', 'pattern': 'y'}])
        self.assertEqual(data['notes'], 'one\ntwo\n')
        self.assertIn('notes: |', text)
        self.assertEqual(took, ['examples'])

    def test_what_only_others_changed_is_theirs(self):
        now = self.BASE.replace('title: t', 'title: better')
        theirs = self.BASE + 'also: ["2"]\n'
        data = yaml.safe_load(approve.merge_record(self.BASE, now, theirs)[0])
        self.assertEqual((data['title'], data['also']), ('better', ['2']))

    def test_unchanged_is_as_the_change_wrote_it(self):
        theirs = self.BASE + 'also: ["2"]\n'
        self.assertEqual(approve.merge_record(self.BASE, self.BASE, theirs), (theirs, []))

    def test_both_changed_clash(self):
        with self.assertRaises(approve.Clash) as e:
            approve.merge_record(self.BASE, self.BASE.replace('title: t', 'title: a'),
                                 self.BASE.replace('title: t', 'title: b'))
        self.assertEqual(e.exception.clashes,
                         ['another lesson changed it meanwhile too, with a different title'])
        with self.assertRaises(approve.Clash) as e:
            approve.merge_record(None, self.BASE, self.BASE.replace('title: t', 'title: b'))
        self.assertEqual(e.exception.clashes,
                         ['another lesson wrote it meanwhile too, with a different title'])
        with self.assertRaises(approve.Clash):
            approve.merge_record(self.BASE, None, self.BASE)
