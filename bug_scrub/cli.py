"""bug_scrub: what each issue of a tracker list needs, for a bug scrub.

    bug_scrub.sh [LIST]           review it: bug_scrub.sh review [LIST]; alone, at a
                                  terminal, its settings first the first time, and it
                                  asks before it reads a list not yet read
    bug_scrub.sh review [LIST]    work through it, on a full screen at a terminal
    bug_scrub.sh run [LIST]       scrub a list, and say what each issue needs
    bug_scrub.sh tags [LIST]      the tags its last scrub would change (--send sends them)
    bug_scrub.sh summarise [LIST] an AI summary of each recent issue (it costs)
    bug_scrub.sh show ISSUE       what one issue needs, and why
    bug_scrub.sh hitters          the issues, of any project, that fail the most QA
                                  batches: how often, on which branches, and their fixes
    bug_scrub.sh extract [LIST]   read a list once, and commit its scrub to a git
                                  repository its people share (the setting shared, or
                                  --into DIR; --push): their review opens it, reading
                                  nothing from the tracker, and splits it equally
    bug_scrub.sh setup            its settings: which AI agents, your keys, the default
                                  list (S in the review; --show, --set NAME=VALUE and
                                  --key NAME without a page)

bug_scrub.sh, beside this package, makes the Python environment it needs the first
time; python3 -m bug_scrub runs it in a Python that has PyYAML.

LIST is a list of issues as the tracker's own page shows it (paste its URL), or a
name of one of QUERIES: rados by default, every open RADOS issue, those updated in the
last three weeks first; rados-recent is only those, the RADOS bug scrub's list.
The review opens on the scrub's walk: the issues updated since the last scrub, by
priority, each with the comment and the changes the scrub would make, and why.
Nothing asks an AI agent but a person, from the review, and nothing is sent to the
tracker until a person has seen it and said yes.
"""

import argparse
import cmd
import collections
import contextlib
import datetime
import fnmatch
import hashlib
import io
import json
import os
import re
import shlex
import subprocess
import sys

import triage_core.screen
from triage_core import agents, database, learned, places, requests, version, web
from triage_core import jira as jira_api
from triage_core.agents import JudgeError

from . import (answers, developers, facts, hitters, jira, learn, lookups, profile, screen,
               scrub, settings, shared, sightings, site, snapshot, tags, update)
from . import summary as ai_summary
from .tree import core

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# The schemas of the analyst's answers (doubt.schema.json, as triage_core.agents asks).
PROMPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'prompts')
# The AI agent the judge and the analyst are, unless a DB, the environment or an option
# says: none. A DB's agents are its people's defaults (see agent_defaults).
AGENT = 'none'
# The lists of issues a scrub of Ceph's tracker can be of, by name: the DB's are site.lists.
QUERIES = site.QUERIES
list_of = site.list_of


def agent_defaults():
    """{judge, analyst, summariser}: the AI agent each is by default, as the DB in use says
    (scrub.agents, else agents; a list of them as its first), else AGENT."""
    found, db = {}, database.current()
    for role in ('judge', 'analyst', 'summariser'):
        chosen = (site.value('agents') or {}).get(role)
        if chosen is None and db is not None:
            chosen = db.get(f'agents.{role}')
        if isinstance(chosen, list):
            chosen = chosen[0] if chosen else None
        found[role] = AGENT if chosen is None else str(chosen)
    return found


def settings_for():
    """The settings bug_scrub setup, and S in the review, change (see settings), with the
    defaults of the DB in use: its agents, its tracker's key, its lists, where it shares a
    scrub, and its library as the QA library."""
    where = places.tracker_host()
    if site.is_jira():
        key = settings.Setting(
            'jira_key_file', 'Jira token', f'Your API token for {where}\'s Jira, without which '
            'it shows no issue. e pastes it, or names a file that holds it: the token alone, or '
            'a JSON object {"email": ..., "token": ...}. The email it goes with is $JIRA_EMAIL, '
            'else the file\'s, else git\'s. $JIRA_API_TOKEN is used instead while it is set.',
            jira_api.KEY_FILE, kind='key', section=settings.KEYS, key_env='JIRA_API_TOKEN')
        what = (f'one of {", ".join(site.lists()) or "(none: the DB names no list)"}, the URL of '
                'a Jira search, or JQL.')
    else:
        key = settings.Setting(
            'tracker_key_file', 'Tracker key', f'Your {where} API key, with which the review '
            'sends to the tracker what you said yes to, and tags --send tags: on '
            f'{places.tracker()}/my/account, under API access key, Show. e pastes it, or names '
            f'a file that holds it (the key alone, or a JSON object with it as {where}_token), '
            'as qa_triage reads it. $REDMINE_API_KEY is used instead while it is set.',
            '~/.redmine_key', kind='key', section=settings.KEYS, key_env='REDMINE_API_KEY')
        what = (f'{", ".join(site.lists())} (see the DB\'s scrub: lists), or the URL of a list '
                'on the tracker.')
    library = database.current().library if database.current() else None
    return settings.agent_settings(agent_defaults(), 'BUG_SCRUB') + (
        key,
        settings.Setting('list', 'List', 'The list a scrub is of when the command names none: '
                         + what, site.default_list(), section='The scrub'),
        settings.shared_setting('bug_scrub', 'BUG_SCRUB', 'The scrub', shared_default()),
        settings.Setting('qa_library', 'qa_triage library', 'qa_triage\'s library, whose '
                         'settled jobs say where each issue was seen in teuthology: a '
                         'directory (by default the DB\'s).', library, section='The scrub'),
        settings.Setting('db', 'DB', 'The DB bug_scrub runs with: a directory, or a git '
                         'repository URL (url#branch) cloned into the cache and kept up to '
                         'date. --db, or $BUG_SCRUB_DB, name another for one run. By default '
                         'it is the upstream DB; none for no DB.', None, 'BUG_SCRUB_DB', 'dir',
                         'The scrub'),
    )


def shared_default():
    """Where a scrub is shared unless the settings say otherwise (see site.shared_default)."""
    return site.shared_default(None, shared.origin)


# The settings bug_scrub setup, and S in the review, change, for the DB in use as bug_scrub
# is imported: none. A tool that has found its DB makes them again (settings_for).
SETTINGS = settings_for()


def project_of(url):
    """The project a list's URL is of, or None."""
    m = re.search(r'/projects/([^/?]+)/issues', url)
    return m.group(1) if m else None


def cache_dir():
    return os.environ.get('BUG_SCRUB_CACHE') or \
        os.path.join(os.path.expanduser('~'), '.cache', 'bug_scrub')


def since_day(text):
    """text, if it is a day, as 2026-11-18 (for --since)."""
    try:
        if re.fullmatch(r'\d{4}-\d\d-\d\d', text):
            datetime.date.fromisoformat(text)
            return text
    except ValueError:
        pass
    raise argparse.ArgumentTypeError(f'{text} is not a day, as 2026-11-18')


def opens_last(args, directory):
    """True if the review opens the last scrub of the list kept in directory, explained
    again, at once (r scrubs it again): unless told to scrub it (--fresh), or given the
    day of the scrub before (--since), a scrub of its own, as what was seen or filed
    since is read as of that day."""
    return args.command == 'review' and not (args.fresh or args.again or args.since) and \
        bool(scrub.last(directory))


def summary(results, tracker=None):
    """The results as lines: a heading for each action, a line for each issue."""
    lines = [f'{len(results)} issues, by what they need:']
    n = 0
    for action, rs in scrub.groups(results):
        lines += ['', f'{scrub.TITLES[action]} ({len(rs)})']
        for r in rs:
            n += 1
            i = r.issue
            lines.append(f'{n:4}  {snapshot.label(i.id):<7} {i.priority[:6]:<6}  '
                         f'{i.status[:16]:<16}  {i.subject[:70]}')
            if action != 'leave':
                lines.append(f'{"":13}{r.says[:110]}')
            also = [scrub.TITLES[a].split(':')[0] for a, _, _ in r.suggestions()[1:]
                    if a not in ('leave', action)]
            if also:
                lines.append(f'{"":13}Also: {"; ".join(dict.fromkeys(also))}')
    return lines


details = scrub.details


class Review(cmd.Cmd):
    """A scrub's results, a command at a time: help lists the commands."""

    prompt = 'bug_scrub> '

    def __init__(self, results, tracker, stdin=None, stdout=None, hit=None):
        super().__init__(stdin=stdin, stdout=stdout)
        self.results, self.tracker, self.hit = scrub.order(results), tracker, hit
        if stdin is not None:
            self.use_rawinput = False

    def say(self, lines):
        print('\n'.join(lines), file=self.stdout)

    def result(self, arg):
        """The result arg names: its number in the summary, or #<issue>."""
        arg = arg.strip()
        if arg.startswith('#'):
            found = [r for r in self.results if str(r.issue.id) == arg[1:]]
            if found:
                return found[0]
        elif arg.isdigit() and 0 < int(arg) <= len(self.results):
            return self.results[int(arg) - 1]
        raise ValueError(f'no issue {arg}: give its number in the summary, or #<issue>')

    def onecmd(self, line):
        try:
            return super().onecmd(line)
        except ValueError as e:
            print(f'error: {e}', file=self.stdout)

    def emptyline(self):
        pass

    def do_summary(self, arg):
        """summary: the issues, by what they need."""
        self.say(summary(self.results, self.tracker))

    def do_show(self, arg):
        """show N: what issue N needs, and why, with the lines the tree read."""
        self.say(details(self.result(arg), self.tracker))

    def do_hitters(self, arg):
        """hitters: the issues, of any project, that fail the most QA batches."""
        self.say(hitters.report(self.hit) if self.hit else
                 ['Not known: bug_scrub hitters reads them.'])

    def do_files(self, arg):
        """files N [GLOB]: the files of issue N's snapshot."""
        words = shlex.split(arg)
        r = self.result(words[0] if words else '')
        pattern = words[1] if len(words) > 1 else '*'
        files = snapshot.read(r.where)[1]
        found = sorted({each for depth in range(1, 5) for each in files.glob('/'.join(['*'] * depth))
                        if fnmatch.fnmatch(each[0], pattern)})
        self.say([f'{size:>9}  {rel}' for rel, size in found] or ['no files'])

    def do_grep(self, arg):
        """grep N REGEX [GLOB]: the lines of issue N's snapshot that REGEX finds, in
        issue.txt, description.md, history.txt and the PRs' and journal's files, or in
        GLOB."""
        words = shlex.split(arg)
        if len(words) < 2:
            raise ValueError('give grep N REGEX [GLOB]')
        r, regex = self.result(words[0]), re.compile(words[1])
        files = snapshot.read(r.where)[1]
        globs = words[2:] or ['issue.txt', 'description.md', 'history.txt', 'journal/*.md',
                              'pr/*/pr.txt', 'pr/*/body.md']
        hits = [h for g in globs for h in files.search(g, regex, max_hits=50)]
        self.say([f'{h.file}:{h.line}: {h.text[:200]}' for h in hits] or ['nothing found'])

    def do_request(self, arg):
        """request TITLE: ask for a feature; you are asked what it must do, and it is
        committed as a file of feature-requests/, for whoever works on bug_scrub."""
        if not arg.strip():
            raise ValueError('give request TITLE')
        text = ask_text(self.stdin if not self.use_rawinput else sys.stdin, self.stdout)
        path = requests.write(ROOT, 'bug_scrub', arg, text, requests.person(ROOT))
        self.say([f'Wrote {os.path.relpath(path, ROOT)}, and committed it as '
                  f'{requests.commit(ROOT, path)}.'])

    def do_quit(self, arg):
        """quit: stop."""
        return True

    do_EOF = do_quit


def ask_text(stdin=sys.stdin, stdout=sys.stdout):
    """What a feature must do, from the person: lines up to one that is only '.', or
    to the end of stdin."""
    if stdin.isatty():
        print('What must it do, and why? End with a line that is only ".".', file=stdout)
    lines = []
    for line in stdin:
        if line.rstrip('\n') == '.':
            break
        lines.append(line.rstrip('\n'))
    return '\n'.join(lines)


def request_refused(root=None):
    """Why a feature request may not be pushed to the tool's repository, else None: a DB
    that is private, or shares only with some hosts, keeps its people's requests off any
    other host, as what they say may be its own."""
    db = database.current()
    if db is None or not db.restricted:
        return None
    try:
        url = subprocess.run(['git', '-C', root or ROOT, 'remote', 'get-url', requests.REMOTE],
                             capture_output=True, text=True, timeout=60).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        url = ''
    if url and may_share(url):
        return None
    only = ', '.join(db.site('share_only') or []) or 'no host'
    return (f'the DB {db.name or db.source} shares only with {only}, and the tool\'s '
            f'repository is {url or "not known"}: ask for the feature there yourself, '
            'with nothing of the DB\'s in it')


def request(args):
    """bug_scrub request and requests."""
    if args.command == 'requests':
        found = requests.listed(ROOT)
        local = 0
        for path, fields, text in found:
            here = not requests.pushed(ROOT, path)
            if here and getattr(args, 'push', False):
                why = request_refused() or requests.publish(ROOT, path)
                print(f'{"Pushed" if not why else f"Not pushed ({why})"}: '
                      f'{fields.get("title", "")}')
                here = bool(why)
            local += here
            print(f'{fields.get("status", "proposed"):9} {fields.get("date", "")}  '
                  f'{fields.get("title", "")}  ({os.path.relpath(path, ROOT)})' +
                  ('  [here only: requests --push sends it]' if here else ''))
        print(f'{len(found) or "No"} feature request{"" if len(found) == 1 else "s"} open' +
              (f', {local} not pushed.' if local else '.'))
        return 0
    try:
        path = requests.write(ROOT, 'bug_scrub', args.title,
                              args.text if args.text is not None else ask_text(),
                              requests.person(ROOT))
    except ValueError as e:
        print(f'bug_scrub: {e}', file=sys.stderr)
        return 2
    done = requests.commit(ROOT, path)
    said = f'Wrote {os.path.relpath(path, ROOT)}, and committed it as {done}'
    if args.no_push:
        print(f'{said}: nothing was pushed (requests --push sends it).')
        return 0
    why = request_refused() or requests.publish(ROOT, path)
    if why:
        print(f'{said}, but it was not pushed: {why}. It stays committed here; bug_scrub '
              'requests --push sends it later.')
        return 0
    print(f'{said}, and pushed it to {requests.REMOTE}\'s {requests.upstream(ROOT)}, for '
          'whoever works on bug_scrub to see. It only asks for the feature: nothing is '
          'built until someone agrees with you what it is.')
    return 0


def learning(args):
    """bug_scrub answers, score, teach, pending, approve and reject."""
    if args.command in ('pending', 'approve', 'reject'):
        found = learn.waiting(args.cache)
        if args.command == 'pending':
            for n, (key, lesson) in enumerate(found, 1):
                case, said = lesson['case'], lesson['answer']
                print(f'{n:3}  #{case["issue"]}, as {case["who"]} did on {case["when"][:10]}: '
                      f'{said.get("summary", "")}')
                print(f'     {lesson["analyst"]}, cost {lesson["cost"]}; agrees with '
                      f'{lesson["gained"]} more things people did; '
                      f'{os.path.join(args.cache, "pending", key, "change.diff")}')
            print(f'{len(found) or "No"} change{"" if len(found) == 1 else "s"} waiting.')
            return 0
        if not 0 < args.number <= len(found):
            raise ValueError(f'no change {args.number}: see bug_scrub pending')
        key = found[args.number - 1][0]
        if args.command == 'reject':
            learn.reject(args.cache, key)
            print(f'Rejected {key}.')
        else:
            print(f'Committed it as {learn.approve(args.cache, key, args.library, ROOT)}: '
                  'nothing was pushed.')
        return 0
    path = os.path.join(args.cache, 'answers', f'{args.project}.json')
    if args.command == 'answers':
        people = {int(p) for p in args.people.split(',')}
        tracker = tracker_of(args)
        print(f'Reading the {args.project} issues that {len(people)} people updated since '
              f'{args.since} ...', file=sys.stderr)
        found = answers.collect(tracker, web.GitHub(), args.project, args.since, people,
                                args.cache, args.qa_library, limit=args.limit)
        answers.save(found, path)
        kinds = collections.Counter(kind for a in found for kind, _ in a.actions)
        print(f'{len(found)} answers on {len({a.issue for a in found})} issues: ' +
              ', '.join(f'{n} {kind}' for kind, n in kinds.most_common()))
        print(f'Saved: {path}')
        return 0
    # What people did on the tracker, and what they said in reviews here.
    found = (answers.load(path) if os.path.exists(path) else []) + learn.said(args.cache)
    if not found:
        raise ValueError(f'no answers for {args.project} yet: run bug_scrub answers first, or '
                         'say what issues need in bug_scrub review (d)')
    scored = learn.score(found)
    if args.command == 'score':
        print('\n'.join(learn.lines(scored)))
        return 0
    analyst = args.settings.agent('analyst')
    if not analyst:
        raise ValueError('no analyst: choose one with bug_scrub setup, or give --analyst')
    why = analyst.missing()
    if why:
        raise ValueError(why)
    for n in args.groups:
        if not 0 < n <= len(scored['wrong']):
            raise ValueError(f'no group {n}: see bug_scrub score')
        (kind, what, action, where), cases = scored['wrong'][n - 1]
        case = max(cases, key=lambda a: a.when)
        print(f'Lesson {n}: {kind} {what} where the tree said {action} ({where or "-"}), '
              f'{len(cases)} like it; on #{case.issue}, as {case.who} did on {case.when[:10]}')
        lesson = learn.Lesson(case, analyst, args.library, args.cache, found,
                              say=lambda line: print(f'  {line}'))
        try:
            said, wrong = lesson.run()
        except JudgeError as e:
            print(f'  {analyst.name} gave no answer: {e}')
            continue
        print(f'  {said.get("assessment")}: {said.get("summary", "")}')
        if wrong:
            print('  Its change did not pass, and is not kept: ' + '; '.join(wrong)[:600])
        elif said.get('assessment') == 'teach':
            print(f'  Its change passed the checks, and waits for you: bug_scrub pending')
        else:
            print(f'  It changes nothing: {said.get("why", "")[:400]}')
        print(f'  Cost: {lesson.cost} {getattr(analyst, "unit", "")}; its work: {lesson.workdir}')
    return 0


def tracker_checks(path=None, tracker=None):
    """Lines that say whether bug_scrub has a tracker key (from $REDMINE_API_KEY, or the
    file path, the tracker_key_file setting's), and whose the tracker says it is, for
    setup's checks. The key is never said."""
    found = web.tracker_key(path)
    if not found:
        return ['Tracker key: none: without one, the review sends nothing to the tracker']
    try:
        user = (tracker or web.Tracker(places.tracker())).with_key(found).get(
            'users/current.json')['user']
    except Exception as e:  # noqa: BLE001 - what the tracker said, without the key
        return [f'Tracker key: the tracker did not take it ({type(e).__name__})']
    who = ' '.join(filter(None, (user.get('firstname'), user.get('lastname')))) or \
        user.get('login', '?')
    return [f'Tracker key: the tracker takes it, as {who}']


def github_checks(github=None):
    """Lines that say how GitHub is read, which a scrub reads each issue's PRs from, and
    how many of the hour's requests are left."""
    github = github or web.GitHub()
    how, signed_in = github.access()
    lines = [f'GitHub: read {how}']
    try:
        core = github.get('rate_limit')['resources']['core']
        lines.append(f'GitHub: {core["remaining"]} of {core["limit"]} requests left this hour')
    except Exception as e:  # noqa: BLE001 - what GitHub said
        lines.append(f'GitHub: could not say how many requests are left ({type(e).__name__})')
    return lines


def jira_checks(path=None):
    """Lines that say whether bug_scrub has a Jira key ($JIRA_API_TOKEN, or the file path,
    the jira_key_file setting's), for setup's checks; bug_scrub check says whether the
    site takes it. The key is never said."""
    found = jira_api.jira_key(places.tracker(), path)
    return [f'Jira key: {"found" if found else "none"} ({jira.JiraTracker.KEY_HELP})'
            + ('; bug_scrub check says whether the site takes it' if found else
               f': {places.tracker_host()} shows no issue without one')]


def key_file_of(args):
    """The file the key setting names (jira_key_file, or tracker_key_file), for args parsed
    by main; None without the settings."""
    found = getattr(args, 'settings', None)
    name = 'jira_key_file' if site.is_jira() else 'tracker_key_file'
    return found.value(name) if found else None


def site_jira(key=None, key_file=None):
    """The site's Jira, read with the person's key (see triage_core.jira.jira_key), from
    key_file if it is given."""
    url = places.tracker()
    return jira_api.Jira(url, jira_api.jira_key(url, key_file) if key is None else key)


def tracker_of(args, jira_site=None):
    """The site's tracker, as bug_scrub reads it, and its profile in use: a Redmine as
    web.Tracker reads it; a Jira, with the person's key, as JiraTracker."""
    if not site.is_jira():
        if database.current() is not None and database.current().get('scrub'):
            profile.use(site.profile_of())
        return web.Tracker(places.tracker())
    j = jira_site or site_jira(key_file=key_file_of(args))
    if not j.key:
        raise ValueError(f'no Jira key: paste it with bug_scrub setup (or '
                         f'{jira.JiraTracker.KEY_HELP}): {places.tracker_host()} shows no '
                         'issue without one')
    t = jira.JiraTracker(j, site.keep())
    profile.use(site.profile_of(j.priorities()))
    return t


class Lookups(lookups.Lookups):
    """bug_scrub's lookups of a PR's QA batches, whose authors are not matched to the site's
    people (scrub: match_authors false): its PRs say nothing of who they are there."""

    def person(self, login):
        return None


def lookups_of(tracker, github, args, project=None, team=()):
    """The lookups of a scrub: authors matched to the site's people unless the DB says not."""
    kind = lookups.Lookups if site.match_authors() else Lookups
    return kind(tracker, github, args.cache, project, team)


def run(args, out=sys.stdout, jira_site=None, github=None):
    """Scrub the list args names: (results, the tracker, where they are saved)."""
    if args.again and args.since:
        raise ValueError('--since reads every issue again, as of that day, and --again reads '
                         'none: give one of them')
    name, url = list_of(args.list)
    tracker, github = tracker_of(args, jira_site), github or web.GitHub()
    if hasattr(github, 'access') and not github.access()[1]:
        # Said first, as its PRs would fail to read a few issues in, one by one.
        print(f'Warning: GitHub is read {github.access()[0]}.', file=sys.stderr)
    issues, directory = os.path.join(args.cache, 'issues'), os.path.join(args.cache, 'scrubs', name)
    if args.again:
        if not scrub.last(directory):
            raise ValueError(f'{name} has not been scrubbed here yet: scrub it without --again')
        results = scrub.again(directory)
        return results, tracker, scrub.save(results, directory, scrub.last(directory),
                                            scrub.held(directory),
                                            scrub.last_scrub_kept(directory))
    since = f'{args.since}T00:00:00Z' if args.since else None
    qa_library = getattr(args, 'qa_library', None)
    seen = sightings.index(qa_library) if qa_library else None
    project = project_of(url)
    held = tags.held(tracker, project) if project else None
    # Who is on the team, read now if it was not this week: issues nobody owns are
    # given to them, and a PR's author is matched to them.
    team = active_developers(args, tracker, github, project) if project else []
    found = lookups_of(tracker, github, args, project, team)
    print(f'Reading the {tracker.count(url)} issues of {name}, their PRs and the QA batches '
          f'they are in{"" if seen is None else ", with qa_triage sightings"} ...',
          file=sys.stderr)
    results = scrub.scrub(tracker, github, url, issues, limit=args.limit, since=since, seen=seen,
                          held=held, progress=progress if sys.stderr.isatty() else None,
                          lookups=found, about=site.about(args))
    if args.since:
        last = {'day': args.since, 'why': 'as you gave it'}
    else:
        day, why = scrub.last_scrub_of(results, datetime.date.today())
        last = {'day': day, 'why': why} if day else {'why': why}
    print(f'The last scrub: {last.get("day") or "not found"} ({last["why"]}).', file=sys.stderr)
    saved = scrub.save(results, directory, held=held, last=last)
    if project == 'rados':
        try:
            read_hitters(args, tracker, github,
                         [scrub.update_raw(r.where) for r in results if r.where])
        except Exception as e:  # noqa: BLE001 - the scrub is whole without them
            print(f'What fails the most QA batches could not be read: {type(e).__name__}: {e}',
                  file=sys.stderr)
    return results, tracker, saved


def hitters_in(args):
    """The directory of the person's cache the hitters are kept in: theirs alone, as the
    wiki they are read from needs a key."""
    return os.path.join(args.cache, 'hitters')


def hitters_of(args):
    """The hitters read last, for run and review of a list of RADOS's; else None."""
    return hitters.load(hitters_in(args)) if project_of(list_of(args.list)[1]) == 'rados' \
        else None


def read_hitters(args, tracker, github, raws=()):
    """Read the issues that fail the most QA batches (see hitters), and keep them; raws
    are issues the scrub read already."""
    kept = getattr(args, 'settings', None)
    found = hitters.read(
        tracker, github, since=getattr(args, 'hit_since', None),
        qa_library=getattr(args, 'qa_library', None), suite=getattr(args, 'suite', 'rados'),
        directory=os.path.join(hitters_in(args), 'issues'), raws=raws,
        key=web.tracker_key(kept.value('tracker_key_file')) if kept else None,
        say=lambda line: print(line, file=sys.stderr))
    hitters.save(found, hitters_in(args))
    return found


def hitting(args):
    """bug_scrub hitters: the issues that fail the most QA batches."""
    if args.again:
        if args.hit_since:
            raise ValueError('--since reads them again, and --again reads nothing: give one')
        found = hitters.load(hitters_in(args))
        if not found:
            raise ValueError('they have not been read here yet: bug_scrub hitters')
    else:
        found = read_hitters(args, tracker_of(args), web.GitHub())
    print('\n'.join(hitters.report(found, args.branch, args.suite, args.limit)))
    return 0


def show(args, jira_site=None, github=None, out=sys.stdout):
    """What one issue needs, and why, as it is now."""
    github = github or web.GitHub()
    if site.is_jira():
        kind, key = jira_api.jql_of(args.issue)
        key = key if kind == 'key' else args.issue.strip()
        tracker = tracker_of(args, jira_site)
        day = scrub.last_scrub_kept(os.path.join(args.cache, 'scrubs',
                                                 site.default_list())).get('day')
        # Without --release, the tree takes the release the issue targets as the one asked of.
        told = site.about(argparse.Namespace(release=getattr(args, 'release', None), list=None))
        issue, files = snapshot.take(
            tracker, github, key, os.path.join(args.cache, 'issues'), tracker.names(),
            f'{day}T00:00:00Z' if day else None, issue=tracker.issue(key),
            lookups=lookups_of(tracker, github, args), extra={'about': told} if told else None)
        print('\n'.join(details(scrub.Result(issue, core.explain(issue, files), files.root),
                               tracker)), file=out)
        return 0
    number = re.search(r'(\d+)/?$', args.issue)
    if not number:
        raise ValueError(f'{args.issue} names no issue')
    tracker, number = tracker_of(args), int(number.group(1))
    qa_library = args.settings.value('qa_library')
    seen = sightings.index(qa_library).get(number, []) if qa_library and \
        os.path.isdir(qa_library) else None
    raw = tracker.issue(number)
    project = (raw.get('project') or {}).get('id')
    # As the scrub of RADOS's list reads it: its PRs' QA batches and authors, the
    # code it names, and the last scrub that list found.
    found = lookups_of(tracker, github, args, project,
                       active_developers(args, tracker, github, 'rados'))
    extra = {}
    if scrub.needs_owner(raw):
        code_of = found.code(raw)
        if code_of:
            extra['code'] = code_of
    day = scrub.last_scrub_kept(os.path.join(args.cache, 'scrubs', 'rados')).get('day')
    issue, files = snapshot.take(tracker, github, number, os.path.join(args.cache, 'issues'),
                                 tracker.names(), f'{day}T00:00:00Z' if day else None, seen,
                                 extra, issue=raw, lookups=found)
    print('\n'.join(details(scrub.Result(issue, core.explain(issue, files), files.root),
                            tracker)), file=out)
    return 0


def open_shared(args, name, directory, err=None):
    """For run and review: the directory of the clone the scrub of list name is shared
    in, as the setting shared says, with that scrub made the person's own in directory;
    None to read the tracker: the setting is none, --fresh or --since asks to, or the
    repository the tool keeps a clone of has no scrub of the list yet, as before the
    first extract. A clone the person keeps that has none is a ValueError."""
    err = err or sys.stderr
    if getattr(args, 'fresh', False) or getattr(args, 'since', None):
        return None
    where = shared.place(args.settings.value('shared'), args.cache)
    if not where:
        return None
    # Where it may be fetched from is checked before anything is.
    allowed(where)
    try:
        said = shared.opened(where, name, directory)
    except ValueError as e:
        if not where.url:
            raise
        print(f'{e}: the tracker is read (extract shares a scrub of it).', file=err)
        return None
    for line in said:
        print(line, file=err)
    return where.directory


def may_share(url):
    """True if what is the DB's may be fetched from and sent to url (see
    triage_core.database.Database.allows): always, but for a DB that is private or shares
    only with some hosts."""
    db = database.current()
    return db is None or db.allows(url)


def allowed(where, why=None):
    """ValueError, before anything is fetched or sent, if where (a shared.Place) is on a host
    the DB in use does not let a scrub be shared with. A clone the person keeps is checked
    when its remotes are (shared.check)."""
    db = database.current()
    if not where or db is None or not db.restricted:
        return
    if where.url and not may_share(where.url):
        only = ', '.join(db.site('share_only') or []) or 'no host'
        raise ValueError(f'{where.url} is not a place the DB {db.name or db.source} lets a scrub '
                         f'be shared (it shares only with {only}): nothing was fetched or '
                         'written')
    if not where.url:
        shared.check(where.directory, may_share)


def extract(args, out=None, jira_site=None):
    """extract: read the list from the tracker, once, as run does, and commit its scrub to
    where its people share it (--into, or the setting shared), for each of them to
    review without reading the tracker (see shared)."""
    out = out or sys.stdout
    where = shared.place(args.into or args.settings.value('shared'), args.cache)
    if not where:
        raise ValueError('extract needs where to share the scrub: --into (a clone, or a '
                         'repository\'s URL#branch), or the setting shared (bug_scrub setup)')
    # Where it may go is checked before anything is fetched from, or pushed to, it.
    allowed(where)
    why = shared.ready(where, create=True)
    if why:
        raise ValueError(f'the scrub cannot be shared there: {why}')
    repo = where.directory
    shared.check(repo, may_share)
    again = argparse.Namespace(**dict(vars(args), again=False,
                                      qa_library=args.settings.value('qa_library')))
    results, _, saved = run(again, jira_site=jira_site) if jira_site else run(again)
    name, url = list_of(args.list)
    project = project_of(url)
    with open(saved) as f:
        last = json.load(f).get('last_scrub')
    for line in shared.extract(os.path.dirname(saved), repo, name,
                               os.path.join(args.cache, f'developers-{project}.json')
                               if project else None, args.push, may_share, len(results), last):
        print(line, file=out)
    return 0


def check(args, out=sys.stdout, jira_site=None):
    """Whether the key works, and what the site has that the scrub reads: its server, its
    priorities and statuses against the DB's, the fields the DB names, how many issues each
    list has, and the first of the default list."""
    def say(line=''):
        print(line, file=out)
    for line in github_checks():
        say(line)
    if not site.is_jira():
        say(f'{places.tracker()}: Redmine')
        for line in tracker_checks(key_file_of(args)):
            say(line)
        tracker = tracker_of(args)
        for name, query in sorted(site.lists().items()):
            say(f'List {name}: about {tracker.count(query)} issues')
        return 0
    j = jira_site or site_jira(key_file=key_file_of(args))
    server = j.server()
    say(f'{j.url}: Jira, {server.get("deploymentType", "?")}, version '
        f'{server.get("version", "?")}')
    if not j.key:
        say(f'No Jira key ({jira.JiraTracker.KEY_HELP}): without one the site shows no '
            'issue.')
        return 2
    me = j.myself()
    say(f'The key is {me.get("displayName") or me.get("name") or "someone"}\'s.')
    priorities = j.priorities()
    say('Priorities, highest first: ' + ', '.join(p['name'] for p in priorities))
    chosen = site.profile_of(priorities)
    say(f'An issue that needs a person now is raised to: {chosen.urgent or "(none)"}')
    wanted = [p for p in (site.value('priorities') or []) if p not in {x['name'] for x in
                                                                        priorities}]
    for name in wanted:
        say(f'  the DB names the priority {name!r}, which the site does not have')
    statuses = sorted({s['name'] for s in j.statuses()}, key=str.lower)
    say(f'Statuses ({len(statuses)}): ' + ', '.join(statuses))
    if not chosen.statuses:
        say('  the DB says what none of them means to the scrub yet (scrub: statuses), so it '
            'proposes no status change.')
    for meaning, name in sorted(chosen.statuses.items()):
        if name not in statuses:
            say(f'  the DB names the status {name!r} ({meaning}), which the site does not have')
    found = j.fields()
    by_name = {}
    for f in found:
        by_name.setdefault(f.get('name', ''), []).append(f)
    say(f'Fields: {len(found)}' + ('; those the scrub reads:' if site.fields() else ''))
    for name in site.fields():
        have = by_name.get(name, [])
        said = '; '.join(f'{f["id"]}, {(f.get("schema") or {}).get("type", "?")}'
                         + (f' of {(f.get("schema") or {}).get("items")}'
                            if (f.get('schema') or {}).get('items') else '') for f in have)
        say(f'  {name}: {said or "not on the site"}')
    for name, jql in sorted(site.lists().items()):
        say(f'List {name}: about {j.count(jql)} issues')
    first_list = site.default_list()
    first = next(iter(j.search(site.lists()[first_list], page=1)), None) \
        if first_list in site.lists() else None
    if first:
        key = first['key']
        whole = jira.JiraTracker(j, site.keep()).issue(key)
        said = [f['name'] for f in whole['custom_fields']]
        say(f'{key}, the first of {first_list}: {(whole.get("status") or {}).get("name")}, '
            f'{(whole.get("priority") or {}).get("name")}; {len(whole["journals"])} changes and '
            f'comments, {len(whole["links"])} remote links; fields with a value: '
            + ', '.join(said))
    return 0


def active_developers(args, tracker, github, project):
    """[developers.Developer] of project's, as kept in the cache this week, or read."""
    return developers.cached(os.path.join(args.cache, f'developers-{project}.json'),
                             lambda: developers.read(tracker, github, project))


def progress(done, of):
    print(f'\r{done * 100 // of}% read', end='\n' if done == of else '', file=sys.stderr,
          flush=True)


def summarise(args):
    """bug_scrub summarise: ask an AI agent for a summary of each issue of the last
    scrub of a list that has none of it as it is now: the recent ones, the teuthology
    top ten first, or those named; it costs, for each."""
    name, _ = list_of(args.list)
    directory = os.path.join(args.cache, 'scrubs', name)
    if not scrub.last(directory):
        raise ValueError(f'{name} has not been scrubbed here yet: bug_scrub run {args.list}')
    results = scrub.again(directory)
    known = {r.issue.id: facts.of(r) for r in results}
    kept = os.path.join(args.cache, 'summaries')
    if args.issues:
        wanted = {int(n) for n in re.findall(r'\d+', args.issues)}
        rs = [r for r in results if r.issue.id in wanted]
    else:
        top = [f.issue for f in tags.hit_list(known.values())]
        rs = sorted((r for r in results if known[r.issue.id].recent or r.issue.id in top),
                    key=lambda r: (r.issue.id not in top, top.index(r.issue.id)
                                   if r.issue.id in top else 0, scrub.RANK[r.action]))
    rs = [r for r in rs if args.again or not ai_summary.kept(kept, r) or
          ai_summary.kept(kept, r).get('older') or ai_summary.kept(kept, r).get('failed')]
    rs = rs[:args.limit] if args.limit else rs
    if not rs:
        print('Every issue asked for has an AI summary of it as it is now.')
        return 0
    agent = args.settings.agent('summariser')
    if not agent:
        raise ValueError('no summariser: choose one with bug_scrub setup, or give --agent')
    why = agent.missing() if hasattr(agent, 'missing') else None
    if why:
        raise ValueError(why)
    if not args.yes:
        if not sys.stdin.isatty():
            raise ValueError('it asks at a terminal before it asks an AI agent; or give --yes')
        answer = input(f'Ask {agent.name} for a summary of {len(rs)} issue'
                       f'{"" if len(rs) == 1 else "s"}? It costs, for each. [y/N] ')
        if answer.strip().lower() not in ('y', 'yes'):
            return 0
    found = []
    for n, r in enumerate(rs, 1):
        s = ai_summary.summarise(agent, r, known[r.issue.id], kept,
                              os.path.join(directory, 'summary-work'))
        found.append(s)
        print(f'{snapshot.label(r.issue.id)} ({n} of {len(rs)}) {r.issue.subject[:80]}')
        print('\n'.join(f'  {line}' for line in ai_summary.lines(s)), flush=True)
    cost = ai_summary.total_cost(found)
    print(f'{sum(1 for s in found if not s.get("failed"))} of {len(found)} summarised' +
          (f', for {cost:.2f} in all ({cost / len(found):.3f} each)' if cost else '') + '.')
    return 0


def tag_changes(args):
    """bug_scrub tags: the tag changes the last scrub of a list plans, and, with --send,
    send them once the person says yes at the terminal."""
    name, _ = list_of(args.list)
    directory = os.path.join(args.cache, 'scrubs', name)
    if not scrub.last(directory):
        raise ValueError(f'{name} has not been scrubbed here yet: bug_scrub run {args.list}')
    results = scrub.again(directory)
    changes = tags.plan([facts.of(r) for r in results], scrub.held(directory))
    print(f'{len(changes)} tag change{"" if len(changes) == 1 else "s"} for {name}, from its '
          f'scrub of {scrub.last(directory)}:')
    for c in changes:
        print(f'  {c.line()}')
    if not args.send or not changes:
        return 0
    key = web.tracker_key(args.settings.value('tracker_key_file'))
    if not key:
        raise ValueError('no tracker key: paste it with bug_scrub setup, or set '
                         'REDMINE_API_KEY: nothing sent')
    if not sys.stdin.isatty():
        raise ValueError('--send asks at a terminal before it sends anything')
    answer = input(f'Send these {len(changes)} to the tracker, as you, each tagging only '
                   '(no one is mailed)? [y/N] ')
    if answer.strip().lower() not in ('y', 'yes'):
        print('Nothing was sent.')
        return 0
    writer = web.Tracker(key=key)
    sent = 0
    for c in changes:
        try:
            update.send(writer, update.Update(c.issue, add=c.add, remove=c.remove), {}, {}, {})
            sent += 1
        except Exception as e:  # noqa: BLE001 - said, and the rest sent
            print(f'{snapshot.label(c.issue)}: not sent: {type(e).__name__}: {e}', file=sys.stderr)
    print(f'Sent {sent} of {len(changes)}.')
    return 0 if sent == len(changes) else 1


COMMANDS = ('run', 'review', 'show', 'tags', 'summarise', 'verify', 'request', 'requests', 'answers',
            'score', 'teach', 'pending', 'approve', 'reject', 'setup', 'extract', 'hitters',
            'check')
# The options before the command that take a value.
GLOBAL_VALUES = ('--db', '--library', '--cache')


def with_command(argv):
    """argv, with review as its command if it names none: bug_scrub alone reviews the
    default list, and bug_scrub LIST reviews LIST, as qa_triage RUN reviews a run."""
    argv, i = list(argv), 0
    while i < len(argv):
        word = argv[i]
        if word in ('-h', '--help', '--version') or word in COMMANDS:
            return argv
        if word in GLOBAL_VALUES:
            i += 2
        elif word.startswith(tuple(f'{option}=' for option in GLOBAL_VALUES)):
            i += 1
        else:
            return argv[:i] + ['review'] + argv[i:]
    return argv + ['review']


def at_terminal():
    return sys.stdin.isatty() and sys.stdout.isatty()


def alone(tool, parser, out=None):
    """What tool does run alone, with no arguments, without a terminal: says its help,
    and what it does at one."""
    out = out or sys.stdout
    parser.print_help(out)
    print(f'\nAt a terminal, {tool}.sh alone opens the review of its list, as {tool}.sh '
          'review does: its last scrub, or, if you say yes, a scrub of it; and, the first '
          f'time, its settings first ({tool}.sh setup).', file=out)
    return 0


def scrub_first(name, directory, ask=None):
    """For a tool run alone: True if its list name may be read, as it has been scrubbed
    before (the review opens that), or the person says yes to ask(question), by default
    input's."""
    if scrub.last(directory):
        return True
    answer = (ask or input)(f'{name} has not been scrubbed here yet. Scrub it now? It reads every issue '
                 'of it, and their PRs, a few minutes; it asks no AI and sends nothing. [Y/n] ')
    return answer.strip().lower() in ('', 'y', 'yes')


def main(argv=None):
    given = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog='bug_scrub', description=__doc__.split('\n\n')[0])
    parser.add_argument('--version', action='version', version=f'bug_scrub {version.version()}')
    parser.add_argument('--db', help='the DB to run with: a directory, or a git URL '
                                     '(url#branch) cloned into the cache and kept up to date; '
                                     'none for no DB (default: $BUG_SCRUB_DB, else the db '
                                     'setting, else the upstream DB)')
    parser.add_argument('--library', help='the library: a directory with nodes/ (default: the '
                                          'DB\'s bug_scrub_library)')
    parser.add_argument('--cache', default=cache_dir(),
                        help='where snapshots and results are kept (default: %(default)s)')
    sub = parser.add_subparsers(dest='command', required=True)
    for name, about in (('run', 'scrub a list, and say what each issue needs'),
                        ('review', 'work through a list, a command at a time')):
        p = sub.add_parser(name, help=about)
        p.add_argument('list', nargs='?',
                       help='the list: its URL, or one of the DB\'s lists (default: the '
                            'setting list)')
        p.add_argument('--release', help='the release the list is of, as 9.2z2, for a list '
                       'the DB\'s scrub: releases does not name')
        p.add_argument('--limit', type=int, help='scrub only the first LIMIT issues')
        p.add_argument('--again', action='store_true',
                       help='explain the snapshots of the last scrub again, with the tree as it '
                            'is now, reading nothing from the tracker or GitHub')
        p.add_argument('--since', type=since_day,
                       help='the day of the last bug scrub, as 2026-11-18, whose updates since '
                            'the scrub walks through, however long ago: the list is scrubbed '
                            'again, as of that day. By default, the last day the scrub\'s '
                            'people updated many of the issues, or tagged them scrubbed')
        p.add_argument('--qa-library',
                       help='qa_triage\'s library, whose settled jobs say where each issue was '
                            'seen in teuthology (default: the setting qa_library)')
        p.add_argument('--shard', type=scrub.shard, metavar='K/N',
                       help='scrub only every Nth issue, by number, as one of N people who '
                            'split the scrub (2/4: the second of four). The whole list is read, '
                            'for the top ten and who is given what; of a shared scrub, the '
                            'Kth of N equal parts')
        p.add_argument('--shared', metavar='WHERE',
                       help='where the scrub is shared: a repository\'s URL#branch, or a '
                            'clone of it; its scrub of the list is opened, reading nothing '
                            'from the tracker; none to read the tracker (default: the setting '
                            'shared, the scrubs branch of bug_scrub\'s own repository)')
        if name == 'review':
            p.add_argument('--plain', action='store_true',
                           help='a command at a time, not the full screen')
            p.add_argument('--fresh', action='store_true',
                           help='scrub the list again first, rather than open its last scrub')
            p.add_argument('--judge', help='the AI agent j and J ask (default: the setting '
                                           'judge: bug_scrub setup)')
            p.add_argument('--analyst', help='the AI agent l teaches the tree with (default: '
                                             'the setting analyst)')
            p.add_argument('--summariser', help='the AI agent i and I summarise issues with '
                                                '(default: the setting summariser)')
    sub.add_parser('check', help='whether the tracker\'s key works, and what the site has: its '
                                 'priorities and statuses, the fields a scrub reads, and how '
                                 'many issues each list has')
    p = sub.add_parser('extract', help='read a list from the tracker, once, and commit its '
                                       'scrub to the git repository its people share it in')
    p.add_argument('list', nargs='?', help='the list: its URL, or one of the DB\'s lists '
                                           '(default: the setting list)')
    p.add_argument('--release', help='the release the list is of, as 9.2z2, for a list the '
                                     'DB\'s scrub: releases does not name')
    p.add_argument('--into', metavar='WHERE', help='a clone of that repository, or its '
                                                   'URL#branch (default: the setting shared, '
                                                   'the scrubs branch of bug_scrub\'s own)')
    p.add_argument('--since', type=since_day,
                   help='the day of the last bug scrub, as 2026-11-18 (by default, as the scrub '
                        'finds it), for everyone who reviews it')
    p.add_argument('--limit', type=int, help='only the first LIMIT issues')
    p.add_argument('--push', action='store_true', help='push the commit, for the scrub\'s '
                                                       'people to pull')
    p = sub.add_parser('tags', help='the tags the last scrub of a list would change, and with '
                                    '--send, send them once you say yes')
    p.add_argument('list', nargs='?', help='the list: its URL, or one of the DB\'s lists')
    p.add_argument('--send', action='store_true', help='send them, once you say yes')
    p = sub.add_parser('summarise', help='ask an AI agent for a brief summary of each recent issue '
                                         'of the last scrub of a list (AI: it costs)')
    p.add_argument('list', nargs='?', help='the list: its URL, or one of the DB\'s lists')
    p.add_argument('--issues', help='only these issues, by number, as 83356,83417')
    p.add_argument('--limit', type=int, help='at most LIMIT issues')
    p.add_argument('--again', action='store_true', help='those summarised already, too')
    p.add_argument('--agent', help='the agent (default: the setting summariser)')
    p.add_argument('--yes', action='store_true', help='do not ask first')
    p = sub.add_parser('show', help='what one issue needs, and why')
    p.add_argument('issue', help='its number or URL (its key, on a Jira)')
    p.add_argument('--release', help='the release it is scrubbed for, as 9.2z2; by default, '
                                     'the one it targets')
    p = sub.add_parser('hitters', help='the issues, of any project, that fail the most QA '
                                       'batches, and where each is on its way to being fixed')
    p.add_argument('--since', type=since_day, dest='hit_since',
                   help='count the batches since this day, as 2026-11-18 (default: the last '
                        f'{hitters.DAYS} days)')
    p.add_argument('--branch', choices=hitters.BRANCHES,
                   help='only batches made from this branch (default: each, told apart)')
    p.add_argument('--suite', default='rados', help='only batches of this suite, or all '
                                                    '(default: %(default)s)')
    p.add_argument('--limit', type=int, default=2 * hitters.TOP,
                   help='at most LIMIT issues (default: %(default)s)')
    p.add_argument('--again', action='store_true', help='those read last, reading nothing')
    p.add_argument('--qa-library', help='qa_triage\'s library (default: the setting '
                                        'qa_library)')
    sub.add_parser('verify', help='check that every node file\'s examples take their paths')
    p = sub.add_parser('request', help='ask for a feature: commit a file that says what it must '
                                       'do, and push it, for whoever works on bug_scrub to '
                                       'agree with you and build')
    p.add_argument('title', help='the feature, in a line')
    p.add_argument('--text', help='what it must do; without it, read from the terminal or stdin')
    p.add_argument('--no-push', action='store_true',
                   help='commit it here only (requests --push sends it later)')
    p = sub.add_parser('requests', help='the feature requests not done or declined yet, '
                                        'and which are here only')
    p.add_argument('--push', action='store_true',
                   help='push those here only, each as a commit of its own')
    p = sub.add_parser('answers', help='read what the people who scrub did to the issues, and '
                                       'snapshot each issue as it was just before')
    p.add_argument('--project', default='rados')
    p.add_argument('--since', default=(datetime.date.today() -
                                       datetime.timedelta(days=90)).isoformat(),
                   help='what they did since (default: %(default)s)')
    p.add_argument('--people', default=','.join(str(n) for n in answers.PEOPLE),
                   help='their tracker user ids (default: the RADOS scrub\'s)')
    p.add_argument('--limit', type=int, help='read only the first LIMIT issues')
    p.add_argument('--qa-library', help='qa_triage\'s library (default: the setting '
                                        'qa_library)')
    for name, about in (('score', 'how often the tree suggests what people did'),
                        ('teach', 'teach the tree where it disagrees with people, with an '
                                  'analyst (AI: it costs)')):
        p = sub.add_parser(name, help=about)
        p.add_argument('--project', default='rados')
        if name == 'teach':
            p.add_argument('--analyst',
                           help='the agent, as qa_triage names them, such as bob+files or '
                                'claude:sonnet+files (default: the setting analyst)')
            p.add_argument('groups', nargs='*', type=int, default=[1],
                           help='the disagreements to teach, by their numbers in bug_scrub '
                                'score (default: the commonest)')
    sub.add_parser('pending', help='the lessons\' changes that wait for your approval')
    for name in ('approve', 'reject'):
        p = sub.add_parser(name, help=f'{name} a lesson\'s change: its number in pending')
        p.add_argument('number', type=int)
    settings.add_command(sub, 'bug_scrub')
    if not given and not at_terminal():
        return alone('bug_scrub', parser)
    args = parser.parse_args(with_command(given))

    if args.command in ('request', 'requests'):
        return request(args)
    try:
        # The DB first: the settings' defaults, and their keys, are its.
        found = database.find(args.db, settings.peek('bug_scrub', 'db'), os.environ, args.cache,
                              'bug_scrub', fetch=args.command != 'setup',
                              say=lambda line: print(line, file=sys.stderr))
        database.use(found)
        scrub.TRACKER = places.tracker_about()
        args.settings = settings.of_args('bug_scrub', settings_for(), args,
                                         {'agent': 'summariser'})
        args.library = args.library or (found.scrub_library if found else None)
        args.database = found

        def checks():
            if site.is_jira():
                return jira_checks(args.settings.value('jira_key_file'))
            return tracker_checks(args.settings.value('tracker_key_file'))
        if args.command == 'setup':
            return settings.command(args, args.settings, checks)
        if not given:
            settings.first(args.settings, checks, need=(lambda: None if jira_api.jira_key(
                places.tracker(), key_file_of(args)) else 'no Jira token yet')
                if site.is_jira() else None)
        if not args.library:
            raise ValueError('no library: this run has no DB with a bug_scrub_library/. Run with '
                             'a DB that has one (--db, or the db setting) or name it '
                             '(--library)')
    except (ValueError, OSError, subprocess.SubprocessError, RuntimeError) as e:
        print(f'bug_scrub: {e}', file=sys.stderr)
        return 2
    # The analyst's answer schema is bug_scrub's own. Set here, as bug_scrub runs, not
    # as it is imported: a process that has qa_triage too, as the tests do, keeps its.
    agents.PROMPTS = PROMPTS

    core.use(os.path.join(args.library, 'nodes'))
    if learned.UNLOADED:
        for name, why in sorted(learned.UNLOADED.items()):
            print(f'bug_scrub: {name} did not load: {why}', file=sys.stderr)
        return 1
    try:
        if args.command in ('answers', 'score', 'teach', 'pending', 'approve', 'reject'):
            return learning(args)
        if args.command == 'tags':
            return tag_changes(args)
        if args.command == 'summarise':
            return summarise(args)
        if args.command == 'hitters':
            return hitting(args)
        if args.command == 'verify':
            wrong = scrub.verify(args.library)
            for name, example, want, why in wrong:
                print(f'{name}: {example} should take "{want}", but {why}')
            examples = sum(len(f.examples) for f in learned.FILES.values())
            print(f'{len(learned.FILES)} node files, {examples} examples: '
                  f'{len(wrong) or "none"} wrong')
            return 1 if wrong else 0
        if args.command == 'check':
            return check(args)
        if args.command == 'show':
            return show(args)
        if args.command == 'extract':
            return extract(args)
        name, _ = list_of(args.list)
        directory = os.path.join(args.cache, 'scrubs', name)
        # The scrub everyone shares, if there is one: as of its extract, read from no
        # tracker.
        repo = open_shared(args, name, directory)
        if repo:
            args.again = True
        else:
            args.again = args.again or opens_last(args, directory)
            if not given and not scrub_first(name, directory):
                print('Nothing was read.')
                return 0
        results, tracker, saved = run(args)
        mine = scrub.split(results, args.shard, equal=bool(repo))
        if args.shard:
            k, n = args.shard
            print(f'Shard {k} of {n}: {len(mine)} of the {len(results)} issues, ' +
                  ('one of equal parts of the shared scrub.' if repo else
                   f'those whose number leaves {k - 1} divided by {n}.'), file=sys.stderr)
        if args.command == 'run':
            print('\n'.join(summary(mine, tracker)))
            hit = hitters_of(args)
            if hit:
                print('\n' + '\n'.join(hitters.report(hit)))
            print(f'\nResults: {saved}')
            return 0
        if args.plain or not (sys.stdin.isatty() and sys.stdout.isatty()):
            review = Review(mine, tracker, None if sys.stdin.isatty() else sys.stdin,
                            hit=hitters_of(args))
            review.do_summary('')
            review.cmdloop()
            return 0

        def rescrub(since=None):
            if repo:
                # A shared scrub is pulled again, as its extract last read it.
                shared.opened(repo, name, directory)
                found, _, _ = run(argparse.Namespace(**dict(vars(args), again=True)))
                return found
            # As of the day the person gave, with D or --since, or the one the scrub finds.
            fresh = argparse.Namespace(**dict(vars(args), again=False, since=since or args.since))
            with contextlib.redirect_stderr(io.StringIO()):
                found, _, _ = run(fresh)
            return found
        def key():
            if site.is_jira():
                return jira_api.jira_key(places.tracker(), args.settings.value('jira_key_file'))
            return web.tracker_key(args.settings.value('tracker_key_file'))
        model = screen.Model(results, name, directory, tracker, rescrub, key(),
                             requests.person(ROOT), judge=args.settings.agent('judge'),
                             analyst=args.settings.agent('analyst'), library=args.library,
                             summariser=args.settings.agent('summariser'),
                             settings=args.settings, rekey=key, shared=repo,
                             cache=args.cache, root=ROOT, held=scrub.held(directory),
                             hit=lambda: hitters_of(args),
                             last=scrub.last_scrub_kept(directory), shard=args.shard,
                             # A shared scrub's team is the one its extract read.
                             developers=shared.team(repo, name) if repo else
                             active_developers(args, tracker, web.GitHub(),
                                               project_of(list_of(args.list)[1]))
                             if project_of(list_of(args.list)[1]) else [])
        triage_core.screen.run(model)
        return 0
    except (ValueError, jira_api.JiraError) as e:
        print(f'bug_scrub: {e}', file=sys.stderr)
        return 2
