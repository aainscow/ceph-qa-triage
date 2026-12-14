"""What bug_scrub's nodes share: reading a snapshot's fields, its history and its PRs,
and counting days, as Hits a node can cite.

A node may import only re and the tree's modules (see core), and runs without
datetime, so the dates are read here. Days are counted to when the snapshot was
taken, never to now, so that a snapshot gets the same answer whenever it is walked.
"""

import datetime
import re

from triage_core import places

from .. import signature
from ..snapshot import MAIN, NUMBER
from .core import CHECKS

HISTORY = 'history.txt'
# A history line: "<when> <who>: <what>".
_SAID = re.compile(r'^(\S+) (.*?): (.*)$')
# What says data was corrupted or lost, in an issue's subject or description.
CORRUPTION = re.compile(
    r'(?i)\b(?:(?:data|silent|object|bit)[ -]?(?:corruption|loss)|silently corrupt\w*|'
    r'corrupt(?:ed|s|ion of)? (?:the )?(?:data|objects?|omap|xattrs?|snapshots?|pgs?|onodes?|'
    r'blobs?|rbd images?|files?)|lost (?:data|objects?|writes?)|data (?:is|was|were|got) '
    r'(?:lost|corrupted)|returns? (?:wrong|stale|corrupt(?:ed)?) data)\b')
# What before such words says the opposite: "no data loss", "without data corruption".
NEGATED = re.compile(r"(?i)\b(?:no|not|without|never|isn't|wasn't|nor|avoid\w*|prevent\w*)\b"
                     r"[^.;:]{0,30}$")


def value(hit):
    """What a "name: value" line says, without its name; '' for no line."""
    return hit.text.partition(': ')[2].strip() if hit else ''


def quoted(hit):
    """The part of hit's line that its regex found, or the line."""
    return hit.text[hit.match[0]:hit.match[1]] if hit and hit.match else (hit.text if hit else '')


def field(ctx, name, rel=MAIN):
    """The line of rel that gives the field name, as "name: value", or None."""
    found = ctx.search(rel, rf'^{re.escape(name)}: ', f'{name}: ', max_hits=1)
    return found[0] if found else None


# The tag the scrub's people give an issue that is easy to fix and can wait: its
# priority is as they chose it, and the scrub suggests no higher one.
LOW_HANGING = 'low-hanging-fruit'


def low_hanging(ctx):
    """The Tags line, if it tags the issue low-hanging-fruit; else None."""
    hit = field(ctx, 'Tags')
    tags = {t.strip().lower() for t in re.split(r'[,\s]+', value(hit)) if t.strip()}
    return hit if LOW_HANGING in tags else None


def branch(status):
    """The branch the root takes for an issue of status: "Fix Under Review" is
    "fix-under-review"; a status named as one of the questions the tree asks besides
    is "status-" and its name, as "status-duplicate", for its branch is the question's."""
    slug = re.sub(r'[^a-z0-9]+', '-', status.lower()).strip('-') or 'none'
    return f'status-{slug}' if slug in CHECKS else slug


def when(text):
    """The time an ISO date such as 2026-11-18T20:38:48Z says, or None."""
    m = re.match(r'(\d{4}-\d\d-\d\d)(?:[T ](\d\d:\d\d:\d\d))?', text or '')
    if not m:
        return None
    return datetime.datetime.fromisoformat(f'{m.group(1)}T{m.group(2) or "00:00:00"}')


def days(ctx, text):
    """Whole days from the date text says to when the snapshot was taken, or None."""
    start, end = when(text), when(value(ctx.first('snapshot')))
    return (end - start).days if start and end else None


def prs(ctx):
    """The numbers of the PRs the issue's Pull request ID field names."""
    return [int(n) for n in NUMBER.findall(value(ctx.first('prs')))]


def pr(ctx, number):
    """{field: Hit} of what the snapshot says of PR number ("state", "merged",
    "updated"...); {} if it has nothing of it."""
    hits = ctx.search(f'pr/{number}/pr.txt', r'^[a-z][a-z ]*: ', max_hits=40)
    return {h.text.partition(': ')[0]: h for h in hits}


def linked(ctx):
    """The numbers of the PRs the snapshot read because the issue's comments or
    description link to them, though its Pull request ID field does not name them,
    the last linked first."""
    # "named: no, linked in journal/0012.md": the later the comment, the later its file.
    found = [(hit.text.replace('description.md', ''), int(hit.file.split('/')[1]))
             for hit in ctx.search('pr/*/pr.txt', r'^named: no, linked in ', max_hits=20)]
    return [n for _, n in sorted(found, reverse=True)]


def fixes(ctx, number):
    """The line of PR number's description that links to the issue, or None."""
    issue = value(ctx.first('issue'))
    found = ctx.search(f'pr/{number}/body.md', rf'tracker\.ceph\.com/issues/{issue}\b',
                       f'/issues/{issue}', max_hits=1)
    return found[0] if found else None


def person(ctx, number):
    """The line of PR number's that says who its author is on the tracker, if the
    snapshot looked them up and found them; else None."""
    hit = pr(ctx, number).get('author on the tracker')
    return hit if hit and value(hit) and value(hit) != 'nobody of the project' else None


def the_pr(ctx, numbers):
    """The PR of numbers the issue's state rests on: the open one last updated, or else
    the one merged last, or else the last; None for none, or one the snapshot could not
    read."""
    states = {n: pr(ctx, n) for n in numbers}
    read = [n for n in numbers if states[n]]
    for state, when in (('open', 'updated'), ('merged', 'merged')):
        found = [n for n in read if value(states[n].get('state')) == state]
        if found:
            return max(found, key=lambda n: value(states[n].get(when)))
    return read[-1] if read else None


def pr_error(ctx, number):
    """Why the snapshot has nothing of PR number, as a line, or None."""
    found = ctx.search(f'pr/{number}/error.txt', r'.', max_hits=1)
    return found[0] if found else None


def corruption(ctx):
    """The first line of the issue's subject or description that says data was
    corrupted or lost, and not that it was not; or None."""
    subject = ctx.first('subject')
    candidates = [subject] if subject else []
    candidates += ctx.search('description.md', CORRUPTION.pattern, max_hits=20)
    for hit in candidates:
        for m in CORRUPTION.finditer(hit.text):
            if not NEGATED.search(hit.text[:m.start()]):
                return type(hit)(hit.file, hit.line, hit.text, m.span())
    return None


def said(ctx, regex):
    """The lines of the history whose what (after "<when> <who>: ") regex finds, oldest
    first, each with what it found as its match."""
    out = []
    for hit in ctx.search(HISTORY, r'^\S+ ', max_hits=100000):
        m = _SAID.match(hit.text)
        found = re.search(regex, m.group(3)) if m else None
        if found:
            span = (m.start(3) + found.start(), m.start(3) + found.end())
            out.append(type(hit)(hit.file, hit.line, hit.text, span))
    return out


def date(hit):
    """When a history line says it happened."""
    m = _SAID.match(hit.text) if hit else None
    return m.group(1) if m else ''


def who(hit):
    """Who a history line says did it."""
    m = _SAID.match(hit.text) if hit else None
    return m.group(2) if m else ''


def comments_after(ctx, hit, by_others=True):
    """The comments of the history after hit's line, by others than who it says did
    it, unless by_others is false."""
    return [h for h in said(ctx, r'^commented: ') if h.line > hit.line and
            (not by_others or who(h) != who(hit))]


# How long before the snapshot the last scrub is taken to be, when the snapshot does
# not say: a week, as the RADOS scrub meets.
SCRUBBED_EVERY = 7


def teuthology():
    """A regex (source) for a link to a QA run, or one of its jobs, on the page of the runs
    or the archive of the site (the DB's runs), or /a, with the run's name as the group."""
    where = '|'.join(re.escape(places.bare(url)) for url in
                     (places.pulpito(), places.archive())) + '|/a'
    return rf'(?:{where})/([\w.+-]+-\d{{4}}-\d\d-\d\d_\d\d:\d\d:\d\d-[\w.+-]+)'


def pr_link():
    """A regex (source) for a pull request of the site's repository, as a link."""
    return places.pull_link().pattern


def __getattr__(name):
    """TEUTHOLOGY and PR_LINK, which nodes import, as the DB in use says them when they
    are imported (see teuthology and pr_link)."""
    if name == 'TEUTHOLOGY':
        return teuthology()
    if name == 'PR_LINK':
        return pr_link()
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


CLOSED = ('Resolved', 'Closed', 'Rejected', 'Duplicate', "Won't Fix", "Can't reproduce")


def since(ctx):
    """(when the issue was last scrubbed, as an ISO date, the line that says so or
    None): the day its scrubbed- tag says, if it has one, as a scrub tags the issues a
    person looked at; or else the snapshot's "last scrub", when its list was; or else
    SCRUBBED_EVERY days before the snapshot was taken."""
    # Its Tags, or the "Tags (freeform)" field the scrub tagged in before.
    tagged = ctx.search(MAIN, r'^Tags(?: \(freeform\))?: .*\bscrubbed-\d{4}-\d\d-\d\d\b',
                        'scrubbed-', max_hits=2)
    if tagged:
        tagged.sort(key=lambda h: re.search(r'scrubbed-(\d{4}-\d\d-\d\d)', h.text).group(1))
        tagged = tagged[-1:]
        day = re.search(r'scrubbed-(\d{4}-\d\d-\d\d)', tagged[0].text).group(1)
        return f'{day}T00:00:00Z', tagged[0]
    hit = ctx.first('last scrub')
    if hit:
        return value(hit), hit
    taken = when(value(ctx.first('snapshot')))
    if not taken:
        return '', None
    return (taken - datetime.timedelta(days=SCRUBBED_EVERY)).strftime('%Y-%m-%dT%H:%M:%SZ'), None


def seen_since(ctx, start):
    """The lines of seen/qa_triage.txt of jobs of runs scheduled at start or later."""
    return [h for h in ctx.search('seen/qa_triage.txt', r'^\S+ ', max_hits=10000)
            if h.text.split(' ', 1)[0] >= start]


def entry_date(ctx, rel):
    """When the history entry in journal file rel was written."""
    head = ctx.search(rel, r'^# ', '# ', max_hits=1)
    return head[0].text.rpartition(', ')[2] if head else ''


def links_since(ctx, regex, start):
    """The lines of comments written at start or later that regex finds."""
    return [h for h in ctx.search('journal/*.md', regex, max_hits=50)
            if entry_date(ctx, h.file) >= start]


def runs(hits):
    """The names of the QA runs that hits, lines of seen/qa_triage.txt or links to
    teuthology, name."""
    found = set()
    for hit in hits:
        found.update(re.findall(teuthology(), hit.text))
        m = re.match(r'\S+ (\S+)/\d+: ', hit.text)
        if m:
            found.add(m.group(1))
    return found


def telling(what):
    """True if a signature, as an assert's expression, says enough to tell one failure
    from another alone: "!empty()" does not."""
    return signature.telling(what)


def search_found(ctx):
    """[(issue number, its status, the line of the search that found it, the line of
    its excerpt or None)] of what the search for the issue's signature found, but for
    issues it is already related to."""
    related = {int(n) for n in re.findall(r'\d+', ' '.join(
        h.text for h in ctx.search(MAIN, r'^relation: ', 'relation: ', max_hits=200)))}
    excerpts = {h.text.split(': ', 2)[1]: h
                for h in ctx.search('related/search.txt', r'^excerpt: ', max_hits=200)}
    out = []
    for hit in ctx.search('related/search.txt', r'^found: ', max_hits=200):
        m = re.match(r'found: (\d+): \S+ #\d+ \(([^)]*)\)', hit.text)
        if m and int(m.group(1)) not in related:
            out.append((int(m.group(1)), m.group(2), hit, excerpts.get(m.group(1))))
    return out


def signatures(ctx):
    """[(kind, what, its line)] of the signatures the search was made for, the most
    telling first."""
    out = []
    for hit in ctx.search('related/search.txt', r'^signature: ', max_hits=50):
        kind, _, what = hit.text[len('signature: '):].partition(': ')
        out.append((kind, what, hit))
    return out


def owner(ctx):
    """(who should see to the issue, why them, the line that says so): who it is
    assigned to; or the author of the PR it names; or who last worked on it, other
    than who reported it; or who reported it."""
    assigned = ctx.first('assigned')
    if value(assigned) not in ('', 'nobody'):
        return value(assigned), 'it is assigned to them', assigned
    for number in prs(ctx):
        found = person(ctx, number)
        if found:
            return value(found), f'they wrote PR {number}', found
        author = pr(ctx, number).get('author')
        if value(author):
            return f'{value(author)} (on GitHub)', f'they wrote PR {number}', author
    reporter = value(field(ctx, 'author'))
    worked = [h for h in said(ctx, r'^(?:status|assigned to|commented|Pull request ID): ')
              if who(h) and who(h) != reporter]
    if worked:
        return who(worked[-1]), f'they last worked on it, on {date(worked[-1])[:10]}', worked[-1]
    return reporter or 'its reporter', 'they reported it', field(ctx, 'author')
