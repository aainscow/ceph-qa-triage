"""Find and delete what qa_triage leaves on this computer: the downloaded job files and
the runs' outputs, the source checkouts, the analyst's work folders, the saved
lookups, and the chats that Claude and Bob keep of the AI calls made in those folders.

Nothing here knows where the real cache, home folder or ceph clone are: every
function takes its places as arguments (see Where), so that tests work in temporary
folders. Nothing outside the cache, the checkouts' folder and the chats' own files is
ever deleted: each path is checked against those folders, by where it really is,
before it goes.

Import everything this module needs at the top: the Python environment in the cache
is deleted last, and its packages go with it.
"""

import contextlib
import fcntl
import fnmatch
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import time

from . import approve, memory, share, watch

LOCK = '.in-use'
# A run's name: who scheduled it and when, then its suite, branch and so on (as cli
# and sources read it).
RUN = re.compile(r'[\w.+-]+-\d{4}-\d\d-\d\d_\d\d:\d\d:\d\d-[^/]+')
SHA1 = re.compile(r'[0-9a-f]{40}')
SESSION = re.compile(r'[\w-]{8,}')
# Where the cache keeps a run's small files, by its name.
KEYED = ('jobs', 'baseline', 'opened')
# The saved lookups: what the cache keeps that is neither a run, a checkout, a work
# folder, the library clone, the changes waiting for approval nor the environment.
LOOKUPS = ('tracker', 'fixcheck', 'verdicts', 'outcomes', 'archive', 'watch', 'panes',
           'outcomes.json', 'copied.txt', 'evidence')
LOOKUP_PATTERNS = ('answers*', 'taught*.json')
# The folders of the cache that hold the clones of libraries (the db setting) and of DBs.
CLONES = ('db', 'dbs')
# What has its own place in a Survey, or is looked at in another way.
OWN = ('db', 'dbs', 'pending', 'venv', 'layout.json', LOCK, 'runs', 'teach')
# Where Claude keeps what belongs to a session, besides its transcript.
CLAUDE_FOLDERS = ('session-env', 'file-history', 'todos', 'debug')


class InUse(Exception):
    pass


class Unsafe(Exception):
    pass


def inside(path, root):
    """True if path is root or is below it, on a path-separator boundary: /x/qa_triage2
    is not in /x/qa_triage."""
    path, root = os.path.normpath(path), os.path.normpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def within_any(path, roots):
    """True if path, as it is, or as it really is, is inside any of roots, as they are
    or as they really are."""
    names = {os.path.normpath(path), os.path.realpath(path)}
    places = {os.path.normpath(r) for r in roots} | {os.path.realpath(r) for r in roots}
    return any(inside(n, r) for n in names for r in places)


class Where:
    """The places qa_triage's things are in: its cache, where source is checked out,
    the ceph clone, and the home folder that Claude and Bob keep their chats under;
    and within, other folders that AI chats were made in (runs triaged with --out)."""

    def __init__(self, cache, worktrees=None, git=None, home=None, within=()):
        self.home = os.path.abspath(home or os.path.expanduser('~'))
        self.cache = os.path.abspath(cache)
        self.worktrees = os.path.abspath(worktrees) if worktrees else \
            os.path.join(self.cache, 'worktrees')
        self.git = os.path.abspath(git) if git else None
        self.within = [os.path.abspath(w) for w in within or ()]
        for path in [self.cache, self.worktrees, *self.within]:
            if inside(self.home, path) or os.path.dirname(path) == path:
                raise Unsafe(f'{path} is your home folder, or holds it. qa_triage will not '
                             'clean that.')
        self.claude = os.path.join(self.home, '.claude')
        self.bob_db = os.path.join(self.home, '.bob', 'db', 'bob.db')

    def chat_roots(self):
        """The folders whose AI chats are qa_triage's."""
        return [self.cache, self.worktrees, *self.within]

    def removable(self):
        """The folders that things are deleted from."""
        return [self.cache, self.worktrees, self.claude]

    def is_mine(self, cwd):
        """True if an AI chat made in cwd is qa_triage's."""
        return within_any(cwd, self.chat_roots())


class Item:
    """Something qa_triage keeps, that can be deleted: kind (run, checkout, work, claude,
    bob, lookup, unshared or other); name; label, for a person; paths, what is deleted;
    size in bytes; used, when it was last used (seconds since the epoch); date, a
    run's day; chats, the AI chats made in its folders, which go with it."""

    def __init__(self, kind, name, label, paths=(), size=0, used=0, date=None, **more):
        self.kind, self.name, self.label = kind, name, label
        self.paths, self.size, self.used, self.date = list(paths), size, used, date
        self.chats, self.drop, self.sizes, self.running = [], False, {}, False
        self.__dict__.update(more)

    def total(self):
        """Its size with its chats'."""
        return self.size + sum(c.size for c in self.chats)

    def last_used(self):
        return max([self.used] + [c.used for c in self.chats])

    def __repr__(self):
        return f'<{self.kind} {self.name} {self.size}>'


# Finding what is there.

def measure(path):
    """(bytes, newest modification time) of path: a file, or everything under a folder.
    Links count as themselves and are never followed; a file linked twice counts once."""
    size, newest, seen, stack = 0, 0, set(), [path]
    while stack:
        here = stack.pop()
        try:
            st = os.lstat(here)
        except OSError:
            continue
        newest = max(newest, st.st_mtime)
        if st.st_nlink > 1 and not stat.S_ISDIR(st.st_mode):
            if (st.st_dev, st.st_ino) in seen:
                continue
            seen.add((st.st_dev, st.st_ino))
        size += getattr(st, 'st_blocks', 0) * 512 or st.st_size
        if stat.S_ISDIR(st.st_mode):
            with contextlib.suppress(OSError):
                stack += [e.path for e in os.scandir(here)]
    return size, newest


def _item(kind, name, label, paths, **more):
    item = Item(kind, name, label, paths, **more)
    measured(item)
    return item


def measured(item):
    """Set item's size, and when it was last used, from its paths; sizes is the size of
    each path."""
    item.size, item.used, item.sizes = 0, 0, {}
    for path in item.paths:
        size, used = measure(path)
        item.size, item.used = item.size + size, max(item.used, used)
        item.sizes[path] = size


def _listdir(path):
    try:
        return sorted(os.listdir(path))
    except OSError:
        return []


def key_of(run):
    """A run's name as its small files are named: with no colons."""
    return run.replace(':', '_')


class Survey:
    """What qa_triage keeps, as find() found it: runs, checkouts, work (the analyst's work
    folders), chats (those made elsewhere than in a run's folders or a work folder),
    lookups, unshared (the person's own work, not shared yet), everything_else (the
    library clone, the environment, and so on), unknown (paths in the cache that
    qa_triage does not know, which are never deleted) and problems (why some chats could
    not be read)."""

    def __init__(self):
        self.runs, self.checkouts, self.work, self.chats, self.lookups = [], [], [], [], []
        self.unshared, self.everything_else, self.unknown, self.problems = [], [], [], []

    def all_chats(self):
        """Every AI chat, those made in a run's folders or a work folder too."""
        return self.chats + [c for i in self.runs + self.work for c in i.chats]

    def claude(self):
        return [c for c in self.all_chats() if c.kind == 'claude']

    def bob(self):
        return [c for c in self.all_chats() if c.kind == 'bob']


def find(where, say=lambda text: None):
    """The Survey of what is kept in where's places."""
    found = Survey()
    cache = where.cache
    entries = _listdir(cache)
    say('Looking at the runs...')
    runs = {}

    def run_item(name):
        return runs.setdefault(key_of(name), Item(
            'run', name, watch.short_name(name), date=memory.run_date(name)))
    for name in entries:
        if RUN.fullmatch(name) and os.path.isdir(os.path.join(cache, name)):
            run_item(name).paths.append(os.path.join(cache, name))
    for name in _listdir(os.path.join(cache, 'runs')):
        if os.path.isdir(os.path.join(cache, 'runs', name)):
            run_item(name).paths.append(os.path.join(cache, 'runs', name))
    for name in _listdir(os.path.join(cache, 'opened')):
        if key_of(name) in runs:
            runs[key_of(name)].paths.append(os.path.join(cache, 'opened', name))
    for keyed in ('jobs', 'baseline'):
        for name in _listdir(os.path.join(cache, keyed)):
            if name.endswith('.json') and name[:-5] in runs:
                runs[name[:-5]].paths.append(os.path.join(cache, keyed, name))
    for item in runs.values():
        measured(item)
    found.runs = sorted(runs.values(), key=lambda i: (str(i.date or ''), i.name), reverse=True)
    say('Looking at the source checkouts...')
    for name in _listdir(where.worktrees):
        path = os.path.join(where.worktrees, name)
        if SHA1.fullmatch(name) and os.path.isdir(path) and not os.path.islink(path):
            item = _item('checkout', name, name[:10], [path])
            # Its folder is touched each time a job uses it; the files in it are not.
            item.used = os.lstat(path).st_mtime
            found.checkouts.append(item)
    say('Looking at the analyst\'s work folders...')
    for name in entries:
        if name == 'teach' or name.startswith('teach.'):
            for lesson in _listdir(os.path.join(cache, name)):
                path = os.path.join(cache, name, lesson)
                if os.path.isdir(path):
                    found.work.append(_item('work', f'{name}/{lesson}', f'{name}/{lesson}',
                                            [path]))
    say('Looking at the saved lookups...')
    claimed = {p for i in runs.values() for p in i.paths}
    for name in entries:
        path = os.path.join(cache, name)
        if name in ('jobs', 'baseline', 'opened'):
            for child in _listdir(path):
                if os.path.join(path, child) not in claimed:
                    found.lookups.append(_item('lookup', f'{name}/{child}', f'{name}/{child}',
                                               [os.path.join(path, child)]))
        elif name in LOOKUPS or any(fnmatch.fnmatch(name, p) for p in LOOKUP_PATTERNS):
            found.lookups.append(_item('lookup', name, name, [path]))
        elif name in OWN or name.startswith('teach.') or RUN.fullmatch(name) or \
                os.path.abspath(path) == where.worktrees:
            continue
        else:
            found.unknown.append(path)
    say('Looking at the library and what waits for approval...')
    found.unshared = unshared(where)
    kept = [u.paths[0] for u in found.unshared]
    parts = [(os.path.join(cache, folder, n), f'the library clone {n}') for folder in CLONES
             for n in _listdir(os.path.join(cache, folder))]
    parts += [(os.path.join(cache, name), label) for name, label in (
        ('pending', 'the set-aside changes'), ('venv', 'the Python environment'),
        ('layout.json', 'the screen layout')) if os.path.lexists(os.path.join(cache, name))]
    for path, label in parts:
        if path not in kept:
            found.everything_else.append(_item('other', os.path.relpath(path, cache), label,
                                               [path]))
    say('Looking at the AI chats...')
    for item in claude_chats(where) + bob_chats(where, found.problems):
        owner = next((i for i in found.runs if any(within_any(item.cwd, [p]) for p in i.paths)),
                     None) or next((i for i in found.work if within_any(item.cwd, i.paths)), None)
        (owner.chats if owner else found.chats).append(item)
    return found


def unshared(where):
    """[Item] of what is the person's own work and is not shared yet: a library clone
    with commits not pushed or changes not committed, and the changes that wait for
    approval. Each has lines, one for each change."""
    found = []
    for folder, name in [(f, n) for f in CLONES for n in _listdir(os.path.join(where.cache, f))]:
        path = os.path.join(where.cache, folder, name)
        if not os.path.isdir(os.path.join(path, '.git')):
            continue
        lines = []
        try:
            lines += [f'commit {c["commit"]}: {c["subject"]}' for c in share.unpushed(path)]
            changed = share._git(path, 'status', '--porcelain', check=False, strip=False)
            lines += [f'not committed: {line[3:]}' for line in changed.splitlines()]
        except (OSError, RuntimeError, subprocess.SubprocessError):
            lines.append('qa_triage could not tell whether it has changes, so it keeps it')
        if lines:
            found.append(_item('unshared', name, f'the library clone {name}', [path],
                               lines=lines))
    waiting = approve.waiting(where.cache) + approve.held_in(approve.disputed(where.cache))
    if waiting:
        lines = [str(change.get('why') or change.get('job') or os.path.basename(path))
                 .split('\n')[0] for path, change in waiting]
        found.append(_item('unshared', 'pending', 'changes waiting for approval',
                           [approve.pending(where.cache)], lines=lines))
    return found


# Claude's chats.

def encoded(path):
    """A folder as Claude names its project folder: every character that is not a
    letter or a digit becomes a hyphen."""
    return re.sub(r'[^A-Za-z0-9]', '-', path)


def _cwd_of(path):
    try:
        with open(path, errors='replace') as f:
            for n, line in enumerate(f):
                if n > 200:
                    break
                if '"cwd"' in line:
                    try:
                        cwd = json.loads(line).get('cwd')
                    except (ValueError, AttributeError):
                        continue
                    if isinstance(cwd, str) and cwd:
                        return cwd
    except OSError:
        pass
    return None


def claude_chats(where):
    """[Item] of the Claude sessions made in the folders that are qa_triage's. The project
    folders are picked by the start of their names, and each session is then
    confirmed by the cwd in its transcript."""
    projects = os.path.join(where.claude, 'projects')
    prefixes = [encoded(r) for r in where.chat_roots()]
    found = []
    for name in _listdir(projects):
        if not any(name.startswith(p) or (len(p) > 150 and p.startswith(name[:150]))
                   for p in prefixes):
            continue
        folder = os.path.join(projects, name)
        for file in _listdir(folder):
            session = file[:-6]
            if not file.endswith('.jsonl') or not SESSION.fullmatch(session):
                continue
            cwd = _cwd_of(os.path.join(folder, file))
            if not cwd or not where.is_mine(cwd):
                continue
            paths = [os.path.join(folder, file)]
            if os.path.isdir(os.path.join(folder, session)):
                paths.append(os.path.join(folder, session))
            for base in CLAUDE_FOLDERS:
                directory = os.path.join(where.claude, base)
                paths += [os.path.join(directory, n) for n in _listdir(directory)
                          if n == session or n == session + '.txt' or
                          (n.startswith(session + '-') and n.endswith('.json'))]
            found.append(_item('claude', session, f'Claude chat in {cwd}', paths, cwd=cwd,
                               project=folder))
    return found


# Bob's chats.

TASK_COLUMNS = {'id', 'project_id', 'parent_id', 'status', 'created_at', 'updated_at',
                'locked_by', 'lock_lease_until'}


def _bob(path):
    db = sqlite3.connect(path, timeout=10, isolation_level=None)
    db.execute('PRAGMA foreign_keys=ON')
    return db


def bob_schema_ok(db):
    """None if Bob's database has the schema this module deletes by, else why not."""
    columns = {row[1] for row in db.execute('PRAGMA table_info(tasks)')}
    if not TASK_COLUMNS <= columns:
        return f'its tasks table has no {", ".join(sorted(TASK_COLUMNS - columns))}'
    for table in ('messages', 'attribution_logs'):
        if 'task_id' not in {row[1] for row in db.execute(f'PRAGMA table_info({table})')}:
            return f'its {table} table has no task_id'
    for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        for row in db.execute(f'PRAGMA foreign_key_list("{table}")'):
            # (id, seq, table, from, to, on_update, on_delete, match)
            if row[2] == 'tasks' and table != 'tasks' and row[6] not in ('CASCADE', 'SET NULL'):
                return f'its {table} table refers to tasks and does not delete with them'
    return None


def is_running(status, locked_by, lease, now_ms):
    """True if a Bob task is being worked on: its status says so, or it is locked and the
    lock has not run out."""
    return status == 'running' or bool(locked_by and lease and lease > now_ms)


def bob_chats(where, problems=None, now=None):
    """[Item] of Bob's tasks made in the folders that are qa_triage's, a task each: the
    task's project is 'file:' and the folder. The database is only read."""
    problems = [] if problems is None else problems
    if not os.path.exists(where.bob_db):
        return []
    now_ms = int((now or time.time()) * 1000)
    found = []
    try:
        db = sqlite3.connect(f'file:{where.bob_db}?mode=ro', uri=True, timeout=10)
        try:
            why = bob_schema_ok(db)
            if why:
                problems.append(f'Bob\'s database is not as qa_triage expects ({why}), so its '
                                'chats are left alone.')
                return []
            sizes = dict(db.execute('SELECT task_id, SUM(LENGTH(data)) FROM messages '
                                    'GROUP BY task_id'))
            for id_, project, status, locked_by, lease, updated in db.execute(
                    'SELECT id, project_id, status, locked_by, lock_lease_until, updated_at '
                    'FROM tasks'):
                if project.startswith('file:') and where.is_mine(project[5:]):
                    found.append(Item(
                        'bob', id_, f'Bob task in {project[5:]}', [], sizes.get(id_) or 0,
                        (updated or 0) / 1000, cwd=project[5:],
                        running=is_running(status, locked_by, lease, now_ms)))
        finally:
            db.close()
    except sqlite3.Error as e:
        problems.append(f'Bob\'s chats could not be read: {e}')
        return []
    return found


# Deleting.

class Result:
    """What was deleted: deleted, {kind: count}; freed, bytes; failed, [(what, why)];
    kept, [what was left on purpose]."""

    def __init__(self):
        self.deleted, self.freed, self.failed, self.kept = {}, 0, [], []

    def count(self, kind, n=1):
        self.deleted[kind] = self.deleted.get(kind, 0) + n

    def add(self, other):
        for kind, n in other.deleted.items():
            self.count(kind, n)
        self.freed += other.freed
        self.failed += other.failed
        self.kept += other.kept
        return self


def remove(path, where):
    """Delete path, a file or a folder (a link is unlinked, never followed), if it is
    inside the places that things are deleted from, as it really is. The bytes freed."""
    real = os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))
    if not within_any(real, where.removable()):
        raise Unsafe(f'{path} is not in a place qa_triage deletes from')
    if os.path.normpath(real) in {os.path.normpath(r) for r in where.removable()} | \
            {os.path.realpath(r) for r in where.removable()}:
        raise Unsafe(f'{path} is a place qa_triage deletes from, not something in it')
    size = measure(path)[0]
    if os.path.isdir(path) and not os.path.islink(path):
        errors = []

        def again(function, target, why):
            # A read-only folder (git's objects are): make it writable and try again.
            try:
                os.chmod(os.path.dirname(target), 0o700)
                os.chmod(target, 0o700)
                function(target)
            except OSError:
                errors.append(f'{target}: {why[1] if isinstance(why, tuple) else why}')
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=again)
        else:
            shutil.rmtree(path, onerror=again)
        if errors:
            raise OSError(errors[0])
    else:
        os.unlink(path)
    return size


def _delete_paths(item, where, result):
    for path in item.paths:
        if not os.path.lexists(path):
            continue
        try:
            result.freed += remove(path, where)
        except (OSError, Unsafe) as e:
            result.failed.append((path, str(e)))
            return False
    return True


def owner_of(path):
    """The git directory of the clone that path is a worktree of, as path's own .git
    file names it ('gitdir: <clone>/.git/worktrees/<name>'), whatever the git setting
    says now; None if path is not a worktree."""
    try:
        with open(os.path.join(path, '.git')) as f:
            line = f.readline().strip()
    except OSError:
        return None
    if not line.startswith('gitdir: '):
        return None
    admin = os.path.normpath(os.path.join(path, line[len('gitdir: '):]))
    if os.path.basename(os.path.dirname(admin)) != 'worktrees':
        return None
    return os.path.dirname(os.path.dirname(admin))


def worktree_listed(git_dir, path):
    """True if git lists path as a worktree of the clone whose git directory is git_dir,
    False if it does not (or there is no such clone), None if git cannot say."""
    if not git_dir or not os.path.isdir(git_dir):
        return False
    try:
        p = subprocess.run(['git', '--git-dir', git_dir, 'worktree', 'list', '--porcelain'],
                           capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode:
        return None
    here = os.path.realpath(path)
    return any(line.startswith('worktree ') and os.path.realpath(line[9:]) == here
               for line in p.stdout.splitlines())


def delete_checkout(item, where, say=print):
    """Delete a source checkout with git worktree remove (never --force), run in the
    clone it is a worktree of, so that git forgets it too; a folder that is not a
    worktree git knows is deleted as a folder. If git refuses, it is left, and why is
    said."""
    result = Result()
    path = item.paths[0]
    if os.path.dirname(os.path.abspath(path)) != where.worktrees:
        result.failed.append((path, 'it is not in the checkouts\' folder'))
        return result
    git_dir = owner_of(path)
    listed = worktree_listed(git_dir, path)
    if listed is None:
        result.failed.append((path, 'git could not list the worktrees'))
        return result
    if listed:
        size = measure(path)[0]
        try:
            p = subprocess.run(['git', '--git-dir', git_dir, 'worktree', 'remove', path],
                               capture_output=True, text=True, timeout=600)
        except (OSError, subprocess.SubprocessError) as e:
            result.failed.append((path, str(e)))
            return result
        if p.returncode:
            result.failed.append((path, (p.stderr.strip().splitlines() or ['git refused'])[-1]))
            return result
        result.freed += size
    elif not _delete_paths(item, where, result):
        return result
    result.count('checkout')
    say(f'Deleted the checkout {item.label}.')
    return result


def delete_claude(item, where, say=print):
    """Delete a Claude session: its transcript and what Claude keeps for it, then its
    project folder if only empty folders are left in it."""
    result = Result()
    if not _delete_paths(item, where, result):
        return result
    folder = item.project
    if os.path.isdir(folder) and within_any(folder, [os.path.join(where.claude, 'projects')]) \
            and not any(files for _, _, files in os.walk(folder)):
        with contextlib.suppress(OSError):
            shutil.rmtree(folder)
    result.count('claude')
    return result


def delete_bob(items, where, say=print, now=None):
    """Delete Bob's tasks, and all their descendants, in one transaction. A task that is
    running, or has a descendant that is, stays. Bob has no command for this: the rows
    go by hand, and messages and approvals go with them by cascade."""
    result = Result()
    items = [i for i in items if i.kind == 'bob']
    if not items or not os.path.exists(where.bob_db):
        return result
    now_ms = int((now or time.time()) * 1000)
    try:
        db = _bob(where.bob_db)
    except sqlite3.Error as e:
        result.failed.append(('Bob\'s tasks', str(e)))
        return result
    try:
        why = bob_schema_ok(db)
        if why:
            result.failed.append(('Bob\'s tasks', f'Bob\'s database is not as qa_triage '
                                                  f'expects ({why})'))
            return result
        db.execute('BEGIN IMMEDIATE')
        try:
            db.execute('CREATE TEMP TABLE gone(id TEXT PRIMARY KEY)')
            db.executemany('INSERT OR IGNORE INTO gone VALUES (?)', [(i.name,) for i in items])
            db.execute('''INSERT OR IGNORE INTO gone
                          WITH RECURSIVE below(id) AS (
                              SELECT id FROM gone
                              UNION
                              SELECT t.id FROM tasks t JOIN below b ON t.parent_id = b.id)
                          SELECT id FROM below''')
            # What is running stays, and so does each task above it.
            rows = db.execute('SELECT id, parent_id, status, locked_by, lock_lease_until '
                              'FROM tasks').fetchall()
            parent = {r[0]: r[1] for r in rows}
            stays = set()
            for id_, _, status, locked_by, lease in rows:
                if is_running(status, locked_by, lease, now_ms):
                    while id_ and id_ not in stays:
                        stays.add(id_)
                        id_ = parent.get(id_)
            db.executemany('DELETE FROM gone WHERE id = ?', [(s,) for s in stays])
            n = db.execute('SELECT COUNT(*) FROM gone').fetchone()[0]
            db.execute('DELETE FROM attribution_logs WHERE task_id IN (SELECT id FROM gone)')
            db.execute('DELETE FROM tasks WHERE id IN (SELECT id FROM gone)')
            db.execute('DROP TABLE gone')
            db.execute('COMMIT')
        except sqlite3.Error:
            db.execute('ROLLBACK')
            raise
        if n:
            result.count('bob', n)
        # Not counted as freed: without a VACUUM, which Bob may not allow while it has
        # the database open, its file keeps its size, and Bob reuses the space.
        left = len({i.name for i in items} & stays)
        if left:
            result.kept.append(f'{left} Bob task{"" if left == 1 else "s"} that '
                               f'{"is" if left == 1 else "are"} still running')
        say(f'Deleted {n} Bob task{"" if n == 1 else "s"}.')
    except sqlite3.Error as e:
        result.failed.append(('Bob\'s tasks', str(e)))
    finally:
        db.close()
    return result


def delete(items, where, say=print, now=None):
    """Delete items, and the AI chats made in their folders. An item of kind unshared
    goes only if its drop is set. A Result."""
    result, chats = Result(), []
    for item in items:
        if item.kind in ('claude', 'bob'):
            chats.append(item)
        elif item.kind == 'checkout':
            one = delete_checkout(item, where, say)
            result.add(one)
            if one.deleted:
                chats += item.chats
        elif item.kind != 'unshared' or item.drop:
            one = Result()
            if _delete_paths(item, where, one):
                one.count(item.kind)
                say(f'Deleted {item.label}.')
                chats += item.chats
            result.add(one)
    for item in chats:
        if item.kind == 'claude':
            result.add(delete_claude(item, where, say))
    result.add(delete_bob(chats, where, say, now))
    return result


def not_used_since(items, days, now=None):
    """Those of items that have not been used for days days."""
    cutoff = (now or time.time()) - days * 86400
    return [i for i in items if i.last_used() < cutoff]


def delete_everything(found, where, drop_unshared=False, say=print, now=None):
    """Delete everything qa_triage keeps, the Python environment last. What is not
    shared yet is kept, and said, unless drop_unshared."""
    result = Result()
    result.add(delete(found.runs + found.checkouts + found.work + found.lookups +
                      found.chats, where, say, now))
    if drop_unshared:
        for item in found.unshared:
            item.drop = True
        result.add(delete(found.unshared, where, say, now))
    else:
        result.kept += [f'{u.label}, with {len(u.lines)} not shared yet' for u in found.unshared]
    # The environment goes last: every module is imported already.
    result.add(delete(sorted(found.everything_else, key=lambda i: i.name == 'venv'),
                      where, say, now))
    for name in ('db', 'dbs', 'pending', 'runs', 'teach', 'jobs', 'baseline', 'opened'):
        with contextlib.suppress(OSError):
            os.rmdir(os.path.join(where.cache, name))
    for name in _listdir(where.cache):
        if name.startswith('teach.'):
            with contextlib.suppress(OSError):
                os.rmdir(os.path.join(where.cache, name))
    if inside(where.worktrees, where.cache):
        with contextlib.suppress(OSError):
            os.rmdir(where.worktrees)
    result.kept += [f'{os.path.basename(path)} in the cache, which qa_triage does not know, so '
                    'it is left alone' for path in found.unknown]
    return result


# One qa_triage at a time may clean.

def hold(cache):
    """Take a shared lock on the cache's .in-use file, for as long as the returned file
    stays open. Every qa_triage does, so that none is cleaned under. None if the cache
    cannot be written."""
    try:
        os.makedirs(cache, exist_ok=True)
        lock = open(os.path.join(cache, LOCK), 'a')
        fcntl.flock(lock, fcntl.LOCK_SH)
        return lock
    except OSError:
        return None


@contextlib.contextmanager
def exclusive(lock, cache):
    """Hold the lock alone while cleaning, or raise InUse if another qa_triage is using
    the cache. It goes back to shared afterwards."""
    if lock is None:
        yield
        return
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        # A failed change may have dropped the shared lock: take it again.
        fcntl.flock(lock, fcntl.LOCK_SH)
        raise InUse(f'Another qa_triage on this computer is using {cache}. Clean up once it '
                    'has finished.') from e
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(lock, fcntl.LOCK_SH)


# Words.

def size_text(n):
    """Bytes, as people read them: 1.5 GB."""
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if n < 1024 or unit == 'TB':
            return f'{n:.0f} B' if unit == 'B' else f'{n:.1f} {unit}'
        n /= 1024


def ago(then, now=None):
    """When something was last used, in a few words."""
    days = int(((now or time.time()) - then) // 86400)
    return 'today' if days < 1 else 'yesterday' if days == 1 else f'{days} days ago'


def chat_counts(chats):
    """'Claude n, Bob n' for a list of chats."""
    return (f'Claude {sum(c.kind == "claude" for c in chats)}, '
            f'Bob {sum(c.kind == "bob" and not c.running for c in chats)}')


def summary(result):
    """[line] saying what a Result did."""
    names = {'run': 'runs', 'checkout': 'source checkouts', 'work': 'analyst work folders',
             'claude': 'Claude chats', 'bob': 'Bob tasks', 'lookup': 'saved lookups',
             'other': 'other things (the library clone, the Python environment)',
             'unshared': 'things that were not shared yet'}
    lines = [f'Deleted {n} {names.get(kind, kind)}.' for kind, n in result.deleted.items()]
    lines.append(f'Freed {size_text(result.freed)}.')
    lines += [f'Kept: {k}.' for k in result.kept]
    lines += [f'Could not delete {what}: {why}' for what, why in result.failed]
    return lines


def overview(found, where, settings_file=None, drop_unshared=False):
    """([line], [line]): what deleting everything deletes, with sizes, and what it keeps.
    What is not shared yet is kept, unless drop_unshared, and said exactly."""
    chats = found.all_chats()
    downloads = sum(size for run in found.runs for path, size in run.sizes.items()
                    if os.path.dirname(path) == where.cache)
    others = [i for i in found.everything_else if i.name != 'venv']
    venv = [i for i in found.everything_else if i.name == 'venv']
    dropped = found.unshared if drop_unshared else []

    def row(label, items, size=None, more=''):
        total = sum(i.size for i in items) if size is None else size
        return f'{label}: {size_text(total)}{more}'
    go = [row(f'Runs ({len(found.runs)})', found.runs,
              sum(i.size for i in found.runs) - downloads, ', their results and drafts'),
          row('Downloaded job files', found.runs, downloads),
          row(f'Source checkouts ({len(found.checkouts)})', found.checkouts),
          row(f'Analyst work folders ({len(found.work)})', found.work),
          row(f'AI chats ({chat_counts(chats)})', chats),
          row(f'Saved lookups ({len(found.lookups)})', found.lookups)]
    if others or dropped:
        go.append(row('The library clone and the screen layout', others + dropped))
    if venv:
        go.append(row('The Python environment', venv,
                      more=' (made again the next time you start qa_triage)'))
    kept = [f'Your settings and keys in {settings_file or "your config file"}, and '
            'qa_triage\'s own code.']
    if found.unshared and not drop_unshared:
        kept += unshared_lines(found)
    kept += [f'{os.path.basename(path)} in the cache, which qa_triage does not know.'
             for path in found.unknown]
    return go, kept


def unshared_lines(found, most=4):
    """[line] saying exactly what is not shared yet: how many, and the first line of each."""
    lines = []
    for item in found.unshared:
        n = len(item.lines)
        lines.append(f'Not shared yet, in {item.label}: {n} change{"" if n == 1 else "s"}.')
        # A change's reason can be a paragraph: its start is enough to know it by.
        lines += [f'    {line if len(line) <= 90 else line[:89].rstrip() + "…"}'
                  for line in item.lines[:most]]
        if n > most:
            lines.append(f'    and {n - most} more')
    return lines


def clean_everything(where, lock, drop_unshared=False, say=print):
    """Delete everything qa_triage keeps, as Clean up and exit does, with the cache to
    itself; the lines to print, which say what was deleted, what was kept and what
    could not be deleted. Raises InUse if another qa_triage is using the cache."""
    with exclusive(lock, where.cache):
        found = find(where)
        result = delete_everything(found, where, drop_unshared, say)
    return summary(result) + found.problems
