"""bug_scrub review's full screen: a scrub's issues grouped as qa_triage groups jobs,
for a person to work through, and act on.

The list has a section for each thing an issue can need, the most pressing first, as
scrub.ACTIONS orders them; in each, the issues that need it for the same reason (the
same question, answered the same way) are a group, which + opens. s orders them
otherwise: by who owns them, by status, or an issue a row.

What a person says is kept with the scrub, in review.json: the issues they agree need
what the tree says (space), and those they say need something else, and what
(d): bug_scrub score and teach learn from those as from what people did on the
tracker. u makes the update the tree suggests for an issue, for the person to change
as they like; it is sent to the tracker only once they have seen it whole and said
yes, with their key, and kept in review.json as sent.
"""

import datetime
import json
import os

from triage_core import web
from triage_core.screen import Row

from . import scrub, snapshot, update
from .scrub import details

ORDERS = (('action', 'by what they need, the most pressing first'),
          ('owner', 'by who they are assigned to'),
          ('status', 'by status'),
          ('issue', 'an issue a row, the most pressing first'))
# How each section's heading, and the rows in it, are coloured.
COLOUR = {'escalate': 'urgent', 'bump': 'unsure', 'undecided': 'unsure', 'leave': 'sure'}


class State:
    """What the person said of a scrub's issues, kept in review.json beside its results."""

    def __init__(self, directory):
        self.path = os.path.join(directory, 'review.json')
        try:
            with open(self.path) as f:
                kept = json.load(f)
        except (OSError, ValueError):
            kept = {}
        self.agreed = {int(k): v for k, v in kept.get('agreed', {}).items()}
        self.said = {int(k): v for k, v in kept.get('said', {}).items()}
        self.sent = kept.get('sent', [])

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path + '.new', 'w') as f:
            json.dump({'agreed': self.agreed, 'said': self.said, 'sent': self.sent}, f, indent=1)
        os.replace(self.path + '.new', self.path)

    def sent_to(self, issue):
        return [s for s in self.sent if s.get('issue') == issue]


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


class Model:
    """What the screen shows of results, a scrub of the list name kept in directory.
    rescrub(), if given, scrubs the list again; tracker reads the tracker, and key, if
    given, lets the review change it."""

    def __init__(self, results, name, directory, tracker, rescrub=None, key=None, by=''):
        self.results, self.name, self.directory = scrub.order(results), name, directory
        self.tracker, self.rescrub, self.key, self.by = tracker, rescrub, key, by
        self.state = State(directory)
        self.order, self.open = 'action', set()
        self._names, self._users = None, None

    # What the screen asks of a model.

    def title(self):
        return f'bug_scrub review  {self.name}'

    def summary(self):
        needs = sum(1 for r in self.results if r.action != 'leave')
        return (f'{len(self.results)} issues, {needs} need something; '
                f'{dict(ORDERS)[self.order]}.')

    def status(self):
        said = len(self.state.said)
        return (f'agreed {len(self.state.agreed)} of {len(self.results)}' +
                (f', disagreed {said}' if said else '') +
                (f', sent {len(self.state.sent)}' if self.state.sent else ''))

    def sections(self):
        """[(heading, colour, [(group key, [Result])])] in the order chosen."""
        if self.order == 'issue':
            return [('By issue, the most pressing first', 'section',
                     [(('i', r.issue.id), [r]) for r in self.results])]
        if self.order == 'action':
            out = []
            for action, rs in scrub.groups(self.results):
                groups = {}
                for r in rs:
                    check = next(c for a, c, _ in r.suggestions() or [('leave', '', '')]
                                 if a == action) if r.suggestions() else ''
                    where = r.findings[check].where if check in r.findings else ''
                    groups.setdefault(('g', action, check, where), []).append(r)
                out.append((f'{scrub.TITLES[action]} ({len(rs)})', COLOUR.get(action, 'section'),
                            list(groups.items())))
            return out
        by = {'owner': lambda r: r.issue.assigned or 'nobody',
              'status': lambda r: r.issue.status or '?'}[self.order]
        sections = {}
        for r in self.results:
            sections.setdefault(by(r), []).append(r)
        out = []
        for heading in sorted(sections, key=lambda h: (h == 'nobody', h.lower())):
            groups = {}
            for r in sections[heading]:
                groups.setdefault(('g', self.order, heading, r.action), []).append(r)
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
        sent = '✉' if self.state.sent_to(i.id) else ' '
        return (f'{indent}{self.box([r])}{sent}#{i.id:<6} {i.priority[:6]:<6} '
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
                                    COLOUR.get(r.action, '')))
                    continue
                first = rs[0]
                says = next((s for a, _, s in first.suggestions() if a == key[1]), first.says) \
                    if self.order == 'action' else scrub.TITLES[key[3]]
                out.append(_row(key, f'{n:>3} {self.box(rs)} {len(rs):>3} issues  {says}',
                                COLOUR.get(key[1] if self.order == 'action' else key[3], '')))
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
            lines = details(r, self.tracker)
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
                      f'    {r.says}']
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
        return title, tracker_view(r, self.tracker)

    def keys(self):
        return [('space', 'agree', self.agree), ('d', 'disagree', self.disagree),
                ('u', 'update tracker', self.update), ('o', 'open issue', self.open_issue),
                ('p', 'open PR', self.open_pr), ('c', 'copy', self.copy),
                ('s', 'sort', self.sort), ('r', 'scrub again', self.again)]

    # The keys.

    def agree(self, ui, key):
        rs = self.chosen(key)
        if all(r.issue.id in self.state.agreed for r in rs):
            for r in rs:
                self.state.agreed.pop(r.issue.id, None)
            ui.say(f'No longer agreed: {len(rs)} issue{"" if len(rs) == 1 else "s"}.')
        else:
            for r in rs:
                self.state.agreed[r.issue.id] = r.action
                self.state.said.pop(r.issue.id, None)
            ui.say(f'Agreed: {len(rs)} issue{"" if len(rs) == 1 else "s"} need'
                   f'{"s" if len(rs) == 1 else ""} what the tree says.')
        self.state.save()

    def disagree(self, ui, key):
        rs = self.chosen(key)
        options = [title for name, title in scrub.ACTIONS]
        first = rs[0]
        n = ui.choose(f'What do {"these" if len(rs) > 1 else "this"} need instead?', options,
                      chosen=next(i for i, (a, _) in enumerate(scrub.ACTIONS)
                                  if a == first.action),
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
               'bug_scrub teach learns from it.')

    def names(self):
        if self._names is None:
            self._names = self.tracker.names()
        return self._names

    def users(self):
        if self._users is None:
            self._users = update.users(self.results)
        return self._users

    def update(self, ui, key):
        if key[0] != 'i':
            ui.say('Choose an issue: an update is of one issue. + opens the group.')
            return
        r = self.result(key[1])
        u = update.propose(r)
        while True:
            options = [f'Status:       {u.status or "as it is"}',
                       f'Priority:     {u.priority or "as it is"}',
                       f'Assigned to:  {u.assignee or "as it is"}',
                       f'Duplicates:   {f"#{u.duplicate_of}" if u.duplicate_of else "no"}',
                       f'Pull request ID: {u.fields.get("Pull request ID", "as it is")}',
                       f'Comment:      {(u.notes.splitlines() or [""])[0][:60] or "none"}',
                       'Send it to the tracker', 'Cancel']
            n = ui.choose(f'Update #{r.issue.id} on the tracker', options, chosen=6, body=[
                f'{r.issue.subject}', f'The tree says: {scrub.TITLES[r.action]}: {r.says}',
                '', 'It will change:'] + update.describe(u, r.issue))
            if n is None or n == 7:
                ui.say('Nothing was sent.')
                return
            if n == 6:
                break
            self.edit(ui, u, n, r)
        if u.empty():
            ui.say('Nothing to send.')
            return
        try:
            fields, duplicate = update.payload(u, self.names(), self.users(),
                                               update.custom_fields(r))
        except ValueError as e:
            ui.say(f'Not sent: {e}')
            return
        what = update.describe(u, r.issue)
        sending = [f'PUT {self.tracker.url}/issues/{r.issue.id}.json: '
                   f'{json.dumps({"issue": fields})}'] if fields else []
        if duplicate:
            sending.insert(0, f'POST {self.tracker.url}/issues/{r.issue.id}/relations.json: '
                              f'duplicates #{duplicate}')
        if not self.key:
            copied = '\n'.join(what)
            ui.copy(copied)
            ui.say('No tracker key (REDMINE_API_KEY, or ~/.redmine_key), so nothing was sent: '
                   'the update is on the clipboard, to make by hand.')
            return
        if not ui.confirm(f'Send this to {self.tracker.url}, as you?',
                          what + ['', 'That is:'] + sending, yes='Send it'):
            ui.say('Nothing was sent.')
            return
        writer = web.Tracker(self.tracker.url, key=self.key)
        try:
            update.send(writer, u, self.names(), self.users(), update.custom_fields(r))
        except Exception as e:  # noqa: BLE001 - said, and nothing kept as sent
            ui.say(f'The tracker did not take it: {type(e).__name__}: {e}')
            return
        self.state.sent.append({'issue': r.issue.id, 'when': now(), 'by': self.by,
                                'what': what, 'action': r.action})
        self.state.save()
        ui.say(f'Sent to #{r.issue.id}. r scrubs again, to see the issue as it is now.')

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


def tracker_view(r, tracker):
    """The issue of result r as the tracker shows it: its fields, description, history
    and PRs, as lines of its snapshot; those the answers rest on marked."""
    files = snapshot.read(r.where)[1] if r.where else None
    if not files or not files.glob(snapshot.MAIN):
        return [f'{tracker.link(r.issue.id)}', 'Its snapshot is not here.']
    lines, entries = cited(r)

    def mark(rel, n, text, colour=''):
        return (f'{CITED}{text}', 'unsure') if (rel, n) in lines else (f'  {text}', colour)

    out = [(f'#{r.issue.id} {r.issue.subject}', 'section'), f'  {tracker.link(r.issue.id)}', '']
    for n, text in enumerate(files.lines(snapshot.MAIN), 1):
        name, _, value = text.partition(': ')
        if name not in UNSHOWN and value.strip():
            out.append(mark(snapshot.MAIN, n, text))
    out += ['', ('Description', 'section')]
    out += [mark('description.md', n, text) for n, text in
            enumerate(files.lines('description.md'), 1)]
    journal = [rel for rel, _ in files.glob('journal/*.md')]
    out += ['', (f'History ({len(journal)} entries)', 'section')]
    for rel in journal:
        for n, text in enumerate(files.lines(rel), 1):
            if n == 1 and text.startswith('# '):
                who, _, when = text[2:].rpartition(', ')
                head = f'{when[:16].replace("T", " ")}  {who}'
                out.append((f'{CITED}{head}', 'unsure') if (when, who) in entries
                           else (f'  {head}', 'sure'))
            elif text.strip():
                out.append(mark(rel, n, f'  {text}'))
        out.append('')
    for rel, _ in files.glob('pr/*/pr.txt'):
        number = rel.split('/')[1]
        out += [(f'PR {number}: https://github.com/ceph/ceph/pull/{number}', 'section')]
        out += [mark(rel, n, text) for n, text in enumerate(files.lines(rel), 1)
                if text.partition(': ')[2].strip()]
        body = list(files.lines(f'pr/{number}/body.md'))[:30] \
            if files.glob(f'pr/{number}/body.md') else []
        out += [f'    {text}' for text in body] + ['']
    return out
