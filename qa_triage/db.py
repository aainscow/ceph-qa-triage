"""The problem database: one YAML record per known problem, in problems/."""

import os
import re
from dataclasses import dataclass, field

import yaml

KINDS = ('product', 'test', 'infra')
MATCH_KEYS = ('description', 'reason')


@dataclass
class Check:
    file: str
    pattern: re.Pattern

    def __str__(self):
        return f'{self.file}: /{self.pattern.pattern}/'


@dataclass
class Fix:
    pr: str
    branch: str = 'main'
    # `git describe` of the merge, as in the tracker's "Fixed In" field.
    fixed_in: str = ''


@dataclass
class Problem:
    id: str
    tracker: str
    title: str
    kind: str
    match: dict
    confirm: list
    deep: list = field(default_factory=list)
    exclude: list = field(default_factory=list)
    fixes: list = field(default_factory=list)
    notes: str = ''
    examples: list = field(default_factory=list)
    source: str = ''

    def prefilter(self, job):
        """True if every match key's regex is found in the job's pulpito data."""
        return all(regex.search(getattr(job, key))
                   for key, regex in self.match.items())


def _checks(items, where):
    if not isinstance(items, list):
        raise ValueError(f'{where} must be a list')
    checks = []
    for item in items:
        if set(item) != {'file', 'pattern'}:
            raise ValueError(f'{where}: each check needs exactly "file" and "pattern"')
        checks.append(Check(item['file'], re.compile(item['pattern'])))
    return checks


def parse(data, source=''):
    try:
        for key in ('id', 'tracker', 'title', 'kind', 'match', 'confirm'):
            if not data.get(key):
                raise ValueError(f'missing "{key}"')
        if data['kind'] not in KINDS:
            raise ValueError(f'kind must be one of {", ".join(KINDS)}')
        unknown = set(data['match']) - set(MATCH_KEYS)
        if unknown:
            raise ValueError(f'unknown match keys {sorted(unknown)}')
        return Problem(
            id=str(data['id']),
            tracker=data['tracker'],
            title=data['title'],
            kind=data['kind'],
            match={k: re.compile(v) for k, v in data['match'].items()},
            confirm=_checks(data['confirm'], 'confirm'),
            deep=_checks(data.get('deep', []), 'deep'),
            exclude=_checks(data.get('exclude', []), 'exclude'),
            fixes=[Fix(**f) for f in data.get('fixes', [])],
            notes=data.get('notes', ''),
            examples=[str(e) for e in data.get('examples', [])],
            source=source)
    except (ValueError, TypeError, re.error) as e:
        raise ValueError(f'{source or "record"}: {e}') from e


def load(directory):
    problems = []
    for name in sorted(os.listdir(directory)):
        if name.endswith('.yaml'):
            path = os.path.join(directory, name)
            with open(path) as f:
                problems.append(parse(yaml.safe_load(f), path))
    ids = [p.id for p in problems]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise ValueError(f'duplicate problem ids: {sorted(dupes)}')
    return problems
