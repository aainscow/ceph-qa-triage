"""The AI's actions in the review in the browser (webreview.py, serve.py): what each costs and
asks, the changes the analyst made that wait for approval, and the analyst's response to a
doubt. Offline: the agents are fakes that say nothing and spend nothing."""

import json
import os
import shlex
import sys
import unittest
import urllib.parse
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

import test_webanswer as answering  # noqa: E402
import test_webreview as base  # noqa: E402
from fakes import RUN  # noqa: E402

from qa_triage import approve, review, webreview  # noqa: E402

ISSUE = 'https://tracker.ceph.com/issues/{}'
INSPECT = 'To inspect the code: git -C /secret/library show abc123'


class AIReview(base.FakeReview):
    """A review that has a judge and an analyst, as far as the host asks of them: what they
    answered before, a lesson's cost (the real one's words), changes that wait in the cache,
    and a response to a doubt."""

    units = {'fake-analyst': 'coins'}
    lesson_cost = review.Review.lesson_cost

    def __init__(self, cache, judge=True, analyst=True):
        super().__init__()
        self.judge = SimpleNamespace(name='fake-judge') if judge else None
        self.analyst = SimpleNamespace(name='fake-analyst') if analyst else None
        self.args = SimpleNamespace(cache=cache, learn_budget=3, library=None)
        self.explained = lambda rs: True
        self.answered, self.judged, self.responses, self.broad = {}, set(), {}, ''
        self.state = SimpleNamespace(answers={}, latest=self.latest)
        self.held_calls = []

    def latest(self, job, *kinds):
        return next((self.answered[job, k] for k in kinds if (job, k) in self.answered), None)

    def broad_leaf(self, rs):
        return self.broad

    def unjudged(self):
        return [rs for _, (_, rs) in self.numbered() if rs[0].job.id not in self.judged]

    def spent(self):
        return 'Cost: fake-judge 0.02 coins (1 judge).'

    def waiting(self):
        return approve.waiting(self.args.cache)

    def held_lines(self, path, held):
        self.held_calls.append(path)
        return [f'Group 2 of this run, job {held["job"].rpartition("/")[2]}', '',
                held.get('summary', 'It places the job in TR 100.'), '', INSPECT]

    def change_lines(self, path, held):
        return [*self.held_lines(path, held), '', 'What the analyst found:', 'a lot']

    def response_lines(self, job):
        return self.responses.get(job)

    def response_whole(self, job):
        return [*self.responses[job][0], '', 'What it found:', 'everything', INSPECT]

    def in_background(self, line, out):
        super().in_background(line, out)
        if line == 'judge all':
            self.gate.wait(10)
            self.judged = {r.job.id for r in self.results}
        if line.startswith('dismiss job:'):
            if self.responses.pop(line.split(':', 1)[1], None) is None:
                print('error: there is no response to dismiss', file=out)
            else:
                print('its response is dismissed, and nothing it made is kept', file=out)
        elif line.startswith(('judge', 'learn', 'doubt', 'approve', 'accept')):
            print(f'did {line}', file=out)


def make_build(made, cache):
    def build(args, problems, judge, analyst):
        fake = AIReview(cache, judge=bool(judge), analyst=bool(analyst))
        made.append(fake)
        return fake, lambda say: say('Loading the run')
    return build


def keep_change(cache, name, job, **more):
    """A change that waits for approval, kept as the analyst's are."""
    directory = approve.pending(cache)
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, f'{name}.json')
    with open(path, 'w') as f:
        change = {'job': job if '/' in job else f'{RUN}/{job}', 'summary': f'a change for {job}'}
        json.dump(dict(change, **more), f)
    return path


class AIHosting(answering.Answering):
    """A host over an AIReview; ready() opens it."""

    def host(self, **kw):
        def agents(args):
            return ((SimpleNamespace(name='fake-judge') if self.agents.get('judge', True)
                     else None),
                    (SimpleNamespace(name='fake-analyst') if self.agents.get('analyst', True)
                     else None))
        host = webreview.ReviewHost(
            RUN, self.args, [], make_build(self.made, self.cache), agents, mark=self.mark,
            folder=self.folder)
        self.addCleanup(host.shutdown)
        return host

    def setUp(self):
        super().setUp()
        self.agents = {}

    def ready(self, **agents):
        self.agents = agents
        for old in self.hosts:
            old.shutdown()
        host = base.Hosting.ready(self)
        self.hosts.append(host)
        return host

    def finished(self, host, n):
        base.wait_for(self, lambda: host.status()['finished'] >= n, 'the action to finish')


class TestWhatItCan(AIHosting):
    def test_it_says_what_the_review_can_ask(self):
        host = self.ready()
        said = host.ai()
        self.assertEqual((said['judge'], said['analyst']), ('fake-judge', 'fake-analyst'))
        self.assertEqual(said['can'], {'judge': True, 'learn': True, 'doubt': True})
        self.assertEqual(said['unjudged'], 3)
        self.assertEqual(said['spent'], 'Cost: fake-judge 0.02 coins (1 judge).')
        self.assertEqual(said['budget'], 'Each lesson costs up to 3 coins.')
        self.assertEqual(host.status()['can'], said['can'])
        json.dumps(host.status())

    def test_with_one_agent_or_none(self):
        host = self.ready(analyst=False)
        self.assertEqual(host.ai()['can'], {'judge': True, 'learn': False, 'doubt': False})
        self.assertEqual((host.ai()['analyst'], host.ai()['budget']), (None, ''))
        host = self.ready(judge=False)
        self.assertEqual(host.ai()['can'], {'judge': False, 'learn': True, 'doubt': True})
        self.assertEqual(host.ai()['unjudged'], 0)
        host = self.ready(judge=False, analyst=False)
        said = host.ai()
        self.assertEqual(said['can'], {'judge': False, 'learn': False, 'doubt': False})
        self.assertEqual((said['spent'], said['budget'], said['unjudged']), ('', '', 0))

    def test_a_host_not_open_says_none_of_it(self):
        host = self.host()
        self.assertEqual(host.ai()['can'], {'judge': False, 'learn': False, 'doubt': False})
        self.assertEqual((host.ai()['unjudged'], host.ai()['spent']), (0, ''))

    def test_the_groups_say_what_the_agents_answered(self):
        host = self.ready()
        fake = self.made[-1]
        found = {g['number']: g for g in host.groups()}
        self.assertEqual(found[2]['answered'], {'judge': False, 'analyst': False})
        self.assertFalse(found[2]['response'])
        fake.answered['1', 'judge'] = {'lines': ['yes']}
        fake.answered['3', 'lesson'] = {'lines': ['no']}
        fake.responses['3'] = (['it says'], ['accept', 'dismiss'])
        fake.responses['4'] = (['it says'], [])
        found = {g['number']: g for g in host.groups()}
        self.assertEqual(found[2]['answered'], {'judge': True, 'analyst': False})
        self.assertEqual(found[3]['answered'], {'judge': False, 'analyst': True})
        # What waits for the person: a response they can accept or dismiss.
        self.assertEqual([g['response'] for g in host.groups()], [False, False, True])


class TestThePlans(AIHosting):
    def test_each_action_says_its_line_title_and_cost(self):
        host = self.ready()
        fake = self.made[-1]
        plan = host.ai_plan(2, 'judge')
        self.assertEqual((plan['line'], plan['title']), ('judge 2', 'The judge on group 2'))
        self.assertIn('This costs AI', plan['asks'])
        self.assertEqual((plan['answered'], plan['cost']), (False, ''))
        plan = host.ai_plan(2, 'judge-again')
        self.assertEqual((plan['line'], plan['title']), ('judge 2 again', 'The judge on group 2'))
        plan = host.ai_plan(2, 'learn')
        self.assertEqual((plan['line'], plan['title']), ('learn 2', 'The analyst on group 2'))
        # The question is the terminal's, with the review's own words for the cost.
        self.assertEqual(plan['asks'], 'Ask the analyst about group 2? ' + fake.lesson_cost())
        self.assertEqual(plan['cost'], 'Each lesson costs up to 3 coins.')
        plan = host.ai_plan(2, 'learn-again')
        self.assertEqual(plan['line'], 'learn 2 again')
        self.assertEqual(plan['asks'], 'Ask the analyst to learn from group 2 again? '
                                       'Each lesson costs up to 3 coins.')
        plan = host.ai_plan(2, 'doubt')
        self.assertEqual(plan['title'], 'The analyst on a doubt about group 2')
        self.assertEqual(plan['jobs'], ['1', '2'])
        plan = host.ai_plan(0, 'judge-all')
        self.assertEqual((plan['line'], plan['title']), ('judge all', 'The judge on 3 groups'))
        self.assertIn('Ask the judge (fake-judge) about 3 groups not judged yet', plan['asks'])
        self.assertIn('This costs AI', plan['asks'])
        json.dumps(plan)

    def test_a_broad_leaf_costs_more_and_the_plan_says_so(self):
        host = self.ready()
        self.made[-1].broad = 'the tree ends at a broad leaf'
        plan = host.ai_plan(2, 'learn')
        self.assertIn('The tree ends at a broad leaf. The analyst is asked to split it',
                      plan['asks'])
        self.assertIn('up to 6 coins', plan['cost'])

    def test_what_an_agent_answered_before_is_shown_for_nothing(self):
        host = self.ready()
        fake = self.made[-1]
        fake.answered['1', 'judge'] = {'lines': ['yes']}
        fake.answered['1', 'lesson'] = {'lines': ['no']}
        plan = host.ai_plan(2, 'judge')
        self.assertEqual((plan['answered'], plan['asks']), (True, ''))
        plan = host.ai_plan(2, 'learn')
        self.assertEqual((plan['answered'], plan['asks']), (True, ''))
        # Again costs, and says so.
        self.assertTrue(host.ai_plan(2, 'judge-again')['asks'])
        self.assertTrue(host.ai_plan(2, 'learn-again')['asks'])
        self.assertEqual(host.ai_plan(3, 'judge')['answered'], False)

    def test_no_group_or_no_agent_or_no_such_action(self):
        host = self.ready(analyst=False)
        for what in ('judge', 'judge-again'):
            self.assertEqual(host.ai_plan(2, what)['what'], what)
        for what in ('learn', 'learn-again', 'doubt'):
            with self.assertRaises(webreview.HostError) as e:
                host.ai_plan(2, what)
            self.assertEqual(e.exception.code, 409, what)
            self.assertIn('No analyst is set', str(e.exception))
        with self.assertRaises(webreview.HostError) as e:
            host.ai_plan(77, 'judge')
        self.assertEqual(e.exception.code, 404)
        with self.assertRaises(webreview.HostError) as e:
            host.ai_plan(2, 'talk')
        self.assertEqual(e.exception.code, 400)
        host = self.ready(judge=False)
        for what in ('judge', 'judge-again', 'judge-all'):
            with self.assertRaises(webreview.HostError) as e:
                host.ai_plan(2, what)
            self.assertEqual((e.exception.code, 'No judge is set' in str(e.exception)),
                             (409, True), what)

    def test_a_plan_spends_nothing_and_changes_nothing(self):
        host = self.ready()
        fake = self.made[-1]
        for what in webreview.AI_WHATS:
            host.ai_plan(2, what)
        host.pending()
        self.assertEqual((fake.lines, host.status()['queued'], host.status()['finished']),
                         ([], 0, 0))


class TestDoingThem(AIHosting):
    def test_each_action_is_the_terminals_line_and_title(self):
        host = self.ready()
        fake = self.made[-1]
        titles = []
        for n, (what, number) in enumerate([
                ('judge', 2), ('judge-again', 2), ('learn', 3), ('learn-again', 3),
                ('judge-all', None)], 1):
            host.ai_do(what, number)
            self.finished(host, n)
            titles.append(host.status()['last']['title'])
        self.assertEqual(fake.lines, ['judge 2', 'judge 2 again', 'learn 3', 'learn 3 again',
                                      'judge all'])
        self.assertEqual(titles, ['The judge on group 2', 'The judge on group 2',
                                  'The analyst on group 3', 'The analyst on group 3',
                                  'The judge on 3 groups'])
        self.assertEqual(host.status()['last']['error'], None)
        self.assertEqual(fake.caught, [0] * 5)

    def test_no_agent_is_a_409_and_nothing_is_queued(self):
        host = self.ready(judge=False, analyst=False)
        for what in webreview.AI_WHATS:
            with self.assertRaises(webreview.HostError) as e:
                host.ai_do(what, 2, {'why': 'x'})
            self.assertEqual(e.exception.code, 409, what)
        self.assertEqual((host.status()['queued'], self.made[-1].lines), (0, []))

    def test_judge_all_is_not_queued_twice(self):
        host = self.ready()
        fake = self.made[-1]
        fake.gate.clear()
        host.ai_do('judge-all')
        base.wait_for(self, lambda: fake.lines == ['judge all'], 'judge all to begin')
        with self.assertRaises(webreview.HostError) as e:
            host.ai_do('judge-all')
        self.assertEqual(e.exception.code, 409)
        self.assertIn('already being asked', str(e.exception))
        # Nor while it waits behind another action.
        fake.gate.set()
        self.finished(host, 1)
        fake.gate.clear()
        fake.judged.clear()
        host.retriage()
        base.wait_for(self, lambda: fake.running, 'the retriage to begin')
        host.ai_do('judge-all')
        with self.assertRaises(webreview.HostError):
            host.ai_do('judge-all')
        self.assertEqual(host.status()['queued'], 1)
        fake.gate.set()
        self.finished(host, 3)
        self.assertEqual(fake.lines.count('judge all'), 2)

    def test_every_group_judged_is_a_409(self):
        host = self.ready()
        self.made[-1].judged = {'1', '2', '3', '4'}
        with self.assertRaises(webreview.HostError) as e:
            host.ai_do('judge-all')
        self.assertEqual((e.exception.code, str(e.exception)), (409, 'Every group has been '
                                                                     'judged.'))

    def test_a_doubt_is_one_quoted_argument(self):
        host = self.ready()
        fake = self.made[-1]
        why = 'it\'s "odd"; rm -rf /tmp/x $(whoami) `id` \\ & more'
        host.ai_do('doubt', 2, {'why': why, 'says': '555'})
        self.finished(host, 1)
        self.assertEqual(shlex.split(fake.lines[0]),
                         ['doubt', '2', '--says', '555', why])
        self.assertEqual(host.status()['last']['title'], 'The analyst on a doubt about group 2')
        host.ai_do('doubt', 2, {'why': ' too\n  many   spaces ', 'says': ' New '})
        self.finished(host, 2)
        self.assertEqual(shlex.split(fake.lines[1]), ['doubt', '2', '--says', 'new',
                                                      'too many spaces'])
        host.ai_do('doubt', 3, {'why': 'x', 'says': '', 'job': '3'})
        host.ai_do('doubt', 3, {'why': 'y', 'says': None, 'job': None})
        self.finished(host, 4)
        self.assertEqual([shlex.split(line) for line in fake.lines[2:]],
                         [['doubt', '3', 'x'], ['doubt', '3', 'y']])

    def test_a_doubt_about_one_job_names_it(self):
        host = self.ready()
        fake = self.made[-1]
        host.ai_do('doubt', 2, {'why': 'x', 'job': '2'})
        self.finished(host, 1)
        self.assertEqual(shlex.split(fake.lines[0]), ['doubt', 'job:2', 'x'])
        self.assertEqual(host.status()['last']['title'],
                         'The analyst on a doubt about job 2 of group 2')
        # The group's first job is the group.
        host.ai_do('doubt', 2, {'why': 'x', 'job': '1'})
        self.finished(host, 2)
        self.assertEqual(shlex.split(fake.lines[1]), ['doubt', '2', 'x'])

    def test_a_doubt_that_is_not_right_is_refused(self):
        host = self.ready()
        fake = self.made[-1]
        for doubt, code in ((None, 400), ({}, 400), ({'why': ''}, 400), ({'why': '  \n'}, 400),
                            ({'why': 5}, 400), ({'why': 'x' * 5000}, 400),
                            ({'why': 'x', 'says': 'TR 5'}, 400), ({'why': 'x', 'says': '5a'}, 400),
                            ({'why': 'x', 'says': '-5'}, 400), ({'why': 'x', 'says': 5}, 400),
                            ({'why': 'x', 'says': '٥'}, 400),
                            ({'why': 'x', 'says': '--x'}, 400), ({'why': 'x', 'job': 7}, 400),
                            ({'why': 'x', 'job': '3'}, 404), ({'why': 'x', 'job': 'a b'}, 404)):
            with self.assertRaises(webreview.HostError, msg=doubt) as e:
                host.ai_do('doubt', 2, doubt)
            self.assertEqual(e.exception.code, code, doubt)
        with self.assertRaises(webreview.HostError) as e:
            host.ai_do('doubt', 77, {'why': 'x'})
        self.assertEqual(e.exception.code, 404)
        self.assertEqual((host.status()['queued'], fake.lines), (0, []))

    def test_no_doubt_while_its_response_waits(self):
        host = self.ready()
        self.made[-1].responses['1'] = (['it says'], ['accept', 'dismiss'])
        with self.assertRaises(webreview.HostError) as e:
            host.ai_do('doubt', 2, {'why': 'x'})
        self.assertEqual(e.exception.code, 409)
        self.assertIn('accept or dismiss it first', str(e.exception))
        self.assertEqual(self.made[-1].lines, [])

    def test_the_group_shows_it_is_being_asked(self):
        host = self.ready()
        fake = self.made[-1]
        fake.gate.clear()
        host.retriage()
        base.wait_for(self, lambda: fake.running, 'the retriage to begin')
        host.ai_do('learn', 3)
        self.assertEqual(host.status()['ai_groups'], {'3': 'waiting'})
        fake.gate.set()
        self.finished(host, 2)
        self.assertEqual(host.status()['ai_groups'], {})


class Waiting(AIHosting):
    """Three changes wait for approval."""

    def ready(self, **agents):
        for old in self.hosts:
            old.shutdown()
        self.paths = [keep_change(self.cache, name, job)
                      for name, job in (('a', '1'), ('b', '3'), ('c', '4'))]
        return super().ready(**agents)


class TestThePendingChanges(Waiting):
    def test_they_are_listed_by_id_and_never_by_path(self):
        host = self.ready()
        found = host.pending()
        self.assertEqual([c['n'] for c in found], [1, 2, 3])
        self.assertEqual([c['job'] for c in found], ['1', '3', '4'])
        self.assertEqual([c['group'] for c in found], [2, 3, 1])
        self.assertEqual(len({c['id'] for c in found}), 3)
        text = json.dumps(found)
        self.assertNotIn(self.cache, text)
        self.assertNotIn('/secret', text)
        for path in self.paths:
            self.assertNotIn(os.path.basename(path), text)
        # What the terminal's box shows, without the line that says where a commit is.
        self.assertEqual(found[0]['lines'][0], 'Group 2 of this run, job 1')
        self.assertIn('a change for 1', found[0]['lines'])
        self.assertTrue(all(INSPECT not in c['lines'] for c in found))
        self.assertIn('shared library', found[0]['why'])
        self.assertEqual(host.status()['changes'], 3)

    def test_a_job_of_another_run_has_no_group(self):
        path = keep_change(self.cache, 'z', 'other-run/9')
        host = self.ready()
        found = {c['job']: c for c in host.pending()}
        self.assertIsNone(found['9']['group'])
        self.assertTrue(os.path.exists(path))

    def test_one_is_seen_whole(self):
        host = self.ready()
        ident = host.pending()[1]['id']
        whole = host.pending_change(ident)
        self.assertEqual(whole['id'], ident)
        self.assertIn('What the analyst found:', whole['text'])
        self.assertIn('a change for 3', whole['text'])
        self.assertNotIn('/secret', whole['text'])
        with self.assertRaises(webreview.HostError) as e:
            host.pending_change('0' * 16)
        self.assertEqual(e.exception.code, 404)
        # A path is not an id.
        with self.assertRaises(webreview.HostError) as e:
            host.pending_change(self.paths[0])
        self.assertEqual(e.exception.code, 404)

    def test_approving_queues_the_numbers_as_the_review_lists_them(self):
        host = self.ready()
        fake = self.made[-1]
        ids = [c['id'] for c in host.pending()]
        said = host.approve([ids[2], ids[0], ids[2]])
        self.assertEqual(said['gone'], 0)
        self.finished(host, 1)
        self.assertEqual(fake.lines, ['approve 1 3'])
        self.assertEqual(host.status()['last']['title'], 'Keeping 2 changes')
        host.approve([ids[1]])
        self.finished(host, 2)
        self.assertEqual(fake.lines[1], 'approve 2')
        self.assertEqual(host.status()['last']['title'], 'Keeping 1 change')

    def test_the_numbers_are_those_of_when_it_runs(self):
        # The first change is rejected while the approval waits: the others are numbered anew.
        host = self.ready()
        fake = self.made[-1]
        ids = [c['id'] for c in host.pending()]
        fake.gate.clear()
        host.retriage()
        base.wait_for(self, lambda: fake.running, 'the retriage to begin')
        host.approve([ids[1], ids[2]])
        host.reject(ids[0])
        fake.gate.set()
        self.finished(host, 2)
        self.assertEqual(fake.lines[-1], 'approve 1 2')
        self.assertEqual(host.status()['last']['error'], None)

    def test_a_change_gone_meanwhile_is_said_so(self):
        host = self.ready()
        fake = self.made[-1]
        ids = [c['id'] for c in host.pending()]
        fake.gate.clear()
        host.retriage()
        base.wait_for(self, lambda: fake.running, 'the retriage to begin')
        said = host.approve([ids[0], '0' * 16])
        self.assertEqual(said['gone'], 1)
        os.remove(self.paths[0])
        fake.gate.set()
        self.finished(host, 2)
        self.assertEqual(fake.lines, ['retriage'])
        self.assertIn('nothing is left to do', host.status()['last']['error'])
        with self.assertRaises(webreview.HostError) as e:
            host.approve(['0' * 16])
        self.assertEqual(e.exception.code, 404)
        self.assertEqual(host.status()['queued'], 0)

    def test_changes_are_not_kept_twice_at_once(self):
        host = self.ready()
        fake = self.made[-1]
        ids = [c['id'] for c in host.pending()]
        fake.gate.clear()
        host.retriage()
        base.wait_for(self, lambda: fake.running, 'the retriage to begin')
        host.approve([ids[0]])
        with self.assertRaises(webreview.HostError) as e:
            host.approve([ids[1]])
        self.assertEqual(e.exception.code, 409)
        fake.gate.set()
        self.finished(host, 2)

    def test_rejecting_sets_the_change_aside_by_its_path(self):
        host = self.ready()
        ids = [c['id'] for c in host.pending()]
        with mock.patch.object(webreview.approve, 'reject', wraps=approve.reject) as reject:
            found = host.reject(ids[1])
        reject.assert_called_once_with(self.paths[1], self.cache)
        self.assertEqual([c['job'] for c in found], ['1', '4'])
        self.assertEqual([c['n'] for c in found], [1, 2])
        self.assertFalse(os.path.exists(self.paths[1]))
        self.assertTrue(os.path.exists(os.path.join(approve.rejected(self.cache), 'b.json')))
        self.assertEqual(self.made[-1].lines, [])
        with self.assertRaises(webreview.HostError) as e:
            host.reject(ids[1])
        self.assertEqual(e.exception.code, 404)
        self.assertEqual(host.status()['changes'], 2)


class TestTheResponse(AIHosting):
    def respond(self, can=('accept', 'dismiss')):
        host = self.ready()
        self.made[-1].responses['1'] = (['Here is the response', '', INSPECT], list(can))
        return host

    def test_what_it_says_and_what_can_be_done(self):
        host = self.respond()
        found = host.response('1')
        self.assertEqual((found['job'], found['group'], found['can']),
                         ('1', 2, ['accept', 'dismiss']))
        self.assertEqual(found['lines'], ['Here is the response', ''])
        self.assertNotIn('whole', found)
        whole = host.response('1', whole=True)
        self.assertIn('everything', whole['whole'])
        self.assertNotIn('/secret', whole['whole'])
        json.dumps(whole)

    def test_a_job_with_nothing_waiting_is_a_404(self):
        host = self.respond()
        for call in (host.response, host.accept, host.dismiss):
            for job in ('2', '99', ''):
                with self.assertRaises(webreview.HostError) as e:
                    call(job)
                self.assertEqual(e.exception.code, 404, (call, job))
        self.assertEqual(self.made[-1].lines, [])

    def test_accepting_is_queued_on_the_worker(self):
        host = self.respond()
        host.accept('1')
        self.finished(host, 1)
        self.assertEqual(self.made[-1].lines, ['accept job:1'])
        self.assertEqual(host.status()['last']['title'],
                         'Accepting the analyst\'s response on group 2')

    def test_dismissing_is_done_now(self):
        host = self.respond()
        done = host.dismiss('1')
        self.assertEqual(self.made[-1].lines, ['dismiss job:1'])
        self.assertIn('is dismissed', done['said'])
        self.assertEqual((done['queued'], done['finished']), (0, 0))
        self.assertIsNone(self.made[-1].response_lines('1'))
        with self.assertRaises(webreview.HostError) as e:
            host.dismiss('1')
        self.assertEqual(e.exception.code, 404)

    def test_what_cannot_be_done_is_a_409(self):
        host = self.respond(can=('dismiss',))
        with self.assertRaises(webreview.HostError) as e:
            host.accept('1')
        self.assertEqual(e.exception.code, 409)
        host = self.respond(can=('accept',))
        with self.assertRaises(webreview.HostError) as e:
            host.dismiss('1')
        self.assertEqual(e.exception.code, 409)
        self.assertEqual(self.made[-1].lines, [])


class TestAskingTheAnalystWhenAnswering(AIHosting):
    def said(self, what='known', link=ISSUE.format(555)):
        return {'what': what, 'links': [link] if link else [], 'note': '', 'by': 'A Person'}

    def test_it_is_offered_where_the_tree_does_not_explain_the_failure(self):
        host = self.ready()
        self.made[-1].explained = lambda rs: False
        plan = host.answer_plan(2, self.said())
        self.assertEqual(plan['doubt']['issue'], '555')
        self.assertEqual(plan['doubt']['asks'], 'Each lesson costs up to 3 coins.')
        self.assertEqual(plan['doubt']['does'], [
            'Ask the analyst (fake-analyst) to place the group\'s jobs in TR 555 (costs AI: '
            'Each lesson costs up to 3 coins.)'])
        self.assertNotIn('comes with', plan['later'])
        plan = host.answer_plan(2, self.said('new', None))
        self.assertEqual(plan['doubt']['issue'], 'new')
        self.assertIn('as new', plan['doubt']['does'][0])
        json.dumps(plan)

    def test_it_is_not_offered_otherwise(self):
        host = self.ready()
        fake = self.made[-1]
        # The tree explains it: a record can be kept with no AI instead.
        fake.explained = lambda rs: True
        self.assertIsNone(host.answer_plan(2, self.said())['doubt'])
        fake.explained = lambda rs: False
        # A regression, a known answer with no tracker issue, and an answer that agrees.
        self.assertIsNone(host.answer_plan(2, self.said('regression', 'https://github.com/'
                                                                    'ceph/ceph/pull/5'))['doubt'])
        self.assertIsNone(host.answer_plan(2, self.said(link='https://lists.ceph.io/x/'))['doubt'])
        self.assertIsNone(host.answer_plan(2, self.said(link=ISSUE.format(100)))['doubt'])
        self.assertIsNone(host.answer_plan(2, {'what': 'known', 'links': [], 'by': 'A'})['doubt'])
        host = self.ready(analyst=False)
        self.made[-1].explained = lambda rs: False
        self.assertIsNone(host.answer_plan(2, self.said())['doubt'])

    def test_a_plan_asks_nothing(self):
        host = self.ready()
        self.made[-1].explained = lambda rs: False
        host.answer_plan(2, self.said())
        self.assertEqual((self.made[-1].lines, self.marked), ([], []))

    def test_answering_asks_the_analyst_after_the_mark(self):
        host = self.ready()
        fake = self.made[-1]
        fake.explained = lambda rs: False
        done = host.answer(2, self.said(), doubt=True)
        self.assertEqual(len(self.marked), 1)
        self.assertEqual(done['doubting'], {'title': 'The analyst placing group 2 in 555',
                                            'issue': '555'})
        self.assertIsNone(done['tracking'])
        self.assertIn('Asking the analyst to place group 2 in TR 555', ' '.join(done['done']))
        self.finished(host, 1)
        self.assertEqual(shlex.split(fake.lines[0]), [
            'doubt', '2', '--says', '555',
            'A person answered that this is tracker issue 555: place its jobs there.'])
        self.assertEqual(host.status()['last']['title'], 'The analyst placing group 2 in 555')
        host.answer(2, self.said('new', None), doubt=True)
        self.finished(host, 2)
        self.assertEqual(shlex.split(fake.lines[1])[:4], ['doubt', '2', '--says', 'new'])
        self.assertIn('new failure that no record has', fake.lines[1])

    def test_not_a_record_and_the_analyst_both(self):
        host = self.ready()
        self.made[-1].explained = lambda rs: False
        with self.assertRaises(webreview.HostError) as e:
            host.answer(2, self.said(), track_kind='test', doubt=True)
        self.assertEqual(e.exception.code, 400)
        self.assertEqual((self.marked, self.made[-1].lines), ([], []))

    def test_not_where_it_was_not_offered(self):
        host = self.ready()
        fake = self.made[-1]
        fake.explained = lambda rs: True
        with self.assertRaises(webreview.HostError) as e:
            host.answer(2, self.said(), doubt=True)
        self.assertEqual(e.exception.code, 400)
        self.assertEqual((self.marked, fake.lines), ([], []))
        # The answer is as it was without doubt.
        self.assertIsNone(host.answer(2, self.said())['doubting'])


class TestTheRoutes(base.Served):
    """Through a real server: the new routes, their codes and their token."""

    def setUp(self):
        super().setUp()
        self.site.review_build = make_build(self.made, self.cache)
        self.site.review_agents = lambda args: (SimpleNamespace(name='fake-judge'),
                                                SimpleNamespace(name='fake-analyst'))
        # What a person's answer is kept for: the run's jobs, and no page to make.
        self.site.make = lambda: None
        with open(os.path.join(self.runs, RUN, 'results.json'), 'w') as f:
            json.dump([{'job': str(n), 'run': RUN, 'status': 'fail'} for n in range(1, 5)], f)

    def api(self, rest):
        return f'/api/review/{RUN}/{rest}'

    def opened(self):
        self.open_review()
        return self.made[-1]

    def test_the_status_says_what_it_can(self):
        self.opened()
        status = self.get(self.api('status'))[1]
        self.assertEqual(status['can'], {'judge': True, 'learn': True, 'doubt': True})
        self.assertEqual((status['judge'], status['analyst'], status['changes']),
                         ('fake-judge', 'fake-analyst', 0))

    def test_the_plans_and_the_lists_are_reads_that_change_nothing(self):
        fake = self.opened()
        keep_change(self.cache, 'a', '1')
        fake.responses['1'] = (['it says'], ['accept', 'dismiss'])
        status, plan = self.get(self.api('ai/2?what=learn-again'))
        self.assertEqual((status, plan['line']), (200, 'learn 2 again'))
        self.assertEqual(self.get(self.api('ai/0?what=judge-all'))[1]['line'], 'judge all')
        status, found = self.get(self.api('pending'))
        self.assertEqual((status, len(found)), (200, 1))
        self.assertNotIn(self.cache, json.dumps(found))
        ident = found[0]['id']
        self.assertIn('What the analyst found', self.get(self.api(f'pending/{ident}'))[1]['text'])
        status, found = self.get(self.api('response/1'))
        self.assertEqual((status, found['can']), (200, ['accept', 'dismiss']))
        self.assertIn('everything', self.get(self.api('response/1?whole=1'))[1]['whole'])
        self.assertEqual(fake.lines, [])
        self.assertEqual(self.get(self.api('status'))[1]['finished'], 0)

    def test_the_reads_say_what_is_wrong(self):
        self.opened()
        for path, code in (('ai/77?what=judge', 404), ('ai/2?what=talk', 400), ('ai/2', 400),
                           ('ai/x?what=judge', 404), ('pending/' + '0' * 16, 404),
                           ('response/2', 404), ('response/', 404), ('pending/a/b', 404),
                           ('nonsense', 404)):
            self.assertEqual(self.get(self.api(path))[0], code, path)

    def test_no_agent_is_a_409(self):
        self.site.review_agents = lambda args: (None, None)
        self.opened()
        for path in ('ai/2?what=judge', 'ai/2?what=learn', 'ai/0?what=judge-all',
                     'ai/2?what=doubt'):
            self.assertEqual(self.get(self.api(path))[0], 409, path)
        for body in ({'what': 'judge', 'group': 2}, {'what': 'judge-all'},
                     {'what': 'learn', 'group': 2}, {'what': 'doubt', 'group': 2,
                                                     'doubt': {'why': 'x'}}):
            self.assertEqual(self.ask('POST', self.api('ai'), body)[0], 409, body)
        self.assertEqual(self.made[-1].lines, [])

    def test_the_token_is_needed_for_every_one(self):
        fake = self.opened()
        for method, path, body in (
                ('GET', 'ai/2?what=judge', None), ('GET', 'pending', None),
                ('GET', 'pending/abc', None), ('GET', 'response/1', None),
                ('POST', 'ai', {'what': 'judge', 'group': 2}),
                ('POST', 'approve', {'ids': ['a']}), ('POST', 'reject', {'id': 'a'}),
                ('POST', 'accept', {'job': '1'}), ('POST', 'dismiss', {'job': '1'})):
            self.assertEqual(self.ask(method, self.api(path), body, token=False)[0], 403, path)
        self.assertEqual((fake.lines, self.get(self.api('status'))[1]['queued']), ([], 0))

    def test_a_get_is_not_a_post_and_the_other_way(self):
        fake = self.opened()
        for path in ('ai', 'approve', 'reject', 'accept', 'dismiss'):
            self.assertEqual(self.ask('GET', self.api(path))[0], 404, path)
        self.assertEqual(self.ask('POST', self.api('pending'), {})[0], 404)
        self.assertEqual(self.ask('POST', self.api('ai/2'), {})[0], 404)
        self.assertEqual(fake.lines, [])

    def test_ai_asks_what_it_is_told_and_validates_it(self):
        fake = self.opened()
        status, found = self.post(self.api('ai'), {'what': 'learn', 'group': 3})
        self.assertEqual(status, 200)
        base.wait_for(self, lambda: fake.lines == ['learn 3'], 'learn to run')
        status, found = self.post(self.api('ai'), {'what': 'doubt', 'group': 2, 'doubt': {
            'why': 'it\'s "odd"; x', 'says': '5', 'job': '2'}})
        self.assertEqual(status, 200)
        base.wait_for(self, lambda: len(fake.lines) == 2, 'the doubt to run')
        self.assertEqual(shlex.split(fake.lines[1]), ['doubt', 'job:2', '--says', '5',
                                                      'it\'s "odd"; x'])
        before = list(fake.lines)
        for body in ({}, [1], {'what': 5, 'group': 2}, {'group': 2}, {'what': 'learn',
                                                                       'group': 'x'},
                     {'what': 'learn', 'group': True}, {'what': 'learn', 'group': 2.5},
                     {'what': 'doubt', 'group': 2, 'doubt': 'why'},
                     {'what': 'doubt', 'group': 2, 'doubt': []},
                     {'what': 'doubt', 'group': 2, 'doubt': {'why': ''}},
                     {'what': 'doubt', 'group': 2, 'doubt': {'why': 'x', 'says': 'q'}},
                     {'what': 'talk', 'group': 2}, {'what': 'learn', 'group': None}):
            self.assertEqual(self.ask('POST', self.api('ai'), body)[0], 400, body)
        self.assertEqual(self.ask('POST', self.api('ai'), {'what': 'learn', 'group': 77})[0], 404)
        self.assertEqual(self.ask('POST', self.api('ai'), {'what': 'doubt', 'group': 2, 'doubt': {
            'why': 'x', 'job': '3'}})[0], 404)
        for raw in (b'', b'nonsense', b'{"what": '):
            self.assertEqual(self.raw_post(self.api('ai'), raw), 400, raw)
        self.assertEqual(fake.lines, before)

    def raw_post(self, path, raw):
        import http.client
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        c.request('POST', path, raw, {'Host': f'127.0.0.1:{self.port}',
                                      'X-QA-Token': base.TOKEN})
        status = c.getresponse().status
        c.close()
        return status

    def test_judge_all_twice_is_a_409(self):
        fake = self.opened()
        fake.gate.clear()
        self.assertEqual(self.post(self.api('ai'), {'what': 'judge-all'})[0], 200)
        base.wait_for(self, lambda: fake.lines == ['judge all'], 'judge all to begin')
        status, text = self.ask('POST', self.api('ai'), {'what': 'judge-all'})
        self.assertEqual(status, 409)
        self.assertIn('already being asked', json.loads(text)['error'])
        fake.gate.set()

    def test_approving_and_rejecting(self):
        fake = self.opened()
        for name, job in (('a', '1'), ('b', '3'), ('c', '4')):
            keep_change(self.cache, name, job)
        found = self.get(self.api('pending'))[1]
        ids = [c['id'] for c in found]
        status, found = self.post(self.api('reject'), {'id': ids[0]})
        self.assertEqual((status, [c['job'] for c in found]), (200, ['3', '4']))
        self.assertEqual(self.ask('POST', self.api('reject'), {'id': ids[0]})[0], 404)
        status, said = self.post(self.api('approve'), {'ids': [ids[1], ids[2], ids[0]]})
        self.assertEqual((status, said['gone']), (200, 1))
        base.wait_for(self, lambda: fake.lines == ['approve 1 2'], 'the approval to run')
        self.assertEqual(self.ask('POST', self.api('approve'), {'ids': [ids[0]]})[0], 404)
        for body in ({}, {'ids': []}, {'ids': 'a'}, {'ids': [1]}, {'ids': ['']},
                     {'ids': ['a'] * 501}, {'id': 'a'}):
            self.assertEqual(self.ask('POST', self.api('approve'), body)[0], 400, body)
        for body in ({}, {'id': 5}, {'id': ''}, {'ids': ['a']}):
            self.assertEqual(self.ask('POST', self.api('reject'), body)[0], 400, body)

    def test_accepting_and_dismissing(self):
        fake = self.opened()
        fake.responses['1'] = (['it says'], ['accept', 'dismiss'])
        status, _ = self.post(self.api('accept'), {'job': '1'})
        self.assertEqual(status, 200)
        base.wait_for(self, lambda: fake.lines == ['accept job:1'], 'the accept to run')
        status, said = self.post(self.api('dismiss'), {'job': '1'})
        self.assertEqual(status, 200)
        self.assertIn('dismissed', said['said'])
        self.assertEqual(self.ask('POST', self.api('dismiss'), {'job': '1'})[0], 404)
        self.assertEqual(self.ask('POST', self.api('accept'), {'job': '2'})[0], 404)
        for path in ('accept', 'dismiss'):
            for body in ({}, {'job': 1}, {'job': ''}, {'id': '1'}):
                self.assertEqual(self.ask('POST', self.api(path), body)[0], 400, (path, body))

    def test_answering_asks_the_analyst_when_told_to(self):
        fake = self.opened()
        fake.explained = lambda rs: False
        said = {'group': 2, 'what': 'known', 'links': [ISSUE.format(555)], 'by': 'A'}
        status, plan = self.get(f'/api/review/{RUN}/answer/2?' + urllib.parse.urlencode(
            [('what', 'known'), ('by', 'A'), ('note', ''), ('links', ISSUE.format(555))]))
        self.assertEqual((status, plan['doubt']['issue']), (200, '555'))
        self.assertEqual(self.ask('POST', self.api('answer'), {**said, 'doubt': 'yes'})[0], 400)
        self.assertEqual(self.ask('POST', self.api('answer'),
                                  {**said, 'doubt': True, 'track': 'test'})[0], 400)
        self.assertEqual(fake.lines, [])
        status, done = self.post(self.api('answer'), {**said, 'doubt': True})
        self.assertEqual((status, done['doubting']['issue']), (200, '555'))
        base.wait_for(self, lambda: len(fake.lines) == 1, 'the doubt to run')
        self.assertEqual(shlex.split(fake.lines[0])[:4], ['doubt', '2', '--says', '555'])


# What the page's data says of the site, as the core's own defaults give it.
SITE = ("var SITE = {issues: 'https://tracker.ceph.com/issues/', "
        "pulls: 'https://github.com/ceph/ceph/pull/', tracker: 'tracker.ceph.com'};\n")


def node_says(test, probe):
    """What node prints for probe, after the page's helpers and what it draws of the AI."""
    import shutil
    import subprocess
    node = shutil.which('node')
    if not node:
        test.skipTest('no node to run the page\'s script')
    script = webreview.SCRIPT
    text = script[script.index('  function esc(t)'):script.index("  // An answer's JSON")]
    end = script.index("  // End of the AI's part that draws.")
    text += script[script.index('  var AI_OFF'):end]
    out = subprocess.run([node, '-e', SITE + text + '\n' + probe], capture_output=True, text=True,
                         timeout=30)
    test.assertEqual(out.returncode, 0, out.stderr)
    return out.stdout


def says(test, call, **values):
    """call (JS), with the page's own variables set to values (as JSON), as JSON."""
    lets = ''.join(f'var {name} = {json.dumps(value)};\n' for name, value in values.items())
    return json.loads(node_says(test, lets + f'process.stdout.write(JSON.stringify({call}));'))


GROUP = {'number': 2, 'answered': {'judge': False, 'analyst': False}, 'response': False,
         'jobs': [{'id': '1'}]}
BOTH = {'judge': 'fake-judge', 'analyst': 'fake-analyst', 'ai_groups': {}, 'unjudged': 3,
        'changes': 2, 'spent': 'Cost: 0.02 coins.'}
NONE = dict(BOTH, judge=None, analyst=None)


class TestThePageWithNoAI(unittest.TestCase):
    """Without a judge or an analyst nothing of the AI is drawn, and its keys only say so."""

    def test_nothing_is_drawn_even_if_the_status_has_more(self):
        # The host says nothing of the AI for a review that has none; if it did, the page
        # still draws none, as it goes by the agents.
        for st in (NONE, None, {}, dict(NONE, judge='', analyst='')):
            self.assertEqual(says(self, 'aiRow(g, st)', g=GROUP, st=st), '', st)
            self.assertEqual(says(self, 'rowMarks(g, st)', g=dict(GROUP, response=True,
                                                                 answered={'judge': True}),
                                  st=st), '')
            self.assertEqual(says(self, 'aiButtons(st)', st=st),
                             {'judgeAll': '', 'changes': ''})
            self.assertFalse(says(self, 'aiOn(st)', st=st))

    def test_the_header_says_ai_off_and_how_to_set_it(self):
        line = says(self, 'aiLine(st)', st=NONE)
        self.assertEqual(line['text'], 'AI off: set a judge or an analyst with qa_triage setup')
        self.assertEqual((line['title'], line['spent']),
                         ('AI is off: set a judge or an analyst with qa_triage setup', ''))

    def test_the_keys_say_so_but_j_still_moves(self):
        st = NONE
        self.assertIsNone(says(self, 'aiKey("j", st, g)', st=st, g=GROUP))
        for key in 'JldA' + 'u' + 'L':
            self.assertEqual(says(self, f'aiKey("{key}", st, g)', st=st, g=GROUP),
                             {'say': 'AI is off: set a judge or an analyst with qa_triage '
                                     'setup'}, key)
        for key in ('x', 'k', ' ', 'a', 'T'):
            self.assertIsNone(says(self, f'aiKey({json.dumps(key)}, st, g)', st=st, g=GROUP))
        self.assertEqual(says(self, 'aiKey("l", null, g)', g=GROUP)['say'][:6], 'AI is ')
        text = says(self, 'keysText(st)', st=NONE)
        self.assertIn('up/down or j/k move', text)
        self.assertNotIn('AI', text)

    def test_the_page_draws_its_ai_containers_only_with_ai(self):
        script = webreview.SCRIPT
        for code in ("(on ? '<div id=\"resp\"></div>' : '')",
                     "if (on) h += '<div class=\"rv-airow\" id=\"airow\"></div>';",
                     'if (on) { drawAi(g); drawResponse(g); }',
                     "if (!aiOn(S.status) || anyDialog()) return;"):
            self.assertIn(code, script)


class TestThePageWithAI(unittest.TestCase):
    def test_the_judge_alone(self):
        st = dict(BOTH, analyst=None)
        row = says(self, 'aiRow(g, st)', g=GROUP, st=st)
        self.assertIn('id="aijudge"', row)
        self.assertIn('Judge (j)', row)
        self.assertIn('this costs AI', row)
        self.assertIn('AI can make mistakes: check it.', row)
        for text in ('Learn', 'Doubt', 'analyst', 'terminal'):
            self.assertNotIn(text, row)

    def test_the_analyst_alone(self):
        st = dict(BOTH, judge=None)
        row = says(self, 'aiRow(g, st)', g=GROUP, st=st)
        for text in ('id="ailearn"', 'Learn (l)', 'id="aidoubt"', 'Doubt (d)',
                     'To talk with the analyst about it, use the terminal (t).',
                     'AI can make mistakes: check it.'):
            self.assertIn(text, row)
        self.assertNotIn('Judge', row)

    def test_what_an_agent_answered_before_is_shown_for_nothing_and_asked_again(self):
        group = dict(GROUP, answered={'judge': True, 'analyst': True})
        row = says(self, 'aiRow(g, st)', g=group, st=BOTH)
        for text in ('id="aishowjudge"', 'Show the judge&#39;s answer', 'id="aijudgeagain"',
                     'Judge again (J)', 'id="aishowlearn"', 'id="ailearnagain"',
                     'Learn again (L)'):
            self.assertIn(text, row)
        self.assertNotIn('id="aijudge"', row)
        self.assertNotIn('id="ailearn"', row)

    def test_a_group_being_asked_cannot_be_asked_again(self):
        st = dict(BOTH, ai_groups={'2': 'running'})
        row = says(self, 'aiRow(g, st)', g=GROUP, st=st)
        self.assertEqual(row.count(' disabled'), 3)
        self.assertIn('Being asked now: see the bar below.', row)
        self.assertIn('Waiting for its turn', says(self, 'aiRow(g, st)', g=GROUP,
                                                   st=dict(BOTH, ai_groups={'2': 'waiting'})))
        marks = says(self, 'rowMarks(g, st)', g=GROUP, st=st)
        self.assertIn('asking', marks)

    def test_a_response_that_waits_stops_a_second_doubt(self):
        row = says(self, 'aiRow(g, st)', g=dict(GROUP, response=True), st=BOTH)
        self.assertIn('id="aidoubt" type="button" title="Its response', row)
        self.assertIn(' disabled>Doubt', row)

    def test_the_marks_on_a_row(self):
        group = dict(GROUP, answered={'judge': True, 'analyst': True}, response=True)
        marks = says(self, 'rowMarks(g, st)', g=group, st=BOTH)
        for text in ('>J</span>', '>L</span>', '>response</span>'):
            self.assertIn(text, marks)
        self.assertEqual(says(self, 'rowMarks(g, st)', g=GROUP, st=BOTH), '')

    def test_the_header(self):
        line = says(self, 'aiLine(st)', st=BOTH)
        self.assertEqual(line['text'], 'AI: judge fake-judge, analyst fake-analyst')
        self.assertEqual(line['spent'], 'Cost: 0.02 coins.')
        self.assertIn('Cost: 0.02 coins.', line['title'])
        self.assertEqual(says(self, 'aiButtons(st)', st=BOTH),
                         {'judgeAll': 'Judge all (3)', 'changes': 'Changes to approve (2)'})
        self.assertEqual(says(self, 'aiButtons(st)', st=dict(BOTH, unjudged=0, changes=0)),
                         {'judgeAll': '', 'changes': ''})
        # No Judge all without a judge.
        self.assertEqual(says(self, 'aiButtons(st)', st=dict(BOTH, judge=None))['judgeAll'], '')
        self.assertIn('j judges', says(self, 'keysText(st)', st=BOTH))
        self.assertNotIn('j/k', says(self, 'keysText(st)', st=BOTH))
        self.assertNotIn('j judges', says(self, 'keysText(st)', st=dict(BOTH, judge=None)))

    def test_the_keys(self):
        for key, what in (('j', 'judge'), ('J', 'judge-again'), ('l', 'learn'),
                          ('L', 'learn-again'), ('d', 'doubt'), ('u', 'judge-all')):
            self.assertEqual(says(self, f'aiKey("{key}", st, g)', st=BOTH, g=GROUP),
                             {'ask': what}, key)
        self.assertEqual(says(self, 'aiKey("A", st, g)', st=BOTH, g=None), {'approvals': True})
        self.assertEqual(says(self, 'aiKey("u", st, g)', st=BOTH, g=None), {'ask': 'judge-all'})
        self.assertEqual(says(self, 'aiKey("j", st, g)', st=BOTH, g=None),
                         {'say': 'Choose a group first.'})
        self.assertIn('No analyst', says(self, 'aiKey("l", st, g)', st=dict(BOTH, analyst=None),
                                         g=GROUP)['say'])
        self.assertIn('No judge', says(self, 'aiKey("J", st, g)', st=dict(BOTH, judge=None),
                                       g=GROUP)['say'])
        self.assertIsNone(says(self, 'aiKey("x", st, g)', st=BOTH, g=GROUP))

    def test_the_response_and_the_changes_are_escaped(self):
        evil = '<img src=x onerror=alert(1)> "q" \'s\' &'
        html = says(self, 'responseHtml(r)', r={'lines': [evil, 'TR 5'], 'can': ['accept',
                                                                                  'dismiss']})
        self.assertNotIn('<img', html)
        self.assertIn('&lt;img src=x onerror=alert(1)&gt; &quot;q&quot;', html)
        self.assertIn('href="https://tracker.ceph.com/issues/5"', html)
        for text in ('The analyst\'s response to your doubt', 'id="raccept"', 'id="rdismiss"',
                     'id="rwhole"', 'pushed to the shared library',
                     'use the terminal (qa_triage review, d on the group)'):
            self.assertIn(text, html)
        # Only what can be done is offered.
        html = says(self, 'responseHtml(r)', r={'lines': ['x'], 'can': ['dismiss']})
        self.assertNotIn('raccept', html)
        self.assertNotIn('pushed to the shared library', html)
        self.assertIn('rdismiss', html)
        html = says(self, 'approvalsHtml(l)', l=[
            {'id': '"><script>alert(1)</script>', 'n': 1, 'job': '<b>7', 'group': 2,
             'lines': [evil], 'why': '<i>why</i>'}])
        self.assertNotIn('<script', html)
        self.assertNotIn('<b>7', html)
        self.assertNotIn('<i>', html)
        self.assertNotIn('<img', html)
        for text in ('data-do="approve"', 'data-do="reject"', 'data-do="see"',
                     'pushes it to the shared library', '(group 2)'):
            self.assertIn(text, html)
        self.assertIn('No change waits for approval', says(self, 'approvalsHtml(l)', l=[]))


class TestThePageIsConsistent(unittest.TestCase):
    """What the page's script asks of its own HTML is there, and no function hides another."""

    def test_no_function_is_declared_twice(self):
        import collections
        import re
        names = re.findall(r'^  function (\w+)\(', webreview.SCRIPT, re.M)
        self.assertEqual([n for n, c in collections.Counter(names).items() if c > 1], [])

    def test_every_element_it_looks_up_is_in_the_page(self):
        import re
        script, body = webreview.SCRIPT, webreview.BODY
        made = set(re.findall(r'id=\\?"(\w+)', script)) | set(re.findall(r'id="(\w+)"', body))
        made |= set(re.findall(r"aiBtn\('(\w+)'", script))
        used = set(re.findall(r"\$\('(\w+)'\)", script))
        self.assertEqual(sorted(used - made), [])
        for ident in ('aiq', 'aiqok', 'aiqcancel', 'aiqwhy', 'aiqsays', 'aiqjob', 'aiqwrong',
                      'apr', 'aprlist', 'aprall', 'aprclose', 'chbtn', 'jallbtn', 'aispent',
                      'keys'):
            self.assertIn(f'id="{ident}"', body)

    def test_the_script_parses(self):
        import shutil
        import subprocess
        import tempfile
        node = shutil.which('node')
        if not node:
            self.skipTest('no node to run the page\'s script')
        with tempfile.NamedTemporaryFile('w', suffix='.js') as f:
            f.write('var RUN = "x", JUDGE_ON_OPEN = false, CHOICES = [], SITE = {};\n' +
                    webreview.SCRIPT)
            f.flush()
            out = subprocess.run([node, '--check', f.name], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)


class TestTheServedPage(base.Served):
    def test_the_page_has_the_ai_dialogs_and_asks_only_through_posts(self):
        status, page = self.get(f'/review/{RUN}')
        self.assertEqual(status, 200)
        for text in ('<dialog id="aiq">', '<dialog id="apr">', 'AI can make mistakes: check it.',
                     "call('POST', '/ai'", "call('POST', '/approve'", "call('POST', '/reject'",
                     "call('POST', '/accept'", "call('POST', '/dismiss'", "'/pending'",
                     'Also ask the analyst to place it '):
            self.assertIn(text, page)
        # Every fetch it makes of the AI's routes that spends or changes is a POST: a GET
        # of them only reads.
        import re
        for route in ('ai', 'approve', 'reject', 'accept', 'dismiss'):
            self.assertEqual(re.findall(rf"fetch\(base \+ '/{route}", page), [], route)


if __name__ == '__main__':
    unittest.main()
