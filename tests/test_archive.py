import contextlib
import gzip
import io
import os
import re
import subprocess
import tempfile
import unittest

import yaml

from fakes import RUN, FakeFiles, job

from qa_triage.checkout import CEPH_CI, check_out, versions
from qa_triage.sources import ArchiveError, JobFiles, SshJobFiles, job_files, parse_archive

# Runs here the command that ssh would run on the host ($1).
FAKE_SSH = ['sh', '-c', 'exec sh -c "$2"', 'ssh']
LOG = ['2026-10-22T20:43:15.676 INFO: starting', 'progress 1%\rprogress 100%',
       "FAILED: assert backfillfull < 0.9", 'done']


class TestSshArchive(unittest.TestCase):
    def setUp(self):
        self.top = tempfile.mkdtemp(prefix='qa_triage-archive-')
        log = os.path.join(self.top, RUN, '1', 'remote', 'h1', 'log')
        os.makedirs(log)
        with open(os.path.join(self.top, RUN, '1', 'teuthology.log'), 'w', newline='') as f:
            f.write('\n'.join(LOG) + '\n')
        for i in range(3):
            with gzip.open(os.path.join(log, f'ceph-osd.{i}.log.gz'), 'wt') as f:
                f.write(''.join(f'osd.{i} line {n}\n' for n in range(1, 1001)))
        # A job that dies can leave a .gz file cut short.
        data = gzip.compress(''.join(f'mon line {n}\n' for n in range(1, 50001)).encode())
        with open(os.path.join(log, 'ceph-mon.a.log.gz'), 'wb') as f:
            f.write(data[:len(data) // 2])
        self.files = SshJobFiles(job('1'), 'host', self.top, ssh=FAKE_SSH)

    def test_glob(self):
        osds = self.files.glob('remote/*/log/ceph-osd.*.log.gz')
        self.assertEqual([rel for rel, _ in osds],
                         [f'remote/h1/log/ceph-osd.{i}.log.gz' for i in range(3)])
        self.assertEqual(self.files.glob('*'),
                         [('teuthology.log', len('\n'.join(LOG)) + 1)])

    def test_search(self):
        hits = self.files.search('remote/*/log/ceph-osd.*.log.gz', re.compile(r'line 7\d\d$'),
                                 max_hits=2)
        self.assertEqual([(os.path.basename(h.file), h.line, h.text) for h in hits],
                         [(f'ceph-osd.{i}.log.gz', n, f'osd.{i} line {n}')
                          for i in range(3) for n in (700, 701)])
        # Lines end only at \n, as for downloaded files.
        [hit] = self.files.search('teuthology.log', re.compile(r'assert backfillfull < 0\.9'))
        self.assertEqual((hit.line, hit.text), (3, LOG[2]))
        self.assertEqual(self.files.search('none*', re.compile('x')), [])

    def test_reading(self):
        self.assertEqual(list(self.files.lines('teuthology.log')), LOG)
        self.assertEqual(len(list(self.files.lines('remote/h1/log/ceph-osd.2.log.gz'))), 1000)
        cut = list(self.files.lines('remote/h1/log/ceph-mon.a.log.gz'))
        self.assertTrue(0 < len(cut) < 50000)
        self.assertEqual(cut[0], 'mon line 1')
        [hit] = self.files.search('remote/h1/log/ceph-mon.a.log.gz', re.compile(r'line 3$'))
        self.assertEqual(hit.line, 3)
        self.assertEqual(self.files.text('teuthology.log', 10), LOG[0][:10])
        self.assertEqual(self.files.text('summary.yaml'), '')
        with self.assertRaisesRegex(ArchiveError, 'outside the job directory'):
            self.files.text('../../x')

    def test_missing_job(self):
        files = SshJobFiles(job('2'), 'host', self.top, ssh=FAKE_SSH)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(files.glob('teuthology.log'), [])
        self.assertEqual(err.getvalue(), f'warning: host has no {self.top}/{RUN}/2\n')

    def test_unreachable_host(self):
        files = SshJobFiles(job('1'), 'host', self.top,
                            ssh=['sh', '-c', 'echo "ssh: connect to host: Operation timed '
                                             'out" >&2; exit 255', 'ssh'])
        with self.assertRaisesRegex(ArchiveError, r'cannot reach host over ssh \(ssh: '
                                                  r'connect to host: Operation timed out\): '
                                                  r'connect to the VPN.*https'):
            files.glob('*')
        with self.assertRaisesRegex(ArchiveError, 'cannot reach host'):
            list(files.lines('teuthology.log'))

    def test_settings(self):
        self.assertEqual(parse_archive('trial200:/a'), ('trial200', '/a'))
        for wrong in ('trial200', 'trial200:a', ':/a', '-oProxyCommand=x:/a'):
            with self.assertRaises(ValueError):
                parse_archive(wrong)
        self.assertIsInstance(job_files(job('1'), 'https', self.top), JobFiles)
        files = job_files(job('1'), 'trial200:/a', self.top)
        self.assertEqual((files.host, files.root), ('trial200', f'/a/{RUN}/1'))
        self.assertIn(f'ControlPath={self.top}/ssh-%C', files.ssh)


ENV = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t',
           GIT_COMMITTER_EMAIL='t@t', GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')


def git(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], check=True, capture_output=True,
                          text=True, env=ENV).stdout.strip()


def commit(repo, text):
    with open(os.path.join(repo, 'osd.cc'), 'w') as f:
        f.write(text)
    git(repo, 'add', 'osd.cc')
    git(repo, 'commit', '-q', '-m', text)
    return git(repo, 'rev-parse', 'HEAD')


def config(**fields):
    return FakeFiles({'orig.config.yaml': yaml.safe_dump(fields).splitlines()})


class TestCheckout(unittest.TestCase):
    def setUp(self):
        top = tempfile.mkdtemp(prefix='qa_triage-checkout-')
        self.ci, self.clone = os.path.join(top, 'ceph-ci'), os.path.join(top, 'ceph')
        os.makedirs(self.ci)
        git(self.ci, 'init', '-q')
        git(self.ci, 'config', 'uploadpack.allowReachableSHA1InWant', 'true')
        self.old = commit(self.ci, 'v1')
        git(top, 'clone', '-q', self.ci, self.clone)
        # The build under test is only in ceph-ci.
        self.new = commit(self.ci, 'v2')
        self.worktrees = os.path.join(top, 'worktrees')
        self.said = []

    def test_versions(self):
        url = f'file://{self.ci}'
        self.assertEqual(versions(config(sha1=self.new, repo=url, suite_sha1=self.old,
                                         suite_repo='/not/a/url')),
                         {'source': (self.new, url), 'suite': (self.old, CEPH_CI)})
        self.assertEqual(versions(config(sha1=self.new, suite_sha1=self.new)),
                         {'source': (self.new, CEPH_CI)})
        self.assertEqual(versions(config(sha1='main')), {})
        self.assertEqual(versions(FakeFiles({})), {})

    def test_check_out(self):
        url = f'file://{self.ci}'
        files = config(sha1=self.new, repo=url, suite_sha1=self.old, suite_repo=url)
        found = check_out(files, self.clone, self.worktrees, self.said.append)
        self.assertEqual(found, {'source': os.path.join(self.worktrees, self.new),
                                 'suite': os.path.join(self.worktrees, self.old)})
        with open(os.path.join(found['source'], 'osd.cc')) as f:
            self.assertEqual(f.read(), 'v2')
        self.assertEqual([line.split()[0] for line in self.said],
                         ['Fetching', 'Checking', 'Checking'])
        # The worktrees are made once, and shared.
        self.said.clear()
        self.assertEqual(check_out(files, self.clone, self.worktrees, self.said.append), found)
        self.assertEqual(self.said, [])

    def test_what_cannot_be_checked_out_is_left_out(self):
        files = config(sha1='f' * 40, repo=f'file://{self.ci}')
        self.assertEqual(check_out(files, self.clone, self.worktrees, self.said.append), {})
        self.assertIn('Could not check out ffffffffff', self.said[-1])
        self.assertEqual(check_out(files, None, self.worktrees, self.said.append), {})


if __name__ == '__main__':
    unittest.main()
