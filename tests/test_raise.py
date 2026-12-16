"""Raising a tracker issue the light way: the judge recommends the analyst, the analyst
suggests an issue, and file gives a link to the tracker's filled-in new-issue form and
creates nothing. Offline: the agents are fakes, and nothing reaches the tracker."""

import json
import os
import unittest
import urllib.parse
from unittest import mock

import test_learn
from test_learn import ISSUE, LEAK, FakeAnalyst, answer
from test_review import Reviewing

from qa_triage import learn, report, tui
from qa_triage.graph import Triage
from triage_core import places

WHY = 'no record explains it, and a lesson could place such jobs itself'
SUGGESTED = {'subject': 'valgrind reports a definite leak in malloc',
             'description': f'The leak, seen in the job:\n\n<pre>\nteuthology.log: {LEAK}\n</pre>',
             'why': 'no issue fits', 'evidence': [{'file': 'teuthology.log', 'text': LEAK}]}


def query(link):
    """{field: value} of a new-issue link, and its path."""
    parts = urllib.parse.urlsplit(link)
    return parts.path, dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))


class TestTheLink(unittest.TestCase):
    """places.new_issue_link."""

    def test_the_form_is_filled_in_as_a_bug_and_everything_is_encoded(self):
        subject, text = 'a & b: "c" #1', 'line one\nline two é & <pre>'
        link, shown, cut = places.new_issue_link(subject, text, 'rados')
        self.assertTrue(link.startswith('https://tracker.ceph.com/projects/rados/issues/new'
                                        '?issue[tracker_id]=1&issue[subject]='))
        self.assertEqual((shown, cut), (text, False))
        path, fields = query(link.replace('[', '%5B').replace(']', '%5D'))
        self.assertEqual(path, '/projects/rados/issues/new')
        self.assertEqual((fields['issue[tracker_id]'], fields['issue[subject]'],
                          fields['issue[description]']), ('1', subject, text))
        # No raw space, newline or ampersand of the text is left in it.
        self.assertNotIn(' ', link)
        self.assertNotIn('\n', link)
        self.assertEqual(link.count('&'), 2)

    def test_a_long_description_is_cut_at_a_line_and_says_where_the_rest_is(self):
        lines = [f'log line {n}: ' + 'x' * 70 for n in range(300)]
        whole = '\n'.join(lines)
        link, shown, cut = places.new_issue_link('a subject', whole, 'rados')
        self.assertLessEqual(len(link.encode()), places.LINK_MOST)
        self.assertEqual(places.LINK_MOST, 2400)
        self.assertTrue(cut)
        self.assertTrue(shown.endswith('\n\n' + places.LINK_CUT))
        kept = shown[:-len(places.LINK_CUT)].rstrip('\n').split('\n')
        self.assertEqual(kept, lines[:len(kept)])
        self.assertTrue(0 < len(kept) < len(lines))
        # As many lines as fit: a line is under 100 bytes, and the link is full.
        self.assertGreater(len(link.encode()), places.LINK_MOST - 100)
        self.assertEqual(query(link.replace('[', '%5B').replace(']', '%5D'))[1][
            'issue[description]'], shown)

    def test_a_subject_too_long_for_the_link_is_cut_too(self):
        link, shown, cut = places.new_issue_link('é' * 255, 'text\n' * 400, 'rados')
        self.assertLessEqual(len(link.encode()), places.LINK_MOST)
        self.assertTrue(cut)

    def test_a_tracker_that_is_not_redmine_gives_no_link(self):
        with mock.patch('triage_core.places.tracker_kind', return_value='github'):
            self.assertEqual(places.new_issue_link('s', 'd', 'rados'), (None, 'd', False))


class Raising(Reviewing):
    """A review whose group 3 is new."""

    def group3(self):
        return self.review.group('3')[0]

    @property
    def n(self):
        """The number of the group of job 3."""
        return str(self.review.number_of(self.group3()))

    def suggest(self, **more):
        rs = self.group3()
        rs[0].analysis = {'analyst': 'cheap', 'assessment': 'right', 'problem': None,
                          'summary': 'a leak', 'explanation': 'A leak, in malloc.',
                          'raise': dict(SUGGESTED, **more)}
        return rs


class TestTheJudgeRecommends(Raising):
    def test_it_is_kept_shown_with_how_to_ask_and_tagged(self):
        self.judge.verdict = dict(self.judge.verdict, analyst=WHY)
        self.run_command(f'judge {self.n}')
        rs = self.group3()
        self.assertEqual(rs[0].agent['analyst'], WHY)
        said, _ = self.run_command(f'show {self.n}')
        self.assertIn(f'The judge recommends asking the analyst: {WHY}.', said)
        self.assertIn('press l on this group', said)
        self.assertIn('Learn (l) on the group\'s page', said)
        self.assertIn(f'type learn {self.n} (the terminal review)', said)
        self.assertIn('It costs AI.', said)
        # The group's row in the list says so, in the full screen and the web review.
        self.assertTrue(report.row('other', rs).endswith(report.ANALYST_TAG))
        # Nothing was asked of the analyst.
        self.assertEqual(self.analyst.prompts, [])
        # Once the analyst has explained it, the recommendation is spent.
        self.suggest()
        self.assertNotIn('recommends asking the analyst', self.run_command(f'show {self.n}')[0])
        self.assertFalse(report.row('other', rs).endswith(report.ANALYST_TAG))

    def test_no_recommendation_no_tag(self):
        self.run_command(f'judge {self.n}')
        said, _ = self.run_command(f'show {self.n}')
        self.assertNotIn('recommends asking', said)
        self.assertNotIn(report.ANALYST_TAG, report.row('other', self.group3()))

    def test_the_prompt_and_the_schema_ask_for_it(self):
        from qa_triage import agents
        self.assertIn('analyst', json.loads(agents.schema('verdict'))['properties'])
        self.assertNotIn('analyst', json.loads(agents.schema('verdict'))['required'])
        with open(os.path.join(agents.PROMPTS, 'judge.md')) as f:
            self.assertIn('"analyst" recommends asking the analyst', f.read())


class TestTheAnalystSuggests(Raising):
    def test_issue_text_uses_the_suggestion_and_names_no_agent(self):
        self.suggest(description='The leak, as cheap saw it.')
        subject, description = self.review.issue_text(self.group3())
        self.assertEqual(subject, SUGGESTED['subject'])
        self.assertIn('The leak, as the analysis saw it.', description)
        self.assertNotIn('cheap', description)
        # A comment that it was seen again is still the template's.
        self.assertNotIn('The leak', self.review.issue_text(self.group3(), seen=True)[1])

    def test_without_a_suggestion_it_is_the_template(self):
        subject, description = self.review.issue_text(self.group3())
        self.assertNotEqual(subject, SUGGESTED['subject'])
        self.assertIn('Seen in', description)

    def test_it_is_shown_with_how_to_raise_it_and_the_issue_way_is_recommended(self):
        self.suggest()
        said, _ = self.run_command(f'show {self.n}')
        self.assertIn(f'The analyst suggests raising a tracker issue: {SUGGESTED["subject"]}',
                      said)
        self.assertIn('press i on this group and choose "Open a new tracker issue"', said)
        self.assertIn(f'type file {self.n} (the terminal review)', said)
        self.assertIn(f'track {self.n} NUMBER', said)
        ways = self.review.ways(self.group3())
        issue = next(w for w in ways if w['way'] == 'issue')
        self.assertTrue(issue['recommended'])
        self.assertEqual(issue['says'], 'Open a new tracker issue in rados, filled in, to '
                                        'create there')

    def test_no_suggestion_no_advice(self):
        self.assertNotIn('suggests raising', self.run_command(f'show {self.n}')[0])

    def test_a_person_who_asked_for_a_lesson_gets_the_analyst_asked_when_nothing_is_found(self):
        learner = fixture()
        results = [Triage(learn.db.load(learner.problems)).run(learner.jobs['3'],
                                                                 learner.files['3'])]
        results[0].agent = {'judge': 'cheap', 'verdict': 'new', 'searches': ['bouncing primary']}
        results[0].group = '3'

        def run(person, analyst):
            return learn.learn_from_run(
                results, lambda j: learner.files[j.id], lambda run: learner.jobs,
                learner.problems, learner.labels, analyst, learner.workdir, lambda n: ISSUE,
                lambda words: [], [], 5, say=learner.said.append, person=person)
        # Training spends nothing on it: a person should file one.
        training = FakeAnalyst([answer(None, quotes=(('teuthology.log', 'FAILED test'),),
                                       assessment='right')])
        [line] = run(False, training)
        self.assertIn('a person should file one', line)
        self.assertEqual(training.prompts, [])
        asked = FakeAnalyst([answer(None, quotes=(('teuthology.log', 'FAILED test'),),
                                    assessment='right')])
        run(True, asked)
        self.assertEqual(len(asked.prompts), 1)
        with open(os.path.join(learner.workdir, '3', 'doubt.yaml')) as f:
            text = f.read()
        self.assertIn('found nothing', text)
        self.assertIn('suggest the tracker issue to raise for it, in "raise"', text)

    def test_the_review_asks_for_a_lesson_as_a_person(self):
        with mock.patch('qa_triage.review.learn_from_run', return_value=[]) as lesson:
            self.run_command(f'learn {self.n}')
        self.assertTrue(lesson.call_args.kwargs['person'])


def fixture():
    """A TestDoubt that has been set up, for its jobs, archives and directories."""
    found = test_learn.TestDoubt('test_dry_run')
    found.setUp()
    return found


class TestTheChecks(unittest.TestCase):
    """learn.raise_faults, and what Doubt.check does with a suggestion."""

    def setUp(self):
        self.fix = fixture()
        self.workdir = self.fix.workdir
        self.fix.doubt(FakeAnalyst([])).setup()

    def checked(self, raising):
        doubt = self.fix.doubt(FakeAnalyst([]))
        doubt.setup()
        given = answer(None, assessment='right', **{'raise': raising})
        ok, lines, _ = doubt.check(given)
        return given, ok, lines

    def test_a_suggestion_with_its_lines_in_the_logs_is_kept(self):
        _, same, _ = self.checked(None)
        given, ok, lines = self.checked(dict(SUGGESTED))
        self.assertEqual(ok, same, lines)
        self.assertEqual(given['raise']['subject'], SUGGESTED['subject'])
        self.assertFalse([line for line in lines if 'dropped' in line])

    def test_a_quote_not_in_the_logs_drops_the_suggestion_and_the_rest_stands(self):
        bad = dict(SUGGESTED, evidence=[{'file': 'teuthology.log', 'text': 'not in any log'}])
        _, same, _ = self.checked(None)
        given, ok, lines = self.checked(bad)
        self.assertIsNone(given['raise'])
        self.assertEqual(ok, same, lines)
        self.assertTrue(any(line.startswith('note  the suggestion to raise a tracker issue '
                                            'was dropped') and 'not in any log' in line
                            for line in lines), lines)

    def test_the_text_is_for_anyone_to_read(self):
        faults = learn.raise_faults
        self.assertEqual(faults(dict(SUGGESTED), self.workdir), [])
        self.assertTrue(faults(dict(SUGGESTED, subject='s' * 256), self.workdir))
        self.assertEqual(faults(dict(SUGGESTED, subject='s' * 255), self.workdir), [])
        # Its log lines are checked through its evidence: a suggestion that quotes none is
        # not shown.
        self.assertEqual(faults(dict(SUGGESTED, evidence=[]), self.workdir),
                         ['it quotes no log line as evidence'])
        home = os.path.expanduser('~')
        for leak in (f'see {home}/work/x.log', 'with REDMINE_API_KEY=abc', '(cost 0.50)'):
            self.assertTrue(faults(dict(SUGGESTED, description=leak, evidence=[]),
                                   self.workdir, (home,)), leak)
        # A path the analyst's own work folder is at, and the person's home, as well.
        self.assertTrue(faults(dict(SUGGESTED, description=f'at {self.workdir}/x', evidence=[]),
                               self.workdir, (self.workdir,)))
        self.assertTrue(faults(dict(SUGGESTED, subject=' ', evidence=[]), self.workdir))
        self.assertTrue(faults('a string', self.workdir))

    def test_the_schema_and_the_prompt_ask_for_it_as_an_optional_field(self):
        from qa_triage import agents
        schema = json.loads(agents.schema('doubt'))
        self.assertIn('raise', schema['properties'])
        self.assertNotIn('raise', schema['required'])
        self.assertEqual(schema['properties']['raise']['required'], ['subject', 'description'])
        with open(os.path.join(agents.PROMPTS, 'doubt.md')) as f:
            self.assertIn('give "raise"', f.read())


class TestFiling(Raising):
    """file and post for a new issue give the link and create nothing."""

    def setUp(self):
        super().setUp()
        self.review.args.settings = {'tracker_project': 'rados', 'approve': 'always',
                                     'approve_edits': 'always'}
        # Nothing may reach the tracker.
        for target in ('qa_triage.sources.file_issue', 'urllib.request.urlopen'):
            patch = mock.patch(target, side_effect=AssertionError('reached the tracker'))
            patch.start()
            self.addCleanup(patch.stop)

    def form(self, said):
        line = next(line for line in said.split('\n')
                    if line.startswith('Open this to create the issue, filled in: '))
        return query(line.split(': ', 1)[1].replace('[', '%5B').replace(']', '%5D'))

    def test_file_shows_the_text_gives_the_link_and_files_nothing(self):
        self.suggest()
        said, _ = self.run_command(f'file {self.n}')
        self.assertIn(f'Subject: {SUGGESTED["subject"]}', said)
        self.assertIn(LEAK, said)
        path, fields = self.form(said)
        self.assertEqual(path, '/projects/rados/issues/new')
        self.assertEqual((fields['issue[tracker_id]'], fields['issue[subject]']),
                         ('1', SUGGESTED['subject']))
        self.assertIn(LEAK, fields['issue[description]'])
        self.assertIn(f'track {self.n} NUMBER', said)
        self.assertNotIn('Filed ', said)
        # Not marked posted: the link was opened, and nothing is made until it is created.
        issue = next(w for w in self.review.ways(self.group3()) if w['way'] == 'issue')
        self.assertIsNone(issue['posted'])
        self.assertTrue(issue['opened'])
        self.assertIn('link opened', self.run_command(f'update {self.n}')[0])
        self.assertIsNone(self.group3()[0].problem)
        self.assertEqual(os.listdir(os.path.join(self.problems, 'rados')), ['100-op-reply.yaml'])

    def test_post_for_a_new_issue_gives_the_link_too(self):
        said, _ = self.run_command(f'post {self.n} issue')
        self.assertEqual(self.form(said)[0], '/projects/rados/issues/new')
        self.assertTrue(self.review.state.latest(self.group3()[0].job.id, 'opened'))
        self.assertIsNone(self.review.state.latest(self.group3()[0].job.id, 'filed', 'posted'))

    def test_a_description_too_long_for_a_link_is_cut_and_given_whole(self):
        long = '\n'.join(f'line {n}: ' + 'y' * 80 for n in range(100))
        self.suggest(description=long)
        said, _ = self.run_command(f'file {self.n}')
        self.assertIn('line 99:', said)
        self.assertIn('too long for the whole description', said)
        link = next(line for line in said.split('\n')
                    if line.startswith('Open this')).split(': ', 1)[1]
        self.assertLessEqual(len(link.encode()), 2400)
        self.assertIn(places.LINK_CUT, urllib.parse.unquote(link))
        info = self.review.new_issue(self.group3())
        self.assertTrue(info['cut'])
        self.assertIn('line 99:', info['description'])
        self.assertNotIn('line 99:', info['shown'])

    def test_a_tracker_that_is_not_redmine_gets_the_text_and_no_link(self):
        self.suggest()
        with mock.patch('triage_core.places.tracker_kind', return_value='jira'):
            said, _ = self.run_command(f'file {self.n}')
        self.assertIn('No link can be made for a jira tracker', said)
        self.assertIn(SUGGESTED['subject'], said)
        self.assertNotIn('Open this', said)
        self.assertIsNone(self.review.state.latest(self.group3()[0].job.id, 'opened'))

    def test_a_group_that_is_placed_has_no_new_issue(self):
        group = self.review.group('1')[0]
        n = self.review.number_of(group)
        self.assertIn('it is placed in 100 already', self.run_command(f'file {n}')[0])

    def test_a_comment_on_an_existing_issue_is_still_posted(self):
        sent = []
        self.review.comment_issue = lambda key, number, text: sent.append((key, number, text)) \
            or f'https://tracker.ceph.com/issues/{number}'
        self.review.tracker_key = lambda: 'k1'
        n = self.review.number_of(self.review.group('1')[0])
        said, _ = self.run_command(f'post {n} tracker 100')
        self.assertEqual([(k, number) for k, number, _ in sent], [('k1', '100')])
        self.assertIn('Commented on tracker issue 100', said)
        self.assertTrue(self.review.state.latest(self.review.group('1')[0][0].job.id,
                                                 'posted'))


class TestTheFullScreen(Raising):
    """i on a new failure opens the form in a browser, and creates nothing."""

    def screen(self, choices):
        screen = tui.Screen.__new__(tui.Screen)
        screen.model, screen.bg, screen.flash = tui.Model(self.review), None, None
        screen.picked, screen.pages, screen.titles = [], [], []

        def choose(title, options, chosen=0, body=(), **more):
            screen.titles.append((title, list(options), more))
            return choices.pop(0)
        screen.choose = choose
        screen.pager = lambda title, lines: screen.pages.append((title, list(lines)))
        screen.idle = lambda: None
        return screen

    def way(self):
        return next(i for i, w in enumerate(self.review.ways(self.group3()))
                    if w['way'] == 'issue')

    def test_it_opens_the_filled_in_form_and_says_how_to_keep_a_record(self):
        self.suggest()
        screen = self.screen([self.way(), 0])
        with mock.patch('qa_triage.setup.open_page', return_value=True) as opened, \
                mock.patch('qa_triage.tui.copy') as copied, \
                mock.patch('qa_triage.sources.file_issue',
                           side_effect=AssertionError('reached the tracker')):
            screen.update_records(int(self.n))
        link = opened.call_args_list[0].args[0]
        self.assertTrue(link.startswith('https://tracker.ceph.com/projects/rados/issues/new?'))
        self.assertIn('issue[subject]=valgrind%20reports', link)
        copied.assert_not_called()
        title, lines = screen.pages[0]
        self.assertIn('Opened the tracker\'s new-issue form in your browser', lines[0])
        self.assertTrue(any('Keep a record for a tracker issue you filed by hand' in line
                            for line in lines))
        self.assertTrue(self.review.state.latest(self.group3()[0].job.id, 'opened'))
        # The box offers the way as the form to open, with o to open it at once, and
        # needs no key.
        way_title = screen.titles[1][0]
        self.assertIn('new-issue form', way_title)
        self.assertEqual(screen.titles[1][2]['keys'], {ord('o'): 0})
        self.assertIn('Open a new tracker issue in rados', screen.titles[0][1][self.way()])

    def test_a_description_cut_for_the_link_is_on_the_clipboard(self):
        self.suggest(description='\n'.join(f'line {n}: ' + 'y' * 80 for n in range(100)))
        screen = self.screen([self.way(), 0])
        with mock.patch('qa_triage.setup.open_page', return_value=True), \
                mock.patch('qa_triage.tui.copy', return_value='pbcopy') as copied:
            screen.update_records(int(self.n))
        self.assertIn('line 99:', copied.call_args.args[0])
        self.assertTrue(any('on the clipboard' in line for line in screen.pages[0][1]))

    def test_with_no_browser_the_link_is_shown_and_nothing_is_marked_opened(self):
        self.suggest()
        screen = self.screen([self.way(), 0])
        with mock.patch('qa_triage.setup.open_page', return_value=False), \
                mock.patch('qa_triage.tui.copy', return_value='pbcopy'):
            screen.update_records(int(self.n))
        self.assertIn('No browser could be opened here', screen.pages[0][1][0])
        self.assertTrue(any(line.startswith('Link: https://tracker.ceph.com/projects/rados')
                            for line in screen.pages[0][1]))
        self.assertIsNone(self.review.state.latest(self.group3()[0].job.id, 'opened'))

    def test_the_wrap_up_step_for_new_failures_asks_for_no_key(self):
        screen = self.screen([])
        screen.wrapping = {'keys': {}}
        screen._step = lambda *a, **k: 'go'
        screen._said = lambda *a: None
        updated = []
        screen.update_records = lambda g, title=None: updated.append(g)
        screen.keys = mock.Mock(side_effect=AssertionError('asked for a key'))
        screen.by_hand_group = mock.Mock()
        screen._wrap_groups(1, 1, [int(self.n)], 'tracker')
        self.assertEqual(updated, [int(self.n)])

    def test_the_help_says_it(self):
        self.assertIn('opens the tracker\'s new-issue form', ' '.join(tui.HELP.split()))
        self.assertIn('[analyst?]', tui.HELP)
