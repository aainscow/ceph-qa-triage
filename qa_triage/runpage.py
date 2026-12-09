"""A web page of a run's triage, from its results.json: the run's failed and dead jobs
in groups that failed the same way, sorted into what a person should look at first,
with what the tree found for each and the log lines it rests on.

The sections, in order:

- caused: a PR the run tests caused it, as an analysis found (blamed);
- suspected: a PR the run tests changes a file the job ran (suspects);
- regression: no record has it, and main passed the same test;
- changed: no record has it, and main failed the same test another way;
- known: a record has it (duplicate, probable-duplicate);
- after-fix: a record has it, though its fix is in the build (seen-after-fix);
- on-main: no record has it, and main failed the same test the same way, so the
  PRs under test did not cause it.

A group goes in the first section any of its jobs belongs to. A person's mark
(marks.py) comes first: a regression goes in caused, a known problem in known, and a
new problem in confirmed-new."""

import re
from collections import defaultdict
from urllib.parse import quote

from .baseline import WHEN
from . import marks as marking
from .index import _e, _page
from .memory import signature_of
from .sources import PULPITO, QA_PROXY

SECTIONS = [
    ('caused', 'Caused by a PR under test', '#82071e',
     'A person or an analysis found that a PR the run tests caused these.'),
    ('suspected', 'Maybe caused by a PR under test', '#cf222e',
     'A PR the run tests changes a file these jobs ran.'),
    ('regression', 'New, main passed the same test', '#e16f24',
     'No record has these, and main passed the same tests: look at these first.'),
    ('changed', 'New, main failed it another way', '#bf8700',
     'No record has these; main failed the same tests, but differently.'),
    ('untested', 'New, main did not run the test', '#57606a',
     'No record has these, and main\'s runs near this one did not run the same tests.'),
    ('confirmed-new', 'New problem, a person confirmed', '#0550ae',
     'A person found these to be a new problem, which no PR under test caused.'),
    ('known', 'Known problems', '#1a7f37',
     'A record of a known problem matched these.'),
    ('after-fix', 'Known, seen after the fix', '#8250df',
     'A known problem whose fix is already in the build.'),
    ('on-main', 'New, main fails the same way', '#8c959f',
     'Main fails these the same way: not the PRs\', though no record has them yet.'),
]
TITLES = {key: title for key, title, _, _ in SECTIONS}
VERDICTS = {'duplicate': 'known', 'probable-duplicate': 'known (judge)',
            'seen-after-fix': 'after fix', 'ambiguous': 'ambiguous', 'new': 'new'}


def section_of(entry):
    """The section a job of results.json goes in: see SECTIONS."""
    what = (entry.get('mark') or {}).get('what')
    if what:
        return {'regression': 'caused', 'known': 'known'}.get(what, 'confirmed-new')
    if entry.get('blamed'):
        return 'caused'
    if entry.get('suspects'):
        return 'suspected'
    verdict = entry.get('verdict')
    if verdict in ('duplicate', 'probable-duplicate'):
        return 'known'
    if verdict == 'seen-after-fix':
        return 'after-fix'
    baseline = entry.get('baseline') or []
    if any(same for _, _, same in baseline):
        return 'on-main'
    if baseline:
        return 'changed'
    # A quick look knows whether main ran the test at all.
    return 'untested' if entry.get('quick') and not entry.get('main_passed') else 'regression'


def group_section(entries):
    """The section of a group of jobs that failed the same way: a PR's, if one caused
    or may have caused any of them; a known problem's, if a record has them; else
    on-main if main failed any of their tests the same way, as then the PRs under test
    did not cause it; else changed if main failed any another way; else regression."""
    sections = {section_of(e) for e in entries}
    for section in ('caused', 'suspected', 'confirmed-new', 'known', 'after-fix', 'on-main',
                    'changed', 'untested'):
        if section in sections:
            return section
    return 'regression'


def groups(results):
    """[(section, [entries])]: the jobs of results, in groups that failed the same way
    (a known problem's jobs together), in SECTIONS' order, the biggest group first."""
    found = defaultdict(list)
    for entry in results:
        key = (f'problem {entry["problem"]}' if entry.get('problem') and
               entry.get('verdict') in ('duplicate', 'probable-duplicate', 'seen-after-fix')
               else signature_of(entry))
        found[key].append(entry)
    order = {key: n for n, (key, *_) in enumerate(SECTIONS)}
    placed = [(group_section(entries), entries) for entries in found.values()]
    return sorted(placed, key=lambda g: (order[g[0]], -len(g[1]), g[1][0]['job']))


def summary(results):
    """{section: number of jobs}."""
    counts = defaultdict(int)
    for section, entries in groups(results):
        counts[section] += len(entries)
    return dict(counts)


def _job_link(entry):
    return f'{PULPITO}/{entry["run"]}/{entry["job"]}/'


def _file_link(entry, name):
    return f'{QA_PROXY}/{entry["run"]}/{entry["job"]}/{name}'


def _steps(entry):
    tree = entry.get('tree') or {}
    items = []
    for step in tree.get('steps') or []:
        lines = ''.join(
            f'<div class="ev"><a href="{_e(_file_link(entry, name))}">{_e(name)}:{line}</a> '
            f'<code>{_e(str(text)[:400])}</code></div>'
            for name, line, text in (step.get('evidence') or [])[:4])
        items.append(f'<li><b>{_e(step.get("answer", ""))}</b>: {_e(step.get("says", ""))}'
                     f'{lines}</li>')
    return f'<ol class="steps">{"".join(items)}</ol>' if items else ''


def _headline(entries):
    """What the group's jobs failed with: the tree's last finding, or the reason."""
    tree = entries[0].get('tree') or {}
    steps = [s for s in tree.get('steps') or [] if s.get('says')]
    said = steps[-1]['says'] if steps else ''
    if said and 'none of the failures' not in said:
        return said
    reason = entries[0].get('reason') or f'{entries[0].get("status")} with no reason'
    # A failed command's reason ends with the whole command line: keep what failed.
    return reason.split(": '", 1)[0] if len(reason) > 200 else reason


def _prs(pairs):
    return ', '.join(f'<a href="https://github.com/ceph/ceph/pull/{_e(p[0])}">#{_e(p[0])}</a>'
                     for p in pairs if p)


def _svg(body, colour='currentColor', size=14):
    return (f'<svg width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" '
            f'stroke="{colour}" stroke-width="2" stroke-linecap="round" '
            f'stroke-linejoin="round" aria-hidden="true">{body}</svg>')


# The icons of what a person found a group to be, and of their links' kinds.
MARK_ICONS = {
    'known': _svg('<circle cx="12" cy="12" r="9"/><path d="M8 12l3 3 5-6"/>', size=16),
    'new': _svg('<path d="M12 3l2.5 6 6.5.5-5 4.3 1.6 6.2L12 16.6 6.4 20l1.6-6.2-5-4.3 '
                '6.5-.5z"/>', size=16),
    'regression': _svg('<path d="M3 6l7 7 4-4 7 7"/><path d="M21 10v6h-6"/>', size=16),
}
LINK_ICONS = {
    'tracker': _svg('<rect x="4" y="3" width="16" height="18" rx="2"/>'
                    '<path d="M8 8h8M8 12h8M8 16h5"/>'),
    'pr': _svg('<circle cx="6" cy="6" r="2"/><circle cx="6" cy="18" r="2"/>'
               '<circle cx="18" cy="18" r="2"/><path d="M6 8v8M18 16V9a3 3 0 0 0-3-3h-4"/>'
               '<path d="M13 4l-2 2 2 2"/>'),
    'mail': _svg('<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 7l9 6 9-6"/>'),
    'other': _svg('<path d="M10 14a4 4 0 0 0 6 0l3-3a4 4 0 0 0-6-6l-1 1"/>'
                  '<path d="M14 10a4 4 0 0 0-6 0l-3 3a4 4 0 0 0 6 6l1-1"/>'),
}


def _links(links):
    return ''.join(f'<a class="chip {_e(link["kind"])}" href="{_e(link["url"])}" '
                   f'title="{_e(link["url"])}">{LINK_ICONS.get(link["kind"], "")}'
                   f'{_e(marking.short(link))}</a>' for link in links)


def _mark(mark):
    """What a person found a group to be, with their links."""
    what = mark.get('what')
    who = ' &middot; '.join(_e(x) for x in (mark.get('by'), mark.get('when')) if x)
    note = f'<div class="mnote">{_e(mark["note"])}</div>' if mark.get('note') else ''
    return (f'<div class="mark {_e(what)}">{MARK_ICONS.get(what, "")}'
            f'<b>{_e(marking.WHAT.get(what, what))}</b>{_links(mark.get("links") or [])}'
            f'<span class="who">{who}</span>{note}</div>')


def _mark_button(entries, marked):
    run = entries[0]['run']
    jobs = ','.join(str(e['job']) for e in entries)
    return (f'<a class="markbtn{" again" if marked else ""}" '
            f'href="/mark?run={quote(run)}&amp;jobs={quote(jobs)}">'
            f'{_svg("<path d=\"M4 20h4L19 9l-4-4L4 16z\"/>")}'
            f'{"Change" if marked else "Triage"}</a>')


def _group(n, section, entries, problems, editable=False):
    first = entries[0]
    mark = next((e['mark'] for e in entries if e.get('mark')), None)
    verdict = first.get('verdict') or ''
    record = ''
    if first.get('problem'):
        found = problems.get(str(first['problem']))
        label = found.label if found else str(first['problem'])
        link = found.tracker if found else ''
        title = f': {_e(found.title)}' if found else ''
        record = (f'<div class="record">{"Record" if verdict != "new" else "Near"} '
                  f'<a href="{_e(link)}">{_e(label)}</a>{title}</div>')
    path = (first.get('tree') or {}).get('path') or ''
    jobs = ''.join(
        f'<tr><td class="nowrap"><a href="{_e(_job_link(e))}">{_e(e["job"])}</a></td>'
        f'<td>{_e(e.get("status", ""))}</td><td class="desc">{_e(e.get("description", ""))}'
        f'</td></tr>' for e in entries)
    notes = ''.join(f'<li>{_e(note)}</li>' for e in entries[:1]
                    for note in e.get('notes') or [])
    prs = ''
    blamed = [p for e in entries for p in e.get('blamed') or []]
    suspects = [p for e in entries for p in e.get('suspects') or []]
    if blamed:
        prs = f'<div class="prs">Caused by {_prs(blamed)}</div>'
    elif suspects:
        prs = f'<div class="prs">Changes a file the jobs ran: {_prs(suspects)}</div>'
    button = (_mark_button(entries, bool(mark))
              if editable and (mark or section not in ('known', 'after-fix')) else '')
    anchors = ''.join(f'<span id="job-{_e(e["job"])}"></span>' for e in entries)
    headline = _headline(entries)
    # Folded, a group is a line: what failed, in a few words, and its keywords.
    words = [_kind(first), *sorted({_area(e) for e in entries})[:2]]
    if first.get('problem') and verdict != 'new':
        words.append(str(first['problem']))
    keys = ''.join(f'<span class="kw">{_e(w)}</span>' for w in words if w)
    marked = (f'<span class="mk {_e(mark["what"])}" title="{_e(marking.WHAT[mark["what"]])}">'
              f'{MARK_ICONS[mark["what"]]}</span>' if mark else '')
    steps = _steps(first)
    return (f'<details class="group" id="g{n}">{anchors}<summary class="ghead">'
            f'<span class="badge {_e(section)}">{_e(VERDICTS.get(verdict, verdict))}</span>'
            f'<b class="njobs">{len(entries)}</b>{marked}'
            f'<span class="gline" title="{_e(headline)}">{_e(headline[:160])}</span>'
            f'{keys}{button}</summary><div class="gbody">'
            f'<div class="headline">{_e(headline)}</div>'
            + (f'<div class="muted"><code>{_e(path)}</code></div>' if path else '') +
            f'{_mark(mark) if mark else ""}{record}{prs}'
            + (f'<ul class="notes">{notes}</ul>' if notes else '') +
            (f'<details><summary>How the tree decided, with the log lines</summary>'
             f'{steps}</details>' if steps else '') +
            f'<details><summary>The jobs ({len(entries)})</summary><table>{jobs}</table>'
            f'</details></div></details>')


STYLE = """
.group{border:1px solid var(--line);border-radius:8px;margin:6px 0}
.group[open]{box-shadow:0 1px 6px rgba(0,0,0,.08)}.gbody{padding:4px 16px 12px 34px}
.ghead{cursor:pointer;padding:7px 12px;list-style:none}.ghead::-webkit-details-marker{display:none}
.ghead:before{content:'\\25b8';color:var(--muted);transition:transform .15s}.group[open]>.ghead:before{transform:rotate(90deg)}
.ghead:hover{background:var(--bg)}.njobs{min-width:22px;text-align:right}
.gline{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.kw{font-size:11px;padding:0 7px;border-radius:9px;background:var(--bg);border:1px solid var(--line);color:var(--muted);white-space:nowrap}
.mk{display:inline-flex}.mk.known{color:#1a7f37}.mk.new{color:#0550ae}.mk.regression{color:#82071e}
.headline{margin:6px 0;font-size:15px}
details.sec{margin:10px 0}details.sec>summary{list-style:none;cursor:pointer}
details.sec>summary::-webkit-details-marker{display:none}
details.sec>summary h2{display:inline-flex;align-items:center;gap:8px;margin:12px 0 0;border:none}
details.sec>summary h2:before{content:'\\25b8';transition:transform .15s}details.sec[open]>summary h2:before{transform:rotate(90deg)}
details.sec>summary p{margin:2px 0 4px 26px}details.sec>summary{border-bottom:1px solid var(--line)}
.foldbar{text-align:right;margin:16px 0 -4px}.foldbar button{border:1px solid var(--line);background:var(--bg);border-radius:6px;
  padding:3px 10px;cursor:pointer;font-size:12px;margin-left:6px}
.badge{display:inline-block;color:#fff;border-radius:10px;padding:0 8px;font-size:12px}
.record,.prs{margin:4px 0}.notes{margin:4px 0;color:var(--muted);font-size:13px}
.steps li{margin:6px 0}.ev{font-size:12px;margin-left:8px}.ev code{white-space:pre-wrap}
td.desc{font-size:12px;color:var(--muted)}
.ghead{display:flex;align-items:center;gap:8px}
.markbtn{margin-left:4px;flex:none;display:inline-flex;align-items:center;gap:5px;padding:3px 12px;border-radius:14px;
  background:#0550ae;color:#fff;font-size:13px;font-weight:600}.markbtn:hover{text-decoration:none;filter:brightness(1.15)}
.markbtn.again{background:#fff;color:#0550ae;border:1px solid #0550ae}
.mark{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:8px 0;padding:6px 10px;border-radius:6px;
  border-left:4px solid;background:#f6f8fa}
.mark.known{border-color:#1a7f37;color:#1a7f37}.mark.new{border-color:#0550ae;color:#0550ae}
.mark.regression{border-color:#82071e;color:#82071e}.mark b{color:inherit}
.mark .who{margin-left:auto;color:var(--muted);font-size:12px}.mnote{flex-basis:100%;color:var(--fg);font-size:13px}
.chip{display:inline-flex;align-items:center;gap:4px;padding:1px 9px;border-radius:12px;font-size:12px;
  border:1px solid var(--line);background:#fff;color:var(--fg)}.chip:hover{border-color:var(--link);text-decoration:none}
.quick{background:#ddf4ff;border:1px solid #54aeff;border-radius:8px;padding:8px 14px;margin:8px 0}
.status{border:1px solid var(--line);border-radius:8px;padding:12px 24px;margin:8px 0}.status h3{margin:0 0 8px}
.sbar{display:flex;height:14px;border-radius:7px;overflow:hidden;margin-bottom:8px}
.status .legend span{margin-right:16px}
.overview{display:flex;gap:32px;align-items:center;flex-wrap:wrap;border:1px solid var(--line);
  border-radius:8px;padding:16px 24px;margin:8px 0 16px}
.donut{display:flex;gap:20px;align-items:center}.legend-col{display:flex;flex-direction:column;gap:4px}
.leg{color:var(--fg)}.findings{flex:1;min-width:280px}.findings h3{margin-top:0}
.findings ul{list-style:none;padding:0;margin:0}.findings li{margin:8px 0;font-size:15px}
.charts{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:16px;margin-bottom:8px}
.chart{border:1px solid var(--line);border-radius:8px;padding:12px 16px}.chart h3{margin:0 0 10px}
.brow{display:flex;align-items:center;gap:8px;margin:5px 0;font-size:13px}
.blabel{width:130px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--muted)}
.btrack{flex:1;display:flex;align-items:center;gap:6px}
.bfill{display:flex;height:16px;border-radius:3px;overflow:hidden;min-width:4px}
.grid{display:flex;flex-wrap:wrap;gap:4px}.cell{width:18px;height:18px;border-radius:3px;display:block}
.cell:hover{outline:2px solid var(--fg)}
"""


def analysis(results):
    """The few findings of the run's failures, for its page: [(colour, text)]."""
    counts = summary(results)
    colour = {key: c for key, _, c, _ in SECTIONS}
    found = []
    mine = counts.get('caused', 0) + counts.get('suspected', 0) + counts.get('regression', 0)
    if mine:
        found.append((colour['regression'],
                      f'{mine} may come from the PRs under test: look at them first'))
    else:
        found.append((colour['known'], 'None looks like the PRs\' under test'))
    if counts.get('confirmed-new'):
        found.append((colour['confirmed-new'], f'{counts["confirmed-new"]} are new problems, '
                                               'a person confirmed'))
    marked = sum(1 for e in results if e.get('mark'))
    if marked:
        found.append(('#0550ae', f'{marked} of {len(results)} triaged by a person'))
    if counts.get('changed'):
        found.append((colour['changed'], f'{counts["changed"]} fail differently than on '
                                         'main'))
    if counts.get('untested'):
        found.append((colour['untested'], f'{counts["untested"]} ran tests main did not run'))
    known = counts.get('known', 0) + counts.get('after-fix', 0)
    if known:
        found.append((colour['known'], f'{known} are known problems' +
                      (f', {counts["after-fix"]} seen after their fix'
                       if counts.get('after-fix') else '')))
    if counts.get('on-main'):
        found.append((colour['on-main'], f'{counts["on-main"]} fail on main the same way'))
    return found


def _area(entry):
    """The part of the suite a job ran, such as fs/thrash: its description's first two
    parts."""
    parts = [p for p in (entry.get('description') or '').split('/')[:2] if '{' not in p]
    return '/'.join(parts) or '?'


# What a failure reason says the job failed with, where the tree did not look (a quick
# look): the first that finds it.
REASON_KINDS = [
    ('workunit', re.compile(r'\(workunit test ')),
    ('test', re.compile(r'^Test failure|unittest|Tests? failed|gtest', re.I)),
    ('crash', re.compile(r'assert|Segmentation fault|core dump|SIGSEGV|SIGABRT|crash', re.I)),
    ('valgrind', re.compile(r'valgrind', re.I)),
    ('cluster-log', re.compile(r'in cluster log')),
    ('timeout', re.compile(r'timeout|timed out|hit max job', re.I)),
    ('infra', re.compile(r'shaman|package|Failed to fetch|reimage|SSH|lock|machine|'
                         r'connection', re.I)),
    ('command', re.compile(r'^Command failed')),
]


def _kind(entry):
    """What the job failed with: the tree's first answer, as crash or workunit; or, if
    the tree did not look, what its failure reason says (REASON_KINDS)."""
    path = (entry.get('tree') or {}).get('path')
    if path:
        return path.split('/')[0]
    reason = entry.get('reason') or ''
    return next((kind for kind, regex in REASON_KINDS if regex.search(reason)),
                'other' if reason else 'no reason')


def _donut(counts, total):
    r, width = 70, 26
    around = 2 * 3.14159265 * r
    rings, offset = [], 0.0
    for key, title, colour, _ in SECTIONS:
        n = counts.get(key, 0)
        if not n:
            continue
        length = around * n / total
        rings.append(f'<circle r="{r}" cx="90" cy="90" fill="none" stroke="{colour}" '
                     f'stroke-width="{width}" stroke-dasharray="{length:.2f} {around:.2f}" '
                     f'stroke-dashoffset="{-offset:.2f}" transform="rotate(-90 90 90)">'
                     f'<title>{_e(title)}: {n}</title></circle>')
        offset += length
    legend = ''.join(
        f'<a class="leg" href="#{key}"><span class="dot" style="background:{colour}"></span>'
        f'<b>{counts[key]}</b> {_e(title)}</a>'
        for key, title, colour, _ in SECTIONS if counts.get(key))
    return (f'<div class="donut"><svg width="180" height="180" viewBox="0 0 180 180">'
            f'{"".join(rings)}<text x="90" y="86" text-anchor="middle" font-size="30" '
            f'font-weight="600">{total}</text><text x="90" y="108" text-anchor="middle" '
            f'font-size="12" fill="#59636e">failed jobs</text></svg>'
            f'<div class="legend-col">{legend}</div></div>')


def _bars(title, rows):
    """A chart of stacked bars, rows: [(label, {section: jobs})], the biggest first."""
    top = max((sum(c.values()) for _, c in rows), default=1)
    colour = {key: c for key, _, c, _ in SECTIONS}
    names = {key: t for key, t, _, _ in SECTIONS}
    lines = ''.join(
        f'<div class="brow"><div class="blabel" title="{_e(label)}">{_e(label)}</div>'
        f'<div class="btrack"><div class="bfill" style="width:{100 * sum(c.values()) / top:.1f}%">'
        + ''.join(f'<span style="flex:{c[k]};background:{colour[k]}" '
                  f'title="{_e(names[k])}: {c[k]}"></span>' for k, *_ in SECTIONS if c.get(k))
        + f'</div><b>{sum(c.values())}</b></div></div>'
        for label, c in rows)
    return f'<div class="chart"><h3>{_e(title)}</h3>{lines}</div>'


def _grid(found):
    cells = []
    colour = {key: c for key, _, c, _ in SECTIONS}
    for n, (section, entries) in enumerate(found, 1):
        for e in entries:
            cells.append(f'<a class="cell" href="#g{n}" style="background:{colour[section]}" '
                         f'title="{_e(e["job"])}: {_e(_headline([e])[:160])}"></a>')
    return ('<div class="chart"><h3>Every job, by what it is</h3>'
            f'<div class="grid">{"".join(cells)}</div></div>')


def charts(results, found):
    by_kind, by_area = defaultdict(lambda: defaultdict(int)), defaultdict(lambda: defaultdict(int))
    for section, entries in found:
        for e in entries:
            by_kind[_kind(e)][section] += 1
            by_area[_area(e)][section] += 1

    def rows(table):
        return sorted(table.items(), key=lambda item: (-sum(item[1].values()), item[0]))[:12]
    return ('<div class="charts">' + _bars('By what failed', rows(by_kind)) +
            _bars('By the part of the suite', rows(by_area)) + _grid(found) + '</div>')


STATUS_COLOURS = {'pass': '#' + '1a7f37', 'fail': '#cf222e', 'dead': '#6e7781',
                  'running': '#0969da', 'queued': '#bf8700', 'waiting': '#bf8700'}


def _statuses(counts):
    """The bar of the run's jobs by status."""
    total = sum(counts.values()) or 1
    bar = ''.join(f'<span style="flex:{n};background:{STATUS_COLOURS.get(k, "#8c959f")}" '
                  f'title="{_e(k)} {n}"></span>' for k, n in counts.items())
    legend = ''.join(f'<span><span class="dot" style="background:'
                     f'{STATUS_COLOURS.get(k, "#8c959f")}"></span><b>{n}</b> {_e(k)} '
                     f'({100 * n / total:.0f}%)</span>' for k, n in counts.items())
    return (f'<div class="status"><h3>{sum(counts.values())} jobs</h3>'
            f'<div class="sbar">{bar}</div><div class="legend">{legend}</div></div>')


def render(results, problems=(), note='', statuses=None, run=None, editable=False):
    """The page of a run's triage, from the entries of its results.json; statuses,
    {status: how many jobs}, if known, for the bar of all its jobs. An entry a quick
    look made (quick.py) says so. If editable (served by serve.py), a group can be
    marked by a person (marks.py)."""
    problems = {p.id: p for p in problems}
    run = results[0]['run'] if results else run or ''
    looked = any(e.get('quick') for e in results)
    found = groups(results)
    counts = summary(results)
    findings = ''.join(f'<li><span class="dot" style="background:{colour}"></span>'
                       f'{_e(text)}</li>' for colour, text in analysis(results))
    body = [f'<p><a href="../index.html">&larr; Known problems</a> &middot; '
            f'<a href="{_e(PULPITO)}/{_e(run)}/">the run on pulpito</a></p>',
            (f'<div class="quick">Quick look, from pulpito: the failure reasons were compared '
             f'with main\'s and with the records, and no log was read.</div>'
             if looked else ''),
            _statuses(statuses) if statuses else '',
            (f'<div class="overview">{_donut(counts, len(results))}'
             f'<div class="findings"><h3>What it says</h3><ul>{findings}</ul></div></div>' +
             charts(results, found)) if results else
            '<div class="overview"><b>No job failed or died.</b></div>']
    n = 0
    for key, title, colour, says in SECTIONS:
        mine = [entries for section, entries in found if section == key]
        if not mine:
            continue
        body.append(f'<details class="sec" id="{key}"><summary><h2 class="kind" '
                    f'style="color:{colour}">{_e(title)} ({sum(map(len, mine))})</h2>'
                    f'<p class="muted">{_e(says)}</p></summary>')
        for entries in mine:
            n += 1
            body.append(_group(n, key, entries, problems, editable))
        body.append('</details>')
    if found:
        body.insert(next(i for i, b in enumerate(body) if b.startswith('<details class="sec"')),
                    '<div class="foldbar"><button type="button" data-fold="1">Expand all</button>'
                    '<button type="button" data-fold="0">Collapse all</button></div>')
    badges = ''.join(f'.badge.{key}{{background:{colour}}}' for key, _, colour, _ in SECTIONS)
    heading = (f'<h1><a href="../index.html#runs">Runs</a> / {_e(run.split("-")[0])}</h1>'
               f'<p>{_e(run)}</p>')
    page = _page(f'{run}: qa_triage', heading, ''.join(body), note, FOLD, root='../',
                 active='runs')
    return page.replace('</style>', STYLE + badges + '</style>', 1)


# Everything is folded at first: a link to a part of the page (a section, a group, a
# job) unfolds what holds it; the buttons unfold or fold every part.
FOLD = """
(function () {
  function open(id) {
    var el = id && document.getElementById(id);
    for (; el; el = el.parentElement) if (el.tagName === 'DETAILS') el.open = true;
  }
  function go() { open(decodeURIComponent(location.hash.slice(1))); }
  window.addEventListener('hashchange', go); go();
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-fold]');
    if (b) document.querySelectorAll('details.sec, details.group').forEach(function (d) {
      d.open = b.dataset.fold === '1'; });
    var a = e.target.closest('a[href^="#"]');
    if (a) open(a.getAttribute('href').slice(1));
  });
})();
"""


def page_name(run):
    """The file of a run's page, in runs/."""
    return f'{run.replace(":", "-")}.html'


def listing(triaged):
    """triaged, tuples whose first item is a run's name, the newest run first."""
    def when(run):
        found = WHEN.search(run)
        return found.group(1) if found else ''
    return sorted(triaged, key=lambda item: (when(item[0]), item[0]), reverse=True)

