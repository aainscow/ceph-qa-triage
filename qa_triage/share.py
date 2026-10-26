"""The shared library, as a git repository: taking it from where everyone shares
it, and sharing back what was learned.

The db setting names the library: a directory, or a git repository's URL, which is
cloned into the cache and brought up to date when qa_triage starts. qa_triage
share commits what has changed in it, the records, the nodes the tree learned, the
settled jobs and the scripts, on a branch of its own, pushes it, and proposes it as
a pull request, for a person to review there before everyone has it.
"""

import datetime
import getpass
import os
import re
import shutil
import subprocess

# What a library holds, as the settings that name each part.
PARTS = ('problems', 'nodes', 'labels')


def _git(directory, *args, check=True):
    p = subprocess.run(['git', '-C', directory, *args], capture_output=True, text=True,
                       timeout=300)
    if check and p.returncode:
        raise RuntimeError(f'git {" ".join(args)}: {p.stderr.strip() or p.stdout.strip()}')
    return p.stdout.strip()


def is_url(db):
    return bool(re.match(r'^(\w+://|git@)', str(db)))


def local(db, cache):
    """Where a library is here: its directory, or, for a URL, its clone's."""
    if not is_url(db):
        return os.path.expanduser(db)
    name = re.sub(r'\.git$', '', str(db).rstrip('/').rsplit('/', 1)[-1].rsplit(':', 1)[-1])
    return os.path.join(cache, 'db', name or 'library')


def update(db, cache, say=print):
    """Clone the library, or bring its clone up to date; its directory. A clone
    with changes not yet shared is left as it is."""
    directory = local(db, cache)
    if not is_url(db):
        return directory
    if not os.path.isdir(os.path.join(directory, '.git')):
        os.makedirs(os.path.dirname(directory), exist_ok=True)
        subprocess.run(['git', 'clone', '-q', str(db), directory], check=True, timeout=600)
        return directory
    if _git(directory, 'status', '--porcelain'):
        say(f'The library in {directory} has changes not shared yet: qa_triage share '
            'proposes them; it is not updated until then.')
        return directory
    # What was shared and merged since drops out, however it was merged.
    p = subprocess.run(['git', '-C', directory, 'pull', '-q', '--rebase'], capture_output=True,
                       text=True, timeout=300)
    if p.returncode:
        say(f'Could not update the library in {directory}: {p.stderr.strip()}')
    return directory


def changes(directory):
    """{part: [paths]} of what has changed in the library since its last commit."""
    found = {}
    for line in _git(directory, 'status', '--porcelain', '--untracked-files=all').splitlines():
        path = line[3:].strip().strip('"')
        part = path.split('/', 1)[0]
        found.setdefault(part, []).append(path)
    return found


def summary(found):
    words = {'problems': 'records', 'nodes': 'learned nodes', 'labels': 'settled-job files',
             'scripts': 'script files'}
    order = list(words)
    return ', '.join(f'{len(found[part])} {words.get(part, part)}' for part in
                     sorted(found, key=lambda part: (order.index(part) if part in order
                                                     else len(order), part)))


def share(directory, message=None, say=print, gh=None):
    """Commit the library's changes, and push the commit as a branch of its own, to
    propose as a pull request; with no remote, only commit them. The commit stays
    where it is, so that the changes are used here until everyone has them. What
    was done."""
    found = changes(directory)
    if not found:
        return 'Nothing to share: the library has no changes.'
    what = summary(found)
    message = message or f'Learned: {what}'
    remote = _git(directory, 'remote', check=False).split()
    _git(directory, 'add', '-A')
    _git(directory, 'commit', '-q', '-m', message)
    if not remote:
        return (f'Committed {what} in {directory}, which has no remote to share it with: '
                'git remote add origin <URL> gives it one.')
    branch = f'learned/{getpass.getuser()}-{datetime.datetime.now().strftime("%Y%m%d-%H%M%S")}'
    _git(directory, 'push', '-q', remote[0], f'HEAD:refs/heads/{branch}')
    url = _git(directory, 'remote', 'get-url', remote[0])
    said = f'Pushed {what} as {branch} to {url}.'
    gh = gh if gh is not None else shutil.which('gh')
    if gh and 'github.com' in url:
        body = 'What qa_triage learned, for review:\n\n' + '\n'.join(
            f'- {path}' for paths in found.values() for path in paths)
        p = subprocess.run([gh, 'pr', 'create', '--title', message, '--body', body,
                            '--head', branch], capture_output=True, text=True, timeout=300,
                           cwd=directory)
        said += (f' Proposed as {p.stdout.strip()}' if p.returncode == 0 else
                 f' Could not propose it: {p.stderr.strip()}')
    return said
