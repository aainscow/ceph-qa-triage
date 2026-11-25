"""Feature requests: what a person wants a tool to do next, written down where the
tool's code is, for whoever works on it to pick up, agree with them, and build.

A request is a file of its own in feature-requests/ of the tool's repository, which
the tool commits alone, and never pushes:

    ---
    title: Suggest an owner for an issue nobody owns
    tool: bug_scrub
    by: A Person
    date: 2026-11-25
    status: proposed
    ---
    What the feature is, and what it must do.

Its status is proposed until someone who will build it agrees what it is with the
person who asked (agreed), and then done, or declined, with why, in the file.
"""

import datetime
import os
import re
import subprocess

import yaml

DIRECTORY = 'feature-requests'
STATUSES = ('proposed', 'agreed', 'done', 'declined')


def slug(title):
    return re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')[:60] or 'request'


def _git(root, *args):
    return subprocess.run(['git', '-C', root, *args], capture_output=True, text=True,
                          check=True).stdout.strip()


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
