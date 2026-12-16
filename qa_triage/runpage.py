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
  PRs under test did not cause it;
- elsewhere: no record has it, and runs of other testing branches, with none of the
  PRs under test, failed the same test the same way (peers), so they did not cause it;
- often: no record has it, and a facet of the job, such as osd_type/crimson, fails
  often in the runs compared with, whatever they test (often).

A group goes in the first section any of its jobs belongs to. A person's mark
(marks.py) comes first: a regression goes in caused, a known problem in known, and a
new problem in confirmed-new."""

import json
import re
import zlib
from collections import defaultdict
from urllib.parse import quote

from triage_core import places

from .baseline import WHEN
from . import marks as marking
from .index import UI_ICONS, _e, _page
from .memory import signature_of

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
    ('elsewhere', 'New, other testing branches fail the same way', '#8c959f',
     'Runs of other testing branches, with none of the PRs under test, fail these the '
     'same way: not the PRs\', though no record has them yet.'),
    ('often', 'New, a kind of job that fails often', '#8c959f',
     'Jobs of this kind (a facet, such as osd_type/crimson) fail often in the runs '
     'compared with, whatever they test.'),
]
TITLES = {key: title for key, title, _, _ in SECTIONS}
# The sections in a word or two, for the chips that show one of them.
SHORT = {'caused': 'Caused by a PR', 'suspected': 'Maybe a PR', 'regression': 'Main passed',
         'changed': 'Main failed otherwise', 'untested': 'Main did not run',
         'confirmed-new': 'Confirmed new', 'known': 'Known', 'after-fix': 'After the fix',
         'on-main': 'Fails on main', 'elsewhere': 'Fails elsewhere', 'often': 'Fails often'}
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
    if any(same for _, _, same in entry.get('peers') or []):
        return 'elsewhere'
    if entry.get('often'):
        return 'often'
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
                    'elsewhere', 'often', 'changed', 'untested'):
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
    return f'{places.pulpito()}/{entry["run"]}/{entry["job"]}/'


def _file_link(entry, name):
    return f'{places.archive()}/{entry["run"]}/{entry["job"]}/{name}'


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
    return ', '.join(f'<a href="{_e(places.pull_url(p[0]))}">#{_e(p[0])}</a>'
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
    jobs_of = (f' data-jobs="{_e(",".join(str(e["job"]) for e in entries))}"'
               if editable else '')
    return (f'<details class="group" id="g{n}"{jobs_of}>{anchors}<summary class="ghead">'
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
.foldbar{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap;margin:24px 0 6px;
  padding:10px 12px 10px 16px;border:1px solid var(--line);border-radius:14px;
  background:linear-gradient(90deg,#eef3f9,#fff 70%);box-shadow:0 1px 2px rgba(31,35,40,.05)}
.ftitle{display:flex;align-items:center;gap:10px;font-size:15px}.ftitle .muted{font-size:13px}
.ftitle svg{flex:none;width:32px;height:32px;padding:7px;border-radius:9px;color:#fff;
  background:linear-gradient(135deg,#2f81f7,#0550ae);box-shadow:0 3px 8px -3px rgba(9,105,218,.6)}
.seg{position:relative;display:inline-flex;padding:4px;border-radius:999px;background:#e6ebf1;
  box-shadow:inset 0 1px 2px rgba(31,35,40,.12)}
.seg .thumb{position:absolute;top:4px;bottom:4px;left:0;width:0;border-radius:999px;
  background:linear-gradient(135deg,#2f81f7,#0550ae);box-shadow:0 2px 6px -1px rgba(9,105,218,.55);
  transition:transform .3s cubic-bezier(.3,1.3,.5,1),width .3s cubic-bezier(.3,1.3,.5,1),opacity .2s;opacity:0}
.seg button{position:relative;z-index:1;display:inline-flex;align-items:center;gap:7px;padding:7px 16px;border:0;
  border-radius:999px;background:none;color:#424a53;font:600 13px/1.2 inherit;font-family:inherit;cursor:pointer;
  transition:color .25s}
.seg button:hover{color:#0550ae}.seg button.on,.seg button.on:hover{color:#fff}
.seg button svg{transition:transform .25s}.seg button:hover svg{transform:scale(1.15)}
.seg button:focus-visible{outline:none;box-shadow:0 0 0 2px #fff,0 0 0 4px #0969da}
.badge{display:inline-block;color:#fff;border-radius:10px;padding:0 8px;font-size:12px}
.record,.prs{margin:4px 0}.notes{margin:4px 0;color:var(--muted);font-size:13px}
.steps li{margin:6px 0}.ev{font-size:12px;margin-left:8px}.ev code{white-space:pre-wrap}
td.desc{font-size:12px;color:var(--muted)}
.ghead{display:flex;align-items:center;gap:8px}
.markbtn{margin-left:4px;flex:none;display:inline-flex;align-items:center;gap:5px;padding:4px 13px;border-radius:999px;
  background:linear-gradient(135deg,#2f81f7,#0550ae);color:#fff;font-size:13px;font-weight:600;
  box-shadow:0 1px 2px rgba(31,35,40,.15),0 3px 8px -2px rgba(9,105,218,.5);transition:transform .12s,box-shadow .12s,filter .12s}
.markbtn:hover{color:#fff;text-decoration:none;filter:brightness(1.08);transform:translateY(-1px);
  box-shadow:0 2px 4px rgba(31,35,40,.18),0 6px 14px -3px rgba(9,105,218,.55)}
.markbtn.again{background:#fff;color:#0550ae;box-shadow:inset 0 0 0 1px #0550ae}
.mknum{margin:0 -7px 0 3px;padding:1px 7px;border-radius:999px;font-size:11.5px;
  background:rgba(255,255,255,.22);color:inherit}
.markbtn.again .mknum{background:#ddf4ff}
.markbtn .mknum.answered{background:#fbefff;color:#6639ba}.markbtn .mknum.agreed{background:#dafbe1;color:#116329}
.markbtn.again:hover{background:#ddf4ff;color:#0550ae;box-shadow:inset 0 0 0 1px #0550ae,0 4px 10px -4px rgba(9,105,218,.5)}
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
.blabel{width:150px;flex:none;min-width:0}
.lchip{display:inline-flex;align-items:center;gap:5px;max-width:100%;padding:2px 9px 2px 7px;border-radius:999px;
  font-size:12px;font-weight:600;color:var(--c);background:color-mix(in srgb,var(--c) 10%,#fff);
  border:1px solid color-mix(in srgb,var(--c) 28%,#fff);transition:background-color .15s,transform .15s}
.lchip span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.lchip svg{flex:none}
.lchip i{flex:none;width:7px;height:7px;border-radius:50%;background:var(--c)}
.lchip .pre{flex:none;color:var(--muted);font-weight:500}
.brow:hover .lchip{background:color-mix(in srgb,var(--c) 18%,#fff);transform:translateX(2px)}
.btrack{flex:1;display:flex;align-items:center;gap:6px}
.bfill{display:flex;height:16px;border-radius:3px;overflow:hidden;min-width:4px}
.grid{display:flex;flex-wrap:wrap;gap:4px}.cell{width:18px;height:18px;border-radius:3px;display:block}
.cell:hover{outline:2px solid var(--fg)}
.status,.overview,.chart{border-radius:12px;background:#fff;box-shadow:0 1px 2px rgba(31,35,40,.05)}
.status,.overview{animation:rise .45s ease-out both}.overview{animation-delay:.05s}
.bfill{transform-origin:left;animation:grow .7s cubic-bezier(.2,.8,.2,1) both}
.brow:hover .bfill{filter:brightness(1.1)}
.cell{animation:pop .35s ease-out both;transition:transform .12s}.cell:hover{transform:scale(1.25);z-index:1}
.donut svg circle{transition:stroke-width .15s}.donut svg circle:hover{stroke-width:30}
details.sec>summary{border-radius:8px 8px 0 0;padding:0 8px;transition:background-color .15s}
details.sec>summary:hover{background:#f6f8fa}
/* The groups: a toolbar to filter them, and cards with their kind's colour. */
.foldbar{display:grid;grid-template-columns:1fr auto;row-gap:10px}
.ftools{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.gfind{display:flex;align-items:center;gap:6px;padding:0 10px;height:36px;border-radius:999px;
  background:#fff;border:1px solid var(--line);color:var(--muted);transition:border-color .2s,box-shadow .2s}
.gfind:focus-within{border-color:#0969da;box-shadow:0 0 0 3px rgba(9,105,218,.15)}
.gfind input{border:0;outline:0;font:inherit;font-size:13px;width:300px;max-width:42vw;background:none}
.schips{grid-column:1/-1;display:flex;flex-wrap:wrap;gap:6px}
.schip{--sc:#0969da;display:inline-flex;align-items:center;gap:6px;padding:3px 6px 3px 11px;
  border-radius:999px;border:1px solid color-mix(in srgb,var(--sc) 30%,#fff);
  background:color-mix(in srgb,var(--sc) 8%,#fff);color:var(--sc);font:600 12px/1.6 inherit;
  font-family:inherit;cursor:pointer;transition:background .15s,color .15s,transform .15s}
.schip b{min-width:18px;padding:0 6px;border-radius:999px;background:color-mix(in srgb,var(--sc) 16%,#fff);
  text-align:center}
.schip:hover{transform:translateY(-1px);background:color-mix(in srgb,var(--sc) 16%,#fff)}
.schip.on{background:var(--sc);border-color:var(--sc);color:#fff}.schip.on b{background:rgba(255,255,255,.25)}
.gnone{margin:24px 0;padding:24px;text-align:center;color:var(--muted);border:2px dashed var(--line);border-radius:12px}
details.sec{--sc:#8c959f}
details.sec>summary h2{font-size:18px}
.scount{font-size:12px;font-weight:600;padding:1px 10px;border-radius:999px;color:var(--sc);
  background:color-mix(in srgb,var(--sc) 12%,#fff)}
.group{border-left:4px solid var(--sc);border-radius:10px;background:#fff;
  transition:box-shadow .2s,transform .2s}
.group:hover{box-shadow:0 4px 14px -8px rgba(31,35,40,.35)}
.group[open]{box-shadow:0 8px 24px -14px rgba(31,35,40,.45)}
.ghead{padding:9px 12px;border-radius:0 10px 10px 0}
.njobs{display:inline-block;min-width:0;padding:0 8px;border-radius:999px;font-size:12px;
  background:#eef1f4;color:#424a53;text-align:center}
.gline{font-weight:500}
.gbody{padding:6px 18px 14px 22px;border-top:1px solid #eef1f4;animation:rise .25s ease-out both}
.gbody .headline{font-size:16px;font-weight:600;margin:10px 0 4px}
.gbody>.muted code{padding:1px 8px;border-radius:6px;background:#f6f8fa;border:1px solid #eef1f4}
.gbody details{margin:10px 0 0;border:1px solid #eef1f4;border-radius:8px;background:#fbfcfd}
.gbody details>summary{cursor:pointer;padding:7px 12px;font-weight:600;font-size:13px;color:#424a53}
.gbody details[open]>summary{border-bottom:1px solid #eef1f4}
.steps{margin:8px 12px 10px;padding-left:22px}.steps li{margin:10px 0}
.ev{margin:4px 0 0;padding:6px 10px;border-radius:6px;background:#fff;border:1px solid #eef1f4}
.ev a{font-weight:600}.ev code{font-size:12px;color:#424a53}
.gbody table{width:100%;border-collapse:collapse;font-size:13px}
.gbody table td{padding:6px 12px;border-top:1px solid #eef1f4;vertical-align:top}
.gbody table tr:first-child td{border-top:0}.gbody table tr:nth-child(even) td{background:#f6f8fa}
@media(max-width:800px){.foldbar{grid-template-columns:1fr}.gfind input{width:100%}}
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
    if counts.get('elsewhere'):
        found.append((colour['elsewhere'], f'{counts["elsewhere"]} fail the same way in '
                                           'other testing branches'))
    if counts.get('often'):
        found.append((colour['often'], f'{counts["often"]} are of a kind of job that fails '
                                       'often'))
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


# The colour and icon of what a job failed with, in the charts of a run's page; any other
# gets a colour of PALETTE, the same each time.
KIND_STYLE = {
    'crash': ('#cf222e', '<path d="M12 3l9 16H3z"/><path d="M12 10v4M12 17h.01"/>'),
    'workunit': ('#8250df', '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.9 4.9l2.1 2.1'
                 'M17 17l2.1 2.1M2 12h3M19 12h3M4.9 19.1L7 17M17 7l2.1-2.1"/>'),
    'test': ('#0969da', '<path d="M9 3h6M10 3v6L5 19a1 1 0 0 0 1 2h12a1 1 0 0 0 1-2l-5-10V3"/>'),
    'cluster-log': ('#bf3989', '<path d="M6 3h9l4 4v14H6z"/><path d="M9 12h7M9 16h7M9 8h3"/>'),
    'timeout': ('#bc4c00', '<circle cx="12" cy="13" r="8"/><path d="M12 9v4l2.5 2.5M9 2h6"/>'),
    'valgrind': ('#1b7c83', '<path d="M12 3s6 7 6 11a6 6 0 0 1-12 0c0-4 6-11 6-11z"/>'),
    'hung': ('#6639ba', '<circle cx="12" cy="12" r="9"/><path d="M10 9v6M14 9v6"/>'),
    'infra': ('#57606a', '<rect x="3" y="4" width="18" height="7" rx="1.5"/><rect x="3" y="13" '
              'width="18" height="7" rx="1.5"/><path d="M7 7.5h.01M7 16.5h.01"/>'),
    'command': ('#116329', '<path d="M4 17l6-5-6-5M12 19h8"/>'),
    'other': ('#6e7781', '<circle cx="6" cy="12" r="1.5"/><circle cx="12" cy="12" r="1.5"/>'
              '<circle cx="18" cy="12" r="1.5"/>'),
}
PALETTE = ['#0969da', '#8250df', '#bf3989', '#1a7f37', '#bc4c00', '#1b7c83', '#9a6700',
           '#cf222e', '#6639ba', '#0550ae', '#116329', '#953800']


def _hue(name):
    """A colour of PALETTE for name, the same on every page and every run."""
    return PALETTE[zlib.crc32(name.encode()) % len(PALETTE)]


def _label(label, kind):
    """A chart's label as a chip: what failed with its icon and colour, or a part of
    the suite with its suite muted and its own colour."""
    if kind:
        colour, icon = KIND_STYLE.get(label, (_hue(label), KIND_STYLE['other'][1]))
        inner = _svg(icon, size=13) + f'<span>{_e(label)}</span>'
    else:
        head, _, tail = label.rpartition('/')
        colour = _hue(tail or label)
        inner = ('<i></i>' + (f'<span class="pre">{_e(head)}/</span>' if head else '') +
                 f'<span>{_e(tail or label)}</span>')
    return (f'<div class="blabel"><span class="lchip" style="--c:{colour}" title="{_e(label)}">'
            f'{inner}</span></div>')


def _bars(title, rows, kind=False):
    """A chart of stacked bars, rows: [(label, {section: jobs})], the biggest first; kind,
    if the labels are what the jobs failed with."""
    top = max((sum(c.values()) for _, c in rows), default=1)
    colour = {key: c for key, _, c, _ in SECTIONS}
    names = {key: t for key, t, _, _ in SECTIONS}
    lines = ''.join(
        f'<div class="brow">{_label(label, kind)}'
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
    return ('<div class="charts">' + _bars('By what failed', rows(by_kind), kind=True) +
            _bars('By the part of the suite', rows(by_area)) + _grid(found) + '</div>')


# The passed jobs' green, named first: a colour, which secret scanners take for a password
# when it is written as the value of 'pass'.
GREEN = '#1a7f37'
STATUS_COLOURS = {'pass': GREEN, 'fail': '#cf222e', 'dead': '#6e7781',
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


def overview(results, statuses=None, found=None):
    """The top of a run's page, which its review shows too: its jobs by status, if
    known, and what its failures say, with their charts."""
    if not results:
        return ((_statuses(statuses) if statuses else '') +
                '<div class="overview"><b>No job failed or died.</b></div>')
    found = groups(results) if found is None else found
    findings = ''.join(f'<li><span class="dot" style="background:{colour}"></span>'
                       f'{_e(text)}</li>' for colour, text in analysis(results))
    return ((_statuses(statuses) if statuses else '') +
            f'<div class="overview">{_donut(summary(results), len(results))}'
            f'<div class="findings"><h3>What it says</h3><ul>{findings}</ul></div></div>' +
            charts(results, found))


def overview_facts(results, statuses=None):
    """The overview in a line, for the review's folded strip: [(colour, text)], the jobs
    by status, if known, then the failures' findings."""
    found = [(STATUS_COLOURS.get(k, '#8c959f'), f'{n} {k}')
             for k, n in (statuses or {}).items()]
    if results:
        n = len(results)
        found.append(('#57606a', f'{n} failed {"job" if n == 1 else "jobs"}'))
    return found + analysis(results)


def render(results, problems=(), note='', statuses=None, run=None, editable=False):
    """The page of a run's triage, from the entries of its results.json; statuses,
    {status: how many jobs}, if known, for the bar of all its jobs. An entry a quick
    look made (quick.py) says so. If editable (served by serve.py), a group can be
    marked by a person (marks.py)."""
    problems = {p.id: p for p in problems}
    run = results[0]['run'] if results else run or ''
    looked = any(e.get('quick') for e in results)
    found = groups(results)
    top = overview(results, statuses, found)
    if editable and found:
        # Served, with the tabs below (REVIEW_LINKS): the overview folds to a line of its
        # facts as a person works on a tab.
        facts = ''.join(f'<span class="ufact"><i style="background:{_e(colour)}"></i>'
                        f'{_e(text)}</span>' for colour, text in overview_facts(results, statuses))
        top = (f'<button type="button" class="upline" id="upline" hidden title="Show the '
               f'run\'s overview again"><span class="ucaret">{CARET}</span><b>The run</b><span class="ufacts">{facts}</span>'
               f'<span class="umore">Show the charts</span></button>'
               f'<div class="upper" id="upper"><div>{top}</div></div>'
               # Coming back to a tab (#groups, #review), as after the review, the
               # overview is folded before the page is first drawn, with no motion: the
               # page's entrance (html.back) stays off, since turning it on again would
               # play it then, and the transitions (html.still) are off for two frames.
               '<script>(function(){if(!/^#(groups|review)$/.test(location.hash))return;'
               'var u=document.getElementById("upper"),l=document.getElementById("upline");'
               'var h=document.documentElement;h.classList.add("still","back");'
               'u.classList.add("folded");l.hidden=false;l.setAttribute("aria-expanded","false");'
               'requestAnimationFrame(function(){requestAnimationFrame(function(){'
               'h.classList.remove("still");});});})();</script>')
    body = [f'<p><a href="../index.html">&larr; Known problems</a> &middot; '
            f'<a href="{_e(places.pulpito())}/{_e(run)}/">the run on pulpito</a></p>',
            (f'<div class="quick">Quick look, from pulpito: the failure reasons were compared '
             f'with main\'s and with the records, and no log was read.</div>'
             if looked else ''),
            top]
    n, lower, chips = 0, [], []
    for key, title, colour, says in SECTIONS:
        mine = [entries for section, entries in found if section == key]
        if not mine:
            continue
        jobs = sum(map(len, mine))
        lower.append(f'<details class="sec" id="{key}"><summary><h2 class="kind" '
                     f'style="color:{colour}">{_e(title)} <span class="scount">{jobs} '
                     f'{"job" if jobs == 1 else "jobs"}, {len(mine)} '
                     f'{"group" if len(mine) == 1 else "groups"}</span></h2>'
                     f'<p class="muted">{_e(says)}</p></summary>')
        for entries in mine:
            n += 1
            lower.append(_group(n, key, entries, problems, editable))
        lower.append('</details>')
        chips.append(f'<button type="button" class="schip" data-sec="{key}" title="{_e(title)}: '
                     f'show only these">{_e(SHORT[key])}<b>{len(mine)}</b></button>')
    if found:
        lower.insert(0, f'<div class="foldbar"><div class="ftitle">{FOLD_ICONS["groups"]}<b>'
                        f'{n} {"group" if n == 1 else "groups"} of failures</b>'
                        f'<span class="muted">{len(results)} jobs, by what to look at first'
                        '</span></div><div class="ftools"><label class="gfind">'
                        f'{FOLD_ICONS["find"]}<input type="search" id="gfind" '
                        'placeholder="Filter: words of a failure, a job, a tracker issue" '
                        'aria-label="Filter the groups"></label>'
                        '<div class="seg" role="group" aria-label="Fold every group">'
                        '<span class="thumb"></span>'
                        f'<button type="button" data-fold="1">{FOLD_ICONS["expand"]}Expand all'
                        f'</button><button type="button" data-fold="0">'
                        f'{FOLD_ICONS["collapse"]}Collapse all</button></div></div>'
                        '<div class="schips" role="group" aria-label="Show one kind">'
                        '<button type="button" class="schip on" data-sec="">All'
                        f'<b>{n}</b></button>{"".join(chips)}</div></div>'
                        '<p class="gnone" hidden>No group has these words.</p>')
    if editable and found:
        # Served by serve.py: the groups and the run's review (webreview.py), in a frame,
        # are two tabs of the page's lower part.
        lower = (['<div class="lowtabs" role="tablist" id="lowtabs">'
                  '<button type="button" role="tab" class="on" data-pane="groups">'
                  f'{FOLD_ICONS["groups"]}<span><b>Groups of failures</b><small>{n} groups, '
                  f'{len(results)} jobs</small></span></button>'
                  '<button type="button" role="tab" data-pane="review" title="Work through '
                  'the run\'s failures here, as qa_triage review does in a terminal">'
                  f'{FOLD_ICONS["review"]}<span><b>Review</b><small id="rvstate">agree, '
                  'answer, and finish the run</small></span></button>'
                  '</div><div class="pane" id="pane-groups">'] + lower +
                 ['</div><div class="pane" id="pane-review" hidden></div>'])
    body += lower
    badges = ''.join(f'.badge.{key}{{background:{colour}}}#{key},.schip[data-sec="{key}"]'
                     f'{{--sc:{colour}}}' for key, _, colour, _ in SECTIONS)
    heading = (f'<h1><a href="../index.html#runs">Runs</a> / {_e(run.split("-")[0])}</h1>'
               f'<p>{_e(run)}</p>')
    script = FOLD
    if editable:
        script += (f'var RUN = {json.dumps(run)};'.replace('</', '<\\/') + REVIEW_LINKS +
                   LIBRARY_SCRIPT + LIBRARY_LINKS)
    page = _page(f'{run}: qa_triage', heading, ''.join(body), note, script, root='../',
                 active='runs')
    return page.replace('</style>', STYLE + (REVIEW_LINKS_STYLE + LIBRARY_STYLE if editable
                                             else '') + badges + '</style>', 1)


# On the run's page, while its review is open: each group says which group of the
# review it is, and whether it was agreed or answered, with a link to it there; its
# Triage button opens the review's Answer for it, so that both say it in one way.
REVIEW_LINKS = r"""
(function () {
  var base = '/api/review/' + encodeURIComponent(RUN), page = '/review/' + encodeURIComponent(RUN);
  var groups = [].slice.call(document.querySelectorAll('details.group[data-jobs]'));
  var tabs = document.getElementById('lowtabs'), panes = {
    groups: document.getElementById('pane-groups'), review: document.getElementById('pane-review')};
  function jobs(d) { return d.dataset.jobs.split(','); }
  function json(r) { if (!r.ok) throw new Error(r.status); return r.json(); }
  var EYE = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
    'stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 5H7a2 2 0 0 0-2 ' +
    '2v12a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-2"/><rect x="9" y="3" width="6" ' +
    'height="4" rx="1"/></svg>';
  // The review, in a frame of the page's lower part; hash (#group=N, with &answer=1) is
  // the group to choose in it. Back on the groups, the page is loaded again, for the
  // marks made in the review.
  var frame = null, seen = false;
  function show(which, hash) {
    if (!tabs) { location.href = page + (hash || ''); return; }
    tabs.querySelectorAll('[data-pane]').forEach(function (b) {
      b.classList.toggle('on', b.dataset.pane === which);
      b.setAttribute('aria-selected', b.dataset.pane === which ? 'true' : 'false');
    });
    if (which === 'groups') {
      if (seen) { history.replaceState(null, '', '#groups'); location.reload(); return; }
      panes.groups.hidden = false; panes.review.hidden = true;
      fold(true, document.documentElement.classList.contains('still'));
      if (location.hash !== '#groups') history.replaceState(null, '', '#groups');
      return;
    }
    if (!frame) {
      frame = document.createElement('iframe');
      frame.className = 'rvframe'; frame.title = 'The review of the run';
      frame.src = page + '?embed=1' + (hash || '');
      panes.review.appendChild(frame);
    } else if (hash) {
      frame.contentWindow.location.hash = hash.slice(1);
    }
    seen = true;
    panes.groups.hidden = true; panes.review.hidden = false;
    fold(true, document.documentElement.classList.contains('still'));
    if (location.hash !== '#review') history.replaceState(null, '', '#review');
  }
  // Working on the lower part, the run's overview above it folds to a line of its facts,
  // which from then on folds and unfolds it.
  var upper = document.getElementById('upper'), upline = document.getElementById('upline');
  function fold(on, still) {
    if (!upper) return;
    upper.classList.toggle('folded', on);
    upline.hidden = false; upline.classList.toggle('open', !on);
    upline.setAttribute('aria-expanded', on ? 'false' : 'true');
    upline.title = on ? 'Show the run\'s overview' : 'Fold the run\'s overview';
    if (on && !still) window.scrollTo({top: 0, behavior: 'smooth'});
  }
  if (upline) upline.addEventListener('click', function () {
    fold(!upper.classList.contains('folded'));
  });
  if (tabs) {
    tabs.addEventListener('click', function (e) {
      var b = e.target.closest('[data-pane]');
      if (b) show(b.dataset.pane);
    });
    if (location.hash === '#review') show('review');
    else if (location.hash === '#groups') show('groups');
  }
  function into(a, hash) {
    a.addEventListener('click', function (e) {
      e.stopPropagation();
      if (e.ctrlKey || e.metaKey || e.shiftKey || e.button) return;
      e.preventDefault(); show('review', hash);
    });
  }
  fetch(base + '/status').then(json).then(function (st) {
    var state = document.getElementById('rvstate');
    if (st.state !== 'ready') {
      if (state) state.textContent = 'not open yet: open it here';
      return;
    }
    if (state) state.textContent = 'open: ' + st.agreed + ' of ' + st.groups + ' groups agreed';
    return fetch(base + '/groups').then(json).then(function (gs) {
      var of = {};
      gs.forEach(function (g) {
        (g.jobs || []).forEach(function (j) { of[String(j.id)] = g; });
      });
      groups.forEach(function (d) {
        var g = null;
        jobs(d).some(function (id) { return (g = of[id]); });
        if (!g) return;
        var head = d.querySelector('summary'), mark = head.querySelector('.markbtn');
        var hash = '#group=' + g.number, state = g.agreed ? ' agreed' : g.answer ? ' answered' : '';
        var says = 'group ' + g.number + ' of the open review' + (g.agreed ? ', agreed' : '') +
          (g.answer ? ', answered: ' + g.answer.what_title : '');
        var num = '#' + g.number + (g.agreed ? ' &#10003;' : '');
        // A group to triage has one button, the review's Answer, which carries the
        // group's number and state; any other links to its group in the review.
        if (mark) {
          mark.href = page + hash + '&answer=1';
          mark.title = 'Say what it is with the Answer of ' + says;
          mark.insertAdjacentHTML('beforeend', '<span class="mknum' + state + '">' + num + '</span>');
          into(mark, hash + '&answer=1');
          return;
        }
        var a = document.createElement('a');
        a.className = 'rvlink' + state;
        a.href = page + hash;
        a.title = 'The ' + says;
        a.innerHTML = EYE + 'Review ' + num;
        into(a, hash);
        head.appendChild(a);
      });
    });
  }).catch(function () {});
})();
"""

REVIEW_LINKS_STYLE = """
.rvlink{flex:none;display:inline-flex;align-items:center;gap:5px;padding:3px 11px;
  border-radius:999px;font-size:12px;font-weight:600;white-space:nowrap;cursor:pointer;
  transition:transform .12s,box-shadow .12s,background .12s;color:#0550ae;background:#ddf4ff;
  border:1px solid #b6e3ff}
.rvlink:hover{text-decoration:none;background:#b6e3ff;color:#0550ae}
.rvlink.answered{color:#6639ba;background:#fbefff;border-color:#e3c8ff}
.rvlink.agreed{color:#116329;background:#dafbe1;border-color:#aceebb}
/* The lower part's two tabs: the groups, and the review in a frame. */
.lowtabs{display:flex;align-items:stretch;gap:6px;margin:26px 0 0;border-bottom:1px solid var(--line)}
.lowtabs button{position:relative;display:flex;align-items:center;gap:10px;padding:10px 18px 12px;
  border:1px solid transparent;border-bottom:0;border-radius:12px 12px 0 0;background:none;
  color:var(--muted);font:inherit;cursor:pointer;text-align:left;transition:background .2s,color .2s}
.lowtabs button:hover{background:#f6f8fa;color:var(--fg)}
.lowtabs button span{display:flex;flex-direction:column;line-height:1.25}
.lowtabs button b{font-size:15px}.lowtabs button small{font-size:12px;color:var(--muted)}
.lowtabs button svg{flex:none;width:34px;height:34px;padding:8px;border-radius:10px;
  background:#eef1f4;color:#57606a;transition:background .2s,color .2s}
.lowtabs button.on{background:#fff;color:var(--fg);border-color:var(--line);margin-bottom:-1px}
.lowtabs button.on svg{color:#fff;background:linear-gradient(135deg,#2f81f7,#0550ae);
  box-shadow:0 3px 8px -3px rgba(9,105,218,.6)}
.lowtabs button[data-pane=review].on svg{background:linear-gradient(135deg,#2da44e,#116329);
  box-shadow:0 3px 8px -3px rgba(26,127,55,.6)}
.lowtabs button:after{content:'';position:absolute;left:14px;right:14px;top:-1px;height:3px;
  border-radius:0 0 3px 3px;background:#0969da;transform:scaleX(0);transition:transform .25s}
.lowtabs button.on:after{transform:scaleX(1)}
.lowtabs button[data-pane=review]:after{background:#1a7f37}
.upper{display:grid;grid-template-rows:1fr;transition:grid-template-rows .4s ease,opacity .3s}
.upper>div{overflow:hidden;min-height:0}
.upper.folded{grid-template-rows:0fr;opacity:0}
html.still *,html.still *:before,html.still *:after{transition:none!important}
html.back .titlebar,html.back main,html.back .tabs .count,html.back .status,html.back .overview,
html.back .kpis>*,html.back .cards>*,html.back .charts>*,html.back .timeline>*,html.back .choices>*,
html.back .bar>span,html.back .sbar>span,html.back .sbar-mini>span,html.back .upline,
html.back #pane-groups,html.back .libbar{animation:none!important}
.upline{display:flex;align-items:center;gap:14px;width:100%;margin:4px 0 0;padding:10px 16px;
  border:1px solid var(--line);border-radius:12px;background:#fff;font:inherit;text-align:left;
  cursor:pointer;box-shadow:0 1px 2px rgba(31,35,40,.05);animation:rise .3s ease-out both;
  transition:background .15s}
.upline:hover{background:#f6f8fa}
.ucaret{flex:none;display:grid;place-items:center;width:26px;height:26px;border-radius:50%;
  color:#0550ae;background:#ddf4ff;box-shadow:inset 0 0 0 1px #b6e3ff;
  transition:background .2s,color .2s,box-shadow .2s,transform .2s}
.ucaret svg{transition:transform .3s cubic-bezier(.3,1.3,.5,1)}
.upline:hover .ucaret{color:#fff;background:linear-gradient(135deg,#2f81f7,#0550ae);
  box-shadow:0 3px 8px -3px rgba(9,105,218,.6);transform:scale(1.08)}
.upline.open .ucaret svg{transform:rotate(90deg)}
.upline:focus-visible{outline:none;box-shadow:0 0 0 2px #fff,0 0 0 4px #0969da}
.upline.open .umore{font-size:0}.upline.open .umore:after{content:'Hide the charts';font-size:12px}
.upline b{white-space:nowrap}
.ufacts{display:flex;flex-wrap:wrap;gap:4px 14px;flex:1;min-width:0;font-size:13px;color:var(--muted)}
.ufact{display:inline-flex;align-items:center;gap:6px;white-space:nowrap}
.ufact i{width:8px;height:8px;border-radius:50%;flex:none}
.umore{font-size:12px;color:var(--link);white-space:nowrap}
.pane{animation:rise .3s ease-out both}
#pane-groups>.foldbar{margin-top:14px}
#pane-groups .ftitle>b,#pane-groups .ftitle>svg{display:none}
.rvframe{display:block;width:100%;height:calc(100vh - 150px);min-height:620px;border:0;
  border-radius:0 0 12px 12px;background:#fff}

"""


# The library's branch, shared by the run's page and its review (served by serve.py):
# qaLibrary.pending() is the branch's status if marks wait on it to be pushed, else
# null; qaLibrary.open(status) shows what pushing it sends, and pushes it only when the
# person presses Push.
LIBRARY_SCRIPT = r"""
var qaLibrary = (function () {
  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c];
    });
  }
  function pending() {
    return fetch('/proposal.json').then(function (r) { return r.ok ? r.json() : {}; })
      .then(function (p) {
        return p && p.branch && !p.pushed && p.commits && p.commits.length ? p : null;
      }, function () { return null; });
  }
  var dlg = null;
  function open(p) {
    if (!dlg) {
      dlg = document.createElement('dialog'); dlg.className = 'libdlg';
      document.body.appendChild(dlg);
    }
    var n = p.commits.length, many = n === 1 ? 'change' : 'changes';
    dlg.innerHTML = '<h3>Submit to the library</h3><p>Pushing sends ' + (n === 1 ? 'this ' :
      'these ' + n + ' ') + many + ', on the branch <code>' + esc(p.branch) + '</code>, to ' +
      'the shared library, and proposes ' + (n === 1 ? 'it' : 'them') + ' as a pull request. ' +
      'Everyone gets ' + (n === 1 ? 'it' : 'them') + ' once it is merged.</p><ul class="libcommits">' +
      p.commits.map(function (c) {
        return '<li><code>' + esc(c[0]) + '</code> ' + esc(c[1]) + '</li>';
      }).join('') + '</ul><div class="libsaid" hidden></div><div class="libbtns">' +
      '<a class="btn sm ghost" href="/changes">See the changes</a><span style="flex:1"></span>' +
      '<button class="btn green" type="button" data-do="push">Push ' + n + ' ' + many +
      '</button><button class="btn" type="button" data-do="close">Cancel</button></div>';
    var push = dlg.querySelector('[data-do="push"]'), close = dlg.querySelector('[data-do="close"]');
    var done = false;
    close.onclick = function () { dlg.close(); if (done) location.reload(); };
    push.onclick = function () {
      push.disabled = true; push.classList.add('busy'); push.textContent = 'Pushing...';
      fetch('/push', {method: 'POST'}).then(function (r) { return r.json(); }).then(function (s) {
        var said = dlg.querySelector('.libsaid');
        said.hidden = false; said.textContent = s.said || 'Done.';
        said.classList.toggle('bad', !/Pushed/.test(s.said || ''));
        push.remove(); close.textContent = 'Close'; done = true;
      }, function (e) {
        push.disabled = false; push.classList.remove('busy'); push.textContent = 'Try again';
        var said = dlg.querySelector('.libsaid');
        said.hidden = false; said.textContent = 'Could not push: ' + e; said.classList.add('bad');
      });
    };
    dlg.showModal();
  }
  return {pending: pending, open: open, esc: esc};
})();
"""

LIBRARY_STYLE = """
.libdlg{border:0;border-radius:14px;max-width:640px;width:92%;padding:22px 26px;
  box-shadow:0 20px 60px rgba(0,0,0,.35)}
.libdlg[open]{animation:libpop .2s ease-out}
@keyframes libpop{from{opacity:0;transform:scale(.97)}to{opacity:1;transform:none}}
.libdlg::backdrop{background:rgba(15,23,42,.45);backdrop-filter:blur(2px)}
.libdlg h3{margin:0 0 8px}.libdlg p{margin:0 0 10px;color:var(--fg)}
.libcommits{margin:0 0 12px;padding:8px 12px 8px 28px;max-height:240px;overflow:auto;
  background:var(--bg);border-radius:8px;font-size:13px}.libcommits li{margin:3px 0}
.libsaid{margin:0 0 12px;padding:8px 12px;border-radius:8px;background:#dafbe1;
  border:1px solid #2da44e;white-space:pre-wrap;font-size:13px}
.libsaid.bad{background:#fff8c5;border-color:#d4a72c}
.libbtns{display:flex;gap:8px;align-items:center}
.libbtn{flex:none;display:inline-flex;align-items:center;gap:5px;padding:3px 11px;
  border-radius:999px;font-size:12px;font-weight:600;white-space:nowrap;cursor:pointer;
  transition:transform .12s,box-shadow .12s,background .12s}
.libbtn{border:0;color:#fff;background:linear-gradient(135deg,#a371f7,#6639ba);font-family:inherit;
  box-shadow:0 2px 6px -2px rgba(130,80,223,.6)}
.libbtn:hover{transform:translateY(-1px);box-shadow:0 4px 10px -3px rgba(130,80,223,.7)}
.libbar{display:flex;align-items:center;gap:12px;margin:18px 0 0;padding:10px 14px;border-radius:12px;
  background:linear-gradient(90deg,#fbefff,#fff 70%);border:1px solid #e3c8ff;animation:rise .4s ease-out both}
.libbar .t{flex:1}
"""

# On the run's page, a group whose mark waits on the library's branch has a button to
# submit it, and a bar above the groups says how many marks wait.
LIBRARY_LINKS = r"""
(function () {
  var groups = [].slice.call(document.querySelectorAll('details.group[data-jobs]'));
  function jobs(d) { return d.dataset.jobs.split(','); }
  var UP = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
    'stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19V5M5 12l7-7 ' +
    '7 7"/></svg>';
  qaLibrary.pending().then(function (p) {
    if (!p) return;
    var waiting = {};
    (p.jobs || []).forEach(function (j) { waiting[j] = true; });
    groups.forEach(function (d) {
      if (!jobs(d).some(function (id) { return waiting[RUN + '/' + id]; })) return;
      var b = document.createElement('button');
      b.type = 'button'; b.className = 'libbtn'; b.innerHTML = UP + 'Submit to library';
      b.title = 'Its mark waits on the branch ' + p.branch + ', with ' + p.commits.length +
        ' change(s) in all';
      b.addEventListener('click', function (e) {
        e.preventDefault(); e.stopPropagation(); qaLibrary.open(p);
      });
      d.querySelector('summary').appendChild(b);
    });
    var fold = document.querySelector('.foldbar');
    if (fold) {
      var n = p.commits.length, bar = document.createElement('div');
      bar.className = 'libbar';
      bar.innerHTML = '<span class="t"><b>' + n + ' ' + (n === 1 ? 'mark waits' : 'marks wait') +
        '</b> to go to the library, on the branch <code>' + qaLibrary.esc(p.branch) +
        '</code>.</span>';
      var b = document.createElement('button');
      b.type = 'button'; b.className = 'btn sm purple'; b.innerHTML = UP + 'Submit to library';
      b.onclick = function () { qaLibrary.open(p); };
      bar.appendChild(b); fold.parentNode.insertBefore(bar, fold);
    }
  });
})();
"""


# Everything is folded at first: a link to a part of the page (a section, a group, a
# job) unfolds what holds it; the buttons unfold or fold every part.
FOLD = """
(function () {
  function open(id) {
    var el = id && document.getElementById(id);
    for (; el; el = el.parentElement) if (el.tagName === 'DETAILS') el.open = true;
  }
  // The bar's thumb slides to Expand all when every group is open, to Collapse all
  // when every one is closed, and away when some are open.
  var thumb = document.querySelector('.seg .thumb');
  function mark() {
    if (!thumb) return;
    var all = document.querySelectorAll('details.sec, details.group'), open = 0;
    all.forEach(function (d) { if (d.open) open++; });
    var on = open === all.length ? '1' : open ? '' : '0', b = null;
    document.querySelectorAll('.seg [data-fold]').forEach(function (x) {
      x.classList.toggle('on', x.dataset.fold === on); if (x.dataset.fold === on) b = x;
    });
    thumb.style.opacity = b ? 1 : 0;
    if (b) {
      thumb.style.width = b.offsetWidth + 'px';
      thumb.style.transform = 'translateX(' + b.offsetLeft + 'px)';
    }
  }
  document.addEventListener('toggle', mark, true);
  // The filter and the chips of the kinds: a group is shown if it has every word typed
  // (in its line, its explanation, its jobs) and is of the kind chosen.
  var find = document.getElementById('gfind'), none = document.querySelector('.gnone'), kind = '';
  function filter() {
    var words = (find ? find.value : '').toLowerCase().split(/\\s+/).filter(Boolean), any = false;
    document.querySelectorAll('details.sec').forEach(function (sec) {
      var shown = 0;
      sec.querySelectorAll('details.group').forEach(function (g) {
        var text = g.dataset.text || (g.dataset.text = g.textContent.toLowerCase());
        var ok = (!kind || sec.id === kind) &&
          words.every(function (w) { return text.indexOf(w) >= 0; });
        g.hidden = !ok; if (ok) shown++;
      });
      sec.hidden = !shown; any = any || !!shown;
      if (shown && (words.length || kind)) sec.open = true;
    });
    if (none) none.hidden = any;
    mark();
  }
  if (find) find.addEventListener('input', filter);
  document.querySelectorAll('.schip').forEach(function (c) {
    c.addEventListener('click', function () {
      kind = c.dataset.sec;
      document.querySelectorAll('.schip').forEach(function (x) { x.classList.toggle('on', x === c); });
      filter();
    });
  });
  function go() { open(decodeURIComponent(location.hash.slice(1))); mark(); }
  window.addEventListener('hashchange', go); go();
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-fold]');
    if (b) {
      document.querySelectorAll('details.sec, details.group').forEach(function (d) {
        d.open = b.dataset.fold === '1'; });
      mark();
    }
    var a = e.target.closest('a[href^="#"]');
    if (a) open(a.getAttribute('href').slice(1));
  });
})();
"""


# The caret of the line the run's overview folds to: it turns down as the overview unfolds.
CARET = _svg('<path d="m9 6 6 6-6 6"/>', size=15).replace('stroke-width="2"',
                                                         'stroke-width="2.6"', 1)


# The icons of the bar that folds or unfolds every group of a run's failures.
FOLD_ICONS = {
    'groups': _svg('<rect x="3" y="4" width="18" height="4" rx="1"/><rect x="3" y="10" width="18" '
                   'height="4" rx="1"/><rect x="3" y="16" width="18" height="4" rx="1"/>', size=18),
    'expand': _svg('<path d="M7 9l5-5 5 5M7 15l5 5 5-5"/>', size=15),
    'collapse': _svg('<path d="M7 4l5 5 5-5M7 20l5-5 5 5"/>', size=15),
    'find': _svg('<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>', size=15),
    'review': _svg('<path d="M9 5H7a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7a2 2 0 0 '
                   '0-2-2h-2"/><rect x="9" y="3" width="6" height="4" rx="1"/>'
                   '<path d="m9 14 2 2 4-4"/>', size=18),
}


def page_name(run):
    """The file of a run's page, in runs/."""
    return f'{run.replace(":", "-")}.html'


def listing(triaged):
    """triaged, tuples whose first item is a run's name, the newest run first."""
    def when(run):
        found = WHEN.search(run)
        return found.group(1) if found else ''
    return sorted(triaged, key=lambda item: (when(item[0]), item[0]), reverse=True)

