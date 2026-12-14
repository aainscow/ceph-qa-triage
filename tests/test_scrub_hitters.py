"""The issues that fail the most QA batches: which batch a run is of, what the wiki,
qa_triage's labels and the issues' comments say hit it, and how the review and the
command line show it. The tracker and GitHub are fakes: nothing here reaches a site."""

import contextlib
import datetime
import io
import json
import os
import re
import shutil
import tempfile
import unittest
import urllib.error
import urllib.parse
from unittest import mock

from triage_core import agents, learned, web

from bug_scrub import cli, hitters, screen, scrub, snapshot

import example
from test_scrub import NAMES, TAKEN, FakeTracker, FakeUI, entry, issue

TODAY = datetime.date(2026, 12, 10)


def batch(who, day, base='main'):
    return f'wip-{who}-testing-{day.replace("-", "")}.100000-{base}'


def run(branch, suite='rados', when='2026-12-06'):
    return f'yuriw-{when}_00:10:58-{suite}-{branch}-distro-default-trial'


# Three batches of main and one of umbrella, that the wiki has, and one of main too old.
A, B, C = batch('yuri1', '2026-11-15'), batch('yuri2', '2026-11-28'), batch('yuri3', '2026-12-05')
U, OLD = batch('bharath4', '2026-12-01', 'umbrella'), batch('yuri9', '2026-09-01')
# One of main that only a comment names.
UNREVIEWED = batch('yuri5', '2026-12-03')
QA = {90001: A, 90002: B, 90003: C, 90004: U, 90009: OLD}
MAIN = '''h1. MAIN

h3. https://tracker.ceph.com/issues/90003

"https://pulpito.ceph.com/?branch=wip":https://pulpito.ceph.com/?branch=wip

Failures, unrelated:
# ['700031'] - https://tracker.ceph.com/issues/80756 - mon-bind.sh fails
# ['700032', '700033'] - https://tracker.ceph.com/issues/58999 - the same as 58224
# https://github.com/ceph/ceph/pull/72742 - a PR, and no issue

h3. "https://tracker.ceph.com/issues/90002":https://tracker.ceph.com/issues/90002

* https://tracker.ceph.com/issues/80756 - mon-bind.sh fails
A line that lists nothing: https://tracker.ceph.com/issues/11111

h3. https://tracker.ceph.com/issues/90001

# ['700011'] - https://tracker.ceph.com/issues/80756 - mon-bind.sh fails
# ['700012'] - {{issue(58224)}} - test_repos.sh fails, related to https://tracker.ceph.com/issues/79947

h2. Older

# https://tracker.ceph.com/issues/22222 - under another heading

h3. https://tracker.ceph.com/issues/90009

# ['600001'] - https://tracker.ceph.com/issues/33333 - long gone

h3. https://tracker.ceph.com/issues/90003

# ['650001'] - https://tracker.ceph.com/issues/44444 - of a build before the last
'''.replace('h3. "https://tracker.ceph.com/issues/90002":', 'h3. "Batch two":')
UMBRELLA = '''h3. https://tracker.ceph.com/issues/90004

# ['700041'] - https://tracker.ceph.com/issues/79948 - reef keyring
'''


def named(number, subject, project='RADOS', relations=(), updated='2026-12-01T00:00:00Z', **more):
    return dict(issue(number=number, subject=subject, **more),
                project={'id': 1, 'name': project}, relations=list(relations),
                updated_on=updated)


class Site:
    """The tracker, as its API answers, and how often each issue was read whole."""

    def __init__(self, wiki=200):
        self.wiki, self.whole, self.asked = wiki, [], []
        own = run('wip-someone-fix', when='2026-12-07')
        self.issues = {i['id']: i for i in (
            named(80756, 'mon-bind.sh fails', status='Fix Under Review', prs='72742',
                  assigned='A Dev'),
            named(58224, 'cephadm: test_repos.sh fails', 'Orchestrator', journals=[
                entry('A Reviewer', '2026-12-02T00:00:00Z',
                      f'/a/{run(B, when="2026-12-01")}/700021\n'
                      f'https://pulpito.ceph.com/{urllib.parse.quote(run(UNREVIEWED))}/700051\n'
                      f'/a/{run(U)}/700049 passed\n'
                      f'/a/{own}/700061 is of my own branch')]),
            named(58999, 'test_repos.sh again', status='Duplicate', relations=[
                {'issue_id': 58999, 'issue_to_id': 58224, 'relation_type': 'duplicates'}]),
            named(79948, 'thrash-old-clients: reef keyring', status='Pending Backport',
                  prs='69406', backport='tentacle', relations=[
                      {'issue_id': 79948, 'issue_to_id': 79999, 'relation_type': 'copied_to'}]),
            named(79999, 'tentacle: thrash-old-clients: reef keyring', kind='Backport'))}
        for n, branch in QA.items():
            qa = named(n, f'QA Run {n}', 'ceph-qa')
            qa['custom_fields'] = [{'id': 1, 'name': 'QA Runs', 'value': branch}]
            self.issues[n] = qa

    def get(self, url, headers):
        parsed = urllib.parse.urlparse(url)
        asked = dict(urllib.parse.parse_qsl(parsed.query))
        self.asked.append(parsed.path)
        page = re.search(r'/projects/rados/wiki/(\w+)\.json$', parsed.path)
        if page:
            code = 403 if 'X-Redmine-API-Key' not in headers else self.wiki
            text = {'MAIN': MAIN, 'UMBRELLA': UMBRELLA}.get(page.group(1))
            if code != 200 or not text:
                raise urllib.error.HTTPError(url, 404 if code == 200 else code, 'no', {}, None)
            return json.dumps({'wiki_page': {'text': text}})
        if parsed.path == '/issues.json':
            some = [self.issues[n] for n in map(int, asked['issue_id'].split(','))
                    if n in self.issues]
            return json.dumps({'issues': [{k: v for k, v in i.items() if k not in
                                           ('journals', 'relations')} for i in some]})
        n = int(re.fullmatch(r'/issues/(\d+)\.json', parsed.path).group(1))
        self.whole.append(n)
        return json.dumps({'issue': self.issues[n]})

    def tracker(self):
        return web.Tracker(get=self.get)


class GitHub:
    def pull(self, number):
        if number == 69406:
            return {'title': 'a fix', 'state': 'merged', 'draft': False, 'base': 'main',
                    'merged': '2026-11-06T00:00:00Z', 'author': 'a-dev'}
        if number == 72742:
            return {'title': 'another', 'state': 'open', 'draft': True, 'base': 'main',
                    'merged': '', 'author': 'a-dev'}
        raise OSError('no such PR')


class TestBatches(unittest.TestCase):
    def test_the_batch_a_run_is_of(self):
        self.assertEqual(hitters.batch_of(run(U)), (U, 'umbrella', 'rados', '2026-12-01'))
        # As testing branches were named before; a suite's part is of the suite.
        self.assertEqual(
            hitters.batch_of(run('wip-bharath2-testing-2026-06-05-1542', 'rados:standalone')),
            ('wip-bharath2-testing-2026-06-05-1542', 'main', 'rados', '2026-06-05'))
        self.assertEqual(hitters.batch_of(run('main', 'crimson-rados')),
                         ('main 2026-12-06', 'main', 'crimson-rados', '2026-12-06'))
        self.assertEqual(hitters.batch_of(run('umbrella-release', 'upgrade')),
                         ('umbrella-release 2026-12-06', 'umbrella', 'upgrade', '2026-12-06'))
        # Someone's own branch is none, nor is what is no run.
        self.assertIsNone(hitters.batch_of(run('wip-someone-fix')))
        self.assertIsNone(hitters.batch_of('nothing'))

    def test_the_wiki_s_sections(self):
        self.assertEqual(hitters.sections(MAIN), [
            ('90003', {80756: {'700031'}, 58999: {'700032', '700033'}}),
            ('90002', {80756: set()}),
            ('90001', {80756: {'700011'}, 58224: {'700012'}}),
            ('90009', {33333: {'600001'}}),
            ('90003', {44444: {'650001'}})])


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='bug_scrub-hitters-')
        self.addCleanup(shutil.rmtree, self.root)
        self.library = os.path.join(self.root, 'library')
        os.makedirs(os.path.join(self.library, 'labels'))
        with open(os.path.join(self.library, 'labels', 'a-run.yaml'), 'w') as f:
            f.write(f'run: {run(U)}\njobs:\n  "700042":\n    problem: "80756"\n    by: a person\n')
        self.site = Site()

    def read(self, **more):
        return hitters.read(self.site.tracker(), GitHub(), **dict(
            {'today': TODAY, 'qa_library': self.library, 'key': 'k',
             'directory': os.path.join(self.root, 'issues')}, **more))


class TestHitters(Base):
    def test_those_that_fail_the_most_batches_first(self):
        found = self.read()
        self.assertEqual(found['notes'], [])
        self.assertEqual((found['since'], found['until']), ('2026-11-12', '2026-12-10'))
        self.assertEqual([(b['name'], b['base'], b['reviewed']) for b in found['batches']], [
            (A, 'main', True), (B, 'main', True), (U, 'umbrella', True),
            (UNREVIEWED, 'main', False), (C, 'main', True)])
        # A QA tracker built again has two sections, and names the last build alone: the one
        # further down, which is of one before, is left out (44444 hit none).
        first, second, third = hitters.rank(found)
        # The wiki's batches, and umbrella's by qa_triage's label.
        self.assertEqual((first.issue, first.hits, first.of), (80756, 4, 4))
        self.assertEqual(first.branches, {'main': (3, 3), 'umbrella': (1, 1)})
        self.assertEqual(hitters.trend(first),
                         'steady: 3 of 3 this fortnight, 1 of 1 the one before')
        self.assertIn('PR 72742 (draft)', hitters.fix(first))
        # Another project's: by its comment, and by its duplicate's; the batch the wiki has
        # no review of is said apart, and the job that passed, and someone's own run, not
        # at all.
        self.assertEqual((second.issue, second.hits, second.of, second.besides), (58224, 3, 4, 1))
        self.assertEqual((second.first, second.last), ('2026-11-15', '2026-12-05'))
        self.assertIn('Orchestrator, New, nobody; no fix PR named', hitters.lines(second, found)[-1])
        self.assertIn('3 of 4 batches (75%): main 3/3, umbrella 0/1; and 1 not reviewed yet',
                      hitters.says(second))
        self.assertEqual((third.issue, third.hits), (79948, 1))
        # A branch's own: of its batches alone.
        self.assertEqual([(h.issue, h.hits, h.of) for h in hitters.rank(found, 'umbrella')],
                         [(79948, 1, 1), (80756, 1, 1)])
        self.assertEqual(hitters.rank(found, suite='rgw'), [])

    def test_a_fix_a_stable_branch_lacks(self):
        found = self.read()
        h = next(h for h in hitters.rank(found) if h.issue == 79948)
        self.assertEqual(hitters.backports(h, found), [
            'Fixed on main (PR 69406 merged 2026-11-06), but still fails umbrella, last '
            '2026-12-01: no backport to umbrella is asked for'])
        # Asked for, and then made.
        h.about['asked'] = ['tentacle', 'umbrella']
        self.assertIn('is asked for, but no issue of it is made', hitters.backports(h, found)[0])
        self.assertEqual(h.about['backports'], {'tentacle': {'issue': 79999, 'status': 'New'}})
        h.about['backports']['umbrella'] = {'issue': 80001, 'status': 'In Progress'}
        self.assertIn('its backport to umbrella, #80001, is In Progress',
                      hitters.backports(h, found)[0])
        # As the tracker has it now, whose PR merged is not named.
        h.about.update(status='Backporting', fixes={})
        self.assertIn('Fixed on main (it is Backporting), but still fails umbrella',
                      hitters.backports(h, found)[0])
        # Resolved on a day, and seen since.
        h.about.update(status='Resolved', closed='2026-11-20')
        self.assertIn('Fixed on main (it is Resolved since 2026-11-20), but still fails umbrella',
                      hitters.backports(h, found)[0])
        # Not fixed, but main has not had it, in its three batches.
        h.about.update(status='New')
        self.assertEqual(hitters.backports(h, found),
                         ['Still fails umbrella (1 of 1 batches), but not main (0 of 3)'])
        # A fix that did not hold.
        h = hitters.rank(found)[0]
        h.about['fixes'] = {'72742': {'state': 'merged', 'base': 'main',
                                      'merged': '2026-12-02T00:00:00Z'}}
        self.assertEqual(hitters.backports(h, found)[-1], 'Seen on main on 2026-12-05, after its '
                                                          'fix (PR 72742 merged 2026-12-02)')

    def test_without_the_wiki(self):
        found = self.read(key=None)
        self.assertIn('needs your tracker key', found['notes'][0])
        # What qa_triage settled; the issue its comments name is met by the wiki alone.
        self.assertEqual([(h.issue, h.hits, h.of) for h in hitters.rank(found)], [(80756, 1, 1)])
        self.site.wiki = 403
        self.assertIn('the tracker refused your key (HTTP 403)', self.read()['notes'][0])
        self.site.wiki = 500
        self.assertEqual(len(self.read()['notes']), len(hitters.BRANCHES))

    def test_an_issue_is_read_again_only_once_updated(self):
        self.read()
        self.assertEqual(sorted(self.site.whole), [58224, 58999, 79948, 80756])
        self.site.whole.clear()
        self.read()
        self.assertEqual(self.site.whole, [])
        self.site.issues[58224]['updated_on'] = '2026-12-09T00:00:00Z'
        # A scrub's own issues are read already.
        self.read(raws=[self.site.issues[80756]])
        self.assertEqual(self.site.whole, [58224])

    def test_since_a_day(self):
        found = self.read(since='2026-12-01')
        self.assertEqual([b['name'] for b in found['batches']], [U, UNREVIEWED, C])
        # Too short a time to have a fortnight before.
        self.assertEqual(hitters.trend(hitters.rank(found)[0]), '')


class TestCommand(Base):
    def main(self, *argv, key='k'):
        out, err = io.StringIO(), io.StringIO()

        class Today(datetime.date):
            @classmethod
            def today(cls):
                return TODAY
        with mock.patch.dict(os.environ, {'BUG_SCRUB_CONFIG': os.path.join(self.root, 'c.yaml')}), \
                mock.patch.object(agents, 'PROMPTS', ''), learned.separate(), \
                mock.patch.object(cli, 'tracker_of', lambda args: self.site.tracker()), \
                mock.patch.object(web, 'GitHub', GitHub), \
                mock.patch.object(web, 'tracker_key', lambda path=None: key), \
                mock.patch.object(hitters.datetime, 'date', Today), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(['--cache', self.root, 'hitters', '--qa-library', self.library, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_bug_scrub_hitters(self):
        self.assertEqual(self.main('--again')[0], 2)
        code, out, err = self.main()
        self.assertEqual(code, 0, err)
        self.assertIn('The issues that fail the most QA batches: 4 QA batches of rados from '
                      '2026-11-12 to 2026-12-10 (main 3, umbrella 1)', out)
        self.assertIn('  1  #80756 mon-bind.sh fails\n     4 of 4 batches (100%)', out)
        self.assertIn('Reading the RADOS wiki', err)
        # What was read, again: nothing is asked of the tracker.
        self.site.asked.clear()
        code, out, _ = self.main('--again', '--branch', 'umbrella', '--limit', '1')
        self.assertEqual(code, 0)
        self.assertEqual(self.site.asked, [])
        self.assertIn('1 of 1 batches (100%) of umbrella', out)
        self.assertIn('1 more hit at least one.', out)
        self.assertEqual(self.main('--again', '--since', '2026-12-01')[0], 2)
        # Without a key, the wiki is not asked for.
        _, out, _ = self.main(key=None)
        self.assertNotIn('/projects/rados/wiki/MAIN.json', self.site.asked)
        self.assertIn('Note: the RADOS wiki of reviewed runs was not read', out)


    def test_run_reads_them_with_the_scrub(self):
        out, err = io.StringIO(), io.StringIO()

        class Tracker(FakeTracker):
            def count(self, url):
                return 1
        site = self.site.tracker()

        def scrubbed(*args, **more):
            return []

        def ran(**more):
            args = cli.argparse.Namespace(**dict(dict(
                list='rados', cache=self.root, again=False, since=None, limit=None,
                qa_library=self.library), **more))
            with mock.patch.object(cli, 'tracker_of', lambda args, jira_site=None: Tracker()), \
                    mock.patch.object(web, 'GitHub', GitHub), \
                    mock.patch.object(scrub, 'scrub', scrubbed), \
                    mock.patch.object(cli.tags, 'held', lambda *a: {}), \
                    mock.patch.object(cli, 'active_developers', lambda *a: []), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                cli.run(args)
            return args
        # A failure to read them leaves the scrub as it is.
        with mock.patch.object(hitters, 'read', side_effect=OSError('no answer')):
            args = ran()
        self.assertIn('could not be read: OSError: no answer', err.getvalue())
        self.assertIsNone(cli.hitters_of(args))
        real = hitters.read
        with mock.patch.object(hitters, 'read', lambda tracker, github, **more: real(
                site, github, **dict(more, today=TODAY, key='k'))):
            args = ran()
        self.assertEqual(len(cli.hitters_of(args)['batches']), 5)
        # Of a list of another project's, none are read, nor shown.
        other = 'https://tracker.ceph.com/projects/rgw/issues?set_filter=1'
        with mock.patch.object(hitters, 'read', side_effect=AssertionError('read')):
            args = ran(list=other)
        self.assertIsNone(cli.hitters_of(args))


class TestInTheReview(Base):
    def setUp(self):
        super().setUp()
        separate = learned.separate()
        separate.__enter__()
        self.addCleanup(separate.__exit__, None, None, None)
        from bug_scrub.tree import core
        core.use(os.path.join(example.SCRUB_LIBRARY, 'nodes'))
        made = [issue(number=n, assigned='A Dev') for n in (80756, 1)]
        self.results = [scrub.explain(snapshot.write(os.path.join(self.root, 'issues'), m, {},
                                                     NAMES, TAKEN)) for m in made]
        self.hit = self.read()
        self.model = screen.Model(self.results, 'test', os.path.join(self.root, 'scrub'),
                                  FakeTracker(), hit=lambda: self.hit)

    def press(self, key, name, ui=None):
        ui = ui or FakeUI()
        do = next(do for k, _, do in self.model.keys() + self.model.costly_keys() if k == name)
        do(ui, key)
        return ui

    def test_a_row_that_lists_them(self):
        model, closed = self.model, self.model.rows()
        self.assertIn('Fail the most QA batches: 4 QA batches', closed[0].text)
        self.assertEqual(closed[1].key, screen.HITTERS)
        self.assertIn('3 issues, of any project: #80756 4/4, #58224 3/4, #79948 1/4',
                      closed[1].text)
        self.assertEqual(model.toggle(screen.HITTERS, True), screen.HITTERS)
        rows = model.rows()
        self.assertEqual([r.key for r in rows[2:5]], [('h', 80756), ('h', 58224), ('h', 79948)])
        self.assertIn('75% 3/4  #58224  New              Orchestrator: cephadm: test_repos.sh',
                      rows[3].text)
        # The list is as it was.
        self.assertEqual([r.key for r in rows[5:]], [r.key for r in closed[2:]])
        self.assertEqual(model.toggle(('h', 58224), False), screen.HITTERS)
        self.assertEqual([r.key for r in model.rows()], [r.key for r in closed])
        # Only in the orders that begin with what matters most; and none, if none were read.
        model.order = 'owner'
        self.assertNotIn(screen.HITTERS, [r.key for r in model.rows()])
        model.order, self.hit = 'scrub', None
        model.read_hitters()
        self.assertNotIn(screen.HITTERS, [r.key for r in model.rows()])

    def test_what_is_known_of_each(self):
        on, off = ('h', 80756), ('h', 58224)
        self.assertIn('4 of 4 batches (100%)', '\n'.join(self.model.detail(on)))
        self.assertIn('The scrub: #80756', '\n'.join(self.model.detail(on)))
        self.assertIn('3 of 4 batches (75%)', '\n'.join(self.model.detail(off)))
        self.assertIn('#58224', '\n'.join(self.model.detail(screen.HITTERS)))
        self.assertEqual(self.model.side(on)[0], '#80756 on the tracker')
        self.assertEqual(self.model.side(off)[0], '#58224, not on this list')
        self.model.side(screen.HITTERS)

    def test_the_keys_on_each(self):
        on, off = ('h', 80756), ('h', 58224)
        # One on the list is the list's issue; one that is not is only read.
        self.press(on, 'space')
        self.assertIn(80756, self.model.state.agreed)
        for name in ('space', 'd', 'e', 'u', 'i', 'j', 'l', 'p'):
            self.assertEqual(self.press(off, name).said,
                             ['#58224 is not on this list: o opens it.'], name)
            self.assertEqual(self.press(screen.HITTERS, name).said,
                             ['+ lists the issues: choose one.'], name)
        self.assertNotIn(58224, self.model.state.agreed)
        self.assertEqual(self.press(off, 'o').opened, ['https://tracker.ceph.com/issues/58224'])
        self.assertEqual(self.press(('h', 79948), 'p').opened,
                         ['https://github.com/ceph/ceph/pull/69406'])
        self.assertIn('3 of 4 batches', self.press(off, 'c').copied[0])
        # A key of the list, not of an issue, is as ever.
        self.press(off, 'K', FakeUI(asked=['1/2']))
        self.assertEqual(self.model.shard, (1, 2))


if __name__ == '__main__':
    unittest.main()
