"""The cleanup screen: choose the runs and leftovers to delete (see clean.py). It opens
from the review's Options (key o), and from `qa_triage clean` on a terminal. Clean up
and exit, also in Options, measures what qa_triage keeps and asks; the review then
ends, and cmd_review or cmd_watch deletes it all once curses has gone.
"""

import contextlib
import curses
import os
import threading
import time

from . import clean, tui, watch

HELP = '''Clean up

qa_triage keeps the job files it downloads, the output of each run, source checkouts,
the analyst's work folders, saved lookups, and the chats that Claude and Bob keep of
the AI calls made in those folders. This screen lists what you can delete, with the
size of each.

At the top are the leftovers: AI chats (made outside a run's folders), source
checkouts, the analyst's work folders, and saved lookups. Below them are the runs.
The chats made in a run's folders go with the run, and those made in a work folder go
with it.

  up, down    move
  space       tick or untick the row you are on
  a           tick everything not used for N days: the runs, and the checkouts, work
              folders and chats among the leftovers. It asks for N (30 to start with)
  s           sort the runs by date, by size, or by when they were last used
  d           delete what is ticked, after showing you what that is
  q           go back

A run that is open in this qa_triage is marked "open". You cannot tick it.
Nothing is deleted until you confirm. Your settings and keys, and qa_triage's own code,
are never deleted. Work that is not shared yet (library commits not pushed, changes
not committed, and changes waiting for your approval) is only deleted by
qa_triage clean --all --drop-unshared.'''

KEYS = 'space tick   a tick the old   s sort   d delete   ? help   q back'
# The leftovers, as rows: (key, label, whether a day limit applies to it).
LEFTOVERS = (('chats', 'AI chats', True), ('checkouts', 'Source checkouts', True),
             ('work', 'Analyst work folders', True), ('lookups', 'Saved lookups', False))
ORDERS = (('date', 'newest first'), ('size', 'biggest first'),
          ('used', 'least recently used first'))


def where_of(args):
    """Where the things are, for a review's arguments, or None."""
    from .cli import clean_where
    return clean_where(args)


def refusal(screen):
    """Why nothing may be cleaned from this review now, or None: an agent works in the
    background, here or, under watch, in any run's review (its work folder or chat
    could be deleted under it)."""
    bg = getattr(screen, 'bg', None)
    if bg and bg['thread'].is_alive():
        return (f'{screen.doing()[0].upper()}{screen.doing()[1:]} is working in the background. '
                'Stop it first (press x), or wait until it has finished.')
    watching = getattr(screen, 'watching', None)
    for run, other in (getattr(watching, 'screens', None) or {}).items():
        bg = getattr(other, 'bg', None)
        if other is not screen and bg and bg['thread'].is_alive():
            return (f'The AI is working in the background in the run {watch.short_name(run)}. '
                    'Stop it there first (press x), or wait until it has finished.')
    return None


def box(screen, title, text):
    """A box that says something, until the person presses enter."""
    screen.choose(title, ['OK'], body=text if isinstance(text, list) else [text],
                  hint=' enter or escape to close ')


def working(screen, title, thread_work, abort=False):
    """Do thread_work() on a thread, with a spinner and what it says, until it is done:
    what it returns. With abort, q or escape give up (None), and the thread is
    left to finish by itself."""
    result, said = [], ['']

    def work():
        try:
            result.append(thread_work(lambda line: said.__setitem__(0, line)))
        except Exception as e:  # noqa: BLE001 -- said to the person, in its place
            result.append(e)
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    started, tick = time.time(), 0
    try:
        while thread.is_alive():
            height, width = screen.stdscr.getmaxyx()
            screen.clear()
            screen.headline(f' {title}')
            seconds = int(time.time() - started)
            screen.put(2, 2, f'{tui.SPINNER[tick % 4]} {title}: {seconds // 60}:'
                             f'{seconds % 60:02}')
            screen.put(3, 4, said[0][:max(0, width - 6)])
            screen.put(height - 1, 0, (' q or escape to give up ' if abort else
                                       ' please wait ').ljust(width), screen.colour('foot'))
            screen.refresh()
            screen.stdscr.timeout(250)
            key = screen.key()
            tick += 1
            if abort and key in (ord('q'), 27):
                return None
            thread.join(0.01)
    finally:
        screen.stdscr.timeout(-1)
        with contextlib.suppress(curses.error):
            curses.flushinp()
    if isinstance(result[0], Exception):
        raise result[0]
    return result[0]


def measure(screen, where):
    """The Survey of what qa_triage keeps, with a spinner; None if the person gives up
    or it could not be read, and why is said."""
    try:
        found = working(screen, 'Measuring what qa_triage keeps', lambda say: clean.find(where, say),
                        abort=True)
    except Exception as e:  # noqa: BLE001 -- said in a box
        box(screen, 'Could not measure', f'{e}')
        return None
    for problem in found.problems if found else []:
        screen.flash = problem
    return found


def in_use(screen, where, lock):
    """True, with a box that says why, if another qa_triage is using the cache."""
    try:
        with clean.exclusive(lock, where.cache):
            return False
    except clean.InUse as e:
        box(screen, 'Cannot clean up now', str(e))
        return True


def ready(screen):
    """(where, lock, settings file) for the review the screen is of, or None, with the
    reason said, if nothing may be cleaned now."""
    why = refusal(screen)
    if why:
        box(screen, 'Cannot clean up now', why)
        return None
    from . import config
    args = screen.model.review.args
    where = where_of(args)
    if not where:
        box(screen, 'Cannot clean up', 'The cache is not a folder qa_triage may clean.')
        return None
    if in_use(screen, where, getattr(args, 'lock', None)):
        return None
    return where, getattr(args, 'lock', None), config.user_file()


def open_runs(screen):
    """The runs open in this process: the review's, and under watch every run's."""
    runs = set()
    watching = getattr(screen, 'watching', None)
    reviews = list(watching.reviews.values()) if watching else []
    for review in reviews + [getattr(screen.model, 'review', None)]:
        run = getattr(getattr(review, 'session', None), 'run', None)
        if run:
            runs.add(run)
    return runs


def clean_up(screen):
    """Options: Clean up. The cleanup screen, over the review."""
    got = ready(screen)
    if got:
        where, lock, _ = got
        found = measure(screen, where)
        if found:
            CleanScreen(screen, where, lock, found, open_runs(screen),
                        lambda: refusal(screen)).run()


def clean_up_and_exit(screen):
    """Options: Clean up and exit. Measure, say what goes and what stays, and ask:
    'keep' (what is not shared yet is kept), 'all' (it goes too), or None."""
    got = ready(screen)
    if not got:
        return None
    where, lock, settings_file = got
    found = measure(screen, where)
    if not found:
        return None
    return confirm_exit(screen, found, where, settings_file)


def confirm_exit(screen, found, where, settings_file):
    go, kept = clean.overview(found, where, settings_file)
    body = (['qa_triage will exit, then delete everything it keeps on this computer:', ''] +
            [f'  {line}' for line in go] + ['', 'It keeps:'] + [f'  {line}' for line in kept])
    options = ['Delete everything and exit', 'Cancel']
    if found.unshared:
        body += ['', 'Delete everything also deletes the work above that is not shared yet.']
        options.insert(0, 'Keep what is not shared yet, delete the rest, and exit')
    picked = screen.choose('Clean up and exit', options, 0, body=body,
                           hint=' ↑↓ to move, enter to choose, escape to cancel ')
    if picked is None or options[picked] == 'Cancel':
        screen.flash = 'Nothing was deleted.'
        return None
    return 'keep' if options[picked].startswith('Keep') else 'all'


class Row:
    """A line of the cleanup screen that can be chosen: kind 'leftover' or 'run', and
    its key."""

    def __init__(self, kind, key, item=None):
        self.kind, self.key, self.item = kind, key, item


class CleanScreen:
    """Choose the runs and leftovers to delete, over screen (a tui.Screen). found is the
    Survey; open is the runs that cannot be chosen; busy() says why nothing may be
    deleted now, or gives None."""

    def __init__(self, screen, where, lock, found, open=(), busy=lambda: None):
        self.s, self.where, self.lock, self.found = screen, where, lock, found
        self.open, self.busy = set(open), busy
        # What is ticked: ('leftover', key) or ('run', the run's name).
        self.ticked = set()
        self.days, self.order, self.cursor, self.top = None, 0, 0, 0
        self.freed, self.rows_at = '', {}

    # What the rows are.

    def items_of(self, key):
        """The items a leftover row stands for, limited to those not used for days days
        where it has been given and applies."""
        items = {'chats': [c for c in self.found.chats if not c.running],
                 'checkouts': self.found.checkouts, 'work': self.found.work,
                 'lookups': self.found.lookups}[key]
        limited = next(limited for k, _, limited in LEFTOVERS if k == key)
        return clean.not_used_since(items, self.days) if self.days and limited else list(items)

    def sorted_runs(self):
        runs = self.found.runs
        if self.order == 0:
            return sorted(runs, key=lambda r: (str(r.date or ''), r.name), reverse=True)
        if self.order == 1:
            return sorted(runs, key=lambda r: r.total(), reverse=True)
        return sorted(runs, key=lambda r: r.last_used())

    def rows(self):
        """[Row] in the order shown: the leftovers, then the runs."""
        return [Row('leftover', key) for key, _, _ in LEFTOVERS] + \
            [Row('run', run.name, run) for run in self.sorted_runs()]

    def selected(self):
        """[Item] that deleting would delete: the ticked leftovers, and the ticked runs."""
        items = []
        for kind, key in sorted(self.ticked):
            if kind == 'leftover':
                items += self.items_of(key)
            else:
                items += [r for r in self.found.runs if r.name == key]
        return items

    def size_of(self, items):
        return sum(i.total() for i in items)

    def tickable(self, row):
        return not (row.kind == 'run' and row.key in self.open)

    # Drawing.

    def line(self, row, width):
        mark = '[x]' if (row.kind, row.key) in self.ticked else '[ ]'
        if row.kind == 'leftover':
            label = next(label for key, label, _ in LEFTOVERS if key == row.key)
            items = self.items_of(row.key)
            count = chat_count(items) if row.key == 'chats' else str(len(items))
            oldest = f'oldest {clean.ago(min(i.last_used() for i in items))}' if items else ''
            more = f' not used for {self.days} days' if self.days and next(
                limited for key, _, limited in LEFTOVERS if key == row.key) else ''
            return f'{mark} {label:<22}{count + more:<34}{clean.size_text(self.size_of(items)):>10}  ' \
                   f'{oldest}'
        run = row.item
        date = str(run.date) if run.date else '          '
        if row.key in self.open:
            mark, used = '   ', 'open'
        else:
            used = clean.ago(run.last_used())
        return f'{mark} {run.label[:44]:<46}{date:<12}{clean.size_text(run.total()):>10}  {used}'

    def draw(self):
        s = self.s
        height, width = s.stdscr.getmaxyx()
        s.clear()
        s.headline(' Clean up: choose what to delete')
        rows = self.rows()
        self.cursor = max(0, min(self.cursor, len(rows) - 1))
        order = ORDERS[self.order]
        # The leftovers, a heading for the runs, and the runs, in the room there is.
        room = max(1, height - 6)
        heads = {0: 'Leftovers', len(LEFTOVERS): f'Runs, {order[1]} (s sorts them)'}
        lines = []
        for n, row in enumerate(rows):
            if n in heads:
                lines.append((None, heads[n]))
            lines.append((n, self.line(row, width)))
        at = next(i for i, (n, _) in enumerate(lines) if n == self.cursor)
        self.top = max(0, min(self.top, at), at - room + 1)
        self.rows_at = {}
        for y, (n, text) in enumerate(lines[self.top:self.top + room]):
            if n is None:
                s.put(2 + y, 1, text, s.colour('section') | curses.A_BOLD)
                continue
            self.rows_at[2 + y] = n
            s.put(2 + y, 1, text[:width - 2],
                  curses.A_REVERSE if n == self.cursor else curses.A_NORMAL)
        ticked = self.selected()
        total = f'{len(self.ticked)} ticked, {clean.size_text(self.size_of(ticked))}' \
            if self.ticked else 'Nothing is ticked.'
        if self.days:
            total += f'   (not used for {self.days} days)'
        s.put(height - 3, 1, total + (f'   {self.freed}' if self.freed else ''),
              s.colour('sure') | curses.A_BOLD)
        if s.flash:
            s.put(height - 2, 1, s.flash[:width - 2], s.colour('unsure'))
        s.put(height - 1, 0, f' {KEYS} '.ljust(width), s.colour('foot'))
        s.refresh()

    # Keys.

    def run(self):
        """Until the person goes back."""
        while True:
            self.draw()
            key = self.s.key()
            if self.handle(key) == 'back':
                return

    def handle(self, key):
        s = self.s
        s.flash = None
        rows = self.rows()
        page = max(1, s.stdscr.getmaxyx()[0] - 8)
        moves = {curses.KEY_DOWN: 1, curses.KEY_UP: -1, curses.KEY_NPAGE: page,
                 curses.KEY_PPAGE: -page, curses.KEY_HOME: -len(rows), curses.KEY_END: len(rows)}
        if key == curses.KEY_MOUSE:
            what, y = s.mouse(select=False)
            if what in ('up', 'down'):
                key = curses.KEY_UP if what == 'up' else curses.KEY_DOWN
            elif what in ('click', 'double', 'triple') and y in self.rows_at:
                self.cursor = self.rows_at[y]
                if what != 'click':
                    key = ord(' ')
        if key in moves:
            self.cursor = max(0, min(len(rows) - 1, self.cursor + moves[key]))
        elif key == ord(' ') and rows:
            self.tick(rows[self.cursor])
        elif key == ord('a'):
            self.tick_old()
        elif key == ord('s'):
            self.order = (self.order + 1) % len(ORDERS)
            s.flash = f'The runs are sorted {ORDERS[self.order][1]}.'
        elif key == ord('d'):
            self.delete()
        elif key == ord('?'):
            s.pager('Clean up: help', HELP.split('\n'))
        elif key in (curses.KEY_RESIZE, 12):
            s.stdscr.clear()
        elif key in (ord('q'), 27):
            return 'back'
        return None

    def tick(self, row):
        if not self.tickable(row):
            self.s.flash = 'This run is open in qa_triage now, so you cannot delete it.'
            return
        mark = (row.kind, row.key)
        self.ticked ^= {mark}

    def tick_old(self):
        """Ask how many days, then tick the runs, and the leftovers that have an age, not
        used for that long."""
        answer = self.s.ask('Tick everything not used for how many days? (30 if you leave it empty)')
        if answer is None:
            return
        try:
            days = int(answer.strip() or 30)
            if days < 0:
                raise ValueError
        except ValueError:
            self.s.flash = f'{answer.strip()!r} is not a number of days.'
            return
        self.days = days
        self.ticked = {m for m in self.ticked if m[0] != 'run'}
        for run in clean.not_used_since(self.found.runs, days):
            if run.name not in self.open:
                self.ticked.add(('run', run.name))
        for key, _, limited in LEFTOVERS:
            if limited:
                self.ticked.discard(('leftover', key))
                if self.items_of(key):
                    self.ticked.add(('leftover', key))
        self.s.flash = f'Ticked everything not used for {days} days: {len(self.ticked)} rows.'

    def describe(self):
        """[line] that say what is ticked, for the box that asks."""
        lines = []
        for kind, key in sorted(self.ticked):
            if kind == 'leftover':
                items = self.items_of(key)
                label = next(label for k, label, _ in LEFTOVERS if k == key)
                lines.append(f'{label}: {chat_count(items) if key == "chats" else len(items)}, '
                             f'{clean.size_text(self.size_of(items))}')
        runs = [r for r in self.found.runs if ('run', r.name) in self.ticked]
        if runs:
            lines.append(f'Runs: {len(runs)}, {clean.size_text(self.size_of(runs))}, with their '
                         'downloaded job files and AI chats:')
            lines += [f'  {r.label}' for r in runs[:12]]
            if len(runs) > 12:
                lines.append(f'  and {len(runs) - 12} more')
        return lines

    def delete(self):
        s = self.s
        items = self.selected()
        if not items:
            s.flash = 'Nothing is ticked. Press space to tick a row.'
            return
        why = self.busy()
        if why:
            box(s, 'Cannot delete now', why)
            return
        body = ['This will be deleted:', ''] + self.describe() + \
            ['', f'In all, {clean.size_text(self.size_of(items))}. It cannot be undone.']
        if s.choose('Delete what is ticked?', ['Yes, delete it', 'No'], 1, body=body,
                    keys=tui.YES_NO, hint=' y or n, or ↑↓ then enter; escape means no ') != 0:
            s.flash = 'Nothing was deleted.'
            return
        try:
            with clean.exclusive(self.lock, self.where.cache):
                result = working(s, 'Deleting',
                                 lambda say: clean.delete(items, self.where, say))
        except clean.InUse as e:
            box(s, 'Cannot clean up now', str(e))
            return
        self.freed = f'Freed {clean.size_text(result.freed)}.'
        self.ticked.clear()
        if result.failed or result.kept:
            box(s, 'Some things were left', [f'{what}: {why}' for what, why in result.failed] +
                list(result.kept))
        found = measure(s, self.where)
        if found:
            self.found = found
        s.flash = self.freed


def chat_count(items):
    """'Claude n, Bob n' of the chats in items."""
    return clean.chat_counts(items)


def run(where, lock, settings_file):
    """`qa_triage clean` on a terminal: the cleanup screen on its own. The exit status."""
    os.environ.setdefault('ESCDELAY', '25')

    def show(stdscr):
        screen = tui.Screen(stdscr, None)
        found = measure(screen, where)
        if found:
            CleanScreen(screen, where, lock, found).run()
    try:
        curses.wrapper(show)
    finally:
        tui.terminal(tui.MOUSE_OFF)
    return 0
