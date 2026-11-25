"""How far a change to a node file reaches: which of the lines it changes the job it
was made for, and the examples it repairs, ran.

A lesson changes a node file to place its job. The checks (learn.py) show that the
node's examples still take their paths, and that no job people answered moves; they
do not show that the change stays on the branch of the node its job takes. A change
may also rewrite another branch, or loosen a condition another branch relies on. This
records which lines of the old node file ran when the tree walked the job and the
examples (Ran), maps the change's hunks to those lines (outside), and says what a
hunk outside them is (the branch it is in), so that a person approving the change
sees it.
"""

import ast
import difflib
import sys


class Ran:
    """The lines of some files that run while it is a context: {file name: {line}}.
    The file name is the one a node file is compiled with. It traces the thread it
    is entered in, and only frames of those files."""

    def __init__(self, names):
        self.names, self.lines, self._before = set(names), {}, None

    def __enter__(self):
        self._before = sys.gettrace()
        sys.settrace(self._call)
        return self

    def __exit__(self, *exc):
        sys.settrace(self._before)

    def _call(self, frame, event, arg):
        return self._line if frame.f_code.co_filename in self.names else None

    def _line(self, frame, event, arg):
        if event == 'line':
            self.lines.setdefault(frame.f_code.co_filename, set()).add(frame.f_lineno)
        return self._line


def _children(s):
    kids = []
    for field in ('body', 'orelse', 'finalbody', 'handlers'):
        kids += getattr(s, field, None) or []
    return [k for k in kids if isinstance(k, (ast.stmt, ast.excepthandler))]


class Lines:
    """What each line of a node file's code is, for telling if it ran. A line is part
    of a simple statement (it ran if any line of the statement did), the header of a
    compound one, or the statements before it in its block (they ran if its body did:
    a condition that was only tested is not a branch that ran), or neither: a blank, a comment, an import, EXAMPLES, which are
    never part of a walk. A statement at the top of the file that is not a definition
    is shared by every walk, and is never counted as run."""

    def __init__(self, code):
        self.code, self.tree = code, ast.parse(code)
        # {line: (kind, statement)}, kind 'simple', 'header' or 'shared'.
        self.of = {}
        self._visit(self.tree.body, top=True)

    def _visit(self, stmts, top=False):
        for n, s in enumerate(stmts):
            first = min((k.lineno for k in _children(s)), default=None)
            if top and not isinstance(s, (ast.FunctionDef, ast.ClassDef)):
                if self._never_run(s):
                    continue
                for line in range(s.lineno, s.end_lineno + 1):
                    self.of[line] = ('shared', s)
            elif first is None:
                # A statement before a branch, in the same block, such as the search
                # whose result the branch tests, is part of that branch: a job that
                # only passed it, as its test was false, did not run it.
                after = next((t for t in stmts[n + 1:] if _children(t)), None)
                for line in range(s.lineno, s.end_lineno + 1):
                    self.of[line] = ('setup', after) if after is not None else ('simple', s)
            else:
                for line in range(s.lineno, first):
                    self.of[line] = ('header', s)
                self._visit(_children(s))

    @staticmethod
    def _never_run(s):
        """True for the statements of a node file that no walk ran: imports, a
        docstring, and EXAMPLES."""
        if isinstance(s, (ast.Import, ast.ImportFrom)):
            return True
        if isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant):
            return True
        return isinstance(s, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == 'EXAMPLES' for t in s.targets)

    def ran(self, line, lines):
        """True if line, of this code, ran, when lines are the lines that did; None if
        it is a line that no walk runs (so it says nothing)."""
        found = self.of.get(line)
        if found is None:
            return None
        kind, s = found
        if kind == 'shared':
            return False
        if kind == 'simple':
            return any(n in lines for n in range(s.lineno, s.end_lineno + 1))
        # The body of a branch, which its header, or the statements before it, begin.
        first = min(k.lineno for k in _children(s))
        return any(n in lines for n in range(first, s.end_lineno + 1))

    def branch(self, first, last):
        """What the lines first to last are part of, in words: the branch of the
        node's function they are in (named for the answers it gives), or the function."""
        for s in ast.walk(self.tree):
            if not isinstance(s, ast.FunctionDef):
                continue
            if s.lineno > first or s.end_lineno < first:
                continue
            for b in s.body:
                if b.lineno <= first <= b.end_lineno:
                    kind, owner = self.of.get(first, ('', b))
                    if kind == 'setup' or _children(b):
                        return self._named(owner if kind == 'setup' else b, s)
                    break
            return f'function {s.name}'
        return 'the top of the file'

    def _named(self, b, function):
        leaves = []
        for n in ast.walk(b):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and \
                    n.func.id in ('done', 'go') and n.args and \
                    isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
                leaves.append(n.args[0].value)
        if leaves:
            return (f'the {leaves[0]} branch' if len(leaves) == 1 else
                    f'the {leaves[0]} branch, which also ends in ' +
                    ', '.join(leaves[1:3]))
        test = getattr(b, 'test', None)
        text = ast.get_source_segment(self.code, test) if test is not None else None
        return f'the branch "{" ".join(text.split())[:60]}"' if text else \
            f'a branch of {function.name}'


def hunks(old, new):
    """[(old first, old last, new first, new last)] of what changes in the text new,
    from old, each range of lines from 1, inclusive; a range that has no lines (an
    insertion, or a deletion) is (n, n - 1)."""
    a, b = old.splitlines(), new.splitlines()
    return [(i1 + 1, i2, j1 + 1, j2) for tag, i1, i2, j1, j2 in
            difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
            if tag != 'equal']


def changes(old, new):
    """The changes from the code old to new, as hunks: [dict] with the ranges of
    lines they replace in old ('old') and add in new ('new'), and the branch they
    are in, and, in the walks, whether each ran (see touched)."""
    before, after = Lines(old), Lines(new)
    found = []
    for i1, i2, j1, j2 in hunks(old, new):
        said = [before.ran(n, set()) for n in range(i1, i2 + 1)]
        added = [after.ran(n, set()) for n in range(j1, j2 + 1)]
        if all(x is None for x in said + added):
            # Comments, imports and EXAMPLES: no walk runs them.
            continue
        found.append(dict(old=(i1, i2), new=(j1, j2),
                          branch=before.branch(i1, i2) if i2 >= i1 else after.branch(j1, j2)))
    return found


def touched(hunk, old, new, old_ran, new_ran):
    """True if a walk ran the hunk: a line it replaces or deletes ran in old, or a
    line it adds or replaces ran in the new code, as old_ran and new_ran, the lines
    of each that the walk ran, say."""
    before, after = Lines(old), Lines(new)
    i1, i2 = hunk['old']
    j1, j2 = hunk['new']
    return any(before.ran(n, old_ran) for n in range(i1, i2 + 1)) or \
        any(after.ran(n, new_ran) for n in range(j1, j2 + 1))
