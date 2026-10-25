"""Read teuthology results: the job list from pulpito, and job files either
over ssh on a host that has the archive, or from qa-proxy over HTTPS."""

import gzip
import html
import json
import os
import posixpath
import re
import shlex
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass
from fnmatch import fnmatch

PULPITO = 'https://pulpito.ceph.com'
QA_PROXY = 'https://qa-proxy.ceph.com/teuthology'
TRACKER = 'https://tracker.ceph.com'
QA_PROJECT = 49  # "Ceph QA": one issue per batch of PRs under test
TIMEOUT = 300
# Files up to this size are kept in the cache; bigger ones are streamed on
# every search.
CACHE_LIMIT = 64 << 20
# Where job files come from unless the config says otherwise: a host that has the
# archive, as ssh names it, and the directory the runs are in there.
ARCHIVE = 'trial200:/a'
HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'archive_host.py')
# One ssh connection serves every call to a host for a minute.
SSH_OPTIONS = ('-o', 'BatchMode=yes', '-o', 'ConnectTimeout=20', '-o', 'ControlMaster=auto',
               '-o', 'ControlPersist=60')
# What a truncated .gz file raises, as a job that died can leave one.
TRUNCATED = (EOFError, gzip.BadGzipFile, zlib.error)


class ArchiveError(Exception):
    pass


@dataclass
class Job:
    run: str
    id: str
    status: str
    description: str
    reason: str

    @property
    def path(self):
        return f'{self.run}/{self.id}'


def _open(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'qa_triage'})
    return urllib.request.urlopen(req, timeout=TIMEOUT)


def _get_text(url):
    with _open(url) as r:
        return r.read().decode('utf-8', 'replace')


def run_name(arg):
    """Return the run name from a run name or any pulpito/qa-proxy URL."""
    path = urllib.parse.urlparse(arg).path if '://' in arg else arg
    parts = [p for p in urllib.parse.unquote(path).split('/')
             if p and p not in ('teuthology', 'a')]
    return parts[0]


_ROW = re.compile(r'<tr class="[^"]*job job_(\w+)" data-toggle="collapse" '
                  r'data-target="#(\d+)">(.*?)</tr>'
                  r'(\s*<tr class="tablesorter-childRow[^"]*">.*?</tr>)?', re.S)


def _strip(fragment):
    return html.unescape(re.sub(r'<[^>]+>', '', fragment)).strip()


def parse_run_page(run, page):
    jobs = []
    for status, jid, cells, extra in _ROW.findall(page):
        desc = re.search(r'data-title="Description">(.*?)</td>', cells, re.S)
        reason = re.search(r'<p class="code-text">(.*?)</p>', extra or '', re.S)
        jobs.append(Job(run, jid, status,
                        _strip(desc.group(1)) if desc else '',
                        ' '.join(_strip(reason.group(1)).split()) if reason else ''))
    return jobs


def list_jobs(run):
    return parse_run_page(run, _get_text(f'{PULPITO}/{urllib.parse.quote(run)}/'))


def _issues(query):
    return json.loads(_get_text(f'{TRACKER}/issues.json?{query}'))['issues']


def job_name(arg):
    """(run, job id) from "<run>/<job>" or a pulpito or qa-proxy URL of a job."""
    path = urllib.parse.urlparse(arg).path if '://' in arg else arg
    parts = [p for p in urllib.parse.unquote(path).split('/')
             if p and p not in ('teuthology', 'a')]
    if len(parts) < 2 or not parts[1].isdigit():
        raise ValueError(f'"{arg}" does not name a job: give <run>/<job>')
    return parts[0], parts[1]


def tracker_issue(arg):
    """The tracker issue for a number or tracker URL."""
    number = re.search(r'(\d+)/?$', arg).group(1)
    return json.loads(_get_text(f'{TRACKER}/issues/{number}.json?include=relations'))['issue']


def tracker_search(words, limit=25):
    """[(number, title)] of the tracker issues that have all the words, QA
    batches left out; a title gives the issue's type and status."""
    found = json.loads(_get_text(f'{TRACKER}/search.json?issues=1&limit={limit}'
                                 f'&q={urllib.parse.quote(words)}'))['results']
    return [(str(r['id']), r['title']) for r in found
            if r.get('type') == 'issue' and not r['title'].startswith('QA Run ')]


def find_qa_tracker(branch):
    """The QA tracker issue whose "QA Runs" field names branch, or None.

    Its subject is usually the branch, but re-runs change the date at the end
    of the branch name, so also look for the name without it.
    """
    stem = re.sub(r'-\d{8}\.\d{6}-\w+$', '', branch)
    for text in dict.fromkeys((branch, stem)):
        for issue in _issues(f'project_id={QA_PROJECT}&status_id=*&limit=100'
                             f'&subject=~{urllib.parse.quote(text)}'):
            fields = {c['name']: c.get('value') or '' for c in issue['custom_fields']}
            if branch in fields.get('QA Runs', '').split():
                return issue
    return None


def pr_numbers(issue):
    """The ceph PRs that a QA tracker issue lists."""
    return set(re.findall(r'github\.com/ceph/ceph/pull/(\d+)', issue.get('description') or ''))


@dataclass
class Hit:
    file: str
    line: int
    text: str


_ENTRY = re.compile(r'<a href="([^"?]+)">[^<]*</a>[ \t]+\S+[ \t]+\S+[ \t]+(\S+)')


class JobFiles:
    """The archived files of one job on qa-proxy, fetched on demand.

    Paths are relative to the job directory, e.g. "teuthology.log" or
    "remote/*/log/ceph-osd.*.log.gz"; '*' matches within one path component.
    """

    def __init__(self, job, cache_dir):
        self.base = f'{QA_PROXY}/{urllib.parse.quote(job.run)}/{job.id}/'
        self.dir = os.path.join(cache_dir, job.run, job.id)
        self._dirs = {}

    def _listdir(self, rel):
        """{name: size} for a directory; names of directories end in '/'."""
        if rel not in self._dirs:
            try:
                page = _get_text(self.base + rel)
            except urllib.error.HTTPError:
                page = ''
            self._dirs[rel] = {urllib.parse.unquote(name): size
                               for name, size in _ENTRY.findall(page)
                               if name != '../'}
        return self._dirs[rel]

    def glob(self, pattern):
        """[(path, size)] of the files matching pattern."""
        found = [('', None)]
        parts = pattern.split('/')
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            nxt = []
            for prefix, _ in found:
                for name, size in self._listdir(prefix).items():
                    is_dir = name.endswith('/')
                    if is_dir != (not last) or not fnmatch(name.rstrip('/'), part):
                        continue
                    nxt.append((prefix + name, size))
            found = nxt
        return sorted(found)

    def _local(self, rel):
        return os.path.join(self.dir, rel)

    def fetch(self, rel):
        """Download rel into the cache (if not there yet); return its path."""
        path = self._local(rel)
        if not os.path.exists(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with _open(self.base + rel) as r, open(path + '.part', 'wb') as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
            os.rename(path + '.part', path)
        return path

    def lines(self, rel, size=None):
        """Yield the decoded lines of rel, decompressing .gz files."""
        if os.path.exists(self._local(rel)) or size_bytes(size) <= CACHE_LIMIT:
            raw = open(self.fetch(rel), 'rb')
        else:
            raw = _open(self.base + rel)
        with raw:
            stream = gzip.GzipFile(fileobj=raw) if rel.endswith('.gz') else raw
            try:
                for line in stream:
                    yield line.decode('utf-8', 'replace').rstrip('\n')
            except TRUNCATED:
                return

    def search(self, pattern, regex, max_hits=3):
        """Hits for regex in the files matching pattern, at most max_hits per file."""
        return self.search_files(self.glob(pattern), regex, max_hits)

    def search_files(self, found, regex, max_hits=3):
        """Hits for regex in found, a list of (path, size) from glob."""
        hits = []
        for rel, size in found:
            found = 0
            for n, text in enumerate(self.lines(rel, size), 1):
                if regex.search(text):
                    hits.append(Hit(rel, n, text))
                    found += 1
                    if found == max_hits:
                        break
        return hits

    def text(self, rel, limit=1 << 20):
        """The start of a small file, or '' if it does not exist."""
        try:
            with open(self.fetch(rel), 'rb') as f:
                return f.read(limit).decode('utf-8', 'replace')
        except urllib.error.HTTPError:
            return ''


class SshJobFiles:
    """The archived files of one job on a host that has the archive, read over
    ssh by archive_host.py there: they are searched where they are, and only what
    a search finds, and the files copied into the evidence, cross the network.

    ssh is the command that runs a command on host; by default ssh itself, with
    SSH_OPTIONS and its control socket in control_dir.
    """

    def __init__(self, job, host, directory, control_dir=None, ssh=None):
        self.host = host
        self.root = posixpath.join(directory, job.run, job.id)
        # For people: the same files on qa-proxy.
        self.base = f'{QA_PROXY}/{urllib.parse.quote(job.run)}/{job.id}/'
        if ssh is None:
            ssh = ['ssh', *SSH_OPTIONS]
            if control_dir:
                os.makedirs(control_dir, exist_ok=True)
                ssh += ['-o', 'ControlPath=' + os.path.join(control_dir, 'ssh-%C')]
        self.ssh = list(ssh)
        self._files = None
        with open(HELPER) as f:
            self._program = f.read()

    def _argv(self):
        return self.ssh + [self.host, 'python3 -c ' + shlex.quote(self._program)]

    def _request(self, request):
        return json.dumps(dict(request, root=self.root)).encode()

    def _error(self, returncode, stderr):
        said = stderr.decode('utf-8', 'replace').strip().splitlines()
        said = said[-1] if said else f'exit {returncode}'
        if returncode == 255:
            return ArchiveError(f'cannot reach {self.host} over ssh ({said}): connect to the '
                                'VPN, set archive to a host that has the archive, or set it '
                                'to https to download the files from qa-proxy instead')
        return ArchiveError(f'{self.host}:{self.root}: {said}')

    def _call(self, request):
        p = subprocess.run(self._argv(), input=self._request(request), capture_output=True)
        if p.returncode:
            raise self._error(p.returncode, p.stderr)
        return json.loads(p.stdout)

    def _tree(self):
        if self._files is None:
            answer = self._call({'op': 'list'})
            if answer.get('missing'):
                print(f'warning: {self.host} has no {self.root}', file=sys.stderr)
            self._files = answer.get('files', {})
        return self._files

    def glob(self, pattern):
        """[(path, size)] of the files matching pattern."""
        parts = pattern.split('/')
        return sorted((rel, size) for rel, size in self._tree().items()
                      if len(rel.split('/')) == len(parts)
                      and all(fnmatch(a, b) for a, b in zip(rel.split('/'), parts)))

    def search(self, pattern, regex, max_hits=3):
        """Hits for regex in the files matching pattern, at most max_hits per file."""
        return self.search_files(self.glob(pattern), regex, max_hits)

    def search_files(self, found, regex, max_hits=3):
        """Hits for regex in found, a list of (path, size) from glob; the files are
        searched in parallel on the host."""
        if not found:
            return []
        answer = self._call({'op': 'search', 'files': [rel for rel, _ in found],
                             'pattern': regex.pattern, 'flags': regex.flags,
                             'max_hits': max_hits})
        return [Hit(rel, n, text) for rel, n, text in answer['hits']]

    def text(self, rel, limit=1 << 20):
        """The start of a small file, or '' if it does not exist."""
        return self._call({'op': 'read', 'path': rel, 'limit': limit})['text']

    def lines(self, rel, size=None):
        """Yield the decoded lines of rel, which the host sends compressed."""
        with subprocess.Popen(self._argv(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as p:
            p.stdin.write(self._request({'op': 'cat', 'path': rel}))
            p.stdin.close()
            finished = False
            try:
                with gzip.GzipFile(fileobj=p.stdout) as stream:
                    try:
                        for line in stream:
                            yield line.decode('utf-8', 'replace').rstrip('\n')
                    except TRUNCATED:
                        pass
                finished = True
            finally:
                if not finished:
                    p.kill()
                stderr = p.stderr.read()
        if p.returncode:
            raise self._error(p.returncode, stderr)


def parse_archive(archive):
    """(host, directory) from an archive setting such as trial200:/a."""
    host, sep, directory = str(archive).partition(':')
    if not sep or not host or host.startswith('-') or not directory.startswith('/'):
        raise ValueError(f'archive is an ssh host and the directory the runs are in there, '
                         f'such as {ARCHIVE}, or https for qa-proxy; not "{archive}"')
    return host, directory


def job_files(job, archive, cache_dir):
    """A job's archived files: over ssh from archive, a host and directory such as
    trial200:/a, or downloaded from qa-proxy into cache_dir if archive is https."""
    if archive == 'https':
        return JobFiles(job, cache_dir)
    host, directory = parse_archive(archive)
    return SshJobFiles(job, host, directory, cache_dir)


def size_bytes(size):
    """Bytes from an autoindex size column ("836088", "1.2M" or "-")."""
    if isinstance(size, int):
        return size
    if not size or size == '-':
        return 0
    units = {'K': 1 << 10, 'M': 1 << 20, 'G': 1 << 30}
    if size[-1] in units:
        return int(float(size[:-1]) * units[size[-1]])
    return int(size)
