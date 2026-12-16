"""Run on a host that has the teuthology archive, such as a sepia machine with
/a mounted, so that a job's files are searched where they are instead of being
downloaded. qa_triage sends this file over ssh as the program of `python3 -c`,
and one JSON request on stdin:

    {"op": "list", "root": job directory}
        -> {"files": {path: size}}, or {"missing": true}
    {"op": "siblings", "root": job directory}
        -> {"jobs": [the job directories of its run that are there]}
    {"op": "search", "root": ..., "files": [path], "pattern": regex, "flags": int,
     "max_hits": n, "literals": [literal]} -> {"hits": [[path, line number, text]],
     "gone": [path]}
        (literals is optional: plain strings that every line the regex finds has;
        gone, the files that are not there, as when the archive has pruned them)
    {"op": "read", "root": ..., "path": path, "limit": bytes} -> {"text": text}
    {"op": "cat", "root": ..., "path": path} -> the file, gzip-compressed
    {"op": "scan", "root": ..., "path": path,
     "patterns": {name: [regex, [literal]]}, "first": n, "last": n}
        -> {"marks": {name: {"count": n, "hits": [[n, text]]}}}
    {"op": "tail", "root": ..., "path": path, "lines": n} -> {"hits": [[n, text]]}
    {"op": "range", "root": ..., "path": path, "start": n, "end": n}
        -> {"hits": [[n, text]]}

Paths are relative to root. Lines end only at \\n, and .gz files are read as
they decompress, as qa_triage reads the files it downloads, so that line numbers
agree. It needs only the standard library of Python 3.6.

Given the argument serve (python3 -c PROGRAM serve), it answers requests until
stdin ends instead, one JSON object a line each way, for the review's viewer, which
reads a log a screen at a time where it is (see Book). Each answer has the request's
"seq", and "error" if it failed:

    {"op": "open", "root": ..., "path": path} -> {"id": n, "path": the name the
        archive has it by now, "size": bytes}
    {"op": "lines", "id": n, "start": line, "count": n} -> {"start": line, "lines":
        [text], "known": the lines read so far, "total": n or null until known}
    {"op": "find", "id": n, "pattern": regex, "flags": n, "start": line, "back": bool,
     "budget": seconds} -> {"line": n, "text": text}; {"line": null} if no line has
        it; or {"line": null, "next": line} if the budget ran out first, to go on from
    {"op": "filter", "id": n, "pattern": ..., "flags": ..., "start": line, "most": n,
     "budget": seconds} -> {"hits": [[n, text]], "next": line to go on from, or null
        at the end}
    {"op": "total", "id": n, "budget": seconds} -> {"total": n or null, "known": n}
    {"op": "close", "id": n} -> {}
"""

import collections
import errno
import gzip
import json
import multiprocessing
import os
import re
import shutil
import subprocess
import tempfile
import time
import sys
import zlib

# A search returns at most this much of a line: daemon log lines can be huge.
MAX_TEXT = 10000
PROCESSES = 8
# What a truncated .gz file raises, as a job that died can leave one.
TRUNCATED = (EOFError, zlib.error, getattr(gzip, 'BadGzipFile', OSError))


def _path(root, rel):
    rel = os.path.normpath(rel)
    if os.path.isabs(rel) or rel.startswith('..'):
        raise ValueError('%s is outside the job directory' % rel)
    return os.path.join(root, rel)


def lines(path):
    """The decoded lines of a file; a truncated .gz file ends where it breaks."""
    with (gzip.open(path, 'rb') if path.endswith('.gz') else open(path, 'rb')) as f:
        try:
            for line in f:
                yield line.decode('utf-8', 'replace').rstrip('\n')
        except TRUNCATED:
            return


def _list(root):
    found = {}
    for top, dirs, names in os.walk(root):
        for name in names:
            path = os.path.join(top, name)
            try:
                found[os.path.relpath(path, root)] = os.stat(path).st_size
            except OSError:
                pass
    return found


def _search(args):
    """The (line number, text) of the lines that pattern finds; None if there is no
    file."""
    path, pattern, flags, max_hits, literals = args
    if not os.path.exists(path):
        return None
    regex, hits = re.compile(pattern, flags), []
    try:
        for n, text in (literals and grepped(path, literals)) or enumerate(lines(path), 1):
            if regex.search(text):
                hits.append((n, text[:MAX_TEXT]))
                if len(hits) == max_hits:
                    break
    except OSError:
        pass
    return hits


def scan(numbered, patterns, first, last):
    """{name: {"count": n, "hits": [[n, text]]}} for each of patterns, a dict of
    [regex, [literal]], over numbered, an iterable of (line number, text): how many
    lines it found, and the first and the last of them. A line is matched against
    a regex only if it has one of the regex's literals, plain strings that every
    line it finds has."""
    landmarks = [(name, re.compile(regex), literals)
                 for name, (regex, literals) in patterns.items()]
    every = [literal for _, _, literals in landmarks for literal in literals]
    marks = {name: [0, [], collections.deque(maxlen=last)] for name in patterns}
    for n, text in numbered:
        if not any(literal in text for literal in every):
            continue
        for name, regex, literals in landmarks:
            if any(literal in text for literal in literals) and regex.search(text):
                mark = marks[name]
                mark[0] += 1
                hit = [n, text[:MAX_TEXT]]
                if len(mark[1]) < first:
                    mark[1].append(hit)
                else:
                    mark[2].append(hit)
    return {name: {'count': count, 'hits': head + list(tail)}
            for name, (count, head, tail) in marks.items()}


def grepped(path, literals):
    """(line number, text) of the lines of path that have any of literals, found
    by grep -F, which reads a big log many times faster than Python does, with a
    .gz file decompressed by gzip; or None if there is no grep or gzip."""
    grep, gunzip = shutil.which('grep'), shutil.which('gzip')
    zipped = path.endswith('.gz')
    if not grep or (zipped and not gunzip) or not literals or not all(literals):
        return None
    argv = [grep, '-a', '-n', '-F'] + [arg for literal in literals for arg in ('-e', literal)]

    def found():
        with open(os.devnull, 'wb') as quiet, tempfile.TemporaryFile() as said:
            # A truncated .gz file ends where it breaks, as lines() reads it.
            source = subprocess.Popen([gunzip, '-dc', '--', path], stdout=subprocess.PIPE,
                                      stderr=quiet) if zipped else None
            with subprocess.Popen(argv + ([] if zipped else ['--', path]),
                                  stdin=source.stdout if zipped else quiet,
                                  stdout=subprocess.PIPE, stderr=said) as p:
                if source:
                    source.stdout.close()
                try:
                    for line in p.stdout:
                        n, _, text = line.partition(b':')
                        yield int(n), text.decode('utf-8', 'replace').rstrip('\n')
                finally:
                    # Whoever reads this may stop early, as a search does.
                    for process in (p, source):
                        if process and process.poll() is None:
                            process.kill()
            if source:
                source.wait()
            said.seek(0)
            why = said.read(500).decode('utf-8', 'replace').strip()
        if p.returncode > 1:
            raise OSError('grep failed on %s%s' % (path, ': ' + why if why else ''))
    return found()


def tail(numbered, count):
    return [[n, text[:MAX_TEXT]] for n, text in collections.deque(numbered, maxlen=count)]


def between(numbered, start, end):
    """The lines numbered start to end, inclusive."""
    found = []
    for n, text in numbered:
        if n > end:
            break
        if n >= start:
            found.append([n, text[:MAX_TEXT]])
    return found


# The viewer's books. A book marks where it is in its file every SPAN bytes of text
# or more, so that a jump to a line reads at most that much of the file before it:
# more for a big file, so that the marks of a gzipped one, which keep zlib's state,
# some tens of KB each, stay no more than MOST_MARKS. A server keeps MOST_BOOKS open.
SPAN = 1 << 22
MOST_MARKS = 400
CHUNK = 1 << 16
MOST_BOOKS = 12
# How much more text than its size a gzipped log has, about, for the marks' span.
GZIPPED_RATIO = 12


class Mark:
    """A place in a book's file: raw, the bytes of the file read by then; state, zlib's
    for a gzipped file, to decompress the rest from; text, the bytes of text by then;
    line, the line the next byte of text is in; partial, True if that byte is not the
    line's first."""
    __slots__ = ('raw', 'state', 'text', 'line', 'partial')

    def __init__(self, raw, state, text, line, partial):
        self.raw, self.state, self.text, self.line, self.partial = \
            raw, state, text, line, partial


def _decoded(raw):
    return raw[:MAX_TEXT * 4].decode('utf-8', 'replace')[:MAX_TEXT]


class Book:
    """A file's lines, read from any line: a plain file from the byte a mark keeps, a
    gzipped one decompressed from the zlib state a mark keeps, as zlib's zran example
    does, so that a jump to a line of a log of a GB decompresses a few MB of it, not
    all of it before the line. The marks are made as the file is first read through.
    Lines end only at \\n, and a truncated .gz file ends where it breaks, as lines()
    reads them. f is the file, opened binary and seekable; size, its size."""

    def __init__(self, f, size):
        self.f = f
        self.gz = f.read(2) == b'\x1f\x8b'
        self.span = max(SPAN, size * (GZIPPED_RATIO if self.gz else 1) // MOST_MARKS)
        self.marks, self.chunk = [Mark(0, None, 0, 1, False)], CHUNK
        # The lines read whole so far, and all of them, once read to the end.
        self.known, self.total = 0, None

    def _mark_for(self, line):
        """The index of the last mark before line starts."""
        lo, hi = 0, len(self.marks)
        while hi - lo > 1:
            mid = (lo + hi) // 2
            m = self.marks[mid]
            if m.line < line or m.line == line and not m.partial:
                lo = mid
            else:
                hi = mid
        return lo

    def _chunks(self, mark):
        """The text from mark on, in chunks, marking where it is every span bytes of
        text past the last mark; and, once at the end, how many lines there are."""
        self.f.seek(mark.raw)
        raw, text, line, partial = mark.raw, mark.text, mark.line, mark.partial
        unzip = mark.state.copy() if mark.state is not None else \
            zlib.decompressobj(31) if self.gz else None
        while True:
            data = self.f.read(self.chunk)
            if not data:
                break
            raw += len(data)
            if unzip is None:
                out = data
            else:
                try:
                    if unzip.eof:
                        # The next member of a file of several.
                        unzip = zlib.decompressobj(31)
                    out = unzip.decompress(data)
                    while unzip.eof and unzip.unused_data:
                        rest, unzip = unzip.unused_data, zlib.decompressobj(31)
                        out += unzip.decompress(rest)
                except zlib.error:
                    break
            if out:
                yield out
                text += len(out)
                line += out.count(b'\n')
                partial = not out.endswith(b'\n')
                self.known = max(self.known, line - 1)
            if text >= self.marks[-1].text + self.span:
                self.marks.append(Mark(raw, unzip.copy() if unzip is not None else None,
                                       text, line, partial))
        self.total = line if partial else line - 1
        self.known = self.total

    def numbered(self, start=1):
        """(line number, the line as bytes) of each line from start on."""
        mark = self.marks[self._mark_for(start)]
        n, skip, pending = mark.line, mark.partial, []
        for out in self._chunks(mark):
            parts = out.split(b'\n')
            if len(parts) == 1:
                # A long line goes on.
                pending.append(out)
                continue
            if pending:
                parts[0] = b''.join(pending + [parts[0]])
            tail = parts.pop()
            pending = [tail] if tail else []
            for part in parts:
                if skip:
                    skip = False
                elif n >= start:
                    if n > self.known:
                        self.known = n
                    yield n, part
                n += 1
            self.known = max(self.known, n - 1)
        if pending and not skip and n >= start:
            yield n, b''.join(pending)

    def lines(self, start, count):
        found = []
        for n, raw in self.numbered(start):
            if n >= start + count:
                break
            found.append(_decoded(raw))
        return {'start': start, 'lines': found, 'known': self.known, 'total': self.total}

    def find(self, regex, start, back=False, budget=1.0):
        deadline = time.time() + budget
        if back:
            return self._find_back(regex, start, deadline)
        for i, (n, raw) in enumerate(self.numbered(start), 1):
            text = raw.decode('utf-8', 'replace')
            if regex.search(text):
                return {'line': n, 'text': text[:MAX_TEXT]}
            if not i & 4095 and time.time() > deadline:
                return {'line': None, 'next': n + 1}
        return {'line': None}

    def _find_back(self, regex, before, deadline):
        """The last line before line before that regex finds, a mark's stretch at a
        time, from the one before is in back to the first."""
        index = self._mark_for(before)
        while index >= 0:
            m = self.marks[index]
            first = m.line + (1 if m.partial else 0)
            found = None
            for n, raw in self.numbered(first):
                if n >= before:
                    break
                text = raw.decode('utf-8', 'replace')
                if regex.search(text):
                    found = n, text
            if found:
                return {'line': found[0], 'text': found[1][:MAX_TEXT]}
            before, index = min(before, first), index - 1
            if index >= 0 and time.time() > deadline:
                return {'line': None, 'next': before}
        return {'line': None}

    def filter(self, regex, start, most, budget=1.0):
        deadline, hits = time.time() + budget, []
        for i, (n, raw) in enumerate(self.numbered(start), 1):
            text = raw.decode('utf-8', 'replace')
            if regex.search(text):
                hits.append([n, text[:MAX_TEXT]])
                if len(hits) >= most:
                    return {'hits': hits, 'next': n + 1}
            if not i & 4095 and time.time() > deadline:
                return {'hits': hits, 'next': n + 1}
        return {'hits': hits, 'next': None}

    def count(self, budget=1.0):
        """Read on to the end, within budget, to count the lines."""
        if self.total is None:
            deadline = time.time() + budget
            for _ in self._chunks(self.marks[-1]):
                if time.time() > deadline:
                    break
        return {'total': self.total, 'known': self.known}


def open_here(root, rel):
    """(the file rel of the job directory root, opened, the name the archive has it by
    now, its size): rel.gz if the archive has gzipped it since, as it does older runs'
    logs."""
    path = _path(root, rel)
    if not os.path.exists(path):
        for other, name in ((path + '.gz', rel + '.gz'),
                            (path[:-3], rel[:-3]) if rel.endswith('.gz') else (None, None)):
            if other and os.path.exists(other):
                path, rel = other, name
                break
    f = open(path, 'rb')
    return f, rel, os.fstat(f.fileno()).st_size


def answer_book(books, request, opener=open_here):
    """The answer to a request of the viewer's, from books, {id: Book}."""
    try:
        found = _book_op(books, request, opener)
    except (OSError, ValueError, KeyError, re.error, EOFError) as e:
        if getattr(e, 'errno', None) == errno.ENOENT and request.get('path'):
            found = {'error': "%s is not in this job's archive" % request['path']}
        else:
            found = {'error': '%s: %s' % (type(e).__name__, e)}
    found['seq'] = request.get('seq')
    return found


def _book_op(books, request, opener):
    op = request['op']
    if op == 'open':
        f, real, size = opener(request['root'], request['path'])
        key = max(books, default=0) + 1
        books[key] = Book(f, size)
        while len(books) > MOST_BOOKS:
            books.pop(min(books)).f.close()
        return {'id': key, 'path': real, 'size': size}
    book = books.get(request.get('id'))
    if book is None:
        raise ValueError('no file %s is open: it may have been closed for newer ones'
                         % request.get('id'))
    budget = min(float(request.get('budget', 1.0)), 10.0)
    if op == 'lines':
        return book.lines(max(1, int(request['start'])), min(int(request['count']), 5000))
    if op in ('find', 'filter'):
        regex = re.compile(request['pattern'], int(request.get('flags', 0)))
        start = max(1, int(request['start']))
        if op == 'find':
            return book.find(regex, start, bool(request.get('back')), budget)
        return book.filter(regex, start, min(int(request.get('most', 500)), 5000), budget)
    if op == 'total':
        return book.count(budget)
    if op == 'close':
        books.pop(request['id']).f.close()
        return {}
    raise ValueError('unknown op %s' % op)


def serve(stdin, stdout, opener=open_here):
    """Answer the viewer's requests, a JSON object a line, until stdin ends."""
    books = {}
    for line in stdin:
        if not line.strip():
            continue
        try:
            request = json.loads(line.decode('utf-8') if isinstance(line, bytes) else line)
        except ValueError:
            request = None
        found = answer_book(books, request, opener) if isinstance(request, dict) else \
            {'error': 'ValueError: a request is a JSON object', 'seq': None}
        stdout.write((json.dumps(found) + '\n').encode())
        stdout.flush()
    for book in books.values():
        book.f.close()


def handle(request, out):
    """Answer request, writing the answer to the binary stream out."""
    root, op = request['root'], request['op']
    if op == 'cat':
        path = _path(root, request['path'])
        with open(path, 'rb') as f:
            if path.endswith('.gz'):
                shutil.copyfileobj(f, out)
                return
            packer = zlib.compressobj(1, zlib.DEFLATED, 31)
            for chunk in iter(lambda: f.read(1 << 20), b''):
                out.write(packer.compress(chunk))
            out.write(packer.flush())
        return
    if op == 'list':
        answer = {'files': _list(root)} if os.path.isdir(root) else {'missing': True}
    elif op == 'siblings':
        run = os.path.dirname(os.path.normpath(root))
        answer = {'jobs': sorted(name for name in os.listdir(run)
                                 if os.path.isdir(os.path.join(run, name)))}
    elif op == 'read':
        path = _path(root, request['path'])
        try:
            with (gzip.open(path, 'rb') if path.endswith('.gz') else open(path, 'rb')) as f:
                text = f.read(request['limit']).decode('utf-8', 'replace')
        except (OSError, *TRUNCATED):
            text = ''
        answer = {'text': text}
    elif op in ('scan', 'tail', 'range'):
        path = _path(root, request['path'])
        numbered = enumerate(lines(path), 1)
        if op == 'scan':
            every = [literal for _, literals in request['patterns'].values()
                     for literal in literals]
            answer = {'marks': scan(grepped(path, every) or numbered, request['patterns'],
                                    request['first'], request['last'])}
        elif op == 'tail':
            answer = {'hits': tail(numbered, request['lines'])}
        else:
            answer = {'hits': between(numbered, request['start'], request['end'])}
    elif op == 'search':
        work = [(_path(root, rel), request['pattern'], request['flags'], request['max_hits'],
                 request.get('literals'))
                for rel in request['files']]
        if len(work) > 1:
            # fork, so that the workers have this program, which is not in a file.
            with multiprocessing.get_context('fork').Pool(min(PROCESSES, len(work))) as pool:
                found = pool.map(_search, work, chunksize=1)
        else:
            found = [_search(w) for w in work]
        answer = {'hits': [[rel, n, text] for rel, hits in zip(request['files'], found)
                           for n, text in hits or []],
                  'gone': [rel for rel, hits in zip(request['files'], found) if hits is None]}
    else:
        raise ValueError('unknown op %s' % op)
    out.write(json.dumps(answer).encode())


if __name__ == '__main__':
    if sys.argv[1:] == ['serve']:
        serve(sys.stdin.buffer, sys.stdout.buffer)
        sys.exit(0)
    try:
        handle(json.load(sys.stdin), sys.stdout.buffer)
    except (OSError, ValueError, KeyError, re.error) as e:
        sys.stderr.write('%s: %s\n' % (type(e).__name__, e))
        sys.exit(1)
