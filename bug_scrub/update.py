"""What to change on the tracker for an issue: proposed from what the tree suggests,
changed by the person as they like, and shown whole, as it will be sent, before
anything is.

An update sets any of the issue's fields (its status, priority, owner, tracker,
subject, category, target version, custom fields and tags), relates it to the issue
it duplicates, or comments on it, as Redmine takes them. Nothing here sends anything:
the review sends an update only once the person has seen it and said yes.

Tags are the tracker's own Tags (its tags plugin's tag_list), which its lists filter
by, not the "Tags (freeform)" custom field the backport scripts use. Redmine takes
an issue's tags whole, so an update says only the tags to add and to remove, and is
made from the tags the issue has when it is sent: what others tagged it with since
is kept.
"""

import datetime
import json
import os
import re
from dataclasses import dataclass, field

from . import snapshot

PRIORITIES = ('Low', 'Normal', 'High', 'Urgent', 'Immediate')
# The issue's tags, in its snapshot (see snapshot.TAGS), and the tag that says when it
# was last scrubbed: scrubbed-<day>, one an issue, the last scrub's, in place of any
# before it.
TAGS = snapshot.TAGS
SCRUBBED = re.compile(r'scrubbed-\d{4}-\d\d-\d\d')
# Who an issue is assigned to, to assign it to nobody.
NOBODY = 'nobody'


def split(tags):
    """The tags a field's text names, in order, once each."""
    out = []
    for t in re.split(r'[,\s]+', tags or '') if isinstance(tags, str) else tags or []:
        if t and t not in out:
            out.append(t)
    return out


def tagged(tags, day):
    """The tags, tags, with the issue tagged as scrubbed on day, in place of any scrubbed
    tag it had; the other tags kept as they were, in order."""
    kept = [t for t in split(tags) if not SCRUBBED.fullmatch(t)]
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
    # Who to assign it to, by name, or NOBODY; and why them, if it was suggested.
    assignee: str = ''
    why_assignee: str = ''
    tracker: str = ''
    subject: str = ''
    category: str = ''
    version: str = ''
    duplicate_of: int = 0
    notes: str = ''
    # Custom fields to set, by name: {'Pull request ID': '72259'}.
    fields: dict = field(default_factory=dict)
    # The day to tag it as scrubbed on, or '' not to.
    tag: str = ''
    # The tags to add to it, and to take off it.
    add: list = field(default_factory=list)
    remove: list = field(default_factory=list)
    # True once the person has changed it.
    edited: bool = False

    def changes(self):
        """True if it changes anything but tags."""
        return bool(self.status or self.priority or self.assignee or self.tracker or
                    self.subject or self.category or self.version or self.duplicate_of or
                    self.notes or self.fields)

    def tags_change(self):
        return bool(self.tag or self.add or self.remove)

    def empty(self):
        return not (self.changes() or self.tags_change())

    def tag_only(self):
        """True if it only tags the issue: then no one is mailed of it."""
        return self.tags_change() and not self.changes()


def tags_after(tags, u):
    """The tags an issue that has tags has once u is sent: u's removed, its added, and
    the scrubbed tag of its day in place of any before; the rest kept, in order."""
    out = [t for t in split(tags) if t not in u.remove and
           not (u.tag and SCRUBBED.fullmatch(t))]
    out += [t for t in u.add if t not in out]
    return out + ([f'scrubbed-{u.tag}'] if u.tag else [])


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
        # As the scrub's people bump an issue: a comment, which keeps it on the list of
        # the issues updated lately; its priority stays as it is.
        u.notes = f'Bump up: {says}'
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


def describe(u, issue=None, tags=None):
    """What u changes, as lines for a person, beside what is there now; tags, the
    issue's tags now, if known."""
    out = []
    for name, value, now in (('Status', u.status, issue and issue.status),
                             ('Priority', u.priority, issue and issue.priority),
                             ('Assigned to', u.assignee, issue and issue.assigned),
                             ('Tracker', u.tracker, issue and issue.tracker),
                             ('Subject', u.subject, issue and issue.subject),
                             ('Category', u.category, None),
                             ('Target version', u.version, None)):
        if value:
            out.append((f'{name}: {now or "?"} -> {value}' if now is not None else
                        f'{name}: -> {value}') +
                       (f' ({u.why_assignee})' if name == 'Assigned to' and u.why_assignee
                        else ''))
    if u.duplicate_of:
        out.append(f'Related: duplicates #{u.duplicate_of}')
    for name, value in u.fields.items():
        out.append(f'{name}: -> {value}')
    if u.tags_change():
        said = [f'+{t}' for t in u.add] + [f'-{t}' for t in u.remove] + \
            ([f'scrubbed-{u.tag}, in place of any scrubbed tag before'] if u.tag else [])
        out.append(f'{TAGS}: {", ".join(said)}' +
                   (f' (so: {", ".join(tags_after(tags, u)) or "none"})' if tags is not None
                    else '') + (' (no one is mailed of it)' if u.tag_only() else ''))
    if u.notes:
        out += ['Comment:'] + [f'  {line}' for line in u.notes.splitlines()]
    return out or ['Nothing to change.']


def ids(names):
    """{kind: {name: id}} from {kind: {id: name}}, as the tracker names them."""
    return {kind: {str(name): int(n) for n, name in table.items()}
            for kind, table in names.items()}


def payload(u, names, users, custom, tags=None):
    """What Redmine takes for u: (the issue's fields, the issue it duplicates or 0).
    names {kind: {id: name}} (status, priority, tracker, and the project's category and
    version, if u sets them), users {id: name}, custom {field name: id}, and tags, the
    issue's tags as they are now, if u changes them. ValueError for a name the tracker
    does not have."""
    by_name = ids(names)
    fields = {}
    for kind, value, key in (('status', u.status, 'status_id'),
                             ('priority', u.priority, 'priority_id'),
                             ('tracker', u.tracker, 'tracker_id'),
                             ('category', u.category, 'category_id'),
                             ('version', u.version, 'fixed_version_id')):
        if value:
            if value not in by_name.get(kind, {}):
                raise ValueError(f'the tracker has no {kind} {value}')
            fields[key] = by_name[kind][value]
    if u.assignee == NOBODY:
        fields['assigned_to_id'] = ''
    elif u.assignee:
        found = [n for n, name in users.items() if name == u.assignee]
        if not found:
            raise ValueError(f'no one the tracker names is called {u.assignee}: assign them '
                             'on the tracker itself')
        fields['assigned_to_id'] = int(found[0])
    if u.subject:
        fields['subject'] = u.subject
    if u.fields:
        missing = [name for name in u.fields if name not in custom]
        if missing:
            raise ValueError(f'the issue has no field {", ".join(missing)}')
        fields['custom_fields'] = [{'id': custom[name], 'value': value}
                                   for name, value in u.fields.items()]
    if u.tags_change():
        if tags is None:
            raise ValueError('its tags as they are now are not known')
        fields['tag_list'] = ', '.join(tags_after(tags, u))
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
    """The issue's tags as its snapshot has them."""
    if not result.where:
        return []
    files = snapshot.read(result.where)[1]
    found = files.search(snapshot.MAIN, re.compile(rf'^{TAGS}: '), max_hits=1)
    return split(found[0].text.partition(': ')[2]) if found else []


def send(tracker, u, names, everyone, custom):
    """Send u to tracker: change the issue, then relate it to what it duplicates; its
    tags, if u changes them, as the issue's page has them now. What was sent."""
    fields, duplicate = payload(u, names, everyone, custom,
                                tracker.tags(u.issue) if u.tags_change() else None)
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
