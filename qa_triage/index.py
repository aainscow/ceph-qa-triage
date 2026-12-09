"""The library's index: a small web site of every problem record, for people to
browse, as GitHub Pages serves it.

Its home page, index.html, shows each suite whose runs the records were seen in
(rados, fs, rbd, ...) as a card: how many records it has of each kind, how many are
fixed, when one was last seen, and where in the tree most of them hang. A card leads
to the suite's own page, which lists its records by kind (product, test, infra) and
then by the first part of their place in the tree (crash, workunit, ...), with a box
to filter them. A record's suite is the one most of its example jobs ran; it is
listed there once, with the other suites it was seen in."""

import datetime
import html
import json
import os
import re
from collections import Counter, defaultdict

from . import db, score
from .baseline import WHEN

NO_SUITE = 'no example'
KIND_TITLES = {'product': 'Product: a bug in Ceph',
               'test': 'Test: a bug in the test',
               'infra': 'Infra: the lab or the test machinery'}
KIND_COLOURS = {'product': '#cf222e', 'test': '#9a6700', 'infra': '#0969da'}
NO_TREE = 'not in the tree'
# Where people read a record's file: the library on GitHub.
SOURCE = 'https://github.com/aainscow/qa-triage/blob/main/library/problems'


def suites(problem):
    """Counter of the suites the record's example jobs ran, from their runs' names."""
    return Counter(score.suite_of(example.split('/')[0]) for example in problem.examples)


def suite(problem):
    """The suite most of the record's example jobs ran (the first by name of those
    tied), or NO_SUITE."""
    found = suites(problem)
    if not found:
        return NO_SUITE
    return min(found, key=lambda name: (-found[name], name))


def branch(problem):
    """The first part of the record's first place in the tree, such as crash, or
    NO_TREE."""
    return problem.trees[0].split('/')[0] if problem.trees else NO_TREE


def last_seen(problem):
    """The day of the newest example job, from its run's name, or ''."""
    days = [m.group(1)[:10] for m in map(WHEN.search, problem.examples) if m]
    return max(days, default='')


def page_of(name):
    """The file of a suite's page."""
    return re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-') + '.html'


def group(problems):
    """{suite: {kind: {branch: [records, the newest seen first]}}}, and the suites in
    the order the home page shows them: the most records first, NO_SUITE last."""
    grouped = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for problem in problems:
        grouped[suite(problem)][problem.kind][branch(problem)].append(problem)
    for kinds in grouped.values():
        for branches in kinds.values():
            for found in branches.values():
                found.sort(key=lambda p: (last_seen(p), p.id), reverse=True)
    order = sorted(grouped, key=lambda name: (name == NO_SUITE, -count(grouped[name]), name))
    return grouped, order


def count(kinds):
    return sum(len(found) for branches in kinds.values() for found in branches.values())


def _records(kinds):
    return [p for branches in kinds.values() for found in branches.values() for p in found]


def _e(text):
    return html.escape(str(text), quote=True)


def _pattern(regex):
    """A fact's regex as people read it: without anchors and escapes."""
    return re.sub(r'\\(.)', r'\1', regex.pattern.strip('^$'))


STYLE = """
:root{--fg:#1f2328;--muted:#59636e;--line:#d1d9e0;--bg:#f6f8fa;--link:#0969da}
*{box-sizing:border-box}
body{margin:0;font:14px/1.5 -apple-system,"Segoe UI",Helvetica,Arial,sans-serif;color:var(--fg)}
header{color:#fff}header a{color:#fff}
.topbar{display:flex;align-items:center;gap:28px;padding:0 32px;height:52px;background:linear-gradient(90deg,#0b1f3a,#123a63)}
.brand{display:flex;align-items:center;gap:9px;font-weight:700;font-size:17px;letter-spacing:.2px}
.brand:hover{text-decoration:none}.brand svg{flex:none}
.tabs{display:flex;height:100%}.tabs a{display:flex;align-items:center;gap:6px;padding:0 16px;color:#b9c8dc;
  border-bottom:3px solid transparent;font-weight:500}.tabs a:hover{color:#fff;text-decoration:none;background:rgba(255,255,255,.05)}
.tabs a.on{color:#fff;border-bottom-color:#4cc2ff}
.tabs .count{background:#4cc2ff;color:#0b1f3a;border-radius:9px;padding:0 7px;font-size:11px;font-weight:700}
.titlebar{background:#eef3f9;color:var(--fg);padding:16px 32px;border-bottom:1px solid var(--line)}
.titlebar a{color:var(--link)}header h1{margin:0;font-size:20px}header p{margin:2px 0 0;color:var(--muted)}
main{max-width:1500px;margin:0 auto;padding:24px 32px}
a{color:var(--link);text-decoration:none}a:hover{text-decoration:underline}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:16px}
.card{display:block;border:1px solid var(--line);border-radius:8px;padding:16px;color:var(--fg)}
.card:hover{border-color:var(--link);box-shadow:0 2px 8px rgba(0,0,0,.08);text-decoration:none}
.card h2{margin:0 0 4px;font-size:20px;color:var(--link)}
.big{font-size:28px;font-weight:600}.muted{color:var(--muted)}
.bar{display:flex;height:8px;border-radius:4px;overflow:hidden;background:var(--bg);margin:10px 0}
.legend span{margin-right:12px;white-space:nowrap}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:4px}
.card ul{margin:8px 0 0;padding-left:18px;color:var(--muted)}
.totals{display:flex;gap:32px;margin:0 0 24px}
nav.toc{border:1px solid var(--line);border-radius:8px;padding:8px 16px;margin-bottom:16px;background:var(--bg)}
nav.toc a{margin-right:14px;white-space:nowrap;line-height:2}
input#filter{width:100%;padding:8px 12px;font-size:14px;border:1px solid var(--line);border-radius:6px;margin-bottom:8px}
h2.kind{border-bottom:1px solid var(--line);padding-bottom:4px;margin-top:32px}
h3{margin:24px 0 8px;font-size:16px}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{border:1px solid var(--line);padding:5px 8px;text-align:left;vertical-align:top}
th{background:var(--bg)}td.n{text-align:right;white-space:nowrap}td.nowrap{white-space:nowrap}
details summary{cursor:pointer}details pre{white-space:pre-wrap;font-size:12px;background:var(--bg);padding:8px;border-radius:6px}
code{font-size:12px}footer{color:var(--muted);font-size:12px;margin:32px 0}
form.bar-form{display:flex;gap:8px;margin-bottom:12px}
form.bar-form input{flex:1;padding:10px 14px;font-size:16px;border:1px solid var(--line);border-radius:6px}
form.bar-form button{padding:0 20px;font-size:15px;font-weight:600;border-radius:6px;border:1px solid;cursor:pointer;color:#fff}
button.search{background:#0969da;border-color:#0969da}button.triage{background:#1a7f37;border-color:#1a7f37}
form.bar-form button:hover{filter:brightness(1.1)}
.boxes h2{font-size:16px;margin:16px 0 6px}#triage-note{color:var(--muted);margin:-4px 0 12px}
table.runs td{vertical-align:middle}
.sbar-mini{display:inline-flex;width:160px;height:8px;border-radius:4px;overflow:hidden;vertical-align:middle;margin-right:8px}
tr.live td{background:#f6f8fa}
.proposal{border:1px solid #0550ae;border-radius:10px;padding:12px 16px;margin:0 0 16px;background:#f1f8ff}
.phead{display:flex;align-items:center;gap:12px}.pcount{font-size:26px;font-weight:700;color:#0550ae;min-width:32px;text-align:center}
.pushbtn{margin-left:auto;padding:8px 18px;border-radius:6px;border:1px solid #0550ae;background:#0550ae;color:#fff;
  font-weight:600;cursor:pointer}.pushbtn:disabled{opacity:.6}.psaid{margin-top:8px;font-size:13px}
.plist{margin:8px 0 4px;padding-left:18px;font-size:13px}.done-mark{color:#1a7f37;font-size:12px;margin-left:6px}
.done-mark:before{content:'\\2713 '}.mini{display:inline-block;width:160px;height:8px;background:#d1d9e0;border-radius:4px;
  overflow:hidden;vertical-align:middle;margin:0 8px}.mini span{display:block;height:100%;background:#0969da;transition:width .6s}
.spin{display:inline-block;width:10px;height:10px;border:2px solid #0969da;border-right-color:transparent;border-radius:50%;
  animation:spin .8s linear infinite;margin-right:6px;vertical-align:middle}@keyframes spin{to{transform:rotate(360deg)}}
.fail-badge{display:inline-flex;align-items:center;gap:4px;border:1px solid #d1d9e0;border-radius:12px;
  padding:1px 10px 1px 6px;font-size:12px;background:#fff;cursor:help;vertical-align:middle}.small-btn{font-size:12px;padding:1px 8px;border-radius:5px;border:1px solid #d1d9e0;
  background:#fff;cursor:pointer;margin-left:6px}.chip{display:inline-block;color:#fff;border-radius:10px;padding:0 8px;margin-right:4px;font-size:12px}
#results p.count{color:var(--muted);margin:0 0 8px}
.snippet{color:var(--muted);font-size:12px;margin-top:2px}
mark{background:#fff8c5;padding:0 1px}
tr:target td{background:#fff8c5}
"""

FILTER = """
document.getElementById('filter').addEventListener('input', function () {
  var words = this.value.toLowerCase().split(/\\s+/).filter(Boolean);
  document.querySelectorAll('section.branch').forEach(function (section) {
    var shown = 0;
    section.querySelectorAll('tbody tr').forEach(function (row) {
      var text = row.textContent.toLowerCase();
      var hit = words.every(function (w) { return text.indexOf(w) >= 0; });
      row.style.display = hit ? '' : 'none';
      if (hit) shown++;
    });
    section.style.display = shown ? '' : 'none';
  });
});
"""

# The home page's search, over every record (RECORDS, from records.js): each word must
# be found in the record, in its id, title, notes, tree, daemon, fixes, suite, kind or
# example jobs. The records whose id or title hold the words come first, then the
# newest seen. The words are kept in the page's address (?q=), to share a search.
SEARCH = """
(function () {
  var box = document.getElementById('search'), out = document.getElementById('results'),
      cards = document.getElementById('overview');
  function esc(t) {
    return String(t).replace(/[&<>"]/g, function (c) {
      return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]; });
  }
  function mark(text, words) {
    if (!words.length) return esc(text);
    var re = new RegExp('(' + words.map(function (w) {
      return w.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&'); }).join('|') + ')', 'ig');
    return String(text).split(re).map(function (part, i) {
      return i % 2 ? '<mark>' + esc(part) + '</mark>' : esc(part); }).join('');
  }
  function snippet(notes, words) {
    var low = notes.toLowerCase(), at = -1;
    words.some(function (w) { at = low.indexOf(w); return at >= 0; });
    if (at < 0) return '';
    var from = Math.max(0, at - 80), text = notes.slice(from, at + 160).replace(/\\s+/g, ' ');
    return (from ? '... ' : '') + text + ' ...';
  }
  function run() {
    var q = box.value.trim(), words = q.toLowerCase().split(/\\s+/).filter(Boolean);
    history.replaceState(null, '', q ? '?q=' + encodeURIComponent(q) : location.pathname);
    if (!words.length) { out.innerHTML = ''; cards.style.display = ''; return; }
    cards.style.display = 'none';
    var found = [];
    RECORDS.forEach(function (r) {
      var head = (r.label + ' ' + r.id + ' ' + r.title).toLowerCase();
      if (!words.every(function (w) { return r.text.indexOf(w) >= 0; })) return;
      var score = words.filter(function (w) { return head.indexOf(w) >= 0; }).length;
      found.push([score, r]);
    });
    found.sort(function (a, b) {
      return b[0] - a[0] || (b[1].last > a[1].last ? 1 : b[1].last < a[1].last ? -1 : 0);
    });
    var rows = found.slice(0, 300).map(function (f) {
      var r = f[1], head = (r.label + ' ' + r.title).toLowerCase();
      var more = words.every(function (w) { return head.indexOf(w) >= 0; }) ? '' :
          '<div class="snippet">' + mark(snippet(r.notes, words), words) + '</div>';
      return '<tr><td class="nowrap"><a href="' + esc(r.page) + '">' + esc(r.label) +
          '</a><br><a class="muted" href="' + esc(r.link) + '">tracker</a></td><td>' +
          mark(r.title, words) + more + '</td><td class="nowrap"><a href="' +
          esc(r.page.split('#')[0]) + '">' + esc(r.suite) + '</a> / ' + esc(r.kind) +
          '</td><td><code>' + mark(r.tree.join(' '), words) + '</code></td><td>' +
          esc(r.daemon) + '</td><td class="nowrap">' + esc(r.last) + '</td></tr>';
    });
    out.innerHTML = '<p class="count">' + found.length + ' of ' + RECORDS.length +
        ' records' + (found.length > 300 ? ', the first 300 shown' : '') + '</p>' +
        (rows.length ? '<table><thead><tr><th>Record</th><th>Title</th><th>Suite</th>' +
         '<th>In the tree</th><th>Daemon</th><th>Last seen</th></tr></thead><tbody>' +
         rows.join('') + '</tbody></table>' : '');
  }
  RECORDS.forEach(function (r) {
    r.text = [r.label, r.title, r.notes, r.suite, r.kind, r.daemon].concat(r.tree, r.more)
        .join(' ').toLowerCase();
  });
  box.addEventListener('input', run);
  document.getElementById('searchform').addEventListener('submit', function (e) {
    e.preventDefault(); run();
  });
  var q = new URLSearchParams(location.search).get('q');
  if (q) { box.value = q; run(); }
})();
"""

# The triage box where GitHub Actions triages a run: the run's link is copied, and the
# workflow's page opens, to paste it into its "Run workflow" form.
TRIAGE_ACTIONS = """
document.getElementById('triageform').addEventListener('submit', function (e) {
  e.preventDefault();
  var run = document.getElementById('run').value.trim(), note = document.getElementById('triage-note');
  if (!run) return;
  var open = function () { window.open(document.getElementById('triageform').action, '_blank'); };
  (navigator.clipboard ? navigator.clipboard.writeText(run) : Promise.reject()).then(function () {
    note.textContent = 'The link is copied. On the page that opened, choose "Run workflow", ' +
        'paste it as the run, and run it: the run appears below when it is triaged.';
    open();
  }, function () {
    note.textContent = 'Copy the link, then on the page that opened choose "Run workflow" ' +
        'and paste it as the run.';
    open();
  });
});
"""

# The triage box where qa_triage serve triages a run: the run joins the table of runs
# triaged at once, and its row shows how its triage goes, without leaving the page.
TRIAGE_LOCAL = """
(function () {
  var body = document.getElementById('runs-body'), count = document.getElementById('runs-count');
  var colours = {duplicate: '#1a7f37', 'probable-duplicate': '#1a7f37', 'seen-after-fix': '#8250df',
                 ambiguous: '#bf8700', 'new': '#e16f24'};
  var names = {duplicate: 'known', 'probable-duplicate': 'known (judge)',
               'seen-after-fix': 'after fix', ambiguous: 'ambiguous', 'new': 'new'};
  function esc(t) {
    return String(t).replace(/[&<>"]/g, function (c) {
      return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]; });
  }
  function row(t) {
    // One row a run: the task's, or the run's row the page came with.
    var rows = body.querySelectorAll('tr'), tr = null;
    for (var i = 0; i < rows.length && !tr; i++) {
      if (rows[i].dataset.task == t.number || (t.run && rows[i].dataset.run === t.run))
        tr = rows[i];
    }
    if (!tr) {
      tr = document.createElement('tr');
      body.insertBefore(tr, body.firstChild);
    }
    tr.dataset.task = t.number;
    if (t.run) {
      // A row of the same run made before its name was known goes.
      for (var j = 0; j < rows.length; j++) {
        if (rows[j] !== tr && rows[j].dataset.run === t.run) rows[j].remove();
      }
      tr.dataset.run = t.run;
    }
    count.textContent = body.querySelectorAll('tr').length;
    return tr;
  }
  function chips(counts) {
    return Object.keys(counts).map(function (k) {
      return '<span class="chip" style="background:' + (colours[k] || '#8c959f') + '">' +
          counts[k] + ' ' + (names[k] || k) + '</span>';
    }).join('');
  }
  var statusColours = {pass: '#' + '1a7f37', fail: '#cf222e', dead: '#6e7781', running: '#0969da',
                       queued: '#bf8700', waiting: '#bf8700'};
  function statuses(st) {
    if (!st) return '';
    var total = 0; Object.keys(st).forEach(function (k) { total += st[k]; });
    return '<span class="sbar-mini">' + Object.keys(st).map(function (k) {
      return '<span title="' + k + ' ' + st[k] + '" style="flex:' + st[k] + ';background:' +
          (statusColours[k] || '#8c959f') + '"></span>'; }).join('') + '</span>' +
        '<span class="muted">' + total + ' jobs: ' + Object.keys(st).map(function (k) {
          return st[k] + ' ' + k; }).join(', ') + '</span><br>';
  }
  function sections(sec) {
    return SECTIONS.filter(function (s) { return sec[s[0]]; }).map(function (s) {
      return '<span class="chip" style="background:' + s[2] + '" title="' + esc(s[1]) + '">' +
          sec[s[0]] + ' ' + esc(s[1].toLowerCase()) + '</span>'; }).join('');
  }
  function show(t) {
    var tr = row(t), name = t.page ? '<a href="' + esc(t.page) + '">' + esc(t.run || t.arg) +
        '</a>' : esc(t.run || t.arg);
    var details = '<a href="task/' + t.number + '" class="small-btn">Details</a>';
    var deep = '<button class="small-btn" data-deep="' + t.number + '">Deep triage</button>';
    var head = statuses(t.statuses) + sections(t.sections || {});
    tr.className = t.state === 'done' || t.state === 'looked' ? '' : 'live';
    if (t.state === 'looking') {
      tr.innerHTML = '<td>' + name + '</td><td><span class="spin"></span>' +
          'Reading the run from pulpito, and comparing its failures with main and the records</td>';
    } else if (t.state === 'looked') {
      tr.innerHTML = '<td>' + name + '</td><td>' + head + deep + '</td>';
    } else if (t.state === 'done') {
      // Until every job of the run has finished, more may fail: sync them, as often as
      // wanted; only those that failed since are read.
      tr.innerHTML = '<td>' + name + '</td><td>' + head + (t.finished ?
          '<span class="done-mark">Deep triage done</span>' :
          '<button class="small-btn" data-deep="' + t.number + '" title="Read only the jobs ' +
          'that failed since the last triage">Sync new failures</button>' +
          '<span class="muted"> ' + (t.fresh === 0 ? 'nothing new failed' : t.fresh ?
          t.fresh + ' new read' : 'the run is still running') + '</span>') + '</td>';
    } else if (t.state === 'failed') {
      tr.innerHTML = '<td>' + name + '</td><td>' + head + '<span class="fail-badge" title="' +
          esc(t.error || '') + '">' + (ICONS[t.failure] || ICONS.stopped) +
          esc(t.failure_words || 'The triage stopped') + '</span>' + (t.statuses ?
          '<button class="small-btn" data-deep="' + t.number + '">Retry</button>' + details :
          '<button class="small-btn" data-again="' + esc(t.arg) + '">Retry</button>') + '</td>';
    } else {
      var part = t.total ? Math.round(100 * t.done / t.total) : 0;
      tr.innerHTML = '<td>' + name + '</td><td>' + head + '<span class="spin"></span>' +
          esc(t.state === 'waiting' ? 'Waiting for a turn' : 'Deep triage: ' +
              (t.steps[t.step] || '')) +
          '<span class="mini"><span style="width:' + part + '%"></span></span>' +
          (t.total ? t.done + '/' + t.total + ' jobs ' : '') + chips(t.counts) + details + '</td>';
    }
  }
  function poll() {
    fetch('tasks.json').then(function (r) { return r.json(); }).then(function (tasks) {
      var busy = false;
      tasks.forEach(function (t) {
        show(t);
        if (['waiting', 'running', 'looking'].indexOf(t.state) >= 0) busy = true;
      });
      setTimeout(poll, busy ? 2000 : 10000);
    }).catch(function () { setTimeout(poll, 5000); });
  }
  function start(run) {
    fetch('triage?run=' + encodeURIComponent(run), {headers: {Accept: 'application/json'}})
      .then(function (r) { return r.json(); })
      .then(function (t) { show(t); });
  }
  document.getElementById('triageform').addEventListener('submit', function (e) {
    e.preventDefault();
    var box = document.getElementById('run'), run = box.value.trim();
    if (run) { start(run); box.value = ''; }
  });
  body.addEventListener('click', function (e) {
    if (e.target.dataset.again) start(e.target.dataset.again);
    if (e.target.dataset.deeprun) {
      fetch('deep?run=' + encodeURIComponent(e.target.dataset.deeprun))
        .then(function (r) { return r.json(); })
        .then(function (t) { show(t); setTimeout(poll, 1000); });
    }
    if (e.target.dataset.deep) {
      fetch('deep/' + e.target.dataset.deep).then(function (r) { return r.json(); })
        .then(function (t) { show(t); setTimeout(poll, 1000); });
    }
  });
  poll();
})();
"""


# The panel of the changes people made on the runs' pages, committed on a branch of
# their own (proposal.py), with the button that pushes them and opens a pull request.
PROPOSAL = """
(function () {
  var box = document.getElementById('proposal');
  function esc(t) {
    return String(t).replace(/[&<>"]/g, function (c) {
      return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]; });
  }
  function links(t) {
    return esc(t).replace(/https:\\/\\/[^\\s<]+/g, function (u) {
      return '<a href="' + u + '">' + u + '</a>'; });
  }
  function show(p) {
    var n = (p.commits || []).length;
    if (!n && !p.said) { box.innerHTML = ''; return; }
    box.innerHTML = '<div class="proposal">' + (n ?
        '<div class="phead"><span class="pcount">' + n + '</span><div><b>' +
        (n === 1 ? 'change' : 'changes') + ' from triage, not pushed yet</b><br>' +
        '<span class="muted">committed on <code>' + esc(p.branch) + '</code></span></div>' +
        '<button class="pushbtn" id="push" type="button">Push and open a PR</button></div>' +
        '<ul class="plist">' + p.commits.slice(0, 3).map(function (c) {
          return '<li><code>' + esc(c[0]) + '</code> ' + esc(c[1]) + '</li>'; }).join('') +
        '</ul><a href="changes">See every change and its diff &rarr;</a>' : '') +
        (p.said ? '<div class="psaid">' + links(p.said) + '</div>' : '') + '</div>';
    var push = document.getElementById('push');
    if (push) push.addEventListener('click', function () {
      if (!confirm('Push ' + n + ' ' + (n === 1 ? 'change' : 'changes') + ' as ' + p.branch +
                   ' and open a pull request?')) return;
      push.disabled = true; push.textContent = 'Pushing...';
      fetch('push', {method: 'POST'}).then(function (r) { return r.json(); }).then(show);
    });
  }
  function poll() {
    fetch('proposal.json').then(function (r) { return r.json(); }).then(show)
      .catch(function () {});
  }
  poll(); setInterval(poll, 15000);
})();
"""


LOGO = ('<svg width="26" height="26" viewBox="0 0 32 32" aria-hidden="true">'
        '<rect x="3" y="17" width="5" height="10" rx="1.5" fill="#4cc2ff"/>'
        '<rect x="10" y="11" width="5" height="16" rx="1.5" fill="#7ee0a1"/>'
        '<rect x="17" y="6" width="5" height="21" rx="1.5" fill="#ffb454"/>'
        '<circle cx="23" cy="12" r="6" fill="none" stroke="#fff" stroke-width="2.5"/>'
        '<path d="M27.5 16.5l3 3" stroke="#fff" stroke-width="3" stroke-linecap="round"/></svg>')
# The tabs of every page: (key, title, address from the site's top). Changes, the
# marks people committed (proposal.py), is shown only where serve.py serves the site.
TABS = [('overview', 'Overview', 'index.html'), ('runs', 'Runs', 'index.html#runs'),
        ('known', 'Known problems', 'index.html#known'), ('changes', 'Changes', 'changes')]
SHELL = """
(function () {
  var tab = document.getElementById('tab-changes');
  if (!tab || location.protocol === 'file:') return;
  fetch(tab.getAttribute('href').replace(/changes$/, 'proposal.json'))
    .then(function (r) { if (!r.ok) throw r; return r.json(); }).then(function (p) {
      tab.style.display = '';
      var n = (p.commits || []).length;
      if (n) tab.insertAdjacentHTML('beforeend', '<span class="count">' + n + '</span>');
    }).catch(function () {});
})();
"""


def shell(root='', active=None):
    """The bar at the top of every page, with its tabs; root is the way from the page
    to the site's top: '' for a page there, '../' for a run's, '/' for serve's own."""
    tabs = ''.join(
        f'<a href="{_e(root + where)}" id="tab-{key}" class="{"on" if key == active else ""}"'
        + (' style="display:none"' if key == 'changes' else '') + f'>{_e(title)}</a>'
        for key, title, where in TABS)
    return (f'<div class="topbar"><a class="brand" href="{_e(root)}index.html">{LOGO}'
            f'qa_triage</a><nav class="tabs">{tabs}</nav></div>')


def _page(title, heading, body, note, script='', scripts=(), root='', active=None):
    return (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{_e(title)}</title><style>{STYLE}</style></head><body>'
            f'<header>{shell(root, active)}<div class="titlebar">{heading}</div></header>'
            f'<main>{body}<footer>{_e(note)}</footer></main><script>{SHELL}</script>'
            + ''.join(f'<script src="{_e(src)}"></script>' for src in scripts)
            + (f'<script>{script}</script>' if script else '') + '</body></html>\n')


def _bar(kinds):
    total = count(kinds) or 1
    return '<div class="bar">' + ''.join(
        f'<span style="width:{100 * sum(map(len, kinds[k].values())) / total:.2f}%;'
        f'background:{KIND_COLOURS[k]}"></span>' for k in db.KINDS if k in kinds) + '</div>'


def _legend(kinds):
    return '<div class="legend">' + ''.join(
        f'<span><span class="dot" style="background:{KIND_COLOURS[k]}"></span>'
        f'{k} {sum(map(len, kinds[k].values()))}</span>' for k in db.KINDS if k in kinds) + \
        '</div>'


def _card(name, kinds):
    records = _records(kinds)
    branches = Counter()
    for kind in kinds.values():
        for where, found in kind.items():
            branches[where] += len(found)
    top = ''.join(f'<li>{_e(where)} {n}</li>' for where, n in branches.most_common(3))
    fixed = sum(1 for p in records if p.fixes)
    seen = max((last_seen(p) for p in records), default='')
    return (f'<a class="card" href="{page_of(name)}"><h2>{_e(name)}</h2>'
            f'<div><span class="big">{len(records)}</span> '
            f'<span class="muted">{"record" if len(records) == 1 else "records"}, '
            f'{fixed} with a fix</span></div>'
            f'{_bar(kinds)}{_legend(kinds)}'
            f'<div class="muted">last seen {_e(seen or "never")}</div><ul>{top}</ul></a>')


# An icon for each kind of failure that stops a triage (serve.FAILURES), in SVG.
_SVG = ('<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="{colour}" '
        'stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">{paths}</svg>')
FAILURE_ICONS = {
    'network': _SVG.format(colour='#bf8700', paths=(
        '<path d="M2 8.8a15 15 0 0 1 20 0"/><path d="M5 12.5a10 10 0 0 1 14 0"/>'
        '<path d="M8.5 16a5 5 0 0 1 7 0"/><circle cx="12" cy="19.5" r="1"/>'
        '<line x1="3" y1="3" x2="21" y2="21" stroke="#cf222e"/>')),
    'missing': _SVG.format(colour='#57606a', paths=(
        '<circle cx="11" cy="11" r="7"/><line x1="21" y1="21" x2="16" y2="16"/>'
        '<line x1="8.5" y1="8.5" x2="13.5" y2="13.5"/><line x1="13.5" y1="8.5" '
        'x2="8.5" y2="13.5"/>')),
    'several': _SVG.format(colour='#0969da', paths=(
        '<rect x="3" y="4" width="18" height="4" rx="1"/><rect x="3" y="10" width="18" '
        'height="4" rx="1"/><rect x="3" y="16" width="18" height="4" rx="1"/>')),
    'stopped': _SVG.format(colour='#cf222e', paths=(
        '<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/>'
        '<line x1="12" y1="9" x2="12" y2="13"/><circle cx="12" cy="17" r=".6"/>')),
}

STATUS_COLOURS = {'pass': '#' + '1a7f37', 'fail': '#cf222e', 'dead': '#6e7781',
                  'running': '#0969da', 'queued': '#bf8700', 'waiting': '#bf8700'}


def _statuses_cell(statuses):
    """A run's jobs by status, in a row of the table of runs: a bar and a line."""
    if not statuses:
        return ''
    bar = ''.join(f'<span title="{_e(k)} {n}" style="flex:{n};background:'
                  f'{STATUS_COLOURS.get(k, "#8c959f")}"></span>' for k, n in statuses.items())
    return (f'<span class="sbar-mini">{bar}</span><span class="muted">'
            f'{sum(statuses.values())} jobs: ' +
            ', '.join(f'{n} {_e(k)}' for k, n in statuses.items()) + '</span><br>')


def _triaged(runs, always=False, local=False):
    """The table of the runs looked at or triaged, for the home page: [(run, page,
    counts, statuses, deep)]. With always, the table even with no run, for the runs
    being triaged to join; with local, a button to triage deeply a run only looked
    at."""
    from .runpage import SECTIONS
    if not runs and not always:
        return ''
    rows = []
    for run, page, counts, statuses, deep in runs:
        chips = ''.join(f'<span class="chip" style="background:{colour}" title="{_e(title)}">'
                        f'{counts[key]} {_e(title.lower())}</span>'
                        for key, title, colour, _ in SECTIONS if counts.get(key))
        running = any((statuses or {}).get(s) for s in ('running', 'queued', 'waiting'))
        state = ('<span class="done-mark">Deep triage done</span>' if deep and not running
                 else f'<button class="small-btn" data-deeprun="{_e(run)}">'
                      f'{"Sync new failures" if deep else "Deep triage"}</button>'
                 if local else '<span class="muted">Quick look</span>' if not deep else
                 '<span class="muted">Still running</span>')
        rows.append(f'<tr data-run="{_e(run)}"><td><a href="{_e(page)}">{_e(run)}</a></td>'
                    f'<td>{_statuses_cell(statuses)}{chips}{state}</td></tr>')
    return (f'<h2 id="runs">Runs triaged (<span id="runs-count">{len(runs)}</span>)</h2>'
            f'<table class="runs"><thead><tr><th>Run</th><th>Its failures</th></tr></thead>'
            f'<tbody id="runs-body">{"".join(rows)}</tbody></table>')


def home(grouped, order, note, triage=None, runs=()):
    """The home page: a box to search every record, a box to triage a run (triage:
    None for none, 'local' where qa_triage serve triages it, or the URL of the GitHub
    Actions workflow that does), the runs triaged, and a card for each suite."""
    records = [p for name in order for p in _records(grouped[name])]
    totals = Counter(p.kind for p in records)
    search = ('<form id="searchform" class="bar-form" role="search">'
              '<input id="search" type="search" placeholder="Search every record: a tracker '
              'or PR number, words of a title or its notes, a daemon, a tree path, a job...">'
              '<button class="search" type="submit">Search</button></form>')
    scripts = SEARCH
    boxes = ''
    if triage:
        action = 'triage' if triage == 'local' else triage
        boxes += (f'<form id="triageform" class="bar-form" action="{_e(action)}" method="get"'
                  + (' target="_blank"' if triage != 'local' else '') + '>'
                  '<input id="run" name="run" type="text" required placeholder="Triage a run: '
                  'a QA tracker issue, a pulpito run or branch URL, or a run\'s name">'
                  '<button class="triage" type="submit">Triage run</button></form>'
                  '<div id="triage-note">' +
                  ('It is looked at first from pulpito alone, in seconds: its jobs, and its '
                   'failures compared with main and the records. Deep triage reads the '
                   'failed jobs\' logs.' if triage == 'local' else
                   'GitHub Actions triages it, by the tree and the records, with no AI.') +
                  '</div>')
        from .runpage import SECTIONS
        sections = json.dumps([[key, title, colour] for key, title, colour, _ in SECTIONS])
        scripts += (f'var SECTIONS = {sections}; var ICONS = {json.dumps(FAILURE_ICONS)};' +
                    TRIAGE_LOCAL if triage == 'local'
                    else TRIAGE_ACTIONS)
    if triage == 'local':
        boxes = '<div id="proposal"></div>' + boxes
        scripts += PROPOSAL
    body = (f'<div class="boxes">{boxes}</div>' +
            _triaged(runs, always=triage == 'local', local=triage == 'local') +
            '<h2 id="known">Known problems</h2>' + search + '<div id="results"></div>'
            '<div id="overview"><div class="totals">' +
            f'<div><div class="big">{len(records)}</div><div class="muted">records</div></div>'
            f'<div><div class="big">{len(order)}</div><div class="muted">suites</div></div>' +
            ''.join(f'<div><div class="big" style="color:{KIND_COLOURS[k]}">{totals[k]}</div>'
                    f'<div class="muted">{k}</div></div>' for k in db.KINDS) +
            '</div><div class="cards">' +
            ''.join(_card(name, grouped[name]) for name in order) + '</div></div>')
    heading = ('<h1>Known problems and runs</h1><p>The records of the library, by the '
               'suite whose runs they were seen in. Choose a suite to see its records, '
               'search them all' + (', or triage a run' if triage else '') + '.</p>')
    return _page('qa_triage: known problems', heading, body, note, scripts,
                 scripts=[RECORDS_JS], active='overview')


def _row(problem, home_suite, source):
    record = f'<a href="{_e(problem.tracker)}">{_e(problem.label)}</a>'
    if problem.source and source:
        record += (f'<br><a class="muted" href="{_e(source)}/'
                   f'{_e(os.path.basename(problem.source))}">yaml</a>')
    title = _e(problem.title)
    if problem.notes.strip():
        title = f'<details><summary>{title}</summary><pre>{_e(problem.notes.strip())}</pre></details>'
    daemon = problem.facts.get('daemon_type')
    fixes = '<br>'.join(
        f'<a href="{_e(fix.pr)}">{_e(fix.branch)}</a>' +
        (f' <code>{_e(fix.fixed_in)}</code>' if fix.fixed_in else '') for fix in problem.fixes)
    others = ', '.join(f'{_e(name)} {n}' for name, n in sorted(suites(problem).items())
                       if name != home_suite)
    jobs = f'{len(problem.examples)}' + (f'<br><span class="muted">also {others}</span>'
                                         if others else '')
    return (f'<tr id="r-{_e(problem.id)}"><td class="nowrap">{record}</td><td>{title}</td>'
            f'<td><code>{"<br>".join(_e(t) for t in problem.trees)}</code></td>'
            f'<td>{_e(_pattern(daemon)) if daemon else ""}</td><td>{fixes}</td>'
            f'<td class="n">{jobs}</td><td class="nowrap">{_e(last_seen(problem))}</td></tr>')


HEADER = ('<thead><tr><th>Record</th><th>Title (click for notes)</th><th>In the tree</th>'
          '<th>Daemon</th><th>Fixed by</th><th>Jobs</th><th>Last seen</th></tr></thead>')


def suite_page(name, kinds, note, source=SOURCE):
    """A suite's page: its records by kind and place in the tree."""
    sections, toc = [], []
    for kind in db.KINDS:
        branches = kinds.get(kind)
        if not branches:
            continue
        anchor = f'{kind}'
        toc.append([f'<a href="#{anchor}" style="color:{KIND_COLOURS[kind]}"><b>{kind}</b> '
                    f'{sum(map(len, branches.values()))}</a>:'])
        sections.append(f'<h2 class="kind" id="{anchor}" style="color:{KIND_COLOURS[kind]}">'
                        f'{_e(KIND_TITLES[kind])} ({sum(map(len, branches.values()))})</h2>')
        for where in sorted(branches, key=lambda b: (b == NO_TREE, -len(branches[b]), b)):
            found = branches[where]
            tag = f'{kind}-{page_of(where)[:-5]}'
            toc[-1].append(f'<a href="#{tag}">{_e(where)} {len(found)}</a>')
            sections.append(f'<section class="branch"><h3 id="{tag}">{_e(kind)} / {_e(where)} '
                            f'({len(found)})</h3><table>{HEADER}<tbody>' +
                            ''.join(_row(p, name, source) for p in found) +
                            '</tbody></table></section>')
    body = (f'<p><a href="index.html">&larr; All suites</a> &middot; '
            f'<a href="index.html">Search every record</a></p>'
            f'{_bar(kinds)}{_legend(kinds)}<nav class="toc">'
            + ''.join(f'<div>{" ".join(line)}</div>' for line in toc) + '</nav>'
            '<input id="filter" type="search" placeholder="Filter: words of a title, '
            'issue, daemon, tree path, PR...">' + ''.join(sections))
    heading = (f'<h1><a href="index.html#known">Known problems</a> / {_e(name)}</h1>'
               f'<p>{count(kinds)} {"record" if count(kinds) == 1 else "records"} whose '
               f'example jobs ran mostly in {_e(name)} runs.</p>')
    return _page(f'{name}: qa_triage known problems', heading, body, note, FILTER,
                 active='known')


RECORDS_JS = 'records.js'


def search_data(problems):
    """What the home page's search looks in, for each record: as a list for
    RECORDS, with the page and row each one is listed on."""
    data = []
    for problem in problems:
        daemon = problem.facts.get('daemon_type')
        item = {
            'id': problem.id, 'label': problem.label, 'link': problem.tracker,
            'title': problem.title, 'notes': problem.notes.strip(),
            'suite': suite(problem), 'kind': problem.kind, 'tree': list(problem.trees),
            'daemon': _pattern(daemon) if daemon else '', 'last': last_seen(problem),
            'page': f'{page_of(suite(problem))}#r-{problem.id}'}
        # The rest of what the search looks in, which the page shows nowhere.
        item['more'] = [problem.id, *problem.examples, *problem.also,
                        *(fix.pr for fix in problem.fixes),
                        *(fix.fixed_in for fix in problem.fixes)]
        data.append(item)
    return sorted(data, key=lambda item: item['id'])


def records_js(problems):
    text = json.dumps(search_data(problems), ensure_ascii=False, separators=(',', ':'))
    return 'var RECORDS = ' + text.replace('</', '<\\/') + ';\n'


def write(problems, out, source=SOURCE, when=None, triage=None, runs=()):
    """Write the site into out: index.html, a page for each suite, records.js, which
    the home page searches, and in runs/ a page for each run triaged (runs: the
    (run, the entries of its results.json, {status: how many jobs} or None, whether its
    logs were read) for each). triage is as home takes it.
    Its files, the home page first."""
    from . import runpage
    when = when or datetime.datetime.now(datetime.timezone.utc)
    note = (f'Made by qa_triage index from {len(problems)} problem records, '
            f'{when:%Y-%m-%d %H:%M} UTC. A record is listed under the suite most of its '
            'example jobs ran. "Jobs" counts its example jobs, and "Last seen" is the day '
            'of the newest.')
    run_pages = {}
    for run, results, statuses, deep in runs:
        name = f'runs/{runpage.page_name(run)}'
        run_pages[name] = (run, runpage.render(results, problems, note, statuses, run,
                                               editable=triage == 'local'),
                           runpage.summary(results), statuses, deep)
    listed = runpage.listing([(run, page, counts, statuses, deep)
                              for page, (run, _, counts, statuses, deep) in run_pages.items()])
    grouped, order = group(problems)
    pages = {'index.html': home(grouped, order, note, triage, listed)}
    pages.update({page_of(name): suite_page(name, grouped[name], note, source)
                  for name in order})
    pages[RECORDS_JS] = records_js(problems)
    pages.update({name: text for name, (_, text, *_) in run_pages.items()})
    for name, text in pages.items():
        path = os.path.join(out, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + '.new', 'w') as f:
            f.write(text)
        os.replace(path + '.new', path)
    return [os.path.join(out, name) for name in pages]
