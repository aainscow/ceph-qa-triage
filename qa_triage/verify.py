"""Checks of the library as it is. lint reads only the library, as a change to it is
checked before it is merged: its records, its nodes, its settled jobs and its
memory. The others check a record, a settled job or a node against a job it was
learned from, which they triage, reading its logs: qa_triage verify checks them all,
and pushing a change made here checks those it changes, once it is on a library it
was not made on.
"""

import os

import yaml

from . import db
from .graph import Triage, fits, placed
from .learn import load_paths, paths_dir, settled_right
from .tree import explain, learned


def lint(problems, nodes_dir, labels_dir, memory, problems_dir=None):
    """(what is wrong, in lines, [] if nothing is; what was read, in a line) of the
    library: the records problems, which loaded from problems_dir, the nodes in
    nodes_dir, the settled jobs in labels_dir and the memory in memory."""
    # A job may be settled in a record's issue, or in one a record lists under also,
    # which a job placed in the record is right for too.
    wrong, ids = [], {p.id for p in problems} | {str(a) for p in problems for a in p.also}
    # A record closed as a duplicate names the record it is a duplicate of.
    wrong += [f'problems/{line}' for line in db.duplicate_errors(problems)]
    if problems_dir:
        # Each record is in the folder of a suite its example jobs ran.
        for p, folders in db.misplaced(problems_dir, problems):
            wrong.append(f'problems/{db.where(problems_dir, p)}: keep it in the folder of a '
                         f'suite its example jobs ran: {", ".join(f"problems/{f}/" for f in folders)}'
                         f' (qa_triage lint --tidy moves it)')
    names = sorted(n for n in os.listdir(nodes_dir) if n.endswith('.py')) \
        if nodes_dir and os.path.isdir(nodes_dir) else []
    for name in names:
        with open(os.path.join(nodes_dir, name)) as f:
            code = f.read()
        try:
            with learned.trying({name: code}) as tried:
                wrong += [f'nodes/{name}: {line}' for f in tried
                          for line in db.examples_wrong(f.examples)]
        except learned.LearnedError as e:
            wrong.append(f'nodes/{e}' if str(e).startswith(name) else f'nodes/{name}: {e}')
    settled, settled_in = 0, {}
    for name, data in yaml_files(labels_dir, wrong, 'labels'):
        if not isinstance(data.get('run'), str) or not isinstance(data.get('jobs'), dict):
            wrong.append(f'labels/{name}: give run: <run> and jobs: {{<job>: {{problem: ...}}}}')
            continue
        for jid, e in data['jobs'].items():
            settled += 1
            problem = e.get('problem') if isinstance(e, dict) else None
            settled_in[f'{data["run"]}/{jid}'] = problem
            if not isinstance(e, dict) or (problem is not None and str(problem) not in ids):
                wrong.append(f'labels/{name}: job {jid} is settled in {problem}, which is '
                             'neither a record nor listed under a record\'s also' if isinstance(e, dict) else
                             f'labels/{name}: job {jid}: not a mapping')
    wrong += [f'problems/{line}' for line in db.adopts_errors(problems, settled_in)]
    remembered = 0
    for name, data in yaml_files(memory, wrong, 'memory'):
        signatures = data.get('signatures')
        if not isinstance(data.get('run'), str) or not isinstance(signatures, dict) or not all(
                isinstance(a, dict) and all(isinstance(n, int) for n in a.values())
                for a in signatures.values()):
            wrong.append(f'memory/{name}: give run: <run> and signatures: '
                         '{<signature>: {<issue>: <jobs>}}')
            continue
        remembered += 1
    return wrong, (f'{len(names)} node files, {settled} settled jobs and the memory of '
                   f'{remembered} runs')


def stale_paths(labels_dir):
    """The runs whose tree paths the library keeps were found by other tree code."""
    stale = []
    if labels_dir:
        load_paths(paths_dir(labels_dir), stale)
    return stale


def yaml_files(directory, wrong, part):
    """(name, data) of each YAML file in directory that loads as a mapping; what does
    not is added to wrong."""
    if not directory or not os.path.isdir(directory):
        return
    for name in sorted(n for n in os.listdir(directory) if n.endswith('.yaml')):
        try:
            with open(os.path.join(directory, name)) as f:
                data = yaml.safe_load(f)
        except (OSError, yaml.YAMLError) as e:
            wrong.append(f'{part}/{name}: {e}')
            continue
        if isinstance(data, dict):
            yield name, data
        else:
            wrong.append(f'{part}/{name}: not a mapping')


def record(p, job, files, deep=None, problems=None):
    """(whether record p places its example job, the triage of it): with p alone; or,
    if it does not, and problems, all the records, are given, with them all, in a
    record that lists p's issue under also (via_also), as a lesson's checks count a
    record's example right."""
    r = Triage([p], deep=deep).run(job, files)
    if r.problem is p or not problems:
        return r.problem is p, r
    every = Triage(problems, deep=deep).run(job, files)
    return (True, every) if via_also(every, p.id) else (False, r)


def settled(problems, job, files, expected, who, deep=None):
    """(whether the records problems, and the tree, place the settled job where it was
    settled, in expected, None for no record, as a lesson's checks count it right
    (learn.settled_right): in that issue, or the original of a record closed as a
    duplicate; or, unless who settled it is a person, in a record that lists expected
    under also; the triage of it)."""
    r = Triage(problems, deep=deep).run(job, files)
    return settled_right(r, expected, who), r


def via_also(r, expected):
    """The id of the record r places its job in, when that is right only because the
    record lists expected under also (graph.fits); None if r places it in expected
    itself, or in the original of a record closed as a duplicate, or wrongly."""
    if not expected or not r.problem:
        return None
    expected = str(expected)
    if placed(r) == r.originals.get(expected, expected) or not fits(r, expected):
        return None
    return placed(r)


def node(f, path, job, files):
    """(whether the tree explains the example job of the learned nodes' file f, which
    its EXAMPLES say ends under path, there, conclusively, or, for a path that ends
    with ?, stops at exactly that path without an answer (db.takes), citing a line at
    each of f's nodes it passes; the tree's finding; the steps at f's nodes that cite
    none)."""
    finding = explain(job, files)
    uncited = [s for s in finding.uncited() if s.node in f.paths]
    return db.takes(finding, path) and not uncited, finding, uncited
