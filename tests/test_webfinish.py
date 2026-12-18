"""The Finish panel of the review in the browser (webreview.py, serve.py): the steps of the
terminal's W, their drafts, and what posts. Offline: the review's drafts, posts, sightings,
approvals and keys are fakes, and nothing reaches the tracker or GitHub."""

import json
import os
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

import test_webreview as base  # noqa: E402
from fakes import RUN  # noqa: E402

from qa_triage import review, webreview  # noqa: E402

SHA1, SHA2 = 'a' * 40, 'b' * 40
LONG = 'x' * 60001


class FinReview(base.FakeReview):
    """A review that has what the host asks of it to finish: the ways and the drafts (the
    review's own ways, over the fake's groups), posts that record what they were given and
    the thread they ran on, and the run's QA tracker, sightings, approvals and kept changes.
    Groups: 1 is job 4 (new, a PR may have caused it), 2 jobs 1 and 2 (a known issue), 3 job 3
    (new)."""

    ways = review.Review.ways
    raising = staticmethod(review.Review.raising)
    tracker_issue = review.Review.tracker_issue

    def __init__(self):
        super().__init__()
        self.args = SimpleNamespace(cache='/nowhere', library=None, settings={})
        self.blamed, self.key, self.qa = {}, 'a-key', '1234'
        self.posts, self.drafts, self.out, self.error = [], [], None, None
        self.seen, self.resolved, self.posted = [], set(), {}
        self.prs_done, self.held, self.commits = {}, [], []
        self.rows = [('9', 'its QA tracker lists it', True), ('8', 'merged elsewhere', False)]

    def blamed_pr(self, r):
        return self.blamed.get(r.job.id)

    def worked(self):
        """The command lines that were done, but those that only read."""
        return [line for line in self.lines if line != 'wiki']

    def tracker_key(self):
        return self.key

    def tracker_project(self):
        return 'rados'

    def wiki_link(self):
        if not self.qa:
            raise ValueError('no QA tracker is known for this run')
        return f'https://tracker.ceph.com/projects/rados/wiki/MAIN#{self.qa}'

    def wiki_page_name(self):
        return 'MAIN'

    def posted_for_run(self):
        return self.posted

    def approved(self):
        return self.prs_done

    def approval(self):
        return f'Rados approved: {self.wiki_link()}', self.rows

    def qa_approval(self):
        return self.qa, (5, 'Alice'), f'Rados approved: {self.wiki_link()}', ['7']

    def waiting(self):
        return self.held

    def unpushed(self):
        return self.commits

    def unpushed_lines(self, commit):
        return [f'{commit["commit"][:8]}  job {commit["job"]}: {commit["subject"]}',
                f'of {RUN}', '', 'It changes nodes/x.py']

    def sightings(self, news=False):
        return [f for f in self.seen if not news or f[0] not in self.resolved]

    def draft(self, rs, way, number=None):
        self.drafts.append((rs[0].job.id, way, number))
        if way == 'issue':
            return 'The subject <b>', 'The <i>description</i>\n'
        return None, f'A comment for {way} {number}'

    def post(self, rs, way, number=None, text=None, subject=None, kind='product'):
        self.posts.append({'jobs': [r.job.id for r in rs], 'way': way, 'number': number,
                           'text': text, 'subject': subject, 'kind': kind,
                           'thread': threading.get_ident()})
        if self.error:
            raise ValueError(self.error)
        print(f'Posted {way} {number}', file=self.out)

    def new_issue(self, rs, subject=None, description=None):
        self.opens = getattr(self, 'opens', [])
        self.opens.append({'jobs': [r.job.id for r in rs], 'subject': subject,
                           'description': description})
        link = None if self.nolink else f'https://tracker.ceph.com/new?s={subject}'
        return {'subject': subject, 'description': description, 'link': link,
                'shown': description[:5], 'cut': self.cut, 'project': 'rados'}

    def mark_opened(self, rs):
        self.opened = getattr(self, 'opened', []) + [[r.job.id for r in rs]]

    def record_how(self, rs):
        return ['keep a record with track']

    nolink = cut = False
    _keeping = threading.Lock()

    def qa_tracker(self):
        return self.qa or None

    def onecmd(self, line):
        """A command a call of the host's does (a post checked against what was shown)."""
        self.in_background(line, self.out)

    def calling(self, do, out):
        self.out = out
        try:
            do()
        except ValueError as e:
            print(f'error: {e}', file=out)

    def in_background(self, line, out):
        super().in_background(line, out)
        if line.split(' ')[0] in ('sightings', 'approvals', 'qa', 'push'):
            print(f'did {line}', file=out)


def build_with(made):
    def build(args, problems, judge, analyst):
        fake = FinReview()
        made.append(fake)
        return fake, lambda say: say('Loading the run')
    return build


def commit(sha, job='7', subject='a lesson'):
    return {'sha': sha, 'commit': sha[:8], 'job': job, 'run': RUN, 'subject': subject}


class Finishing(base.Hosting):
    """A host over a FinReview, with GitHub as set by self.github."""

    def setUp(self):
        super().setUp()
        self.github = True
        patch = mock.patch.object(webreview, 'github_ready', lambda: self.github)
        patch.start()
        self.addCleanup(patch.stop)

    def host(self, **kw):
        host = webreview.ReviewHost(RUN, self.args, [], build_with(self.made), base.no_agents)
        self.addCleanup(host.shutdown)
        return host

    def opened(self):
        host = self.ready()
        return host, self.made[-1]

    def done(self, host, n=1):
        base.wait_for(self, lambda: host.status()['finished'] >= n, 'the action to finish')


def keys(host):
    return [s['key'] for s in host.finish()]


class TestTheSteps(Finishing):
    def test_a_run_with_new_failures_and_a_qa_tracker(self):
        host, fake = self.opened()
        steps = host.finish()
        self.assertEqual([s['key'] for s in steps],
                         ['look', 'tracker', 'wiki', 'approvals', 'qa'])
        json.dumps(steps)
        look, tracker = steps[0], steps[1]
        self.assertEqual([g['number'] for g in look['groups']], [1, 3])
        self.assertEqual(look['title'], '2 groups still to look into')
        self.assertTrue(look['body'][0].startswith('1: '))
        self.assertEqual([g['number'] for g in tracker['groups']], [1, 3])
        self.assertEqual(tracker['title'], '2 new failures: a tracker issue for each')
        ways = tracker['groups'][1]['ways']
        self.assertEqual(sorted(w['way'] for w in ways), ['issue', 'pr', 'tracker'])
        issue = next(w for w in ways if w['way'] == 'issue')
        self.assertEqual((issue['recommended'], issue['posted'], issue['can_post']),
                         (True, None, True))
        self.assertEqual(fake.posts, [])

    def test_a_pr_that_caused_a_failure_has_its_own_step(self):
        host, fake = self.opened()
        fake.blamed = {'3': '9'}
        steps = {s['key']: s for s in host.finish()}
        self.assertEqual([g['number'] for g in steps['github']['groups']], [3])
        way = steps['github']['groups'][0]['ways'][0]
        self.assertEqual((way['way'], way['number'], way['recommended']), ('pr', '9', True))
        self.assertEqual(steps['github']['title'],
                         '1 failure a PR under test caused: a comment on each PR, for its '
                         'developer')
        # It is not still to look into, and not a new failure.
        self.assertEqual([g['number'] for g in steps['look']['groups']], [1])
        self.assertEqual([g['number'] for g in steps['tracker']['groups']], [1])
        # Once the comment is posted, it drops out.
        fake.state.answers = {'3': [{'kind': 'posted', 'summary': 'pr 9', 'when': 'then'}]}
        self.assertNotIn('github', keys(host))

    def test_what_was_posted_drops_out(self):
        host, fake = self.opened()
        fake.state.answers = {'3': [{'kind': 'filed', 'summary': 'issue None', 'when': 'then'}]}
        tracker = next(s for s in host.finish() if s['key'] == 'tracker')
        self.assertEqual([g['number'] for g in tracker['groups']], [1])
        fake.state.answers['4'] = [{'kind': 'filed', 'summary': 'issue None', 'when': 'then'}]
        fake.results = fake.results[:2]
        fake.prs_done = {'9': ('url', 'then')}
        fake.posted = {'qa': ('url', 'then')}
        self.assertEqual(keys(host), ['wiki'])

    def test_nothing_to_do_has_no_steps(self):
        host, fake = self.opened()
        fake.results, fake.qa = [base.result('1', base.PROBLEM)], None
        self.assertEqual(host.finish(), [])

    def test_a_run_with_no_qa_tracker_has_no_wiki_approvals_or_qa(self):
        host, fake = self.opened()
        fake.qa = None
        self.assertEqual(keys(host), ['look', 'tracker'])

    def test_the_known_issues_seen_again(self):
        host, fake = self.opened()
        rs = fake.numbered_group(2)
        text = '/a/run/1\n/a/run/2'
        fake.seen = [('100', [2], [rs], text, None), ('200', [3], [[]], '/a/run/3', None),
                     ('300', [3], [[]], '/a/run/4', 'before')]
        fake.resolved = {'200'}
        step = next(s for s in host.finish() if s['key'] == 'sightings')
        self.assertEqual([i['issue'] for i in step['items']], ['100'])
        self.assertEqual((step['items'][0]['text'], step['items'][0]['jobs']), (text, 2))
        self.assertEqual(step['items'][0]['groups'], [2])
        self.assertEqual(step['body'], ['#100: 2 jobs'])
        self.assertEqual([x['issue'] for x in step['left_out']], ['200'])
        self.assertEqual(step['already'], 1)
        self.assertTrue(step['can_post'])
        self.assertEqual(keys(host).index('sightings'), 2)

    def test_what_waits_and_what_is_not_pushed(self):
        host, fake = self.opened()
        fake.held = [('/secret/path.json', {'job': f'{RUN}/1', 'summary': 'a change'})]
        fake.commits = [commit(SHA1), dict(commit(SHA2), alone='It settles its job only')]
        steps = {s['key']: s for s in host.finish()}
        self.assertEqual(keys(host)[:4], ['look', 'waiting', 'unpushed', 'tracker'])
        self.assertEqual(steps['waiting']['body'], ['a change'])
        self.assertEqual(steps['waiting']['count'], 1)
        unpushed = steps['unpushed']
        self.assertEqual([c['lines'][0] for c in unpushed['commits']],
                         ['aaaaaaaa  job 7: a lesson', 'bbbbbbbb  job 7: a lesson'])
        self.assertIn('One of them settles its job only', ' '.join(unpushed['body']))
        # The ids are opaque: no path, no whole sha.
        said = json.dumps(steps)
        self.assertNotIn('/secret', said)
        self.assertNotIn(SHA1, said)

    def test_what_each_step_that_posts_says(self):
        host, fake = self.opened()
        fake.prs_done = {'9': ('url', 'last week')}
        steps = {s['key']: s for s in host.finish()}
        wiki = steps['wiki']
        self.assertEqual(wiki['page'], 'MAIN')
        self.assertEqual(wiki['url'], 'https://tracker.ceph.com/projects/rados/wiki/MAIN')
        self.assertEqual(wiki['section'], 'h2. the wiki')
        self.assertIn('Paste it at https://tracker.ceph.com/projects/rados/wiki/MAIN',
                      wiki['body'][0])
        self.assertNotIn('approvals', steps)
        fake.prs_done = {}
        approvals = next(s for s in host.finish() if s['key'] == 'approvals')
        self.assertEqual(approvals['todo'], ['9'])
        self.assertEqual([(r['number'], r['ok'], r['posted']) for r in approvals['rows']],
                         [('9', True, None), ('8', False, None)])
        self.assertIn('Paste the wiki section in first.', approvals['body'])
        qa = steps['qa']
        self.assertEqual((qa['issue'], qa['assigned'], qa['status'], qa['caused']),
                         ('1234', 'Alice', 'QA Approved', ['7']))
        self.assertEqual(qa['url'], 'https://tracker.ceph.com/issues/1234')
        self.assertTrue(qa['comment'].startswith('Rados approved: '))

    def test_a_posted_approval_of_the_run_drops_its_step(self):
        host, fake = self.opened()
        fake.posted = {'qa': ('url', 'then')}
        self.assertNotIn('qa', keys(host))
        self.assertIn('wiki', keys(host))

    def test_what_can_be_posted_depends_on_the_keys(self):
        host, fake = self.opened()
        rs = fake.numbered_group(2)
        fake.seen = [('100', [2], [rs], '/a/run/1', None)]
        fake.blamed = {'3': '9'}
        steps = {s['key']: s for s in host.finish()}
        self.assertTrue(all(w['can_post'] for g in steps['tracker']['groups']
                            for w in g['ways']))
        for key in ('sightings', 'approvals', 'qa'):
            self.assertTrue(steps[key]['can_post'], key)
        fake.key, self.github = None, False
        steps = {s['key']: s for s in host.finish()}
        by = {(g['number'], w['way']): w['can_post'] for k in ('tracker', 'github')
              for g in steps[k]['groups'] for w in g['ways']}
        # A new issue needs no key: its form is opened for a person to create it in.
        self.assertEqual(by[(1, 'issue')], True)
        self.assertEqual(by[(3, 'pr')], False)
        for key in ('sightings', 'approvals', 'qa'):
            self.assertFalse(steps[key]['can_post'], key)
        # Each way needs its own key: a tracker key alone does not post to GitHub.
        fake.key = 'k'
        steps = {s['key']: s for s in host.finish()}
        self.assertTrue(steps['qa']['can_post'])
        self.assertFalse(steps['approvals']['can_post'])


class TestTheDrafts(Finishing):
    def test_a_draft_is_whole_and_says_where_it_goes(self):
        host, fake = self.opened()
        d = host.draft(1, 'issue')
        self.assertEqual((d['subject'], d['text']),
                         ('The subject <b>', 'The <i>description</i>\n'))
        self.assertEqual(d['where'], 'a new issue on the tracker, in rados')
        self.assertEqual(d['url'], 'https://tracker.ceph.com/projects/rados/issues/new')
        self.assertEqual((d['n'], d['can_post']), (None, True))
        d = host.draft(1, 'pr', '9')
        self.assertEqual((d['subject'], d['text'], d['where'], d['url']),
                         (None, 'A comment for pr 9', 'PR #9, on GitHub',
                          'https://github.com/ceph/ceph/pull/9'))
        d = host.draft(1, 'tracker', '#77')
        self.assertEqual((d['where'], d['url'], d['n']),
                         ('tracker issue 77', 'https://tracker.ceph.com/issues/77', '77'))
        d = host.draft(2, 'jobs')
        self.assertEqual((d['n'], d['text']), ('100', 'A comment for jobs 100'))
        self.assertEqual(fake.posts, [])

    def test_a_way_that_needs_a_number_gives_the_choices(self):
        host, _ = self.opened()
        d = host.draft(1, 'pr')
        self.assertEqual((d['need'], d['choices']), ('pr', [
            {'number': '9', 'how': 'its QA tracker lists it',
             'url': 'https://github.com/ceph/ceph/pull/9'}]))
        self.assertEqual(host.draft(1, 'tracker')['need'], 'issue')
        self.assertNotIn('text', host.draft(1, 'tracker'))

    def test_a_draft_that_is_not_right_is_refused(self):
        host, fake = self.opened()
        for args, code in (((99, 'issue'), 404), ((2, 'issue'), 400), ((1, 'nonsense'), 400),
                           ((1, 'pr', 'x'), 400), ((1, 'pr', '8'), 400),
                           ((1, 'pr', '1' * 11), 400), ((2, 'tracker', '5'), 400),
                           ((2, 'jobs', '5'), 400)):
            with self.assertRaises(webreview.HostError, msg=args) as e:
                host.draft(*args)
            self.assertEqual(e.exception.code, code, args)
        self.assertEqual(fake.posts, [])

    def test_a_draft_the_review_cannot_make_is_a_409(self):
        host, fake = self.opened()
        fake.draft = mock.Mock(side_effect=ValueError('the ways are x'))
        with self.assertRaisesRegex(webreview.HostError, 'the ways are x') as e:
            host.draft(1, 'issue')
        self.assertEqual(e.exception.code, 409)


class TestPosting(Finishing):
    def post(self, host, **more):
        said = dict(number=1, way='issue', n=None, subject='A subject', text='The text',
                    kind='infra')
        said.update(more)
        return host.post(said['number'], said['way'], said['n'], said['subject'], said['text'],
                         said['kind'])

    def test_the_text_posted_is_the_text_given_and_it_is_posted_on_the_worker(self):
        host, fake = self.opened()
        text = '\n  an edited text \n<b>&amp;</b>\n\n'
        self.post(host, way='pr', n='9', subject=None, kind=None, text=text)
        self.done(host)
        found = fake.posts[0]
        self.assertEqual((found['jobs'], found['way'], found['number'], found['text']),
                         (['4'], 'pr', '9', text))
        self.assertNotEqual(found['thread'], threading.get_ident())
        last = host.status()['last']
        self.assertEqual(last['title'], 'Posting it to PR #9, on GitHub')
        self.assertIn('Posted pr 9', last['output'])
        self.assertIsNone(last['error'])
        self.assertEqual(fake.drafts, [])

    def test_a_new_issue_is_not_posted_it_answers_with_the_link_to_open(self):
        host, fake = self.opened()
        text = '\n  an edited text \n<b>&amp;</b>\n\n'
        found = self.post(host, subject='  My subject ', text=text)
        self.assertEqual(fake.posts, [])
        self.assertEqual((found['open'], found['copy'], found['cut'], found['how']),
                         ('https://tracker.ceph.com/new?s=My subject', None, False,
                          ['keep a record with track']))
        self.assertEqual(fake.opens, [{'jobs': ['4'], 'subject': 'My subject',
                                       'description': text}])
        self.assertEqual(fake.opened, [['4']])
        self.assertEqual(host.status()['queued'], 0)
        # Cut for the link: the whole description is for the clipboard.
        fake.cut = True
        found = self.post(host, text='the whole')
        self.assertEqual((found['cut'], found['copy']), (True, 'the whole'))
        # A tracker that cannot make a link: the text to copy, and nothing marked opened.
        fake.nolink, fake.cut = True, False
        found = self.post(host, subject='S', text='T')
        self.assertEqual((found['open'], found['copy']), (None, 'S\n\nT'))
        self.assertEqual(len(fake.opened), 2)
        # It needs no key.
        fake.key, fake.nolink = None, False
        self.assertIsNone(self.post(host)['copy'])

    def test_a_comment_on_a_pr_or_an_issue(self):
        host, fake = self.opened()
        self.post(host, way='pr', n='#9', subject=None, kind=None, text='for the PR')
        self.done(host)
        self.post(host, way='tracker', n=77, subject=None, kind=None, text='for 77')
        self.done(host, 2)
        self.post(host, number=2, way='jobs', n=None, subject=None, kind=None, text='/a/x')
        self.done(host, 3)
        self.assertEqual([(p['way'], p['number'], p['text'], p['subject'], p['kind'])
                          for p in fake.posts],
                         [('pr', '9', 'for the PR', None, 'product'),
                          ('tracker', '77', 'for 77', None, 'product'),
                          ('jobs', '100', '/a/x', None, 'product')])
        self.assertEqual(host.status()['history'][1]['title'], 'Posting it to tracker issue 77')

    def test_what_is_not_right_posts_nothing(self):
        host, fake = self.opened()
        for more, code in (({'number': 99}, 404), ({'way': 'nonsense'}, 400),
                           ({'number': 2}, 400),
                           ({'subject': ''}, 400), ({'subject': '  '}, 400),
                           ({'subject': None}, 400), ({'subject': 'x' * 5000}, 400),
                           ({'text': ''}, 400), ({'text': ' \n'}, 400), ({'text': None}, 400),
                           ({'text': LONG}, 400),
                           ({'way': 'pr', 'n': 'x'}, 400), ({'way': 'pr', 'n': ''}, 400),
                           ({'way': 'pr', 'n': '8'}, 400), ({'way': 'tracker', 'n': ''}, 400),
                           ({'way': 'tracker', 'n': '1 2'}, 400)):
            with self.assertRaises(webreview.HostError, msg=more) as e:
                self.post(host, **more)
            self.assertEqual(e.exception.code, code, more)
        self.assertEqual((host.status()['queued'], host.status()['finished']), (0, 0))
        self.assertEqual(fake.posts, [])

    def test_the_limit_of_the_text_is_exact(self):
        host, fake = self.opened()
        self.post(host, way='pr', n='9', subject=None, text='x' * 60000)
        self.done(host)
        self.assertEqual(len(fake.posts[0]['text']), 60000)

    def test_a_post_needs_its_key(self):
        host, fake = self.opened()
        fake.key = None
        with self.assertRaisesRegex(webreview.HostError, 'API key') as e:
            self.post(host, way='tracker', n='77', subject=None)
        self.assertEqual(e.exception.code, 409)
        self.github = False
        with self.assertRaisesRegex(webreview.HostError, 'gh signed in'):
            self.post(host, way='pr', n='9', subject=None)
        # A comment on a PR does not need the tracker's key.
        self.github = True
        self.post(host, way='pr', n='9', subject=None)
        self.done(host)
        self.assertEqual(len(fake.posts), 1)

    def test_a_new_issue_link_is_given_while_the_review_is_at_work(self):
        host, fake = self.opened()
        fake.gate.clear()
        host.retriage()
        base.wait_for(self, lambda: fake.running, 'the retriage to begin')
        # Nothing is made, and no record changes the results: the link is given at once.
        self.assertTrue(self.post(host)['open'])
        # A comment is not a change of the results: it waits its turn.
        self.post(host, way='pr', n='9', subject=None, kind=None)
        self.assertEqual(host.status()['queued'], 1)
        with self.assertRaisesRegex(webreview.HostError, 'being posted already'):
            self.post(host, way='pr', n='9', subject=None, kind=None)
        fake.gate.set()
        self.done(host, 2)
        self.assertEqual(len(fake.posts), 1)

    def test_what_the_post_says_of_an_error_is_the_actions_error(self):
        host, fake = self.opened()
        fake.error = 'GitHub did not take it: no'
        self.post(host, way='pr', n='9', subject=None, kind=None)
        self.done(host)
        last = host.status()['last']
        self.assertEqual(last['error'], 'error: GitHub did not take it: no')

    def test_the_group_is_found_again_when_its_turn_comes(self):
        host, fake = self.opened()
        fake.gate.clear()
        host.retriage()
        base.wait_for(self, lambda: fake.running, 'the retriage to begin')
        self.post(host, number=3, way='pr', n='9', subject=None, kind=None)
        # The retriage renumbers: job 3's group is now the second.
        fake.results = [r for r in fake.results if r.job.id != '4']
        fake.gate.set()
        self.done(host, 2)
        self.assertEqual(fake.posts[0]['jobs'], ['3'])
        # A group that is gone is an error, and nothing is posted.
        fake.gate.clear()
        fake.running.clear()
        host.retriage()
        base.wait_for(self, lambda: fake.running, 'the second retriage to begin')
        self.post(host, number=2, way='pr', n='9', subject=None, kind=None, text='again')
        fake.results = [r for r in fake.results if r.job.id != '3']
        fake.gate.set()
        self.done(host, 4)
        self.assertEqual(len(fake.posts), 1)
        self.assertIn('not in the review any more', host.status()['last']['error'])

    def test_a_host_not_open_posts_nothing(self):
        host = self.host()
        with self.assertRaises(webreview.HostError):
            self.post(host)
        with self.assertRaises(webreview.HostError):
            host.finish()


class TestTheOtherPosts(Finishing):
    def test_sightings_are_posted_by_the_review_and_only_if_there_are_any(self):
        host, fake = self.opened()
        with self.assertRaisesRegex(webreview.HostError, 'already has its comment') as e:
            host.sightings_post()
        self.assertEqual(e.exception.code, 409)
        fake.seen = [('100', [2], [fake.numbered_group(2)], '/a/run/1', None)]
        fake.key = None
        with self.assertRaisesRegex(webreview.HostError, 'API key'):
            host.sightings_post()
        fake.key = 'k'
        fake.gate.clear()
        host.retriage()
        base.wait_for(self, lambda: fake.running, 'the retriage to begin')
        host.sightings_post()
        with self.assertRaisesRegex(webreview.HostError, 'being posted'):
            host.sightings_post()
        fake.gate.set()
        self.done(host, 2)
        self.assertEqual(fake.worked(), ['retriage', 'sightings post'])
        self.assertEqual(host.status()['history'][1]['title'],
                         'Commenting on 1 tracker issue')

    def test_approvals(self):
        host, fake = self.opened()
        self.github = False
        with self.assertRaisesRegex(webreview.HostError, 'gh signed in') as e:
            host.approvals_post()
        self.assertEqual(e.exception.code, 409)
        self.github = True
        host.approvals_post()
        self.done(host)
        self.assertEqual(fake.worked(), ['approvals post'])
        self.assertEqual(host.status()['last']['title'], 'Approving 1 PR')
        fake.prs_done = {'9': ('url', 'then')}
        with self.assertRaisesRegex(webreview.HostError, 'No PRs are left'):
            host.approvals_post()
        fake.qa = None
        with self.assertRaisesRegex(webreview.HostError, 'No approval'):
            host.approvals_post()
        self.assertEqual(fake.worked(), ['approvals post'])

    def test_the_qa_tracker(self):
        host, fake = self.opened()
        for how in ('', 'nonsense', None):
            with self.assertRaises(webreview.HostError) as e:
                host.qa_post(how)
            self.assertEqual(e.exception.code, 400)
        fake.key = None
        with self.assertRaisesRegex(webreview.HostError, 'API key'):
            host.qa_post('approve')
        fake.key = 'k'
        host.qa_post('comment')
        self.done(host)
        host.qa_post('approve')
        self.done(host, 2)
        self.assertEqual(fake.worked(), ['qa comment', 'qa approve'])
        self.assertEqual(host.status()['last']['title'], 'Approving the run on its QA tracker')
        fake.posted = {'qa': ('url', 'then')}
        with self.assertRaisesRegex(webreview.HostError, 'approved on its QA tracker already'):
            host.qa_post('approve')
        fake.posted, fake.qa = {}, None
        with self.assertRaisesRegex(webreview.HostError, 'no QA tracker'):
            host.qa_post('approve')

    def test_push_drops_the_commits_by_their_ids(self):
        host, fake = self.opened()
        with self.assertRaisesRegex(webreview.HostError, 'Nothing to push'):
            host.push([])
        fake.commits = [commit(SHA1), commit(SHA2)]
        ids = {c['lines'][0][:8]: c['id'] for c in next(
            s for s in host.finish() if s['key'] == 'unpushed')['commits']}
        host.push([])
        self.done(host)
        host.push([ids['bbbbbbbb']])
        self.done(host, 2)
        host.push([ids['aaaaaaaa'], ids['bbbbbbbb'], ids['aaaaaaaa']])
        self.done(host, 3)
        self.assertEqual(fake.worked(), ['push', f'push without {SHA2}',
                                      f'push without {SHA1} {SHA2}'])
        self.assertEqual([a['title'] for a in host.status()['history']],
                         ['Pushing 2 changes', 'Pushing 1 change, dropping 1',
                          'Dropping 2 changes'])

    def test_push_refuses_what_is_not_waiting_and_a_second_push(self):
        host, fake = self.opened()
        fake.commits = [commit(SHA1)]
        with self.assertRaises(webreview.HostError) as e:
            host.push(['0' * 16])
        self.assertEqual(e.exception.code, 404)
        fake.gate.clear()
        host.retriage()
        base.wait_for(self, lambda: fake.running, 'the retriage to begin')
        host.push([])
        with self.assertRaisesRegex(webreview.HostError, 'being pushed') as e:
            host.push([])
        self.assertEqual(e.exception.code, 409)
        fake.gate.set()
        self.done(host, 2)
        self.assertEqual(fake.worked(), ['retriage', 'push'])


class TestWhatWasShownIsWhatIsPosted(Finishing):
    """Each step that posts or pushes says the digest of what it shows; the click sends it
    back, and nothing is posted or pushed if what would be is not what was shown, when it
    is asked or when its turn on the worker comes."""

    def seen(self, host):
        return {s['key']: s.get('seen') for s in host.finish()}

    def test_a_change_kept_since_is_not_pushed_unseen(self):
        host, fake = self.opened()
        fake.commits = [commit(SHA1)]
        before = self.seen(host)['unpushed']
        fake.commits = [commit(SHA1), commit(SHA2)]
        with self.assertRaises(webreview.HostError) as e:
            host.push([], before)
        self.assertEqual((e.exception.code, str(e.exception)), (409, webreview.CHANGED))
        self.assertEqual(fake.worked(), [])
        host.push([], self.seen(host)['unpushed'])
        self.done(host)
        self.assertEqual(fake.worked(), ['push'])

    def test_what_changes_while_it_waits_is_not_posted(self):
        host, fake = self.opened()
        fake.seen = [('5', [2], [], '/a/r/1', None)]
        seen = self.seen(host)
        fake.gate.clear()
        host.retriage()
        base.wait_for(self, lambda: fake.running, 'the retriage to begin')
        host.sightings_post(seen['sightings'])
        fake.seen = [('5', [2], [], '/a/r/1\n/a/r/2', None)]
        fake.gate.set()
        self.done(host, 2)
        self.assertEqual(fake.worked(), ['retriage'])
        last = host.status()['last']
        self.assertEqual(last['error'], f'error: {webreview.CHANGED}')

    def test_each_step_that_posts_says_what_it_showed(self):
        host, fake = self.opened()
        fake.seen = [('5', [2], [], '/a/r/1', None)]
        fake.commits = [commit(SHA1)]
        seen = self.seen(host)
        self.assertTrue(all(seen[k] for k in ('sightings', 'approvals', 'qa', 'unpushed')))
        self.assertEqual(self.seen(host), seen)
        fake.rows = [('9', 'its QA tracker lists it', True), ('8', 'merged elsewhere', True)]
        self.assertNotEqual(self.seen(host)['approvals'], seen['approvals'])
        with self.assertRaises(webreview.HostError):
            host.approvals_post(seen['approvals'])
        with self.assertRaises(webreview.HostError):
            host.sightings_post('0' * 16)
        fake.qa = '4321'
        with self.assertRaises(webreview.HostError):
            host.qa_post('approve', seen['qa'])
        self.assertEqual(fake.worked(), [])


class TestTheReviewsOwnCall(unittest.TestCase):
    """Review.calling, which does what a command line cannot carry, as in_background does."""

    def stub(self):
        import io
        stub = SimpleNamespace(_local=threading.local(), stdout=io.StringIO(), saved=False,
                               session=SimpleNamespace(triaged=True), written=0)
        stub.say = lambda *lines: review.Review.say(stub, *lines)
        stub.write = lambda: setattr(stub, 'written', stub.written + 1)
        return stub

    def test_what_it_says_goes_to_its_own_buffer_and_an_error_is_said(self):
        out, stub = base.Buffer() if hasattr(base, 'Buffer') else webreview.Buffer(), self.stub()
        review.Review.calling(stub, lambda: stub.say('it was done'), out)
        self.assertEqual(out.getvalue(), 'it was done\n')
        self.assertEqual((stub.stdout.getvalue(), stub.written, stub._local.stdout),
                         ('', 1, None))
        out2 = webreview.Buffer()

        def fail():
            raise ValueError('the tracker did not take it')
        review.Review.calling(stub, fail, out2)
        self.assertEqual(out2.getvalue(), 'error: the tracker did not take it\n')
        self.assertIsNone(stub._local.stdout)
        self.assertEqual(stub.written, 1)


class TestTheRoutes(base.Served):
    """Through a real server: the new routes, their codes and their token. Posting is a fake:
    nothing here reaches the tracker or GitHub."""

    def setUp(self):
        super().setUp()
        self.site.review_build = build_with(self.made)
        patch = mock.patch.object(webreview, 'github_ready', lambda: True)
        patch.start()
        self.addCleanup(patch.stop)

    def api(self, rest):
        return f'/api/review/{RUN}/{rest}'

    def opened(self):
        self.open_review()
        return self.made[-1]

    def test_the_reads_post_nothing(self):
        fake = self.opened()
        status, steps = self.get(self.api('finish'))
        self.assertEqual(status, 200)
        self.assertEqual([s['key'] for s in steps], ['look', 'tracker', 'wiki', 'approvals', 'qa'])
        status, d = self.get(self.api('draft/1?way=issue'))
        self.assertEqual((status, d['subject'], d['where']),
                         (200, 'The subject <b>', 'a new issue on the tracker, in rados'))
        status, d = self.get(self.api('draft/1?way=pr&number=9'))
        self.assertEqual((status, d['text']), (200, 'A comment for pr 9'))
        self.assertEqual(self.get(self.api('draft/1?way=pr'))[1]['need'], 'pr')
        for path, code in (('draft/99?way=issue', 404), ('draft/1', 400), ('draft/1?way=x', 400),
                           ('draft/x?way=issue', 404), ('draft/1?way=pr&number=x', 400),
                           ('draft/2?way=issue', 400), ('draft', 404)):
            self.assertEqual(self.get(self.api(path))[0], code, path)
        self.assertEqual((fake.posts, fake.worked()), ([], []))
        self.assertEqual(self.get(self.api('status'))[1]['finished'], 0)

    def test_not_open_is_a_409(self):
        for path in ('finish', 'draft/1?way=issue'):
            self.assertEqual(self.get(self.api(path))[0], 409, path)
        for path, body in (('post', {'group': 1, 'way': 'pr', 'text': 'x', 'number': '9'}),
                           ('sightings', {'seen': 'x'}), ('approvals', {'seen': 'x'}),
                           ('qa', {'how': 'approve', 'seen': 'x'}),
                           ('push', {'drop': [], 'seen': 'x'})):
            self.assertEqual(self.post(self.api(path), body)[0], 409, path)

    def test_the_token_is_needed_for_every_one(self):
        fake = self.opened()
        for method, path, body in (
                ('GET', 'finish', None), ('GET', 'draft/1?way=issue', None),
                ('POST', 'post', {'group': 1, 'way': 'issue', 'text': 't', 'subject': 's',
                                  'kind': 'test'}),
                ('POST', 'sightings', {}), ('POST', 'approvals', {}),
                ('POST', 'qa', {'how': 'approve'}), ('POST', 'push', {'drop': []})):
            self.assertEqual(self.ask(method, self.api(path), body, token=False)[0], 403, path)
        self.assertEqual((fake.posts, fake.worked(), self.get(self.api('status'))[1]['queued']),
                         ([], [], 0))

    def test_a_get_is_not_a_post_and_the_other_way(self):
        fake = self.opened()
        for path in ('post', 'sightings', 'approvals', 'qa', 'push'):
            self.assertEqual(self.ask('GET', self.api(path))[0], 404, path)
        for path in ('finish', 'draft/1'):
            self.assertEqual(self.ask('POST', self.api(path), {})[0], 404, path)
        self.assertEqual((fake.posts, fake.worked()), ([], []))

    def test_each_post_validates_what_it_is_told(self):
        fake = self.opened()
        good = {'group': 1, 'way': 'issue', 'subject': 's', 'text': 't', 'kind': 'test'}
        for more in ({'group': '1'}, {'group': True}, {'group': None}, {'way': 3},
                     {'text': 7}, {'text': None}, {'subject': ['x']}, {'kind': {}},
                     {'number': True}, {'number': []}):
            self.assertEqual(self.post(self.api('post'), dict(good, **more))[0], 400, more)
        for key in ('group', 'way', 'text'):
            body = {k: v for k, v in good.items() if k != key}
            self.assertEqual(self.post(self.api('post'), body)[0], 400, key)
        for path, body in (('qa', {'seen': 'x'}), ('qa', {'how': 3, 'seen': 'x'}),
                           ('qa', {'how': 'x', 'seen': 'x'}), ('qa', {'how': 'approve'}),
                           ('push', {'drop': 'a', 'seen': 'x'}),
                           ('push', {'drop': [1], 'seen': 'x'}),
                           ('push', {'drop': [''], 'seen': 'x'}),
                           ('push', {'drop': ['a'] * 501, 'seen': 'x'}), ('push', {'drop': []}),
                           ('sightings', {}), ('sightings', {'seen': 3}), ('approvals', {}),
                           ('approvals', {'seen': None})):
            self.assertEqual(self.post(self.api(path), body)[0], 400, (path, body))
        for path in ('post', 'qa', 'push', 'sightings'):
            status, text = self.ask('POST', self.api(path))
            self.assertEqual(status, 400, path)
        self.assertEqual((fake.posts, fake.worked()), ([], []))
        # And what the host refuses keeps its codes.
        self.assertEqual(self.post(self.api('post'), dict(good, group=99))[0], 404)
        self.assertEqual(self.post(self.api('post'), dict(good, way='nonsense'))[0], 400)
        self.assertEqual(self.post(self.api('sightings'), {'seen': 'x'})[0], 409)
        self.assertEqual(self.post(self.api('push'), {'drop': [], 'seen': 'x'})[0], 409)
        self.assertEqual(self.post(self.api('push'), {'drop': ['x'], 'seen': 'x'})[0], 409)
        self.assertEqual(self.post(self.api('qa'), {'how': 'x', 'seen': 'x'})[0], 400)
        self.assertEqual((fake.posts, fake.worked()), ([], []))

    def test_a_post_is_made_on_the_worker_with_the_text_it_was_given(self):
        fake = self.opened()
        text = '  leading space\n<script>alert(1)</script>\n'
        status, found = self.post(self.api('post'), {
            'group': 1, 'way': 'issue', 'subject': 'S', 'text': text, 'kind': 'infra'})
        self.assertEqual(status, 200)
        # A new issue is not posted: the link of its form comes back.
        self.assertEqual((found['open'], fake.posts), ('https://tracker.ceph.com/new?s=S', []))
        self.assertEqual(fake.opens[0]['description'], text)
        status, found = self.post(self.api('post'), {
            'group': 1, 'way': 'pr', 'number': '9', 'text': 'for 9'})
        self.assertEqual(status, 200)
        base.wait_for(self, lambda: len(fake.posts) == 1, 'the post to run')
        self.assertEqual((fake.posts[0]['number'], fake.posts[0]['text']), ('9', 'for 9'))
        seen = {s['key']: s.get('seen') for s in self.get(self.api('finish'))[1]}
        self.assertEqual(self.post(self.api('qa'), {'how': 'comment', 'seen': 'stale'})[0],
                         409)
        self.assertEqual(self.post(self.api('qa'), {'how': 'comment', 'seen': seen['qa']})[0],
                         200)
        self.assertEqual(self.post(self.api('approvals'), {'seen': seen['approvals']})[0], 200)
        base.wait_for(self, lambda: len(fake.worked()) == 2, 'the lines to run')
        self.assertEqual(fake.worked(), ['qa comment', 'approvals post'])


# What the page's data says of the site, as the core's own defaults give it.
SITE = ("var SITE = {issues: 'https://tracker.ceph.com/issues/', "
        "pulls: 'https://github.com/ceph/ceph/pull/', tracker: 'tracker.ceph.com'};\n")


def node_says(test, probe):
    """What node prints for probe, after the page's helpers and the Finish panel's part that
    draws."""
    import shutil
    import subprocess
    node = shutil.which('node')
    if not node:
        test.skipTest('no node to run the page\'s script')
    script = webreview.SCRIPT
    text = script[script.index('  function esc(t)'):script.index("  // An answer's JSON")]
    text += script[script.index('  // The Finish panel: what'):
                   script.index("  // End of the Finish panel's part that draws.")]
    out = subprocess.run([node, '-e', SITE + text + '\n' + probe], capture_output=True, text=True,
                         timeout=30)
    test.assertEqual(out.returncode, 0, out.stderr)
    return out.stdout


def says(test, call, **values):
    lets = ''.join(f'var {name} = {json.dumps(value)};\n' for name, value in values.items())
    return json.loads(node_says(test, lets + f'process.stdout.write(JSON.stringify({call}));'))


EVIL = '<img src=x onerror=alert(1)> "q" \'s\' &'
UI = {'at': 3, 'way': None, 'draft': None, 'can': True, 'kind': '', 'drop': {}, 'waiting': False}
WAY = {'way': 'issue', 'number': None, 'says': 'File a new tracker issue for it', 'posted': None,
       'recommended': True, 'can_post': True}


class TestThePage(unittest.TestCase):
    def test_the_steps_down_the_left_are_in_ws_order_with_their_state(self):
        found = says(self, 'finList(steps, seen, passed)',
                     steps=[{'key': 'qa', 'title': 'Q'}, {'key': 'look', 'title': 'L'},
                            {'key': 'wiki', 'title': 'W'}],
                     seen=[{'key': 'look', 'title': 'L'}, {'key': 'tracker', 'title': 'T'}],
                     passed={'wiki': 'skipped'})
        self.assertEqual([(x['key'], x['state']) for x in found],
                         [('look', 'todo'), ('tracker', 'done'), ('wiki', 'skipped'),
                          ('qa', 'todo')])
        # A step passed over stays passed though the host still gives it.
        found = says(self, 'finList(steps, seen, passed)', steps=[{'key': 'look', 'title': 'L'}],
                     seen=[], passed={'look': 'done'})
        self.assertEqual(found[0]['state'], 'done')

    def test_finish_waits_until_every_group_is_agreed_with_as_w_does(self):
        groups = [{'number': 2, 'agreed': True}, {'number': 5, 'agreed': False},
                  {'number': 9, 'agreed': False}]
        left = says(self, 'finUnagreed(groups)', groups=groups)
        self.assertEqual(left['first'], 5)
        self.assertEqual(left['say'], 'You have not agreed with 2 groups yet. Tick the one '
                                      'chosen, group 5, the first. Finish wraps the run up once '
                                      'you have agreed with every group.')
        one = says(self, 'finUnagreed(groups)', groups=groups[:2])
        self.assertIn('with 1 group yet', one['say'])
        for none in ([dict(g, agreed=True) for g in groups], [], None):
            self.assertIsNone(says(self, 'finUnagreed(groups)', groups=none))
        # The panel is opened only after that: nothing is asked of the host before.
        script = webreview.SCRIPT
        opening = script[script.index('  function finOpen()'):
                         script.index('  function finRefresh()')]
        self.assertLess(opening.index('finUnagreed(S.groups)'),
                        opening.index("call('GET', '/finish')"))

    def test_the_group_shown_is_the_one_asked_for_or_the_next(self):
        groups = [{'number': 2}, {'number': 5}, {'number': 9}]
        for at, want in ((5, 1), (6, 2), (1, 0), (None, 0), (99, 0)):
            self.assertEqual(says(self, 'finIndex(groups, at)', groups=groups, at=at), want, at)

    def test_the_post_is_made_of_the_text_exactly(self):
        text = '\n  a text  \n\n<b>'
        d = {'number': 3, 'way': 'issue', 'n': None}
        self.assertEqual(says(self, 'finPostBody(d, " S ", text, "test")', d=d, text=text),
                         {'group': 3, 'way': 'issue', 'number': None, 'subject': ' S ',
                          'text': text, 'kind': 'test'})
        d = {'number': 3, 'way': 'pr', 'n': '9'}
        self.assertEqual(says(self, 'finPostBody(d, "ignored", text, "test")', d=d, text=text),
                         {'group': 3, 'way': 'pr', 'number': '9', 'subject': None,
                          'text': text, 'kind': None})

    def test_the_draft_is_set_as_values_never_as_html(self):
        d = {'number': 3, 'way': 'issue', 'n': None, 'subject': EVIL, 'text': EVIL + '\n',
             'where': 'a new issue on the tracker, in <rados>', 'url': 'https://t/x'}
        html = says(self, 'finDraftHtml(d, true, "", false)', d=d)
        self.assertNotIn('<img', html)
        self.assertNotIn('onerror', html)
        self.assertNotIn('<rados>', html)
        for text in ('Open the tracker\'s new-issue form, filled in with this?',
                     'It is for a new issue on the tracker, in &lt;rados&gt;.',
                     '<textarea id="ftext"', 'id="fsub"', 'Open the new-issue form',
                     'data-act="post"'):
            self.assertIn(text, html)
        # Once created there, its record is kept from the same panel: the panel without a
        # key, which had the button, is never shown for a new issue now.
        self.assertIn('data-act="record"', html)
        self.assertIn('Keep a record for the issue you filed', html)
        pr = says(self, 'finDraftHtml(d, true, "", false)',
                  d={'number': 3, 'way': 'pr', 'n': '9', 'subject': None, 'text': 'x',
                     'where': 'PR 9', 'url': 'https://g/9'})
        self.assertNotIn('data-act="record"', pr)
        # No key and no kind of issue: the person creates it on the tracker.
        self.assertNotIn('finkind', html)
        self.assertNotIn('Anyone can read', html)
        self.assertIn('disabled', says(self, 'finDraftHtml(d, true, "", true)', d=d))
        self.assertNotIn('disabled', html)
        # What is put into the inputs is the draft, exactly.
        found = says(self, '(function () { var s = {}, t = {}; finFill(d, s, t); '
                           'return [s.value, t.value]; })()', d=d)
        self.assertEqual(found, [EVIL, EVIL + '\n'])
        # A comment has no subject.
        found = says(self, '(function () { var s = {value: "x"}, t = {}; finFill(d, null, t); '
                           'return [s.value, t.value]; })()',
                     d={'subject': None, 'text': 'for a PR', 'way': 'pr'})
        self.assertEqual(found, ['x', 'for a PR'])
        html = says(self, 'finDraftHtml(d, true, "", false)',
                    d={'subject': None, 'text': 't', 'way': 'pr', 'where': 'PR #9, on GitHub'})
        self.assertNotIn('fsub', html)
        self.assertNotIn('finkind', html)

    def test_without_the_key_the_step_is_done_by_hand(self):
        d = {'number': 3, 'way': 'issue', 'n': None, 'subject': EVIL, 'text': EVIL,
             'where': 'x', 'url': 'https://tracker.ceph.com/projects/rados/issues/new'}
        html = says(self, 'finDraftHtml(d, false, "", false)', d=d)
        self.assertNotIn('<img', html)
        self.assertNotIn('<textarea', html)
        self.assertNotIn('data-act="post"', html)
        for text in ('Do it by hand', 'data-act="copy"', 'href="https://tracker.ceph.com/projects/'
                     'rados/issues/new" target="_blank"', 'data-act="record"',
                     'Keep a record for the issue you filed', '&lt;img src=x'):
            self.assertIn(text, html)
        d = dict(d, way='pr', subject=None, url='javascript:alert(1)')
        html = says(self, 'finDraftHtml(d, false, "", false)', d=d)
        self.assertNotIn('javascript:', html)
        self.assertNotIn('data-act="record"', html)
        self.assertEqual(says(self, 'finCopy(d)', d={'subject': 'S', 'text': 'T'}), 'S\n\nT')
        self.assertEqual(says(self, 'finCopy(d)', d={'subject': None, 'text': 'T'}), 'T')

    def test_a_way_that_needs_a_number_asks_for_it(self):
        html = says(self, 'finDraftHtml(d, true, "", false)', d={
            'need': 'pr', 'choices': [{'number': '9', 'how': EVIL, 'url': 'x'}]})
        self.assertIn('data-act="needn" data-n="9"', html)
        self.assertNotIn('<img', html)
        html = says(self, 'finDraftHtml(d, true, "", false)', d={'need': 'issue', 'choices': []})
        self.assertIn('id="finnum"', html)
        self.assertIn('Reading', says(self, 'finDraftHtml(null, true, "", false)'))

    def test_a_group_step_shows_its_ways_and_where_it_is(self):
        step = {'key': 'tracker', 'title': 't', 'groups': [
            {'number': 3, 'headline': EVIL, 'ways': [
                dict(WAY, posted='yesterday', recommended=False, says=EVIL),
                dict(WAY, way='tracker', number='7')]},
            {'number': 6, 'headline': 'b', 'ways': [WAY]}]}
        html = says(self, 'finStepHtml(step, ui)', step=step, ui=UI)
        self.assertNotIn('<img', html)
        self.assertIn('Group 1 of 2', html)
        self.assertIn('Group 3:', html)
        self.assertIn('(posted yesterday)', html)
        # The recommended way is the one chosen.
        self.assertIn('name="finway" value="1" checked', html)
        self.assertIn('Next group', html)
        html = says(self, 'finStepHtml(step, ui)', step=step, ui=dict(UI, at=6))
        self.assertIn('Group 2 of 2', html)
        self.assertIn('(recommended)', html)
        self.assertIn('Next step', html)
        self.assertNotIn('Next group', html)
        html = says(self, 'finStepHtml(step, ui)', step=step, ui=dict(UI, way=0))
        self.assertIn('name="finway" value="0" checked', html)

    def test_what_the_other_steps_show_is_escaped(self):
        sightings = {'key': 'sightings', 'title': 't', 'body': [], 'can_post': True, 'already': 2,
                     'items': [{'issue': '<5>', 'groups': [1, 2], 'jobs': 2, 'text': EVIL,
                                'url': 'https://tracker.ceph.com/issues/5'}],
                     'left_out': [{'issue': EVIL, 'why': EVIL}]}
        html = says(self, 'finStepHtml(step, ui)', step=sightings, ui=UI)
        self.assertNotIn('<img', html)
        self.assertNotIn('<5>', html)
        for text in ('data-act="sightings"', 'Post them', 'groups 1, 2', '2 jobs',
                     '2 already posted', '&lt;img src=x'):
            self.assertIn(text, html)
        html = says(self, 'finStepHtml(step, ui)', step=dict(sightings, can_post=False), ui=UI)
        self.assertNotIn('data-act="sightings"', html)
        for text in ('Do it by hand', 'Copy all'):
            self.assertIn(text, html)
        wiki = {'key': 'wiki', 'title': 't', 'body': ['Paste it at <here>'], 'section': EVIL,
                'page': 'MAIN', 'url': 'https://tracker.ceph.com/projects/rados/wiki/MAIN'}
        html = says(self, 'finStepHtml(step, ui)', step=wiki, ui=UI)
        self.assertNotIn('<img', html)
        self.assertNotIn('<here>', html)
        for text in ('<pre>&lt;img src=x', 'data-what="section"', 'The wiki page MAIN',
                     'href="https://tracker.ceph.com/projects/rados/wiki/MAIN"'):
            self.assertIn(text, html)
        approvals = {'key': 'approvals', 'title': 't', 'body': ['Paste the wiki section in '
                                                                'first.'],
                     'comment': EVIL, 'can_post': True, 'todo': ['9', '10'], 'rows': [
                         {'number': '9', 'why': EVIL, 'ok': True, 'posted': None, 'url': 'u'},
                         {'number': '8', 'why': 'w', 'ok': False, 'posted': None, 'url': 'u'},
                         {'number': '7', 'why': 'w', 'ok': True, 'posted': 'then', 'url': 'u'}]}
        html = says(self, 'finStepHtml(step, ui)', step=approvals, ui=UI)
        self.assertNotIn('<img', html)
        for text in ('Post it on 2 PRs', 'data-act="approvalspost"', 'approve', 'leave out',
                     'posted before (then)', 'Paste the wiki section in first.'):
            self.assertIn(text, html)
        html = says(self, 'finStepHtml(step, ui)', step=dict(approvals, can_post=False), ui=UI)
        self.assertNotIn('approvalspost', html)
        self.assertIn('https://github.com/ceph/ceph/pull/10', html)
        qa = {'key': 'qa', 'title': 't', 'body': [], 'comment': EVIL, 'can_post': True,
              'issue': '12', 'url': 'https://tracker.ceph.com/issues/12', 'status': 'QA Approved',
              'assigned': EVIL, 'caused': []}
        html = says(self, 'finStepHtml(step, ui)', step=qa, ui=UI)
        self.assertNotIn('<img', html)
        for text in ('Approve it', 'Comment only', 'data-how="approve"', 'data-how="comment"',
                     'QA Approved', 'href="https://tracker.ceph.com/issues/12"'):
            self.assertIn(text, html)
        look = {'key': 'look', 'title': 't', 'about': 'Continue (x)', 'body': [],
                'groups': [{'number': 4, 'headline': EVIL}]}
        html = says(self, 'finStepHtml(step, ui)', step=look, ui=UI)
        self.assertNotIn('<img', html)
        self.assertIn('data-act="goto" data-group="4"', html)
        self.assertIn('data-act="continue"', html)

    def test_the_unpushed_changes_are_pushed_or_dropped_one_by_one(self):
        step = {'key': 'unpushed', 'title': 't', 'body': [EVIL], 'commits': [
            {'id': 'a1', 'lines': [EVIL, 'x']}, {'id': 'b2', 'lines': ['y']}]}
        html = says(self, 'finStepHtml(step, ui)', step=step, ui=UI)
        self.assertNotIn('<img', html)
        self.assertEqual(html.count('value="push" checked'), 2)
        self.assertIn('>Push 2<', html)
        self.assertIn('Pushing shares them with everyone', html)
        html = says(self, 'finStepHtml(step, ui)', step=step, ui=dict(UI, drop={'b2': True}))
        self.assertIn('>Push 1, drop 1<', html)
        self.assertIn('name="push-b2" data-id="b2" value="drop" checked', html)
        html = says(self, 'finStepHtml(step, ui)', step=step,
                    ui=dict(UI, drop={'a1': True, 'b2': True}))
        self.assertIn('>Drop 2<', html)

    def test_what_an_action_said_is_escaped(self):
        html = says(self, 'finSaid(l)', l={'title': EVIL, 'output': EVIL, 'error': None})
        self.assertNotIn('<img', html)
        self.assertIn('done', html)
        html = says(self, 'finSaid(l)', l={'title': 't', 'output': 'o', 'error': EVIL})
        self.assertNotIn('<img', html)
        self.assertIn('failed', html)
        self.assertEqual(says(self, 'finSaid(null)'), '')
        self.assertIn('Working', says(self, 'finSaid({waiting: true})'))

    def test_the_copy_of_each_step(self):
        sightings = {'items': [{'url': 'u1', 'text': 't1'}, {'url': 'u2', 'text': 't2'}]}
        self.assertEqual(says(self, 'finCopyText(step, "sightings", null)', step=sightings),
                         'u1\nt1\n\nu2\nt2\n')
        self.assertEqual(says(self, 'finCopyText(step, "section", null)',
                              step={'section': 'sec'}), 'sec')
        self.assertEqual(says(self, 'finCopyText(step, "qa", null)', step={'comment': 'c'}), 'c')


class TestTheServedPage(base.Served):
    def test_the_finish_button_and_panel_are_there_and_post_only_through_posts(self):
        status, page = self.get(f'/review/{RUN}')
        self.assertEqual(status, 200)
        for text in ('id="finbtn"', '>Finish</button>', 'id="fin"', 'id="finback"',
                     'Back to the review', 'Done with the run', 'id="finsteps"',
                     'id="finbody"', "k === 'W'", "call('GET', '/finish')",
                     "finSend('/post'", "finSend('/sightings'", "finSend('/approvals'",
                     "finSend('/qa'", "finSend('/push'", "'/draft/'", 'W is done with the run'):
            self.assertIn(text, page)
        import re
        # Every fetch the panel makes of a route that posts is a POST: a GET only reads.
        for route in ('post', 'sightings', 'approvals', 'qa', 'push'):
            self.assertEqual(re.findall(rf"fetch\(base \+ '/{route}", page), [], route)
        # Nothing posts but the click of a button: the draft's text is read when it is made.
        self.assertEqual(page.count("finSend('/post'"), 1)

    def test_the_new_ids_are_in_the_page(self):
        body, script = webreview.BODY, webreview.SCRIPT
        import re
        made = set(re.findall(r'id=\\?"(\w+)', script)) | set(re.findall(r'id="(\w+)"', body))
        for ident in ('finbtn', 'fin', 'finback', 'finsteps', 'finbody', 'findraft', 'finsaid',
                      'ftext', 'fsub', 'fpost', 'finnum'):
            self.assertIn(ident, made)


if __name__ == '__main__':
    unittest.main()
