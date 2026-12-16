"""The DB the core runs with (docs/repositories.md, docs/db.md): a directory or a git
repository that holds a configuration, qa-triage-db.yaml, which says whose tool it is
(their tracker, runs, lists, people and AI defaults), and what the tool has learned: the
libraries of qa_triage and bug_scrub, their trees and records.

The core holds no site's data. Whatever the DB leaves out is the core's default, which is
Ceph upstream's, so that a DB with no configuration at all is Ceph's. A value is read
with site(key), such as site('tracker.url'), from the DB in use (use), else the default.

Three layouts are read:

    db        a root with qa-triage-db.yaml; library/ and bug_scrub_library/ under it,
              each optional, or where the configuration's paths: says
    combined  the repository this tool was one with: no configuration, library/ and
              bug_scrub_library/ beside the code; read as a DB with none
    library   a directory with problems/, nodes/ and labels/: a library alone, as the db
              setting names one (url#branch:directory included)
"""

import os
import re

import yaml

from . import version

CONFIG = 'qa-triage-db.yaml'
# The DB the core runs with unless it is told another: the upstream DB. Before the swap
# of docs/repositories.md it is in the combined layout, after it in the db layout; the
# core reads both.
DEFAULT_DB = 'https://github.com/aainscow/qa-triage.git'
# What each layout's parts are called, and where the configuration may move them.
LIBRARY, SCRUB_LIBRARY = 'library', 'bug_scrub_library'
PARTS = ('problems', 'nodes', 'labels')
# The environment variable that names the DB, by tool.
ENVIRONMENT = {'qa_triage': 'QA_TRIAGE_DB', 'bug_scrub': 'BUG_SCRUB_DB'}
# Where the clones of DBs given as URLs are, in a tool's cache.
CLONES = 'dbs'


class DatabaseError(ValueError):
    """A DB that cannot be used, said so that the person can put it right."""


# What a value of the configuration is: a type, a tuple of the words allowed, [type]
# for a list of them, {type} for a mapping from words to them, or a mapping of keys.
# AGENT is an AI agent as the tools name them, or several (a cascade), or none.
AGENT = 'agent'
AGENTS = {'judge': AGENT, 'analyst': AGENT, 'summariser': AGENT}
VERSION = 'version'
SCHEMA = {
    'name': str,
    'about': str,
    'core': {'repo': str, 'branch': str, 'needs': VERSION},
    'private': bool,
    'share_only': [str],
    'agents': AGENTS,
    'publish': {'branch': str, 'data_only': ('pr', 'push')},
    'tracker': {'kind': ('redmine', 'jira'), 'url': str, 'project': (str, int), 'about': str},
    'runs': {'kind': ('teuthology',), 'pulpito': str, 'archive': str, 'github': str,
             'qa_project': (str, int),
             'wiki': {'url': str, 'pages': {str}, 'approved': str}},
    'scrub': {'lists': {str}, 'default': str, 'releases': {str}, 'release_line': str,
              'statuses': {str}, 'priorities': [str], 'urgent': str, 'people': {str},
              'fields': [str], 'keep': [str], 'match_authors': bool, 'shared': str,
              'agents': AGENTS},
    'paths': {'library': str, 'scrub_library': str},
}
# The values the core has for a key a DB leaves out: Ceph upstream's.
DEFAULTS = {
    'tracker.kind': 'redmine',
    'tracker.url': 'https://tracker.ceph.com',
    'tracker.project': 'rados',
    'tracker.about': "tracker.ceph.com (the Ceph project's issue tracker)",
    'runs.kind': 'teuthology',
    'runs.pulpito': 'https://pulpito.ceph.com',
    'runs.archive': 'https://qa-proxy.ceph.com/teuthology',
    'runs.github': 'ceph/ceph',
    'runs.qa_project': 49,
    'runs.wiki.url': 'https://tracker.ceph.com/projects/rados/wiki',
    'runs.wiki.approved': 'Rados approved',
    'publish.branch': 'main',
    'publish.data_only': 'push',
    'private': False,
    'share_only': [],
    'paths.library': LIBRARY,
    'paths.scrub_library': SCRUB_LIBRARY,
}


def _kind(want):
    if isinstance(want, tuple) and all(isinstance(w, type) for w in want):
        return ' or '.join(w.__name__ for w in want)
    if isinstance(want, tuple):
        return 'one of ' + ', '.join(want)
    if isinstance(want, list):
        return 'a list of ' + _kind(want[0])
    if isinstance(want, set):
        return 'a mapping of words to ' + _kind(next(iter(want)))
    if isinstance(want, dict):
        return 'a mapping'
    return {str: 'text', bool: 'true or false', int: 'a whole number',
            VERSION: 'a version, as v1.261214123456'}.get(want, str(want))


def _validate(value, want, where, path):
    """ValueError, naming the file and the key, unless value is what want says."""
    here = '.'.join(path)
    if isinstance(want, dict):
        if not isinstance(value, dict):
            raise DatabaseError(f'{where}: {here} must be a mapping, not {value!r}')
        for key, each in value.items():
            if key not in want:
                raise DatabaseError(f'{where}: unknown key {".".join(path + [str(key)])}. '
                                    f'The keys of {here or "the file"} are '
                                    f'{", ".join(want)}')
            _validate(each, want[key], where, path + [str(key)])
    elif isinstance(want, set):
        if not isinstance(value, dict):
            raise DatabaseError(f'{where}: {here} must be {_kind(want)}, not {value!r}')
        for key, each in value.items():
            if not isinstance(key, (str, int)) or isinstance(key, bool):
                raise DatabaseError(f'{where}: {here} has the key {key!r}, which is not text')
            _validate(each, next(iter(want)), where, path + [str(key)])
    elif isinstance(want, list):
        if not isinstance(value, list):
            raise DatabaseError(f'{where}: {here} must be {_kind(want)}, not {value!r}')
        for n, each in enumerate(value):
            _validate(each, want[0], where, path + [str(n)])
    elif want == AGENT:
        if isinstance(value, str) or (isinstance(value, list) and value and
                                      all(isinstance(each, str) for each in value)):
            return
        raise DatabaseError(f'{where}: {here} must be an agent as text, or a list of them, '
                            f'not {value!r}')
    elif want == VERSION:
        try:
            version.parse(value)
        except ValueError as e:
            raise DatabaseError(f'{where}: {here}: {e}') from None
    elif isinstance(want, tuple) and not all(isinstance(w, type) for w in want):
        if value not in want:
            raise DatabaseError(f'{where}: {here} must be {_kind(want)}, not {value!r}')
    else:
        types = want if isinstance(want, tuple) else (want,)
        # A bool is a number to Python, and not one to a person.
        if not isinstance(value, types) or (isinstance(value, bool) and bool not in types):
            raise DatabaseError(f'{where}: {here} must be {_kind(want)}, not {value!r}')


def validate(config, where=CONFIG):
    """Check config (parsed) against SCHEMA; DatabaseError, with where and the key named,
    for an unknown key or a value of the wrong type."""
    _validate(config, SCHEMA, where, [])
    return config


def read_config(root):
    """The configuration of the DB in root, as the file says (not validated): {} if it has
    none."""
    path = os.path.join(root, CONFIG)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path) as f:
            data = yaml.safe_load(f)
    except yaml.YAMLError as e:
        raise DatabaseError(f'{path} is not YAML: {e}') from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise DatabaseError(f'{path} must be a mapping of the keys of a DB')
    return data


def _get(config, key, default=None):
    found = config
    for part in key.split('.'):
        if not isinstance(found, dict) or part not in found:
            return default
        found = found[part]
    return found


class Database:
    """A DB: root, its directory; source, what was given for it (a path or a URL); name;
    config, the parsed qa-triage-db.yaml ({} if none); library and scrub_library, the
    directories of qa_triage's library and bug_scrub's (None if it has none); layout,
    'db', 'combined' or 'library'."""

    def __init__(self, root, source=None, name='', config=None, library=None,
                 scrub_library=None, layout='db'):
        self.root, self.source, self.name = root, source or root, name
        self.config = config or {}
        self.library, self.scrub_library, self.layout = library, scrub_library, layout

    def get(self, key, default=None):
        """The value the configuration has for the dotted key, else default."""
        return _get(self.config, key, default)

    def site(self, key):
        """The configuration's value for key, else the core's default (Ceph's)."""
        return self.get(key, DEFAULTS.get(key))

    @property
    def restricted(self):
        """True if the DB may send its data only to some hosts: private, or share_only."""
        return bool(self.site('private') or self.site('share_only'))

    def allows(self, url):
        """True if what is the DB's may be fetched from and sent to the remote url: always
        to a path or file:; to anything else only if the DB is not private and names no
        share_only, or the host of url is one of them. The person's settings cannot
        change this."""
        if not self.restricted:
            return True
        host = host_of(url)
        return host is None or host in {h.lower() for h in self.site('share_only') or []}

    def lines(self):
        """What the DB is, for config and the setup page."""
        out = [f'{self.name or "(no name)"}: {self.source}']
        out.append(f'layout {self.layout}, in {self.root}')
        if self.get('about'):
            out.append(str(self.get('about')))
        needs = self.get('core.needs')
        out.append(f'needs the core {needs}' if needs else 'names no core version it needs')
        if self.restricted:
            only = ', '.join(self.site('share_only') or [])
            out.append('private: nothing of it is sent anywhere' + (
                f' but to {only}' if only else '') if self.site('private') else
                       f'shared only with {only}')
        return out


def host_of(url):
    """The host a git remote url is on; None for a path, or file: (always allowed)."""
    url = str(url).strip()
    if url.startswith('file:'):
        return None
    m = re.match(r'^[A-Za-z][A-Za-z0-9+.-]*://(?:[^@/]*@)?(\[[^\]]+\]|[^/:]+)', url)
    if m:
        return m.group(1).lower()
    # As git reads one: user@host:path, or host:path, with no slash before the colon.
    m = re.match(r'^(?:[^@/:]+@)?([^/:]+):', url)
    return m.group(1).lower() if m else None


def is_url(text):
    """True if text names a git remote, not a path."""
    return host_of(text) is not None or str(text).startswith('file:')


def _path(root, config, key, default):
    wanted = _get(config, f'paths.{key}', default)
    return os.path.normpath(os.path.join(root, os.path.expanduser(str(wanted))))


def open_directory(root, source=None, needs_checked=True):
    """The Database that the directory root is, in whichever layout it has; DatabaseError
    if it is none, or needs a core other than this."""
    if not os.path.isdir(root):
        raise DatabaseError(f'{source or root} is not a directory: no DB there')
    raw = read_config(root)
    # Before anything else of it is read: a DB for a core it is not for may say anything.
    needs = _get(raw, 'core.needs')
    if needs and needs_checked:
        ours = version.version()
        try:
            fits = version.satisfies(needs, ours)
        except ValueError as e:
            raise DatabaseError(f'{os.path.join(root, CONFIG)}: core.needs: {e}') from None
        if not fits:
            wanted, have = version.parse(needs), version.parse(ours)
            what = ('move the DB to this core: it was written for core major '
                    f'{wanted[0]}, and this core is major {have[0]}'
                    if wanted[0] != have[0] else
                    'update the core (git pull in it) to a version no earlier than that')
            raise DatabaseError(f'{os.path.join(root, CONFIG)} needs core {needs}, and this '
                                f'core is {ours}: {what}')
    if os.path.isfile(os.path.join(root, CONFIG)):
        validate(raw, os.path.join(root, CONFIG))
        library = _path(root, raw, 'library', LIBRARY)
        scrub = _path(root, raw, 'scrub_library', SCRUB_LIBRARY)
        return Database(root, source, raw.get('name') or os.path.basename(root), raw,
                        library if os.path.isdir(library) else None,
                        scrub if os.path.isdir(scrub) else None, 'db')
    own, scrub = os.path.join(root, LIBRARY), os.path.join(root, SCRUB_LIBRARY)
    if os.path.isdir(own) or os.path.isdir(scrub):
        return Database(root, source, os.path.basename(root), {},
                        own if os.path.isdir(own) else None,
                        scrub if os.path.isdir(scrub) else None, 'combined')
    if all(os.path.isdir(os.path.join(root, part)) for part in PARTS):
        return Database(root, source, os.path.basename(root), {}, root, None, 'library')
    raise DatabaseError(f'{source or root} is no DB: it has no {CONFIG}, nor library/ or '
                        f'bug_scrub_library/, nor problems/, nodes/ and labels/')


def clone_name(url, branch=None):
    """A name for the clone of a DB's URL, made from the URL: its host and path, and the
    branch, so that two DBs of one name on different hosts do not meet."""
    plain = re.sub(r'\.git$', '', re.sub(r'^[A-Za-z][A-Za-z0-9+.-]*://', '',
                                         str(url).split('#')[0]).rstrip('/'))
    plain = re.sub(r'^[^@/]*@', '', plain)
    name = re.sub(r'[^A-Za-z0-9.]+', '-', plain).strip('-') or 'db'
    return name + (f'-{re.sub(r"[^A-Za-z0-9.]+", "-", branch)}' if branch else '')


def cache_of(tool='qa_triage', environ=os.environ):
    """The cache of tool, where its clones of DBs are."""
    var = 'QA_TRIAGE_CACHE' if tool == 'qa_triage' else 'BUG_SCRUB_CACHE'
    return environ.get(var) or os.path.join(os.path.expanduser('~'), '.cache', tool)


def chosen(explicit=None, settings_db=None, environ=os.environ, tool='qa_triage'):
    """(the DB asked for, how it was asked): --db, else $QA_TRIAGE_DB (qa_triage) or
    $BUG_SCRUB_DB (bug_scrub), else the person's db setting, else DEFAULT_DB."""
    var = ENVIRONMENT.get(tool, 'QA_TRIAGE_DB')
    for value, how in ((explicit, '--db'), (environ.get(var), f'${var}'),
                       (settings_db, 'the db setting')):
        if value is not None and str(value).strip():
            return str(value).strip(), how
    return DEFAULT_DB, 'the default'


def find(explicit=None, settings_db=None, environ=os.environ, cache=None, tool='qa_triage',
         fetch=True, say=print):
    """The Database to run with: --db (explicit), else $QA_TRIAGE_DB (or $BUG_SCRUB_DB,
    by tool), else the person's db setting (settings_db), else DEFAULT_DB. None for none.
    A URL, as url#branch or url#branch:directory, is cloned into
    <cache>/dbs/<a name made from it> and pulled, as the db setting's library is (see
    qa_triage.share); with fetch false, only if it is cloned already (else its Database
    has no root, and says it is not fetched). A directory is used where it is."""
    from qa_triage import share

    value, how = chosen(explicit, settings_db, environ, tool)
    if value.lower() == 'none':
        return None
    cache = cache or cache_of(tool, environ)
    if not share.is_url(value):
        return open_directory(os.path.abspath(os.path.expanduser(value)), value)
    url, branch, inside = share.parse(value)
    folder = clone_name(url, branch)
    directory = share.local(value, cache, CLONES, folder)
    if not fetch and not os.path.isdir(directory):
        return Database(None, value, folder, {}, None, None, 'not fetched')
    if os.path.isdir(directory) and fetch:
        # A DB already here says where it may be fetched from, before it is.
        _allowed_from(open_directory(directory, value, needs_checked=False), url)
    if fetch:
        try:
            directory = share.update(value, cache, say, CLONES, folder)
        except share.Refused:
            raise
        except Exception as e:  # noqa: BLE001 - said with where it came from
            raise DatabaseError(f'cannot use the DB {value} ({how}): {e}') from e
    found = open_directory(directory, value)
    _allowed_from(found, url)
    if fetch and tool == 'qa_triage':
        stranded(value, cache, say)
    return found


def stranded(value, cache, say=print):
    """The changes to the library that qa_triage kept before it moved to a repository
    of its own and never pushed: the code before kept its clone of the library in
    <cache>/db/<repository>-<branch>, not in <cache>/dbs, so they would be left there,
    shared with no one. Says how to share them, each time, until they are; [] for
    none (see share.unpushed)."""
    from qa_triage import share

    old = share._clone(value, cache)
    if not os.path.isdir(os.path.join(old, '.git')):
        return []
    try:
        commits = share.unpushed(old)
    except Exception:  # noqa: BLE001 - an old clone that cannot be read holds nothing
        return []
    if commits:
        branch = share.parse(value)[1] or 'main'
        say(f'{len(commits)} change(s) to the library that qa_triage kept before it '
            f'moved to a repository of its own were never pushed, so no one else has '
            f'them. They are in {old}. To share them: git -C {old} pull --rebase origin '
            f'{branch} && git -C {old} push origin HEAD:{branch}')
    return commits


def _allowed_from(db, url):
    """DatabaseError if the DB db does not allow itself to be fetched from url."""
    if not db.allows(url):
        raise DatabaseError(f'the DB {db.name} says it is shared only with '
                            f'{", ".join(db.site("share_only") or []) or "no host"}, and '
                            f'{url} is not one: nothing was fetched from it')


# The DB in use: set by the tools as they start, read by every module that needs a
# site's value. None, until then: the core's defaults.
_current = None


def use(db):
    """Run with db from now on (None for no DB); the one used before."""
    global _current
    before, _current = _current, db
    return before


def current():
    """The DB in use, or None."""
    return _current


def site(key, default=None):
    """The value of the dotted key for the DB in use, else the core's default (Ceph's),
    else default."""
    found = _current.get(key) if _current else None
    if found is not None:
        return found
    return DEFAULTS.get(key, default)
