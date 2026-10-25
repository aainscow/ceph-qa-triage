import copy
import os
import tempfile
import unittest

import yaml

from fakes import RUN, FakeFiles, FakeJudge, job, record

from qa_triage import db, learn
from qa_triage.cli import judge_unplaced, retriage
from qa_triage.graph import Triage
from qa_triage.learn import Doubt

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

    def __init__(self, answers, resumes=True):
        self.answers = list(answers)
        self.resumes = resumes
        self.prompts = []

    def ask(self, workdir, prompt, kind='verdict', session=None, tag=None):
        self.prompts.append((prompt, session))
        return dict(copy.deepcopy(self.answers.pop(0)), judge=self.name, session='s1',
                    cost=0.5)


def answer(problem, changes=(), quotes=(('teuthology.log', LEAK),), assessment='wrong',
           **extra):
    return dict({'assessment': assessment, 'problem': problem, 'summary': 'a summary',
                 'explanation': 'an explanation',
                 'evidence': [{'file': f, 'text': t} for f, t in quotes],
                 'changes': [{'id': c['id'], 'yaml': text(c)} for c in changes]}, **extra)


BASE = record(examples=[f'{RUN}/2'])
EXCLUDING = record(examples=[f'{RUN}/2'],
                   exclude=[{'file': 'teuthology.log', 'pattern': 'Leak_DefinitelyLost'}])


class TestDoubt(unittest.TestCase):
    def setUp(self):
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
        judge = FakeJudge({'verdict': 'new', 'summary': 'an unstable write'}, 'cheap')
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
            self.assertIn('the judge (cheap) said new', f.read())
        triage.problems = db.load(self.problems)
        [r] = retriage(triage, results, files, judge)
        self.assertEqual((r.verdict, r.problem.id), ('duplicate', '200'))
        self.assertEqual(len(judge.calls), 1)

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
