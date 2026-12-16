import datetime
import os
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from qa_triage import baseline, cli, report
from qa_triage.graph import Result
from qa_triage.sources import Job
from triage_core import places

RUN = 'skanta-2026-10-12_16:32:46-rados-wip-bharath7-testing-20261012.100201-main-distro-default-trial'
MAIN = 'ksirivad-2026-10-23_13:15:52-rados-main-distro-default-trial'
OLD = 'jenkins-build-2026-08-01_06:05:39-rados-main-distro-default-trial'
SMITHI = 'teuthology-2026-10-11_20:00:01-rados-main-distro-default-smithi'
HINFO = ('rados/singleton/{all/ec-inconsistent-hinfo mon_election/classic msgr-failures/many '
         'supported-random-distro$/{centos_9.stream}}')
LAGGY = '"2026-10-20T04:03:45.851439+0000 osd.3 (osd.3) 12 : cluster [WRN] PG 2.0s0 marked LAGGY"'
# A release's own branch's runs: of the build being validated, of an earlier build of
# the same release, and of the last release's builds, from before it was tagged.
RELEASE = 'yuriw-2026-11-30_23:25:55-rados-umbrella-release-distro-default-trial'
EARLIER = 'yuriw-2026-11-13_18:15:40-rados-umbrella-release-distro-default-trial'
LAST = 'yuriw-2026-10-23_17:09:01-rados-umbrella-release-distro-default-trial'
FIRST = 'yuriw-2026-10-14_18:39:24-rados-umbrella-release-distro-default-trial'
OLDER = 'yuriw-2026-09-02_13:40:29-rados-umbrella-release-distro-default-trial'
TAGGED = datetime.datetime(2026, 10, 26, 18, 27, 47)


def builds(page=None):
    return [{'run': run, 'sha1': sha1} for run, sha1 in (
        (RELEASE, 'd84844a3'), (EARLIER, 'e6d28e5a'), (LAST, '23399904'), (FIRST, '8ecd7c9a'),
        (OLDER, '24c0a601'))]


def release_jobs(run):
    return [Job(run, '1', 'fail', HINFO, LAGGY),
            Job(run, '2', 'pass', 'rados/basic', ''),
            Job(run, '3', 'pass', 'rados/basic/{tasks/x}', ''),
            Job(run, '4', 'dead', 'rados/thrash/{workloads/radosbench}', 'timeout')]


class TestBaseline(unittest.TestCase):
    def test_names(self):
        self.assertEqual(baseline.parts(RUN), (datetime.date(2026, 10, 12), 'rados',
                                               'wip-bharath7-testing-20261012.100201-main',
                                               'trial'))
        self.assertIsNone(baseline.parts('not-a-run'))
        for branch, base in (('wip-bharath7-testing-20261012.100201-main', 'main'),
                             ('wip-yuri12-testing-20261020.153859-squid', 'squid'),
                             ('wip-bharath5-testing-2026-06-27-0520', 'main'),
                             ('tentacle', 'tentacle'),
                             # A release's own branch is its release's, not main's.
                             ('umbrella-release', 'umbrella'),
                             ('tentacle-release', 'tentacle'),
                             ('squid-release', 'squid')):
            self.assertEqual(baseline.base_of(branch), base)
        # The random facets differ between runs; the test is the same.
        self.assertEqual(baseline.test_of(HINFO), 'rados/singleton/ all/ec-inconsistent-hinfo')
        self.assertEqual(baseline.test_of(HINFO.replace('classic', 'connectivity')),
                         baseline.test_of(HINFO))
        self.assertEqual(baseline.test_of('rados/basic'), 'rados/basic')

    def test_the_base_branchs_failures(self):
        pages = []

        def list_runs(page):
            pages.append(page)
            return [MAIN, RUN, OLD, SMITHI]

        near = baseline.runs(RUN, list_runs)
        self.assertEqual(pages, ['https://pulpito.ceph.com/?branch=main&suite=rados'])
        self.assertEqual(near, [MAIN])
        listed = []

        def list_jobs(run):
            listed.append(run)
            return [Job(run, '1', 'fail', HINFO.replace('classic', 'connectivity'),
                        LAGGY.replace('osd.3', 'osd.5')),
                    Job(run, '2', 'pass', 'rados/basic', ''),
                    Job(run, '3', 'dead', 'rados/thrash/{workloads/radosbench}', 'timeout')]

        cache = tempfile.mkdtemp()
        for _ in range(2):
            failed = baseline.failures(near, list_jobs, cache)
        self.assertEqual(listed, [MAIN])
        self.assertEqual(sorted(failed), ['rados/singleton/ all/ec-inconsistent-hinfo',
                                          'rados/thrash/ workloads/radosbench'])
        r = Result(Job(RUN, '9', 'fail', HINFO, LAGGY))
        baseline.compare(r, failed, 'main')
        self.assertEqual(r.baseline, [(MAIN, '1', True)])
        self.assertIn(f'main failed this test the same way, so the PRs under test did not '
                      f'cause it: {MAIN}/1', r.notes)
        r = Result(Job(RUN, '8', 'fail', 'rados/thrash/{workloads/radosbench x/y}', 'crashed'))
        baseline.compare(r, failed, 'main')
        self.assertEqual(r.notes, [f'main also failed this test, but in a different way: {MAIN}/3'])


CRIMSON = ('fs/functional/{clusters/1a3s mount/kclient/{mount} osd_type/crimson/{crimson_osd_type} '
           'tasks/auto-repair}')
CLASSIC = CRIMSON.replace('osd_type/crimson', 'osd_type/classic')
PEER = 'vshankar-2026-12-12_10:55:05-fs-wip-vshankar-testing-20261211.152035-distro-default-trial'
SHARES = 'vshankar-2026-12-11_17:21:58-fs-wip-vshankar-testing-20261211.152035-distro-default-trial'
TESTS = 'vshankar-2026-12-10_06:16:42-fs-wip-vshankar-testing-20261210.040859-distro-default-trial'
FS = 'vshankar-2026-12-13_14:18:27-fs-wip-vshankar-testing-20261213.094633-distro-default-trial'


class TestOtherTestingBranches(unittest.TestCase):
    def test_the_runs_of_other_testing_branches_with_none_of_the_changes(self):
        rows = [{'run': run, 'sha1': sha1, 'queued': queued, 'waiting': 0, 'running': 0}
                for run, sha1, queued in (
                    ('pdonnell-2026-12-14_00:49:06-fs-wip-pdonnell-testing-20261212.001439-'
                     'main-distro-default-trial', 'busy', 305),
                    (FS, 'mine', 0), (PEER, 'peer', 0), (SHARES, 'shares', 0),
                    (TESTS, 'tests', 0),
                    ('yuriw-2026-12-11_22:07:29-fs-squid-release-distro-default-trial', 'sq', 0),
                    ('mattywilliams-2026-12-11_09:26:22-fs-main-distro-default-trial', 'main', 0),
                    ('vshankar-2026-11-20_06:16:42-fs-wip-old-distro-default-trial', 'old', 0))]
        changes = {'mine': {'mds: fix': ['src/mds/MDCache.cc'],
                            'test: re-enable': ['src/test/libcephfs/snapdiff.cc']},
                   'peer': {'osd: other': ['src/osd/OSD.cc']},
                   'shares': {'mds: fix': ['src/mds/MDCache.cc']},
                   'tests': {'test: re-enable': ['src/test/libcephfs/snapdiff.cc']}}
        near = baseline.peer_runs(FS, rows, changes.get)
        # Not one still queued, of a release's branch or the base itself, too old, or with
        # a change under test to the product; one that shares a change to a test is kept.
        self.assertEqual(near, {PEER: set(), TESTS: {'src/test/libcephfs/snapdiff.cc'}})
        # A run whose own changes are not known has nothing to compare.
        self.assertEqual(baseline.peer_runs(FS, rows, lambda sha1: None), {})

        failed = {baseline.test_of(CRIMSON): [(PEER, '1', LAGGY), (TESTS, '2', LAGGY)]}
        r = Result(Job(FS, '9', 'fail', CRIMSON, LAGGY))
        baseline.compare_peers(r, failed, near)
        self.assertEqual(r.peers, [(PEER, '1', True), (TESTS, '2', True)])
        self.assertIn('2 of the 2 runs of other testing branches', r.notes[0])
        # A run that shares a change to a file the job ran says nothing of it.
        r = Result(Job(FS, '9', 'fail', CRIMSON, LAGGY),
                   suspects=[('PR #1', 'src/test/libcephfs/snapdiff.cc')])
        baseline.compare_peers(r, failed, near)
        self.assertEqual(r.peers, [(PEER, '1', True)])

    def test_a_kind_of_job_that_fails_often(self):
        def list_jobs(run):
            return ([Job(run, str(n), 'fail' if n % 2 else 'pass', CRIMSON, 'x')
                     for n in range(20)] +
                    [Job(run, str(n), 'fail' if n == 20 else 'pass', CLASSIC, 'x')
                     for n in range(20, 60)])
        rates = baseline.facet_rates([PEER], list_jobs)
        self.assertEqual(rates['osd_type/crimson'], (10, 20))
        self.assertEqual(rates[None], (11, 60))
        r = Result(Job(FS, '9', 'dead', CRIMSON, 'hit max job timeout'))
        baseline.often(r, rates, 'the runs compared with')
        self.assertEqual(r.often, 'osd_type/crimson')
        self.assertEqual(r.notes, ['jobs with osd_type/crimson failed 10 of 20 (50%) in the '
                                   'runs compared with, against 2% of the others: they fail '
                                   'often, whatever is tested'])
        r = Result(Job(FS, '9', 'fail', CLASSIC, 'x'))
        baseline.often(r, rates, 'the runs compared with')
        self.assertEqual((r.often, r.notes), ('', []))

    def test_a_new_test_is_not_compared(self):
        r = Result(Job(FS, '9', 'fail', CRIMSON, LAGGY), new_test=[('PR #1', 'qa/x.sh', 'x')])
        baseline.compare(r, {baseline.test_of(CRIMSON): [(PEER, '1', LAGGY)]}, 'main')
        self.assertEqual((r.baseline, r.notes), ([(PEER, '1', False)], []))


class TestTheLastRelease(unittest.TestCase):
    def test_a_releases_own_run_is_compared_with_the_last_releases_runs(self):
        pages, asked = [], []

        def listed(page):
            pages.append(page)
            return builds()

        def release_of(sha1):
            asked.append(sha1)
            return 'v21.2.0', TAGGED

        # Those of its branch from before v21.2.0 was tagged, within DAYS of the last:
        # not the earlier build of its own release, nor older releases'.
        self.assertEqual(baseline.last_release(RELEASE, listed, release_of),
                         ('v21.2.0', [LAST, FIRST]))
        self.assertEqual(pages, ['https://pulpito.ceph.com/?branch=umbrella-release&suite=rados'])
        self.assertEqual(asked, ['d84844a3'])
        self.assertEqual(baseline.release_branch('umbrella-release'), 'umbrella')
        self.assertIsNone(baseline.release_branch('wip-yuri-testing-umbrella'))
        # Not for a run of any other branch, nor one whose build's version is unknown.
        self.assertIsNone(baseline.last_release(RUN, listed, release_of))
        self.assertIsNone(baseline.last_release(RELEASE, listed, lambda sha1: None))
        self.assertIsNone(baseline.last_release(RELEASE, lambda page: [], release_of))

    def test_whether_a_failure_is_new_since_the_last_release(self):
        failed = baseline.failures([LAST], release_jobs)
        passed = baseline.passes([LAST], release_jobs)
        self.assertEqual(passed, {'rados/basic': 1, 'rados/basic/ tasks/x': 1})

        def compared(description, reason):
            r = Result(Job(RELEASE, '9', 'fail', description, reason))
            baseline.compare(r, failed, 'v21.2.0', passed)
            return r

        r = compared(HINFO, LAGGY)
        self.assertEqual(r.notes, ["v21.2.0's own runs failed this test the same way, so it "
                                   f"is not new since v21.2.0: {LAST}/1"])
        self.assertEqual(r.new_since, '')
        r = compared('rados/thrash/{workloads/radosbench}', 'crashed')
        self.assertEqual(r.notes, ["v21.2.0's own runs also failed this test, but in a "
                                   f"different way: {LAST}/4"])
        r = compared('rados/basic', 'crashed')
        self.assertEqual(r.notes, ['new since v21.2.0: its own runs passed this test once'])
        self.assertEqual(r.new_since, 'v21.2.0')
        self.assertEqual(report.new_since([compared(HINFO, LAGGY), r]),
                         "New since v21.2.0, whose own runs passed these jobs' tests: 9.")
        self.assertIsNone(report.new_since([compared(HINFO, LAGGY)]))
        r = compared('rados/upgrade', 'crashed')
        self.assertEqual(r.notes, ["v21.2.0's own runs did not run this test, so whether it "
                                   'is new since then is not known'])
        self.assertEqual(r.new_since, '')

    def test_the_triage_is_given_the_last_releases_runs(self):
        triage, said = SimpleNamespace(base=None, base_failures={}, base_passes=None), []
        with mock.patch.object(cli, 'list_builds', builds), \
                mock.patch.object(cli, 'list_jobs', release_jobs), \
                mock.patch.object(cli, 'release_of_build', lambda sha1, git_dir: ('v21.2.0',
                                                                                  TAGGED)):
            header = cli.compare_with_base(triage, RELEASE, tempfile.mkdtemp(), said.append)
        self.assertEqual(header, [f'Compared with the last release, v21.2.0: 2 runs of its own '
                                  f'branch from before it was tagged, which failed 4 jobs: '
                                  f'{LAST}, {FIRST}', ''])
        self.assertEqual((triage.base, triage.base_passes['rados/basic']), ('v21.2.0', 2))

    def test_other_testing_branches_are_listed_from_the_dbs_pulpito(self):
        # compare_with_peers once named a constant the core no longer has: every review of
        # a testing branch's run failed while it loaded.
        triage, said, asked = SimpleNamespace(base_failures={}), [], []

        def listed(url):
            asked.append(url)
            return []
        run = ('yuriw-2026-12-12_01:25:15-rados-wip-yuri6-testing-20261211.211742-main-'
               'distro-default-trial')
        with mock.patch.object(cli, 'list_builds', listed), \
                mock.patch.object(cli, 'list_jobs', lambda *a, **k: []):
            self.assertEqual(cli.compare_with_peers(triage, run, tempfile.mkdtemp(),
                                                    said.append, tempfile.mkdtemp()), [])
        self.assertEqual(asked, [f'{places.pulpito()}/?suite=rados'])

    def test_without_the_last_releases_runs_its_base_branchs_are_used(self):
        triage, said = SimpleNamespace(base=None, base_failures={}, base_passes=None), []
        with mock.patch.object(cli, 'list_builds', builds), \
                mock.patch.object(cli, 'list_runs', lambda page: []), \
                mock.patch.object(cli, 'release_of_build', lambda sha1, git_dir: None):
            self.assertEqual(cli.compare_with_base(triage, RELEASE, tempfile.mkdtemp(),
                                                   said.append), [])
        self.assertIn('the version this build was made after is not known', said[0])
        self.assertIsNone(triage.base_passes)

    def test_a_builds_release_from_git(self):
        repo = tempfile.mkdtemp()

        def git(*argv):
            return subprocess.run(['git', '-C', repo, '-c', 'user.name=t', '-c',
                                   'user.email=t@example.com', *argv], check=True,
                                  capture_output=True, text=True).stdout.strip()
        git('init', '-q')
        git('commit', '-q', '--allow-empty', '-m', 'release')
        git('tag', '-a', 'v21.2.0', '-m', 'v21.2.0')
        git('commit', '-q', '--allow-empty', '-m', 'a backport')
        sha1 = git('rev-parse', 'HEAD')
        version, when = cli.release_of_build(sha1, repo)
        self.assertEqual(version, 'v21.2.0')
        self.assertLess(abs((datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) -
                             when).total_seconds()), 300)

    def test_a_builds_release_from_shaman_and_github(self):
        with mock.patch.object(cli, 'build_version', return_value='21.2.0-321-gd84844a3'), \
                mock.patch.object(cli, 'tag_date', return_value=TAGGED) as tagged:
            self.assertEqual(cli.release_of_build('d84844a3', None), ('v21.2.0', TAGGED))
        tagged.assert_called_once_with('v21.2.0')
        with mock.patch.object(cli, 'build_version', return_value=None):
            self.assertIsNone(cli.release_of_build('d84844a3', os.devnull))


if __name__ == '__main__':
    unittest.main()
