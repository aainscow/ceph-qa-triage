"""verify on jobs whose daemon logs the archive has removed since they were settled;
on jobs placed in a record that lists their issue under also; and on the examples of
node files that the tree stops at without an answer."""

import contextlib
import io
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from fakes import RUN, FakeFiles, job, problems, record

from qa_triage import cli, db, verify
from qa_triage.tree import learned

TARGETS = ['targets:', '  trial1.front.sepia.ceph.com: ssh-ed25519 AAAA']
OSD_LOG = 'remote/trial1/log/ceph-osd.0.log.gz'


def files(osd=None, teuthology=('objecter.op_reply',)):
    """A job's files: teuthology.log, a config that names a test machine, and the
    OSD's log if osd is given (lines), else none, as when the archive has pruned it."""
    kept = {'teuthology.log': list(teuthology), 'config.yaml': TARGETS}
    if osd is not None:
        kept[OSD_LOG] = osd
    return FakeFiles(kept)


class TestVerifyPruned(unittest.TestCase):
    def verify(self, records, the_files, labels=()):
        """(cmd_verify's exit status, what it printed) for records, every job having
        the_files (None: the job's archive is gone), and labels [(job, expected, who)]."""
        def files_of(args, j):
            if the_files is None:
                raise cli.ArchiveError('gone')
            return the_files

        args = SimpleNamespace(ids=[], cache=tempfile.mkdtemp(), deep=False, labels=None)
        out = io.StringIO()
        with mock.patch.object(cli, 'files_of', files_of), \
                mock.patch.object(cli, 'jobs_of', lambda run, cache: {'1': job()}), \
                mock.patch.object(cli, 'load_labels', lambda path: list(labels)), \
                contextlib.redirect_stdout(out):
            status = cli.cmd_verify(args, records)
        return status, out.getvalue()

    def osd_record(self, **extra):
        return record(examples=[f'{RUN}/1'], confirm=[
            {'file': 'teuthology.log', 'pattern': 'objecter.op_reply'},
            {'file': 'remote/*/log/ceph-osd.*.log.gz', 'pattern': 'heartbeat_check'}], **extra)

    def test_a_check_on_pruned_daemon_logs_is_unverifiable_not_failed(self):
        status, out = self.verify(problems(self.osd_record()), files())
        self.assertEqual(status, 0, out)
        self.assertIn(f'100 {RUN}/1: unverifiable (the archive has removed its daemon logs',
                      out)
        self.assertNotIn('FAILED', out)

    def test_the_same_check_fails_while_the_daemon_logs_are_there(self):
        status, out = self.verify(problems(self.osd_record()), files(osd=['all well']))
        self.assertEqual(status, 1, out)
        self.assertIn(f'100 {RUN}/1: FAILED', out)

    def test_a_check_on_teuthology_log_still_fails_when_the_daemon_logs_are_pruned(self):
        status, out = self.verify(problems(record(examples=[f'{RUN}/1'])),
                                  files(teuthology=['nothing of the kind']))
        self.assertEqual(status, 1, out)
        self.assertIn(f'100 {RUN}/1: FAILED', out)

    def test_a_settled_job_on_pruned_daemon_logs_is_unverifiable(self):
        status, out = self.verify(problems(self.osd_record()), files(),
                                  labels=[(job(), '100', 'a reviewer')])
        self.assertEqual(status, 0, out)
        self.assertIn(f'100 {RUN}/1 (a reviewer): unverifiable (', out)

    def test_a_settled_job_whose_archive_is_gone_is_skipped(self):
        status, out = self.verify(problems(self.osd_record()), None,
                                  labels=[(job(), '100', 'a reviewer')])
        self.assertEqual(status, 0, out)
        self.assertIn(f'100 {RUN}/1 (a reviewer): skipped (its archive is gone)', out)



class TestViaAlso(unittest.TestCase):
    """A job placed in a record that lists the issue it should be in under also, which
    lessons and the score count right, and so does verify."""

    verify = TestVerifyPruned.verify

    def records(self, also=('200',)):
        """Record 100, whose checks place job 1, listing also; and record 200, whose
        example job 1 is, whose own checks do not."""
        return problems(record('100', also=list(also), examples=[f'{RUN}/1']),
                        record('200', pattern='heartbeat_check', examples=[f'{RUN}/1']))

    def test_a_records_example_is_right_in_a_record_that_lists_it_under_also(self):
        records = self.records()
        status, out = self.verify(records, files())
        self.assertEqual(status, 0, out)
        self.assertIn(f'100 {RUN}/1: ok (', out)
        self.assertIn(f'200 {RUN}/1: ok (via also: 100) (', out)
        # Alone, 200 does not place it; with every record, it is in 100.
        p = records[1]
        self.assertFalse(verify.record(p, job(), files())[0])
        ok, r = verify.record(p, job(), files(), problems=records)
        self.assertEqual((ok, r.problem.id), (True, '100'))
        # In a record that does not list it, it is not.
        records = self.records(also=())
        self.assertFalse(verify.record(records[1], job(), files(), problems=records)[0])
        status, out = self.verify(records, files())
        self.assertEqual(status, 1, out)
        self.assertIn(f'200 {RUN}/1: FAILED (', out)
        self.assertNotIn('via also', out)

    def test_a_job_an_agent_settled_is_right_in_a_record_that_lists_it_under_also(self):
        records = self.records()
        agent, person = 'settled by qa_triage (fake)', 'settled by a reviewer'
        ok, r = verify.settled(records, job(), files(), '200', agent)
        self.assertEqual((ok, r.problem.id), (True, '100'))
        self.assertEqual(verify.via_also(r, '200'), '100')
        self.assertIsNone(verify.via_also(r, '100'))
        self.assertIsNone(verify.via_also(r, '300'))
        status, out = self.verify(records, files(), labels=[(job(), '200', agent),
                                                            (job(), '100', agent)])
        self.assertEqual(status, 0, out)
        self.assertIn(f'200 {RUN}/1 ({agent}): ok (via also: 100) (duplicate 100 (', out)
        self.assertIn(f'100 {RUN}/1 ({agent}): ok (duplicate 100 (', out)
        # A person's only in the issue they named, as a lesson's checks hold it.
        self.assertFalse(verify.settled(records, job(), files(), '200', person)[0])
        status, out = self.verify(records, files(), labels=[(job(), '200', person)])
        self.assertEqual(status, 1, out)
        self.assertIn(f'200 {RUN}/1 ({person}): FAILED (duplicate 100 (', out)
        self.assertIn('; should be 200: a person settled it there, so a record that lists '
                      '200 under also does not do', out)


# A workunit's failure that the tree takes to workunit/unexplained, where NODE asks
# why: it explains one with an unstable write in an OSD's log, conclusively, and leaves
# any other unknown there, so that the tree stops at workunit/unexplained.
WORKUNIT = 'Command failed (workunit test rados/other.sh) on trial1 with status 1'
UNSTABLE = 'unstable write on shard, bouncing to primary'
NODE = '''from qa_triage.tree.core import done, node, unknown

EXAMPLES = %r


@node('workunit/unexplained', 'Why did the workunit fail?')
def workunit_unexplained(ctx):
    found = ctx.search('remote/*/log/ceph-osd.*.log', 'unstable write', 'unstable write')
    if found:
        return done('unstable-write', 'an OSD bounced an unstable write', found[0],
                    key='unstable write')
    return unknown('not one it knows')
'''
# Job 6 has the unstable write; job 7 has not.
ARCHIVES = {'6': {'teuthology.log': ['FAILED test'], 'remote/h1/log/ceph-osd.0.log': [UNSTABLE]},
            '7': {'teuthology.log': ['FAILED test'], 'remote/h1/log/ceph-osd.0.log': ['all well']}}


class TestUnansweredExamples(unittest.TestCase):
    """A node file's example whose path ends with ?: the tree stops at exactly that
    path for it, without an answer."""

    def setUp(self):
        self.jobs = {jid: job(jid, reason=WORKUNIT) for jid in ARCHIVES}
        self.files = {jid: FakeFiles(files) for jid, files in ARCHIVES.items()}

    def node(self, examples):
        """{job id: whether verify.node passes the job, as the node file's example of
        its path} for examples, {job id: path}."""
        code = NODE % {f'{RUN}/{jid}': path for jid, path in examples.items()}
        with learned.trying({'workunit-unexplained.py': code}) as [f]:
            return {jid: verify.node(f, path, self.jobs[jid], self.files[jid])[0]
                    for jid, path in examples.items()}

    def verify(self, examples):
        """(cmd_verify's exit status, what it printed) with the node file whose
        EXAMPLES are {job id: path}."""
        code = NODE % {f'{RUN}/{jid}': path for jid, path in examples.items()}
        args = SimpleNamespace(ids=['workunit-unexplained.py'], cache=tempfile.mkdtemp(),
                               deep=False, labels=None)
        out = io.StringIO()
        with learned.trying({'workunit-unexplained.py': code}), \
                mock.patch.object(cli, 'files_of', lambda args, j: self.files[j.id]), \
                mock.patch.object(cli, 'jobs_of', lambda run, cache: self.jobs), \
                mock.patch.object(cli, 'load_labels', lambda path: []), \
                contextlib.redirect_stdout(out):
            status = cli.cmd_verify(args, [])
        return status, out.getvalue()

    def test_a_marked_example_passes_where_the_tree_stops_without_an_answer(self):
        self.assertEqual(self.node({'7': 'workunit/unexplained?',
                                    '6': 'workunit/unexplained/unstable-write'}),
                         {'7': True, '6': True})
        status, out = self.verify({'7': 'workunit/unexplained?'})
        self.assertEqual(status, 0, out)
        self.assertIn(f'nodes/workunit-unexplained.py {RUN}/7: ok (workunit/unexplained, '
                      'inconclusive)', out)

    def test_a_marked_example_must_stop_at_exactly_its_path(self):
        # Where the tree stops, workunit/unexplained: not deeper than its path, not
        # above it, and not elsewhere.
        self.assertEqual(self.node({'7': 'workunit/unexplained?'}), {'7': True})
        for path in ('workunit?', 'workunit/unexplained/unstable-write?', 'hung/command?'):
            self.assertEqual(self.node({'7': path}), {'7': False}, path)
        self.assertEqual(self.verify({'7': 'workunit?'})[0], 1)

    def test_a_marked_example_the_tree_answers_fails_saying_the_mark_should_go(self):
        self.assertEqual(self.node({'6': 'workunit/unexplained?'}), {'6': False})
        status, out = self.verify({'6': 'workunit/unexplained?'})
        self.assertEqual(status, 1, out)
        self.assertIn(f'nodes/workunit-unexplained.py {RUN}/6: FAILED (workunit/unexplained/'
                      'unstable-write, conclusive; the tree answers it now, so the ? should '
                      'go from "workunit/unexplained?")', out)

    def test_an_unmarked_example_the_tree_stops_at_says_a_mark_would_say_so(self):
        # Without the ?, an example still wants a conclusive answer at or under its
        # path; the failure says that a ? marks one meant to stop there.
        self.assertEqual(self.node({'7': 'workunit/unexplained'}), {'7': False})
        status, out = self.verify({'7': 'workunit/unexplained'})
        self.assertEqual(status, 1, out)
        self.assertIn(f'nodes/workunit-unexplained.py {RUN}/7: FAILED (workunit/unexplained, '
                      'inconclusive; the tree stops at workunit/unexplained without an '
                      'answer: end the path with ? ("workunit/unexplained?") to mark an '
                      'example that is meant to stop there)', out)
        # Where it stops elsewhere, the ? is not what is missing.
        status, out = self.verify({'7': 'workunit/unexplained/unstable-write'})
        self.assertEqual(status, 1, out)
        self.assertNotIn('end the path with ?', out)

    def test_lint_takes_a_mark_only_at_the_end_of_a_path(self):
        nodes = tempfile.mkdtemp(prefix='qa_triage-nodes-')
        examples = {f'{RUN}/1': 'workunit/unexplained?', f'{RUN}/2': 'workunit/unexplained',
                    f'{RUN}/3': 'workunit?/unexplained', f'{RUN}/4': 'workunit/unexplained??',
                    f'{RUN}/5': '?workunit'}
        with open(os.path.join(nodes, 'workunit-unexplained.py'), 'w') as f:
            f.write(NODE % examples)
        wrong, _ = verify.lint([], nodes, None, None)
        self.assertEqual([line.split(': "')[0] for line in wrong],
                         [f'nodes/workunit-unexplained.py: its example {RUN}/{n}'
                          for n in (3, 4, 5)], wrong)
        self.assertIn('"workunit?/unexplained" has a ? that does not end it', wrong[0])
        self.assertEqual(db.examples_wrong({'a/1': 'crash?', 'a/2': 'crash'}), [])


if __name__ == '__main__':
    unittest.main()
