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
from triage_core import agents, learned, web

from bug_scrub import cli, scrub, screen, settings, snapshot
from triage_core import database

from test_scrub import NAMES, TAKEN, FakeTracker, FakeUI, issue

# What the DB these tests run with says each agent is, unless the person says otherwise.
AGENT = 'claude:sonnet+files'
INSTALLED = [('bob', 'Bob Shell'), ('claude:sonnet', 'Claude Code with sonnet')]


def a_db(test):
    """Run test with a DB that names an agent for each role, as the core itself names none."""
    root = os.path.join(test.home, 'a-db')
    os.makedirs(os.path.join(root, 'bug_scrub_library'))
    with open(os.path.join(root, database.CONFIG), 'w') as f:
        yaml.safe_dump({'name': 'made-up', 'scrub': {'agents': dict.fromkeys(
            ('judge', 'analyst', 'summariser'), AGENT)}}, f)
    test.addCleanup(database.use, database.use(database.open_directory(root)))


class TestSettings(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix='bug_scrub-settings-')
        self.addCleanup(shutil.rmtree, self.home)
        self.path = os.path.join(self.home, 'bug_scrub', 'config.yaml')
        self.environ = {}
        a_db(self)

    def settings(self, given=None):
        return settings.Settings('bug_scrub', cli.settings_for(), self.path, self.environ, given)

    def kept(self):
        with open(self.path) as f:
            return yaml.safe_load(f)

    def test_default_then_file_then_environment_then_command_line(self):
        found = self.settings()
        self.assertEqual(found.where('judge'), (AGENT, 'its default'))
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
        ui = FakeUI(chosen=[5, None], asked=['rados-recent'])
        settings.edit(ui, found, changed.append)
        self.assertEqual((changed, found.value('list')), (['list'], 'rados-recent'))
        self.assertTrue(ui.shown[0][1][5].startswith('List: rados  (its default)'))
        # Empty is its default again.
        settings.change(FakeUI(asked=['']), found, 'list')
        self.assertEqual(found.where('list'), ('rados', 'its default'))

    def test_setup_without_a_page(self):
        found, out = self.settings(), io.StringIO()
        args = argparse.Namespace(set=['judge=none', 'list=rados-recent'], unset=[], show=False)
        self.assertEqual(settings.command(args, found, out=out), 0)
        self.assertRegex(out.getvalue(), r'\n  judge +none  \(')
        args = argparse.Namespace(set=[], unset=['judge'], show=True)
        settings.command(args, found, out=io.StringIO())
        self.assertEqual(self.kept(), {'list': 'rados-recent'})
        with self.assertRaisesRegex(ValueError, 'give NAME=VALUE'):
            settings.command(argparse.Namespace(set=['judge'], unset=[], show=False), found)
        # bug_scrub setup, with the config file the environment names.
        with mock.patch.dict(os.environ, {'BUG_SCRUB_CONFIG': self.path}), \
                contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(cli.main(['setup', '--set', 'summariser=none']), 0)
        self.assertRegex(said.getvalue(), r'\n  summariser +none  \(')
        with mock.patch.dict(os.environ, {'BUG_SCRUB_CONFIG': self.path}), \
                contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(cli.main(['setup', '--set', 'judge=nonsense']), 2)
        self.assertIn('unknown agent', said.getvalue())

    def test_the_command_line_and_the_settings(self):
        self.environ['BUG_SCRUB_ANALYST'] = 'bob+files'
        args = argparse.Namespace(list=None, qa_library=None, judge='none', agent='claude+files')
        found = settings.of_args('bug_scrub', cli.settings_for(), args, {'agent': 'summariser'},
                                 self.path, self.environ)
        self.assertEqual((args.list, args.judge), ('rados', 'none'))
        self.assertEqual(found.where('summariser'), ('claude+files', 'the command line'))
        self.assertEqual(found.where('analyst'), ('bob+files', '$BUG_SCRUB_ANALYST'))

    def test_the_page(self):
        found = self.settings()
        page = settings.Page(found, lambda: ['Tracker key: none'])
        rows = page.rows()
        self.assertEqual([r.text for r in rows if r.key is None],
                         [settings.AGENTS, settings.KEYS, 'The scrub'])
        self.assertEqual([r.key for r in rows if r.key], [s.name for s in cli.settings_for()])
        self.assertIn('$BUG_SCRUB_JUDGE overrides the config file, while it is set.',
                      page.detail('judge'))
        found.set('judge', 'none')
        ui = FakeUI()
        page.check(ui, 'judge')
        self.assertIn('Judge: none: no AI', page.detail('judge'))
        self.assertIn('Tracker key: none', page.detail('judge'))
        page.default(ui, 'judge')
        self.assertEqual(found.where('judge'), (AGENT, 'its default'))

    def test_a_key_pasted_is_kept_where_only_you_can_read_it(self):
        found, key = self.settings({'analyst': 'bob+files'}), 'not-a-real-key-1234'
        ui = FakeUI(chosen=[0], asked=[key])
        self.assertTrue(settings.change(ui, found, 'bob_key_file'))
        # Typed as dots, and kept next to the config file, which names the file.
        self.assertTrue(ui.secret)
        path = os.path.join(self.home, 'bug_scrub', 'bob_key')
        self.assertEqual(found.key_file('bob_key_file'), path)
        with open(path) as f:
            self.assertEqual(f.read(), key + '\n')
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(self.kept(), {'bob_key_file': path})
        self.assertEqual(found.agent('analyst').key_file, path)
        self.assertEqual(found.holds('bob_key_file'), (True, 'a key is in it'))
        # The key is said nowhere: not on the page, in setup's lines, nor what it said.
        page = settings.Page(found)
        shown = (ui.said + found.lines() + [r.text for r in page.rows()] +
                 page.detail('bob_key_file'))
        with open(self.path) as f:
            shown.append(f.read())
        self.assertFalse(any(key in text for text in shown), shown)
        self.assertIn('Bob key: ' + path + '; a key is in it', ui.said[0])
        # What is not a key is refused, and said without it; escape keeps nothing.
        ui = FakeUI(chosen=[0], asked=['two words'])
        self.assertFalse(settings.change(ui, found, 'bob_key_file'))
        self.assertEqual(ui.said, ['Bob key is as it was: that is not a key: a key is one '
                                   'word, with no spaces'])
        self.assertFalse(settings.change(FakeUI(chosen=[0], asked=[None]), found,
                                         'bob_key_file'))
        with open(path) as f:
            self.assertEqual(f.read(), key + '\n')
        # A file that holds it, or its default; and the environment's, which is used
        # instead.
        other = os.path.join(self.home, 'mine')
        with open(other, 'w') as f:
            f.write('\n')
        self.assertTrue(settings.change(FakeUI(chosen=[1], asked=[other]), found,
                                        'bob_key_file'))
        self.assertEqual(found.holds('bob_key_file'), (False, 'it is empty'))
        self.assertTrue(settings.change(FakeUI(chosen=[2]), found, 'bob_key_file'))
        self.assertEqual(found.holds('bob_key_file'), (False, 'no key'))
        self.environ['BOB_API_KEY'] = 'from-the-environment'
        self.assertEqual(found.holds('bob_key_file'),
                         (True, '$BOB_API_KEY has one, used instead of the file'))

    def test_setup_keeps_a_key_it_reads_and_never_prints_it(self):
        found, out, key = self.settings(), io.StringIO(), 'abc123def456'
        args = argparse.Namespace(set=[], unset=[], show=False, key='tracker_key_file')
        asked = []
        self.assertEqual(settings.command(args, found, out=out,
                                          read=lambda prompt: asked.append(prompt) or key + '\n'),
                         0)
        self.assertEqual(asked, ['Tracker key'])
        path = os.path.join(self.home, 'bug_scrub', 'tracker_key')
        self.assertEqual((found.value('tracker_key_file'), os.stat(path).st_mode & 0o777),
                         (path, 0o600))
        self.assertNotIn(key, out.getvalue())
        self.assertIn('a key is in it', out.getvalue())
        with mock.patch.dict(os.environ):
            os.environ.pop('REDMINE_API_KEY', None)
            self.assertEqual(web.tracker_key(found.value('tracker_key_file')), key)
        for name in ('list', 'nothing'):
            args.key = name
            with self.assertRaisesRegex(ValueError, 'give one of bob_key_file, tracker_key_file'):
                settings.command(args, found, read=lambda prompt: key)

    def test_c_asks_the_tracker_whose_key_it_is(self):
        path = os.path.join(self.home, 'tracker_key')
        with open(path, 'w') as f:
            f.write('abc123\n')

        class Tracker:
            def __init__(self, answer):
                self.answer, self.key = answer, None

            def with_key(self, key):
                self.key = key
                return self

            def get(self, where):
                if isinstance(self.answer, Exception):
                    raise self.answer
                return {'user': self.answer}
        with mock.patch.dict(os.environ):
            os.environ.pop('REDMINE_API_KEY', None)
            tracker = Tracker({'firstname': 'A', 'lastname': 'Person'})
            self.assertEqual(cli.tracker_checks(path, tracker),
                             ['Tracker key: the tracker takes it, as A Person'])
            self.assertEqual(tracker.key, 'abc123')
            self.assertEqual(cli.tracker_checks(path, Tracker(OSError('401'))),
                             ['Tracker key: the tracker did not take it (OSError)'])
            self.assertIn('none', cli.tracker_checks(os.path.join(self.home, 'no'))[0])

    def test_alone_it_reviews_its_list_and_asks_first(self):
        cache = os.path.join(self.home, 'cache')
        # No shared scrub: it would be cloned from GitHub (see test_scrub_shared).
        env = {'BUG_SCRUB_CONFIG': self.path, 'BUG_SCRUB_CACHE': cache, 'BUG_SCRUB_SHARED': 'none'}

        def alone(terminal, answer, pages, asked):
            # main loads bug_scrub's nodes, and its prompts: kept apart from qa_triage's.
            with learned.separate(), mock.patch.object(agents, 'PROMPTS', agents.PROMPTS), \
                    mock.patch.dict(os.environ, env), \
                    mock.patch.object(cli, 'at_terminal', lambda: terminal), \
                    mock.patch.object(triage_core.screen, 'run', pages.append), \
                    mock.patch('builtins.input', lambda q: asked.append(q) or answer), \
                    contextlib.redirect_stdout(io.StringIO()) as said, \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main([]), 0)
            return said.getvalue()
        with mock.patch.object(cli, 'run', side_effect=AssertionError('nothing is read')):
            # Without a terminal: its help, and what it does at one; nothing else.
            pages, asked = [], []
            said = alone(False, 'y', pages, asked)
            self.assertIn('usage: bug_scrub', said)
            self.assertIn('At a terminal, bug_scrub.sh alone opens the review', said)
            self.assertEqual((pages, asked, os.path.exists(self.path)), ([], [], False))
            # At one, the first time: the settings first; then, as its list has not been
            # read here, it asks before it reads it.
            said = alone(True, 'n', pages, asked)
            self.assertEqual([p.title() for p in pages], ['bug_scrub setup'])
            self.assertTrue(os.path.exists(self.path))
            self.assertIn('rados has not been scrubbed here yet. Scrub it now?', asked[0])
            self.assertIn('Nothing was read.', said)
            # Only the first time.
            alone(True, 'n', pages, asked)
            self.assertEqual(len(pages), 1)
        where = os.path.join(cache, 'scrubs', 'rados')
        self.assertTrue(cli.scrub_first('rados', where, ask=lambda q: ''))
        self.assertFalse(cli.scrub_first('rados', where, ask=lambda q: 'no'))
        with mock.patch.object(scrub, 'last', lambda directory: '2026-12-01'):
            self.assertTrue(cli.scrub_first('rados', where, ask=None))
        # What a tool cannot work without is asked for until it is given.
        shown = []
        with self.assertRaisesRegex(ValueError, 'no Jira token yet: paste it with bug_scrub '
                                                 'setup'):
            settings.first(self.settings(), show=shown.append, need=lambda: 'no Jira token yet',
                           err=io.StringIO())
        self.assertEqual(len(shown), 1)
        self.assertFalse(settings.first(self.settings(), show=shown.append, need=lambda: None))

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
        self.assertTrue(any(line.split()[1:] == ['Judge', AGENT, '(its', 'default)']
                            for line in shown if line.strip()), shown)
        self.assertTrue(any('The AI agent j and J in the review ask' in line for line in shown))


class TestSettingsInTheReview(unittest.TestCase):
    def setUp(self):
        self.cache = tempfile.mkdtemp(prefix='bug_scrub-settings-review-')
        self.addCleanup(shutil.rmtree, self.cache)
        self.home = self.cache
        a_db(self)
        separate = learned.separate()
        separate.__enter__()
        self.addCleanup(separate.__exit__, None, None, None)

    def test_s_changes_an_agent_at_once(self):
        found = settings.Settings('bug_scrub', cli.settings_for(),
                                  os.path.join(self.cache, 'config.yaml'), {})
        results = [scrub.explain(snapshot.write(os.path.join(self.cache, 'issues'), issue(), {},
                                                NAMES, TAKEN))]
        model = screen.Model(results, 'test', os.path.join(self.cache, 'scrubs', 'test'),
                             FakeTracker(), judge=found.agent('judge'), settings=found)
        self.assertEqual(model.judge.name, AGENT)
        with mock.patch.object(agents, 'installed', lambda: INSTALLED):
            model.change_settings(FakeUI(chosen=[0, 3, None]), ('i', 1000))
        self.assertIsNone(model.judge)
        ui = FakeUI()
        model.judge_chosen(ui, ('i', 1000))
        self.assertEqual(ui.said, ['No judge: choose one with S, the settings.'])
        # A setting of the scrub's own is used from the next scrub.
        ui = FakeUI(chosen=[5, None], asked=['rados-recent'])
        model.change_settings(ui, ('i', 1000))
        self.assertEqual(ui.said[-1], 'List: rados-recent '
                                      f'({settings.shown(found.path)}). It is used from the '
                                      'next scrub.')


    def test_s_pastes_a_tracker_key_used_at_once(self):
        found = settings.Settings('bug_scrub', cli.settings_for(),
                                  os.path.join(self.cache, 'config.yaml'), {})
        results = [scrub.explain(snapshot.write(os.path.join(self.cache, 'issues'), issue(), {},
                                                NAMES, TAKEN))]
        with mock.patch.dict(os.environ):
            os.environ.pop('REDMINE_API_KEY', None)
            model = screen.Model(results, 'test', os.path.join(self.cache, 'scrubs', 'test'),
                                 FakeTracker(), settings=found, rekey=lambda: web.tracker_key(
                                     found.value('tracker_key_file')))
            self.assertIn('S pastes one', model.key_help())
            ui = FakeUI(chosen=[4, 0, None], asked=['k3y-for-the-test'])
            model.change_settings(ui, ('i', 1000))
            self.assertEqual(model.key, 'k3y-for-the-test')
            self.assertFalse(any('k3y' in text for text in ui.said))


if __name__ == '__main__':
    unittest.main()
