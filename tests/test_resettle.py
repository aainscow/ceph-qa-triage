"""Re-settling: a newer record may claim a job a person settled before its issue existed,
and say which earlier settlements it adopts; approving settles them again."""

import os
import subprocess
import tempfile
import unittest
from unittest import mock

import yaml

from fakes import RUN, FakeFiles, job, record
from test_learn import ARCHIVES, ISSUE, LEAK, OP_REPLY, FakeAnalyst, answer, text

from qa_triage import approve, db, learn, verify
from qa_triage.learn import Doubt

BEFORE, AFTER = '2026-10-30 12:00', '2026-12-15 09:30'
FILED = '2026-11-20T08:00:00Z'
# A record for the leak, which, with this pattern, places job 2 (op_reply) as well.
NEWER = record(id='300', pattern='objecter.op_reply', examples=[f'{RUN}/1'])


class Library(unittest.TestCase):
    def setUp(self):
        learn._FINDINGS.clear()
        learn._FILED.clear()
        root = tempfile.mkdtemp(prefix='qa_triage-resettle-')
        self.problems, self.labels = os.path.join(root, 'problems'), os.path.join(root, 'labels')
        self.workdir = os.path.join(root, 'work')
        os.makedirs(self.problems)
        self.files = {jid: FakeFiles(files) for jid, files in ARCHIVES.items()}
        self.jobs = {jid: job(jid) for jid in ARCHIVES}
        self.said = []
        issue = mock.patch.object(learn, 'read_issue', lambda n: {'created_on': FILED})
        issue.start()
        self.addCleanup(issue.stop)
        user = mock.patch.object(learn.getpass, 'getuser', lambda: 'the approver')
        user.start()
        self.addCleanup(user.stop)

    def settle(self, jid, problem, by='a reviewer', when=BEFORE, why='looked at it'):
        with mock.patch.object(learn, '_stamp_now', lambda: when):
            learn.save_label(self.labels, self.jobs[jid], problem, by, why, '')

    def doubt(self, analyst, jid='1', **kw):
        return Doubt(self.jobs[jid], self.files[jid], self.problems, self.labels, analyst,
                     self.workdir, files_for=lambda j: self.files[j.id],
                     jobs_for=lambda run: self.jobs, tracker=lambda n: ISSUE,
                     by='tester', why='it leaked', ask=lambda prompt: 'y',
                     say=self.said.append, expected='300', said_by_people=True, firm=True, **kw)

    def lesson(self, change=NEWER):
        doubt = self.doubt(FakeAnalyst([answer('300', [change],
                                               quotes=(('teuthology.log', OP_REPLY),),
                                               assessment='right')]))
        doubt.setup()
        return doubt, doubt.check(answer('300', [change], quotes=(('teuthology.log', OP_REPLY),),
                                         assessment='right'))

    def label(self, jid):
        with open(os.path.join(self.labels, RUN.replace(':', '_') + '.yaml')) as f:
            return yaml.safe_load(f)['jobs'][jid]


class TestWhen(Library):
    def test_save_label_writes_when_in_utc(self):
        learn.save_label(self.labels, self.jobs['2'], None, 'a reviewer', 'why', '')
        self.assertRegex(self.label('2')['when'], r'^\d{4}-\d\d-\d\d \d\d:\d\d$')
        self.settle('2', None)
        self.assertEqual(learn.settled_when(self.labels, f'{RUN}/2'), BEFORE)

    def test_settled_when_falls_back_to_the_commit_date_of_the_entry(self):
        self.settle('2', None)
        self.settle('1', '100')
        path = learn._label_file(self.labels, RUN)
        with open(path) as f:
            data = yaml.safe_load(f)
        for e in data['jobs'].values():
            del e['when']
        with open(path, 'w') as f:
            yaml.safe_dump(data, f, sort_keys=False)
        env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
                   GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.invalid')

        def git(*args, date):
            subprocess.run(['git', '-C', self.labels, *args], check=True, capture_output=True,
                           env=dict(env, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date))
        git('init', date='2026-01-01T00:00:00Z')
        git('add', '.', date='2026-01-01T00:00:00Z')
        git('commit', '-m', 'first', date='2026-10-30T12:00:00Z')
        # Job 1's entry changes later; job 2's does not.
        with open(path) as f:
            data = yaml.safe_load(f)
        data['jobs']['1']['why'] = 'looked again'
        with open(path, 'w') as f:
            yaml.safe_dump(data, f, sort_keys=False)
        git('commit', '-am', 'second', date='2026-11-05T07:15:00Z')
        learn._BLAME.clear()
        self.assertEqual(learn.settled_when(self.labels, f'{RUN}/2'), '2026-10-30 12:00')
        self.assertEqual(learn.settled_when(self.labels, f'{RUN}/1'), '2026-11-05 07:15')

    def test_settled_when_is_none_without_a_when_or_a_repository(self):
        self.settle('2', None)
        path = learn._label_file(self.labels, RUN)
        with open(path) as f:
            data = yaml.safe_load(f)
        del data['jobs']['2']['when']
        with open(path, 'w') as f:
            yaml.safe_dump(data, f, sort_keys=False)
        with mock.patch.object(learn, '_blamed', lambda p: {}):
            self.assertIsNone(learn.settled_when(self.labels, f'{RUN}/2'))
            self.assertIsNone(learn.settled_when(self.labels, f'{RUN}/9'))

    def test_the_date_an_issue_was_filed_is_none_when_the_tracker_cannot_say(self):
        self.assertEqual(learn.filed_when('300'), '2026-11-20 08:00')
        learn._FILED.clear()
        with mock.patch.object(learn, 'read_issue', mock.Mock(side_effect=OSError('down'))):
            self.assertIsNone(learn.filed_when('300'))


class TestWarn(Library):
    def test_no_record_before_the_issue_was_filed_is_a_warning(self):
        self.settle('2', None)
        doubt, (ok, report, _) = self.lesson()
        lines = '\n'.join(report)
        self.assertTrue(ok, lines)
        self.assertIn(f'warn  {RUN}/2 (settled by a reviewer as no record on 2026-10-30, '
                      'before 300 was filed on 2026-11-20): the change places it in 300; '
                      'approve only if it is the same failure', lines)
        self.assertNotIn('FAIL', lines)

    def test_no_record_after_the_issue_was_filed_still_fails(self):
        self.settle('2', None, when=AFTER)
        _, (ok, report, _) = self.lesson()
        self.assertFalse(ok)
        self.assertIn(f'FAIL  {RUN}/2 (settled by a reviewer): ', '\n'.join(report))

    def test_without_the_date_of_the_issue_it_fails(self):
        self.settle('2', None)
        with mock.patch.object(learn, 'read_issue', mock.Mock(side_effect=OSError('down'))):
            _, (ok, report, _) = self.lesson()
        self.assertFalse(ok)
        self.assertIn(f'FAIL  {RUN}/2', '\n'.join(report))

    def test_a_person_settling_a_job_in_a_named_issue_still_fails(self):
        self.settle('2', '200')
        _, (ok, report, _) = self.lesson()
        self.assertFalse(ok)
        self.assertIn(f'FAIL  {RUN}/2 (settled by a reviewer)', '\n'.join(report))

    def test_an_agents_no_record_is_unchanged(self):
        self.settle('2', None, by='qa_triage (fake)')
        _, (ok, report, _) = self.lesson()
        self.assertNotIn('warn  ', '\n'.join(report))

    def test_approving_settles_it_again_and_keeps_the_old_answer(self):
        self.settle('2', None, why='not a known problem')
        doubt = self.doubt(FakeAnalyst([answer('300', [NEWER], quotes=(
            ('teuthology.log', OP_REPLY),), assessment='right')]))
        self.assertTrue(doubt.run(), '\n'.join(self.said))
        new = self.label('2')
        self.assertEqual((new['problem'], new['by']), ('300', 'the approver'))
        self.assertEqual(new['why'], 'settled as no record before 300 was filed')
        self.assertNotEqual(new['when'], BEFORE)
        self.assertEqual(new['superseded'], {'problem': None, 'by': 'a reviewer',
                                             'when': BEFORE, 'why': 'not a known problem'})
        self.assertEqual(self.label('1')['problem'], '300')

    def test_no_setting_lets_a_change_settle_a_persons_job_again_by_itself(self):
        # Training keeps changes with approve and approve_edits both always: a change
        # that would settle again a job a person settled still waits for a person (the
        # scope hold), and nothing is re-settled until one approves it.
        self.settle('2', None, why='not a known problem')
        held = []

        def hold(doubt, answer, writes, report):
            held.append(sorted(doubt.resettle))
            return False, answer, writes, report
        doubt = self.doubt(FakeAnalyst([answer('300', [NEWER], quotes=(
            ('teuthology.log', OP_REPLY),), assessment='right')]), scope_hold=hold)
        self.assertFalse(doubt.run(), '\n'.join(self.said))
        self.assertEqual(held, [[f'{RUN}/2']])
        self.assertEqual((self.label('2')['problem'], self.label('2')['by']),
                         (None, 'a reviewer'))
        self.assertNotIn('superseded', self.label('2'))

    def test_the_approver_sees_the_warning(self):
        self.settle('2', None)
        doubt, (ok, report, writes) = self.lesson()
        shown = ' '.join('\n'.join(approve.explain(doubt, answer('300', [NEWER]), writes,
                                                    report)).split())
        self.assertIn('which approving this settles again', shown)
        self.assertIn(f'{RUN}/2 (settled by a reviewer as no record on 2026-10-30', shown)
        self.assertEqual(len(approve.resettling(report)), 1)
        # A held change keeps them for the other views.
        cache = tempfile.mkdtemp()
        hold = approve.hold(cache)
        with mock.patch.object(approve.share, 'pending_commit', lambda *a, **k: None):
            hold(doubt, answer('300', [NEWER]), writes, report)
        [(_, held)] = approve.held_in(cache)
        self.assertIn('settled by a reviewer as no record', held['resettles'][0])


class TestAdopts(Library):
    def adopting(self, pattern='objecter.op_reply', **extra):
        return dict(record(id='300', pattern=pattern, examples=[f'{RUN}/1']),
                    adopts=[{'job': f'{RUN}/2', 'why': 'the same op_reply failure'}], **extra)

    def test_lint_accepts_a_good_entry_and_rejects_bad_ones(self):
        self.settle('2', '200')
        good = db.parse(self.adopting())
        settled = {f'{RUN}/2': '200'}
        self.assertEqual(db.adopts_errors([good], settled), [])
        for entry, words in (({'job': f'{RUN}/2'}, 'needs a job'),
                             ({'why': 'x'}, 'needs a job'), ('a string', 'needs a job'),
                             ({'job': f'{RUN}/9', 'why': 'x'}, 'no label settles'),
                             ({'job': f'{RUN}/2', 'why': 'x'}, 'settled in it already')):
            rec = db.parse(dict(self.adopting(), adopts=[entry]))
            only = {f'{RUN}/2': '300'} if 'already' in words else settled
            [wrong] = db.adopts_errors([rec], only)
            self.assertIn(words, wrong)

    def test_verify_lint_reports_a_bad_adopts(self):
        self.settle('2', '200')
        bad = db.parse(dict(self.adopting(), adopts=[{'job': f'{RUN}/9', 'why': 'x'}]))
        wrong, _ = verify.lint([bad], None, self.labels, None)
        self.assertTrue(any('adopts' in line for line in wrong), wrong)

    def test_the_corpus_check_gives_adopt_for_a_job_the_record_places(self):
        self.settle('2', '200', when=AFTER)
        doubt, (ok, report, writes) = self.lesson(self.adopting())
        lines = '\n'.join(report)
        self.assertTrue(ok, lines)
        self.assertIn(f'adopt {RUN}/2 (settled by a reviewer as 200 on 2026-12-15): ', lines)
        self.assertIn('the same op_reply failure', lines)

    def test_the_corpus_check_fails_a_job_the_record_does_not_place(self):
        self.settle('2', '200', when=AFTER)
        # Its checks match the leak, not job 2.
        change = self.adopting(pattern='Leak_DefinitelyLost')
        doubt = self.doubt(FakeAnalyst([]))
        doubt.setup()
        ok, report, _ = doubt.check(answer('300', [change], assessment='right'))
        self.assertFalse(ok)
        self.assertIn(f'FAIL  {RUN}/2 (settled by a reviewer): ', '\n'.join(report))
        self.assertIn('adopts it, so its checks must place it there', '\n'.join(report))

    def test_approving_settles_the_adopted_job_and_drops_adopts(self):
        self.settle('2', '200', why='thought it was 200')
        doubt = self.doubt(FakeAnalyst([answer('300', [self.adopting()], quotes=(
            ('teuthology.log', OP_REPLY),), assessment='right')]))
        self.assertTrue(doubt.run(), '\n'.join(self.said))
        new = self.label('2')
        self.assertEqual((new['problem'], new['by'], new['why']),
                         ('300', 'the approver', 'the same op_reply failure'))
        self.assertEqual(new['superseded']['problem'], '200')
        self.assertEqual(new['superseded']['by'], 'a reviewer')
        self.assertEqual(new['superseded']['when'], BEFORE)
        [path] = db.files(self.problems).values()
        with open(path) as f:
            written = f.read()
        self.assertNotIn('adopts', written)
        self.assertIn('pattern: objecter.op_reply', written)
        self.assertIn('Settled again in 300: ' + f'{RUN}/2',
                      learn.Doubt._message(doubt, answer('300')))

    def test_a_record_does_not_adopt_the_doubted_job_its_label_settles_in_it(self):
        # A person settled job 1 as no record, then doubted it and named the record the
        # analyst writes, which adopts job 1 too: the job's label settles it in the
        # record, and the DB's lint refuses a record that adopts a job settled in it.
        self.settle('1', None, why='no record fits')
        change = dict(NEWER, adopts=[{'job': f'{RUN}/1', 'why': 'the same leak'}])
        doubt = self.doubt(FakeAnalyst([answer('300', [change], quotes=(
            ('teuthology.log', OP_REPLY),), assessment='right')]))
        self.assertTrue(doubt.run(), '\n'.join(self.said))
        new = self.label('1')
        self.assertEqual(new['problem'], '300')
        self.assertIsNone(new['superseded']['problem'])
        [path] = db.files(self.problems).values()
        with open(path) as f:
            written = f.read()
        self.assertNotIn('adopts', written)
        wrong, _ = verify.lint(db.load(self.problems), None, self.labels, None)
        self.assertFalse([line for line in wrong if 'adopts' in line], wrong)

    def test_only_the_entries_of_jobs_settled_in_the_record_go(self):
        text = yaml.safe_dump(dict(NEWER, adopts=[
            {'job': f'{RUN}/1', 'why': 'the doubted job'},
            {'job': f'{RUN}/2', 'why': 'settled again'},
            {'job': f'{RUN}/3', 'why': 'still to adopt'}]), sort_keys=False)
        kept = yaml.safe_load(learn._without_adopts(text, {f'{RUN}/2': {}}, f'{RUN}/1', '300'))
        self.assertEqual(kept['adopts'], [{'job': f'{RUN}/3', 'why': 'still to adopt'}])
        self.assertEqual(kept['id'], '300')
        # The doubted job's entry stays in a record its label does not name.
        other = yaml.safe_load(learn._without_adopts(text, {}, f'{RUN}/1', '400'))
        self.assertEqual(len(other['adopts']), 3)
        # Every entry gone: so is the key, and nothing else of the record.
        bare = learn._without_adopts(text, {f'{RUN}/2': {}, f'{RUN}/3': {}}, f'{RUN}/1', '300')
        self.assertNotIn('adopts', bare)
        self.assertEqual(yaml.safe_load(bare), dict(NEWER))


class TestDialogs(Library):
    def test_the_doubt_dialogs_say_who_settled_the_job(self):
        from types import SimpleNamespace
        from qa_triage.review import Review
        review = SimpleNamespace(args=SimpleNamespace(labels=self.labels),
                                 session=SimpleNamespace(run=RUN))
        self.settle('2', '100')
        self.settle('1', '100', by='qa_triage (fake)')
        text = Review.settlement(review, '2')
        self.assertIn('Job 2 is already settled: a reviewer settled it as 100 on 2026-10-30',
                      text)
        self.assertEqual(Review.settlement(review, '1'), '')
        self.assertEqual(Review.settlement(review, '3'), '')


class TestDoubtASettledJob(Library):
    def test_the_analyst_is_told_the_current_settlement(self):
        self.settle('1', '100', why='it was a hung op')
        analyst = FakeAnalyst([answer('300', [NEWER], quotes=(('teuthology.log', OP_REPLY),),
                                      assessment='right')])
        doubt = self.doubt(analyst)
        self.assertTrue(doubt.run(), '\n'.join(self.said))
        prompt = analyst.prompts[0][0]
        self.assertIn('This job is already settled: a reviewer settled it as 100 on '
                      '2026-10-30, saying: it was a hung op.', prompt)
        self.assertIn('tester now says it is 300', prompt)
        # Approval re-settles it, the person's old answer kept.
        new = self.label('1')
        self.assertEqual(new['problem'], '300')
        self.assertEqual(new['superseded']['problem'], '100')

    def test_a_job_nobody_settled_says_nothing_of_it(self):
        analyst = FakeAnalyst([])
        doubt = self.doubt(analyst)
        doubt.setup()
        self.assertNotIn('This job is already settled', doubt.instructions())

    def test_logs_that_contradict_the_new_answer_refuse_it_as_before(self):
        self.settle('2', '100')
        # Job 2's log has no leak: an answer that it is the leak's record is refused.
        doubt = self.doubt(FakeAnalyst([]), jid='2')
        doubt.setup()
        ok, report, _ = doubt.check(answer('300', [record(id='300', pattern='Leak_Definitely')],
                                           quotes=(('teuthology.log', LEAK),),
                                           assessment='right'))
        self.assertFalse(ok)


if __name__ == '__main__':
    unittest.main()
