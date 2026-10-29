"""Stand-ins for the network and the judges."""

import os
import tempfile
from fnmatch import fnmatch

import yaml

from qa_triage import db
from qa_triage.sources import Job, LineReader, found_in

RUN = 'someone-2026-10-12_23:32:34-rados-wip-test-main-distro-default-trial'


class FakeFiles(LineReader):
    """A job archive held in memory: {path: [lines]}."""

    def __init__(self, files):
        self.files = files
        self.base = f'https://example.invalid/{RUN}/1/'

    def glob(self, pattern):
        parts = pattern.split('/')
        return sorted((path, sum(len(line) + 1 for line in lines))
                      for path, lines in self.files.items()
                      if len(path.split('/')) == len(parts)
                      and all(fnmatch(a, b) for a, b in zip(path.split('/'), parts)))

    def lines(self, rel, size=None):
        yield from self.files[rel]

    def search(self, pattern, regex, max_hits=3, literals=()):
        return self.search_files(self.glob(pattern), regex, max_hits)

    def search_files(self, found, regex, max_hits=3, literals=()):
        hits = []
        for rel, _ in found:
            found = [found_in(rel, n, text, regex) for n, text in enumerate(self.files[rel], 1)
                     if regex.search(text)]
            hits += found[:max_hits]
        return hits

    def text(self, rel, limit=1 << 20):
        return '\n'.join(self.files.get(rel, []))[:limit]


class FakeJudge:
    """Returns a fixed verdict and records what it was given."""

    def __init__(self, verdict, name='fake'):
        self.verdict = verdict
        self.name = name
        self.calls = []

    def __call__(self, workdir, prompts):
        self.calls.append((workdir, prompts))
        return dict(self.verdict, judge=self.name)


def job(id='1', reason='Command failed (workunit test rados/test.sh) on trial1 with status 1',
        description='rados/basic/{tasks/rados_api_tests}', status='fail'):
    return Job(RUN, id, status, description, reason)


def problems(*records):
    """Write records to a temporary problems/ directory and load them."""
    directory = tempfile.mkdtemp(prefix='qa_triage-test-')
    for i, record in enumerate(records):
        with open(os.path.join(directory, f'{i}-{record["id"]}.yaml'), 'w') as f:
            yaml.safe_dump(record, f)
    return db.load(directory)


def record(id='100', reason='rados/test\\.sh', pattern='objecter.op_reply', **extra):
    return dict({'id': id, 'tracker': f'https://tracker.ceph.com/issues/{id}',
                 'title': f'problem {id}', 'kind': 'test', 'match': {'reason': reason},
                 'confirm': [{'file': 'teuthology.log', 'pattern': pattern}]}, **extra)
