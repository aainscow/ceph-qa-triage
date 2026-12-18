"""The cleanup screen, and Clean up and exit, on a fake screen. Everything is in
temporary folders (see test_clean.py)."""

import curses
import io
import os
import pty
import select
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest import mock

from qa_triage import cleanscreen, cli, clean, tui

import test_clean
from fakes import RUN
from test_clean import RUN2, Terminal, write
from test_review import Reviewing


def fake_screen(height=40, width=110):
    """A tui.Screen with no terminal behind it: what it draws is kept by row."""
    screen = tui.Screen.__new__(tui.Screen)
    screen.stdscr = mock.Mock(getmaxyx=lambda: (height, width))
    screen.shadow, screen.links, screen.colours = {}, [], {}
    screen.flash = screen.kept = screen.bg = None
    screen.linking = screen.mouse_on = False
    screen.clear = lambda: screen.shadow.clear()
    screen.refresh = lambda: None
    screen.key = lambda window=None: -1
    screen.asked, screen.boxes = [], []

    def choose(title, options, chosen=0, body=(), keys=None, hint=None):
        screen.boxes.append((title, list(options), list(body)))
        return screen.answer(title, options)
    screen.choose = choose
    screen.answer = lambda title, options: 0
    return screen


def drawn(screen):
    return '\n'.join(screen.shadow[y].rstrip() for y in sorted(screen.shadow))


class Cleaning(test_clean.Computer):
    def setUp(self):
        super().setUp()
        self.screen = fake_screen()
        self.found = clean.find(self.where)

    def clean_screen(self, open=(), busy=lambda: None, lock=None):
        return cleanscreen.CleanScreen(self.screen, self.where, lock, self.found, open, busy)

    def row(self, cs, kind, key):
        return next(n for n, r in enumerate(cs.rows()) if (r.kind, r.key) == (kind, key))


class TestTheScreen(Cleaning):
    def test_the_leftovers_and_the_runs_are_listed(self):
        cs = self.clean_screen(open={RUN2})
        cs.draw()
        text = drawn(self.screen)
        lines = text.split('\n')
        self.assertIn('AI CAN MAKE MISTAKES: CHECK IT', lines[0])
        self.assertIn('Leftovers', text)
        self.assertRegex(text, r'\[ \] AI chats\s+Claude 1, Bob 0\s+[\d.]+ KB\s+oldest')
        self.assertRegex(text, r'\[ \] Source checkouts\s+2\s+[\d.]+ KB\s+oldest 50 days ago')
        self.assertRegex(text, r'\[ \] Analyst work folders\s+2 ')
        self.assertRegex(text, r'\[ \] Saved lookups\s+12 ')
        self.assertIn('Runs, newest first (s sorts them)', text)
        # Each run: a box, its short name, its date, its size, when it was last used.
        self.assertRegex(text, r'\[ \] 10-12 wip-test-main someone\s+2026-10-12\s+[\d.]+ KB\s+40 days ago')
        # A run open here cannot be ticked.
        self.assertRegex(text, r'09-01 .*2026-09-01\s+[\d.]+ KB\s+open')
        self.assertIn('Nothing is ticked.', text)
        self.assertIn('space tick', lines[-1])

    def test_ticking_and_the_total(self):
        cs = self.clean_screen(open={RUN2})
        cs.cursor = self.row(cs, 'leftover', 'lookups')
        cs.handle(ord(' '))
        cs.cursor = self.row(cs, 'run', RUN)
        cs.handle(ord(' '))
        cs.draw()
        text = drawn(self.screen)
        self.assertRegex(text, r'\[x\] Saved lookups')
        self.assertRegex(text, r'\[x\] 10-12 wip-test-main')
        total = clean.size_text(sum(i.total() for i in self.found.lookups) + self.found.runs[0].total())
        self.assertIn(f'2 ticked, {total}', text)
        cs.handle(ord(' '))
        self.assertNotIn(('run', RUN), cs.ticked)
        # A run that is open cannot be.
        cs.cursor = self.row(cs, 'run', RUN2)
        cs.handle(ord(' '))
        self.assertNotIn(('run', RUN2), cs.ticked)
        self.assertIn('open in qa_triage now', self.screen.flash)

    def test_a_ticks_what_is_not_used_for_n_days(self):
        self.screen.ask = lambda question: '30'
        cs = self.clean_screen()
        cs.handle(ord('a'))
        self.assertEqual(cs.days, 30)
        # The old run, and the leftovers that have anything that old.
        self.assertEqual(cs.ticked, {('run', RUN), ('leftover', 'checkouts'),
                                     ('leftover', 'work')})
        self.assertEqual([c.name for c in cs.items_of('checkouts')], [self.shas[0]])
        self.assertEqual([w.name for w in cs.items_of('work')], ['teach.2/lessonB'])
        cs.draw()
        text = drawn(self.screen)
        self.assertRegex(text, r'\[x\] Source checkouts\s+1 not used for 30 days')
        self.assertRegex(text, r'\[ \] Saved lookups\s+12 ')
        self.assertIn('(not used for 30 days)', text)
        self.screen.ask = lambda question: 'soon'
        cs.handle(ord('a'))
        self.assertIn("'soon' is not a number of days", self.screen.flash)
        self.assertEqual(cs.days, 30)

    def test_s_sorts_the_runs(self):
        cs = self.clean_screen()
        names = lambda: [r.item.name for r in cs.rows() if r.kind == 'run']  # noqa: E731
        self.assertEqual(names(), [RUN, RUN2])
        # By size: the bigger run first; by last use: the one used longest ago.
        self.found.runs[1].size = 10 ** 9
        cs.handle(ord('s'))
        self.assertEqual(names(), [RUN2, RUN])
        cs.handle(ord('s'))
        self.assertEqual(names(), [RUN, RUN2])
        cs.handle(ord('s'))
        cs.draw()
        self.assertIn('Runs, newest first', drawn(self.screen))

    def test_d_deletes_what_is_ticked_after_a_box_that_lists_it(self):
        cs = self.clean_screen(open={RUN2})
        cs.cursor = self.row(cs, 'run', RUN)
        cs.handle(ord(' '))
        cs.cursor = self.row(cs, 'leftover', 'lookups')
        cs.handle(ord(' '))
        # No: nothing goes.
        self.screen.answer = lambda title, options: 1
        cs.handle(ord('d'))
        title, options, body = self.screen.boxes[-1]
        self.assertEqual((title, options), ('Delete what is ticked?', ['Yes, delete it', 'No']))
        self.assertIn('Saved lookups: 12', '\n'.join(body))
        self.assertIn('Runs: 1, ', '\n'.join(body))
        self.assertIn('It cannot be undone.', body[-1])
        self.assertTrue(self.exists(self.cache, RUN))
        self.assertEqual(self.screen.flash, 'Nothing was deleted.')
        # Yes.
        self.screen.answer = lambda title, options: 0
        cs.handle(ord('d'))
        self.assertFalse(self.exists(self.cache, RUN))
        self.assertFalse(self.exists(self.cache, 'runs', RUN))
        self.assertFalse(self.exists(self.cache, 'tracker'))
        self.assertTrue(self.exists(self.cache, RUN2, '1', 'teuthology.log'))
        self.assertTrue(self.exists(self.worktrees, self.shas[0]))
        self.assertTrue(self.exists(self.cache, 'venv', 'bin', 'python'))
        self.assertEqual(cs.ticked, set())
        self.assertEqual([r.name for r in cs.found.runs], [RUN2])
        cs.draw()
        self.assertRegex(drawn(self.screen), r'Nothing is ticked\.\s+Freed [\d.]+ KB\.')

    def test_nothing_ticked_deletes_nothing(self):
        cs = self.clean_screen()
        cs.handle(ord('d'))
        self.assertEqual(self.screen.boxes, [])
        self.assertIn('Nothing is ticked', self.screen.flash)

    def test_it_will_not_delete_while_ai_works(self):
        cs = self.clean_screen(busy=lambda: 'The judge is working in the background.')
        cs.cursor = self.row(cs, 'run', RUN)
        cs.handle(ord(' '))
        cs.handle(ord('d'))
        self.assertEqual(self.screen.boxes[-1][0], 'Cannot delete now')
        self.assertTrue(self.exists(self.cache, RUN))

    def test_it_will_not_delete_while_another_qa_triage_uses_the_cache(self):
        lock = clean.hold(self.cache)
        self.addCleanup(lock.close)
        code = ('import fcntl, sys\n'
                f'f = open({os.path.join(self.cache, clean.LOCK)!r}, "a")\n'
                'fcntl.flock(f, fcntl.LOCK_SH)\nprint("held", flush=True)\nsys.stdin.read()\n')
        p = subprocess.Popen([sys.executable, '-c', code], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.stdin.close)
        self.assertEqual(p.stdout.readline().strip(), 'held')
        cs = self.clean_screen(lock=lock)
        cs.cursor = self.row(cs, 'run', RUN)
        cs.handle(ord(' '))
        cs.handle(ord('d'))
        title, _, body = self.screen.boxes[-1]
        self.assertEqual(title, 'Cannot clean up now')
        self.assertIn('Another qa_triage on this computer is using', body[0])
        self.assertTrue(self.exists(self.cache, RUN))

    def test_a_folder_git_refuses_is_said_after_the_rest_goes(self):
        write(f'{self.worktrees}/{self.shas[0]}/f0', 'changed')
        cs = self.clean_screen()
        cs.cursor = self.row(cs, 'leftover', 'checkouts')
        cs.handle(ord(' '))
        cs.handle(ord('d'))
        title, _, body = self.screen.boxes[-1]
        self.assertEqual(title, 'Some things were left')
        self.assertIn(self.shas[0], body[0])
        self.assertTrue(self.exists(self.worktrees, self.shas[0]))
        self.assertFalse(self.exists(self.worktrees, self.shas[1]))


class TestCleanUpAndExit(Cleaning):
    def asked(self, answer):
        self.screen.answer = lambda title, options: answer
        return cleanscreen.confirm_exit(self.screen, self.found, self.where,
                                        '~/.config/qa_triage/config.yaml')

    def test_the_box_says_what_goes_and_what_stays(self):
        self.assertEqual(self.asked(0), 'all')
        title, options, body = self.screen.boxes[-1]
        text = '\n'.join(body)
        self.assertEqual(title, 'Clean up and exit')
        self.assertEqual(options, ['Delete everything and exit', 'Cancel'])
        self.assertRegex(text, r'Runs \(2\): [\d.]+ KB, their results and drafts')
        self.assertRegex(text, r'Downloaded job files: [\d.]+ KB')
        self.assertRegex(text, r'Source checkouts \(2\): ')
        self.assertRegex(text, r'Analyst work folders \(2\): ')
        self.assertRegex(text, r'AI chats \(Claude 3, Bob 2\): ')
        self.assertRegex(text, r'Saved lookups \(12\): ')
        self.assertIn('The Python environment: ', text)
        self.assertIn('made again the next time you start qa_triage', text)
        self.assertIn('Your settings and keys in ~/.config/qa_triage/config.yaml, and '
                      'qa_triage\'s own code.', text)
        self.assertIn('mystery.txt in the cache, which qa_triage does not know', text)
        self.assertNotIn('Not shared yet', text)

    def test_cancel_deletes_nothing(self):
        self.assertIsNone(self.asked(1))
        self.assertEqual(self.screen.flash, 'Nothing was deleted.')
        self.screen.answer = lambda title, options: None
        self.assertIsNone(cleanscreen.confirm_exit(self.screen, self.found, self.where, None))

    def test_work_not_shared_yet_is_offered_to_keep(self):
        self.share_library()
        self.found = clean.find(self.where)
        self.assertEqual(self.asked(0), 'keep')
        title, options, body = self.screen.boxes[-1]
        text = '\n'.join(body)
        self.assertEqual(options, ['Keep what is not shared yet, delete the rest, and exit',
                                   'Delete everything and exit', 'Cancel'])
        self.assertIn('Not shared yet, in the library clone library: 2 changes.', text)
        self.assertIn('    a doubt', text)
        self.assertIn('also deletes the work above that is not shared yet', text)
        self.assertEqual(self.asked(1), 'all')
        self.assertIsNone(self.asked(2))


class TestOptions(Reviewing):
    def screen(self):
        screen = fake_screen()
        screen.model = tui.Model(self.review)
        screen.offered, screen.queued = set(), []
        screen.selecting = lambda key: False
        screen.focus, screen.pane_room = 'list', 5
        return screen

    def test_the_options_box_has_the_two_cleanup_choices(self):
        screen = self.screen()
        self.review.analyst = None
        with mock.patch.object(cleanscreen, 'clean_up') as up:
            screen.answer = lambda title, options: 3
            self.assertIsNone(screen.options())
        self.assertEqual(up.call_count, 1)
        title, options, _ = screen.boxes[-1]
        self.assertEqual(title, 'Options')
        self.assertEqual(options[3:], ['Clean up: choose runs and leftovers to delete',
                                       'Clean up and exit: delete everything qa_triage keeps '
                                       'on this computer'])

    def test_clean_up_and_exit_quits_the_review(self):
        screen = self.screen()
        self.review.analyst = None
        screen.answer = lambda title, options: 4
        with mock.patch.object(cleanscreen, 'clean_up_and_exit', return_value='keep'):
            self.assertEqual(screen.handle(ord('o')), 'quit')
        self.assertEqual(screen.leaving, 'keep')
        # Cancelled, it goes on.
        screen.leaving = None
        with mock.patch.object(cleanscreen, 'clean_up_and_exit', return_value=None):
            self.assertIsNone(screen.handle(ord('o')))
        self.assertIsNone(screen.leaving)

    def test_it_refuses_while_ai_works_in_the_background(self):
        screen = self.screen()
        screen.bg = {'thread': SimpleNamespace(is_alive=lambda: True), 'title': 'The judge on 3'}
        self.review.args.cache = os.path.join(self.root, 'cache')
        self.assertIsNone(cleanscreen.clean_up_and_exit(screen))
        title, _, body = screen.boxes[-1]
        self.assertEqual(title, 'Cannot clean up now')
        self.assertIn('The judge on 3 is working in the background', body[0])

    def test_it_refuses_while_ai_works_in_another_watched_run(self):
        # Under watch, an agent in another run's review could have its work folder or
        # chat deleted under it.
        screen = self.screen()
        other = SimpleNamespace(bg={'thread': SimpleNamespace(is_alive=lambda: True)})
        screen.watching = SimpleNamespace(reviews={}, screens={RUN: screen, RUN2: other})
        self.review.args.cache = os.path.join(self.root, 'cache')
        self.assertIsNone(cleanscreen.clean_up_and_exit(screen))
        title, _, body = screen.boxes[-1]
        self.assertEqual(title, 'Cannot clean up now')
        self.assertIn('The AI is working in the background in the run', body[0])
        # Once it has finished, cleaning may go ahead.
        other.bg = None
        self.assertIsNone(cleanscreen.refusal(screen))

    def test_the_runs_open_here_are_marked(self):
        screen = self.screen()
        self.assertEqual(cleanscreen.open_runs(screen), {RUN})
        screen.watching = SimpleNamespace(reviews={'other': SimpleNamespace(
            session=SimpleNamespace(run=RUN2))})
        self.assertEqual(cleanscreen.open_runs(screen), {RUN, RUN2})


class TestLeavingFromTheCommand(Cleaning):
    def args(self):
        return SimpleNamespace(
            cache=self.cache, worktrees=self.worktrees, git=self.ceph, lock=None, plain=False,
            quiet=False, judge='none', settings={'agents': {}}, analyst=None)

    def test_cmd_review_deletes_once_the_screen_has_gone(self):
        review = mock.Mock()
        review.session = SimpleNamespace(stop=threading.Event())
        seen = []

        def screen(review_, load, leave=None):
            # The screen's last word, as Options leaves it.
            leave['clean'] = 'all'
            seen.append(os.path.exists(f'{self.cache}/{RUN}'))
            return 'Report: x'
        out, err = Terminal(), io.StringIO()
        with mock.patch.object(cli, 'make_judge'), mock.patch.object(cli, 'make_analyst'), \
                mock.patch.object(cli, 'unready', return_value=None), \
                mock.patch.object(cli, 'reviewing', return_value=(review, None)), \
                mock.patch.object(tui, 'run', screen), mock.patch('sys.stdout', out), \
                mock.patch('sys.stderr', err):
            self.assertEqual(cli.cmd_review(self.args(), None), 0)
        # Nothing was deleted while the screen was up; the work in the background was
        # stopped; then everything went.
        self.assertEqual(seen, [True])
        review.stop.assert_called_once_with()
        self.assertTrue(review.session.stop.is_set())
        self.assertFalse(self.exists(self.cache, RUN))
        self.assertFalse(self.exists(self.cache, 'venv'))
        self.assertTrue(self.exists(self.cache, 'mystery.txt'))
        printed = out.getvalue()
        self.assertIn('Deleted 2 runs.', printed)
        self.assertIn('Freed ', printed)
        self.assertIn('mystery.txt', printed)

    def test_cmd_review_without_clean_up_deletes_nothing(self):
        review = mock.Mock()
        review.session = SimpleNamespace(stop=threading.Event())
        with mock.patch.object(cli, 'make_judge'), mock.patch.object(cli, 'make_analyst'), \
                mock.patch.object(cli, 'unready', return_value=None), \
                mock.patch.object(cli, 'reviewing', return_value=(review, None)), \
                mock.patch.object(tui, 'run', lambda r, l, leave=None: 'Report: x'), \
                mock.patch('sys.stdout', Terminal()):
            self.assertEqual(cli.cmd_review(self.args(), None), 0)
        self.assertTrue(self.exists(self.cache, RUN))
        review.stop.assert_not_called()

    def test_what_is_not_shared_yet_stays_when_the_person_said_keep(self):
        clone = self.share_library()
        review = mock.Mock()
        review.session = SimpleNamespace(stop=threading.Event())

        def screen(review_, load, leave=None):
            leave['clean'] = 'keep'
            return ''
        out = Terminal()
        with mock.patch.object(cli, 'make_judge'), mock.patch.object(cli, 'make_analyst'), \
                mock.patch.object(cli, 'unready', return_value=None), \
                mock.patch.object(cli, 'reviewing', return_value=(review, None)), \
                mock.patch.object(tui, 'run', screen), mock.patch('sys.stdout', out), \
                mock.patch('sys.stderr', io.StringIO()):
            cli.cmd_review(self.args(), None)
        self.assertTrue(self.exists(clone, 'problems', '3.yaml'))
        self.assertTrue(self.exists(self.cache, 'pending', 'run_1.json'))
        self.assertIn('Kept: the library clone library, with 2 not shared yet.', out.getvalue())

    def test_watchs_summary_can_be_made(self):
        # Jonathan Bailey: watch with two runs stopped at once with AttributeError, as its
        # summary's cache() is the watching's, which Screen read before it was set.
        watching = mock.Mock(cache=self.cache, reviews={}, library=None)
        with mock.patch.object(curses, 'curs_set'), \
                mock.patch.object(curses, 'has_colors', return_value=False), \
                mock.patch.object(tui.Screen, 'set_mouse'):
            summary = tui.Summary(mock.Mock(getmaxyx=lambda: (40, 110)),
                                  tui.SummaryModel(watching), watching)
        self.assertIs(summary.watching, watching)
        self.assertEqual(summary.cache(), self.cache)

    def test_watch_hands_the_choice_back(self):
        leave = {}

        class Watching:
            def __init__(self, *args):
                self.reviews, self.leaving = {}, 'all'

            def run(self):
                pass
        with mock.patch.object(tui, 'Watching', Watching), \
                mock.patch.object(curses, 'wrapper', lambda show: show(None)), \
                mock.patch.object(tui, 'terminal'):
            tui.watch_runs({}, None, None, self.cache, 'main', leave)
        self.assertEqual(leave, {'clean': 'all'})
        # And what the person chose is done, with the runs' work stopped first.
        stopped = []
        out = io.StringIO()
        with mock.patch('sys.stdout', out), mock.patch('sys.stderr', io.StringIO()):
            self.assertEqual(cli.finish_clean(self.args(), leave, lambda: stopped.append(1)), 0)
        self.assertEqual(stopped, [1])
        self.assertFalse(self.exists(self.cache, RUN))


class TestOnATerminal(Cleaning):
    def test_qa_triage_clean_opens_the_screen_and_q_closes_it(self):
        # The real curses screen, on a pseudo-terminal, over temporary folders and a
        # temporary HOME: it measures, shows the screen, and goes back at q.
        config = write(f'{self.root}/config.yaml', '{}\n')
        master, slave = pty.openpty()
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = dict(os.environ, HOME=self.root, TERM='xterm', PYTHONPATH=here,
                   XDG_CONFIG_HOME=f'{self.root}/.config', LINES='40', COLUMNS='110')
        env.pop('QA_TRIAGE_CACHE', None)
        p = subprocess.Popen([sys.executable, '-m', 'qa_triage', '--config', config, '--cache',
                              self.cache, '--set', f'worktrees={self.worktrees}', '--set',
                              f'git={self.ceph}', 'clean'], stdin=slave, stdout=slave,
                             stderr=slave, env=env, cwd=self.root, close_fds=True)
        os.close(slave)
        self.addCleanup(os.close, master)
        seen, deadline = b'', time.time() + 30
        while b'Nothing is ticked' not in seen and time.time() < deadline:
            if select.select([master], [], [], 0.5)[0]:
                try:
                    seen += os.read(master, 65536)
                except OSError:
                    break
        os.write(master, b'q')
        # Read what it says as it goes, as a terminal does, until it ends.
        deadline = time.time() + 20
        while p.poll() is None and time.time() < deadline:
            if select.select([master], [], [], 0.2)[0]:
                try:
                    seen += os.read(master, 65536)
                except OSError:
                    break
        # The terminal reads nothing more once it has closed it, which may be before it
        # has ended: wait for that, up to the deadline.
        try:
            status = p.wait(timeout=max(0.1, deadline - time.time()))
        except subprocess.TimeoutExpired:
            status = None
            p.kill()
            p.wait()
        self.assertIn(b'Leftovers', seen)
        self.assertIn(b'Nothing is ticked', seen)
        self.assertEqual(status, 0, seen[-500:])
        # It only looked: everything is where it was.
        self.assertTrue(self.exists(self.cache, RUN, '1', 'teuthology.log'))


if __name__ == '__main__':
    import unittest
    unittest.main()
