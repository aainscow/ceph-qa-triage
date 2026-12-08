"""A scrub shared through git (https://pad.ceph.com/p/bug_scrub_brainstorm, 21): at the
start of a bug scrub, which may last several meetings, one person reads the list from
the tracker, once (bug_scrub extract), and commits what was read to a git repository:
the scrub, and the snapshot of each of its issues, all text. Everyone who scrubs it
pulls that, and reviews the same list as of the same moment without reading the
tracker: so the review opens at once, its people can split it equally and change
their part without reading it again, and they can leave it and come back to it.

A list's scrub is a directory of the repository, named after the list:

    <list>/scrub.json                  when it was read, the bug scrub before it, the
                                       tags the tracker held, and each issue's result,
                                       its snapshot named relative to <list>/
    <list>/issues/<issue>/<snapshot>/  each issue as it was read (see snapshot)
    <list>/developers.json             the team issues nobody owns are spread among

A new extract of a list takes its place; git keeps the ones before. What each person
does in their review (what they agreed, said, sent, judged) stays in their own cache.
The tracker is read with no key, as the scrub reads it, so a shared scrub holds only
what anyone can read there.
"""

import json
import os
import shutil
import subprocess

from .developers import Developer

FILE = 'scrub.json'
DEVELOPERS = 'developers.json'


def _git(repo, *args, timeout=120):
    return subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True,
                          check=True, timeout=timeout).stdout.strip()


def _why(e):
    """What a git command that failed said, in a line."""
    said = (getattr(e, 'stderr', '') or getattr(e, 'output', '') or str(e)).strip()
    return said.splitlines()[-1] if said else type(e).__name__


def of(value):
    """The clone a shared setting's value names, or None for none."""
    if not value or str(value).strip().lower() == 'none':
        return None
    return os.path.abspath(os.path.expanduser(str(value)))


def check(repo, allowed=None):
    """ValueError if repo is not a clone of a git repository, or if allowed(url) says no
    to one of its remotes (as a site's own tool keeps its scrubs on its own servers)."""
    try:
        _git(repo, 'rev-parse', '--is-inside-work-tree')
    except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired):
        raise ValueError(f'{repo} is not a clone of a git repository: clone the one the '
                         'scrub is shared in, or git init one') from None
    if allowed:
        for url in remotes(repo):
            if not allowed(url):
                raise ValueError(f'{repo} has the remote {url}, which this tool may not '
                                 'share a scrub in: nothing was written')


def remotes(repo):
    """The URLs of repo's remotes."""
    try:
        said = _git(repo, 'remote', '-v')
    except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired):
        return []
    return sorted({line.split()[1] for line in said.splitlines() if len(line.split()) > 1})


def put(directory, repo, name, developers=None):
    """Put the scrub of list name saved in directory (its results.json, as scrub.save
    wrote it) in repo, as name/: its results, the snapshots they were explained from,
    and the team kept in the file developers, if there is one. The directory it is in."""
    with open(os.path.join(directory, 'results.json')) as f:
        saved = json.load(f)
    target = os.path.join(repo, name)
    new = target + '.new'
    shutil.rmtree(new, ignore_errors=True)
    os.makedirs(new)
    for r in saved['results']:
        where = os.path.normpath(r['where'])
        rel = os.path.join('issues', os.path.basename(os.path.dirname(where)),
                           os.path.basename(where))
        shutil.copytree(where, os.path.join(new, rel), dirs_exist_ok=True)
        r['where'] = rel
    if developers and os.path.isfile(developers):
        shutil.copyfile(developers, os.path.join(new, DEVELOPERS))
    with open(os.path.join(new, FILE), 'w') as f:
        json.dump(saved, f, indent=1)
    shutil.rmtree(target, ignore_errors=True)
    os.replace(new, target)
    return target


def commit(repo, name, message):
    """Commit name/ of repo, alone: its commit, or None if nothing in it changed."""
    _git(repo, 'add', '-A', '--', name)
    if not _git(repo, 'status', '--porcelain', '--', name):
        return None
    _git(repo, 'commit', '-q', '-m', message, '--', name)
    return _git(repo, 'rev-parse', '--short', 'HEAD')


def push(repo):
    """Push repo's branch; if someone pushed first, once more, onto theirs. None, or
    why it was not pushed."""
    try:
        _git(repo, 'push', '-q')
        return None
    except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired):
        pass
    try:
        _git(repo, 'pull', '-q', '--rebase')
        _git(repo, 'push', '-q')
        return None
    except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired) as e:
        return _why(e)


def pull(repo):
    """Pull repo, if it has a remote to pull from: None, or why it could not (the scrub
    pulled before is used then)."""
    if not remotes(repo):
        return None
    try:
        _git(repo, 'pull', '-q', '--ff-only', timeout=60)
        return None
    except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired) as e:
        return _why(e)


def head(repo):
    try:
        return _git(repo, 'rev-parse', '--short', 'HEAD')
    except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired):
        return ''


def take(repo, name, directory):
    """Make the scrub of list name in repo the person's own: its results.json in
    directory, each snapshot named where it is in repo, as scrub.again reads one.
    (when it was read, repo's commit); ValueError if repo has no scrub of name."""
    try:
        with open(os.path.join(repo, name, FILE)) as f:
            saved = json.load(f)
    except FileNotFoundError:
        raise ValueError(f'{repo} has no scrub of {name} yet: extract {name} makes one '
                         'there') from None
    base = os.path.join(os.path.abspath(repo), name)
    for r in saved['results']:
        r['where'] = os.path.join(base, r['where'])
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, 'results.json')
    with open(path + '.new', 'w') as f:
        json.dump(saved, f, indent=1)
    os.replace(path + '.new', path)
    return saved.get('scrubbed', ''), head(repo)


def team(repo, name):
    """[Developer] of the scrub of list name in repo, as the one who read it had them."""
    try:
        with open(os.path.join(repo, name, DEVELOPERS)) as f:
            return [Developer(**d) for d in json.load(f)['developers']]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def extract(directory, repo, name, developers=None, push_it=False, allowed=None,
            count=0, last=None):
    """Put the scrub of list name, just saved in directory, in repo, and commit it;
    push it, if push_it. Lines that say what was done."""
    check(repo, allowed)
    put(directory, repo, name, developers)
    last = last or {}
    day = last.get('day') or 'not found'
    done = commit(repo, name, f'{name}: {count} issues as read now; the bug scrub before: '
                              f'{day}')
    out = [f'{name}: {count} issues, in {os.path.join(repo, name)}' +
           (f', committed as {done}.' if done else ', as they were: nothing to commit.')]
    if push_it:
        why = push(repo)
        out.append('Pushed: the scrub\'s people pull it, and their review opens it.' if not why
                   else f'Not pushed: {why}. Push it yourself (git -C {repo} push).')
    else:
        out.append(f'Not pushed: git -C {repo} push shares it (or extract --push).')
    return out


def opened(repo, name, directory):
    """For a review of the shared scrub of list name in repo: pull it, and make it the
    person's own (see take). Lines that say what was opened; ValueError if there is no
    scrub of name there."""
    why = pull(repo)
    scrubbed, commit = take(repo, name, directory)
    out = [f'{name} as read on {scrubbed[:16].replace("T", " ")}, shared in {repo}'
           f'{f" ({commit})" if commit else ""}: nothing is read from the tracker.']
    if why:
        out.append(f'It could not be pulled ({why}): this is the one pulled before.')
    return out
