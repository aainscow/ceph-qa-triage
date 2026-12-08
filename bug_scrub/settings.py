"""A scrub tool's settings: what each is for, its default, and the person's own, kept in
a YAML file (~/.config/<tool>/config.yaml), with the page and the dialogs that change
them, as qa_triage setup changes qa_triage's.

A value is the setting's default, unless the config file gives one, unless the
environment does, unless the command line does: each overrides those before it. The
config file names files that hold keys; it never holds a key itself. Nothing here asks
an AI agent: the checks ask whether one could run here, not what it says.
"""

import os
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
    file that must be there, as one that holds a key) or 'text'; section is the
    heading it is under on the page."""
    name: str
    title: str
    about: str
    default: object = None
    env: str = ''
    kind: str = 'text'
    section: str = ''


AGENTS = 'AI agents: each is asked only when you press its key, and it costs'


def agent_settings(default, prefix, section=AGENTS):
    """The settings of a scrub tool's AI agents, each default by default, and each
    overridden by $<prefix>_<NAME>; and of the file that holds Bob's key."""
    return (
        Setting('judge', 'Judge', 'The AI agent j and J in the review ask what an issue the '
                'tree could not decide needs. It reads the issue\'s snapshot. none: no AI.',
                default, f'{prefix}_JUDGE', 'agent', section),
        Setting('analyst', 'Analyst', 'The AI agent l in the review, and teach, ask to teach '
                'the tree from an issue where you said it needs something else. Its change '
                'waits for your approval (A in the review).', default, f'{prefix}_ANALYST',
                'agent', section),
        Setting('summariser', 'Summariser', 'The AI agent i and I in the review ask for a '
                'brief summary of an issue, as summarise does.', default,
                f'{prefix}_SUMMARISER', 'agent', section),
        Setting('bob_key_file', 'Bob key file', 'A file that holds your Bob Shell API key '
                'alone, for an agent that is Bob, when $BOB_API_KEY is not set. Only the '
                'file\'s name is kept in the config file.', None, '', 'file', section),
    )


def config_file(tool, environ=os.environ):
    """Where tool keeps the person's settings: $<TOOL>_CONFIG, or config.yaml in
    $XDG_CONFIG_HOME/tool (by default ~/.config/tool)."""
    given = environ.get(f'{tool.upper()}_CONFIG')
    if given:
        return os.path.expanduser(given)
    home = environ.get('XDG_CONFIG_HOME') or os.path.join(os.path.expanduser('~'), '.config')
    return os.path.join(home, tool, 'config.yaml')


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
        if s.kind == 'file' and not os.path.isfile(os.path.expanduser(str(value))):
            return f'{value} is not a file'
        return None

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
            out.append(f'  {name:<{width}}  {"(none)" if value is None else value}  ({where})')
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
        return out


# What changes an agent setting: another kind, its default, or none.
ANOTHER, DEFAULT = object(), object()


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


def change(ui, settings, name):
    """Ask the person for the setting's new value through ui, and keep it in the config
    file: True if it changed."""
    s = settings.settings[name]
    value, _ = settings.where(name)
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
    out = f'{s.title}: {"(none)" if value is None else value}'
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
                           f'{"(none)" if value is None else value}  ({where})')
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
            out.append(Row(name, f'  {s.title:<{width}}  {"(none)" if value is None else value}'
                                 f'  ({where})'))
        return out

    def detail(self, key):
        if key is None or key not in self.settings.settings:
            return []
        s = self.settings.settings[key]
        value, where = self.settings.where(key)
        out = [s.about, '', f'Now: {"(none)" if value is None else value}, from {where}.',
               f'Its default: {s.default or "none"}.']
        if s.env:
            out.append(f'${s.env} overrides the config file, while it is set.')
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


def command(args, settings, extra=None, out=None, show=None):
    """setup: change the settings --set and --unset say, and print them; or, at a
    terminal with neither, nor --show, open their page (show(page) shows it)."""
    out = out or sys.stdout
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
