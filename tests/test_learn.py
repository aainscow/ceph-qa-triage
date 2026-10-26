import copy
import glob
import json
import os
import tempfile
import unittest

import yaml

from fakes import RUN, FakeFiles, FakeJudge, job, record

from qa_triage import db, learn, report
from qa_triage.agents import JudgeError
from qa_triage.cli import judge_unplaced, retriage
from qa_triage.graph import Triage
from qa_triage.learn import Doubt
from qa_triage.tree import learned

OP_REPLY = "api_io_pp: Perf counter 'objecter.op_reply' has incorrect value after operate()."
LEAK = '<kind>Leak_DefinitelyLost</kind> in ceph-mon'
ARCHIVES = {
    '1': {'teuthology.log': [OP_REPLY, LEAK]},           # the doubted job
    '2': {'teuthology.log': [OP_REPLY]},                 # an example of record 100
    '3': {'teuthology.log': ['FAILED test'],
          'remote/h1/log/ceph-osd.0.log': ['unstable write on shard, bouncing to primary']},
    '5': {'teuthology.log': ['an OSD died'],                # triaged before, not settled
          'remote/h1/log/ceph-osd.0.log': ['unstable write on shard, bouncing to primary']},
}
WATCHDOG = 'The WatchDog barked due to Daemon ceph.osd.4 has failed'
ISSUE = {'subject': 'a problem', 'status': {'name': 'New'},
         'project': {'id': 9, 'name': 'RADOS'}}
BACKPORT = dict(ISSUE, id=201, tracker={'name': 'Backport'},
                relations=[{'issue_id': 200, 'issue_to_id': 201, 'relation_type': 'copied_to'}])


def text(rec):
    return yaml.safe_dump(rec, sort_keys=False)


class FakeAnalyst:
    """Gives scripted answers, and records each prompt with the session it was
    asked in."""

    name = 'fake'
    cumulative_cost = True
    program = None

    def __init__(self, answers, resumes=True):
        self.answers = list(answers)
        self.resumes = resumes
        self.prompts = []
        self.tags = []

    def ask(self, workdir, prompt, kind='verdict', session=None, tag=None):
        self.prompts.append((prompt, session))
        self.tags.append(tag)
        if tag and os.path.isdir(workdir):
            # As an agent leaves its output.
            open(os.path.join(workdir, f'{tag}.out'), 'w').close()
        return dict(copy.deepcopy(self.answers.pop(0)), judge=self.name, session='s1',
                    cost=0.5)


def answer(problem, changes=(), quotes=(('teuthology.log', LEAK),), assessment='wrong',
           **extra):
    return dict({'assessment': assessment, 'problem': problem, 'summary': 'a summary',
                 'explanation': 'an explanation',
                 'evidence': [{'file': f, 'text': t} for f, t in quotes],
                 'changes': [{'id': c['id'], 'yaml': text(c)} for c in changes]}, **extra)


UNSTABLE = 'unstable write on shard, bouncing to primary'
# A node that explains the jobs whose OSD log has UNSTABLE, and one that claims
# every job that reaches it.
NODE = '''from qa_triage.tree.core import done, node, unknown

EXAMPLES = {'%s/6': 'workunit/unexplained/unstable-write'}


@node('workunit/unexplained', 'Why did the workunit fail?')
def workunit_unexplained(ctx):
    found = ctx.search('remote/*/log/ceph-osd.*.log', 'unstable write', 'unstable write')
    if found:
        return done('unstable-write', 'an OSD bounced an unstable write', found[0],
                    key='unstable write')
    return unknown('not one it knows')
''' % RUN
SLOPPY = NODE.replace("    if found:\n", "    if True:\n").replace('found[0],\n', '\n')

BASE = record(examples=[f'{RUN}/2'])
EXCLUDING = record(examples=[f'{RUN}/2'],
                   exclude=[{'file': 'teuthology.log', 'pattern': 'Leak_DefinitelyLost'}])


class TestDoubt(unittest.TestCase):
    def setUp(self):
        # The tests give the same job ids different archives.
        learn._FINDINGS.clear()
        root = tempfile.mkdtemp(prefix='qa_triage-learn-')
        self.problems = os.path.join(root, 'problems')
        self.labels = os.path.join(root, 'labels')
        self.workdir = os.path.join(root, 'work')
        os.makedirs(self.problems)
        with open(os.path.join(self.problems, '100-op-reply.yaml'), 'w') as f:
            f.write(text(BASE))
        self.files = {jid: FakeFiles(files) for jid, files in ARCHIVES.items()}
        self.jobs = {jid: job(jid) for jid in ARCHIVES}
        self.jobs['5'] = job('5', reason=WATCHDOG)
        self.said = []

    def doubt(self, analyst, jid='1', replies=(), **kw):
        replies = iter(replies)
        return Doubt(self.jobs[jid], self.files[jid], self.problems, self.labels, analyst,
                     self.workdir, files_for=lambda j: self.files[j.id],
                     jobs_for=lambda run: self.jobs, tracker=lambda n: ISSUE,
                     by='tester', why='it leaked', ask=lambda prompt: next(replies),
                     say=self.said.append, **kw)

    def record_text(self):
        with open(os.path.join(self.problems, '100-op-reply.yaml')) as f:
            return f.read()

    def test_wrong_duplicate_gets_an_exclude(self):
        analyst = FakeAnalyst([answer(None, [EXCLUDING])])
        self.assertTrue(self.doubt(analyst).run())
        self.assertIn('Leak_DefinitelyLost', self.record_text())
        [(j, problem, who)] = learn.load_labels(self.labels)
        self.assertEqual((j.path, problem, who), (f'{RUN}/1', None, 'settled by tester'))
        with open(os.path.join(self.workdir, 'doubt.yaml')) as f:
            doubt = yaml.safe_load(f)
        self.assertEqual(doubt['result']['problem'], '100')
        self.assertTrue(os.path.exists(os.path.join(self.workdir, 'records',
                                                    '100-op-reply.yaml')))

    def test_the_source_is_linked(self):
        source = os.path.join(tempfile.mkdtemp(prefix='qa_triage-source-'), 'a' * 40)
        os.makedirs(source)
        analyst = FakeAnalyst([answer(None, [EXCLUDING])])
        self.assertTrue(self.doubt(analyst, source=lambda files, say: {'source': source}).run())
        self.assertEqual(os.readlink(os.path.join(self.workdir, 'source')), source)
        self.assertIn(f'- source/: the ceph source the job ran, at {"a" * 40}',
                      analyst.prompts[0][0])
        # Without a checkout there is no link, and the prompt does not mention one.
        analyst = FakeAnalyst([answer(None, [EXCLUDING])])
        self.doubt(analyst).run()
        self.assertFalse(os.path.lexists(os.path.join(self.workdir, 'source')))
        self.assertNotIn('source/', analyst.prompts[0][0])

    def test_a_change_that_breaks_an_example_is_sent_back(self):
        strict = record(pattern='Leak_DefinitelyLost', examples=[f'{RUN}/2'])
        analyst = FakeAnalyst([answer('100', [strict], assessment='right'),
                               answer(None, [EXCLUDING])])
        doubt = self.doubt(analyst)
        self.assertTrue(doubt.run())
        prompt, session = analyst.prompts[1]
        self.assertIn('did not pass', prompt)
        self.assertIn(f'FAIL  {RUN}/2 (example of 100): new', prompt)
        self.assertEqual(session, 's1')
        self.assertIn('exclude', self.record_text())
        self.assertEqual(doubt.cost(), 0.5)

    def test_more_of_the_archive_and_a_new_record(self):
        new = record(id='200', pattern='bouncing to primary', examples=[f'{RUN}/3'])
        new['confirm'][0]['file'] = 'remote/*/log/ceph-osd.*.log'
        analyst = FakeAnalyst([
            answer(None, quotes=(), assessment='need-more',
                   requests=[{'file': 'remote/*/log/ceph-osd.*.log', 'pattern': 'bouncing'}]),
            answer('200', [new], quotes=(('requested/1-1.txt', 'bouncing to primary'),))])
        self.assertTrue(self.doubt(analyst, jid='3').run())
        self.assertIn('requested/1-1.txt', analyst.prompts[1][0])
        self.assertTrue(os.path.exists(os.path.join(self.problems,
                                                    '200-problem-200.yaml')))
        self.assertIn('ok    tracker 200: a problem (New)', '\n'.join(self.said))

    def test_a_change_must_not_claim_jobs_that_failed_differently(self):
        loose = record(id='200', reason='.', pattern='bouncing to primary',
                       examples=[f'{RUN}/3'])
        loose['confirm'][0]['file'] = 'remote/*/log/ceph-osd.*.log'
        narrow = dict(loose, match={'reason': 'rados/test\\.sh'})
        quotes = (('teuthology.log', 'FAILED test'),)
        analyst = FakeAnalyst([answer('200', [loose], quotes=quotes),
                               answer('200', [narrow], quotes=quotes)])
        self.assertTrue(self.doubt(analyst, jid='3', corpus=[self.jobs['5']]).run())
        self.assertIn(f'FAIL  {RUN}/5 (not settled): no record -> 200, but it failed '
                      f'differently: "{WATCHDOG}"', analyst.prompts[1][0])
        self.assertIn('0 of the 1 jobs triaged before change result', '\n'.join(self.said))

    def test_a_record_in_the_tree_must_not_take_away_certainty(self):
        # 7 is explained conclusively, and no record fits it: new, for sure.
        self.jobs['7'] = job('7', reason='valgrind error: Leak_DefinitelyLost malloc')
        self.files['7'] = FakeFiles({'teuthology.log': ['valgrind found leaks']})
        broad = record(id='200', reason='.', pattern='bouncing to primary', tree='valgrind')
        broad.pop('match')
        analyst = FakeAnalyst([answer(None, [EXCLUDING, broad]), answer(None, [EXCLUDING])])
        self.assertTrue(self.doubt(analyst, corpus=[self.jobs['7']]).run())
        self.assertIn(f'FAIL  {RUN}/7 (not settled): sure -> unsure new (valgrind/'
                      'Leak_DefinitelyLost): it is no longer sure, because 200 nearly fit it',
                      analyst.prompts[1][0])

    def test_a_change_may_give_back_certainty_a_record_took(self):
        self.jobs['7'] = job('7', reason='valgrind error: Leak_DefinitelyLost malloc')
        self.files['7'] = FakeFiles({'teuthology.log': ['valgrind found leaks']})
        broad = record(id='200', pattern='bouncing to primary', tree='valgrind')
        broad.pop('match')
        with open(os.path.join(self.problems, '200-broad.yaml'), 'w') as f:
            f.write(text(broad))
        narrow = dict(broad, facts={'kind': 'Leak_StillReachable'})
        analyst = FakeAnalyst([answer(None, [EXCLUDING, narrow])])
        self.assertTrue(self.doubt(analyst, corpus=[self.jobs['7']]).run())
        self.assertIn(f'ok    {RUN}/7 (not settled): unsure -> sure new (valgrind/'
                      'Leak_DefinitelyLost), since a changed record no longer nearly fits it',
                      '\n'.join(self.said))

    def test_a_change_must_not_give_a_known_answer_another_wrong_one(self):
        loose = record(id='200', reason='.', pattern='bouncing to primary',
                       examples=[f'{RUN}/3'])
        loose['confirm'][0]['file'] = 'remote/*/log/ceph-osd.*.log'
        narrow = dict(loose, confirm=loose['confirm'] + [{'file': 'teuthology.log',
                                                          'pattern': 'FAILED test'}])
        quotes = (('teuthology.log', 'FAILED test'),)
        analyst = FakeAnalyst([answer('200', [loose], quotes=quotes),
                               answer('200', [narrow], quotes=quotes)])
        # 5 fails the way 3 does, so no other check stops the loose record; but its
        # answer is known.
        self.jobs['5'] = job('5')
        doubt = self.doubt(analyst, jid='3', known=[(self.jobs['5'], '300')])
        self.assertTrue(doubt.run())
        self.assertIn(f'FAIL  {RUN}/5 (known: 300): no record -> 200', analyst.prompts[1][0])

    def test_a_new_record_needs_its_trackers_fix(self):
        issue = dict(ISSUE, custom_fields=[{'name': 'Fixed In', 'value': 'v21.3.0-1-gabcdef1'},
                                           {'name': 'Pull request ID', 'value': '7'}])
        new = record(id='200', pattern='bouncing to primary', examples=[f'{RUN}/3'])
        new['confirm'][0]['file'] = 'remote/*/log/ceph-osd.*.log'
        fixed = dict(new, fixes=[{'pr': 'https://github.com/ceph/ceph/pull/7',
                                  'fixed_in': 'v21.3.0-1-gabcdef1'}])
        quotes = (('teuthology.log', 'FAILED test'),)
        analyst = FakeAnalyst([answer('200', [new], quotes=quotes),
                               answer('200', [fixed], quotes=quotes)])
        doubt = self.doubt(analyst, jid='3')
        doubt.tracker = lambda n: issue
        self.assertTrue(doubt.run())
        self.assertIn('it was fixed in v21.3.0-1-gabcdef1 (PR 7)', analyst.prompts[1][0])

    def test_interactive(self):
        analyst = FakeAnalyst([answer(None, [EXCLUDING], quotes=(('teuthology.log', 'nope'),)),
                               answer(None, [EXCLUDING])])
        doubt = self.doubt(analyst, replies=['a', 'that quote is not in the log', 'a'],
                           interactive=True)
        self.assertTrue(doubt.run())
        self.assertIn('cannot be accepted', '\n'.join(self.said))
        self.assertIn('tester replies', analyst.prompts[1][0])
        self.assertIn('that quote is not in the log', analyst.prompts[1][0])

    def test_disagreeing_with_the_doubter_needs_a_person(self):
        analyst = FakeAnalyst([answer(None, [EXCLUDING])])
        self.assertFalse(self.doubt(analyst, expected='100').run())
        self.assertNotIn('exclude', self.record_text())
        self.assertEqual(learn.load_labels(self.labels), [])

    def test_gives_up_after_the_revisions(self):
        bad = answer(None, [EXCLUDING], quotes=(('teuthology.log', 'not there'),))
        analyst = FakeAnalyst([bad] * (learn.ROUNDS + 1))
        self.assertFalse(self.doubt(analyst).run())
        self.assertEqual(len(analyst.prompts), learn.ROUNDS + 1)
        self.assertNotIn('exclude', self.record_text())

    def test_an_analyst_that_stops_without_answering_is_asked_once_more(self):
        class Stops(FakeAnalyst):
            def ask(self, workdir, prompt, kind='verdict', session=None, tag=None):
                if not self.prompts:
                    self.prompts.append((prompt, session))
                    raise JudgeError('fake gave no answer', session='s1', cost=2.0)
                return super().ask(workdir, prompt, kind, session, tag)

        analyst = Stops([answer(None, [EXCLUDING])])
        self.assertTrue(self.doubt(analyst).run())
        self.assertEqual(analyst.prompts[1], (learn.ANSWER_NOW, 's1'))
        # Once only.
        analyst = Stops([])
        analyst.ask = lambda *a, **kw: (_ for _ in ()).throw(
            JudgeError('fake gave no answer', session='s1'))
        with self.assertRaisesRegex(JudgeError, 'no answer'):
            self.doubt(analyst).run()

    def test_a_lesson_has_a_budget(self):
        strict = record(pattern='Leak_DefinitelyLost', examples=[f'{RUN}/2'])
        analyst = FakeAnalyst([answer('100', [strict], assessment='right'),
                               answer(None, [EXCLUDING])])
        with self.assertRaisesRegex(JudgeError, 'cost 0.50, which is over the budget of 0.4'):
            self.doubt(analyst, budget=0.4).run()
        self.assertEqual(len(analyst.prompts), 1)

    def test_conversation_repeated_without_sessions(self):
        analyst = FakeAnalyst([answer('100', assessment='right', quotes=(('x', 'y'),)),
                               answer(None, [EXCLUDING])], resumes=False)
        self.assertTrue(self.doubt(analyst).run())
        self.assertIn('You are reviewing', analyst.prompts[1][0])

    def test_searching_the_tracker(self):
        new = record(id='200', pattern='bouncing to primary', examples=[f'{RUN}/3'])
        new['confirm'][0]['file'] = 'remote/*/log/ceph-osd.*.log'
        quotes = (('teuthology.log', 'FAILED test'),)
        analyst = FakeAnalyst([
            answer(None, quotes=(), assessment='need-more',
                   requests=[{'search': 'bouncing primary'}, {'tracker': '201'}]),
            answer('201', [dict(new, id='201')], quotes=quotes),
            answer('200', [new], quotes=quotes)])
        doubt = self.doubt(analyst, jid='3')
        doubt.search = lambda words: [('201', 'Backport #201 (New): squid: a problem')]
        doubt.tracker = lambda n: BACKPORT if n == '201' else ISSUE
        self.assertTrue(doubt.run())
        with open(os.path.join(self.workdir, 'requested', '1-1.txt')) as f:
            self.assertEqual(f.read(), '#201 Backport #201 (New): squid: a problem\n')
        with open(os.path.join(self.workdir, 'requested', '1-2.txt')) as f:
            self.assertIn('copied from #200', f.read())
        self.assertIn('it is a backport; give the record the number of the issue it names '
                      '(#200)', analyst.prompts[2][0])

    def test_a_run_learns(self):
        triage = Triage(db.load(self.problems), workdir=os.path.join(self.workdir, 'judge'))
        files = {'3': self.files['3']}
        results = [triage.run(self.jobs['3'], files['3'])]
        # The analyst looks only at what the judge was unsure of.
        sure = FakeJudge({'verdict': 'new', 'summary': 'an unstable write'}, 'cheap')
        judge_unplaced(triage, results, files, sure)
        # The judge was sure, but the tree needed it: a lesson for the tree.
        [(_, _, why, _)] = learn.lessons(results)
        self.assertIn('add a learned node at "workunit/unexplained"', why)
        results = [triage.run(self.jobs['3'], files['3'])]
        judge = FakeJudge({'verdict': 'unsure', 'summary': 'an unstable write'}, 'cheap')
        judge_unplaced(triage, results, files, judge)
        new = record(id='200', pattern='bouncing to primary', examples=[f'{RUN}/3'])
        new['confirm'][0]['file'] = 'remote/*/log/ceph-osd.*.log'
        analyst = FakeAnalyst([answer('200', [new], quotes=(('teuthology.log', 'FAILED test'),))])
        [line] = learn.learn_from_run(results, lambda j: self.files[j.id],
                                      lambda run: self.jobs, self.problems, self.labels,
                                      analyst, self.workdir, lambda n: ISSUE, None, [], 5,
                                      say=self.said.append)
        self.assertIn('3: learned 200, wrote problems/200-problem-200.yaml', line)
        with open(os.path.join(self.workdir, '3', 'doubt.yaml')) as f:
            self.assertIn('the judge (cheap) said unsure', f.read())
        triage.problems = db.load(self.problems)
        [r] = retriage(triage, results, files, judge)
        self.assertEqual((r.verdict, r.problem.id), ('duplicate', '200'))
        self.assertEqual(len(judge.calls), 1)

    def test_a_run_teaches_the_tree(self):
        self.addCleanup(lambda: [learned._unregister(f) for f in list(learned.FILES.values())])
        nodes = os.path.join(os.path.dirname(self.problems), 'nodes')
        self.files['6'] = FakeFiles({'teuthology.log': ['FAILED test'],
                                     'remote/h1/log/ceph-osd.0.log': [UNSTABLE]})
        self.files['7'] = FakeFiles({'teuthology.log': ['FAILED test']})
        for jid, script in (('6', 'other'), ('7', 'third')):
            self.jobs[jid] = job(jid, reason=f'Command failed (workunit test rados/{script}.sh) '
                                             'on trial1 with status 1')
        triage = Triage(db.load(self.problems), workdir=os.path.join(self.workdir, 'judge'))
        files = {'6': self.files['6']}
        results = [triage.run(self.jobs['6'], files['6'])]
        judge = FakeJudge({'verdict': 'new', 'summary': 'an unstable write'}, 'cheap')
        judge_unplaced(triage, results, files, judge)
        self.assertTrue(results[0].sure)
        quotes = (('teuthology.log', 'FAILED test'),)
        analyst = FakeAnalyst([
            answer(None, quotes=quotes, assessment='right',
                   nodes=[{'file': 'workunit-unexplained.py', 'code': SLOPPY}]),
            answer(None, quotes=quotes, assessment='right',
                   nodes=[{'file': 'nodes/workunit-unexplained.py', 'code': NODE}])])
        [line] = learn.learn_from_run(results, lambda j: self.files[j.id],
                                      lambda run: self.jobs, self.problems, self.labels,
                                      analyst, self.workdir, lambda n: ISSUE, None,
                                      [self.jobs['6'], self.jobs['7']], 5,
                                      say=self.said.append, nodes_dir=nodes,
                                      history=learn.history_of(results))
        self.assertIn('6: learned a new problem, wrote nodes/workunit-unexplained.py', line)
        self.assertTrue(os.path.exists(os.path.join(self.workdir, '6', 'tree', 'core.py')))
        # The node that claimed a job that failed differently was sent back.
        self.assertIn(f'FAIL  {RUN}/7 (not settled): unsure -> sure new', analyst.prompts[1][0])
        self.assertIn('but it failed differently', analyst.prompts[1][0])
        self.assertTrue(os.path.exists(os.path.join(nodes, 'workunit-unexplained.py')))
        # From now on, the tree decides jobs like it without the judge.
        [r] = retriage(triage, results, files, judge)
        self.assertEqual((r.verdict, r.sure, r.finding.where),
                         ('new', True, 'workunit/unexplained/unstable-write'))
        self.assertEqual(len(judge.calls), 1)

    def test_a_lesson_is_paid_for_once(self):
        results = [Triage(db.load(self.problems)).run(self.jobs['3'], self.files['3'])]
        results[0].agent, results[0].group = {'judge': 'cheap', 'verdict': 'new'}, '3'

        class Stops(FakeAnalyst):
            """Stops without answering when it has no answers left. Its costs are
            the session's so far, as some agents report them."""

            def ask(self, workdir, prompt, kind='verdict', session=None, tag=None):
                if not self.answers:
                    self.prompts.append((prompt, session))
                    raise JudgeError('fake gave no answer', session='s1', cost=3.0)
                return dict(super().ask(workdir, prompt, kind, session, tag), cost=3.5)

        def learn_(analyst, out):
            return learn.learn_from_run(
                results, lambda j: self.files[j.id], lambda run: self.jobs, self.problems,
                self.labels, analyst, os.path.join(self.workdir, out, 'learn'),
                lambda n: ISSUE, None, [], 5, say=self.said.append,
                earlier=glob.glob(os.path.join(self.workdir, '*', 'learn', '*', '')))

        # The analyst stops without answering, even when asked for its answer.
        analyst = Stops([])
        [line] = learn_(analyst, 'run1')
        self.assertIn('not settled', line)
        self.assertEqual([p for p, _ in analyst.prompts][1:], [learn.ANSWER_NOW])
        with open(os.path.join(self.workdir, 'run1', 'learn', '3', 'lesson.json')) as f:
            lesson = json.load(f)
        self.assertEqual((lesson['outcome'], lesson['session'], lesson['cost']),
                         ('no-answer', 's1', 3.0))
        # A later run does not start it again: it resumes the session, once.
        analyst = Stops([answer(None, quotes=(('teuthology.log', 'FAILED test'),),
                                assessment='right')])
        [line] = learn_(analyst, 'run2')
        self.assertEqual(analyst.prompts, [(learn.ANSWER_NOW, 's1')])
        self.assertIn('no record should place it', line)
        self.assertIn('cost 0.50', line)
        # And then leaves it to a person.
        analyst = Stops([])
        [line] = learn_(analyst, 'run3')
        self.assertEqual(analyst.prompts, [])
        self.assertIn('3: taught before, for 0.50: there was nothing to learn: a summary', line)
        self.assertIn('Left for a person', line)
        # A lesson that expects another answer, such as a reviewer's, is another lesson.
        new = record(id='200', pattern='bouncing to primary', examples=[f'{RUN}/3'])
        new['confirm'][0]['file'] = 'remote/*/log/ceph-osd.*.log'
        analyst = Stops([answer('200', [new], quotes=(('teuthology.log', 'FAILED test'),))])
        [line] = learn.learn_from_run(
            results, lambda j: self.files[j.id], lambda run: self.jobs, self.problems,
            self.labels, analyst, os.path.join(self.workdir, 'run4', 'learn'),
            lambda n: ISSUE, None, [], 5, say=self.said.append, known={'3': '200'},
            earlier=glob.glob(os.path.join(self.workdir, '*', 'learn', '*', '')))
        self.assertIn('3: learned 200', line)

    def test_a_lesson_stopped_before_it_was_written(self):
        class Reports(FakeAnalyst):
            def session(self, output):
                return output['stats']['task_id']

            def cost(self, output):
                return output['stats']['session_costs']

        directory = os.path.join(self.workdir, 'learn', '3')
        os.makedirs(directory)
        for name, text in (('doubt.yaml', f'job: {RUN}/3\n'),
                           ('analysis.md', f'# Doubt about {RUN}/3\n\n'),
                           ('doubt-1.out', '{"type": "error"}\n{"type": "result", "stats": '
                                           '{"task_id": "t1", "session_costs": 7.5}}\n')):
            with open(os.path.join(directory, name), 'w') as f:
                f.write(text)
        lesson = learn.lesson_of(directory, Reports([]))
        self.assertEqual((lesson['job'], lesson['outcome'], lesson['session'], lesson['cost']),
                         (f'{RUN}/3', 'no-answer', 't1', 7.5))
        self.assertIsNone(learn.lesson_of(self.workdir, Reports([])))

    def test_the_analyst_gets_the_log_of_the_daemon_that_logged_the_error(self):
        error = 'Error -2 reading object 33:40961bb0:ns::myobject:head'
        self.jobs['8'] = job('8', reason=f'"2026-10-12T20:56:49.022882+0000 osd.4 (osd.4) 3 : '
                                         f'cluster [ERR] {error}" in cluster log')
        osd = [f'line {n}' for n in range(1, 1001)]
        osd[499] = 'do_read_op: will send ECSubRead for 33:40961bb0:ns::myobject:head'
        osd[599] = f'log_channel(cluster) log [ERR] : {error}'
        self.files['8'] = FakeFiles({'teuthology.log': ['the job failed'],
                                     'remote/h1/log/ceph-osd.4.log': osd})
        analyst = FakeAnalyst([answer(None, quotes=(('daemon-log.txt', 'will send ECSubRead'),),
                                      assessment='right')])
        self.assertTrue(self.doubt(analyst, jid='8').run())
        with open(os.path.join(self.workdir, 'daemon-log.txt')) as f:
            lines = f.read().splitlines()
        self.assertEqual(lines[0], '# remote/h1/log/ceph-osd.4.log, lines 200 to 650: around '
                                   'where osd.4 logged the error')
        self.assertEqual((lines[1], lines[-6]), ('200: line 200', '650: line 650'))
        self.assertEqual(lines[-3:], ['# remote/h1/log/ceph-osd.4.log: the lines that name '
                                      '33:40961bb0:ns::myobject:head (at most 200)',
                                      '500: do_read_op: will send ECSubRead for '
                                      '33:40961bb0:ns::myobject:head',
                                      f'600: log_channel(cluster) log [ERR] : {error}'])

    def test_the_analyst_is_told_how_far_the_tree_got(self):
        analyst = FakeAnalyst([answer(None, [EXCLUDING])])
        self.assertTrue(self.doubt(analyst).run())
        prompt = analyst.prompts[0][0]
        self.assertIn('What the tool did with this job before you:', prompt)
        self.assertIn('The tree answered 2 questions, to "workunit/unexplained", and stopped '
                      'unsure', prompt)
        self.assertIn('1. What went wrong first? workunit:', prompt)
        self.assertIn('Its result: duplicate 100', prompt)
        self.assertIn('Why you are asked: it leaked', prompt)

    def test_a_new_failure_is_debugged(self):
        triage = Triage(db.load(self.problems))
        self.jobs['5'] = job('5', reason='"2026-10-12T20:56:49.022882+0000 osd.4 (osd.4) 3 : '
                                         'cluster [ERR] Error -2 reading object x" in cluster log')
        self.jobs['6'] = job('6', reason='Failed to fetch package version from https://shaman')
        self.files['6'] = FakeFiles({'teuthology.log': ['INFO:teuthology.run_tasks:Running '
                                                        'task internal.check_packages...']})
        results = [triage.run(self.jobs[jid], self.files[jid]) for jid in ('5', '6')]
        self.assertEqual([(r.verdict, r.sure) for r in results], [('new', True)] * 2)
        # The infrastructure's failure is left out.
        [(r, expected, why, _)] = learn.lessons(results)
        self.assertEqual((r.job.id, expected), ('5', None))
        self.assertIn('Nobody has looked for its cause', why)
        self.assertIn('a learned node at "cluster-log/message"', why)
        analyst = FakeAnalyst([answer(None, quotes=(('teuthology.log', 'an OSD died'),),
                                      assessment='right', summary='a harmless read race')])
        learn.learn_from_run(results, lambda j: self.files[j.id], lambda run: self.jobs,
                             self.problems, self.labels, analyst, self.workdir,
                             lambda n: ISSUE, None, [], 5, say=self.said.append)
        self.assertIn('The analyst found: a harmless read race', results[0].notes)
        self.assertIn("['5'] - a harmless read race", report.qa_comment(RUN, results))

    def test_the_decisions_for_the_console(self):
        triage = Triage(db.load(self.problems))
        placed, nearly = (triage.run(self.jobs[jid], self.files[jid]) for jid in ('1', '3'))
        lines = report.decisions(placed)
        self.assertEqual(lines[0], '  What went wrong first? workunit: the workunit '
                                   'rados/test.sh failed')
        self.assertIn('  unsure at workunit/unexplained', lines)
        self.assertEqual(lines[-2:], ['  record 100: its checks found the lines they look for',
                                      "  => duplicate 100, sure: record 100's checks all "
                                      'passed'])
        self.assertEqual(report.decisions(nearly)[-2:], [
            '  record 100: confirm /objecter.op_reply/ not found',
            '  => new, unsure: records nearly fit it, so a judge must decide'])

    def test_what_people_wrote(self):
        issue = dict(ISSUE, id=300, custom_fields=[{'name': 'Pull request ID', 'value': '72389'}],
                     journals=[{'user': {'name': 'A Person'}, 'created_on': '2026-10-20T10:00Z',
                                'notes': 'The cause is a race in WriteOp::_finish; see '
                                         'https://github.com/ceph/ceph/pull/72400'},
                               {'user': {'name': 'B'}, 'notes': ''}])
        self.assertEqual(learn.pull_numbers(issue), ['72389', '72400'])
        asked = []

        def pulls(number):
            asked.append(number)
            if number == '72400':
                raise OSError('no network')
            return {'number': number, 'title': 'osd: fix the race', 'state': 'closed',
                    'merged': True, 'merge_commit': 'abc', 'body': 'Fixes the race.',
                    'files': [('src/osd/PrimaryLogPG.cc', ['void PrimaryLogPG::finish()'])]}

        text = learn.tracker_text(issue, pulls)
        self.assertIn('Comments (1):\n\n--- A Person, 2026-10-20:\nThe cause is a race', text)
        self.assertIn('Pull request #72389: osd: fix the race\nstate: merged, merge commit abc',
                      text)
        self.assertIn('  src/osd/PrimaryLogPG.cc: void PrimaryLogPG::finish()', text)
        self.assertIn('Pull request #72400: could not read it (no network)', text)
        self.assertEqual(asked, ['72389', '72400'])

    def test_a_refusal_is_not_asked_again(self):
        class Refusing(FakeAnalyst):
            def ask(self, workdir, prompt, kind='verdict', session=None, tag=None):
                self.prompts.append((prompt, session))
                raise JudgeError('fake refused to answer', session='s1', cost=0.1,
                                 refused=True)

        analyst = Refusing([])
        results = [Triage(db.load(self.problems)).run(self.jobs['3'], self.files['3'])]
        # The judge was needed for it: something to learn from.
        results[0].agent, results[0].group = {'judge': 'cheap', 'verdict': 'new'}, '3'
        [line] = learn.learn_from_run(results, lambda j: self.files[j.id], lambda run: self.jobs,
                                      self.problems, self.labels, analyst, self.workdir,
                                      lambda n: ISSUE, None, [], 5, say=lambda *a: None)
        # Asked once: not again for its answer, which the same session would refuse.
        self.assertEqual(len(analyst.prompts), 1)
        self.assertIn('not settled: fake refused to answer', line)
        with open(os.path.join(self.workdir, '3', 'lesson.json')) as f:
            self.assertEqual(json.load(f)['outcome'], 'refused')

    def test_the_summary_for_the_console(self):
        triage = Triage(db.load(self.problems))
        results = [triage.run(self.jobs[jid], self.files[jid]) for jid in ('1', '2', '3')]
        results[2].notes.append('The analyst found: an unstable write')
        lines = report.summary(RUN, results, ['QA tracker x, PRs under test: #1', ''],
                               [f'3: learned a new problem, wrote nodes/x.py (cost 1.50); '
                                f'see /a/analysis.md'], [('agent', 0.25), ('agent', 0.5)],
                               {'agent': 'coins'}, 'agent')
        self.assertEqual(lines[:5], [f'Triage of {RUN}', 'QA tracker x, PRs under test: #1', '',
                                     'Known problems, placed by their records (2 jobs):',
                                     '     100  1, 2  problem 100'])
        self.assertIn('  new, unsure: 3', lines)
        self.assertIn('          the analyst found: an unstable write', lines)
        self.assertIn('  3: learned a new problem, wrote nodes/x.py (cost 1.50)', lines)
        self.assertEqual(lines[-2:], ['3 failed or dead jobs: 2 duplicate, 1 new. Sure: 2 by '
                                      'the tree and the records, 0 by the judge; unsure: 1.',
                                      'Cost: judge agent 0.75 coins in 2 calls; analyst agent '
                                      '1.50 coins in 1 lesson. In all: 2.25 coins.'])
        self.assertEqual(report.summary(RUN, results[:1])[-1],
                         'Cost: nothing; no judge or analyst was asked.')

    def test_known_answers_come_first(self):
        triage = Triage(db.load(self.problems))
        results = [triage.run(self.jobs[jid], self.files[jid]) for jid in ('1', '2', '3')]
        results[2].agent, results[2].group = {'judge': 'cheap', 'verdict': 'new'}, '3'
        # 1 and 2 are placed in 100; the reviewers agree about 2, and say 1 and 3
        # are 200, which has no record yet.
        known = {'1': '200', '2': '100', '3': '200'}
        found = learn.lessons(results, known)
        self.assertEqual([(r.job.id, expected) for r, expected, _, _ in found],
                         [('1', '200'), ('3', '200')])
        self.assertIn('The QA reviewers placed this job in 200, but the tool said duplicate '
                      '100', found[0][2])
        lines = report.compared(results, known, 'As triaged')
        self.assertEqual(lines[0], 'As triaged, 1 of the 3 jobs with a known answer got it.')
        self.assertIn('- 3: known 200; the tool said new', lines[5])

    def test_a_known_answer_that_is_a_duplicate(self):
        duplicate = dict(ISSUE, id=202, status={'name': 'Duplicate'},
                         relations=[{'issue_id': 202, 'issue_to_id': 200,
                                     'relation_type': 'duplicates'}])
        issues = {'201': BACKPORT, '202': duplicate, '200': dict(ISSUE, id=200)}
        self.assertEqual([learn.canonical(n, issues.get) for n in ('200', '201', '202', 'x')],
                         ['200', '200', '200', 'x'])

    def test_a_run_settles_no_job_without_a_record(self):
        results = [Triage(db.load(self.problems)).run(self.jobs['3'], self.files['3'])]
        results[0].agent, results[0].group = {'judge': 'cheap', 'verdict': 'new'}, '3'
        analyst = FakeAnalyst([answer(None, quotes=(('teuthology.log', 'FAILED test'),),
                                      assessment='right')])
        [line] = learn.learn_from_run(results, lambda j: self.files[j.id],
                                      lambda run: self.jobs, self.problems, self.labels,
                                      analyst, self.workdir, lambda n: ISSUE, None, [], 5,
                                      say=self.said.append)
        self.assertIn('3: no record should place it: a summary (cost 0.50)', line)
        self.assertEqual(learn.load_labels(self.labels), [])

    def test_a_run_searches_the_tracker_first(self):
        results = [Triage(db.load(self.problems)).run(self.jobs['3'], self.files['3'])]
        results[0].agent = {'judge': 'cheap', 'verdict': 'new', 'searches': ['bouncing primary']}
        results[0].group = '3'
        analyst = FakeAnalyst([answer(None, quotes=(('teuthology.log', 'FAILED test'),),
                                      assessment='right')])
        learn_ = lambda search: learn.learn_from_run(
            results, lambda j: self.files[j.id], lambda run: self.jobs, self.problems,
            self.labels, analyst, self.workdir, lambda n: ISSUE, search, [], 5,
            say=self.said.append)
        self.assertEqual(learn_(lambda words: []), [
            '3: no tracker issue found by searching for "bouncing primary"; a person should '
            'file one'])
        self.assertEqual(analyst.prompts, [])
        learn_(lambda words: [('200', 'Bug #200 (New): bouncing to primary')])
        with open(os.path.join(self.workdir, '3', 'doubt.yaml')) as f:
            self.assertIn('found: #200 Bug #200 (New): bouncing to primary.', f.read())

    def test_dry_run(self):
        analyst = FakeAnalyst([answer(None, [EXCLUDING])])
        self.assertTrue(self.doubt(analyst, write=False).run())
        self.assertNotIn('exclude', self.record_text())


if __name__ == '__main__':
    unittest.main()
