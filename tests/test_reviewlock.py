"""The lock that gives a run's review one owner (review.hold), taken by the terminal's
review too."""

import argparse
import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from fakes import RUN  # noqa: E402

from qa_triage import cli, review  # noqa: E402


class TestLock(unittest.TestCase):
    def setUp(self):
        self.out = tempfile.mkdtemp(prefix='qa_triage-lock-')
        self.addCleanup(shutil.rmtree, self.out)

    def test_one_holder_at_a_time(self):
        first = review.hold(self.out, 'browser')
        self.assertIsNotNone(first)
        self.assertIsNone(review.hold(self.out))
        found = review.holder(self.out)
        self.assertEqual((found['who'], found['pid']), ('browser', os.getpid()))
        self.assertIn('in the browser', review.held_by(self.out))
        first.close()
        second = review.hold(self.out)
        self.assertIsNotNone(second)
        self.assertEqual(review.holder(self.out)['who'], 'terminal')
        second.close()

    def test_a_failed_try_leaves_what_the_holder_wrote(self):
        first = review.hold(self.out, 'browser')
        self.addCleanup(first.close)
        review.hold(self.out)
        self.assertEqual(review.holder(self.out)['who'], 'browser')

    def args(self):
        return argparse.Namespace(run=RUN, out=self.out, judge='none', analyst=None,
                                  settings={'agents': {}}, cache=self.out)

    def made(self):
        """What cli.reviewing gives: a review of the run, and its load."""
        return SimpleNamespace(session=SimpleNamespace(run=RUN, out=self.out)), mock.Mock()

    def test_the_terminal_review_refuses_a_run_open_elsewhere(self):
        lock = review.hold(self.out, 'browser')
        self.addCleanup(lock.close)
        said = io.StringIO()
        with mock.patch.object(cli, 'reviewing', return_value=self.made()), \
                mock.patch.object(cli, 'review_run', side_effect=AssertionError('opened')), \
                contextlib.redirect_stderr(said):
            self.assertEqual(cli.cmd_review(self.args(), []), 1)
        self.assertIn(f'The review of {RUN} is open elsewhere (in the browser', said.getvalue())
        self.assertIn('): close it there first.', said.getvalue())

    def test_the_terminal_review_holds_the_lock_until_it_ends(self):
        def during(*a):
            self.assertIsNone(review.hold(self.out))
            self.assertEqual(review.holder(self.out)['who'], 'terminal')
            return 0
        with mock.patch.object(cli, 'reviewing', return_value=self.made()), \
                mock.patch.object(cli, 'review_run', side_effect=during):
            self.assertEqual(cli.cmd_review(self.args(), []), 0)
        again = review.hold(self.out)
        self.assertIsNotNone(again)
        again.close()


if __name__ == '__main__':
    unittest.main()
