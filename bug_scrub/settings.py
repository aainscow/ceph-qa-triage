"""A scrub tool's settings: what each is for, its default, and the person's own, kept in
a YAML file (~/.config/<tool>/config.yaml), with the page and the dialogs that change
them, as qa_triage setup changes qa_triage's.

A value is the setting's default, unless the config file gives one, unless the
environment does, unless the command line does: each overrides those before it. The
config file names files that hold keys; it never holds a key itself. A key the person
pastes, on the page or with setup --key, is kept in a file next to the config file that
only they can read, and the config file names that file, as qa_triage setup keeps one.
No key is shown, printed or said: only whether there is one. Nothing here asks an AI
agent: the checks ask whether one could run here, not what it says.
"""

import getpass
import os
import re
import sys
from dataclasses import dataclass

import yaml

import triage_core.screen
from triage_core import agents
from triage_core.screen import Row

# An agent setting's value for no AI at all.
NONE = 'none'


@dataclass
class Setting:
    """name is its name in the config file; title and about say what it is for, to
    people; env, if any, is the environment variable that overrides the config file;
    kind is 'agent' (an AI agent, as triage_core.agents names them, or none), 'file' (a
    file that must be there), 'key' (a file that holds a key, which the person can paste
    instead), 'dir' (a directory that must be there, a git URL, or none) or 'text';
    section is the heading it is under on the page. key_env, for a key, is the
    environment variable that holds the key itself, used instead of the file while it
    is set."""
    name: str
    title: str
    about: str
    default: object = None
    env: str = ''
    kind: str = 'text'
    section: str = ''
    key_env: str = ''


AGENTS = 'AI agents: each is asked only when you press its key, and it costs'
KEYS = 'Keys: e pastes one, kept in a file only you can read'


def agent_settings(default, prefix, section=AGENTS):
    """The settings of a scrub tool's AI agents, each default by default (or, if default is
    a mapping {judge, analyst, summariser}, by its own), and each overridden by
    $<prefix>_<NAME>; and of Bob's key, under KEYS, last."""
    if not isinstance(default, dict):
        default = dict.fromkeys(('judge', 'analyst', 'summariser'), default)
    return (
        Setting('judge', 'Judge', 'The AI agent j and J in the review ask what an issue the '
                'tree could not decide needs. It reads the issue\'s snapshot. none: no AI.',
                default['judge'], f'{prefix}_JUDGE', 'agent', section),
        Setting('analyst', 'Analyst', 'The AI agent l in the review, and teach, ask to teach '
                'the tree from an issue where you said it needs something else. Its change '
                'waits for your approval (A in the review).', default['analyst'],
                f'{prefix}_ANALYST', 'agent', section),
        Setting('summariser', 'Summariser', 'The AI agent i and I in the review ask for a '
                'brief summary of an issue, as summarise does.', default['summariser'],
                f'{prefix}_SUMMARISER', 'agent', section),
        Setting('bob_key_file', 'Bob key', 'Your Bob Shell API key, for an agent that is '
                'Bob (Bob runs headless here, so it needs one even when you are signed in). '
                'e pastes it, or names a file that holds it alone. $BOB_API_KEY is used '
                'instead while it is set.', None, '', 'key', KEYS, 'BOB_API_KEY'),
    )


def shared_setting(tool, prefix, section, default, where=''):
    """The setting of where a scrub is shared (see bug_scrub.shared), default by default,
    overridden by $<prefix>_SHARED; where says where it may be, if a site's tool says."""
    return Setting('shared', 'Shared scrubs', 'Where a scrub is shared: a git repository\'s '
                   f'URL#branch{where}, which {tool} clones into its cache by itself (by '
                   'default what the DB says), or a clone you keep. At the '
                   f'start of a scrub, one person\'s {tool} extract --push reads a list from '
                   'the tracker and commits it there; everyone\'s review pulls it and opens '
                   'that, reading nothing from the tracker, and its shards (K) are equal. '
                   'Until there is one, the review reads the tracker. none: each person reads '
                   'the tracker themselves.', default, f'{prefix}_SHARED', 'dir', section)


def config_file(tool, environ=os.environ):
    """Where tool keeps the person's settings: $<TOOL>_CONFIG, or config.yaml in
    $XDG_CONFIG_HOME/tool (by default ~/.config/tool)."""
    given = environ.get(f'{tool.upper()}_CONFIG')
    if given:
        return os.path.expanduser(given)
    home = environ.get('XDG_CONFIG_HOME') or os.path.join(os.path.expanduser('~'), '.config')
    return os.path.join(home, tool, 'config.yaml')


def peek(tool, name, environ=os.environ):
    """The value the person's config file of tool gives name, whatever else it holds, or
    None: for the setting that says which DB the other settings' defaults are of."""
    try:
        with open(config_file(tool, environ)) as f:
            found = yaml.safe_load(f)
    except (OSError, yaml.YAMLError):
        return None
    return found.get(name) if isinstance(found, dict) else None


def shown(path):
    """path, with ~ for the home directory."""
    home = os.path.expanduser('~')
    return '~' + path[len(home):] if path and path.startswith(home + os.sep) else path


def files_spec(spec):
    """spec, of an agent that reads the snapshot's files itself, as the scrub's do."""
    return spec if spec.endswith('+files') or spec.startswith('cmd:') else spec + '+files'


class Settings:
    """The settings of tool, as SETTINGS ([Setting]) say, kept in path (by default
    config_file's). given {name: value} are those the command line gave."""

    def __init__(self, tool, settings, path=None, environ=os.environ, given=None):
        self.tool, self.environ = tool, environ
        self.settings = {s.name: s for s in settings}
        self.path = path or config_file(tool, environ)
        self.given = {k: v for k, v in (given or {}).items() if v is not None}
        self.kept = self.read()

    def read(self):
        try:
            with open(self.path) as f:
                found = yaml.safe_load(f) or {}
        except FileNotFoundError:
            return {}
        except (OSError, yaml.YAMLError) as e:
            raise ValueError(f'{shown(self.path)} cannot be read: {e}') from None
        if not isinstance(found, dict):
            raise ValueError(f'{shown(self.path)} is not a list of settings, name: value')
        unknown = sorted(set(found) - set(self.settings))
        if unknown:
            raise ValueError(f'{shown(self.path)} has settings {self.tool} does not know: '
                             f'{", ".join(map(str, unknown))} (it knows '
                             f'{", ".join(self.settings)})')
        return found

    def where(self, name):
        """(the setting's value, where it comes from: the command line, $ENV, the
        config file, or its default)."""
        s = self.settings[name]
        if name in self.given:
            return self.given[name], 'the command line'
        if s.env and self.environ.get(s.env):
            return self.environ[s.env], f'${s.env}'
        if name in self.kept:
            return self.kept[name], shown(self.path)
        return s.default, 'its default'

    def value(self, name):
        return self.where(name)[0]

    def wrong(self, name, value):
        """Why value cannot be the setting's, or None if it can."""
        s = self.settings[name]
        if value is None:
            return None
        if s.kind == 'agent' and value != NONE:
            try:
                agents.make_agent(str(value))
            except ValueError as e:
                return str(e)
        if s.kind in ('file', 'key') and not os.path.isfile(os.path.expanduser(str(value))):
            return f'{value} is not a file'
        if s.kind == 'dir' and str(value).lower() != NONE and \
                not re.match(r'^(\w+://|[\w.-]+@)', str(value)) and \
                not os.path.isdir(os.path.expanduser(str(value))):
            return f'{value} is not a directory, nor a repository\'s URL'
        return None

    def key_file(self, name):
        """Where a key pasted for the key setting name is kept: next to the config file,
        named after the setting (tracker_key_file: tracker_key)."""
        stem = name[:-len('_file')] if name.endswith('_file') else name
        return os.path.join(os.path.dirname(self.path), stem)

    def keep_key(self, name, key):
        """Keep key, pasted for the key setting name, in key_file(name), which only the
        person can read, and name that file in the config file; its path. Neither the
        key nor any part of it is in what it raises."""
        if self.settings[name].kind != 'key':
            raise ValueError(f'{name} is not a key')
        key = (key or '').strip()
        if not key:
            raise ValueError('no key was given: nothing is kept')
        if len(key.split()) != 1:
            raise ValueError('that is not a key: a key is one word, with no spaces')
        path = self.key_file(name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(path + '.new', os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as f:
            f.write(key + '\n')
        os.chmod(path + '.new', 0o600)
        os.replace(path + '.new', path)
        self.set(name, path)
        return path

    def holds(self, name):
        """Whether the key setting name gives a key, said without the key: (True or
        False, what to say)."""
        s = self.settings[name]
        if s.key_env and self.environ.get(s.key_env, '').strip():
            return True, f'${s.key_env} has one, used instead of the file'
        path = self.value(name)
        if not path:
            return False, 'no key'
        try:
            with open(os.path.expanduser(str(path))) as f:
                return (True, 'a key is in it') if f.read().strip() else (False, 'it is empty')
        except OSError:
            return False, 'there is no such file'

    def shown_value(self, name):
        """The setting's value as the page and setup show it: a key setting's file, and
        whether it gives a key, never the key."""
        value = self.value(name)
        out = '(none)' if value is None else str(value)
        if self.settings[name].kind == 'key':
            out += f'; {self.holds(name)[1]}'
        return out

    def set(self, name, value):
        """Keep value as the setting's in the config file; None goes back to its
        default. ValueError says why it cannot be."""
        if name not in self.settings:
            raise ValueError(f'{self.tool} has no setting {name}: it has '
                             f'{", ".join(self.settings)}')
        value = value.strip() if isinstance(value, str) else value
        value = None if value == '' else value
        why = self.wrong(name, value)
        if why:
            raise ValueError(why)
        if value is None:
            self.kept.pop(name, None)
        else:
            self.kept[name] = value
        self.write()

    def write(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path + '.new', 'w') as f:
            f.write(f'# {self.tool}\'s settings: {self.tool} setup changes them.\n')
            yaml.safe_dump({k: self.kept[k] for k in self.settings if k in self.kept}, f,
                           sort_keys=False, default_flow_style=False)
        os.replace(self.path + '.new', self.path)

    def agent(self, name):
        """The AI agent the setting name says, or None for none. Bob reads its key from
        the bob_key_file setting's file, if there is one and $BOB_API_KEY is not set."""
        spec = self.value(name)
        if not spec or spec == NONE:
            return None
        made = agents.make_agent(str(spec))
        key = self.value('bob_key_file') if 'bob_key_file' in self.settings else None
        if key and getattr(made, 'key_env', None) == 'BOB_API_KEY' and not made.key_file:
            made.key_file = os.path.expanduser(str(key))
        return made

    def lines(self):
        """The settings as text, a line each: its name, value, and where it comes from."""
        width = max(len(n) for n in self.settings)
        out = [f'{self.tool}\'s settings, kept in {shown(self.path)}:']
        for name in self.settings:
            value, where = self.where(name)
            out.append(f'  {name:<{width}}  {self.shown_value(name)}  ({where})')
        return out

    def checks(self):
        """[(setting, what is wrong, or None)] of the agents and files set: whether each
        agent's program, key and version are here (none is asked anything)."""
        out = []
        for name, s in self.settings.items():
            value = self.value(name)
            if s.kind == 'agent':
                try:
                    made = self.agent(name)
                except ValueError as e:
                    out.append((name, str(e)))
                    continue
                why = made.missing() if made and hasattr(made, 'missing') else None
                out.append((name, why if made else 'none: no AI'))
            elif s.kind == 'file' and value:
                out.append((name, self.wrong(name, value)))
            elif s.kind == 'key':
                has, what = self.holds(name)
                out.append((name, None if has else what))
        return out


# What changes an agent setting: another kind, its default, or none; and a key setting:
# a key pasted, or a file that holds one.
ANOTHER, DEFAULT, PASTE, A_FILE = object(), object(), object(), object()


def agent_options(settings, name):
    """[(text, value)] to choose an agent setting's value from: its default, each agent
    installed here, none, or another, typed."""
    s = settings.settings[name]
    now = settings.value(name)
    out = [(f'Its default: {agents.readable(s.default)} ({s.default})', DEFAULT)]
    for spec, what in agents.installed():
        out.append((f'{what} ({files_spec(spec)})', files_spec(spec)))
    out.append(('None: no AI', NONE))
    out.append(('Another: type its name', ANOTHER))
    return [(text + ('  ← now' if value == now and value is not DEFAULT else ''), value)
            for text, value in out]


def key_options(settings, name):
    """[(text, value)] to change a key setting with: paste the key, name a file that
    holds it, or its default."""
    s = settings.settings[name]
    return [(f'Paste the key: kept in {shown(settings.key_file(name))}, which only you can '
             'read', PASTE),
            ('Name a file that holds it alone', A_FILE),
            (f'Its default: {s.default or "none"}', DEFAULT)]


def change_key(ui, settings, name):
    """Ask the person for a key, typed as dots, or a file that holds one, through ui:
    True if the setting changed. The key is never said."""
    s = settings.settings[name]
    options = key_options(settings, name)
    n = ui.choose(s.title, [text for text, _ in options],
                  body=[s.about, '', f'Now: {settings.shown_value(name)}.'])
    if n is None:
        return False
    got = options[n][1]
    try:
        if got is PASTE:
            key = ui.ask(f'{s.title}: paste it (it is shown as dots)', secret=True)
            if key is None or not key.strip():
                return False
            settings.keep_key(name, key)
        elif got is A_FILE:
            path = ui.ask(f'{s.title}: the file that holds it', str(settings.kept.get(name) or ''))
            if path is None:
                return False
            settings.set(name, path)
        else:
            settings.set(name, None)
    except (OSError, ValueError) as e:
        ui.say(f'{s.title} is as it was: {e}')
        return False
    ui.say(said(settings, name))
    return True


def change(ui, settings, name):
    """Ask the person for the setting's new value through ui, and keep it in the config
    file: True if it changed."""
    s = settings.settings[name]
    value, _ = settings.where(name)
    if s.kind == 'key':
        return change_key(ui, settings, name)
    if s.kind == 'agent':
        options = agent_options(settings, name)
        current = next((i for i, (_, v) in enumerate(options) if v == value), 0)
        n = ui.choose(s.title, [text for text, _ in options], chosen=current, body=[s.about])
        if n is None:
            return False
        got = options[n][1]
        if got is ANOTHER:
            got = ui.ask(f'{s.title}: an agent, as {agents.SPECS}', str(value or ''))
            if got is None:
                return False
        got = None if got is DEFAULT else got
    else:
        got = ui.ask(f'{s.title} (empty for its default: {s.default or "none"})',
                     str(settings.kept.get(name) or ''))
        if got is None:
            return False
    try:
        settings.set(name, got)
    except ValueError as e:
        ui.say(f'{s.title} is as it was: {e}')
        return False
    ui.say(said(settings, name))
    return True


def said(settings, name):
    """What the setting is now, and what overrides the config file, if anything does."""
    s = settings.settings[name]
    value, where = settings.where(name)
    out = f'{s.title}: {settings.shown_value(name)}'
    if where in ('the command line',) or where.startswith('$'):
        return (out + f', from {where}, which overrides what {shown(settings.path)} '
                f'says ({settings.kept.get(name, "its default")}).')
    return out + f' ({where}).'


def edit(ui, settings, then=None):
    """S in a review: choose a setting and change it, until escape; then(name) after
    each change."""
    while True:
        names = list(settings.settings)
        options = []
        for name in names:
            value, where = settings.where(name)
            options.append(f'{settings.settings[name].title}: '
                           f'{settings.shown_value(name)}  ({where})')
        n = ui.choose(f'{settings.tool}\'s settings, kept in {shown(settings.path)}', options,
                      body=['Enter changes one; escape goes back to the review.'])
        if n is None:
            return
        if change(ui, settings, names[n]) and then:
            then(names[n])


class Page:
    """A page of the settings, as triage_core.screen shows a model: each setting, a row
    under its section, with what it is for below; e changes one, x sets it back to its
    default, c checks them. extra() gives lines of the tool's own checks (its tracker's
    key), with c."""

    def __init__(self, settings, extra=None):
        self.settings, self.extra, self.checked = settings, extra, None

    def title(self):
        return f'{self.settings.tool} setup'

    def summary(self):
        return (f'Kept in {shown(self.settings.path)}. e changes a setting, x sets it back '
                'to its default, c checks them; q leaves.')

    def rows(self):
        out, section = [], None
        width = max(len(s.title) for s in self.settings.settings.values())
        for name, s in self.settings.settings.items():
            if s.section != section:
                section = s.section
                out.append(Row(None, section, 'section', True))
            value, where = self.settings.where(name)
            out.append(Row(name, f'  {s.title:<{width}}  {self.settings.shown_value(name)}'
                                 f'  ({where})'))
        return out

    def detail(self, key):
        if key is None or key not in self.settings.settings:
            return []
        s = self.settings.settings[key]
        value, where = self.settings.where(key)
        out = [s.about, '', f'Now: {self.settings.shown_value(key)}, from {where}.',
               f'Its default: {s.default or "none"}.']
        if s.env:
            out.append(f'${s.env} overrides the config file, while it is set.')
        if s.kind == 'key':
            out.append(f'A key pasted with e is kept in {shown(self.settings.key_file(key))}, '
                       'which only you can read; the config file names that file, never the '
                       f'key. Without a page: {self.settings.tool} setup --key {key}.')
        if self.checked is not None:
            out += [''] + self.checked
        return out

    def toggle(self, key, open):
        return None

    def keys(self):
        return [('e', 'change', self.change), ('x', 'its default', self.default),
                ('c', 'check', self.check)]

    def status(self):
        return ''

    def change(self, ui, key):
        if key in self.settings.settings:
            change(ui, self.settings, key)

    def default(self, ui, key):
        if key not in self.settings.settings:
            return
        self.settings.set(key, None)
        ui.say(said(self.settings, key))

    def check(self, ui, key):
        """c: whether each agent could run here, and the tool's own checks."""
        def run():
            lines = []
            for name, why in self.settings.checks():
                lines.append(f'{self.settings.settings[name].title}: {why or "ready"}')
            return lines + (self.extra() if self.extra else [])

        def then(lines):
            self.checked = ['Checked:'] + lines
            ui.say('Checked: see below any setting.')
        ui.work('Checking', run, then)


def add_command(sub, tool):
    """The setup command, in the subparsers sub of tool's command line."""
    p = sub.add_parser('setup', help=f'see and change {tool}\'s settings: on a page at a '
                                     'terminal, or with --show, --set and --unset')
    p.add_argument('--show', action='store_true', help='print them, and where each comes from')
    p.add_argument('--set', action='append', default=[], metavar='NAME=VALUE',
                   help='keep a setting\'s value in the config file')
    p.add_argument('--unset', action='append', default=[], metavar='NAME',
                   help='set a setting back to its default')
    p.add_argument('--key', metavar='NAME',
                   help='keep a key for the key setting NAME (as bob_key_file), in a file only '
                        'you can read: typed, and not shown, at a terminal; else the first line '
                        'of stdin. Never give a key on the command line')


def of_args(tool, settings, args, aliases=None, path=None, environ=os.environ):
    """The Settings of tool (kept in path, by default config_file's), with those args
    (parsed) gave; and args\' own values of them, of the settings when not given.
    aliases {option: setting} name options that give a setting under another name, as
    summarise's --agent gives the summariser."""
    given = {}
    for option, name in dict({s.name: s.name for s in settings}, **(aliases or {})).items():
        if getattr(args, option, None) is not None:
            given[name] = getattr(args, option)
    found = Settings(tool, settings, path, environ, given)
    for s in settings:
        if hasattr(args, s.name):
            setattr(args, s.name, found.value(s.name))
    return found


def first(found, extra=None, show=None, need=None, err=None):
    """Before a tool's review, when it is run alone at a terminal: its settings' page
    (show(page) shows it), the first time (its config file is not there yet), or while
    need() says what is missing, such as a key it cannot work without. The config file is
    written then, so that the first time is once. True if the page was shown; ValueError
    if need() still says something is missing."""
    err = err or sys.stderr
    missing = need() if need else None
    if os.path.exists(found.path) and not missing:
        return False
    print(f'{found.tool}: {missing if missing else "the first time here"}: its settings first, '
          'the AI agents and your keys; q goes on.', file=err)
    (show or triage_core.screen.run)(Page(found, extra))
    if not os.path.exists(found.path):
        found.write()
    missing = need() if need else None
    if missing:
        raise ValueError(f'{missing}: paste it with {found.tool} setup')
    return True


def read_key(prompt):
    """A key the person types, not shown, at a terminal; else the first line of stdin."""
    if sys.stdin.isatty():
        return getpass.getpass(f'{prompt} (it is not shown): ')
    return sys.stdin.readline()


def command(args, settings, extra=None, out=None, show=None, read=None):
    """setup: keep the key --key asks for, read with read(prompt) (by default read_key);
    change the settings
    --set and --unset say, and print them; or, at a terminal with none of them, nor
    --show, open their page (show(page) shows it)."""
    out = out or sys.stdout
    name = (getattr(args, 'key', None) or '').strip()
    if name:
        keys = [n for n, s in settings.settings.items() if s.kind == 'key']
        if name not in keys:
            raise ValueError(f'--key {name}: give one of {", ".join(keys)}')
        settings.keep_key(name, (read or read_key)(settings.settings[name].title))
        print(said(settings, name), file=out)
        return 0
    for item in args.set:
        name, eq, value = item.partition('=')
        if not eq:
            raise ValueError(f'--set {item}: give NAME=VALUE')
        settings.set(name.strip(), value)
    for name in args.unset:
        settings.set(name.strip(), None)
    if args.set or args.unset or args.show or not (sys.stdin.isatty() and sys.stdout.isatty()):
        print('\n'.join(settings.lines()), file=out)
        return 0
    (show or triage_core.screen.run)(Page(settings, extra))
    return 0
