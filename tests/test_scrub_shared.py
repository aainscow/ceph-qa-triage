"""A scrub shared through git: one person extracts a list, commits and pushes it, and
another pulls it and reviews the same list, equally split, reading no tracker. The
repositories are local ones: nothing here reaches a real site."""

import argparse
import contextlib
import datetime
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from triage_core import agents, database, learned

from bug_scrub import cli, scrub, screen, settings, shared, snapshot

from test_scrub import NAMES, TAKEN, FakeTracker, FakeUI, issue


def git(where, *args):
    return subprocess.run(['git', '-C', where, *args], capture_output=True, text=True,
                          check=True).stdout.strip()


class TestShared(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='bug_scrub-shared-')
        self.addCleanup(shutil.rmtree, self.root)
        separate = learned.separate()
        separate.__enter__()
        self.addCleanup(separate.__exit__, None, None, None)
        self.remote = os.path.join(self.root, 'remote.git')
        subprocess.run(['git', 'init', '-q', '--bare', self.remote], check=True)
        self.a, self.b = (self.clone(who) for who in ('a', 'b'))
        issues = os.path.join(self.root, 'cache-a', 'issues')
        self.results = [scrub.explain(snapshot.write(issues, issue(number=n), {}, NAMES, TAKEN))
                        for n in (1001, 1002, 1003, 1004, 1005, 1006, 1007)]
        self.saved = os.path.join(self.root, 'cache-a', 'scrubs', 'rados')
        scrub.save(self.results, self.saved, '2026-12-08T09:00:00Z',
                   last={'day': '2026-12-01', 'why': 'as you gave it'})
        self.team = os.path.join(self.root, 'developers-36.json')
        with open(self.team, 'w') as f:
            json.dump({'read': '2026-12-08', 'developers': [
                {'login': 'a-dev', 'name': 'A Dev', 'merged': 3}]}, f)

    def clone(self, who):
        where = os.path.join(self.root, who)
        subprocess.run(['git', 'clone', '-q', self.remote, where], check=True,
                       capture_output=True)
        git(where, 'config', 'user.name', f'Person {who}')
        git(where, 'config', 'user.email', f'{who}@localhost')
        return where

    def extract(self, **more):
        return shared.extract(self.saved, self.a, 'rados', self.team, push_it=True,
                              count=len(self.results), last={'day': '2026-12-01'}, **more)

    def test_one_extracts_and_another_reviews_the_same_list(self):
        said = self.extract()
        self.assertTrue(said[0].startswith(f'rados: 7 issues, in {self.a}/rados, committed as '))
        self.assertEqual(said[1], 'Pushed: the scrub\'s people pull it, and their review '
                                  'opens it.')
        self.assertIn('rados: 7 issues as read now; the bug scrub before: 2026-12-01',
                      git(self.a, 'log', '-1', '--format=%s'))
        # The snapshots go with it, named within it, all text.
        with open(os.path.join(self.a, 'rados', shared.FILE)) as f:
            kept = json.load(f)
        self.assertTrue(all(r['where'].startswith('issues/') for r in kept['results']))
        self.assertTrue(os.path.isfile(os.path.join(self.a, 'rados', kept['results'][0]['where'],
                                                    snapshot.MAIN)))
        # Another person pulls it, and has the same scrub, as of the same moment, read
        # from their clone: nothing is read from the tracker.
        mine = os.path.join(self.root, 'cache-b', 'scrubs', 'rados')
        said = shared.opened(self.b, 'rados', mine)
        self.assertTrue(said[0].startswith('rados as read on 2026-12-08 09:00, shared in '))
        theirs = scrub.again(mine)
        self.assertEqual([(r.issue.id, r.action) for r in theirs],
                         [(r.issue.id, r.action) for r in scrub.again(self.saved)])
        self.assertTrue(all(r.where.startswith(self.b) for r in theirs))
        self.assertEqual((scrub.last(mine), scrub.last_scrub_kept(mine)),
                         ('2026-12-08T09:00:00Z', {'day': '2026-12-01', 'why': 'as you gave it'}))
        self.assertEqual([d.login for d in shared.team(self.b, 'rados')], ['a-dev'])
        # The same again: nothing to commit.
        self.assertIn('nothing to commit', self.extract()[0])

    def test_what_cannot_be_shared_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'has no scrub of rados yet'):
            shared.take(self.b, 'rados', os.path.join(self.root, 'mine'))
        with self.assertRaisesRegex(ValueError, 'is not a clone of a git repository'):
            shared.check(os.path.join(self.root, 'cache-a'))
        # A site's tool keeps its scrubs where it says.
        with self.assertRaisesRegex(ValueError, 'which this tool may not share a scrub in'):
            self.extract(allowed=lambda url: 'github.example.com' in url)
        self.assertFalse(os.path.exists(os.path.join(self.a, 'rados')))
        self.assertEqual((shared.of('none'), shared.of(''), shared.of(self.a)),
                         (None, None, self.a))

    def test_a_shared_scrub_is_split_equally(self):
        part = [[r.issue.id for r in scrub.split(self.results, (k, 3), equal=True)]
                for k in (1, 2, 3)]
        self.assertEqual([len(p) for p in part], [3, 2, 2])
        self.assertEqual(sorted(sum(part, [])), [r.issue.id for r in self.results])
        # Not shared, it is by number alone, as before.
        self.assertEqual([r.issue.id for r in scrub.split(self.results, (1, 3))],
                         [1002, 1005])
        self.assertEqual(len(scrub.split(self.results, None)), 7)

    def test_k_changes_the_shard_reading_nothing_and_is_kept(self):
        self.extract()
        mine = os.path.join(self.root, 'cache-b', 'scrubs', 'rados')
        shared.opened(self.b, 'rados', mine)
        rescrubbed = []
        model = screen.Model(scrub.again(mine), 'rados', mine, FakeTracker(),
                             rescrub=rescrubbed.append, shared=self.b)
        self.assertEqual(len(model.results), 7)
        ui = FakeUI(asked=['2/3'])
        model.set_shard(ui, None)
        self.assertEqual((len(model.results), model.title()), (2, 'bug_scrub review  rados  '
                                                                  'shard 2 of 3'))
        self.assertEqual(ui.said, ['Shard 2 of 3: 2 of the 7 issues (equal parts: everyone has '
                                   'the same shared scrub).'])
        # The next review keeps it; empty is all of it again; nonsense changes nothing.
        again = screen.Model(scrub.again(mine), 'rados', mine, FakeTracker(), shared=self.b)
        self.assertEqual(again.shard, (2, 3))
        again.set_shard(FakeUI(asked=['9/3']), None)
        self.assertEqual(again.shard, (2, 3))
        again.set_shard(FakeUI(asked=['']), None)
        self.assertEqual((again.shard, len(again.results)), (None, 7))
        # r pulls the shared scrub again, reading no tracker.
        ui = FakeUI(yes=False)
        model.again(ui, None)
        self.assertEqual(ui.shown[0][0], 'Pull the shared scrub again?')
        self.assertIn(('r', 'pull the shared scrub again'),
                      [(k, what) for k, what, _ in model.keys()])

    def test_extract_and_run_from_the_command_line(self):
        config = os.path.join(self.root, 'config.yaml')
        found = settings.Settings('bug_scrub', cli.SETTINGS, config, {})
        args = argparse.Namespace(into=self.a, settings=found, list='rados', push=True,
                                  cache=os.path.join(self.root, 'cache-a'), since=None,
                                  limit=None)
        out = io.StringIO()
        with mock.patch.object(cli, 'run', lambda a: (self.results, None,
                                                      os.path.join(self.saved, 'results.json'))):
            self.assertEqual(cli.extract(args, out), 0)
        self.assertIn('committed as', out.getvalue())
        found.set('shared', 'none')
        args.into = None
        with self.assertRaisesRegex(ValueError, 'extract needs where to share the scrub'):
            cli.extract(args)
        # Another runs the list, shared: the clone's scrub, split equally, no tracker read.
        env = {'BUG_SCRUB_CONFIG': config}
        with mock.patch.dict(os.environ, env), mock.patch.object(agents, 'PROMPTS', ''), \
                contextlib.redirect_stdout(io.StringIO()) as said, \
                contextlib.redirect_stderr(io.StringIO()) as told:
            self.assertEqual(cli.main(['--cache', os.path.join(self.root, 'cache-b'), 'run',
                                       'rados', '--shared', self.b, '--shard', '1/3']), 0)
        self.assertIn('rados as read on 2026-12-08 09:00, shared in', told.getvalue())
        self.assertIn('Shard 1 of 3: 3 of the 7 issues, one of equal parts of the shared scrub.',
                      told.getvalue())
        # --since or --fresh read the tracker, for the person alone.
        for given in ({'since': '2026-11-01'}, {'fresh': True}):
            asked = argparse.Namespace(**dict({'settings': found, 'cache': self.root}, **given))
            self.assertIsNone(cli.open_shared(asked, 'rados', os.path.join(self.root, 'x')))
        # The setting: a directory, a repository's URL, or none.
        found.set('shared', self.b)
        self.assertEqual(found.value('shared'), self.b)
        with self.assertRaisesRegex(ValueError, 'is not a directory, nor a repository'):
            found.set('shared', os.path.join(self.root, 'nowhere'))
        found.set('shared', 'git@github.com:someone/scrubs.git#scrubs')
        found.set('shared', 'none')
        self.assertIsNone(shared.of(found.value('shared')))
        # By default nowhere, unless the DB says: a place of its own, or db, the scrubs
        # branch of the DB's own repository.
        found.set('shared', None)
        self.assertEqual(found.where('shared'), ('none', 'its default'))
        for says, want in (('https://git.example.com/o/scrubs.git#scrubs',
                            'https://git.example.com/o/scrubs.git#scrubs'),
                           ('db', 'git@git.example.com:o/db.git#scrubs'), ('none', 'none')):
            root = os.path.join(self.root, 'a-db')
            shutil.rmtree(root, ignore_errors=True)
            os.makedirs(os.path.join(root, 'library'))
            subprocess.run(['git', 'init', '-q', root], check=True)
            git(root, 'remote', 'add', 'origin', 'git@git.example.com:o/db.git')
            with open(os.path.join(root, 'qa-triage-db.yaml'), 'w') as f:
                f.write(f'name: made-up\nscrub:\n  shared: {says}\n')
            before = database.use(database.open_directory(root))
            self.addCleanup(database.use, before)
            again = settings.Settings('bug_scrub', cli.settings_for(),
                                      os.path.join(self.root, 'c.yaml'), {})
            self.assertEqual(again.where('shared'), (want, 'its default'))
        # Where it may go is checked, with the DB's share_only, before anything is fetched.
        database.use(None)

    def test_the_scrubs_branch_the_tool_keeps_a_clone_of(self):
        url = f'file://{self.remote}#scrubs'
        where = shared.place(url, os.path.join(self.root, 'cache-b'))
        self.assertEqual(where, (os.path.join(self.root, 'cache-b', 'shared', 'remote-scrubs'),
                                 f'file://{self.remote}', 'scrubs'))
        self.assertEqual(shared.place('https://github.com/o/r.git', '/c').branch, 'scrubs')
        # The same repository, as the tool's own clone names it, over ssh.
        git(self.a, 'remote', 'add', 'gh', 'git@github.com:Some-One/Scrubs.git')
        self.assertEqual(shared.home(self.a, 'https://github.com/some-one/scrubs'),
                         'git@github.com:Some-One/Scrubs.git')
        self.assertEqual(shared.home(self.a, 'https://github.com/other/x.git'),
                         'https://github.com/other/x.git')
        config = os.path.join(self.root, 'config.yaml')
        found = settings.Settings('bug_scrub', cli.SETTINGS, config, {})
        found.set('shared', url)
        mine = os.path.join(self.root, 'cache-b', 'scrubs', 'rados')
        reader = argparse.Namespace(settings=found, cache=os.path.join(self.root, 'cache-b'))
        # Before the first extract: no branch yet, and the tracker is read.
        told = io.StringIO()
        self.assertIsNone(cli.open_shared(reader, 'rados', mine, told))
        self.assertIn(f'no shared scrub of rados: file://{self.remote} has no branch scrubs '
                      'yet: the tracker is read', told.getvalue())
        # The first extract begins the branch, in a clone of its own, and pushes it.
        args = argparse.Namespace(into=None, settings=found, list='rados', push=True,
                                  cache=os.path.join(self.root, 'cache-a'), since=None,
                                  limit=None)
        out = io.StringIO()
        with mock.patch.object(cli, 'run', lambda a: (self.results, None,
                                                      os.path.join(self.saved, 'results.json'))):
            self.assertEqual(cli.extract(args, out), 0)
        self.assertIn('Pushed', out.getvalue())
        self.assertIn('rados/scrub.json', git(self.remote, 'ls-tree', '-r', '--name-only',
                                              'scrubs'))
        self.assertEqual(git(self.remote, 'branch', '--list', 'scrubs'), 'scrubs')
        # Everyone's review: the tool clones that branch, alone, and opens its scrub.
        told = io.StringIO()
        self.assertEqual(cli.open_shared(reader, 'rados', mine, told), where.directory)
        self.assertIn(f'shared in file://{self.remote} (', told.getvalue())
        self.assertEqual(git(where.directory, 'branch', '--show-current'), 'scrubs')
        self.assertEqual(len(scrub.again(mine)), 7)
        # Some days later, it says how old it is.
        said = shared.opened(where, 'rados', mine, today=datetime.date(2026, 12, 20))
        self.assertIn('It was read 12 days ago: extract reads it again', said[-1])
        # A clone the person keeps that has no scrub of the list is said so.
        found.set('shared', self.b)
        with self.assertRaisesRegex(ValueError, 'has no scrub of rados yet'):
            cli.open_shared(reader, 'rados', mine, io.StringIO())


if __name__ == '__main__':
    unittest.main()
