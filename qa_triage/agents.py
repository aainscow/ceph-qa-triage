"""Judges: AI agents that look at the failures the log checks could not place.

A judge works in a directory holding the evidence for one job (see pack.py)
and returns the verdict JSON described in prompts/verdict.schema.json. The same
agents analyse doubted results (see learn.py), answering with
prompts/doubt.schema.json and continuing one session over several turns.

By default a judge answers in a single turn from a prompt that includes the
compacted evidence, without any tools. A judge spec ending in "+files" instead
lets the agent read the evidence directory, including teuthology.log, which
costs more and suits a second, stronger judge in a cascade.

The agents here are commands: Claude Code, goose, or any command.
chat.py has the ones qa_triage talks to over HTTP: Ollama and OpenAI-compatible
servers.
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading

PROMPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'prompts')


class JudgeError(Exception):
    """An agent gave no answer. If it can be resumed, session continues it, and
    cost is what it has cost so far, in its own unit. refused if it would not, as
    its safety filter can: asking it again in the same session will not help."""

    def __init__(self, message, session=None, cost=None, refused=False):
        super().__init__(message)
        self.session, self.cost, self.refused = session, cost, refused


# The key that every answer of a kind has.
KEYS = {'verdict': 'verdict', 'doubt': 'assessment'}


def schema(kind='verdict'):
    with open(os.path.join(PROMPTS, f'{kind}.schema.json')) as f:
        return f.read()


def _find_verdict(obj, key='verdict'):
    """The last object with key in obj, looking inside wrappers and strings. The
    key's value is a word, as an answer's is: not a schema of one, which an agent
    that prints its prompt prints too."""
    if isinstance(obj, dict):
        if isinstance(obj.get(key), str):
            return obj
        obj = list(obj.values())
    if isinstance(obj, list):
        found = None
        for item in obj:
            found = _find_verdict(item, key) or found
        return found
    if isinstance(obj, str) and '{' in obj:
        return extract_verdict(obj, key)
    return None


def _fix_escapes(text):
    """text with backslashes that JSON does not allow, such as the \\S or \\' an
    agent writes in a regex, escaped."""
    return re.sub(r'\\(.)', lambda m: m.group(0) if m.group(1) in '"\\/bfnrtu'
                  else '\\\\' + m.group(1), text)


def extract_verdict(text, key='verdict'):
    """The last JSON object with key in text, or None."""
    found = _extract(text, key)
    return found if found is not None else _extract(_fix_escapes(text), key)


def _extract(text, key):
    decoder = json.JSONDecoder()
    found = None
    i = text.find('{')
    while i != -1:
        try:
            obj, end = decoder.raw_decode(text, i)
        except ValueError:
            i = text.find('{', i + 1)
            continue
        found = _find_verdict(obj, key) or found
        i = text.find('{', end)
    return found


def report_of(stdout):
    """What an agent reports of itself, such as its session and cost: its output,
    if that is one JSON object, or else the last line that is one; or None."""
    for text in [stdout] + stdout.strip().splitlines()[::-1]:
        try:
            found = json.loads(text)
        except ValueError:
            continue
        if isinstance(found, dict):
            return found
    return None


class CommandJudge:
    """Any command that reads the prompt on stdin, runs in the evidence
    directory and prints the verdict JSON somewhere in its output."""

    name = 'cmd'
    # What the costs it reports are in, for the report.
    unit = 'of its own unit'
    timeout = 1800
    # Whether a later turn can continue the session of an earlier one; if not,
    # learn.py repeats the conversation so far in each prompt.
    resumes = False
    cumulative_cost = False
    # Whether it prints its work as it goes, a line at a time (see describe); and
    # what to give a line a person can follow, for each step, if anything.
    streams = False
    progress = None
    # The agent's own program, for people to talk with it in, if it has one; and the
    # models it offers by name, for a menu.
    program = None
    models = ()

    def __init__(self, command=None, files=False, timeout=None):
        self.argv = shlex.split(command) if isinstance(command, str) else command
        self.files = files
        self.timeout = timeout or self.timeout

    def command(self, workdir, kind='verdict', session=None):
        return self.argv

    def interactive(self, workdir, session):
        """The command that opens the agent's own program on session, in workdir, for
        a person to talk with it there; None if it has none."""
        return None

    # The environment variable it takes its API key from, if it needs one; and a
    # file to read the key from when that is not set.
    key_env = None
    key_file = None

    def env(self):
        """The environment to run it in: this one, with its key from key_file if the
        environment does not have it; None for this one as it is."""
        if not (self.key_env and self.key_file) or os.environ.get(self.key_env):
            return None
        try:
            with open(os.path.expanduser(self.key_file)) as f:
                return dict(os.environ, **{self.key_env: f.read().strip()})
        except OSError:
            return None

    # The program that runs it.
    def executable(self):
        return self.argv[0] if self.argv else None

    def missing(self):
        """Why the agent cannot run here, or None."""
        name = self.executable()
        if name and not shutil.which(name):
            return f'{self.name}: there is no {name} command here'
        return None

    def cost(self, output):
        """The cost the agent reports in its output, in its own unit."""
        return None

    def refusal(self, stdout, stderr, report):
        """What the agent said if it refused to answer, as its safety filter can;
        None if it did not."""
        return None

    def _check_refusal(self, stdout, stderr, report, found):
        why = self.refusal(stdout, stderr, report or {})
        if why:
            raise JudgeError(f'{self.name} refused to answer: {why}. Safety filters flag '
                             'safe requests now and then: ask again, or choose another agent '
                             'or model', found.get('session'), found.get('cost'), refused=True)

    def session(self, output):
        """The id that continues this conversation, from the agent's output."""
        return None

    def describe(self, line):
        """Lines a person can follow for a line of the agent's output, as it works:
        what it thinks, and what it looks at."""
        return []

    def answer_text(self, stdout):
        """The text of the agent's output that holds its answer."""
        return stdout

    def reply_text(self, stdout):
        """What the agent said, in a turn of a conversation."""
        return self.answer_text(stdout)

    def chat(self, workdir, prompt, session=None, tag=None):
        """A turn of a conversation: the reply as text, which is not checked for an
        answer; {'text', 'session', 'cost'}."""
        workdir = os.path.abspath(workdir)
        try:
            stdout, stderr, status = self._run(self.command(workdir, 'chat', session), prompt,
                                               workdir)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise JudgeError(f'{self.name}: {e}') from e
        out = os.path.join(workdir, tag or 'chat')
        with open(out + '.out', 'w') as f:
            f.write(stdout)
        with open(out + '.err', 'w') as f:
            f.write(stderr)
        found, report = {'text': self.reply_text(stdout).strip()}, report_of(stdout)
        for field, get in (('cost', self.cost), ('session', self.session)):
            try:
                found[field] = get(report)
            except (ValueError, AttributeError, KeyError, TypeError):
                found[field] = None
        self._check_refusal(stdout, stderr, report, found)
        if not found['text']:
            said = stderr.strip().splitlines()[-1:] or stdout.strip().splitlines()[-1:]
            raise JudgeError(f'{self.name} said nothing (exit {status}): '
                             f'{said[0] if said else "no output"}; see {out}.out and .err',
                             found['session'], found['cost'])
        return found

    def __call__(self, workdir, prompts):
        return self.ask(workdir, prompts['files' if self.files else 'inline'])

    def _run(self, argv, prompt, workdir):
        """(stdout, stderr, exit status) of the agent; a line at a time, to
        progress, if it streams."""
        if not self.streams:
            p = subprocess.run(argv, input=prompt, cwd=workdir, capture_output=True,
                               text=True, timeout=self.timeout, env=self.env())
            return p.stdout, p.stderr, p.returncode
        p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, cwd=workdir, text=True, env=self.env())
        stopped, errors = [], []
        timer = threading.Timer(self.timeout, lambda: (stopped.append(1), p.kill()))
        reader = threading.Thread(target=lambda: errors.append(p.stderr.read()), daemon=True)
        timer.start()
        reader.start()
        try:
            p.stdin.write(prompt)
            p.stdin.close()
            lines = []
            for line in p.stdout:
                lines.append(line)
                for said in self.describe(line) if self.progress else []:
                    self.progress(said)
            p.wait()
            reader.join()
        finally:
            timer.cancel()
            p.stdout.close()
            p.stderr.close()
        if stopped:
            raise subprocess.TimeoutExpired(argv, self.timeout)
        return ''.join(lines), ''.join(errors), p.returncode

    def ask(self, workdir, prompt, kind='verdict', session=None, tag=None):
        """Run the agent on prompt in workdir; return its answer, an object with
        the key KEYS[kind]."""
        # The agent runs in workdir, so a relative path would be read from there.
        workdir = os.path.abspath(workdir)
        try:
            stdout, stderr, status = self._run(self.command(workdir, kind, session), prompt,
                                               workdir)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise JudgeError(f'{self.name}: {e}') from e
        out = os.path.join(workdir, tag or 'judge-' + self.name.replace(':', '-'))
        with open(out + '.out', 'w') as f:
            f.write(stdout)
        with open(out + '.err', 'w') as f:
            f.write(stderr)
        answer = extract_verdict(self.answer_text(stdout), KEYS[kind])
        found, report = {}, report_of(stdout)
        for field, get in (('cost', self.cost), ('session', self.session)):
            try:
                found[field] = get(report)
            except (ValueError, AttributeError, KeyError, TypeError):
                pass
        self._check_refusal(stdout, stderr, report, found)
        if answer is None:
            said = stderr.strip().splitlines()[-1:] or stdout.strip().splitlines()[-1:]
            raise JudgeError(f'{self.name} gave no answer (exit {status}): '
                             f'{said[0] if said else "no output"}; see {out}.out and .err',
                             found.get('session'), found.get('cost'))
        answer['judge'] = self.name
        answer.update(found)
        return answer


class ClaudeJudge(CommandJudge):
    """Claude Code in print mode: no tools, or only file reading with +files."""

    resumes = True
    unit = 'dollars'

    def __init__(self, model=None, files=False, budget_usd=2.0, timeout=None):
        self.model = model
        self.files = files
        self.budget_usd = budget_usd
        self.timeout = timeout or self.timeout
        self.name = 'claude' + (f':{model}' if model else '') + ('+files' if files else '')

    def command(self, workdir, kind='verdict', session=None):
        argv = ['claude', '-p', '--output-format', 'json', '--max-budget-usd',
                str(self.budget_usd)]
        if kind != 'chat':
            argv += ['--json-schema', schema(kind)]
        if self.files:
            argv += ['--tools', 'Read,Grep,Glob', '--allowedTools', 'Read', 'Grep', 'Glob']
        else:
            argv += ['--tools', '']
        if self.model:
            argv += ['--model', self.model]
        return argv + (['--resume', session] if session else [])

    program = 'Claude Code'
    models = ('opus', 'sonnet', 'haiku')

    def executable(self):
        return 'claude'

    def interactive(self, workdir, session):
        # It asks the person before it uses a tool, as it always does.
        return ['claude', '--resume', session] + (['--model', self.model] if self.model else [])

    def cost(self, output):
        return output['total_cost_usd']

    def session(self, output):
        return output['session_id']

    def reply_text(self, stdout):
        return str((report_of(stdout) or {}).get('result', ''))

    def refusal(self, stdout, stderr, report):
        if report.get('stop_reason') == 'refusal':
            return str(report.get('result', '')).split('\n')[0] or 'it refused'
        return None


class GooseAgent(CommandJudge):
    """goose in headless mode, with any provider and model it supports. It gets
    none of its own extensions, so no tools that run commands or write: with
    +files, only qa_triage's read-only evidence tools, as an MCP server."""

    def __init__(self, goose_provider=None, model=None, files=False, timeout=None):
        self.provider, self.model, self.files = goose_provider, model, files
        self.timeout = timeout or self.timeout
        self.name = 'goose' + (f':{goose_provider}' if goose_provider else '') + \
            (f'/{model}' if model else '') + ('+files' if files else '')

    def executable(self):
        return 'goose'

    def command(self, workdir, kind='verdict', session=None):
        argv = ['goose', 'run', '--no-session', '--no-profile', '--quiet',
                '--instructions', '-']
        if self.provider:
            argv += ['--provider', self.provider]
        if self.model:
            argv += ['--model', self.model]
        if self.files:
            package = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            argv += ['--with-extension', f'PYTHONPATH={package} {sys.executable} -m '
                                         f'qa_triage mcp {workdir}']
        return argv


class CascadeJudge:
    """Ask the judges in turn, cheapest first, until one of them is sure."""

    def __init__(self, judges):
        self.judges = judges
        self.name = ','.join(j.name for j in judges)
        self.units = units(*judges)

    def missing(self):
        return next((why for why in (getattr(j, 'missing', lambda: None)()
                                     for j in self.judges) if why), None)

    def __call__(self, workdir, prompts):
        verdict, errors, costs = None, [], []
        for judge in self.judges:
            try:
                verdict = judge(workdir, prompts)
            except JudgeError as e:
                errors.append(str(e))
                continue
            costs.append((judge.name, verdict.get('cost')))
            if verdict.get('verdict') != 'unsure':
                break
        if verdict is None:
            raise JudgeError('; '.join(errors))
        verdict['costs'] = costs
        return verdict


# The settings each provider takes in a config file's agents.
PROVIDERS = {
    'claude': ('model', 'files', 'budget_usd', 'timeout'),
    'goose': ('goose_provider', 'model', 'files', 'timeout'),
    'ollama': ('model', 'url', 'context', 'options', 'think', 'files', 'max_turns',
               'timeout'),
    'openai': ('model', 'url', 'api_key_env', 'json_schema', 'price', 'files', 'max_turns',
               'timeout'),
    'cmd': ('command', 'files', 'timeout'),
}
SPECS = ('claude[:<model>], goose[:<provider>/<model>], ollama:<model>, '
         'openai:<model>[@<base url>], each optionally ending in +files, or '
         '"cmd:<command>"')


def parse_spec(spec):
    """An agent's settings from a spec such as claude:haiku or ollama:gemma4+files."""
    if spec.startswith('cmd:'):
        return {'provider': 'cmd', 'command': spec[4:]}
    base, files = (spec[:-6], True) if spec.endswith('+files') else (spec, False)
    provider, _, rest = base.partition(':')
    settings = {'provider': provider, 'files': files}
    if provider == 'claude':
        return dict(settings, model=rest or None)
    if provider == 'goose':
        goose_provider, _, model = rest.partition('/')
        return dict(settings, goose_provider=goose_provider or None, model=model or None)
    if provider == 'ollama' and rest:
        return dict(settings, model=rest)
    if provider == 'openai' and rest:
        model, _, url = rest.partition('@')
        return dict(settings, model=model, url=url or None)
    raise ValueError(f'unknown agent "{spec}": name one from the config file, or give '
                     f'one of {SPECS}')


def build(settings, name=None):
    """An agent from its settings: a config file's entry, or parse_spec's."""
    settings = {k: v for k, v in settings.items() if v is not None}
    provider = settings.pop('provider', None)
    what = f'agent {name}' if name else 'an agent'
    if provider not in PROVIDERS:
        raise ValueError(f'{what}: its provider must be one of {", ".join(PROVIDERS)}, '
                         f'not {provider}')
    unknown = set(settings) - set(PROVIDERS[provider])
    if unknown:
        raise ValueError(f'{what}: {provider} does not take {", ".join(sorted(unknown))}')
    from . import chat
    if provider in ('ollama', 'openai'):
        if not settings.get('model'):
            raise ValueError(f'{what}: {provider} needs a model')
        kind = chat.OllamaAgent if provider == 'ollama' else chat.OpenAIAgent
        return kind(name=name, **settings)
    kind = {'claude': ClaudeJudge, 'goose': GooseAgent,
            'cmd': CommandJudge}[provider]
    agent = kind(**settings)
    if name:
        agent.name = name
    return agent


def installed():
    """[(agent, what it is)]: each kind of agent whose program is installed here
    and that needs no settings, with its own default model and with each model it
    offers by name; to choose from, in no order but the alphabet's."""
    found = []
    for provider in PROVIDERS:
        if provider in ('ollama', 'openai', 'cmd'):
            continue
        agent = build({'provider': provider})
        if shutil.which(agent.executable()):
            what = agent.program or provider
            found += [(provider, what)] + [(f'{provider}:{model}', f'{what} with {model}')
                                           for model in agent.models]
    return sorted(found, key=lambda found: found[1].lower())


def make_agent(ref, agents=None, files=None):
    """The agent named ref in agents (a config file's), or given by the spec ref.
    files True makes it read the evidence files itself."""
    agents = agents or {}
    if ref in agents:
        settings, name = dict(agents[ref]), ref
    else:
        settings, name = parse_spec(ref), None
    if files is not None and bool(settings.get('files')) != files:
        settings['files'] = files
        name = name and name + ('+files' if files else '')
    return build(settings, name)


def units(*agents):
    """{agent name: the unit its costs are in} for agents and cascades; None
    agents are left out."""
    found = {}
    for agent in agents:
        if agent:
            found.update(getattr(agent, 'units', None) or
                         {agent.name: getattr(agent, 'unit', 'of its own unit')})
    return found


def make_judge(spec, agents=None):
    """None for none; otherwise the agents to try in turn (a cascade), as a list
    or separated by commas, each one named in agents or given by a spec. A cmd:
    spec is taken whole."""
    if not spec or spec == 'none':
        return None
    if not isinstance(spec, list):
        spec = [spec] if spec.startswith('cmd:') or spec in (agents or {}) else \
            spec.split(',')
    judges = [make_agent(ref.strip(), agents) for ref in spec]
    return judges[0] if len(judges) == 1 else CascadeJudge(judges)
