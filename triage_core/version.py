"""The core's version, as docs/repositories.md says: v<MAJOR>.<YYMMDDHHMMSS>, the major
version, then the time (UTC) of the commit it runs: HEAD's committer date, so that
every commit has a version of its own and a later one is larger. Outside a git
checkout it is the line of triage_core/VERSION, if the package was built with one,
else v1.0.

The major is set by hand, here, and changes only when a new core cannot read a DB
written for the old one: the configuration's meaning, a DB's layout or the nodes' API.

    python -m triage_core.version                 print it
    python -m triage_core.version --check-parent  exit 1 unless HEAD's version is later
                                                  than HEAD^'s (for a CI of the main branch)
"""

import argparse
import os
import re
import subprocess
import sys

MAJOR = 1
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STAMP = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'VERSION')
FORM = re.compile(r'^v(\d+)\.(\d+)$')


def _commit_time(commit='HEAD'):
    """The committer date of commit in the core's checkout, as YYMMDDHHMMSS in UTC; None
    if the core is not in a git checkout of its own."""
    env = dict(os.environ, TZ='UTC')
    try:
        top = subprocess.run(['git', '-C', ROOT, 'rev-parse', '--show-toplevel'],
                             capture_output=True, text=True, timeout=60, env=env)
        if top.returncode or os.path.realpath(top.stdout.strip()) != os.path.realpath(ROOT):
            return None
        p = subprocess.run(['git', '-C', ROOT, 'log', '-1', '--format=%cd',
                            '--date=format-local:%y%m%d%H%M%S', commit], capture_output=True,
                           text=True, timeout=60, env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout.strip() if p.returncode == 0 and p.stdout.strip().isdigit() else None


def version(commit='HEAD'):
    """The version of the core, as v1.261214123456."""
    found = _commit_time(commit)
    if found:
        return f'v{MAJOR}.{found}'
    if commit == 'HEAD' and os.path.isfile(STAMP):
        with open(STAMP) as f:
            text = f.readline().strip()
        if FORM.match(text):
            return text
    return f'v{MAJOR}.0'


def behind(root=None):
    """(how many commits, its upstream, as origin/main) that the core's checkout lacks of
    its branch's upstream, as last fetched: as when the launcher's pull fetched but could
    not update it. None if it lacks none, its branch has no upstream, or it is not a git
    checkout of its own. Nothing is fetched: the launcher's pull fetches."""
    root = root or ROOT

    def git(*argv):
        return subprocess.run(['git', '-C', root, *argv], capture_output=True, text=True,
                              timeout=60, env=dict(os.environ, LC_ALL='C'))
    try:
        top = git('rev-parse', '--show-toplevel')
        if top.returncode or os.path.realpath(top.stdout.strip()) != os.path.realpath(root):
            return None
        upstream = git('rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{upstream}')
        if upstream.returncode or not upstream.stdout.strip():
            return None
        count = git('rev-list', '--count', 'HEAD..@{upstream}')
    except (OSError, subprocess.SubprocessError):
        return None
    lacks = count.stdout.strip()
    if count.returncode or not lacks.isdigit() or not int(lacks):
        return None
    return int(lacks), upstream.stdout.strip()


def parse(text):
    """(major, time) of a version, as numbers: v1.261214123456 is (1, 261214123456). A
    ValueError says what a version is, for text that is not one."""
    found = FORM.match(str(text).strip())
    if not found:
        raise ValueError(f'{text!r} is not a version: it is v<major>.<YYMMDDHHMMSS>, such '
                         'as v1.261214123456')
    return int(found.group(1)), int(found.group(2))


def satisfies(needs, have):
    """True if a core of version have runs a DB that needs the version needs: the same
    major, and a time no earlier."""
    wanted, got = parse(needs), parse(have)
    return wanted[0] == got[0] and got[1] >= wanted[1]


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m triage_core.version',
                                     description='print the core\'s version')
    parser.add_argument('--check-parent', action='store_true',
                        help='exit 1 unless HEAD\'s version is later than HEAD^\'s')
    args = parser.parse_args(argv)
    if not args.check_parent:
        print(version())
        return 0
    now, before = _commit_time('HEAD'), _commit_time('HEAD^')
    if not now or not before:
        print('no parent commit to compare with (fetch with depth 2 or more)',
              file=sys.stderr)
        return 1
    if int(now) <= int(before):
        print(f'HEAD is v{MAJOR}.{now}, not later than its parent, v{MAJOR}.{before}: its '
              'commit time went back', file=sys.stderr)
        return 1
    print(f'v{MAJOR}.{now} is later than its parent\'s, v{MAJOR}.{before}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
