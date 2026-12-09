"""The records in a folder for each suite."""
import os
import tempfile
import unittest

import yaml

from qa_triage import db

RADOS = 'someone-2026-11-04_10:00:00-rados-wip-x-distro-default-trial'
FS = 'someone-2026-12-07_10:00:00-fs-wip-y-distro-default-trial'


def record(pid, examples=(), **more):
    return dict({'id': pid, 'tracker': f'https://tracker.ceph.com/issues/{pid}',
                 'title': f'problem {pid}', 'kind': 'product', 'match': {'reason': 'x'},
                 'confirm': [{'file': 'teuthology.log', 'pattern': 'y'}],
                 'examples': list(examples)}, **more)


class TestFolders(unittest.TestCase):
    def setUp(self):
        self.top = tempfile.TemporaryDirectory()
        self.addCleanup(self.top.cleanup)
        self.problems = os.path.join(self.top.name, 'problems')
        for folder, data in (('rados', record('1', [f'{RADOS}/1', f'{FS}/2', f'{RADOS}/3'])),
                             ('', record('2', [f'{FS}/4'])),
                             ('no-suite', record('3'))):
            os.makedirs(os.path.join(self.problems, folder), exist_ok=True)
            with open(os.path.join(self.problems, folder, f'{data["id"]}-p.yaml'), 'w') as f:
                yaml.safe_dump(data, f)

    def test_loaded_from_every_folder(self):
        problems = {p.id: p for p in db.load(self.problems)}
        self.assertEqual(sorted(problems), ['1', '2', '3'])
        self.assertEqual(db.folder(problems['1']), 'rados')
        self.assertEqual(db.folder(problems['3']), db.NO_SUITE)
        self.assertEqual(db.where(self.problems, problems['1']), 'rados/1-p.yaml')
        self.assertEqual(sorted(db.files(self.problems)),
                         ['2-p.yaml', 'no-suite/3-p.yaml', 'rados/1-p.yaml'])

    def test_misplaced_and_tidied(self):
        problems = db.load(self.problems)
        self.assertEqual([(p.id, f) for p, f in db.misplaced(self.problems, problems)],
                         [('2', ['fs'])])
        self.assertEqual(db.tidy(self.problems, problems), [('2-p.yaml', 'fs/2-p.yaml')])
        self.assertEqual(db.misplaced(self.problems, db.load(self.problems)), [])

    def test_a_record_seen_in_two_suites_may_stay_in_either(self):
        # Record 1 is in rados, the suite most of its examples ran; fs is one of them too.
        os.makedirs(os.path.join(self.problems, 'fs'))
        os.rename(os.path.join(self.problems, 'rados', '1-p.yaml'),
                  os.path.join(self.problems, 'fs', '1-p.yaml'))
        self.assertNotIn('1', [p.id for p, _ in db.misplaced(self.problems,
                                                              db.load(self.problems))])


if __name__ == '__main__':
    unittest.main()
