import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from types import SimpleNamespace
from unittest import mock

from test_review import Reviewing

from qa_triage import trackerpane, tui
from triage_core.screen import parts

ISSUE = {'id': 100, 'subject': 'op reply lost', 'project': {'name': 'RADOS'},
         'tracker': {'name': 'Bug'}, 'status': {'name': 'Pending Backport'},
         'priority': {'name': 'Normal'}, 'author': {'name': 'A Person'},
         'assigned_to': {'name': 'B Person'}, 'created_on': '2026-10-01T10:00:00Z',
         'updated_on': '2026-11-28T14:02:16Z',
         'custom_fields': [{'id': 21, 'name': 'Pull request ID', 'value': '72783'},
                           {'id': 2, 'name': 'Backport', 'value': 'tentacle'}],
         'description': 'The OSD drops the reply.\nSeen in /a/run/1',
         'journals': [{'user': {'name': 'D Person'}, 'created_on': '2026-10-02T09:00:00Z',
                       'details': [{'property': 'attr', 'name': 'status_id', 'old_value': '1',
                                    'new_value': '3'}]},
                      {'user': {'name': 'C Person'}, 'created_on': '2026-11-02T09:00:00Z',
                       'notes': 'Seen again.',
                       'details': [{'property': 'attr', 'name': 'status_id', 'old_value': '1',
                                    'new_value': '3'}]},
                      {'user': {'name': 'E Person'}, 'created_on': '2026-11-03T09:00:00Z',
                       'notes': 'Merged.'}]}
PULL = {'number': 72783, 'title': 'osd: keep the reply', 'state': 'merged', 'draft': False,
        'author': 'dev', 'base': 'main', 'created': '2026-10-02T00:00:00Z',
        'updated': '2026-11-01T00:00:00Z', 'merged': '2026-11-01T00:00:00Z',
        'closed': '2026-11-01T00:00:00Z', 'labels': ['core'], 'merge_commit': 'abc',
        'body': 'Fixes: https://tracker.ceph.com/issues/100'}
NAMES = {'status': {1: 'New', 3: 'Pending Backport'}, 'tracker': {1: 'Bug'},
         'priority': {4: 'Normal'}}


class FakeTracker:
    url = 'https://tracker.ceph.com'

    def __init__(self, issues=None, fail=None):
        self.issues, self.fail, self.asked = issues or {}, fail, []

    def issue(self, number):
        self.asked.append(number)
        if self.fail:
            raise self.fail
        return self.issues[number]

    def names(self):
        if self.fail:
            raise self.fail
        return NAMES

    def link(self, number):
        return f'{self.url}/issues/{number}'


class FakeGitHub:
    def __init__(self, pulls):
        self.pulls = pulls

    def pull(self, number):
        return self.pulls[int(number)]


def texts(lines):
    return [parts(line)[0] for line in lines]


def read(reader, kind, number):
    """The lines of what reader shows, once it has read it."""
    reader.lines(kind, number)
    reader.threads[(kind, number)].join(5)
    return reader.lines(kind, number)


class TestWhatItShows(unittest.TestCase):

    def result(self, problem=None, blamed=(), candidates=()):
        return SimpleNamespace(problem=problem, blamed=list(blamed), candidates=list(candidates))

    def test_the_issue_the_group_is_placed_in_first(self):
        problem = SimpleNamespace(tracker='https://tracker.ceph.com/issues/100',
                                  also=['51742', '100'])
        self.assertEqual(trackerpane.shown_for([self.result(problem)]), [
            ('issue', 100, 'the group is placed in it'),
            ('issue', 51742, 'its record says people place these failures in it too')])

    def test_a_pr(self):
        # A record of a PR, and a PR under test an analysis found caused the failure.
        problem = SimpleNamespace(tracker='https://github.com/ceph/ceph/pull/68305', also=[])
        self.assertEqual(trackerpane.shown_for([self.result(problem)]),
                         [('pr', 68305, 'the group is placed in it')])
        nearly = SimpleNamespace(tracker='https://tracker.ceph.com/issues/7')
        self.assertEqual(
            trackerpane.shown_for([self.result(blamed=[('PR #123', 'the analyst (x)', 'it did')],
                                               candidates=[nearly])]),
            [('pr', 123, 'the analyst (x) found that it caused the failure'),
             ('issue', 7, 'a record that nearly fits, which its checks did not confirm')])

    def test_nothing(self):
        self.assertEqual(trackerpane.shown_for([self.result()]), [])
        self.assertEqual(trackerpane.shown_for([]), [])


class TestReading(unittest.TestCase):

    def setUp(self):
        self.cache = tempfile.mkdtemp(prefix='qa_triage-trackerpane-')
        self.addCleanup(shutil.rmtree, self.cache)

    def test_an_issue_as_bug_scrub_shows_it(self):
        reader = trackerpane.Reader(self.cache, FakeTracker({100: ISSUE}),
                                    FakeGitHub({72783: PULL}))
        self.assertIn(reader.lines('issue', 100)[0], [(trackerpane.READING, 'section'),
                                                      ('#100 op reply lost', 'section')])
        lines = texts(read(reader, 'issue', 100))
        self.assertFalse(reader.reading())
        self.assertEqual(lines[:2], ['#100 op reply lost', '  https://tracker.ceph.com/issues/100'])
        for line in ('  status: Pending Backport', '  assigned to: B Person',
                     '  Pull request ID: 72783', '  Backport: tentacle', 'Description',
                     '  The OSD drops the reply.', '      - status: New -> Pending Backport',
                     '      Seen again.', 'PR 72783: https://github.com/ceph/ceph/pull/72783',
                     '  state: merged'):
            self.assertIn(line, lines)
        # Comments and the last entries are open; an older change folds to a line.
        self.assertIn('History (3 entries, newest first)', lines)
        self.assertLess(lines.index('  ▾ 2026-11-02 09:00  C Person', lines.index(
            'History (3 entries, newest first)')), lines.index(
            '  ▸ 2026-10-02 09:00  D Person: status: New -> Pending Backport'))
        self.assertIn('  ▸ 2026-10-02 09:00  D Person: status: New -> Pending Backport', lines)
        self.assertIn('  ▾ 2026-11-02 09:00  C Person', lines)
        # Not bug_scrub's own: what its tree read, what it recommends, and enter, which
        # opens an entry there.
        self.assertFalse(any('what the tree read' in line or 'enter opens' in line
                             for line in lines))
        # Read once a review.
        self.assertIs(reader.lines('issue', 100), reader.lines('issue', 100))
        self.assertEqual(reader.tracker.asked, [100])

    def test_the_tracker_cannot_be_read(self):
        read(trackerpane.Reader(self.cache, FakeTracker({100: ISSUE}), FakeGitHub({72783: PULL})),
             'issue', 100)
        # What was read before is shown, saying so; what the history's ids name too.
        down = FakeTracker(fail=urllib.error.URLError('no route'))
        lines = texts(read(trackerpane.Reader(self.cache, down, FakeGitHub({})), 'issue', 100))
        self.assertTrue(lines[0].startswith('The tracker could not be read now (URLError: '))
        self.assertIn('as it was when it was read before, 20', lines[0])
        self.assertIn('#100 op reply lost', lines)
        self.assertIn('      - status: New -> Pending Backport', lines)
        with open(os.path.join(self.cache, trackerpane.DIRECTORY, trackerpane.NAMES)) as f:
            self.assertEqual(json.load(f)['status'], {'1': 'New', '3': 'Pending Backport'})
        # Where nothing was, it says so.
        lines = texts(read(trackerpane.Reader(self.cache, down, FakeGitHub({})), 'issue', 200))
        self.assertTrue(lines[0].startswith('TR 200: it could not be read: URLError'))
        self.assertEqual(lines[1], '  https://tracker.ceph.com/issues/200')

    def test_a_pr(self):
        lines = texts(read(trackerpane.Reader(self.cache, FakeTracker(), FakeGitHub({72783: PULL})),
                           'pr', 72783))
        self.assertEqual(lines[:2], ['PR 72783 osd: keep the reply',
                                     '  https://github.com/ceph/ceph/pull/72783'])
        self.assertIn('  state: merged', lines)
        self.assertIn('  Fixes: https://tracker.ceph.com/issues/100', lines)


class TestThePane(Reviewing):
    """The tracker pane on the right of the review's list and lower pane."""

    def screen(self, width=160):
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.settings, screen.flash, screen.bg = \
            tui.Model(self.review), {}, None, None
        screen.size = (40, width)
        screen.stdscr = mock.Mock(getmaxyx=lambda: screen.size, getbegyx=lambda: (0, 0))
        screen.colours, screen.mouse_on, screen.linking = {}, False, False
        screen.shadow, screen.links, screen.columns = {}, [], []
        screen.anchor = screen.extent = screen.kept = screen.event = None
        screen.focus, screen.top, screen.seen, screen.held = 'list', 0, 0, None
        screen.pane_for, screen.pane_top, screen.tick = None, 0, 0
        screen.queued, screen.offered, screen.side_on = [], set(), True
        screen.selecting = lambda key: False
        issue = dict(ISSUE, description='\n'.join(f'line {n}' for n in range(60)))
        screen.tracker_reader = trackerpane.Reader(self.review.args.cache,
                                                   FakeTracker({100: issue}),
                                                   FakeGitHub({72783: PULL}))
        return screen

    def test_beside_the_list(self):
        screen = self.screen()
        screen.draw()
        left = 160 - 160 * trackerpane.SHARE // 100
        self.assertEqual(screen.shadow[2][left:], '│  TR 100: the group is placed in it ')
        self.assertEqual(screen.shadow[3][left:], f'│ {trackerpane.READING}')
        # The list and the lower pane keep to the left.
        self.assertTrue(all(screen.shadow[y][left] == '│' for y in range(2, 30)))
        self.assertEqual(screen.columns, [(0, left), (left + 1, 160)])
        self.assertTrue(screen.side_reading() or screen.tracker_reader.got)
        screen.tracker_reader.threads[('issue', 100)].join(5)
        screen.draw()
        self.assertEqual(screen.shadow[3][left:], '│ #100 op reply lost')
        self.assertEqual(screen.shadow[2][left:],
                         f'│  TR 100: the group is placed in it ({len(screen.side_lines)} lines; '
                         'tab scrolls it) ')
        # tab goes from the list to the lower pane, to the tracker, and back.
        for focus in ('pane', 'side', 'list'):
            screen.handle(9)
            self.assertEqual(screen.focus, focus)
        screen.handle(9)
        screen.handle(9)
        screen.handle(tui.curses.KEY_DOWN)
        self.assertEqual(screen.side_top, 1)
        screen.draw()
        self.assertTrue(screen.shadow[2][left + 1:].startswith(
            '> TR 100: the group is placed in it: lines 2-'))
        self.assertEqual(screen.shadow[3][left:], '│   https://tracker.ceph.com/issues/100')
        # y copies it.
        copied = []
        with mock.patch.object(tui, 'copy', lambda text: copied.append(text) or 'pbcopy'):
            screen.handle(ord('y'))
        self.assertTrue(copied[0].startswith('#100 op reply lost\n'))
        self.assertEqual(screen.flash, 'Copied the tracker pane to the clipboard with pbcopy.')
        # The wheel over it scrolls it, and a click goes into it; elsewhere, not.
        screen.focus, screen.resize = 'list', (lambda: False)
        screen.event, screen.mouse = SimpleNamespace(x=left + 5), lambda: ('down', 10)
        screen.handle(tui.curses.KEY_MOUSE)
        self.assertEqual(screen.side_top, 1 + tui.WHEEL)
        screen.event, screen.mouse = SimpleNamespace(x=left + 5), lambda: ('click', 10)
        screen.handle(tui.curses.KEY_MOUSE)
        self.assertEqual(screen.focus, 'side')
        screen.event, screen.mouse = SimpleNamespace(x=5), lambda: ('click', 25)
        screen.handle(tui.curses.KEY_MOUSE)
        self.assertEqual(screen.focus, 'pane')
        # Another group, from the top: group 2 is placed in nothing, and TR 100's record
        # nearly fits it.
        screen.model.selected = 1
        screen.draw()
        self.assertEqual(screen.side_top, 0)
        self.assertEqual(screen.shadow[2][left:], '│  TR 100: a record that nearly fits, which '
                                                  'its checks did not confirm ')
        r = screen.model.groups()[1][1][0]
        r.candidates = []
        screen.draw()
        self.assertEqual(screen.shadow[2][left:], '│  The tracker ')
        self.assertEqual(screen.shadow[3][left:] + screen.shadow[4][left + 1:],
                         '│ The group is placed in no tracker issue or PR, and no record nearly '
                         '  fits it.')

    def test_shown_and_hidden(self):
        screen = self.screen()
        cache = self.review.args.cache
        screen.handle(ord('T'))
        self.assertEqual((screen.side_on, tui.layout(cache)['tracker']), (False, False))
        self.assertEqual(screen.flash, 'The tracker pane is hidden. Press T to show it again.')
        screen.draw()
        self.assertNotIn('│', screen.shadow[3])
        screen.handle(ord('T'))
        self.assertTrue(tui.layout(cache)['tracker'])
        self.assertIn('the keys and the wheel scroll it', screen.flash)
        # Kept for the next review.
        with mock.patch.object(tui.curses, 'curs_set'), \
                mock.patch.object(tui.curses, 'has_colors', lambda: False), \
                mock.patch.object(tui.Screen, 'set_mouse'), \
                mock.patch.object(tui.curses, 'tigetstr', lambda name: b''):
            self.assertTrue(tui.Screen(mock.Mock(), tui.Model(self.review)).side_on)
        # Too narrow: not shown, and it says so; a pane it was in, the list has.
        screen.size, screen.focus = (40, 100), 'side'
        screen.draw()
        self.assertNotIn('│', screen.shadow[3])
        self.assertEqual(screen.focus, 'list')
        screen.handle(ord('T'))
        screen.handle(ord('T'))
        self.assertIn('needs a terminal at least 120 columns wide; this is 100', screen.flash)
        for focus in ('pane', 'list'):
            screen.handle(9)
            self.assertEqual(screen.focus, focus)


if __name__ == '__main__':
    unittest.main()
