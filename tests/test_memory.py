import tempfile
import unittest
from collections import Counter

from fakes import FakeFiles, job, problems, record

from qa_triage import memory
from qa_triage.graph import Triage

REASON = 'Command failed (workunit test post-file.sh) on trial1 with status 1'


def entry(jid, reason=REASON, tree=None, status='fail'):
    return {'job': jid, 'reason': reason, 'status': status, 'tree': tree}


class TestMemory(unittest.TestCase):
    def test_signatures(self):
        self.assertEqual(memory.signature_of(entry('1')), memory.signature_of(
            entry('2', reason=REASON.replace('trial1', 'trial9'))))
        tree = {'path': 'crash/assert', 'keys': ['osd/ECBackend.cc:1250 at 0x7f00ab']}
        self.assertEqual(memory.signature_of(entry('1', tree=tree)),
                         'crash/assert | osd/ECBackend.cc:# at <hex>')
        self.assertEqual(memory.signature_of(entry('1', reason='', status='dead')),
                         '<dead with no reason>')

    def test_build_load_and_recall(self):
        triaged = [('run1', {'1': '74517', '2': '201'}, [entry('1'), entry('2'), entry('3')]),
                   ('run2', {'4': '74517'}, [entry('4')]),
                   ('run3', {'5': '74517'}, [entry('5')])]
        found = memory.build(triaged, canonical=lambda n: {'201': '200'}.get(n, n))
        signature = memory.signature_of(entry('1'))
        self.assertEqual(found['run1'], {signature: {'74517': 1, '200': 1}})
        directory = tempfile.mkdtemp()
        memory.write(directory, found)
        mem = memory.load(directory)
        self.assertEqual(mem[signature], Counter({'74517': 3, '200': 1}))
        # 3 of 4 is too few to agree; without run1's other answer, 2 agree, but a
        # signature of the failure reason alone needs 3.
        self.assertIsNone(memory.recall(mem, signature, specific=False))
        self.assertIsNone(memory.recall(memory.load(directory, leave_out=('run1',)),
                                        signature, specific=False))
        self.assertEqual(memory.recall(memory.load(directory, leave_out=('run1',)),
                                       signature), ('74517', 2))

    def test_triage_takes_the_memorys_answer(self):
        # Record 100 does not match this job's log, but people placed jobs that
        # failed the same way in 100: no judge is needed.
        t = Triage(problems(record(pattern='not in the log')))
        r = t.run(job(), FakeFiles({'teuthology.log': ['something else']}))
        self.assertEqual((r.verdict, r.path[-1]), ('new', 'agent'))
        t.memory = {r.signature: Counter({'100': 3})}
        r = t.run(job(), FakeFiles({'teuthology.log': ['something else']}))
        self.assertEqual((r.verdict, r.problem.id, r.sure, r.path[-1]),
                         ('probable-duplicate', '100', True, 'memory'))
        self.assertIn('people placed 3 jobs that failed this way in 100', r.notes[-1])
        # Of an issue with no record, only a note.
        t.memory = {r.signature: Counter({'999': 3})}
        r = t.run(job(), FakeFiles({'teuthology.log': ['something else']}))
        self.assertEqual((r.verdict, r.problem), ('new', None))
        self.assertIn('999, which has no record yet', r.notes[-1])


if __name__ == '__main__':
    unittest.main()
