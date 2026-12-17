"""What the people who scrub the tracker did: the answers bug_scrub learns from.

Each change a person made to an issue, in its history, says what they thought it
needed then: more information, to be closed or marked a duplicate, a status, an
owner, a priority, a field put right. bug_scrub takes the issue as it was just
before (as_of undoes every later change of the history, and its PRs' merges and
closes), snapshots that, and asks its tree: a scrub agrees with the person if one of
its suggestions is what they did (AGREES). Where it does not, a lesson can teach the
tree (see learn.py).

The people are those whose scrubs to learn from: by default the RADOS bug scrub's.
"""

import concurrent.futures
import copy
import datetime
import json
import os
import re
import unicodedata
import urllib.parse
from dataclasses import asdict, dataclass, field

from . import signature, sightings, snapshot

# The RADOS bug scrub's people: their tracker user ids, and names.
PEOPLE = {13065: 'Laura Flores', 10217: 'Kamoltat (Junior) Sirivadhna',
          2321: 'Radoslaw Zarzynski'}
CLOSED = ('Resolved', 'Closed', 'Rejected', "Won't Fix", "Can't reproduce", 'Duplicate')
# The trackers a scrub looks at, as the RADOS scrub's list does: Bug, Feature, Cleanup
# and Enhancement; not QA runs, backports or releases.
TRACKERS = (1, 2, 4, 7)
# What the tool's suggestions (scrub.ACTIONS) agree with each kind of thing people did.
AGREES = {
    'ask-info': {'ask-info'},
    'duplicate': {'check-duplicate', 'mark-duplicate'},
    'close': {'close', 'ping-or-close', 'check-upkeep', 'check-duplicate', 'mark-duplicate',
              'new-fix'},
    'set-status': {'set-status', 'triage', 'check-upkeep'},
    'assign': {'triage', 'fix-fields', 'assign'},
    'priority-up': {'bump', 'escalate', 'flag'},
    'priority-down': {'lower'},
    'fix-fields': {'fix-fields', 'set-pr'},
}
# What people did that says nothing a scrub can agree with by itself.
UNSCORED = ('comment',)
PRIORITY_RANK = ('Low', 'Normal', 'High', 'Urgent', 'Immediate')
AT_ONCE = 8


@dataclass
class Answer:
    """One entry of an issue's history by one of the people, and what it did."""
    issue: int
    journal: int
    when: str
    who: str
    # [[kind, what]]: kind one of AGREES, or comment.
    actions: list = field(default_factory=list)
    notes: str = ''
    # The snapshot of the issue as it was just before, once it is taken.
    where: str = ''

    @property
    def key(self):
        return f'{self.issue}-{self.journal}'

    def scored(self):
        """The actions a scrub's suggestions can agree with."""
        return [a for a in self.actions if a[0] not in UNSCORED]


def plain(name):
    """A name as people may write it: no accents, lower case, without "(Junior)"."""
    name = unicodedata.normalize('NFKD', re.sub(r'\([^)]*\)', ' ', name or ''))
    return ' '.join(''.join(c for c in name if not unicodedata.combining(c)).lower().split())


def query(project, since, people, trackers=TRACKERS):
    """The query string of the issues of project that people updated, updated since, of
    the trackers a scrub looks at."""
    q = [('set_filter', '1'), ('f[]', 'status_id'), ('op[status_id]', '*'),
         ('f[]', 'tracker_id'), ('op[tracker_id]', '=')]
    q += [('v[tracker_id][]', str(t)) for t in trackers]
    q += [('f[]', 'updated_on'), ('op[updated_on]', '>='), ('v[updated_on][]', since),
          ('f[]', 'updated_by'), ('op[updated_by]', '=')]
    q += [('v[updated_by][]', str(person)) for person in people]
    return f'projects/{project}/issues?' + urllib.parse.urlencode(q)


def actions_of(entry, issue, names):
    """[[kind, what]] that a history entry did."""
    fields = {str(f['id']): f['name'] for f in issue.get('custom_fields', [])}
    status_names, priority_names = names.get('status', {}), names.get('priority', {})
    out = []
    for d in entry.get('details', []):
        kind, name = d.get('property'), str(d.get('name'))
        old, new = d.get('old_value'), d.get('new_value')
        if kind == 'attr' and name == 'status_id' and new:
            status = status_names.get(int(new), str(new))
            out.append(['ask-info', ''] if status == 'Need More Info' else
                       ['duplicate', ''] if status == 'Duplicate' else
                       ['close', status] if status in CLOSED else ['set-status', status])
        elif kind == 'relation' and name == 'duplicates' and new:
            out.append(['duplicate', str(new)])
        elif kind == 'attr' and name == 'assigned_to_id' and new:
            out.append(['assign', str(new)])
        elif kind == 'attr' and name == 'priority_id' and new:
            was, now = (priority_names.get(int(v), '') if v else '' for v in (old, new))
            if was in PRIORITY_RANK and now in PRIORITY_RANK:
                up = PRIORITY_RANK.index(now) > PRIORITY_RANK.index(was)
                out.append(['priority-up' if up else 'priority-down', now])
        elif kind == 'cf' and new:
            out.append(['fix-fields', fields.get(name, f'custom field {name}')])
        elif kind == 'attr' and name in ('category_id', 'fixed_version_id', 'tracker_id') and new:
            out.append(['fix-fields', name[:-3].replace('_', ' ')])
    if (entry.get('notes') or '').strip():
        out.append(['comment', ''])
    unique = []
    for action in out:
        if action not in unique:
            unique.append(action)
    return unique


def answers_of(issue, names, people, since):
    """[Answer] of the entries of issue's history that people made since."""
    found = []
    for entry in issue.get('journals', []):
        who = entry.get('user') or {}
        if who.get('id') not in people or entry.get('created_on', '') < since or \
                entry.get('private_notes'):
            continue
        actions = actions_of(entry, issue, names)
        if actions:
            found.append(Answer(issue['id'], entry['id'], entry['created_on'], who.get('name', ''),
                                actions, ' '.join((entry.get('notes') or '').split())[:300]))
    return found


def users_of(issue):
    """{user id: name} of everyone the issue names."""
    people = [issue.get('author'), issue.get('assigned_to')] + \
        [j.get('user') for j in issue.get('journals', [])]
    return {p['id']: p.get('name', '') for p in people if p and 'id' in p}


def _undo(old, d, names, users):
    kind, name = d.get('property'), str(d.get('name'))
    was, now = d.get('old_value'), d.get('new_value')
    if kind == 'attr':
        table = {'status_id': ('status', 'status'), 'priority_id': ('priority', 'priority'),
                 'tracker_id': ('tracker', 'tracker')}.get(name)
        if table:
            key, lookup = table
            if was:
                old[key] = {'id': int(was), 'name': names.get(lookup, {}).get(int(was), str(was))}
        elif name == 'assigned_to_id':
            old['assigned_to'] = {'id': int(was), 'name': users.get(int(was), f'user {was}')} \
                if was else None
        elif name in ('subject', 'description'):
            old[name] = was or ''
        elif name in ('category_id', 'fixed_version_id'):
            old[name[:-3]] = {'id': int(was), 'name': str(was)} if was else None
    elif kind == 'cf':
        for f in old.get('custom_fields', []):
            if str(f['id']) == name:
                if isinstance(f.get('value'), list):
                    values = [v for v in f['value'] if v != now] if now else list(f['value'])
                    f['value'] = values + ([was] if was and was not in values else [])
                else:
                    f['value'] = was or ''
    elif kind == 'relation':
        other = now or was
        if now:
            old['relations'] = [r for r in old.get('relations', [])
                                if str(r.get('issue_to_id')) != str(other) and
                                str(r.get('issue_id')) != str(other) or
                                r.get('relation_type') != name]
        elif was:
            old.setdefault('relations', []).append({'issue_id': old['id'],
                                                    'issue_to_id': int(was),
                                                    'relation_type': name})


def as_of(issue, when, names):
    """issue as it was just before when: every later change of its history undone."""
    users = users_of(issue)
    old = copy.deepcopy(issue)
    later = [j for j in issue.get('journals', []) if j.get('created_on', '') >= when]
    for entry in reversed(later):
        for d in reversed(entry.get('details', [])):
            _undo(old, d, names, users)
    old['journals'] = [j for j in issue.get('journals', []) if j.get('created_on', '') < when]
    old['attachments'] = [a for a in issue.get('attachments', [])
                          if a.get('created_on', '') < when]
    old['updated_on'] = max([issue.get('created_on', '')] +
                            [j['created_on'] for j in old['journals']])
    if old.get('status', {}).get('name') not in CLOSED:
        old.pop('closed_on', None)
    return old


def pull_as_of(pr, when, taken=None):
    """What GitHub would have said of pr just before when, at taken (when, unless
    given); None if it was not made yet."""
    if 'error' in pr:
        return pr
    if pr.get('created') and pr['created'] >= when:
        return None
    pr = dict(pr)
    if pr.get('merged') and pr['merged'] >= when:
        pr['merged'], pr['state'] = '', 'open'
    if pr.get('closed') and pr['closed'] >= when:
        pr['closed'], pr['state'] = '', 'open'
    pr['updated'] = min(pr.get('updated') or taken or when, taken or when)
    return pr


def _before(when, seconds=1):
    t = datetime.datetime.fromisoformat(when.replace('Z', '+00:00')) - \
        datetime.timedelta(seconds=seconds)
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def _days_before(when, days):
    return _before(when, days * 86400)


def prs_ever(issue):
    """The PRs the issue's Pull request ID field ever named."""
    numbers = set(snapshot.pr_numbers(issue))
    fields = {str(f['id']) for f in issue.get('custom_fields', [])
              if f.get('name') == snapshot.PR_FIELD}
    for entry in issue.get('journals', []):
        for d in entry.get('details', []):
            if d.get('property') == 'cf' and str(d.get('name')) in fields:
                for value in (d.get('old_value'), d.get('new_value')):
                    numbers.update(int(n) for n in snapshot.NUMBER.findall(str(value or '')))
    return sorted(numbers)


def take(answer, issue, pulls, search, seen, names, cache):
    """Snapshot the issue as it was just before answer, and note where in answer."""
    when = _before(answer.when)
    old = as_of(issue, answer.when, names)
    numbers = snapshot.pr_numbers(old)
    old_pulls = {}
    for n in numbers:
        pr = pulls.get(str(n))
        pr = pull_as_of(pr, answer.when, when) if pr else None
        old_pulls[str(n)] = pr or {'error': f'PR {n} was not made yet'}
    old_search = dict(search, found=[r for r in search.get('found', [])
                                     if (r.get('datetime') or '') < answer.when])
    context = {'since': _days_before(answer.when, 7), 'search': old_search,
               'seen': [list(s) for s in seen if s[0] < answer.when]}
    answer.where = snapshot.write(cache, old, old_pulls, names, when, context)
    return answer


def collect(tracker, github, project, since, people, cache, qa_library=None, progress=None,
            limit=None):
    """[Answer] of what people did to the issues of project since, each with the
    snapshot of its issue as it was just before."""
    names = tracker.names()
    numbers = [i['id'] for i in tracker.issues(query(project, since, people))][:limit]
    seen = sightings.index(qa_library) if qa_library else {}
    raw = os.path.join(cache, 'raw')
    os.makedirs(raw, exist_ok=True)

    def one(number):
        issue = tracker.issue(number)
        found = answers_of(issue, names, people, since)
        if not found:
            return []
        pulls = {}
        for n in prs_ever(issue):
            try:
                pulls[str(n)] = github.pull(n)
            except Exception as e:  # noqa: BLE001 - a PR that cannot be read is said so
                pulls[str(n)] = {'error': f'GitHub could not say: {type(e).__name__}: {e}'}
        search = snapshot.search(tracker, issue)
        return [take(a, issue, pulls, search, seen.get(number, []), names,
                     os.path.join(cache, 'issues')) for a in found]

    out = []
    with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
        futures = [pool.submit(one, n) for n in numbers]
        for n, future in enumerate(concurrent.futures.as_completed(futures), 1):
            if progress:
                progress(n, len(numbers))
        for future in futures:
            out += future.result()
    return sorted(out, key=lambda a: a.when)


def save(found, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        json.dump([asdict(a) for a in found], f, indent=1)


def load(path):
    with open(path) as f:
        return [Answer(**a) for a in json.load(f)]
