"""The library and the runs triaged on this computer, as one SQLite database, to query
and count them by suite, kind, tree, daemon, fix, run or job.

The YAML files stay what everyone changes and reviews: the records (problems/, in a
folder for each suite), the settled jobs (labels/) and the memory. The database is
made from them, and from the runs triaged here (their results.json, and the marks
people gave their failures on serve's pages), each time it is asked for: it is this
computer's, in the cache, and never committed.

Its tables:

- records: one row a record: id, label (TR 76295, PR 68305), title, kind, suite (the
  one most of its example jobs ran), folder (its folder of problems/), file, tracker,
  daemon, tree (its places in the tree, a line each), notes, examples (how many),
  fixes (how many), last_seen (the day of its newest example);
- record_suites: record, suite, jobs: every suite a record's example jobs ran;
- examples: record, run, job, suite, day;
- fixes: record, pr, branch, fixed_in;
- also: record, other: the issues a record lists under also;
- settled: run, job, problem, by_whom, why, what (known, new or regression, of a
  mark), suite, day: the jobs people settled, from labels/;
- memory: run, signature, problem, jobs;
- runs: run, suite, day, jobs (failed or dead, triaged), triaged (deep or quick);
- results: run, job, status, verdict, problem, sure, description, reason, mark (what
  a person said it is, if they did), suite, day;
- marks: run, job, what, by_whom, note, links, at."""

import json
import os
import re
import sqlite3

import yaml

from . import db, marks
from .score import suite_of

FILE = 'library.sqlite'
DAY = re.compile(r'-(\d{4}-\d\d-\d\d)_\d\d[:_]\d\d[:_]\d\d-')

SCHEMA = """
CREATE TABLE records (id TEXT PRIMARY KEY, label TEXT, title TEXT, kind TEXT, suite TEXT,
    folder TEXT, file TEXT, tracker TEXT, daemon TEXT, tree TEXT, notes TEXT,
    examples INTEGER, fixes INTEGER, last_seen TEXT);
CREATE TABLE record_suites (record TEXT, suite TEXT, jobs INTEGER);
CREATE TABLE examples (record TEXT, run TEXT, job TEXT, suite TEXT, day TEXT);
CREATE TABLE fixes (record TEXT, pr TEXT, branch TEXT, fixed_in TEXT);
CREATE TABLE also (record TEXT, other TEXT);
CREATE TABLE settled (run TEXT, job TEXT, problem TEXT, by_whom TEXT, why TEXT, what TEXT,
    suite TEXT, day TEXT);
CREATE TABLE memory (run TEXT, signature TEXT, problem TEXT, jobs INTEGER);
CREATE TABLE runs (run TEXT PRIMARY KEY, suite TEXT, day TEXT, jobs INTEGER, triaged TEXT);
CREATE TABLE results (run TEXT, job TEXT, status TEXT, verdict TEXT, problem TEXT,
    sure TEXT, description TEXT, reason TEXT, mark TEXT, suite TEXT, day TEXT);
CREATE TABLE marks (run TEXT, job TEXT, what TEXT, by_whom TEXT, note TEXT, links TEXT,
    at TEXT);
CREATE INDEX examples_record ON examples (record);
CREATE INDEX examples_run ON examples (run);
CREATE INDEX results_problem ON results (problem);
CREATE INDEX settled_problem ON settled (problem);
CREATE VIEW suites AS
    SELECT suite, COUNT(*) AS records,
           SUM(kind = 'product') AS product, SUM(kind = 'test') AS test,
           SUM(kind = 'infra') AS infra, SUM(fixes > 0) AS with_a_fix,
           MAX(last_seen) AS last_seen
    FROM records GROUP BY suite ORDER BY records DESC;
"""


def day_of(run):
    found = DAY.search(run or '')
    return found.group(1) if found else None


def _yaml_files(directory):
    if not directory or not os.path.isdir(directory):
        return
    for name in sorted(os.listdir(directory)):
        if not name.endswith('.yaml'):
            continue
        try:
            with open(os.path.join(directory, name)) as f:
                data = yaml.safe_load(f)
        except (OSError, yaml.YAMLError):
            continue
        if isinstance(data, dict):
            yield data


def _load_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def build(path, problems, problems_dir=None, labels_dir=None, memory_dir=None,
          runs_dir=None):
    """Make the database at path again, from the records problems (loaded from
    problems_dir), the settled jobs in labels_dir, the memory in memory_dir and the
    runs triaged in runs_dir. {table: rows}."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    new = path + '.new'
    if os.path.exists(new):
        os.remove(new)
    con = sqlite3.connect(new)
    try:
        con.executescript(SCHEMA)
        _records(con, problems, problems_dir)
        _settled(con, labels_dir)
        _memory(con, memory_dir)
        _runs(con, runs_dir)
        con.commit()
        counts = {table: con.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                  for table in ('records', 'examples', 'fixes', 'settled', 'memory', 'runs',
                                'results', 'marks')}
    finally:
        con.close()
    os.replace(new, path)
    return counts


def _records(con, problems, problems_dir):
    for p in problems:
        days = [d for d in (day_of(e.split('/')[0]) for e in p.examples) if d]
        folder = os.path.basename(os.path.dirname(p.source)) if p.source else ''
        con.execute('INSERT INTO records VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (
            p.id, p.label, p.title, p.kind, db.suite(p) or db.NO_SUITE,
            folder if problems_dir and folder != os.path.basename(problems_dir) else '',
            db.where(problems_dir, p) if problems_dir and p.source else p.source,
            p.tracker, str(p.facts.get('daemon_type') or ''), '\n'.join(p.trees),
            p.notes, len(p.examples), len(p.fixes), max(days, default=None)))
        for suite, jobs in sorted(db.suites(p).items()):
            con.execute('INSERT INTO record_suites VALUES (?,?,?)', (p.id, suite, jobs))
        for example in p.examples:
            run, _, job = example.rpartition('/')
            con.execute('INSERT INTO examples VALUES (?,?,?,?,?)',
                        (p.id, run, job, suite_of(run), day_of(run)))
        for fix in p.fixes:
            con.execute('INSERT INTO fixes VALUES (?,?,?,?)',
                        (p.id, fix.pr, fix.branch, fix.fixed_in))
        for other in p.also:
            con.execute('INSERT INTO also VALUES (?,?)', (p.id, str(other)))


def _settled(con, labels_dir):
    for data in _yaml_files(labels_dir):
        run = data.get('run')
        if not isinstance(run, str) or not isinstance(data.get('jobs'), dict):
            continue
        for job, e in data['jobs'].items():
            if not isinstance(e, dict):
                continue
            problem = e.get('problem')
            con.execute('INSERT INTO settled VALUES (?,?,?,?,?,?,?,?)', (
                run, str(job), None if problem is None else str(problem),
                str(e.get('by') or ''), str(e.get('why') or ''), e.get('what'),
                suite_of(run), day_of(run)))


def _memory(con, memory_dir):
    for data in _yaml_files(memory_dir):
        run, signatures = data.get('run'), data.get('signatures')
        if not isinstance(run, str) or not isinstance(signatures, dict):
            continue
        for signature, found in signatures.items():
            for problem, jobs in (found or {}).items():
                con.execute('INSERT INTO memory VALUES (?,?,?,?)',
                            (run, str(signature), str(problem), int(jobs or 0)))


def _runs(con, runs_dir):
    if not runs_dir or not os.path.isdir(runs_dir):
        return
    for run in sorted(os.listdir(runs_dir)):
        folder = os.path.join(runs_dir, run)
        results = _load_json(os.path.join(folder, 'results.json'))
        triaged = 'deep'
        if results is None:
            results = (_load_json(os.path.join(folder, 'quick.json')) or {}).get('entries')
            triaged = 'quick'
        if not isinstance(results, list):
            continue
        said = marks.load(folder)
        con.execute('INSERT OR REPLACE INTO runs VALUES (?,?,?,?,?)',
                    (run, suite_of(run), day_of(run), len(results), triaged))
        for e in results:
            job = str(e.get('job'))
            mark = said.get(job) or {}
            con.execute('INSERT INTO results VALUES (?,?,?,?,?,?,?,?,?,?,?)', (
                run, job, e.get('status'), e.get('verdict'), e.get('problem'),
                None if e.get('sure') is None else str(e.get('sure')),
                e.get('description'), str(e.get('reason') or ''), mark.get('what'),
                suite_of(run), day_of(run)))
        for job, mark in sorted(said.items()):
            con.execute('INSERT INTO marks VALUES (?,?,?,?,?,?,?)', (
                run, job, mark.get('what'), mark.get('by'), mark.get('note'),
                '\n'.join(link.get('url', '') for link in mark.get('links') or []),
                mark.get('when')))


def query(path, sql):
    """(column names, rows) of sql, read only, on the database at path."""
    con = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    try:
        cur = con.execute(sql)
        return [d[0] for d in cur.description or ()], cur.fetchall()
    finally:
        con.close()


def table(columns, rows, most=60):
    """rows under columns, in lines of text, each cell cut to most characters."""
    def cell(v):
        text = '' if v is None else ' '.join(str(v).split())
        return text if len(text) <= most else text[:most - 1] + '…'
    cells = [[cell(c) for c in columns]] + [[cell(v) for v in row] for row in rows]
    widths = [max(len(r[i]) for r in cells) for i in range(len(columns))]
    lines = ['  '.join(c.ljust(w) for c, w in zip(r, widths)).rstrip() for r in cells]
    lines.insert(1, '  '.join('-' * w for w in widths))
    return lines
