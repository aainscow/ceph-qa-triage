"""Run on a host that has the teuthology archive, such as a sepia machine with
/a mounted, so that a job's files are searched where they are instead of being
downloaded. qa_triage sends this file over ssh as the program of `python3 -c`,
and one JSON request on stdin:

    {"op": "list", "root": job directory}
        -> {"files": {path: size}}, or {"missing": true}
    {"op": "search", "root": ..., "files": [path], "pattern": regex, "flags": int,
     "max_hits": n} -> {"hits": [[path, line number, text]]}
    {"op": "read", "root": ..., "path": path, "limit": bytes} -> {"text": text}
    {"op": "cat", "root": ..., "path": path} -> the file, gzip-compressed

Paths are relative to root. Lines end only at \\n, and .gz files are read as
they decompress, as qa_triage reads the files it downloads, so that line numbers
agree. It needs only the standard library of Python 3.6.
"""

import gzip
import json
import multiprocessing
import os
import re
import shutil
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
    path, pattern, flags, max_hits = args
    regex, hits = re.compile(pattern, flags), []
    try:
        for n, text in enumerate(lines(path), 1):
            if regex.search(text):
                hits.append((n, text[:MAX_TEXT]))
                if len(hits) == max_hits:
                    break
    except OSError:
        pass
    return hits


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
    elif op == 'read':
        try:
            with open(_path(root, request['path']), 'rb') as f:
                text = f.read(request['limit']).decode('utf-8', 'replace')
        except OSError:
            text = ''
        answer = {'text': text}
    elif op == 'search':
        work = [(_path(root, rel), request['pattern'], request['flags'], request['max_hits'])
                for rel in request['files']]
        if len(work) > 1:
            # fork, so that the workers have this program, which is not in a file.
            with multiprocessing.get_context('fork').Pool(min(PROCESSES, len(work))) as pool:
                found = pool.map(_search, work, chunksize=1)
        else:
            found = [_search(w) for w in work]
        answer = {'hits': [[rel, n, text] for rel, hits in zip(request['files'], found)
                           for n, text in hits]}
    else:
        raise ValueError('unknown op %s' % op)
    out.write(json.dumps(answer).encode())


if __name__ == '__main__':
    try:
        handle(json.load(sys.stdin), sys.stdout.buffer)
    except (OSError, ValueError, KeyError, re.error) as e:
        sys.stderr.write('%s: %s\n' % (type(e).__name__, e))
        sys.exit(1)
