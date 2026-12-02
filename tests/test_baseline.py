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
