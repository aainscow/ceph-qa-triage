import io
import os
import tempfile
import unittest
from unittest import mock

from qa_triage import cli


class TestSkills(unittest.TestCase):
    def run_skills(self, *argv):
        out = io.StringIO()
        with mock.patch('sys.stdout', out):
            status = cli.main(['skills', *argv])
        return status, out.getvalue()

    def test_each_skill_is_named_as_its_folder_and_says_when_to_use_it(self):
        found = cli.skills()
        self.assertIn('qa-triage-release-review', [name for name, *_ in found])
        for name, description, path in found:
            self.assertEqual(os.path.basename(os.path.dirname(path)), name)
            self.assertRegex(name, r'^[a-z0-9-]{1,64}$')
            self.assertRegex(description, r'\bUse (when|before)\b')
            self.assertLessEqual(len(description), 1024)

    def test_list_print_and_install(self):
        status, out = self.run_skills()
        self.assertEqual(status, 0)
        self.assertIn('Read AGENTS.md first', out)
        self.assertIn('qa-triage-release-review\n    Review a rados run', out)
        status, out = self.run_skills('release-review')
        self.assertEqual(status, 0)
        self.assertTrue(out.startswith('---\nname: qa-triage-release-review\n'))
        with mock.patch('sys.stderr', io.StringIO()):
            self.assertEqual(self.run_skills('nothing')[0], 2)
        with tempfile.TemporaryDirectory() as d:
            status, out = self.run_skills('--install', d)
            self.assertEqual(status, 0)
            self.assertTrue(os.path.isfile(os.path.join(d, 'qa-triage-run', 'SKILL.md')))

    def test_the_help_points_an_agent_at_them(self):
        out = io.StringIO()
        with mock.patch('sys.stdout', out), self.assertRaises(SystemExit):
            cli.main(['--help'])
        self.assertIn('For an AI agent using qa_triage for a person: read AGENTS.md',
                      out.getvalue())
        self.assertIn('run qa_triage skills', out.getvalue().replace('\n', ' '))


if __name__ == '__main__':
    unittest.main()
