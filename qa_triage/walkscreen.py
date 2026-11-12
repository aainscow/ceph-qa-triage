"""The review's walkthrough (v): why a group's result is what it is, a step at a time,
down the left, and the logs each step rests on in a viewer on the right, opened at
the line it points to, what its regex finds highlighted, for a person to see for
themselves whether each step is so, and to jump between the files it cites.

The viewer reads the job's files where they are (see viewer.py). It wraps or not,
scrolls, goes to a line, looks for a regex and shows only the lines one finds; e
opens the file at the line in the person's own viewer, and a asks an agent of
theirs, beside the review, to argue the step they are on: in a pane of the
terminal, where it can open one (see panes.py). The agent is told where the person
is in focus.md, which follows them.
"""

import contextlib
import curses
import os
import re
import shlex
import time

from . import agents, archive_host, db, editor, graph, panes, report, viewer, walk
from .sources import SshJobFiles, https_base

KEYS = (('↑↓', 'step / line'), ('tab', 'steps / file'), ('/', 'search'),
        ('n N', 'next / previous'), ('f', 'filter'), (':', 'line'), ('w', 'wrap'),
        ('e', 'your viewer'), ('o', 'another file'), ('y', 'copy'), ('m', 'mouse'), ('?', 'help'), ('q', 'back'))
AI_KEYS = (('a', 'agent beside you, on this step'), ('d', 'doubt this step'))
# Where the group has more jobs than one.
OTHER_JOBS = (('[ ]', 'other jobs'),)
HELP = '''The walkthrough

The steps on the left show why the group's result is what it is, one step at a
time:
  - how the analyst or the judge says to check it, if one was asked;
  - the tree's questions, each with the lines its answer was decided by;
  - the records' checks, each with its regex and the lines it found, or the file
    it found nothing in;
  - the verdict they add up to.
Under each step, ▸ marks the lines of the logs it rests on. Choosing one opens
its file on the right, at that line, with whatever its regex finds highlighted
in the colour of a match, so you can see for yourself whether the step holds.
The step you are on is marked down its side.

  tab          switch between the steps and the file; the keys below act on
               whichever is chosen
  ↑ ↓          in the steps: move to the previous or next line and open it. In
               the file: move to the previous or next line
  ← →          in the steps: the previous or next step. In an unwrapped file:
               scroll sideways
  page up, page down, home, end    move a page, or to the start or the end
  enter        in the steps: go into the file. In a filtered file: show the
               chosen line among all the file's lines, with the filter off
  /            search the file for a regex, from the chosen line on; leave it
               empty to use the step's own. Start with (?i) to ignore case
  n  N         the next or previous match
  f            show only the lines a regex finds, in context; leave it empty to
               use the step's own; press f again to show all lines
  :            go to a line number
  w            wrap long lines, or not
  e            open the file at the chosen line in your own viewer (the editor
               setting, such as lnav), on the archive's host. Where the terminal
               has panes (tmux, iTerm2, WezTerm; the panes setting), it opens in
               a pane beside the review; otherwise it opens on this terminal
               until you leave it
  a            costs AI: start an agent of yours, such as Claude Code or Bob
               Shell, in a pane beside the review, to argue the step you are on
               with you. It is told the walkthrough, where the job's files are,
               and the step you are on, in focus.md, which follows you as you
               move. You talk with it in its own program, as yourself
  d            costs AI: doubt the step you are on, as the review's d doubts the
               job, saying what is wrong with it. The analyst is told the step
               (and, for one of the tree's questions, the node that asked it)
               and mends the tree or the records so that the step is right. The
               job's result stands unless you say what it should be instead.
               The response comes to the job in the review
  [  ]         walk through the previous or next job in the group, the same
               way, if the group has more than one; the title says which one it
               is. Check each, to be sure they all belong together
  o            open another file of the job: enter a glob, then choose from the
               files it matches
  y            copy the step, or the chosen line, with where it is
  m            turn the mouse on or off. The wheel scrolls the side it is over,
               and a click goes into that side and chooses a step's line or a
               line of the file. A drag selects text on its own side only and
               copies it; a double click selects a word, and a triple click the
               line. Drag the line between the sides to move it
  q  escape    go back to the review (escape first clears a filter)

The files are read where they are, a screen at a time; nothing is copied whole.
A line that has not loaded yet shows …, until it arrives.'''

# The columns of the steps beside the file, unless dragged; the fewest of each; and
# the narrowest screen they are side by side in, rather than one above the other.
STEPS, STEPS_LEAST, FILE_LEAST, SIDE_BY_SIDE = 52, 28, 40, 110
# The most rows a line of a step's takes, on the left.
LINK_ROWS = 2
FOCUS = 'focus.md'
WALKTHROUGH = 'walkthrough.md'
AGENT_BRIEF = '''You are beside a person who is reviewing a failed job of a Ceph teuthology QA
run in qa_triage's review, going through its walkthrough a step at a time, to see
for themselves whether each step is so. {walkthrough} has the steps, each with the
lines of the job's logs it rests on (file:line, and a regex); {focus} has the step
they are on now and the line of the logs they are looking at, and changes as they
move: read it again whenever they say "this", "here" or "this step".

Help them check it: read the lines yourself, and say plainly whether the step is
so, what it leaves out, and what else in the logs bears on it, quoting the lines
you read, with file:line. Take nothing in the walkthrough on trust: it is what an
agent, or the tool's own checks, said.

{where}
Never change anything there, and never copy a whole log here: read the part you
need. Post nothing anywhere (the tracker, GitHub) unless the person asks you to.
'''


def where_files(archive, run, job_id, workdir=None):
    """How an agent beside the review reads the job's files, in a few lines."""
    base = https_base(archive)
    url = f'{report.QA_PROXY}/{run}/{job_id}/'
    if base:
        lines = [f'The job\'s files are at {url}, over https: read a part with curl and a '
                 'Range header, or the whole of a small one.']
    else:
        host, _, directory = str(archive).partition(':')
        path = f'{directory}/{run}/{job_id}'
        lines = [f'The job\'s files are on {host}, in {path}/, read-only, over ssh: such as',
                 f'  ssh {host} "zcat -f {path}/teuthology.log* | sed -n 1000,1100p"',
                 f'  ssh {host} "zgrep -n -E \'regex\' {path}/remote/*/log/ceph-osd.0.log.gz '
                 '| head"',
                 f'They are also at {url}, over https.']
    if workdir:
        lines.append(f'The evidence the judge was given, excerpts of them, is in {workdir}.')
    return '\n'.join(lines)


class Walk:
    """The walkthrough of r, a job's result, over the review's screen, until the
    person goes back."""

    def __init__(self, screen, r, title, others=False):
        # others: the group has other jobs, which [ and ] walk through.
        self.s, self.r, self.title, self.others = screen, r, title, others
        review = screen.model.review
        self.review, self.run_name = review, review.session.run
        self.steps = walk.steps(r)
        # Each line of a step's that can be chosen: (step, link), link None for a step
        # with none.
        self.items = [(i, j) for i, step in enumerate(self.steps)
                      for j in (range(len(step.links)) if step.links else [None])]
        self.item = next((n for n, (_, j) in enumerate(self.items) if j is not None), 0)
        self.focus, self.view, self.steps_top = 'steps', None, 0
        self.readers, self.docs, self.views = {}, {}, {}
        self.split = (screen.cache() and _layout(screen).get('walk_steps')) or None
        self.dragging, self.agent_dir, self.focused = False, None, None
        self.rows_at, self.lines_at, self.layout_ = {}, {}, None
        self.open_item()

    # The files.

    def files_of(self, job_id):
        """The files of a job of the run: as the triage read them, or, for one it did
        not, such as a job a judge's quote is from, the archive's."""
        files = self.review.session.files
        if job_id in files:
            return files[job_id]
        from .sources import Job, job_files
        files[job_id] = job_files(Job(self.run_name, job_id, '', '', ''), self.archive(),
                                  self.s.cache() or self.review.session.out or '.')
        return files[job_id]

    def reader_for(self, link):
        key = ('evidence', link.evidence) if link.evidence else link.job
        if key not in self.readers:
            shelf = viewer.LocalShelf(opener=archive_host.open_here) if link.evidence else \
                viewer.shelf_for(self.files_of(link.job))
            self.readers[key] = viewer.Reader(shelf)
        return self.readers[key]

    def resolve(self, link):
        """(the job directory the shelf takes, the file) of a link; a glob, as a check
        of files that found nothing names, is the first file it matches."""
        if link.evidence:
            return link.evidence, link.file
        files = self.files_of(link.job)
        rel = link.file
        if any(c in rel for c in '*?['):
            found = files.glob(rel)
            if found:
                rel = found[0][0]
                if len(found) > 1:
                    self.s.flash = (f'{link.file} matches {len(found)} files: this is the '
                                    'first. Press o to open another.')
        root = files.root if isinstance(files, SshJobFiles) else ''
        return root, rel

    def open_link(self, link):
        root, rel = self.resolve(link)
        key = (link.evidence or link.job, rel)
        if key not in self.views:
            doc = viewer.Document(self.reader_for(link), root, rel)
            self.views[key] = viewer.View(doc, 1)
            self.views[key].target = None
        view = self.views[key]
        view.set_filter(None)
        view.set_pattern(link.pattern, link.flags)
        # What it was doing for the link before is over.
        view.said, view.searching = '', view.searching + 1
        if link.line > 0:
            view.goto(link.line, target=True)
        elif link.pattern:
            # The first line its regex finds, or the last, from the end back.
            view.target = None
            view.search(back=link.line == walk.LAST,
                        start=viewer.END if link.line == walk.LAST else 1)
        self.view = view

    def open_item(self):
        if not self.items:
            return
        i, j = self.items[self.item]
        if j is not None:
            self.open_link(self.steps[i].links[j])

    def open_file(self, job_id, rel):
        self.open_link(walk.Link(rel, 0, '', job=job_id))
        self.view.set_pattern(None)

    def close(self):
        for reader in self.readers.values():
            reader.close()

    # Drawing.

    def lay_out(self, height, width):
        """(side by side, the steps' box, the file's box), each (top, left, height,
        width), the rows below the title and above the status line."""
        top, rows = 1, height
        if width >= SIDE_BY_SIDE:
            left = max(STEPS_LEAST, min(self.split or min(STEPS, width * 2 // 5),
                                        width - FILE_LEAST - 1))
            return True, (top, 0, rows, left), (top, left + 1, rows, width - left - 1)
        upper = max(4, rows // 3)
        return False, (top, 0, upper, width), (top + upper + 1, 0, rows - upper - 1, width)

    def step_rows(self, width):
        """[(text, style, item or None, step)] of the steps' side, at width."""
        rows, part = [], None
        items = {pair: n for n, pair in enumerate(self.items)}
        for i, step in enumerate(self.steps):
            if step.part != part:
                if rows:
                    rows.append(('', 'text', None, i))
                rows.append((walk.PARTS.get(step.part, step.part), 'part', None, i))
                part = step.part
            first = items.get((i, 0 if step.links else None))
            head = viewer.printable(f'{i + 1:>2}. {step.title}')
            for k, line in enumerate(_wrap(head, width - 1, 4)):
                rows.append((line, 'title', first if not step.links else None, i))
            for line in _wrap(viewer.printable(step.text), width - 1, 4, 4):
                rows.append((line, 'text', first if not step.links else None, i))
            for j, link in enumerate(step.links):
                where = link.where + (f' (job {link.job})' if link.job and link.job != self.r.job.id
                                      and not link.evidence else '') + \
                    (' (evidence)' if link.evidence else '')
                said = link.shows or (link.text.strip() if link.text else '') or \
                    (f'/{link.pattern}/' if link.pattern else '')
                # Where, then what it shows, on at most LINK_ROWS rows.
                lines = _wrap(viewer.printable(f'▸ {where}  {said}'), width - 5, 2)
                for k, line in enumerate(lines[:LINK_ROWS]):
                    if k == LINK_ROWS - 1 and len(lines) > LINK_ROWS:
                        line = line[:width - 7] + '…'
                    rows.append(('    ' + line, 'link', items[(i, j)], i))
        return rows

    def attr(self, style):
        s = self.s
        return {'part': s.colour('section') | curses.A_BOLD, 'title': curses.A_BOLD,
                'text': curses.A_NORMAL, 'link': s.colour('section'),
                'gutter': curses.A_DIM, 'chosen': curses.A_REVERSE | curses.A_BOLD,
                'target': s.colour('target') | curses.A_BOLD,
                'found': s.colour('found') | curses.A_BOLD, 'waiting': curses.A_DIM,
                'note': s.colour('unsure')}.get(style, curses.A_NORMAL)

    def draw(self):
        s = self.s
        s.clear()
        height, width = s.stdscr.getmaxyx()
        s.headline(f' {self.title} ')
        foot = s.footer(width, KEYS[:-1] + (OTHER_JOBS if self.others else ()) + KEYS[-1:],
                        AI_KEYS)
        status = height - len(foot) - 1
        side, (st, sl, sh, sw), (ft, fl, fh, fw) = self.lay_out(status - 1, width)
        self.layout_ = side, (st, sl, sh, sw), (ft, fl, fh, fw)
        # A selection keeps to the pane it began in.
        s.columns = [(sl, sl + sw), (fl, fl + fw)] if side else []
        # The steps.
        rows = self.step_rows(sw)
        chosen_step = self.items[self.item][0] if self.items else None
        at = next((n for n, row in enumerate(rows) if row[2] == self.item), 0)
        head = next((n for n, row in enumerate(rows) if row[3] == chosen_step and
                     row[1] == 'title'), at)
        if at < self.steps_top:
            self.steps_top = min(at, head) if at - head < sh else at
        elif at >= self.steps_top + sh:
            self.steps_top = at - sh + 1
            if at - head < sh:
                self.steps_top = min(self.steps_top, head)
        self.steps_top = max(0, min(self.steps_top, max(0, len(rows) - sh)))
        self.rows_at = {}
        for k, (text, style, item, step) in enumerate(rows[self.steps_top:self.steps_top + sh]):
            y = st + k
            self.rows_at[y] = (item, step)
            mine = step == chosen_step and style != 'part' and text
            attr = self.attr(style) | (curses.A_BOLD if mine else 0)
            if item is not None and item == self.item:
                attr = curses.A_REVERSE | (curses.A_BOLD if self.focus == 'steps' else 0)
                text = text.ljust(sw - 1)
            s.put(y, sl, ('▌' if mine else ' '), s.colour('sure') if mine else 0)
            s.put(y, sl + 1, text[:sw - 1], attr)
        # Between them.
        if side:
            for y in range(st, st + sh):
                s.put(y, sl + sw, '│', s.colour('section'))
        else:
            s.put(ft - 1, 0, '─' * width, s.colour('section'))
        # The file.
        self.lines_at = {}
        view = self.view
        if view:
            title = view.title()
            s.put(ft, fl, f' {title} '[:fw].ljust(fw),
                  curses.A_REVERSE | curses.A_BOLD if self.focus == 'file' else
                  s.colour('section') | curses.A_BOLD)
            for k, (pieces, n) in enumerate(view.rows(fh - 1, fw)):
                y, x = ft + 1 + k, fl
                self.lines_at[y] = n
                for text, style in pieces:
                    s.put(y, x, text[:max(0, fl + fw - x)], self.attr(style))
                    x += len(text)
                    if x >= fl + fw:
                        break
        else:
            s.put(ft, fl, ' No step here cites a line of the logs. Press o to open a file '[:fw],
                  s.colour('section'))
        said = s.flash or (view.said if view else '') or self.hint()
        s.put(status, 0, f' {said}'[:width], curses.A_BOLD)
        for i, (pieces, fill) in enumerate(foot):
            s.put_pieces(status + 1 + i, pieces, fill)
        s.refresh()
        self.tell_agent()

    def hint(self):
        if self.agent_dir:
            return ('The agent beside you reads where you are in '
                    f'{os.path.join(self.agent_dir, FOCUS)}.')
        if self.focus == 'steps':
            return 'Choose a line of a step to see it in the file. Press tab to go into the file.'
        return ('Press tab to go back to the steps, f to filter, / to search for a regex, '
                'or e to open your viewer.')

    # Keys and the mouse.

    def busy(self):
        return any(r.busy for r in self.readers.values()) or \
            bool(self.view and self.view.said.startswith(('searching', 'filtering'))) or \
            bool(self.view and self.view.filter and not self.view.filter.done[0])

    def run(self):
        """Until the person goes back: None; or 'next' or 'previous', for the group's
        job after or before this one."""
        try:
            while True:
                self.draw()
                self.s.stdscr.timeout(100 if self.busy() else 500 if self.s.bg else 1000)
                key = self.s.key()
                self.s.stdscr.timeout(-1)
                if key == -1:
                    continue
                went = self.handle(key)
                if went == 'back':
                    return None
                if went in ('next', 'previous'):
                    return went
        finally:
            self.close()

    def choose_item(self, n):
        if self.items:
            self.item = max(0, min(len(self.items) - 1, n))
            self.open_item()

    def step_by(self, by):
        """To the first line of the step before or after."""
        if not self.items:
            return
        step = self.items[self.item][0] + by
        found = [n for n, (i, _) in enumerate(self.items) if i == step]
        if found:
            self.choose_item(found[0])

    def handle(self, key):
        s, view = self.s, self.view
        s.flash = None
        selected = s.kept
        if s.selecting(key) or key == 27 and selected:
            return None
        if key in (ord('q'),):
            return 'back'
        if key in (ord(']'), ord('[')) and self.others:
            return 'next' if key == ord(']') else 'previous'
        if key == 27:
            if view and view.filter:
                view.leave_filter()
                return None
            return 'back'
        if key == 9:
            self.focus = 'file' if self.focus == 'steps' and view else 'steps'
            return None
        if key == curses.KEY_MOUSE:
            self.mouse()
            return None
        if key in (curses.KEY_RESIZE, 12):
            s.stdscr.clear()
            return None
        if key == ord('?'):
            s.pager('The walkthrough: its keys', HELP.split('\n'))
            return None
        if key == ord('m'):
            s.set_mouse(not s.mouse_on)
            s.flash = 'The mouse is on.' if s.mouse_on else \
                'The mouse is off; the terminal selects text as usual.'
            return None
        page = max(1, self.page() - 1)
        if self.focus == 'steps':
            moves = {curses.KEY_UP: -1, curses.KEY_DOWN: 1, curses.KEY_PPAGE: -page,
                     curses.KEY_NPAGE: page, curses.KEY_HOME: -len(self.items),
                     curses.KEY_END: len(self.items)}
            if key in moves:
                self.choose_item(self.item + moves[key])
                return None
            if key in (curses.KEY_LEFT, curses.KEY_RIGHT):
                self.step_by(-1 if key == curses.KEY_LEFT else 1)
                return None
            if key in (10, 13, curses.KEY_ENTER) and view:
                self.focus = 'file'
                return None
        elif view:
            moves = {curses.KEY_UP: -1, curses.KEY_DOWN: 1, curses.KEY_PPAGE: -page,
                     curses.KEY_NPAGE: page}
            if key in moves:
                view.move(moves[key])
                return None
            if key == curses.KEY_HOME:
                if view.filter:
                    view.filter.chosen = view.filter.top = 0
                else:
                    view.goto(1)
                return None
            if key == curses.KEY_END:
                view.end()
                return None
            if key in (curses.KEY_LEFT, curses.KEY_RIGHT) and not view.wrap:
                view.left = max(0, view.left + (-16 if key == curses.KEY_LEFT else 16))
                return None
            if key in (10, 13, curses.KEY_ENTER) and view.filter:
                view.leave_filter()
                return None
        return self.command(key)

    def page(self):
        return (self.layout_[2][2] - 1) if self.layout_ else 10

    def command(self, key):
        s, view = self.s, self.view
        if key == ord('d'):
            self.doubt_step()
        elif key == ord('o'):
            self.other_file()
        elif key == ord('a'):
            self.agent_beside()
        elif key == ord('y'):
            self.copy()
        elif not view:
            if key in map(ord, '/nNf:we'):
                s.flash = 'No file is open. Choose a line of a step, or press o to open one.'
        elif key == ord('/'):
            typed = s.ask('Search for (a regex; leave empty for the step\'s own; start with '
                          '(?i) to ignore case):')
            if typed is not None:
                if typed:
                    view.set_pattern(typed)
                view.search()
        elif key in (ord('n'), ord('N')):
            view.search(back=key == ord('N'))
        elif key == ord('f'):
            if view.filter:
                view.leave_filter()
            else:
                typed = s.ask('Show only the lines that match (a regex; leave empty for the '
                              f'step\'s own{": /" + view.pattern + "/" if view.pattern else ""}):')
                if typed is not None and (typed or view.pattern):
                    view.set_filter(typed or view.pattern, 0 if typed else view.flags)
                    self.focus = 'file'
        elif key == ord(':'):
            typed = s.ask('Go to line:')
            if typed and typed.strip().replace(',', '').isdigit():
                view.set_filter(None)
                view.goto(int(typed.strip().replace(',', '')))
                self.focus = 'file'
        elif key == ord('w'):
            view.wrap, view.left = not view.wrap, 0
        elif key == ord('e'):
            self.your_viewer()
        return None

    def mouse(self):
        s = self.s
        event = s.event
        side, (st, sl, sh, sw), (ft, fl, fh, fw) = self.layout_ or self.lay_out(20, 120)
        if event and side and not event.wheel and not event.button and \
                (self.dragging or event.pressed and not event.motion and event.x == sl + sw):
            # Dragging the line between them moves it.
            s.event, self.dragging = None, event.pressed
            self.split = max(STEPS_LEAST, event.x)
            if not event.pressed and s.cache():
                _layout(s, walk_steps=self.split)
            return
        what, y = s.mouse()
        x = event.x if event else -1
        in_steps = st <= y < st + sh and sl <= x < sl + sw
        in_file = ft <= y < ft + fh and fl <= x < fl + fw
        if what in ('up', 'down'):
            by = -viewer_wheel() if what == 'up' else viewer_wheel()
            if in_file and self.view:
                self.view.scroll(by)
            elif in_steps:
                self.steps_top = max(0, self.steps_top + by)
        elif what in ('click', 'double', 'triple'):
            # A click in a pane, on blank space too, goes into it; a double click
            # selects a word too, and a triple the line (Screen.mouse).
            if in_steps:
                self.focus = 'steps'
                if y in self.rows_at and what == 'click':
                    item, step = self.rows_at[y]
                    if item is None:
                        found = [n for n, (i, _) in enumerate(self.items) if i == step]
                        item = found[0] if found else None
                    if item is not None:
                        self.choose_item(item)
            elif in_file and self.view:
                n = self.lines_at.get(y)
                self.focus = 'file'
                if n:
                    if self.view.filter:
                        hits = [h[0] for h in self.view.filter.hits]
                        if n in hits:
                            self.view.filter.chosen = hits.index(n)
                    else:
                        self.view.cursor = n

    def doubt_step(self):
        """d: ask the analyst about the step chosen, in the background, as the review's
        d: what the person says is wrong with it, with the step, and for one of the
        tree's questions the node that asked it, for the analyst to mend the tree or the
        records so that the step is right. The job's result stands as it is unless the
        person says what the job is instead. Its response comes to the job."""
        s, r = self.s, self.r
        if not self.items:
            return
        i = self.items[self.item][0]
        step = self.steps[i]
        why = s.ask(f'What is wrong with step {i + 1}, "{step.title}"?')
        if not why or not why.strip():
            s.flash = 'No doubt given; nothing was asked.'
            return
        now = graph.placed(r)
        now = None if now == 'ambiguous' else now
        says = s.ask('What do you think the job is? A tracker number, or new. Leave empty to '
                     f'keep its result as it is ({db.label(now) if now else r.verdict}):')
        if says is None:
            s.flash = 'No doubt given; nothing was asked.'
            return
        expected = says.strip() or (now or ('new' if r.verdict == 'new' else ''))
        node = (f' (the tree\'s node at "{step.node}" asked it)' if step.node is not None
                else '')
        said = (f'Step {i + 1} of the walkthrough, of {walk.PARTS.get(step.part, step.part)}'
                f'{node}: "{step.title}", which says: {step.text}. ' +
                ('The job\'s result is right, but this step is not: ' if not says.strip() else '') +
                why.strip())
        n = s.chosen()
        if s.asking(f'Ask the analyst about step {i + 1} of job {r.job.id}? {s.most(n)}'):
            quoted = said.replace("'", "'\"'\"'")
            s.work(f'The analyst on a doubt about step {i + 1} of job {r.job.id}',
                   f'doubt job:{r.job.id} ' + (f'--says {expected} ' if expected else '') +
                   f"'{quoted}'", job=r.job.id)
            s.flash = s.flash or (f'The analyst is being asked about step {i + 1} in the '
                                  'background. Its response will come to the job in the review.')

    # What it opens.

    def chosen_place(self):
        """(job, file, line, link) the person is looking at."""
        view = self.view
        link = None
        if self.items:
            i, j = self.items[self.item]
            link = self.steps[i].links[j] if j is not None else None
        if not view:
            return None, None, None, link
        line, _ = view.chosen_line()
        job = next((k[0] for k, v in self.views.items() if v is view), self.r.job.id)
        return job, view.doc.name, line or 1, link

    def your_viewer(self):
        """e: the file at the line chosen in the person's own viewer, beside, where the
        terminal has panes, else here."""
        s = self.s
        job, rel, line, link = self.chosen_place()
        settings = s.settings
        if link and link.evidence:
            path = os.path.join(link.evidence, rel)
            command = settings.get('editor') or os.environ.get('VISUAL') or \
                os.environ.get('EDITOR') or editor.DEFAULT
            command = command if '{file}' in command else command + ' ' + editor.AT_LINE
            argv = [editor.at(word, path, line) for word in shlex.split(command)]
        else:
            files = self.files_of(job)
            argv = editor.argv(files, files_job(self.review, job), rel, line,
                               settings.get('editor'), settings.get('edit_on') == 'here',
                               s.cache() or self.review.session.out)
        how = panes.chosen(settings.get('panes'))
        done = panes.open_beside(how, argv, os.getcwd(), said=[f'qa_triage: {rel}:{line}'],
                                 directory=self.scripts())
        if done is None:
            failed = s.outside(argv)
            s.flash = failed or f'Back from {argv[0]}.'
        else:
            s.flash = f'{rel}:{line}: {done[1]}'

    def scripts(self):
        """Where the scripts that panes run are made."""
        cache = self.s.cache()
        if not cache:
            return None
        path = os.path.join(cache, 'panes')
        os.makedirs(path, exist_ok=True)
        return path

    def other_file(self):
        s = self.s
        job = self.chosen_place()[0] or self.r.job.id
        typed = s.ask('Open which file of the job? Enter a glob such as remote/*/log/ceph-osd.*, '
                      'or leave empty for its top-level files and its daemons\' logs:')
        if typed is None:
            return
        files = self.files_of(job)
        found = [rel for glob in ([typed] if typed.strip() else ['*', 'remote/*/log/*'])
                 for rel, _ in files.glob(typed.strip() or glob)]
        if not found:
            s.flash = f'No file of job {job} matches {typed}.'
            return
        picked = 0 if len(found) == 1 else s.choose(f'Files of job {job}', found)
        if picked is not None:
            self.open_file(job, found[picked])
            self.focus = 'file'

    def copy(self):
        s = self.s
        if self.focus == 'file' and self.view:
            job, rel, line, _ = self.chosen_place()
            text = self.view.chosen_line()[1]
            what = f'{rel}:{line}: {text or ""}'
        else:
            i = self.items[self.item][0] if self.items else 0
            what = '\n'.join(walk.step_lines(i + 1, self.steps[i], self.r.job.id))
        how = _copy(what)
        s.flash = (f'Copied with {how}.' if how else 'Could not copy to the clipboard.')

    def archive(self):
        return getattr(getattr(self.review, 'args', None), 'archive', None) or 'trial200:/a'

    # The agent beside.

    def agent_beside(self):
        """a: an agent of the person's own, in its program, beside the review, told the
        walkthrough and the step the person is on, in focus.md, which follows them."""
        s = self.s
        agent = self.pick_agent()
        if agent is None:
            return
        job = self.r.job.id
        directory = os.path.join(self.review.session.out or s.cache() or '.', 'walk', job)
        os.makedirs(directory, exist_ok=True)
        workdir = self.r.workdir if self.r.workdir and os.path.isdir(self.r.workdir) else None
        brief = AGENT_BRIEF.format(walkthrough=WALKTHROUGH, focus=FOCUS,
                                   where=where_files(self.archive(), self.run_name, job, workdir))
        for name in ('AGENTS.md', 'CLAUDE.md'):
            with open(os.path.join(directory, name), 'w') as f:
                f.write(brief)
        with open(os.path.join(directory, WALKTHROUGH), 'w') as f:
            f.write(walk.markdown(self.steps, self.run_name, job, self.archive()))
        self.agent_dir, self.focused = directory, None
        self.tell_agent()
        argv = agent.fresh(directory)
        env = {agent.key_env: os.path.expanduser(agent.key_file)} \
            if agent.key_env and agent.key_file else None
        said = [f'qa_triage: {agent.program} beside the walkthrough of job {job}, in '
                f'{directory}.', 'Ask it about the step you are on. It reads focus.md, which '
                'follows you. If it does not know about it, tell it: read AGENTS.md.', '']
        how = panes.chosen(s.settings.get('panes'))
        done = panes.open_beside(how, argv, directory, said=said, env=env,
                                 directory=self.scripts())
        if done is None:
            picked = s.choose(f'No pane can be opened beside the review here: {agent.program}',
                              ['Run it here, on this terminal, until you leave it',
                               'Copy the command, to run in another terminal'],
                              body=['The panes setting opens one in tmux, iTerm2 or WezTerm, '
                                    'if the review is running in one.'])
            command = f'cd {shlex.quote(directory)} && {shlex.join(argv)}'
            if picked == 0:
                s.flash = s.outside(argv, said='\n'.join(said)) or \
                    f'Back from {agent.program}.'
            elif picked == 1:
                how = _copy(command)
                s.flash = (f'Copied: {command}' if how else f'Run: {command}')
        else:
            s.flash = f'{agent.program}: {done[1]}' + (
                '; it reads focus.md, which follows you' if done[0] else '')

    def pick_agent(self):
        """The agent to open beside: the review's analyst, if it has a program of its own;
        else one of those installed, the person choosing if there are several."""
        s = self.s
        analyst = self.review.analyst
        if analyst is not None and analyst.fresh('.'):
            return analyst
        found = []
        for name, what in agents.installed():
            if ':' in name:
                continue
            made = agents.build({'provider': name})
            if made.fresh('.'):
                found.append(made)
        if not found:
            s.flash = ('No agent with a program of its own to talk in (such as Claude Code or '
                       'Bob Shell) is installed here.')
            return None
        if len(found) == 1:
            return found[0]
        picked = s.choose('Which agent to open beside the review? (It costs what it uses.)',
                          [a.program for a in found])
        return found[picked] if picked is not None else None

    def tell_agent(self):
        """Write where the person is to focus.md, for the agent beside, if one was
        opened, when it changes."""
        if not self.agent_dir:
            return
        text = self.focus_text()
        if text == self.focused:
            return
        self.focused = text
        path = os.path.join(self.agent_dir, FOCUS)
        with contextlib.suppress(OSError):
            with open(path + '.part', 'w') as f:
                f.write(text)
            os.replace(path + '.part', path)

    def focus_text(self):
        job, rel, line, link = self.chosen_place()
        i = self.items[self.item][0] if self.items else 0
        step = self.steps[i] if self.steps else None
        out = [f'# Where the person is, in the walkthrough of job {self.r.job.id}', '',
               f'At {time.strftime("%H:%M:%S")}, on step {i + 1} of {len(self.steps)}: '
               f'{step.title if step else ""}.', '', step.text if step else '', '']
        if link:
            out += [f'The line of the step they chose: {link.where}' +
                    (f' of job {link.job}' if link.job != self.r.job.id else '') +
                    (f' (what it shows, as the step says: {link.shows})' if link.shows else '') +
                    (f'; its regex /{link.pattern}/' if link.pattern else '') + '.', '']
        if self.view and rel:
            text = self.view.chosen_line()[1]
            out += [f'In the viewer they are looking at {rel}, line {line}'
                    + (f', filtered by /{self.view.filter.pattern}/' if self.view.filter
                       else '') + ':', '', f'    {text or "(not read yet)"}'[:2000], '']
        out.append(f'The whole walkthrough is in {WALKTHROUGH}.')
        return '\n'.join(out) + '\n'


def viewer_wheel():
    return 3


def files_job(review, job_id):
    """The Job of job_id, of the review's run."""
    for r in review.results:
        if r.job.id == job_id:
            return r.job
    return review.results[0].job


def _wrap(text, width, indent=0, first_indent=None):
    """text cut into lines of at most width, the lines after the first indented."""
    import textwrap
    first = ' ' * (indent if first_indent is None else first_indent)
    if first_indent is None:
        first = ''
    return textwrap.wrap(text, max(10, width), initial_indent=first,
                         subsequent_indent=' ' * indent, break_on_hyphens=False) or \
        ([] if not text else [text[:width]])


def _layout(screen, **changed):
    from .tui import layout
    return layout(screen.cache(), **changed)


def _copy(text):
    from .tui import copy
    return copy(text)
