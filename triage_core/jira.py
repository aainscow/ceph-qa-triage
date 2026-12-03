"""Reading and changing the issues of a Jira (Atlassian's cloud, or a Data Center of
one's own) through its REST API's version 2, whose texts are Jira's wiki markup, as
people write them, rather than version 3's documents.

A domain reads a Jira as it reads a Redmine (see web.Tracker): a list of issues, which
JQL names here, each issue with its history and comments, and the names of its
fields; and changes an issue only once a person has seen what it will send and said
yes (see Jira.edit, transition, comment and assign).

The key is the person's: on the cloud, an API token they made for their Atlassian
account (https://id.atlassian.com/manage-profile/security/api-tokens), with the
account's email; on a Data Center, a personal access token alone. It is kept as the
other keys are, the token alone in a file of the person's (~/.jira_api_key, as
~/.redmine_key holds the tracker's); see jira_key.
"""

import base64
import json
import os
import subprocess
import urllib.error
import urllib.parse
import urllib.request

from . import web

API = 'rest/api/2'
# How many issues, changes or comments are asked for at once: the most Jira gives.
PAGE = 100
# The fields a list of issues is read with: enough to sort and choose them by, and to
# tell whether one changed since it was last read.
LISTED = ('summary', 'status', 'priority', 'issuetype', 'project', 'assignee', 'reporter',
          'created', 'updated', 'labels')


class JiraError(ValueError):
    """What Jira said when it would not do what it was asked."""


# Where the token is kept, and how a person who has none is told to keep it.
KEY_FILE = os.path.join('~', '.jira_api_key')
KEY_HELP = 'JIRA_API_TOKEN, or the token alone in ~/.jira_api_key; the email is JIRA_EMAIL, ' \
    'or git\'s user.email'


def git_email():
    """The email of git's own settings (git config --global user.email), or ''."""
    try:
        return subprocess.run(['git', 'config', '--global', 'user.email'], capture_output=True,
                              text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ''


def jira_key(site, path=None, environ=os.environ, email=git_email):
    """{'email', 'token'} to read and change site's issues with; None if there is no
    token. The token is $JIRA_API_TOKEN, or else what the file path names (by default
    ~/.jira_api_key) holds: the token alone, as ~/.redmine_key holds the tracker's key;
    or a JSON object {"email": ..., "token": ...}, or one such for each site, by its host
    name. The email, which the cloud asks with the token, is $JIRA_EMAIL, or else the
    file's, or else git's (email(): most often the person's work email, which their
    Atlassian account is). A JSON object whose email is "" is a Data Center's personal
    access token, which needs none."""
    token, mail = environ.get('JIRA_API_TOKEN', '').strip(), None
    if not token:
        try:
            with open(os.path.expanduser(path or KEY_FILE)) as f:
                text = f.read().strip()
        except OSError:
            return None
        if text.startswith('{'):
            try:
                found = json.loads(text)
            except ValueError:
                return None
            host = urllib.parse.urlparse(site if '//' in site else f'https://{site}').netloc
            found = found.get(host, found)
            if not isinstance(found, dict) or not found.get('token'):
                return None
            token = str(found['token']).strip()
            mail = None if found.get('email') is None else str(found['email']).strip()
        else:
            token = text
    if not token:
        return None
    if environ.get('JIRA_EMAIL'):
        mail = environ['JIRA_EMAIL'].strip()
    elif mail is None:
        mail = email()
    return {'email': mail, 'token': token}


def authorization(key):
    """The Authorization header for key: Basic with the email, on the cloud; Bearer with
    the token alone, on a Data Center."""
    if key.get('email'):
        pair = f'{key["email"]}:{key["token"]}'.encode()
        return f'Basic {base64.b64encode(pair).decode()}'
    return f'Bearer {key["token"]}'


def jql_of(arg):
    """('jql', JQL) or ('filter', its id) or ('key', an issue's key) of what arg names:
    a list of issues as Jira's own page shows it (paste its URL: one with jql=, or a
    saved filter's, with filter=), an issue's page (/browse/KEY), or JQL itself."""
    parsed = urllib.parse.urlparse(arg.strip())
    if parsed.scheme not in ('http', 'https'):
        return 'jql', arg.strip()
    params = urllib.parse.parse_qs(parsed.query)
    if params.get('jql'):
        return 'jql', params['jql'][0]
    if params.get('filter') and params['filter'][0].lstrip('-').isdigit():
        return 'filter', params['filter'][0]
    parts = [p for p in parsed.path.split('/') if p]
    if len(parts) >= 2 and parts[-2] == 'browse':
        return 'key', parts[-1]
    if params.get('selectedIssue'):
        return 'key', params['selectedIssue'][0]
    raise ValueError(f'{arg} names no list of issues: paste the URL of a search that shows '
                     'the JQL (jql=...), or of a saved filter (filter=...), or give the JQL')


def _said(error):
    """What Jira said with an HTTP error: its errorMessages and errors, or its text."""
    try:
        text = error.read().decode('utf-8', 'replace')
    except Exception:  # noqa: BLE001 - nothing more to say than the code
        text = ''
    finally:
        error.close()
    try:
        found = json.loads(text)
        said = list(found.get('errorMessages') or []) + \
            [f'{k}: {v}' for k, v in (found.get('errors') or {}).items()]
        text = '; '.join(said) or text
    except (ValueError, AttributeError):
        pass
    return f'HTTP {error.code}' + (f': {text.strip()[:500]}' if text.strip() else '')


def send(url, method, body, headers):
    """Send body, as JSON (none if it is None), to url with method; what the server
    answered, as text."""
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method=method,
                                     headers=dict({'User-Agent': web.AGENT,
                                                   'Content-Type': 'application/json',
                                                   'Accept': 'application/json'}, **headers))
    with urllib.request.urlopen(request, timeout=web.TIMEOUT) as r:
        return r.read().decode('utf-8', 'replace')


class Jira:
    """A Jira's REST API, read with key ({'email', 'token'}, see jira_key) if one is
    given, else anonymously, which most sites allow only for their server's own
    details."""

    def __init__(self, url, key=None, get=web.get_text, send=send):
        self.url, self.key, self._get_text, self._send = url.rstrip('/'), key, get, send

    def with_key(self, key):
        """The same site, read and changed with key."""
        return Jira(self.url, key, self._get_text, self._send)

    def _headers(self):
        headers = {'Accept': 'application/json'}
        if self.key:
            headers['Authorization'] = authorization(self.key)
        return headers

    def _url(self, path, params=None):
        query = urllib.parse.urlencode(params or {}, doseq=True)
        return f'{self.url}/{path}' + (('&' if '?' in path else '?') + query if query else '')

    def get(self, path, **params):
        """What path (below the site's URL) says, as JSON."""
        try:
            return json.loads(self._get_text(self._url(path, params), self._headers()))
        except urllib.error.HTTPError as e:
            raise JiraError(f'{self.url} would not say {path}: {_said(e)}') from e

    def _write(self, method, path, body=None, params=None):
        if not self.key:
            raise JiraError(f'no Jira key ({KEY_HELP})')
        try:
            text = self._send(self._url(path, params), method, body, self._headers())
        except urllib.error.HTTPError as e:
            raise JiraError(f'{self.url} did not take {method} {path}: {_said(e)}') from e
        return json.loads(text) if text and text.strip() else {}

    def post(self, path, body):
        return self._write('POST', path, body)

    def put(self, path, body, **params):
        return self._write('PUT', path, body, params)

    def link(self, key):
        """The page of issue key, as a person opens it."""
        return f'{self.url}/browse/{key}'

    # Reading.

    def server(self):
        """What the site says of itself: its version, and whether it is the cloud
        (deploymentType)."""
        return self.get(f'{API}/serverInfo')

    def myself(self):
        """Who the key is of: their accountId (or name, on a Data Center), displayName
        and emailAddress, as far as they show it."""
        return self.get(f'{API}/myself')

    def jql(self, arg):
        """The JQL of the list of issues arg names (see jql_of)."""
        kind, value = jql_of(arg)
        if kind == 'filter':
            return self.get(f'{API}/filter/{value}')['jql']
        if kind == 'key':
            return f'key = {value}'
        return value

    def search(self, jql, fields=LISTED, expand=None, page=PAGE):
        """Every issue jql finds, page by page, with fields (Jira's ids of them, or
        '*all'), in the order jql says."""
        token = None
        while True:
            params = {'jql': jql, 'maxResults': page, 'fields': ','.join(fields)
                      if not isinstance(fields, str) else fields}
            if expand:
                params['expand'] = expand
            if token:
                params['nextPageToken'] = token
            found = self.get(f'{API}/search/jql', **params)
            yield from found.get('issues', [])
            token = found.get('nextPageToken')
            if found.get('isLast', True) or not token or not found.get('issues'):
                return

    def count(self, jql):
        """About how many issues jql finds: Jira counts them only approximately; and
        anonymously, a site that hides its issues counts none."""
        try:
            text = self._send(self._url(f'{API}/search/approximate-count'), 'POST',
                              {'jql': jql}, self._headers())
        except urllib.error.HTTPError as e:
            raise JiraError(f'{self.url} would not count {jql!r}: {_said(e)}') from e
        return int(json.loads(text).get('count', 0))

    def issue(self, key, fields='*all', expand='changelog,names'):
        """Issue key with fields, and with what expand asks for: by default its history
        (its first page: see changelog), and the names of its fields."""
        return self.get(f'{API}/issue/{key}', fields=fields, expand=expand)

    def _pages(self, path, items, page=PAGE, **params):
        out, start = [], 0
        while True:
            found = self.get(path, startAt=start, maxResults=page, **params)
            got = found.get(items, [])
            out += got
            start += len(got)
            total = found.get('total')
            if not got or found.get('isLast') or (total is not None and start >= total):
                return out

    def changelog(self, key):
        """Every change of issue key, oldest first: [{'id', 'author', 'created', 'items':
        [{'field', 'fieldId', 'fromString', 'toString', ...}]}]."""
        return self._pages(f'{API}/issue/{key}/changelog', 'values')

    def comments(self, key):
        """Every comment on issue key, oldest first: [{'id', 'author', 'body', 'created',
        'updated', 'visibility'?}]."""
        return self._pages(f'{API}/issue/{key}/comment', 'comments', orderBy='created')

    def remote_links(self, key):
        """The links to other sites issue key has (such as to the PRs of its fix):
        [{'object': {'url', 'title'}, 'application'?, 'relationship'?}]."""
        return self.get(f'{API}/issue/{key}/remotelink')

    def fields(self):
        """Every field the site has: [{'id', 'name', 'custom', 'schema': {'type',
        'items'?, 'custom'?}}]."""
        return self.get(f'{API}/field')

    def statuses(self):
        return self.get(f'{API}/status')

    def priorities(self):
        return self.get(f'{API}/priority')

    def issue_types(self):
        return self.get(f'{API}/issuetype')

    def transitions(self, key):
        """The transitions issue key can take now: [{'id', 'name', 'to': {'id', 'name'}}]."""
        return self.get(f'{API}/issue/{key}/transitions')['transitions']

    def assignable(self, key, query=''):
        """The people issue key can be assigned to whose names begin with query:
        [{'accountId', 'displayName', 'active'}]."""
        return self.get(f'{API}/user/assignable/search', issueKey=key, query=query,
                        maxResults=50)

    # Changing: only once a person has seen what is sent and said yes.

    def transition_to(self, key, status):
        """The transition that moves issue key to status (its name or id), now; None if
        no transition does."""
        for t in self.transitions(key):
            to = t.get('to') or {}
            if status in (to.get('name'), str(to.get('id'))):
                return t
        return None

    def transition(self, key, status):
        """Move issue key to status, by the transition that goes there."""
        found = self.transition_to(key, status)
        if not found:
            raise JiraError(f'{key} cannot move to {status} from where it is now: no '
                            'transition goes there')
        return self.post(f'{API}/issue/{key}/transitions', {'transition': {'id': found['id']}})

    def edit(self, key, fields=None, update=None):
        """Set issue key's fields ({field id: value, as Jira takes it}) and make the
        changes of update ({field id: [{'add': ...}, {'remove': ...}]})."""
        body = {}
        if fields:
            body['fields'] = fields
        if update:
            body['update'] = update
        return self.put(f'{API}/issue/{key}', body)

    def comment(self, key, body):
        """Comment on issue key: body is Jira's wiki markup."""
        return self.post(f'{API}/issue/{key}/comment', {'body': body})

    def assign(self, key, account):
        """Assign issue key to account (an accountId), or to nobody if it is None."""
        return self.put(f'{API}/issue/{key}/assignee', {'accountId': account})
