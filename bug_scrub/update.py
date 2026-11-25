"""What to change on the tracker for an issue: proposed from what the tree suggests,
changed by the person as they like, and shown whole, as it will be sent, before
anything is.

An update sets the issue's status, priority or owner, relates it to the issue it
duplicates, or comments on it, as Redmine takes them. Nothing here sends anything:
the review sends an update only once the person has seen it and said yes.
"""

import datetime
import json
import os
import re
from dataclasses import dataclass, field

from . import snapshot

PRIORITIES = ('Low', 'Normal', 'High', 'Urgent', 'Immediate')
# The field an issue is tagged in as scrubbed, and the tag: scrubbed-<day>, one an issue,
# the last scrub's, in place of any before it.
TAGS = 'Tags (freeform)'
SCRUBBED = re.compile(r'scrubbed-\d{4}-\d\d-\d\d')


def tagged(tags, day):
    """The Tags field's text, tags, with the issue tagged as scrubbed on day, in place of
    any scrubbed tag it had; the other tags kept as they were, in order."""
    kept = [t for t in re.split(r'[,\s]+', tags or '') if t and not SCRUBBED.fullmatch(t)]
    return ', '.join(kept + [f'scrubbed-{day}'])


def today():
    return datetime.date.today().isoformat()
# The statuses a suggestion proposes, as it is answered: where the tree ended.
STATUS_OF = {'new/has-pr': 'Fix Under Review', 'in-progress/pr-open': 'Fix Under Review',
             'triaged/pr-open': 'Fix Under Review', 'new/assigned': 'Triaged'}


@dataclass
class Update:
    issue: int
    # Why: the action of the suggestion it is made from, and what the tree said.
    action: str = ''
    says: str = ''
    status: str = ''
    priority: str = ''
    assignee: str = ''
    duplicate_of: int = 0
    notes: str = ''
    # Custom fields to set, by name: {'Pull request ID': '72259'}.
    fields: dict = field(default_factory=dict)
    # The day to tag it as scrubbed on, or '' not to.
    tag: str = ''

    def empty(self):
        return not (self.status or self.priority or self.assignee or self.duplicate_of or
                    self.notes or self.fields or self.tag)

    def tag_only(self):
        """True if it only tags the issue: then no one is mailed of it."""
        return bool(self.tag) and not (self.status or self.priority or self.assignee or
                                       self.duplicate_of or self.notes or self.fields)


def raw(where):
    """What the tracker said of the issue whose snapshot is at where."""
    with open(os.path.join(where, 'raw', 'issue.json')) as f:
        return json.load(f)


def step(priority, by):
    """The priority by steps above priority (below, if by is negative)."""
    at = PRIORITIES.index(priority) if priority in PRIORITIES else 1
    return PRIORITIES[max(0, min(len(PRIORITIES) - 1, at + by))]


def propose(result, action=None, says='', facts=None):
    """The Update that does what the most pressing suggestion for result says, or
    action, as the judge said with facts (its duplicate and owner), for a person to
    change as they like before it is sent."""
    found = result.suggestions()
    if action:
        check = ''
    elif not found:
        return Update(result.issue.id)
    else:
        action, check, says = found[0]
        finding = result.findings.get(check)
        facts = finding.facts if finding else {}
    facts = facts or {}
    issue = result.issue
    u = Update(issue.id, action, says, notes=f'Bug scrub: {says}', tag=today())
    if action == 'escalate':
        rank = PRIORITIES.index(issue.priority) if issue.priority in PRIORITIES else 1
        u.priority = 'Urgent' if rank < PRIORITIES.index('Urgent') else ''
    elif action == 'set-pr' or 'pr-not-named' in facts.get('problems', []):
        linked = pr_link(result)
        if linked:
            u.fields = {snapshot.PR_FIELD: linked}
    elif action == 'bump':
        u.priority = step(issue.priority, 1)
    elif action == 'lower':
        u.priority = step(issue.priority, -1)
    elif action == 'triage':
        u.status = 'Triaged'
        u.assignee = facts.get('owner', '') if ' (on GitHub)' not in facts.get('owner', '') else ''
    elif action == 'check-duplicate' and facts.get('duplicate'):
        u.duplicate_of, u.status = int(facts['duplicate']), 'Duplicate'
    elif action == 'check-upkeep':
        backport = next((f.get('value') for f in raw(result.where).get('custom_fields', [])
                         if f.get('name') == 'Backport'), '') if result.where else ''
        u.status = 'Pending Backport' if backport else 'Resolved'
    elif action == 'set-status':
        u.status = STATUS_OF.get(result.finding.where if result.finding else '', '')
    elif action == 'close':
        u.status = 'Resolved'
    elif action == 'ask-info':
        u.status = 'Need More Info'
    if u.priority == issue.priority:
        u.priority = ''
    return u


def describe(u, issue=None):
    """What u changes, as lines for a person, beside what is there now."""
    out = []
    for name, value, now in (('Status', u.status, issue and issue.status),
                             ('Priority', u.priority, issue and issue.priority),
                             ('Assigned to', u.assignee, issue and issue.assigned)):
        if value:
            out.append(f'{name}: {now or "?"} -> {value}')
    if u.duplicate_of:
        out.append(f'Related: duplicates #{u.duplicate_of}')
    for name, value in u.fields.items():
        out.append(f'{name}: -> {value}')
    if u.tag:
        out.append(f'{TAGS}: tagged scrubbed-{u.tag}, in place of any scrubbed tag before' +
                   (' (no one is mailed of it)' if u.tag_only() else ''))
    if u.notes:
        out += ['Comment:'] + [f'  {line}' for line in u.notes.splitlines()]
    return out or ['Nothing to change.']


def ids(names):
    """{kind: {name: id}} from {kind: {id: name}}, as the tracker names them."""
    return {kind: {str(name): int(n) for n, name in table.items()}
            for kind, table in names.items()}


def payload(u, names, users, custom, tags=''):
    """What Redmine takes for u: (the issue's fields, the issue it duplicates or 0).
    names {kind: {id: name}}, users {id: name}, custom {field name: id}, and tags, the
    issue's Tags field as it is now, to tag it in. ValueError for a name the tracker
    does not have."""
    by_name = ids(names)
    fields = {}
    for kind, value, key in (('status', u.status, 'status_id'),
                             ('priority', u.priority, 'priority_id')):
        if value:
            if value not in by_name.get(kind, {}):
                raise ValueError(f'the tracker has no {kind} {value}')
            fields[key] = by_name[kind][value]
    if u.assignee:
        found = [n for n, name in users.items() if name == u.assignee]
        if not found:
            raise ValueError(f'no one the snapshots name is called {u.assignee}: assign them '
                             'on the tracker itself')
        fields['assigned_to_id'] = int(found[0])
    setting = dict(u.fields, **({TAGS: tagged(tags, u.tag)} if u.tag else {}))
    if setting:
        missing = [name for name in setting if name not in custom]
        if missing:
            raise ValueError(f'the issue has no field {", ".join(missing)}')
        fields['custom_fields'] = [{'id': custom[name], 'value': value}
                                   for name, value in setting.items()]
    if u.notes:
        fields['notes'] = u.notes
    if u.tag_only():
        # As redmine-upkeep sends its own: the tracker mails no one of it.
        fields['suppress_mail'] = '1'
    return fields, u.duplicate_of


def users(results):
    """{user id: name} of everyone the snapshots of results name."""
    found = {}
    for r in results:
        with_raw = r.where and os.path.exists(os.path.join(r.where, 'raw', 'issue.json'))
        issue = raw(r.where) if with_raw else {}
        people = [issue.get('author'), issue.get('assigned_to')] + \
            [j.get('user') for j in issue.get('journals', [])]
        found.update({p['id']: p.get('name', '') for p in people if p and 'id' in p})
    return found


def custom_fields(result):
    """{field name: id} of the issue's custom fields."""
    if not result.where or not os.path.exists(os.path.join(result.where, 'raw', 'issue.json')):
        return {}
    return {f['name']: f['id'] for f in raw(result.where).get('custom_fields', [])}


def snapshot_tags(result):
    """The issue's Tags field as its snapshot has it."""
    if not result.where or not os.path.exists(os.path.join(result.where, 'raw', 'issue.json')):
        return ''
    return next((str(f.get('value') or '') for f in raw(result.where).get('custom_fields', [])
                 if f.get('name') == TAGS), '')


def current_tags(tracker, number):
    """The issue's Tags field as the tracker has it now, not as its snapshot did: what
    others tagged it with since is kept."""
    issue = tracker.issue(number, include='')
    return next((str(f.get('value') or '') for f in issue.get('custom_fields', [])
                 if f.get('name') == TAGS), '')


def send(tracker, u, names, everyone, custom):
    """Send u to tracker: change the issue, then relate it to what it duplicates. What
    was sent."""
    fields, duplicate = payload(u, names, everyone, custom,
                                current_tags(tracker, u.issue) if u.tag else '')
    if duplicate:
        tracker.relate(u.issue, duplicate, 'duplicates')
    if fields:
        tracker.update(u.issue, fields)
    return {'fields': fields, 'duplicates': duplicate}


def pr_link(result):
    """The PR its Pull request ID field would name, from the links of its description
    and history, the last first, or ''."""
    if not result.where:
        return ''
    files = snapshot.read(result.where)[1]
    link = re.compile(r'github\.com/ceph/ceph/pull/(\d+)')
    hits = files.search('description.md', link, 3) + files.search('journal/*.md', link, 3)
    return link.search(hits[-1].text).group(1) if hits else ''
