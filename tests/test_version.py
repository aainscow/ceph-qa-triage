import contextlib
import io
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from triage_core import version

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def commit(repo, when, name='a'):
    """A commit in repo with committer date when (UTC, ISO)."""
    with open(os.path.join(repo, name), 'a') as f:
        f.write('x\n')
    env = dict(os.environ, GIT_COMMITTER_DATE=when, GIT_AUTHOR_DATE=when,
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
    for argv in (['add', '-A'], ['-c', 'user.name=t', '-c', 'user.email=t@localhost',
                                 'commit', '-q', '-m', 'x']):
        subprocess.run(['git', '-C', repo, *argv], check=True, env=env, capture_output=True)


class TestVersion(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix='qa_triage-version-'))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def core(self):
        """A scratch git repository standing for the core's checkout."""
        repo = os.path.join(self.dir, 'core')
        os.makedirs(repo)
        subprocess.run(['git', 'init', '-q', repo], check=True)
        patcher = mock.patch.object(version, 'ROOT', repo)
        patcher.start()
        self.addCleanup(patcher.stop)
        return repo

    def test_parse(self):
        self.assertEqual(version.parse('v1.261214123456'), (1, 261214123456))
        self.assertEqual(version.parse('v2.0'), (2, 0))
        for bad in ('1.2', 'v1', 'v1.x', 'v1.2.3', '', 'V1.2'):
            with self.assertRaisesRegex(ValueError, 'is not a version'):
                version.parse(bad)

    def test_satisfies(self):
        have = 'v1.261214123456'
        self.assertTrue(version.satisfies('v1.261214123456', have))
        self.assertTrue(version.satisfies('v1.261201000000', have))
        self.assertTrue(version.satisfies('v1.0', have))
        self.assertFalse(version.satisfies('v1.261214123457', have))
        # Another major is never satisfied, older or newer.
        self.assertFalse(version.satisfies('v2.0', have))
        self.assertFalse(version.satisfies('v0.1', have))

    def test_the_time_of_head_in_utc(self):
        repo = self.core()
        commit(repo, '2026-12-14T09:08:07+02:00')
        # +02:00 is 07:08:07 UTC; the zone of the person does not matter.
        with mock.patch.dict(os.environ, {'TZ': 'America/New_York'}):
            self.assertEqual(version.version(), f'v{version.MAJOR}.261214070807')

    def test_outside_a_checkout(self):
        plain = os.path.join(self.dir, 'unpacked')
        os.makedirs(plain)
        with mock.patch.object(version, 'ROOT', plain), \
                mock.patch.object(version, 'STAMP', os.path.join(plain, 'VERSION')):
            self.assertEqual(version.version(), 'v1.0')
            with open(version.STAMP, 'w') as f:
                f.write('v1.261201000000\n')
            self.assertEqual(version.version(), 'v1.261201000000')
            with open(version.STAMP, 'w') as f:
                f.write('nonsense\n')
            self.assertEqual(version.version(), 'v1.0')

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = version.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_check_parent(self):
        repo = self.core()
        commit(repo, '2026-12-14T10:00:00+00:00')
        # A root commit has no parent to be later than.
        self.assertEqual(self.run_main('--check-parent')[0], 1)
        commit(repo, '2026-12-14T11:00:00+00:00')
        code, out, _ = self.run_main('--check-parent')
        self.assertEqual((code, 'is later than its parent' in out), (0, True))
        self.assertEqual(self.run_main()[1].strip(), f'v{version.MAJOR}.261214110000')
        # A commit whose time went back, or stood still, fails.
        commit(repo, '2026-12-14T10:30:00+00:00')
        code, _, err = self.run_main('--check-parent')
        self.assertEqual(code, 1)
        self.assertIn('not later than its parent', err)
        commit(repo, '2026-12-14T10:30:00+00:00')
        self.assertEqual(self.run_main('--check-parent')[0], 1)

    def test_the_commands_print_it(self):
        for module in ('qa_triage', 'bug_scrub'):
            p = subprocess.run([os.sys.executable, '-m', module, '--version'], cwd=ROOT,
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertRegex(p.stdout.strip(), rf'^{module} v1\.\d+$')


class TestBehind(unittest.TestCase):
    """version.behind: what the core's checkout lacks of its upstream, as fetched."""

    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix='qa_triage-behind-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.origin = os.path.join(self.dir, 'origin')
        os.makedirs(self.origin)
        self.git('init', '-q', '-b', 'main', self.origin)
        commit(self.origin, '2026-12-01T10:00:00Z')
        self.core = os.path.join(self.dir, 'core')
        self.git('clone', '-q', self.origin, self.core)

    def git(self, *argv):
        subprocess.run(['git', *argv], check=True, capture_output=True,
                       env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull,
                                GIT_CONFIG_NOSYSTEM='1'))

    def test_up_to_date(self):
        self.assertIsNone(version.behind(self.core))

    def test_fetched_but_not_updated(self):
        # As when the launcher's pull fetched, and its rebase failed.
        commit(self.origin, '2026-12-02T10:00:00Z')
        commit(self.origin, '2026-12-03T10:00:00Z')
        self.assertIsNone(version.behind(self.core))
        self.git('-C', self.core, 'fetch', '-q', 'origin')
        self.assertEqual(version.behind(self.core), (2, 'origin/main'))
        self.git('-C', self.core, 'merge', '-q', '--ff-only', 'origin/main')
        self.assertIsNone(version.behind(self.core))

    def test_a_commit_of_its_own_on_top(self):
        # A feature request committed in the core is not lacking anything.
        commit(self.core, '2026-12-02T10:00:00Z', 'mine')
        self.assertIsNone(version.behind(self.core))

    def test_no_upstream_or_no_checkout_of_its_own(self):
        commit(self.origin, '2026-12-02T10:00:00Z')
        self.git('-C', self.core, 'fetch', '-q', 'origin')
        self.git('-C', self.core, 'checkout', '-q', '-b', 'work')
        self.assertIsNone(version.behind(self.core))
        inside = os.path.join(self.core, 'sub')
        os.makedirs(inside)
        self.assertIsNone(version.behind(inside))
        self.assertIsNone(version.behind(os.path.join(self.dir, 'nowhere')))


class TestStaleCore(unittest.TestCase):
    """cli.stale_core: said before the full screen opens, as the launcher's line is not."""

    def setUp(self):
        from qa_triage import cli
        self.cli = cli
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop('QA_TRIAGE_NO_UPDATE_CHECK', None)

    def said(self, behind, tty):
        err = io.StringIO()
        stdin = mock.Mock(isatty=lambda: tty)
        with mock.patch.object(version, 'behind', return_value=behind), \
                mock.patch('builtins.input', return_value='') as asked, \
                contextlib.redirect_stderr(err):
            told = self.cli.stale_core(stdin)
        return told, err.getvalue(), asked.called

    def test_behind_at_a_terminal_waits_for_enter(self):
        told, err, asked = self.said((3, 'origin/main'), True)
        self.assertTrue(told)
        self.assertIn('is 3 commits behind origin/main: it could not be updated', err)
        self.assertIn('pull --rebase', err)
        self.assertTrue(asked)

    def test_behind_not_at_a_terminal_only_says_so(self):
        told, err, asked = self.said((1, 'origin/main'), False)
        self.assertTrue(told)
        self.assertIn('is 1 commit behind origin/main', err)
        self.assertFalse(asked)

    def test_up_to_date_says_nothing(self):
        self.assertEqual(self.said(None, True), (False, '', False))

    def test_turned_off(self):
        os.environ['QA_TRIAGE_NO_UPDATE_CHECK'] = '1'
        with mock.patch.object(version, 'behind', side_effect=AssertionError('checked')):
            self.assertFalse(self.cli.stale_core(mock.Mock(isatty=lambda: True)))

    def test_said_before_the_review_screen_opens(self):
        order = []
        args = mock.Mock(plain=False)
        with mock.patch.object(self.cli, 'stale_core', lambda: order.append('stale')), \
                mock.patch.object(self.cli.tui, 'run',
                                  lambda r, l, leave=None: order.append('screen') or ''), \
                mock.patch('sys.stdout', mock.Mock(isatty=lambda: True)):
            try:
                self.cli.review_run(args, mock.Mock(), None)
            except Exception:  # noqa: BLE001 - only the order matters here
                pass
        self.assertEqual(order[:2], ['stale', 'screen'])


if __name__ == '__main__':
    unittest.main()
