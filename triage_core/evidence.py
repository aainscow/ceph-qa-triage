"""An item's evidence: the files it is decided from, and the lines cited from them.

Every answer cites the lines it rests on as Hits, a file, a line number and the
line's text, so that a person can check it, and an agent's quotes can be found.
A domain gives its items' files through a reader with the interface Directory
has: glob, lines, search, search_files, scan, tail, between, text and real. A job's
archive, read over ssh or https, is one (qa_triage's sources); a directory of text
files that a domain writes for each item, as a snapshot of a tracker issue, is
another, read here.
"""

import fnmatch
import os
import re
from dataclasses import dataclass, field


@dataclass
class Hit:
    file: str
    line: int
    text: str
    # Where in text the regex that found the line matched, as (start, end): what a
    # person reading the line looks for. None for a line read whole, such as a tail's.
    match: tuple = field(default=None, compare=False)


def found_in(rel, n, text, regex):
    """The Hit of a line of rel that regex found."""
    m = regex.search(text)
    return Hit(rel, n, text, m.span() if m else None)


def scan(numbered, patterns, first, last):
    """{name: (count, [Hit])} for each of patterns, {name: (regex, [literal])}, in
    numbered, the (number, text) of rel's lines: how many lines each found, and the
    first and last of them. A line is matched against a regex only if it has one of
    its literals."""
    regexes = {name: (re.compile(regex), literals)
               for name, (regex, literals) in patterns.items()}
    found = {name: [0, [], []] for name in patterns}
    for n, text in numbered:
        for name, (regex, literals) in regexes.items():
            if literals and not any(literal in text for literal in literals):
                continue
            if regex.search(text):
                mark = found[name]
                mark[0] += 1
                (mark[1] if len(mark[1]) < first else mark[2]).append((n, text))
                del mark[2][:-last or len(mark[2])]
    return {name: (count, heads + tails) for name, (count, heads, tails) in found.items()
            if count}


class Directory:
    """The evidence of an item kept as text files in a directory of its own, such as
    a snapshot of a tracker issue: issue.txt, description.md, journal/0001.md. Paths
    are relative to it; '*' matches within one path component."""

    def __init__(self, root):
        self.root = os.path.abspath(root)

    def _path(self, rel):
        path = os.path.abspath(os.path.join(self.root, rel))
        if os.path.commonpath([path, self.root]) != self.root:
            raise ValueError(f'{rel} is outside the evidence')
        return path

    def glob(self, pattern):
        """[(path, size)] of the files whose paths match pattern."""
        parts, found = pattern.split('/'), []
        for top, dirs, files in os.walk(self.root):
            dirs.sort()
            for name in sorted(files):
                rel = os.path.relpath(os.path.join(top, name), self.root)
                pieces = rel.split(os.sep)
                if len(pieces) == len(parts) and \
                        all(fnmatch.fnmatchcase(a, b) for a, b in zip(pieces, parts)):
                    found.append(('/'.join(pieces), os.path.getsize(os.path.join(top, name))))
        return sorted(found)

    def real(self, rel):
        return rel

    def lines(self, rel, size=None):
        with open(self._path(rel), encoding='utf-8', errors='replace') as f:
            for line in f:
                yield line.rstrip('\n')

    def _numbered(self, rel):
        return enumerate(self.lines(rel), 1) if self.glob(rel) else iter(())

    def search(self, pattern, regex, max_hits=3, literals=()):
        """The first max_hits lines of each file matching pattern that regex finds."""
        return self.search_files(self.glob(pattern), regex, max_hits, literals)

    def search_files(self, found, regex, max_hits=3, literals=()):
        hits = []
        for rel, _ in found:
            hits += [found_in(rel, n, text, regex) for n, text in self._numbered(rel)
                     if (not literals or any(lit in text for lit in literals))
                     and regex.search(text)][:max_hits]
        return hits

    def scan(self, rel, patterns, first=20, last=20):
        regexes = {name: re.compile(regex) for name, (regex, _) in patterns.items()}
        return {name: (count, [found_in(rel, n, text, regexes[name]) for n, text in hits])
                for name, (count, hits) in scan(self._numbered(rel), patterns, first,
                                                last).items()}

    def tail(self, rel, count=50):
        """The last count lines of rel, as hits."""
        return [Hit(rel, n, text) for n, text in list(self._numbered(rel))[-count:]]

    def between(self, rel, start, end):
        """The lines of rel numbered start to end, as hits."""
        return [Hit(rel, n, text) for n, text in self._numbered(rel) if start <= n <= end]

    def text(self, rel, limit=1 << 20):
        if not self.glob(rel):
            return ''
        with open(self._path(rel), encoding='utf-8', errors='replace') as f:
            return f.read(limit)
