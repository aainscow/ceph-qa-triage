"""bug_scrub review's full screen: a scrub's issues, for a person to work through, and
act on, as the RADOS bug scrub does (https://pad.ceph.com/p/bug_scrub_brainstorm).

The list starts as the scrub walks it: the issues updated since the last scrub (see
scrub.last_scrub; D changes its day), those that need a person now first, then by
priority, Urgent, High, Normal and Low, the last updated first; and then the other
open issues, grouped by what they need. For each issue chosen, the pane below gives
the scrub's steps: its latest update, where its PR is, the comment to leave, and
whether its status, its PR field and who it is assigned to are right; each with what
it rests on. u sends what is to be sent of it, once the person has seen it whole,
and goes on to the next. s orders the list otherwise: by the tags bug_scrub keeps, by
what they need (a section for each, the most pressing first, as scrub.ACTIONS orders
them, of groups that need it for the same reason, which + opens), by who owns them,
by status, or an issue a row. On a wide screen the issue chosen is on the right, as
the tracker shows it: its fields, its description, its comments, open, and its
history, folded an entry a line.

Above them, + lists the hitters (see hitters): the issues that fail the most QA
batches, whatever their project, so some are not on the list.

What is to be sent of an issue starts as what the tree recommends for it, marked ⇒ on
the right, and the person can change any field of it there: enter on the field (or e,
and the field from a list). What they changed is kept until it is sent.

What a person says is kept with the scrub, in review.json: the issues they agree need
what the tree says (space), and those they say need something else, and what (d):
bug_scrub score and teach learn from those, as from what people did on the tracker.
u sends what is to be sent of an issue, and W tags the issues they agreed with as
scrubbed today; either is sent to the tracker only once they have seen it whole and
said yes, with their key, and kept as sent.

The keys that cost AI are on a line of their own: j asks the judge about the issue or
group chosen, J about every issue the tree could not decide, and l teaches the tree
from an issue the person said needs something else. Nothing asks an agent by itself.
"""

import datetime
import json
import os
import re
from dataclasses import asdict

from triage_core import places, web
from triage_core.screen import Row

from . import (answers, developers, facts, hitters, judge, learn, profile, scrub, settings,
               snapshot, summary, tags, update)
from .scrub import details

ORDERS = (('scrub', 'the scrub: what was updated since the last scrub, by priority, then the '
                    'rest'),
          ('tags', 'by the tags bug_scrub keeps, then the recent issues, then the rest'),
          ('action', 'by what they need, the most pressing first'),
          ('owner', 'by who they are assigned to'),
          ('status', 'by status'),
          ('issue', 'an issue a row, the most pressing first'))
# How each section's heading, and the rows in it, are coloured.
COLOUR = {'escalate': 'urgent', 'flag': 'urgent', 'decide-blocker': 'urgent', 'bump': 'unsure',
          'undecided': 'unsure', 'leave': 'sure'}
# The row that stands for the hitters, and lists them, when open, as rows ('h', issue).
HITTERS = ('hitters',)
# What needs a person now, at the top of the scrub's walk.
NOW = ('escalate', 'flag', 'decide-blocker')
def pull(number):
    """The URL of the pull request number, as the site's repository has them."""
    return places.pull_url(number)


def link_patterns():
    """[(regex, what its group is linked as)] of what in a line is a link: a URL as it is,
    a PR, or an issue of the tracker (pull and issue, which give the address)."""
    return ((re.compile(r'https?://[^\s<>"\')\]]+'), None),
            (re.compile(r'\bPR (\d+)'), pull),
            (re.compile(r'(?<![\w/])pr/(\d+)'), pull),
            (re.compile(r'#(\d{4,6})\b'), places.issue_url),
            (re.compile(r'\b(?:duplicates|duplicated|relates|copied_to|copied_from|blocks|blocked'
                        r'|precedes|follows) (\d{4,6})\b'), places.issue_url))


# An issue's key, as a Jira names its issues: linked to the tracker's page of it, when
# the tracker's issues have keys.
KEY = re.compile(r'\b([A-Z][A-Z0-9_]+-\d+)\b')


def newest_first(issue):
    """A sort key that puts the issue with the highest number first, by its id: a
    number, or a key, whose number is its end."""
    text = str(issue)
    return -len(text), tuple(-ord(c) for c in text)
# A Pull request ID field, which can name several PRs.
PR_FIELD = re.compile(rf'{re.escape(snapshot.PR_FIELD)}: ')


class State:
    """What the person said of a scrub's issues, and what the judge did, kept in
    review.json beside its results."""

    def __init__(self, directory):
        self.path = os.path.join(directory, 'review.json')
        try:
            with open(self.path) as f:
                kept = json.load(f)
        except (OSError, ValueError):
            kept = {}
        self.agreed = {snapshot.issue_id(k): v for k, v in kept.get('agreed', {}).items()}
        self.said = {snapshot.issue_id(k): v for k, v in kept.get('said', {}).items()}
        self.judged = {snapshot.issue_id(k): v for k, v in kept.get('judged', {}).items()}
        self.sent = kept.get('sent', [])
        # The day of the last scrub, as the person gave it, if they did (D), and the
        # scrub of the list they gave it for (when it was scrubbed).
        self.since, self.since_of = kept.get('since', ''), kept.get('since_of')
        # The shard the person chose last (K), [k, n], if they did.
        self.shard = kept.get('shard')
        # The updates the person changed and has not sent yet: {issue: (snapshot, Update)}.
        self.drafts = {}
        for k, v in kept.get('drafts', {}).items():
            try:
                self.drafts[snapshot.issue_id(k)] = (v.get('snapshot'), update.Update(**v['update']))
            except (TypeError, KeyError):
                continue

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        drafts = {issue: {'snapshot': where, 'update': asdict(u)}
                  for issue, (where, u) in self.drafts.items()}
        with open(self.path + '.new', 'w') as f:
            json.dump({'agreed': self.agreed, 'said': self.said, 'judged': self.judged,
                       'sent': self.sent, 'drafts': drafts, 'since': self.since,
                       'since_of': self.since_of, 'shard': self.shard}, f, indent=1)
        os.replace(self.path + '.new', self.path)

    def sent_to(self, issue):
        return [s for s in self.sent if s.get('issue') == issue]

    def tagged(self, issue, day):
        return any(s.get('tag') == day for s in self.sent_to(issue))


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


class Model:
    """What the screen shows of results, a scrub of the list name kept in directory.
    rescrub(since), if given, scrubs the list again, as of since, the day of the last
    scrub the person gave, or, if None, the one it finds; tracker reads the tracker, and
    key, if given, lets the review change it; judge and analyst are the AI agents, or
    None; library and cache are bug_scrub's, for lessons. last ({'day', 'why'}) is when
    the bug scrub before was, as the scrub found it. shard (k, n), if given, is the part
    of the list this person scrubs (see scrub.in_shard): the review shows only its
    issues, and sends only their changes, but the top ten and who is given an issue
    nobody owns are worked out from the whole list, as every person's review works them
    out. settings are the tool's (see settings.py), which S changes; rekey(), if given,
    reads the tracker's key again as they say it now, after S changes a key. shared, if
    given, names the clone the scrub is shared in (see shared.py): its shards are equal,
    as everyone has the same list, and rescrub pulls it again rather than read the
    tracker. K changes the shard, and the one chosen is kept for the next review. hit(),
    if given, gives what is known of the issues that fail the most QA batches (see
    hitters), or None."""

    def __init__(self, results, name, directory, tracker, rescrub=None, key=None, by='',
                 judge=None, analyst=None, library=None, cache=None, root=None, held=None,
                 developers=None, summariser=None, last=None, shard=None, settings=None,
                 rekey=None, shared=None, hit=None):
        self.name, self.directory = name, directory
        self.rekey, self.shared = rekey, shared
        self.state = State(directory)
        self.shard = shard or (tuple(self.state.shard) if self.state.shard else None)
        self.everything = scrub.order(results)
        self.results = self.mine(self.everything)
        self.tracker, self.rescrub, self.key, self.by = tracker, rescrub, key, by
        self.judge, self.analyst, self.library, self.cache = judge, analyst, library, cache
        self.root = root
        self.own_since()
        self.order, self.open = 'scrub', set()
        self.last = last or {}
        # What the tracker said had each tag bug_scrub keeps, when the list was scrubbed.
        self.held = held or {}
        self._facts, self._top = {}, (None, set())
        self._hit = hit
        self.read_hitters()
        # The active developers to give issues nobody owns to, and who was given which.
        self.developers = developers or []
        self._owners = (None, {})
        # The AI agent that summarises issues, and where its summaries are kept.
        self.summariser = summariser
        # The tool's settings (see bug_scrub.settings), which S changes, if given.
        self.settings = settings
        self.summaries = os.path.join(cache, 'summaries') if cache else None
        self._summaries = {}
        # The history entries opened, and closed, by the person: (issue, entry).
        self.opened, self.closed = set(), set()
        self._names, self._users = None, None
        # The projects' categories and versions, and members, as they are read.
        self._projects, self._members = {}, {}

    def read_hitters(self):
        """Take the hitters read last, if they were: what is known of them, and
        [hitters.Hitter] of the first."""
        self.hit = self._hit() if self._hit else None
        self.hitters = hitters.rank(self.hit)[:hitters.TOP] if self.hit else []

    def hitter(self, issue):
        return next((h for h in self.hitters if h.issue == issue), None)

    def hitter_rows(self):
        """The rows of the hitters, above the list: one that stands for them all, and, when
        it is open, one for each."""
        if not self.hitters or self.order not in ('scrub', 'tags'):
            return []
        first = ', '.join(f'{snapshot.label(h.issue)} {h.hits}/{h.of}' for h in self.hitters[:5])
        out = [_row(None, f'Fail the most QA batches: {hitters.heading(self.hit)}', 'urgent'),
               _row(HITTERS, f'    {len(self.hitters)} issues, of any project: {first}' +
                    (', ...' if len(self.hitters) > 5 else ''))]
        for h in self.hitters if HITTERS in self.open else ():
            here = '' if self.result(h.issue) else f'{h.about.get("project") or "?"}: '
            out.append(_row(('h', h.issue), f'      {round(100 * h.rate):>3}% {h.hits}/{h.of}  '
                                            f'{snapshot.label(h.issue):<7} '
                                            f'{h.about.get("status", "")[:16]:<16} {here}'
                                            f'{h.about.get("subject", "")}'[:300]))
        return out

    def hitter_detail(self, key):
        """The lines of what is known of the hitters, or of one."""
        if key == HITTERS:
            return ['+ lists them as rows.', ''] + \
                hitters.report(self.hit, most=len(self.hitters))
        h = self.hitter(key[1])
        return [h.name(), ''] + hitters.lines(h, self.hit) if h else ['Nothing to show.']

    def row_key(self, do):
        """do, the work of a key, as it is for a row of the hitters too: for an issue of
        the list, as on its own row; of one that is not, only what reads it, as it has
        no snapshot here to say more from."""
        of_issue = (self.agree, self.disagree, self.edit_chosen, self.update, self.open_issue,
                    self.open_pr, self.copy, self.summarise_chosen, self.judge_chosen,
                    self.learn)

        def done(ui, key):
            if key == HITTERS and do in of_issue:
                ui.say('+ lists the issues: choose one.')
                return None
            if not key or key[0] != 'h':
                return do(ui, key)
            if self.result(key[1]):
                return do(ui, ('i', key[1]))
            h = self.hitter(key[1])
            if do == self.open_issue:
                return ui.open_url(self.tracker.link(key[1]))
            if do == self.open_pr and h and h.about.get('prs'):
                return ui.open_url(pull(h.about['prs'][-1]))
            if do == self.copy:
                return ui.copy(f'{self.tracker.link(key[1])} {h.name() if h else ""}: '
                               f'{hitters.says(h) if h else ""}')
            if do in of_issue:
                ui.say(f'{snapshot.label(key[1])} is not on this list: o opens it.')
                return None
            return do(ui, key)
        return done

    def mine(self, results):
        """The results of this person's shard: all of them, the same list, if none. A
        shared scrub's shards are equal (see scrub.split)."""
        if not self.shard:
            return results
        return scrub.split(results, self.shard, equal=bool(self.shared))

    def shard_name(self):
        return f'shard {self.shard[0]} of {self.shard[1]}' if self.shard else ''

    def set_shard(self, ui, key):
        """K: this person's part of the list, as K/N, or all of it; nothing is read."""
        now = f'{self.shard[0]}/{self.shard[1]}' if self.shard else ''
        said = ui.ask('Your part of the list, as K/N (2/4: the second of four); empty for '
                      'all of it', now)
        if said is None:
            return
        try:
            self.shard = scrub.shard(said) if said.strip() else None
        except ValueError as e:
            ui.say(str(e))
            return
        self.state.shard = list(self.shard) if self.shard else None
        self.state.save()
        self.results = self.mine(self.everything)
        how = ' (equal parts: everyone has the same shared scrub)' if self.shared and \
            self.shard else ''
        ui.say(f'{self.shard_name().capitalize() or "All of it"}: {len(self.results)} of the '
               f'{len(self.everything)} issues{how}.')

    # What the screen asks of a model.

    def title(self):
        return f'bug_scrub review  {self.name}' + (f'  {self.shard_name()}' if self.shard else '')

    def summary(self):
        walk = self.walk()
        done = sum(1 for r in walk if self.state.sent_to(r.issue.id))
        changes = len(self.tag_plan())
        day = self.since()
        start = (f'The scrub since {day} ({self.since_why()}; D changes it): '
                 if day else f'No last scrub found (D gives its day): the last '
                             f'{facts.RECENT_DAYS} days\' ')
        where = (f'{self.shard_name()}, of {len(self.everything)} in all' if self.shard
                 else 'all')
        return (start + f'{len(walk)} issues updated, {done} sent; {len(self.results)} open in '
                f'{where}' + (f'; {changes} tag change{"" if changes == 1 else "s"} to send (T)'
                          if changes else '') + f'; {dict(ORDERS)[self.order]}.')

    # The scrub's walk.

    def own_since(self):
        """Forget the day the person gave for the last scrub (D) if they gave it for an
        older scrub of the list: this one has a day of its own."""
        if self.state.since and self.state.since_of != scrub.last(self.directory):
            self.state.since = ''

    def since(self):
        """The day of the last scrub, as the person gave it, or as the scrub found it;
        '' if neither."""
        return self.state.since or self.last.get('day') or ''

    def since_why(self):
        if self.state.since:
            return 'as you gave it'
        return self.last.get('why', '')

    def in_walk(self, r):
        """True if r's issue was updated since the last scrub, or, with no last scrub
        known, in the last facts.RECENT_DAYS."""
        day = self.since()
        return (r.issue.updated or '')[:10] >= day if day else self.facts(r).recent

    def walk(self):
        """[Result] of the issues the scrub walks through, in its order: those that need
        a person now, then by priority, the last updated first."""
        rs = [r for r in self.results if self.in_walk(r)]
        return sorted(rs, key=lambda r: (
            self.action_of(r) not in NOW, profile.current.rank(r.issue.priority),
            tuple(-ord(c) for c in r.issue.updated), newest_first(r.issue.id)))

    def scrub_sections(self, ordered):
        """The sections of the scrub's order: an issue a row, those updated since the
        last scrub, the ones that need a person now first, then a section for each
        priority; then the rest, in groups by what they need."""
        walk = self.walk()
        out = []
        now = [r for r in walk if self.action_of(r) in NOW]
        if now:
            out.append((f'Needs a person now ({len(now)})', 'urgent',
                        [(('i', r.issue.id), [r]) for r in now]))
        priorities = profile.current.priorities
        for priority in priorities + ('',):
            rs = [r for r in walk if self.action_of(r) not in NOW and
                  (r.issue.priority == priority if priority else
                   r.issue.priority not in priorities)]
            if rs:
                out.append((f'{priority or "Other priorities"} ({len(rs)})',
                            'urgent' if profile.current.pressing(priority) else 'section',
                            [(('i', r.issue.id), [r]) for r in rs]))
        placed = {r.issue.id for r in walk}
        rest = [r for r in ordered if r.issue.id not in placed]
        groups = {}
        for r in rest:
            groups.setdefault(('g', 'scrub', 'rest', self.action_of(r)), []).append(r)
        if rest:
            out.append((f'Not updated since the last scrub, by what they need ({len(rest)})',
                        'section', list(groups.items())))
        return out

    def facts(self, r):
        """The Facts of r's issue, read once."""
        if r.where not in self._facts:
            self._facts[r.where] = facts.of(r)
        return self._facts[r.where]

    def summary_of(self, r):
        """The AI summary kept of r's issue (see summary.kept), or None."""
        if not self.summaries:
            return None
        if r.where not in self._summaries:
            self._summaries[r.where] = summary.kept(self.summaries, r)
        return self._summaries[r.where]

    def top(self):
        """[issue] of the teuthology top ten of the whole list, by rank, worked out once
        for its results."""
        if self._top[0] is not self.everything:
            self._top = (self.everything, [f.issue for f in tags.hit_list(
                [self.facts(r) for r in self.everything])])
        return self._top[1]

    def tag_plan(self):
        """[tags.Change] of the tags to change, as the whole list has them, of the issues
        of the shard, but those already sent."""
        sent = {(s['issue'], tuple(s.get('add') or ()), tuple(s.get('remove') or ()))
                for s in self.state.sent}
        # An issue of the list is in the shard its results are; one the list has no more
        # (a tag to take off it) by its number.
        mine, listed = {r.issue.id for r in self.results}, {r.issue.id for r in self.everything}
        return [c for c in tags.plan([self.facts(r) for r in self.everything], self.held)
                if (c.issue, tuple(c.add), tuple(c.remove)) not in sent and
                (c.issue in mine if c.issue in listed else scrub.in_shard(c.issue, self.shard))]

    def status(self):
        said, judged = len(self.state.said), len(self.state.judged)
        return (f'agreed {len(self.state.agreed)} of {len(self.results)}' +
                (f', disagreed {said}' if said else '') +
                (f', judged {judged}' if judged else '') +
                (f', sent {len(self.state.sent)}' if self.state.sent else ''))

    def judged(self, r):
        """What the judge said of r's issue, if it was asked, of this snapshot."""
        found = self.state.judged.get(r.issue.id)
        return found if found and found.get('snapshot') in (None, r.where) else None

    def action_of(self, r):
        """What r's issue needs: what the tree says, or, where it could not decide, what
        the judge said, if every line it quoted was found."""
        found = self.judged(r)
        if r.action == 'undecided' and found and found.get('checked'):
            return found['verdict']
        return r.action

    def says_of(self, r, action):
        found = self.judged(r)
        if found and action == found.get('verdict') and r.action == 'undecided':
            return f'The judge says: {found.get("summary", "")}'
        return next((s for a, _, s in r.suggestions() if a == action), r.says)

    def sections(self):
        """[(heading, colour, [(group key, [Result])])] in the order chosen."""
        ordered = sorted(self.results, key=lambda r: scrub.RANK[self.action_of(r)])
        if self.order == 'issue':
            return [('By issue, the most pressing first', 'section',
                     [(('i', r.issue.id), [r]) for r in ordered])]
        if self.order == 'scrub':
            return self.scrub_sections(ordered)
        if self.order == 'tags':
            return self.tag_sections(ordered)
        if self.order == 'action':
            out, by_action = [], {}
            for r in ordered:
                by_action.setdefault(self.action_of(r), []).append(r)
            for action, rs in by_action.items():
                groups = {}
                for r in rs:
                    if self.action_of(r) != r.action:
                        key = ('g', action, 'judge', '')
                    else:
                        check = next((c for a, c, _ in r.suggestions() if a == action), '')
                        where = r.findings[check].where if check in r.findings else ''
                        key = ('g', action, check, where)
                    groups.setdefault(key, []).append(r)
                out.append((f'{scrub.TITLES[action]} ({len(rs)})', COLOUR.get(action, 'section'),
                            list(groups.items())))
            return out
        by = {'owner': lambda r: r.issue.assigned or 'nobody',
              'status': lambda r: r.issue.status or '?'}[self.order]
        sections = {}
        for r in ordered:
            sections.setdefault(by(r), []).append(r)
        out = []
        for heading in sorted(sections, key=lambda h: (h == 'nobody', h.lower())):
            groups = {}
            for r in sections[heading]:
                groups.setdefault(('g', self.order, heading, self.action_of(r)), []).append(r)
            out.append((f'{heading} ({len(sections[heading])})', 'section', list(groups.items())))
        return out

    def box(self, rs):
        said = sum(1 for r in rs if r.issue.id in self.state.said)
        agreed = sum(1 for r in rs if r.issue.id in self.state.agreed)
        if said == len(rs):
            return '[✗]'
        if agreed == len(rs):
            return '[✓]'
        return '[-]' if said or agreed else '[ ]'

    def tag_sections(self, ordered):
        """The sections of the tags order: an issue a row for each tag bug_scrub keeps,
        the teuthology top ten by rank, then the recent issues and the rest, each in
        groups by what they need; each issue in the first section it belongs to."""
        known = [self.facts(r) for r in ordered]
        want = tags.wanted(known)
        by_id = {r.issue.id: r for r in ordered}
        placed, out = set(), []
        for heading, colour, issues in (
                ('Teuthology top ten: seen in the most QA runs in the last four weeks', 'urgent',
                 [n for n in self.top() if n in by_id]),
                ('Data integrity: bugs that report data corruption or loss', 'urgent',
                 [r.issue.id for r in ordered if r.issue.id in want[tags.DATA_INTEGRITY]]),
                (f'Many duplicates: {tags.MANY} issues or more duplicate each', 'unsure',
                 [r.issue.id for r in ordered if r.issue.id in want[tags.MANY_DUPLICATES]]),
                ('New reporters: new issues from people who have reported few', 'unsure',
                 [r.issue.id for r in ordered if r.issue.id in want[tags.NEW_REPORTER]])):
            rs = [by_id[n] for n in issues if n not in placed]
            placed.update(r.issue.id for r in rs)
            if rs:
                out.append((f'{heading} ({len(rs)})', colour,
                            [(('i', r.issue.id), [r]) for r in rs]))
        for kind, heading in (('recent', f'Updated in the last {facts.RECENT_DAYS} days, by what '
                                         'they need'),
                              ('older', 'Older, by what they need')):
            rs = [r for r in ordered if r.issue.id not in placed and
                  self.facts(r).recent == (kind == 'recent')]
            groups = {}
            for r in rs:
                groups.setdefault(('g', 'tags', kind, self.action_of(r)), []).append(r)
            if rs:
                out.append((f'{heading} ({len(rs)})', 'section', list(groups.items())))
        return out

    def flags(self, r):
        """What the tags bug_scrub keeps say of r's issue, in a few letters: ★ and the runs
        it was seen in, of the top ten; !! data integrity; ×N duplicates; +new, a new
        reporter's."""
        f = self.facts(r)
        out = ['⚑'] if self.action_of(r) == 'flag' else []
        out += [f'★{f.window}'] if f.issue in self.top() else []
        if f.corruption:
            out.append('!!')
        if len(f.duplicated_by) >= tags.MANY:
            out.append(f'×{len(f.duplicated_by)}')
        if f.new and f.reported is not None and f.reported <= tags.NEW_AT_MOST:
            out.append('+new')
        said = summary.mark(self.summary_of(r))
        if said:
            out.append(said)
        return ' '.join(out)

    def issue_text(self, r, indent=''):
        i = r.issue
        mark = '✉' if self.state.sent_to(i.id) else '◆' if self.judged(r) else ' '
        flags = self.flags(r)
        return (f'{indent}{self.box([r])}{mark}{snapshot.label(i.id):<7} {i.priority[:6]:<6} '
                f'{i.status[:16]:<16} {flags + " " if flags else ""}{i.subject}')

    def rows(self):
        out = self.hitter_rows()
        n = 0
        for heading, colour, groups in self.sections():
            out.append(_row(None, heading, colour))
            for key, rs in groups:
                n += 1
                if len(rs) == 1:
                    r = rs[0]
                    out.append(_row(('i', r.issue.id), f'{n:>3} ' + self.issue_text(r)[:300],
                                    COLOUR.get(self.action_of(r), '')))
                    continue
                first = rs[0]
                action = key[1] if self.order == 'action' else key[3]
                says = self.says_of(first, action) if self.order == 'action' \
                    else scrub.TITLES[action]
                out.append(_row(key, f'{n:>3} {self.box(rs)} {len(rs):>3} issues  {says}',
                                COLOUR.get(action, '')))
                if key in self.open:
                    out += [_row(('i', r.issue.id), '      ' + self.issue_text(r))
                            for r in rs]
        return out

    def group(self, key):
        for _, _, groups in self.sections():
            for k, rs in groups:
                if k == key:
                    return rs
        return []

    def result(self, issue):
        return next((r for r in self.results if r.issue.id == issue), None)

    def chosen(self, key):
        """The results the row key stands for."""
        if key[0] == 'h':
            r = self.result(key[1])
            return [r] if r else []
        return [self.result(key[1])] if key[0] == 'i' else self.group(key)

    def toggle(self, key, open_it):
        if key[0] == 'h':
            if open_it is False:
                self.open.discard(HITTERS)
                return HITTERS
            return None
        if key[0] == 'i':
            if open_it is False:
                parent = next((k for _, _, groups in self.sections() for k, rs in groups
                               if k in self.open and any(r.issue.id == key[1] for r in rs)),
                              None)
                if parent:
                    self.open.discard(parent)
                    return parent
            return None
        if open_it is None:
            open_it = key not in self.open
        (self.open.add if open_it else self.open.discard)(key)
        return key

    def detail(self, key):
        rs = self.chosen(key)
        if key == HITTERS or key[0] == 'h' and not rs:
            return self.hitter_detail(key)
        if not rs:
            return ['Nothing to show.']
        if key[0] == 'h':
            return self.hitter_detail(key) + [''] + self.detail(('i', key[1]))
        if key[0] == 'i':
            r = rs[0]
            known = self.facts(r).lines()
            found = self.summary_of(r)
            lines = self.steps(r) + (summary.lines(found) if found else
                                     ['No AI summary yet: i asks for one (it costs).', '']) + \
                judge.lines(self.judged(r)) + ['What is known of it:'] + \
                [f'  {line}' for line in known] + [''] + details(r, self.tracker)
            said = self.state.said.get(r.issue.id)
            if r.issue.id in self.state.agreed:
                lines = ['You agreed with this.', ''] + lines
            if said:
                lines = [f'You said it needs: {scrub.TITLES.get(said["action"], said["action"])}'
                         + (f', as {said["why"]}' if said.get('why') else '') + '.', ''] + lines
            for sent in self.state.sent_to(r.issue.id):
                lines = [f'Sent to the tracker on {sent["when"][:16]}: '
                         f'{"; ".join(sent["what"])}', ''] + lines
            return lines
        first = rs[0]
        lines = [f'{len(rs)} issues that need the same thing, for the same reason. + opens the '
                 'group; space agrees, and d disagrees, for all of them.', '']
        for r in rs:
            lines += [f'{snapshot.label(r.issue.id)} {r.issue.priority}, {r.issue.status}: '
                      f'{r.issue.subject}',
                      f'    {self.says_of(r, self.action_of(r))}']
        return lines + ['', f'The first one\'s snapshot: {first.where}']

    def steps(self, r):
        """The scrub's steps for r's issue, as lines: its latest update; where its PR is;
        the comment to leave; whether its status, its PR field and who it is assigned to
        are right; and what needs a person, or an owner. Each says what it rests on, and
        what is to be sent of it, as the right-hand pane has it."""
        u = self.draft(r)
        files = snapshot.read(r.where)[1] if r.where else None
        main = list(files.lines(snapshot.MAIN)) if files and files.glob(snapshot.MAIN) else []
        out = [f'The scrub: {snapshot.label(r.issue.id)}, {r.issue.priority}, {r.issue.status}' +
               (', updated since the last scrub' if self.in_walk(r) else
                ', not updated since the last scrub')]
        for action in NOW + ('assign',):
            found = next((s for a, _, s in r.suggestions() if a == action), '')
            if found:
                out.append(f'  {"⚑ " if action != "assign" else ""}{scrub.TITLES[action]}: '
                           f'{found}')
        history = entries(files) if main else []
        if history:
            _, who, when, changes, notes = history[-1]
            said = ' '.join(t.strip() for t in notes if t.strip()) or '; '.join(changes)
            last = self.since()
            out.append(f'  1. Latest update: {when[:16].replace("T", " ")}, {who}: '
                       f'"{said[:300]}"' + (' (at the last scrub)' if last and
                                            when[:10] == last else ''))
        else:
            out.append('  1. Latest update: none since it was filed.')
        pr = r.findings.get('pr')
        if pr and pr.conclusive:
            out.append(f'  2. Its PR: {pr.steps[-1].says}')
        else:
            out.append(f'  2. Its PR: {pr.steps[-1].says if pr and pr.steps else "none"}.')
        out.append(f'  3. Comment: "{u.notes.splitlines()[0]}"' + (
            ' (and more: on the right)' if len(u.notes.splitlines()) > 1 else '')
            if u.notes else '  3. Comment: none (enter on "comment" on the right writes one).')
        prs = next((t.partition(': ')[2] for t in main
                    if t.startswith(f'{snapshot.PR_FIELD}: ')), '')
        out.append('  4. Fields:')
        for name, now, then, why in (
                ('Status', r.issue.status, u.status, u.why.get('status', '')),
                (snapshot.PR_FIELD, prs or 'none', u.fields.get(snapshot.PR_FIELD, ''),
                 u.why.get(snapshot.PR_FIELD, '')),
                ('Assigned to', r.issue.assigned or 'nobody', u.assignee, u.why_assignee)):
            if then and then != now:
                out.append(f'     {name}: {now} {RECOMMENDED}{then}' + (f': {why}' if why else ''))
            else:
                out.append(f'     {name}: {now}, as it is')
        fields = r.findings.get('fields')
        if fields and fields.conclusive:
            out.append(f'     Of its fields: {fields.steps[-1].says}')
        out += ['  u sends it all, once you have seen it whole; enter on a field on the right '
                'changes it.', '']
        return out

    def side(self, key):
        """The right-hand pane: the issue chosen, or a group's first, as the tracker shows
        it, from its snapshot, with the lines the tree's answers rest on marked, and what
        is to be sent of it, which enter on a field changes."""
        rs = self.chosen(key)
        if not rs and key[0] == 'h':
            h = self.hitter(key[1])
            return f'{snapshot.label(key[1])}, not on this list', \
                [(h.name() if h else '', 'section'), f'  {self.tracker.link(key[1])}', '',
                 '  o opens it in your browser: it is not of this list, so the scrub did not',
                 '  read all of it.']
        if not rs:
            return 'The tracker', ['Nothing chosen.']
        r = rs[0]
        title = f'{snapshot.label(r.issue.id)} on the tracker' + \
            (f', the first of {len(rs)}' if len(rs) > 1 else '') + \
            (', as it was when sent to' if self.state.sent_to(r.issue.id) else '')
        return title, tracker_view(r, self.tracker, self.is_open, self.draft(r),
                                   edits=len(rs) == 1)

    def draft(self, r):
        """What is to be sent of r's issue: the update the person changed, if they did, of
        this snapshot; else what is recommended, with the issue tagged as scrubbed."""
        kept = self.state.drafts.get(r.issue.id)
        if kept and kept[0] == r.where:
            return kept[1]
        return self.proposal(r) or update.Update(r.issue.id, tag=update.today())

    def keep(self, r, u):
        """Keep u as the person changed it, as what is to be sent of r's issue."""
        u.edited = True
        self.state.drafts[r.issue.id] = (r.where, u)
        self.state.save()

    def pick(self, ui, key, handle):
        """enter, or a click, on a line of the right-hand pane: edit the field it shows."""
        if not (isinstance(handle, tuple) and len(handle) == 2 and handle[0] == 'edit'):
            return False
        rs = self.chosen(key)
        if len(rs) == 1:
            self.edit_field(ui, rs[0], handle[1])
        return True

    def proposal(self, r):
        """The update recommended for r's issue: what the tree, or the judge where the tree
        could not decide, says it needs; None if it needs nothing."""
        if self.action_of(r) == 'leave':
            return None
        judged = self.judged(r)
        if judged and r.action == 'undecided' and judged.get('checked'):
            return update.propose(r, judged['verdict'], judged.get('summary', ''),
                                  {'duplicate': judged.get('duplicate'),
                                   'owner': judged.get('owner') or ''})
        # A duplicate the judge names is a guess, as a look-alike issue is (see
        # update.propose): its answer says so, and nothing is related by itself.
        u = update.propose(r)
        owner = self.owners().get(r.issue.id)
        # An active developer, spread, rather than whoever last wrote on it.
        if owner and (not u.assignee or u.action == 'triage'):
            u.assignee, u.why_assignee = owner
        return u

    def owners(self):
        """{issue: (developer, why)} of the issues nobody owns that need someone (New or
        Triaged, with no PR): those from teuthology whose code the tree found who wrote
        (see "who could own it"), and the new ones (made in the last
        facts.RECENT_DAYS); each given to an active developer who knows its code,
        spread among them, those the scrub walks through first. Worked out once for the
        results, of the whole list, so that those who scrub its shards give the same."""
        if self._owners[0] is not self.everything:
            needing = []
            for r in sorted(self.everything, key=lambda r: (not self.in_walk(r),
                                                          not self.facts(r).recent,
                                                          scrub.RANK[r.action])):
                found = r.findings.get('owner')
                wrote = found.facts.get('candidates') if found and found.conclusive else None
                if r.issue.assigned not in ('', 'nobody') or \
                        not (wrote or self.facts(r).new) or \
                        r.issue.status not in profile.current.unowned() or \
                        r.where and snapshot.pr_numbers(update.raw(r.where)):
                    continue
                needing.append((r.issue.id, developers.areas_of_issue(r.issue.subject,
                                                                      self.facts(r).area),
                                wrote))
            self._owners = (self.everything, developers.spread(needing, self.developers))
        return self._owners[1]

    def is_open(self, issue, entry, at_first):
        """True if an entry of the comments or the history is shown whole: the person
        opened it, or it is open at first and they did not close it."""
        if (issue, entry) in self.opened:
            return True
        if (issue, entry) in self.closed:
            return False
        return at_first

    def fold(self, key, fold, open_it):
        """Open or close an entry of the right-hand pane's comments or history,
        (issue, entry, open at first)."""
        if not (isinstance(fold, tuple) and len(fold) == 3):
            return
        entry, at_first = fold[:2], fold[2]
        if open_it is None:
            open_it = not (entry in self.opened or (entry not in self.closed and at_first))
        (self.opened.add if open_it else self.opened.discard)(entry)
        (self.closed.discard if open_it else self.closed.add)(entry)

    def links(self, text):
        """[(start, end, url)] of the PRs, issues and URLs text names, for hyperlinks."""
        out = []

        def add(start, end, url):
            if not any(s < end and start < e for s, e, _ in out):
                out.append((start, end, url))
        for regex, url in link_patterns():
            for m in regex.finditer(text):
                if url is None:
                    add(*m.span(), m.group(0))
                else:
                    add(*m.span(1), url(m.group(1)))
        if getattr(self.tracker, 'KEYS', False):
            for m in KEY.finditer(text):
                add(*m.span(1), self.tracker.link(m.group(1)))
        field = PR_FIELD.search(text)
        if field:
            for m in re.finditer(r'\d+', text[field.end():]):
                add(field.end() + m.start(), field.end() + m.end(), pull(m.group(0)))
        return sorted(out)

    def keys(self):
        return [(k, what, self.row_key(do)) for k, what, do in self.free_keys()]

    def free_keys(self):
        return [('space', 'agree', self.agree), ('d', 'disagree', self.disagree),
                ('e', 'edit a field', self.edit_chosen),
                ('u', 'send to tracker, then next', self.update),
                ('D', 'day of last scrub', self.set_since), ('W', 'tag agreed as scrubbed',
                                                        self.tag_agreed),
                ('o', 'open in browser', self.open_issue),
                ('p', 'open PR in browser', self.open_pr),
                ('c', 'copy', self.copy), ('s', 'sort', self.sort),
                ('T', 'send tag changes', self.send_tags),
                ('A', 'approve lessons', self.approvals),
                ('r', 'pull the shared scrub again' if self.shared else 'scrub again',
                 self.again),
                ('K', 'your shard', self.set_shard), ('S', 'settings', self.change_settings)]

    def costly_keys(self):
        return [(k, what, self.row_key(do)) for k, what, do in (
            ('i', 'summarise', self.summarise_chosen),
            ('I', 'summarise recent', self.summarise_recent),
            ('j', 'judge', self.judge_chosen), ('J', 'judge all undecided', self.judge_all),
            ('l', 'learn from your disagreement', self.learn))]

    # The free keys.

    def agree(self, ui, key):
        rs = self.chosen(key)
        if all(r.issue.id in self.state.agreed for r in rs):
            for r in rs:
                self.state.agreed.pop(r.issue.id, None)
            ui.say(f'No longer agreed: {len(rs)} issue{"" if len(rs) == 1 else "s"}.')
        else:
            for r in rs:
                self.state.agreed[r.issue.id] = self.action_of(r)
                self.state.said.pop(r.issue.id, None)
            ui.say(f'Agreed: {len(rs)} issue{"" if len(rs) == 1 else "s"} need'
                   f'{"s" if len(rs) == 1 else ""} what the tree says. W tags them as scrubbed.')
        self.state.save()

    def disagree(self, ui, key):
        rs = self.chosen(key)
        options = [title for name, title in scrub.ACTIONS]
        first = rs[0]
        n = ui.choose(f'What do {"these" if len(rs) > 1 else "this"} need instead?', options,
                      chosen=next(i for i, (a, _) in enumerate(scrub.ACTIONS)
                                  if a == self.action_of(first)),
                      body=[f'The tree says: {scrub.TITLES[first.action]}: {first.says}'])
        if n is None:
            return
        why = ui.ask('Why? (what shows it; enter to leave it unsaid)')
        if why is None:
            return
        action = scrub.ACTIONS[n][0]
        for r in rs:
            self.state.said[r.issue.id] = {'action': action, 'why': why, 'by': self.by,
                                           'when': now(), 'snapshot': r.where,
                                           'tree': r.action}
            self.state.agreed.pop(r.issue.id, None)
        self.state.save()
        ui.say(f'Kept: {len(rs)} issue{"" if len(rs) == 1 else "s"} need'
               f'{"s" if len(rs) == 1 else ""} {scrub.TITLES[action].split(":")[0].lower()}. '
               'l teaches the tree from it.')

    def names(self):
        if self._names is None:
            self._names = self.tracker.names()
        return self._names

    def users(self):
        if self._users is None:
            self._users = update.users(self.everything)
        return self._users

    def writer(self):
        """The tracker, with the person's key, to send what they said yes to."""
        if hasattr(self.tracker, 'with_key'):
            return self.tracker.with_key(self.key)
        return web.Tracker(self.tracker.url, key=self.key)

    def key_help(self):
        """Where the tracker's key is looked for, for a person who has none: S pastes one,
        when the review has a key among its settings."""
        where = getattr(self.tracker, 'KEY_HELP', web.Tracker.KEY_HELP)
        if self.settings and self.rekey and \
                any(s.kind == 'key' and n != 'bob_key_file'
                    for n, s in self.settings.settings.items()):
            return f'S pastes one; or {where}'
        return where

    def update(self, ui, key):
        """Send what is to be sent of the issue chosen (what the tree recommends, as the
        person changed it on the right, or with e) once they have seen it whole and said
        yes."""
        if key[0] != 'i':
            ui.say('Choose an issue: an update is of one issue. + opens the group.')
            return
        r = self.result(key[1])
        u = self.draft(r)
        if u.empty():
            ui.say('Nothing to send: change a field on the right (tab, then enter on it), or '
                   'with e.')
            return
        if self.send(ui, r, u):
            self.state.drafts.pop(r.issue.id, None)
            self.state.save()
            following = self.next_issue(key)
            if following and hasattr(ui, 'select'):
                ui.select(following)

    def next_issue(self, key):
        """The key of the issue after key's in the list, or None."""
        keys = [row.key for row in self.rows() if row.key and row.key[0] == 'i']
        at = keys.index(key) if key in keys else -1
        return keys[at + 1] if 0 <= at < len(keys) - 1 else None

    def set_since(self, ui, key):
        """D: the day of the last scrub, which the scrub walks through what was updated
        since, as the person gives it; empty for what the scrub found."""
        got = ui.ask(f'The day of the last scrub, as 2026-11-25 (empty for what the scrub found: '
                     f'{self.last.get("day") or "none"})', self.state.since or self.since())
        if got is None:
            return
        got = got.strip()
        if got and not re.fullmatch(r'\d{4}-\d\d-\d\d', got):
            ui.say(f'{got} is not a day, as 2026-11-25: the last scrub is as it was.')
            return
        self.state.since = '' if got == self.last.get('day') else got
        self.state.since_of = scrub.last(self.directory)
        self.state.save()
        said = f'The scrub walks through what was updated since {self.since() or "(none)"}.'
        if self.state.since and self.shared:
            # A shared scrub is as of the day its extract gave, the same for everyone.
            said += (f' What it says was seen or filed since is as of '
                     f'{self.last.get("day") or "no day"}, as the shared scrub was read: '
                     'extract --since gives it another.')
        elif self.state.since and self.rescrub:
            # The snapshots were taken as of the scrub's own day.
            said += (f' What it says was seen or filed since is as of '
                     f'{self.last.get("day") or "no day"}: r scrubs again as of this one.')
        ui.say(said)

    def fields_of(self, r):
        """[(field, what it is now)] of the issue's fields a person can change, with the
        issue it duplicates and a comment."""
        files = snapshot.read(r.where)[1] if r.where else None
        out = [('subject', r.issue.subject)]
        for text in files.lines(snapshot.MAIN) if files and files.glob(snapshot.MAIN) else []:
            name, _, value = text.partition(': ')
            if editable(name) and name != 'subject':
                out.append((name, value))
        return out + [('duplicates', ''), ('comment', '')]

    def edit_chosen(self, ui, key):
        """e: change a field of what is to be sent of the issue chosen, as enter on it on
        the right does, from a list of its fields."""
        if key[0] != 'i':
            ui.say('Choose an issue: an update is of one issue. + opens the group.')
            return
        r = self.result(key[1])
        fields = self.fields_of(r)
        options = [f'{name}: {value}'[:100] for name, value in fields] + \
            ['Back to what the tree recommends']
        n = ui.choose(f'Change {snapshot.label(r.issue.id)}: which field?', options,
                      body=update.describe(self.draft(r), r.issue, update.kept_tags(r)))
        if n is None:
            return
        if n == len(fields):
            self.state.drafts.pop(r.issue.id, None)
            self.state.save()
            ui.say(f'{snapshot.label(r.issue.id)}: back to what the tree recommends.')
            return
        self.edit_field(ui, r, fields[n][0])

    def choices(self, r, kind):
        """The names a field of kind (see CHOSEN) can be set to, for r's issue."""
        if kind == 'priority':
            return list(reversed(profile.current.priorities))
        if kind in ('status', 'tracker'):
            return sorted(str(n) for n in self.names().get(kind, {}).values())
        project = (update.raw(r.where).get('project') or {}).get('id') if r.where else None
        if kind in ('category', 'version'):
            return sorted(self.project_names(project).get(kind, {}).values(), key=str.lower)
        people = set(self.users().values()) | set(self.members(project).values())
        active = [d.name for d in sorted(self.developers, key=lambda d: d.load)]
        return [update.NOBODY] + active + sorted((p for p in people if p and p not in active),
                                                 key=str.lower)

    def project_names(self, project):
        """{'category': {id: name}, 'version': {id: name}} of project's, read once."""
        if project not in self._projects:
            found = {'category': {}, 'version': {}}
            try:
                found['category'] = {c['id']: c['name'] for c in self.tracker.get(
                    f'projects/{project}/issue_categories.json')['issue_categories']}
                found['version'] = {v['id']: v['name'] for v in self.tracker.get(
                    f'projects/{project}/versions.json')['versions'] if v.get('status') != 'closed'}
            except Exception:  # noqa: BLE001 - none to choose from, and said so where asked
                pass
            self._projects[project] = found
        return self._projects[project]

    def members(self, project):
        """{user id: name} of project's members, who issues can be assigned to, read once."""
        if project is None:
            return {}
        if project not in self._members:
            found, offset = {}, 0
            try:
                while True:
                    page = self.tracker.get(f'projects/{project}/memberships.json', limit=100,
                                            offset=offset)
                    for m in page.get('memberships', []):
                        if m.get('user'):
                            found[m['user']['id']] = m['user'].get('name', '')
                    offset += len(page.get('memberships', []))
                    if not page.get('memberships') or offset >= page.get('total_count', 0):
                        break
            except Exception:  # noqa: BLE001 - only the people the snapshots name, then
                pass
            self._members[project] = found
        return self._members[project]

    def edit_field(self, ui, r, name):
        """Change field name of what is to be sent of r's issue, as the person says."""
        u = update.Update(**asdict(self.draft(r)))
        now = dict(self.fields_of(r)).get(name, '')
        if name in CHOSEN:
            attr = SETS[name]
            options = ['as it is'] + self.choices(r, CHOSEN[name])
            if len(options) == 1:
                ui.say(f'The tracker gave nothing to choose for {name}: change it on the tracker.')
                return
            current = getattr(u, attr)
            got = ui.choose(f'{snapshot.label(r.issue.id)}: {name} (now {now or "none"})', options,
                            chosen=options.index(current) if current in options else 0)
            if got is None:
                return
            setattr(u, attr, '' if got == 0 or options[got] == now else options[got])
            if attr == 'assignee':
                u.why_assignee = ''
            u.why.pop(attr, None)
        elif name == 'subject':
            got = ui.ask(f'{snapshot.label(r.issue.id)}: its subject', u.subject or r.issue.subject)
            if got is None:
                return
            u.subject = '' if got.strip() in ('', r.issue.subject) else got.strip()
        elif name == update.tags_row():
            before = update.kept_tags(r)
            got = ui.ask(f'{snapshot.label(r.issue.id)}: its tags, with commas between (tags '
                         'others add before it is sent are kept)', ', '.join(update.tags_after(before, u)))
            if got is None:
                return
            wanted = update.split_kept(got)
            days = sorted(t[len('scrubbed-'):] for t in wanted if update.SCRUBBED.fullmatch(t))
            plain = [t for t in wanted if not update.SCRUBBED.fullmatch(t)]
            had = [t for t in before if not update.SCRUBBED.fullmatch(t)]
            u.add = [t for t in plain if t not in had]
            u.remove = [t for t in had if t not in plain] + \
                ([] if days else [t for t in before if update.SCRUBBED.fullmatch(t)])
            u.tag = days[-1] if days and f'scrubbed-{days[-1]}' not in before else ''
        elif name == 'duplicates':
            got = ui.ask(f'{snapshot.label(r.issue.id)}: the issue it duplicates (its number, or '
                         'key; empty for none)', str(u.duplicate_of or ''))
            if got is None:
                return
            got = got.strip().lstrip('#')
            u.duplicate_of = snapshot.issue_id(got) if got.isdigit() or KEY.fullmatch(got) else 0
        elif name == 'comment':
            got = ui.ask(f'{snapshot.label(r.issue.id)}: the comment (empty for none)', u.notes)
            if got is None:
                return
            u.notes = got.strip()
            u.why.pop('comment', None)
        else:
            got = ui.ask(f'{snapshot.label(r.issue.id)}: {name}', u.fields.get(name, now))
            if got is None:
                return
            fields = dict(u.fields)
            if got.strip() == now.strip():
                fields.pop(name, None)
            else:
                listed = isinstance(next((f.get('value') for f in update.raw(r.where).get(
                    'custom_fields', []) if f.get('name') == name), ''), list)
                fields[name] = [v.strip() for v in got.split(',') if v.strip()] if listed \
                    else got.strip()
            u.fields = fields
            u.why.pop(name, None)
        self.keep(r, u)
        ui.say(f'{snapshot.label(r.issue.id)}: {name} changed, to be sent; u sends it.')

    def send(self, ui, r, u):
        """Send u, of r's issue, once the person has seen it whole and said yes."""
        if u.empty():
            ui.say('Nothing to send.')
            return False
        project = (update.raw(r.where).get('project') or {}).get('id') if r.where else None
        names = dict(self.names(), **(self.project_names(project) if u.category or u.version
                                      else {}))
        everyone = dict(self.members(project) if u.assignee else {})
        everyone.update(self.users())
        everyone.update({d.tracker_id: d.name for d in self.developers if d.tracker_id})
        tags = update.kept_tags(r)
        try:
            # Its tags as its snapshot has them, to show: sent, they are as the issue's
            # page has them then.
            fields, duplicate = update.payload(u, names, everyone, update.custom_fields(r), tags)
        except ValueError as e:
            ui.say(f'Not sent: {e}')
            return False
        what = update.describe(u, r.issue, tags)
        if not self.key:
            ui.copy('\n'.join(what))
            ui.say(f'No tracker key ({self.key_help()}), so nothing was sent: '
                   'the update is on the clipboard, to make by hand.')
            return False
        if hasattr(self.tracker, 'sending'):
            try:
                sending = self.tracker.sending(r.issue.id, fields, duplicate)
            except ValueError as e:
                ui.say(f'Not sent: {e}')
                return False
        else:
            sending = web.Tracker.sending(self.tracker, r.issue.id, fields, duplicate)
        if not ui.confirm(f'Send this to {self.tracker.url}, as you?',
                          what + ['', 'That is:'] + sending +
                          (['', 'Its tags are read from the tracker just before, so that what '
                            'others tagged it with is kept.'] if u.tags_change() else []),
                          yes='Send it'):
            ui.say('Nothing was sent.')
            return False
        try:
            update.send(self.writer(), u, names, everyone, update.custom_fields(r))
        except Exception as e:  # noqa: BLE001 - said, and nothing kept as sent
            ui.say(f'The tracker did not take it: {type(e).__name__}: {e}')
            return False
        self.state.sent.append({'issue': r.issue.id, 'when': now(), 'by': self.by,
                                'what': what, 'action': r.action, 'tag': u.tag,
                                'add': u.add, 'remove': u.remove})
        self.state.save()
        ui.say(f'Sent to {snapshot.label(r.issue.id)}. r scrubs again, to see the issue as it '
               'is now.')
        return True

    def send_tags(self, ui, key):
        """T: send the tag changes the scrub plans, all at once, once the person has seen
        them and said yes: each only tags its issue, from its tags as its page has them
        then, and mails no one, where the tracker can tag quietly."""
        changes = self.tag_plan()
        if not changes:
            ui.say('No tag change waits to be sent.')
            return
        if not self.key:
            ui.say(f'No tracker key ({self.key_help()}), so nothing can be tagged.')
            return
        if not ui.confirm(f'Send {len(changes)} tag change{"" if len(changes) == 1 else "s"} to '
                          f'{self.tracker.url}, as you?', [
                              'Each only tags its issue: the tags bug_scrub keeps are added or '
                              'taken off, its other tags stay, as the tracker has them just before. '
                              + profile.current.mailed(), ''] +
                          [c.line() for c in changes], yes='Send them'):
            ui.say('Nothing was sent.')
            return
        writer = self.writer()

        def send():
            done, failed = [], []
            for c in changes:
                try:
                    update.send(writer, update.Update(c.issue, add=c.add, remove=c.remove),
                                {}, {}, {})
                    done.append(c)
                except Exception as e:  # noqa: BLE001 - said, and the rest sent
                    failed.append(f'{snapshot.label(c.issue)}: {type(e).__name__}: {e}')
            return done, failed

        def then(outcome):
            done, failed = outcome
            for c in done:
                self.state.sent.append({'issue': c.issue, 'when': now(), 'by': self.by,
                                        'what': [c.line()], 'action': 'tags', 'tag': '',
                                        'add': c.add, 'remove': c.remove})
            self.state.save()
            ui.say(f'Sent {len(done)} tag change{"" if len(done) == 1 else "s"}' +
                   (f'; {len(failed)} not: {failed[0][:100]}' if failed else '.'))
        ui.work(f'Sending {len(changes)} tag changes', send, then)

    def tag_agreed(self, ui, key):
        """Tag every issue the person agreed with as scrubbed today, mailing no one, where
        the tracker can tag quietly."""
        day = update.today()
        todo = [r for r in self.results if r.issue.id in self.state.agreed and
                not self.state.tagged(r.issue.id, day)]
        if not todo:
            ui.say('No issue you agreed with is waiting to be tagged as scrubbed today.')
            return
        if not self.key:
            ui.say(f'No tracker key ({self.key_help()}), so nothing can be tagged.')
            return
        shown = [f'{snapshot.label(r.issue.id)} {r.issue.subject}' for r in todo]
        if not ui.confirm(f'Tag {len(todo)} issue{"" if len(todo) == 1 else "s"} you agreed with as '
                          f'scrubbed-{day}?', [
                              f'Each gets the tag scrubbed-{day}, in place of any scrubbed tag '
                              'it had; its other tags stay, as the tracker has them just before. '
                              + profile.current.mailed(), ''] + shown, yes='Tag them'):
            ui.say('Nothing was tagged.')
            return
        writer, names, users = self.writer(), self.names(), self.users()

        def tag():
            done = []
            for r in todo:
                u = update.Update(r.issue.id, tag=day)
                update.send(writer, u, names, users, update.custom_fields(r))
                done.append(r.issue.id)
            return done

        def then(done):
            for issue in done:
                self.state.sent.append({'issue': issue, 'when': now(), 'by': self.by,
                                        'what': [f'tagged scrubbed-{day}'], 'action': 'tag',
                                        'tag': day})
            self.state.save()
            ui.say(f'Tagged {len(done)} issue{"" if len(done) == 1 else "s"} scrubbed-{day}.')
        ui.work(f'Tagging {len(todo)} issues', tag, then)

    def open_issue(self, ui, key):
        ui.open_url(self.tracker.link(self.chosen(key)[0].issue.id))

    def open_pr(self, ui, key):
        r = self.chosen(key)[0]
        files = r.where and os.path.isdir(os.path.join(r.where, 'pr'))
        numbers = sorted(os.listdir(os.path.join(r.where, 'pr'))) if files else []
        if not numbers:
            ui.say(f'{snapshot.label(r.issue.id)} names no PR.')
            return
        ui.open_url(pull(numbers[-1]))

    def copy(self, ui, key):
        rs = self.chosen(key)
        ui.copy('\n'.join(f'{self.tracker.link(r.issue.id)} {r.issue.subject}: {r.says}'
                          for r in rs))

    def sort(self, ui, key):
        n = ui.choose('Order the list', [f'{name}: {what}' for name, what in ORDERS],
                      chosen=[name for name, _ in ORDERS].index(self.order))
        if n is not None:
            self.order = ORDERS[n][0]

    def approvals(self, ui, key):
        """The changes lessons made, that wait for the person: approve or reject each."""
        if not self.cache:
            ui.say('This review has no lessons.')
            return
        waiting = learn.waiting(self.cache)
        if not waiting:
            ui.say('No lesson\'s change waits for you.')
            return
        options = [f'#{lesson["case"]["issue"]}: {lesson["answer"].get("summary", "")[:70]}'
                   for _, lesson in waiting]
        n = ui.choose('Changes that wait for you', options)
        if n is None:
            return
        name, lesson = waiting[n]
        with open(os.path.join(self.cache, 'pending', name, 'change.diff')) as f:
            diff = f.read().splitlines()
        got = ui.choose(f'Lesson of #{lesson["case"]["issue"]}', [
            'Approve: write it to the library, and commit it here (nothing is pushed)',
            'Reject it', 'Leave it waiting'], chosen=2,
            body=[lesson['answer'].get('summary', ''), f'By {lesson["analyst"]}, which cost '
                  f'{lesson["cost"]}; the tree then agrees with {lesson["gained"]} more things '
                  'people did.', ''] + diff[:40])
        if got == 0:
            ui.say(f'Committed as {learn.approve(self.cache, name, self.library, self.root)}.')
        elif got == 1:
            learn.reject(self.cache, name)
            ui.say('Rejected.')

    def change_settings(self, ui, key):
        """S: see and change the tool's settings; a change of an agent or a key is used at
        once."""
        if not self.settings:
            ui.say('This review has no settings to change.')
            return

        def then(name):
            kind = self.settings.settings[name].kind
            if kind == 'key' and name != 'bob_key_file':
                if not self.rekey:
                    ui.say(settings.said(self.settings, name) + ' It is used from the next '
                                                                'start.')
                    return
                try:
                    self.key = self.rekey()
                except (OSError, ValueError) as e:
                    ui.say(f'The key could not be read: {type(e).__name__}')
                return
            if kind not in ('agent', 'file', 'key'):
                ui.say(settings.said(self.settings, name) + ' It is used from the next scrub.')
                return
            try:
                self.judge, self.analyst, self.summariser = (
                    self.settings.agent(n) for n in ('judge', 'analyst', 'summariser'))
            except ValueError as e:
                ui.say(f'The agents are as they were: {e}')
        settings.edit(ui, self.settings, then)

    def again(self, ui, key):
        if not self.rescrub:
            ui.say('This review cannot scrub again.')
            return
        if self.shared:
            if not ui.confirm('Pull the shared scrub again?', [
                    f'It pulls {self.shared}, and opens the scrub of the list there, as it was '
                    'last read and committed (extract): nothing is read from the tracker. '
                    'What you agreed, said and sent is kept.'], yes='Pull it'):
                return
        elif not ui.confirm('Scrub the list again?', [
                'It reads every issue, and its PRs, from the tracker and GitHub again, in the '
                'background: a few minutes.'], yes='Scrub it'):
            return

        def then(results):
            self.everything = scrub.order(results)
            self.results = self.mine(self.everything)
            self.held = scrub.held(self.directory)
            self.last = scrub.last_scrub_kept(self.directory) or self.last
            self.read_hitters()
            # Scrubbed as of the day the person gave, which is now the scrub's own.
            self.own_since()
            ui.say(f'{"Pulled" if self.shared else "Scrubbed"} again: {len(results)} issues.')
        since = self.state.since or None
        ui.work('Pulling the shared scrub' if self.shared else 'Scrubbing again',
                lambda: self.rescrub(since), then)

    # The keys that cost AI.

    def ask_judge(self, ui, rs, title):
        if not self.judge:
            ui.say('No judge: choose one with S, the settings.')
            return
        why = self.judge.missing() if hasattr(self.judge, 'missing') else None
        if why:
            ui.say(why)
            return
        agent, cache = self.judge, self.directory

        def ask():
            return {r.issue.id: judge.judge(agent, r, cache) for r in rs}

        def then(found):
            self.state.judged.update(found)
            self.state.save()
            checked = sum(1 for j in found.values() if j.get('checked'))
            ui.say(f'The judge answered {len(found)}: {checked} with every line it quoted found.')
        ui.work(title, ask, then)

    def ask_summaries(self, ui, rs, title):
        if not self.summariser or not self.summaries:
            ui.say('No AI agent to summarise with: choose one with S, the settings.')
            return
        why = self.summariser.missing() if hasattr(self.summariser, 'missing') else None
        if why:
            ui.say(why)
            return
        agent, kept, work = self.summariser, self.summaries, os.path.join(self.directory,
                                                                          'summary-work')
        known = {r.issue.id: self.facts(r) for r in rs}

        def ask():
            return [(r, summary.summarise(agent, r, known[r.issue.id], kept, work)) for r in rs]

        def then(found):
            for r, s in found:
                self._summaries[r.where] = s
            cost = summary.total_cost(s for _, s in found)
            failed = sum(1 for _, s in found if s.get('failed'))
            ui.say(f'Summarised {len(found) - failed} of {len(found)}' +
                   (f', for {cost:.2f} in all' if cost else '') + '.')
        ui.work(title, ask, then)

    def many(self, ui, rs, agent, does, yes):
        """True if the person says yes to asking agent about rs, the issues of a group,
        each of which costs; one issue asks nothing, as the key on it is asked for it."""
        if len(rs) < 2 or not agent:
            return True
        return ui.confirm(f'{does} the {len(rs)} issues of this group with AI?', [
            f'{agent.name} is asked about each, one at a time, in the background; it costs, '
            'for each. It reads the issues only: nothing is sent to the tracker.'], yes=yes)

    def summarise_chosen(self, ui, key):
        rs = self.chosen(key)
        if not self.many(ui, rs, self.summariser, 'Summarise', 'Summarise them'):
            return
        self.ask_summaries(ui, rs, f'Summarising {len(rs)} issue{"" if len(rs) == 1 else "s"} '
                                   f'with {self.summariser.name if self.summariser else "AI"}')

    def summarise_recent(self, ui, key):
        rs = [r for r in self.results if self.facts(r).recent and
              (not self.summary_of(r) or self.summary_of(r).get('older') or
               self.summary_of(r).get('failed'))]
        if not rs:
            ui.say('Every recent issue has an AI summary of it as it is now.')
            return
        done = [s for s in (self.summary_of(r) for r in self.results) if s and not s.get('failed')]
        each = summary.total_cost(done) / len(done) if done else 0
        if not ui.confirm(f'Summarise {len(rs)} recent issue{"" if len(rs) == 1 else "s"} with AI?', [
                f'Each issue updated in the last {facts.RECENT_DAYS} days without a summary of it '
                f'as it is now. {self.summariser.name if self.summariser else "The agent"} is asked '
                'about each, one at a time, in the background; it costs, for each' +
                (f': about {each:.2f} each, {each * len(rs):.2f} in all, as those before cost.'
                 if each else '.')], yes='Summarise them'):
            return
        self.ask_summaries(ui, rs, f'Summarising {len(rs)} recent issues')

    def judge_chosen(self, ui, key):
        rs = self.chosen(key)
        if not self.many(ui, rs, self.judge, 'Judge', 'Ask it'):
            return
        self.ask_judge(ui, rs, f'Asking {self.judge.name if self.judge else "the judge"} about '
                               f'{len(rs)} issue{"" if len(rs) == 1 else "s"}')

    def judge_all(self, ui, key):
        rs = [r for r in self.results if r.action == 'undecided' and not self.judged(r)]
        if not rs:
            ui.say('Every issue the tree could not decide has been judged.')
            return
        if not ui.confirm(f'Ask the judge about {len(rs)} issue{"" if len(rs) == 1 else "s"}?', [
                f'The tree could not decide them. {self.judge.name if self.judge else "The judge"}'
                ' is asked about each, one at a time, in the background; it costs, for each.'],
                yes='Ask it'):
            return
        self.ask_judge(ui, rs, f'Judging {len(rs)} issues')

    def learn(self, ui, key):
        rs = [r for r in self.chosen(key) if r.issue.id in self.state.said]
        if not rs:
            ui.say('Say what an issue needs first (d): a lesson teaches the tree that.')
            return
        if not self.analyst or not self.cache or not self.library:
            ui.say('No analyst: choose one with S, the settings.')
            return
        why = self.analyst.missing() if hasattr(self.analyst, 'missing') else None
        if why:
            ui.say(why)
            return
        r = rs[0]
        said = self.state.said[r.issue.id]
        case = answers.Answer(r.issue.id, 0, said['when'], said.get('by') or 'a person',
                              [['should', said['action']]], said.get('why', ''), r.where)
        everyone = learn.said(self.cache)
        lesson = learn.Lesson(case, self.analyst, self.library, self.cache, everyone,
                              say=lambda line: None)

        def then(outcome):
            answer, wrong = outcome
            if wrong:
                ui.say(f'Its change did not pass the checks: {wrong[0][:120]}')
            elif answer.get('assessment') == 'teach':
                ui.say('Its change passed the checks, and waits for you: A.')
            else:
                ui.say(f'It changes nothing: {answer.get("why", "")[:150]}')
        ui.work(f'Teaching from {snapshot.label(r.issue.id)}, with {self.analyst.name}', lesson.run, then)


def _row(key, text, colour=''):
    return Row(key, text, colour)


# The fields of issue.txt the right-hand pane leaves out: the headline says them, or
# they are bug_scrub's own.
UNSHOWN = ('issue', 'subject', 'snapshot', 'last scrub', 'Upkeep Timestamp')
# The fields of issue.txt a person cannot change from the review: the tracker sets
# them, or they are not fields.
FIXED = ('project', 'author', 'created', 'updated', 'closed', 'parent', 'relation', 'child',
         'attachment', 'Merge Commit', 'Fixed In', 'Released In')
# The fields set by choosing one of the tracker's names, and the names: those of
# Tracker.names, or the project's ('category', 'version'), or its people.
CHOSEN = {'status': 'status', 'priority': 'priority', 'tracker': 'tracker',
          'category': 'category', 'target version': 'version', 'assigned to': 'people'}
# What an update sets each field of issue.txt in, but the custom fields.
SETS = {'status': 'status', 'priority': 'priority', 'tracker': 'tracker',
        'assigned to': 'assignee', 'category': 'category', 'target version': 'version',
        'subject': 'subject'}
# How the lines the tree's answers rest on are marked, and what is to be sent.
CITED = '▶ '
RECOMMENDED = '⇒ '


def editable(name):
    """True if a person can change the field name of issue.txt from the review: not the
    tracker's own tags where the scrub keeps its tags in a field."""
    if name == snapshot.TAGS and update.tags_row() != snapshot.TAGS:
        return False
    return name == 'subject' or name not in FIXED and name not in UNSHOWN


def edit(name):
    """The handle of a line of the right-hand pane that enter edits: the field name."""
    return ('edit', name)


def cited(r):
    """{(file, line)} of the lines the answers of result r rest on, and {(when, who)} of
    the history's entries it cites, by history.txt's lines."""
    lines, entries_cited = set(), set()
    for finding in r.findings.values():
        for step in finding.steps:
            for hit in step.evidence:
                lines.add((hit.file, hit.line))
                if hit.file == 'history.txt':
                    when, _, rest = hit.text.partition(' ')
                    entries_cited.add((when, rest.partition(': ')[0]))
    return lines, entries_cited


def recommended(u, issue):
    """{field of issue.txt: what u makes it} of the fields u changes."""
    out = {name: getattr(u, attr) for name, attr in SETS.items()}
    out.update(u.fields)
    return {name: value for name, value in out.items() if value}


def entries(files):
    """[(file, who, when, [change], [line of its notes])] of the history's entries,
    oldest first."""
    out = []
    for rel, _ in files.glob('journal/*.md'):
        body = list(files.lines(rel))
        head = body[0][2:] if body and body[0].startswith('# ') else rel
        who, _, when = head.rpartition(', ')
        changes = [text[2:] for text in body[1:] if text.startswith('- ')]
        notes = [text for text in body[1:] if not text.startswith('- ')]
        while notes and not notes[0].strip():
            notes.pop(0)
        out.append((rel, who, when, changes, notes))
    return out


def tracker_view(r, tracker, is_open=None, proposal=None, edits=False, legend=True):
    """The issue of result r as the tracker shows it: its fields, description, comments,
    history and PRs, as lines of its snapshot, those the answers rest on marked ▶; and
    what is to be sent for it, proposal, an update, at the top and on each field it
    changes, marked ⇒. With edits, enter edits each field a person can change (see
    edit). Each comment is open at first, and each entry of the history folded to a
    line, unless is_open(issue, entry, open at first) says otherwise. Without legend,
    what says how to read it, what ▶ and ⇒ mark and that enter opens an entry, is left
    out, as for qa_triage's review, which has neither."""
    files = snapshot.read(r.where)[1] if r.where else None
    if not files or not files.glob(snapshot.MAIN):
        return [f'{tracker.link(r.issue.id)}', 'Its snapshot is not here.']
    lines, cites_of = cited(r)
    is_open = is_open or (lambda issue, entry, at_first: at_first)

    def handle(name):
        return edit(name) if edits and editable(name) else None

    def mark(rel, n, text, colour='', name=None):
        if (rel, n) in lines:
            return (f'{CITED}{text}', 'unsure', handle(name) if name else None)
        return (f'  {text}', colour, handle(name) if name else None)

    def cites(rel, who, when):
        return (when, who) in cites_of or any(f == rel for f, _ in lines)

    changes = recommended(proposal, r.issue) if proposal else {}
    out = [(f'{snapshot.label(r.issue.id)} {r.issue.subject}', 'section', handle('subject'))]
    if changes.get('subject'):
        out.append((f'  {RECOMMENDED}{changes["subject"]}', 'suggest', handle('subject')))
    out += [f'  {tracker.link(r.issue.id)}']
    if legend:
        out.append(f'  {CITED.strip()} what the tree read    {RECOMMENDED.strip()} what is to '
                   'be sent' + ('; enter on a field changes it' if edits else ''))
    out.append('')
    opens = '; enter opens or closes one' if legend else ''
    if proposal and not proposal.empty():
        title = 'To send, as you changed it' if proposal.edited else \
            f'Recommended: {scrub.TITLES.get(proposal.action, proposal.action)}' \
            if proposal.action else 'To send'
        out += [(f'{RECOMMENDED}{title}', 'suggest')]
        out += [(f'{RECOMMENDED}  {line}', 'suggest')
                for line in update.describe(proposal, r.issue, update.kept_tags(r), why=True)]
        out.append('')
    for n, text in enumerate(files.lines(snapshot.MAIN), 1):
        name, _, value = text.partition(': ')
        new = changes.get(name)
        if name == update.tags_row() and proposal and proposal.tags_change():
            new = ', '.join(update.tags_after(update.kept_tags(r), proposal)) or '(none)'
        if name in UNSHOWN or not (value.strip() or new or handle(name)):
            continue
        if new and new != value:
            cite = CITED if (snapshot.MAIN, n) in lines else '  '
            out.append((f'{cite}{text}   {RECOMMENDED}{new}', 'suggest', handle(name)))
        else:
            out.append(mark(snapshot.MAIN, n, text, name=name))
    duplicate = proposal.duplicate_of if proposal else 0
    if edits or duplicate:
        out.append((f'  duplicates: {RECOMMENDED}{snapshot.label(duplicate)}, to be related' if duplicate else
                    '  duplicates: (enter names the issue it duplicates)',
                    'suggest' if duplicate else 'sure', handle('duplicates')))
    if edits:
        note = (proposal.notes.splitlines() or [''])[0] if proposal else ''
        out.append((f'  comment: {RECOMMENDED}{note[:150]}' if note else
                    '  comment: (enter writes one)', 'suggest' if note else 'sure',
                    handle('comment')))
    out += ['', ('Description', 'section')]
    out += [mark('description.md', n, text) for n, text in
            enumerate(files.lines('description.md'), 1)]
    # Newest first, as a person reads what happened since the last scrub.
    history = entries(files)[::-1]
    commented = [e for e in history if any(t.strip() for t in e[4])]
    out += ['', (f'Comments ({len(commented)}, newest first{opens})', 'section')]
    for rel, who, when, _, notes in commented:
        entry = f'comment:{rel}'
        shown = is_open(r.issue.id, entry, True)
        head = f'{"▾" if shown else "▸"} {when[:16].replace("T", " ")}  {who}'
        if not shown:
            head += ': ' + ' '.join(t.strip() for t in notes if t.strip())[:200]
        marked = cites(rel, who, when)
        out.append((f'{CITED if marked else "  "}{head}', 'unsure' if marked else 'sure',
                    (r.issue.id, entry, True)))
        if shown:
            body = list(files.lines(rel))
            at = next((n for n, t in enumerate(body, 1)
                       if n > 1 and t.strip() and not t.startswith('- ')), len(body) + 1)
            out += [mark(rel, n, f'    {text}') for n, text in enumerate(body[at - 1:], at)]
    out += ['', (f'History ({len(history)} entries, newest first{opens})', 'section')]
    for rel, who, when, said, notes in history:
        shown = is_open(r.issue.id, rel, False)
        line = f'{"▾" if shown else "▸"} {when[:16].replace("T", " ")}  {who}'
        if not shown:
            line += ': ' + '; '.join(x for x in ('; '.join(said), ' '.join(
                t.strip() for t in notes if t.strip())) if x)[:200]
        marked = cites(rel, who, when)
        out.append((f'{CITED if marked else "  "}{line}', 'unsure' if marked else 'sure',
                    (r.issue.id, rel, False)))
        if shown:
            out += [mark(rel, n, f'    {text}') for n, text in
                    enumerate(list(files.lines(rel))[1:], 2) if text.strip()]
    for rel, _ in files.glob('pr/*/pr.txt'):
        number = rel.split('/')[1]
        out += ['', (f'PR {number}: {pull(number)}', 'section')]
        out += [mark(rel, n, text) for n, text in enumerate(files.lines(rel), 1)
                if text.partition(': ')[2].strip()]
        body = list(files.lines(f'pr/{number}/body.md'))[:30] \
            if files.glob(f'pr/{number}/body.md') else []
        out += [f'    {text}' for text in body]
    return out
