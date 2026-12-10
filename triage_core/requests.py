"""Feature requests: what a person wants a tool to do next, written down where the
tool's code is, for whoever works on it to pick up, agree with them, and build.

A request is a file of its own in feature-requests/ of the tool's repository, which
the tool commits alone, and pushes to the branch of the repository it was cloned from
that its clone names (main, most often), so that whoever works on the tool sees it:

    ---
    title: Suggest an owner for an issue nobody owns
    tool: bug_scrub
    by: A Person
    date: 2026-11-25
    status: proposed
    ---
    What the feature is, and what it must do.

Its status is proposed until someone who will build it agrees what it is with the
person who asked (agreed), and then done, or declined, with why, in the file. Pushing
a request only asks for the feature: nothing is built because of it until then.

The commit pushed is the request alone, made apart on top of what the repository has
(see publish): the person's checkout, its index and the branch they are on are left
as they are, and nothing else of theirs is pushed. If someone pushed first, it is made
again on top of theirs; requests are each a file of their own, so they never conflict.
A clone that is a directory of a bigger repository, as ceph's has qa_triage, pushes
none: the request is for the tool's own repository.
"""

import datetime
import os
import re
import subprocess
import tempfile

import yaml

DIRECTORY = 'feature-requests'
STATUSES = ('proposed', 'agreed', 'done', 'declined')
REMOTE = 'origin'
# What git says when a push lost a race with someone else's.
BEHIND = re.compile(r'(?i)rejected|non-fast-forward|fetch first|stale info')


def slug(title):
    return re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')[:60] or 'request'


def _git(root, *args, env=None, timeout=300):
    return subprocess.run(['git', '-C', root, *args], capture_output=True, text=True,
                          check=True, env=env, timeout=timeout).stdout.strip()


def _why(e):
    said = (getattr(e, 'stderr', '') or str(e)).strip()
    return said.splitlines()[-1] if said else type(e).__name__


def person(root):
    """Who asks: git's user.name in root, or else the login."""
    try:
        return _git(root, 'config', 'user.name') or os.environ.get('USER', 'someone')
    except (OSError, subprocess.CalledProcessError):
        return os.environ.get('USER', 'someone')


def write(root, tool, title, text, by, today=None):
    """Write a request in root's feature-requests/, and return its path."""
    title, text = ' '.join(title.split()), text.strip()
    if not title or not text:
        raise ValueError('a feature request needs a title, and what the feature must do')
    today = today or datetime.date.today().isoformat()
    directory = os.path.join(root, DIRECTORY)
    os.makedirs(directory, exist_ok=True)
    name, n = f'{today}-{slug(title)}', 1
    while os.path.exists(os.path.join(directory, f'{name}.md' if n == 1 else f'{name}-{n}.md')):
        n += 1
    path = os.path.join(directory, f'{name}.md' if n == 1 else f'{name}-{n}.md')
    head = yaml.safe_dump({'title': title, 'tool': tool, 'by': by, 'date': today,
                           'status': 'proposed'}, sort_keys=False, allow_unicode=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(f'---\n{head}---\n{text}\n')
    return path


def commit(root, path):
    """Commit the request at path, alone: whatever else root has staged or changed
    stays as it is. Its commit."""
    with open(path, encoding='utf-8') as f:
        title = read_text(f.read())[0].get('title', os.path.basename(path))
    rel = os.path.relpath(path, root)
    _git(root, 'add', '--', rel)
    _git(root, 'commit', '--quiet', '-m', f'Feature request: {title}', '--', rel)
    return _git(root, 'rev-parse', '--short', 'HEAD')


def upstream(root, remote=REMOTE):
    """The branch of remote that requests are pushed to: the one its HEAD names, as a
    clone has it, else main."""
    try:
        return _git(root, 'symbolic-ref', '--short', f'refs/remotes/{remote}/HEAD').split(
            '/', 1)[1]
    except (subprocess.CalledProcessError, OSError, IndexError):
        return 'main'


def _in_repository(root, path):
    """path, as the repository names it, from its top."""
    return _git(root, 'rev-parse', '--show-prefix') + os.path.relpath(path, root)


def pushed(root, path, remote=REMOTE, branch=None):
    """True if remote's branch, as it was last fetched, has the request at path as it is
    here. Nothing is asked of the remote."""
    branch = branch or upstream(root, remote)
    try:
        theirs = _git(root, 'rev-parse', f'refs/remotes/{remote}/{branch}:'
                                         f'{_in_repository(root, path)}')
        return theirs == _git(root, 'hash-object', '--', os.path.relpath(path, root))
    except (subprocess.CalledProcessError, OSError):
        return False


def publish(root, path, remote=REMOTE, branch=None, tries=3):
    """Push the request at path to remote's branch (by default the one its HEAD names),
    as a commit of the request alone on top of what the branch has, made apart: the
    working tree, the index and the branch checked out here are left as they are. If
    someone pushed first, it is made again on top of theirs, up to tries times. None if
    it was pushed, or was there already; else why not, and its commit here is kept, for
    a later try."""
    try:
        if _git(root, 'rev-parse', '--show-prefix'):
            return ('this checkout is a directory of a bigger repository, whose branch is not '
                    'the tool\'s to push to: ask for the feature in the tool\'s own repository')
        branch = branch or upstream(root, remote)
        rel = _in_repository(root, path)
        with open(path, encoding='utf-8') as f:
            title = read_text(f.read())[0].get('title', os.path.basename(path))
        blob = _git(root, 'hash-object', '-w', '--', rel)
        for _ in range(tries):
            _git(root, 'fetch', '-q', remote,
                 f'+refs/heads/{branch}:refs/remotes/{remote}/{branch}')
            if pushed(root, path, remote, branch):
                return None
            base = _git(root, 'rev-parse', f'refs/remotes/{remote}/{branch}')
            with tempfile.TemporaryDirectory(prefix='request-') as tmp:
                env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tmp, 'index'))
                _git(root, 'read-tree', base, env=env)
                _git(root, 'update-index', '--add', '--cacheinfo', f'100644,{blob},{rel}',
                     env=env)
                tree = _git(root, 'write-tree', env=env)
            commit = _git(root, 'commit-tree', tree, '-p', base, '-m',
                          f'Feature request: {title}')
            try:
                _git(root, 'push', '-q', remote, f'{commit}:refs/heads/{branch}')
            except subprocess.CalledProcessError as e:
                if BEHIND.search(e.stderr or ''):
                    continue
                raise
            _git(root, 'update-ref', f'refs/remotes/{remote}/{branch}', commit)
            return None
        return f'{remote}\'s {branch} kept moving on while it was pushed, {tries} times'
    except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired) as e:
        return _why(e)


def read_text(text):
    """(its fields, its description) of a request's text."""
    m = re.match(r'---\n(.*?)\n---\n?(.*)', text, re.S)
    if not m:
        return {}, text
    return yaml.safe_load(m.group(1)) or {}, m.group(2).strip()


def listed(root, statuses=('proposed', 'agreed')):
    """[(path, fields, description)] of the requests in root whose status is one of
    statuses, the oldest first."""
    directory = os.path.join(root, DIRECTORY)
    out = []
    for name in sorted(os.listdir(directory)) if os.path.isdir(directory) else []:
        if name.endswith('.md'):
            with open(os.path.join(directory, name), encoding='utf-8') as f:
                fields, text = read_text(f.read())
            if fields.get('status', 'proposed') in statuses:
                out.append((os.path.join(directory, name), fields, text))
    return out
