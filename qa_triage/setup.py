"""qa_triage setup: a page to choose the settings and keys, kept in your config file.

qa_triage offers it the first time it runs with no config file, and qa_triage setup
opens it any time. It shows each setting with what it is for and what it is now;
enter changes one, from a menu where there are choices, and c checks them all: that
the agents can run here, that the tracker takes its key, and that the archive host
answers. A key you paste is kept in a file next to the config file that only you can
read, and the config file names that file: it never holds a key itself.
"""

import curses
import os
import subprocess
import urllib.error

import yaml

from . import config, share
from .agents import installed, make_agent, make_judge, parse_spec
from .sources import ARCHIVE, parse_archive, tracker_key, tracker_user
from .tui import Screen, wrap

SETTINGS = (
    ('judge', 'Judge',
     'The agent asked about the groups of jobs the tree and the records could not '
     'decide, and asked to check and explain the rest. It is asked often, so a quick, '
     'cheap one is best. none: no AI, the tree and the records alone.'),
    ('analyst', 'Analyst',
     'The agent that learns from a group (l), answers a doubt (d) and talks (t): it '
     'reads the logs and changes the records and the tree, which every later run '
     'uses, so a strong one is worth what it costs. By default, the judge\'s agent, '
     'reading the evidence files.'),
    ('db', 'Library',
     'The shared library of what qa_triage has learned: the problem records, the '
     'questions the tree learned, the settled jobs and the debug scripts. A directory, '
     'or a git repository\'s URL, which is cloned into the cache and kept up to date; '
     'qa_triage share proposes what you learn to it. By default, the records that come '
     'with qa_triage.'),
    ('tracker_key', 'Tracker key',
     'Your tracker.ceph.com API key (My account, then API access key), to file issues '
     'from the review (i). Without one, the review drafts issues for you to file. '
     '$REDMINE_API_KEY, if set, comes first, then this, then ~/.redmine_key.'),
    ('tracker_project', 'Tracker project', 'The tracker project that issues are filed in.'),
    ('archive', 'Job files',
     'Where the job files are read: on a sepia host that has the archive, over ssh, '
     'where they are, which needs the sepia VPN; or downloaded from qa-proxy over '
     'https, which is slower, and needs no VPN.'),
    ('git', 'Ceph clone',
     'The ceph clone that the source a job ran is checked out from, and that the fix '
     'check asks whether a fix is in a build.'),
    ('learn_max', 'Lessons per run',
     'The most groups of jobs that a run with an analyst (qa_triage run) learns from.'),
    ('learn_budget', 'Lesson budget',
     'The most one lesson may cost, in the analyst\'s own unit, before the analyst is '
     'asked no more and the lesson is left for a person; none for no limit.'),
)
# A choice that is typed instead.
OTHER = '\0other'
KEY = ('key', 'a key you paste: kept in a file only you can read')
KEY_FILE = ('file', 'a file that has it: the key alone, or a JSON object with it as '
                    'tracker.ceph.com_token')


class Setup:
    """The settings of your config file, as they are and as you change them, and
    what checking them found."""

    def __init__(self, environ=os.environ, cwd=None):
        self.environ, self.cwd = environ, cwd or os.getcwd()
        self.path = config.user_file(environ)
        self.directory = os.path.dirname(self.path)
        try:
            with open(self.path) as f:
                self.data = yaml.safe_load(f) or {}
        except FileNotFoundError:
            self.data = {}
        self.changed = False
        # {setting: (True if it is fine, what checking it found)}
        self.checks = {}

    # What the page shows.

    def rows(self):
        """[(setting, title, what it is now)], an agent's key after the agents."""
        out = []
        for name, title, _ in SETTINGS:
            out.append((name, title, self.shown(name)))
            if name == 'analyst':
                out += [(f'key:{agent}', f'Key for {agent}', self.shown(f'key:{agent}'))
                        for agent in self.keyed()]
        return out

    def about(self, name):
        if name.startswith('key:'):
            agent = self.agent_named(name[4:])
            return (f'The API key that {name[4:]} needs, as ${agent.key_env}, if it is not '
                    'set in the environment: a file that has it, or one you paste.')
        return dict((n, about) for n, _, about in SETTINGS)[name]

    def shown(self, name):
        data = self.data
        if name.startswith('key:'):
            found = (data.get('agents') or {}).get(name[4:], {}).get('key_file')
            return found or 'none'
        default = {
            'judge': f'{config.DEFAULTS["judge"]} (default)',
            'analyst': 'the judge\'s agent (default)',
            'tracker_key': ('$REDMINE_API_KEY' if self.environ.get('REDMINE_API_KEY') else
                            '~/.redmine_key' if os.path.exists(
                                os.path.expanduser('~/.redmine_key')) else 'none'),
            'tracker_project': f'{config.DEFAULTS["tracker_project"]} (default)',
            'db': 'the records that come with qa_triage (default)',
            'archive': f'{ARCHIVE} (default)',
            'git': 'the ceph clone you run it in (default)',
            'learn_max': f'{config.DEFAULTS["learn_max"]} (default)',
            'learn_budget': 'none (default)',
        }[name]
        value = data.get(name)
        if isinstance(value, list):
            value = ','.join(value)
        return default if value is None else str(value)

    def choices(self, name):
        """[(value, what it is)] for a setting chosen from a menu; None for one typed.
        '' is the default; OTHER, and KEY and KEY_FILE for a key, are typed."""
        if name in ('judge', 'analyst'):
            first = (('none', 'none: no AI, the tree and the records alone') if name == 'judge'
                     else ('', 'the judge\'s agent, reading the evidence files'))
            return [first, *self.agents(), (OTHER, 'another: type an agent, with its model '
                                                   'or settings, as the README\'s Agents '
                                                   'says')]
        if name == 'tracker_key' or name.startswith('key:'):
            return [KEY, KEY_FILE, ('', 'none' if name.startswith('key:') else
                                    'none here: $REDMINE_API_KEY, or ~/.redmine_key')]
        if name == 'archive':
            return [('', f'{ARCHIVE}: over ssh, where the files are; needs the sepia VPN'),
                    ('https', 'https: downloaded from qa-proxy; slower, needs no VPN'),
                    (OTHER, 'another host that has the archive: type it, as host:/directory')]
        if name == 'db':
            return [('', 'none: the records that come with qa_triage'),
                    (OTHER, 'a directory, or a git repository\'s URL: type it')]
        if name == 'git':
            return [('', 'the ceph clone you run it in, else the one qa_triage is in'),
                    (OTHER, 'one clone always: type its path'),
                    ('none', 'none: no checkouts, and the fix check goes by versions')]
        return None

    def agents(self):
        """[(agent, what it is)] to choose a judge or an analyst from: each kind
        installed here, with its own default model, and your config's agents."""
        found = [(spec, what if ':' in spec else f'{what}, with its default model')
                 for spec, what in installed()]
        for name, settings in (self.data.get('agents') or {}).items():
            if name not in dict(found):
                found.append((name, f'{name}: in your config, provider '
                                    f'{(settings or {}).get("provider")}'))
        return found

    def agent_named(self, name):
        return make_agent(name, self.data.get('agents') or {})

    def keyed(self):
        """The judge's and the analyst's agents that need a key."""
        found = []
        for name in ('judge', 'analyst'):
            for ref in str(self.data.get(name) or '').split(','):
                ref = ref.strip()
                if ref and ref != 'none' and ref not in found:
                    try:
                        if self.agent_named(ref).key_env:
                            found.append(ref)
                    except (ValueError, AttributeError):
                        pass
        return found

    # Changing them.

    def set(self, name, value):
        """Set a setting from what was chosen or typed: '' for its default."""
        value = value.strip() if isinstance(value, str) else value
        if name in ('learn_max', 'learn_budget') and value not in ('', 'none'):
            try:
                value = int(value) if name == 'learn_max' else float(value)
            except ValueError:
                raise ValueError(f'{value} is not a number') from None
        if name == 'archive' and value not in ('', 'https'):
            parse_archive(value)
        if name in ('judge', 'analyst') and value not in ('', 'none'):
            make_judge(value, self.data.get('agents') or {})
        if name.startswith('key:'):
            # The agent, in the config's agents, where its key_file setting goes.
            agent = self.data.setdefault('agents', {}).setdefault(
                name[4:], {'provider': parse_spec(name[4:])['provider']})
            if value:
                agent['key_file'] = value
            else:
                agent.pop('key_file', None)
        elif value == '' or (name == 'learn_budget' and value == 'none'):
            self.data.pop(name, None)
        else:
            self.data[name] = value
        self.changed = True
        self.checks.pop(name, None)

    def keep_key(self, name, key):
        """Keep a key in a file only you can read, next to the config file; its path."""
        os.makedirs(self.directory, exist_ok=True)
        path = os.path.join(self.directory, (name[4:] if name.startswith('key:') else name)
                            .replace(os.sep, '_') + ('' if name == 'tracker_key' else '_key'))
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as f:
            f.write(key.strip() + '\n')
        os.chmod(path, 0o600)
        return path

    def save(self):
        os.makedirs(self.directory, exist_ok=True)
        with open(self.path, 'w') as f:
            f.write('# qa_triage\'s settings on this machine, from qa_triage setup; see\n'
                    '# examples/config.yaml in qa_triage for all of them. Keys are kept in\n'
                    '# files only you can read, never here.\n')
            if self.data:
                yaml.safe_dump(self.data, f, sort_keys=False, width=100)
        self.changed = False

    # Checking them.

    def check(self, name):
        """(True if the setting is fine, what checking it found), kept in checks."""
        self.checks[name] = found = self._check(name)
        return found

    def check_all(self):
        for name, _, _ in self.rows():
            self.check(name)

    def _check(self, name):
        agents = self.data.get('agents') or {}
        if name in ('judge', 'analyst'):
            ref = self.data.get(name, config.DEFAULTS['judge'] if name == 'judge' else None)
            if name == 'analyst' and not ref:
                judge = self.data.get('judge', config.DEFAULTS['judge'])
                ref = str(judge).split(',')[-1].strip() if judge else None
            if not ref or ref == 'none':
                return True, 'no AI'
            try:
                agent = make_judge(ref, agents)
            except ValueError as e:
                return False, str(e)
            why = getattr(agent, 'missing', lambda: None)()
            return (False, why) if why else (True, 'can run here')
        if name.startswith('key:'):
            why = self.agent_named(name[4:]).missing()
            return (False, why) if why else (True, 'found')
        if name == 'tracker_key':
            path = self.data.get('tracker_key')
            key = tracker_key(os.path.expanduser(path) if path else None, self.environ)
            if not key:
                return True, 'none: the review drafts issues for you to file'
            try:
                return True, f'the tracker takes it: it is {tracker_user(key)}\'s'
            except (urllib.error.URLError, OSError, KeyError, ValueError) as e:
                return False, f'the tracker does not take it: {e}'
        if name == 'archive':
            archive = self.data.get('archive') or ARCHIVE
            if archive == 'https':
                return True, 'downloaded from qa-proxy'
            host, _ = parse_archive(archive)
            try:
                p = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
                                    host, 'true'], capture_output=True, timeout=30)
            except (OSError, subprocess.TimeoutExpired) as e:
                return False, f'cannot reach {host}: {e}'
            if p.returncode:
                said = p.stderr.decode('utf-8', 'replace').strip().splitlines()[-1:]
                return False, (f'cannot reach {host} ({said[0] if said else p.returncode}): '
                               'connect to the sepia VPN, or choose https')
            return True, f'{host} answers'
        if name == 'db':
            library = self.data.get('db')
            if not library:
                return True, 'the records that come with qa_triage'
            if share.is_url(library):
                p = subprocess.run(['git', 'ls-remote', '-q', str(library), 'HEAD'],
                                   capture_output=True, text=True, timeout=60)
                return ((True, 'git can read it') if p.returncode == 0 else
                        (False, f'git cannot read it: {p.stderr.strip()[-200:]}'))
            found = os.path.isdir(os.path.join(os.path.expanduser(library), 'problems'))
            return (True, 'a library') if found else (False, 'it has no problems/ directory')
        if name == 'git':
            git = self.data.get('git')
            if git == 'none':
                return True, 'no checkouts'
            clone = (config.enclosing_repo(os.path.expanduser(git)) if git else
                     config.ceph_clone(self.cwd))
            if git:
                return (True, f'a clone: {clone}') if clone else (False, 'not a git clone')
            return True, (f'here: {clone}' if clone else
                          f'not in one here: {config.enclosing_repo(config.ROOT) or "none"}')
        return True, ''


class SetupScreen(Screen):
    """The setup page, on the review's screen's parts."""

    def __init__(self, stdscr, setup):
        super().__init__(stdscr, None)
        self.setup, self.selected = setup, 0

    def draw(self, busy=None, live=None):
        self.stdscr.erase()
        height, width = self.stdscr.getmaxyx()
        setup = self.setup
        self.put(0, 0, f' qa_triage setup  {setup.path} '.ljust(width),
                 self.colour('head') | curses.A_BOLD)
        self.put(1, 1, 'Each setting, what it is now, and what checking it found.')
        rows = setup.rows()
        self.selected = max(0, min(self.selected, len(rows) - 1))
        for i, (name, title, shown) in enumerate(rows):
            ok, found = setup.checks.get(name, (None, ''))
            line = f' {title:<17} {shown[:38]:<38} {found}'
            if i == self.selected:
                self.put(3 + i, 0, f'>{line}'.ljust(width), curses.A_REVERSE)
            else:
                self.put(3 + i, 0, f' {line}', self.colour(
                    'sure' if ok else 'unsure' if ok is False else 'section'))
        y = 4 + len(rows)
        self.put(y, 0, '─' * width, self.colour('section'))
        name = rows[self.selected][0]
        ok, found = setup.checks.get(name, (None, ''))
        lines = [setup.about(name)] + (['', f'Checked: {found}'] if found else [])
        for i, line in enumerate(wrap(lines, width - 2)[:max(0, height - y - 3)]):
            self.put(y + 1 + i, 1, line)
        foot = busy or self.flash or ('↑↓ choose  enter change  c check them all  s save  '
                                      'q leave' + ('   (not saved)' if setup.changed else ''))
        self.put(height - 1, 0, f' {foot} '.ljust(width), self.colour('foot'))
        self.stdscr.refresh()

    def change(self, name, title):
        setup = self.setup
        choices = setup.choices(name)
        if choices is None:
            value = self.ask(f'{title}, now {setup.shown(name)} (empty keeps it, "default" '
                             'for the default):')
            if not value:
                return
            setup.set(name, '' if value.strip() == 'default' else value)
            return
        values = [value for value, _ in choices]
        now = setup.data.get(name, '') if not name.startswith('key:') else ''
        picked = self.choose(title, [what for _, what in choices],
                             values.index(now) if now in values else 0)
        if picked is None:
            return
        value = values[picked]
        if value == OTHER:
            value = self.ask(f'{title}:')
            if not value:
                return
        elif value == KEY[0]:
            key = self.ask(f'{title}: paste it (it is shown as dots):', secret=True)
            if not key:
                return
            value = setup.keep_key(name, key)
        elif value == KEY_FILE[0]:
            value = self.ask(f'{title}: the file that has it:')
            if not value:
                return
            if not os.path.exists(os.path.expanduser(value)):
                raise ValueError(f'there is no file {value}')
        setup.set(name, value)
        self.flash = f'{title}: {setup.shown(name)}. c checks it, s saves.'

    def run(self):
        """Until the person leaves: True if they saved."""
        saved = False
        self.flash = 'Checking what can be checked here...'
        self.draw()
        for name in ('judge', 'analyst', 'git'):
            self.setup.check(name)
        self.flash = None
        while True:
            self.draw()
            key = self.stdscr.getch()
            self.flash = None
            rows = self.setup.rows()
            if key in (curses.KEY_DOWN, curses.KEY_UP):
                self.selected += 1 if key == curses.KEY_DOWN else -1
            elif key == curses.KEY_MOUSE:
                what, y = self.mouse()
                if what in ('click', 'double') and 3 <= y < 3 + len(rows):
                    self.selected = y - 3
            elif key in (10, 13, curses.KEY_ENTER):
                name, title, _ = rows[self.selected]
                try:
                    self.change(name, title)
                except ValueError as e:
                    self.flash = f'Not changed: {e}'
            elif key == ord('c'):
                self.draw(busy='Checking: the tracker and the archive host can take a few '
                               'seconds...')
                self.setup.check_all()
            elif key == ord('s'):
                self.setup.save()
                saved = True
                self.flash = f'Saved to {self.setup.path}.'
            elif key in (ord('q'), 27):
                if not self.setup.changed or self.confirm('Leave without saving the changes?'):
                    return saved


def run(environ=os.environ):
    """Show the setup page until the person leaves: True if they saved."""
    os.environ.setdefault('ESCDELAY', '25')
    return curses.wrapper(lambda stdscr: SetupScreen(stdscr, Setup(environ)).run())
