"""The answer and the Tracker tab of the review in the browser (webreview.py): what a
person says a group is, kept as their mark and, where it fits, agreed with and tracked; and
the tracker issue or PR a group is placed in."""

import dataclasses
import http.client
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

import test_webreview as base  # noqa: E402
from fakes import RUN  # noqa: E402

from qa_triage import marks, runpage, serve, trackerpane, webreview  # noqa: E402
from qa_triage.db import Problem  # noqa: E402

ISSUE = 'https://tracker.ceph.com/issues/{}'
PULL = 'https://github.com/ceph/ceph/pull/{}'
MAIL = 'https://lists.ceph.io/hyperkitty/list/dev@ceph.io/thread/ABC/'


def problem(ident, tracker=None, also=()):
    return Problem(str(ident), tracker or ISSUE.format(ident), 'a title', 'product', {}, [],
                   also=list(also))


def known(**kw):
    return dict({'what': 'known', 'links': [ISSUE.format(100)], 'note': '', 'by': 'A Person'},
                **kw)


class TestTheAgreeRule(unittest.TestCase):
    """Whether an answer is what the review's result already is."""

    def agrees(self, what, urls, problem=None, blamed=(), blamed_pr=None, verdict=None):
        verdict = verdict or ('duplicate' if problem else 'new')
        r = SimpleNamespace(problem=problem, blamed=list(blamed), verdict=verdict)
        links = [{'kind': marks.kind_of(u), 'url': u} for u in urls]
        return webreview.answer_agrees(what, links, r, blamed_pr)

    def test_known_in_the_results_record(self):
        record = problem(100)
        self.assertTrue(self.agrees('known', [ISSUE.format(100)], record))
        self.assertTrue(self.agrees('known', [MAIL, ISSUE.format(100)], record))
        # Another issue, a PR of the same number, a thread, or no record at all.
        self.assertFalse(self.agrees('known', [ISSUE.format(101)], record))
        self.assertFalse(self.agrees('known', [PULL.format(101)], record))
        self.assertFalse(self.agrees('known', [MAIL], record))
        self.assertFalse(self.agrees('known', [ISSUE.format(100)], None))

    def test_known_in_an_issue_the_record_says_people_use_too(self):
        # As graph.agrees takes the judge's: the same bug, by another issue.
        record = problem(100, also=['200', ISSUE.format(300)])
        self.assertTrue(self.agrees('known', [ISSUE.format(200)], record))
        self.assertTrue(self.agrees('known', [ISSUE.format(300)], record))
        self.assertFalse(self.agrees('known', [ISSUE.format(400)], record))

    def test_known_in_a_record_of_a_pr(self):
        record = problem('PR72783', PULL.format(72783))
        self.assertTrue(self.agrees('known', [PULL.format(72783)], record))
        self.assertFalse(self.agrees('known', [PULL.format(72784)], record))
        self.assertFalse(self.agrees('known', [ISSUE.format(72784)], record))
        # A record that names its PR in its tracker only.
        record = problem('some-name', PULL.format(5))
        self.assertTrue(self.agrees('known', [PULL.format(5)], record))

    def test_new_is_placed_in_no_record_and_blamed_on_no_pr(self):
        self.assertTrue(self.agrees('new', []))
        self.assertTrue(self.agrees('new', [ISSUE.format(7)]))
        self.assertFalse(self.agrees('new', [], problem(100)))
        self.assertFalse(self.agrees('new', [], blamed=[('PR #9', 'the analyst (x)', '')]))
        self.assertFalse(self.agrees('new', [], blamed_pr='9'))
        # In no record, but not found new: several records fit it.
        self.assertFalse(self.agrees('new', [], verdict='ambiguous'))

    def test_a_regression_is_a_pr_the_result_blames(self):
        blamed = [('PR #9', 'the analyst (x)', 'it did')]
        self.assertTrue(self.agrees('regression', [PULL.format(9)], blamed=blamed))
        self.assertTrue(self.agrees('regression', [PULL.format(10), PULL.format(9)],
                                    blamed=blamed))
        self.assertFalse(self.agrees('regression', [PULL.format(10)], blamed=blamed))
        self.assertFalse(self.agrees('regression', [ISSUE.format(9)], blamed=blamed))
        self.assertFalse(self.agrees('regression', [PULL.format(9)]))
        self.assertTrue(self.agrees('regression', [PULL.format(9)], blamed_pr='9'))

    def test_nothing_else_agrees(self):
        self.assertFalse(self.agrees('other', [ISSUE.format(100)], problem(100)))


class Answering(base.Hosting):
    """A host whose review has the results of FakeReview, that keeps what it is told to
    mark in a list."""

    def setUp(self):
        super().setUp()
        self.marked, self.hosts = [], []
        self.mark_says = ([], '/runs/the-run#job-1')
        self.folder = os.path.join(self.cache, 'marks')
        os.makedirs(self.folder)

    def mark(self, jobs, said):
        self.marked.append((jobs, said))
        return self.mark_says

    def host(self, **kw):
        host = webreview.ReviewHost(RUN, self.args, [], base.fake_build(self.made),
                                    base.no_agents, mark=self.mark, folder=self.folder)
        self.addCleanup(host.shutdown)
        return host

    def ready(self, explained=True, analyst=None, library=None):
        # One review of the run is open at a time: the one before is closed.
        for old in self.hosts:
            old.shutdown()
        host = super().ready()
        self.hosts.append(host)
        fake = self.made[-1]
        fake.explained = lambda rs: explained
        fake.analyst = analyst
        fake.args = SimpleNamespace(library=library)
        return host


class TestThePlan(Answering):
    def test_what_is_wrong(self):
        host = self.ready()
        plan = host.answer_plan(2, {})
        self.assertIn('Choose what the failure is', plan['wrong'])
        self.assertTrue(any('Say who you are' in w for w in plan['wrong']))
        self.assertIsNone(plan['mark'])
        self.assertEqual((plan['agree'], plan['track'], plan['does']), (False, None, []))
        plan = host.answer_plan(2, known(links=[], by=''))
        self.assertEqual(len(plan['wrong']), 2)
        plan = host.answer_plan(2, {'what': 'regression', 'links': [ISSUE.format(5)],
                                    'by': 'A'})
        self.assertEqual(plan['wrong'], ['A regression needs the link of the PR that '
                                         'caused it'])
        json.dumps(plan)

    def test_a_plan_changes_nothing(self):
        host = self.ready()
        host.answer_plan(2, known())
        host.answer_plan(2, known(links=[ISSUE.format(555)]))
        self.assertEqual((self.marked, self.made[-1].ticks, self.made[-1].lines), ([], set(), []))
        self.assertEqual(host.status()['queued'], 0)

    def test_agree_when_the_result_is_what_was_said(self):
        host = self.ready()
        plan = host.answer_plan(2, known())
        self.assertEqual((plan['wrong'], plan['agree'], plan['track'], plan['later']),
                         ([], True, None, ''))
        self.assertEqual(plan['jobs'], ['1', '2'])
        self.assertEqual(plan['mark']['what'], 'known')
        self.assertIn('Keep it as your answer for the 2 jobs of group 2: Known problem, #100',
                      plan['does'][0])
        self.assertIn('pushed only from the Changes page', plan['does'][0])
        self.assertEqual(plan['does'][1:], ['Agree with the group, as the review\'s result is '
                                            'already that.'])
        # Group 3 is placed in no record.
        plan = host.answer_plan(3, {'what': 'new', 'links': [], 'by': 'A'})
        self.assertTrue(plan['agree'])
        plan = host.answer_plan(3, known(links=[ISSUE.format(100)]))
        self.assertFalse(plan['agree'])

    def test_a_record_is_offered_for_a_known_issue_the_tree_explains(self):
        host = self.ready()
        plan = host.answer_plan(2, known(links=[ISSUE.format(555)]))
        self.assertEqual((plan['agree'], plan['later']), (False, ''))
        self.assertEqual(plan['track']['issue'], '555')
        self.assertEqual(plan['track']['kinds'], ['product', 'test', 'infra'])
        self.assertFalse(plan['track']['publish'])
        self.assertEqual(len(plan['track']['does']), 1)
        self.assertIn('with no AI', plan['track']['does'][0])
        self.assertIn('passes the checks every change passes', plan['track']['does'][0])
        # For a group the result places nowhere.
        self.assertEqual(host.answer_plan(3, known())['track']['issue'], '100')

    def test_it_is_shared_when_the_review_has_a_library(self):
        host = self.ready(library='/the/library')
        plan = host.answer_plan(2, known(links=[ISSUE.format(555)]))
        self.assertTrue(plan['track']['publish'])
        self.assertIn('shared with everyone at once', ' '.join(plan['track']['does']))
        self.assertIn('pushed to the library', ' '.join(plan['track']['does']))

    def test_no_record_unless_it_fits(self):
        host = self.ready(explained=False)
        for said in (known(links=[ISSUE.format(555)]), known(links=[PULL.format(555)]),
                     known(links=[MAIL]), {'what': 'new', 'links': [ISSUE.format(555)],
                                           'by': 'A'}):
            self.assertIsNone(host.answer_plan(2, said)['track'], said)
        host = self.ready()
        for said in (known(links=[PULL.format(555)]), known(links=[MAIL]),
                     {'what': 'new', 'links': [ISSUE.format(555)], 'by': 'A'},
                     {'what': 'regression', 'links': [PULL.format(5)], 'by': 'A'}):
            self.assertIsNone(host.answer_plan(2, said)['track'], said)

    def test_no_record_while_the_review_is_at_work(self):
        host = self.ready()
        fake = self.made[-1]
        fake.gate.clear()
        host.retriage()
        base.wait_for(self, lambda: fake.running, 'the retriage to begin')
        plan = host.answer_plan(2, known(links=[ISSUE.format(555)]))
        self.assertIsNone(plan['track'])
        self.assertIn('cannot be kept now: the review is at work', plan['later'])
        fake.gate.set()
        base.wait_for(self, lambda: host.status()['finished'] == 1, 'the retriage to end')
        self.assertIsNotNone(host.answer_plan(2, known(links=[ISSUE.format(555)]))['track'])

    def test_what_comes_later(self):
        host = self.ready(explained=False)
        plan = host.answer_plan(2, known(links=[ISSUE.format(555)]))
        self.assertEqual(plan['later'], 'The training learns it from your answer later.')
        host = self.ready(explained=False, analyst=SimpleNamespace(name='gemma'))
        plan = host.answer_plan(2, known(links=[ISSUE.format(555)]))
        self.assertTrue(plan['later'].startswith('The training learns it from your answer '
                                                 'later.'))
        # With an analyst, asking it is offered instead of promised (see test_webai).
        self.assertEqual(plan['later'], 'The training learns it from your answer later.')
        self.assertEqual(plan['doubt']['issue'], '555')
        # An analyst that is not needed is not mentioned; nor is one when it is agreed.
        host = self.ready(explained=True, analyst=SimpleNamespace(name='gemma'))
        self.assertEqual(host.answer_plan(2, {'what': 'new', 'links': [], 'by': 'A'})['later'],
                         'The training learns it from your answer later.')
        self.assertEqual(host.answer_plan(2, known())['later'], '')


class TestAnswering(Answering):
    def test_the_mark_goes_through_the_callable(self):
        host = self.ready()
        said = known(links=[ISSUE.format(555), MAIL], note='seen twice')
        done = host.answer(2, said)
        self.assertEqual(self.marked, [(['1', '2'], said)])
        self.assertEqual(done['page'], '/runs/the-run#job-1')
        self.assertEqual((done['agreed'], done['tracking']), (False, None))
        self.assertEqual(done['done'], ['Kept your answer for group 2: Known problem.'])
        self.assertEqual((self.made[-1].ticks, self.made[-1].lines), (set(), []))

    def test_it_agrees_when_the_result_is_what_was_said(self):
        host = self.ready()
        done = host.answer(2, known())
        self.assertTrue(done['agreed'])
        self.assertIn('Agreed with group 2.', done['done'])
        self.assertEqual(self.made[-1].ticks, {'1', '2'})
        self.assertEqual(host.status()['agreed'], 1)
        host.answer(3, {'what': 'new', 'links': [], 'note': '', 'by': 'A'})
        self.assertEqual(self.made[-1].ticks, {'1', '2', '3'})

    def test_a_record_is_queued_only_when_asked_and_offered(self):
        host = self.ready()
        fake = self.made[-1]
        done = host.answer(2, known(links=[ISSUE.format(555)]))
        self.assertIsNone(done['tracking'])
        host.answer(2, known(links=[ISSUE.format(555)]), 'infra')
        base.wait_for(self, lambda: host.status()['finished'] == 1, 'the record to be kept')
        self.assertEqual(fake.lines, ['track 2 555 infra'])
        self.assertEqual(host.status()['last']['title'], 'Keep a record for TR 555')
        done = host.answer(2, known(links=[ISSUE.format(556)]), 'product')
        self.assertEqual(done['tracking'], {'title': 'Keep a record for TR 556',
                                            'issue': '556', 'kind': 'product'})
        self.assertIn('Keeping a record for TR 556 (product)', done['done'][-1])
        base.wait_for(self, lambda: host.status()['finished'] == 2, 'the record to be kept')
        self.assertEqual(fake.lines[-1], 'track 2 556 product')

    def test_a_record_not_offered_is_refused_and_nothing_is_done(self):
        host = self.ready()
        for said, kind in ((known(), 'product'),
                           (known(links=[ISSUE.format(555)]), 'both'),
                           (known(links=[MAIL]), 'test')):
            with self.assertRaises(webreview.HostError) as e:
                host.answer(2, said, kind)
            self.assertEqual(e.exception.code, 400, said)
        host = self.ready(explained=False)
        with self.assertRaises(webreview.HostError) as e:
            host.answer(2, known(links=[ISSUE.format(555)]), 'product')
        self.assertEqual(e.exception.code, 400)
        self.assertEqual((self.marked, self.made[-1].ticks, self.made[-1].lines), ([], set(), []))

    def test_a_wrong_answer_is_refused_and_nothing_is_done(self):
        host = self.ready()
        with self.assertRaises(webreview.HostError) as e:
            host.answer(2, known(by='', links=[]), 'product')
        self.assertEqual(e.exception.code, 400)
        self.assertEqual(len(e.exception.wrong), 2)
        self.assertEqual((self.marked, self.made[-1].ticks, self.made[-1].lines), ([], set(), []))
        # What the mark says is wrong, too: not agreed, not tracked.
        self.mark_says = (['Kept here, but not committed: no network'], None)
        with self.assertRaises(webreview.HostError) as e:
            host.answer(2, known(links=[ISSUE.format(555)]), 'product')
        self.assertEqual(e.exception.wrong, ['Kept here, but not committed: no network'])
        self.assertEqual((self.made[-1].ticks, self.made[-1].lines), (set(), []))

    def test_no_such_group(self):
        host = self.ready()
        for call in (host.answer, host.answer_plan):
            with self.assertRaises(webreview.HostError) as e:
                call(77, known())
            self.assertEqual(e.exception.code, 404)
        with self.assertRaises(webreview.HostError) as e:
            host.answer(77, {'clear': True})
        self.assertEqual(e.exception.code, 404)

    def test_clearing_does_not_untick(self):
        host = self.ready()
        host.agree(group=2)
        done = host.answer(2, {'clear': True})
        self.assertEqual(self.marked, [(['1', '2'], {'clear': True})])
        self.assertEqual(done['done'], ['Cleared your answer for group 2.'])
        self.assertEqual(self.made[-1].ticks, {'1', '2'})

    def test_a_server_that_cannot_mark_says_so(self):
        host = webreview.ReviewHost(RUN, self.args, [], base.fake_build(self.made),
                                    base.no_agents)
        self.addCleanup(host.shutdown)
        host.open()
        base.wait_for(self, lambda: host.state == 'ready', 'the review to open')
        self.made[-1].explained = lambda rs: True
        with self.assertRaises(webreview.HostError) as e:
            host.answer(2, known())
        self.assertEqual(e.exception.code, 501)

    def test_the_groups_say_their_answers(self):
        host = self.ready()
        self.assertEqual([g['answer'] for g in host.groups()], [None, None, None])
        mark, _ = marks.check('known', [ISSUE.format(555), MAIL], 'a note', 'A Person')
        marks.save(self.folder, ['1', '2'], mark)
        groups = host.groups()
        self.assertEqual([g['answer'] is None for g in groups], [True, False, True])
        answer = groups[1]['answer']
        self.assertEqual((answer['what'], answer['what_title'], answer['note'], answer['by']),
                         ('known', 'Known problem', 'a note', 'A Person'))
        self.assertEqual(answer['when'], mark['when'])
        self.assertEqual(answer['links'], [
            {'kind': 'tracker', 'url': ISSUE.format(555), 'short': '#555'},
            {'kind': 'mail', 'url': MAIL, 'short': 'lists.ceph.io'}])
        json.dumps(groups)


class FakeReader:
    """What the tracker pane reads through: READING at first, then the lines."""

    def __init__(self, lines=None):
        self.lines_of, self.asked = lines or {}, []

    def lines(self, kind, number):
        self.asked.append((kind, number))
        if len(self.asked) % 2:
            return [(trackerpane.READING, 'section')]
        return self.lines_of.get((kind, number), ['nothing'])


class Tracking(Answering):
    def setUp(self):
        super().setUp()
        self.reader = FakeReader({('issue', 100): [
            ('TR 100 an op reply hangs', 'section'), '  https://tracker.ceph.com/issues/100',
            ('  note: unsure', 'unsure'),
            ('▾ 2026-11-03 10:00  E Person', 'sure', ('100', 'comment:x', True)),
            '      Merged.']})

    def ready(self, **kw):
        host = super().ready(**kw)
        host.reader = self.reader
        return host


class TestTheTrackerPane(Tracking):
    def test_what_it_can_show_for_a_group(self):
        host = self.ready()
        known_group = host.tracker(2)
        self.assertEqual(known_group['items'], [{
            'kind': 'issue', 'number': 100, 'name': 'TR 100',
            'why': 'the group is placed in it', 'url': ISSUE.format(100)}])
        # A group placed in nothing, that a PR under test was found to have caused.
        self.made[-1].results[2].blamed = [('PR #9', 'the analyst (gemma)', 'it did')]
        number = next(g['number'] for g in host.groups() if g['jobs'][0]['id'] == '3')
        self.assertEqual(host.tracker(number)['items'], [{
            'kind': 'pr', 'number': 9, 'name': 'PR 9',
            'why': 'the analyst (gemma) found that it caused the failure', 'url': PULL.format(9)}])
        other = next(g['number'] for g in host.groups() if g['jobs'][0]['id'] == '4')
        self.assertEqual(host.tracker(other)['items'], [])
        with self.assertRaises(webreview.HostError) as e:
            host.tracker(77)
        self.assertEqual(e.exception.code, 404)

    def test_the_other_issues_a_record_names(self):
        host = self.ready()
        also = dataclasses.replace(base.PROBLEM, also=['51742'])
        self.made[-1].results[0].problem = self.made[-1].results[1].problem = also
        items = host.tracker(2)['items']
        self.assertEqual([(i['name'], i['url']) for i in items],
                         [('TR 100', ISSUE.format(100)), ('TR 51742', ISSUE.format(51742))])
        self.assertIn('people place these failures in it too', items[1]['why'])

    def test_lines_are_read_in_the_background(self):
        host = self.ready()
        first = host.tracker_lines(2, 0)
        self.assertEqual((first['reading'], first['item']), (True, 0))
        self.assertEqual(first['lines'], [{'text': trackerpane.READING, 'colour': 'section',
                                           'fold': None}])
        found = host.tracker_lines(2, 0)
        self.assertFalse(found['reading'])
        self.assertEqual(self.reader.asked, [('issue', 100)] * 2)
        self.assertEqual(found['lines'][0], {'text': 'TR 100 an op reply hangs',
                                             'colour': 'section', 'fold': None})
        self.assertEqual(found['lines'][1]['colour'], '')
        self.assertEqual(found['lines'][2]['colour'], 'unsure')
        self.assertEqual(found['lines'][3]['fold'], ['100', 'comment:x', True])
        json.dumps(found)
        for item in (1, -1):
            with self.assertRaises(webreview.HostError) as e:
                host.tracker_lines(2, item)
            self.assertEqual(e.exception.code, 404)

    def test_the_reader_is_made_once_with_the_reviews_cache_and_dropped_on_close(self):
        host = self.ready()
        host.reader = None
        with mock.patch.object(webreview.web, 'Tracker') as tracker, \
                mock.patch.object(webreview.web, 'GitHub') as github, \
                mock.patch.object(webreview.trackerpane, 'Reader') as reader:
            self.assertIs(host._reader(), host._reader())
        reader.assert_called_once_with(self.cache, tracker.return_value, github.return_value)
        host.close()
        self.assertIsNone(host.reader)


class TestTheAnswerRoutes(base.Served):
    def setUp(self):
        super().setUp()
        self.site.make = lambda: None
        entries = [{'job': str(n), 'run': RUN, 'status': 'fail'} for n in range(1, 5)]
        with open(os.path.join(self.runs, RUN, 'results.json'), 'w') as f:
            json.dump(entries, f)
        self.reader = FakeReader({('issue', 100): ['TR 100', ('  unsure', 'unsure')]})

    def open_review(self):
        super().open_review()
        host = self.site.reviews[RUN]
        fake = self.made[-1]
        fake.explained = lambda rs: True
        fake.args = SimpleNamespace(library=None)
        host.reader = self.reader
        return fake

    def marks(self):
        return marks.load(os.path.join(self.runs, RUN))

    def plan_path(self, n=2, **query):
        import urllib.parse
        said = dict({'what': 'known', 'note': '', 'by': 'A Person'}, **query)
        links = said.pop('links', [ISSUE.format(100)])
        return f'/api/review/{RUN}/answer/{n}?' + urllib.parse.urlencode(
            list(said.items()) + [('links', u) for u in links])

    def test_the_plan_is_a_read_that_changes_nothing(self):
        fake = self.open_review()
        status, plan = self.get(self.plan_path())
        self.assertEqual(status, 200)
        self.assertEqual((plan['wrong'], plan['agree'], plan['jobs']), ([], True, ['1', '2']))
        status, plan = self.get(self.plan_path(links=[ISSUE.format(555), MAIL]))
        self.assertEqual(plan['track']['issue'], '555')
        self.assertEqual(plan['mark']['links'][1]['kind'], 'mail')
        status, plan = self.get(self.plan_path(what='', by=''))
        self.assertEqual(len(plan['wrong']), 2)
        self.assertEqual((self.marks(), fake.ticks, fake.lines), ({}, set(), []))
        self.assertEqual(self.get(self.plan_path(77))[0], 404)

    def test_answering_keeps_the_mark_and_agrees(self):
        fake = self.open_review()
        status, done = self.post(f'/api/review/{RUN}/answer', {
            'group': 2, 'what': 'known', 'links': [ISSUE.format(100)], 'note': 'n',
            'by': 'A Person', 'track': None})
        self.assertEqual(status, 200)
        self.assertEqual((done['agreed'], done['tracking']), (True, None))
        self.assertTrue(done['page'].startswith('/runs/'))
        kept = self.marks()
        self.assertEqual(sorted(kept), ['1', '2'])
        self.assertEqual((kept['1']['what'], kept['1']['note'], kept['1']['by']),
                         ('known', 'n', 'A Person'))
        self.assertEqual(fake.ticks, {'1', '2'})
        group = next(g for g in self.get(f'/api/review/{RUN}/groups')[1] if g['number'] == 2)
        self.assertEqual(group['answer']['what_title'], 'Known problem')

    def test_answering_with_a_record(self):
        fake = self.open_review()
        status, done = self.post(f'/api/review/{RUN}/answer', {
            'group': 2, 'what': 'known', 'links': [ISSUE.format(555)], 'by': 'A', 'track': 'test'})
        self.assertEqual((status, done['tracking']['issue']), (200, '555'))
        base.wait_for(self, lambda: fake.lines == ['track 2 555 test'], 'the record to be kept')
        status, _ = self.ask('POST', f'/api/review/{RUN}/answer', {
            'group': 2, 'what': 'known', 'links': [ISSUE.format(100)], 'by': 'A',
            'track': 'test'})
        self.assertEqual(status, 400)

    def test_clearing(self):
        fake = self.open_review()
        self.post(f'/api/review/{RUN}/answer', {'group': 2, 'what': 'known',
                                                 'links': [ISSUE.format(100)], 'by': 'A'})
        self.assertEqual(sorted(self.marks()), ['1', '2'])
        status, done = self.post(f'/api/review/{RUN}/answer', {'group': 2, 'clear': True})
        self.assertEqual(status, 200)
        self.assertEqual((self.marks(), fake.ticks), ({}, {'1', '2'}))

    def test_a_wrong_answer_is_a_400_that_says_what_is_wrong(self):
        fake = self.open_review()
        status, text = self.ask('POST', f'/api/review/{RUN}/answer', {
            'group': 2, 'what': 'regression', 'links': [ISSUE.format(5)], 'by': ''})
        self.assertEqual(status, 400)
        said = json.loads(text)
        self.assertEqual(len(said['wrong']), 2)
        self.assertIn('Say who you are', said['error'])
        self.assertEqual((self.marks(), fake.ticks, fake.lines), ({}, set(), []))

    def test_bad_bodies_are_400s(self):
        fake = self.open_review()
        good = {'group': 2, 'what': 'known', 'links': [ISSUE.format(100)], 'by': 'A'}
        for body in ({}, [1], {**good, 'group': 'x'}, {**good, 'group': True},
                     {**good, 'group': None}, {**good, 'links': 'a'}, {**good, 'links': [1]},
                     {**good, 'what': 5}, {**good, 'note': []}, {**good, 'track': 5},
                     {**good, 'by': {}}):
            self.assertEqual(self.ask('POST', f'/api/review/{RUN}/answer', body)[0], 400, body)
        for raw in (b'', b'not json', b'{"group": '):
            c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
            c.request('POST', f'/api/review/{RUN}/answer', raw, {
                'Host': f'127.0.0.1:{self.port}', 'X-QA-Token': base.TOKEN})
            self.assertEqual(c.getresponse().status, 400, raw)
            c.close()
        self.assertEqual(self.ask('POST', f'/api/review/{RUN}/answer', {**good, 'group': 77})[0],
                         404)
        self.assertEqual((self.marks(), fake.ticks, fake.lines), ({}, set(), []))

    def test_the_tokens_and_the_open_review_are_needed(self):
        for method, path, body in (
                ('GET', f'/api/review/{RUN}/answer/2', None),
                ('GET', f'/api/review/{RUN}/tracker/2', None),
                ('GET', f'/api/review/{RUN}/tracker/2/0', None),
                ('POST', f'/api/review/{RUN}/answer', {'group': 2, 'clear': True})):
            self.assertEqual(self.ask(method, path, body, token=False)[0], 403, path)
            self.assertEqual(self.ask(method, path, body)[0], 409, path)
        fake = self.open_review()
        for method, path, body in (
                ('GET', f'/api/review/{RUN}/answer/2', None),
                ('POST', f'/api/review/{RUN}/answer', {'group': 2, 'clear': True})):
            self.assertEqual(self.ask(method, path, body, token=False)[0], 403, path)
        self.assertEqual((self.marks(), fake.ticks), ({}, set()))

    def test_the_tracker_routes(self):
        self.open_review()
        status, found = self.get(f'/api/review/{RUN}/tracker/2')
        self.assertEqual(status, 200)
        self.assertEqual(found['items'][0]['name'], 'TR 100')
        status, first = self.get(f'/api/review/{RUN}/tracker/2/0')
        self.assertEqual((status, first['reading']), (200, True))
        status, lines = self.get(f'/api/review/{RUN}/tracker/2/0')
        self.assertEqual((status, lines['reading']), (200, False))
        self.assertEqual([l['text'] for l in lines['lines']], ['TR 100', '  unsure'])
        self.assertEqual(lines['lines'][1]['colour'], 'unsure')
        self.assertEqual(self.get(f'/api/review/{RUN}/tracker/2/5')[0], 404)
        self.assertEqual(self.get(f'/api/review/{RUN}/tracker/77')[0], 404)
        self.assertEqual(self.get(f'/api/review/{RUN}/tracker/2/0/1')[0], 404)
        self.assertEqual(self.get(f'/api/review/{RUN}/answer/2/1')[0], 404)
        # A POST is not the way to read.
        self.assertEqual(self.ask('POST', f'/api/review/{RUN}/tracker/2', {})[0], 404)


class TestThePage(base.Served):
    def test_the_page_has_the_answer_and_the_tracker_tab(self):
        status, page = self.get(f'/review/{RUN}')
        self.assertEqual(status, 200)
        for text in ('<dialog id="ans">', 'id="anschoices"', 'id="answrong"', 'id="ansdoes"',
                     'id="anstick"', 'id="ansok"', "['tracker', 'Tracker']", "'/answer'",
                     'function trackerHtml', 'Reading it from the tracker...',
                     'This group is placed in no tracker issue or PR.',
                     'What is group', 'qa_triage.by'):
            self.assertIn(text, page)
        # What a person can say, in the mark page's words and icons.
        choices, _ = json.JSONDecoder().raw_decode(page.split('var CHOICES = ', 1)[1])
        self.assertEqual([c['key'] for c in choices], ['known', 'new', 'regression'])
        for c in choices:
            self.assertEqual(c['words'], marks.WHAT[c['key']])
            self.assertEqual(c['about'], serve.CHOICE_WORDS[c['key']])
            self.assertEqual(c['icon'], runpage.MARK_ICONS[c['key']])


# What the page's data says of the site, as the core's own defaults give it.
SITE = ("var SITE = {issues: 'https://tracker.ceph.com/issues/', "
        "pulls: 'https://github.com/ceph/ceph/pull/', tracker: 'tracker.ceph.com'};\n")


def node_says(test, probe):
    """What node prints for probe, after the page's own helpers."""
    import shutil
    import subprocess
    node = shutil.which('node')
    if not node:
        test.skipTest('no node to run the page\'s script')
    script = webreview.SCRIPT
    text = script[script.index('  function esc(t)'):script.index("  // An answer's JSON")]
    text += script[script.index('  function linkLabel'):script.index('  function wireAnswerLine')]
    out = subprocess.run([node, '-e', SITE + text + '\n' + probe], capture_output=True, text=True,
                         timeout=30)
    test.assertEqual(out.returncode, 0, out.stderr)
    return out.stdout


class TestThePageEscapesWhatTheTrackerSays(unittest.TestCase):
    """The lines of an issue come from the tracker, and its comments from anyone: the page
    shows them escaped, and makes links of http and https addresses only."""

    def html(self, lines):
        return node_says(self, f'process.stdout.write(trackerHtml({json.dumps(lines)}));')

    def test_text_is_escaped(self):
        out = self.html([{'text': '<img src=x onerror=alert(1)> "q" \'s\' & more',
                          'colour': 'section', 'fold': None}])
        self.assertNotIn('<img', out)
        self.assertEqual(out, '<div class="tl tc-section">&lt;img src=x onerror=alert(1)&gt; '
                              '&quot;q&quot; &#39;s&#39; &amp; more</div>')

    def test_only_web_addresses_are_links(self):
        out = self.html([{'text': 'javascript:alert(1) data:text/html,x ftp://a/b '
                                  'https://x.org/a?b=1&c=2 http://y.org/', 'colour': '',
                          'fold': None}])
        self.assertEqual(out.count('<a '), 2)
        self.assertNotIn('href="javascript', out)
        self.assertNotIn('href="ftp', out)
        self.assertIn('<a href="https://x.org/a?b=1&amp;c=2" target="_blank" rel="noopener">',
                      out)
        # An address that tries to leave its attribute does not.
        out = self.html([{'text': 'http://x.org/"onmouseover="alert(1)', 'colour': '',
                          'fold': None}])
        self.assertNotIn('"onmouseover', out)
        self.assertNotIn('<script', out)

    def test_issues_and_prs_are_links_and_a_colour_is_a_class(self):
        out = self.html([{'text': 'TR 123 and PR 45 and #67', 'colour': 'unsure', 'fold': None},
                         {'text': 'x', 'colour': 'bad" onclick="x', 'fold': None}])
        self.assertIn('href="https://tracker.ceph.com/issues/123"', out)
        self.assertIn('href="https://github.com/ceph/ceph/pull/45"', out)
        self.assertIn('href="https://github.com/ceph/ceph/pull/67"', out)
        self.assertIn('<div class="tl tc-unsure">', out)
        self.assertIn('<div class="tl">x</div>', out)

    def test_an_entry_of_the_history_folds(self):
        out = self.html([
            {'text': 'History', 'colour': 'section', 'fold': None},
            {'text': '\u25b8 2026-11-03  E: closed', 'colour': 'sure', 'fold': ['1', 'a', False]},
            {'text': '\u25be 2026-11-04  F: said', 'colour': 'sure', 'fold': ['1', 'b', False]},
            {'text': '    <b>body</b>', 'colour': '', 'fold': None},
            {'text': '', 'colour': '', 'fold': None},
            {'text': 'Description', 'colour': 'section', 'fold': None}])
        self.assertEqual(out.count('<details'), 2)
        closed, opened = out.split('</details>')[:2]
        self.assertNotIn(' open', closed)
        self.assertIn('<details open>', opened)
        self.assertIn('&lt;b&gt;body&lt;/b&gt;', opened)
        self.assertEqual(out.count('<div class="tl tc-section">'), 2)

    def test_a_group_answer_is_escaped_and_links_only_the_web(self):
        group = {'number': 2, 'answer': {
            'what': 'known', 'what_title': 'Known <problem>', 'by': '<Me>', 'when': '2026-12-10',
            'note': '<i>n</i>', 'links': [
                {'kind': 'tracker', 'url': 'https://tracker.ceph.com/issues/5', 'short': '#5'},
                {'kind': 'pr', 'url': 'javascript:alert(1)', 'short': '#6'},
                {'kind': 'other', 'url': 'https://x.org/"a', 'short': 'x.org'}]}}
        out = node_says(self, f'process.stdout.write(answerLine({json.dumps(group)}, false));')
        self.assertIn('<b>Known &lt;problem&gt;</b>', out)
        self.assertIn('TR 5</a>', out)
        self.assertNotIn('javascript', out.replace('PR 6', ''))
        self.assertIn('PR 6', out)
        self.assertNotIn('<i>', out)
        self.assertNotIn('<Me>', out)
        self.assertIn('(by &lt;Me&gt;, 2026-12-10)', out)
        self.assertIn('id="ansclear"', out)
        asking = node_says(self, f'process.stdout.write(answerLine({json.dumps(group)}, true));')
        self.assertIn('id="ansyes"', asking)
        self.assertNotIn('id="ansclear"', asking)
        empty = node_says(self, 'process.stdout.write(answerLine({answer: null}, false));')
        self.assertEqual(empty, '')


if __name__ == '__main__':
    unittest.main()
