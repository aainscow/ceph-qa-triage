"""What to change on the tracker for an issue: proposed from what the tree suggests,
changed by the person as they like, and shown whole, as it will be sent, before
anything is.

An update sets any of the issue's fields (its status, priority, owner, tracker,
subject, category, target version, custom fields and tags), relates it to the issue
it duplicates, or comments on it, as Redmine takes them. Nothing here sends anything:
the review sends an update only once the person has seen it and said yes.

What is proposed does all the scrub does to an issue at once, as its people do: what
it needs first, and besides, the comment that says where its PR is, its PR field and
status put right, and its owner, whoever wrote its fix (see along). Each change keeps
why it was suggested, for the person to check it by.

Tags are written where the tracker's people keep them (profile.Profile.tags_field):
on tracker.ceph.com, the "Tags (freeform)" custom field, where the RADOS scrub tags
the issues it scrubs (its tags plugin answered an update of tag_list through the API
with HTTP 500); on a Jira, its labels. A field is taken whole, so an update says only
the tags to add and to remove, and is made from the tags the issue has when it is
sent: what others tagged it with since is kept.
"""

import datetime
import json
import os
import re
from dataclasses import dataclass, field

from triage_core import places

from . import profile, snapshot
from .tree.common import LOW_HANGING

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


def split_kept(text):
    """The tags text names, as the scrub writes them where it keeps them: with commas
    between in a field (see profile.Profile.tags_field), else as split splits them."""
    return snapshot.split_field(text) if profile.current.tags_field else split(text)


def tags_row():
    """The name of the line of an issue's snapshot with the tags the scrub keeps."""
    return profile.current.tags_field or TAGS


def tagged(tags, day):
    """The tags, tags, with the issue tagged as scrubbed on day, in place of any scrubbed
    tag it had; the other tags kept as they were, in order."""
    kept = [t for t in split(tags) if not SCRUBBED.fullmatch(t)]
    return ', '.join(kept + [f'scrubbed-{day}'])


def today():
    return datetime.date.today().isoformat()


# What the tree says to do that a comment on the issue says, as the scrub's people
# write one: "Bug scrub: " and why. What only moves a field on, or is for a person to
# decide, says nothing by itself; the person writes a comment, if they want one.
TALKS = ('escalate', 'mark-duplicate', 'new-fix', 'review-answer', 'ask-info',
         'ping-or-close', 'close', 'ping-pr', 'lower')


def bumped(says):
    """The comment that bumps an issue seen again, from what the tree said of it:
    "Seen in 2 QA runs since the last scrub, on 2026-11-30 (...): ..."."""
    return f'Bump up: {says.split(" (")[0].split(": ")[0].rstrip(".")}.'


# The statuses a suggestion proposes, as it is answered: where the tree ended, and
# what the status means (see profile.STATUSES).
STATUS_OF = {'new/has-pr': 'review', 'in-progress/pr-open': 'review',
             'triaged/pr-open': 'review', 'new/assigned': 'triaged'}


def status_of(where):
    """The status, as the profile in use names it, that the tree's ending where
    proposes, or ''."""
    return profile.current.status(STATUS_OF.get(where, ''))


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
    # The issue it duplicates: its number, or key; 0 for none.
    duplicate_of: object = 0
    notes: str = ''
    # Custom fields to set, by name: {'Pull request ID': '72259'}.
    fields: dict = field(default_factory=dict)
    # The day to tag it as scrubbed on, or '' not to.
    tag: str = ''
    # The tags to add to it, and to take off it.
    add: list = field(default_factory=list)
    remove: list = field(default_factory=list)
    # The comment a node's answer wrote itself (see asked), which the note of where its
    # PR is is added to, not put in place of.
    said: str = ''
    # True once the person has changed it.
    edited: bool = False
    # Why each change was suggested, by what it changes ('status', 'priority', 'comment',
    # a custom field's name), for the person to check it by.
    why: dict = field(default_factory=dict)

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
        """True if it only tags the issue: then no one is mailed of it, on a tracker that
        can tag quietly (see profile.Profile.quiet_tags)."""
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


def duplicate_of(result):
    """[the number of each issue result's issue is related to as the duplicate of], as the
    tracker has its relations: what a person said, not what a search guessed."""
    if not result.where:
        return []
    try:
        issue = raw(result.where)
    except (OSError, ValueError):
        return []
    return [r.get('issue_to_id') for r in issue.get('relations', [])
            if r.get('relation_type') == 'duplicates' and r.get('issue_id') == issue.get('id')]


def step(priority, by):
    """The priority by steps above priority (below, if by is negative), as the profile
    in use has them; one above the lowest, for a priority it does not have."""
    lowest_first = tuple(reversed(profile.current.priorities))
    at = lowest_first.index(priority) if priority in lowest_first else 1
    return lowest_first[max(0, min(len(lowest_first) - 1, at + by))]


def propose(result, action=None, says='', facts=None):
    """The Update that does what the most pressing suggestion for result says, or
    action, as the judge said with facts (its duplicate and owner), for a person to
    change as they like before it is sent."""
    found = result.suggestions()
    judged = bool(action)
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
    u = Update(issue.id, action, says, notes=f'Bug scrub: {says}' if action in TALKS else '',
               tag=today())
    statuses = profile.current
    if action == 'escalate':
        # Not an issue the scrub's people tagged low-hanging-fruit: its priority is theirs.
        low = LOW_HANGING in {t.lower() for t in snapshot_tags(result)}
        u.priority = '' if low or statuses.pressing(issue.priority) else statuses.urgent
    elif action == 'set-pr' or action == 'fix-fields' and facts.get('pr'):
        # Fix Under Review with no PR named: the PR it links to last; else the PR its
        # comments link to whose description says it fixes it.
        linked = str(facts['pr']) if facts.get('pr') else pr_link(result)
        if linked:
            u.fields = {snapshot.PR_FIELD: linked}
    elif action == 'bump':
        # As the scrub's people bump an issue: a comment, which keeps it on the list of
        # the issues updated lately; its priority stays as it is.
        u.notes = bumped(says)
    elif action == 'lower':
        u.priority = step(issue.priority, -1)
    elif action == 'triage':
        u.status = statuses.status('triaged')
        u.assignee = facts.get('owner', '') if ' (on GitHub)' not in facts.get('owner', '') else ''
    elif action == 'mark-duplicate' and facts.get('duplicate'):
        # A person related it as the duplicate of that issue, but left its status: the
        # status follows what they said. The relation is there already, so nothing is
        # related again; and only where the tracker has it: a judge's word is no relation.
        if str(facts['duplicate']) in {str(n) for n in duplicate_of(result)}:
            u.status = statuses.status('duplicate')
    # check-duplicate, an issue that only looks like another (the same assert, say), is a
    # guess: the scrub says so, for a person to look at, and changes nothing by itself: no
    # status, no relation and no comment.
    elif action == 'check-upkeep':
        backport = next((f.get('value') for f in raw(result.where).get('custom_fields', [])
                         if f.get('name') == 'Backport'), '') if result.where else ''
        u.status = statuses.status('backport' if backport else 'resolved')
    elif action == 'set-status':
        u.status = status_of(result.finding.where if result.finding else '')
    elif action == 'close':
        u.status = statuses.status('resolved')
    elif action == 'ask-info':
        u.status = statuses.status('info')
    if u.status:
        u.why['status'] = says
    if u.priority:
        u.why['priority'] = says
    asked(u, facts, says)
    if not judged:
        # The judge's answer is what the tree did not decide, alone.
        along(result, u)
    return _unchanged_priority(u, issue)


def asked(u, facts, says):
    """Add to u what a node's answer, of facts, asks for itself, why being what it
    said: 'fields' {name: value}, the fields to set (Target Version to the next
    release, say); 'status', the tracker's name of the status to move to; and
    'comment', what to say, in place of the scrub's own words. What u sets already
    stays as it is."""
    for name, value in (facts.get('fields') or {}).items():
        if name not in u.fields:
            u.fields[name] = value
            u.why[name] = says
    if facts.get('status') and not u.status:
        u.status = facts['status']
        u.why['status'] = says
    # Where its PR is, a note-pr answer's comment, is along's to add.
    comment = facts.get('comment', '') if facts.get('action') != 'note-pr' else ''
    if comment and comment not in u.said.splitlines():
        scrubs_own = u.notes == f'Bug scrub: {u.says}'
        u.said = '\n'.join(c for c in (u.said, comment) if c)
        u.notes = u.said if scrubs_own or not u.notes else f'{u.notes}\n{comment}'
        u.why.setdefault('comment', says)


def _unchanged_priority(u, issue):
    if u.priority == issue.priority:
        u.priority = ''
        u.why.pop('priority', None)
    return u


# What the statuses mean of an issue whose fix is a PR under review, when its PR is
# named.
BEFORE_REVIEW = ('new', 'triaged', 'in-progress')


def along(result, u):
    """Add to u what the bug scrub does to an issue besides what it needs first, as its
    people do it all at once (https://pad.ceph.com/p/bug_scrub_brainstorm): note where
    its PR is, in a comment; name the PR its comments link to in its Pull request ID
    field, and so say it is Fix Under Review; give it to whoever wrote its fix; set
    what each answer asks for itself (see asked); and move its status on, as the tree
    suggests."""
    issue = result.issue
    finding = result.findings.get('pr')
    if finding and finding.conclusive and finding.facts.get('action') == 'note-pr' and \
            finding.facts.get('comment'):
        comment = finding.facts['comment']
        seen = next((s for a, _, s in result.suggestions() if a == 'bump'), '')
        # After what a node said itself (see asked), if it did.
        u.notes = '\n'.join(c for c in (u.said, comment, bumped(seen) if seen else '') if c)
        says = finding.steps[-1].says if finding.steps else ''
        u.why['comment'] = f'{u.why["comment"]}; {says}' if u.said and u.why.get('comment') \
            else says
    finding = result.findings.get('fields')
    if finding and finding.conclusive and finding.facts.get('action') == 'fix-fields':
        facts = finding.facts
        says = finding.steps[-1].says if finding.steps else ''
        problems = facts.get('problems', [])
        named = str(facts.get('pr', ''))
        if 'pr-not-named' in problems and named and \
                u.fields.get(snapshot.PR_FIELD, named) == named:
            u.fields = dict(u.fields, **{snapshot.PR_FIELD: named})
            u.why[snapshot.PR_FIELD] = f'a comment links to PR {facts["pr"]}, which its field ' \
                                       'does not name'
            before = [profile.current.status(s) for s in BEFORE_REVIEW]
            if issue.status in before and _open(result, facts['pr']) and not u.status and \
                    profile.current.status('review'):
                u.status = profile.current.status('review')
                u.why['status'] = f'PR {facts["pr"]} fixes it, and is open'
        proposed = facts.get('proposed')
        if 'pr-proposed' in problems and proposed:
            # A PR a comment links to says it fixes the issue, where the field names
            # another: not changed, as it may or may not be the fix; whoever owns the
            # issue is asked to decide.
            who = assigned_login(result)
            who = f'@{who}' if who else issue.assigned if issue.assigned not in ('', 'nobody') \
                else 'Whoever takes this issue'
            ask = (f'{who}, please review the newly proposed PR {places.pulls()}/{proposed} '
                   'and update the Pull request ID field as necessary.')
            u.notes = '\n'.join(c for c in (u.notes, ask if u.notes else f'Bug scrub: {ask}')
                                 if c)
            why = f'a comment links to PR {proposed}, which says it fixes it, but the field ' \
                  'names another'
            u.why['comment'] = f'{u.why["comment"]}; {why}' if u.why.get('comment') else why
        owner = facts.get('owner', '')
        if ('wrong-owner' in problems or 'unowned-fix' in problems) and owner and \
                ' (on GitHub)' not in owner and owner != issue.assigned and not u.edited:
            u.assignee = owner
            u.why_assignee = f'they wrote PR {facts["owner_pr"]}' if facts.get('owner_pr') \
                else 'they wrote its fix'
    for action, check, says in result.suggestions():
        finding = result.findings.get(check)
        if finding and finding.conclusive:
            asked(u, finding.facts, says)
    for action, check, says in result.suggestions():
        if action == 'set-status' and not u.status:
            finding = result.findings.get(check)
            u.status = status_of(finding.where if finding else '')
            if u.status:
                u.why['status'] = says


def assigned_login(result):
    """The login of whoever the issue is assigned to, as its snapshot has it, or ''."""
    if not result.where:
        return ''
    files = snapshot.read(result.where)[1]
    return next((t.partition(': ')[2].strip() for t in files.lines(snapshot.MAIN)
                 if t.startswith('assigned login: ')), '')


def _open(result, number):
    """True if the snapshot says PR number is open."""
    if not result.where:
        return False
    files = snapshot.read(result.where)[1]
    rel = f'pr/{number}/pr.txt'
    return bool(files.glob(rel)) and any(t == 'state: open' for t in files.lines(rel))


def describe(u, issue=None, tags=None, why=False):
    """What u changes, as lines for a person, beside what is there now; tags, the
    issue's tags now, if known. With why, each change suggested is followed by why."""
    out = []

    def because(key):
        if why and u.why.get(key):
            out.append(f'    why: {u.why[key]}')
    for name, value, now, key in (('Status', u.status, issue and issue.status, 'status'),
                                  ('Priority', u.priority, issue and issue.priority, 'priority'),
                                  ('Assigned to', u.assignee, issue and issue.assigned, ''),
                                  ('Tracker', u.tracker, issue and issue.tracker, 'tracker'),
                                  ('Subject', u.subject, issue and issue.subject, 'subject'),
                                  ('Category', u.category, None, 'category'),
                                  ('Target version', u.version, None, 'version')):
        if value:
            out.append((f'{name}: {now or "?"} -> {value}' if now is not None else
                        f'{name}: -> {value}') +
                       (f' ({u.why_assignee})' if name == 'Assigned to' and u.why_assignee
                        else ''))
            because(key)
    if u.duplicate_of:
        out.append(f'Related: duplicates {snapshot.label(u.duplicate_of)}')
    for name, value in u.fields.items():
        out.append(f'{name}: -> {value}')
        because(name)
    if u.tags_change():
        said = [f'+{t}' for t in u.add] + [f'-{t}' for t in u.remove] + \
            ([f'scrubbed-{u.tag}, in place of any scrubbed tag before'] if u.tag else [])
        out.append(f'{tags_row()}: {", ".join(said)}' +
                   (f' (so: {", ".join(tags_after(tags, u)) or "none"})' if tags is not None
                    else '') + (' (no one is mailed of it)' if u.tag_only() and
                                profile.current.quiet_tags else ''))
    if u.notes:
        out += ['Comment:'] + [f'  {line}' for line in u.notes.splitlines()]
        because('comment')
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
        # A Redmine's user ids are numbers; a Jira's, accountIds.
        fields['assigned_to_id'] = int(found[0]) if str(found[0]).isdigit() else found[0]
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
        name = profile.current.tags_field
        if not name:
            fields['tag_list'] = ', '.join(tags_after(tags, u))
        else:
            if name not in custom:
                raise ValueError(f'the issue has no field {name}, which its tags are kept in')
            # The field as the person changed it by hand, if they did, is what u changes.
            had = split_kept(u.fields[name]) if name in u.fields else tags
            others = [f for f in fields.get('custom_fields', []) if f['id'] != custom[name]]
            fields['custom_fields'] = others + [{'id': custom[name],
                                                 'value': ', '.join(tags_after(had, u))}]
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
    """{field name: id} of the issue's custom fields: those it has a value in, and on a
    tracker that says them (a Jira), those it has none in."""
    if not result.where or not os.path.exists(os.path.join(result.where, 'raw', 'issue.json')):
        return {}
    issue = raw(result.where)
    return dict(issue.get('field_ids') or {},
                **{f['name']: f['id'] for f in issue.get('custom_fields', [])})


def kept_tags(result):
    """The tags the scrub keeps (see tags_row), as the issue's snapshot has them."""
    if not profile.current.tags_field:
        return snapshot_tags(result)
    if not result.where or not os.path.exists(os.path.join(result.where, 'raw', 'issue.json')):
        return []
    return snapshot.field_tags(raw(result.where))


def tags_now(tracker, issue, custom):
    """(The tags the scrub keeps on issue as the tracker has them now, custom with the
    field they are kept in): the field read again just before an update is sent, so
    that what others wrote in it since is kept."""
    name = profile.current.tags_field
    if not name:
        return tracker.tags(issue), custom
    found = {f.get('name'): f for f in tracker.issue(issue, include='').get('custom_fields', [])}
    if name not in found:
        raise ValueError(f'#{issue} has no field {name}, which its tags are kept in')
    return snapshot.split_field(found[name].get('value') or ''), dict(custom, **{name: found[name]['id']})


def snapshot_tags(result):
    """The issue's tags as its snapshot has them."""
    if not result.where:
        return []
    files = snapshot.read(result.where)[1]
    found = files.search(snapshot.MAIN, re.compile(rf'^{TAGS}: '), max_hits=1)
    return split(found[0].text.partition(': ')[2]) if found else []


def send(tracker, u, names, everyone, custom):
    """Send u to tracker: change the issue, then relate it to what it duplicates; its
    tags, if u changes them, as the tracker has them now (see tags_now). What was
    sent."""
    tags = None
    if u.tags_change():
        tags, custom = tags_now(tracker, u.issue, custom)
    fields, duplicate = payload(u, names, everyone, custom, tags)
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
    link = places.pull_link()
    hits = files.search('description.md', link, 3) + files.search('journal/*.md', link, 3)
    return link.search(hits[-1].text).group(1) if hits else ''
