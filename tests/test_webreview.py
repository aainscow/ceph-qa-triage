"""The review in the browser (webreview.py): the host that keeps a run's review open for
serve, and the routes and the page of it."""

import argparse
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from fakes import RUN, job  # noqa: E402

from qa_triage import report, review, runpage, serve, webreview  # noqa: E402
from qa_triage.db import Problem  # noqa: E402
from qa_triage.graph import Result  # noqa: E402

TOKEN = 'the-token'


def wait_for(test, condition, what, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        if condition():
            return
        time.sleep(0.01)
    test.fail(f'timed out waiting for {what}')


# A known problem, and the groups of a run the fake review has.
PROBLEM = Problem('100', 'https://tracker.ceph.com/issues/100', 'an op reply hangs', 'product',
                  {}, [])


def result(id, problem=None, suspects=(), verdict=None):
    return Result(job(id, description=f'rados/test{id}'),
                  verdict=verdict or ('duplicate' if problem else 'new'), problem=problem,
                  sure=bool(problem), suspects=list(suspects))


class FakeReview:
    """What the host asks of a Review: groups numbered, ticks, commands that say what they
    say, and the state of what an agent is doing."""

    def __init__(self):
        self.results = [result('1', PROBLEM), result('2', PROBLEM), result('3'),
                        result('4', suspects=[('#9', 'src/osd/x.cc')])]
        self.state = SimpleNamespace(answers={}, latest=lambda job, *kinds: None)
        self.session = SimpleNamespace(run=RUN, files={}, out=None)
        self.judge = self.analyst = None
        self.history, self.generation = False, 0
        self.at_work, self.writing, self.waiting_for_ai = None, {}, set()
        self.ticks, self.lines, self.running = set(), [], []
        self.gate, self.fail, self.stopped = threading.Event(), False, 0
        self.gate.set()
        self.caught, self.written = [], 0

    def numbered(self):
        return list(enumerate(report.groups(self.results), 1))

    def numbered_group(self, number):
        return dict(self.numbered()).get(number, (None, None))[1]

    def agreed(self, rs):
        return all(r.job.id in self.ticks for r in rs)

    def agree(self, rs, on=True):
        for r in rs:
            (self.ticks.add if on else self.ticks.discard)(r.job.id)

    def blamed_pr(self, r):
        return None

    def unjudged(self):
        return []

    def spent(self):
        return 'Cost: nothing; no judge or analyst was asked.'

    def lesson_cost(self, rs=None):
        return 'Each lesson costs up to 3 coins.'

    def response_lines(self, job):
        return None

    def under_test(self):
        return {'9': ['its QA tracker lists it']}

    def go(self):
        pass

    def stop(self):
        self.stopped += 1

    def catch_up(self, since):
        self.caught.append(since)

    def write(self):
        self.written += 1

    def in_background(self, line, out):
        self.lines.append(line)
        if line == 'retriage':
            self.running.append(line)
            self.gate.wait(10)
            print('Triaged again', file=out)
            if self.fail:
                raise ValueError('the library is gone')
        elif line.startswith('show'):
            print(f'{line} history={self.history}', file=out)
        elif line.startswith('files'):
            print('teuthology.log  12', file=out)
            print('remote/x/log/ceph.log  7', file=out)
        elif line == 'wiki':
            print('h2. the wiki', file=out)
        elif line == 'prs':
            print('#9 a PR', file=out)


def fake_build(made):
    def build(args, problems, judge, analyst):
        fake = FakeReview()
        made.append(fake)

        def load(say):
            say('Loading the run')
        return fake, load
    return build


def no_agents(args):
    return None, None


class Hosting(unittest.TestCase):
    def setUp(self):
        self.cache = tempfile.mkdtemp(prefix='qa_triage-host-')
        self.addCleanup(shutil.rmtree, self.cache)
        self.made = []
        self.args = argparse.Namespace(cache=self.cache, settings={'judge_on_open': True},
                                       judge=None, analyst=None)

    def host(self, **kw):
        host = webreview.ReviewHost(RUN, self.args, [], kw.get('build', fake_build(self.made)),
                                    kw.get('agents', no_agents))
        self.addCleanup(host.shutdown)
        return host

    def ready(self, host=None):
        host = host or self.host()
        host.open()
        wait_for(self, lambda: host.state in ('ready', 'failed'), 'the review to load')
        self.assertEqual(host.state, 'ready', host.error)
        return host


class TestHost(Hosting):
    def test_it_loads_on_a_thread_and_holds_the_lock(self):
        release = threading.Event()

        def build(args, problems, judge, analyst):
            fake = FakeReview()
            self.made.append(fake)
            return fake, lambda say: (say('reading logs'), release.wait(10))
        host = self.host(build=build)
        host.open()
        wait_for(self, lambda: 'reading logs' in host.status()['loading'], 'the load to begin')
        self.assertEqual(host.state, 'loading')
        self.assertIsNone(review.hold(host.out))
        with self.assertRaises(webreview.HostError):
            host.groups()
        with self.assertRaisesRegex(webreview.HostError, 'still loading'):
            host.close()
        release.set()
        wait_for(self, lambda: host.state == 'ready', 'the review to be ready')
        host.close()
        self.assertEqual(host.state, 'closed')
        lock = review.hold(host.out)
        self.assertIsNotNone(lock)
        lock.close()

    def test_a_run_open_in_another_review_is_not_opened(self):
        lock = review.hold(os.path.join(self.cache, 'runs', RUN), 'terminal')
        self.addCleanup(lock.close)
        host = self.host()
        host.open()
        status = host.status()
        self.assertEqual(status['state'], 'elsewhere')
        self.assertIn('in a terminal', status['elsewhere'])
        self.assertEqual(self.made, [])
        lock.close()
        host.open()
        wait_for(self, lambda: host.state == 'ready', 'the review to open once it is free')

    def test_a_load_that_fails_lets_go_of_the_lock(self):
        def build(args, problems, judge, analyst):
            raise RuntimeError('no jobs for you')
        host = self.host(build=build)
        host.open()
        wait_for(self, lambda: host.state == 'failed', 'the load to fail')
        self.assertIn('no jobs for you', host.status()['error'])
        self.assertIn('Traceback', host.status()['loading'])
        lock = review.hold(host.out)
        self.assertIsNotNone(lock)
        lock.close()

    def test_agents_that_cannot_be_made_fail_the_load(self):
        def agents(args):
            raise ValueError('the judge needs a key')
        host = self.host(agents=agents)
        host.open()
        wait_for(self, lambda: host.state == 'failed', 'the load to fail')
        self.assertEqual(host.status()['error'], 'ValueError: the judge needs a key')

    def test_the_groups_as_json(self):
        host = self.ready()
        groups = host.groups()
        # A group a PR under test may have caused is listed first, then the known ones, then
        # what a person looks into.
        self.assertEqual([g['number'] for g in groups], [1, 2, 3])
        maybe, known, other = groups
        self.assertEqual(known['record'], {
            'id': '100', 'label': 'TR 100', 'title': 'an op reply hangs',
            'link': 'https://tracker.ceph.com/issues/100', 'kind': 'product'})
        self.assertEqual([j['id'] for j in known['jobs']], ['1', '2'])
        self.assertEqual((known['section'], known['kind'], known['agreed']),
                         ('duplicate', 'known', False))
        self.assertTrue(known['headline'].startswith('TR 100: an op reply hangs'))
        self.assertIn('2 jobs', known['row'])
        self.assertEqual((other['section'], other['kind'], other['record']),
                         ('other', 'regression', None))
        self.assertEqual(other['colour'], dict((k, c) for k, _, c, _ in runpage.SECTIONS)[
            'regression'])
        # Which of them a person looks into (the tree is not sure), and the PR under test.
        self.assertEqual([g['to_look'] for g in groups], [True, False, True])
        self.assertEqual(maybe['kind'], 'suspected')
        self.assertEqual((maybe['suspect']['pr'], maybe['suspect']['path']),
                         ('#9', 'src/osd/x.cc'))
        self.assertIsNone(known['suspect'])
        self.assertFalse(known['told'])
        json.dumps(groups)

    def test_agreeing(self):
        host = self.ready()
        status = host.agree(group=2)
        self.assertEqual((status['agreed'], status['groups']), (1, 3))
        host.agree(job='3')
        self.assertEqual(host.status()['agreed'], 2)
        self.assertTrue(host.groups()[2]['jobs'][0]['agreed'])
        host.agree(group=2, on=False)
        self.assertEqual(host.status()['agreed'], 1)
        with self.assertRaises(webreview.HostError) as e:
            host.agree(group=77)
        self.assertEqual(e.exception.code, 404)
        with self.assertRaises(webreview.HostError):
            host.agree(job='nope')

    def test_not_the_pr_is_for_a_group_a_pr_may_have_caused(self):
        host = self.ready()
        with self.assertRaises(webreview.HostError) as e:
            host.not_pr(2)
        self.assertEqual(e.exception.code, 400)
        host.not_pr(1)
        self.assertEqual(self.made[0].ticks, {'4'})
        host.not_pr(1, on=False)
        self.assertEqual(self.made[0].ticks, set())

    def test_reads_say_what_the_review_says(self):
        host = self.ready()
        self.assertEqual(host.group_text(2)['text'], 'show 2 history=False')
        self.assertEqual(host.group_text(2, history=True)['text'], 'show 2 history=True')
        # The review's own setting is as it was.
        self.assertFalse(self.made[0].history)
        files = host.files(2)
        self.assertEqual(files['job'], '1')
        self.assertEqual([f['path'] for f in files['files']],
                         ['teuthology.log', 'remote/x/log/ceph.log'])
        self.assertTrue(files['files'][0]['url'].endswith(f'/{RUN}/1/teuthology.log'))
        self.assertEqual(host.wiki(), {'text': 'h2. the wiki'})
        prs = host.prs()
        self.assertEqual(prs['prs'][0]['url'], 'https://github.com/ceph/ceph/pull/9')
        with self.assertRaises(webreview.HostError) as e:
            host.group_text(99)
        self.assertEqual(e.exception.code, 404)

    def test_show_is_said_in_the_pages_words(self):
        host = self.ready()
        self.made[0].in_background = lambda line, out: print(
            'Left out: the history. Press h (or type history) to show them.', file=out)
        self.assertEqual(host.group_text(1)['text'],
                         'Left out: the history. Tick History to show them.')

    def test_actions_run_one_at_a_time_on_the_worker(self):
        host = self.ready()
        fake = self.made[0]
        fake.gate.clear()
        host.retriage()
        host.retriage()
        wait_for(self, lambda: fake.running, 'the first retriage to begin')
        status = host.status()
        self.assertEqual((status['action']['title'], status['queued']), ('Retriage', 1))
        # Not on this thread.
        self.assertEqual(fake.running, ['retriage'])
        # A read does not wait for it.
        self.assertEqual(host.group_text(1)['text'], 'show 1 history=False')
        with self.assertRaisesRegex(webreview.HostError, 'at work'):
            host.close()
        fake.gate.set()
        wait_for(self, lambda: host.status()['finished'] == 2, 'both actions to end')
        status = host.status()
        self.assertEqual((status['action'], status['queued']), (None, 0))
        self.assertEqual(status['last']['output'], 'Triaged again\n')
        self.assertIsNone(status['last']['error'])
        self.assertEqual(len(status['history']), 2)
        self.assertEqual(fake.lines.count('retriage'), 2)
        # The review is given what agents said meanwhile, as the screen does.
        self.assertEqual(fake.caught, [0, 0])

    def test_an_action_that_fails_keeps_its_error(self):
        host = self.ready()
        self.made[0].fail = True
        host.retriage()
        wait_for(self, lambda: host.status()['finished'] == 1, 'the action to end')
        last = host.status()['last']
        self.assertEqual(last['error'], 'ValueError: the library is gone')
        self.assertIn('Triaged again', last['output'])
        self.assertIn('Traceback', last['output'])
        # The worker goes on.
        self.made[0].fail = False
        host.retriage()
        wait_for(self, lambda: host.status()['finished'] == 2, 'the next action to end')
        self.assertIsNone(host.status()['last']['error'])

    def test_an_error_the_review_says_is_the_actions(self):
        host = self.ready()
        fake = self.made[0]
        fake.in_background = lambda line, out: print('error: no such thing', file=out)
        host.retriage()
        wait_for(self, lambda: host.status()['finished'] == 1, 'the action to end')
        self.assertEqual(host.status()['last']['error'], 'error: no such thing')

    def test_stop_drops_what_waits(self):
        host = self.ready()
        fake = self.made[0]
        fake.gate.clear()
        for _ in range(3):
            host.retriage()
        wait_for(self, lambda: fake.running, 'the first retriage to begin')
        self.assertEqual(host.stop(), 2)
        self.assertEqual(fake.stopped, 1)
        fake.gate.set()
        wait_for(self, lambda: host.status()['finished'] == 1, 'the action to end')
        time.sleep(0.1)
        self.assertEqual(fake.lines.count('retriage'), 1)
        self.assertEqual(host.status()['queued'], 0)

    def test_status(self):
        host = self.ready()
        fake = self.made[0]
        fake.judge, fake.analyst = SimpleNamespace(name='gemma'), None
        fake.at_work, fake.writing = {'1': ['said']}, {'2': 'x'}
        fake.waiting_for_ai = {'3'}
        host.agree(group=2)
        status = host.status()
        self.assertEqual((status['judge'], status['analyst']), ('gemma', None))
        self.assertEqual((status['at_work'], status['writing'], status['waiting_for_ai']),
                         (['1'], ['2'], ['3']))
        self.assertEqual((status['agreed'], status['groups'], status['state']), (1, 3, 'ready'))
        json.dumps(status)

    def test_closing_forgets_the_review(self):
        host = self.ready()
        host.close()
        self.assertEqual((host.state, host.review), ('closed', None))
        with self.assertRaises(webreview.HostError):
            host.groups()
        host.open()
        wait_for(self, lambda: host.state == 'ready', 'the review to open again')
        self.assertEqual(len(self.made), 2)


class Served(Hosting):
    """serve's handler, on a real server on a port of its own."""

    def setUp(self):
        super().setUp()
        self.runs = os.path.join(self.cache, 'runs')
        os.makedirs(os.path.join(self.runs, RUN))
        self.top = os.path.join(self.cache, 'serve')
        os.makedirs(self.top)
        self.site = serve.Site([], self.top, self.runs, [], review_args=self.args)
        self.site.review_build = fake_build(self.made)
        self.site.review_agents = no_agents
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), serve.handler(self.site, TOKEN))
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.site.close_reviews)

    def ask(self, method, path, body=None, token=True):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        headers = {'Host': f'127.0.0.1:{self.port}'}
        if token:
            headers['X-QA-Token'] = TOKEN
        data = json.dumps(body).encode() if body is not None else None
        if data is not None:
            headers['Content-Type'] = 'application/json'
        c.request(method, path, data, headers)
        r = c.getresponse()
        text = r.read().decode()
        c.close()
        return r.status, text

    def get(self, path):
        status, text = self.ask('GET', path)
        return status, (json.loads(text) if status == 200 and text[:1] in '[{' else text)

    def post(self, path, body=None):
        status, text = self.ask('POST', path, body)
        return status, (json.loads(text) if status == 200 else text)

    def open_review(self):
        self.assertEqual(self.post(f'/api/review/{RUN}/open')[0], 200)
        wait_for(self, lambda: self.get(f'/api/review/{RUN}/status')[1]['state'] == 'ready',
                 'the review to open')


class TestRoutes(Served):
    def test_the_page_loads_nothing(self):
        status, page = self.get(f'/review/{RUN}')
        self.assertEqual(status, 200)
        self.assertIn('id="panel"', page)
        self.assertIn(f'var RUN = "{RUN}";', page)
        self.assertIn('var JUDGE_ON_OPEN = true;', page)
        self.assertIn(f'<meta name="qa-token" content="{TOKEN}">', page)
        status, state = self.get(f'/api/review/{RUN}/status')
        self.assertEqual((status, state['state']), (200, 'closed'))
        self.assertEqual(self.made, [])
        self.assertEqual(self.site.reviews, {})
        self.assertEqual(self.get(f'/review/{RUN}')[0], 200)
        self.assertEqual(self.made, [])

    def test_a_groups_jobs_can_be_shown_with_a_click(self):
        # Jonathan Bailey: the web review agreed only to whole groups, as far as he could
        # see: its jobs, each with its own tick, showed only with the + key. Each row's
        # jobs pill is a button that shows and hides them.
        status, page = self.get(f'/review/{RUN}')
        self.assertEqual(status, 200)
        self.assertIn('class="jobs" data-unfold="', page)
        self.assertIn("var unfold = t.closest('[data-unfold]');", page)
        self.assertIn('data-job="', page)
        self.assertIn('or the jobs button on its row', page)

    def test_the_page_can_be_asked_for_by_a_quoted_name(self):
        import urllib.parse
        self.assertEqual(self.get('/review/' + urllib.parse.quote(RUN, safe=''))[0], 200)

    def test_the_apis_need_the_review_open(self):
        for path in ('groups', 'group/1', 'files/1', 'wiki', 'prs'):
            status, said = self.get(f'/api/review/{RUN}/{path}')
            self.assertEqual(status, 409, path)
            self.assertIn('not open', said)
        for path in ('agree', 'notpr', 'retriage', 'stop'):
            self.assertEqual(self.post(f'/api/review/{RUN}/{path}', {'group': 1})[0], 409, path)
        self.assertEqual(self.made, [])

    def test_a_post_needs_the_token(self):
        for path in ('open', 'close', 'agree', 'notpr', 'retriage', 'stop'):
            status, _ = self.ask('POST', f'/api/review/{RUN}/{path}', {'group': 1}, token=False)
            self.assertEqual(status, 403, path)
        status, _ = self.ask('POST', f'/api/review/{RUN}/open', token=False)
        self.assertEqual((status, self.site.reviews, self.made), (403, {}, []))
        # Nor does a read of the API (a page of another site could make serve read a log
        # of a GB, or run a regex that never ends); the page itself does not need one.
        for path in ('status', 'groups', 'walk/1', 'lines?doc=1', 'find?doc=1&pattern=a'):
            self.assertEqual(self.ask('GET', f'/api/review/{RUN}/{path}', token=False)[0],
                             403, path)
        self.assertEqual(self.ask('GET', f'/review/{RUN}', token=False)[0], 200)
        # What changes is not a GET: asking for it that way does nothing.
        for path in ('open', 'close', 'agree', 'notpr', 'retriage', 'stop'):
            self.assertIn(self.get(f'/api/review/{RUN}/{path}')[0], (404, 409), path)
        self.assertEqual((self.made, self.site.reviews), ([], {}))

    def test_unknown_runs_and_groups(self):
        self.assertEqual(self.ask('GET', '/review/..%2Fetc')[0], 404)
        for method, path in (('GET', '/review/nope'), ('GET', '/api/review/nope/status'),
                             ('GET', '/api/review/nope/groups'),
                             ('POST', '/api/review/nope/open'), ('POST', '/api/review/nope/close'),
                             ('POST', '/api/review/nope/agree'), ('GET', '/review/.hidden')):
            status, said = self.ask(method, path, {} if method == 'POST' else None)
            self.assertEqual(status, 404, path)
            self.assertIn('No such run', said)
        self.assertEqual(self.site.reviews, {})
        self.open_review()
        self.assertEqual(self.get(f'/api/review/{RUN}/group/77')[0], 404)
        self.assertEqual(self.get(f'/api/review/{RUN}/files/77')[0], 404)
        status, said = self.ask('POST', f'/api/review/{RUN}/agree', {'group': 77, 'on': True})
        self.assertEqual((status, 'No group 77' in said), (404, True))
        self.assertEqual(self.ask('POST', f'/api/review/{RUN}/agree', {'job': 'x'})[0], 404)
        self.assertEqual(self.ask('POST', f'/api/review/{RUN}/nothing', {})[0], 404)
        self.assertEqual(self.ask('GET', f'/api/review/{RUN}/nothing')[0], 404)

    def test_bad_agree_bodies(self):
        self.open_review()
        for body in ({}, {'group': 'x'}, {'group': 1, 'job': '1'}, {'group': 1, 'on': 'yes'},
                     [1], {'job': '1', 'group': None, 'on': 3}):
            status, _ = self.ask('POST', f'/api/review/{RUN}/agree', body)
            self.assertEqual(status, 400, body)
        self.assertEqual(self.made[0].ticks, set())

    def test_reviewing_a_run(self):
        self.open_review()
        status, groups = self.get(f'/api/review/{RUN}/groups')
        self.assertEqual((status, [g['number'] for g in groups]), (200, [1, 2, 3]))
        status, state = self.post(f'/api/review/{RUN}/agree', {'group': 2, 'on': True})
        self.assertEqual((status, state['agreed'], state['groups']), (200, 1, 3))
        self.assertEqual(self.post(f'/api/review/{RUN}/agree', {'job': '3'})[1]['agreed'], 2)
        self.assertEqual(self.post(f'/api/review/{RUN}/notpr', {'group': 1})[0], 200)
        self.assertEqual(self.ask('POST', f'/api/review/{RUN}/notpr', {'group': 2})[0], 400)
        self.assertEqual(self.made[0].ticks, {'1', '2', '3', '4'})
        status, shown = self.get(f'/api/review/{RUN}/group/2?history=1')
        self.assertEqual((status, shown['text']), (200, 'show 2 history=True'))
        self.assertEqual(self.get(f'/api/review/{RUN}/group/2')[1]['text'],
                         'show 2 history=False')
        self.assertEqual(self.get(f'/api/review/{RUN}/files/2')[1]['job'], '1')
        self.assertEqual(self.get(f'/api/review/{RUN}/wiki')[1]['text'], 'h2. the wiki')
        self.assertEqual(self.get(f'/api/review/{RUN}/prs')[1]['prs'][0]['number'], '9')
        status, state = self.post(f'/api/review/{RUN}/retriage')
        self.assertEqual(status, 200)
        wait_for(self, lambda: self.get(f'/api/review/{RUN}/status')[1]['finished'] == 1,
                 'the retriage to end')
        self.assertEqual(self.get(f'/api/review/{RUN}/status')[1]['last']['title'], 'Retriage')
        self.assertEqual(self.post(f'/api/review/{RUN}/stop')[0], 200)

    def test_deep_is_the_reviews_retriage_while_it_is_open(self):
        # Not the triage itself, which would run qa_triage.
        task = SimpleNamespace(number=1, arg=RUN, run=RUN)
        self.site.tasks[1] = task
        self.deepened = []
        self.site.task_of_run = lambda run: SimpleNamespace(number=2, arg=run, run=run)
        self.site.deep = lambda task, again=False: self.deepened.append(task.run) or task
        self.site.describe = lambda task: {'run': task.run}
        self.assertEqual(self.post(f'/deep?run={RUN}')[0], 200)
        self.assertEqual(self.deepened, [RUN])
        self.open_review()
        status, said = self.ask('POST', f'/deep?run={RUN}')
        self.assertEqual((status, said), (409, 'This run is open for review: use Retriage '
                                               'there.'))
        self.assertEqual(self.ask('POST', '/deep/1')[0], 409)
        self.assertEqual(self.deepened, [RUN])
        # Another run's is not stopped.
        self.assertEqual(self.post('/deep?run=other-run')[0], 200)
        self.assertEqual(self.post(f'/api/review/{RUN}/close')[1]['state'], 'closed')
        self.assertEqual(self.post(f'/deep?run={RUN}')[0], 200)
        self.assertEqual(self.post('/deep/1')[0], 200)
        self.assertEqual(self.deepened, [RUN, 'other-run', RUN, RUN])

    def test_closing(self):
        self.open_review()
        status, state = self.post(f'/api/review/{RUN}/close')
        self.assertEqual((status, state['state']), (200, 'closed'))
        self.assertEqual(self.site.reviews, {})
        lock = review.hold(os.path.join(self.runs, RUN))
        self.assertIsNotNone(lock)
        lock.close()

    def test_a_busy_review_is_not_closed(self):
        self.open_review()
        fake = self.made[0]
        fake.gate.clear()
        self.post(f'/api/review/{RUN}/retriage')
        wait_for(self, lambda: fake.running, 'the retriage to begin')
        status, said = self.ask('POST', f'/api/review/{RUN}/close', {})
        self.assertEqual(status, 409)
        self.assertIn('at work', said)
        self.assertIn(RUN, self.site.reviews)
        fake.gate.set()

    def test_a_run_open_elsewhere_shows_who_has_it(self):
        lock = review.hold(os.path.join(self.runs, RUN), 'terminal')
        self.addCleanup(lock.close)
        status, state = self.post(f'/api/review/{RUN}/open')
        self.assertEqual((status, state['state']), (200, 'elsewhere'))
        self.assertIn('in a terminal', state['elsewhere'])
        self.assertEqual(self.made, [])

    def test_the_closed_status_says_which_agents_the_settings_give(self):
        self.site.review_agents = lambda args: (SimpleNamespace(name='gemma'), None)
        state = self.get(f'/api/review/{RUN}/status')[1]
        self.assertEqual((state['state'], state['judge'], state['analyst']),
                         ('closed', 'gemma', None))


class TestRead(Served):
    """GET read?line=: what a command of the review that only looks says, for a tool that
    reads a review the way the terminal does (a chat plugin)."""

    def read(self, line):
        import urllib.parse
        return self.get(f'/api/review/{RUN}/read?line=' + urllib.parse.quote(line))

    def test_a_command_that_looks_says_its_text(self):
        self.open_review()
        for line in ('show 2', 'files 1', 'prs', 'show 3 --x'):
            status, said = self.read(line)
            self.assertEqual(status, 200, line)
            self.assertEqual(said['line'], line)
        self.assertEqual(self.read('show 2')[1]['text'], 'show 2 history=False')
        self.assertIn('teuthology.log  12', self.read('files 1')[1]['text'])
        self.assertEqual(self.read('prs')[1]['text'], '#9 a PR')
        status, said = self.read('help')
        self.assertEqual(status, 200)
        self.assertIn('show N', said['text'])
        self.assertNotIn('post', said['text'].split('\n')[0])
        # Help is said here: it is not a line given to the review.
        self.assertNotIn('help', self.made[0].lines)

    def test_a_command_that_does_more_is_refused_and_not_run(self):
        self.open_review()
        for line in ('agree 1', 'judge 1', 'post 1', 'push', 'history', 'retriage',
                     'show 1\nagree 1', 'learn 1', 'doubt 1', 'approve all', 'wiki', '',
                     '   ', 'show "1', "grep 1 'x", 'file"s" 1 product', "'show' 1",
                     '!show 1', '?'):
            status, said = self.read(line)
            self.assertEqual(status, 400, repr(line))
            self.assertIn('show', said)
        self.assertEqual(self.get(f'/api/review/{RUN}/read')[0], 400)
        self.assertEqual(self.made[0].lines, [])

    def test_it_needs_the_review_open_and_the_token(self):
        self.assertEqual(self.read('show 1')[0], 409)
        self.open_review()
        status, _ = self.ask('GET', f'/api/review/{RUN}/read?line=show+1', token=False)
        self.assertEqual(status, 403)
        self.assertEqual(self.made[0].lines, [])



class TestThePageEscapes(unittest.TestCase):
    """What the page shows comes from the jobs' logs, which the code under test writes:
    its esc() must make it safe in an attribute's quotes as well as in an element."""

    def test_esc_escapes_quotes(self):
        import re
        import shutil as which
        import subprocess
        node = which.which('node')
        if not node:
            self.skipTest('no node to run the page\'s script')
        found = re.search(r'  function esc\(t\) \{.*?\n  \}', webreview.SCRIPT, re.S)
        self.assertIsNotNone(found)
        probe = found.group(0) + '\nprocess.stdout.write(esc(\'x" onmouseover="a\\\'<b>&\'));'
        out = subprocess.run([node, '-e', probe], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.stdout, 'x&quot; onmouseover=&quot;a&#39;&lt;b&gt;&amp;')


if __name__ == '__main__':
    unittest.main()
