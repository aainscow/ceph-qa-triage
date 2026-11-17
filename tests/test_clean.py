"""qa_triage's cleaning up (clean.py). Every place is a temporary folder, and HOME is
one too: nothing here may reach the real cache, ~/.claude, ~/.bob or the ceph clone."""

import contextlib
import fcntl
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from qa_triage import checkout, cli, clean, share

import fakes
from fakes import RUN

RUN2 = 'someone-2026-09-01_10:00:00-rados-wip-other-main-distro-default-trial'
GIT_ENV = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
               GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.invalid',
               GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_SYSTEM='/dev/null')


def git(directory, *args):
    p = subprocess.run(['git', '-C', directory, *args], capture_output=True, text=True,
                       env=GIT_ENV)
    assert p.returncode == 0, p.stderr
    return p.stdout.strip()


def write(path, text='x' * 100, old=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)
    if old is not None:
        stamp = time.time() - old * 86400
        os.utime(path, (stamp, stamp))
    return path


def age(path, days):
    stamp = time.time() - days * 86400
    for here, folders, files in os.walk(path):
        for name in folders + files:
            os.utime(os.path.join(here, name), (stamp, stamp), follow_symlinks=False)
    os.utime(path, (stamp, stamp))


class Computer(unittest.TestCase):
    """A home folder with a cache, a ceph clone, Claude's chats and Bob's, all in a
    temporary folder."""

    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix='qa_triage-clean-'))
        patcher = mock.patch.dict(os.environ, {'HOME': self.root})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(subprocess.run, ['rm', '-rf', self.root])
        self.home = self.root
        self.cache = os.path.join(self.root, '.cache', 'qa_triage')
        self.worktrees = os.path.join(self.cache, 'worktrees')
        self.ceph = os.path.join(self.root, 'git', 'ceph')
        self.where = clean.Where(self.cache, self.worktrees, self.ceph, self.home)
        self.said = []
        self.say = self.said.append
        self.make_cache()
        self.make_git()
        self.make_claude()
        self.make_bob()

    # The cache.

    def make_cache(self):
        c = self.cache
        for run, old in ((RUN, 40), (RUN2, 5)):
            write(f'{c}/{run}/1/teuthology.log', old=old)
            write(f'{c}/runs/{run}/results.json', old=old)
            write(f'{c}/runs/{run}/judge/work.txt', old=old)
            write(f'{c}/jobs/{run.replace(":", "_")}.json', old=old)
            write(f'{c}/opened/{run}/1/a.log', old=old)
            for path in (run, f'runs/{run}', f'opened/{run}'):
                age(f'{c}/{path}', old)
        write(f'{c}/baseline/someone-2026-01-01_00-00-00-x.json')
        write(f'{c}/baseline/{RUN.replace(":", "_")}.json', old=40)
        write(f'{c}/teach/lesson1/notes.txt', old=3)
        write(f'{c}/teach.2/lessonB/notes.txt', old=60)
        age(f'{c}/teach/lesson1', 3)
        age(f'{c}/teach.2/lessonB', 60)
        for name in ('tracker/1.json', 'fixcheck/issue-1.json', 'verdicts/ab', 'outcomes/100/x',
                     'answers/index.yaml', 'answers-tracker/1.yaml', 'watch/runs.json',
                     'taught.json', 'taught-2.json', 'outcomes.json', 'copied.txt'):
            write(f'{c}/{name}')
        write(f'{c}/layout.json')
        write(f'{c}/venv/bin/python', 'python')
        write(f'{c}/db/library/problems/1.yaml')
        write(f'{c}/db/library.lock', '')
        write(f'{c}/mystery.txt')

    def make_git(self):
        os.makedirs(self.ceph)
        git(self.ceph, 'init', '-q')
        self.shas = []
        for n in range(3):
            write(f'{self.ceph}/f{n}', str(n))
            git(self.ceph, 'add', '.')
            git(self.ceph, 'commit', '-qm', f'c{n}')
            self.shas.append(git(self.ceph, 'rev-parse', 'HEAD'))
        # Two checkouts where qa_triage keeps them, and one elsewhere.
        for sha in self.shas[:2]:
            git(self.ceph, 'worktree', 'add', '-q', '--detach', f'{self.worktrees}/{sha}', sha)
            age(f'{self.worktrees}/{sha}', 50 if sha == self.shas[0] else 1)
        self.outside = f'{self.root}/elsewhere/{self.shas[2]}'
        git(self.ceph, 'worktree', 'add', '-q', '--detach', self.outside, self.shas[2])

    # Claude's chats: a project folder is its folder's path, hyphenated.

    def session(self, cwd, sid, extra=True, old=1):
        folder = f'{self.home}/.claude/projects/{clean.encoded(cwd)}'
        lines = [json.dumps({'type': 'summary'}),
                 json.dumps({'cwd': cwd, 'sessionId': sid, 'type': 'user'})]
        write(f'{folder}/{sid}.jsonl', '\n'.join(lines) + '\n', old=old)
        if extra:
            write(f'{folder}/{sid}/subagents/a.jsonl', old=old)
            write(f'{self.home}/.claude/session-env/{sid}/env.sh', old=old)
            write(f'{self.home}/.claude/file-history/{sid}/h', old=old)
            write(f'{self.home}/.claude/todos/{sid}-agent-{sid}.json', old=old)
            write(f'{self.home}/.claude/debug/{sid}.txt', old=old)
            for path in (f'{folder}/{sid}', f'{self.home}/.claude/session-env/{sid}',
                         f'{self.home}/.claude/file-history/{sid}'):
                age(path, old)
        return folder

    def make_claude(self):
        self.mine = self.session(f'{self.cache}/runs/{RUN}/judge', 'aaaaaaaa-1111', old=45)
        self.lesson = self.session(f'{self.cache}/teach/lesson1', 'bbbbbbbb-2222')
        self.checkout_chat = self.session(f'{self.worktrees}/{self.shas[0]}', 'cccccccc-3333')
        self.other = self.session(f'{self.home}/git/ceph', 'dddddddd-4444')
        self.sibling = self.session(f'{self.cache}2/work', 'eeeeeeee-5555')
        write(f'{self.home}/.claude.json', '{}')

    # Bob's database.

    def make_bob(self):
        path = self.where.bob_db
        os.makedirs(os.path.dirname(path))
        db = sqlite3.connect(path)
        db.executescript(fakes.BOB_SCHEMA)
        self.like = self.cache.replace('_', '-')
        far = int((time.time() + 3600) * 1000)

        def task(id_, project, parent=None, status='idle', locked=None, lease=None):
            db.execute('INSERT INTO tasks (id, project_id, parent_id, status, directory, '
                       'created_at, updated_at, locked_by, lock_lease_until) '
                       'VALUES (?,?,?,?,?,1,?,?,?)',
                       (id_, project, parent, status, project[5:], 1700000000000, locked, lease))
            db.execute('INSERT INTO messages VALUES (?,?,?,?,1)',
                       (f'm-{id_}', id_, 'user', 'x' * 50))
            db.execute('INSERT INTO attribution_logs VALUES (?,?,?,?,?,?,1,2,?,1)',
                       (f'a-{id_}', 'f', 'r', 'b', 't', 'c', id_))
        mine = f'file:{self.cache}/teach/lesson1'
        task('t-mine', mine)
        task('t-child', mine, 't-mine')
        task('t-running', f'file:{self.cache}/runs/{RUN}/judge', status='running')
        task('t-leased', f'file:{self.cache}/runs/{RUN2}/judge', locked='bob', lease=far)
        task('t-other', 'file:/somewhere/else')
        task('t-like', f'file:{self.like}/x')
        task('t-sibling', f'file:{self.cache}2/work')
        db.execute("INSERT INTO key_value_store VALUES ('editorSession:file:/somewhere/else', '{}')")
        db.commit()
        db.close()

    def bob(self, sql):
        db = sqlite3.connect(self.where.bob_db)
        try:
            return db.execute(sql).fetchall()
        finally:
            db.close()

    def share_library(self):
        """The library clone has a commit not pushed and a change not committed, and a
        change waits for approval."""
        remote = f'{self.root}/remote.git'
        subprocess.run(['git', 'init', '-q', '--bare', remote], check=True, env=GIT_ENV)
        clone = f'{self.cache}/db/library'
        git(clone, 'init', '-q')
        git(clone, 'add', '.')
        git(clone, 'commit', '-qm', 'first')
        git(clone, 'remote', 'add', 'origin', remote)
        git(clone, 'push', '-q', 'origin', 'HEAD:main')
        git(clone, 'branch', '--set-upstream-to=origin/main')
        write(f'{clone}/problems/2.yaml', 'id: 2')
        git(clone, 'add', '.')
        git(clone, 'commit', '-qm', 'Learned from run/1: a lesson')
        write(f'{clone}/problems/3.yaml', 'id: 3')
        write(f'{self.cache}/pending/run_1.json',
              json.dumps({'job': 'run/1', 'why': 'a doubt\nmore'}))
        return clone

    def exists(self, *parts):
        return os.path.lexists(os.path.join(*parts))

    def find(self):
        return clean.find(self.where)


class TestFinding(Computer):
    def test_runs_with_their_files_and_dates(self):
        found = self.find()
        self.assertEqual([r.name for r in found.runs], [RUN, RUN2])
        run = found.runs[0]
        self.assertEqual(str(run.date), '2026-10-12')
        self.assertEqual(sorted(os.path.relpath(p, self.cache) for p in run.paths),
                         sorted([RUN, f'runs/{RUN}', f'opened/{RUN}',
                                 f'jobs/{RUN.replace(":", "_")}.json',
                                 f'baseline/{RUN.replace(":", "_")}.json']))
        self.assertGreater(run.size, 400)
        self.assertEqual(run.size, sum(clean.measure(p)[0] for p in run.paths))
        # Last used: the newest file in its outputs and downloads, 40 days ago.
        self.assertAlmostEqual(run.used, time.time() - 40 * 86400, delta=60)
        self.assertEqual(clean.not_used_since(found.runs, 30), [run])

    def test_checkouts_work_folders_and_lookups(self):
        found = self.find()
        # The checkout outside the folder is not one of ours.
        self.assertEqual(sorted(c.name for c in found.checkouts), sorted(self.shas[:2]))
        old = next(c for c in found.checkouts if c.name == self.shas[0])
        self.assertAlmostEqual(old.used, time.time() - 50 * 86400, delta=60)
        self.assertEqual(sorted(w.name for w in found.work),
                         ['teach.2/lessonB', 'teach/lesson1'])
        names = sorted(item.name for item in found.lookups)
        self.assertEqual(names, [
            'answers', 'answers-tracker', 'baseline/someone-2026-01-01_00-00-00-x.json',
            'copied.txt', 'fixcheck', 'outcomes', 'outcomes.json', 'taught-2.json',
            'taught.json', 'tracker', 'verdicts', 'watch'])
        self.assertEqual([os.path.basename(p) for p in found.unknown], ['mystery.txt'])
        self.assertEqual(sorted(i.name for i in found.everything_else),
                         ['db/library', 'db/library.lock', 'layout.json', 'venv'])

    def test_chats_are_the_ones_made_in_our_folders(self):
        found = self.find()
        self.assertEqual({c.name for c in found.claude()},
                         {'aaaaaaaa-1111', 'bbbbbbbb-2222', 'cccccccc-3333'})
        # A run's chats go with the run, and a lesson's with its folder.
        self.assertEqual(sorted(c.name for c in found.runs[0].chats),
                         ['aaaaaaaa-1111', 't-running'])
        lesson = next(w for w in found.work if w.name == 'teach/lesson1')
        self.assertEqual(sorted(c.name for c in lesson.chats),
                         ['bbbbbbbb-2222', 't-child', 't-mine'])
        # Those made in a checkout, or elsewhere in the cache, are by themselves.
        self.assertEqual(sorted(c.name for c in found.chats), ['cccccccc-3333'])
        # Bob: the project is 'file:' and the folder. The task whose folder only LIKE
        # would match, the other project's, and /x/.cache/qa_triage2's are left.
        bobs = sorted(c.name for c in found.all_chats() if c.kind == 'bob')
        self.assertEqual(bobs, ['t-child', 't-leased', 't-mine', 't-running'])
        self.assertEqual(clean.chat_counts(found.all_chats()), 'Claude 3, Bob 2')
        mine = next(c for c in found.all_chats() if c.name == 'aaaaaaaa-1111')
        self.assertEqual(len(mine.paths), 6)

    def test_a_long_folder_name_is_matched_by_its_start_and_its_cwd(self):
        # Claude cuts a long name short and adds a suffix: the transcript's cwd decides.
        long = f'{self.cache}/teach/' + 'l' * 300
        folder = f'{self.home}/.claude/projects/{clean.encoded(long)[:200]}-h4sh'
        write(f'{folder}/ffffffff-6666.jsonl', json.dumps({'cwd': long}) + '\n')
        found = self.find()
        self.assertIn('ffffffff-6666', {c.name for c in found.all_chats()})

    def test_the_sizes_are_what_the_files_take(self):
        path = write(f'{self.root}/measured/a', 'y' * 5000)
        os.symlink(self.root, f'{self.root}/measured/link')
        os.link(path, f'{self.root}/measured/b')
        size, used = clean.measure(f'{self.root}/measured')
        # The link is not followed, the hard link counts once.
        self.assertLess(size, 100000)
        self.assertGreaterEqual(size, 5000)
        self.assertEqual(clean.size_text(1536), '1.5 KB')
        self.assertEqual(clean.size_text(12), '12 B')


class TestDeletingChats(Computer):
    def test_claude_chats_go_with_what_claude_keeps_for_them(self):
        found = self.find()
        result = clean.delete([c for c in found.all_chats() if c.kind == 'claude'], self.where,
                              self.say)
        self.assertEqual(result.deleted, {'claude': 3})
        self.assertEqual(result.failed, [])
        for folder in (self.mine, self.lesson, self.checkout_chat):
            self.assertFalse(os.path.exists(folder), folder)
        home = f'{self.home}/.claude'
        self.assertFalse(self.exists(home, 'session-env', 'aaaaaaaa-1111'))
        self.assertFalse(self.exists(home, 'file-history', 'aaaaaaaa-1111'))
        self.assertFalse(self.exists(home, 'todos', 'aaaaaaaa-1111-agent-aaaaaaaa-1111.json'))
        self.assertFalse(self.exists(home, 'debug', 'aaaaaaaa-1111.txt'))
        # Another folder's chat, and one from /x/.cache/qa_triage2, stay with theirs.
        for folder, sid in ((self.other, 'dddddddd-4444'), (self.sibling, 'eeeeeeee-5555')):
            self.assertTrue(self.exists(folder, f'{sid}.jsonl'))
            self.assertTrue(self.exists(folder, sid, 'subagents', 'a.jsonl'))
            self.assertTrue(self.exists(home, 'session-env', sid, 'env.sh'))
        self.assertTrue(self.exists(self.home, '.claude.json'))
        self.assertGreater(result.freed, 300)

    def test_a_project_folder_with_other_files_stays(self):
        write(f'{self.mine}/memory/MEMORY.md')
        clean.delete([c for c in self.find().all_chats() if c.name == 'aaaaaaaa-1111'],
                     self.where, self.say)
        self.assertFalse(self.exists(self.mine, 'aaaaaaaa-1111.jsonl'))
        self.assertTrue(self.exists(self.mine, 'memory', 'MEMORY.md'))

    def test_bob_tasks_go_with_their_children_and_nothing_else(self):
        found = self.find()
        mine = [c for c in found.all_chats() if c.name == 't-mine']
        self.assertEqual(len(mine), 1)
        before = self.bob('SELECT id FROM tasks ORDER BY id')
        result = clean.delete(mine, self.where, self.say)
        # The child went with it, by its parent; messages and logs went too.
        self.assertEqual(result.deleted, {'bob': 2})
        self.assertEqual([r[0] for r in self.bob('SELECT id FROM tasks ORDER BY id')],
                         [r[0] for r in before if r[0] not in ('t-mine', 't-child')])
        self.assertEqual(sorted(r[0] for r in self.bob('SELECT task_id FROM messages')),
                         ['t-leased', 't-like', 't-other', 't-running', 't-sibling'])
        self.assertEqual(sorted(r[0] for r in self.bob('SELECT task_id FROM attribution_logs')),
                         ['t-leased', 't-like', 't-other', 't-running', 't-sibling'])
        self.assertEqual(len(self.bob('SELECT * FROM key_value_store')), 1)

    def test_all_of_ours_go_but_what_is_running(self):
        found = self.find()
        result = clean.delete([c for c in found.all_chats() if c.kind == 'bob'], self.where,
                              self.say)
        self.assertEqual(result.deleted, {'bob': 2})
        self.assertEqual([r[0] for r in self.bob('SELECT id FROM tasks ORDER BY id')],
                         ['t-leased', 't-like', 't-other', 't-running', 't-sibling'])
        self.assertIn('2 Bob tasks that are still running', result.kept[0])

    def test_a_task_with_a_running_child_stays_too(self):
        db = sqlite3.connect(self.where.bob_db)
        db.execute("INSERT INTO tasks (id, project_id, parent_id, status, directory, "
                   "created_at, updated_at, task_type) VALUES ('t-sub', ?, 't-mine', "
                   "'running', 'd', 1, 1, 'subtask')", (f'file:{self.cache}/teach/lesson1',))
        db.commit()
        db.close()
        mine = [c for c in self.find().all_chats() if c.name == 't-mine']
        result = clean.delete(mine, self.where, self.say)
        # The child goes; the task above a running one stays, and so does that.
        self.assertEqual(result.deleted, {'bob': 1})
        self.assertEqual(sorted(r[0] for r in self.bob('SELECT id FROM tasks')),
                         ['t-leased', 't-like', 't-mine', 't-other', 't-running', 't-sibling',
                          't-sub'])

    def test_a_database_that_is_not_as_expected_is_left_alone(self):
        db = sqlite3.connect(self.where.bob_db)
        db.execute('ALTER TABLE tasks RENAME COLUMN lock_lease_until TO lease')
        db.commit()
        db.close()
        problems = []
        self.assertEqual(clean.bob_chats(self.where, problems), [])
        self.assertIn('not as qa_triage expects', problems[0])
        self.assertIn('lock_lease_until', problems[0])
        item = clean.Item('bob', 't-mine', 'x')
        result = clean.delete_bob([item], self.where, self.say)
        self.assertEqual(result.deleted, {})
        self.assertIn('not as qa_triage expects', result.failed[0][1])
        self.assertEqual(len(self.bob('SELECT * FROM tasks')), 7)

    def test_a_table_that_refers_to_tasks_without_cascading_is_refused(self):
        db = sqlite3.connect(self.where.bob_db)
        db.execute('CREATE TABLE notes (id TEXT, task_id TEXT REFERENCES tasks(id))')
        db.commit()
        db.close()
        problems = []
        self.assertEqual(clean.bob_chats(self.where, problems), [])
        self.assertIn('notes', problems[0])


class TestDeletingFiles(Computer):
    def test_a_run_goes_with_its_files_and_its_chats(self):
        found = self.find()
        run = found.runs[0]
        result = clean.delete([run], self.where, self.say)
        # Its Bob task is running, so it stays.
        self.assertEqual(result.deleted, {'run': 1, 'claude': 1})
        self.assertIn('1 Bob task that is still running', result.kept[0])
        for path in run.paths:
            self.assertFalse(os.path.lexists(path), path)
        # The other run, and what is not a run's, stay.
        self.assertTrue(self.exists(self.cache, RUN2, '1', 'teuthology.log'))
        self.assertTrue(self.exists(self.cache, 'runs', RUN2, 'results.json'))
        self.assertTrue(self.exists(self.cache, 'jobs', RUN2.replace(':', '_') + '.json'))
        self.assertTrue(self.exists(self.cache, 'tracker', '1.json'))
        self.assertFalse(self.exists(self.mine, 'aaaaaaaa-1111.jsonl'))
        self.assertGreater(result.freed, run.size)

    def test_checkouts_are_removed_by_git_and_only_theirs(self):
        found = self.find()
        result = clean.delete(found.checkouts, self.where, self.say)
        self.assertEqual(result.deleted, {'checkout': 2})
        for sha in self.shas[:2]:
            self.assertFalse(os.path.exists(f'{self.worktrees}/{sha}'))
        listed = git(self.ceph, 'worktree', 'list', '--porcelain')
        self.assertNotIn(self.worktrees, listed)
        # The one outside the folder is still a worktree, with its files.
        self.assertIn(self.outside, listed)
        self.assertTrue(os.path.exists(f'{self.outside}/f2'))
        self.assertTrue(os.path.isdir(self.ceph))

    def test_checkouts_are_removed_by_their_own_clone_whatever_the_setting(self):
        # The checkouts were made from the ceph clone, but the git setting is unset (or
        # names another clone now): git still forgets them, as their .git files name
        # the clone they belong to.
        where = clean.Where(self.cache, self.worktrees, None, self.home)
        result = clean.delete(self.find().checkouts, where, self.say)
        self.assertEqual(result.deleted, {'checkout': 2})
        listed = git(self.ceph, 'worktree', 'list', '--porcelain')
        self.assertNotIn(self.worktrees, listed)
        self.assertNotIn('prunable', listed)
        self.assertIn(self.outside, listed)

    def test_a_checkout_git_refuses_is_left_with_the_reason(self):
        sha = self.shas[0]
        write(f'{self.worktrees}/{sha}/f0', 'changed')
        result = clean.delete(self.find().checkouts, self.where, self.say)
        self.assertEqual(result.deleted.get('checkout'), 1)
        self.assertTrue(os.path.isdir(f'{self.worktrees}/{sha}'))
        self.assertEqual(len(result.failed), 1)
        self.assertIn(sha, result.failed[0][0])
        self.assertIn('modified', result.failed[0][1])

    def test_a_folder_git_does_not_list_goes_as_a_folder(self):
        plain = '0123456789abcdef0123456789abcdef01234567'
        write(f'{self.worktrees}/{plain}/file')
        write(f'{self.worktrees}/not-a-checkout/file')
        found = self.find()
        item = next(c for c in found.checkouts if c.name == plain)
        result = clean.delete([item], self.where, self.say)
        self.assertEqual(result.deleted, {'checkout': 1})
        self.assertFalse(os.path.exists(f'{self.worktrees}/{plain}'))
        # Only folders named for a commit are checkouts.
        self.assertTrue(os.path.exists(f'{self.worktrees}/not-a-checkout/file'))
        self.assertTrue(os.path.exists(f'{self.worktrees}/{self.shas[0]}'))

    def test_nothing_outside_the_places_is_deleted(self):
        precious = write(f'{self.root}/precious/file')
        os.symlink(f'{self.root}/precious', f'{self.cache}/tracker/link')
        os.symlink(f'{self.root}/precious', f'{self.cache}/escape')
        with self.assertRaises(clean.Unsafe):
            clean.remove(precious, self.where)
        with self.assertRaises(clean.Unsafe):
            clean.remove(self.cache, self.where)
        with self.assertRaises(clean.Unsafe):
            clean.remove(f'{self.cache}/escape/file', self.where)
        # A link goes, and what it points at does not.
        clean.remove(f'{self.cache}/escape', self.where)
        self.assertTrue(os.path.exists(precious))
        item = clean.Item('lookup', 'tracker', 'tracker', [f'{self.cache}/tracker'])
        clean.delete([item], self.where, self.say)
        self.assertTrue(os.path.exists(precious))
        # An item that names a path outside is refused, and said.
        bad = clean.Item('lookup', 'bad', 'bad', [precious])
        result = clean.delete([bad], self.where, self.say)
        self.assertTrue(os.path.exists(precious))
        self.assertIn('not in a place', result.failed[0][1])

    def test_a_home_folder_is_not_cleaned(self):
        for path in (self.home, os.path.dirname(self.home), '/'):
            with self.assertRaises(clean.Unsafe):
                clean.Where(path, home=self.home)
        with self.assertRaises(clean.Unsafe):
            clean.Where(self.cache, home=self.home, within=[self.home])

    def test_a_chat_made_in_a_folder_given_with_within_is_ours_too(self):
        elsewhere = f'{self.root}/out/run1'
        self.session(elsewhere, 'gggggggg-7777')
        self.assertNotIn('gggggggg-7777', {c.name for c in self.find().all_chats()})
        where = clean.Where(self.cache, self.worktrees, self.ceph, self.home,
                            within=[f'{self.root}/out'])
        found = clean.find(where)
        self.assertIn('gggggggg-7777', {c.name for c in found.all_chats()})
        # /out2 is not inside /out.
        self.session(f'{self.root}/out2/run', 'hhhhhhhh-8888')
        self.assertNotIn('hhhhhhhh-8888', {c.name for c in clean.find(where).all_chats()})


class TestEverything(Computer):
    def test_everything_goes_but_the_environment_is_last_and_settings_stay(self):
        write(f'{self.home}/.config/qa_triage/config.yaml', 'judge: none')
        found = self.find()
        order = []
        result = clean.delete_everything(found, self.where, say=order.append)
        left = sorted(os.listdir(self.cache))
        self.assertEqual(left, ['mystery.txt'])
        self.assertEqual(order[-1], 'Deleted the Python environment.')
        self.assertTrue(os.path.exists(f'{self.home}/.config/qa_triage/config.yaml'))
        self.assertTrue(os.path.exists(self.outside))
        self.assertTrue(os.path.exists(self.other))
        self.assertTrue(os.path.exists(self.sibling))
        self.assertEqual(len(self.bob('SELECT * FROM tasks')), 5)
        self.assertEqual(result.deleted['run'], 2)
        self.assertEqual(result.deleted['checkout'], 2)
        self.assertEqual(result.deleted['work'], 2)
        self.assertEqual(result.deleted['claude'], 3)
        self.assertEqual(result.deleted['bob'], 2)
        self.assertEqual(result.failed, [])
        self.assertTrue(any('mystery.txt' in k for k in result.kept))
        self.assertIn('Freed', ' '.join(clean.summary(result)))

    def test_what_is_not_shared_yet_is_kept_unless_dropped(self):
        clone = self.share_library()
        found = self.find()
        self.assertEqual(sorted(u.name for u in found.unshared), ['library', 'pending'])
        library = next(u for u in found.unshared if u.name == 'library')
        self.assertEqual(library.lines, ['commit ' + library.lines[0][7:17] +
                                         ': Learned from run/1: a lesson',
                                         'not committed: problems/3.yaml'])
        pending = next(u for u in found.unshared if u.name == 'pending')
        self.assertEqual(pending.lines, ['a doubt'])
        result = clean.delete_everything(found, self.where, say=self.say)
        self.assertTrue(os.path.exists(f'{clone}/problems/3.yaml'))
        self.assertTrue(os.path.exists(f'{self.cache}/pending/run_1.json'))
        self.assertFalse(os.path.exists(f'{self.cache}/venv'))
        self.assertFalse(os.path.exists(f'{self.cache}/{RUN}'))
        self.assertTrue(any('the library clone library, with 2 not shared yet' in k
                            for k in result.kept))
        self.assertTrue(any('changes waiting for approval, with 1 not shared yet' in k
                            for k in result.kept))
        # Dropped, they go too.
        result = clean.delete_everything(self.find(), self.where, drop_unshared=True,
                                         say=self.say)
        self.assertFalse(os.path.exists(clone))
        self.assertFalse(os.path.exists(f'{self.cache}/pending'))
        self.assertEqual(result.deleted['unshared'], 2)

    def test_a_clean_library_is_not_unshared(self):
        clone = self.share_library()
        git(clone, 'clean', '-fdq')
        git(clone, 'reset', '-q', '--hard', 'origin/main')
        os.unlink(f'{self.cache}/pending/run_1.json')
        self.assertEqual(self.find().unshared, [])

    def test_a_long_reason_is_cut_short(self):
        # A change waiting for approval can give a paragraph as its reason.
        found = clean.Survey()
        found.unshared = [clean.Item('unshared', 'pending', 'changes waiting for approval',
                                     lines=['People placed 7 jobs ' + 'x' * 200, 'short'])]
        lines = clean.unshared_lines(found)
        self.assertEqual(lines[0], 'Not shared yet, in changes waiting for approval: 2 changes.')
        self.assertTrue(lines[1].endswith('…'))
        self.assertLessEqual(len(lines[1]), 95)
        self.assertEqual(lines[2], '    short')

    def test_the_old_ones_only(self):
        found = self.find()
        old = (clean.not_used_since(found.runs, 30) + clean.not_used_since(found.checkouts, 30) +
               clean.not_used_since(found.work, 30) + clean.not_used_since(found.chats, 30))
        self.assertEqual({i.name for i in old if i.kind != 'claude'},
                         {RUN, self.shas[0], 'teach.2/lessonB'})


class TestTheLock(Computer):
    def hold_elsewhere(self, how):
        code = ('import fcntl, sys\n'
                f'f = open({os.path.join(self.cache, clean.LOCK)!r}, "a")\n'
                f'fcntl.flock(f, fcntl.{how})\nprint("held", flush=True)\nsys.stdin.read()\n')
        p = subprocess.Popen([sys.executable, '-c', code], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True)
        self.assertEqual(p.stdout.readline().strip(), 'held')
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.stdin.close)
        return p

    def test_cleaning_needs_the_cache_to_itself(self):
        lock = clean.hold(self.cache)
        self.addCleanup(lock.close)
        other = self.hold_elsewhere('LOCK_SH')
        with self.assertRaises(clean.InUse) as e:
            with clean.exclusive(lock, self.cache):
                self.fail('it cleaned with another qa_triage in the cache')
        self.assertEqual(str(e.exception), f'Another qa_triage on this computer is using '
                                           f'{self.cache}. Clean up once it has finished.')
        # It went back to shared: another may not take it alone.
        probe = open(os.path.join(self.cache, clean.LOCK), 'a')
        self.addCleanup(probe.close)
        with self.assertRaises(OSError):
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        other.stdin.close()
        other.wait()
        with clean.exclusive(lock, self.cache):
            pass
        fcntl.flock(probe, fcntl.LOCK_SH)

    def test_each_qa_triage_shares_the_cache(self):
        first, second = clean.hold(self.cache), clean.hold(self.cache)
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        self.assertIsNotNone(first)
        with self.assertRaises(clean.InUse):
            with clean.exclusive(first, self.cache):
                pass


class Terminal(io.StringIO):
    def isatty(self):
        return True


class TestTheCommand(Computer):
    def clean(self, *argv, terminal=False, answer=None):
        """(exit status, what it printed, what it said) of qa_triage clean."""
        config = write(f'{self.root}/config.yaml', '{}\n')
        out, err = (Terminal() if terminal else io.StringIO()), io.StringIO()
        stdin = Terminal() if terminal else io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch('sys.stdin', stdin), \
                mock.patch('builtins.input', lambda prompt='': answer), \
                mock.patch.object(share, 'update', side_effect=AssertionError('updated')):
            status = cli.main(['--config', config, '--cache', self.cache, '--set',
                               f'worktrees={self.worktrees}', '--set', f'git={self.ceph}',
                               '--set', 'db=https://example.invalid/library.git',
                               'clean', *argv])
        return status, out.getvalue(), err.getvalue()

    def test_dry_run_lists_what_is_old_and_deletes_nothing(self):
        status, out, err = self.clean('--older-than', '30', '--dry-run')
        self.assertEqual(status, 0, err)
        self.assertIn('Not used for 30 days:', out)
        self.assertIn('10-12 ', out)
        self.assertIn(self.shas[0][:10], out)
        self.assertIn('teach.2/lessonB', out)
        self.assertNotIn('09-01 ', out)
        self.assertIn('Nothing deleted (--dry-run).', out)
        self.assertTrue(self.exists(self.cache, RUN, '1', 'teuthology.log'))
        self.assertTrue(self.exists(self.worktrees, self.shas[0]))

    def test_older_than_deletes_only_the_old_ones(self):
        status, out, err = self.clean('--older-than', '30', '--yes')
        self.assertEqual(status, 0, err)
        self.assertFalse(self.exists(self.cache, RUN))
        self.assertFalse(self.exists(self.cache, 'runs', RUN))
        self.assertFalse(self.exists(self.worktrees, self.shas[0]))
        self.assertFalse(self.exists(self.cache, 'teach.2', 'lessonB'))
        self.assertTrue(self.exists(self.cache, RUN2, '1', 'teuthology.log'))
        self.assertTrue(self.exists(self.worktrees, self.shas[1]))
        self.assertTrue(self.exists(self.cache, 'teach', 'lesson1', 'notes.txt'))
        self.assertTrue(self.exists(self.cache, 'tracker', '1.json'))
        self.assertIn('Deleted 1 runs.', out)
        self.assertIn('Freed ', out)

    def test_it_asks_unless_told_not_to(self):
        status, out, err = self.clean('--older-than', '30', terminal=True, answer='n')
        self.assertEqual((status, 'Nothing deleted.' in out), (0, True))
        self.assertTrue(self.exists(self.cache, RUN))
        status, out, err = self.clean('--older-than', '30')
        self.assertEqual(status, 2)
        self.assertIn('say --yes', err)
        self.assertTrue(self.exists(self.cache, RUN))
        status, out, err = self.clean('--older-than', '30', terminal=True, answer='y')
        self.assertEqual(status, 0)
        self.assertFalse(self.exists(self.cache, RUN))

    def test_with_nothing_to_choose_it_needs_a_terminal(self):
        status, out, err = self.clean()
        self.assertEqual(status, 2)
        self.assertIn('needs a terminal', err)

    def test_all_keeps_what_is_not_shared_yet_and_says_so(self):
        clone = self.share_library()
        status, out, err = self.clean('--all', '--yes')
        self.assertEqual(status, 0, err)
        self.assertIn('This stays:', out)
        self.assertIn('Not shared yet, in the library clone library: 2 changes.', out)
        self.assertIn('commit', out)
        self.assertIn('Not shared yet, in changes waiting for approval: 1 change.', out)
        self.assertIn('    a doubt', out)
        self.assertTrue(self.exists(clone, 'problems', '3.yaml'))
        self.assertTrue(self.exists(self.cache, 'pending', 'run_1.json'))
        self.assertFalse(self.exists(self.cache, 'venv'))
        self.assertFalse(self.exists(self.cache, RUN2))
        self.assertTrue(self.exists(self.outside))
        status, out, err = self.clean('--all', '--yes', '--drop-unshared')
        self.assertEqual(status, 0, err)
        self.assertFalse(self.exists(clone))
        self.assertFalse(self.exists(self.cache, 'pending'))
        self.assertNotIn('Not shared yet', out)

    def test_all_dry_run_deletes_nothing(self):
        status, out, err = self.clean('--all', '--dry-run')
        self.assertEqual(status, 0, err)
        self.assertIn('This would be deleted:', out)
        self.assertIn('Python environment', out)
        self.assertIn('made again the next time you start qa_triage', out)
        self.assertTrue(self.exists(self.cache, 'venv', 'bin', 'python'))

    def test_another_qa_triage_in_the_cache_stops_it(self):
        write(f'{self.cache}/{clean.LOCK}', '')
        code = ('import fcntl, sys\n'
                f'f = open({os.path.join(self.cache, clean.LOCK)!r}, "a")\n'
                'fcntl.flock(f, fcntl.LOCK_SH)\nprint("held", flush=True)\nsys.stdin.read()\n')
        p = subprocess.Popen([sys.executable, '-c', code], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.stdin.close)
        self.assertEqual(p.stdout.readline().strip(), 'held')
        status, out, err = self.clean('--all', '--yes')
        self.assertEqual(status, 1)
        self.assertEqual(err.strip(), f'Another qa_triage on this computer is using '
                                      f'{self.cache}. Clean up once it has finished.')
        self.assertTrue(self.exists(self.cache, RUN))
        self.assertEqual(out, '')

    def test_every_command_shares_the_cache(self):
        config = write(f'{self.root}/c.yaml', '{}\n')
        other = f'{self.root}/other-cache'
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(['--config', config, '--cache', other, 'config'])
        self.assertTrue(os.path.exists(f'{other}/{clean.LOCK}'))

    def test_a_checkout_is_touched_each_time_it_is_used(self):
        path = f'{self.worktrees}/{self.shas[0]}'
        self.assertLess(os.lstat(path).st_mtime, time.time() - 40 * 86400)
        self.assertEqual(checkout.worktree(self.ceph, self.shas[0], 'https://example.invalid/x',
                                           self.worktrees, self.say), path)
        self.assertGreater(os.lstat(path).st_mtime, time.time() - 60)
        self.assertEqual(self.said, [])


if __name__ == '__main__':
    unittest.main()
