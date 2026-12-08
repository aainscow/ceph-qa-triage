"""A Jira's issues, as bug_scrub reads a tracker's (see triage_core.web.Tracker): each
issue in the shape a Redmine gives one, so that its snapshot, the tree and the review
read it as they read tracker.ceph.com's; and an update, made as Redmine takes it (see
update.payload), sent as Jira takes it.

    Jira                               the issue bug_scrub reads
    its key (PROJ-123)                 id
    summary, description               subject, description
    issue type, status, priority       tracker, status, priority
    reporter, assignee                 author, assigned_to: {'id': accountId, 'name'}
    created, updated, resolved         created_on, updated_on, closed_on, in UTC
    components, versions, its custom   custom_fields, by their names on the site: all
      fields                             that have a value, or those the site keeps
    labels                             labels: its tags (scrubbed-<day>, ...)
    its changes and its comments       journals, oldest first
    its links to other issues          relations: duplicates, blocks, relates, ...
    its remote links                   links: such as to the PRs of its fix
    its sub-tasks, its parent          children, parent

A change of an issue is several requests on a Jira: its fields at once, its owner,
its status by the transition that goes there, and a comment; each is shown to the
person before any is sent (see JiraTracker.sending).
"""

import datetime
import json
import re

from triage_core import jira as jira_api
from triage_core.jira import API, JiraError

# The fields an issue has that are said otherwise than as custom fields, or say
# nothing to a scrub.
SAID_APART = {'summary', 'description', 'issuetype', 'status', 'priority', 'project',
              'reporter', 'assignee', 'creator', 'created', 'updated', 'resolutiondate',
              'comment', 'attachment', 'issuelinks', 'subtasks', 'parent', 'labels',
              'worklog', 'timetracking', 'watches', 'votes', 'lastViewed', 'thumbnail',
              'statuscategorychangedate', 'statusCategory', 'progress', 'aggregateprogress',
              'timespent', 'timeestimate', 'timeoriginalestimate', 'aggregatetimespent',
              'aggregatetimeestimate', 'aggregatetimeoriginalestimate', 'workratio',
              'issuerestriction', 'security'}
# How Jira's names of the links between issues, as the issue that has the link reads
# them (its link type's outward name), are named as a Redmine names its relations.
RELATIONS = {'duplicates': 'duplicates', 'relates to': 'relates', 'blocks': 'blocks',
             'clones': 'copied_to', 'is cloned by': 'copied_from'}
# How many issues a search for a signature finds, at most.
FOUND = 10


def utc(when):
    """A time as Jira gives one ('2026-11-25T14:11:52.123-0600') as a Redmine does, in
    UTC ('2026-11-25T20:11:52Z'); a day as it is; '' for none."""
    if not when:
        return ''
    for form in ('%Y-%m-%dT%H:%M:%S.%f%z', '%Y-%m-%dT%H:%M:%S%z'):
        try:
            t = datetime.datetime.strptime(when, form)
        except ValueError:
            continue
        return t.astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    return when


def _document(node):
    """The text of a document as the API's version 3 gives one (Atlassian's document
    format), as some fields still are in version 2."""
    if isinstance(node, list):
        return ''.join(_document(n) for n in node)
    if not isinstance(node, dict):
        return ''
    text = node.get('text', '') + _document(node.get('content', []))
    return text + ('\n' if node.get('type') in ('paragraph', 'heading', 'listItem',
                                                'codeBlock', 'hardBreak') else '')


def text_of(value):
    """What a field's value says, as text, or a list of texts for a field of several:
    a person's name, an option's value, a version's or a component's name."""
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'yes' if value else 'no'
    if isinstance(value, (int, float, str)):
        return str(value)
    if isinstance(value, list):
        return [t for t in (text_of(v) for v in value) if t not in ('', [])]
    if isinstance(value, dict):
        if value.get('type') == 'doc':
            return _document(value).strip()
        if 'value' in value:
            child = (value.get('child') or {}).get('value')
            return f'{value["value"]} / {child}' if child else str(value['value'])
        for key in ('displayName', 'name', 'key'):
            if value.get(key):
                return str(value[key])
        return ''
    return str(value)


def person(user):
    """{'id', 'name'} of a Jira user: their accountId (on a Data Center, their name),
    and the name they show; None for nobody."""
    if not user:
        return None
    return {'id': user.get('accountId') or user.get('name') or user.get('key') or '',
            'name': user.get('displayName') or user.get('name') or ''}


def _named(value):
    return {'id': value.get('id', ''), 'name': value.get('name', '')} if value else None


def detail(item):
    """A change of a history entry, as a Redmine's journal has it: a change of the
    labels is of its tags (tag_list), the rest are said by their names."""
    if item.get('field') == 'labels':
        return {'property': 'attr', 'name': 'tag_list',
                'old_value': ', '.join((item.get('fromString') or '').split()),
                'new_value': ', '.join((item.get('toString') or '').split())}
    return {'property': 'jira', 'name': item.get('field') or item.get('fieldId') or '',
            'old_value': item.get('fromString') if item.get('fromString') is not None
            else item.get('from'),
            'new_value': item.get('toString') if item.get('toString') is not None
            else item.get('to')}


def journals(histories, comments):
    """A Redmine's journals of an issue's changes and comments, oldest first; a
    comment only some can see says who."""
    out = []
    for h in histories:
        out.append({'id': f'h{h.get("id", "")}', 'user': person(h.get('author')),
                    'created_on': utc(h.get('created')), 'notes': '',
                    'details': [detail(i) for i in h.get('items', [])]})
    for c in comments:
        body = c.get('body') or ''
        notes = body if isinstance(body, str) else _document(body).strip()
        seen_by = (c.get('visibility') or {}).get('value')
        if seen_by:
            notes = f'(visible to {seen_by} only)\n{notes}'
        out.append({'id': f'c{c.get("id", "")}', 'user': person(c.get('author')),
                    'created_on': utc(c.get('created')), 'notes': notes, 'details': []})
    return sorted(out, key=lambda j: j['created_on'])


def relation(name):
    """A Redmine's name of the relation Jira's outward name of a link says."""
    name = (name or '').strip().lower()
    return RELATIONS.get(name, re.sub(r'\W+', '_', name).strip('_'))


def relations(key, links):
    out = []
    for link in links:
        kind = link.get('type') or {}
        name = relation(kind.get('outward') or kind.get('name'))
        if link.get('outwardIssue'):
            out.append({'issue_id': key, 'issue_to_id': link['outwardIssue'].get('key'),
                        'relation_type': name})
        elif link.get('inwardIssue'):
            out.append({'issue_id': link['inwardIssue'].get('key'), 'issue_to_id': key,
                        'relation_type': name})
    return out


def custom_fields(fields, names, keep=None):
    """[{'id', 'name', 'value'}] of the issue's fields that are not said otherwise (see
    SAID_APART) and have a value, by their names, as names ({field id: name}) gives
    them; with keep, only those it names."""
    out = []
    for fid, value in fields.items():
        if fid in SAID_APART:
            continue
        name = names.get(fid, fid)
        if keep is not None and name not in keep and fid not in keep:
            continue
        text = text_of(value)
        if text in ('', []):
            continue
        out.append({'id': fid, 'name': name, 'value': text})
    return sorted(out, key=lambda f: f['name'].lower())


def as_issue(raw, histories=None, comments=None, remote=(), keep=None):
    """The issue raw (as Jira gives it, with the names of its fields) in the shape a
    Redmine gives one (see this module's table), with its history and comments
    (all of them; those raw has, if not given) and remote links."""
    fields = raw.get('fields') or {}
    key = raw.get('key') or ''
    if histories is None:
        histories = (raw.get('changelog') or {}).get('histories', [])
    if comments is None:
        comments = (fields.get('comment') or {}).get('comments', [])
    project = fields.get('project') or {}
    issue = {
        'id': key, 'jira_id': raw.get('id', ''),
        'subject': fields.get('summary') or '',
        'description': text_of(fields.get('description')) or '',
        'project': {'id': project.get('key', ''), 'name': project.get('name', '')},
        'tracker': _named(fields.get('issuetype')),
        'status': _named(fields.get('status')),
        'priority': _named(fields.get('priority')),
        'author': person(fields.get('reporter')),
        'assigned_to': person(fields.get('assignee')),
        'created_on': utc(fields.get('created')),
        'updated_on': utc(fields.get('updated')),
        'custom_fields': custom_fields(fields, raw.get('names') or {}, keep),
        # {name: field id} of every field the issue can have, a value or not, for an
        # update to set one it has none in (see update.custom_fields).
        'field_ids': {name: fid for fid, name in sorted((raw.get('names') or {}).items())
                      if fid not in SAID_APART},
        'labels': list(fields.get('labels') or []),
        'journals': journals(histories, comments),
        'relations': relations(key, fields.get('issuelinks') or []),
        'children': [{'id': s.get('key'), 'subject': (s.get('fields') or {}).get('summary', '')}
                     for s in fields.get('subtasks') or []],
        'attachments': [{'filename': a.get('filename', ''), 'filesize': a.get('size', 0),
                         'created_on': utc(a.get('created')), 'author': person(a.get('author'))}
                        for a in fields.get('attachment') or []],
        'links': [{'url': (r.get('object') or {}).get('url', ''),
                   'title': (r.get('object') or {}).get('title', '')} for r in remote or []],
    }
    if fields.get('resolutiondate'):
        issue['closed_on'] = utc(fields['resolutiondate'])
    if fields.get('parent'):
        parent = fields['parent']
        summary = (parent.get('fields') or {}).get('summary', '')
        issue['parent'] = {'id': parent.get('key', ''),
                           'name': f'{parent.get("key", "")} {summary}'.strip()}
    return {k: v for k, v in issue.items() if v is not None or k == 'assigned_to'}


def listed(raw):
    """An issue as a search lists it (see jira_api.LISTED), in the shape a Redmine's
    list of issues gives one."""
    return as_issue(raw, histories=[], comments=[])


def _quoted(text):
    return '"' + str(text).replace('\\', '\\\\').replace('"', '\\"') + '"'


def _id(text):
    text = str(text)
    return int(text) if text.isdigit() else text


class JiraTracker:
    """A Jira, as bug_scrub reads and changes a tracker. keep, if given, names the
    fields (by name or id) an issue's snapshot keeps besides those every issue has;
    by default, every field that has a value."""

    KEY_HELP = jira_api.KEY_HELP
    # Its issues have keys, as PROJ-123.
    KEYS = True

    def __init__(self, jira, keep=None):
        self.jira, self.keep = jira, keep
        self.url, self.key = jira.url, jira.key
        self._fields = None

    def with_key(self, key):
        return JiraTracker(self.jira.with_key(key), self.keep)

    def link(self, key):
        return self.jira.link(key)

    def get(self, path, **params):
        return self.jira.get(path, **params)

    def query(self, arg):
        """The JQL of the list of issues arg names (see triage_core.jira.jql_of)."""
        return self.jira.jql(arg)

    def count(self, arg):
        """About how many issues the list arg names has. A Redmine's count of what someone
        reported (issues.json?author_id=...), as the scrub asks it, is asked of the
        reporter."""
        m = re.match(r'issues\.json\?author_id=([^&]+)', arg)
        if m:
            return self.jira.count(f'reporter = {_quoted(m.group(1))}')
        return self.jira.count(self.query(arg))

    def issues(self, arg):
        """Every issue the list arg names, without its history."""
        for raw in self.jira.search(self.query(arg)):
            yield listed(raw)

    def issue(self, key):
        """Issue key, with all its history and comments, and its remote links."""
        raw = self.jira.issue(key)
        changelog = raw.get('changelog') or {}
        histories = changelog.get('histories', [])
        if changelog.get('total', 0) > len(histories):
            histories = self.jira.changelog(key)
        comment = (raw.get('fields') or {}).get('comment') or {}
        comments = comment.get('comments', [])
        if comment.get('total', 0) > len(comments):
            comments = self.jira.comments(key)
        try:
            remote = self.jira.remote_links(key)
        except JiraError:
            remote = []
        return as_issue(raw, histories, comments, remote, self.keep)

    def names(self):
        """{'status': {id: name}, 'priority': {...}, 'tracker': {...}}: the site's
        statuses, priorities and issue types."""
        return {'status': {_id(s['id']): s['name'] for s in self.jira.statuses()},
                'priority': {_id(p['id']): p['name'] for p in self.jira.priorities()},
                'tracker': {_id(t['id']): t['name'] for t in self.jira.issue_types()}}

    def search(self, words, limit=FOUND, project=None):
        """[{id, title, description, url, datetime}] of the issues whose text has words,
        as a Redmine's search says them: title as "Bug PROJ-1 (New): ..."."""
        jql = f'text ~ {_quoted(words)}' + (f' AND project = {_quoted(project)}' if project
                                            else '') + ' ORDER BY updated DESC'
        out = []
        for raw in self.jira.search(jql, fields=jira_api.LISTED + ('description',),
                                    page=limit):
            i = as_issue(raw, [], [])
            out.append({'id': i['id'], 'url': self.link(i['id']), 'datetime': i['updated_on'],
                        'title': f'{(i.get("tracker") or {}).get("name", "Issue")} {i["id"]} '
                                 f'({(i.get("status") or {}).get("name", "")}): {i["subject"]}',
                        'description': i['description'][:300]})
            if len(out) >= limit:
                break
        return out

    def tags(self, key):
        """The issue's labels, as they are now."""
        return list((self.jira.get(f'{API}/issue/{key}', fields='labels').get('fields') or {})
                    .get('labels') or [])

    def tagged(self, tag, project=None, status='o'):
        """The keys of the issues labelled tag (of project, if given; not done, unless
        status is '*')."""
        jql = f'labels = {_quoted(tag)}' + (f' AND project = {_quoted(project)}' if project
                                           else '')
        if status == 'o':
            jql += ' AND statusCategory != Done'
        return [raw['key'] for raw in self.jira.search(jql, fields=('labels',))]

    # Changing an issue.

    def fields(self):
        """{field id: the field, as the site describes it}, read once."""
        if self._fields is None:
            self._fields = {f['id']: f for f in self.jira.fields()}
        return self._fields

    def value(self, fid, value):
        """value (text, or a list of texts) as Jira takes it for field fid."""
        field = self.fields().get(fid)
        if field is None:
            raise ValueError(f'{self.url} has no field {fid}')
        schema = field.get('schema') or {}
        kind, items = schema.get('type'), schema.get('items')
        several = value if isinstance(value, list) else \
            [v.strip() for v in str(value).split(',') if v.strip()]
        one = ', '.join(several) if isinstance(value, list) else str(value).strip()
        if kind == 'string':
            return one
        if kind == 'number':
            return float(one) if '.' in one else int(one)
        if kind in ('date', 'datetime'):
            return one
        if kind == 'option':
            return {'value': one}
        if kind == 'option-with-child':
            parent, _, child = one.partition(' / ')
            return {'value': parent, **({'child': {'value': child}} if child else {})}
        if kind in ('version', 'component'):
            return {'name': one}
        if kind == 'array' and items == 'option':
            return [{'value': v} for v in several]
        if kind == 'array' and items in ('version', 'component'):
            return [{'name': v} for v in several]
        if kind == 'array' and items == 'string':
            return several
        raise ValueError(f'{field.get("name", fid)} is a field of type {kind}'
                         f'{f" of {items}" if items else ""}, which is not set from here: '
                         'set it on Jira')

    def plan(self, key, fields, duplicate=None):
        """[(method, path, body)] of the requests that make the change fields (as
        Redmine takes them: see update.payload) to issue key: its fields at once, then
        its owner, its status, by the transition that goes there now, and a comment.
        ValueError for what a Jira does not take."""
        if duplicate:
            raise ValueError('linking an issue as a duplicate is not done from here yet: '
                             'link it on Jira')
        edit, out = {}, []
        for name in ('tracker_id', 'category_id', 'fixed_version_id'):
            if name in fields:
                raise ValueError(f'{name.removesuffix("_id").replace("_", " ")} is not set '
                                 'from here on a Jira: set it on Jira')
        if fields.get('subject'):
            edit['summary'] = fields['subject']
        if fields.get('priority_id'):
            edit['priority'] = {'id': str(fields['priority_id'])}
        for f in fields.get('custom_fields', []):
            edit[f['id']] = self.value(f['id'], f['value'])
        if 'tag_list' in fields:
            edit['labels'] = [t for t in re.split(r'[,\s]+', fields['tag_list']) if t]
        if edit:
            out.append(('PUT', f'{API}/issue/{key}', {'fields': edit}))
        if 'assigned_to_id' in fields:
            out.append(('PUT', f'{API}/issue/{key}/assignee',
                        {'accountId': fields['assigned_to_id'] or None}))
        if fields.get('status_id'):
            to = str(fields['status_id'])
            found = self.jira.transition_to(key, to)
            if not found:
                raise ValueError(f'{key} cannot move to that status from where it is now: no '
                                 'transition goes there')
            out.append(('POST', f'{API}/issue/{key}/transitions',
                        {'transition': {'id': found['id']},
                         '_to': (found.get('to') or {}).get('name', to)}))
        if fields.get('notes'):
            out.append(('POST', f'{API}/issue/{key}/comment', {'body': fields['notes']}))
        return out

    def sending(self, key, fields, duplicate=None):
        """[line] of the requests update would send, for a person to see first."""
        out = []
        for method, path, body in self.plan(key, fields, duplicate):
            shown = {k: v for k, v in body.items() if not k.startswith('_')}
            said = f' (to {body["_to"]})' if '_to' in body else ''
            out.append(f'{method} {self.url}/{path}{said}: {json.dumps(shown)}')
        if fields.get('suppress_mail'):
            out.append('(Jira mails the issue\'s watchers of it, as it does of any change.)')
        return out

    def update(self, key, fields):
        """Change issue key as fields says (see plan): only with a key, and only once a
        person has seen what it sends and said yes."""
        if not self.key:
            raise ValueError(f'no Jira key: {self.KEY_HELP}')
        for method, path, body in self.plan(key, fields):
            sent = {k: v for k, v in body.items() if not k.startswith('_')}
            if method == 'PUT':
                self.jira.put(path, sent)
            else:
                self.jira.post(path, sent)
        return fields

    def relate(self, key, other, kind='duplicates'):
        raise ValueError('linking issues is not done from here yet: link them on Jira')
