"""The evidence directory a judge works in."""

import os
import re
import string
from collections import deque

import yaml

from .agents import PROMPTS, schema
from .fingerprint import compact
from .sources import size_bytes

FULL_LOG_LIMIT = 20 << 20
HEAD_LINES = 2000
TAIL_LINES = 20000
_ERRORS = re.compile(r'FAILED|Failure|Traceback|Exception|Error|error:|assert|abort|'
                     r'Segmentation|[Tt]imed out|timeout|[Ff]ailed', re.S)
_WORDS = re.compile(r'[a-z0-9_]{3,}')
MAX_EXCERPTS = 2000
MAX_TEMPLATES = 120
TAIL_TEMPLATES = 60
LINE_LIMIT = 400
CANDIDATES = 6


def _words(text):
    return set(_WORDS.findall(text.lower()))


def near(finding, problems):
    """The problems that hang in the tree on the finding's path, above or below
    where it stopped."""
    if not finding:
        return []
    where = finding.where
    return [p for p in problems if p.tree and (where == p.tree or
                                               where.startswith(p.tree + '/') or
                                               p.tree.startswith(where + '/'))]


def similar(job, problems, n=CANDIDATES):
    """The n problems whose text shares most words with the job's."""
    words = _words(job.description + ' ' + job.reason)

    def score(p):
        theirs = _words(' '.join([p.title, p.notes] +
                                 [r.pattern for r in p.match.values()]))
        return len(words & theirs) / (len(words | theirs) or 1)

    return sorted(problems, key=score, reverse=True)[:n]


def _write(workdir, name, text):
    with open(os.path.join(workdir, name), 'w') as f:
        f.write(text)


def _copy_log(files, workdir):
    """Copy teuthology.log (only its start and end if it is big); return its lines'
    error excerpts and its tail."""
    found = files.glob('teuthology.log')
    if not found:
        return [], []
    rel, size = found[0]
    big = size_bytes(size) > FULL_LOG_LIMIT
    errors, tail = deque(maxlen=MAX_EXCERPTS), deque(maxlen=TAIL_LINES)
    with open(os.path.join(workdir, 'teuthology.log'), 'w') as out:
        for n, line in enumerate(files.lines(rel, size), 1):
            if _ERRORS.search(line):
                errors.append((n, line))
            if not big or n <= HEAD_LINES:
                out.write(line + '\n')
            if not big or n > HEAD_LINES:
                tail.append((n, line))
        if big and tail:
            out.write(f'[... cut by qa_triage; the last {len(tail)} lines follow ...]\n')
            out.writelines(line + '\n' for _, line in tail)
    return compact(errors)[-MAX_TEMPLATES:], compact(list(tail)[-150:])[-TAIL_TEMPLATES:]


# The inline prompt gives the files in this order, so that the part that is the
# same for every job of a run (the instructions and index.txt) comes first and
# can be cached.
INLINE_FILES = ('index.txt', 'candidates.yaml', 'checks.txt', 'job.yaml', 'explanation.txt',
                'excerpts.txt')
HOW = {
    'files': 'Everything you need is in the current directory: read only these files, '
             'run no network commands and change nothing.',
    'inline': 'The files are included at the end of this prompt, so you need no tools.',
}


def gather(workdir, files, result, problems):
    """Fill workdir with the evidence for result.job."""
    job = result.job
    os.makedirs(workdir, exist_ok=True)
    _write(workdir, 'job.yaml', yaml.safe_dump({
        'run': job.run, 'job': job.id, 'status': job.status,
        'description': job.description, 'failure_reason': job.reason,
        'archive': files.base}, sort_keys=False, width=1000))

    errors, tail = _copy_log(files, workdir)
    _write(workdir, 'excerpts.txt',
           '# The last error-looking lines of teuthology.log (line: text)\n' +
           '\n'.join(line[:LINE_LIMIT] for line in errors) +
           '\n\n# The last lines of teuthology.log\n' +
           '\n'.join(line[:LINE_LIMIT] for line in tail) + '\n')

    finding = result.finding
    _write(workdir, 'explanation.txt',
           '\n'.join(finding.lines(LINE_LIMIT) if finding else
                     ['The tree did not look at this job.']) + '\n')

    lines = []
    for pid, kind, check, hits in result.checks:
        lines.append(f'{pid} {kind} {check}: ' + ('found' if hits else 'not found'))
        lines += [f'    {h.file}:{h.line}: {h.text[:LINE_LIMIT]}' for h in hits]
    _write(workdir, 'checks.txt', '\n'.join(lines or ['No candidate checks ran.']) + '\n')

    texts, seen = [], set()
    for p in result.candidates + near(finding, problems) + similar(job, problems):
        if p.id not in seen:
            seen.add(p.id)
            with open(p.source) as f:
                texts.append(f.read())
    _write(workdir, 'candidates.yaml', '\n---\n'.join(texts))
    _write(workdir, 'index.txt', ''.join(f'{p.id} [{p.kind}] {p.title}\n' for p in problems))


def build(workdir, files, result, problems):
    """Fill workdir with the evidence for result.job.

    Returns {'inline': prompt, 'files': prompt}: the first includes the evidence,
    the second asks the agent to read it from workdir.
    """
    gather(workdir, files, result, problems)
    with open(os.path.join(PROMPTS, 'judge.md')) as f:
        template = string.Template(f.read())
    evidence = ''
    for name in INLINE_FILES:
        with open(os.path.join(workdir, name)) as f:
            evidence += f'\n=== {name} ===\n{f.read()}'
    prompts = {mode: template.substitute(how=HOW[mode], schema=schema(),
                                         evidence=evidence if mode == 'inline' else '')
               for mode in HOW}
    for mode, prompt in prompts.items():
        _write(workdir, f'prompt-{mode}.md', prompt)
    return prompts


def quote_found(workdir, quote):
    """True if quote['text'] is in the file it names inside workdir. A quote of
    several lines, such as a traceback, must be in as many lines one after
    another. A quoted line may start with the line number that the read_file
    tool puts before it."""
    rel = os.path.normpath(quote.get('file', ''))
    text = quote.get('text', '').strip()
    if not text or rel.startswith('..') or os.path.isabs(rel):
        return False
    path = os.path.join(workdir, rel)
    if not os.path.isfile(path):
        return False
    wanted = [{t, re.sub(r'^\d+: ', '', t)}
              for t in (line.strip() for line in text.splitlines()) if t]
    with open(path, errors='replace', newline='\n') as f:
        lines = f.read().split('\n')
    return any(all(any(t in lines[i + j] for t in texts) for j, texts in enumerate(wanted))
               for i in range(len(lines) - len(wanted) + 1))
