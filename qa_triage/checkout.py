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
# A PR under test, as ptl-tool merges it into a testing branch, or as git pull
# merges its branch.
MERGED = re.compile(r"Merge (?:PR #(\d+)|branch '([^']+)' of (\S+)) into wip-")
# The most of a branch's history looked through for them, and the most lines of
# each one's qa/ diff shown.
HISTORY, DIFF_LINES = 300, 400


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


def under_test(repo, rev='HEAD'):
    """What a testing branch, at rev in repo, adds to the branch it was made from:
    [(what, commit, parent, [files])], newest first, for each PR merged into it as
    ptl-tool merges the PRs under test, or as git pull merges a PR's branch, and
    each commit made on it, as on a developer's own branch. The history is followed
    back to the first commit of neither kind, which is the base branch's own merge
    of a PR; [] if it has no PR merged and does not reach one, as for a run of the
    base branch itself, or a branch whose history is not of that shape."""
    found, merged, based = [], False, False
    log = _git(repo, 'log', '--first-parent', '-n', str(HISTORY), '--format=%H %P%x09%s',
               rev)
    for line in log.splitlines():
        ids, subject = line.split('\t', 1)
        commit, *parents = ids.split()
        pr = MERGED.match(subject)
        if not parents or (len(parents) > 1 and not pr):
            based = len(parents) > 1
            break
        merged = merged or bool(pr)
        what = (f'PR #{pr.group(1)}' if pr and pr.group(1) else
                f'branch {pr.group(2)} of {pr.group(3)}' if pr else f'commit "{subject}"')
        files = _git(repo, 'diff', '--name-only', parents[0], commit).split()
        found.append((what, commit, parents[0], files))
    return found if merged or based else []


def naming(repo, commit, paths, names):
    """The paths, of those given, whose file at commit has any of names in it."""
    return sorted(set().union(*naming_each(repo, commit, paths, names).values()))


def naming_each(repo, commit, paths, names):
    """{name: {path}}: for each of names, the paths, of those given, whose file at
    commit has it in it. One git grep finds them all."""
    if not paths or not names:
        return {}
    p = subprocess.run(['git', '-C', repo, 'grep', '-o', '-F', *sum((['-e', n] for n in names),
                                                                      []),
                        commit, '--', *paths], capture_output=True, text=True)
    # git grep answers <commit>:<path>:<what matched>, a name or one that has it in it;
    # it exits 1 if none has them.
    found = {}
    for line in p.stdout.splitlines():
        parts = line.split(':', 2)
        if len(parts) == 3:
            for name in names:
                if name in parts[2]:
                    found.setdefault(name, set()).add(parts[1])
    return found


def under_test_text(repo, changes, shown=lambda path: path.startswith('qa/'),
                    most_files=None):
    """under_test's changes, as text: the files each changes, at most most_files of
    them, and the diff of those that shown(path) is true for."""
    text, diffs = '', ''
    for what, commit, parent, files in changes:
        listed = files[:most_files] if most_files else files
        more = f', and {len(files) - len(listed)} more' if len(listed) < len(files) else ''
        text += f'{what} ({commit[:11]}): {", ".join(listed) or "no files"}{more}\n'
        paths = [path for path in files if shown(path)]
        diff = _git(repo, 'diff', parent, commit, '--', *paths).splitlines() if paths else []
        if len(diff) > DIFF_LINES:
            diff = diff[:DIFF_LINES] + [f'... {len(diff) - DIFF_LINES} more lines']
        if diff:
            diffs += f'\n{what}, its changes to {", ".join(paths)}:\n' + '\n'.join(diff) + '\n'
    return text + diffs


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
