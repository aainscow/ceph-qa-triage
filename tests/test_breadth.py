import os
import unittest.mock
import re
import tempfile
import unittest

from qa_triage import breadth, memory
from qa_triage.db import Check, Problem

RUN = 'someone-2026-10-12_23:32:34-rados-wip-test-main-distro-default-trial'
OLD = 'someone-2026-09-01_10:00:00-rados-wip-test-main-distro-default-trial'


def result(job, path, keys, conclusive=True):
    return {'job': job, 'reason': 'failed', 'status': 'fail',
            'tree': {'path': path, 'keys': keys, 'conclusive': conclusive}}


def problem(pid, tree, pattern='x'):
    return Problem(id=pid, tracker=f'https://tracker.ceph.com/issues/{pid}',
                   title=f'problem {pid}', kind='', match={},
                   confirm=[Check('teuthology.log', re.compile(pattern))], trees=(tree,),
                   examples=[f'{RUN}/1'])


class TestBreadth(unittest.TestCase):
    def setUp(self):
        self.addCleanup(breadth.STATS.clear)
        # Two runs: the leaf cluster-log/message has jobs people placed in three
        # issues, two of them under one signature, which the tree cannot tell apart.
        self.triaged = [
            (RUN, {'1': '100', '2': '200', '3': '300'},
             [result('1', 'cluster-log/message', ['WRN full']),
              result('2', 'cluster-log/message', ['WRN full']),
              result('3', 'cluster-log/message', ['ERR slow']),
              result('4', 'crash/assert', [], conclusive=False)]),
            (OLD, {'7': '100'}, [result('7', 'cluster-log/message', ['WRN full'])])]
        self.jobs = {}
        self.found = memory.build(self.triaged, jobs=self.jobs)

    def test_the_memory_keeps_the_jobs_people_placed(self):
        signature = 'cluster-log/message | WRN full'
        self.assertEqual(self.found[RUN][signature], {'100': 1, '200': 1})
        self.assertEqual(self.jobs[RUN][signature], {'100': ['1'], '200': ['2']})
        directory = tempfile.mkdtemp(prefix='qa_triage-memory-')
        memory.write(directory, self.found, {'100': 'full ratios'}, self.jobs)
        # The memory reads as it did: the jobs are beside its counts.
        self.assertEqual(memory.load(directory)[signature], {'100': 2, '200': 1})

    def test_how_often_each_path_is_taken_and_how_broad_its_leaf_is(self):
        stats = breadth.tree_stats(self.triaged, self.found)
        self.assertEqual(stats[''], {'through': 5, 'ended': 0, 'conclusive': 0,
                                     'last': '2026-10-12', 'issues': 0, 'mixed': 0})
        self.assertEqual(stats['cluster-log']['through'], 4)
        leaf = stats['cluster-log/message']
        self.assertEqual((leaf['ended'], leaf['conclusive'], leaf['issues'], leaf['mixed']),
                         (4, 4, 3, 1))
        self.assertEqual(stats['crash/assert']['conclusive'], 0)

    def test_a_leaf_is_broad_with_many_records_or_signatures_placed_in_several(self):
        records = [problem(str(n), 'cluster-log/message')
                   for n in range(100, 100 + breadth.BROAD_RECORDS)]
        self.assertTrue(breadth.broad('cluster-log/message', records))
        self.assertIsNone(breadth.broad('cluster-log/message', records[:-1]))
        self.assertIsNone(breadth.broad('crash/assert', records))
        # Records whose facts differ are told apart by the tree already: only those
        # that share one set of facts make a leaf broad.
        apart = [Problem(id=str(n), tracker='', title='', kind='', match={}, confirm=[],
                         trees=('crash/assert/specific',), examples=[],
                         facts={'function': re.compile(f'f{n}')})
                 for n in range(breadth.BROAD_RECORDS + 3)]
        self.assertIsNone(breadth.broad('crash/assert/specific', apart))
        same = [Problem(id=str(n), tracker='', title='', kind='', match={}, confirm=[],
                        trees=('crash/assert/specific',), examples=[],
                        facts={'function': re.compile('f')})
                for n in range(breadth.BROAD_RECORDS)]
        self.assertTrue(breadth.broad('crash/assert/specific', apart + same))
        # A leaf the tree split from a broad one is not broad for the records above it,
        # though they can place its jobs.
        self.assertIsNone(breadth.broad('cluster-log/message/full-ratio', records))
        self.assertEqual(len(breadth.records_at('cluster-log/message/full-ratio', records)),
                         breadth.BROAD_RECORDS)
        breadth.STATS['cluster-log/message'] = {'mixed': breadth.BROAD_MIXED, 'issues': 7}
        found = breadth.broad('cluster-log/message', [])
        self.assertEqual(found, ([], {'mixed': breadth.BROAD_MIXED, 'issues': 7}))
        self.assertEqual(breadth.describe('cluster-log/message', []),
                         'the tree ends at cluster-log/message, a broad leaf: 0 records are attached '
                         'there, and people placed them in 7 issues')
        self.assertEqual(breadth.describe('crash/assert', []), '')

    def test_a_lesson_whose_jobs_end_at_a_broad_leaf(self):
        breadth.STATS['cluster-log/message'] = {'mixed': breadth.BROAD_MIXED}
        broad = [(RUN, result('1', 'crash/assert', [])), (RUN, result('2', 'cluster-log/message', []))]
        self.assertTrue(breadth.ends_broad(broad, []))
        self.assertFalse(breadth.ends_broad(broad[:1], []))
        self.assertFalse(breadth.ends_broad([(RUN, {'job': '3'})], []))

    def test_what_the_analyst_is_given_of_a_broad_leaf(self):
        directory = tempfile.mkdtemp(prefix='qa_triage-memory-')
        memory.write(directory, self.found, {'100': 'full ratios'}, self.jobs)
        breadth.STATS.update(breadth.tree_stats(self.triaged, self.found))
        records = [problem('100', 'cluster-log/message', 'set-full-ratio'),
                   problem('300', 'cluster-log')]
        text, jobs = breadth.leaf_text('cluster-log/message', records, directory,
                                       {'100': {'placed': 3, 'right': 2}})
        self.assertIn('4 jobs ended here (4 conclusively), and people placed them in 3 '
                      'issues; 1 of its signatures', text)
        self.assertIn('- TR 100 (100): problem 100', text)
        self.assertIn('    confirm: teuthology.log: /set-full-ratio/', text)
        self.assertIn('    placed rightly 2 of the 3 times people answered', text)
        self.assertIn('- 100: full ratios [record 100]', text)
        self.assertIn(f'    {RUN}/1  | WRN full', text)
        self.assertIn('- 200: (no title kept) [no record here]', text)
        self.assertEqual(sorted(jobs), [f'{OLD}/7', f'{RUN}/1', f'{RUN}/2', f'{RUN}/3'])


class TestRememberCommand(unittest.TestCase):
    def test_no_answered_run_leaves_the_statistics_alone(self):
        # A round whose jobs could not be downloaded triages nothing: remember must not
        # write empty statistics over the ones there are.
        import argparse
        import contextlib
        import io

        from qa_triage import cli
        library = tempfile.mkdtemp()
        stats = os.path.join(library, 'tree-stats.yaml')
        precision = os.path.join(library, 'precision.yaml')
        for path in (stats, precision):
            with open(path, 'w') as f:
                f.write('kept: 1\n')
        # The answers name a run, but its jobs were never triaged (no results.json).
        answers = tempfile.mkdtemp()
        with open(os.path.join(answers, 'index.yaml'), 'w') as f:
            f.write(f'{RUN}: run.yaml\n')
        with open(os.path.join(answers, 'run.yaml'), 'w') as f:
            f.write("'1': '100'\n")
        args = argparse.Namespace(answers=answers, runs=tempfile.mkdtemp(),
                                  cache=tempfile.mkdtemp(), settings={},
                                  labels=os.path.join(library, 'settled.yaml'))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(cli.cmd_remember(args, []), 1)
        self.assertIn('No triaged run in', err.getvalue())
        for path in (stats, precision):
            with open(path) as f:
                self.assertEqual(f.read(), 'kept: 1\n')


class TestTreeCommand(unittest.TestCase):
    def test_the_review_of_the_tree(self):
        import argparse
        import contextlib
        import io

        from qa_triage import cli
        self.addCleanup(breadth.STATS.clear)
        breadth.STATS.update({
            '': {'through': 10, 'ended': 0, 'conclusive': 0, 'issues': 0, 'mixed': 0},
            'cluster-log/message': {'through': 6, 'ended': 6, 'conclusive': 6, 'issues': 5,
                                    'mixed': 2},
            'crash/assert': {'through': 4, 'ended': 4, 'conclusive': 1, 'issues': 1,
                             'mixed': 0}})
        out = io.StringIO()
        args = argparse.Namespace(labels=tempfile.mkdtemp(), most=10)
        with contextlib.redirect_stdout(out), \
                unittest.mock.patch.object(cli, 'NODES', {'': None, 'crash': None}):
            self.assertEqual(cli.cmd_tree(args, []), 0)
        said = out.getvalue()
        self.assertIn('10 jobs in the answered runs. The tree explained 7 conclusively (70%) '
                      'and stopped short for 3.', said)
        self.assertIn('1 broad leaves', said)
        self.assertIn('  cluster-log/message                               6      6       0 '
                      '     5     2', said)
        self.assertIn('1 of the tree\'s 2 nodes were not reached by any job in the answered runs:\n  crash',
                      said)
