"""qa_triage: find the known problems among a teuthology run's failures.

qa_triage <a run's pulpito URL> reviews the run on a full screen. The tree and the
records triage its failed and dead jobs while it opens; the judge and the analyst are
asked only when you say so. Output is kept in the cache."""

import argparse
import concurrent.futures
import contextlib
import datetime
import getpass
import glob
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import textwrap
import threading
import urllib.error
import urllib.parse
from collections import defaultdict
from types import SimpleNamespace

import yaml

from triage_core import database, places, version

from . import (answers, approve, baseline, breadth, clean, config, db, duplicates, editor, hosts,
               index, mcp, memory, proposal, release, report, score, serve, setup, share, store,
               tui, verify, watch)
from .agents import (PROVIDERS, SPECS, JudgeError, each_at_once, make_agent, make_judge,
                     readable, units)
from .checkout import (CEPH_CI, CheckoutError, added, build_prs, check_out, fetch, fetch_all,
                       versions, worktree)
from .db import under
from .graph import FOUND, Triage, describe, fits, misses, placed, settled_note
from .learn import (Doubt, before_filed, by_person, canonical, history_of, learn_from_run,
                    load_corpus, load_history, load_labels, load_paths, original, paths_dir,
                    problem_id,
                    pull_numbers, save_label, save_paths, settled_by_people,
                    settled_should, unconfirmed_labels)
from . import review as review_mod
from .review import Review
from .sources import (SSH_AT_ONCE, UNREACHED, ArchiveError, Job,
                      authored_prs, build_version, check_archive, find_qa_tracker,
                      github_login, https_base,
                      issue_number, issue_runs, job_files, job_name, linked_prs, list_builds,
                      list_jobs, list_runs, local_dir, parse_archive, pr_commits, pr_files, pr_numbers,
                      pr_of_branch, pr_title, pull_request, reach, run_name, tracker_issue,
                      tag_date, tracker_issues, tracker_key, tracker_search,
                      use_tracker_key, github_token, use_github_key)
from .fixcheck import Lookups, parse_version
from .tree import NODES, explain, learned
from .tree.common import short


def files_of(args, job):
    return job_files(job, args.archive, args.cache)


def source_of(args):
    """What gives the analyst the source a job ran, from a worktree of the clone."""
    return lambda files, say: check_out(files, args.git, args.worktrees, say)


def search_originals(words, search=tracker_search, tracker=tracker_issue):
    """search's [(number, title)], each backport or duplicate given as the issue it
    is of, since that is the problem a job is placed in."""
    found = {}
    for number, title in search(words):
        first = canonical(number, tracker)
        if first != number:
            try:
                issue = tracker(first)
                title = (f'{issue["tracker"]["name"]} #{first} ({issue["status"]["name"]}): '
                         f'{issue["subject"]}')
            except (urllib.error.URLError, OSError, KeyError, ValueError):
                first = number
        found.setdefault(first, title)
    return list(found.items())


def err(line):
    print(line, file=sys.stderr, flush=True)


def quiet(line):
    pass


# How long a step that waits on another machine may take before it says so.
SLOW = 2


@contextlib.contextmanager
def slowly(what, say=err, after=SLOW):
    """Say what is being waited for if what is done inside takes longer than after
    seconds: so that waiting on a host, such as one only the VPN reaches, does not
    look like a hang. It gives the timer, for what asks the person something inside
    to cancel: else it is said after the question, as the person reads it."""
    timer = threading.Timer(after, say, [what])
    timer.daemon = True
    timer.start()
    try:
        yield timer
    finally:
        timer.cancel()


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
                print(f'No QA tracker found for {branch}. Use --qa-tracker to name it.',
                      file=sys.stderr)
                return set(), []
            # With its comments: its latest list of PRs may be in one.
            issue = tracker_issue(issue['id'])
    except urllib.error.URLError as e:
        print(f'Could not read the QA tracker: {e}', file=sys.stderr)
        return set(), []
    prs = pr_numbers(issue)
    line = (f'QA tracker {places.tracker()}/issues/{issue["id"]}, PRs under test: ' +
            ', '.join(f'#{n}' for n in sorted(prs, key=int)))
    (quiet if args.quiet else err)(line)
    lines = [line]
    if prs and not args.settings.get('git'):
        lines.append(NO_CLONE)
        (quiet if args.quiet else err)(NO_CLONE)
    return prs, lines + ['']


# Said where the PRs under test cannot be blamed, for want of a ceph clone.
NO_CLONE = ('PR blame is off: qa_triage is not in a ceph clone and the git setting is '
            'none, so the PRs under test cannot be checked against what each job ran. Run '
            'qa_triage from a ceph clone (as ceph\'s src/script/qa_triage/qa_triage.sh does), '
            'or set git to one.')


def judge_refs(args):
    """The agents of the judge's cascade, as given."""
    spec, agents = args.judge, args.settings['agents']
    if not spec or spec == 'none':
        return []
    if isinstance(spec, list):
        return spec
    return [spec] if spec.startswith('cmd:') or spec in agents else spec.split(',')


def make_analyst(args, fallback=False):
    """The analyst, which reads the evidence files itself: --analyst, or the
    config's; with fallback, else the last of the judge's agents. None for none."""
    ref = args.analyst or (fallback and (judge_refs(args) or [None])[-1])
    if not ref or ref == 'none':
        return None
    if ',' in ref and not ref.startswith('cmd:') and ref not in args.settings['agents']:
        raise ValueError('the analyst must be a single agent, not a cascade')
    return make_agent(ref, args.settings['agents'], files=True)


def judge_unplaced(triage, results, files, judge, say=err, at_once=1):
    """Judge one job of each group of jobs that the tree and the records could
    not decide, grouped by what the tree found; at_once groups at a time."""
    groups = defaultdict(list)
    for r in results:
        if r.path[-1] == 'agent':
            groups[r.signature].append(r)
    if not judge:
        for group in groups.values():
            for r in group:
                r.group = group[0].job.id
        return

    def judge_one(group):
        judging = triage.judging(judge)
        try:
            judging.judge_group(group, files[group[0].job.id])
        finally:
            triage.spent.extend(judging.spent)
        say(f'{",".join(r.job.id for r in group)} judged {group[0].verdict} '
            f'{group[0].problem.id if group[0].problem else ""}')

    each_at_once(judge_one, groups.values(), at_once)


def check_decided(triage, results, files, judge, say=err, at_once=1):
    """Ask the judge to check each group that the tree and the records decided, as
    the review's judge all does, at_once groups at a time: its answer is each job's
    opinion, and the verdicts stand."""
    def check_one(rs):
        judging = triage.judging(judge)
        try:
            judging.check_group(rs, files[rs[0].job.id])
        finally:
            triage.spent.extend(judging.spent)
        o = rs[0].opinion
        said = ('gave no answer' if not o else
                {True: 'agrees', None: 'is not sure'}.get(
                    o.get('agrees'), f'disagrees: it says {o.get("verdict")} '
                                     f'{o.get("problem") or ""}'.rstrip()))
        say(f'{",".join(r.job.id for r in rs)} {describe(rs[0])}: the judge {said}')

    each_at_once(check_one, [rs for _, rs in report.groups(results)
                             if rs[0].sure and not rs[0].agent], at_once)


def retriage(triage, results, files, judge, say=err, at_once=1):
    """Triage the jobs again with the tree and the records a run learned. The
    jobs they decide now get their new results; the others keep the judge's."""
    triage.findings = {}
    again, unplaced = [], []
    redone = triage_all(triage, [old.job for old in results], lambda job: files[job.id])
    for old, (_, _, r) in zip(results, redone):
        r.notes += [n for n in old.notes if n.startswith(FOUND)]
        r.analysis = r.analysis or old.analysis
        if r.path[-1] != 'agent':
            if 'agent' in old.path:
                r.notes.append('decided by what the tree and the records learned from '
                               'this run')
            again.append(r)
        elif 'agent' in old.path:
            again.append(old)
        else:
            again.append(r)
            unplaced.append(r)
    judge_unplaced(triage, unplaced, files, judge, say, at_once)
    return again


def load_known(path):
    """{job id: problem id} from a file of known answers, each a duplicate's or a
    backport's number replaced by the issue it names; {} for no file."""
    if not path:
        return {}
    with open(path) as f:
        known = {str(j): str(p) for j, p in (yaml.safe_load(f) or {}).items()}
    numbers = {p: canonical(p, tracker_issue) for p in set(known.values())}
    return {j: numbers[p] for j, p in known.items()}


# A run's name: who scheduled it and when, then its suite, branch and so on.
RUN_NAME = re.compile(r'[\w.+-]+-\d{4}-\d{2}-\d{2}_\d{2}:\d{2}:\d{2}-')


def the_run(arg, choose=None, say=err):
    """The run arg names: a run's name or URL, a branch, a pulpito page that lists
    runs, such as a branch's (https://pulpito.ceph.com/?branch=<branch>), or a
    tracker issue that points at runs. choose(runs) picks one of several, gives all
    of them as a list, or gives None."""
    if issue_number(arg):
        return run_of_issue(issue_number(arg), choose, say)
    branch = None
    if '://' not in arg and not RUN_NAME.match(run_name(arg)):
        # Not a run's name: a branch, whose runs pulpito lists.
        branch, arg = arg, f'{places.pulpito()}/?branch={urllib.parse.quote(arg)}'
    page = urllib.parse.urlparse(arg) if '://' in arg else None
    if not (page and page.query and not page.path.strip('/')):
        return run_name(arg)
    try:
        runs = list_runs(arg)
    except urllib.error.URLError as e:
        raise ValueError(f'cannot read {arg}: {e}') from e
    if len(runs) == 1:
        if branch:
            say(f'{branch}: {runs[0]}')
        return runs[0]
    chosen = choose(runs) if runs and choose else None
    if not chosen and branch and not runs:
        raise ValueError(f'{branch} is not a run name, and pulpito has no runs for a branch '
                         'with that name. Give a run name or URL, a branch, or a tracker '
                         'issue URL.')
    if not chosen:
        raise ValueError((f'branch {branch} has ' if branch else f'{arg} lists ') +
                         (f'{len(runs)} runs. Give one of them:\n  ' + '\n  '.join(runs)
                          if runs else 'no runs'))
    return chosen


def is_qa_tracker(number):
    """True if tracker issue number is a QA batch's, in the Ceph QA project."""
    try:
        return (tracker_issue(number).get('project') or {}).get('id') == places.qa_project()
    except (urllib.error.URLError, KeyError, ValueError):
        return False


def run_of_issue(number, choose=None, say=err):
    """The run tracker issue number is about: a QA batch's, the run of its branch,
    or, if that has none yet, of the branch before it; another issue's, the run it
    links to. choose(runs) picks one of several, or gives None."""
    try:
        issue = tracker_issue(number)
    except (urllib.error.URLError, KeyError, ValueError) as e:
        raise ValueError(f'cannot read tracker issue {number}: {e}') from e
    branches, linked = issue_runs(issue)
    for n, branch in enumerate(branches):
        try:
            runs = list_runs(f'{places.pulpito()}/?branch={urllib.parse.quote(branch)}')
        except urllib.error.URLError as e:
            raise ValueError(f'cannot read the runs of {branch} on pulpito: {e}') from e
        if runs:
            where = (f'its branch {branch}' if n == 0 else
                     f'{branch}, because {branches[0]} has no runs yet')
            break
    else:
        runs, where = linked, 'the runs it links to'
    if not runs:
        raise ValueError(f'tracker issue {number} points at no run: it names no branch with '
                         'runs on pulpito and links to no run')
    run = runs[0] if len(runs) == 1 else choose(runs) if choose else None
    if not run:
        raise ValueError(f'tracker issue {number} points at {len(runs)} runs, from {where}. '
                         'Give one of them:\n  ' + '\n  '.join(runs))
    say(f'Tracker issue {number} ({issue.get("subject", "")}): ' +
        (f'{len(run)} runs' if isinstance(run, list) else run) + f', from {where}.')
    return run


def opened_run(args):
    """The run the command works on, by its name: a review's or a run's, or the run of
    the job it is given; None for a command of no one run."""
    if args.command in ('run', 'review', 'release'):
        return args.run
    job = getattr(args, 'job', None)
    if args.command in ('doubt', 'settle', 'open', 'files', 'checkout') and job:
        try:
            return run_name(job)
        except ValueError:
            return None
    return None


def _change_line(commit):
    """A commit of a change made here and never pushed, in a line: its job and what
    the analyst said, for a lesson's."""
    subject = commit['subject']
    if commit['job']:
        subject = f'job {commit["job"]}: ' + subject.split(': ', 1)[-1]
    return f'    {commit["commit"][:8]}  {short(subject, 110)}'


def unpushed_here(library, run, terminal, say=err, ask=input):
    """What is done, as qa_triage starts, with the commits in the library here of
    changes that were kept and never pushed (share.unpushed), as when a push failed or
    qa_triage ended first; run is the run it opens, or None. With none, it opens.
    With only run's, it says so, and opens; with a warning, if others pushed since
    they were made: the library is not the latest, and is used as it is. With any of
    another run's, or made by hand, the person chooses: to exit, and finish that run
    first, whose W asks about each; to open this one with them, whose A asks about each
    too; or to delete them. Where no one can choose, it says so and goes on. False to
    exit."""
    commits = share.unpushed(library)
    if not commits:
        return True
    n = len(commits)
    changes = f'{n} change{"" if n == 1 else "s"}'
    behind = share.behind(library)
    others = f'{behind} change{"" if behind == 1 else "s"}'
    runs = {}
    for c in commits:
        runs.setdefault(c['run'], []).append(c)
    if run is None:
        say(f'The library in {library} has {changes} committed here and never pushed, from '
            f'{len(runs)} run{"" if len(runs) == 1 else "s"}. No one else has them: press A in '
            'the review of any run to push or drop each.')
        return True
    if list(runs) == [run]:
        if not behind:
            say(f'The library has {changes} learned from this run, committed here and not '
                'pushed yet. Press A in the review, or W when you are done with the run, to '
                'push or drop each one. The next change you keep will push them too.')
        else:
            say(f'Warning: you are not using the latest library. It has {changes} learned '
                f'from this run, committed here and not pushed yet, on top of the library '
                f'as it was when they were made. Others have pushed {others} since. This '
                'run will use the library as it is. Press A in the review, or W when you are '
                'done with the run, to push or drop each of yours; any you push are put on top '
                'of the others\' changes and checked there.')
        say('\n'.join(_change_line(c) for c in commits))
        return True
    say(f'The library in {library} has {changes} committed here and never pushed, made '
        'while you reviewed ' + ('another run:' if len([r for r in runs if r != run]) == 1
                                 else 'other runs:'))
    for of, cs in runs.items():
        say(f'  {of + " (this run)" if of == run else of or "made by hand, not by a lesson"}:')
        say('\n'.join(_change_line(c) for c in cs))
    say('No one else has them.' + (f' Others have pushed {others} since.' if behind else ''))
    other = next((r for r in runs if r and r != run), None)
    finish = f'qa_triage {places.pulpito()}/{other}/' if other else None
    if not terminal:
        say('There is no terminal to ask you what to do with them, so qa_triage carries '
            'on with them. ' +
            (f'Run {finish} to finish that run; press W there to push or drop each. ' if finish
             else '') + 'Running qa_triage at a terminal offers to delete them.')
        return True
    which = 'them' if run not in runs else f"all {n}, this run's too"
    say('\n'.join(([f'  e  exit, to finish that run first with {finish} (press W there to push '
                    'or drop each one)'] if finish else ['  e  exit']) +
                  ['  o  open this run with them (press A in its review, or push at its '
                   'prompt, to push or drop each one)',
                   f'  d  delete {which}, and bring the library up to date (git reflog '
                   'keeps them for a while)']))
    while True:
        try:
            answer = ask('Exit, open this run, or delete them? [e/o/d] ').strip().lower()[:1]
        except EOFError:
            answer = 'e'
        if answer == 'e':
            if finish:
                say(f'To finish that run: {finish}')
            return False
        if answer == 'o':
            return True
        if answer == 'd':
            share.drop_unpushed(library, say)
            say(f'Deleted the {changes}. The library is now as everyone else has it.')
            return True


def choose_run(runs, waiting=None, every=False, suite=None):
    """One of runs, which the person chooses at the terminal; None with no terminal.
    With every, they may choose all of them, which gives the list: a review of the runs
    of one suite (suite, or as watch.of_suite chooses it), the others left out of it.
    waiting, the timer of a line slowly says, is cancelled first: the question is the
    last thing said."""
    if not sys.stdin.isatty():
        return None
    if waiting:
        waiting.cancel()
    print('There are several runs, newest first:', file=sys.stderr)
    for n, run in enumerate(runs, 1):
        print(f'  {n}. {run}', file=sys.stderr)
    if every:
        suite, taken, left = watch.of_suite(runs, suite)
        others = sorted({watch.suite_of(run) for run, _ in left})
        print(f'  a. all {len(taken)} {suite} run{"" if len(taken) == 1 else "s"}, side by side, '
              'with the failures they have in common' +
              (f' (the other {len(left)}, of {", ".join(others)}, are left out)' if left
               else ''), file=sys.stderr)
    answer = input('Which one (enter its number' + (', a for all' if every else '') +
                   ', or press enter for the first)? ').strip().lower() or '1'
    if every and answer in ('a', 'all'):
        return list(runs)
    return runs[int(answer) - 1] if answer.isdigit() and 1 <= int(answer) <= len(runs) else None


# The most jobs of a run triaged at once, unless the at_once setting says otherwise.
AT_ONCE = SSH_AT_ONCE


# Said when the job files are downloaded over https.
HTTPS_SLOW = ('The job files are downloaded over https, which is slow: every log the tree '
              'reads has to be downloaded first, and a lesson\'s checks may download '
              'hundreds. Over ssh to a host that has the archive (%s by default, on the '
              'sepia VPN), they are searched in place.' % config.DEFAULTS['archive'])


# The commands that read job files: they say at once if the archive's host does not
# answer, rather than wait on it for every job.
READS_ARCHIVE = {'run', 'review', 'release', 'verify', 'open', 'files', 'doubt', 'settle',
                 'checkout', 'teach', 'paths', 'watch'}


def unreachable(args, say=err):
    """Why the job files cannot be read as args.archive says, or None: whether its
    host answers over ssh. The setting https is never chosen for the person."""
    if https_base(args.archive):
        return None
    if local_dir(args.archive):
        ok, found = reach(args.archive)
        return None if ok else found
    host = parse_archive(args.archive)[0]
    with slowly(f'Waiting for {host} to answer over ssh, to read the job files there '
                '(is the sepia VPN connected?)', say):
        ok, found = reach(args.archive)
    return None if ok else f'{found}: {UNREACHED}'


def hint_ssh(args, say):
    """If a config, not the command line, has the job files downloaded over https,
    and the default archive's host answers over ssh, say so, on a thread of its own:
    the setup of earlier versions chose https by itself when it did not answer."""
    archive = config.DEFAULTS['archive']
    if not https_base(args.archive) or args.archive != args.settings.get('archive'):
        return

    def look():
        ok, found = reach(archive)
        if ok:
            say(f'The archive setting is {args.archive}, so the job files are downloaded over '
                f'https. But {found}, so they could be searched in place, which is much '
                f'faster. Unless you chose https, remove archive from your config '
                f'(qa_triage setup, Job files). Earlier versions of setup chose https '
                f'by themselves when {archive.split(":")[0]} did not answer.')
    threading.Thread(target=look, daemon=True).start()


# The dialog qa_triage shows as it starts, at a terminal, if it would download the job
# files over https: its title and what it says.
HTTPS_TITLE = 'Downloading the job files over https is extremely slow'
HTTPS_BODY = ('Every log that qa_triage reads has to be downloaded first, and the checks of a '
              'lesson may download hundreds of logs. A search that takes seconds on {host} can '
              'take many minutes over https.',
              '',
              'On the Sepia VPN, qa_triage reads the job files over ssh on {host}, where they '
              'are searched in place.')


def _https_dialog(title, options, body):
    """The number of the option chosen in a dialog on a screen of its own; None for
    escape."""
    import curses
    from .tui import Screen
    return curses.wrapper(lambda stdscr: Screen(stdscr, None).choose(title, options,
                                                                      body=body))


def offer_vpn(args, given, terminal, say=err, pick=_https_dialog, reach_=None):
    """As qa_triage starts, if it would download the job files over https: a dialog
    that says how slow that is, and offers to read them over ssh on the Sepia VPN
    instead, as the default archive setting does. If your own config file chose
    https, choosing the VPN removes that setting, so that it lasts; otherwise it is
    for this run only. given is True if --https or --archive was given. Escape, or carrying on,
    keeps https for this run. Nothing is asked without a terminal."""
    if not terminal or not https_base(args.archive):
        return
    reach_ = reach_ or reach
    default = config.DEFAULTS['archive']
    host = default.split(':')[0]
    page = setup.Setup()
    mine = (not given and page.path in (args.config_files or []) and
            not any(s.startswith('archive=') for s in (args.set or [])) and
            page.saved().get('archive') == args.archive)
    options = ['Use the VPN from now on (removes archive: https from your config)' if mine
               else 'Use the VPN for this run' + (' (https was asked for on the command line)'
                                                 if given else ''),
               'Carry on over https this time']
    body = [line.format(host=host) for line in HTTPS_BODY]
    while True:
        if pick(HTTPS_TITLE, options, body) != 0:
            say('The job files will be downloaded over https, which is slow.')
            return
        with slowly(f'Waiting for {host} to answer over ssh...', say):
            ok, found = reach_(default)
        if ok:
            break
        body = [f'{host} does not answer over ssh ({found}). Connect to the Sepia VPN, '
                'then choose the VPN again.', ''] + [line.format(host=host)
                                                     for line in HTTPS_BODY]
    args.archive = args.settings['archive'] = default
    if mine:
        page.set('archive', '')
        page.save()
        say(f'The job files will be read over ssh on {host} from now on. archive: https '
            f'is removed from {page.path}.')
    elif given:
        say(f'The job files will be read over ssh on {host} for this run. To keep it that '
            'way, leave out --https and --archive https.')
    else:
        say(f'The job files will be read over ssh on {host} for this run. The https '
            'setting is not in your own config file, so qa_triage cannot remove it: remove '
            'archive from ' + (', '.join(args.config_files or []) or 'your --set') + '.')


def runs_dir(args):
    """Where each run's output is, unless --out says otherwise: in the cache."""
    return os.path.join(args.cache, 'runs')


def unready(*agents):
    """Why the first of agents that cannot run here cannot, or None."""
    for agent in agents:
        why = agent and getattr(agent, 'missing', lambda: None)()
        if why:
            return why
    return None


def release_of_build(sha1, git_dir=None):
    """(the version the ceph build of sha1 was made after, as v21.2.0, when that was
    tagged, as a naive datetime in UTC), or None if it cannot be told: by git_dir, a
    clone of ceph, where it has the commit and the tag, else by shaman's version of
    the build and GitHub's date of the tag."""
    def git(*argv):
        p = subprocess.run(['git', '-C', git_dir, *argv], capture_output=True, text=True,
                           timeout=60)
        return p.stdout.strip() if p.returncode == 0 else ''

    version = git('describe', '--tags', '--abbrev=0', '--match', 'v[0-9]*', sha1) \
        if git_dir else ''
    if not version:
        found = parse_version(build_version(sha1) or '')
        version = f'v{found[0]}' if found else ''
    if not version:
        return None
    when = None
    made = git('for-each-ref', '--format=%(creatordate:iso-strict)', f'refs/tags/{version}') \
        if git_dir else ''
    if made:
        try:
            when = datetime.datetime.fromisoformat(made).astimezone(
                datetime.timezone.utc).replace(tzinfo=None)
        except ValueError:
            pass
    when = when or tag_date(version)
    return (version, when) if when else None


def compare_with_release(triage, run, cache, say=err, git_dir=None):
    """For a run of a release's own branch: give triage the last release's own runs'
    failures and passes, to compare each job with (baseline.last_release), and a line
    for the report; None for any other run, or if those runs cannot be found."""
    if not baseline.release_branch((baseline.parts(run) or (None, None, ''))[2]):
        return None
    try:
        found = baseline.last_release(run, list_builds,
                                      lambda sha1: release_of_build(sha1, git_dir))
    except (urllib.error.URLError, OSError, ValueError, subprocess.SubprocessError) as e:
        say(f'Could not find the last release\'s runs: {e}')
        return None
    if not found or not found[1]:
        say('Could not find the last release\'s runs: ' +
            (f'pulpito has none of its own branch from before {found[0]} was tagged'
             if found else 'the version this build was made after is not known') +
            '. Comparing with its base branch\'s runs instead.')
        return None
    version, near = found
    jobs = os.path.join(cache, 'baseline')
    failed = baseline.failures(near, list_jobs, jobs)
    triage.base, triage.base_failures = version, failed
    triage.base_until = max(filter(None, map(baseline.scheduled, near)), default=None)
    triage.base_passes = baseline.passes(near, list_jobs, jobs)
    line = (f'Compared with the last release, {version}: {len(near)} runs of its own branch '
            f'from before it was tagged, which failed '
            f'{sum(len(jobs) for jobs in failed.values())} jobs: ' + ', '.join(near))
    say(line)
    return [line, '']


def compare_with_runs(triage, since, cache, say=err):
    """Give triage the failures and passes of since, runs a person named to compare a
    run with, as a release's are (compare_with_release), and a line for the report."""
    near = [run_name(arg) for arg in since]
    jobs = os.path.join(cache, 'baseline')
    failed = baseline.failures(near, list_jobs, jobs)
    passed = baseline.passes(near, list_jobs, jobs)
    if not (failed or passed):
        raise ValueError(f'pulpito lists no finished jobs of {", ".join(near)}')
    triage.base = triage.base_whose = baseline.named_runs(near)
    triage.base_failures, triage.base_passes = failed, passed
    triage.base_until = max(filter(None, map(baseline.scheduled, near)), default=None)
    line = (f'Compared with {triage.base}, as --since named them: {len(near)} runs, which '
            f'failed {sum(len(jobs) for jobs in failed.values())} jobs: ' + ', '.join(near))
    say(line)
    return [line, '']


def compare_with_base(triage, run, cache, say=err, git_dir=None, since=None):
    """Give triage the failures of the runs to compare each job with, and a line for the
    report, or none: the runs since names (compare_with_runs); for a run of a
    release's own branch, its last release's own runs (compare_with_release); else, or
    if those cannot be found, the base branch's runs near run."""
    if since:
        return compare_with_runs(triage, since, cache, say)
    released = compare_with_release(triage, run, cache, say, git_dir)
    if released is not None:
        return released
    try:
        near = baseline.runs(run, list_runs)
        failed = baseline.failures(near, list_jobs, os.path.join(cache, 'baseline'))
    except (urllib.error.URLError, OSError, ValueError) as e:
        say(f'Could not read the base branch\'s runs: {e}')
        return []
    if not near:
        return []
    triage.base = baseline.base_of(baseline.parts(run)[2])
    triage.base_failures = failed
    line = (f'Compared with {len(near)} runs of {triage.base} from around its date, which '
            f'failed {sum(len(jobs) for jobs in failed.values())} jobs: ' + ', '.join(near))
    say(line)
    return [line, '']


def compare_with_peers(triage, run, cache, say=err, git_dir=None):
    """Give triage other testing branches' runs near run, with none of its changes
    under test, to compare each job with, and how often each facet's jobs failed in
    them and in the base branch's runs; and a line for the report, or none. Needs the
    ceph clone, to tell which changes each build has."""
    if not git_dir or baseline.release_branch((baseline.parts(run) or (None, None, ''))[2]):
        return []
    known = {}

    def changes_of(sha1):
        if sha1 not in known:
            try:
                fetch(git_dir, sha1, CEPH_CI, lambda line: None)
                known[sha1] = {message.split('\n', 1)[0]: files
                               for _, parents, _, message, files in added(git_dir, sha1)
                               if len(parents) == 1}
            except CheckoutError:
                known[sha1] = None
        return known[sha1]
    try:
        suite = baseline.parts(run)[1]
        builds = list_builds(f'{places.pulpito()}/?suite={urllib.parse.quote(suite)}')
        peers = baseline.peer_runs(run, builds, changes_of)
        jobs = os.path.join(cache, 'baseline')
        triage.peers, triage.peer_failures = peers, baseline.failures(peers, list_jobs, jobs)
        compared = list(peers) + list(dict.fromkeys(
            run for failed in triage.base_failures.values() for run, _, _ in failed))
        triage.rates = baseline.facet_rates(compared, list_jobs, jobs)
    except (urllib.error.URLError, OSError, ValueError, TypeError) as e:
        say(f"Could not read the other testing branches' runs: {e}")
        return []
    if not peers:
        return []
    triage.rates_of = f'the {len(compared)} runs compared with'
    line = (f'Compared with {len(peers)} runs of other testing branches from around its '
            f'date, which have none of its changes under test, and failed '
            f'{sum(len(jobs) for jobs in triage.peer_failures.values())} jobs: ' +
            ', '.join(peers))
    say(line)
    return [line, '']


def triage_all(triage, jobs, files_for, at_once=AT_ONCE, in_order=True, stop=None):
    """Yield (job, its files, its Result) for each of jobs, the tree and the records
    triaging at_once of them at a time: most of the time goes on waiting for the
    archive. In their order, or, unless in_order, each as soon as it is triaged.

    Once stop, an Event, is set, or the caller stops early, it ends at once: the jobs
    not begun are left, and those being triaged are given up, on threads that never
    hold up the process's exit, as a download that seems stuck may."""
    todo = queue.Queue()
    for n, job in enumerate(jobs):
        todo.put((n, job))
    done, ended = queue.Queue(), threading.Event()

    def work():
        mine = triage.for_another_job()
        while not ended.is_set():
            try:
                n, job = todo.get_nowait()
            except queue.Empty:
                return
            try:
                files = files_for(job)
                done.put((n, (job, files, mine.run(job, files)), None))
            except BaseException as e:
                done.put((n, None, e))
    for _ in range(min(at_once, len(jobs))):
        threading.Thread(target=work, daemon=True).start()
    kept, first = {}, 0
    try:
        for _ in jobs:
            while True:
                if stop and stop.is_set():
                    return
                try:
                    n, triaged, error = done.get(timeout=0.2)
                    break
                except queue.Empty:
                    pass
            if error:
                raise error
            if not in_order:
                yield triaged
                continue
            kept[n] = triaged
            while first in kept:
                yield kept.pop(first)
                first += 1
    finally:
        ended.set()


def start(args, problems, say):
    """Triage a run's failed jobs with the tree and the records alone: no AI."""
    session = opened(args)
    prepare(args, problems, say, session)
    triage_jobs(args, session, say)
    return session


def opened(args):
    """The session of the run args name, before its jobs are found: what a screen that
    opens at once shows, as prepare and triage_jobs fill it in."""
    run = run_name(args.run)
    return SimpleNamespace(run=run, jobs=[], out=args.out or os.path.join(runs_dir(args), run),
                           header=[], known={}, triage=None, results=[], files={},
                           triaged=False, stop=threading.Event(), skipped=[])


def prepare(args, problems, say, session):
    """Find the session's failed jobs, and make the triage that decides them."""
    run = session.run
    statuses = args.status.split(',')
    every = list_jobs(run)
    jobs = [j for j in every if j.status in statuses]
    if args.jobs:
        wanted = set(args.jobs.split(','))
        jobs = [j for j in jobs if j.id in wanted]
    say(f'{len(jobs)} {" or ".join(statuses)} jobs in {run}')
    if https_base(args.archive):
        say(HTTPS_SLOW)
        hint_ssh(args, say)
    out = session.out
    prs, header = batch_prs(args, jobs)
    triage = Triage(problems, deep=args.deep, git_dir=args.git,
                    workdir=os.path.join(out, 'judge'), batch_prs=prs,
                    verdicts=os.path.join(args.cache, 'verdicts'), search=search_originals)
    triage.blame, triage.pr_of = True, pr_of_branch
    triage.lookups = Lookups(args.cache, tracker_issue, pull_request)
    triage.cited_lines = args.settings.get('cited_lines', triage.cited_lines)
    # The judge's evidence leaves out what a job of the run that passed logs too.
    triage.passing = [j for j in every if j.status == 'pass']
    triage.files_for = lambda job: files_of(args, job)
    # What people answered for the runs before this one: it must not grade itself,
    # nor know what was learned after it.
    triage.memory = memory.load(memory_dir(args), leave_out=(run,), before=run)
    if triage.memory.stale:
        say(f'The memory of {len(triage.memory.stale)} runs was kept with another way of '
            'making signatures, so it is left out. Run qa_triage remember to write it again.')
    header += compare_with_base(triage, run, args.cache, say, args.git,
                                getattr(args, 'since', None))
    if not getattr(args, 'since', None):
        header += compare_with_peers(triage, run, args.cache, say, args.git)
    session.header[:0] = header
    session.jobs, session.known, session.triage = jobs, load_known(args.known), triage


def triage_jobs(args, session, say):
    """Triage the session's jobs, each result added to its results as soon as it is
    decided, its files first; then in the jobs' order. Once session.stop is set, the
    jobs not triaged by then are left, in session.skipped."""
    files, results = session.files, session.results
    for job, found, r in triage_all(session.triage, session.jobs,
                                    lambda job: files_of(args, job),
                                    args.settings.get('at_once', AT_ONCE), in_order=False,
                                    stop=session.stop):
        files[job.id] = found
        say(f'{job.id} {r.verdict:<18} {r.problem.label if r.problem else ""}')
        for line in report.decisions(r):
            say(line)
        results.append(r)
    order = {job.id: n for n, job in enumerate(session.jobs)}
    results.sort(key=lambda r: order[r.job.id])
    session.skipped = [job.id for job in session.jobs if job.id not in files]
    if session.skipped:
        say(f'Triage stopped: {len(session.skipped)} jobs not triaged: '
            f'{", ".join(session.skipped)}. Start the review again to triage them; the '
            f'rest will be read from the cache.')
    placed_on = {job.id: hosts.machines(files[job.id]) for job in session.jobs
                 if job.id in files}
    session.header += hosts.note(hosts.crowded(results,
                                               lambda r: placed_on.get(r.job.id, [])))
    asked = sum(getattr(f, 'asked', 0) for f in files.values())
    reused = sum(getattr(f, 'reused', 0) for f in files.values())
    if asked or reused:
        say(f'The archive was asked {asked} questions; {reused} more were answered by what '
            f'it said before, kept in {args.cache}.')
    session.triaged = True


# What a job ends as: a run all of whose jobs did has finished, and its list of jobs
# does not change.
ENDED = ('pass', 'fail', 'dead')
# The runs' jobs listed already, by this process: {run: {job id: Job}}.
_RUNS_JOBS = {}


def jobs_of(run, cache):
    """{job id: Job} of run, as pulpito lists them: kept in cache once the run has
    finished, since pulpito lists a big run slowly, and the checks of one change
    list the runs of hundreds of examples. {} if pulpito cannot be read."""
    if run in _RUNS_JOBS:
        return _RUNS_JOBS[run]
    path = os.path.join(cache, 'jobs', run.replace(':', '_') + '.json')
    try:
        with open(path) as f:
            jobs = [Job(**job) for job in json.load(f)]
    except (OSError, ValueError, TypeError):
        try:
            jobs = list_jobs(run)
        except urllib.error.URLError:
            return {}
        if not (jobs and all(j.status in ENDED for j in jobs)):
            # Not finished: listed again when asked again.
            return {j.id: j for j in jobs}
        with contextlib.suppress(OSError):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(f'{path}.{os.getpid()}.{threading.get_ident()}', 'w') as f:
                json.dump([vars(j) for j in jobs], f)
            os.replace(f.name, path)
    _RUNS_JOBS[run] = {j.id: j for j in jobs}
    return _RUNS_JOBS[run]


def learning(args, session):
    """What learn_from_run needs, besides the results and the analyst, to learn
    from the session's run."""
    run, out = session.run, session.out
    runs = {run: {j.id: j for j in session.jobs}}

    def files_for(job):
        if job.run == run and job.id in session.files:
            return session.files[job.id]
        return files_of(args, job)

    def jobs_for(name):
        if name not in runs:
            runs[name] = jobs_of(name, args.cache)
        return runs[name]

    patterns = args.corpus or [os.path.join(os.path.dirname(out) or '.', '*', 'results.json')]
    earlier = sorted({path for pattern in patterns for path in glob.glob(pattern)})
    corpus = [j for j in load_corpus(earlier) if j.run != run] + session.jobs
    return dict(files_for=files_for, jobs_for=jobs_for, problems_dir=args.problems,
                labels_dir=args.labels, workdir=os.path.join(out, 'learn'),
                tracker=tracker_issue, search=tracker_search,
                corpus=corpus, holdout=held_out(args, corpus)[0],
                limit=args.learn_max, at_once=args.lessons_at_once,
                source=source_of(args), nodes_dir=args.nodes,
                history=dict(load_history(earlier), **history_of(session.results)),
                relearn=args.relearn, known=session.known, budget=args.learn_budget,
                earlier=glob.glob(os.path.join(os.path.dirname(out) or '.', '*', 'learn', '*',
                                               '')),
                approving=approving(args))


def cmd_run(args, problems):
    say = quiet if args.quiet else err
    try:
        judge = make_judge(args.judge, args.settings['agents'])
        analyst = make_analyst(args)
    except ValueError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    if unready(judge, analyst):
        print(f'error: {unready(judge, analyst)}', file=sys.stderr)
        return 2
    session = start(args, problems, say)
    run, out, header, known = session.run, session.out, session.header, session.known
    triage, results, files = session.triage, session.results, session.files

    judge_unplaced(triage, results, files, judge, say, args.judges_at_once)
    if args.check and judge:
        triage.blind = args.check == 'blind'
        check_decided(triage, results, files, judge, say, args.judges_at_once)
    if known:
        header += report.compared(results, known, f'Known answers ({args.known}): as '
                                                  'triaged' + (', before learning'
                                                               if analyst else ''))
        if args.check and judge:
            header += report.checked(results, known)
    lessons = []
    if analyst:
        lessons = learn_from_run(results, analyst=analyst, say=say,
                                 **learning(args, session))
        if lessons:
            header += [f'What the tree and the records learned from this run '
                       f'({analyst.name}); the changes are in {args.nodes}, '
                       f'{args.problems} and {args.labels}:', '',
                       *[f'- {line}' for line in lessons], '']
            spent = report.judge_costs(results)
            if spent:
                header += ['Before they learned, the judge was asked about every group they '
                           'could not decide: ' +
                           ', '.join(f'{name} {cost:.4f} ({calls} calls)'
                                     for name, (cost, calls) in spent.items()) +
                           '. The costs below are for the groups they still cannot decide.', '']
            triage.problems = db.load(args.problems)
            results = retriage(triage, results, files, judge, say, args.judges_at_once)
            if known:
                header += report.compared(results, known, 'After learning')
    report.write(out, run, results, header=header)
    print('\n'.join(report.summary(run, results, header, lessons, triage.spent,
                                   units(judge, analyst), analyst and analyst.name)))
    print(f'Report: {out}/report.md\nDrafts: {out}/drafts/')
    return 0


def cmd_release(args, problems):
    """Review a run of a release's own branch for regressions (release.py): which
    failures a person must review, and which are known problems seen in many runs
    before. Exits 0 if none needs a person, 1 if some do."""
    say = quiet if args.quiet else err
    suite = (baseline.parts(run_name(args.run)) or (None, ''))[1]
    if suite.split(':')[0] != 'rados':
        print(f'error: the release review covers rados runs for now, and {args.run} is a run '
              f'of {suite or "an unknown suite"}', file=sys.stderr)
        return 2
    branch = (baseline.parts(run_name(args.run)) or ('', '', ''))[2]
    if not args.since and not baseline.release_branch(branch):
        print(f'error: {run_name(args.run)} is not a run of a release\'s own branch, such as '
              'umbrella-release, so there is no last release to compare it with: name the '
              'runs to compare it with, with --since', file=sys.stderr)
        return 2
    try:
        judge = make_judge(args.judge, args.settings['agents'])
    except ValueError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    if unready(judge):
        print(f'error: {unready(judge)}', file=sys.stderr)
        return 2
    session = opened(args)
    try:
        prepare(args, problems, say, session)
    except (ValueError, urllib.error.URLError) as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    triage = session.triage
    if triage.base_passes is None:
        print('error: the last release\'s own runs were not found, as said above: name the '
              'runs to compare it with, with --since', file=sys.stderr)
        return 2
    triage_jobs(args, session, say)
    run, out, results = session.run, session.out, session.results
    triage.judge = judge
    patterns = args.corpus or [os.path.join(os.path.dirname(out) or '.', '*', 'results.json')]
    earlier = sorted({path for pattern in patterns for path in glob.glob(pattern)} -
                     {os.path.join(out, 'results.json')})
    found = release.sightings(memory_dir(args), earlier, run)
    every = release.judge_groups(triage, results, session.files, found, triage.base,
                                 triage.base_whose or f"{triage.base}'s own runs", say,
                                 args.judges_at_once)
    report.write(out, run, results, header=session.header)
    written = release.write(out, run, every, session.header, triage.base,
                            judge and readable(judge.name))
    print('\n'.join([f'Release review of {run}, compared with {triage.base}.',
                      release.verdict_line(every), '',
                      *release.lines(run, every, triage.base)]))
    if triage.spent:
        print('The AI cost: ' + ', '.join(f'{readable(name)} {cost:.4f}' for name, cost in
                                          release_costs(triage.spent).items()))
    print(f'Review: {written[0]}\nFor an agent: {written[1]}\nReport: {out}/report.md')
    return 1 if any(not (rs[0].release or {}).get('cleared') for rs in every) else 0


def release_costs(spent):
    """{judge: total cost} of what the judges were paid, [(judge, cost)]."""
    totals = defaultdict(float)
    for name, cost in spent:
        totals[name] += cost or 0
    return dict(totals)


def reviewing(args, problems, judge, analyst):
    """A review of the run args names, and load(say), which finds the run's jobs and
    triages them into it: in the background, as the review's screen opens at once."""
    session = opened(args)
    review = Review(session, judge, analyst, learning=lambda: learning(args, session),
                    retriage=lambda results: retriage(session.triage, results,
                                                      session.files, None, quiet),
                    units=units(judge, analyst), args=args,
                    agents=lambda: (make_judge(args.judge, args.settings['agents']),
                                    make_analyst(args, fallback=True)))

    def load(say):
        prepare(args, problems, say, session)
        triage_jobs(args, session, say)
        judge_unplaced(session.triage, session.results, session.files, None)
        review.restore(say)
        # The run is one that later changes are checked against, from now on.
        review.write()

    return review, load


def cmd_review(args, problems):
    """Work through a run at a prompt, or on the full screen (see review.py)."""
    try:
        judge = make_judge(args.judge, args.settings['agents'])
        # It is asked only when the person says, so it can be the judge's agent.
        analyst = make_analyst(args, fallback=True)
    except ValueError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    why = unready(judge, analyst)
    if why:
        print(f'error: {why}', file=sys.stderr)
        return 2
    review, load = reviewing(args, problems, judge, analyst)
    # One review of a run at a time writes its files, here or in qa_triage serve.
    out = getattr(review.session, 'out', None)
    lock = None
    if out:
        try:
            lock = review_mod.hold(out)
        except OSError:
            # The review says so itself, when it cannot write there.
            lock = True
    if out and lock is None:
        print(f'The review of {review.session.run} is open elsewhere '
              f'({review_mod.held_by(out)}): close it there first.', file=sys.stderr)
        return 1
    try:
        return review_run(args, review, load)
    finally:
        if lock not in (None, True):
            lock.close()


def stale_core(stdin=None):
    """Say so before the full screen opens if this copy of qa_triage lacks commits that
    its branch's upstream has (version.behind): its launcher could not update it, and
    said so in a line that the screen then covers, so it runs older code than everyone
    else, without the fixes since. At a terminal, waits for enter (Ctrl-C stops).
    $QA_TRIAGE_NO_UPDATE_CHECK, set, skips this, for a checkout kept behind on purpose.
    True if it said so."""
    if os.environ.get('QA_TRIAGE_NO_UPDATE_CHECK'):
        return False
    found = version.behind()
    if not found:
        return False
    count, upstream = found
    root = version.ROOT
    print(f'qa_triage: this copy of qa_triage ({root}) is {count} commit'
          f'{"" if count == 1 else "s"} behind {upstream}: it could not be updated, so it '
          f'runs older code, without the fixes since. "git -C {root} status" shows why, '
          f'and "git -C {root} pull --rebase" updates it.', file=sys.stderr)
    if (stdin or sys.stdin).isatty():
        try:
            input('Press enter to run it as it is, or Ctrl-C to stop. ')
        except EOFError:
            pass
    return True


def review_run(args, review, load):
    """Work through the run at a prompt or on the full screen, once its review is
    ours alone."""
    if args.plain or not sys.stdout.isatty():
        load(quiet if args.quiet else (lambda line: line.startswith('  ') or err(line)))
        review.do_summary('')
        review.cmdloop()
    else:
        # The screen opens at once, and the jobs come into it as they are triaged.
        stale_core()
        leave = {}
        print(tui.run(review, load, leave))

        def stop():
            review.session.stop.set()
            review.stop()
        return finish_clean(args, leave, stop)
    return 0


# How many runs watch triages at once, without its screen; and the most runs left
# out for one reason that it names, rather than counts.
RUNS_AT_ONCE, LEFT_NAMED = 3, 3


def run_args(args, run):
    """watch's args, for one of its runs, as run and review take them."""
    return argparse.Namespace(**dict(
        vars(args), run=run, out=None, jobs=None, known=None, quiet=True, plain=False,
        relearn=False, check=None,
        # watch's --since is the first day of the runs to find; run's names the runs to
        # compare with (compare_with_runs), which watch leaves to the base branch's.
        since=None,
        # The base branch's runs are no QA batch's: they have no QA tracker.
        qa_tracker='none' if watch.branch_of(run) == args.base else None))


def _kept_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _keep_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + '.new', 'w') as f:
        json.dump(data, f)
    os.replace(path + '.new', path)


def watched_prs(args, state, start):
    """{number: {title, head, ref, commits}} of the PRs whose runs state follows: the
    person's own (mine), open or closed since start, or those it names. What GitHub
    said of each is kept in the cache, and asked again once the PR is updated."""
    path = os.path.join(args.cache, 'watch', 'prs.json')
    kept = _kept_json(path)
    if state['prs'] == 'mine':
        login = github_login()
        if not login:
            raise ValueError('Cannot tell who you are on GitHub. Sign in with gh auth login, '
                             'or add a GitHub token on the setup page (qa_triage setup).')
        listed = authored_prs(login, start)
    else:
        listed = {number: ((pr_title(number) or ('',))[0], None) for number in state['prs']}

    def ask(number):
        title, updated = listed[number]
        known = kept.get(number)
        if known and updated and known.get('updated') == updated:
            return number, known
        try:
            return number, dict(pr_commits(number), title=title, updated=updated)
        except (urllib.error.URLError, OSError, ValueError, KeyError,
                subprocess.SubprocessError):
            return number, known

    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        found = {number: pr for number, pr in pool.map(ask, listed) if pr}
    kept.update(found)
    _keep_json(path, kept)
    return found


def build_reader(args):
    """read(sha1s), as watch.pr_runs takes it: {sha1: ({PR number: [how]}, [(author's
    email, subject)] of its commits)} of each build, fetched from ceph-ci into the
    ceph clone if it does not have it, or None for one it could not read. What each
    build tests is kept in the cache, since a build does not change."""
    path = os.path.join(args.cache, 'watch', 'builds.json')

    def read(sha1s):
        kept = _kept_json(path)
        missing = [sha1 for sha1 in sha1s if sha1 not in kept]
        if missing and not args.git:
            return {sha1: kept.get(sha1) for sha1 in sha1s}
        failed = set(fetch_all(args.git, missing)) if missing else set()
        for sha1 in missing:
            if sha1 in failed:
                continue
            try:
                commits = added(args.git, sha1)
            except CheckoutError:
                continue
            kept[sha1] = [build_prs(commits, pr_files, linked_prs, pr_of_branch),
                          [(email, message.split('\n', 1)[0])
                           for _, parents, email, message, _ in commits if len(parents) == 1]]
        if missing:
            _keep_json(path, kept)
        return {sha1: kept.get(sha1) for sha1 in sha1s}

    return read


def watch_users(state):
    """The teuthology users whose runs are the person's own: as state names them, or
    else their GitHub login and their user name here."""
    return state['users'] or list(dict.fromkeys(
        name for name in (github_login(), getpass.getuser()) if name))


def follow_prs(given, state):
    """Have the watch's state follow the PRs --prs gives, for this watch alone:
    without it, the suite's runs, whatever the watch before followed. The runs found
    before are dropped when that changes."""
    prs = None
    if given:
        prs = [p.strip().lstrip('#') for p in given.split(',') if p.strip()]
        if prs in (['mine'], ['none']):
            prs = None if prs == ['none'] else 'mine'
        elif not all(p.isdigit() for p in prs):
            raise ValueError(f'--prs {given}: use mine, none, or PR numbers such as 73070,73100')
    if prs != state['prs']:
        state.update(prs=prs, found=[], found_at=None, tests={})


def say_left(left, say, most=LEFT_NAMED):
    """Say which runs were left out, and why: each by name, unless more than most were,
    for one reason, which are counted."""
    reasons = defaultdict(list)
    for run, why in left:
        reasons[why].append(run)
    for why, those in reasons.items():
        if most is not None and len(those) > most:
            say(f'Left out {len(those)} runs: {why}')
        else:
            for run in those:
                say(f'Left out {run}: {why}')


def cmd_watch(args, problems):
    """Triage several runs with the tree and the records, no AI, and list the
    failures they have in common, the commonest first (see watch.py): on a screen
    with a pane of the runs, to go to any of them, or, with no terminal or with
    --plain, printed. With --prs, the runs are those of the PRs."""
    say = quiet if args.quiet else err
    state = watch.kept(args.cache)
    try:
        if args.since or args.until or args.days:
            state.update(since=args.since and str(watch.day(args.since)),
                         until=args.until and str(watch.day(args.until)), days=args.days)
        follow_prs(args.prs, state)
        if args.user:
            state['users'] = [u.strip() for u in args.user.split(',') if u.strip()]
        # Not start: that triages a run.
        first, last = watch.span(state)
        review = getattr(args, 'review', False)
        given = []
        for arg in args.runs:
            # In a review's runs, a branch or an issue stands for all its runs; else
            # for its newest run of the suite.
            got = the_run(arg, (lambda found: list(found)) if review else lambda found: next(
                (r for r in found if watch.suite_of(r) == (args.suite or watch.SUITE)),
                found[0]), say)
            given += got if isinstance(got, list) else [got]
        given, left = list(dict.fromkeys(given)), []
        if review and given:
            args.suite, given, left = watch.of_suite(given, args.suite)
            if not given:
                say_left(left, say, most=None)
                raise ValueError(f'none of the runs is of the suite {args.suite}')
        args.suite = args.suite or watch.SUITE
    except (ValueError, urllib.error.URLError) as e:
        print(f'error: {e}', file=sys.stderr)
        return 2

    def find():
        """The runs between the state's dates, as they are when it is asked: the
        suite's, or the PRs' that the state follows."""
        since, until = watch.span(state)
        if not state['prs']:
            return watch.recent(list_runs, tracker_issues, list_jobs, since, until,
                                args.base, args.suite, args.most, args.least)
        prs = watched_prs(args, state, since)
        builds = list_builds(f'{places.pulpito()}/?date={since:%Y-%m-%d}&to_date={until:%Y-%m-%d}')
        runs, left, tests = watch.pr_runs(prs, builds, tracker_issues, build_reader(args),
                                          since, until, watch_users(state), args.most)
        state['tests'] = tests
        state['titles'] = {number: pr['title'] for number, pr in prs.items()}
        return runs, left

    if sys.stdin.isatty() and sys.stdout.isatty() and not args.plain:
        if given:
            state.update(given=given, found=[], found_at=None, review=review, left=left)
        elif not review:
            # The watchers' watch of the runs kept, not a review of them, though the runs
            # were a review's: W finishes each run alone.
            state.update(review=False, left=[])
        watch.keep(args.cache, state)
        try:
            make_judge(args.judge, args.settings['agents'])
            make_analyst(args, fallback=True)
        except ValueError as e:
            print(f'error: {e}', file=sys.stderr)
            return 2

        # One limit for the agents of every run: so many turns of the judge, and of the
        # analyst, as the settings say a review has.
        turns = {kind: threading.BoundedSemaphore(n) for kind, n in
                 (('judge', args.judges_at_once), ('analyst', args.lessons_at_once))
                 if isinstance(n, int)}

        made = []

        def review_of(run):
            one = run_args(args, run)
            review, load = reviewing(one, problems,
                                     make_judge(one.judge, one.settings['agents']),
                                     make_analyst(one, fallback=True))
            review.turns = turns
            made.append(review)
            return review, load

        stale_core()
        leave = {}
        print(tui.watch_runs(state, review_of, find, args.cache, args.base, leave,
                             getattr(args, 'library', None)))

        def stop():
            for review in made:
                review.session.stop.set()
                review.stop()
        return finish_clean(args, leave, stop)

    runs = given
    whose = (f'runs of {watch.following(state)}' if state['prs'] else
             f'{args.suite} runs of {args.base}, and of its QA batches,')
    # Each run left out of a review is named.
    say_left(left, say, most=None)
    if not runs:
        try:
            with slowly(f'Finding the {whose} from {first:%Y-%m-%d} to {last:%Y-%m-%d}...'):
                runs, left = find()
        except (urllib.error.URLError, ValueError) as e:
            print(f'error: {e}', file=sys.stderr)
            return 2
        say_left(left, say)
        if state['prs']:
            print('\n'.join(watch.pr_lines(state['tests'], state.get('titles'))))
    if not runs:
        print(f'error: pulpito has no {whose} from {first:%Y-%m-%d} to {last:%Y-%m-%d}. Name '
              'the runs to watch.', file=sys.stderr)
        return 2
    say(f'{len(runs)} runs, triaged by the tree and the records, with no AI:')
    for run in runs:
        say(f'  {run}')

    def triage(run):
        try:
            session = start(run_args(args, run), problems, quiet)
        except (urllib.error.URLError, ArchiveError) as e:
            say(f'{run}: not triaged: {e}')
            return None
        report.write(session.out, run, session.results, header=session.header)
        say(f'{run}: {len(session.results)} failed or dead jobs. Report: '
            f'{session.out}/report.md')
        return session

    with concurrent.futures.ThreadPoolExecutor(RUNS_AT_ONCE) as pool:
        sessions = [s for s in pool.map(triage, runs) if s]
    runs = [s.run for s in sessions]
    failures = watch.combine([r for s in sessions for r in s.results])
    out = args.out or os.path.join(args.cache, 'watch',
                                   datetime.datetime.now().strftime('%Y-%m-%d_%H%M%S'))
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, 'watch.md'), 'w') as f:
        f.write(watch.markdown(failures, runs, args.base,
                               {s.run: len(s.results) for s in sessions}))
    print('\n'.join(watch.summary(failures, runs, args.base, args.top)))
    print(f'Report: {out}/watch.md')
    return 0


def cmd_answers(args, problems):
    """Write the answers people gave for the jobs of the runs on the RADOS wiki, or
    with --tracker, those the tracker's issues give by linking to jobs."""
    if args.tracker:
        return tracker_answers(args)
    key = tracker_key(args.settings.get('tracker_key'))
    if not key:
        print('error: reading the wiki needs a tracker API key. Set REDMINE_API_KEY or '
              'the tracker_key setting (qa_triage setup).', file=sys.stderr)
        return 2
    try:
        sections = answers.parse(answers.wiki_text(key, args.project, args.page))
    except (urllib.error.URLError, OSError, KeyError, ValueError) as e:
        print(f'error: cannot read the wiki page {args.project}/{args.page}: {e}',
              file=sys.stderr)
        return 2
    print(f'{sum(len(jobs) for jobs in sections.values())} jobs in {len(sections)} sections '
          f'of {args.project}/{args.page}')
    found = answers.gather(sections, tracker_issue, list_runs, list_jobs)
    directory = args.out or os.path.join(args.cache, 'answers')
    written = answers.write(found, directory, f'the wiki page {args.project}/{args.page}')
    print(f'{sum(len(a) for a in found.values())} jobs in {len(written)} runs: {directory}. '
          'To learn from them, use qa_triage run <run> --known <its file>.')
    return 0


def held_out(args, corpus, canonical_of=str):
    """[(Job, its answer)] of the jobs of corpus that the holdout setting's runs
    answer: held out of learning, so that a change may not place fewer of them
    rightly; and the runs, {run: {job id: answer}}."""
    runs = score.held_out(args.settings.get('holdout'))
    return [(job, canonical_of(runs[job.run][job.id])) for job in corpus
            if job.id in runs.get(job.run, {})], runs


def approving(args, interactive=None):
    """What Doubt needs to bring the library up to date, ask before changing it and
    publish the change: {approve, library, publish}. interactive is False where no
    one can be asked now, as on the review's screen."""
    return approve.doubting(args.settings, args.cache, getattr(args, 'library', None),
                            interactive)


def clean_where(args):
    """Where qa_triage's things are for args, or None, with the error said, if the cache
    is a place that must not be cleaned."""
    try:
        return clean.Where(args.cache, args.worktrees, args.git, os.path.expanduser('~'),
                           getattr(args, 'within', None) or ())
    except clean.Unsafe as e:
        print(f'error: {e}', file=sys.stderr)
        return None


def cmd_clean(args, problems):
    """Delete what qa_triage keeps on this computer (see clean.py)."""
    where = clean_where(args)
    if not where:
        return 2
    terminal = sys.stdin.isatty() and sys.stdout.isatty()
    if args.older_than is None and not args.all:
        if not terminal:
            print('error: clean needs a terminal, or --older-than DAYS, or --all',
                  file=sys.stderr)
            return 2
        from . import cleanscreen
        return cleanscreen.run(where, args.lock, config.user_file())
    try:
        with clean.exclusive(args.lock, where.cache):
            found = clean.find(where, err)
            for line in found.problems:
                print(line, file=sys.stderr)
            if args.all:
                go, kept = clean.overview(found, where, config.user_file(), args.drop_unshared)
                print('This would be deleted:' if args.dry_run else 'This will be deleted:')
                print('\n'.join(f'  {line}' for line in go))
                print('This stays:\n' + '\n'.join(f'  {line}' for line in kept))
                wanted = None
            else:
                chats = [c for c in clean.not_used_since(found.chats, args.older_than)
                         if c.kind in ('claude', 'bob') and not c.running]
                wanted = [i for i in clean.not_used_since(
                    found.runs + found.checkouts + found.work, args.older_than)] + chats
                print(f'Not used for {args.older_than} days:')
                for item in wanted:
                    print(f'  {item.kind:<9}{clean.size_text(item.total()):>10}  '
                          f'{item.label}  (last used {clean.ago(item.last_used())})')
                print(f'{len(wanted)} in all, {clean.size_text(sum(i.total() for i in wanted))}.')
                if not wanted:
                    return 0
            if args.dry_run:
                print('Nothing deleted (--dry-run).')
                return 0
            if not args.yes:
                if not terminal:
                    print('error: say --yes to delete without asking', file=sys.stderr)
                    return 2
                if input('Delete them? [y/N] ').strip().lower() not in ('y', 'yes'):
                    print('Nothing deleted.')
                    return 0
            if args.all:
                result = clean.delete_everything(found, where, args.drop_unshared, say=err)
            else:
                result = clean.delete(wanted, where, say=err)
    except clean.InUse as e:
        print(str(e), file=sys.stderr)
        return 1
    print('\n'.join(clean.summary(result)))
    return 1 if result.failed else 0


def finish_clean(args, leave, stop=lambda: None):
    """After the screen has gone, what Clean up and exit asked for, if it did: stop the
    work in the background, delete, and say what was done. The exit status."""
    if not leave.get('clean'):
        return 0
    stop()
    where = clean_where(args)
    if not where:
        return 2
    try:
        lines = clean.clean_everything(where, args.lock, leave['clean'] == 'all', err)
    except clean.InUse as e:
        print(str(e), file=sys.stderr)
        return 1
    print('\n'.join(lines))
    return 0


def cmd_pending(args, problems):
    """List the changes that wait for a person's approval, each with the command
    that shows it, checks it again against the library as it is, and asks; and the
    changes kept in the library here and never pushed, as when a push failed."""
    def changes(held, path=None):
        what = ', '.join(c.get('id', '?') for c in held.get('changes') or []) or 'no record'
        nodes = ', '.join(n.get('file', '?') for n in held.get('nodes') or [])
        made = path and approve.commit_of(path, held, args.problems)
        return f'  changes record {what}' + (f'; nodes {nodes}' if nodes else '') + \
            ''.join(f'\n  {line}' for line in held.get('scope') or []) + \
            (f'\n  to inspect it: git -C {made[0]} show {made[1][:12]}' if made else '')

    waiting = approve.held_in(approve.pending(args.cache))
    edits = approve.held_in(approve.edits(args.cache))
    disputed = approve.held_in(approve.disputed(args.cache))
    labels = unconfirmed_labels(args.labels)
    library = getattr(args, 'library', None)
    kept = share.unpushed(library) if library and share.root(library) else []
    if not waiting and not edits and not disputed and not labels and not kept:
        print('No change waits for approval.')
        return 0
    if waiting or edits:
        print('Press A in the review to go through each of these, or use the commands '
              'below:\n')
    for path, held in waiting:
        print(f'{held.get("job")}: {held.get("summary", "")[:120]}\n{changes(held, path)}'
              f'\n  qa_triage doubt {held.get("job")} --proposal {path}')
    if edits:
        print('\nChanges that edit records or nodes, rather than only adding to them. '
              'These need your approval even where additions are kept automatically:')
    for path, held in edits:
        print(f'{held.get("job")}: {held.get("summary", "")[:120]}\n{changes(held, path)}'
              f'\n  qa_triage doubt {held.get("job")} --proposal {path}')
    if disputed:
        print('\nChanges for answers that dispute the people\'s. They are kept for someone '
              'who agrees with the analyst:')
    for path, held in disputed:
        people = held.get('disputes') or {}
        print(f'{held.get("job")}: {held.get("summary", "")[:120]}\n{changes(held)}\n'
              f'  {people.get("by")} expected {people.get("expected")}, the analyst says '
              f'{held.get("expected")}\n'
              f'  qa_triage settle {held.get("job")} {held.get("expected")} --why ...')
    if labels:
        print(f'\nJobs settled for a person that nobody has confirmed yet ({len(labels)}). '
              'Settling one again, as yourself, confirms it. qa_triage score shows what '
              'they change.')
    for job, problem, where in labels:
        print(f'  {job.path}: {problem or "new"}, {where}\n'
              f'    qa_triage settle {job.path} {problem or "new"} --why ...')
    if kept:
        print(('\n' if waiting or edits or disputed or labels else '') +
              f'Changes kept in the library here and never pushed ({len(kept)}), as when a '
              'push failed: no one else has them. Press A in the review of any run to push '
              'or drop each:')
        print('\n'.join(_change_line(c) for c in kept))
    return 0


def memory_dir(args):
    """The library's memory: beside its settled jobs."""
    return os.path.join(os.path.dirname(os.path.abspath(args.labels)), 'memory')


def precision_file(args):
    """Where the library keeps how often the jobs people answered were placed rightly
    in each problem (score.precision): beside its settled jobs."""
    return os.path.join(os.path.dirname(os.path.abspath(args.labels)), 'precision.yaml')


def stats_file(args):
    """Where the library keeps how broad each leaf of the tree is (breadth.py):
    beside its settled jobs."""
    return os.path.join(os.path.dirname(os.path.abspath(args.labels)), 'tree-stats.yaml')


def cmd_remember(args, problems):
    """Write the library's memory: what people placed each way a job failed in, from
    the runs triaged with their answers."""
    answers_dir = args.answers or os.path.join(args.cache, 'answers')
    first, issues = {}, {}

    def issue_of(number):
        if number not in issues:
            issues[number] = tracker_issue(number)
        return issues[number]

    def canonical_of(number):
        if number not in first:
            first[number] = canonical(number, issue_of)
        return first[number]

    def title_of(number):
        try:
            return issue_of(number).get('subject')
        except (urllib.error.URLError, OSError, KeyError, ValueError):
            return None

    # The memory remembers nothing of the runs held out of learning.
    held = score.held_out(args.settings.get('holdout'))
    triaged = [found for found in score.runs(answers_dir, args.runs or runs_dir(args),
                                             settled_by_people(args.labels))
               if found[0] not in held]
    if not triaged:
        # Writing now would empty the statistics, as when no job could be downloaded.
        print(f'No triaged run in {args.runs or runs_dir(args)} has answers in {answers_dir}, '
              'so the memory and the statistics are left as they are.', file=sys.stderr)
        return 1
    jobs = {}
    found = memory.build(triaged, canonical_of, jobs)
    named = {i for signatures in found.values() for answers in signatures.values()
             for i in answers}
    written = memory.write(memory_dir(args), found,
                           {i: title_of(i) for i in sorted(named) if str(i).isdigit()}, jobs)
    forgotten = memory.forget(memory_dir(args), held)
    print(f'{sum(len(s) for s in found.values())} ways of failing, from {len(written)} runs, '
          f'in {memory_dir(args)}' +
          (f'; removed the memory of {len(forgotten)} runs held out of learning'
           if forgotten else ''))
    # And how often each problem's placements were right, for people to weigh them by.
    with open(precision_file(args), 'w') as f:
        f.write('# How often the jobs people answered that qa_triage placed in each problem '
                'were placed\n# rightly, from qa_triage remember: report.PRECISION.\n')
        yaml.safe_dump(score.precision(score.score(triaged, problems, canonical_of)), f,
                       sort_keys=True, width=1000)
    # And how broad each leaf of the tree is, and how often each path is taken.
    breadth.write(stats_file(args), breadth.tree_stats(triaged, found))
    return 0


def cmd_score(args, problems):
    """How often the tree and the records gave the answers people gave, for the runs
    triaged before."""
    answers_dir = args.answers or os.path.join(args.cache, 'answers')
    runs_ = args.runs or runs_dir(args)
    settled = settled_by_people(args.labels)
    try:
        triaged = score.runs(answers_dir, runs_, settled)
        as_given = score.runs(answers_dir, runs_)
    except OSError as e:
        print(f'error: cannot read the answers in {answers_dir}: {e}', file=sys.stderr)
        return 2
    first = {}

    def canonical_of(number):
        if number not in first:
            first[number] = canonical(number, tracker_issue)
        return first[number]

    print(f'{len(triaged)} runs of {answers_dir} were triaged in {runs_}.')
    out = score.lines(score.score(triaged, problems, canonical_of), args.most)
    # The answers as people gave them, apart from those settled since, which may be
    # an assistant's, and which a lesson's dispute can bring nearer the tool's.
    otherwise = sum(1 for run, answers, _ in as_given for job, answer in answers.items()
                    if f'{run}/{job}' in settled and settled[f'{run}/{job}'] != answer)
    if otherwise:
        given = score.score(as_given, problems, canonical_of)['total']
        waiting = len(unconfirmed_labels(args.labels))
        out.insert(1, f'Against the answers as the wiki and the tracker gave them, before '
                      f'{otherwise} of them were settled differently: {given["right"]} of '
                      f'{given["jobs"]} ({100 * given["right"] // max(1, given["jobs"])}%)' +
                      (f'; {waiting} jobs were settled for a person and are waiting for someone '
                       'to confirm them (qa_triage pending)' if waiting else '') + '.')
    print('\n'.join(out))
    return 0


def tracker_answers(args):
    """Write the answers the tracker's issues give, by linking to the jobs that are
    examples of them, for the projects and the time --projects and --since say."""
    found, read = {}, 0
    for project in args.projects.split(','):
        query = (f'project_id={urllib.parse.quote(project)}&status_id=*'
                 f'&updated_on=%3E%3D{args.since}&sort=updated_on:desc')
        try:
            issues = list(tracker_issues(query))
        except (urllib.error.URLError, OSError, KeyError, ValueError) as e:
            print(f'error: cannot list the issues of {project}: {e}', file=sys.stderr)
            return 2
        read += len(issues)
        print(f'{project}: {len(issues)} issues updated since {args.since}')
        for run, jobs in answers.harvest(
                issues, tracker_issue, lambda n: canonical(n, tracker_issue), say=err,
                cache=os.path.join(args.cache, 'tracker')).items():
            found.setdefault(run, {}).update(jobs)
    directory = args.out or os.path.join(args.cache, 'answers-tracker')
    written = answers.write(found, directory, 'the tracker')
    print(f'{sum(len(a) for a in found.values())} jobs in {len(written)} runs, from {read} '
          f'issues: {directory}. To learn from them, use qa_triage run <run> --known '
          '<its file>.')
    return 0


# What the analyst is asked about a record whose tracker issue has news.
REFRESH = ('People have written about this record\'s tracker issue since it was made: '
           'tracker-{n}.txt has the issue, its comments and its pull requests. What they '
           'wrote is the answer to learn from: what the problem really was, and how it was '
           'fixed. Bring the record in line with it: its notes should say the cause they '
           'found, and its confirm checks find that cause, not only its symptom; if it was '
           'fixed, its fixes should give the pull request and fixed_in, as the tracker '
           'does; if the issue duplicates another, the jobs belong to that one. If the tree '
           'stops at a symptom of it, teach the tree the cause. If the record says all that '
           'already, say that the result is right, and change nothing.')


def cmd_outcomes(args, problems):
    """Recheck the records whose tracker issues people have written on since they
    were last checked, and with --learn, have the analyst learn from what they
    wrote."""
    state = os.path.join(args.cache, 'outcomes.json')
    try:
        with open(state) as f:
            seen = json.load(f)
    except (OSError, ValueError):
        seen = {}
    analyst = None
    if args.learn:
        try:
            analyst = make_analyst(args, fallback=True)
        except ValueError as e:
            print(f'error: {e}', file=sys.stderr)
            return 2
        if not analyst or unready(analyst):
            print(f'error: {unready(analyst) if analyst else "no analyst"}', file=sys.stderr)
            return 2
    news = []
    for p in problems:
        try:
            issue = tracker_issue(p.id)
        except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
            print(f'{p.id}: cannot read its issue ({e})')
            continue
        before = '' if args.all else seen.get(p.id, '')
        if issue.get('updated_on', '') <= before:
            continue
        comments = [j for j in issue.get('journals', [])
                    if (j.get('notes') or '').strip() and j.get('created_on', '') > before]
        fields = {c['name']: c.get('value') for c in issue.get('custom_fields', [])}
        pulls = pull_numbers(issue)
        print(f'{p.id} {issue["status"]["name"]}: {len(comments)} comment'
              f'{"" if len(comments) == 1 else "s"}' +
              (f', fixed in {fields["Fixed In"]}' if fields.get('Fixed In') else '') +
              (f', pull request {", ".join(pulls)}' if pulls else '') + f': {p.title}')
        news.append((p, issue))
    if not args.learn:
        print(f'{len(news)} records have news. Run qa_triage outcomes --learn to have the '
              'analyst learn from them.')
        return 0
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

    patterns = args.corpus or [os.path.join(runs_dir(args), '*', 'results.json')]
    earlier = sorted({path for pattern in patterns for path in glob.glob(pattern)})
    corpus, history = load_corpus(earlier), load_history(earlier)
    for p, issue in news[:args.max]:
        job = None
        for example in p.examples:
            run, _, jid = example.rpartition('/')
            found = jobs_for(run).get(jid)
            if found and files_for(found).glob('teuthology.log'):
                job = found
                break
        if not job:
            print(f'{p.id}: none of its example jobs can be read, so it is left as it is')
            continue
        target = canonical(p.id, tracker_issue)
        doubt = Doubt(job, files_for(job), args.problems, args.labels, analyst,
                      os.path.join(args.cache, 'outcomes', p.id), files_for, jobs_for,
                      tracker_issue, expected=target, why=REFRESH.format(n=target),
                      by=f'qa_triage ({analyst.name})', label_none=False, corpus=corpus,
                      search=tracker_search, source=source_of(args), nodes_dir=args.nodes,
                      history=history, budget=args.learn_budget, **approving(args))
        try:
            settled = doubt.run()
        except JudgeError as e:
            print(f'{p.id}: not settled: {e}')
            continue
        print(f'{p.id}: ' + (f'kept, wrote {", ".join(doubt.written)}' if doubt.written else
                             'nothing to change' if settled else 'not settled') +
              f' (cost {doubt.cost() or 0:.2f}); see {doubt.workdir}/analysis.md')
        seen[p.id] = issue.get('updated_on', '')
        os.makedirs(os.path.dirname(state), exist_ok=True)
        with open(state, 'w') as f:
            json.dump(seen, f, indent=1)
    return 0


def cmd_share(args, problems):
    """Propose what was learned to the shared library: see share.py."""
    directory = args.library or os.path.dirname(os.path.abspath(args.problems))
    if not share.root(directory):
        print(f'error: {directory} is not in a git repository (the DB, --db or the db '
              'setting, holds the shared library)', file=sys.stderr)
        return 2
    found = share.changes(directory)
    if not found:
        print('Nothing to share: the library has no changes.')
        return 0
    print(f'{directory}: {share.summary(found)}:')
    print('\n'.join(f'  {path}' for paths in found.values() for path in paths))
    if not args.yes and sys.stdin.isatty():
        if input('Share them so everyone gets them once they are reviewed? [y/N] '
                 ).strip().lower()[:1] != 'y':
            print('Nothing shared.')
            return 0
    try:
        print(share.share(directory, args.message))
    except (RuntimeError, OSError, subprocess.SubprocessError) as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    return 0


PRUNED = ('the archive has removed its daemon logs (remote/) since, so verify cannot '
          'tell')


def pruned(files):
    """True if the archive has removed the job's daemon logs: it ran on test machines
    (its config names targets) and has no files under remote/ now. The archive prunes
    them some weeks after a run, and keeps teuthology.log."""
    if files.glob('remote/*/*') or files.glob('remote/*/*/*'):
        return False
    try:
        config = yaml.safe_load(files.text('config.yaml') or '')
    except yaml.YAMLError:
        return False
    return isinstance(config, dict) and bool(config.get('targets'))


def kept_files_say(p, r):
    """True if what the archive keeps of r.job is enough to say that record p does
    not place it: a match key does not fit the job, or a check of p that failed reads
    a file the archive keeps (not the daemon logs under remote/)."""
    if any(not regex.search(getattr(r.job, name)) for name, regex in p.match.items()):
        return True
    return any(pid == p.id and bool(hits) == (kind == 'exclude')
               and not check.file.startswith('remote/')
               for pid, kind, check, hits in r.checks)


def cmd_verify(args, problems):
    """Check that each record still matches every one of its example jobs, that
    the settled jobs are placed where people settled them, and that the tree still
    explains each node's examples. As a lesson's checks count them, an example, and a
    job an agent settled, are placed rightly in a record that lists their issue under
    also too, which the line says. A job whose archive is gone is skipped. One that
    fails after the archive removed its daemon logs is unverifiable, not failed,
    unless the files the archive keeps show that it fails."""
    failed = 0
    runs = {}

    def kept(job):
        """The job's files, or None if its archive is gone."""
        try:
            files = files_of(args, job)
            return files if files.glob('teuthology.log') else None
        except ArchiveError:
            return None

    def found(example):
        """(the example's Job, its files), or None if its archive is gone."""
        run, _, jid = example.rpartition('/')
        job = jobs_of(run, args.cache).get(jid, Job(run, jid, '', '', ''))
        files = kept(job)
        return (job, files) if files else None

    for p in problems:
        if args.ids and p.id not in args.ids:
            continue
        if not p.examples:
            print(f'{p.id}: no examples to verify')
        for example in p.examples:
            got = found(example)
            if not got:
                print(f'{p.id} {example}: skipped (its archive is gone)')
                continue
            job, files = got
            ok, r = verify.record(p, job, files, args.deep, problems)
            if not ok and pruned(files) and not kept_files_say(p, r):
                print(f'{p.id} {example}: unverifiable ({PRUNED})')
            else:
                failed += not ok
                print(f'{p.id} {example}: {verified(ok, r, p.id)} ({" -> ".join(r.path)})')
            if not ok:
                print(''.join(f'    {line}\n' for line in misses(p, r)), end='')
    by_id = {p.id: p for p in problems}
    for job, expected, who in load_labels(args.labels):
        if args.ids and expected not in args.ids:
            continue
        files = kept(job)
        if not files:
            print(f'{expected or "no record"} {job.path} ({who}): skipped (its archive is gone)')
            continue
        ok, r = verify.settled(problems, job, files, expected, who, args.deep)
        dates = None if ok or expected else \
            by_person(who) and placed(r) and before_filed(args.labels, job.path, placed(r))
        if dates:
            # Settled as no record before the issue it is now placed in was filed: it
            # says only that the failure had no issue then.
            print(f'warn  {job.path} ({who} as no record on {dates[0][:10]}, before '
                  f'{placed(r)} was filed on {dates[1][:10]}): the records place it in '
                  f'{placed(r)}; settle it there to clear this')
            continue
        if not ok and pruned(files) and not (
                expected in by_id and kept_files_say(by_id[expected], r)):
            print(f'{expected or "no record"} {job.path} ({who}): unverifiable '
                  f'({describe(r)}; {PRUNED})')
            continue
        failed += not ok
        print(f'{expected or "no record"} {job.path} ({who}): {verified(ok, r, expected)} '
              f'({describe(r)})' +
              (f'; {settled_note(r, expected)}' if expected and ok and
               settled_note(r, expected) else '') +
              # Where a record that lists it under also places a job a person
              # settled, as it would one an agent settled: why that does not do.
              (f'; {settled_should(expected, who, r.originals)}' if not ok and expected and
               fits(r, expected) else ''))
    for name, f in sorted(learned.FILES.items()):
        if args.ids and name not in args.ids:
            continue
        for example, path in f.examples.items():
            got = found(example)
            if not got:
                print(f'nodes/{name} {example}: skipped (its archive is gone)')
                continue
            job, files = got
            ok, finding, uncited = verify.node(f, path, job, files)
            if not ok and pruned(files):
                print(f'nodes/{name} {example}: unverifiable ({finding.where or "-"}; '
                      f'{PRUNED})')
                continue
            failed += not ok
            why = '' if ok else db.example_misses(finding, path)
            print(f'nodes/{name} {example}: {"ok" if ok else "FAILED"} ({finding.where or "-"}'
                  f', {"conclusive" if finding.conclusive else "inconclusive"}' +
                  (f'; {why}' if why else '') +
                  ''.join(f'; at "{s.node}" it answered {s.answer} and cited no line'
                          for s in uncited) + ')')
    return 1 if failed else 0


def verified(ok, r, expected):
    """How verify says a record's example or a settled job, which its triage r places
    rightly if ok, came out: "ok"; "ok (via also: <record>)", if it is right only as
    the record r places it in lists expected under also; or "FAILED"."""
    if not ok:
        return 'FAILED'
    record = verify.via_also(r, expected)
    return f'ok (via also: {record})' if record else 'ok'


def cmd_open(args, problems):
    """Open a file of a job's archive at a line, such as the report cites as
    file:line, in the editor (the editor setting): on the archive's host, unless
    edit_on is here. 1 if the file is not in the archive."""
    run, jid = job_name(args.job)
    job = Job(run, jid, '', '', '')
    files = files_of(args, job)
    rel, line = args.where, 1
    found = re.fullmatch(r'(.+):(\d+)', args.where)
    try:
        if found and not files.glob(args.where):
            rel, line = found.group(1), int(found.group(2))
        if not files.glob(rel):
            print(f'{rel}: not in the archive of {run}/{jid}. To list its files, run '
                  f'qa_triage files {run}/{jid}', file=sys.stderr)
            return 1
        argv = editor.argv(files, job, rel, line, args.settings.get('editor'),
                           args.settings.get('edit_on') == 'here', args.cache)
    except ArchiveError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    try:
        return subprocess.run(argv).returncode
    except OSError as e:
        print(f'error: {argv[0]}: {e}', file=sys.stderr)
        return 2


# What files lists without a glob: the top of the archive and the daemons' logs.
LISTED = ('*', 'remote/*/log/*', 'remote/*/log/*/*')


def cmd_files(args, problems):
    """The files of a job's archive that a glob matches, with their sizes."""
    run, jid = job_name(args.job)
    files = files_of(args, Job(run, jid, '', '', ''))
    try:
        for pattern in [args.glob] if args.glob else LISTED:
            for rel, size in files.glob(pattern):
                print(f'{rel}  {size}')
    except ArchiveError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    return 0


# The most times --relearn teaches a lesson, each time with another of its jobs.
TRIES = 3


def cmd_teach(args, problems):
    """Teach the analyst what the tree and the records get wrong most often, against
    the answers people gave: one lesson for each kind of mistake, the commonest
    first, on one of its jobs, with the people's answer. A lesson's change is checked
    against every job triaged before, so each teaches all the jobs of its kind."""
    answers_dir = args.answers or os.path.join(args.cache, 'answers')
    runs_ = args.runs or runs_dir(args)
    try:
        analyst = make_analyst(args, fallback=True)
    except ValueError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    if not analyst or unready(analyst):
        print(f'error: {unready(analyst) if analyst else "no analyst: give --analyst"}',
              file=sys.stderr)
        return 2
    first = {}

    def canonical_of(number):
        if number not in first:
            first[number] = canonical(number, tracker_issue)
        return first[number]

    earlier = sorted(glob.glob(os.path.join(runs_, '*', 'results.json')))
    corpus, history = load_corpus(earlier), load_history(earlier)
    known = {p.id for p in problems} | {a for p in problems for a in p.also}
    # No lesson is taught from the runs held out of learning, but for their jobs that
    # people placed in an issue no record names: held out, an issue only they answered
    # would never be taught at all.
    holdout, held = held_out(args, corpus, canonical_of)
    triaged = score.teachable(score.runs(answers_dir, runs_, settled_by_people(args.labels)),
                              held, known)
    lessons = score.curriculum(score.score(triaged, problems, canonical_of), known)
    if args.leaves != 'all':
        # The lessons whose jobs end at a broad leaf of the tree, which ask the analyst
        # to split it, or the others: for a stronger analyst to teach the former.
        lessons = [lesson for lesson in lessons
                   if breadth.ends_broad(lesson[2], problems) == (args.leaves == 'broad')]
    # What a person, or another agent, would have the analyst know for a lesson:
    # {lesson: text}; a lesson with a hint is taught again, if it was taught before.
    hints = {}
    if args.hints:
        with open(args.hints) as f:
            hints = {str(k): str(v) for k, v in (yaml.safe_load(f) or {}).items()}
    # Several can teach at once, each its share of the lessons (--shard k/N), each
    # keeping what it taught in a file of its own, and skipping what any taught.
    shard, shards = (int(n) for n in (args.shard or '0/1').split('/'))
    state_file = os.path.join(args.cache, 'taught.json' if shards == 1 else
                              f'taught-{shard}.json')
    taught, before = {}, {}
    for path in glob.glob(os.path.join(args.cache, 'taught*.json')):
        with open(path) as f:
            (taught if path == state_file else before).update(json.load(f))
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

    print(f'{len(lessons)} kinds of mistake in {len(triaged)} runs; teaching at most '
          f'{args.most}, the commonest first.' +
          (f' {len(held)} runs are held out of learning.' if held else ''))
    done = 0
    for number, (said, answer, examples) in enumerate(lessons):
        key = f'{said or "new"}->{answer}'
        if done == args.most:
            break
        last = {**before, **taught}.get(key)
        if number % shards != shard or (last and key not in hints and (
                not args.relearn or last.get('tries', 1) >= TRIES)):
            continue
        # Taught again, it is taught with another of its jobs; and with the next one
        # whose logs the archive still has.
        tries = (last or {}).get('tries', 1 if last else 0)
        job = None
        for run, entry in examples[tries % len(examples):] + examples[:tries % len(examples)]:
            job = jobs_for(run).get(entry['job'])
            if job and files_for(job).glob('teuthology.log'):
                break
            job = None
        if not job:
            print(f'{key}: none of its {len(examples)} jobs has its logs in the archive')
            continue
        # A lesson before may have taught these jobs already: the records now say.
        if fits(Triage(db.load(args.problems)).run(job, files_for(job)), answer):
            print(f'{key}: learned already, by an earlier lesson')
            taught[key] = {'job': job.path, 'settled': True, 'jobs': len(examples),
                           'cost': 0, 'by': 'an earlier lesson'}
            continue
        done += 1
        print(f'{key}: {len(examples)} jobs; teaching with {run}/{job.id}')
        recorded = {k: entry.get(k) for k in ('verdict', 'problem', 'path', 'notes')}
        others = sorted({f'{r}/{e["job"]}' for r, e in examples} - {job.path})
        why = (f'People placed {len(examples)} jobs that the tool placed in '
               f'{said or "no known problem"} in {answer}, this one among them.'
               if answer in known else
               f'People placed {len(examples)} jobs in {answer}, this one among them, and no '
               'record names it yet: the tool placed them in ' +
               ', '.join(sorted({f'{answer}, by the memory of what people answered alone'
                                 if e.get('problem') == answer else
                                 e.get('problem') or 'no known problem' for _, e in examples})) +
               '. A record for it should place them all; others are ' +
               ', '.join(others[:5]) + '.')
        if key in hints:
            why += f' Doubts about how this was taught before, to weigh: {hints[key]}'
        doubt = Doubt(job, files_for(job), args.problems, args.labels, analyst,
                      os.path.join(args.cache, 'teach', key.replace('>', '')),
                      files_for, jobs_for, tracker_issue, expected=answer,
                      why=why,
                      by=f'{args.source}, via qa_triage ({analyst.name})', recorded=recorded,
                      corpus=corpus, search=tracker_search, label_none=False,
                      source=source_of(args), nodes_dir=args.nodes, history=history,
                      budget=args.learn_budget, want_sure=True, said_by_people=True,
                      holdout=holdout, **approving(args))
        try:
            settled = doubt.run()
        except JudgeError as e:
            settled = None
            print(f'{key}: {e}')
        held, disputed = getattr(doubt, 'held', None), getattr(doubt, 'disputed', None)
        taught[key] = {'job': job.path, 'settled': bool(settled), 'jobs': len(examples),
                       'cost': doubt.cost(), 'tries': tries + 1,
                       **({'held': held} if held else {}),
                       **({'disputed': disputed} if disputed else {}),
                       **({'kept': doubt.kept} if getattr(doubt, 'kept', None) else {})}
        with open(state_file, 'w') as f:
            json.dump(taught, f, indent=1)
        print(f'{key}: {"learned" if settled else "held for approval" if held else "not settled"}'
              f'; cost {doubt.cost()}')
    disputes = {k: t for k, t in taught.items() if t.get('disputed') and not t.get('settled')}
    if disputes:
        print(f'\nThe analyst disputes what people answered for {len(disputes)} lessons, and its '
              'evidence passed the checks. You decide each one. If you agree with the '
              'analyst, run qa_triage settle <job> <id> --why ... to keep its change. To '
              'discuss it first, run qa_triage doubt <job> --interactive:')
        for k, t in sorted(disputes.items()):
            print(f'  {k}: the analyst says {t["disputed"]}' +
                  (' and changed the library for it' if t.get('kept') else '') +
                  f': {t["job"]}')
    print('Triage the runs again, then qa_triage score, to see what was learned.')
    return 0


def cmd_doubt(args, problems):
    """Question the result for a job: an agent finds the cause, and fixes the
    records if the result was wrong."""
    args.corpus = args.corpus or [os.path.join(runs_dir(args), '*', 'results.json')]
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
    results = args.results or os.path.join(runs_dir(args), run, 'results.json')
    if os.path.exists(results):
        with open(results) as f:
            entry = next((e for e in json.load(f) if e['job'] == jid), None)
        if entry:
            recorded = {k: entry[k] for k in ('verdict', 'problem', 'path', 'notes')}
            if entry.get('judge'):
                recorded['judge'] = {k: entry['judge'].get(k)
                                     for k in ('judge', 'verdict', 'problem', 'summary')}
    try:
        analyst = make_analyst(args, fallback=True)
    except ValueError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    if not analyst:
        print('error: no analyst. Use --analyst, or set analyst in a config file (see '
              'examples/).', file=sys.stderr)
        return 2
    if unready(analyst):
        print(f'error: {unready(analyst)}', file=sys.stderr)
        return 2
    earlier = sorted({path for pattern in args.corpus for path in glob.glob(pattern)})
    held = {}
    if args.proposal:
        # A change kept for approval is checked where it was made: its quotes are of
        # what the analyst asked for there, and who doubted the job, and why, stand.
        with open(args.proposal) as f:
            held = json.load(f)
        args.out = args.out or held.get('workdir')
        args.says = args.says or held.get('expected')
        args.why = args.why or held.get('why') or ''
        if held.get('by'):
            args.by = held['by']
    doubt = Doubt(job, files_for(job), args.problems, args.labels, analyst,
                  args.out or os.path.join(runs_dir(args), run, f'doubt-{jid}'),
                  files_for, jobs_for, tracker_issue, expected=args.says, why=args.why,
                  by=args.by, recorded=recorded, corpus=load_corpus(earlier),
                  doubted=bool(args.why or args.says),
                  interactive=args.interactive, write=not args.dry_run,
                  search=tracker_search, source=source_of(args), nodes_dir=args.nodes,
                  history=load_history(earlier),
                  said_by_people=not str(args.by).startswith('qa_triage'), firm=True,
                  holdout=held_out(args, load_corpus(earlier))[0],
                  **dict(approving(args), **({'scope_hold': None} if args.proposal else {})))
    try:
        if args.proposal:
            # A change kept for approval: checked again, and asked about.
            # Its session, so that what the analyst asked for there is kept.
            doubt.session = held.get('session') or doubt.session
            settled, _ = doubt.settle(held)
            if settled:
                approve.approved(args.proposal, held)
        else:
            settled = doubt.run()
    except JudgeError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    if doubt.cost() is not None:
        print(f'Cost: analyst {analyst.name} {doubt.cost():.2f} {analyst.unit} in '
              f'{len(doubt.costs)} turn{"" if len(doubt.costs) == 1 else "s"}.')
    print(f'Analysis: {doubt.workdir}/analysis.md')
    return 0 if settled else 1


def cmd_settle(args, problems):
    """Say, as a person, what a job is: kept with the library's settled jobs, which no
    change may move, and which score, teach and remember take instead of the answers
    gathered from the wiki and the tracker. The records must place the job so already:
    if they do not, doubt it, for the analyst to change them."""
    try:
        run, jid = job_name(args.job)
    except ValueError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    job = {j.id: j for j in list_jobs(run)}.get(jid)
    if not job:
        print(f'error: pulpito has no job {jid} in {run}', file=sys.stderr)
        return 2
    want = problem_id(args.problem)
    r = Triage(problems).run(job, files_of(args, job))
    # The change the analyst made when it disputed the people's answer, if it did.
    path = approve.kept(approve.disputed(args.cache), job) \
        if getattr(args, 'cache', None) else ''
    held = None
    if path and os.path.exists(path):
        with open(path) as f:
            held = json.load(f)
    if placed(r) != want and held and problem_id(held.get('problem')) == want:
        # The person agrees with the analyst: its change is checked again and kept.
        if args.dry_run:
            print(f'{job.path}: would keep the analyst\'s change ({path}) and settle it in '
                  f'{want or "no record"} by {args.by} (not written: --dry-run)')
            return 0
        print(f'{job.path}: keeping the analyst\'s change, which placed it in '
              f'{want or "no record"}')
        if cmd_doubt(argparse.Namespace(**dict(
                vars(args), proposal=path, says=args.problem, interactive=False,
                analyst=None, results=None, corpus=getattr(args, 'corpus', None),
                out=None)), problems):
            return 1
        if args.nodes:
            learned.load(args.nodes)
        r = Triage(db.load(args.problems)).run(job, files_of(args, job))
    if placed(r) != want:
        print(f'error: the records place {job.path} in {placed(r) or "no record"}, not in '
              f'{want or "no record"}. Use qa_triage doubt with --says to have the analyst '
              'change them.',
              file=sys.stderr)
        return 1
    if not args.dry_run:
        save_label(args.labels, job, want, args.by, args.why, describe(r),
                   confirmed=not getattr(args, 'unconfirmed', False))
        if path and os.path.exists(path):
            # The analyst's change answered otherwise: the person decided against it.
            os.remove(path)
    print(f'{job.path}: settled in {want or "no record"} by {args.by}' +
          (', for a person to confirm' if getattr(args, 'unconfirmed', False) else '') +
          (' (not written: --dry-run)' if args.dry_run else ''))
    return 0


# The tracker's statuses of an issue that is no longer worked on.
CLOSED = ('Resolved', 'Closed', 'Rejected', "Won't Fix", "Can't reproduce", 'Duplicate')


def cmd_stale(args, problems):
    """The records that may have had their day, for a person to retire, or to keep
    to catch the problem if it comes back; nothing is changed. A record is stale if
    its tracker issue is closed, or its PR merged, and it placed no job of the runs
    triaged in the last --days days; one whose issue duplicates another should be the
    other's; and one that placed no job of them at all, and has no example, has never
    been seen to work."""
    patterns = args.corpus or [os.path.join(runs_dir(args), '*', 'results.json')]
    seen = {}
    for path in sorted({p for pattern in patterns for p in glob.glob(pattern)}):
        with open(path) as f:
            for e in json.load(f):
                day = memory.run_date(e.get('run') or os.path.basename(os.path.dirname(path)))
                if e.get('problem') and day:
                    seen[e['problem']] = max(day, seen.get(e['problem'], day))
    today, found = datetime.date.today(), []
    for p in sorted(problems, key=lambda p: p.id):
        last = seen.get(p.id)
        since = f'last placed a job in a run from {last}' if last else 'placed no job'
        try:
            if db.is_pr(p.id):
                pr = pull_request(p.id[2:])
                state = 'merged' if pr['merged'] else pr['state']
                done = pr['merged'] or pr['state'] == 'closed'
            else:
                issue = tracker_issue(p.id)
                state, done = issue['status']['name'], issue['status']['name'] in CLOSED
                other = original(issue)
                if other:
                    found.append((0, p, f'its issue is {other[0]} of {other[1] or "another"}: '
                                        'the record should be for that one'))
                    continue
        except (urllib.error.URLError, OSError, KeyError, ValueError) as e:
            print(f'{p.label}: could not be read ({e})', file=sys.stderr)
            continue
        if done and (not last or (today - last).days > args.days):
            found.append((1, p, f'{state} on the tracker, and it {since}. Retire it, or keep '
                                'it to catch the problem if it comes back'))
        elif not last and not p.examples:
            found.append((2, p, f'{state}; it placed no job and has no example'))
    if not found:
        print(f'No record of the {len(problems)} looks stale.')
        return 0
    print(f'{len(found)} of the {len(problems)} records may be out of date (judged by their '
          f'tracker issues and the runs triaged in {", ".join(patterns)}):')
    for _, p, why in sorted(found, key=lambda item: (item[0], item[1].id)):
        print(f'  {p.label}: {short(p.title, 80)}\n      {why}')
    return 0


def cmd_checkout(args, problems):
    """Check out the source a job ran, or the jobs of a run, in worktrees of the
    ceph clone; print where."""
    if not args.git:
        err('error: no ceph clone to check out from. Set git in a config file.')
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


def cmd_tree(args, problems):
    """How the tree does on the answered runs, from what remember kept of them
    (tree-stats.yaml): how many jobs it explained conclusively; its broad leaves, where
    many records, or many issues people placed jobs in, share a leaf the tree cannot
    split; and its nodes no job took."""
    stats = breadth.STATS
    if not stats:
        print(f'No statistics for the tree yet. qa_triage remember writes {stats_file(args)} '
              'from the answered runs that have been triaged.')
        return 1
    root = stats.get('', {})
    jobs = root.get('through', 0)
    ended = sum(s.get('conclusive', 0) for s in stats.values())
    print(f'{jobs} jobs in the answered runs. The tree explained {ended} conclusively '
          f'({100 * ended // max(jobs, 1)}%) and stopped short for {jobs - ended}.')
    rows = []
    for path, s in stats.items():
        found = breadth.broad(path, problems) if s.get('ended') else None
        if found:
            rows.append((s.get('mixed', 0), len(found[0]), path, s))
    rows.sort(key=lambda row: (-row[0], -row[1], row[2]))
    print(f'\n{len(rows)} broad leaves (leaves with {breadth.BROAD_RECORDS} or more records, '
          f'or {breadth.BROAD_MIXED} or more signatures placed in more than one '
          'issue), holding '
          f'{sum(row[3]["ended"] for row in rows)} jobs:')
    print(f'  {"leaf":44} {"ended":>6} {"concl.":>6} {"records":>7} {"issues":>6} '
          f'{"mixed":>5}')
    for mixed, records, path, s in rows[:args.most]:
        print(f'  {path or "(root)":44} {s["ended"]:>6} {s["conclusive"]:>6} {records:>7} '
              f'{s.get("issues", 0):>6} {mixed:>5}')
    idle = sorted(path for path in NODES if not stats.get(path, {}).get('through'))
    print(f'\n{len(idle)} of the tree\'s {len(NODES)} nodes were not reached by any job in '
          'the answered runs' + (':' if idle else '.'))
    for path in idle:
        print(f'  {path or "(root)"}')
    return 0


def cmd_paths(args, problems):
    """Walk each job of the library through the tree, and keep where it went in
    paths/, beside labels/: the settled jobs, and the examples of the records and of
    the nodes. A lesson's checks read there which jobs its change could reach,
    rather than walking them all; each lesson keeps the paths of those it walks, and
    this writes them all again, as after a change to the tree's engine."""
    jobs = {job.path: job for job in load_corpus(glob.glob(os.path.join(runs_dir(args), '*',
                                                                       'results.json')))}
    library = {job.path: jobs.get(job.path, job) for job, _, _ in load_labels(args.labels)}
    runs = {}
    for example in [e for p in problems for e in p.examples] + \
            [e for f in learned.FILES.values() for e in f.examples]:
        if example in library:
            continue
        run, _, jid = example.rpartition('/')
        if example not in jobs and run not in runs:
            try:
                runs[run] = {j.id: j for j in list_jobs(run)}
            except urllib.error.URLError:
                runs[run] = {}
        library[example] = jobs.get(example) or runs.get(run, {}).get(jid) or \
            Job(run, jid, '', '', '')
    if https_base(args.archive):
        print(HTTPS_SLOW)
    print(f'Walking the {len(library)} jobs in the library through the tree...', flush=True)

    def walk(job):
        try:
            files = files_of(args, job)
            return explain(job, files) if files.glob('teuthology.log') else None
        except ArchiveError:
            return None

    found, gone = {}, 0
    with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
        for n, (path, finding) in enumerate(zip(library, pool.map(walk, library.values())), 1):
            if finding is None:
                gone += 1
            else:
                found[path] = finding
            if n % 50 == 0:
                print(f'  {n} of {len(library)}', flush=True)
    directory = paths_dir(args.labels)
    written = save_paths(directory, found, fresh=True)
    print(f'{len(found)} paths in {directory}, {len(written)} files changed' +
          (f'; {gone} jobs left out because their archives are gone' if gone else ''))


def cmd_lint(args, problems):
    """Check the library, as a change to it is checked before it is merged: the
    records, the tree's nodes, the settled jobs and the memory. 1 if any of
    them is wrong."""
    if getattr(args, 'tidy', False):
        for old, new in db.tidy(args.problems, problems):
            print(f'Moved problems/{old} to problems/{new}')
        problems = db.load(args.problems)
    print(f'{len(problems)} problem records in {args.problems} are valid')
    wrong, read = verify.lint(problems, args.nodes, args.labels, memory_dir(args),
                              problems_dir=args.problems)
    print(f'{read}: ' + (f'{len(wrong)} wrong:' if wrong else 'valid'))
    print(''.join(f'  {line}\n' for line in wrong), end='')
    # Not wrong, but slow: a lesson walks the jobs again, as it would without them.
    stale = verify.stale_paths(args.labels)
    if stale:
        print(f'The tree paths of {len(stale)} runs were found by other tree code. '
              'Run qa_triage paths to walk their jobs again.')
    return 1 if wrong else 0


def cmd_duplicates(args, problems, tracker=None):
    """Say which records' tracker issues were closed as duplicates of an issue that has a
    record; with --apply, mark each of them duplicate_of that record, and drop the exclude
    checks that only kept the two apart. It reads the tracker, and changes nothing else."""
    tracker = tracker or tracker_issue
    found, lonely = duplicates.plan(problems, tracker)
    by_id = {p.id: p for p in problems}
    for p, target in found:
        print(f'{p.label}: a duplicate of {db.label(target)}'
              f'{"; would be marked duplicate_of" if not args.apply else ""}')
    for p, target in lonely:
        print(f'{p.label}: a duplicate of {db.label(target)}, which has no record: '
              'nothing changed')
    if not found and not lonely:
        print('No record\'s issue is a duplicate of another that has not been marked.')
    if args.apply:
        for p, target in found:
            dropped = duplicates.apply(p, by_id[target])
            print(f'Wrote {p.source}' +
                  (f', without {dropped} exclude check{"s" if dropped != 1 else ""} '
                   'that copied a confirm' if dropped else ''))
    elif found:
        print('Run with --apply to write them.')
    return 0


def cmd_sql(args, problems):
    """Make the SQLite database of the library and of the runs triaged here again, in
    the cache, and run a query on it; with none, say what it has, by suite."""
    path = args.file or os.path.join(args.cache, store.FILE)
    counts = store.build(path, problems, args.problems, args.labels, memory_dir(args),
                         runs_dir(args))
    if args.tables:
        print(store.SCHEMA.strip())
        return 0
    if not args.query:
        print(f'{path}: ' + ', '.join(f'{n} {table}' for table, n in counts.items()))
        print()
        args.query = 'SELECT * FROM suites'
    try:
        columns, rows = store.query(path, args.query)
    except Exception as e:  # noqa: BLE001 - sqlite3's errors, said as they are
        print(f'error: {e}', file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps([dict(zip(columns, row)) for row in rows], indent=1))
    elif columns:
        print('\n'.join(store.table(columns, rows)))
        print(f'({len(rows)} rows)')
    return 0


def _triaged_runs(directory):
    """[(run, the entries of its results.json, its jobs by status if a quick look kept
    them, True)] of directory's folders."""
    found = []
    for path in sorted(glob.glob(os.path.join(directory, '*', 'results.json'))):
        with open(path) as f:
            results = json.load(f)
        looked = os.path.join(os.path.dirname(path), 'quick.json')
        statuses = None
        if os.path.exists(looked):
            with open(looked) as f:
                statuses = json.load(f).get('statuses')
        found.append((os.path.basename(os.path.dirname(path)), results, statuses, True))
    return found


def cmd_index(args, problems):
    """Write the library's index, a web site of every record: a home page with a card
    for each suite, and a page for each suite, by kind and place in the tree; with
    --runs, a page for each run triaged there too."""
    out = args.out or os.path.join(args.cache, 'index')
    runs = _triaged_runs(args.runs) if args.runs else []
    pages = index.write(problems, out, source=args.source, triage=args.triage, runs=runs)
    print(f'Wrote {sum(p.endswith(".html") for p in pages)} pages of {len(problems)} '
          f'records' + (f' and {len(runs)} runs' if runs else '') + f'. Open {pages[0]}')
    return 0


def cmd_serve(args, problems):
    """Serve the library's index on this computer, with a box to triage a run, which
    qa_triage run triages with these settings: the config's judge, or --judge's (none
    for no AI)."""
    argv = sys.argv[1:]
    before = argv[:argv.index('serve')] if 'serve' in argv else []
    if args.install_launcher:
        for path in serve.install_launcher(before, args.port, args.judge):
            print(f'Wrote {path}')
        print('Choose qa_triage among the applications: it starts serve, or finds it '
              f'running, and opens http://127.0.0.1:{args.port}/. Its output is in serve.log '
              'beside launch.sh.')
        return 0
    before += ['--set', f'judge={args.judge or "none"}']
    site = serve.Site(problems, os.path.join(args.cache, 'serve'), runs_dir(args), before,
                      baseline=os.path.join(args.cache, 'baseline'),
                      proposal=proposal.Proposal(args.labels, os.path.join(args.cache, 'serve')),
                      review_args=args)
    return serve.serve(site, args.port, browse=args.open)


def cmd_config(args, problems):
    """Show the settings, where they came from, and the agents they give."""
    print('# config files read: ' + (', '.join(args.config_files) or 'none'))
    # As the options leave them.
    settings = dict(args.settings, **{key: getattr(args, key) for key in OPTIONS
                                      if getattr(args, key, None) is not None})
    print(yaml.safe_dump(settings, sort_keys=False, width=1000), end='')
    try:
        judge = make_judge(args.judge, args.settings['agents'])
        analyst = make_analyst(args)
    except ValueError as e:
        print(f'# error: {e}')
        return 2
    print(f'# judge: {judge.name if judge else "none"}')
    print(f'# analyst: {analyst.name if analyst else "none"}')
    print('# DB: ' + ('none' if args.database is None else '\n#     '.join(args.database.lines())))
    print(f'# providers: {", ".join(PROVIDERS)}')
    return 0


def run_check(*argv):
    """Run the core's own command argv in a process of its own, as a DB's check does, so that
    the tree of one tool does not meet the other's: its exit code."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, PYTHONPATH=root + os.pathsep + os.environ.get('PYTHONPATH', ''))
    return subprocess.run([sys.executable, *argv], cwd=root, env=env).returncode


def cmd_db(args, problems=None):
    """db check [DIR]: check a DB, as its own CI does: its configuration against the
    schema, qa_triage's lint over its library, bug_scrub's verify over its scrub library.
    1 if anything is wrong, 2 if it cannot be read at all."""
    try:
        if args.directory:
            found = database.open_directory(os.path.abspath(os.path.expanduser(args.directory)))
        else:
            found = database.find(args.db, args.settings['db'], os.environ, args.settings['cache'],
                                  say=err)
    except (ValueError, OSError, subprocess.SubprocessError, RuntimeError) as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    if found is None:
        print('error: there is no DB to check: give its directory', file=sys.stderr)
        return 2
    print(f'{found.name}: {found.layout} layout in {found.root}; its configuration is valid')
    wrong = []
    if found.library:
        print(f'qa_triage lint of {found.library}:', flush=True)
        if run_check('-m', 'qa_triage', '--archive', 'https', '--db', found.root, 'lint'):
            wrong.append('its library')
    else:
        print('No library for qa_triage.')
    if found.scrub_library:
        print(f'bug_scrub verify of {found.scrub_library}:', flush=True)
        if run_check('-m', 'bug_scrub', '--db', found.root, 'verify'):
            wrong.append('its scrub library')
    else:
        print('No library for bug_scrub.')
    print('Something is wrong with ' + ' and '.join(wrong) + '.' if wrong else 'The DB is fine.')
    return 1 if wrong else 0


# The skills: task recipes for an AI agent that uses qa_triage, each <name>/SKILL.md;
# and AGENTS.md, the guide for one, at the top of the repository.
SKILLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'skills')
AGENTS_MD = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         'AGENTS.md')
FOR_AGENTS = ('For an AI agent using qa_triage for a person: read AGENTS.md (%s), and run '
              'qa_triage skills for the task recipes.' % AGENTS_MD)


def skills():
    """[(name, description, path)] of the skills, as their SKILL.md front matter has
    them."""
    found = []
    for folder in sorted(os.listdir(SKILLS)):
        path = os.path.join(SKILLS, folder, 'SKILL.md')
        if not os.path.isfile(path):
            continue
        with open(path) as f:
            _, front, _ = f.read().split('---', 2)
        meta = yaml.safe_load(front) or {}
        found.append((meta.get('name', folder), meta.get('description', ''), path))
    return found


def cmd_skills(args, problems=None):
    """List the skills, print one, or copy them into a folder an agent loads skills
    from."""
    found = skills()
    if args.install:
        for name, _, path in found:
            os.makedirs(os.path.join(args.install, name), exist_ok=True)
            shutil.copyfile(path, os.path.join(args.install, name, 'SKILL.md'))
        print(f'Copied {len(found)} skills to {args.install}: ' +
              ', '.join(name for name, *_ in found))
        return 0
    if args.name:
        path = next((path for name, _, path in found
                     if name in (args.name, f'qa-triage-{args.name}')), None)
        if not path:
            print(f'error: no skill {args.name}; the skills are ' +
                  ', '.join(name for name, *_ in found), file=sys.stderr)
            return 2
        with open(path) as f:
            sys.stdout.write(f.read())
        return 0
    print('Skills: task recipes for an AI agent that uses qa_triage for a person. Read '
          f'AGENTS.md first ({AGENTS_MD}). qa_triage skills <name> prints one; qa_triage '
          'skills --install <folder> copies them all into the folder your agent loads '
          'skills from.\n')
    for name, description, _ in found:
        print(name)
        print(textwrap.fill(description, 88, initial_indent='    ', subsequent_indent='    '))
    return 0


def cmd_mcp(args, problems):
    mcp.serve(args.directory)
    return 0


# Settings that options of the same name override; None means not given.
# The options of qa_triage itself that take a value, before the command.
VALUED = ('--config', '--set', '--db', '--problems', '--nodes', '--archive', '--cache',
          '--labels')


def with_command(argv, commands, valued=()):
    """argv, with review put after qa_triage's own options when what follows is not
    a command but a run's URL, with review's options before it or after: so that
    qa_triage <a run's pulpito URL> reviews the run. valued are review's options
    that take a value."""
    i = 0
    while i < len(argv) and argv[i] in VALUED:
        i += 2
    if i == len(argv) or argv[i] in commands or argv[i] in ('-h', '--help', '--version'):
        return argv
    j = i
    while j < len(argv) and argv[j].startswith('-'):
        j += 2 if argv[j] in valued else 1
    return argv[:i] + ['review'] + argv[i:] if j < len(argv) else argv


OPTIONS = ('problems', 'nodes', 'labels', 'archive', 'cache', 'git', 'worktrees', 'deep',
           'corpus', 'judge', 'analyst', 'learn_max', 'learn_budget', 'lessons_at_once',
           'judges_at_once')


def at_once(value):
    """How many at once, as --lessons-at-once and --judges-at-once give it: a number
    from 1, or all."""
    if value == 'all':
        return value
    if not value.isdigit() or int(value) < 1:
        raise argparse.ArgumentTypeError(f'a whole number from 1, or all, not {value!r}')
    return int(value)


ARCHIVE_HELP = ('where to read the job files: an ssh host that has the archive, with the '
                'directory of the runs on it (default: %s); or the directory of the runs '
                'here, such as /a where the archive is mounted; or https to download them '
                'from qa-proxy; or the https URL of another server\'s copy of the runs' %
                config.DEFAULTS['archive'])


def run_options(p):
    """The options that run and review share."""
    p.add_argument('run', help='a run name; a pulpito or qa-proxy URL of the run; a branch; or '
                               'the URL of a tracker issue that is a QA batch or links to a '
                               'run')
    p.add_argument('--jobs', help='comma-separated job ids (default: all failed and dead)')
    p.add_argument('--status', default='fail,dead', help='job statuses to triage')
    p.add_argument('--judge',
                   help='the agent to ask about jobs the tree and the records could not '
                        'match, or several separated by commas (each is asked only if the '
                        'one before it is unsure); none for no AI (default: %s)' %
                   config.DEFAULTS['judge'])
    p.add_argument('--analyst',
                   help='the agent that then studies the jobs the tree and the records '
                        'could not decide, and teaches the tree or changes the records so '
                        'that they decide similar jobs by themselves (default: none, or '
                        'the config\'s analyst)')
    p.add_argument('--learn-max', type=int,
                   help='the most groups of jobs to learn from in one run (default: 5)')
    p.add_argument('--known',
                   help='a YAML file of the right answers for some of the run\'s jobs, '
                        'such as the reviewers\' answers, mapping job id to problem id. The '
                        'report compares the results with them, and the analyst learns '
                        'first from the jobs the tool gets wrong')
    p.add_argument('--check', nargs='?', const='shown', choices=('shown', 'blind'),
                   help='also ask the judge to check every group the tree and the records '
                        'decided, as the review\'s judge all does. With shown, the judge is '
                        'told what they decided; with blind, it is not told, so it decides '
                        'each job afresh. With --known, the report says how many of their '
                        'wrong answers the judge caught')
    p.add_argument('--learn-budget', type=float,
                   help='the most one lesson may cost, in the analyst\'s own unit. When '
                        'it is reached, the analyst is not asked again and the lesson is '
                        'left for you (default: none)')
    p.add_argument('--lessons-at-once', type=at_once,
                   help='how many lessons to send to their analysts at once, or all. Each '
                        'change is still checked and kept one at a time (default: 1)')
    p.add_argument('--judges-at-once', type=at_once,
                   help='how many groups of jobs to send to the judge at once, or all '
                        '(default: %s)' % config.DEFAULTS['judges_at_once'])
    p.add_argument('--relearn', action='store_true',
                   help='teach again the lessons that an earlier run (next to --out) '
                        'already tried')
    p.add_argument('--deep', action='store_true', default=None,
                   help='also run the records\' deep checks (big daemon logs)')
    p.add_argument('--git', help='a ceph git clone, used to tell whether fixes are in a build')
    p.add_argument('--archive', default=argparse.SUPPRESS, help=ARCHIVE_HELP)
    p.add_argument('--https', dest='archive', action='store_const', const='https',
                   default=argparse.SUPPRESS,
                   help=f'download the job files from qa-proxy ({places.archive()}) over https. '
                        'This is much slower than searching them in place over ssh, so use '
                        'it only when the archive host cannot be reached, for example off '
                        'the sepia VPN')
    p.add_argument('--qa-tracker',
                   help='the QA tracker issue (number or URL) that lists the PRs under '
                        'test, or "none" (default: look it up from the run\'s branch)')
    p.add_argument('--corpus', action='append',
                   help='as for doubt (default: the results.json files next to --out)')
    p.add_argument('--out', help='output directory (default: runs/<run> in the cache, '
                                 '~/.cache/qa_triage)')
    p.add_argument('-q', '--quiet', action='store_true',
                   help='print only the summary, not what the tree, the records, the judge '
                        'and the analyst decided about each job')


def main(argv=None):
    locks = []
    try:
        return _main(argv, locks)
    finally:
        for lock in locks:
            lock.close()


def _main(argv, locks):
    parser = argparse.ArgumentParser(
        prog='qa_triage', usage='%(prog)s [options] <run URL>, or %(prog)s [options] '
                                '<command> ...', description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='\n\n'.join(textwrap.fill(text, 79, break_on_hyphens=False,
                                         break_long_words=False) for text in (
            'Settings come from config files (see examples/), and options override them. '
            'Agents: an agent named in the config, or ' + SPECS + '.', FOR_AGENTS)))
    parser.add_argument('--version', action='version', version=f'qa_triage {version.version()}')
    parser.add_argument('--config', action='append',
                        help='a config file to read instead of ~/.config/qa_triage/'
                             'config.yaml and ./qa_triage.yaml; can be repeated '
                             '(default: $QA_TRIAGE_CONFIG, if set)')
    parser.add_argument('--set', action='append', default=[], metavar='KEY=VALUE',
                        help='override a setting, for example --set agents.gemma.url=http://h:11434 '
                             'or --set "judge=[gemma, haiku]". The value is read as YAML')
    parser.add_argument('--db', help='the DB to run with: a directory, or a git URL, '
                                     '(url#branch) cloned into the cache and kept up to date; '
                                     'none for no DB (default: $QA_TRIAGE_DB, else the db '
                                     'setting, else the upstream DB)')
    parser.add_argument('--problems', help='the problem database directory')
    parser.add_argument('--nodes', help='the directory of the tree\'s nodes')
    parser.add_argument('--archive', help=ARCHIVE_HELP)
    parser.add_argument('--cache', help='where downloaded job files are kept')
    parser.add_argument('--labels', help='the settled jobs, which every change to the '
                                         'records is checked against')
    sub = parser.add_subparsers(dest='command', required=True)

    p = sub.add_parser('run', help='triage the failed jobs of a run')
    run_options(p)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser('review', help='work through a run on a full screen. The tree and '
                                      'the records triage it; the judge and the analyst '
                                      'are asked only when you say so')
    run_options(p)
    p.add_argument('--plain', action='store_true',
                   help='use a command prompt instead of the full screen')
    p.add_argument('--suite',
                   help='for a branch or a tracker issue with several runs, when you choose '
                        'all of them: the suite whose runs are reviewed together; the others '
                        'are left out, and listed (default: %s, else the newest run\'s)'
                        % watch.SUITE)
    p.set_defaults(func=cmd_review)
    # Its options that take a value, which may come before the run's URL.
    review_valued = {option for action in p._actions if action.option_strings and
                     action.nargs != 0 for option in action.option_strings}

    p = sub.add_parser('release', help='review a rados run of a release\'s own branch, such '
                                       'as umbrella-release, for regressions: the AI (the '
                                       'judge) says which failures are known problems seen '
                                       'in many runs before, and how sure it is, and every '
                                       'other failure is left for a person. Exits 0 if none '
                                       'is, 1 if some are')
    p.add_argument('run', help='as for run')
    p.add_argument('--since', type=lambda v: [a for a in v.split(',') if a.strip()],
                   help='the runs to compare it with, comma-separated names or pulpito URLs '
                        '(default: the last release\'s own runs, found from the build)')
    p.add_argument('--judge', help='as for run: the AI that says which failures are known '
                                   '(default: %s); with none, every failure is left for a '
                                   'person' % config.DEFAULTS['judge'])
    p.add_argument('--judges-at-once', type=at_once,
                   help='how many groups of jobs to send to the judge at once, or all '
                        '(default: %s)' % config.DEFAULTS['judges_at_once'])
    p.add_argument('--jobs', help='comma-separated job ids (default: all failed and dead)')
    p.add_argument('--status', default='fail,dead', help='job statuses to review')
    p.add_argument('--deep', action='store_true', default=None,
                   help='also run the records\' deep checks (big daemon logs)')
    p.add_argument('--git', help='a ceph git clone, to find the last release from the build, '
                                 'and to tell whether fixes are in it')
    p.add_argument('--archive', default=argparse.SUPPRESS, help=ARCHIVE_HELP)
    p.add_argument('--https', dest='archive', action='store_const', const='https',
                   default=argparse.SUPPRESS, help='as for run: much slower')
    p.add_argument('--qa-tracker', help='as for run')
    p.add_argument('--corpus', action='append',
                   help='the results.json files of runs triaged before, whose placements '
                        'count as sightings (default: those next to --out)')
    p.add_argument('--out', help='as for run')
    p.add_argument('-q', '--quiet', action='store_true',
                   help='print only the review, not what was decided about each job')
    p.set_defaults(func=cmd_release, known=None)

    p = sub.add_parser('watch', help='triage several runs with the tree and the records '
                                     '(no AI) and list the failures they have in common, '
                                     'the commonest first. By default it takes the suite\'s '
                                     'recent runs of the base branch and of its QA batches')
    p.add_argument('runs', nargs='*',
                   help='the runs, as names, pulpito URLs, branches or tracker issues '
                        '(default: the suite\'s runs of --base and of the QA batches for it, '
                        'between the dates)')
    p.add_argument('--since', help='the first day of the runs to find, such as 2026-10-29 or '
                                   '10-29 (default: --days before --until)')
    p.add_argument('--until', help='the last day of the runs to find (default: today)')
    p.add_argument('--days', type=int,
                   help='how many days back to find runs, if --since is not given '
                        '(default: %s). The screen remembers the dates; press D to change '
                        'them' % watch.DAYS)
    p.add_argument('--base', default='main', help='the base branch (default: %(default)s)')
    p.add_argument('--suite', help='the suite (default: %s)' % watch.SUITE)
    p.add_argument('--review', action='store_true',
                   help='the runs are one review\'s, as qa_triage review gives them when you '
                        'choose all the runs of a branch or a QA tracker issue: a branch or an '
                        'issue stands for all its runs; those of --suite (by default %s, else '
                        'the newest run\'s) are watched, and the others are listed as left '
                        'out. The approval on the QA tracker waits until every run that is '
                        'not ignored is done' % watch.SUITE)
    p.add_argument('--prs', help='watch the runs of PRs instead, from any suite: mine (the PRs '
                                 'you opened), or PR numbers such as 73070,73100. This '
                                 'applies to this watch only; without it, watch takes the '
                                 'suite\'s runs. A PR\'s runs are those of the QA batches '
                                 'whose QA tracker lists it, plus your runs (or runs of a '
                                 'branch named like the PR) whose build has its commits or '
                                 'commits that name it')
    p.add_argument('--user', help='with --prs, a comma-separated list of the teuthology user '
                                  'names whose runs are yours (default: your GitHub login '
                                  'and your user name here). The screen remembers them')
    p.add_argument('--most', type=int, default=watch.MOST,
                   help='the most runs to take, the newest first (default: %(default)s)')
    p.add_argument('--least', type=int, default=watch.LEAST,
                   help='the fewest jobs a run needs to be taken by itself; a run with '
                        'fewer is only part of the suite (default: %(default)s)')
    p.add_argument('--top', type=int, default=watch.TOP,
                   help='how many failures to list (default: %(default)s); the report '
                        'lists them all')
    p.add_argument('--status', default='fail,dead', help='job statuses to triage')
    p.add_argument('--deep', action='store_true', default=None,
                   help='also run the records\' deep checks (big daemon logs)')
    p.add_argument('--out', help='where to write the report (default: watch/<when> in the '
                                 'cache)')
    p.add_argument('--plain', action='store_true',
                   help='print the failures, instead of showing the screen')
    p.add_argument('-q', '--quiet', action='store_true',
                   help='with --plain, or with no terminal, print only the failures, not '
                        'the progress')
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser('clean', help='delete what qa_triage keeps on this computer: runs and '
                                     'their downloaded job files, source checkouts, the '
                                     'analyst\'s work folders, saved lookups, and the Claude '
                                     'and Bob chats made in them. With no options, a screen '
                                     'lets you choose')
    which = p.add_mutually_exclusive_group()
    which.add_argument('--older-than', type=int, metavar='DAYS',
                       help='delete the runs, source checkouts, work folders and AI chats '
                            'not used for DAYS days')
    which.add_argument('--all', action='store_true',
                       help='delete everything qa_triage keeps, as Clean up and exit does. '
                            'What is not shared yet is kept unless you add --drop-unshared')
    p.add_argument('--drop-unshared', action='store_true',
                   help='with --all, delete what is not shared yet too: library commits not '
                        'pushed, changes not committed, and changes waiting for approval')
    p.add_argument('--dry-run', action='store_true', help='list what would be deleted, and '
                                                          'delete nothing')
    p.add_argument('--within', action='append', metavar='DIR',
                   help='AI chats made in DIR count as qa_triage\'s too, for runs triaged '
                        'with --out elsewhere. Can be repeated')
    p.add_argument('--yes', action='store_true', help='delete without asking first')
    p.set_defaults(func=cmd_clean)

    p = sub.add_parser('verify', help='check records and nodes against their '
                                      'example jobs, and the settled jobs')
    p.add_argument('ids', nargs='*', help='problem ids or node files (default: all)')
    p.add_argument('--deep', action='store_true', default=None,
                   help='also run the deep checks')
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser('open', help='open a file from a job\'s archive in your editor (the editor '
                                    'setting) at a line the report cites, such as '
                                    'teuthology.log:1234, to check a result at no cost')
    p.add_argument('job', help='<run>/<job>, or a pulpito or qa-proxy URL of the job')
    p.add_argument('where', nargs='?', default='teuthology.log',
                   help='a file of the archive, or file:line (default: teuthology.log)')
    p.set_defaults(func=cmd_open)

    p = sub.add_parser('files', help='the files of a job\'s archive, with their sizes')
    p.add_argument('job', help='<run>/<job>, or a pulpito or qa-proxy URL of the job')
    p.add_argument('glob', nargs='?',
                   help='which files, such as remote/*/log/ceph-osd.* (* matches within '
                        'one part of a path) (default: the top of the archive and the '
                        'daemons\' logs)')
    p.set_defaults(func=cmd_files)

    p = sub.add_parser('doubt', help='question the result for a job. An agent finds '
                                     'the cause and fixes the records if the result was wrong')
    p.add_argument('job', help='<run>/<job>, or a pulpito or qa-proxy URL of the job')
    p.add_argument('--says', help='the answer you expect: a problem id (its tracker '
                                  'number), or "new" for none')
    p.add_argument('--why', default='', help='why you doubt the result')
    p.add_argument('--by', default=getpass.getuser(),
                   help='who doubts it, a person or an agent (default: %(default)s)')
    p.add_argument('--analyst',
                   help='the agent that finds the cause, reading the evidence files '
                        '(default: the config\'s analyst, else the last of its judge\'s '
                        'agents)')
    p.add_argument('-i', '--interactive', action='store_true',
                   help='discuss each answer with the analyst before accepting it')
    p.add_argument('--dry-run', action='store_true',
                   help='write no records or labels')
    p.add_argument('--proposal',
                   help='a change kept for approval (qa_triage pending lists them). '
                        'Check it again and ask whether to keep it, instead of asking '
                        'the analyst')
    p.add_argument('--results', help='the run\'s results.json (default: '
                                     'runs/<run>/results.json in the cache, if it exists)')
    p.add_argument('--corpus', action='append',
                   help='a glob of results.json files from earlier triage runs. A change '
                        'must not claim their jobs unless they failed the same way. Can '
                        'be repeated (default: runs/*/results.json in the cache)')
    p.add_argument('--out', help='evidence directory (default: runs/<run>/doubt-<job> in '
                                 'the cache)')
    p.set_defaults(func=cmd_doubt)

    p = sub.add_parser('settle', help='say, as a person, what a job is, as the records '
                                      'place it. No change may move it, and scores use it '
                                      'instead of the wiki\'s and the tracker\'s answers')
    p.add_argument('job', help='<run>/<job>, or a pulpito or qa-proxy URL of the job')
    p.add_argument('problem', help='the problem id (its tracker number), or "new" for none')
    p.add_argument('--why', required=True, help='why: what shows it')
    p.add_argument('--by', default=getpass.getuser(),
                   help='who settles it, a person (default: %(default)s)')
    p.add_argument('--unconfirmed', action='store_true',
                   help='the job is settled on behalf of a person, for example by an '
                        'assistant, and waits for a person to confirm it by settling it '
                        'again. qa_triage pending lists such jobs, and score shows what '
                        'they change')
    p.add_argument('--dry-run', action='store_true', help='write no label')
    p.set_defaults(func=cmd_settle)

    p = sub.add_parser('checkout', help='check out the source a job ran in a worktree '
                                        'of the ceph clone, and print where')
    p.add_argument('job', help='<run>/<job> or <run>, or a pulpito or qa-proxy URL')
    p.set_defaults(func=cmd_checkout)

    p = sub.add_parser('setup', help='a page to choose the settings and keys, saved in your '
                                     'config file (offered the first time qa_triage runs)')
    p.add_argument('--auto', action='store_true',
                   help='set up what can be set up from what this machine has, without '
                        'the page, and save. It does not choose an AI agent')
    p.set_defaults(func=None)

    p = sub.add_parser('answers', help='write the answers people gave for the failed jobs of '
                                       'the runs on a wiki page of reviewed runs, for use '
                                       'with run --known: the RADOS team\'s, or another '
                                       'team\'s, such as Crimson\'s')
    p.add_argument('--project', default='rados',
                   help='the tracker project of the wiki, such as rados or crimson '
                        '(default: %(default)s)')
    p.add_argument('--page', default='MAIN',
                   help='its page, such as MAIN, or a release\'s, SQUID or TENTACLE '
                        '(default: %(default)s)')
    p.add_argument('--tracker', action='store_true',
                   help='use the answers in the tracker\'s issues instead: a job that an '
                        'issue links to as an example is placed in that issue')
    p.add_argument('--projects', default='rados,orchestrator,infrastructure',
                   help='with --tracker, the projects whose issues are read (default: '
                        '%(default)s)')
    p.add_argument('--since', default='2026-03-01',
                   help='with --tracker, read the issues updated since this date (default: '
                        '%(default)s)')
    p.add_argument('--out', help='where to write them (default: answers in the cache, or '
                                 'answers-tracker with --tracker)')
    p.set_defaults(func=cmd_answers)

    p = sub.add_parser('score', help='how often the tree and the records gave the answers '
                                     'people gave, for runs triaged before, and where '
                                     'learning would gain most')
    p.add_argument('--answers', help='the answers, as qa_triage answers writes them (default: '
                                     'answers in the cache)')
    p.add_argument('--runs', help='the directory of the triaged runs (default: runs in the '
                                  'cache)')
    p.add_argument('--most', type=int, default=10, help='how many items of each list to show')
    p.set_defaults(func=cmd_score)

    p = sub.add_parser('pending', help='the changes to the records and the tree that are '
                                       'waiting for your approval, and how to approve each; '
                                       'and those kept here and never pushed')
    p.set_defaults(func=cmd_pending)

    p = sub.add_parser('remember', help='write the library\'s memory: where people placed '
                                        'each way a job failed, taken from the runs triaged '
                                        'with their answers, so that triage can use it '
                                        'without a judge')
    p.add_argument('--answers', help='the answers, as qa_triage answers writes them (default: '
                                     'answers in the cache)')
    p.add_argument('--runs', help='the directory of the triaged runs (default: runs in the '
                                  'cache)')
    p.set_defaults(func=cmd_remember)

    p = sub.add_parser('teach', help='teach the analyst the mistakes found in runs triaged '
                                     'before, compared with the answers people gave, '
                                     'commonest first, with one lesson for each kind')
    p.add_argument('--answers', help='the answers, as qa_triage answers writes them (default: '
                                     'answers in the cache)')
    p.add_argument('--runs', help='the directory of the triaged runs (default: runs in the '
                                  'cache)')
    p.add_argument('--most', type=int, default=10, help='the most lessons to teach')
    p.add_argument('--source', default='the QA reviewers',
                   help='who gave the answers, for the settled jobs (default: %(default)s)')
    p.add_argument('--analyst', help='the agent that learns (default: the config\'s)')
    p.add_argument('--learn-budget', type=float,
                   help='the most one lesson may cost, in the analyst\'s unit')
    p.add_argument('--relearn', action='store_true',
                   help=f'teach again what was not learned before, with another of its jobs, '
                        f'up to {TRIES} times')
    p.add_argument('--shard', help='k/N: teach only the lessons whose position in the list is k '
                                   'modulo N, so that N teachers can work at once')
    p.add_argument('--leaves', choices=('all', 'broad', 'narrow'), default='all',
                   help='teach only the lessons whose jobs end at a broad leaf of the tree '
                        '(breadth.py), which ask the analyst to split it, or only the '
                        'others')
    p.add_argument('--hints', help='a YAML file of {lesson: what the analyst should know}, '
                                   'such as doubts about how it was taught before. A lesson '
                                   'with a hint is taught again')
    p.set_defaults(func=cmd_teach)

    p = sub.add_parser('outcomes', help='recheck the records whose tracker issues have had '
                                        'news since (comments, fixes, pull requests). With '
                                        '--learn, the analyst learns from them')
    p.add_argument('--learn', action='store_true',
                   help='ask the analyst to bring each record in line with what people wrote')
    p.add_argument('--all', action='store_true', help='every record, whether or not it has news')
    p.add_argument('--max', type=int, default=10, help='the most records to learn from')
    p.add_argument('--analyst', help='as for run')
    p.add_argument('--corpus', action='append', help='as for doubt')
    p.set_defaults(func=cmd_outcomes)

    p = sub.add_parser('share', help='propose what was learned (records, nodes, settled '
                                     'jobs and scripts) to the shared library (the db setting)')
    p.add_argument('-m', '--message', help='what the change is (default: what changed)')
    p.add_argument('--yes', action='store_true', help='share without asking first')
    p.set_defaults(func=cmd_share)

    p = sub.add_parser('lint', help='check the library: the records, the nodes, the '
                                    'settled jobs and the memory')
    p.add_argument('--tidy', action='store_true',
                   help='first move each record to the folder of the suite most of its '
                        'example jobs ran, problems/<suite>/')
    p.set_defaults(func=cmd_lint)

    p = sub.add_parser('duplicates', help='find the records whose tracker issue was closed as '
                                          'a duplicate of an issue that has a record, and mark '
                                          'them duplicate_of it')
    p.add_argument('--apply', action='store_true',
                   help='write duplicate_of and duplicate_since into each record file, and '
                        'drop the excludes that copy a confirm; without it, only say what '
                        'it would do')
    p.set_defaults(func=cmd_duplicates)

    p = sub.add_parser('sql', help='the library and the runs triaged here as an SQLite '
                                   'database, made again in the cache, to query: records, '
                                   'their suites, examples, fixes, settled jobs, runs, '
                                   'results and marks')
    p.add_argument('query', nargs='?', help='an SQL query (read only); with none, the '
                                            'records by suite')
    p.add_argument('--file', help=f'where the database is made (default: the cache\'s '
                                  f'{store.FILE})')
    p.add_argument('--tables', action='store_true', help='print its tables and views')
    p.add_argument('--json', action='store_true', help='print the rows as JSON')
    p.set_defaults(func=cmd_sql)

    p = sub.add_parser('index', help='write the library\'s index, a web site of every '
                                     'record: a home page with a card for each suite (rados, '
                                     'fs, rbd, ...), and a page for each suite')
    p.add_argument('--out', help='the directory to write it in (default: index/ in the '
                                 'cache)')
    p.add_argument('--source', default=index.SOURCE,
                   help='where a record\'s file is read on the web: its directory\'s URL '
                        '(default: %(default)s)')
    p.add_argument('--runs', help='a directory with a folder for each run triaged, holding '
                                  'its results.json: a page for each, listed on the home page')
    p.add_argument('--triage', help='the URL of the GitHub Actions workflow that triages a '
                                    'run, for the home page\'s box to triage one')
    p.set_defaults(func=cmd_index)

    p = sub.add_parser('serve', help='the library\'s index as a web site on this computer, '
                                     'with a box to triage a run (QA tracker issue, pulpito '
                                     'URL or run name) and see its failures sorted')
    p.add_argument('--port', type=int, default=8070, help='the port (default: %(default)s)')
    p.add_argument('--judge', help='the AI that judges what the tree and the records cannot '
                                   'decide, as for run (default: the config\'s judge; none '
                                   'for no AI)')
    p.add_argument('--open', action='store_true',
                   help='open the home page in the browser; if serve answers on the port '
                        'already, only open it')
    p.add_argument('--install-launcher', action='store_true',
                   help='add qa_triage to the desktop\'s applications: it starts serve with '
                        'these settings in the background, or finds it running, and opens it')
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser('tree', help='how the tree does on the answered runs: how much it '
                                    'explains, its broad leaves (where only the records '
                                    'tell jobs apart), and the nodes no job reaches')
    p.add_argument('--most', type=int, default=40, help='the most broad leaves to list')
    p.set_defaults(func=cmd_tree)

    p = sub.add_parser('paths', help='walk each job in the library through the tree and '
                                     'keep where it went, so that lessons can check their '
                                     'changes without walking every job again')
    p.set_defaults(func=cmd_paths)

    p = sub.add_parser('stale', help='the records that may be out of date: their issue is '
                                     'closed and they have placed no job lately, or they '
                                     'have never been seen to work. You decide whether to '
                                     'retire or keep each one')
    p.add_argument('--days', type=int, default=90,
                   help='how recently a record must have placed a job for its closed issue '
                        'not to make it stale, in days (default: %(default)s)')
    p.add_argument('--corpus', action='append',
                   help='a glob of results.json files from runs triaged before (default: '
                        'runs/*/results.json in the cache)')
    p.set_defaults(func=cmd_stale)

    p = sub.add_parser('config', help='show the settings, the config files they came '
                                      'from, and the judge and analyst they give')
    p.add_argument('--judge', help='as for run')
    p.add_argument('--analyst', help='as for run')
    p.set_defaults(func=cmd_config)

    p = sub.add_parser('db', help='the DB: check it, as its own CI does')
    dbsub = p.add_subparsers(dest='db_command', required=True)
    c = dbsub.add_parser('check', help='check a DB: its configuration, its library with lint, '
                                       'its scrub library with bug_scrub verify; for its CI')
    c.add_argument('directory', nargs='?', help='the DB\'s directory (default: the DB found '
                                                'as for any command)')
    p.set_defaults(func=cmd_db)

    p = sub.add_parser('skills', help='the task recipes for an AI agent that uses qa_triage: '
                                      'list them, print one, or copy them into the folder '
                                      'an agent loads skills from')
    p.add_argument('name', nargs='?', help='the skill to print')
    p.add_argument('--install', metavar='FOLDER',
                   help='copy every skill into FOLDER, as FOLDER/<name>/SKILL.md')
    p.set_defaults(func=cmd_skills)

    p = sub.add_parser('mcp', help='serve the read-only evidence tools over MCP on stdin '
                                   'and stdout, for agents such as goose')
    p.add_argument('directory', help='the evidence directory')
    p.set_defaults(func=cmd_mcp)

    words = with_command(sys.argv[1:] if argv is None else argv, sub.choices, review_valued)
    args = parser.parse_args(words)
    if args.command == 'mcp':
        return cmd_mcp(args, None)
    if args.command == 'skills':
        return cmd_skills(args)
    terminal = sys.stdin.isatty() and sys.stdout.isatty()
    if args.command == 'setup' and args.auto:
        setup.automatically()
        return 0
    if args.command == 'setup' or (args.command in ('run', 'review') and terminal and
                                   not args.config and not config.files()):
        if not terminal:
            print('error: setup needs a terminal', file=sys.stderr)
            return 2
        if args.command != 'setup':
            print('qa_triage has no settings yet. The setup page will help you choose them '
                  '(run qa_triage setup to open it again).', file=sys.stderr)
        saved = setup.run()
        if args.command == 'setup':
            print(f'Saved to {config.user_file()}.' if saved else 'Nothing saved.')
            return 0
    given = set()
    try:
        args.settings, args.config_files = config.load(args.config, args.set, given=given)
    except (ValueError, OSError, yaml.YAMLError) as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    if args.command == 'db':
        return cmd_db(args)
    if args.cache is None:
        args.cache = args.settings['cache']
    # Every qa_triage shares the cache with the others, and a clean needs it to itself.
    args.lock = clean.hold(args.cache)
    locks += [args.lock] if args.lock else []
    # The DB, before anything is read: its values are the defaults beneath the person's.
    args.database = None
    if args.command != 'clean':
        try:
            with slowly(f'Bringing the DB {args.db or args.settings["db"] or "(default)"} '
                        'up to date...'):
                args.database = database.find(
                    args.db, args.settings['db'], os.environ, args.cache,
                    fetch=args.command not in ('config', 'setup'), say=err)
        except (ValueError, OSError, subprocess.SubprocessError, RuntimeError) as e:
            print(f'error: cannot use the DB: {e}', file=sys.stderr)
            return 2
        database.use(args.database)
        args.settings = config.with_db(args.settings, given, args.database)
    # Whether --archive was given, for the dialog about https (offer_vpn).
    archive_given = getattr(args, 'archive', None) is not None
    for key in OPTIONS:
        if getattr(args, key, None) is None:
            setattr(args, key, args.settings[key])
    if args.command == 'clean':
        return cmd_clean(args, None)
    # With a key, the tracker is read as its owner: issues it may see that others
    # may not, and the wiki.
    try:
        use_tracker_key(tracker_key(args.settings.get('tracker_key')))
    except (OSError, ValueError) as e:
        print(f'Not using the tracker key: {e}', file=sys.stderr)
    # And GitHub as theirs, where gh is not signed in.
    try:
        use_github_key(github_token(args.settings.get('github_key')))
    except (OSError, ValueError) as e:
        print(f'Not using the GitHub token: {e}', file=sys.stderr)
    # The run first, for what is done with changes made here and never pushed, which
    # depends on whose they are.
    if args.command in ('run', 'review', 'release'):
        try:
            number = issue_number(args.run)
            suite = getattr(args, 'suite', None)
            with slowly(f'Looking up the run for {args.run}...') as waiting:
                args.run = the_run(args.run, lambda runs: choose_run(
                    runs, waiting, every=args.command == 'review', suite=suite))
            if isinstance(args.run, list):
                # All of a branch's runs: watch has those of the suite side by side, each
                # with its review, and the failures they have in common, and says which
                # it left out. qa_triage's own options carry over; review's are for one
                # run.
                return main(words[:words.index(args.command)] +
                            ['watch', '--review', '--suite', watch.of_suite(args.run, suite)[0],
                             *args.run])
            # A QA batch's tracker issue names its PRs under test, as no search for it
            # by the run's branch might find it.
            if number and getattr(args, 'qa_tracker', None) is None and \
                    is_qa_tracker(number):
                args.qa_tracker = number
        except ValueError as e:
            print(f'error: {e}', file=sys.stderr)
            return 2
    args.library = None
    if args.database and args.database.library and args.command not in ('config', 'setup'):
        # The DB's library's parts, unless the settings name others.
        library = args.database.library
        repository = share.root(library)
        # An example DB in the core's own checkout is not shared with anyone: nothing it
        # learns is pushed, and the core's commits are not its changes.
        if repository and os.path.realpath(repository) == os.path.realpath(config.ROOT):
            repository = None
        else:
            args.library = library
        try:
            if repository and not unpushed_here(library, opened_run(args), terminal):
                return 0
        except (OSError, subprocess.SubprocessError, RuntimeError) as e:
            print(f'error: cannot use the library {library}: {e}', file=sys.stderr)
            return 2
        for part in share.PARTS:
            if getattr(args, part) is None:
                setattr(args, part, os.path.join(library, part))
    if args.command == 'config':
        return cmd_config(args, None)
    try:
        check_archive(args.archive)
        for part in share.PARTS:
            if getattr(args, part) is None:
                raise ValueError(f'no {part}: this run has no library. Run with a DB that has '
                                 'one (--db, or the db setting) or name it (--problems, --nodes '
                                 'and --labels)')
        problems = db.load(args.problems)
        if os.path.exists(precision_file(args)):
            with open(precision_file(args)) as f:
                report.PRECISION.update(yaml.safe_load(f) or {})
        breadth.load(stats_file(args))
        if args.command != 'lint':
            # lint loads each by itself, to say what is wrong with every one.
            learned.load(args.nodes)
            if learned.UNLOADED:
                print(f'qa_triage: {learned.outdated()}', file=sys.stderr)
            if '' not in NODES:
                raise ValueError(f'{args.nodes} has no root.py, the first node of the tree. '
                                 'The nodes setting must name the nodes/ directory of a '
                                 'library, which holds the whole tree')
        if args.command in READS_ARCHIVE or (args.command == 'outcomes' and args.learn):
            offer_vpn(args, archive_given, terminal)
            why = unreachable(args)
            if why:
                raise ValueError(why)
    except ValueError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    try:
        return args.func(args, problems)
    except ArchiveError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
