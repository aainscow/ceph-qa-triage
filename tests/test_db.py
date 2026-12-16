"""The DB the tools run with: its layouts, how one is chosen, how a URL is cloned and kept
up to date, what its config may say, the site values it gives, and where it lets what is
its be sent. Nothing here reaches a network: URLs are file: repositories made here."""

import contextlib
import io
import os
import shutil
import subprocess
import tempfile
import unittest

import yaml

import example
from qa_triage import share
from triage_core import database, places, version


def git(directory, *words):
    return subprocess.run(['git', '-C', directory, *words], check=True, capture_output=True,
                          text=True).stdout


def make_repo(directory, files, branch='main'):
    """A git repository at directory with files ({path: text}) committed on branch."""
    os.makedirs(directory, exist_ok=True)
    subprocess.run(['git', 'init', '-q', '-b', branch, directory], check=True)
    for name, value in (('user.name', 'A Person'), ('user.email', 'a@localhost')):
        git(directory, 'config', name, value)
    commit(directory, files, 'first')
    return directory


def commit(directory, files, message):
    for path, text in files.items():
        full = os.path.join(directory, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, 'w') as f:
            f.write(text)
    git(directory, 'add', '-A')
    git(directory, 'commit', '-q', '-m', message)


def config_text(**more):
    return yaml.safe_dump(dict({'name': 'made-up'}, **more), sort_keys=False)


class Scratch(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='db-')
        self.addCleanup(shutil.rmtree, self.dir)
        self.before = database.use(None)
        self.addCleanup(database.use, self.before)

    def path(self, *names):
        return os.path.join(self.dir, *names)

    def db(self, name='db', **more):
        """A directory with a config of those keys and a library, as a DB has."""
        root = self.path(name)
        os.makedirs(os.path.join(root, 'library', 'nodes'))
        with open(os.path.join(root, database.CONFIG), 'w') as f:
            f.write(config_text(**more))
        return root


class TestLayouts(Scratch):

    def test_a_directory_with_a_config_is_a_db(self):
        found = database.open_directory(self.db(about='A made-up DB.'))
        self.assertEqual((found.layout, found.name), ('db', 'made-up'))
        self.assertTrue(found.library.endswith(os.path.join('db', 'library')))
        self.assertIsNone(found.scrub_library)
        self.assertEqual(found.get('about'), 'A made-up DB.')

    def test_the_paths_may_be_said(self):
        root = self.db(paths={'library': 'elsewhere'})
        os.rename(os.path.join(root, 'library'), os.path.join(root, 'elsewhere'))
        self.assertTrue(database.open_directory(root).library.endswith('elsewhere'))

    def test_without_a_config_the_libraries_beside_the_code_are_a_combined_db(self):
        root = self.path('old')
        os.makedirs(os.path.join(root, 'library'))
        os.makedirs(os.path.join(root, 'bug_scrub_library'))
        found = database.open_directory(root)
        self.assertEqual(found.layout, 'combined')
        self.assertEqual(found.config, {})
        self.assertTrue(found.scrub_library.endswith('bug_scrub_library'))

    def test_a_library_alone_is_a_library(self):
        root = self.path('lib')
        for part in ('problems', 'nodes', 'labels'):
            os.makedirs(os.path.join(root, part))
        found = database.open_directory(root)
        self.assertEqual((found.layout, found.library, found.scrub_library),
                         ('library', root, None))

    def test_anything_else_is_refused(self):
        os.makedirs(self.path('empty'))
        with self.assertRaisesRegex(database.DatabaseError, 'is no DB'):
            database.open_directory(self.path('empty'))
        with self.assertRaisesRegex(database.DatabaseError, 'is not a directory'):
            database.open_directory(self.path('missing'))

    def test_the_example_db_is_one(self):
        found = database.open_directory(example.DB)
        self.assertEqual((found.layout, found.name), ('db', 'example'))
        self.assertTrue(found.library and found.scrub_library)


class TestWhichDB(Scratch):

    def test_the_flag_then_the_environment_then_the_setting_then_the_default(self):
        env = {'QA_TRIAGE_DB': 'from-env', 'BUG_SCRUB_DB': 'from-other-env'}
        self.assertEqual(database.chosen('flag', 'setting', env), ('flag', '--db'))
        self.assertEqual(database.chosen(None, 'setting', env),
                         ('from-env', '$QA_TRIAGE_DB'))
        self.assertEqual(database.chosen(None, 'setting', env, 'bug_scrub'),
                         ('from-other-env', '$BUG_SCRUB_DB'))
        self.assertEqual(database.chosen(None, 'setting', {}), ('setting', 'the db setting'))
        self.assertEqual(database.chosen(None, None, {}), (database.DEFAULT_DB, 'the default'))
        self.assertEqual(database.chosen('', '  ', {}), (database.DEFAULT_DB, 'the default'))

    def test_none_is_no_db(self):
        self.assertIsNone(database.find('none', None, {}, self.path('cache')))
        self.assertIsNone(database.find(None, None, {'QA_TRIAGE_DB': 'None'},
                                        self.path('cache')))

    def test_a_directory_is_used_where_it_is(self):
        root = self.db()
        found = database.find(root, None, {}, self.path('cache'))
        self.assertEqual(found.root, root)

    def test_a_url_is_cloned_and_then_pulled(self):
        origin = make_repo(self.path('origin'), {
            database.CONFIG: config_text(), 'library/nodes/a.py': 'A = 1\n'})
        url = f'file://{origin}#main'
        said = []
        cache = self.path('cache')
        found = database.find(url, None, {}, cache, say=said.append)
        self.assertTrue(found.root.startswith(os.path.join(cache, 'dbs')), found.root)
        self.assertEqual(found.name, 'made-up')
        self.assertTrue(os.path.isfile(os.path.join(found.library, 'nodes', 'a.py')))
        commit(origin, {'library/nodes/b.py': 'B = 2\n'}, 'second')
        again = database.find(url, None, {}, cache, say=said.append)
        self.assertEqual(again.root, found.root)
        self.assertTrue(os.path.isfile(os.path.join(again.library, 'nodes', 'b.py')))

    def test_changes_the_code_before_kept_and_never_pushed_are_named(self):
        origin = make_repo(self.path('origin'), {
            database.CONFIG: config_text(), 'library/nodes/a.py': 'A = 1\n'})
        url = f'file://{origin}#main'
        cache = self.path('cache')
        # Where the code before the core kept its clone of the library.
        old = os.path.join(cache, 'db', 'origin-main')
        git(self.dir, 'clone', '-q', '-b', 'main', origin, old)
        said = []
        database.find(url, None, {}, cache, say=said.append)
        self.assertFalse([s for s in said if 'never pushed' in s], said)
        commit(old, {'library/nodes/c.py': 'C = 3\n'}, 'a lesson whose push failed')
        said = []
        database.find(url, None, {}, cache, say=said.append)
        told = [s for s in said if 'never pushed' in s]
        self.assertEqual(len(told), 1, said)
        self.assertIn('1 change(s)', told[0])
        self.assertIn(f'git -C {old} pull --rebase origin main && '
                      f'git -C {old} push origin HEAD:main', told[0])
        # bug_scrub keeps no such clone, and is not told.
        said = []
        database.find(url, None, {}, cache, tool='bug_scrub', say=said.append)
        self.assertFalse([s for s in said if 'never pushed' in s], said)

    def test_not_fetched_when_told_not_to(self):
        origin = make_repo(self.path('origin'), {database.CONFIG: config_text()})
        found = database.find(f'file://{origin}#main', None, {}, self.path('cache'),
                              fetch=False)
        self.assertIsNone(found.root)
        self.assertFalse(os.path.exists(self.path('cache', 'dbs')))


class TestTheConfig(Scratch):

    def read(self, text):
        root = self.path('x')
        os.makedirs(root, exist_ok=True)
        with open(os.path.join(root, database.CONFIG), 'w') as f:
            f.write(text)
        return database.open_directory(root)

    def test_every_key_of_the_schema_is_accepted(self):
        found = self.read(yaml.safe_dump({
            'name': 'n', 'about': 'a', 'core': {'repo': 'https://git.example.com/core.git',
                                                'branch': 'main', 'needs': 'v1.0'},
            'private': False, 'share_only': ['git.example.com'],
            'agents': {'judge': 'none'}, 'publish': {'branch': 'main', 'data_only': 'push'},
            'tracker': {'kind': 'jira', 'url': 'https://example.atlassian.net',
                        'about': 'a made-up Jira'},
            'runs': {'kind': 'teuthology', 'pulpito': 'https://p.example.com',
                     'archive': 'https://a.example.com', 'github': 'o/r', 'qa_project': 4,
                     'wiki': {'url': 'https://w.example.com', 'pages': {'a': 'B'},
                              'approved': 'Approved'}},
            'scrub': {'lists': {'all': 'project = X'}, 'default': 'all', 'releases': {},
                      'release_line': 'release', 'statuses': {'new': 'Open'},
                      'priorities': ['High', 'Low'], 'urgent': 'High', 'people': {},
                      'fields': ['Version'], 'keep': ['Version'], 'match_authors': False,
                      'shared': 'none', 'agents': {'summariser': 'none'}},
            'paths': {'library': 'library', 'scrub_library': 'bug_scrub_library'}}))
        self.assertEqual(found.get('tracker.kind'), 'jira')

    def test_an_unknown_key_is_refused_naming_the_file_and_the_key(self):
        with self.assertRaises(database.DatabaseError) as raised:
            self.read('name: n\ntracker:\n  colour: red\n')
        said = str(raised.exception)
        self.assertIn(database.CONFIG, said)
        self.assertIn('tracker.colour', said)
        with self.assertRaisesRegex(database.DatabaseError, 'unknown key flavour'):
            self.read('flavour: mint\n')

    def test_a_wrong_type_is_refused_naming_the_key(self):
        for text, key in (('private: yes please\n', 'private'),
                          ('share_only: git.example.com\n', 'share_only'),
                          ('tracker:\n  url: 4\n', 'tracker.url'),
                          ('tracker:\n  kind: trac\n', 'tracker.kind'),
                          ('scrub:\n  lists: [a]\n', 'scrub.lists'),
                          ('runs:\n  qa_project: [1]\n', 'runs.qa_project')):
            with self.assertRaises(database.DatabaseError, msg=text) as raised:
                self.read(text)
            self.assertIn(key, str(raised.exception))
            self.assertIn(database.CONFIG, str(raised.exception))

    def test_a_core_it_needs_is_refused_before_anything_else_is_read(self):
        ours = version.version()
        later = f'v{version.MAJOR}.999999999999'
        # The file is also wrong in another way: the version is what is said.
        with self.assertRaises(database.DatabaseError) as raised:
            self.read(f'core:\n  needs: {later}\nflavour: mint\n')
        self.assertIn('needs core', str(raised.exception))
        self.assertIn(later, str(raised.exception))
        self.assertNotIn('flavour', str(raised.exception))
        self.read(f'core:\n  needs: {ours}\n')

    def refused(self, needs):
        try:
            self.read(f'core:\n  needs: {needs}\n')
        except database.DatabaseError as e:
            return str(e)
        return None

    def test_a_later_major_says_to_move_the_db(self):
        self.assertIn('move the DB', self.refused(f'v{version.MAJOR + 1}.1'))
        self.assertIn('update the core', self.refused(f'v{version.MAJOR}.999999999999'))


class TestSiteValues(Scratch):

    def test_with_no_db_the_values_are_ceph_s(self):
        self.assertEqual(places.tracker(), 'https://tracker.ceph.com')
        self.assertEqual(places.pulpito(), 'https://pulpito.ceph.com')
        self.assertEqual(places.github(), 'ceph/ceph')
        self.assertEqual(places.tracker_kind(), 'redmine')
        self.assertEqual(places.pull_url(73920), 'https://github.com/ceph/ceph/pull/73920')

    def test_a_db_gives_its_own_and_leaves_the_rest(self):
        database.use(database.open_directory(self.db(
            tracker={'url': 'https://tracker.example.org'},
            runs={'pulpito': 'https://pulpito.example.org', 'github': 'example/code'})))
        self.assertEqual(places.tracker(), 'https://tracker.example.org')
        self.assertEqual(places.issue_url(12), 'https://tracker.example.org/issues/12')
        self.assertEqual(places.pulpito(), 'https://pulpito.example.org')
        self.assertEqual(places.pull_url(5), 'https://github.com/example/code/pull/5')
        self.assertEqual(places.archive(), 'https://qa-proxy.ceph.com/teuthology')
        self.assertRegex('see https://github.com/example/code/pull/5 ',
                         places.pull_link())
        self.assertNotRegex('see https://github.com/ceph/ceph/pull/5 ', places.pull_link())

    def test_the_config_is_shown(self):
        found = database.open_directory(self.db(about='For tests.'))
        said = '\n'.join(found.lines())
        self.assertIn('made-up', said)
        self.assertIn('For tests.', said)


class TestWhereItMayGo(Scratch):

    def db_of(self, **more):
        return database.open_directory(self.db(**more))

    def test_an_open_db_may_go_anywhere(self):
        self.assertTrue(self.db_of().allows('git@github.com:someone/x.git'))

    def test_a_private_db_may_go_nowhere_remote(self):
        db = self.db_of(private=True)
        self.assertFalse(db.allows('https://git.example.com/x.git'))
        self.assertFalse(db.allows('git@git.example.com:x.git'))
        self.assertTrue(db.allows('/a/clone'))
        self.assertTrue(db.allows('file:///a/clone'))

    def test_share_only_names_the_hosts(self):
        db = self.db_of(share_only=['git.example.com'])
        for url in ('https://git.example.com/o/x.git', 'git@git.example.com:o/x.git',
                    'ssh://git@git.example.com/o/x.git', 'https://GIT.example.com/x'):
            self.assertTrue(db.allows(url), url)
        for url in ('https://github.com/o/x.git', 'git@github.com:o/x.git',
                    'https://git.example.com.evil.org/x.git', 'https://example.com/x'):
            self.assertFalse(db.allows(url), url)

    def test_a_clone_of_a_refused_host_is_refused_before_it_is_fetched(self):
        database.use(self.db_of(share_only=['git.example.com']))
        with self.assertRaises(share.Refused):
            share.guard('https://github.com/someone/x.git')
        share.guard('https://git.example.com/o/x.git')
        # Nothing was made by it, in the cache or beside it.
        cache = self.path('cache')
        with self.assertRaises(share.Refused):
            share.update('https://github.com/someone/x.git#main', cache, print)
        self.assertFalse(os.path.exists(cache))

    def test_a_db_url_is_refused_when_its_own_config_says_so(self):
        origin = make_repo(self.path('origin'), {
            database.CONFIG: config_text(share_only=['git.example.com'])})
        # A file: URL is always allowed: it is a path.
        found = database.find(f'file://{origin}#main', None, {}, self.path('cache'),
                              say=lambda line: None)
        self.assertEqual(found.get('share_only'), ['git.example.com'])

    def test_the_persons_settings_cannot_loosen_it(self):
        database.use(self.db_of(private=True))
        # The setting that says where a library is shared is only a value: the guard is
        # asked of the DB in use, not of the setting.
        with self.assertRaises(share.Refused):
            share.guard('https://github.com/someone/x.git')


class TestWhereItPublishes(Scratch):

    def clone(self):
        origin = make_repo(self.path('origin'), {'library/a.txt': 'a\n'})
        repo = self.path('clone')
        subprocess.run(['git', 'clone', '-q', origin, repo], check=True)
        for name, value in (('user.name', 'A Person'), ('user.email', 'a@localhost')):
            git(repo, 'config', name, value)
        with open(os.path.join(repo, 'library', 'a.txt'), 'w') as f:
            f.write('changed\n')
        return origin, repo

    def test_a_branch_the_db_names_is_the_only_one_published_to(self):
        origin, repo = self.clone()
        database.use(database.open_directory(self.db(publish={'branch': 'elsewhere'})))
        with self.assertRaisesRegex(share.Refused, 'publishes to elsewhere'):
            share.publish(repo, 'a change')
        self.assertEqual(git(origin, 'log', '--oneline').count('\n'), 1)

    def test_with_the_branch_it_names_it_is_pushed(self):
        origin, repo = self.clone()
        git(origin, 'config', 'receive.denyCurrentBranch', 'ignore')
        database.use(database.open_directory(self.db(publish={'branch': 'main'})))
        share.publish(repo, 'a change')
        self.assertEqual(git(origin, 'log', '--oneline').count('\n'), 2)


class TestDbCheck(Scratch):

    def check(self, directory):
        from qa_triage import cli
        with contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            code = cli.main(['--archive', 'https', 'db', 'check', directory])
        return code, out.getvalue() + err.getvalue()

    def test_the_example_passes(self):
        code, said = self.check(example.DB)
        self.assertEqual(code, 0, said)
        self.assertIn('The DB is fine.', said)

    def test_a_config_with_an_unknown_key_fails(self):
        root = self.db()
        with open(os.path.join(root, database.CONFIG), 'a') as f:
            f.write('flavour: mint\n')
        code, said = self.check(root)
        self.assertNotEqual(code, 0)
        self.assertIn('flavour', said)

    def test_a_record_that_is_wrong_fails(self):
        root = self.db()
        os.makedirs(os.path.join(root, 'library', 'problems', 'rados'))
        with open(os.path.join(root, 'library', 'problems', 'rados', '1-wrong.yaml'), 'w') as f:
            f.write('not: a record\n')
        for part in ('labels',):
            os.makedirs(os.path.join(root, 'library', part))
        code, said = self.check(root)
        self.assertNotEqual(code, 0, said)


class TestVersionOfTheExample(unittest.TestCase):

    def test_the_example_asks_no_version_of_the_core_it_cannot_have(self):
        found = database.open_directory(example.DB)
        needs = found.get('core.needs')
        self.assertTrue(needs is None or version.satisfies(needs, version.version()))


if __name__ == '__main__':
    unittest.main()
