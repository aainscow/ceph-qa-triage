"""bug_scrub review's full screen: a scrub's issues grouped as qa_triage groups jobs,
for a person to work through, and act on.

The list has a section for each thing an issue can need, the most pressing first, as
scrub.ACTIONS orders them; in each, the issues that need it for the same reason (the
same question, answered the same way) are a group, which + opens. s orders them
otherwise: by who owns them, by status, or an issue a row. On a wide screen the issue
chosen is on the right, as the tracker shows it, its history folded an entry a line,
but for the entries the answers rest on, and the last.

What a person says is kept with the scrub, in review.json: the issues they agree need
what the tree says (space), and those they say need something else, and what (d):
bug_scrub score and teach learn from those, as from what people did on the tracker.
u makes the update the tree suggests for an issue, for the person to change as they
like, and W tags the issues they agreed with as scrubbed today; either is sent to the
tracker only once they have seen it whole and said yes, with their key, and kept as
sent.

The keys that cost AI are on a line of their own: j asks the judge about the issue or
group chosen, J about every issue the tree could not decide, and l teaches the tree
from an issue the person said needs something else. Nothing asks an agent by itself.
"""

import datetime
import json
import os
import re

from triage_core import web
from triage_core.screen import Row

from . import answers, judge, learn, scrub, snapshot, update
from .scrub import details

ORDERS = (('action', 'by what they need, the most pressing first'),
          ('owner', 'by who they are assigned to'),
          ('status', 'by status'),
          ('issue', 'an issue a row, the most pressing first'))
# How each section's heading, and the rows in it, are coloured.
COLOUR = {'escalate': 'urgent', 'bump': 'unsure', 'undecided': 'unsure', 'leave': 'sure'}
# What in a line is a link: a PR, an issue, or a URL; group 1 is what is linked.
PULL, ISSUE = 'https://github.com/ceph/ceph/pull/{}', 'https://tracker.ceph.com/issues/{}'
LINKS = ((re.compile(r'https?://[^\s<>"\')\]]+'), None),
         (re.compile(r'\bPR (\d+)'), PULL),
         (re.compile(r'(?<![\w/])pr/(\d+)'), PULL),
         (re.compile(r'#(\d{4,6})\b'), ISSUE),
         (re.compile(r'\b(?:duplicates|duplicated|relates|copied_to|copied_from|blocks|blocked'
                     r'|precedes|follows) (\d{4,6})\b'), ISSUE))
# A Pull request ID field, which can name several PRs.
PR_FIELD = re.compile(rf'{re.escape(snapshot.PR_FIELD)}: ')
# The history entries of an issue shown open at first: the last of them, and those the
# tree's answers rest on.
LAST_OPEN = 2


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
        self.agreed = {int(k): v for k, v in kept.get('agreed', {}).items()}
        self.said = {int(k): v for k, v in kept.get('said', {}).items()}
        self.judged = {int(k): v for k, v in kept.get('judged', {}).items()}
        self.sent = kept.get('sent', [])

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path + '.new', 'w') as f:
            json.dump({'agreed': self.agreed, 'said': self.said, 'judged': self.judged,
                       'sent': self.sent}, f, indent=1)
        os.replace(self.path + '.new', self.path)

    def sent_to(self, issue):
        return [s for s in self.sent if s.get('issue') == issue]

    def tagged(self, issue, day):
        return any(s.get('tag') == day for s in self.sent_to(issue))


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


class Model:
    """What the screen shows of results, a scrub of the list name kept in directory.
    rescrub(), if given, scrubs the list again; tracker reads the tracker, and key, if
    given, lets the review change it; judge and analyst are the AI agents, or None;
    library and cache are bug_scrub's, for lessons."""

    def __init__(self, results, name, directory, tracker, rescrub=None, key=None, by='',
                 judge=None, analyst=None, library=None, cache=None, root=None):
        self.results, self.name, self.directory = scrub.order(results), name, directory
        self.tracker, self.rescrub, self.key, self.by = tracker, rescrub, key, by
        self.judge, self.analyst, self.library, self.cache = judge, analyst, library, cache
        self.root = root
        self.state = State(directory)
        self.order, self.open = 'action', set()
        # The history entries opened, and closed, by the person: (issue, entry).
        self.opened, self.closed = set(), set()
        self._names, self._users = None, None

    # What the screen asks of a model.

    def title(self):
        return f'bug_scrub review  {self.name}'

    def summary(self):
        needs = sum(1 for r in self.results if self.action_of(r) != 'leave')
        return (f'{len(self.results)} issues, {needs} need something; '
                f'{dict(ORDERS)[self.order]}.')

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

    def issue_text(self, r, indent=''):
        i = r.issue
        mark = '✉' if self.state.sent_to(i.id) else '◆' if self.judged(r) else ' '
        return (f'{indent}{self.box([r])}{mark}#{i.id:<6} {i.priority[:6]:<6} '
                f'{i.status[:16]:<16} {i.subject}')

    def rows(self):
        out = []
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
        return [self.result(key[1])] if key[0] == 'i' else self.group(key)

    def toggle(self, key, open_it):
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
        if not rs:
            return ['Nothing to show.']
        if key[0] == 'i':
            r = rs[0]
            lines = judge.lines(self.judged(r)) + details(r, self.tracker)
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
            lines += [f'#{r.issue.id} {r.issue.priority}, {r.issue.status}: {r.issue.subject}',
                      f'    {self.says_of(r, self.action_of(r))}']
        return lines + ['', f'The first one\'s snapshot: {first.where}']

    def side(self, key):
        """The right-hand pane: the issue chosen, or a group's first, as the tracker shows
        it, from its snapshot, with the lines the tree's answers rest on marked."""
        rs = self.chosen(key)
        if not rs:
            return 'The tracker', ['Nothing chosen.']
        r = rs[0]
        title = f'#{r.issue.id} on the tracker' + \
            (f', the first of {len(rs)}' if len(rs) > 1 else '') + \
            (', as it was when sent to' if self.state.sent_to(r.issue.id) else '')
        return title, tracker_view(r, self.tracker, self.is_open, self.proposal(r))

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
        u = update.propose(r)
        if judged and judged.get('duplicate') and not u.duplicate_of:
            u.duplicate_of = int(judged['duplicate'])
        return u

    def is_open(self, issue, entry, cited_entry, last):
        """True if a history entry is shown whole: the person opened it, or it is one the
        answers rest on or one of the last, and they did not close it."""
        if (issue, entry) in self.opened:
            return True
        if (issue, entry) in self.closed:
            return False
        return cited_entry or last

    def fold(self, key, fold, open_it):
        """Open or close a history entry of the right-hand pane, (issue, entry)."""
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
        for regex, url in LINKS:
            for m in regex.finditer(text):
                if url is None:
                    add(*m.span(), m.group(0))
                else:
                    add(*m.span(1), url.format(m.group(1)))
        field = PR_FIELD.search(text)
        if field:
            for m in re.finditer(r'\d+', text[field.end():]):
                add(field.end() + m.start(), field.end() + m.end(), PULL.format(m.group(0)))
        return sorted(out)

    def keys(self):
        return [('space', 'agree', self.agree), ('d', 'disagree', self.disagree),
                ('u', 'update tracker', self.update), ('W', 'tag agreed as scrubbed',
                                                       self.tag_agreed),
                ('o', 'open in browser', self.open_issue),
                ('p', 'open PR in browser', self.open_pr),
                ('c', 'copy', self.copy), ('s', 'sort', self.sort),
                ('A', 'approve lessons', self.approvals), ('r', 'scrub again', self.again)]

    def costly_keys(self):
        return [('j', 'judge', self.judge_chosen), ('J', 'judge all undecided', self.judge_all),
                ('l', 'learn from your disagreement', self.learn)]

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
            self._users = update.users(self.results)
        return self._users

    def writer(self):
        return web.Tracker(self.tracker.url, key=self.key)

    def update(self, ui, key):
        if key[0] != 'i':
            ui.say('Choose an issue: an update is of one issue. + opens the group.')
            return
        r = self.result(key[1])
        u = self.proposal(r) or update.Update(r.issue.id, tag=update.today())
        i = r.issue

        def change(now, new):
            """What a field is, and what the update makes it, or that it stays."""
            return f'{now or "(none)"} -> {new}' if new and new != now else \
                f'{now or "(none)"}, as it is'
        while True:
            pr_now = next((f.get('value') for f in update.raw(r.where).get('custom_fields', [])
                           if f.get('name') == snapshot.PR_FIELD), '') if r.where else ''
            options = [f'Status:          {change(i.status, u.status)}',
                       f'Priority:        {change(i.priority, u.priority)}',
                       f'Assigned to:     {change(i.assigned, u.assignee)}',
                       f'Duplicates:      {f"#{u.duplicate_of} (a relation added)" if u.duplicate_of else "no relation added"}',
                       f'Pull request ID: {change(pr_now, u.fields.get(snapshot.PR_FIELD))}',
                       f'Comment:         {(u.notes.splitlines() or [""])[0][:60] or "none"}',
                       f'Tag as scrubbed: {f"yes, scrubbed-{u.tag}" if u.tag else "no"}',
                       'Send it to the tracker', 'Cancel']
            n = ui.choose(f'Update #{r.issue.id} on the tracker: what each field becomes', options,
                          chosen=7, body=[f'{i.subject}',
                                          f'Why: {scrub.TITLES[r.action]}: {r.says}'])
            if n is None or n == 8:
                ui.say('Nothing was sent.')
                return
            if n == 7:
                break
            if n == 6:
                u.tag = '' if u.tag else update.today()
                continue
            self.edit(ui, u, n, r)
        self.send(ui, r, u)

    def send(self, ui, r, u):
        """Send u, of r's issue, once the person has seen it whole and said yes."""
        if u.empty():
            ui.say('Nothing to send.')
            return False
        try:
            # Its tags as its snapshot has them: sent, they are as the tracker has them then.
            fields, duplicate = update.payload(u, self.names(), self.users(),
                                               update.custom_fields(r), update.snapshot_tags(r))
        except ValueError as e:
            ui.say(f'Not sent: {e}')
            return False
        what = update.describe(u, r.issue)
        if not self.key:
            ui.copy('\n'.join(what))
            ui.say('No tracker key (REDMINE_API_KEY, or ~/.redmine_key), so nothing was sent: '
                   'the update is on the clipboard, to make by hand.')
            return False
        sending = [f'PUT {self.tracker.url}/issues/{r.issue.id}.json: '
                   f'{json.dumps({"issue": fields})}'] if fields else []
        if duplicate:
            sending.insert(0, f'POST {self.tracker.url}/issues/{r.issue.id}/relations.json: '
                              f'duplicates #{duplicate}')
        if not ui.confirm(f'Send this to {self.tracker.url}, as you?',
                          what + ['', 'That is:'] + sending, yes='Send it'):
            ui.say('Nothing was sent.')
            return False
        try:
            update.send(self.writer(), u, self.names(), self.users(), update.custom_fields(r))
        except Exception as e:  # noqa: BLE001 - said, and nothing kept as sent
            ui.say(f'The tracker did not take it: {type(e).__name__}: {e}')
            return False
        self.state.sent.append({'issue': r.issue.id, 'when': now(), 'by': self.by,
                                'what': what, 'action': r.action, 'tag': u.tag})
        self.state.save()
        ui.say(f'Sent to #{r.issue.id}. r scrubs again, to see the issue as it is now.')
        return True

    def tag_agreed(self, ui, key):
        """Tag every issue the person agreed with as scrubbed today, mailing no one."""
        day = update.today()
        todo = [r for r in self.results if r.issue.id in self.state.agreed and
                not self.state.tagged(r.issue.id, day)]
        if not todo:
            ui.say('No issue you agreed with is waiting to be tagged as scrubbed today.')
            return
        if not self.key:
            ui.say('No tracker key (REDMINE_API_KEY, or ~/.redmine_key), so nothing can be tagged.')
            return
        shown = [f'#{r.issue.id} {r.issue.subject}' for r in todo]
        if not ui.confirm(f'Tag {len(todo)} issue{"" if len(todo) == 1 else "s"} you agreed with as '
                          f'scrubbed-{day}?', [
                              f'Each gets scrubbed-{day} in {update.TAGS}, in place of any '
                              'scrubbed tag it had; its other tags stay. The tracker mails no '
                              'one of it.', ''] + shown, yes='Tag them'):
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

    def edit(self, ui, u, n, r):
        """Change field n of the update u, as the person says."""
        names = self.names()
        if n == 0:
            statuses = ['as it is'] + sorted(str(s) for s in names.get('status', {}).values())
            got = ui.choose('Status', statuses, chosen=statuses.index(u.status)
                            if u.status in statuses else 0)
            if got is not None:
                u.status = '' if got == 0 else statuses[got]
        elif n == 1:
            levels = ['as it is'] + list(update.PRIORITIES)
            got = ui.choose('Priority', levels, chosen=levels.index(u.priority)
                            if u.priority in levels else 0)
            if got is not None:
                u.priority = '' if got == 0 else levels[got]
        elif n == 2:
            people = ['as it is'] + sorted(set(self.users().values()))
            got = ui.choose('Assign to', people, chosen=people.index(u.assignee)
                            if u.assignee in people else 0,
                            body=['People these issues name; to assign anyone else, do it on '
                                  'the tracker.'])
            if got is not None:
                u.assignee = '' if got == 0 else people[got]
        elif n == 3:
            got = ui.ask('The issue it duplicates (its number; empty for none)',
                         str(u.duplicate_of or ''))
            if got is not None:
                u.duplicate_of = int(got) if got.strip().isdigit() else 0
        elif n == 4:
            got = ui.ask('Its Pull request ID (empty to leave it as it is)',
                         u.fields.get('Pull request ID', ''))
            if got is not None:
                u.fields = {'Pull request ID': got.strip()} if got.strip() else {}
        elif n == 5:
            got = ui.ask('The comment (empty for none)', u.notes)
            if got is not None:
                u.notes = got.strip()

    def open_issue(self, ui, key):
        ui.open_url(self.tracker.link(self.chosen(key)[0].issue.id))

    def open_pr(self, ui, key):
        r = self.chosen(key)[0]
        files = r.where and os.path.isdir(os.path.join(r.where, 'pr'))
        numbers = sorted(os.listdir(os.path.join(r.where, 'pr'))) if files else []
        if not numbers:
            ui.say(f'#{r.issue.id} names no PR.')
            return
        ui.open_url(f'https://github.com/ceph/ceph/pull/{numbers[-1]}')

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

    def again(self, ui, key):
        if not self.rescrub:
            ui.say('This review cannot scrub again.')
            return
        if not ui.confirm('Scrub the list again?', [
                'It reads every issue, and its PRs, from the tracker and GitHub again, in the '
                'background: a few minutes.'], yes='Scrub it'):
            return

        def then(results):
            self.results = scrub.order(results)
            ui.say(f'Scrubbed again: {len(results)} issues.')
        ui.work('Scrubbing again', self.rescrub, then)

    # The keys that cost AI.

    def ask_judge(self, ui, rs, title):
        if not self.judge:
            ui.say('No judge: give one with --judge, or $BUG_SCRUB_JUDGE.')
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

    def judge_chosen(self, ui, key):
        rs = self.chosen(key)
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
            ui.say('No analyst: give one with --analyst, or $BUG_SCRUB_ANALYST.')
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
        ui.work(f'Teaching from #{r.issue.id}, with {self.analyst.name}', lesson.run, then)


def _row(key, text, colour=''):
    return Row(key, text, colour)


# The fields of issue.txt the right-hand pane leaves out: the headline says them, or
# they are bug_scrub's own.
UNSHOWN = ('issue', 'subject', 'snapshot', 'last scrub', 'Upkeep Timestamp')
# How the lines the tree's answers rest on are marked.
CITED = '▶ '


def cited(r):
    """{(file, line)} of the lines the answers of result r rest on, and {(when, who)} of
    the history's entries it cites, by history.txt's lines."""
    lines, entries = set(), set()
    for finding in r.findings.values():
        for step in finding.steps:
            for hit in step.evidence:
                lines.add((hit.file, hit.line))
                if hit.file == 'history.txt':
                    when, _, rest = hit.text.partition(' ')
                    entries.add((when, rest.partition(': ')[0]))
    return lines, entries


RECOMMENDED = '⇒ '


def recommended(u, issue):
    """{field of issue.txt: what u makes it} of the fields u changes."""
    out = {'status': u.status, 'priority': u.priority, 'assigned to': u.assignee}
    out.update(u.fields)
    return {name: value for name, value in out.items() if value}


def tracker_view(r, tracker, is_open=None, proposal=None, legend=True):
    """The issue of result r as the tracker shows it: its fields, description, history
    and PRs, as lines of its snapshot, those the answers rest on marked ▶; and what is
    recommended for it, proposal, an update, at the top and on each field it changes,
    marked ⇒. Each entry of the history is a block that folds to a line, open if
    is_open(issue, entry, whether the answers rest on it, whether it is one of the
    last) says so. Without legend, what says how to read it, what ▶ and ⇒ mark and
    that enter opens an entry, is left out, as for qa_triage's review, which has
    neither."""
    files = snapshot.read(r.where)[1] if r.where else None
    if not files or not files.glob(snapshot.MAIN):
        return [f'{tracker.link(r.issue.id)}', 'Its snapshot is not here.']
    lines, entries = cited(r)
    is_open = is_open or (lambda issue, entry, cites, last: True)

    def mark(rel, n, text, colour=''):
        return (f'{CITED}{text}', 'unsure') if (rel, n) in lines else (f'  {text}', colour)

    out = [(f'#{r.issue.id} {r.issue.subject}', 'section'), f'  {tracker.link(r.issue.id)}'] + \
        ([f'  {CITED.strip()} what the tree read    {RECOMMENDED.strip()} what it recommends']
         if legend else []) + ['']
    changes = recommended(proposal, r.issue) if proposal else {}
    if proposal and not proposal.empty():
        title = scrub.TITLES.get(proposal.action, proposal.action)
        out += [(f'{RECOMMENDED}Recommended: {title}', 'suggest')]
        out += [(f'{RECOMMENDED}  {line}', 'suggest') for line in update.describe(proposal, r.issue)]
        out.append('')
    shown = set()
    for n, text in enumerate(files.lines(snapshot.MAIN), 1):
        name, _, value = text.partition(': ')
        new = changes.get(name)
        if name == update.TAGS and proposal and proposal.tag:
            new = update.tagged(value, proposal.tag)
        if name in UNSHOWN or not (value.strip() or new):
            continue
        shown.add(name)
        if new and new != value:
            cite = CITED if (snapshot.MAIN, n) in lines else '  '
            out.append((f'{cite}{text}   {RECOMMENDED}{new}', 'suggest'))
        else:
            out.append(mark(snapshot.MAIN, n, text))
    if proposal and proposal.duplicate_of:
        out.append((f'  relation: duplicates {proposal.duplicate_of}   {RECOMMENDED}to be added',
                    'suggest'))
    out += ['', ('Description', 'section')]
    out += [mark('description.md', n, text) for n, text in
            enumerate(files.lines('description.md'), 1)]
    journal = [rel for rel, _ in files.glob('journal/*.md')]
    out += ['', (f'History ({len(journal)} entries' +
                 ('; enter opens or closes one)' if legend else ')'), 'section')]
    for i, rel in enumerate(journal):
        body = list(files.lines(rel))
        head = body[0][2:] if body and body[0].startswith('# ') else rel
        who, _, when = head.rpartition(', ')
        cites = (when, who) in entries or any((rel, n) in lines for n in range(1, len(body) + 1))
        last = i >= len(journal) - LAST_OPEN
        shown = is_open(r.issue.id, rel, cites, last)
        said = '; '.join(text[2:] for text in body[1:] if text.startswith('- '))
        notes = ' '.join(text for text in body[1:] if text.strip() and not text.startswith('- '))
        line = f'{"▾" if shown else "▸"} {when[:16].replace("T", " ")}  {who}'
        if not shown:
            line += ': ' + '; '.join(x for x in (said, notes) if x)[:200]
        out.append((f'{CITED if cites else "  "}{line}', 'unsure' if cites else 'sure',
                    (r.issue.id, rel, cites or last)))
        if shown:
            out += [mark(rel, n, f'    {text}') for n, text in enumerate(body[1:], 2)
                    if text.strip()]
    for rel, _ in files.glob('pr/*/pr.txt'):
        number = rel.split('/')[1]
        out += ['', (f'PR {number}: https://github.com/ceph/ceph/pull/{number}', 'section')]
        out += [mark(rel, n, text) for n, text in enumerate(files.lines(rel), 1)
                if text.partition(': ')[2].strip()]
        body = list(files.lines(f'pr/{number}/body.md'))[:30] \
            if files.glob(f'pr/{number}/body.md') else []
        out += [f'    {text}' for text in body]
    return out
