"""The review's file viewer: the files of a job's archive, read a screen at a time
where they are, never copied whole.

On the archive's host, as trial200:/a is, one ssh session stays open for the
viewer, running archive_host.py's serve there, which jumps into a gzipped log of a
GB by decompressing a few MB of it (archive_host.Book). With the job files from
qa-proxy, the same is done here, over https, a stretch of a file at a time; a file
in the cache is read from there.

What the screen asks for is fetched in the background, by a Reader, so that the
screen never waits for the network: a line not here yet is shown as being fetched,
and the screen is drawn again when it comes. View is what one file's part of the
screen shows, without curses: the lines, wrapped or not, scrolled, with the line a
step of a walkthrough points at and what a regex finds highlighted, a line chosen,
and a filter, which shows only the lines a regex finds.
"""

import io
import re
import shlex
import subprocess
import threading
import time
import urllib.error
import urllib.request

from . import archive_host
from .sources import HELPER, ArchiveError, LocalJobFiles, SshJobFiles

# The lines fetched at a time; and the most a filter keeps.
BLOCK = 256
MOST_FILTERED = 20000
# How long the host may search or count before it answers, to go on after: the
# viewer's requests wait for it meanwhile.
SLICE = 0.4
# A line past any file's end: a search back from it starts at the end.
END = 1 << 40
# What the viewer shows in place of a line's characters that a terminal cannot.
UNPRINTABLE = re.compile(r'[\x00-\x08\x0b-\x1f\x7f]')


class Shelf:
    """Where a viewer's files are read: request(dict) answers as archive_host's
    answer_book does."""

    def request(self, request):
        raise NotImplementedError

    def close(self):
        pass


class SshShelf(Shelf):
    """The files of a job's archive on its host, over one ssh session that stays open,
    for archive_host.py's serve; it opens again if it ends."""

    def __init__(self, files):
        with open(HELPER) as f:
            program = f.read()
        self.argv = files.ssh + [files.host, 'python3 -c %s serve' % shlex.quote(program)]
        self.host, self.p, self.seq = files.host, None, 0
        self.lock = threading.Lock()

    def _start(self):
        self.p = subprocess.Popen(self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE)

    def request(self, request):
        """The host's answer; ArchiveError if the session ended, after which the next
        request opens another, in which no file is open."""
        with self.lock:
            if self.p is not None and self.p.poll() is not None:
                _done(self.p)
                self.p = None
            if self.p is None:
                self._start()
            self.seq += 1
            try:
                self.p.stdin.write((archive_host.json.dumps(
                    dict(request, seq=self.seq)) + '\n').encode())
                self.p.stdin.flush()
                line = self.p.stdout.readline()
            except (OSError, ValueError):
                line = b''
            if not line:
                raise ArchiveError(self._ended())
            return archive_host.json.loads(line)

    def _ended(self):
        p, self.p = self.p, None
        try:
            p.kill()
            err = p.stderr.read().decode('utf-8', 'replace').strip().splitlines()
        except (OSError, ValueError):
            err = []
        _done(p)
        return f'the viewer\'s ssh session to {self.host} ended' + (
            f': {err[-1]}' if err else '')

    def close(self):
        with self.lock:
            if self.p and self.p.poll() is None:
                try:
                    self.p.stdin.close()
                    self.p.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    self.p.kill()
            if self.p:
                _done(self.p)
            self.p = None


def _done(p):
    """Close what is left of an ended process's pipes, and reap it."""
    for pipe in (p.stdin, p.stdout, p.stderr):
        try:
            pipe.close()
        except (OSError, ValueError):
            pass
    try:
        p.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


class RangeFile(io.RawIOBase):
    """A file on a web server, read from where it is sought to, a stretch at a time:
    one request for each place a read starts that the last did not end at."""

    def __init__(self, url, size):
        self.url, self.size, self.pos = url, size, 0
        self.stream, self.at = None, None

    def readable(self):
        return True

    def seekable(self):
        return True

    def seek(self, pos, whence=0):
        self.pos = pos if whence == 0 else self.pos + pos if whence == 1 else self.size + pos
        return self.pos

    def tell(self):
        return self.pos

    def read(self, n=-1):
        if self.size is not None and self.pos >= self.size:
            return b''
        if self.stream is None or self.at != self.pos:
            if self.stream:
                self.stream.close()
            request = urllib.request.Request(self.url, headers={
                'User-Agent': 'qa_triage', 'Range': f'bytes={self.pos}-'})
            self.stream, self.at = urllib.request.urlopen(request, timeout=120), self.pos
        data = self.stream.read(n if n >= 0 else 1 << 20)
        self.pos += len(data)
        self.at = self.pos
        return data

    def close(self):
        if self.stream:
            self.stream.close()
        super().close()


class LocalShelf(Shelf):
    """Files read here: given opener(root, rel) -> (file, name, size), as
    archive_host.open_here is for a directory; else the files of a job downloaded
    over https, files, from the cache if they are there, or the web server."""

    def __init__(self, files=None, opener=None):
        self.files, self.books = files, {}
        self.opener = opener or self._open
        self.lock = threading.Lock()

    def _open(self, root, rel):
        files = self.files
        real = files.real(rel)
        kept = files._kept(real) if hasattr(files, '_kept') else None
        if kept:
            f = open(kept, 'rb')
            return f, real, archive_host.os.fstat(f.fileno()).st_size
        if hasattr(files, '_size'):
            size = files._size(real)
            return RangeFile(files.base + real, size or None), real, size or 0
        # Files that are only read a line at a time, as a test's are.
        data = ''.join(line + '\n' for line in files.lines(real)).encode()
        return io.BytesIO(data), real, len(data)

    def request(self, request):
        with self.lock:
            try:
                return archive_host.answer_book(self.books, request, self.opener)
            except urllib.error.URLError as e:
                return {'error': f'{e}', 'seq': None}

    def close(self):
        # The reader's thread may be opening a book for a request: wait for it, so that
        # the books are not changed while they are closed, nor one left open.
        with self.lock:
            books, self.books = self.books, {}
        for book in books.values():
            book.f.close()


def shelf_for(files):
    """The shelf a job's files, as sources.job_files gives them, are read from."""
    if isinstance(files, LocalJobFiles):
        # In a directory here: read where they are, as on the archive's host.
        return LocalShelf(opener=archive_host.open_here)
    return SshShelf(files) if isinstance(files, SshJobFiles) else LocalShelf(files)


class Reader:
    """Does a viewer's requests of its shelf in the background, one at a time, the
    newest of the most urgent first, so that a screen scrolled past is not waited for.
    changed is set when one is done, for the screen to draw again."""

    def __init__(self, shelf):
        self.shelf, self.jobs, self.changed = shelf, [], threading.Event()
        self.cv, self.pending, self.closed = threading.Condition(), set(), False
        self.thread = threading.Thread(target=self._work, daemon=True)
        self.thread.start()

    def submit(self, key, do, urgent=True):
        """do() in the background, unless the job of key waits already."""
        with self.cv:
            if key in self.pending:
                return
            self.pending.add(key)
            self.jobs.append((0 if urgent else 1, key, do))
            self.cv.notify()

    @property
    def busy(self):
        return bool(self.pending)

    def _work(self):
        while True:
            with self.cv:
                while not self.jobs and not self.closed:
                    self.cv.wait()
                if self.closed:
                    return
                best = min(self.jobs, key=lambda j: j[0])[0]
                job = next(j for j in reversed(self.jobs) if j[0] == best)
                self.jobs.remove(job)
            try:
                job[2]()
            except Exception:  # noqa: BLE001 - a job says its own errors
                pass
            finally:
                with self.cv:
                    self.pending.discard(job[1])
                self.changed.set()

    def ask(self, request):
        """The shelf's answer; ArchiveError if it failed."""
        answer = self.shelf.request(request)
        if answer.get('error'):
            raise ArchiveError(answer['error'])
        return answer

    def close(self):
        with self.cv:
            self.closed = True
            self.cv.notify()
        self.shelf.close()


class Document:
    """A file of a job's archive, as the viewer has it: its lines, fetched a block at
    a time as they are wanted."""

    def __init__(self, reader, root, rel):
        self.reader, self.root, self.rel = reader, root, rel
        self.name, self.id, self.size, self.error = rel, None, None, None
        self.blocks, self.total, self.known = {}, None, 0
        self.opening = threading.Lock()
        reader.submit(('count', id(self)), self._count, urgent=False)

    def _open(self):
        with self.opening:
            if self.id is None:
                answer = self.reader.ask({'op': 'open', 'root': self.root, 'path': self.rel})
                self.id, self.name, self.size = answer['id'], answer['path'], answer['size']
        return self.id

    def _ask(self, request):
        """The answer to request, of this file; the file is opened again, once, if it
        failed, as when the host closed it, as it does the oldest of many, or the ssh
        session began again."""
        for again in (True, False):
            try:
                return self.reader.ask(dict(request, id=self._open()))
            except ArchiveError as e:
                if not again:
                    self.error = str(e)
                    raise
                self.id = None

    def _fetch(self, block):
        answer = self._ask({'op': 'lines', 'start': block * BLOCK + 1, 'count': BLOCK})
        self.blocks[block] = answer['lines']
        self._learn(answer)

    def _learn(self, answer):
        self.known = max(self.known, answer.get('known') or 0)
        if answer.get('total') is not None:
            self.total = answer['total']

    def _count(self):
        """How many lines it has, in slices, behind what the screen asks for."""
        if self.total is None:
            try:
                self._learn(self._ask({'op': 'total', 'budget': SLICE}))
            except ArchiveError:
                return
            if self.total is None:
                # Not counted yet: the rest after what waits.
                self.reader.submit(('count', id(self), time.time()), self._count, urgent=False)

    def line(self, n):
        """Line n's text; None if it is being fetched, or past the end."""
        if n < 1:
            return None
        block = (n - 1) // BLOCK
        lines = self.blocks.get(block)
        if lines is None:
            if self.error is None:
                self.reader.submit(('lines', id(self), block), lambda: self._fetch(block))
            return None
        i = (n - 1) % BLOCK
        return lines[i] if i < len(lines) else None

    def last(self):
        """The last line it has: all of them, if counted; else at least those read."""
        return self.total if self.total is not None else max(self.known, 1)

    def find(self, pattern, flags, start, back, going, said, landed):
        """Look for the first line from start that pattern finds, or the last before
        it with back, in slices, in the background, while going() is true: said(text)
        says how far it has got, and landed(line, text) is called with what it found,
        line None if nothing."""
        def look(at=start):
            if not going():
                return
            try:
                answer = self._ask({'op': 'find', 'pattern': pattern, 'flags': flags,
                                    'start': at, 'back': back, 'budget': SLICE})
            except ArchiveError as e:
                said(f'error: {e}')
                return
            if answer.get('next') is not None:
                said(f'searching {"back from" if back else "past"} line {answer["next"]:,}...')
                self.reader.submit(('find', id(self), answer['next'], time.time()),
                                   lambda: look(answer['next']))
                return
            landed(answer.get('line'), answer.get('text'))
        self.reader.submit(('find', id(self), start, time.time()), look)

    def filter(self, pattern, flags, hits, going):
        """Fill hits, a list, with [line, text] of the lines pattern finds, in slices,
        in the background, while going() is true."""
        def more(at=1):
            if not going():
                return
            try:
                answer = self._ask({'op': 'filter', 'pattern': pattern, 'flags': flags,
                                    'start': at, 'most': 2000, 'budget': SLICE})
            except ArchiveError as e:
                hits.append([0, f'error: {e}'])
                hits_done[0] = True
                return
            hits.extend(answer['hits'])
            if answer.get('next') and len(hits) < MOST_FILTERED and going():
                self.reader.submit(('filter', id(self), answer['next'], id(hits)),
                                   lambda: more(answer['next']))
            else:
                hits_done[0] = True
        hits_done = [False]
        self.reader.submit(('filter', id(self), 1, id(hits)), more)
        return hits_done


def printable(text):
    return UNPRINTABLE.sub('·', text.expandtabs(8))


class Filter:
    """A filter of a view: the lines its regex finds, [[line, text]], as they come."""

    def __init__(self, view, pattern, flags):
        self.pattern, self.regex = pattern, re.compile(pattern, flags)
        self.hits, self.chosen, self.top, self.alive = [], 0, 0, True
        self.done = view.doc.filter(pattern, flags, self.hits, lambda: self.alive)


class View:
    """What a part of the screen shows of a document, without curses: rows of
    (text, style) pieces, the styles gutter, chosen (the gutter of the line chosen),
    text, target (the line a step points at), found (what the regex finds), waiting
    (a line being fetched) and note."""

    def __init__(self, doc, line=1, pattern=None, flags=0):
        self.doc, self.wrap, self.left = doc, False, 0
        self.target, self.cursor, self.top = None, max(1, line), max(1, line - 5)
        self.regex, self.pattern, self.flags = None, None, 0
        # The rows it has, as it was last drawn: until then, a screen's, about.
        self.filter, self.said, self.height = None, '', 40
        self.searching = 0
        self.set_pattern(pattern, flags)
        if line:
            self.target = line

    def set_pattern(self, pattern, flags=0):
        """What to highlight, and n and N look for; '' or None for nothing."""
        try:
            self.regex = re.compile(pattern, flags) if pattern else None
            self.pattern, self.flags = pattern or None, flags
        except re.error as e:
            self.said = f'error: not a regex: {e}'

    def goto(self, line, target=False):
        """Choose line, showing it a few lines down from the top."""
        self.cursor = max(1, line)
        if target:
            self.target = self.cursor
        if not self.top <= self.cursor < self.top + self.height - 1:
            self.top = max(1, self.cursor - max(1, self.height // 4))

    def last(self):
        return len(self.filter.hits) if self.filter else self.doc.last()

    def move(self, by):
        """Move the line chosen by by lines (of the filter's, if one is on)."""
        if self.filter:
            f = self.filter
            f.chosen = max(0, min(len(f.hits) - 1, f.chosen + by))
            if f.chosen < f.top:
                f.top = f.chosen
            elif f.chosen >= f.top + self.height:
                f.top = f.chosen - self.height + 1
            return
        last = self.doc.last()
        self.cursor = max(1, min(last, self.cursor + by))
        if self.cursor < self.top:
            self.top = self.cursor
        elif self.cursor >= self.top + self.rows_fit():
            self.top = max(1, self.cursor - self.rows_fit() + 1)

    def scroll(self, by):
        """Scroll by by lines, the line chosen staying on the screen."""
        if self.filter:
            f = self.filter
            f.top = max(0, min(max(0, len(f.hits) - self.height), f.top + by))
            f.chosen = max(f.top, min(f.chosen, f.top + self.height - 1))
            return
        self.top = max(1, min(max(1, self.doc.last() - self.height + 1), self.top + by))
        self.cursor = max(self.top, min(self.cursor, self.top + self.rows_fit() - 1))

    def rows_fit(self):
        """How many lines fit from the top: fewer wrapped."""
        if not self.wrap:
            return self.height
        used, n, width = 0, self.top, getattr(self, 'text_width', 80)
        while used < self.height:
            text = self.doc.line(n)
            used += max(1, -(-len(printable(text or '')) // max(1, width)))
            if used > self.height:
                break
            n += 1
        return max(1, n - self.top)

    def end(self):
        if self.filter:
            self.move(len(self.filter.hits))
        else:
            self.goto(self.doc.last())

    def chosen_line(self):
        """(line, text) of the line chosen; text None if it is not here yet."""
        if self.filter:
            f = self.filter
            return tuple(f.hits[f.chosen]) if f.hits else (None, None)
        return self.cursor, self.doc.line(self.cursor)

    def set_filter(self, pattern, flags=0):
        """Show only the lines pattern finds; None to show them all again."""
        if self.filter:
            self.filter.alive = False
        self.filter = None
        if pattern:
            try:
                self.filter = Filter(self, pattern, flags)
            except re.error as e:
                self.said = f'error: not a regex: {e}'

    def leave_filter(self):
        """Back to all the lines, at the one the filter had chosen."""
        line, _ = self.chosen_line()
        self.set_filter(None)
        if line:
            self.goto(line)

    def search(self, back=False, start=None):
        """Go to the next line the regex finds after the one chosen, or the last before
        it with back, as the host finds it; or the first from line start."""
        if not self.regex:
            self.said = 'No regex to search for. Press / to enter one.'
            return
        if self.filter:
            self.leave_filter()
        self.searching += 1
        mine = self.searching

        def going():
            return mine == self.searching

        def said(text):
            if going():
                self.said = text

        def landed(line, text):
            if not going():
                return
            if line is None:
                self.said = (f'No line {"before" if back else "after"} line {self.cursor:,} '
                             f'matches /{self.pattern}/.' if start is None else
                             f'No line matches /{self.pattern}/.')
            else:
                self.said = ''
                self.goto(line, target=start is not None)
        self.said = f'searching for /{self.pattern}/...'
        at = start if start is not None else self.cursor if back else self.cursor + 1
        self.doc.find(self.pattern, self.flags, at, back, going, said, landed)

    def title(self):
        """The line above the file: its name, where it is, and what is on."""
        doc = self.doc
        total = f'{doc.total:,}' if doc.total is not None else f'{doc.known:,}+'
        where = (f'filter /{self.filter.pattern}/: {len(self.filter.hits):,} line'
                 f'{"" if len(self.filter.hits) == 1 else "s"}' +
                 ('' if self.filter.done[0] else ' so far') if self.filter else
                 f'line {self.cursor:,} of {total}')
        return (f'{doc.name}  {where}' + ('  wrap' if self.wrap else '') +
                (f'  /{self.pattern}/' if self.pattern and not self.filter else ''))

    def rows(self, height, width):
        """The rows the view shows in height rows of width columns: [(pieces, line)],
        line the file's line number of the row, or None."""
        self.height = max(1, height)
        doc = self.doc
        digits = max(5, len(f'{doc.last():,}'.replace(',', '')))
        text_width = max(10, width - digits - 2)
        self.text_width = text_width
        out = []
        if doc.error and not doc.blocks:
            return [([(f'error: {doc.error}', 'note')], None)]
        if self.filter:
            f = self.filter
            if not f.hits:
                return [([('filtering...' if not f.done[0] else
                           f'No line matches /{f.pattern}/.', 'note')], None)]
            numbered = [(n, text, i == f.chosen)
                        for i, (n, text) in enumerate(f.hits[f.top:f.top + height], f.top)]
        else:
            numbered = []
            n = self.top
            while len(numbered) < height:
                if doc.total is not None and n > doc.total:
                    break
                numbered.append((n, doc.line(n), n == self.cursor))
                n += 1
        for n, text, chosen in numbered:
            if len(out) >= height:
                break
            gutter = (f'{n:>{digits}} ', 'chosen' if chosen else 'gutter')
            if text is None:
                out.append(([gutter, ('…', 'waiting')], n))
                continue
            text = printable(text)
            style = 'target' if n == self.target and not self.filter else 'text'
            regex = self.filter.regex if self.filter else self.regex
            spans = [m.span() for m in regex.finditer(text) if m.end() > m.start()] \
                if regex else []
            if self.wrap:
                pieces_rows = [text[i:i + text_width]
                               for i in range(0, max(1, len(text)), text_width)] or ['']
                starts = range(0, max(1, len(text)), text_width)
            else:
                pieces_rows, starts = [text[self.left:self.left + text_width]], [self.left]
            for k, (part, at) in enumerate(zip(pieces_rows, starts)):
                if len(out) >= height:
                    break
                lead = gutter if k == 0 else (' ' * (digits + 1), 'gutter')
                out.append(([lead] + _pieces(part, at, spans, style), n))
        return out


def _pieces(part, at, spans, style):
    """part of a line, from column at, as (text, style) pieces, what spans found in
    it styled found."""
    pieces, x = [], 0
    for start, end in spans:
        start, end = max(0, start - at), min(len(part), end - at)
        if end <= x or start >= len(part):
            continue
        start = max(start, x)
        if start > x:
            pieces.append((part[x:start], style))
        pieces.append((part[start:end], 'found'))
        x = end
    if x < len(part) or not pieces:
        pieces.append((part[x:], style))
    return pieces
