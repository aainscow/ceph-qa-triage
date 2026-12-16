import unittest

import yaml

from fakes import FakeFiles, job, problems, record

from qa_triage import hosts
from qa_triage.graph import Result


class Finding:
    def __init__(self, where):
        self.where = where

    def signature(self, template, fallback):
        return self.where


class TestHosts(unittest.TestCase):
    def test_machines(self):
        config = yaml.safe_dump({'targets': {'ubuntu@trial023.front.sepia.ceph.com': 'k',
                                             'trial152.front.sepia.ceph.com': 'k'}})
        self.assertEqual(hosts.machines(FakeFiles({'config.yaml': config.splitlines()})),
                         ['trial023', 'trial152'])
        self.assertEqual(hosts.machines(FakeFiles({})), [])

    def test_a_machine_that_failed_jobs_in_different_ways(self):
        [known] = problems(record())
        rs = []
        for n, (where, problem) in enumerate((('infra/a', None), ('infra/b', None),
                                              ('hung/c', None), ('infra/a', None),
                                              ('crash/d', known)), 1):
            r = Result(job(str(n)), verdict='duplicate' if problem else 'new',
                       problem=problem, finding=Finding(where))
            rs.append(r)
        on = {'1': ['trial1'], '2': ['trial1', 'trial2'], '3': ['trial1'], '4': ['trial2'],
              '5': ['trial2']}
        busy = hosts.crowded(rs, lambda r: on[r.job.id])
        # trial2's known problem does not count, and its two others are one way.
        self.assertEqual({m: [r.job.id for r in found] for m, found in busy.items()},
                         {'trial1': ['1', '2', '3']})
        lines = hosts.note(busy)
        self.assertEqual(lines[1], '  trial1 failed 3 jobs in 3 different ways, none of them a known '
                                   'problem of the test or the product: 1, 2, 3')
        self.assertIn('trial1 failed 3 jobs of this run in 3 different ways', rs[0].notes[0])

    def test_a_run_that_fails_many_jobs_fails_several_on_a_machine_by_chance(self):
        # 40 jobs fail on 3 machines each, of 30: each machine fails 4 on average, so
        # one that failed 6 ways is no surprise, and one that failed 16 is.
        rs, on = [], {}
        for n in range(40):
            r = Result(job(str(n)), verdict='new', finding=Finding(f'hung/{n}'))
            rs.append(r)
            on[str(n)] = [f'trial{(n * 3 + k) % 30}' for k in range(3)]
        on['0'] = ['trial0']
        for n in range(1, 16):
            on[str(n)].append('trial99')
        busy = hosts.crowded(rs, lambda r: on[r.job.id])
        self.assertEqual(list(busy), ['trial99'])
        self.assertLess(hosts.beyond(15, 4.0), 1e-4)
        self.assertGreater(hosts.beyond(6, 4.0), 0.1)


if __name__ == '__main__':
    unittest.main()
