"""A full-screen review, in curses, laid out as qa_triage's: a headline, a list of what
was decided in sections and groups, a pane below with the details of what is chosen,
a status line, and the keys along the bottom; and boxes that ask the person.

The domain's model says what there is, and what its keys do; this draws it and reads
the keys. A model has:

    title()          the headline's text
    summary()        the line under it
    rows()           [Row]: a heading's key is None; a group's or an item's is anything
                     the model knows it by
    detail(key)      [line] for the pane, of the row whose key it is
    toggle(key, open)  open a group (open True), close it (False) or either (None); the
                     key to choose then, or None for an item, whose details enter shows
    keys()           [(key, what it does, do)]: do(ui, key) acts on the row chosen, and
                     can ask the person through ui (say, ask, choose, confirm, pager,
                     work, open_url)
    status()         what the status line ends with

and, if it has one, a pane on the right that shows the item itself, as its own
source shows it, such as a tracker issue, beside the list and the details:

    side(key)        (title, [line]) of the row whose key it is

A line of a pane is text, or (text, colour), one of COLOURS.

The screen's own keys move about (the arrows, page keys, home and end), open and
close groups (+ - and enter), give the keys to the details and the right-hand pane in
turn (tab), show or hide that pane (v), help (?) and quit (q).
"""

import contextlib
import curses
import subprocess
import sys
import textwrap
import threading
import time
from dataclasses import dataclass

SPINNER = '|/-\\'
COLOURS = (('head', curses.COLOR_WHITE, curses.COLOR_BLUE),
           ('section', curses.COLOR_CYAN, -1),
           ('sure', curses.COLOR_GREEN, -1),
           ('unsure', curses.COLOR_YELLOW, -1),
           ('urgent', curses.COLOR_RED, -1),
           ('foot', curses.COLOR_BLACK, curses.COLOR_CYAN),
           ('warning', curses.COLOR_WHITE, curses.COLOR_RED))
# The list has at least this many rows, and the pane what is left.
LIST_ROWS = 6
DIALOG_WIDTH = 90
# The right-hand pane is shown on a screen at least this wide, in this share of it.
SIDE_WIDTH, SIDE_SHARE = 110, 45
OWN_KEYS = (('↑↓', 'move'), ('+ -', 'open, close'), ('enter', 'details'), ('tab', 'panes'),
            ('?', 'help'), ('q', 'quit'))
SIDE_KEYS = (('v', 'right pane'),)


@dataclass
class Row:
    key: object
    text: str
    # A colour of COLOURS, or '' for the terminal's own.
    colour: str = ''
    bold: bool = False


def codes_of(name):
    """The codes getch gives for a key named as the model's keys name them: a letter or
    a symbol, or space."""
    if name == 'space':
        return (ord(' '),)
    return (ord(name),) if len(name) == 1 else ()


def wrap(lines, width):
    """lines, each wrapped to width, its indent kept on the lines it wraps to."""
    return [text for text, _ in coloured(lines, width)]


def coloured(lines, width):
    """[(text, colour)] of lines, each text or (text, colour), wrapped to width, its
    indent kept on the lines it wraps to, and its colour on each."""
    out = []
    for line in lines:
        text, colour = line if isinstance(line, tuple) else (line, '')
        text = str(text).rstrip()
        indent = len(text) - len(text.lstrip(' '))
        out += [(piece, colour) for piece in textwrap.wrap(
            text, max(10, width), subsequent_indent=' ' * (indent + 2), break_on_hyphens=False,
            drop_whitespace=True) or ['']]
    return out


def open_url(url):
    """Open url in the person's browser."""
    command = 'open' if sys.platform == 'darwin' else 'xdg-open'
    with contextlib.suppress(OSError):
        subprocess.Popen([command, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def copy(text):
    """Put text on the clipboard; True if it could."""
    for command in (['pbcopy'], ['wl-copy'], ['xclip', '-selection', 'clipboard']):
        try:
            subprocess.run(command, input=text, text=True, check=True, timeout=10)
            return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


class Screen:
    """The review's screen over stdscr, of model; warning, if given, ends the headline
    on red, as qa_triage's says that AI can make mistakes."""

    def __init__(self, stdscr, model, warning=''):
        self.stdscr, self.model, self.warning = stdscr, model, warning
        # Where the keys go: the list, the details below it, or the right-hand pane.
        self.selected, self.top, self.pane_top, self.focus = 0, 0, 0, 'list'
        self.side_top, self.side_on, self.side_for = 0, hasattr(model, 'side'), None
        self.flash, self.tick, self.bg, self.done = None, 0, None, False
        self.colours = {}

    # Drawing.

    def start(self):
        with contextlib.suppress(curses.error):
            curses.curs_set(0)
        if curses.has_colors():
            curses.start_color()
            with contextlib.suppress(curses.error):
                curses.use_default_colors()
            for n, (name, fg, bg) in enumerate(COLOURS, 1):
                with contextlib.suppress(curses.error):
                    curses.init_pair(n, fg, bg)
                    self.colours[name] = curses.color_pair(n)
        self.stdscr.keypad(True)
        self.stdscr.timeout(250)

    def colour(self, name):
        return self.colours.get(name, curses.A_NORMAL)

    def put(self, y, x, text, attr=curses.A_NORMAL, window=None, room=None):
        """text at y, x, cut at the window's edge, or after room columns."""
        window = window or self.stdscr
        height, width = window.getmaxyx()
        if 0 <= y < height and 0 <= x < width:
            n = max(0, width - x - (1 if y == height - 1 else 0))
            with contextlib.suppress(curses.error):
                window.addnstr(y, x, text, n if room is None else min(n, room), attr)

    def side_shown(self, width):
        """True if the right-hand pane is shown, on a screen width wide."""
        return self.side_on and hasattr(self.model, 'side') and width >= SIDE_WIDTH

    def keys_of_rows(self, rows):
        return [row.key for row in rows if row.key is not None]

    def chosen(self, rows=None):
        """The key of the row chosen, or None."""
        keys = self.keys_of_rows(rows if rows is not None else self.model.rows())
        if not keys:
            return None
        self.selected = max(0, min(self.selected, len(keys) - 1))
        return keys[self.selected]

    def select(self, key):
        keys = self.keys_of_rows(self.model.rows())
        if key in keys:
            self.selected = keys.index(key)

    def footer(self, width):
        """The keys along the bottom, as lines of [(text, attr)]."""
        keys = [(key, what) for key, what, _ in self.model.keys()] + list(OWN_KEYS) + \
            (list(SIDE_KEYS) if hasattr(self.model, 'side') else [])
        foot, lines, line, used = self.colour('foot'), [], [], 0
        for key, what in keys:
            size = len(key) + len(what) + 3
            if used + size > width - 1 and line:
                lines.append(line)
                line, used = [], 0
            if line:
                line.append(('│', foot))
                used += 1
            line += [(f' {key}', foot | curses.A_BOLD), (f' {what} ', foot)]
            used += size
        return lines + ([line] if line else [])

    def draw(self):
        self.stdscr.erase()
        height, width = self.stdscr.getmaxyx()
        room = max(0, width - len(self.warning))
        self.put(0, 0, f' {self.model.title()} '[:room].ljust(room),
                 self.colour('head') | curses.A_BOLD)
        if self.warning:
            self.put(0, room, self.warning[:width], self.colour('warning') | curses.A_BOLD)
        self.put(1, 0, f' {self.model.summary()}'[:width])
        foot = self.footer(width)
        status = height - len(foot) - 1
        rows = self.model.rows()
        key = self.chosen(rows)
        side = self.side_shown(width)
        if not side and self.focus == 'side':
            self.focus = 'list'
        # The list and the details on the left, and the right-hand pane on the rest.
        left = width - width * SIDE_SHARE // 100 if side else width
        list_height = max(LIST_ROWS, (status - 3) // 2)
        at = next((i for i, row in enumerate(rows) if row.key == key and key is not None), 0)
        if at < self.top:
            self.top = at
        elif at >= self.top + list_height:
            self.top = at - list_height + 1
        self.top = max(0, min(self.top, max(0, len(rows) - list_height)))
        for i, row in enumerate(rows[self.top:self.top + list_height]):
            y = 2 + i
            if row.key is None:
                self.put(y, 1, row.text, self.colour(row.colour or 'section') | curses.A_BOLD,
                         room=left - 1)
            elif row.key == key:
                attr = (self.colour(row.colour) | curses.A_BOLD) if self.focus != 'list' \
                    else curses.A_REVERSE
                self.put(y, 0, f'>{row.text}'[:left].ljust(left) if self.focus == 'list'
                         else f'>{row.text}', attr, room=left)
            else:
                self.put(y, 0, f' {row.text}',
                         self.colour(row.colour) | (curses.A_BOLD if row.bold else 0), room=left)
        y = 2 + list_height
        self.put(y, 0, '─' * left, self.colour('section'))
        pane = max(1, status - y - 1)
        lines = coloured(self.model.detail(key) if key is not None else
                         ['Nothing to show.'], left - 2)
        self.pane_top = max(0, min(self.pane_top, len(lines) - pane))
        for i, (line, colour) in enumerate(lines[self.pane_top:self.pane_top + pane]):
            self.put(y + 1 + i, 1, line, self.colour(colour), room=left - 1)
        if self.focus == 'pane':
            self.put(y, 0, f'> lines {self.pane_top + 1}-{min(self.pane_top + pane, len(lines))}'
                           f' of {len(lines)}: the keys scroll it; tab goes on '[:left]
                     .ljust(left), curses.A_REVERSE | curses.A_BOLD, room=left)
        elif len(lines) > pane:
            self.put(y, 2, f' lines 1-{pane} of {len(lines)}: tab scrolls it ',
                     self.colour('section') | curses.A_BOLD, room=left - 2)
        if side:
            self.draw_side(key, left, width, status)
        said = self.flash or ''
        if self.bg:
            seconds = int(time.time() - self.bg['started'])
            said = f'{SPINNER[self.tick % 4]} {self.bg["title"]}, {seconds // 60}:' \
                   f'{seconds % 60:02}' + (f'; {said}' if said else '')
        end = f' {self.model.status()} '
        self.put(status, 0, f' {said}'[:max(0, width - len(end) - 1)],
                 curses.A_BOLD if said else curses.A_NORMAL)
        self.put(status, max(0, width - len(end) - 1), end, self.colour('section'))
        for i, pieces in enumerate(foot):
            self.put(status + 1 + i, 0, ' ' * width, self.colour('foot'))
            x = 0
            for text, attr in pieces:
                self.put(status + 1 + i, x, text, attr)
                x += len(text)
        self.stdscr.refresh()
        self.tick += 1
        self.pane_rows = pane

    def draw_side(self, key, left, width, status):
        """The right-hand pane: what the model's side says of the row chosen, from
        column left + 1, down to the status line."""
        for y in range(2, status):
            self.put(y, left, '│', self.colour('section'))
        x, room = left + 2, width - left - 3
        title, lines = self.model.side(key) if key is not None else ('', ['Nothing chosen.'])
        if self.side_for != key:
            # A row chosen anew shows its item from the top.
            self.side_for, self.side_top = key, 0
        lines = coloured(lines, room)
        rows = max(1, status - 3)
        self.side_top = max(0, min(self.side_top, len(lines) - rows))
        if self.focus == 'side':
            heading = (f'> {title}: lines {self.side_top + 1}-'
                       f'{min(self.side_top + rows, len(lines))} of {len(lines)}; the keys '
                       'scroll it, tab goes on ')
            self.put(2, left + 1, heading[:width - left - 1].ljust(width - left - 1),
                     curses.A_REVERSE | curses.A_BOLD)
        else:
            self.put(2, x, f' {title} ' + (f'({len(lines)} lines; tab scrolls it) '
                                          if len(lines) > rows else ''),
                     self.colour('section') | curses.A_BOLD, room=room)
        for i, (line, colour) in enumerate(lines[self.side_top:self.side_top + rows]):
            self.put(3 + i, x, line, self.colour(colour), room=room)

    # Keys.

    def key(self, window=None):
        return (window or self.stdscr).getch()

    def handle(self, code):
        """Do what the key code says; False to quit."""
        if code == -1:
            return True
        self.flash = None
        rows = self.model.rows()
        keys = self.keys_of_rows(rows)
        key = self.chosen(rows)
        width = self.stdscr.getmaxyx()[1]
        step = {curses.KEY_UP: -1, curses.KEY_DOWN: 1, ord('k'): -1, ord('j'): 1,
                curses.KEY_PPAGE: -10, curses.KEY_NPAGE: 10}.get(code)
        if step is not None:
            if self.focus == 'pane':
                self.pane_top = max(0, self.pane_top + step)
            elif self.focus == 'side':
                self.side_top = max(0, self.side_top + step)
            else:
                self.selected = max(0, min(len(keys) - 1, self.selected + step))
                self.pane_top = 0
        elif code in (curses.KEY_HOME, ord('g')):
            if self.focus == 'side':
                self.side_top = 0
            else:
                self.selected, self.pane_top = 0, 0
        elif code in (curses.KEY_END, ord('G')):
            if self.focus == 'side':
                self.side_top = 1 << 30
            else:
                self.selected, self.pane_top = max(0, len(keys) - 1), 0
        elif code == 9:
            # The list, the details, then the right-hand pane if it is shown.
            order = ['list', 'pane'] + (['side'] if self.side_shown(width) else [])
            self.focus = order[(order.index(self.focus) + 1) % len(order)] \
                if self.focus in order else 'list'
        elif code == ord('v') and hasattr(self.model, 'side'):
            self.side_on = not self.side_on
            if self.side_on and not self.side_shown(width):
                self.say(f'The right-hand pane needs a screen {SIDE_WIDTH} columns wide; this '
                         f'one is {width}.')
            elif not self.side_on and self.focus == 'side':
                self.focus = 'list'
        elif code in (ord('+'), ord('-'), curses.KEY_RIGHT, curses.KEY_LEFT) and key is not None:
            then = self.model.toggle(key, code in (ord('+'), curses.KEY_RIGHT))
            self.select(then if then is not None else key)
        elif code in (10, 13, curses.KEY_ENTER) and key is not None:
            then = self.model.toggle(key, None)
            if then is None:
                self.focus = 'pane'
            else:
                self.select(then)
        elif code == ord('?'):
            self.pager('Help', self.help())
        elif code in (ord('q'), 27):
            return False
        else:
            for name, _, do in self.model.keys():
                if code in codes_of(name):
                    if key is None:
                        self.say('Nothing is chosen.')
                    else:
                        do(self, key)
                    break
        return True

    def help(self):
        out = ['The list shows what was decided, in sections, each of groups that need the',
               'same thing for the same reason; + opens a group, - closes it, and enter shows',
               'the details of what is chosen in the pane below. On a wide screen, the pane on',
               'the right shows the item itself, with the lines the answers rest on marked; v',
               'hides or shows it. tab gives the keys to the details, then the right-hand pane,',
               'then the list again.', '', 'Keys:']
        out += [f'  {key:6} {what}' for key, what, _ in self.model.keys()]
        out += [f'  {key:6} {what}' for key, what in OWN_KEYS]
        out += [f'  {key:6} {what}' for key, what in SIDE_KEYS] \
            if hasattr(self.model, 'side') else []
        return out

    def run(self):
        """Draw, read a key, do it, until the person quits."""
        self.start()
        while not self.done:
            self.finish_work()
            self.draw()
            if not self.handle(self.key()):
                return

    # What the model's keys ask the person through.

    def say(self, text):
        """Say text on the status line, until the next key."""
        self.flash = text

    def dialog(self, h, w):
        height, width = self.stdscr.getmaxyx()
        h, w = max(3, min(height - 2, h)), max(10, min(width - 2, w))
        box = curses.newwin(h, w, max(0, (height - h) // 2), max(0, (width - w) // 2))
        box.keypad(True)
        return box

    def close_dialog(self, box):
        del box
        self.stdscr.touchwin()
        self.stdscr.refresh()

    def ask(self, question, text=''):
        """A line the person types, starting from text, in a box; None for escape."""
        w = min(self.stdscr.getmaxyx()[1] - 2, DIALOG_WIDTH)
        heading = wrap([question], w - 4)
        box = self.dialog(len(heading) + 5, w)
        h, w = box.getmaxyx()
        room = w - 6
        with contextlib.suppress(curses.error):
            curses.curs_set(1)
        try:
            while True:
                box.erase()
                box.border()
                for i, line in enumerate(heading[:max(1, h - 5)]):
                    self.put(1 + i, 2, line, curses.A_BOLD, box)
                field = min(len(heading), h - 5) + 2
                shown = text[-room:]
                self.put(field, 2, f' {shown.ljust(room)} ', curses.A_REVERSE, box)
                self.put(h - 1, 2, ' enter answers, escape cancels ', curses.A_NORMAL, box)
                with contextlib.suppress(curses.error):
                    box.move(field, 3 + len(shown))
                box.refresh()
                try:
                    code = box.get_wch()
                except curses.error:
                    continue
                if code in ('\n', '\r', curses.KEY_ENTER, 10, 13):
                    return text
                if code in ('\x1b', 27):
                    return None
                if code in ('\x7f', '\b', curses.KEY_BACKSPACE, 127, 8):
                    text = text[:-1]
                elif isinstance(code, str) and code.isprintable():
                    text += code
        finally:
            with contextlib.suppress(curses.error):
                curses.curs_set(0)
            self.close_dialog(box)

    def choose(self, title, options, chosen=0, body=()):
        """The number of the option the person picks, from a box with body, lines that
        say what the choice is about, above the options; None for escape."""
        w = min(self.stdscr.getmaxyx()[1] - 2, DIALOG_WIDTH)
        said = wrap([title, ''] + list(body) + ([''] if body else []), w - 4)
        box = self.dialog(len(said) + len(options) + 3, w)
        h, w = box.getmaxyx()
        said = said[:max(1, h - 3 - min(len(options), 3))]
        room = max(1, h - 3 - len(said))
        top = 0
        try:
            while True:
                chosen = max(0, min(chosen, len(options) - 1))
                top = min(max(top, chosen - room + 1), chosen)
                box.erase()
                box.border()
                for i, line in enumerate(said):
                    self.put(1 + i, 2, line, curses.A_BOLD if i == 0 else 0, box)
                for i, option in enumerate(options[top:top + room]):
                    attr = curses.A_REVERSE if top + i == chosen else curses.A_NORMAL
                    self.put(1 + len(said) + i, 2, f' {option} '.ljust(w - 4)[:w - 4], attr, box)
                self.put(h - 1, 2, ' ↑↓ choose, enter picks, escape cancels ', 0, box)
                box.refresh()
                code = self.key(box)
                if code in (curses.KEY_UP, ord('k')):
                    chosen -= 1
                elif code in (curses.KEY_DOWN, ord('j')):
                    chosen += 1
                elif code in (10, 13, curses.KEY_ENTER):
                    return chosen
                elif code in (27, ord('q')):
                    return None
        finally:
            self.close_dialog(box)

    def confirm(self, title, lines, yes='Yes'):
        """True if the person, shown lines, picks yes."""
        return self.choose(title, [yes, 'No'], chosen=1, body=lines) == 0

    def pager(self, title, lines):
        """lines, in a box the person scrolls, until a key that is not a scroll."""
        height, width = self.stdscr.getmaxyx()
        box = self.dialog(height - 2, min(width - 2, 100))
        h, w = box.getmaxyx()
        lines = wrap(lines, w - 4)
        top = 0
        try:
            while True:
                box.erase()
                box.border()
                self.put(0, 2, f' {title} ', curses.A_BOLD, box)
                for i, line in enumerate(lines[top:top + h - 2]):
                    self.put(1 + i, 2, line, 0, box)
                self.put(h - 1, 2, ' ↑↓ scroll, any other key closes ', 0, box)
                box.refresh()
                code = self.key(box)
                step = {curses.KEY_UP: -1, curses.KEY_DOWN: 1, curses.KEY_PPAGE: -(h - 3),
                        curses.KEY_NPAGE: h - 3, ord('k'): -1, ord('j'): 1}.get(code)
                if step is None:
                    if code != -1:
                        return
                    continue
                top = max(0, min(top + step, max(0, len(lines) - (h - 2))))
        finally:
            self.close_dialog(box)

    def work(self, title, do, then=None):
        """Run do() in the background, saying title on the status line as it goes; once
        it is done, then(what it returned), or say what it raised. One at a time."""
        if self.bg:
            self.say(f'Busy: {self.bg["title"]}. Wait for it to finish.')
            return
        self.bg = {'title': title, 'started': time.time(), 'result': None, 'error': None,
                   'then': then, 'finished': False}

        def run(bg=self.bg):
            try:
                bg['result'] = do()
            except Exception as e:  # noqa: BLE001 - said to the person, not lost
                bg['error'] = f'{type(e).__name__}: {e}'
            bg['finished'] = True
        threading.Thread(target=run, daemon=True).start()

    def finish_work(self):
        """Once the work in the background is done, what follows it."""
        bg = self.bg
        if not bg or not bg['finished']:
            return
        self.bg = None
        if bg['error']:
            self.say(f'{bg["title"]} failed: {bg["error"]}')
        elif bg['then']:
            bg['then'](bg['result'])

    def open_url(self, url):
        open_url(url)
        self.say(f'Opened {url}')

    def copy(self, text):
        self.say('Copied.' if copy(text) else 'Nothing here takes the clipboard.')


def run(model, warning=''):
    """The review's screen of model, until the person quits."""
    curses.wrapper(lambda stdscr: Screen(stdscr, model, warning).run())
