"""The shared library, as a git repository: taking it from where everyone shares
it, and sharing back what was learned.

The db setting names the library: a directory, or a git repository's URL, which is
cloned into the cache and brought up to date when qa_triage starts. qa_triage
share commits what has changed in it, the records, the tree's nodes, the
settled jobs and the scripts, on a branch of its own, pushes it, and proposes it as
a pull request, for a person to review there before everyone has it.

A URL may end in #branch, for a branch of the repository, or #branch:directory,
for a library in a directory of a branch, as a pull request into a bigger
repository holds it: such as ceph's, which anyone with write access to ceph may
push to. Only that directory is fetched, and what is learned is pushed to that
branch, code or not: those who may push to it cannot make branches beside it, and
the pull request is where it is reviewed.
"""

import datetime
import fcntl
import getpass
import os
import re
import shutil
import subprocess
import time
import tempfile

from triage_core import database

# What a library holds, as the settings that name each part; and the parts that are
# code, which runs on everyone's machine, and so is reviewed before it is used.
PARTS = ('problems', 'nodes', 'labels')


def is_code(path):
    """True if a file of the library is code, which runs on everyone's machine: a
    node, or a script; not nodes/wording.yaml, which only says how the tree's
    answers read."""
    part = path.split('/', 1)[0]
    return part == 'scripts' or part == 'nodes' and not path.endswith('.yaml')


def _git(directory, *args, check=True, strip=True):
    """What git says; stripped, unless not strip, as git status --porcelain must not
    be: each of its lines begins with two columns, the first a space for a change not
    staged."""
    p = subprocess.run(['git', '-C', directory, *args], capture_output=True, text=True,
                       timeout=300)
    if check and p.returncode:
        raise RuntimeError(f'git {" ".join(args)}: {p.stderr.strip() or p.stdout.strip()}')
    return p.stdout.strip() if strip else p.stdout


# The trailer of the commit a change is kept in, here, naming the job it is from.
TRAILER = 'Qa-Triage-Change'
# How the message of a lesson's commit begins the line that says why it teaches other
# runs nothing, if it does not: it settles its job, but the tool, as the lesson leaves
# the library, does not place the job there by itself (see learn.alone).
ALONE = 'It settles this job only: '


# Where the commit of each change that waits for a person's approval is kept, by
# name, for them to inspect it.
PENDING_REFS = 'refs/qa-triage/pending/'
# Where the commits made here and never pushed are kept, by their own: those the
# person chose not to push, to inspect; and those that did not go onto the library
# without them, or failed its checks there, for the analyst to make again.
DROPPED_REFS = 'refs/qa-triage/dropped/'
UNAPPLIED_REFS = 'refs/qa-triage/unapplied/'


def pending_commit(directory, writes, message, name):
    """A commit of writes ({path in the library: text}) onto the library's HEAD, for
    a person to inspect with git show before approving the change: made without
    touching the library's checkout, and kept by the ref PENDING_REFS + name.
    (the repository it is in, its id); None if the library is not in a git
    repository, or git could not make it."""
    top = root(directory)
    if not top:
        return None
    prefix = os.path.relpath(os.path.realpath(directory), os.path.realpath(top))
    prefix = '' if prefix == '.' else prefix + '/'
    with tempfile.TemporaryDirectory() as tmp:
        # An index of its own: the library's checkout, and what is staged in it, stay.
        env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tmp, 'index'))

        def git(*args, given=None):
            p = subprocess.run(['git', '-C', top, *args], input=given, capture_output=True,
                               text=True, timeout=120, env=env)
            if p.returncode:
                raise RuntimeError(p.stderr.strip())
            return p.stdout.strip()

        try:
            git('read-tree', 'HEAD')
            for path, text in sorted(writes.items()):
                blob = git('hash-object', '-w', '--stdin', given=text)
                git('update-index', '--add', '--cacheinfo', f'100644,{blob},{prefix}{path}')
            # A partial clone has not every file the tree names, nor needs them.
            tree = git('write-tree', '--missing-ok')
            commit = git('commit-tree', tree, '-p', 'HEAD', '-m', message)
            git('update-ref', PENDING_REFS + name, commit)
        except (OSError, subprocess.SubprocessError, RuntimeError):
            return None
    return top, commit


def drop_pending_commit(repository, name):
    """Forget the commit of a change that no longer waits for approval."""
    subprocess.run(['git', '-C', repository, 'update-ref', '-d', PENDING_REFS + name],
                   capture_output=True, timeout=60)


def is_url(db):
    return bool(re.match(r'^(\w+://|git@)', str(db)))


def parse(db):
    """(the repository's URL, its branch or None, the library's directory in it or
    '') of a db setting that is a URL."""
    url, _, rest = str(db).partition('#')
    branch, _, inside = rest.partition(':')
    return url, branch or None, inside.strip('/')


def _clone(db, cache, folder='db', named=None):
    """The clone of a URL: cache/folder/named, or named after the repository (and the
    branch). A DB's are in cache/dbs, named by database.clone_name."""
    url, branch, _ = parse(db)
    name = re.sub(r'\.git$', '', url.rstrip('/').rsplit('/', 1)[-1].rsplit(':', 1)[-1])
    return os.path.join(cache, folder,
                        named or (name or 'library') + (f'-{branch}' if branch else ''))


def local(db, cache, folder='db', named=None):
    """Where a library is here: its directory, or, for a URL, its clone's, or the
    directory in its clone that it is in."""
    if not is_url(db):
        return os.path.expanduser(db)
    inside = parse(db)[2]
    clone = _clone(db, cache, folder, named)
    return os.path.join(clone, *inside.split('/')) if inside else clone


class Refused(RuntimeError):
    """What a DB that is private, or shares only with some hosts, does not let be sent
    to or fetched from a remote (see database.Database.allows)."""


def guard(url):
    """Refused, before anything is fetched or pushed, unless the DB in use allows the
    remote url."""
    db = database.current()
    if db is not None and not db.allows(url):
        only = ', '.join(db.site('share_only') or []) or 'nowhere'
        raise Refused(f'{url} is not a host the DB {db.name or db.source} may share with '
                      f'(it is {"private" if db.site("private") else "shared"}, with '
                      f'{only}): nothing was fetched or sent')


def guard_branch(directory):
    """Refused unless the clone in directory is on the branch the DB says it publishes
    to (publish: branch), if it says: lessons and answers are pushed only there."""
    db = database.current()
    want = db.get('publish.branch') if db is not None else None
    if not want:
        return
    have = _git(directory, 'rev-parse', '--abbrev-ref', 'HEAD', check=False)
    if have and have != want:
        raise Refused(f'the DB {db.name or db.source} publishes to {want}, and {directory} is '
                      f'on {have}: nothing was pushed')


def guard_remotes(directory):
    """guard, for each remote of the clone in directory."""
    if database.current() is None:
        return
    for line in _git(directory, 'remote', '-v', check=False).splitlines():
        words = line.split()
        if len(words) > 1:
            guard(words[1])


def nested(directory):
    """True if the library at directory is a directory of a bigger repository's
    branch, as a pull request's is."""
    return bool(_git(directory, 'rev-parse', '--show-prefix', check=False))


def update(db, cache, say=print, folder='db', named=None):
    """Clone the library, or bring its clone up to date; its directory. A clone
    with changes not yet shared is left as it is."""
    directory = local(db, cache, folder, named)
    if not is_url(db):
        return directory
    url, branch, inside = parse(db)
    # Before anything is made for it.
    guard(url)
    clone = _clone(db, cache, folder, named)
    os.makedirs(os.path.dirname(clone), exist_ok=True)
    # One qa_triage at a time clones it, or brings it up to date: several started at
    # once on an empty cache would each clone into the same place.
    with open(f'{clone}.lock', 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _update(directory, clone, url, branch, inside, say)


def _update(directory, clone, url, branch, inside, say):
    if not os.path.isdir(os.path.join(clone, '.git')):
        argv = ['git', 'clone', '-q'] + (['--single-branch', '--branch', branch] if branch
                                         else [])
        if inside:
            # Of a big repository, only the directory, as it is now.
            argv += ['--depth', '1', '--filter=blob:none', '--sparse']
        guard(url)
        subprocess.run(argv + [url, clone], check=True, timeout=1800)
        if inside:
            _git(clone, 'sparse-checkout', 'set', inside)
        return directory
    found = changes(directory)
    if found:
        # Made here and never shared, as a lesson whose push failed leaves them, and
        # checked against the library as it was then: set aside, where git keeps them,
        # so that the library others share is not held back for them.
        when = time.strftime('%Y-%m-%d %H:%M')
        _git(directory, 'stash', 'push', '-q', '--include-untracked', '-m',
             f'qa_triage: {summary(found)} not shared, set aside on {when}', '--', '.')
        say(f'The library in {directory} had {summary(found)} changed here and never '
            'shared. They were set aside so that the library could be brought up to date. '
            f'To list them, run: git -C {directory} stash list. To bring them back, run '
            'git stash pop there; qa_triage share can then propose them.')
    # Commits made here and never pushed, as a lesson's are until it pushes them, are
    # left as they are, on the library they were made on: qa_triage says what they are
    # as it starts, and the person decides (see unpushed). Without them, the library
    # is brought up to date.
    guard_remotes(directory)
    subprocess.run(['git', '-C', directory, 'fetch', '-q'], capture_output=True, timeout=300)
    if unpushed(directory):
        return directory
    # What was shared and merged since drops out, however it was merged.
    p = _pull(directory)
    if p.returncode:
        say(f'Could not update the library in {directory}: {p.stderr.strip()}')
    return directory


# The job a commit made here is from: its trailer's, or, for one made before commits
# had a trailer, its subject's.
FROM_TRAILER = re.compile(rf'^{TRAILER}: (\S+)/(\d+)\s*$', re.M)
FROM_SUBJECT = re.compile(r'^(?:Learned from|Tracked) (\S+)/(\d+)\b')


def unpushed(directory):
    """The commits here that the library's remote has not got, as far as it was last
    fetched, the oldest first: each {commit, sha, subject, run, job, alone}, run and
    job None for one no lesson made, and alone why it teaches other runs nothing, or
    None. One whose change the remote has already, as when a pull
    request of it was merged, is not one. [] with none, or no remote branch."""
    marks = _git(directory, 'cherry', '@{u}', 'HEAD', check=False).split('\n')
    wanted = {line[2:] for line in marks if line.startswith('+ ')}
    if not wanted:
        return []
    out = _git(directory, 'log', '--reverse', '--topo-order', '--format=%H%x01%s%x01%B%x00',
               '@{u}..HEAD',
               check=False, strip=False)
    found = []
    for entry in out.split('\0'):
        if entry.count('\x01') < 2:
            continue
        commit, subject, body = entry.strip('\n').split('\x01', 2)
        if commit not in wanted:
            continue
        m = FROM_TRAILER.search(body) or FROM_SUBJECT.match(subject)
        found.append({'commit': commit[:10], 'sha': commit, 'subject': subject,
                      'run': m.group(1) if m else None, 'job': m.group(2) if m else None,
                      'alone': alone_of(body)})
    return found


def alone_of(message):
    """Why the lesson a commit's message is of teaches other runs nothing, as the
    line that begins with ALONE says; None if it says nothing of it."""
    return next((line.strip() for line in message.splitlines()
                 if line.startswith(ALONE)), None)


def behind(directory):
    """How many commits the library's remote has, as far as it was last fetched, that
    the library here has not: what others pushed since it was brought up to date."""
    n = _git(directory, 'rev-list', '--count', 'HEAD..@{u}', check=False)
    return int(n) if n.isdigit() else 0


def drop_unpushed(directory, say=print):
    """Delete the commits here not pushed yet, and bring the library up to date with
    its remote; any change not committed stays, as reset --keep keeps it. git reflog
    still has them, for a while."""
    p = subprocess.run(['git', '-C', directory, 'reset', '-q', '--keep', '@{u}'],
                       capture_output=True, text=True, timeout=120)
    if p.returncode:
        raise RuntimeError(f'could not delete them: {p.stderr.strip()[-300:]}')
    p = _pull(directory)
    if p.returncode:
        say(f'Could not update the library in {directory}: {p.stderr.strip()}')


def push_unpushed(directory, say=print):
    """Push the commits here not pushed yet, each a change a person kept, as push_kept
    does, without checking them: what was done, in a line."""
    return push_kept(directory, say=say)['said']


def push_kept(directory, drop=(), test=None, say=print):
    """Push the commits here not pushed yet, but those that begin with one of drop,
    which the person chose not to push: those are kept under DROPPED_REFS, to inspect.

    Unless none is dropped and no one pushed since they were made, the rest are put
    onto the library's remote as it is now, one at a time, the oldest first, as git
    cherry-pick puts them. Each that is then on a library it was not made on, as one
    after a commit dropped is, or each if others pushed since, is checked there:
    test(commit) gives the lines of what fails, [] if nothing does. One that does not
    go on, as it and what it is put onto change the same lines, or that fails, is
    taken off again and kept under UNAPPLIED_REFS, and those after it are checked. A
    change not committed is set aside meanwhile, and put back. If someone pushes
    while it is done, what passed goes onto theirs as git rebase puts it, unchecked.

    {pushed, dropped, failed: [(commit, why, in lines)], said: what was done, in a
    line}, each commit as unpushed gives it."""
    guard_remotes(directory)
    guard_branch(directory)
    subprocess.run(['git', '-C', directory, 'fetch', '-q'], capture_output=True, timeout=300)
    commits = unpushed(directory)
    done = {'pushed': [], 'dropped': [], 'failed': [], 'said': ''}
    if not commits:
        done['said'] = 'Nothing to push: every change made here is pushed.'
        return done
    done['dropped'] = [c for c in commits if any(d and c['sha'].startswith(d) for d in drop)]
    moved = behind(directory) > 0
    if done['dropped'] or moved:
        trouble = _put_on(directory, commits, done, moved, test, say)
        if trouble:
            done['said'] = trouble
            return done
    else:
        done['pushed'] = list(commits)
    said = []
    if done['pushed']:
        p = _push(directory)
        if p.returncode:
            done['said'] = f'Not pushed, they stay here: {p.stderr.strip()[-300:]}'
            return done
        url = _git(directory, 'remote', 'get-url', _git(directory, 'remote').split()[0])
        said.append(f'Pushed {_changes(len(done["pushed"]))} to {url}.')
    if done['dropped']:
        said.append(f'Not pushed, as you chose: {_changes(len(done["dropped"]))}, kept for '
                    f'you to inspect (git -C {directory} for-each-ref {DROPPED_REFS}).')
    if done['failed']:
        said.append(f'Set aside: {_changes(len(done["failed"]))} that could not be applied to '
                    'the library as it is now, or failed its checks there.')
    if not done['pushed'] and not done['failed']:
        said.append('The library matches what everyone else has.')
    done['said'] = ' '.join(said)
    return done


def _changes(n):
    return f'{n} change{"" if n == 1 else "s"}'


def _push(directory):
    """git push; if someone pushed meanwhile, once more, onto theirs, as a rebase puts
    it. The process."""
    p = subprocess.run(['git', '-C', directory, 'push', '-q'], capture_output=True, text=True,
                       timeout=300)
    if p.returncode and _pull(directory).returncode == 0:
        p = subprocess.run(['git', '-C', directory, 'push', '-q'], capture_output=True,
                           text=True, timeout=300)
    return p


def _put_on(directory, commits, done, moved, test, say):
    """Put commits, but those done drops, onto the library's remote as it is now, one
    at a time, as push_kept says, into done: None once done, or why it could not be,
    in a line, the library left as it was."""
    for c in done['dropped']:
        _git(directory, 'update-ref', DROPPED_REFS + c['sha'], c['sha'])
    head = _git(directory, 'rev-parse', 'HEAD')
    found = changes(directory)
    if found:
        _git(directory, 'stash', 'push', '-q', '--include-untracked', '-m',
             f'qa_triage: {summary(found)} set aside while the changes made here were pushed',
             '--', '.')
    try:
        _git(directory, 'reset', '-q', '--keep', '@{u}')
        # Whether the commit is on a library it was not made on.
        off = moved
        for c in commits:
            if c in done['dropped']:
                off = True
                continue
            p = subprocess.run(['git', '-C', directory, 'cherry-pick', c['sha']],
                               capture_output=True, text=True, timeout=300)
            if p.returncode:
                both = _git(directory, 'diff', '--name-only', '--relative', '--diff-filter=U',
                            check=False).split()
                subprocess.run(['git', '-C', directory, 'cherry-pick', '--abort'],
                               capture_output=True, timeout=120)
                if not both and 'empty' in p.stdout + p.stderr:
                    # What it changes, the library has already.
                    continue
                said = (p.stderr or p.stdout).strip().splitlines()
                done['failed'].append((c, [
                    'it does not apply to the library as it is now: git cannot merge its '
                    f'changes to {", ".join(both)} with what is there' if both else
                    f'git cannot apply it: {said[-1] if said else p.returncode}']))
            elif off and test:
                why = test(dict(c, sha=_git(directory, 'rev-parse', 'HEAD')))
                if not why:
                    done['pushed'].append(c)
                    continue
                _git(directory, 'reset', '-q', '--keep', 'HEAD~1')
                done['failed'].append((c, list(why)))
            else:
                done['pushed'].append(c)
                continue
            _git(directory, 'update-ref', UNAPPLIED_REFS + c['sha'], c['sha'])
            off = True
    except Exception as e:  # noqa: BLE001 - whatever stops it, the commits stay here
        subprocess.run(['git', '-C', directory, 'cherry-pick', '--abort'], capture_output=True,
                       timeout=120)
        subprocess.run(['git', '-C', directory, 'reset', '-q', '--hard', head],
                       capture_output=True, timeout=120)
        done['pushed'], done['failed'] = [], []
        if not isinstance(e, (RuntimeError, OSError, subprocess.TimeoutExpired)):
            # Not git's: as a check that cannot run says, for the person.
            raise
        return f'Not pushed: {e}. The changes made here stay as they were.'
    finally:
        if found:
            p = subprocess.run(['git', '-C', directory, 'stash', 'pop', '-q'],
                               capture_output=True, text=True, timeout=120)
            if p.returncode:
                say(f'The {summary(found)} changed here and not committed are still set aside. '
                    f'To list them, run: git -C {directory} stash list')
    return None


def touched(directory, commit):
    """The paths, in the library, of what commit changes."""
    out = _git(directory, 'show', '--name-only', '--relative', '--format=', commit,
               check=False)
    return [line for line in out.splitlines() if line.strip()]


def file_at(directory, commit, path):
    """The text of the library's file path as commit has it; None if it has none."""
    p = subprocess.run(['git', '-C', directory, 'show', f'{commit}:./{path}'],
                       capture_output=True, text=True, timeout=60)
    return p.stdout if p.returncode == 0 else None


def shown(directory, commit, most=20000):
    """What commit says and changes, as git show says it, cut to most characters."""
    text = _git(directory, 'show', '--stat', '--patch', '--relative', commit, check=False,
                strip=False)
    return text if len(text) <= most else f'{text[:most]}\n[... the rest is cut]\n'


def forget_unapplied(directory, sha):
    """Forget the commit kept under UNAPPLIED_REFS, once it is made again."""
    _git(directory, 'update-ref', '-d', UNAPPLIED_REFS + sha, check=False)


def _pull(directory, *more):
    """git pull --rebase in directory, with more; a rebase that stops is aborted,
    leaving the library as it was, never part way through one. The process."""
    p = subprocess.run(['git', '-C', directory, 'pull', '-q', '--rebase', *more],
                       capture_output=True, text=True, timeout=300)
    if p.returncode:
        subprocess.run(['git', '-C', directory, 'rebase', '--abort'], capture_output=True,
                       timeout=120)
    return p


def changes(directory):
    """{part: [paths]} of what has changed in the library since its last commit, its
    paths relative to the library."""
    found = {}
    prefix = _git(directory, 'rev-parse', '--show-prefix', check=False)
    for line in _git(directory, 'status', '--porcelain', '--untracked-files=all',
                     '--', '.', strip=False).splitlines():
        if not line.strip():
            continue
        path = line[3:].strip().strip('"')
        path = path[len(prefix):] if prefix and path.startswith(prefix) else path
        part = path.split('/', 1)[0]
        found.setdefault(part, []).append(path)
    return found


def summary(found):
    words = {'problems': 'records', 'nodes': 'nodes', 'labels': 'settled-job files',
             'paths': 'tree-path files', 'memory': 'memory files', 'scripts': 'script files'}
    order = list(words)
    return ', '.join(f'{len(found[part])} {words.get(part, part)}' for part in
                     sorted(found, key=lambda part: (order.index(part) if part in order
                                                     else len(order), part)))


def root(path):
    """The top of the git repository that path is in, or None."""
    p = subprocess.run(['git', '-C', path, 'rev-parse', '--show-toplevel'], capture_output=True,
                       text=True, timeout=60)
    return p.stdout.strip() if p.returncode == 0 else None


def sync(directory, say=print):
    """Bring the library at directory up to date with its remote, before it is
    changed, so that a change is made to what everyone has: changes not committed
    yet are set aside and put back. True if it moved."""
    if not _git(directory, 'remote', check=False):
        return False
    guard_remotes(directory)
    before = _git(directory, 'rev-parse', 'HEAD', check=False)
    p = _pull(directory, '--autostash')
    if p.returncode:
        say(f'Could not bring the library in {directory} up to date: '
            f'{(p.stderr or p.stdout).strip()[-300:]}')
        return False
    return _git(directory, 'rev-parse', 'HEAD', check=False) != before


class Moved(Exception):
    """Someone pushed to the library's branch after a change was checked against
    it: the change was taken back, to be checked again against what they pushed."""


def publish(directory, message, say=print, gh=None, checked=False, own=None):
    """Commit the library's changes, bring it up to date, and push them to its
    branch, for everyone to have at once; if the remote does not take the push, as
    when the person may not write to it, propose them as share does. A change to
    code, nodes or scripts, which runs on everyone's machine, is always
    proposed, for a person to review first. What was done.

    A checked change, one checked against the library as it is here, is pushed only
    onto that: not merged with what others pushed since, which no one checked it
    with. If someone did, the commit is taken back and Moved raised, saying what
    they pushed.

    own, if given, is the paths a lesson's change wrote, relative to the library,
    which it committed here as it wrote them (see commit_here): that commit is pushed,
    and only what it wrote, with the tree-path files, which are bookkeeping, if they
    are not committed yet. Any other change made here and not shared stays as it is,
    the person's own, to share or not: it is not swept into a commit that is not
    its.

    A DB that says publish: branch is published to that branch only; one that says
    publish: data_only: pr has even data proposed, as share does, never pushed."""
    guard_remotes(directory)
    guard_branch(directory)
    db = database.current()
    if db is not None and db.get('publish.data_only') == 'pr' and not nested(directory) \
            and _git(directory, 'remote', check=False):
        return share(directory, message, say, gh)
    found = changes(directory)
    if own is not None:
        found = {part: kept for part, paths in found.items()
                 if (kept := [path for path in paths if path in own or part == 'paths'])}
    # Changes committed here already, as a lesson's are as they are written, are
    # pushed as they are: the files of the commits not pushed yet.
    committed = ahead(directory)
    if not found and not committed:
        return 'Nothing to publish: the library has no changes.'
    if not _git(directory, 'remote', check=False):
        if not found:
            return f'Committed {summary(committed)} here. The library has no remote to push to.'
        return share(directory, message, say, gh)
    if any(is_code(path) for paths in _union(found, committed).values() for path in paths) \
            and not nested(directory):
        if not found:
            return _propose_committed_code(directory, message, committed, gh)
        return _propose_code(directory, message, found, gh)
    if found:
        paths = ['.'] if own is None else [path for paths in found.values() for path in paths]
        _git(directory, 'add', '-A', '--', *paths)
        _git(directory, 'commit', '-q', '-m', message, *(['--', *paths] if own is not None
                                                         else []))
    found = _union(found, committed)
    if checked:
        pushed = subprocess.run(['git', '-C', directory, 'push', '-q'], capture_output=True,
                                text=True, timeout=300)
        if pushed.returncode and re.search(r'fetch first|non-fast-forward', pushed.stderr):
            _take_back(directory, message)
            subprocess.run(['git', '-C', directory, 'fetch', '-q'], capture_output=True,
                           timeout=300)
            theirs = _git(directory, 'log', '--format=%h %an: %s', 'HEAD..@{u}',
                          check=False).splitlines()
            raise Moved('the library changed while this change was checked: ' +
                        ('; '.join(theirs[:3]) + (f' and {len(theirs) - 3} more'
                                                   if len(theirs) > 3 else '')
                         if theirs else 'someone pushed to it'))
        if pushed.returncode == 0:
            url = _git(directory, 'remote', 'get-url', _git(directory, 'remote').split()[0])
            return f'Pushed {summary(found)} to {url}.'
        say(f'The library\'s remote rejected the push ({pushed.stderr.strip()[-200:]}). '
            'Proposing it as a pull request instead.')
        return _propose(directory, message, found, gh)
    pulled = _pull(directory)
    if pulled.returncode:
        return (f'Committed {summary(found)}, but could not update the library '
                f'to push it: {pulled.stderr.strip()[-300:]}')
    pushed = subprocess.run(['git', '-C', directory, 'push', '-q'], capture_output=True,
                            text=True, timeout=300)
    if pushed.returncode == 0:
        url = _git(directory, 'remote', 'get-url', _git(directory, 'remote').split()[0])
        return f'Pushed {summary(found)} to {url}.'
    say(f'The library\'s remote rejected the push ({pushed.stderr.strip()[-200:]}). '
        'Proposing it as a pull request instead.')
    return _propose(directory, message, found, gh)


def share(directory, message=None, say=print, gh=None):
    """Commit the library's changes, and push the commit as a branch of its own, to
    propose as a pull request; with no remote, only commit them. The commit stays
    where it is, so that the changes are used here until everyone has them. What
    was done."""
    guard_remotes(directory)
    found = changes(directory)
    if not found:
        return 'Nothing to share: the library has no changes.'
    if nested(directory):
        # A pull request's branch is shared already: it is pushed to.
        return publish(directory, message or f'Learned: {summary(found)}', say, gh)
    what = summary(found)
    message = message or f'Learned: {what}'
    remote = _git(directory, 'remote', check=False).split()
    _git(directory, 'add', '-A')
    _git(directory, 'commit', '-q', '-m', message)
    if not remote:
        return (f'Committed {what} in {directory}. It has no remote to share it with; add '
                'one with: git remote add origin <URL>')
    return _propose(directory, message, found, gh)


def _branch():
    return f'learned/{getpass.getuser()}-{datetime.datetime.now().strftime("%Y%m%d-%H%M%S")}'


def commit_here(directory, paths, message):
    """Commit paths, relative to the library at directory, here and at once, with
    message, as each change is written: nothing it wrote is left uncommitted, whether
    it is pushed now, later or never. The commit's id; None if the library is not in a
    git repository, or nothing changed."""
    if not paths or not root(directory):
        return None
    _git(directory, 'add', '-A', '--', *paths, check=False)
    if not _git(directory, 'diff', '--cached', '--name-only', '--', *paths, check=False):
        return None
    _git(directory, 'commit', '-q', '-m', message, '--', *paths)
    return _git(directory, 'rev-parse', 'HEAD')


def ahead(directory):
    """{part: [paths]} of what the commits here that its remote has not got yet
    change; {} with none, or no remote branch."""
    found = {}
    names = _git(directory, 'diff', '--name-only', '--relative', '@{u}...HEAD', check=False)
    if 'fatal' in names:
        return {}
    for path in names.splitlines():
        if path.strip():
            found.setdefault(path.split('/', 1)[0], []).append(path)
    return found


def _union(*parts):
    """{part: [paths]} of each of parts, together."""
    found = {}
    for each in parts:
        for part, paths in each.items():
            found.setdefault(part, [])
            found[part] += [path for path in paths if path not in found[part]]
    return found


def _take_back(directory, message):
    """Take back the newest commits here that are the change message is the message
    of, by its trailer (the newest one, if it has none), for it to be checked again:
    keeping any other change here that is not committed, as reset --keep does; if
    one is in a file the commits changed, it is set aside, as stash keeps it."""
    trailer = next((line for line in message.splitlines()
                    if line.startswith(f'{TRAILER}:')), None)
    count = 0
    if trailer:
        bodies = _git(directory, 'log', '--format=%B%x00', '@{u}..HEAD', check=False,
                      strip=False)
        for body in ([] if 'fatal' in bodies else bodies.split('\0')):
            if trailer not in body.splitlines():
                break
            count += 1
    target = f'HEAD~{count or 1}'
    if subprocess.run(['git', '-C', directory, 'reset', '-q', '--keep', target],
                      capture_output=True, timeout=120).returncode:
        _git(directory, 'stash', 'push', '-q', '--include-untracked', '-m',
             'qa_triage: changes not shared, set aside on taking back a change to check '
             'it again', '--', '.')
        _git(directory, 'reset', '-q', '--hard', target)


def _propose_committed_code(directory, message, found, gh=None):
    """A change to code committed here already: proposed from a branch of its own,
    and taken back here, so that the library here is as everyone has it until a
    person has reviewed and merged it, as _propose_code leaves it."""
    branch = _branch()
    _git(directory, 'branch', branch, 'HEAD')
    start = _git(directory, 'rev-parse', '--abbrev-ref', 'HEAD')
    _git(directory, 'checkout', '-q', branch)
    try:
        said = _push_and_propose(directory, branch, message, found, gh)
    finally:
        _git(directory, 'checkout', '-q', start)
    _take_back(directory, message)
    return (said + ' It changes code (nodes or scripts), so it will not be used here '
            'either until someone has reviewed and merged it.')


def _propose(directory, message, found, gh=None):
    """Push the commit at HEAD as a branch of its own, and propose it as a pull
    request. What was done."""
    return _push_and_propose(directory, _branch(), message, found, gh)


def _propose_code(directory, message, found, gh=None):
    """Commit a change to code on a branch of its own, and propose it, leaving the
    library here as everyone has it: the code runs here too only once a person has
    reviewed and merged it. What was done."""
    branch, start = _branch(), _git(directory, 'rev-parse', '--abbrev-ref', 'HEAD')
    _git(directory, 'checkout', '-q', '-b', branch)
    _git(directory, 'add', '-A')
    _git(directory, 'commit', '-q', '-m', message)
    try:
        said = _push_and_propose(directory, branch, message, found, gh)
    finally:
        _git(directory, 'checkout', '-q', start)
    return (said + ' It changes code (nodes or scripts), so it will not be used here '
            'either until someone has reviewed and merged it.')


def _push_and_propose(directory, branch, message, found, gh=None):
    """Push HEAD as branch, to the library's remote, or, if that does not take it, to
    the person's own fork of it on GitHub; and propose it there as a pull request.
    What was done."""
    what = summary(found)
    remote = _git(directory, 'remote', check=False).split()
    url = _git(directory, 'remote', 'get-url', remote[0])
    gh = gh if gh is not None else shutil.which('gh')
    head, where = branch, url
    pushed = subprocess.run(['git', '-C', directory, 'push', '-q', remote[0],
                             f'HEAD:refs/heads/{branch}'], capture_output=True, text=True,
                            timeout=300)
    if pushed.returncode:
        fork = _fork(url, gh) if gh else None
        if not fork:
            return (f'Committed {what}, but could not push it ({pushed.stderr.strip()[-200:]}) '
                    'or push it to a fork. It stays here.')
        me, where = fork
        pushed = subprocess.run(['git', '-C', directory, 'push', '-q', where,
                                 f'HEAD:refs/heads/{branch}'], capture_output=True, text=True,
                                timeout=300)
        if pushed.returncode:
            return f'Committed {what}, but could not push it to {where}. It stays here.'
        head = f'{me}:{branch}'
    said = f'Pushed {what} as {branch} to {where}.'
    if gh and 'github.com' in url:
        body = 'What qa_triage learned, for review:\n\n' + '\n'.join(
            f'- {path}' for paths in found.values() for path in paths)
        p = subprocess.run([gh, 'pr', 'create', '--title', message.splitlines()[0],
                            '--body', body, '--head', head], capture_output=True, text=True,
                           timeout=300, cwd=directory)
        said += (f' Proposed as {p.stdout.strip()}' if p.returncode == 0 else
                 f' Could not propose it: {p.stderr.strip()}')
    return said


def _fork(url, gh):
    """(the person's GitHub login, the URL of their fork) of the GitHub repository
    at url, forked if they have none; None if it is theirs, or cannot be forked."""
    found = re.search(r'github\.com[:/]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$', url)
    if not found:
        return None
    owner, repo = found.groups()
    me = subprocess.run([gh, 'api', 'user', '--jq', '.login'], capture_output=True,
                        text=True, timeout=120).stdout.strip()
    if not me or me == owner:
        return None
    p = subprocess.run([gh, 'repo', 'fork', f'{owner}/{repo}', '--clone=false',
                        '--remote=false'], capture_output=True, text=True, timeout=300)
    if p.returncode and 'already exists' not in (p.stderr + p.stdout):
        return None
    return me, url.replace(f'{owner}/{repo}', f'{me}/{repo}')
