"""verify on jobs whose daemon logs the archive has removed since they were settled."""

import contextlib
import io
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from fakes import RUN, FakeFiles, job, problems, record

from qa_triage import cli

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


if __name__ == '__main__':
    unittest.main()
