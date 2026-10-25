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
import subprocess
import sys

PROMPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'prompts')


class JudgeError(Exception):
    pass


# The key that every answer of a kind has.
KEYS = {'verdict': 'verdict', 'doubt': 'assessment'}


def schema(kind='verdict'):
    with open(os.path.join(PROMPTS, f'{kind}.schema.json')) as f:
        return f.read()


def _find_verdict(obj, key='verdict'):
    """The last object with key in obj, looking inside wrappers and strings."""
    if isinstance(obj, dict):
        if key in obj:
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


class CommandJudge:
    """Any command that reads the prompt on stdin, runs in the evidence
    directory and prints the verdict JSON somewhere in its output."""

    name = 'cmd'
    timeout = 1800
    # Whether a later turn can continue the session of an earlier one; if not,
    # learn.py repeats the conversation so far in each prompt.
    resumes = False
    cumulative_cost = False

    def __init__(self, command=None, files=False, timeout=None):
        self.argv = shlex.split(command) if isinstance(command, str) else command
        self.files = files
        self.timeout = timeout or self.timeout

    def command(self, workdir, kind='verdict', session=None):
        return self.argv

    def cost(self, output):
        """The cost the agent reports in its output, in its own unit."""
        return None

    def session(self, output):
        """The id that continues this conversation, from the agent's output."""
        return None

    def __call__(self, workdir, prompts):
        return self.ask(workdir, prompts['files' if self.files else 'inline'])

    def ask(self, workdir, prompt, kind='verdict', session=None, tag=None):
        """Run the agent on prompt in workdir; return its answer, an object with
        the key KEYS[kind]."""
        # The agent runs in workdir, so a relative path would be read from there.
        workdir = os.path.abspath(workdir)
        try:
            p = subprocess.run(self.command(workdir, kind, session), input=prompt,
                               cwd=workdir, capture_output=True, text=True,
                               timeout=self.timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise JudgeError(f'{self.name}: {e}') from e
        out = os.path.join(workdir, tag or 'judge-' + self.name.replace(':', '-'))
        with open(out + '.out', 'w') as f:
            f.write(p.stdout)
        with open(out + '.err', 'w') as f:
            f.write(p.stderr)
        answer = extract_verdict(p.stdout, KEYS[kind])
        if answer is None:
            said = p.stderr.strip().splitlines()[-1:] or p.stdout.strip().splitlines()[-1:]
            raise JudgeError(f'{self.name} gave no answer (exit {p.returncode}): '
                             f'{said[0] if said else "no output"}; see {out}.out and .err')
        answer['judge'] = self.name
        for field, get in (('cost', self.cost), ('session', self.session)):
            try:
                answer[field] = get(json.loads(p.stdout))
            except (ValueError, AttributeError, KeyError, TypeError):
                pass
        return answer


class ClaudeJudge(CommandJudge):
    """Claude Code in print mode: no tools, or only file reading with +files."""

    resumes = True

    def __init__(self, model=None, files=False, budget_usd=2.0, timeout=None):
        self.model = model
        self.files = files
        self.budget_usd = budget_usd
        self.timeout = timeout or self.timeout
        self.name = 'claude' + (f':{model}' if model else '') + ('+files' if files else '')

    def command(self, workdir, kind='verdict', session=None):
        argv = ['claude', '-p', '--output-format', 'json', '--json-schema', schema(kind),
                '--max-budget-usd', str(self.budget_usd)]
        if self.files:
            argv += ['--tools', 'Read,Grep,Glob', '--allowedTools', 'Read', 'Grep', 'Glob']
        else:
            argv += ['--tools', '']
        if self.model:
            argv += ['--model', self.model]
        return argv + (['--resume', session] if session else [])

    def cost(self, output):
        return output['total_cost_usd']

    def session(self, output):
        return output['session_id']


class GooseAgent(CommandJudge):
    """goose in headless mode, with any provider and model it supports. It gets
    none of its own extensions, so no tools that run commands or write: with
    +files, only qa_triage's read-only evidence tools, as an MCP server."""

    def __init__(self, goose_provider=None, model=None, files=False, timeout=None):
        self.provider, self.model, self.files = goose_provider, model, files
        self.timeout = timeout or self.timeout
        self.name = 'goose' + (f':{goose_provider}' if goose_provider else '') + \
            (f'/{model}' if model else '') + ('+files' if files else '')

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
