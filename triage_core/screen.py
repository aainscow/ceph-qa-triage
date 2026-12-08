"""A full-screen review, in curses, laid out as qa_triage's: a headline, a list of what
was decided in sections and groups, a pane below with the details of what is chosen,
a status line, and the keys along the bottom, those that cost AI on a line of their
own; and boxes that ask the person.

The domain's model says what there is, and what its keys do; this draws it and reads
the keys and the mouse. A model has:

    title()          the headline's text
    summary()        the line under it
    rows()           [Row]: a heading's key is None; a group's or an item's is anything
                     the model knows it by
    detail(key)      [line] for the pane, of the row whose key it is
    toggle(key, open)  open a group (open True), close it (False) or either (None); the
                     key to choose then, or None for an item, whose details enter shows
    keys()           [(key, what it does, do)]: do(ui, key) acts on the row chosen, and
                     can ask the person through ui (say, ask, choose, confirm, pager,
                     work, open_url, copy)
    status()         what the status line ends with

and, if it has them:

    costly_keys()    [(key, what it does, do)] of the keys that ask an AI agent
    side(key)        (title, [line]): a pane on the right of the list and the details,
                     of the item itself, as its own source shows it
    fold(key, fold, open)  open or close (open None: either) the block of a pane's line
                     whose fold it is
    pick(ui, key, handle)  act on the right-hand pane's line whose handle it is, as
                     enter or a click on it does, as by editing the field it shows:
                     True if it did, or else enter opens or closes its block
    links(text)      [(start, end, url)] of what in text is a link

A line of a pane is text, (text, colour), one of COLOURS, or (text, colour, handle):
the first line of a block that handle names, which enter, + and - (or a click) open
and close in the pane that has the keys, or a line pick acts on.

The screen's own keys move about (the arrows, page keys, home and end), open and
close groups (+ - and enter), give the keys to the details and the right-hand pane in
turn (tab), show or hide that pane (v), give the mouse to the terminal and back (m),
help (?) and quit (q). With the mouse, the wheel scrolls what it is over, a click
chooses a row, a double click opens a group, a drag of a pane's edge moves it, and a
drag over text selects it, in its pane alone, and copies it as it is shown.
"""

import base64
import contextlib
import curses
import os
import re
import shutil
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
           ('ai', curses.COLOR_BLACK, curses.COLOR_YELLOW),
           ('warning', curses.COLOR_WHITE, curses.COLOR_RED),
           # What the tool recommends doing, set apart from what is.
           ('suggest', curses.COLOR_BLACK, curses.COLOR_GREEN))
# The list has at least this many rows, and the pane what is left.
LIST_ROWS = 6
DIALOG_WIDTH = 90
# The right-hand pane is shown on a screen at least this wide, in this share of it at
# first, and never less than the least, nor more than the most.
SIDE_WIDTH, SIDE_SHARE, SIDE_LEAST, SIDE_MOST = 110, 45, 20, 75
OWN_KEYS = (('↑↓', 'move'), ('+ -', 'open, close'), ('enter', 'details'), ('tab', 'panes'),
            ('m', 'mouse'), ('?', 'help'), ('q', 'quit'))
SIDE_KEYS = (('v', 'right pane'),)
# The terminal's reports of the mouse, asked of it directly, as qa_triage's screen
# does: a button pressed and let go, and the mouse's motion while one is held (1002),
# in SGR's form (1006), which macOS's ncurses does not read itself.
MOUSE_ON, MOUSE_OFF = '\x1b[?1002h\x1b[?1006h', '\x1b[?1006l\x1b[?1002l'
SGR = re.compile(r'\[<(\d+);(\d+);(\d+)([Mm])')
# Two clicks this many seconds apart, on the same row, are a double click.
DOUBLE = 0.4
MOUSE = -2


@dataclass
class Row:
    key: object
    text: str
    # A colour of COLOURS, or '' for the terminal's own.
    colour: str = ''
    bold: bool = False


@dataclass
class Pointer:
    """A report of the mouse's: its button (0 the left), where it is, whether it was
    pressed or let go, whether it moved with the button held, and the wheel: -1 up,
    1 down, 0 not."""
    button: int
    y: int
    x: int
    pressed: bool
    motion: bool = False
    wheel: int = 0


def sgr(text):
    """The Pointer of a report in SGR's form, after its escape, [<b;x;yM; or None."""
    found = SGR.fullmatch(text)
    if not found:
        return None
    b, x, y = (int(v) for v in found.groups()[:3])
    return Pointer(b & 3, y - 1, x - 1, found.group(4) == 'M', bool(b & 32),
                   (1 if b & 1 else -1) if b & 64 else 0)


def codes_of(name):
    """The codes getch gives for a key named as the model's keys name them: a letter or
    a symbol, or space."""
    if name == 'space':
        return (ord(' '),)
    return (ord(name),) if len(name) == 1 else ()


def parts(line):
    """(text, colour, fold) of a pane's line, however it is given."""
    if isinstance(line, tuple):
        text, colour, fold = (tuple(line) + (None, None))[:3]
        return text, colour or '', fold
    return line, '', None


def coloured(lines, width):
    """[(text, colour, fold)] of a pane's lines, wrapped to width, the indent of each
    kept on the lines it wraps to, and its colour on each; a fold is on its first."""
    out = []
    for line in lines:
        text, colour, fold = parts(line)
        text = str(text).rstrip()
        indent = len(text) - len(text.lstrip(' '))
        pieces = textwrap.wrap(text, max(10, width), subsequent_indent=' ' * (indent + 2),
                               break_on_hyphens=False, drop_whitespace=True) or ['']
        out += [(piece, colour, fold if i == 0 else None) for i, piece in enumerate(pieces)]
    return out


def wrap(lines, width):
    """lines, each wrapped to width, its indent kept on the lines it wraps to."""
    return [text for text, _, _ in coloured(lines, width)]


def open_url(url):
    """Open url in the person's browser."""
    command = 'open' if sys.platform == 'darwin' else 'xdg-open'
    with contextlib.suppress(OSError):
        subprocess.Popen([command, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def copy(text):
    """Put text on the clipboard, with the system's command for it, or else by asking
    the terminal to (OSC 52); how, or None."""
    for argv in (['pbcopy'], ['wl-copy'], ['xclip', '-selection', 'clipboard']):
        if shutil.which(argv[0]):
            try:
                subprocess.run(argv, input=text, text=True, check=True, timeout=10)
                return argv[0]
            except (OSError, subprocess.SubprocessError):
                continue
    try:
        with open('/dev/tty', 'w') as tty:
            tty.write('\x1b]52;c;' + base64.b64encode(text.encode()).decode() + '\x07')
        return 'the terminal'
    except OSError:
        return None


def terminal(text):
    """Say text to the terminal itself, past curses: an escape sequence."""
    with contextlib.suppress(OSError):
        with open('/dev/tty', 'w') as tty:
            tty.write(text)


def rendition(attr):
    """The escape that draws text as curses draws it with attr, underlined: a link."""
    codes = ['0', '4']
    for flag, code in ((curses.A_BOLD, '1'), (curses.A_REVERSE, '7')):
        if attr & flag:
            codes.append(code)
    try:
        pair = curses.pair_number(attr & curses.A_COLOR)
        fg, bg = curses.pair_content(pair) if pair else (-1, -1)
    except (curses.error, ValueError):
        fg = bg = -1
    for colour, base in ((fg, 30), (bg, 40)):
        if colour >= 0:
            codes.append(str(base + colour) if colour < 8 else f'{base + 8};5;{colour}')
    return f'\x1b[{";".join(codes)}m'


def hyperlinks(links):
    """What draws links, [(row, column, text, url, attr)], over the screen as curses
    left it: each text again, underlined, between OSC 8's escapes, which make it a
    hyperlink; the cursor saved first and put back after. A terminal that has no
    hyperlinks ignores the escapes."""
    if not links:
        return b''
    out = ['\x1b7']
    for y, x, text, url, attr in links:
        out.append(f'\x1b[{y + 1};{x + 1}H{rendition(attr)}\x1b]8;;{url}\x1b\\{text}'
                   '\x1b]8;;\x1b\\')
    out.append('\x1b[0m\x1b8')
    return ''.join(out).encode()


class Screen:
    """The review's screen over stdscr, of model; warning, if given, ends the headline
    on red, as qa_triage's says that AI can make mistakes."""

    def __init__(self, stdscr, model, warning=''):
        self.stdscr, self.model, self.warning = stdscr, model, warning
        # Where the keys go: the list, the details below it, or the right-hand pane;
        # and, in that pane, the line the keys are on.
        self.selected, self.top, self.pane_top, self.focus = 0, 0, 0, 'list'
        self.side_top, self.side_line, self.side_for = 0, 0, None
        self.side_on = hasattr(model, 'side')
        # The layout the person dragged the panes' edges to, if they did.
        self.list_rows, self.side_share = None, SIDE_SHARE
        self.flash, self.tick, self.bg, self.done = None, 0, None, False
        self.colours = {}
        # The mouse: on or not, its last report, an edge being dragged, the text being
        # selected (anchor, extent) in the columns box, the text selected and kept, the
        # last click (time, row, how many), and what the screen shows by row.
        self.mouse_on, self.event, self.dragging = False, None, None
        self.anchor = self.extent = self.box = self.kept = None
        self.clicked, self.shadow, self.links = None, {}, []
        # Where things are, as last drawn, for the mouse.
        self.rows_at, self.areas, self.side_lines = {}, {}, []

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
        self.set_mouse(True)

    def colour(self, name):
        return self.colours.get(name, curses.A_NORMAL)

    def put(self, y, x, text, attr=curses.A_NORMAL, window=None, room=None):
        """text at y, x, cut at the window's edge, or after room columns; what the
        screen itself shows is kept, for a selection to copy."""
        window = window or self.stdscr
        height, width = window.getmaxyx()
        if 0 <= y < height and 0 <= x < width:
            n = max(0, width - x - (1 if y == height - 1 else 0))
            n = n if room is None else min(n, room)
            with contextlib.suppress(curses.error):
                window.addnstr(y, x, text, n, attr)
            if window is self.stdscr:
                self.shadow.setdefault(y, {})[x] = text[:n]

    def put_linked(self, y, x, text, attr, room):
        """text, as put draws it, its links (the model's links) made hyperlinks."""
        self.put(y, x, text, attr, room=room)
        if not hasattr(self.model, 'links'):
            return
        for start, end, url in self.model.links(text):
            if start < room:
                self.links.append((y, x + start, text[start:min(end, room)], url, attr))

    def shown(self, y):
        """The text the screen shows on row y."""
        out = ''
        for x, text in sorted(self.shadow.get(y, {}).items()):
            out = out[:x].ljust(x) + text + out[x + len(text):]
        return out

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

    def costly(self):
        return self.model.costly_keys() if hasattr(self.model, 'costly_keys') else []

    def footer(self, width):
        """The keys along the bottom, as lines of ([(text, attr)], fill): the free ones on
        as few lines as they fit in; then, on a line of their own, those that cost AI."""
        def lay(hint, keys, plain):
            lines, line, used = [], [(hint, plain | curses.A_BOLD)] if hint else [], len(hint)
            for key, what in keys:
                size = len(key) + len(what) + 3
                if used + size > width - 1 and used > len(hint):
                    lines.append(line)
                    line, used = [(' ' * len(hint), plain)] if hint else [], len(hint)
                if used > len(hint):
                    line.append(('│', plain))
                    used += 1
                line += [(f' {key}', plain | curses.A_BOLD), (f' {what} ', plain)]
                used += size
            return [(pieces, plain) for pieces in lines + [line]]
        keys = [(key, what) for key, what, _ in self.model.keys()] + \
            [(key, f'mouse {"on" if self.mouse_on else "off"}' if key == 'm' else what)
             for key, what in OWN_KEYS] + \
            (list(SIDE_KEYS) if hasattr(self.model, 'side') else [])
        costly = [(key, what) for key, what, _ in self.costly()]
        return lay('', keys, self.colour('foot')) + \
            (lay(' Costs AI: ', costly, self.colour('ai')) if costly else [])

    def draw(self):
        self.stdscr.erase()
        self.shadow, self.links = {}, []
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
        left = width - width * self.side_share // 100 if side else width
        list_height = max(LIST_ROWS, min(self.list_rows or (status - 3) // 2, status - 6))
        at = next((i for i, row in enumerate(rows) if row.key == key and key is not None), 0)
        if at < self.top:
            self.top = at
        elif at >= self.top + list_height:
            self.top = at - list_height + 1
        self.top = max(0, min(self.top, max(0, len(rows) - list_height)))
        self.rows_at = {}
        for i, row in enumerate(rows[self.top:self.top + list_height]):
            y = 2 + i
            self.rows_at[y] = row.key
            if row.key is None:
                self.put(y, 1, row.text, self.colour(row.colour or 'section') | curses.A_BOLD,
                         room=left - 1)
            elif row.key == key:
                attr = (self.colour(row.colour) | curses.A_BOLD) if self.focus != 'list' \
                    else curses.A_REVERSE
                self.put_linked(y, 0, f'>{row.text}'[:left].ljust(left) if self.focus == 'list'
                                else f'>{row.text}', attr, left)
            else:
                self.put_linked(y, 0, f' {row.text}',
                                self.colour(row.colour) | (curses.A_BOLD if row.bold else 0), left)
        y = self.divider = 2 + list_height
        self.put(y, 0, '─' * left, self.colour('section'))
        pane = max(1, status - y - 1)
        lines = coloured(self.model.detail(key) if key is not None else
                         ['Nothing to show.'], left - 2)
        self.pane_top = max(0, min(self.pane_top, len(lines) - pane))
        for i, (line, colour, _) in enumerate(lines[self.pane_top:self.pane_top + pane]):
            self.put_linked(y + 1 + i, 1, line, self.colour(colour), left - 1)
        if self.focus == 'pane':
            self.put(y, 0, f'> lines {self.pane_top + 1}-{min(self.pane_top + pane, len(lines))}'
                           f' of {len(lines)}: the keys scroll it; tab goes on '[:left]
                     .ljust(left), curses.A_REVERSE | curses.A_BOLD, room=left)
        elif len(lines) > pane:
            self.put(y, 2, f' lines 1-{pane} of {len(lines)}: tab scrolls it ',
                     self.colour('section') | curses.A_BOLD, room=left - 2)
        self.areas = {'list': (2, y, 0, left), 'pane': (y + 1, status, 0, left)}
        self.edge = left if side else None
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
        for i, (pieces, fill) in enumerate(foot):
            self.put(status + 1 + i, 0, ' ' * width, fill)
            x = 0
            for text, attr in pieces:
                self.put(status + 1 + i, x, text, attr)
                x += len(text)
        self.highlight()
        self.stdscr.refresh()
        if self.links and getattr(self, 'linking', False):
            with contextlib.suppress(OSError, ValueError):
                os.write(sys.stdout.fileno(), hyperlinks(self.links))
        self.tick += 1
        self.pane_rows = pane

    def draw_side(self, key, left, width, status):
        """The right-hand pane: what the model's side says of the row chosen, from
        column left + 1, down to the status line; the line the keys are on, if they
        are its, marked."""
        for y in range(2, status):
            self.put(y, left, '│', self.colour('section'))
        x, room = left + 2, width - left - 3
        title, lines = self.model.side(key) if key is not None else ('', ['Nothing chosen.'])
        if self.side_for != key:
            # A row chosen anew shows its item from the top.
            self.side_for, self.side_top, self.side_line = key, 0, 0
        lines = self.side_lines = coloured(lines, room)
        rows = max(1, status - 3)
        self.side_line = max(0, min(self.side_line, len(lines) - 1))
        if self.focus == 'side':
            # The line the keys are on stays in sight.
            if self.side_line < self.side_top:
                self.side_top = self.side_line
            elif self.side_line >= self.side_top + rows:
                self.side_top = self.side_line - rows + 1
        self.side_top = max(0, min(self.side_top, len(lines) - rows))
        if self.focus == 'side':
            heading = (f'> {title}: line {self.side_line + 1} of {len(lines)}; enter ' +
                       ('edits, opens or closes' if hasattr(self.model, 'pick') else
                        'opens or closes') + ', tab goes on ')
            self.put(2, left + 1, heading[:width - left - 1].ljust(width - left - 1),
                     curses.A_REVERSE | curses.A_BOLD)
        else:
            self.put(2, x, f' {title} ' + (f'({len(lines)} lines; tab scrolls it) '
                                          if len(lines) > rows else ''),
                     self.colour('section') | curses.A_BOLD, room=room)
        for i, (line, colour, fold) in enumerate(lines[self.side_top:self.side_top + rows]):
            here = self.focus == 'side' and self.side_top + i == self.side_line
            attr = self.colour(colour) | (curses.A_REVERSE if here else 0) | \
                (curses.A_BOLD if fold is not None else 0)
            self.put_linked(3 + i, x, line.ljust(room) if here else line, attr, room)
        self.areas['side'] = (3, status, left + 1, width)

    def highlight(self):
        """The text the mouse selects, or selected, shown reversed."""
        span = (self.anchor, self.extent) if self.anchor and self.extent else self.kept
        if not span:
            return
        (y0, x0), (y1, x1) = sorted(span)
        left, right = self.box or (0, self.stdscr.getmaxyx()[1])
        for y in range(y0, y1 + 1):
            a = x0 if y == y0 else left
            b = x1 + 1 if y == y1 else right
            text = self.shown(y)[a:b]
            if text:
                with contextlib.suppress(curses.error):
                    self.stdscr.addnstr(y, a, text, max(0, b - a), curses.A_REVERSE)

    def selection(self, anchor, extent):
        """The text the screen shows from anchor to extent, (row, column) each, in the
        columns of the pane the selection began in, a line a row, as it is shown."""
        (y0, x0), (y1, x1) = sorted((anchor, extent))
        left, right = self.box or (0, self.stdscr.getmaxyx()[1])
        out = []
        for y in range(y0, y1 + 1):
            a = x0 if y == y0 else left
            b = x1 + 1 if y == y1 else right
            out.append(self.shown(y)[a:b].rstrip())
        return '\n'.join(out)

    # Keys.

    def key(self, window=None):
        """The next key, as getch gives it; MOUSE for a report of the mouse's, which is
        then in self.event."""
        window = window or self.stdscr
        code = window.getch()
        if code != 27 or not self.mouse_on or window is not self.stdscr:
            return code
        # Escape alone, or the start of a report: ESC [ < b ; x ; y M.
        came = []
        window.timeout(30)
        try:
            while len(came) < 24:
                c = window.getch()
                if c == -1:
                    break
                came.append(c)
                if len(came) == 1 and c != ord('[') or len(came) == 2 and c != ord('<') or \
                        len(came) > 2 and c in (ord('M'), ord('m')):
                    break
        finally:
            window.timeout(250)
        self.event = sgr(''.join(chr(c) for c in came if 0 <= c < 0x110000))
        if self.event:
            return MOUSE
        for c in reversed(came):
            with contextlib.suppress(curses.error):
                curses.ungetch(c)
        return 27

    def set_mouse(self, on):
        """Have the terminal report the mouse to the screen, or not, for its own
        selection."""
        self.mouse_on, self.anchor, self.extent, self.kept = on, None, None, None
        terminal(MOUSE_ON if on else MOUSE_OFF)
        self.linking = os.environ.get('TERM') != 'linux'

    def area_of(self, y, x):
        """The part of the screen at y, x: list, pane, side, or None."""
        for name, (top, bottom, left, right) in self.areas.items():
            if top <= y < bottom and left <= x < right:
                return name
        return None

    def mouse(self):
        """Do what the mouse's report says."""
        e, self.event = self.event, None
        if not e:
            return
        height, width = self.stdscr.getmaxyx()
        if e.wheel:
            where = self.area_of(e.y, e.x)
            if where == 'side':
                self.side_top, self.side_line = max(0, self.side_top + 3 * e.wheel), \
                    max(0, self.side_line + 3 * e.wheel)
            elif where == 'pane':
                self.pane_top = max(0, self.pane_top + 3 * e.wheel)
            else:
                keys = self.keys_of_rows(self.model.rows())
                self.selected = max(0, min(len(keys) - 1, self.selected + e.wheel))
            return
        if e.button:
            return
        if self.dragging:
            # The edge under the list, or of the right-hand pane, follows the mouse.
            if self.dragging == 'rows':
                self.list_rows = max(LIST_ROWS, e.y - 2)
            else:
                share = (width - e.x) * 100 // max(1, width)
                self.side_share = max(SIDE_LEAST, min(SIDE_MOST, share))
            if not e.pressed:
                self.dragging = None
            return
        if e.pressed and not e.motion:
            on_edge = self.edge is not None and e.x in (self.edge, self.edge + 1) and \
                2 <= e.y < self.areas.get('side', (0, 0))[1]
            if e.y == getattr(self, 'divider', None) and e.x < (self.edge or width):
                self.dragging = 'rows'
                return
            if on_edge:
                self.dragging = 'cols'
                return
            # A press anywhere leaves what was selected; a drag from here keeps to the
            # pane it is in.
            where = self.area_of(e.y, e.x)
            self.anchor, self.extent, self.kept = (e.y, e.x), None, None
            self.box = (self.areas[where][2] + (1 if where == 'side' else 0),
                        self.areas[where][3]) if where else None
            return
        if e.motion:
            if self.anchor:
                left, right = self.box or (0, width)
                self.extent = (e.y, max(left, min(right - 1, e.x)))
            return
        # Let go: a drag copies what it selected; a click chooses.
        anchor, extent, self.anchor, self.extent = self.anchor, self.extent, None, None
        if anchor and extent and extent != anchor:
            self.kept = (anchor, extent)
            text = self.selection(anchor, extent)
            how = copy(text) if text.strip() else None
            self.say(f'Copied {len(text)} characters, with {how}.' if how else
                     'Nothing was copied.')
            return
        now = time.time()
        again = bool(self.clicked) and now - self.clicked[0] < DOUBLE and \
            self.clicked[1] == e.y
        self.clicked = (now, e.y, (self.clicked[2] + 1) if again else 1)
        self.click(e.y, e.x, double=again)

    def click(self, y, x, double=False):
        """A click at y, x: chooses the row, opens a group on a double click, and opens
        or closes a block of the right-hand pane."""
        where = self.area_of(y, x)
        if where == 'list' and self.rows_at.get(y) is not None:
            self.select(self.rows_at[y])
            self.focus = 'list'
            if double:
                then = self.model.toggle(self.rows_at[y], None)
                if then is not None:
                    self.select(then)
        elif where == 'pane':
            self.focus = 'pane'
        elif where == 'side':
            self.focus = 'side'
            self.side_line = self.side_top + y - 3
            self.fold_here()

    def fold_here(self, open_it=None):
        """Open or close the block of the right-hand pane's line the keys are on, or
        of the block it is in; True if there was one."""
        lines = self.side_lines
        if not lines:
            return False
        at = min(self.side_line, len(lines) - 1)
        fold = lines[at][2]
        if fold is None:
            return False
        if open_it is None and hasattr(self.model, 'pick') and \
                self.model.pick(self, self.side_for, fold):
            return True
        if not hasattr(self.model, 'fold'):
            return False
        self.model.fold(self.side_for, fold, open_it)
        return True

    def handle(self, code):
        """Do what the key code says; False to quit."""
        if code == -1:
            return True
        if code == MOUSE:
            self.mouse()
            return True
        self.flash, self.kept = None, None
        rows = self.model.rows()
        keys = self.keys_of_rows(rows)
        key = self.chosen(rows)
        width = self.stdscr.getmaxyx()[1]
        step = {curses.KEY_UP: -1, curses.KEY_DOWN: 1, curses.KEY_PPAGE: -10,
                curses.KEY_NPAGE: 10}.get(code)
        if step is not None:
            if self.focus == 'pane':
                self.pane_top = max(0, self.pane_top + step)
            elif self.focus == 'side':
                self.side_line = max(0, self.side_line + step)
            else:
                self.selected = max(0, min(len(keys) - 1, self.selected + step))
                self.pane_top = 0
        elif code in (curses.KEY_HOME, ord('g')):
            if self.focus == 'side':
                self.side_line = 0
            else:
                self.selected, self.pane_top = 0, 0
        elif code in (curses.KEY_END, ord('G')):
            if self.focus == 'side':
                self.side_line = 1 << 30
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
        elif code == ord('m'):
            self.set_mouse(not self.mouse_on)
            self.say('The mouse is the screen\'s: drag an edge to move it, or over text to copy '
                     'it.' if self.mouse_on else 'The mouse is the terminal\'s, for its own '
                     'selection; m gives it back.')
        elif self.focus == 'side' and code in (ord('+'), ord('-'), curses.KEY_RIGHT,
                                               curses.KEY_LEFT, 10, 13, curses.KEY_ENTER):
            self.fold_here({ord('+'): True, curses.KEY_RIGHT: True, ord('-'): False,
                            curses.KEY_LEFT: False}.get(code))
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
        elif code == ord('q'):
            return False
        else:
            for name, _, do in list(self.model.keys()) + list(self.costly()):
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
               'hides or shows it, and enter opens or closes the block its line the keys are on',
               'is in. tab gives the keys to the details, then the right-hand pane, then the',
               'list again.', '',
               'With the mouse: the wheel scrolls, a click chooses, a double click opens a',
               'group, a drag of a pane\'s edge moves it, and a drag over text copies it, as',
               'shown, from its pane alone. m gives the mouse to the terminal, and back.', '',
               'Keys:']
        out += [f'  {key:6} {what}' for key, what, _ in self.model.keys()]
        out += [f'  {key:6} {what}' for key, what in OWN_KEYS]
        out += [f'  {key:6} {what}' for key, what in SIDE_KEYS] \
            if hasattr(self.model, 'side') else []
        costly = self.costly()
        if costly:
            out += ['', 'Keys that ask an AI agent, which costs:']
            out += [f'  {key:6} {what}' for key, what, _ in costly]
        return out

    def run(self):
        """Draw, read a key, do it, until the person quits."""
        self.start()
        try:
            while not self.done:
                self.finish_work()
                self.draw()
                if not self.handle(self.key()):
                    return
        finally:
            terminal(MOUSE_OFF)

    # What the model's keys ask the person through.

    def say(self, text):
        """Say text on the status line, until the next key."""
        self.flash = text

    def dialog(self, h, w):
        height, width = self.stdscr.getmaxyx()
        h, w = max(3, min(height - 2, h)), max(10, min(width - 2, w))
        box = curses.newwin(h, w, max(0, (height - h) // 2), max(0, (width - w) // 2))
        box.keypad(True)
        box.timeout(-1)
        return box

    def close_dialog(self, box):
        del box
        self.stdscr.touchwin()
        self.stdscr.refresh()

    def ask(self, question, text='', secret=False):
        """A line the person types, starting from text, in a box; None for escape. A
        secret, as a key, is shown as dots."""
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
                shown = ('•' * len(text) if secret else text)[-room:]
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
                code = box.getch()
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
                code = box.getch()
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
        how = copy(text)
        self.say(f'Copied, with {how}.' if how else 'Nothing here takes the clipboard.')


def run(model, warning=''):
    """The review's screen of model, until the person quits."""
    curses.wrapper(lambda stdscr: Screen(stdscr, model, warning).run())
