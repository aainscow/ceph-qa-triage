"""Check out the source a job ran: a git worktree of the ceph clone, at the
commit the job's config names, for the analyst and for people to read.

A job's config gives sha1, the build it ran, and suite_sha1, the qa suite it
ran, with the repositories they came from. Each commit gets one worktree,
<worktrees>/<sha1>, shared by every job that ran it; a commit the clone does not
have is fetched first, by its sha1 alone, so that no branch or tag is added.
Remove a worktree that is no longer needed with `git worktree remove`.
"""

import os
import re
import subprocess

import yaml

SHA1 = re.compile(r'[0-9a-f]{40}')
# Where builds come from when a config does not say: wip branches are pushed here.
CEPH_CI = 'https://github.com/ceph/ceph-ci.git'
URL = re.compile(r'(https|file)://\S+')


class CheckoutError(Exception):
    pass


def versions(files):
    """{'source': (sha1, repo), 'suite': (sha1, repo)} from the job's config, the
    suite only if it differs from the source; {} if the config gives neither."""
    for name in ('orig.config.yaml', 'config.yaml'):
        try:
            config = yaml.safe_load(files.text(name) or '') or {}
        except yaml.YAMLError:
            config = {}
        if isinstance(config, dict) and config.get('sha1'):
            break
    else:
        return {}
    found = {}
    for key, sha1, repo in (('source', 'sha1', 'repo'), ('suite', 'suite_sha1', 'suite_repo')):
        value, url = str(config.get(sha1) or ''), str(config.get(repo) or '')
        if SHA1.fullmatch(value) and value not in [v for v, _ in found.values()]:
            found[key] = (value, url if URL.fullmatch(url) else CEPH_CI)
    return found


def _git(repo, *args):
    p = subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True)
    if p.returncode:
        said = (p.stderr.strip().splitlines() or [f'exit {p.returncode}'])[-1]
        raise CheckoutError(f'git {" ".join(args[:2])}: {said}')
    return p.stdout.strip()


def fetch(repo, sha1, url, say=print):
    """Fetch sha1 from url into repo, unless repo has it already."""
    if not SHA1.fullmatch(sha1):
        raise CheckoutError(f'{sha1} is not a commit id')
    try:
        _git(repo, 'cat-file', '-e', sha1 + '^{commit}')
    except CheckoutError:
        say(f'Fetching {sha1[:10]} from {url} into {repo}...')
        _git(repo, 'fetch', '--no-tags', '--quiet', url if URL.fullmatch(url) else CEPH_CI,
             sha1)


def worktree(repo, sha1, url, directory, say=print):
    """The path of a worktree of repo at sha1, made in directory if there is none
    yet; sha1 is fetched from url first if repo does not have it."""
    if not SHA1.fullmatch(sha1):
        raise CheckoutError(f'{sha1} is not a commit id')
    path = os.path.join(directory, sha1)
    if os.path.isdir(path):
        if _git(path, 'rev-parse', 'HEAD') != sha1:
            raise CheckoutError(f'{path} is not at {sha1}: remove it')
        return path
    fetch(repo, sha1, url, say)
    os.makedirs(directory, exist_ok=True)
    say(f'Checking out {sha1[:10]} in {path}...')
    _git(repo, 'worktree', 'add', '--detach', '--quiet', path, sha1)
    return path


def check_out(files, repo, directory, say=print):
    """{'source': path, 'suite': path} of worktrees at what the job ran, the suite
    only if it differs; any that cannot be checked out are left out, and said."""
    found = {}
    if not repo:
        return found
    for name, (sha1, url) in versions(files).items():
        try:
            found[name] = worktree(repo, sha1, url, directory, say)
        except CheckoutError as e:
            say(f'Could not check out {sha1[:10]} for the {name}: {e}')
    return found
