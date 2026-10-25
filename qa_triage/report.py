"""Write a run's triage: a report, results.json and draft tracker comments.

Nothing is posted anywhere: the drafts are for a human to check and post.
"""

import json
import os
from collections import defaultdict

import yaml

from .fingerprint import to_regex
from .graph import ESCALATED, VERDICTS
from .sources import PULPITO, QA_PROXY

REASON_LIMIT = 200
DRAFT_NOTE = ('<!-- Draft from qa_triage: check each line against the report '
              'before posting. Nothing has been posted. -->\n')


def _ids(results):
    return '[' + ', '.join(f"'{r.job.id}'" for r in results) + ']'


def _by_problem(results):
    groups = defaultdict(list)
    for r in results:
        groups[r.problem.id].append(r)
    return groups


def qa_comment(run, results):
    """Paste-ready text for the batch's QA tracker, in the RADOS wiki's format."""
    known = [r for r in results if r.verdict == 'duplicate']
    probable = [r for r in results if r.verdict == 'probable-duplicate']
    other = [r for r in results if r.escalated]
    out = [DRAFT_NOTE, f'{PULPITO}/{run}/', '']

    def problems(title, group):
        if not group:
            return
        out.append(title)
        for n, rs in enumerate(_by_problem(group).values(), 1):
            p = rs[0].problem
            out.append(f'{n}. {_ids(rs)} - {p.tracker} - {p.title}')
        out.append('')

    problems('Failures, unrelated:', known)
    problems('Probably unrelated (matched by a judge; check its quoted evidence):', probable)
    if other:
        out.append('Needs investigation:')
        groups = defaultdict(list)
        for r in other:
            groups[r.group or r.job.id].append(r)
        for n, rs in enumerate(groups.values(), 1):
            r = rs[0]
            why = ''
            if r.verdict == 'seen-after-fix':
                why = f'looks like {r.problem.tracker}, but {r.notes[-1]}'
            elif r.verdict == 'ambiguous':
                why = '; '.join(r.notes)
            reason = r.job.reason or r.job.status
            if len(reason) > REASON_LIMIT:
                reason = reason[:REASON_LIMIT] + '...'
            out.append(f'{n}. {_ids(rs)} - {reason}' +
                       (f' ({why})' if why else ''))
        out.append('')
    return '\n'.join(out)


def sighting(run, results):
    """A comment for a known problem's tracker, listing the new occurrences."""
    return DRAFT_NOTE + ''.join(f'/a/{run}/{r.job.id}\n' for r in results)


def _job_section(run, r):
    out = [f'## {r.job.id}: {r.verdict}', '',
           f'- Description: `{r.job.description}`',
           f'- Failure: {r.job.reason or "(none given)"}',
           f'- Archive: {QA_PROXY}/{run}/{r.job.id}/',
           f'- Verdict: **{r.verdict}**, {VERDICTS[r.verdict]}' +
           (f': {r.problem.tracker} ({r.problem.title})' if r.problem else ''),
           f'- Path: {" -> ".join(r.path)}']
    out += [f'- Note: {n}' for n in r.notes]
    if r.checks:
        out += ['', '| Problem | Check | Found |', '|---|---|---|']
        for pid, kind, check, hits in r.checks:
            found = '<br>'.join(f'`{h.file}:{h.line}` {h.text[:160]}'.replace('|', '\\|')
                                for h in hits) or 'no'
            pattern = str(check).replace('|', '\\|')
            out.append(f'| {pid} | {kind} `{pattern}` | {found} |')
    if r.agent:
        a = r.agent
        costs = a.get('costs') or [(a.get('judge'), a.get('cost'))]
        out += ['', f'Judge: {a.get("verdict")} {a.get("problem") or ""} (' +
                ', '.join(f'{name} cost {cost}' for name, cost in costs) + ')', '',
                f'> {a.get("summary", "")}']
        out += [f'- `{q.get("file")}`: {q.get("text", "")[:300]}'
                for q in a.get('evidence') or []]
        for c in a.get('suggested_checks') or []:
            out.append(f'- Suggested check: `{c.get("file")}`: `{c.get("pattern")}`')
        if r.workdir:
            out.append(f'- Evidence given to the judge: `{r.workdir}`')
    return '\n'.join(out) + '\n'


class _Dumper(yaml.SafeDumper):
    pass


_Dumper.add_representer(str, lambda dumper, text: dumper.represent_scalar(
    'tag:yaml.org,2002:str', text, style='|' if '\n' in text else None))


def draft_record(run, group):
    """A starting point for a new problem record for a group of jobs."""
    r = group[0]
    checks = (r.agent or {}).get('suggested_checks') or []
    record = {
        'id': 'TODO tracker number',
        'tracker': 'https://tracker.ceph.com/issues/TODO',
        'title': 'TODO the tracker\'s subject',
        'kind': 'TODO product, test or infra',
        'match': {'reason': to_regex(r.job.reason)} if r.job.reason else {},
        'confirm': [{'file': c.get('file'), 'pattern': c.get('pattern')} for c in checks]
                   or [{'file': 'teuthology.log', 'pattern': 'TODO a line that shows the cause'}],
        'notes': ((r.agent or {}).get('summary') or 'TODO the cause') + '\n',
        'examples': [f'{run}/{x.job.id}' for x in group],
    }
    return ('# Draft from qa_triage. Fill in the TODOs, check that the confirm\n'
            '# checks show the cause rather than the symptom, then move it to problems/\n'
            '# and run "qa_triage verify <id>".\n' +
            yaml.dump(record, Dumper=_Dumper, sort_keys=False, width=100,
                      allow_unicode=True))


def judge_costs(results):
    """{judge: (total cost, calls)}, counting each judged group once."""
    spent = defaultdict(lambda: (0.0, 0))
    for r in results:
        if not r.agent or (r.group and r.group != r.job.id):
            continue
        for name, cost in r.agent.get('costs') or [(r.agent.get('judge'),
                                                     r.agent.get('cost'))]:
            total, calls = spent[name]
            spent[name] = (total + (cost or 0), calls + 1)
    return dict(spent)


def write(out_dir, run, results, skipped=(), header=()):
    os.makedirs(os.path.join(out_dir, 'drafts'), exist_ok=True)
    counts = defaultdict(int)
    for r in results:
        counts[r.verdict] += 1
    summary = ', '.join(f'{counts[v]} {v}' for v in VERDICTS if counts[v])
    report = [f'# Triage of {run}', '', f'{PULPITO}/{run}/', '', *header,
              f'{len(results)} failed or dead jobs: {summary}.', '',
              f'To question a result: `qa_triage doubt {run}/<job> --why "..."`', '']
    spent = judge_costs(results)
    if spent:
        report += ['Judge costs, in each judge\'s own unit: ' +
                   ', '.join(f'{name} {cost:.4f} ({calls} calls)'
                             for name, (cost, calls) in spent.items()), '']
    if skipped:
        report += [f'Not triaged: {", ".join(skipped)}', '']
    order = list(VERDICTS)
    for r in sorted(results, key=lambda r: (order.index(r.verdict), r.job.id)):
        report.append(_job_section(run, r))
    with open(os.path.join(out_dir, 'report.md'), 'w') as f:
        f.write('\n'.join(report))

    with open(os.path.join(out_dir, 'drafts', 'qa-tracker-comment.md'), 'w') as f:
        f.write(qa_comment(run, results))
    known = [r for r in results if r.problem and r.verdict not in ESCALATED]
    for pid, rs in _by_problem(known).items():
        with open(os.path.join(out_dir, 'drafts', f'sighting-{pid}.md'), 'w') as f:
            f.write(sighting(run, rs))

    groups = defaultdict(list)
    for r in results:
        if r.verdict == 'new':
            groups[r.group or r.job.id].append(r)
    if groups:
        os.makedirs(os.path.join(out_dir, 'drafts', 'records'), exist_ok=True)
    for first, group in groups.items():
        with open(os.path.join(out_dir, 'drafts', 'records', f'{first}.yaml'), 'w') as f:
            f.write(draft_record(run, group))

    with open(os.path.join(out_dir, 'results.json'), 'w') as f:
        json.dump([{'job': r.job.id, 'status': r.job.status, 'description': r.job.description,
                    'reason': r.job.reason, 'verdict': r.verdict,
                    'problem': r.problem.id if r.problem else None, 'path': r.path,
                    'notes': r.notes, 'judge': r.agent} for r in results], f, indent=1)
    return summary
