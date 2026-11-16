"""How broad each leaf of the tree is, and what people placed the jobs that end at it
in: so that where the tree stops at a symptom that many problems share, an analyst
splits it with nodes that tell them apart, rather than telling them apart with
records' regexes alone.

qa_triage remember writes tree-stats.yaml beside the memory, from the answered runs
as they were triaged: for each path of the tree, how many of their jobs went
through it (took it or a path below it), how many ended at it, how many of those
conclusively, and the day of the last run one did; how many issues people placed
the jobs that ended there in, and how many of its signatures (memory.signature_of:
the path and what told the job apart there) people placed in more than one issue.
Those are failures the tree cannot tell apart, even with its facts: only records'
checks of the logs do, if any can.

A leaf is broad if BROAD_RECORDS or more records hang at it with the same facts (records
whose `facts` differ, as asserts' records differ by expression and function, are told
apart by the tree already), or BROAD_MIXED or more of its signatures were placed in
more than one issue. (Records that hang above it can
place its jobs too, and leaf.txt lists them; but a leaf below a broad one, which the
tree split from it, is not broad for them.) A lesson about a job that ends at a broad leaf is given
leaf.txt: the leaf's numbers, its records, and the jobs people placed there, by
issue, from the memory, whose logs the analyst may read.
"""

import os
from collections import defaultdict

import yaml

from .db import label, under
from .memory import run_date

# What makes a leaf broad (see the docstring).
BROAD_RECORDS, BROAD_MIXED = 4, 2
# The most jobs leaf.txt lists for an issue, of the most runs.
SIGHTINGS = 6
# {path: its numbers}, from tree-stats.yaml, as load reads it.
STATS = {}


def tree_stats(triaged, found):
    """{path: {through, ended, conclusive, last, issues, mixed}} of the runs triaged,
    as score.runs gives them, and found, what people placed each signature of each
    run in, as memory.build gives it."""
    stats = defaultdict(lambda: {'through': 0, 'ended': 0, 'conclusive': 0, 'last': '',
                                 'issues': 0, 'mixed': 0})
    for run, _, results in triaged:
        day = run_date(run)
        day = day.isoformat() if day else ''
        for r in results:
            tree = r.get('tree') or {}
            path = tree.get('path') or ''
            parts = path.split('/') if path else []
            for i in range(len(parts) + 1):
                s = stats['/'.join(parts[:i])]
                s['through'] += 1
                s['last'] = max(s['last'], day)
            stats[path]['ended'] += 1
            stats[path]['conclusive'] += bool(tree.get('conclusive'))
    # The issues of each signature, over all the runs.
    placed = defaultdict(set)
    for signatures in found.values():
        for signature, answers in signatures.items():
            placed[signature].update(str(i) for i in answers)
    issues = defaultdict(set)
    for signature, answers in placed.items():
        path = signature.split(' | ')[0]
        if path == '-' or path not in stats:
            continue
        issues[path] |= answers
        stats[path]['mixed'] += len(answers) > 1
    for path, answers in issues.items():
        stats[path]['issues'] = len(answers)
    return {path: dict(s) for path, s in sorted(stats.items())}


def write(path, stats):
    with open(path, 'w') as f:
        f.write('# For each path of the tree: the jobs of the answered runs that went through\n'
                '# it, ended at it, and conclusively; the last run one did; the issues people\n'
                '# placed those ending there in, and its signatures placed in more than one\n'
                '# (mixed). From qa_triage remember: breadth.STATS.\n')
        yaml.safe_dump(stats, f, sort_keys=True, width=1000)


def load(path):
    """Read tree-stats.yaml at path into STATS, if there is one."""
    if path and os.path.exists(path):
        with open(path) as f:
            STATS.update(yaml.safe_load(f) or {})


def records_at(where, problems):
    """The records that can place a job that ends at where: those that hang at it or
    above it."""
    return [p for p in problems if any(under(where, top) for top in p.trees)]


def hanging(where, problems):
    """The records that hang at where itself."""
    return [p for p in problems if where in p.trees]


def alike(records):
    """The most records that share one set of `facts`: those the tree's facts cannot
    tell apart."""
    groups = defaultdict(int)
    for p in records:
        facts = getattr(p, 'facts', None) or {}
        groups[tuple(sorted((name, getattr(regex, 'pattern', str(regex)))
                            for name, regex in facts.items()))] += 1
    return max(groups.values(), default=0)


def broad(where, problems):
    """(the records that hang at where, its numbers) if where is a broad leaf; None if
    it is not, or no path."""
    if not where:
        return None
    records = hanging(where, problems)
    numbers = STATS.get(where) or {}
    if alike(records) >= BROAD_RECORDS or numbers.get('mixed', 0) >= BROAD_MIXED:
        return records, numbers
    return None


def ends_broad(examples, problems):
    """True if a job of examples, [(run, its results.json entry)] as a lesson has them,
    ends at a broad leaf: the lesson asks the analyst to split it."""
    return any(broad((entry.get('tree') or {}).get('path'), problems) for _, entry in examples)


def describe(where, problems):
    """A phrase for how broad the leaf where is, for a person, or '' if it is not."""
    found = broad(where, problems)
    if not found:
        return ''
    records, numbers = found
    parts = [f'{len(records)} records are attached there']
    if numbers.get('issues'):
        parts.append(f'people placed them in {numbers["issues"]} issues')
    return f'the tree ends at {where}, a broad leaf: ' + ', and '.join(parts)


def sightings(memory_dir, where):
    """{issue: [(run, [jobs], what told them apart)]} of what people placed the jobs
    that ended at where in, from the memory in memory_dir, newest run first; and
    {issue: title}. A run remembered before the memory kept jobs gives [] for them."""
    found, titles = defaultdict(list), {}
    if not memory_dir or not os.path.isdir(memory_dir):
        return found, titles
    for name in sorted(os.listdir(memory_dir), reverse=True):
        if not name.endswith('.yaml'):
            continue
        with open(os.path.join(memory_dir, name)) as f:
            data = yaml.safe_load(f) or {}
        run, jobs = data.get('run'), data.get('jobs') or {}
        titles.update({str(k): str(v) for k, v in (data.get('titles') or {}).items()})
        for signature, answers in (data.get('signatures') or {}).items():
            path, _, keys = signature.partition(' | ')
            if path != where:
                continue
            for issue in answers:
                ids = [str(j) for j in (jobs.get(signature) or {}).get(issue) or []]
                found[str(issue)].append((run, ids, keys))
    return found, titles


def leaf_text(where, problems, memory_dir, precision=None):
    """(leaf.txt for a lesson about a job that ends at the broad leaf where, the
    jobs, as run/job, whose logs the analyst may read)."""
    records, numbers = records_at(where, problems), STATS.get(where) or {}
    seen, titles = sightings(memory_dir, where)
    lines = [f'The leaf {where}: where the tree ended for this job, conclusively or not.']
    if numbers:
        lines.append(f'Of the answered runs triaged last, {numbers.get("ended", 0)} jobs ended '
                     f'here ({numbers.get("conclusive", 0)} conclusively), and people placed '
                     f'them in {numbers.get("issues", 0)} issues; {numbers.get("mixed", 0)} of '
                     'its signatures (what told the jobs apart here) they placed in more than '
                     'one issue: the tree cannot tell those apart.')
    lines += ['', f'{len(records)} records can place a job that ends here, each with its own '
                  'regexes:']
    for p in records:
        right = (precision or {}).get(str(p.id)) or {}
        lines.append(f'- {label(p.id)} ({p.id}): {p.title}')
        lines.append(f'    tree: {", ".join(p.trees)}' +
                     (f'; facts: {", ".join(f"{k} /{v.pattern}/" for k, v in p.facts.items())}'
                      if p.facts else ''))
        for kind, checks in (('confirm', p.confirm), ('exclude', p.exclude)):
            for c in checks:
                lines.append(f'    {kind}: {c.file}: /{c.pattern.pattern}/')
        if p.examples:
            lines.append(f'    examples: {", ".join(p.examples[:4])}')
        if right.get('placed'):
            lines.append(f'    placed rightly {right.get("right", 0)} of the '
                         f'{right["placed"]} times people answered')
    jobs = []
    lines += ['', 'What people placed the jobs that ended here in, by issue, newest run first '
                  '(from the RADOS wiki, the tracker and settled jobs; after "|", what told the '
                  'jobs apart here, the same for jobs the tree cannot tell apart):']
    for issue, runs in sorted(seen.items(), key=lambda kv: -len(kv[1])):
        mine = next((p for p in records if p.id == issue or issue in map(str, p.also)), None)
        lines.append(f'- {issue}: {titles.get(issue) or "(no title kept)"}' +
                     (f' [record {mine.id}]' if mine else ' [no record here]'))
        for run, ids, keys in runs[:SIGHTINGS]:
            named = [f'{run}/{j}' for j in ids]
            jobs += named
            lines.append(f'    {", ".join(named) if named else run + " (its jobs not kept)"}'
                         f'  | {keys[:200]}')
        if len(runs) > SIGHTINGS:
            lines.append(f'    and {len(runs) - SIGHTINGS} runs more')
    return '\n'.join(lines) + '\n', jobs
