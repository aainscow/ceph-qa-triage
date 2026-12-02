import os
import tempfile
import unittest
from unittest import mock

from fakes import FakeFiles, job, problems, record

from qa_triage import graph, report
from qa_triage.fixcheck import Lookups
from qa_triage.graph import Triage

MAIN_FIX = {'pr': 'https://github.com/ceph/ceph/pull/65693', 'branch': 'main',
            'fixed_in': 'v20.3.0-3841-g1530ebd44b'}


def log(commits):
    return [f'2026-10-13T02:28:44.563 INFO:teuthology.packaging:ceph version '
            f'19.2.3-{commits}-g398ba60cb8',
            "api_io_pp: Perf counter 'objecter.op_reply' has incorrect value."]


def squid_files(commits=800, branch='wip-someone-testing-squid'):
    return FakeFiles({'teuthology.log': log(commits),
                      'orig.config.yaml': [f'branch: {branch}']})


def issue(number, subject='', tracker='Bug', relations=(), **fields):
    return {'id': number, 'subject': subject, 'tracker': {'name': tracker},
            'relations': [{'relation_type': 'copied_to', 'issue_id': number, 'issue_to_id': n}
                          for n in relations],
            'custom_fields': [{'name': k.replace('_', ' '), 'value': v}
                              for k, v in fields.items()]}


class Tracker:
    """The tracker and GitHub, in memory; counts the questions asked."""

    def __init__(self, issues=(), prs=None):
        self.issues = {i['id']: i for i in issues}
        self.prs = prs or {}
        self.asked = []

    def tracker(self, number):
        self.asked.append(('issue', str(number)))
        if int(number) not in self.issues:
            raise OSError('not found')
        return self.issues[int(number)]

    def pull(self, number):
        self.asked.append(('pr', str(number)))
        if str(number) not in self.prs:
            raise OSError('not found')
        return {'files': [(name, []) for name in self.prs[str(number)]]}


def backported(merged=True, **extra):
    fields = {'Pull_request_ID': '66126'}
    if merged:
        fields['Fixed_In'] = 'v19.2.3-731-g398ba60cb8'
    return Tracker([issue(100, relations=(201, 202)),
                    issue(201, 'tentacle: qa: x', 'Backport', Ceph_Release='tentacle',
                          Pull_request_ID='66125', Fixed_In='v20.2.1-5-gaaaaaaa'),
                    issue(202, 'Backport squid: qa: x', 'Backport', **fields)], **extra)


def triage(tracker, cache=None):
    t = Triage(problems(record(fixes=[MAIN_FIX])))
    t.lookups = Lookups(cache, tracker.tracker, tracker.pull)
    return t


class TestBackports(unittest.TestCase):
    def test_a_release_run_gets_its_backport(self):
        tracker = backported(prs={'66126': ['src/osd/OSD.cc']})
        with mock.patch.object(graph, 'fix_in_build', return_value=True) as check:
            r = triage(tracker).run(job(), squid_files())
        self.assertEqual(r.verdict, 'seen-after-fix')
        fix = check.call_args[0][0]
        self.assertEqual((fix.pr, fix.branch, fix.fixed_in),
                         ('https://github.com/ceph/ceph/pull/66126', 'squid',
                          'v19.2.3-731-g398ba60cb8'))
        self.assertIn('squid backport of the fix is tracker 202', r.notes[1])
        self.assertIn('(v19.2.3-731-g398ba60cb8) is in this build', r.notes[-1])
        self.assertFalse(r.uncovered)

    def test_a_run_of_a_releases_own_branch_gets_its_backport(self):
        # As umbrella-release is: not taken for main, whose fix is not on it.
        r = triage(backported(merged=False)).run(job(), squid_files(branch='squid-release'))
        self.assertEqual(r.verdict, 'duplicate')
        self.assertIn('the squid backport of the fix (tracker 202, PR 66126) is not merged '
                      'yet', r.notes[-1])

    def test_the_backport_is_checked_against_the_build(self):
        r = triage(backported(prs={})).run(job(), squid_files(commits=700))
        self.assertEqual(r.verdict, 'duplicate')
        self.assertIn('66126 is not in this build', r.notes[-1])

    def test_a_backport_not_merged(self):
        r = triage(backported(merged=False)).run(job(), squid_files())
        self.assertEqual(r.verdict, 'duplicate')
        self.assertIn('the squid backport of the fix (tracker 202, PR 66126) is not merged '
                      'yet', r.notes[-1])

    def test_no_backport(self):
        tracker = Tracker([issue(100, relations=(201, 202)),
                           issue(201, 'Backport tentacle: qa: x', 'Backport'),
                           issue(202, 'squid: qa: x', 'Bug', Pull_request_ID='1')])
        r = triage(tracker).run(job(), squid_files())
        self.assertEqual(r.verdict, 'duplicate')
        self.assertEqual(r.notes, ['https://github.com/ceph/ceph/pull/65693 is on main, '
                                   'not on wip-someone-testing-squid'])
        # Nor is one looked for from a run of main.
        tracker = backported()
        r = triage(tracker).run(job(), FakeFiles({'teuthology.log': log(1),
                                                  'orig.config.yaml': ['branch: wip-x-main']}))
        self.assertEqual(tracker.asked, [])

    def test_a_tracker_that_cannot_be_read(self):
        r = triage(Tracker()).run(job(), squid_files())
        self.assertEqual(r.verdict, 'duplicate')
        self.assertEqual(len(r.notes), 1)

    def test_lookups_are_kept(self):
        cache = tempfile.mkdtemp()
        tracker = backported(prs={'66126': ['src/a.cc']})
        for _ in range(2):
            lookups = Lookups(cache, tracker.tracker, tracker.pull)
            self.assertEqual(lookups.backport('100', 'squid')['pr'], '66126')
            self.assertEqual(lookups.backport('100', 'squid')['issue'], '202')
            self.assertEqual(lookups.pr_files(66126), ['src/a.cc'])
        self.assertEqual(sorted(tracker.asked),
                         [('issue', '100'), ('issue', '201'), ('issue', '202'),
                          ('pr', '66126')])
        self.assertTrue(os.path.exists(os.path.join(cache, 'fixcheck', 'issue-100.json')))
        # Older than its age, an issue is read again.
        later = Lookups(cache, tracker.tracker, tracker.pull, now=lambda: 1e12)
        later.issue(100)
        self.assertEqual(tracker.asked.count(('issue', '100')), 2)


class TestCoverage(unittest.TestCase):
    QA = 'qa/suites/fs/full/tasks/mgr-osd-full.yaml'

    def run_with(self, files, description='rados/mgr/{tasks/x}', log_lines=()):
        tracker = backported(prs={'66126': files})
        f = squid_files()
        f.files['teuthology.log'] = f.files['teuthology.log'] + list(log_lines)
        with mock.patch.object(graph, 'fix_in_build', return_value=True):
            return triage(tracker).run(job(description=description), f)

    def test_a_fix_of_qa_files_the_job_did_not_run(self):
        r = self.run_with([self.QA])
        self.assertEqual(r.verdict, 'seen-after-fix')
        self.assertTrue(r.uncovered)
        self.assertEqual(r.notes[-1],
                         f'its fix (PR 66126) is in this build, but changes only {self.QA}, '
                         'which these jobs did not run: they need a fix of their own '
                         '(another tracker, or a new one)')
        text = '\n'.join(report.summary('run', [r]))
        self.assertIn(r.notes[-1], text)
        self.assertNotIn('reopen', text)

    def test_the_plain_wording_otherwise(self):
        for files, description in (([self.QA, 'src/mds/Server.cc'], 'rados/mgr/{tasks/x}'),
                                   ([self.QA], 'fs/full/{tasks/mgr-osd-full}')):
            r = self.run_with(files, description)
            self.assertEqual(r.verdict, 'seen-after-fix')
            self.assertFalse(r.uncovered)
            self.assertIn('is in this build', r.notes[-1])
            self.assertIn('reopen', '\n'.join(report.summary('run', [r])))

    def test_a_file_the_log_names_was_run(self):
        r = self.run_with([self.QA], log_lines=['task tasks/mgr-osd-full started'])
        self.assertFalse(r.uncovered)
        # A task's module logs by its dotted name.
        r = self.run_with(['qa/tasks/ceph_manager.py'],
                          log_lines=['INFO:tasks.ceph_manager:waiting for clean'])
        self.assertFalse(r.uncovered)
        self.assertTrue(self.run_with(['qa/tasks/ceph_manager.py'], log_lines=['other']).uncovered)

    def test_the_pr_cannot_be_read(self):
        tracker = backported()
        with mock.patch.object(graph, 'fix_in_build', return_value=True):
            r = triage(tracker).run(job(), squid_files())
        self.assertEqual((r.verdict, r.uncovered), ('seen-after-fix', False))


if __name__ == '__main__':
    unittest.main()
