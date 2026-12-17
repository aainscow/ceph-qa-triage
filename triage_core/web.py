"""Reading a tracker (a Redmine, such as tracker.ceph.com) and GitHub, for a domain
whose items are on them, or that looks things up there; and changing an issue of the
tracker, which a domain does only when a person has seen what it will send and said
yes (see Tracker.update).
"""

import html
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT = 120
# How often a dropped connection is tried, and the pause before the first retry.
RETRIES, RETRY_PAUSE = 3, 5
# The program that reads, as the servers are told.
AGENT = 'triage_core'


def get_text(url, headers=None, tries=RETRIES):
    """The text at url. A dropped connection is tried again, after a pause, as a busy
    server drops some; an HTTP error is not."""
    request = urllib.request.Request(url, headers=dict({'User-Agent': AGENT}, **(headers or {})))
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as r:
                return r.read().decode('utf-8', 'replace')
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, ConnectionError) as e:
            if attempt == tries - 1:
                raise urllib.error.URLError(e) from e
            time.sleep(RETRY_PAUSE * (attempt + 1))


def tracker_key(path=None, environ=os.environ):
    """The tracker's API key, to change issues with: $REDMINE_API_KEY, or else the file
    path names, or ~/.redmine_key, as qa_triage reads it; None if there is none. The file
    holds the key, or is a JSON object with it as "tracker.ceph.com_token" or
    "redmine_api_key"."""
    if environ.get('REDMINE_API_KEY'):
        return environ['REDMINE_API_KEY'].strip()
    try:
        with open(os.path.expanduser(path or os.path.join('~', '.redmine_key'))) as f:
            text = f.read().strip()
    except OSError:
        return None
    if text.startswith('{'):
        found = json.loads(text)
        return found.get('tracker.ceph.com_token') or found.get('redmine_api_key')
    return text or None


def send_json(url, method, body, headers):
    """Send body, as JSON, to url with method; what the server answered, as text."""
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method=method,
                                     headers=dict({'User-Agent': AGENT,
                                                   'Content-Type': 'application/json'}, **headers))
    with urllib.request.urlopen(request, timeout=TIMEOUT) as r:
        return r.read().decode('utf-8', 'replace')


_TAGS = re.compile(r'class="label">Tags:</div>\s*<div class="value">(.*?)</div>', re.S)
_TAG = re.compile(r'values%5Bissue_tags%5D%5B%5D=[^"]*">([^<]*)</a>')


def tags_of(page, number):
    """The tags an issue's page, page, shows it has (not the project's, in its sidebar);
    ValueError if page is not issue number's."""
    if f'/issues/{number}' not in page or 'id="content"' not in page:
        raise ValueError(f'the page of #{number} did not load, so its tags are unknown')
    found = _TAGS.search(page)
    return [html.unescape(t).strip() for t in _TAG.findall(found.group(1))] if found else []


class Tracker:
    """A Redmine's REST API, read with key if one is given, else anonymously."""

    # Where the key is looked for (see tracker_key), for a person who has none.
    KEY_HELP = 'REDMINE_API_KEY, or ~/.redmine_key'
    # Its issues have numbers, not keys.
    KEYS = False

    def __init__(self, url='https://tracker.ceph.com', key=None, get=get_text, send=send_json):
        self.url, self.key, self._get_text, self._send = url.rstrip('/'), key, get, send
        self._logins = {}

    def login(self, user):
        """The login of the tracker's user number user, to mention them by (@login), as
        the tracker gives it; None if it does not."""
        if user not in self._logins:
            try:
                self._logins[user] = self.get(f'users/{user}.json')['user'].get('login') or None
            except Exception:  # noqa: BLE001 - a person the tracker does not show
                self._logins[user] = None
        return self._logins[user]

    def with_key(self, key):
        """The same tracker, read and changed with key."""
        return Tracker(self.url, key, self._get_text, self._send)

    def sending(self, number, fields, duplicate=None):
        """[line] of the requests update (and relate, for duplicate) would send, for
        fields as Redmine takes them, for a person to see before they are sent."""
        out = [f'PUT {self.url}/issues/{number}.json: {json.dumps({"issue": fields})}'] \
            if fields else []
        if duplicate:
            out.insert(0, f'POST {self.url}/issues/{number}/relations.json: '
                          f'duplicates #{duplicate}')
        return out

    def update(self, number, fields):
        """Change issue number: fields as Redmine takes them ({'status_id': 3, 'notes':
        '...', 'custom_fields': [{'id': 21, 'value': '72259'}]}). Only with a key, and
        only once a person has seen what it sends and said yes."""
        if not self.key:
            raise ValueError('no tracker key: set REDMINE_API_KEY, or put the key in '
                             '~/.redmine_key')
        return self._send(f'{self.url}/issues/{number}.json', 'PUT', {'issue': fields},
                          {'X-Redmine-API-Key': self.key})

    def relate(self, number, other, kind='duplicates'):
        """Relate issue number to other, as kind (duplicates: number duplicates other)."""
        if not self.key:
            raise ValueError('no tracker key: set REDMINE_API_KEY, or put the key in '
                             '~/.redmine_key')
        return self._send(f'{self.url}/issues/{number}/relations.json', 'POST',
                          {'relation': {'issue_to_id': int(other), 'relation_type': kind}},
                          {'X-Redmine-API-Key': self.key})

    def get(self, path, **params):
        query = urllib.parse.urlencode(params)
        url = f'{self.url}/{path}' + (('&' if '?' in path else '?') + query if query else '')
        headers = {'X-Redmine-API-Key': self.key} if self.key else {}
        return json.loads(self._get_text(url, headers))

    def link(self, number):
        return f'{self.url}/issues/{number}'

    def query(self, arg):
        """(path, query string) of the issues.json that lists what arg lists: a list of
        issues as the tracker's own page shows it, such as a saved query's URL, or the
        query string of one, which the API takes as the page does."""
        parsed = urllib.parse.urlparse(arg)
        path = parsed.path.strip('/')
        if not parsed.scheme and '=' in path:
            # Only a query string, with no "?" before it.
            return 'issues.json', arg
        if path.endswith('.json'):
            path = path[:-len('.json')]
        if not path:
            return 'issues.json', parsed.query
        if not path.endswith('issues'):
            raise ValueError(f'{arg} is not a list of issues')
        return f'{path}.json', parsed.query

    def count(self, arg):
        path, query = self.query(arg)
        return self.get(f'{path}?{query}', limit=1).get('total_count', 0)

    def issues(self, arg, page=100):
        """Every issue the list arg names (see query), page by page, without their
        history."""
        path, query, offset = *self.query(arg), 0
        while True:
            found = self.get(f'{path}?{query}', limit=page, offset=offset)
            yield from found['issues']
            offset += len(found['issues'])
            if not found['issues'] or offset >= found.get('total_count', 0):
                return

    def issue(self, number, include='journals,relations,attachments,children'):
        """An issue with its history, its relations and what is attached to it."""
        return self.get(f'issues/{number}.json', include=include)['issue']

    def search(self, words, limit=10, project=None):
        """[{id, title, description, url, datetime}] of the issues that have all the
        words, in their subject, description or comments; title gives each issue's type
        and status, as "Bug #48896 (New): ...", and description is an excerpt."""
        path = f'projects/{project}/search.json' if project else 'search.json'
        found = self.get(path, q=words, issues=1, all_words=1, limit=limit)['results']
        return [r for r in found if r.get('type', '').startswith('issue')]

    def page(self, number):
        """The issue's own page, as a person's browser has it."""
        return self._get_text(f'{self.url}/issues/{number}', {})

    def tags(self, number):
        """The issue's tags (the Tags its tags plugin gives it, not a custom field) as its
        page shows them now: the API does not say them. ValueError if the page is not
        the issue's, as when a bot check answers instead, so that no one's tags are
        written over from a page that did not load."""
        return tags_of(self.page(number), number)

    def tagged(self, tag, project=None, status='o', field=None):
        """The numbers of the issues tagged tag (of project, if given, and of status: open
        by default), as the tags plugin's filter of a list finds them, or, given field,
        the name of a custom field that keeps tags with commas between, as its filter
        finds them there."""
        path = f'projects/{project}/issues' if project else 'issues'
        q = [('set_filter', '1'), ('f[]', 'status_id'), ('op[status_id]', status)]
        if not field:
            q += [('f[]', 'issue_tags'), ('op[issue_tags]', '='), ('v[issue_tags][]', tag)]
            return [i['id'] for i in self.issues(f'{path}?' + urllib.parse.urlencode(q))]
        number = self.field_id(field, project)
        if number is None:
            return []
        cf = f'cf_{number}'
        q += [('f[]', cf), (f'op[{cf}]', '~'), (f'v[{cf}][]', tag)]

        def has(issue):
            value = next((f.get('value') for f in issue.get('custom_fields', [])
                          if f.get('id') == number), '') or ''
            return tag in [t.strip() for t in value.split(',')]
        # The filter finds tag in the field's text; only those with it as a tag count.
        return [i['id'] for i in self.issues(f'{path}?' + urllib.parse.urlencode(q)) if has(i)]

    def field_id(self, name, project=None):
        """The id of the custom field called name, from the issues (of project) that have
        it, or None."""
        path = f'projects/{project}/issues.json' if project else 'issues.json'
        for issue in self.get(path, limit=25, status_id='*').get('issues', []):
            for f in issue.get('custom_fields', []):
                if f.get('name') == name:
                    return f['id']
        return None

    def names(self):
        """{'status': {id: name}, 'tracker': {...}, 'priority': {...}}: what the ids in an
        issue's history name."""
        return {'status': {s['id']: s['name']
                           for s in self.get('issue_statuses.json')['issue_statuses']},
                'tracker': {t['id']: t['name'] for t in self.get('trackers.json')['trackers']},
                'priority': {p['id']: p['name'] for p in
                             self.get('enumerations/issue_priorities.json')['issue_priorities']}}


# What to do when GitHub reads fail for want of a sign-in.
SIGN_IN = ('sign in with "gh auth login" (to github.com), or set GITHUB_TOKEN to a token of '
           'yours')
ANONYMOUS = ('GitHub allows only 60 requests an hour without a sign-in, and they ran out: ' +
             SIGN_IN + ', then try again')


class NotSignedIn(Exception):
    """GitHub refused a request made with no sign-in, as its limit for those ran out."""


class GitHub:
    """GitHub's API for one repository: through gh, if it is installed and signed in to
    github.com, or else directly, with token if one is given, or $GITHUB_TOKEN's or
    $GH_TOKEN's; without either, GitHub allows only 60 requests an hour, which a scrub
    uses up in a few issues."""

    def __init__(self, repo='ceph/ceph', token=None, environ=os.environ):
        self.repo = repo
        self.token = token or environ.get('GITHUB_TOKEN') or environ.get('GH_TOKEN') or None
        self._gh = None

    def gh(self):
        """True if gh is installed and signed in to github.com (asked once)."""
        if self._gh is None:
            try:
                self._gh = bool(shutil.which('gh')) and subprocess.run(
                    ['gh', 'auth', 'status', '--hostname', 'github.com'], capture_output=True,
                    text=True, timeout=TIMEOUT).returncode == 0
            except (OSError, subprocess.SubprocessError):
                self._gh = False
        return self._gh

    def access(self):
        """How the API is read, in a sentence; and whether that is with a sign-in."""
        if self.gh():
            return 'through gh, signed in to github.com', True
        if self.token:
            return 'with a token (the one given, or $GITHUB_TOKEN or $GH_TOKEN)', True
        return ('with no sign-in: GitHub allows only 60 requests an hour, which a scrub uses '
                'up in a few issues, and then their PRs cannot be read. To fix it, ' + SIGN_IN,
                False)

    def get(self, path):
        if self.gh():
            p = subprocess.run(['gh', 'api', '--hostname', 'github.com', path],
                               capture_output=True, text=True, timeout=TIMEOUT)
            if p.returncode == 0:
                return json.loads(p.stdout)
            said = (p.stderr or p.stdout or '').strip().splitlines()
            raise RuntimeError(f'gh api {path}: {said[-1] if said else p.returncode}')
        headers = {'Accept': 'application/vnd.github+json'}
        if self.token:
            headers['Authorization'] = f'Bearer {self.token}'
        try:
            return json.loads(get_text(f'https://api.github.com/{path}', headers))
        except urllib.error.HTTPError as e:
            if e.code in (403, 429) and not self.token:
                raise NotSignedIn(ANONYMOUS) from e
            raise

    def link(self, number):
        return f'https://github.com/{self.repo}/pull/{number}'

    def pull(self, number):
        """A pull request: its title, state (open, closed or merged), when it was made,
        last updated, merged or closed, its base branch, author, labels, whether it
        merges cleanly (GitHub's mergeable_state: clean, dirty for conflicts, blocked,
        unstable...), who is asked to review it, and its description."""
        pr = self.get(f'repos/{self.repo}/pulls/{number}')
        return {'number': int(number), 'title': pr.get('title') or '',
                'state': 'merged' if pr.get('merged_at') else pr.get('state') or '',
                'draft': bool(pr.get('draft')), 'created': pr.get('created_at') or '',
                'updated': pr.get('updated_at') or '', 'merged': pr.get('merged_at') or '',
                'closed': pr.get('closed_at') or '',
                'base': (pr.get('base') or {}).get('ref') or '',
                'author': (pr.get('user') or {}).get('login') or '',
                'labels': [label['name'] for label in pr.get('labels') or []],
                'merge_commit': pr.get('merge_commit_sha') or '',
                'mergeable': pr.get('mergeable_state') or '',
                'requested': [u.get('login', '') for u in pr.get('requested_reviewers') or []],
                'body': pr.get('body') or ''}

    def pages(self, path, most=5):
        """Every item of a list of GitHub's, path, page by page: at most most pages."""
        out = []
        for page in range(1, most + 1):
            found = self.get(f'{path}{"&" if "?" in path else "?"}per_page=100&page={page}')
            out += found
            if len(found) < 100:
                break
        return out

    def reviews(self, number):
        """[{'user', 'state', 'when'}] of the reviews of PR number, oldest first: state is
        APPROVED, CHANGES_REQUESTED, COMMENTED or DISMISSED."""
        return [{'user': (r.get('user') or {}).get('login') or '', 'state': r.get('state') or '',
                 'when': r.get('submitted_at') or ''}
                for r in self.pages(f'repos/{self.repo}/pulls/{number}/reviews')]

    def comments(self, number):
        """[{'user', 'when', 'body'}] of the comments on PR number, oldest first."""
        return [{'user': (c.get('user') or {}).get('login') or '', 'when': c.get('created_at')
                 or '', 'body': c.get('body') or ''}
                for c in self.pages(f'repos/{self.repo}/issues/{number}/comments')]

    def commits(self, path, since):
        """[{'login', 'name', 'when', 'sha', 'title'}] of the commits of the default
        branch to path since since, a day, newest first; not merges, which say who merged,
        not who wrote the code."""
        found = self.pages(f'repos/{self.repo}/commits?' + urllib.parse.urlencode(
            {'path': path, 'since': f'{since}T00:00:00Z'}), most=3)
        return [{'login': (c.get('author') or {}).get('login') or '',
                 'name': ((c.get('commit') or {}).get('author') or {}).get('name') or '',
                 'when': ((c.get('commit') or {}).get('author') or {}).get('date') or '',
                 'sha': c.get('sha') or '',
                 'title': ((c.get('commit') or {}).get('message') or '').split('\n')[0]}
                for c in found if len(c.get('parents') or []) <= 1]

    def files(self, ref='main'):
        """[path] of every file of the repository at ref."""
        tree = self.get(f'repos/{self.repo}/git/trees/{ref}?recursive=1')
        return [t['path'] for t in tree.get('tree', []) if t.get('type') == 'blob']

    def user(self, login):
        """The name a GitHub user gives, or ''."""
        return self.get(f'users/{login}').get('name') or ''
