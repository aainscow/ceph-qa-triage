import argparse
import contextlib
import io
import os
import tempfile
import unittest

import yaml

from fakes import FakeFiles, job, problems, record

from qa_triage import cli, db, duplicates, learn, report, score, verify
from qa_triage.graph import Triage

LOG = ['2026-10-13T02:28:44.563 INFO:teuthology.packaging:ceph version 21.3.0-4162-gf64c8d74',
       "api_io_pp: Perf counter 'objecter.op_reply' has incorrect value after operate().",
       'api_io_pp: [  FAILED  ] LibRadosIoECPP.ZeroAndTruncateSameRequest/3']


def files():
    return FakeFiles({'teuthology.log': LOG, 'orig.config.yaml': ['branch: wip-test-main']})


def pair(**extra):
    """100 is the original; 200, with the same checks, was closed as its duplicate."""
    return problems(record('100'), record('200', duplicate_of='100',
                                          duplicate_since='2026-12-01', **extra))


class TestRecord(unittest.TestCase):
    def test_the_key_is_read(self):
        a, b = pair()
        self.assertEqual((a.duplicate_of, b.duplicate_of, b.duplicate_since),
                         ('', '100', '2026-12-01'))

    def test_original_of_follows_a_chain(self):
        ps = problems(record('100'), record('200', duplicate_of='100'),
                      record('300', duplicate_of='200'))
        self.assertEqual([db.original_of(ps, i) for i in ('100', '200', '300', '999')],
                         ['100', '100', '100', '999'])
        # A target with no record (lint refuses it) leaves the record where it is, so
        # that a record triaged alone places its own jobs.
        self.assertEqual(db.original_of(problems(record('100', duplicate_of='999')), '100'),
                         '100')

    def test_original_of_stops_at_a_cycle(self):
        ps = problems(record('100', duplicate_of='200'), record('200', duplicate_of='100'))
        self.assertIn(db.original_of(ps, '100'), ('100', '200'))

    def test_lint_refuses_what_is_wrong(self):
        def wrong(*records):
            return verify.lint(problems(*records), None, None, None)[0]
        self.assertEqual(wrong(record('100'), record('200', duplicate_of='100')), [])
        [line] = wrong(record('100', duplicate_of='999'))
        self.assertIn('TR 100 is a duplicate of TR 999, which has no record', line)
        [line] = wrong(record('100', duplicate_of='100'))
        self.assertIn('TR 100 is a duplicate of itself', line)
        [line] = wrong(record('100', duplicate_of='200'), record('200', duplicate_of='100'))
        self.assertIn('in a circle: TR 100 -> TR 200 -> TR 100', line)


class TestTriage(unittest.TestCase):
    def test_a_duplicate_and_its_original_place_the_job_in_the_original(self):
        r = Triage(pair()).run(job(), files())
        self.assertEqual((r.verdict, r.problem.id, r.sure), ('duplicate', '100', True))
        self.assertIn("matched 200's checks; 200 was closed as a duplicate of 100 "
                      "(on 2026-12-01)", r.notes)

    def test_the_original_may_be_the_one_whose_checks_are_gone(self):
        ps = problems(record('100', pattern='not in the log'), record('200', duplicate_of='100'))
        r = Triage(ps).run(job(), files())
        self.assertEqual((r.verdict, r.problem.id), ('duplicate', '100'))

    def test_a_chain_of_two_duplicates(self):
        ps = problems(record('100'), record('200', duplicate_of='100'),
                      record('300', duplicate_of='200'))
        r = Triage(ps).run(job(), files())
        self.assertEqual((r.verdict, r.problem.id), ('duplicate', '100'))
        self.assertEqual(len(r.notes), 2)

    def test_the_judge_naming_a_duplicate_places_the_job_in_the_original(self):
        # The judge, as the memory, names the issue it places a job in, which may since
        # have been closed as a duplicate: not only matching checks follow duplicate_of.
        from fakes import FakeJudge
        ps = problems(record('100', pattern='not in the log'),
                      record('200', pattern='not in the log', duplicate_of='100',
                             duplicate_since='2026-12-01'))
        judge = FakeJudge({'verdict': 'duplicate', 'problem': '200', 'summary': '',
                           'evidence': [{'file': 'excerpts.txt', 'text': 'objecter.op_reply'}]})
        r = Triage(ps, judge=judge, workdir=tempfile.mkdtemp()).run(job(), files())
        self.assertEqual((r.verdict, r.problem.id), ('probable-duplicate', '100'))
        self.assertIn('200 was closed as a duplicate of 100 (on 2026-12-01), so the job is '
                      'placed in 100', r.notes)

    def test_unrelated_records_are_still_ambiguous(self):
        r = Triage(problems(record('100'), record('200'))).run(job(), files())
        self.assertEqual(r.verdict, 'ambiguous')
        ps = problems(record('100'), record('200'), record('300', duplicate_of='200'))
        self.assertEqual(Triage(ps).run(job(), files()).verdict, 'ambiguous')


class TestSettled(unittest.TestCase):
    def test_a_job_settled_in_a_duplicate_is_right_in_the_original(self):
        ps = pair()
        r = Triage(ps).run(job(), files())
        for by in ('settled by a person', 'settled by qa_triage (x)'):
            self.assertTrue(learn.settled_right(r, '200', by))
            self.assertTrue(learn.settled_right(r, '100', by))
            self.assertFalse(learn.settled_right(r, '300', by))
            ok, _ = verify.settled(ps, job(), files(), '200', by)
            self.assertTrue(ok)
            self.assertFalse(verify.settled(ps, job(), files(), '300', by)[0])
        self.assertIn('should be 100: 200 was closed as a duplicate of it',
                      learn.settled_should('200', 'settled by a person', r.originals))

    def test_the_score_counts_it_right(self):
        ps = pair()
        triaged = [('run', {'1': '200', '2': '100'},
                    [{'job': '1', 'problem': '100', 'sure': True},
                     {'job': '2', 'problem': '100', 'sure': True}])]
        found = score.score(triaged, ps)
        self.assertEqual((found['total']['right'], found['total']['jobs']), (2, 2))
        self.assertFalse(found['pairs'])

    def test_the_report_says_it_and_shows_no_disagreement(self):
        r = Triage(pair()).run(job(), files())
        text = '\n'.join(report.compared([r], {r.job.id: '200'}, 'Against'))
        self.assertIn('1 of the 1 jobs with a known answer got it.', text)
        self.assertNotIn('The others', text)
        self.assertIn('settled in 200, which was closed as a duplicate of 100 on 2026-12-01',
                      text)


class TestCommand(unittest.TestCase):
    def issue(self, number, of=None):
        return {'id': int(number), 'tracker': {'name': 'Bug'},
                'status': {'name': 'Duplicate' if of else 'New'},
                'relations': [{'relation_type': 'duplicates', 'issue_id': int(number),
                               'issue_to_id': int(of)}] if of else []}

    def run_it(self, ps, issues, apply):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.cmd_duplicates(argparse.Namespace(apply=apply), ps, issues.__getitem__)
        return out.getvalue()

    def read(self, name):
        with open(os.path.join(self.dir, f'{name}.yaml')) as f:
            return f.read()

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='qa_triage-dup-')
        for i in ('100', '200', '300'):
            ex = dict(exclude=[{'file': 'teuthology.log', 'pattern': 'objecter.op_reply'}]) \
                if i == '200' else {}
            with open(os.path.join(self.dir, f'{i}.yaml'), 'w') as f:
                f.write(yaml.safe_dump(record(i, **ex), sort_keys=False))
        self.ps = db.load(self.dir)

    def test_a_plan_changes_nothing(self):
        issues = {'100': self.issue(100), '200': self.issue(200, 100),
                  '300': self.issue(300, 999)}
        before = self.read('200')
        out = self.run_it(self.ps, issues, False)
        self.assertIn('TR 200: a duplicate of TR 100; would be marked', out)
        self.assertIn('TR 300: a duplicate of TR 999, which has no record: nothing changed', out)
        self.assertEqual(self.read('200'), before)

    def test_apply_marks_the_record_and_drops_the_copied_exclude(self):
        issues = {'100': self.issue(100), '200': self.issue(200, 100),
                  '300': self.issue(300, 999)}
        self.run_it(self.ps, issues, True)
        ps = {p.id: p for p in db.load(self.dir)}
        self.assertEqual((ps['200'].duplicate_of, ps['200'].exclude), ('100', []))
        self.assertTrue(ps['200'].duplicate_since)
        self.assertEqual(ps['300'].duplicate_of, '')
        text = self.read('200')
        self.assertIn("kind: test\nduplicate_of: '100'\n", text)
        self.assertIn('confirm:\n', text)
        self.assertEqual(Triage([ps['100'], ps['200']]).run(job(), files()).problem.id, '100')
        # Said once: a second run finds nothing more to do.
        self.assertNotIn('TR 200', self.run_it(db.load(self.dir), issues, True))

    def test_a_record_with_nothing_to_drop_gets_two_lines_and_no_more(self):
        # Its own layout stays: quotes, indentation and long lines, as people wrote them.
        before = ('id: "200"\ntracker: https://tracker.ceph.com/issues/200\n'
                  'title: "problem 200"\nkind: test\nmatch:\n  reason: \'rados/test\\.sh\'\n'
                  'confirm:\n  - file: teuthology.log\n    pattern: "objecter.op_reply"\n'
                  'exclude:\n  - file: teuthology.log\n    pattern: "something else"\n')
        with open(os.path.join(self.dir, '200.yaml'), 'w') as f:
            f.write(before)
        self.run_it(db.load(self.dir), {'100': self.issue(100), '200': self.issue(200, 100),
                                        '300': self.issue(300)}, True)
        after = self.read('200').splitlines(keepends=True)
        added = [line for line in after if line.startswith('duplicate_')]
        self.assertEqual(len(added), 2)
        self.assertEqual(''.join(line for line in after if line not in added), before)

    def test_an_exclude_that_is_not_a_copy_stays(self):
        path = os.path.join(self.dir, '200.yaml')
        data = yaml.safe_load(self.read('200'))
        data['exclude'].append({'file': 'teuthology.log', 'pattern': 'something else'})
        with open(path, 'w') as f:
            yaml.safe_dump(data, f, sort_keys=False)
        self.run_it(db.load(self.dir), {'100': self.issue(100), '200': self.issue(200, 100),
                                        '300': self.issue(300)}, True)
        p = {p.id: p for p in db.load(self.dir)}['200']
        self.assertEqual([c.pattern.pattern for c in p.exclude], ['something else'])
        self.assertEqual(p.duplicate_of, '100')
