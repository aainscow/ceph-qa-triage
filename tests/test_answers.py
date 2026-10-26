import os
import tempfile
import unittest

import yaml

from fakes import RUN, job

from qa_triage import answers

WIKI = """h1. MAIN

h3. https://tracker.ceph.com/issues/81368

Failures, unrelated:
# ['631086'] - https://tracker.ceph.com/issues/80986 - rados/test.sh: LibRadosIoECPP
# ['631092', '631262'] - https://tracker.ceph.com/issues/81857 - qa/mgr/dashboard: times out

h3. https://tracker.ceph.com/issues/81211

597567, 597303 - https://tracker.ceph.com/issues/81515 - see https://tracker.ceph.com/issues/1
1. https://tracker.ceph.com/issues/79831 - no jobs on this line
"""


class TestAnswers(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(answers.parse(WIKI), {
            '81368': {'631086': '80986', '631092': '81857', '631262': '81857'},
            '81211': {'597567': '81515', '597303': '81515'}})

    def test_gather_and_write(self):
        sections = answers.parse(WIKI)
        trackers = {'81368': {'custom_fields': [{'name': 'QA Runs', 'value': 'wip-a'}]},
                    '81211': {'custom_fields': [{'name': 'QA Runs', 'value': 'wip-b wip-c'}]}}
        runs = {'wip-a': ['run-a1', 'run-a2'], 'wip-b': ['run-b'], 'wip-c': ['run-c']}
        jobs = {'run-a1': ['631086'], 'run-a2': ['631092', '631262'], 'run-b': [],
                'run-c': ['597567']}
        said = []
        found = answers.gather(sections, trackers.__getitem__,
                               lambda url: runs[url.split('branch=')[1]],
                               lambda run: [job(j) for j in jobs[run]], said.append)
        self.assertEqual(found, {'run-a1': {'631086': '80986'},
                                 'run-a2': {'631092': '81857', '631262': '81857'},
                                 'run-c': {'597567': '81515'}})
        self.assertEqual(said[1], 'QA tracker 81211: 1 of 2 jobs found in the runs of wip-b, '
                                  'wip-c')
        directory = tempfile.mkdtemp(prefix='qa_triage-answers-')
        answers.write({RUN: {'631086': '80986'}}, directory)
        with open(os.path.join(directory, 'index.yaml')) as f:
            index = yaml.safe_load(f)
        with open(os.path.join(directory, index[RUN])) as f:
            self.assertEqual(yaml.safe_load(f), {631086: 80986})


if __name__ == '__main__':
    unittest.main()
