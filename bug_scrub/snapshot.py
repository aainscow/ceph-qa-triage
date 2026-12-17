"""A tracker issue as it was when it was looked at: a snapshot, a directory of text
files that the tree's nodes read and cite by line, as qa_triage's read a job's
archive.

An issue changes as people write on it, and its PRs as they are reviewed, merged or
closed; a job's archive does not. A result is only worth keeping, and an answer
only worth checking a change against, if the item it was decided from stays as it
was, so each snapshot is written once and never changed. Looking at the issue again
takes a new one, if anything changed: its directory is named by when the issue was
last updated and a digest of what was read, so the same issue and PRs give the same
snapshot.

    raw/                  what the tracker and GitHub said, from which the rest is made
    issue.txt             one field a line: "status: Fix Under Review", "Backport: squid"
    description.md        the issue's description
    history.txt           one line for each change and comment, oldest first
    journal/0001.md       each entry of the history whole: who, when, what and the notes
    pr/<number>/pr.txt    each PR the issue names, and those its comments link to that
                          it does not ("named: no, linked in journal/0003.md"): "state:
                          open", "merged: <when>", and of one open, its reviews, the QA
                          batch it is in and its QA Run issue's status, and who its
                          author is on the tracker (see pulls)
    pr/<number>/body.md   its description
    code/history.txt      for an issue from teuthology that nobody owns, the files of
                          ceph's it names, and who committed to each (see code)

The last line of issue.txt says when the snapshot was taken: the nodes count days
to then, so that a snapshot gets the same answer whenever it is walked.
"""

import datetime
import hashlib
import json
import os
import re
from dataclasses import dataclass

from triage_core.evidence import Directory

from triage_core import places

from . import profile
from . import pulls as pulls_of
from . import signature

MAIN = 'issue.txt'
# The numbers in a Pull request ID field: one, or several, as "72259, 72300".
NUMBER = re.compile(r'\d+')
PR_FIELD = 'Pull request ID'
# How many PRs that comments link to, but the issue does not name, are read: the last.
LINKED = 3
# The issue's tags, its tags plugin's: the API does not say them, so issue.txt has
# them as its history last set them, and as the scrub found it tagged (see
# known_tags).
TAGS = 'Tags'


def issue_id(text):
    """An issue's id as text names it: a number, as a Redmine's, or else a key, as a
    Jira's (PROJ-123), as it is."""
    text = str(text).strip().lstrip('#')
    return int(text) if text.isdigit() else text


def label(issue):
    """How a person is shown issue (its id): #83417 for a number, the key itself for a
    key."""
    return f'#{issue}' if isinstance(issue, int) or str(issue).isdigit() else str(issue)


@dataclass
class Issue:
    """An issue as a snapshot shows it: what the list of issues and the tree read. Its
    id is a number, or a key (see issue_id)."""
    id: object
    snapshot: str
    subject: str = ''
    status: str = ''
    tracker: str = ''
    priority: str = ''
    assigned: str = ''
    updated: str = ''

    @property
    def path(self):
        """The issue and the snapshot of it, as labels and examples name it."""
        return f'{self.id}/{self.snapshot}'


def _named(value):
    return value.get('name', '') if isinstance(value, dict) else value or ''


def _value(value):
    if isinstance(value, list):
        return ', '.join(str(v) for v in value)
    return '' if value is None else str(value)


def pr_numbers(issue):
    """The numbers of the PRs the issue's Pull request ID field names."""
    for f in issue.get('custom_fields', []):
        if f.get('name') == PR_FIELD:
            return [int(n) for n in NUMBER.findall(_value(f.get('value')))]
    return []


def _one_line(text):
    return ' '.join(str(text).split())


def history_tags(issue):
    """The issue's tags as its history says: what the last change of them made them;
    [] if none did, as when it was tagged when it was made. A tracker that says an
    issue's tags as they are (a Jira's labels) gives them as its 'labels'."""
    if 'labels' in issue:
        return list(issue['labels'])
    now = ''
    for j in issue.get('journals', []):
        for d in j.get('details', []):
            if d.get('property') == 'attr' and d.get('name') == 'tag_list':
                now = d.get('new_value') or ''
    return [t.strip() for t in now.split(',') if t.strip()]


def split_field(value):
    """The tags a field that keeps tags has, value: commas between them, as a tag may
    have spaces ("memory leak"); in order, once each."""
    out = []
    for t in value.split(',') if isinstance(value, str) else value or []:
        t = t.strip()
        if t and t not in out:
            out.append(t)
    return out


def field_tags(issue):
    """The tags in the field the scrub keeps them in (profile.Profile.tags_field), of
    issue as the tracker gave it; [] if it keeps them in the tracker's own tags."""
    name = profile.current.tags_field
    if not name:
        return []
    return split_field(next((f.get('value') for f in issue.get('custom_fields', [])
                             if f.get('name') == name), ''))


def known_tags(issue, held=()):
    """The issue's tags as far as is known: its history's, and held, those the scrub
    found it has (by the tracker's filter of them)."""
    out = history_tags(issue)
    return out + [t for t in held if t not in out]


def issue_lines(issue, taken, tags=()):
    lines = [f'issue: {issue["id"]}', f'subject: {_one_line(issue.get("subject", ""))}']
    for name, key in (('project', 'project'), ('tracker', 'tracker'), ('status', 'status'),
                      ('priority', 'priority'), ('author', 'author')):
        lines.append(f'{name}: {_named(issue.get(key))}')
    lines.append(f'assigned to: {_named(issue.get("assigned_to")) or "nobody"}')
    if (issue.get('assigned_to') or {}).get('login'):
        # To mention them by, in a comment that asks them something.
        lines.append(f'assigned login: {issue["assigned_to"]["login"]}')
    for name, key in (('category', 'category'), ('target version', 'fixed_version'),
                      ('parent', 'parent')):
        if issue.get(key):
            lines.append(f'{name}: {_named(issue[key]) or issue[key].get("id", "")}')
    for name, key in (('created', 'created_on'), ('updated', 'updated_on'),
                      ('closed', 'closed_on')):
        if issue.get(key):
            lines.append(f'{name}: {issue[key]}')
    for f in issue.get('custom_fields', []):
        lines.append(f'{f["name"]}: {_one_line(_value(f.get("value")))}')
    lines.append(f'{TAGS}: {", ".join(tags)}')
    for r in issue.get('relations', []):
        other = r['issue_to_id'] if r['issue_id'] == issue['id'] else r['issue_id']
        lines.append(f'relation: {r["relation_type"]} {other}')
        # Which way a duplicates relation goes, which the line above does not say: this
        # issue is the duplicate of other, as a person related them.
        if r['relation_type'] == 'duplicates' and r['issue_id'] == issue['id']:
            lines.append(f'duplicate of: {other}')
    for c in issue.get('children', []):
        lines.append(f'child: {c["id"]} {_one_line(c.get("subject", ""))}')
    for a in issue.get('attachments', []):
        lines.append(f'attachment: {a["filename"]}, {a.get("filesize", 0)} bytes, '
                     f'{a.get("created_on", "")} by {_named(a.get("author"))}')
    lines += link_lines(issue)
    lines.append(f'snapshot: {taken}')
    return lines


def _change(detail, issue, names):
    """A change of a history entry, as "status: New -> Triaged"."""
    kind, name = detail.get('property'), str(detail.get('name'))
    old, new = detail.get('old_value'), detail.get('new_value')
    if kind == 'cf':
        fields = {str(f['id']): f['name'] for f in issue.get('custom_fields', [])}
        name = fields.get(name, f'custom field {name}')
    elif kind == 'attr':
        table = {'status_id': 'status', 'tracker_id': 'tracker',
                 'priority_id': 'priority'}.get(name)
        if table:
            lookup = names.get(table, {})
            old = lookup.get(int(old), old) if old and str(old).isdigit() else old
            new = lookup.get(int(new), new) if new and str(new).isdigit() else new
            name = table
        else:
            name = name.removesuffix('_id').replace('_', ' ')
    elif kind == 'attachment':
        return f'attached {new}' if new else f'removed attachment {old}'
    elif kind == 'relation':
        return f'relation {name}: {old or ""} -> {new or ""}'.rstrip()
    return f'{name}: {_one_line(old) if old else "(none)"} -> {_one_line(new) if new else "(none)"}'


def journal(issue, names):
    """[(file, its text, its line in history.txt)] for each entry of the history that
    is not private."""
    entries = []
    for n, j in enumerate(issue.get('journals', []), 1):
        if j.get('private_notes'):
            continue
        who, when = _named(j.get('user')), j.get('created_on', '')
        changes = [_change(d, issue, names) for d in j.get('details', [])]
        notes = (j.get('notes') or '').strip()
        text = '\n'.join([f'# {who}, {when}'] + [f'- {c}' for c in changes] +
                         (['', notes] if notes else [])) + '\n'
        said = [f'{when} {who}: {c}' for c in changes]
        if notes:
            first = _one_line(notes)
            said.append(f'{when} {who}: commented: {first[:200]}' +
                        ('...' if len(first) > 200 else ''))
        entries.append((f'journal/{n:04}.md', text, said))
    return entries


def pr_lines(pr):
    lines = [f'number: {pr["number"]}', f'title: {_one_line(pr["title"])}',
             f'state: {pr["state"]}', f'draft: {"yes" if pr["draft"] else "no"}',
             f'author: {pr["author"]}']
    if 'person' in pr:
        lines.append(f'author on the tracker: {pr["person"] or "nobody of the project"}')
    lines += [f'base: {pr["base"]}', f'created: {pr["created"]}', f'updated: {pr["updated"]}',
              f'merged: {pr["merged"]}', f'closed: {pr["closed"]}',
              f'labels: {", ".join(pr["labels"])}', f'merge commit: {pr["merge_commit"]}']
    if pr.get('mergeable'):
        lines.append(f'mergeable: {pr["mergeable"]}')
    lines += pulls_of.lines(pr)
    lines.append(f'named: no, linked in {pr["linked"]}' if pr.get('linked') else 'named: yes')
    return lines


def link_lines(issue):
    """The lines of issue.txt that say the links to other sites the issue has, besides
    in its text (a Jira's remote links): "link: <title> <url>"."""
    return ['link: ' + ' '.join(t for t in (_one_line(link.get('title') or ''), link['url']) if t)
            for link in issue.get('links', []) if link.get('url')]


def linked_prs(issue):
    """[(PR, the file of the snapshot that links to it)] of the PRs the issue's
    description and comments link to, or its links to other sites or its other fields
    (a Jira's Upstream PR, say), but its Pull request ID field does not name, the last
    linked first; once each."""
    named = set(pr_numbers(issue))
    found = []
    fields = [f'{f["name"]}: {_value(f.get("value"))}' for f in issue.get('custom_fields', [])]
    texts = [(MAIN, '\n'.join(fields + link_lines(issue))),
             ('description.md', issue.get('description') or '')]
    for n, j in enumerate(issue.get('journals', []), 1):
        if not j.get('private_notes'):
            texts.append((f'journal/{n:04}.md', j.get('notes') or ''))
    for rel, text in texts:
        for m in places.pull_link().finditer(text):
            number = int(m.group(1))
            found = [f for f in found if f[0] != number] + [(number, rel)]
    return [f for f in reversed(found) if f[0] not in named]


def digest(issue, pulls, context=None):
    data = json.dumps({'issue': issue, 'pulls': pulls, **({'context': context} if context else {})},
                      sort_keys=True).encode()
    return hashlib.sha256(data).hexdigest()[:8]


def name_of(issue, pulls, context=None):
    """The directory of the snapshot of issue, with pulls, {number: PR or error}, and
    context (see write)."""
    updated = re.sub(r'\D', '', issue.get('updated_on', ''))[:14] or 'never'
    return f'{updated}-{digest(issue, pulls, context)}'


def context_files(context):
    """{file: its text} of what a scrub knew besides the issue and its PRs."""
    files = {}
    if 'seen' in context:
        files['seen/qa_triage.txt'] = ''.join(f'{when} {job}: settled in this issue by {by}\n'
                                              for when, job, by in context['seen'])
    search = context.get('search')
    if search is not None:
        lines = [f'signature: {kind}: {what}' for kind, what in search.get('signatures', [])]
        lines.append(f'query: {search.get("query", "")}')
        for r in search.get('found', []):
            lines.append(f'found: {r["id"]}: {_one_line(r.get("title") or "")}')
            if r.get('description'):
                lines.append(f'excerpt: {r["id"]}: {_one_line(r["description"])[:300]}')
        if search.get('error'):
            lines.append(f'error: {search["error"]}')
        files['related/search.txt'] = '\n'.join(lines) + '\n'
    found = context.get('code')
    if found:
        team = found.get('team', {})
        lines = [f'named: {path}, {how}, ' + (f'description.md:{line}' if line else 'its subject')
                 for path, how, line in found.get('named', [])]
        lines.append(f'since: {found.get("since", "")}')
        for path, who in found.get('authors', {}).items():
            said = [f'{login} {n}' + (f' = {team[login]}' if login in team else '')
                    for login, n in who[:12]]
            lines.append(f'authors: {path}: {"; ".join(said) or "none"}')
        files['code/history.txt'] = '\n'.join(lines) + '\n'
    return files


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)


def write(directory, issue, pulls, names, taken=None, context=None):
    """Write the snapshot of issue, with pulls ({number: what GitHub said, or
    {'error': why}}) and names (what the ids in its history name), in directory, its
    own, unless it is there already; the directory. context is what the scrub knew
    besides: when the list was last scrubbed ('since'), where qa_triage saw the issue
    in teuthology ('seen'), what a search of the tracker for its signature found
    ('search'), the tags the tracker's filter found it has ('tags'), how many issues
    its reporter has reported ('reporter'), the code it names and who wrote it
    ('code', see code.History.context), and what its list says of it ('about': {name:
    value}, a line of issue.txt each, as "release of the list: 9.2")."""
    context = context or {}
    path = os.path.join(directory, str(issue['id']), name_of(issue, pulls, context))
    if os.path.exists(os.path.join(path, MAIN)):
        return path
    taken = taken or datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    work = path + '.part'
    _write(os.path.join(work, 'raw', 'issue.json'), json.dumps(issue, indent=1, sort_keys=True))
    _write(os.path.join(work, 'raw', 'pulls.json'), json.dumps(pulls, indent=1, sort_keys=True))
    _write(os.path.join(work, 'raw', 'names.json'), json.dumps(names, indent=1, sort_keys=True))
    lines = issue_lines(issue, taken, known_tags(issue, context.get('tags', ())))
    if context.get('since'):
        lines.insert(-1, f'last scrub: {context["since"]}')
    for name, said in (context.get('about') or {}).items():
        lines.insert(-1, f'{name}: {_one_line(str(said))}')
    _write(os.path.join(work, MAIN), '\n'.join(lines) + '\n')
    _write(os.path.join(work, 'raw', 'context.json'),
           json.dumps(context, indent=1, sort_keys=True))
    for name, text in context_files(context).items():
        _write(os.path.join(work, name), text)
    _write(os.path.join(work, 'description.md'), (issue.get('description') or '').strip() + '\n')
    history = []
    for name, text, said in journal(issue, names):
        _write(os.path.join(work, name), text)
        history += said
    _write(os.path.join(work, 'history.txt'), ''.join(line + '\n' for line in history))
    for number, pr in sorted(pulls.items(), key=lambda p: int(p[0])):
        if 'error' in pr:
            _write(os.path.join(work, 'pr', str(number), 'error.txt'), pr['error'] + '\n')
            continue
        _write(os.path.join(work, 'pr', str(number), 'pr.txt'), '\n'.join(pr_lines(pr)) + '\n')
        _write(os.path.join(work, 'pr', str(number), 'body.md'), pr['body'].strip() + '\n')
    os.replace(work, path)
    return path


def read(path):
    """(Issue, its files) of the snapshot at path."""
    files = Directory(path)
    fields = {}
    for line in files.lines(MAIN):
        name, _, value = line.partition(': ')
        fields.setdefault(name, value)
    issue = Issue(issue_id(fields.get('issue', 0)), os.path.basename(path),
                  fields.get('subject', ''),
                  fields.get('status', ''), fields.get('tracker', ''),
                  fields.get('priority', ''), fields.get('assigned to', ''),
                  fields.get('updated', ''))
    return issue, files


def search(tracker, issue, limit=10):
    """What a search of the tracker for issue's signature finds, for its snapshot's
    context: other issues than it, not backports, which share its subject."""
    found = signature.signatures(issue.get('subject', ''), issue.get('description') or '')
    words = signature.query(found)
    out = {'signatures': found, 'query': words, 'found': []}
    if words:
        try:
            out['found'] = [{key: r.get(key) for key in ('id', 'title', 'description', 'datetime')}
                            for r in tracker.search(words, limit=limit)
                            if r.get('id') != issue['id'] and
                            not str(r.get('title', '')).startswith('Backport ')]
        except Exception as e:  # noqa: BLE001 - a search that fails is said so
            out['error'] = f'the tracker could not say: {type(e).__name__}: {e}'
    return out


def read_pulls(github, issue, lookups=None):
    """{number: PR, or {'error': why}} of the PRs the issue names, and the last LINKED
    its comments link to that it does not name. With lookups (see lookups.Lookups), an
    open PR's reviews and QA batches are read too, and each PR's author's name on the
    tracker."""
    out = {}
    for pr, linked in [(n, '') for n in pr_numbers(issue)] + linked_prs(issue)[:LINKED]:
        try:
            found = pulls_of.read(github, pr, lookups.qa_run) if lookups else github.pull(pr)
            person = lookups.person(found.get('author', '')) if lookups else None
            if person is not None:
                # Who its author is on the tracker; a tracker whose people are not
                # matched to GitHub's (lookups.person is None) says nothing of it.
                found['person'] = person
            if linked:
                found['linked'] = linked
            out[str(pr)] = found
        except Exception as e:  # noqa: BLE001 - a PR that cannot be read is said so
            if not linked:
                out[str(pr)] = {'error': f'GitHub could not say: {e}' if
                                type(e).__name__ == 'NotSignedIn' else
                                f'GitHub could not say: {type(e).__name__}: {e}'}
    return out


def take(tracker, github, number, directory, names, since=None, seen=None, extra=None,
         issue=None, lookups=None):
    """Read issue number from the tracker (unless issue is it, read already), and its
    PRs from GitHub (see read_pulls), search the tracker for its signature, and write
    its snapshot in directory, with since, when its list was last scrubbed, seen,
    where qa_triage saw it, and extra, what else the scrub knew (see write): (Issue,
    its files)."""
    issue = issue or tracker.issue(number)
    who = issue.get('assigned_to') or {}
    if who.get('id') and not who.get('login') and hasattr(tracker, 'login'):
        login = tracker.login(who['id'])
        if login:
            issue = dict(issue, assigned_to=dict(who, login=login))
    pulls = read_pulls(github, issue, lookups)
    context = {'search': search(tracker, issue)}
    if since:
        context['since'] = since
    if seen is not None:
        context['seen'] = [list(each) for each in seen]
    context.update(extra or {})
    return read(write(directory, issue, pulls, names, context=context))
