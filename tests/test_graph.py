import tempfile
import unittest
from unittest import mock

from fakes import FakeFiles, FakeJudge, job, problems, record

from qa_triage import graph, report
from qa_triage.graph import Triage

LOG = ['2026-10-13T02:28:44.563 INFO:teuthology.packaging:ceph version 21.3.0-4162-gf64c8d74',
       "api_io_pp: Perf counter 'objecter.op_reply' has incorrect value after operate().",
       'api_io_pp: [  FAILED  ] LibRadosIoECPP.ZeroAndTruncateSameRequest/3']
CONFIG = ['branch: wip-test-main']


def files(log=LOG):
    return FakeFiles({'teuthology.log': log, 'orig.config.yaml': CONFIG})


class TestDeterministic(unittest.TestCase):
    def test_duplicate(self):
        r = Triage(problems(record())).run(job(), files())
        self.assertEqual(r.verdict, 'duplicate')
        self.assertEqual(r.problem.id, '100')
        self.assertEqual(r.path, ['explain', 'prefilter', 'confirm', 'fix-check'])
        self.assertTrue(r.sure)

    def test_failed_check_goes_to_agent(self):
        r = Triage(problems(record(pattern='not in the log'))).run(job(), files())
        self.assertEqual(r.verdict, 'new')
        # The tree explained it, but a record nearly fitted: a judge decides.
        self.assertEqual(r.path, ['explain', 'prefilter', 'confirm', 'explained', 'agent'])
        self.assertEqual(r.checks[0][3], [])
        self.assertFalse(r.sure)

    def test_prefilter_miss(self):
        p = problems(record(reason='something else'))[0]
        r = Triage([p]).run(job(), files())
        # The tree explained it as a gtest failure, and no record fits: new, for sure.
        self.assertEqual(r.path, ['explain', 'prefilter', 'explained'])
        self.assertEqual((r.verdict, r.sure, r.finding.where), ('new', True, 'workunit/gtest'))
        self.assertFalse(r.checks)
        self.assertEqual(graph.misses(p, r), [
            'match reason /something else/ does not fit "Command failed (workunit test '
            'rados/test.sh) on trial1 with status 1"'])
        r = Triage([p]).run(job(reason=''), files())
        self.assertEqual(graph.misses(p, r), [
            'match reason /something else/: the job has no reason; its description is '
            '"rados/basic/{tasks/rados_api_tests}"'])

    def test_unexplained_goes_to_agent(self):
        r = Triage(problems(record(reason='something else'))).run(
            job(), files(['some line', 'another line']))
        self.assertEqual(r.path, ['explain', 'prefilter', 'explained', 'agent'])
        self.assertEqual((r.verdict, r.sure), ('new', False))
        self.assertFalse(r.finding.conclusive)

    def test_exclude(self):
        p = record(exclude=[{'file': 'teuthology.log', 'pattern': 'ZeroAndTruncate'}])
        r = Triage(problems(p)).run(job(), files())
        self.assertEqual(r.verdict, 'new')

    def test_ambiguous(self):
        r = Triage(problems(record('100'), record('200'))).run(job(), files())
        self.assertEqual(r.verdict, 'ambiguous')
        self.assertTrue(r.escalated)

    def test_deep_checks_only_with_deep(self):
        p = record(deep=[{'file': 'remote/*/log/ceph-osd.*.log.gz', 'pattern': 'unstable'}])
        self.assertEqual(Triage(problems(p)).run(job(), files()).verdict, 'duplicate')
        r = Triage(problems(p), deep=True).run(job(), files())
        self.assertEqual(r.verdict, 'new')

    def test_fix_not_in_build(self):
        p = record(fixes=[{'pr': 'https://github.com/ceph/ceph/pull/1',
                           'fixed_in': 'v21.3.0-4449-g05a7656731'}])
        r = Triage(problems(p)).run(job(), files())
        self.assertEqual(r.verdict, 'duplicate')
        self.assertIn('is not in this build', r.notes[0])

    def test_fix_in_build(self):
        p = record(fixes=[{'pr': 'https://github.com/ceph/ceph/pull/1',
                           'fixed_in': 'v21.3.0-4000-g05a7656731'}])
        with mock.patch.object(graph, 'fix_in_build', return_value=True):
            r = Triage(problems(p)).run(job(), files())
        self.assertEqual(r.verdict, 'seen-after-fix')

    def test_a_tests_fix_is_looked_for_in_its_suite(self):
        p = record(fixes=[{'pr': 'https://github.com/ceph/ceph/pull/1',
                           'fixed_in': 'v21.3.0-4000-g05a7656731'}])
        suite = FakeFiles({'teuthology.log': LOG,
                           'orig.config.yaml': CONFIG + ['suite_sha1: ' + 'c' * 40]})
        with mock.patch.object(graph, 'fix_in_build', return_value=False) as check:
            r = Triage(problems(p)).run(job(), suite)
        self.assertEqual(check.call_args[0][1], (None, None, 'c' * 40))
        self.assertIn('is not in the qa suite this job ran', r.notes[0])
        # A product's fix is in the build, whatever the suite.
        p = record(kind='product', fixes=p['fixes'])
        with mock.patch.object(graph, 'fix_in_build', return_value=True) as check:
            r = Triage(problems(p)).run(job(), suite)
        self.assertEqual(check.call_args[0][1], ('21.3.0', 4162, 'f64c8d74'))
        self.assertEqual(r.verdict, 'seen-after-fix')

    def test_fix_under_test(self):
        p = record(fixes=[{'pr': 'https://github.com/ceph/ceph/pull/7'}])
        r = Triage(problems(p), batch_prs={'7', '8'}).run(job(), files())
        self.assertEqual(r.verdict, 'seen-after-fix')
        self.assertIn('one of the PRs under test', r.notes[0])

    def test_fix_on_other_branch(self):
        p = record(fixes=[{'pr': 'https://github.com/ceph/ceph/pull/1', 'branch': 'squid',
                           'fixed_in': 'v19.2.0-10-g05a7656731'}])
        r = Triage(problems(p)).run(job(), files())
        self.assertEqual(r.verdict, 'duplicate')
        self.assertIn('not on wip-test-main', r.notes[0])


class TestJudge(unittest.TestCase):
    def triage(self, verdict):
        judge = FakeJudge(verdict)
        t = Triage(problems(record(pattern='not in the log')), judge=judge,
                   workdir=tempfile.mkdtemp())
        return t, judge

    def test_probable_duplicate_with_verified_quote(self):
        t, judge = self.triage({'verdict': 'duplicate', 'problem': '100', 'summary': '',
                                'evidence': [{'file': 'excerpts.txt',
                                              'text': 'objecter.op_reply'}]})
        r = t.run(job(), files())
        self.assertEqual(r.verdict, 'probable-duplicate')
        self.assertEqual(r.path[-3:], ['agent', 'verify-quotes', 'fix-check'])
        workdir, prompts = judge.calls[0]
        self.assertIn('=== excerpts.txt ===', prompts['inline'])
        self.assertNotIn('=== excerpts.txt ===', prompts['files'])

    def test_quote_not_found(self):
        t, _ = self.triage({'verdict': 'duplicate', 'problem': '100', 'summary': '',
                            'evidence': [{'file': 'excerpts.txt', 'text': 'invented'}]})
        r = t.run(job(), files())
        self.assertEqual(r.verdict, 'new')
        self.assertIn('1 of 1 quotes were not found', r.notes[0])

    def test_failed_line_is_an_excerpt(self):
        t, _ = self.triage({'verdict': 'duplicate', 'problem': '100', 'summary': '',
                            'evidence': [{'file': 'excerpts.txt',
                                          'text': 'Unit sshd.service not found'}]})
        log = LOG + ['Failed to restart sshd.service: Unit sshd.service not found.']
        self.assertEqual(t.run(job(), files(log)).verdict, 'probable-duplicate')

    def test_quote_with_the_line_number_read_file_gives(self):
        t, _ = self.triage({'verdict': 'duplicate', 'problem': '100', 'summary': '',
                            'evidence': [{'file': 'teuthology.log',
                                          'text': '3: api_io_pp: [  FAILED  ]'}]})
        self.assertEqual(t.run(job(), files()).verdict, 'probable-duplicate')

    def test_quote_of_several_lines(self):
        for text, verdict in (("'objecter.op_reply' has incorrect value\n"
                               "    api_io_pp: [  FAILED  ] LibRadosIoECPP", 'probable-duplicate'),
                              ('ceph version 21.3.0\n[  FAILED  ]', 'new')):
            t, _ = self.triage({'verdict': 'duplicate', 'problem': '100', 'summary': '',
                                'evidence': [{'file': 'teuthology.log', 'text': text}]})
            self.assertEqual(t.run(job(), files()).verdict, verdict)

    def test_quote_outside_evidence(self):
        t, _ = self.triage({'verdict': 'duplicate', 'problem': '100', 'summary': '',
                            'evidence': [{'file': '../../etc/passwd', 'text': 'root'}]})
        self.assertEqual(t.run(job(), files()).verdict, 'new')

    def test_unknown_problem(self):
        t, _ = self.triage({'verdict': 'duplicate', 'problem': '999', 'summary': '',
                            'evidence': [{'file': 'excerpts.txt', 'text': 'op_reply'}]})
        r = t.run(job(), files())
        self.assertEqual(r.verdict, 'new')
        self.assertIn('unknown problem 999', r.notes[0])

    def test_a_verdict_is_paid_for_once(self):
        verdicts = tempfile.mkdtemp()
        verdict = {'verdict': 'duplicate', 'problem': '100', 'summary': '', 'cost': 0.25,
                   'evidence': [{'file': 'excerpts.txt', 'text': 'objecter.op_reply'}]}
        rs = []
        for log in (LOG, LOG, LOG + ['something else failed']):
            t, judge = self.triage(verdict)
            t.verdicts = verdicts
            rs.append(t.run(job(), files(log)))
            # Asked only when the evidence differs from what it judged before.
            self.assertEqual(len(judge.calls), 0 if len(rs) == 2 else 1)
            self.assertEqual(t.spent, [] if len(rs) == 2 else [('fake', 0.25)])
        self.assertEqual([r.verdict for r in rs], ['probable-duplicate'] * 3)
        self.assertTrue(rs[1].agent['kept'])
        self.assertIn('judged the same evidence before', rs[1].notes[0])
        self.assertEqual(report.judge_costs(rs[:2]), {'fake': (0.25, 1)})

    def test_group_shares_one_judgement(self):
        t = Triage(problems(record(pattern='not in the log')), workdir=tempfile.mkdtemp())
        group = [t.run(job(id), files()) for id in ('1', '2', '3')]
        t.judge = FakeJudge({'verdict': 'new', 'problem': None, 'evidence': [],
                             'summary': 'something broke'})
        t.judge_group(group, files())
        self.assertEqual(len(t.judge.calls), 1)
        self.assertEqual([r.group for r in group], ['1', '1', '1'])
        self.assertEqual(group[2].agent['summary'], 'something broke')
        self.assertEqual(group[0].path, ['explain', 'prefilter', 'confirm', 'explained',
                                         'agent', 'verify-quotes'])
        self.assertEqual(group[1].path[-1], 'same-as-1')


if __name__ == '__main__':
    unittest.main()
