import os
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

import yaml

from qa_triage import config, setup
from qa_triage.sources import ARCHIVE


class TestSetup(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix='qa_triage-setup-'))
        self.env = {'XDG_CONFIG_HOME': os.path.join(self.dir, 'config')}
        self.setup = setup.Setup(self.env, cwd=self.dir)

    def test_what_it_shows(self):
        self.assertEqual(self.setup.path, os.path.join(self.dir, 'config', 'qa_triage',
                                                       'config.yaml'))
        rows = {name: (title, shown) for name, title, shown in self.setup.rows()}
        self.assertEqual(rows['judge'], ('Judge', f'{config.DEFAULTS["judge"]} (default)'))
        self.assertEqual(rows['archive'], ('Job files', f'{ARCHIVE} (default)'))
        self.assertIn('sepia VPN', self.setup.about('archive'))
        self.assertEqual(rows['db'], ('Library', 'the records that come with qa_triage (default)'))
        self.setup.set('db', self.dir)
        self.assertEqual(self.setup.check('db'), (False, 'it has no problems/ directory'))
        os.makedirs(os.path.join(self.dir, 'problems'))
        self.assertEqual(self.setup.check('db'), (True, 'a library'))
        # Each kind of agent installed here, as it is, and any other, typed.
        with mock.patch.object(setup, 'installed', return_value=[('claude', 'Claude Code')]):
            judges = dict(self.setup.choices('judge'))
        self.assertEqual(judges['claude'], 'Claude Code, with its default model')
        self.assertEqual(judges['none'], 'none: no AI, the tree and the records alone')
        self.assertIn(setup.OTHER, judges)
        self.assertIsNone(self.setup.choices('learn_max'))

    def test_changing_and_saving(self):
        s = self.setup
        s.set('judge', 'claude:haiku')
        s.set('analyst', 'claude:opus')
        s.set('learn_max', '3')
        s.set('archive', 'https')
        for name, wrong in (('learn_max', 'many'), ('archive', 'trial200'),
                            ('judge', 'nonsense:x')):
            with self.assertRaises(ValueError):
                s.set(name, wrong)
        # A key you paste goes in a file only you can read; the config names it.
        path = s.keep_key('tracker_key', 'secret-key\n')
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        s.set('tracker_key', path)
        self.assertTrue(s.changed)
        s.save()
        with open(s.path) as f:
            text = f.read()
        self.assertNotIn('secret-key', text)
        self.assertEqual(yaml.safe_load(text), {'judge': 'claude:haiku', 'analyst': 'claude:opus',
                                                'learn_max': 3, 'archive': 'https',
                                                'tracker_key': path})
        # Back to the default; and qa_triage reads what was saved.
        s.set('learn_max', '')
        self.assertEqual(s.shown('learn_max'), '5 (default)')
        settings, read = config.load(environ=self.env)
        self.assertEqual((read, settings['judge'], settings['learn_max']),
                         ([s.path], 'claude:haiku', 3))

    def test_checks(self):
        s = self.setup
        s.set('judge', 'cmd:no-such-command-here')
        self.assertEqual(s.check('judge'),
                         (False, 'cmd: there is no no-such-command-here command here'))
        s.set('judge', 'none')
        self.assertEqual(s.check('analyst'), (True, 'no AI'))
        # The tracker key: whose the tracker says it is, asking nothing else.
        self.assertEqual(s.check('tracker_key')[0], True)
        path = s.keep_key('tracker_key', 'k1')
        s.set('tracker_key', path)
        with mock.patch.object(setup, 'tracker_user', return_value='A Person') as user:
            self.assertEqual(s.check('tracker_key'),
                             (True, 'the tracker takes it: it is A Person\'s'))
        user.assert_called_once_with('k1')
        s.set('archive', 'https')
        self.assertEqual(s.check('archive'), (True, 'downloaded from qa-proxy'))
        # The ceph clone: the one you run it in.
        clone = os.path.join(self.dir, 'ceph')
        os.makedirs(os.path.join(clone, 'src'))
        open(os.path.join(clone, 'src', 'ceph_osd.cc'), 'w').close()
        subprocess.run(['git', 'init', '-q', clone], check=True)
        here = setup.Setup(self.env, cwd=os.path.join(clone, 'src'))
        self.assertEqual(here.check('git'), (True, f'here: {clone}'))
        here.set('git', self.dir)
        self.assertEqual(here.check('git'), (False, 'not a git clone'))

    def test_bobs_key(self):
        s = self.setup
        s.set('judge', 'bob')
        self.assertIn(('key:bob', 'Key for bob', 'none'), s.rows())
        self.assertIn('BOB_API_KEY', s.about('key:bob'))
        path = s.keep_key('key:bob', 'b1')
        self.assertTrue(path.endswith('/bob_key'))
        s.set('key:bob', path)
        self.assertEqual(s.data['agents'], {'bob': {'provider': 'bob', 'key_file': path}})
        # Bob is run with it, unless the environment has a key.
        agent = s.agent_named('bob')
        with mock.patch.dict(os.environ):
            os.environ.pop('BOB_API_KEY', None)
            self.assertEqual(agent.env()['BOB_API_KEY'], 'b1')
            os.environ['BOB_API_KEY'] = 'b2'
            self.assertIsNone(agent.env())


if __name__ == '__main__':
    unittest.main()
