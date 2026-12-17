"""Scrub a list of tracker issues: snapshot each, and explain it with the tree, which
asks of each issue what it needs first, and then each question the bug scrub asks
besides (core.CHECKS): was it seen in teuthology since the last scrub, does another
issue report the same failure, are its fields and its PRs in order, where is its PR,
and who could own it? Each answer says what to do, with the lines it read.

The last scrub is the bug scrub's meeting before this one, as the issues' history
says (see last_scrub): what was updated since is what the scrub walks through.

Nothing here uses AI, and nothing is posted: each result is a suggestion for a
person. An issue whose first question the tree cannot answer is undecided, for a
person, or later a judge.
"""

import collections
import concurrent.futures
import datetime
import json
import os
import re
from dataclasses import dataclass, field

from triage_core import learned

from . import answers, code, facts, profile, snapshot
from .tree import core

# What the tree's answers say to do, as their action facts name it, in the order the
# list shows them: the most pressing first.
ACTIONS = (
    ('escalate', 'Needs a person now: a bug that reports data corruption or loss'),
    ('flag', 'Needs a person now: newly filed as Urgent'),
    ('decide-blocker', 'Needs a person now: proposed as a release blocker'),
    ('bump', 'Seen in teuthology since the last scrub'),
    ('triage', 'Needs triage: new, and nobody owns it'),
    ('assign', 'Needs an owner: from teuthology, and nobody owns it'),
    ('mark-duplicate', 'Related as a duplicate, but its status does not say so'),
    ('check-duplicate', 'May duplicate another issue: for a person to look at'),
    ('check-upkeep', 'Fix merged, but the status did not move'),
    ('new-fix', 'Fix closed without merging'),
    ('set-pr', 'Fix Under Review, but no PR named'),
    ('ask-backport', 'Fixed upstream, with no backport yet'),
    ('retarget', 'Not ready for its release: move it to the next'),
    ('fix-fields', 'Fields or PR links to put right'),
    ('review-answer', 'Answered: someone should read the answer'),
    ('ask-info', 'Needs more information from whoever reported it'),
    ('ping-or-close', 'No answer to Need More Info'),
    ('close', 'Could be closed'),
    ('ping-pr', 'Fix stalled in review'),
    ('set-status', 'Its status could move on'),
    ('note-pr', 'Its PR to note: where it is, in a comment'),
    ('lower', 'Its priority could go down'),
    ('undecided', 'Undecided: the tree could not tell'),
    ('leave', 'Nothing to do now'),
)
TITLES = dict(ACTIONS)
RANK = {name: n for n, (name, _) in enumerate(ACTIONS)}
# The tracker the scrub is of, as the AI agents' prompts name it; a scrub tool of a
# site's own names its own, as it runs.
TRACKER = "tracker.ceph.com (the Ceph project's issue tracker)"
QUESTIONS = {'': 'What it needs first', 'seen': 'Seen in teuthology',
             'duplicate': 'Duplicates', 'fields': 'Fields and PRs', 'pr': 'Where its PR is',
             'owner': 'Who could own it'}
# How many issues are read from the tracker and GitHub at once.
AT_ONCE = 8


@dataclass
class Result:
    issue: snapshot.Issue
    # {check: Finding}: the root's, '', and each other question's.
    findings: dict = field(default_factory=dict)
    # The snapshot's directory.
    where: str = ''

    @property
    def finding(self):
        """The answer to what it needs first."""
        return self.findings.get('')

    def suggestions(self):
        """[(action, check, what the tree said)] of what to do about the issue, the most
        pressing first: what each question's answer says to do, but nothing for a
        question beside the first whose answer was that there is nothing to say."""
        out = []
        for check, finding in self.findings.items():
            action = finding.facts.get('action') if finding.conclusive else None
            if action not in TITLES:
                if check:
                    continue
                action = 'undecided'
            if action != 'leave' or not check:
                out.append((action, check, finding.steps[-1].says if finding.steps else ''))
        return sorted(out, key=lambda s: RANK[s[0]])

    @property
    def action(self):
        """What to do about the issue first, as ACTIONS names it."""
        found = self.suggestions()
        return found[0][0] if found else 'leave'

    @property
    def says(self):
        """Why: what the tree said for that action."""
        found = self.suggestions()
        return found[0][2] if found else ''

    def to_json(self):
        i = self.issue
        return {'issue': i.id, 'snapshot': i.snapshot, 'subject': i.subject, 'status': i.status,
                'priority': i.priority, 'assigned': i.assigned, 'updated': i.updated,
                'action': self.action, 'says': self.says, 'where': self.where,
                'suggestions': [{'action': a, 'question': c, 'says': s}
                                for a, c, s in self.suggestions()],
                'tree': {check or 'root': f.to_json() for check, f in self.findings.items()}}


def details(r, tracker):
    """What one result says, as lines: the issue, what to do about it, and each
    question's answer, with the steps of the tree and the lines each read, and where
    its snapshot is."""
    i = r.issue
    lines = [f'{snapshot.label(i.id)} {i.subject}', f'{tracker.link(i.id)}',
             f'{i.status}, {i.priority}, assigned to {i.assigned or "nobody"}; '
             f'updated {i.updated}', '', 'What it needs:']
    lines += [f'  {TITLES[action]}: {says}' for action, _, says in r.suggestions()]
    for check, finding in r.findings.items():
        lines += ['', f'{QUESTIONS.get(check, check)}:']
        lines += [f'  {line}' for line in finding.lines()]
    lines += ['', f'Snapshot: {r.where}']
    return lines


def order(results):
    """results in the order the list shows them: by action, most pressing first, then
    by priority (as the profile in use ranks them), then the issue most recently
    updated."""
    return sorted(results, key=lambda r: (
        RANK[r.action], profile.current.rank(r.issue.priority),
        tuple(-ord(c) for c in r.issue.updated)))


def shard(text):
    """(k, n) of the shard text names as K/N (2/4: the second of four), for a scrub its
    people split among them by issue number; ValueError if it names none."""
    m = re.fullmatch(r'\s*(\d+)\s*(?:/|of)\s*(\d+)\s*', str(text))
    if not m or not 1 <= int(m.group(1)) <= int(m.group(2)):
        raise ValueError(f'{text} is no shard: K/N, as 2/4 for the second of four')
    return int(m.group(1)), int(m.group(2))


def in_shard(issue, part):
    """True if issue (its id: a number, or a key, as a Jira's PROJ-123) is in the shard
    part (k, n): the issues whose number leaves k - 1 when divided by n. Every issue is,
    if part is None. As the number alone decides, those who split a scrub need not have
    read the list at the same time."""
    if not part:
        return True
    k, n = part
    number = re.search(r'(\d+)$', str(issue))
    return int(number.group(1)) % n == k - 1 if number else k == 1


def _by_number(issue):
    number = re.search(r'(\d+)$', str(issue))
    return (int(number.group(1)) if number else -1, str(issue))


def split(results, part, equal=False):
    """The results in the shard part (k, n), or all of them if part is None. With
    equal, the kth of n parts of the same size, give or take one: the issues dealt out in
    turn, in the order of their numbers, as everyone who reviews the same shared scrub
    has the same list; else those in_shard says, which needs no list in common."""
    if not part:
        return list(results)
    if not equal:
        return [r for r in results if in_shard(r.issue.id, part)]
    k, n = part
    ids = sorted({r.issue.id for r in results}, key=_by_number)
    mine = {issue for at, issue in enumerate(ids) if at % n == k - 1}
    return [r for r in results if r.issue.id in mine]


def groups(results):
    """[(action, [Result])], in the order the list shows them."""
    out = []
    for r in order(results):
        if not out or out[-1][0] != r.action:
            out.append((r.action, []))
        out[-1][1].append(r)
    return out


def explain(where):
    """The Result for the snapshot at where."""
    issue, files = snapshot.read(where)
    return Result(issue, core.explain(issue, files), where)


def scrub(tracker, github, query, cache, names=None, limit=None, progress=None, since=None,
          seen=None, held=None, reuse=True, lookups=None, today=None, about=None):
    """Snapshot each issue that query lists, in cache, and explain it: [Result].
    since is when the list was last scrubbed (by default, as last_scrub finds from
    the issues), seen {issue: [(when, job, by)]} where qa_triage saw each in
    teuthology (see sightings), held {tag: [issue]} the issues the tracker says
    have each tag bug_scrub keeps (see tags.held), and about {name: value} what the
    list says of each of its issues (as a site's list says the release it is of), for
    the snapshots; lookups (see
    lookups.Lookups), if given, looks up the QA batches of the PRs, who their authors
    are on the tracker, and the code that the issues from teuthology that nobody owns
    name. With reuse, an issue not updated lately whose last snapshot is of it as it
    is now, less than REUSE_DAYS old and taken as of the same last scrub, is not read
    again (see reusable).
    progress(done, of), if given, is told as the issues and then their PRs are read."""
    listed = list(tracker.issues(query))[:limit]
    names = names or tracker.names()
    holding = {}
    for tag, issues in (held or {}).items():
        for n in issues:
            holding.setdefault(n, []).append(tag)
    reporters = reporters_of(tracker, listed)
    steps = [0]

    def told():
        steps[0] += 1
        if progress:
            progress(steps[0], 2 * len(listed))

    def first(item):
        """(the snapshot kept, or None, the issue read again, or None, what else the
        scrub knows of it)."""
        n = item['id']
        extra = {}
        if held is not None:
            extra['tags'] = sorted(holding.get(n, []))
        if n in reporters:
            extra['reporter'] = reporters[n]
        if about:
            extra['about'] = dict(about)
        if lookups and needs_owner(item):
            found = lookups.code(item)
            if found:
                extra['code'] = found
        sighted = None if seen is None else [list(s) for s in seen.get(n, [])]
        kept = reusable(cache, item, sighted, extra) if reuse else None
        return kept, None if kept else tracker.issue(n), sighted, extra

    def then(item, read):
        kept, issue, sighted, extra = read
        # A snapshot taken as of another last scrub says what was seen or filed since
        # another day: the issue is read again (issue is None) as of this one.
        if kept and since_of(kept) == since:
            return snapshot.read(kept)
        return snapshot.take(tracker, github, item['id'], cache, names, since, sighted, extra,
                             issue=issue, lookups=lookups)
    with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
        futures = [pool.submit(first, item) for item in listed]
        for _ in concurrent.futures.as_completed(futures):
            told()
        read = [f.result() for f in futures]
        if since is None:
            day, _ = last_scrub([issue or update_raw(kept) for kept, issue, _, _ in read],
                                today or datetime.date.today())
            since = f'{day}T00:00:00Z' if day else None
        futures = [pool.submit(then, item, r) for item, r in zip(listed, read)]
        for _ in concurrent.futures.as_completed(futures):
            told()
        taken = [f.result() for f in futures]
    return [Result(issue, core.explain(issue, files), files.root) for issue, files in taken]


def update_raw(where):
    """What the tracker said of the issue whose snapshot is at where."""
    with open(os.path.join(where, 'raw', 'issue.json')) as f:
        return json.load(f)


def needs_owner(issue):
    """True if issue, as the tracker lists it, came from teuthology, nobody owns it, it
    is New or Triaged (see profile.Profile.unowned) with no PR named, and it was updated
    lately: the scrub gives such an issue to a developer who knows the code it names."""
    updated = issue.get('updated_on', '')
    return (not issue.get('assigned_to') and
            (issue.get('status') or {}).get('name') in profile.current.unowned() and
            not snapshot.pr_numbers(issue) and not _ago(updated, facts.RECENT_DAYS) and
            code.from_teuthology(issue))


# How many of the issues the scrub's people must have changed or commented on in a day
# for the day to be taken as a scrub's.
SCRUB_AT_LEAST = 5


def last_scrub(issues, before, people=None):
    """(day, why) of the last bug scrub before day before, from issues (each as the
    tracker gives it, with its history): the last day on which issues were tagged as
    scrubbed (scrubbed-<day>), or the scrub's people (people {user id: name}, by
    default the profile's, or answers.PEOPLE) changed or commented on SCRUB_AT_LEAST of
    them, whichever is later; (None, why not) if there is neither."""
    if people is None:
        people = answers.PEOPLE if profile.current.people is None else profile.current.people
    before = before.isoformat() if hasattr(before, 'isoformat') else str(before)[:10]
    touched = collections.defaultdict(set)
    who = collections.defaultdict(collections.Counter)
    tagged = collections.defaultdict(set)
    for issue in issues:
        for j in issue.get('journals', []):
            day = (j.get('created_on') or '')[:10]
            if not day or day >= before:
                continue
            for d in j.get('details', []):
                if d.get('name') == 'tag_list':
                    for t in re.findall(r'scrubbed-(\d{4}-\d\d-\d\d)', d.get('new_value') or ''):
                        if t < before:
                            tagged[t].add(issue['id'])
            user = (j.get('user') or {}).get('id')
            if user in people:
                touched[day].add(issue['id'])
                who[day][people[user]] += 1
    days = [d for d, found in touched.items() if len(found) >= SCRUB_AT_LEAST]
    by_people = max(days, default=None)
    by_tags = max(tagged, default=None)
    if by_tags and (not by_people or by_tags >= by_people):
        return by_tags, (f'{len(tagged[by_tags])} issue{"" if len(tagged[by_tags]) == 1 else "s"}'
                         f' were tagged scrubbed-{by_tags}')
    if by_people:
        names = ', '.join(name for name, _ in who[by_people].most_common())
        return by_people, (f'{names} changed or commented on {len(touched[by_people])} of these '
                           'issues that day')
    return None, (f'no day before {before} on which the scrub\'s people changed '
                  f'{SCRUB_AT_LEAST} of these issues, and none tagged as scrubbed')


def last_scrub_of(results, before):
    """last_scrub of the issues of results, as their snapshots have them."""
    return last_scrub([update_raw(r.where) for r in results
                       if r.where and os.path.exists(os.path.join(r.where, 'raw', 'issue.json'))],
                      before)


# How old a snapshot of an issue not updated lately can be, and still be used again.
REUSE_DAYS = 7


def _ago(when, days):
    return (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)) \
        .strftime('%Y-%m-%dT%H:%M:%SZ') > (when or '')


def since_of(where):
    """When the list was last scrubbed, as the snapshot in where was taken (its
    'since'), or None."""
    try:
        with open(os.path.join(where, 'raw', 'context.json')) as f:
            return json.load(f).get('since')
    except (OSError, ValueError, AttributeError):
        return None


def reusable(cache, item, seen, extra):
    """The directory of the last snapshot of the issue the list's item is, if it can be
    used again rather than the issue read again: the issue was not updated in the last
    facts.RECENT_DAYS, the snapshot is of it as it is now (updated when it was), less
    than REUSE_DAYS old, and of the same sightings and tags; else None. A recent issue
    is always read again, as its PRs and the scrub's last date matter to it. Whether
    it was taken as of the same last scrub is for the scrub to say, once it knows
    that day (see since_of)."""
    updated = item.get('updated_on', '')
    if not _ago(updated, facts.RECENT_DAYS):
        return None
    directory = os.path.join(cache, str(item['id']))
    prefix = re.sub(r'\D', '', updated)[:14]
    try:
        names = sorted((d for d in os.listdir(directory) if d.startswith(prefix + '-')),
                       reverse=True)
    except OSError:
        return None
    for name in names:
        where = os.path.join(directory, name)
        try:
            with open(os.path.join(where, 'raw', 'context.json')) as f:
                context = json.load(f)
            taken = snapshot.read(where)[1].search(snapshot.MAIN, re.compile(r'^snapshot: '),
                                                   max_hits=1)
        except (OSError, ValueError):
            continue
        if not taken or _ago(taken[0].text.partition(': ')[2], REUSE_DAYS):
            continue
        if seen is not None and context.get('seen') != seen:
            continue
        if any(context.get(k) != v for k, v in extra.items()):
            continue
        return where
    return None


def reporters_of(tracker, listed):
    """{issue: {'name': its reporter, 'issues': how many they have reported}} of the
    issues of listed that are New and were made in the last facts.RECENT_DAYS: the
    tracker is asked once for each reporter."""
    counts, out = {}, {}
    for item in listed:
        author = item.get('author') or {}
        if (item.get('status') or {}).get('name') != profile.current.status('new') or \
                not author.get('id') or \
                _ago(item.get('created_on', ''), facts.RECENT_DAYS):
            continue
        if author['id'] not in counts:
            try:
                counts[author['id']] = tracker.count(
                    f'issues.json?author_id={author["id"]}&status_id=*')
            except Exception:  # noqa: BLE001 - not known, and not said
                counts[author['id']] = None
        if counts[author['id']] is not None:
            out[item['id']] = {'name': author.get('name', ''), 'issues': counts[author['id']]}
    return out


def verify(library):
    """[(node file, example, the path it should take, what is wrong)] for each example
    of the node files loaded that does not take its path conclusively, citing a line
    at each step, from its snapshot in the library's snapshots/: empty if all do. An
    example's path begins with the question it answers, as "fields/no-backport"."""
    wrong = []
    for name, loaded in sorted(learned.FILES.items()):
        for example, want in sorted(loaded.examples.items()):
            where = os.path.join(library, 'snapshots', example)
            if not os.path.exists(os.path.join(where, snapshot.MAIN)):
                wrong.append((name, example, want, 'the library has no snapshot of it'))
                continue
            check = want.split('/')[0] if want.split('/')[0] in core.CHECKS else ''
            finding = explain(where).findings.get(check)
            if finding is None:
                wrong.append((name, example, want, f'no node asks "{check}"'))
            elif finding.where != want or not finding.conclusive:
                wrong.append((name, example, want, f'it takes "{finding.where}"' +
                              ('' if finding.conclusive else ', inconclusive')))
            elif finding.uncited():
                wrong.append((name, example, want, 'a step that decided it cites no line'))
    return wrong


def again(directory):
    """The results saved in directory, explained again from their snapshots, with the
    tree as it is now: nothing is read from the tracker or GitHub."""
    with open(os.path.join(directory, 'results.json')) as f:
        return [explain(r['where']) for r in json.load(f)['results']]


def last(directory):
    """When the list whose results are kept in directory was last scrubbed, or None."""
    try:
        with open(os.path.join(directory, 'results.json')) as f:
            return json.load(f).get('scrubbed')
    except (OSError, ValueError, AttributeError):
        return None


def held(directory):
    """{tag: [issue]} the tracker said had each tag bug_scrub keeps, when the list whose
    results are kept in directory was last scrubbed; {} if it was not asked."""
    try:
        with open(os.path.join(directory, 'results.json')) as f:
            return json.load(f).get('held') or {}
    except (OSError, ValueError, AttributeError):
        return {}


def save(results, directory, scrubbed=None, held=None, last=None):
    """Write results.json in directory, saying when the list was scrubbed (scrubbed,
    or now), what the tracker said was tagged then (held), and when the bug scrub
    before it was, and why that day (last: {'day', 'why'}), and return its path."""
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, 'results.json')
    scrubbed = scrubbed or datetime.datetime.now(datetime.timezone.utc).strftime(
        '%Y-%m-%dT%H:%M:%SZ')
    with open(path + '.new', 'w') as f:
        json.dump({'scrubbed': scrubbed, 'held': held or {}, 'last_scrub': last or {},
                   'results': [r.to_json() for r in order(results)]}, f, indent=1)
    os.replace(path + '.new', path)
    return path


def last_scrub_kept(directory):
    """{'day', 'why'} of the bug scrub before the last scrub of the list whose results
    are kept in directory; {} if it was not found."""
    try:
        with open(os.path.join(directory, 'results.json')) as f:
            return json.load(f).get('last_scrub') or {}
    except (OSError, ValueError, AttributeError):
        return {}
