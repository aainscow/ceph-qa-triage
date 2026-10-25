"""qa_triage: find the known problems among a teuthology run's failures."""

import argparse
import getpass
import glob
import json
import os
import sys
import urllib.error
from collections import defaultdict

import yaml

from . import config, db, mcp, report
from .agents import PROVIDERS, SPECS, JudgeError, make_agent, make_judge
from .checkout import CheckoutError, check_out, versions, worktree
from .fingerprint import fingerprint
from .graph import Triage, describe, misses, placed
from .learn import Doubt, learn_from_run, load_corpus, load_labels
from .sources import (TRACKER, ArchiveError, Job, find_qa_tracker, job_files, job_name,
                      list_jobs, parse_archive, pr_numbers, run_name, tracker_issue,
                      tracker_search)


def files_of(args, job):
    return job_files(job, args.archive, args.cache)


def source_of(args):
    """What gives the analyst the source a job ran, from a worktree of the clone."""
    return lambda files, say: check_out(files, args.git, args.worktrees, say)


def err(line):
    print(line, file=sys.stderr, flush=True)


def batch_prs(args, jobs):
    """The PRs under test, from the run's QA tracker; and a line for the report."""
    if args.qa_tracker == 'none' or not jobs:
        return set(), []
    try:
        if args.qa_tracker:
            issue = tracker_issue(args.qa_tracker)
        else:
            config = files_of(args, jobs[0]).text('orig.config.yaml')
            branch = (yaml.safe_load(config) or {}).get('branch', '')
            issue = find_qa_tracker(branch)
            if not issue:
                print(f'No QA tracker found for {branch}; name it with --qa-tracker',
                      file=sys.stderr)
                return set(), []
    except urllib.error.URLError as e:
        print(f'Could not read the QA tracker: {e}', file=sys.stderr)
        return set(), []
    prs = pr_numbers(issue)
    line = (f'QA tracker {TRACKER}/issues/{issue["id"]}, PRs under test: ' +
            ', '.join(f'#{n}' for n in sorted(prs, key=int)))
    print(line, file=sys.stderr)
    return prs, [line, '']


def judge_refs(args):
    """The agents of the judge's cascade, as given."""
    spec, agents = args.judge, args.settings['agents']
    if not spec or spec == 'none':
        return []
    if isinstance(spec, list):
        return spec
    return [spec] if spec.startswith('cmd:') or spec in agents else spec.split(',')


def make_analyst(args):
    """The analyst, which reads the evidence files itself: --analyst, or the
    config's, or else the last of the judge's agents. None for none."""
    ref = args.analyst or (judge_refs(args) or [None])[-1]
    if not ref or ref == 'none':
        return None
    if ',' in ref and not ref.startswith('cmd:') and ref not in args.settings['agents']:
        raise ValueError('the analyst is one agent, not a cascade')
    return make_agent(ref, args.settings['agents'], files=True)


def judge_unplaced(triage, results, files, judge):
    """Judge one job of each group of jobs that no record placed, grouped by
    failure reason."""
    groups = defaultdict(list)
    for r in results:
        if r.path[-1] == 'agent':
            groups[fingerprint(r.job)].append(r)
    for group in groups.values():
        if not judge:
            for r in group:
                r.group = group[0].job.id
            continue
        triage.judge = judge
        triage.judge_group(group, files[group[0].job.id])
        triage.judge = None
        print(f'{",".join(r.job.id for r in group)} judged {group[0].verdict} '
              f'{group[0].problem.id if group[0].problem else ""}',
              file=sys.stderr, flush=True)


def retriage(triage, results, files, judge):
    """Triage the jobs again with the records a run learned. The jobs the
    checks place now get their new results; the others keep the judge's."""
    again, unplaced = [], []
    for old in results:
        r = triage.run(old.job, files[old.job.id])
        if r.path[-1] != 'agent':
            if 'agent' in old.path:
                r.notes.append('placed by what the records learned from this run')
            again.append(r)
        elif 'agent' in old.path:
            again.append(old)
        else:
            again.append(r)
            unplaced.append(r)
    judge_unplaced(triage, unplaced, files, judge)
    return again


def cmd_run(args, problems):
    run = run_name(args.run)
    statuses = args.status.split(',')
    jobs = [j for j in list_jobs(run) if j.status in statuses]
    if args.jobs:
        wanted = set(args.jobs.split(','))
        jobs = [j for j in jobs if j.id in wanted]
    out = args.out or os.path.join('triage', run)
    try:
        judge = make_judge(args.judge, args.settings['agents'])
        analyst = make_analyst(args) if judge else None
    except ValueError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    prs, header = batch_prs(args, jobs)
    triage = Triage(problems, deep=args.deep, git_dir=args.git,
                    workdir=os.path.join(out, 'judge'), batch_prs=prs)
    results, files = [], {}
    for job in jobs:
        files[job.id] = files_of(args, job)
        r = triage.run(job, files[job.id])
        print(f'{job.id} {r.verdict:<18} {r.problem.id if r.problem else ""}',
              file=sys.stderr, flush=True)
        results.append(r)

    judge_unplaced(triage, results, files, judge)

    if analyst:
        def files_for(job):
            if job.run == run and job.id in files:
                return files[job.id]
            return files_of(args, job)

        def jobs_for(name):
            if name not in runs:
                try:
                    runs[name] = {j.id: j for j in list_jobs(name)}
                except urllib.error.URLError:
                    runs[name] = {}
            return runs[name]

        runs = {run: {j.id: j for j in jobs}}
        patterns = args.corpus or [os.path.join(os.path.dirname(out) or '.', '*',
                                                'results.json')]
        earlier = sorted({path for pattern in patterns for path in glob.glob(pattern)})
        corpus = [j for j in load_corpus(earlier) if j.run != run] + jobs
        learned = learn_from_run(results, files_for, jobs_for, args.problems, args.labels,
                                 analyst, os.path.join(out, 'learn'), tracker_issue,
                                 tracker_search, corpus, args.learn_max, say=err,
                                 source=source_of(args))
        if learned:
            header += [f'What the records learned from this run ({analyst.name}); the '
                       f'changes are in {args.problems} and {args.labels}:', '',
                       *[f'- {line}' for line in learned], '']
            triage.problems = db.load(args.problems)
            results = retriage(triage, results, files, judge)
    summary = report.write(out, run, results, header=header)
    print(f'{len(results)} jobs: {summary}\nReport: {out}/report.md\nDrafts: {out}/drafts/')
    return 0


def cmd_verify(args, problems):
    """Check that each record still matches every one of its example jobs."""
    failed = 0
    runs = {}
    for p in problems:
        if args.ids and p.id not in args.ids:
            continue
        if not p.examples:
            print(f'{p.id}: no examples to verify')
        for example in p.examples:
            run, _, jid = example.rpartition('/')
            if run not in runs:
                runs[run] = {j.id: j for j in list_jobs(run)}
            job = runs[run].get(jid, Job(run, jid, '', '', ''))
            r = Triage([p], deep=args.deep).run(job, files_of(args, job))
            ok = r.problem is p
            failed += not ok
            print(f'{p.id} {example}: {"ok" if ok else "FAILED"} ({" -> ".join(r.path)})')
            if not ok:
                print(''.join(f'    {line}\n' for line in misses(p, r)), end='')
    for job, expected, who in load_labels(args.labels):
        if args.ids and expected not in args.ids:
            continue
        r = Triage(problems, deep=args.deep).run(job, files_of(args, job))
        ok = placed(r) == expected
        failed += not ok
        print(f'{expected or "no record"} {job.path} ({who}): {"ok" if ok else "FAILED"} '
              f'({describe(r)})')
    return 1 if failed else 0


def cmd_doubt(args, problems):
    """Question the result for a job: an agent finds the cause, and fixes the
    records if the result was wrong."""
    args.corpus = args.corpus or [os.path.join('triage', '*', 'results.json')]
    try:
        run, jid = job_name(args.job)
    except ValueError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    runs, archives = {}, {}

    def jobs_for(run):
        if run not in runs:
            try:
                runs[run] = {j.id: j for j in list_jobs(run)}
            except urllib.error.URLError:
                runs[run] = {}
        return runs[run]

    def files_for(job):
        if job.path not in archives:
            archives[job.path] = files_of(args, job)
        return archives[job.path]

    job = jobs_for(run).get(jid)
    if not job:
        print(f'error: pulpito has no job {jid} in {run}', file=sys.stderr)
        return 2
    recorded = None
    results = args.results or os.path.join('triage', run, 'results.json')
    if os.path.exists(results):
        with open(results) as f:
            entry = next((e for e in json.load(f) if e['job'] == jid), None)
        if entry:
            recorded = {k: entry[k] for k in ('verdict', 'problem', 'path', 'notes')}
            if entry.get('judge'):
                recorded['judge'] = {k: entry['judge'].get(k)
                                     for k in ('judge', 'verdict', 'problem', 'summary')}
    try:
        analyst = make_analyst(args)
    except ValueError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    if not analyst:
        print('error: no analyst: give --analyst, or set analyst in a config file (see '
              'examples/)', file=sys.stderr)
        return 2
    doubt = Doubt(job, files_for(job), args.problems, args.labels, analyst,
                  args.out or os.path.join('triage', run, f'doubt-{jid}'),
                  files_for, jobs_for, tracker_issue, expected=args.says, why=args.why,
                  by=args.by, recorded=recorded,
                  corpus=load_corpus(sorted({path for pattern in args.corpus
                                             for path in glob.glob(pattern)})),
                  interactive=args.interactive, write=not args.dry_run,
                  search=tracker_search, source=source_of(args))
    try:
        settled = doubt.run()
    except JudgeError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    if doubt.cost() is not None:
        print(f'{analyst.name}: {len(doubt.costs)} turns, cost {doubt.cost():.4f} in its '
              'own unit')
    print(f'Analysis: {doubt.workdir}/analysis.md')
    return 0 if settled else 1


def cmd_checkout(args, problems):
    """Check out the source a job ran, or the jobs of a run, in worktrees of the
    ceph clone; print where."""
    if not args.git:
        err('error: no ceph clone to check out from: set git in a config file')
        return 2
    try:
        run, jid = job_name(args.job)
        jobs = [Job(run, jid, '', '', '')]
    except ValueError:
        jobs = list_jobs(run_name(args.job))
    for job in jobs:
        found = versions(files_of(args, job))
        if found:
            break
    else:
        err(f'error: no config of {args.job} names the commit it ran')
        return 1
    for name, (sha1, url) in found.items():
        try:
            print(f'{name}: {worktree(args.git, sha1, url, args.worktrees, err)}')
        except CheckoutError as e:
            err(f'error: {e}')
            return 1
    return 0


def cmd_lint(args, problems):
    print(f'{len(problems)} problem records in {args.problems} are valid')
    return 0


def cmd_config(args, problems):
    """Show the settings, where they came from, and the agents they give."""
    print('# config files read: ' + (', '.join(args.config_files) or 'none'))
    settings = dict(args.settings, judge=args.judge, analyst=args.analyst)
    print(yaml.safe_dump(settings, sort_keys=False, width=1000), end='')
    try:
        judge = make_judge(args.judge, args.settings['agents'])
        analyst = make_analyst(args)
    except ValueError as e:
        print(f'# error: {e}')
        return 2
    print(f'# judge: {judge.name if judge else "none"}')
    print(f'# analyst: {analyst.name if analyst else "none"}')
    print(f'# providers: {", ".join(PROVIDERS)}')
    return 0


def cmd_mcp(args, problems):
    mcp.serve(args.directory)
    return 0


# Settings that options of the same name override; None means not given.
OPTIONS = ('problems', 'labels', 'archive', 'cache', 'git', 'worktrees', 'deep', 'corpus',
           'judge', 'analyst', 'learn_max')


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog='qa_triage', description=__doc__,
        epilog='Settings come from config files (see examples/), and options override '
               'them. Agents: an agent named in the config, or ' + SPECS + '.')
    parser.add_argument('--config', action='append',
                        help='a config file to read instead of ~/.config/qa_triage/'
                             'config.yaml and ./qa_triage.yaml; can be given more than once '
                             '(default: $QA_TRIAGE_CONFIG, if set)')
    parser.add_argument('--set', action='append', default=[], metavar='KEY=VALUE',
                        help='override a setting, e.g. --set agents.gemma.url=http://h:11434 '
                             'or --set "judge=[gemma, haiku]"; the value is YAML')
    parser.add_argument('--problems', help='the problem database directory')
    parser.add_argument('--archive',
                        help='where the job files are: an ssh host that has the archive '
                             'and the directory of the runs there (default: trial200:/a), '
                             'or https to download them from qa-proxy')
    parser.add_argument('--cache', help='where downloaded job files are kept')
    parser.add_argument('--labels', help='the settled jobs, which every change to the '
                                         'records is checked against')
    sub = parser.add_subparsers(dest='command', required=True)

    p = sub.add_parser('run', help='triage the failed jobs of a run, and learn from them')
    p.add_argument('run', help='run name, or a pulpito or qa-proxy URL of the run')
    p.add_argument('--jobs', help='comma-separated job ids (default: all failed and dead)')
    p.add_argument('--status', default='fail,dead', help='job statuses to triage')
    p.add_argument('--judge',
                   help='the agent for the jobs the checks cannot place, or several '
                        'separated by commas, each asked only if the one before is '
                        'unsure; none for no AI (default: none)')
    p.add_argument('--analyst',
                   help='the agent that then changes the records, so that the checks '
                        'place jobs like those by themselves; none to learn nothing '
                        '(default: the last of the judge\'s agents)')
    p.add_argument('--learn-max', type=int,
                   help='the most groups of jobs to learn from in one run (default: 5)')
    p.add_argument('--deep', action='store_true', default=None,
                   help='also run the records\' deep checks (big daemon logs)')
    p.add_argument('--git', help='a ceph git clone, to tell whether fixes are in a build')
    p.add_argument('--qa-tracker',
                   help='the QA tracker issue (number or URL) that lists the PRs under '
                        'test, or "none" (default: look it up by the run\'s branch)')
    p.add_argument('--corpus', action='append',
                   help='as for doubt (default: the results.json files next to --out)')
    p.add_argument('--out', help='output directory (default: triage/<run>)')
    p.set_defaults(func=cmd_run)

    p = sub.add_parser('verify', help='check records against their example jobs and '
                                      'the settled jobs')
    p.add_argument('ids', nargs='*', help='problem ids (default: all)')
    p.add_argument('--deep', action='store_true', default=None,
                   help='also run the deep checks')
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser('doubt', help='question the result for a job: an agent finds '
                                     'the cause, and fixes the records if it was wrong')
    p.add_argument('job', help='<run>/<job>, or a pulpito or qa-proxy URL of the job')
    p.add_argument('--says', help='the answer you expect: a problem id (its tracker '
                                  'number), or "new" for none')
    p.add_argument('--why', default='', help='why you doubt the result')
    p.add_argument('--by', default=getpass.getuser(),
                   help='who doubts it, a person or an agent (default: %(default)s)')
    p.add_argument('--analyst',
                   help='the agent that finds the cause; it reads the evidence files '
                        '(default: the config\'s analyst, or else the last of its judge\'s '
                        'agents)')
    p.add_argument('-i', '--interactive', action='store_true',
                   help='discuss each answer with the analyst before accepting it')
    p.add_argument('--dry-run', action='store_true',
                   help='write no records or labels')
    p.add_argument('--results', help='the run\'s results.json (default: '
                                     'triage/<run>/results.json, if it exists)')
    p.add_argument('--corpus', action='append',
                   help='a glob of results.json files of earlier triage runs, whose jobs '
                        'a change must not claim unless they failed the same way; can be '
                        'given more than once (default: triage/*/results.json)')
    p.add_argument('--out', help='evidence directory (default: triage/<run>/doubt-<job>)')
    p.set_defaults(func=cmd_doubt)

    p = sub.add_parser('checkout', help='check out the source a job ran in a worktree '
                                        'of the ceph clone, and print where')
    p.add_argument('job', help='<run>/<job> or <run>, or a pulpito or qa-proxy URL')
    p.set_defaults(func=cmd_checkout)

    p = sub.add_parser('lint', help='validate the problem records')
    p.set_defaults(func=cmd_lint)

    p = sub.add_parser('config', help='show the settings, the config files they came '
                                      'from, and the judge and analyst they give')
    p.add_argument('--judge', help='as for run')
    p.add_argument('--analyst', help='as for run')
    p.set_defaults(func=cmd_config)

    p = sub.add_parser('mcp', help='serve the read-only evidence tools over MCP on stdin '
                                   'and stdout, for agents such as goose')
    p.add_argument('directory', help='the evidence directory')
    p.set_defaults(func=cmd_mcp)

    args = parser.parse_args(argv)
    if args.command == 'mcp':
        return cmd_mcp(args, None)
    try:
        args.settings, args.config_files = config.load(args.config, args.set)
    except (ValueError, OSError, yaml.YAMLError) as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    for key in OPTIONS:
        if getattr(args, key, None) is None:
            setattr(args, key, args.settings[key])
    if args.command == 'config':
        return cmd_config(args, None)
    try:
        if args.archive != 'https':
            parse_archive(args.archive)
        problems = db.load(args.problems)
    except ValueError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    try:
        return args.func(args, problems)
    except ArchiveError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
