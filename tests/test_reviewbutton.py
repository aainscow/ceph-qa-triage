"""The run page has a tab to review the run, when serve serves it."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from fakes import RUN  # noqa: E402

from qa_triage import runpage  # noqa: E402


class TestRunPage(unittest.TestCase):
    ENTRY = {'run': RUN, 'job': '1', 'status': 'fail', 'description': 'rados/x', 'reason': 'r',
             'verdict': 'new', 'problem': None, 'path': [], 'notes': [], 'sure': False,
             'suspects': [], 'blamed': [], 'baseline': [], 'tree': None}

    def test_the_review_tab_is_there_only_when_served(self):
        served = runpage.render([self.ENTRY], run=RUN, editable=True)
        self.assertIn('data-pane="review"', served)
        self.assertIn(f'href="/review/{RUN.replace(":", "%3A")}"', served)
        self.assertNotIn('data-pane="review"', runpage.render([self.ENTRY], run=RUN))
        self.assertNotIn('/review/', runpage.render([self.ENTRY], run=RUN))


if __name__ == '__main__':
    unittest.main()
