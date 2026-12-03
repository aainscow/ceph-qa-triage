"""Who is working on the code now, to spread new issues among: the authors of the PRs
merged into ceph in the last WINDOW_DAYS with the core label (RADOS's), each with the
areas their PRs were in, as the part of each title before its colon says ("osd",
"mon", "erasure-code"), their tracker user, matched by name among the project's
members, and how many of the project's open issues are assigned to them.

An issue that needs an owner is given one of the developers whose PRs were in its
area: the one the same scrub gave the fewest issues so far, then the one with the
fewest open issues assigned (see spread). So the issues are spread among those who
know the code, in turn, not all given to one person. It is a suggestion, like any
other, for a person to change before it is sent.

What is read is kept in the cache for a week (developers.json): it takes a few dozen
requests of GitHub and the tracker.
"""

import collections
import datetime
import json
import os
import re
import urllib.parse
from dataclasses import asdict, dataclass, field

from . import answers

WINDOW_DAYS = 90
LABEL = 'core'
KEEP_DAYS = 7
# The area each of the tracker's categories, and words of a subject, is in, as PR
# titles name the code.
CATEGORY_AREAS = {
    'EC Pools': 'erasure-code', 'Monitor': 'mon', 'Peering': 'osd',
    'Backfill/Recovery': 'osd', 'Scrub/Repair': 'scrub', 'Snapshots': 'osd',
    'Stretch Clusters': 'mon', 'Tests': 'qa', 'Performance/Resource Usage': 'osd',
    'PG Split': 'osd', 'Security': 'auth', 'Tiering': 'osd', 'deduplication': 'osd',
    'Correctness/Safety': 'osd', 'Introspection/Control': 'mon',
    'Administration/Usability': 'mon', 'Dev Interfaces': 'librados', 'Code Hygiene': 'common',
    'Documentation': 'doc'}
WORD_AREAS = {'ec': 'erasure-code', 'erasure': 'erasure-code', 'fastec': 'erasure-code',
              'scrubber': 'scrub', 'cephx': 'auth', 'monitor': 'mon', 'monclient': 'mon',
              'peeringstate': 'osd', 'primarylogpg': 'osd', 'objecter': 'osdc',
              'balancer': 'mgr', 'messenger': 'msg', 'msgr': 'msg', 'msgr2': 'msg',
              # "rados/thrash-erasure-code: ..." names a suite of tests.
              'rados': 'qa', 'teuthology': 'qa', 'thrash': 'qa', 'thrasher': 'qa'}


@dataclass
class Developer:
    login: str
    name: str = ''
    tracker_id: int = None
    merged: int = 0
    # {area: how many of their merged PRs were in it}
    areas: dict = field(default_factory=dict)
    # How many open issues of the project are assigned to them.
    load: int = 0


def areas_of_title(title):
    """The areas of the code a PR's title says it is in: the parts of what is before its
    colon, as "osd" and "scrub" of "osd/scrubber: ..."."""
    m = re.match(r'\s*([\w./,+ -]{2,60}?):\s', title or '')
    if not m:
        return []
    out = []
    for part in re.split(r'[/, ]+', m.group(1).lower()):
        part = WORD_AREAS.get(part, part)
        if part and part not in out:
            out.append(part)
    return out


def areas_of_issue(subject, area=''):
    """The areas of the code an issue is in: its category's (or component's), the part of
    its subject before a colon, and what its subject's words name."""
    out = []
    if area in CATEGORY_AREAS:
        out.append(CATEGORY_AREAS[area])
    out += areas_of_title(subject)
    for word in re.findall(r'[a-z0-9]+', (subject or '').lower()):
        if word in WORD_AREAS:
            out.append(WORD_AREAS[word])
        elif word in ('osd', 'mon', 'mgr', 'crush', 'bluestore', 'scrub', 'auth', 'librados'):
            out.append(word)
    return list(dict.fromkeys(a for a in out if a))


def merged(github, since, label=LABEL):
    """[(author's login, title)] of the PRs of github's repository labelled label merged
    since, a day."""
    # Into main: a backport's title names its release, not the code.
    q = f'repo:{github.repo} is:pr is:merged base:main label:{label} merged:>={since}'
    out = []
    for page in range(1, 11):
        found = github.get('search/issues?' + urllib.parse.urlencode(
            {'q': q, 'per_page': 100, 'page': page}))
        items = found.get('items', [])
        out += [((i.get('user') or {}).get('login', ''), i.get('title', '')) for i in items]
        if len(items) < 100:
            break
    return out


def read(tracker, github, project, today=None):
    """[Developer] of project's active developers, as GitHub and the tracker say now."""
    today = today or datetime.date.today()
    since = (today - datetime.timedelta(days=WINDOW_DAYS)).isoformat()
    devs = {}
    for login, title in merged(github, since):
        if not login or login.endswith('[bot]'):
            continue
        d = devs.setdefault(login, Developer(login))
        d.merged += 1
        for a in areas_of_title(title):
            d.areas[a] = d.areas.get(a, 0) + 1
    members, offset = {}, 0
    while True:
        page = tracker.get(f'projects/{project}/memberships.json', limit=100, offset=offset)
        for m in page.get('memberships', []):
            if m.get('user'):
                members[answers.plain(m['user'].get('name', ''))] = (m['user']['id'],
                                                                     m['user'].get('name', ''))
        offset += len(page.get('memberships', []))
        if not page.get('memberships') or offset >= page.get('total_count', 0):
            break
    out = []
    for d in devs.values():
        try:
            d.name = github.get(f'users/{d.login}').get('name') or ''
        except Exception:  # noqa: BLE001 - not matched, then
            continue
        found = members.get(answers.plain(d.name))
        if not found:
            continue
        d.tracker_id, d.name = found
        d.load = tracker.count(f'projects/{project}/issues.json?assigned_to_id={d.tracker_id}'
                               '&status_id=o')
        out.append(d)
    return sorted(out, key=lambda d: (-d.merged, d.name))


def cached(path, fetch, today=None):
    """[Developer] kept at path if read in the last KEEP_DAYS, else fetch() kept there;
    [] if neither can be had."""
    today = today or datetime.date.today()
    try:
        with open(path) as f:
            kept = json.load(f)
        if (today - datetime.date.fromisoformat(kept['read'])).days < KEEP_DAYS:
            return [Developer(**d) for d in kept['developers']]
    except (OSError, ValueError, KeyError, TypeError):
        kept = None
    try:
        devs = fetch()
    except Exception:  # noqa: BLE001 - those kept before, if any
        return [Developer(**d) for d in kept['developers']] if kept else []
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + '.new', 'w') as f:
        json.dump({'read': today.isoformat(), 'developers': [asdict(d) for d in devs]}, f,
                  indent=1)
    os.replace(path + '.new', path)
    return devs


# A developer is in an issue's area if their PRs there are at least this share of the
# most any developer's are; an issue in no one's area goes to one of those with at least
# ACTIVE_AT_LEAST merged PRs.
FIT_SHARE = 0.2
ACTIVE_AT_LEAST = 3


def spread(needing, developers):
    """{issue: (developer's name, why)} for needing, [(issue, its areas)] or [(issue, its
    areas, {developer's name: their commits to the code it names})], in the order they
    are to be given. Each goes to one of the developers who know its code: who wrote
    most of the code it names, if it says, or else whose merged PRs were in its areas
    (theirs at least FIT_SHARE of the most anyone's; if none, those with
    ACTIVE_AT_LEAST merged PRs): the one given the fewest issues here so far, then the
    one with the fewest open issues assigned, then the one who knows it best. So the
    issues are spread, in turn, among those who know the code."""
    given = collections.Counter()
    out = {}
    for issue, areas, *wrote in needing:
        wrote = wrote[0] if wrote and wrote[0] else None
        if wrote:
            fits = {d.name: wrote.get(d.name, 0) for d in developers}
        else:
            fits = {d.name: sum(d.areas.get(a, 0) for a in areas) for d in developers}
        most = max(fits.values(), default=0)
        candidates = [d for d in developers if most and fits[d.name] >= FIT_SHARE * most] or \
            [d for d in developers if d.merged >= ACTIVE_AT_LEAST]
        if not candidates:
            continue
        d = min(candidates, key=lambda d: (given[d.name], d.load, -fits[d.name], -d.merged))
        fit = fits[d.name]
        given[d.name] += 1
        more = f', {given[d.name] - 1} more given here' if given[d.name] > 1 else ''
        if wrote:
            out[issue] = (d.name, f'{fit} of their commits are to the code it names, as "who '
                                  f'could own it" says; {d.load} open issues assigned{more}')
            continue
        where = ', '.join(a for a in areas if d.areas.get(a)) or 'RADOS'
        out[issue] = (d.name, f'{d.merged} core PRs merged in {WINDOW_DAYS} days'
                      f'{f" ({fit} in {where})" if fit else ""}; {d.load} open issues '
                      f'assigned{more}')
    return out
