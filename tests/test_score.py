import json
import os
import tempfile
import unittest

import yaml

from fakes import RUN, problems, record

from qa_triage import score


class TestScore(unittest.TestCase):
    def test_score(self):
        top = tempfile.mkdtemp()
        answers, runs = os.path.join(top, 'answers'), os.path.join(top, 'runs')
        os.makedirs(answers)
        os.makedirs(os.path.join(runs, RUN))
        with open(os.path.join(answers, 'index.yaml'), 'w') as f:
            yaml.safe_dump({RUN: 'a.yaml', 'not-triaged': 'b.yaml'}, f)
        # People's answers: 2 is 100's backport's original, 4 the problem 200 has
        # in also.
        with open(os.path.join(answers, 'a.yaml'), 'w') as f:
            yaml.safe_dump({1: 100, 2: 101, 3: 300, 4: 201, 5: 500, 6: 300}, f)
        results = [{'job': '1', 'problem': '100', 'sure': True},
                   {'job': '2', 'problem': '100', 'sure': True},
                   {'job': '3', 'problem': '100', 'sure': True},
                   {'job': '4', 'problem': '200', 'sure': True},
                   {'job': '5', 'problem': None, 'sure': True},
                   {'job': '6', 'problem': None, 'sure': False},
                   {'job': '7', 'problem': '100', 'sure': True}]
        with open(os.path.join(runs, RUN, 'results.json'), 'w') as f:
            json.dump(results, f)
        triaged = score.runs(answers, runs)
        self.assertEqual([run for run, _, _ in triaged], [RUN])
        found = score.score(triaged, problems(record(), record(id='200', also=['201'])),
                            lambda n: {'101': '100'}.get(n, n))
        self.assertEqual(dict(found['total']), {'jobs': 6, 'right': 3, 'sure, wrong': 2,
                                                'unsure': 1})
        self.assertEqual(dict(found['records']['100']), {'placed': 3, 'right': 2})
        self.assertEqual(dict(found['pairs']), {('100', '300'): 1})
        self.assertEqual(dict(found['unknown']), {'500': 1})
        text = '\n'.join(score.lines(found))
        self.assertIn('3 of 6 jobs people placed were placed the same (50%)', text)
        self.assertIn('  100: 2 of 3 right', text)
        self.assertIn('  1 jobs: the tool said 100, people 300', text)
        self.assertIn('  1 jobs: 500', text)
        self.assertEqual([(said, answer, [r['job'] for _, r in rs])
                          for said, answer, rs in score.curriculum(found)],
                         [('100', '300', ['3']), (None, '500', ['5']), (None, '300', ['6'])])
        # No record names 300 or 500: each is one lesson, all its jobs at once.
        self.assertEqual([(said, answer, [r['job'] for _, r in rs])
                          for said, answer, rs in score.curriculum(found, {'100', '200'})],
                         [('100', '300', ['3', '6']), (None, '500', ['5'])])


if __name__ == '__main__':
    unittest.main()
