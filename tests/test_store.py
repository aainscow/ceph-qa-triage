"""The records in a folder for each suite, and the SQLite database made of the library
and of the runs triaged here."""
import json
import os
import sqlite3
import tempfile
import unittest

import yaml

from qa_triage import db, marks, store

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


class TestStore(unittest.TestCase):
    def test_build_and_query(self):
        with tempfile.TemporaryDirectory() as top:
            problems = os.path.join(top, 'problems', 'rados')
            os.makedirs(problems)
            with open(os.path.join(problems, '1-p.yaml'), 'w') as f:
                yaml.safe_dump(record('1', [f'{RADOS}/1', f'{FS}/2'],
                                      fixes=[{'pr': 'https://github.com/ceph/ceph/pull/7',
                                              'branch': 'main', 'fixed_in': 'v21.0.0-1'}],
                                      also=['9']), f)
            labels = os.path.join(top, 'labels')
            os.makedirs(labels)
            with open(os.path.join(labels, 'a.yaml'), 'w') as f:
                yaml.safe_dump({'run': FS, 'jobs': {2: {'problem': '1', 'by': 'Xiubo',
                                                        'what': 'known'}}}, f)
            runs = os.path.join(top, 'runs')
            os.makedirs(os.path.join(runs, FS))
            with open(os.path.join(runs, FS, 'results.json'), 'w') as f:
                json.dump([{'run': FS, 'job': 2, 'status': 'fail', 'verdict': 'new',
                            'reason': 'boom'}], f)
            mark, _ = marks.check('known', ['https://tracker.ceph.com/issues/1'], by='Xiubo')
            marks.save(os.path.join(runs, FS), ['2'], mark)
            path = os.path.join(top, 'cache', store.FILE)
            counts = store.build(path, db.load(os.path.join(top, 'problems')),
                                 os.path.join(top, 'problems'), labels, None, runs)
            self.assertEqual(counts['records'], 1)
            self.assertEqual(counts['examples'], 2)
            self.assertEqual(counts['marks'], 1)
            columns, rows = store.query(path, 'SELECT id, suite, folder, file, fixes, '
                                              'last_seen FROM records')
            self.assertEqual(rows, [('1', 'fs', 'rados', 'rados/1-p.yaml', 1, '2026-12-07')])
            self.assertEqual(store.query(path, 'SELECT suite, jobs FROM record_suites '
                                               'ORDER BY suite')[1], [('fs', 1), ('rados', 1)])
            self.assertEqual(store.query(path, 'SELECT problem, what, suite FROM settled')[1],
                             [('1', 'known', 'fs')])
            self.assertEqual(store.query(path, 'SELECT job, verdict, mark FROM results')[1],
                             [('2', 'new', 'known')])
            self.assertEqual(store.query(path, 'SELECT suite, records FROM suites')[1],
                             [('fs', 1)])
            # Read only.
            with self.assertRaises(sqlite3.OperationalError):
                store.query(path, 'DELETE FROM records')
            # Made again, from the files as they are now.
            os.remove(os.path.join(problems, '1-p.yaml'))
            store.build(path, [], os.path.join(top, 'problems'), labels, None, runs)
            self.assertEqual(store.query(path, 'SELECT COUNT(*) FROM records')[1], [(0,)])

    def test_table(self):
        self.assertEqual(store.table(['a', 'bb'], [(1, None), ('x' * 70, 'y')], most=5),
                         ['a      bb', '-----  --', '1', 'xxxx…  y'])


if __name__ == '__main__':
    unittest.main()
