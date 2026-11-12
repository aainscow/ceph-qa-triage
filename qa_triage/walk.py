"""Take me through it: why a job's result is what it is, a step at a time, each step
with the lines of the logs it rests on, for the review's viewer to open beside it
(v), so that a person can see for themselves whether each is so.

The steps come from what the result has already: how the analyst or the judge says
to check it, each quote with where the logs have it; the tree's questions, each
answer with the lines it was decided by; and the records' checks, each with its
regex and the lines it found, or the file it found nothing in. Each link is a file
of the job's archive, a line, and a regex: what to highlight, and to look for. A
quote whose place in the logs is not known, as in a result from before that was
kept, has no line: the viewer finds the first line its regex finds. So nothing has
to be asked of the judge again.
"""

import os
import re
from dataclasses import dataclass, field

from . import pack, report
from .agents import readable
from .db import label

# A link's line that is the last its regex finds, as teuthology's summary of a job is.
LAST = -1
# The evidence files a quote can be from, that are the job's teuthology.log.
FROM_TEUTHOLOGY = ('excerpts.txt', 'teuthology.log')
# The most of a failure reason a link looks for.
REASON = 120


@dataclass
class Link:
    """A line of a job's logs that a step rests on: file, of the job's archive, by the
    name it has there now, or a glob, for a check that found nothing in any file it
    matches; line, or 0 for the first that pattern finds, or LAST for the last; pattern,
    a regex, what to
    highlight and to look for; text, the line, if known; shows, what it shows, as the
    agent said; job, the job whose archive it is in; evidence, the directory of the
    evidence the file is in, for one that is not the archive's."""
    file: str
    line: int = 0
    pattern: str = ''
    text: str = ''
    shows: str = ''
    job: str = ''
    flags: int = 0
    evidence: str = ''

    @property
    def where(self):
        return f'{self.file}:{self.line}' if self.line > 0 else self.file


@dataclass
class Step:
    """A step of a walkthrough: the part it is in, its title, what it says, and the
    lines it rests on; and, for the tree's, the path of the node that asked it ('' the
    root's), for a person who doubts it to name."""
    part: str
    title: str
    text: str = ''
    links: list = field(default_factory=list)
    node: str = None


def _escaped(text, most=200):
    """A regex that finds text, as the logs have it: its first line, at most most
    characters of it."""
    return re.escape(text.strip()[:most]) if text and text.strip() else ''


def _quote_links(quote, job, workdir):
    """The links of a line an agent quotes: the lines of the logs that have it, as the
    result keeps them; else where the evidence says it is from; else the file it is
    from, for the viewer to find it in."""
    shows = str(quote.get('shows') or '').strip()
    logged = pack._as_logged(quote.get('text', ''))
    pattern = _escaped(logged)
    rows = [row for row in quote.get('lines') or [] if isinstance(row, list) and len(row) > 2]
    if rows and quote.get('archived', True):
        out = []
        for file, line, text, *span in rows:
            match = span[0] if span and isinstance(span[0], list) and len(span[0]) == 2 else None
            found = _escaped(text[match[0]:match[1]]) if match and match[1] > match[0] else ''
            out.append(Link(file, int(line), found or pattern, text, shows, job))
        return out
    at = str(quote.get('at') or '')
    if re.search(r':\d+$', at):
        file, line = at.rsplit(':', 1)
        return [Link(file, int(line), pattern, logged, shows, job)]
    rel = os.path.normpath(str(quote.get('file') or ''))
    if rel in FROM_TEUTHOLOGY:
        return [Link('teuthology.log', 0, pattern, logged, shows, job)]
    if rel.startswith('remote/'):
        return [Link(rel, 0, pattern, logged, shows, job)]
    if workdir and not rel.startswith('..') and not os.path.isabs(rel):
        # A file of the evidence, such as checks.txt: there, in the cache.
        return [Link(rel, 0, pattern, logged, shows, job, evidence=workdir)]
    return []


def _told(r):
    """(the account that tells the failure, who told it, the job its quotes are from):
    the analyst's, else the judge's, else the judge's check's; or Nones."""
    for a, who in ((r.analysis, 'analyst'), (r.agent, 'judge'), (r.opinion, 'judge')):
        if a and pack.told(a):
            name = a.get('analyst') if who == 'analyst' else a.get('judge')
            job = (a.get('job') if who == 'analyst' else None) or r.group or r.job.id
            return a, f'the {who} ({readable(name)})' if name else f'the {who}', job
    return None, None, None


def steps(r):
    """The walkthrough of r, a job's result: [Step]."""
    out = []
    reason = (r.job.reason or '').strip()
    first = []
    start = report.start(r).strip(' ()')
    if start:
        file, _, line = start.rpartition(':')
        first.append(Link(r.names.get(file, file), int(line), job=r.job.id,
                          shows='where the tree says to start reading'))
    if r.job.status != 'dead':
        # teuthology's summary of a job that ended, at the end of its log; a dead job's
        # has none.
        first.append(Link('teuthology.log', LAST, r'^failure_reason:', job=r.job.id,
                          shows='the failure, as teuthology\'s summary of the job gives it'))
    out.append(Step('failure', 'What failed', reason or r.job.status or '', first))
    told, who, job = _told(r)
    if told:
        workdir = r.workdir if job == r.job.id or job == r.group else ''
        explanation = str(told.get('explanation') or told.get('summary') or '').strip()
        if explanation:
            out.append(Step('agent', f'What {who} found', explanation))
        quoted = set()
        for n, step in enumerate(pack.steps(told), 1):
            quotes = [q for q in step.get('evidence') or [] if isinstance(q, dict)]
            quoted |= {id(q) for q in quotes}
            said = ' '.join(t for t in (str(step.get('do') or '').strip(),
                                        str(step.get('finds') or '').strip()) if t)
            out.append(Step('agent', str(step.get('title') or f'Step {n}').strip().rstrip('.'),
                            said, [link for q in quotes for link in _quote_links(q, job, workdir)]))
        rest = [q for q in pack.quotes(told) if id(q) not in quoted]
        if rest:
            out.append(Step('agent', 'Other lines it quotes', '',
                            [link for q in rest for link in _quote_links(q, job, workdir)]))
    if r.finding:
        for s in r.finding.steps:
            links = []
            for h in s.evidence:
                match = h.match if h.match and h.match[1] > h.match[0] else None
                links.append(Link(r.names.get(h.file, h.file), h.line,
                                  _escaped(h.text[match[0]:match[1]]) if match else '',
                                  h.text, job=r.job.id))
            out.append(Step('tree', s.question, f'{s.answer}: {s.says}', links, node=s.node))
    for pid, kind, check, hits in r.checks:
        pattern = check.pattern.pattern
        found = 'found' if hits else 'found nothing'
        meaning = {'exclude': 'a match rules the record out',
                   'confirm': 'the record needs a match',
                   'deep': 'the record needs a match'}.get(kind, '')
        links = [Link(r.names.get(h.file, h.file), h.line, pattern, h.text, job=r.job.id,
                      flags=check.pattern.flags) for h in hits] or \
            [Link(check.file, 0, pattern, job=r.job.id, flags=check.pattern.flags,
                  shows='no line matches this')]
        out.append(Step('records', f'{label(pid)}\'s {kind} check {found}',
                        f'{check.file}: /{pattern}/' + (f', {meaning}' if meaning else ''),
                        links))
    verdict = f'{r.verdict}' + (f' {r.problem.label} ({r.problem.title})' if r.problem else '')
    out.append(Step('verdict', 'Conclusion', f'{verdict}, {"matched" if r.sure else "unmatched"}: '
                                      f'{report.why(r)}.'))
    return out


PARTS = {'failure': 'The failure', 'agent': 'How it was found', 'tree': 'The tree\'s questions',
         'records': 'The records\' checks', 'verdict': 'The verdict'}


def markdown(steps_, run, job_id, archive, chosen=None):
    """The walkthrough in Markdown, for an agent to read beside the person: each step
    and its links, with where the files are; the step chosen marked."""
    out = [f'# Walkthrough of job {job_id} of {run}', '',
           f'The job\'s files are in the archive at {archive}/{run}/{job_id}/ '
           '(file:line below are relative to it).', '']
    part = None
    for n, s in enumerate(steps_, 1):
        if s.part != part:
            out += [f'## {PARTS.get(s.part, s.part)}', '']
            part = s.part
        out += step_lines(n, s, job_id, chosen == n - 1) + ['']
    return '\n'.join(out)


def step_lines(n, step, job_id, chosen=False):
    """A step of a walkthrough, numbered n, in Markdown: what it says, and each line of
    the logs it rests on, where it is and what it is."""
    mark = ' **<- the person is on this step**' if chosen else ''
    out = [f'{n}. **{step.title}.** {step.text}{mark}'.rstrip()]
    for link in step.links:
        where = link.where if not link.evidence else \
            f'{os.path.join(link.evidence, link.file)} (evidence, here)'
        if link.job and link.job != job_id and not link.evidence:
            where = f'{where} of job {link.job}'
        out.append(f'   - {where}' + (f': {link.shows}' if link.shows else '') +
                   (f'; regex /{link.pattern}/' if link.pattern else ''))
        if link.text:
            out.append(f'     `{link.text[:400]}`')
    return out
