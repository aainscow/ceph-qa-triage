"""bug_scrub on a DB that says its tracker is a Jira: the site, lists, releases and
people are the DB's, never the core's. Everything is made up: the site is
example.atlassian.net, its statuses, people and lists are invented here, and the site's
answers come from fakes."""

import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import example
from test_db import Scratch, config_text, git, make_repo
from test_jira import SITE, FakeJira, raw_issue

from bug_scrub import cli, profile, scrub, settings, site
from bug_scrub.tree import core
from triage_core import database, learned, places

PRIORITIES = [{'id': '1', 'name': 'Blocker'}, {'id': '2', 'name': 'Major'},
              {'id': '3', 'name': 'Minor'}]
SCRUB = {
    'lists': {'open': 'project = PROJ AND resolution = Unresolved',
              'later': '"Target Version" = 9.3'},
    'default': 'open', 'releases': {'open': '9.2', 'later': '9.3'},
    'release_line': 'release of the list',
    'statuses': {'new': 'New', 'assigned': 'Assigned'},
    'priorities': ['Blocker', 'Major', 'Minor'], 'urgent': 'Blocker',
    'fields': ['Target Version', 'Severity'], 'keep': ['Target Version'],
    'match_authors': False, 'shared': 'none',
}


class FakeGitHub:
    def pull(self, number):
        return {'number': number, 'title': 'osd: fix', 'state': 'open', 'draft': False,
                'created': '2026-11-21T00:00:00Z', 'updated': '2026-11-30T00:00:00Z',
                'merged': '', 'closed': '', 'base': 'main', 'author': 'someone',
                'labels': ['core'], 'merge_commit': '', 'mergeable': 'clean',
                'requested': [], 'body': 'Fixes: an OSD crash'}

    def reviews(self, number):
        return []

    def comments(self, number):
        return []


class JiraSite(FakeJira):
    """The made-up Jira: three priorities, two statuses, two fields."""

    def __init__(self, issues):
        super().__init__({
            'rest/api/2/serverInfo': {'deploymentType': 'Cloud', 'version': '1001.0.0'},
            'rest/api/2/myself': {'displayName': 'Sam Example'},
            'rest/api/2/priority': PRIORITIES,
            'rest/api/2/issuetype': [{'id': '1', 'name': 'Bug'}],
            'rest/api/2/status': [{'id': '1', 'name': 'New'}, {'id': '2', 'name': 'Assigned'}],
            'rest/api/2/field': [{'id': 'customfield_10100', 'name': 'Target Version',
                                  'schema': {'type': 'option'}}],
            'rest/api/2/search/jql': lambda q: {'issues': list(self.issues.values()),
                                                'isLast': True}})
        self.issues = {i['key']: i for i in issues}
        for key, raw in self.issues.items():
            self.routes[f'rest/api/2/issue/{key}'] = raw
            self.routes[f'rest/api/2/issue/{key}/remotelink'] = [
                {'object': {'url': 'https://github.com/ceph/ceph/pull/7', 'title': 'fix'}}]


class JiraDB(Scratch):
    """A DB made here that says its tracker is a Jira."""

    def setUp(self):
        super().setUp()
        # bug_scrub's nodes are loaded apart from qa_triage's, which other tests use.
        separate = learned.separate()
        separate.__enter__()
        self.addCleanup(separate.__exit__, None, None, None)
        self.cache = self.path('cache')
        os.makedirs(self.cache)
        self.profile = profile.current
        self.addCleanup(profile.use, self.profile)
        self.tracker = scrub.TRACKER
        self.addCleanup(setattr, scrub, 'TRACKER', self.tracker)
        root = self.path('jira-db')
        shutil.copytree(example.DB, root)
        with open(os.path.join(root, database.CONFIG), 'w') as f:
            f.write(config_text(tracker={'kind': 'jira', 'url': SITE,
                                         'about': 'a made-up Jira'}, scrub=SCRUB))
        self.found = database.open_directory(root)
        database.use(self.found)
        core.use(os.path.join(self.found.scrub_library, 'nodes'))
        self.site = JiraSite([raw_issue('PROJ-11'), raw_issue('PROJ-12')])

    def args(self, **more):
        return argparse.Namespace(**dict(dict(
            list='open', cache=self.cache, again=False, since=None, limit=None, release=None,
            qa_library=None, settings=None), **more))


class TestTheSite(JiraDB):

    def test_the_db_says_which_tracker_and_which_lists(self):
        self.assertTrue(site.is_jira())
        self.assertEqual(places.tracker(), SITE)
        self.assertEqual(sorted(site.lists()), ['later', 'open'])
        self.assertEqual(site.default_list(), 'open')
        self.assertEqual(site.list_of('later')[1], '"Target Version" = 9.3')
        # Nothing of Ceph's tracker is left in it.
        self.assertNotIn('rados', site.lists())
        self.assertEqual(site.about(self.args()), {'release of the list': '9.2'})
        self.assertEqual(site.about(self.args(release='9.2z1')),
                         {'release of the list': '9.2z1'})
        self.assertEqual(site.about(self.args(list='project = X')), {})

    def test_its_profile_is_the_dbs_and_narrowed_to_the_sites_priorities(self):
        chosen = site.profile_of([{'id': '1', 'name': 'Blocker'}, {'id': '2', 'name': 'Minor'}])
        self.assertEqual(chosen.priorities, ('Blocker', 'Minor'))
        self.assertEqual(chosen.urgent, 'Blocker')
        self.assertEqual(chosen.statuses, SCRUB['statuses'])
        self.assertFalse(chosen.quiet_tags)

    def test_what_the_db_leaves_out_of_a_jira_is_none(self):
        database.use(None)
        with open(os.path.join(self.found.root, database.CONFIG), 'w') as f:
            f.write(config_text(tracker={'kind': 'jira', 'url': SITE}))
        database.use(database.open_directory(self.found.root))
        self.assertEqual(site.lists(), {})
        chosen = site.profile_of()
        self.assertEqual((chosen.statuses, chosen.priorities, chosen.urgent), ({}, (), ''))


class TestCommands(JiraDB):

    def test_check_says_what_the_site_has_against_the_db(self):
        out = io.StringIO()
        self.assertEqual(cli.check(self.args(), out, self.site.jira()), 0)
        said = out.getvalue()
        self.assertIn(f'{SITE}: Jira, Cloud', said)
        self.assertIn("The key is Sam Example's.", said)
        self.assertIn('Priorities, highest first: Blocker, Major, Minor', said)
        self.assertIn('Statuses (2): Assigned, New', said)
        self.assertIn('  Target Version: customfield_10100, option', said)
        self.assertIn('  Severity: not on the site', said)
        self.assertIn('List open: about 32 issues', said)
        self.assertIn('List later: about 32 issues', said)
        self.assertIn('PROJ-11, the first of open: New, Major', said)

    def test_check_without_a_key(self):
        out = io.StringIO()
        self.assertEqual(cli.check(self.args(), out, self.site.jira(None)), 2)
        self.assertIn('No Jira key', out.getvalue())

    def test_a_status_the_site_lacks_is_said(self):
        self.site.routes['rest/api/2/status'] = [{'id': '1', 'name': 'New'}]
        out = io.StringIO()
        cli.check(self.args(), out, self.site.jira())
        self.assertIn("the DB names the status 'Assigned' (assigned), which the site does "
                      "not have", out.getvalue())

    def test_run_snapshots_each_issue_with_the_dbs_release(self):
        results, tracker, saved = cli.run(self.args(), jira_site=self.site.jira(),
                                          github=FakeGitHub())
        self.assertEqual(sorted(r.issue.id for r in results), ['PROJ-11', 'PROJ-12'])
        first = next(r for r in results if r.issue.id == 'PROJ-11')
        with open(os.path.join(first.where, 'issue.txt')) as f:
            self.assertIn('release of the list: 9.2\n', f.read())
        self.assertEqual(profile.current.urgent, 'Blocker')
        with open(saved) as f:
            self.assertEqual(len(json.load(f)['results']), 2)
        # Reading sent nothing but a count of each list.
        self.assertEqual({m for m, _, _, _ in self.site.sent}, {'POST'})
        again, _, _ = cli.run(self.args(again=True), jira_site=self.site.jira(),
                              github=FakeGitHub())
        self.assertEqual(len(again), 2)

    def test_a_release_given_is_the_lists_release(self):
        results, _, _ = cli.run(self.args(release='9.2z1'), jira_site=self.site.jira(),
                                github=FakeGitHub())
        with open(os.path.join(results[0].where, 'issue.txt')) as f:
            self.assertIn('release of the list: 9.2z1\n', f.read())

    def test_review_works_through_the_results(self):
        results, tracker, _ = cli.run(self.args(), jira_site=self.site.jira(),
                                      github=FakeGitHub())
        out = io.StringIO()
        review = cli.Review(results, tracker, io.StringIO('summary\nquit\n'), out)
        review.cmdloop()
        self.assertIn('PROJ-1', out.getvalue())

    def test_show_one_issue(self):
        out = io.StringIO()
        cli.show(self.args(issue=f'{SITE}/browse/PROJ-12'), jira_site=self.site.jira(),
                 github=FakeGitHub(), out=out)
        said = out.getvalue()
        self.assertIn('PROJ-12', said)
        self.assertIn(f'{SITE}/browse/PROJ-12', said)

    def test_nothing_is_read_without_a_key(self):
        with self.assertRaisesRegex(ValueError, 'no Jira key'):
            cli.run(self.args(), jira_site=self.site.jira(None), github=FakeGitHub())


class TestSharing(JiraDB):

    def make_clone(self, remote):
        repo = self.path('clone')
        subprocess.run(['git', 'init', '-q', repo], check=True)
        for name, value in (('user.name', 'A Person'), ('user.email', 'a@localhost')):
            git(repo, 'config', name, value)
        git(repo, 'remote', 'add', 'origin', remote)
        return repo

    def reconfigure(self, **more):
        database.use(None)
        with open(os.path.join(self.found.root, database.CONFIG), 'w') as f:
            f.write(config_text(tracker={'kind': 'jira', 'url': SITE},
                                scrub=dict(SCRUB, **{}), **more))
        database.use(database.open_directory(self.found.root))

    def extract_args(self, into, **more):
        found = settings.Settings('bug_scrub', cli.settings_for(), self.path('c.yaml'), {})
        return argparse.Namespace(**dict(dict(
            into=into, settings=found, list='open', push=False, cache=self.cache, since=None,
            limit=None, release=None), **more))

    def test_a_place_the_db_does_not_share_with_is_refused_before_anything_is_read(self):
        self.reconfigure(share_only=['git.example.com'])
        ran = []
        with mock.patch.object(cli, 'run', lambda *a, **k: ran.append(a)), \
                mock.patch.object(cli.shared, 'ready', side_effect=AssertionError('fetched')):
            for into in ('https://github.com/someone/scrubs.git#scrubs',
                         'git@github.com:someone/scrubs.git#scrubs'):
                with self.assertRaisesRegex(ValueError, 'lets a scrub be shared'):
                    cli.extract(self.extract_args(into))
            # A clone whose remote is another host is refused as well.
            repo = self.make_clone('git@github.com:someone/scrubs.git')
            with self.assertRaises(ValueError):
                cli.extract(self.extract_args(repo))
        self.assertEqual(ran, [])
        self.assertFalse(os.path.exists(os.path.join(self.cache, 'shared')))

    def test_a_listed_host_and_a_path_are_allowed(self):
        self.reconfigure(share_only=['git.example.com'])
        cli.allowed(cli.shared.place('https://git.example.com/o/scrubs.git#scrubs',
                                     self.cache))
        cli.allowed(cli.shared.place(self.make_clone('git@git.example.com:o/scrubs.git'),
                                     self.cache))

    def test_a_scrub_is_extracted_to_a_listed_place(self):
        self.reconfigure(share_only=['git.example.com'])
        repo = self.make_clone('git@git.example.com:o/scrubs.git')
        saved = scrub.save([], os.path.join(self.cache, 'scrubs', 'open'),
                           last={'day': '2026-12-01'})
        with mock.patch.object(cli, 'run', lambda a, jira_site=None: ([], None, saved)):
            out = io.StringIO()
            self.assertEqual(cli.extract(self.extract_args(repo), out), 0)
        self.assertIn('open: 0 issues', out.getvalue())
        self.assertTrue(os.path.isfile(os.path.join(repo, 'open', 'scrub.json')))


    def test_a_feature_request_is_not_pushed_off_the_hosts_the_db_shares_with(self):
        public = self.make_clone('https://github.com/someone/the-core.git')
        self.reconfigure(share_only=['git.example.com'])
        why = cli.request_refused(public)
        self.assertIn('shares only with git.example.com', why)
        inside = self.path('inside')
        os.rename(public, inside)
        git(inside, 'remote', 'set-url', 'origin', 'git@git.example.com:team/the-core.git')
        self.assertIsNone(cli.request_refused(inside))
        self.reconfigure()
        git(inside, 'remote', 'set-url', 'origin', 'https://github.com/someone/the-core.git')
        self.assertIsNone(cli.request_refused(inside))


class TestSettingsOfTheDB(JiraDB):

    def test_the_agents_the_db_names_are_below_the_persons_settings(self):
        database.use(None)
        with open(os.path.join(self.found.root, database.CONFIG), 'w') as f:
            f.write(config_text(
                tracker={'kind': 'jira', 'url': SITE}, scrub=dict(
                    SCRUB, agents={'summariser': 'claude:sonnet+files'})))
        database.use(database.open_directory(self.found.root))
        path = os.path.join(self.cache, 'config.yaml')
        args = argparse.Namespace(list=None, judge=None, analyst=None, summariser=None)
        found = settings.of_args('bug_scrub', cli.settings_for(), args, path=path, environ={})
        self.assertEqual(found.agent('summariser').name, 'claude:sonnet+files')
        self.assertIsNone(found.agent('judge'))
        again = settings.of_args('bug_scrub', cli.settings_for(),
                                 argparse.Namespace(summariser='none'), path=path, environ={})
        self.assertIsNone(again.agent('summariser'))

    def test_the_core_alone_names_no_agent(self):
        database.use(None)
        found = settings.of_args('bug_scrub', cli.settings_for(), argparse.Namespace(),
                                 path=os.path.join(self.cache, 'c.yaml'), environ={})
        self.assertEqual([found.agent(n) for n in ('judge', 'analyst', 'summariser')],
                         [None, None, None])


if __name__ == '__main__':
    unittest.main()
