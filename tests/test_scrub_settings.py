"""bug_scrub's settings: where each value comes from, the config file that keeps them,
and the page and dialogs that change them. No AI agent is asked anything."""

import argparse
import contextlib
import io
import os
import shutil
import tempfile
import unittest
from unittest import mock

import yaml

import triage_core.screen
from triage_core import agents, learned

from bug_scrub import cli, scrub, screen, settings, snapshot

from test_scrub import NAMES, TAKEN, FakeTracker, FakeUI, issue

INSTALLED = [('bob', 'Bob Shell'), ('claude:sonnet', 'Claude Code with sonnet')]


class TestSettings(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix='bug_scrub-settings-')
        self.addCleanup(shutil.rmtree, self.home)
        self.path = os.path.join(self.home, 'bug_scrub', 'config.yaml')
        self.environ = {}

    def settings(self, given=None):
        return settings.Settings('bug_scrub', cli.SETTINGS, self.path, self.environ, given)

    def kept(self):
        with open(self.path) as f:
            return yaml.safe_load(f)

    def test_default_then_file_then_environment_then_command_line(self):
        found = self.settings()
        self.assertEqual(found.where('judge'), (cli.AGENT, 'its default'))
        found.set('judge', 'bob+files')
        self.assertEqual(self.kept(), {'judge': 'bob+files'})
        self.assertEqual(self.settings().where('judge'),
                         ('bob+files', settings.shown(self.path)))
        self.environ['BUG_SCRUB_JUDGE'] = 'claude:haiku+files'
        self.assertEqual(self.settings().where('judge'),
                         ('claude:haiku+files', '$BUG_SCRUB_JUDGE'))
        self.assertEqual(self.settings({'judge': 'none'}).where('judge'),
                         ('none', 'the command line'))
        # Where it lives: $BUG_SCRUB_CONFIG, or the person's config directory.
        self.assertEqual(settings.config_file('bug_scrub', {'XDG_CONFIG_HOME': '/c'}),
                         '/c/bug_scrub/config.yaml')
        self.assertEqual(settings.config_file('bug_scrub', {'BUG_SCRUB_CONFIG': '/x.yaml'}),
                         '/x.yaml')

    def test_what_cannot_be_a_setting_is_refused(self):
        found = self.settings()
        for name, value, why in (('judge', 'nonsense', 'unknown agent'),
                                 ('bob_key_file', '/no/such/file', 'is not a file'),
                                 ('colour', 'blue', 'has no setting colour')):
            with self.assertRaisesRegex(ValueError, why):
                found.set(name, value)
        self.assertFalse(os.path.exists(self.path))
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, 'w') as f:
            f.write('judge: none\ncolour: blue\n')
        with self.assertRaisesRegex(ValueError, 'does not know: colour'):
            self.settings()

    def test_the_agents_it_makes(self):
        key = os.path.join(self.home, 'bob_key')
        with open(key, 'w') as f:
            f.write('not a real key\n')
        found = self.settings({'judge': 'none', 'analyst': 'bob+files',
                               'summariser': 'claude:sonnet+files'})
        found.set('bob_key_file', key)
        self.assertIsNone(found.agent('judge'))
        analyst = found.agent('analyst')
        self.assertEqual((analyst.name, analyst.key_file), ('bob+files', key))
        self.assertEqual(found.agent('summariser').name, 'claude:sonnet+files')
        # The config file names the key's file: it never holds the key.
        self.assertEqual(self.kept(), {'bob_key_file': key})

    def test_an_agent_is_chosen_from_those_installed_here(self):
        found = self.settings()
        with mock.patch.object(agents, 'installed', lambda: INSTALLED):
            options = [text for text, _ in settings.agent_options(found, 'judge')]
            self.assertEqual(options, [
                'Its default: Claude (sonnet) (claude:sonnet+files)', 'Bob Shell (bob+files)',
                'Claude Code with sonnet (claude:sonnet+files)  ← now', 'None: no AI',
                'Another: type its name'])
            ui = FakeUI(chosen=[1])
            self.assertTrue(settings.change(ui, found, 'judge'))
            self.assertEqual(self.kept(), {'judge': 'bob+files'})
            self.assertEqual(ui.said, [f'Judge: bob+files ({settings.shown(self.path)}).'])
            self.assertTrue(settings.change(FakeUI(chosen=[3]), found, 'analyst'))
            self.assertIsNone(found.agent('analyst'))
            # Another, typed; one that is no agent leaves it as it was.
            self.assertTrue(settings.change(FakeUI(chosen=[4], asked=['claude:opus+files']),
                                            found, 'summariser'))
            ui = FakeUI(chosen=[4], asked=['nonsense'])
            self.assertFalse(settings.change(ui, found, 'summariser'))
            self.assertIn('Summariser is as it was: unknown agent', ui.said[0])
            # Its default, again; escape changes nothing.
            self.assertTrue(settings.change(FakeUI(chosen=[0]), found, 'judge'))
            self.assertFalse(settings.change(FakeUI(chosen=[None]), found, 'analyst'))
        self.assertEqual(self.kept(), {'analyst': 'none', 'summariser': 'claude:opus+files'})
        # What the environment says overrides it, and the person is told so.
        self.environ['BUG_SCRUB_SUMMARISER'] = 'bob+files'
        self.assertEqual(settings.said(found, 'summariser'),
                         'Summariser: bob+files, from $BUG_SCRUB_SUMMARISER, which overrides '
                         f'what {settings.shown(self.path)} says (claude:opus+files).')

    def test_a_text_setting_and_the_settings_dialog(self):
        found, changed = self.settings(), []
        ui = FakeUI(chosen=[4, None], asked=['rados-recent'])
        settings.edit(ui, found, changed.append)
        self.assertEqual((changed, found.value('list')), (['list'], 'rados-recent'))
        self.assertTrue(ui.shown[0][1][4].startswith('List: rados  (its default)'))
        # Empty is its default again.
        settings.change(FakeUI(asked=['']), found, 'list')
        self.assertEqual(found.where('list'), ('rados', 'its default'))

    def test_setup_without_a_page(self):
        found, out = self.settings(), io.StringIO()
        args = argparse.Namespace(set=['judge=none', 'list=rados-recent'], unset=[], show=False)
        self.assertEqual(settings.command(args, found, out=out), 0)
        self.assertIn('  judge         none  (', out.getvalue())
        args = argparse.Namespace(set=[], unset=['judge'], show=True)
        settings.command(args, found, out=io.StringIO())
        self.assertEqual(self.kept(), {'list': 'rados-recent'})
        with self.assertRaisesRegex(ValueError, 'give NAME=VALUE'):
            settings.command(argparse.Namespace(set=['judge'], unset=[], show=False), found)
        # bug_scrub setup, with the config file the environment names.
        with mock.patch.dict(os.environ, {'BUG_SCRUB_CONFIG': self.path}), \
                contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(cli.main(['setup', '--set', 'summariser=none']), 0)
        self.assertIn('  summariser    none  (', said.getvalue())
        with mock.patch.dict(os.environ, {'BUG_SCRUB_CONFIG': self.path}), \
                contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(cli.main(['setup', '--set', 'judge=nonsense']), 2)
        self.assertIn('unknown agent', said.getvalue())

    def test_the_command_line_and_the_settings(self):
        self.environ['BUG_SCRUB_ANALYST'] = 'bob+files'
        args = argparse.Namespace(list=None, qa_library=None, judge='none', agent='claude+files')
        found = settings.of_args('bug_scrub', cli.SETTINGS, args, {'agent': 'summariser'},
                                 self.path, self.environ)
        self.assertEqual((args.list, args.judge), ('rados', 'none'))
        self.assertEqual(found.where('summariser'), ('claude+files', 'the command line'))
        self.assertEqual(found.where('analyst'), ('bob+files', '$BUG_SCRUB_ANALYST'))

    def test_the_page(self):
        found = self.settings()
        page = settings.Page(found, lambda: ['Tracker key: none'])
        rows = page.rows()
        self.assertEqual([r.text for r in rows if r.key is None],
                         [settings.AGENTS, 'The scrub'])
        self.assertEqual([r.key for r in rows if r.key], [s.name for s in cli.SETTINGS])
        self.assertIn('$BUG_SCRUB_JUDGE overrides the config file, while it is set.',
                      page.detail('judge'))
        found.set('judge', 'none')
        ui = FakeUI()
        page.check(ui, 'judge')
        self.assertIn('Judge: none: no AI', page.detail('judge'))
        self.assertIn('Tracker key: none', page.detail('judge'))
        page.default(ui, 'judge')
        self.assertEqual(found.where('judge'), (cli.AGENT, 'its default'))

    def test_the_page_on_a_screen(self):
        class Window:
            def getmaxyx(self):
                return 30, 120

            def addnstr(self, y, x, text, n, attr=0):
                pass
            erase = refresh = keypad = timeout = lambda self, *a: None
        ui = triage_core.screen.Screen(Window(), settings.Page(self.settings()))
        ui.draw()
        shown = [ui.shown(y) for y in range(30)]
        self.assertTrue(shown[0].strip().startswith('bug_scrub setup'))
        self.assertTrue(any(line.split()[1:] == ['Judge', cli.AGENT, '(its', 'default)']
                            for line in shown if line.strip()), shown)
        self.assertTrue(any('The AI agent j and J in the review ask' in line for line in shown))


class TestSettingsInTheReview(unittest.TestCase):
    def setUp(self):
        self.cache = tempfile.mkdtemp(prefix='bug_scrub-settings-review-')
        self.addCleanup(shutil.rmtree, self.cache)
        separate = learned.separate()
        separate.__enter__()
        self.addCleanup(separate.__exit__, None, None, None)

    def test_s_changes_an_agent_at_once(self):
        found = settings.Settings('bug_scrub', cli.SETTINGS,
                                  os.path.join(self.cache, 'config.yaml'), {})
        results = [scrub.explain(snapshot.write(os.path.join(self.cache, 'issues'), issue(), {},
                                                NAMES, TAKEN))]
        model = screen.Model(results, 'test', os.path.join(self.cache, 'scrubs', 'test'),
                             FakeTracker(), judge=found.agent('judge'), settings=found)
        self.assertEqual(model.judge.name, cli.AGENT)
        with mock.patch.object(agents, 'installed', lambda: INSTALLED):
            model.change_settings(FakeUI(chosen=[0, 3, None]), ('i', 1000))
        self.assertIsNone(model.judge)
        ui = FakeUI()
        model.judge_chosen(ui, ('i', 1000))
        self.assertEqual(ui.said, ['No judge: choose one with S, the settings.'])
        # A setting of the scrub's own is used from the next scrub.
        ui = FakeUI(chosen=[4, None], asked=['rados-recent'])
        model.change_settings(ui, ('i', 1000))
        self.assertEqual(ui.said[-1], 'List: rados-recent '
                                      f'({settings.shown(found.path)}). It is used from the '
                                      'next scrub.')


if __name__ == '__main__':
    unittest.main()
