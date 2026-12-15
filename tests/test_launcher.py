"""The launcher a DB copies as its qa_triage.sh and bug_scrub.sh (examples/db/launcher.sh):
it reads the core's repository and branch from the DB's config without Python, clones the
core the first time, pulls it quietly each run and runs the core's script of the same name
with the DB as the one to run with. The core here is a made-up file: repository whose
scripts only say what they were given."""

import os
import shutil
import subprocess
import tempfile
import unittest

import example
from test_db import commit, git, make_repo

SCRIPT = ('#!/usr/bin/env bash\n'
          'echo "{tool} {version} db=${{QA_TRIAGE_DB}} scrub=${{BUG_SCRUB_DB}} $*"\n')


class TestTheLauncher(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='launcher-')
        self.addCleanup(shutil.rmtree, self.dir)
        self.core = make_repo(os.path.join(self.dir, 'core-origin'), self.scripts(1))
        for tool in ('qa_triage.sh', 'bug_scrub.sh'):
            os.chmod(os.path.join(self.core, tool), 0o755)
        git(self.core, 'commit', '-q', '-a', '--amend', '-m', 'first')
        self.db = os.path.join(self.dir, 'db')
        os.makedirs(self.db)
        self.write_config(f'file://{self.core}', 'main')
        for tool in ('qa_triage.sh', 'bug_scrub.sh'):
            shutil.copy(os.path.join(example.DB, 'launcher.sh'), os.path.join(self.db, tool))
            os.chmod(os.path.join(self.db, tool), 0o755)
        self.checkout = os.path.join(self.dir, 'core-clone')

    def scripts(self, version):
        return {tool: SCRIPT.format(tool=tool, version=version)
                for tool in ('qa_triage.sh', 'bug_scrub.sh')}

    def write_config(self, repo, branch):
        with open(os.path.join(self.db, 'qa-triage-db.yaml'), 'w') as f:
            f.write(f'name: made-up\n# the core\ncore:\n  repo: {repo}\n  branch: {branch}\n'
                    '  needs: v1.0\nprivate: false\n')

    def run_tool(self, tool, *words):
        env = dict(os.environ, QA_TRIAGE_CORE=self.checkout)
        env.pop('QA_TRIAGE_DB', None)
        return subprocess.run([os.path.join(self.db, tool), *words], env=env,
                              capture_output=True, text=True)

    def test_it_clones_the_core_once_and_runs_its_script_of_its_own_name(self):
        found = self.run_tool('qa_triage.sh', 'lint', '--x')
        self.assertEqual(found.returncode, 0, found.stderr)
        self.assertEqual(found.stdout.strip(), f'qa_triage.sh 1 db={self.db} scrub={self.db} '
                                               'lint --x')
        self.assertIn('cloning the core', found.stderr)
        self.assertTrue(os.path.isdir(os.path.join(self.checkout, '.git')))
        other = self.run_tool('bug_scrub.sh', 'verify')
        self.assertTrue(other.stdout.startswith('bug_scrub.sh 1 db='), other)
        self.assertNotIn('cloning', other.stderr)

    def test_it_pulls_each_time(self):
        self.run_tool('qa_triage.sh')
        for tool, text in self.scripts(2).items():
            commit(self.core, {tool: text}, 'second')
        self.assertIn('qa_triage.sh 2 ', self.run_tool('qa_triage.sh').stdout)

    def test_a_request_committed_in_the_core_does_not_stop_its_pulls(self):
        self.run_tool('qa_triage.sh')
        with open(os.path.join(self.checkout, 'request.md'), 'w') as f:
            f.write('a feature\n')
        git(self.checkout, 'add', 'request.md')
        git(self.checkout, '-c', 'user.name=Sam Example', '-c', 'user.email=sam@example.com',
            'commit', '-q', '-m', 'Feature request: a feature')
        for tool, text in self.scripts(2).items():
            commit(self.core, {tool: text}, 'second')
        found = self.run_tool('qa_triage.sh')
        self.assertIn('qa_triage.sh 2 ', found.stdout, found.stderr)
        self.assertNotIn('could not pull', found.stderr)
        self.assertTrue(os.path.isfile(os.path.join(self.checkout, 'request.md')))

    def test_qa_triage_reads_the_db_as_its_origin_has_it(self):
        subprocess.run(['git', 'init', '-q', self.db], check=True)
        git(self.db, 'remote', 'add', 'origin', 'https://git.example.com/team/the-db.git')
        found = self.run_tool('qa_triage.sh')
        self.assertIn('db=https://git.example.com/team/the-db.git#main ', found.stdout,
                      found.stderr)
        self.assertIn(f'scrub={self.db}', found.stdout)

    def test_a_pull_that_fails_says_so_and_goes_on(self):
        self.run_tool('qa_triage.sh')
        shutil.move(self.core, self.core + '-gone')
        found = self.run_tool('qa_triage.sh', 'a')
        self.assertEqual(found.returncode, 0, found.stderr)
        self.assertIn('could not pull the core', found.stderr)
        self.assertIn('qa_triage.sh 1 ', found.stdout)

    def test_a_config_without_the_core_is_refused(self):
        with open(os.path.join(self.db, 'qa-triage-db.yaml'), 'w') as f:
            f.write('name: made-up\n')
        found = self.run_tool('qa_triage.sh')
        self.assertEqual(found.returncode, 2)
        self.assertIn('has no core: repo and branch', found.stderr)

    def test_it_reads_the_config_without_python(self):
        with open(os.path.join(example.DB, 'launcher.sh')) as f:
            commands = [line for line in f if not line.lstrip().startswith('#')]
        self.assertFalse([line for line in commands if 'python' in line.lower()])

    def test_it_runs_through_a_link(self):
        link = os.path.join(self.dir, 'bin-qa_triage.sh')
        os.symlink(os.path.join(self.db, 'qa_triage.sh'), link)
        env = dict(os.environ, QA_TRIAGE_CORE=self.checkout)
        found = subprocess.run([link, 'x'], env=env, capture_output=True, text=True)
        self.assertEqual(found.returncode, 0, found.stderr)
        self.assertIn(f'db={self.db} ', found.stdout)


if __name__ == '__main__':
    unittest.main()
