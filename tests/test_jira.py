"""A Jira, read and changed as bug_scrub reads and changes a tracker: its REST API
(triage_core.jira), each issue in the shape a Redmine gives one (bug_scrub.jira), its
snapshot, and an update sent as Jira takes it. Nothing here reaches a real Jira: the
site is a fake one, which answers from what each test gives it."""

import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
import urllib.parse

from triage_core import jira as jira_api
from triage_core import tree

from bug_scrub import jira, profile, snapshot, scrub, update

SITE = 'https://example.atlassian.net'
KEY = {'email': 'someone@example.com', 'token': 't0ken'}
ALEX = {'accountId': '5b10ac8d82e05b22cc7d4ef5', 'displayName': 'Alex Example'}
SAM = {'accountId': '712020:0fa1c2d3', 'displayName': 'Sam Example'}


def history(n, when, *items, who=SAM):
    return {'id': str(n), 'author': who, 'created': when, 'items': list(items)}


def change(field, old, new):
    return {'field': field, 'fieldtype': 'jira', 'fromString': old, 'toString': new}


def raw_issue(key='PROJ-12', status='New', assignee=None, labels=(), histories=(),
              comments=(), links=(), **more):
    """An issue as Jira's REST API (version 2) gives one, with the names of its fields."""
    fields = {
        'summary': 'OSD crashes in PeeringState', 'description': 'It crashed.\n{code}x{code}',
        'issuetype': {'id': '1', 'name': 'Bug'},
        'status': {'id': '10001', 'name': status},
        'priority': {'id': '3', 'name': 'Major'},
        'project': {'id': '10000', 'key': key.split('-')[0], 'name': 'A Project'},
        'reporter': ALEX, 'assignee': assignee,
        'created': '2026-11-20T10:00:00.000-0600', 'updated': '2026-11-30T09:30:00.000+0000',
        'resolutiondate': None, 'labels': list(labels),
        'components': [{'id': '1', 'name': 'RADOS'}],
        'fixVersions': [{'id': '7', 'name': '9.2'}],
        'customfield_10100': {'value': '9.2', 'id': '1'},
        'customfield_10200': None,
        'customfield_10300': [{'value': 'x86_64'}, {'value': 'aarch64'}],
        'issuelinks': list(links),
        'subtasks': [], 'attachment': [],
        'comment': {'comments': list(comments), 'total': len(comments), 'maxResults': 50},
        'watches': {'watchCount': 3},
    }
    fields.update(more)
    return {'id': '40012', 'key': key, 'fields': fields,
            'changelog': {'histories': list(histories), 'total': len(histories),
                          'maxResults': 100},
            'names': {'customfield_10100': 'Target Version', 'customfield_10200': 'Empty',
                      'customfield_10300': 'Architectures', 'components': 'Components',
                      'fixVersions': 'Fix versions'}}


class FakeJira:
    """A Jira site: answers GETs from routes ({path: what it says, or a function of the
    query}), and keeps what is sent."""

    def __init__(self, routes=None):
        self.routes, self.sent, self.asked = dict(routes or {}), [], []

    def get(self, url, headers):
        parsed = urllib.parse.urlparse(url)
        path = parsed.path.lstrip('/')
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        self.asked.append((path, query, headers))
        if path not in self.routes:
            raise urllib.error.HTTPError(url, 404, 'Not Found', {}, io.BytesIO(
                b'{"errorMessages": ["Issue does not exist or you do not have permission to '
                b'see it."], "errors": {}}'))
        found = self.routes[path]
        return json.dumps(found(query) if callable(found) else found)

    def send(self, url, method, body, headers):
        self.sent.append((method, urllib.parse.urlparse(url).path.lstrip('/'), body, headers))
        if url.endswith('approximate-count'):
            return json.dumps({'count': 32})
        return ''

    def jira(self, key=KEY):
        return jira_api.Jira(SITE, key, get=self.get, send=self.send)


class TestTheKey(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def key(self, path=None, environ=None, site=SITE):
        return jira_api.jira_key(site, path, {} if environ is None else environ,
                                 email=lambda: 'me@work.example')

    def test_the_token_alone_in_a_file_as_other_keys_are(self):
        path = os.path.join(self.dir, 'key')
        with open(path, 'w') as f:
            f.write('ATATT3xFf=0123\n')
        # The email is git's, unless JIRA_EMAIL says.
        self.assertEqual(self.key(path), {'email': 'me@work.example', 'token': 'ATATT3xFf=0123'})
        self.assertEqual(self.key(path, {'JIRA_EMAIL': 'a@b'})['email'], 'a@b')
        self.assertIsNone(self.key(os.path.join(self.dir, 'none')))
        self.assertTrue(jira_api.KEY_FILE.endswith('.jira_api_key'))

    def test_from_the_environment(self):
        self.assertEqual(self.key(environ={'JIRA_API_TOKEN': ' t \n', 'JIRA_EMAIL': 'a@b'}),
                         {'email': 'a@b', 'token': 't'})
        self.assertEqual(self.key(os.path.join(self.dir, 'none'), {'JIRA_API_TOKEN': 't'}),
                         {'email': 'me@work.example', 'token': 't'})

    def test_or_json_for_each_site(self):
        path = os.path.join(self.dir, 'key')
        with open(path, 'w') as f:
            json.dump({'example.atlassian.net': {'email': 'a@b', 'token': 'one'},
                       'other.atlassian.net': {'token': 'two'}}, f)
        self.assertEqual(self.key(path), {'email': 'a@b', 'token': 'one'})
        self.assertEqual(self.key(path, site='https://other.atlassian.net/'),
                         {'email': 'me@work.example', 'token': 'two'})
        # A Data Center's personal access token: no email, and Bearer.
        with open(path, 'w') as f:
            json.dump({'email': '', 'token': 'pat'}, f)
        self.assertEqual(self.key(path), {'email': '', 'token': 'pat'})

    def test_basic_on_the_cloud_bearer_on_a_data_center(self):
        self.assertEqual(jira_api.authorization({'email': 'a@b', 'token': 't'}), 'Basic YUBiOnQ=')
        self.assertEqual(jira_api.authorization({'email': '', 'token': 't'}), 'Bearer t')


class TestTheList(unittest.TestCase):

    def test_what_a_pasted_url_names(self):
        jql = '((project = PROJ AND status != Closed) AND key in (PROJ-1,PROJ-12))'
        url = f'{SITE}/issues/?jql=' + urllib.parse.quote_plus(jql)
        self.assertEqual(jira_api.jql_of(url), ('jql', jql))
        self.assertEqual(jira_api.jql_of(f'{SITE}/issues/?filter=10423'), ('filter', '10423'))
        self.assertEqual(jira_api.jql_of(f'{SITE}/browse/PROJ-12'), ('key', 'PROJ-12'))
        self.assertEqual(jira_api.jql_of(' project = PROJ '), ('jql', 'project = PROJ'))
        with self.assertRaises(ValueError):
            jira_api.jql_of(f'{SITE}/jira/your-work')

    def test_a_saved_filter_is_asked_its_jql(self):
        site = FakeJira({'rest/api/2/filter/10423': {'jql': 'project = PROJ'}})
        self.assertEqual(site.jira().jql(f'{SITE}/issues/?filter=10423'), 'project = PROJ')

    def test_searched_page_by_page(self):
        pages = {None: {'issues': [raw_issue('PROJ-1')], 'nextPageToken': 'p2', 'isLast': False},
                 'p2': {'issues': [raw_issue('PROJ-2')], 'isLast': True}}
        site = FakeJira({'rest/api/2/search/jql': lambda q: pages[q.get('nextPageToken')]})
        found = list(site.jira().search('project = PROJ'))
        self.assertEqual([i['key'] for i in found], ['PROJ-1', 'PROJ-2'])
        path, query, headers = site.asked[0]
        self.assertEqual(query['jql'], 'project = PROJ')
        self.assertIn('summary', query['fields'])
        self.assertTrue(headers['Authorization'].startswith('Basic '))

    def test_counted(self):
        site = FakeJira()
        self.assertEqual(site.jira().count('project = PROJ'), 32)
        self.assertEqual(site.sent[0][:3], ('POST', 'rest/api/2/search/approximate-count',
                                            {'jql': 'project = PROJ'}))

    def test_what_jira_says_when_it_will_not(self):
        with self.assertRaisesRegex(jira_api.JiraError, 'HTTP 404: Issue does not exist'):
            FakeJira().jira().issue('PROJ-404')

    def test_nothing_changed_without_a_key(self):
        site = FakeJira()
        with self.assertRaisesRegex(jira_api.JiraError, 'no Jira key'):
            site.jira(None).comment('PROJ-12', 'hello')
        self.assertEqual(site.sent, [])


class TestAnIssue(unittest.TestCase):
    """A Jira's issue, in the shape a Redmine gives one."""

    def test_its_fields(self):
        i = jira.as_issue(raw_issue(assignee=SAM, labels=['rados', 'scrubbed-2026-11-25']))
        self.assertEqual((i['id'], i['subject'], i['status']['name'], i['priority']['name'],
                          i['tracker']['name']),
                         ('PROJ-12', 'OSD crashes in PeeringState', 'New', 'Major', 'Bug'))
        self.assertEqual(i['author'], {'id': ALEX['accountId'], 'name': 'Alex Example'})
        self.assertEqual(i['assigned_to']['name'], 'Sam Example')
        # In UTC, as a Redmine gives its times.
        self.assertEqual(i['created_on'], '2026-11-20T16:00:00Z')
        self.assertEqual(i['updated_on'], '2026-11-30T09:30:00Z')
        self.assertEqual(i['labels'], ['rados', 'scrubbed-2026-11-25'])
        # The fields that have a value, by their names; not those said otherwise.
        self.assertEqual([(f['name'], f['value']) for f in i['custom_fields']],
                         [('Architectures', ['x86_64', 'aarch64']), ('Components', ['RADOS']),
                          ('Fix versions', ['9.2']), ('Target Version', '9.2')])
        kept = jira.as_issue(raw_issue(), keep={'Target Version'})
        self.assertEqual([f['name'] for f in kept['custom_fields']], ['Target Version'])
        self.assertIsNone(jira.as_issue(raw_issue())['assigned_to'])

    def test_its_history_and_comments_in_turn(self):
        i = jira.as_issue(raw_issue(
            histories=[history(1, '2026-11-21T10:00:00.000+0000', change('status', 'New', 'ASSIGNED')),
                       history(2, '2026-11-25T10:00:00.000+0000',
                               change('labels', 'rados', 'rados scrubbed-2026-11-25'))],
            comments=[{'id': '9', 'author': ALEX, 'created': '2026-11-22T10:00:00.000+0000',
                       'body': 'Seen again in a QA run.'},
                      {'id': '10', 'author': SAM, 'created': '2026-11-23T10:00:00.000+0000',
                       'body': 'Only for us.', 'visibility': {'type': 'group', 'value': 'devs'}}]))
        self.assertEqual([j['id'] for j in i['journals']], ['h1', 'c9', 'c10', 'h2'])
        self.assertEqual(i['journals'][0]['details'],
                         [{'property': 'jira', 'name': 'status', 'old_value': 'New',
                           'new_value': 'ASSIGNED'}])
        self.assertEqual(i['journals'][2]['notes'], '(visible to devs only)\nOnly for us.')
        # A change of its labels is of its tags, as the scrub tags what it scrubbed.
        self.assertEqual(i['journals'][3]['details'][0],
                         {'property': 'attr', 'name': 'tag_list', 'old_value': 'rados',
                          'new_value': 'rados, scrubbed-2026-11-25'})

    def test_its_links(self):
        dup = {'type': {'name': 'Duplicate', 'inward': 'is duplicated by',
                        'outward': 'duplicates'}, 'outwardIssue': {'key': 'PROJ-3'}}
        by = {'type': {'name': 'Duplicate', 'inward': 'is duplicated by',
                       'outward': 'duplicates'}, 'inwardIssue': {'key': 'PROJ-40'}}
        rel = {'type': {'name': 'Relates', 'inward': 'relates to', 'outward': 'relates to'},
               'outwardIssue': {'key': 'OTHER-5'}}
        i = jira.as_issue(raw_issue(links=[dup, by, rel]),
                          remote=[{'object': {'url': 'https://github.com/ceph/ceph/pull/72259',
                                              'title': 'osd: fix the crash'}}])
        self.assertEqual(i['relations'], [
            {'issue_id': 'PROJ-12', 'issue_to_id': 'PROJ-3', 'relation_type': 'duplicates'},
            {'issue_id': 'PROJ-40', 'issue_to_id': 'PROJ-12', 'relation_type': 'duplicates'},
            {'issue_id': 'PROJ-12', 'issue_to_id': 'OTHER-5', 'relation_type': 'relates'}])
        self.assertEqual(i['links'], [{'url': 'https://github.com/ceph/ceph/pull/72259',
                                       'title': 'osd: fix the crash'}])

    def test_a_value_of_each_kind_as_text(self):
        self.assertEqual(jira.text_of({'value': 'Linux', 'child': {'value': 'RHEL'}}),
                         'Linux / RHEL')
        self.assertEqual(jira.text_of({'type': 'doc', 'content': [
            {'type': 'paragraph', 'content': [{'type': 'text', 'text': 'one'}]},
            {'type': 'paragraph', 'content': [{'type': 'text', 'text': 'two'}]}]}), 'one\ntwo')
        self.assertEqual(jira.text_of([None, {'name': 'v'}, 3]), ['v', '3'])
        self.assertEqual(jira.text_of(True), 'yes')


class TestItsSnapshot(unittest.TestCase):
    """A Jira's issue, snapshot as tracker.ceph.com's are, for the tree to read."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def take(self, raw, remote=()):
        issue = jira.as_issue(raw, remote=remote)
        names = {'status': {}, 'priority': {}, 'tracker': {}}
        return snapshot.read(snapshot.write(self.dir, issue, {}, names,
                                            taken='2026-12-03T10:00:00Z'))

    def test_read_as_a_redmine_s(self):
        found, files = self.take(raw_issue(labels=['scrubbed-2026-11-25']), remote=[
            {'object': {'url': 'https://github.com/ceph/ceph/pull/72259', 'title': 'osd: fix'}}])
        self.assertEqual((found.id, found.status, found.priority, found.assigned),
                         ('PROJ-12', 'New', 'Major', 'nobody'))
        self.assertEqual(found.path.split('/')[0], 'PROJ-12')
        lines = list(files.lines(snapshot.MAIN))
        self.assertIn('Target Version: 9.2', lines)
        self.assertIn('Architectures: x86_64, aarch64', lines)
        self.assertIn('Tags: scrubbed-2026-11-25', lines)
        self.assertIn('link: osd: fix https://github.com/ceph/ceph/pull/72259', lines)

    def test_a_remote_link_to_a_pr_is_read_as_one_linked(self):
        issue = jira.as_issue(raw_issue(), remote=[
            {'object': {'url': 'https://github.com/ceph/ceph/pull/72259', 'title': 'osd: fix'}}])
        self.assertEqual(snapshot.linked_prs(issue), [(72259, snapshot.MAIN)])

    def test_a_pr_a_field_links_to_is_read_as_one_linked(self):
        issue = jira.as_issue(raw_issue(customfield_10200='https://github.com/ceph/ceph/pull/70878'))
        self.assertEqual(snapshot.linked_prs(issue), [(70878, snapshot.MAIN)])

    def test_the_last_scrub_from_its_labels(self):
        issues = [jira.as_issue(raw_issue(f'PROJ-{n}', histories=[history(
            1, '2026-11-25T10:00:00.000+0000', change('labels', '', 'scrubbed-2026-11-25'))]))
            for n in range(3)]
        self.assertEqual(scrub.last_scrub(issues, '2026-12-03', people={})[0], '2026-11-25')

    def test_shown_by_its_key(self):
        self.assertEqual(snapshot.label('PROJ-12'), 'PROJ-12')
        self.assertEqual(snapshot.label(83417), '#83417')
        self.assertEqual(snapshot.issue_id('#83417'), 83417)
        self.assertEqual(snapshot.issue_id('PROJ-12'), 'PROJ-12')


FIELDS = [{'id': 'summary', 'name': 'Summary', 'schema': {'type': 'string'}},
          {'id': 'customfield_10100', 'name': 'Target Version', 'schema': {'type': 'option'}},
          {'id': 'customfield_10300', 'name': 'Architectures',
           'schema': {'type': 'array', 'items': 'option'}},
          {'id': 'fixVersions', 'name': 'Fix versions',
           'schema': {'type': 'array', 'items': 'version'}},
          {'id': 'customfield_10400', 'name': 'Reviewer', 'schema': {'type': 'user'}}]
TRANSITIONS = {'transitions': [{'id': '21', 'name': 'Assign', 'to': {'id': '10002',
                                                                    'name': 'ASSIGNED'}},
                               {'id': '31', 'name': 'Close', 'to': {'id': '6', 'name': 'Closed'}}]}


class TestAnUpdate(unittest.TestCase):
    """An update, made as Redmine takes it, sent as Jira takes it, once it was shown."""

    def setUp(self):
        self.site = FakeJira({'rest/api/2/field': FIELDS,
                              'rest/api/2/issue/PROJ-12/transitions': TRANSITIONS,
                              'rest/api/2/issue/PROJ-12': {'fields': {'labels': ['rados']}}})
        self.tracker = jira.JiraTracker(self.site.jira())

    def test_each_change_as_jira_takes_it(self):
        fields = {'status_id': 10002, 'priority_id': 2, 'assigned_to_id': SAM['accountId'],
                  'custom_fields': [{'id': 'customfield_10100', 'value': '9.2'},
                                    {'id': 'customfield_10300', 'value': ['x86_64']},
                                    {'id': 'fixVersions', 'value': '9.2, 9.3'}],
                  'tag_list': 'rados, scrubbed-2026-12-03',
                  'notes': 'Bug scrub: PR is waiting for review.', 'suppress_mail': '1'}
        self.assertEqual(self.tracker.plan('PROJ-12', fields), [
            ('PUT', 'rest/api/2/issue/PROJ-12', {'fields': {
                'priority': {'id': '2'}, 'customfield_10100': {'value': '9.2'},
                'customfield_10300': [{'value': 'x86_64'}],
                'fixVersions': [{'name': '9.2'}, {'name': '9.3'}],
                'labels': ['rados', 'scrubbed-2026-12-03']}}),
            ('PUT', 'rest/api/2/issue/PROJ-12/assignee', {'accountId': SAM['accountId']}),
            ('POST', 'rest/api/2/issue/PROJ-12/transitions',
             {'transition': {'id': '21'}, '_to': 'ASSIGNED'}),
            ('POST', 'rest/api/2/issue/PROJ-12/comment',
             {'body': 'Bug scrub: PR is waiting for review.'})])
        shown = self.tracker.sending('PROJ-12', fields)
        self.assertIn(f'POST {SITE}/rest/api/2/issue/PROJ-12/transitions (to ASSIGNED): '
                      '{"transition": {"id": "21"}}', shown)
        self.assertIn('mails', shown[-1])
        # Showing it sent nothing.
        self.assertEqual(self.site.sent, [])
        self.tracker.update('PROJ-12', fields)
        self.assertEqual([(m, p) for m, p, _, _ in self.site.sent], [
            ('PUT', 'rest/api/2/issue/PROJ-12'), ('PUT', 'rest/api/2/issue/PROJ-12/assignee'),
            ('POST', 'rest/api/2/issue/PROJ-12/transitions'),
            ('POST', 'rest/api/2/issue/PROJ-12/comment')])
        self.assertEqual(self.site.sent[2][2], {'transition': {'id': '21'}})

    def test_assigned_to_nobody(self):
        self.assertEqual(self.tracker.plan('PROJ-12', {'assigned_to_id': ''}),
                         [('PUT', 'rest/api/2/issue/PROJ-12/assignee', {'accountId': None})])

    def test_what_it_does_not_send(self):
        for fields, said in (({'status_id': 99}, 'no transition goes there'),
                             ({'tracker_id': 2}, 'tracker is not set from here'),
                             ({'custom_fields': [{'id': 'customfield_10400', 'value': 'Sam'}]},
                              'Reviewer is a field of type user'),
                             ({'custom_fields': [{'id': 'customfield_99', 'value': 'x'}]},
                              'has no field customfield_99')):
            with self.assertRaisesRegex(ValueError, said):
                self.tracker.plan('PROJ-12', fields)
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            self.tracker.sending('PROJ-12', {}, duplicate='PROJ-3')
        self.assertEqual(self.site.sent, [])

    def test_its_tags_now_and_who_has_one(self):
        self.assertEqual(self.tracker.tags('PROJ-12'), ['rados'])
        self.site.routes['rest/api/2/search/jql'] = lambda q: {
            'issues': [{'key': 'PROJ-1', 'fields': {}}] if 'scrubbed-2026-12-03' in q['jql']
            and 'statusCategory != Done' in q['jql'] else [], 'isLast': True}
        self.assertEqual(self.tracker.tagged('scrubbed-2026-12-03'), ['PROJ-1'])

    def test_update_payload_of_a_jira_s_names(self):
        u = update.Update('PROJ-12', status='ASSIGNED', assignee='Sam Example',
                          notes='Bug scrub: hello')
        names = {'status': {10002: 'ASSIGNED'}, 'priority': {}, 'tracker': {}}
        fields, _ = update.payload(u, names, {SAM['accountId']: 'Sam Example'}, {})
        self.assertEqual(fields, {'status_id': 10002, 'assigned_to_id': SAM['accountId'],
                                  'notes': 'Bug scrub: hello'})

    def test_the_whole_issue_read(self):
        histories = [history(n, f'2026-11-2{n}T10:00:00.000+0000',
                             change('status', 'New', 'ASSIGNED')) for n in range(1, 4)]
        raw = raw_issue(histories=histories[:1])
        raw['changelog']['total'] = 3
        self.site.routes.update({
            'rest/api/2/issue/PROJ-12': raw,
            'rest/api/2/issue/PROJ-12/changelog': {'values': histories, 'total': 3,
                                                   'isLast': True},
            'rest/api/2/issue/PROJ-12/remotelink': []})
        i = self.tracker.issue('PROJ-12')
        self.assertEqual([j['id'] for j in i['journals']], ['h1', 'h2', 'h3'])
        query = [q for p, q, _ in self.site.asked if p == 'rest/api/2/issue/PROJ-12'][-1]
        self.assertEqual(query['expand'], 'changelog,names')


def finding(where, says, **facts):
    """A conclusive Finding that ended at where, saying says, with facts."""
    path = where.split('/')
    step = tree.Step(path[0], 'Q?', path[-1], says, [], 'done')
    return tree.Finding(path=path, steps=[step], facts=facts, conclusive=True)


class TestWhatANodeAsks(unittest.TestCase):
    """A node's answer can ask for fields, a status and a comment of its own, as a
    site's process sets them: Target Version moved to the next release, say."""

    def result(self, **findings):
        issue = snapshot.Issue('PROJ-12', 'x', status='NEW', priority='Major')
        return scrub.Result(issue, {check.replace('root', ''): f
                                    for check, f in findings.items()})

    def test_fields_status_and_comment_asked_for(self):
        r = self.result(root=finding(
            'release/retarget', 'It waits for Sam\'s answer: move it to 5.1z3',
            action='retarget', fields={'Target Version': '5.1z3', 'Fix versions': '5.1z3'},
            comment='Still waiting for Sam\'s answer; moving out to 5.1z3.'),
            fields=finding('fields/pr-up', 'PR 12345 is up: it is POST', action='set-status',
                           status='POST'))
        u = update.propose(r)
        self.assertEqual(u.action, 'retarget')
        self.assertEqual(u.fields, {'Target Version': '5.1z3', 'Fix versions': '5.1z3'})
        self.assertEqual(u.status, 'POST')
        self.assertEqual(u.notes, 'Still waiting for Sam\'s answer; moving out to 5.1z3.')
        self.assertEqual(u.why['Target Version'], 'It waits for Sam\'s answer: move it to 5.1z3')
        self.assertEqual(u.why['status'], 'PR 12345 is up: it is POST')
        shown = update.describe(u, why=True)
        self.assertIn('Target Version: -> 5.1z3', shown)
        self.assertIn('Status: -> POST', shown)

    def test_where_its_pr_is_is_added_to_its_own_comment(self):
        r = self.result(root=finding('release/retarget', 'Not ready: move it to 5.1z3',
                                     action='retarget', comment='Moving out to 5.1z3.'),
                        pr=finding('pr/in-review', 'PR 12345 is waiting for review',
                                   action='note-pr', comment='PR is waiting for review.'))
        u = update.propose(r)
        self.assertEqual(u.notes, 'Moving out to 5.1z3.\nPR is waiting for review.')
        self.assertEqual(u.why['comment'],
                         'Not ready: move it to 5.1z3; PR 12345 is waiting for review')

    def test_its_own_words_in_place_of_the_scrub_s(self):
        r = self.result(root=finding('need-info/no-answer', 'No answer in 35 days',
                                     action='ping-or-close', comment='Any news, Sam?'))
        self.assertEqual(update.propose(r).notes, 'Any news, Sam?')
        r = self.result(root=finding('need-info/no-answer', 'No answer in 35 days',
                                     action='ping-or-close'))
        self.assertEqual(update.propose(r).notes, 'Bug scrub: No answer in 35 days')

    def test_a_release_blocker_to_decide_needs_a_person_now(self):
        r = self.result(root=finding('blocker-proposed', 'Proposed as a blocker',
                                     action='decide-blocker'))
        self.assertEqual(r.action, 'decide-blocker')
        self.assertLess(scrub.RANK['decide-blocker'], scrub.RANK['bump'])

    def test_what_its_list_says_is_in_its_snapshot(self):
        where = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, where)
        names = {'status': {}, 'priority': {}, 'tracker': {}}
        _, files = snapshot.read(snapshot.write(
            where, jira.as_issue(raw_issue()), {}, names, taken='2026-12-03T10:00:00Z',
            context={'about': {'release of the list': '5.1z2'}}))
        lines = list(files.lines(snapshot.MAIN))
        self.assertEqual(lines[-2:], ['release of the list: 5.1z2',
                                      'snapshot: 2026-12-03T10:00:00Z'])

    def test_a_field_it_has_no_value_in_can_be_set(self):
        where = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, where)
        names = {'status': {}, 'priority': {}, 'tracker': {}}
        path = snapshot.write(where, jira.as_issue(raw_issue()), {}, names,
                              taken='2026-12-03T10:00:00Z')
        r = scrub.Result(snapshot.read(path)[0], {}, path)
        self.assertEqual(update.custom_fields(r)['Empty'], 'customfield_10200')
        self.assertEqual(update.custom_fields(r)['Target Version'], 'customfield_10100')
        self.assertNotIn('Empty', [line.partition(':')[0] for line in
                                   snapshot.read(path)[1].lines(snapshot.MAIN)])


class TestAProfile(unittest.TestCase):
    """A Jira's priorities and statuses, in place of tracker.ceph.com's."""

    def setUp(self):
        self.before = profile.use(profile.Profile(
            priorities=('Blocker', 'Critical', 'Major', 'Normal', 'Minor'), urgent='Critical',
            statuses={'new': 'New', 'triaged': 'ASSIGNED', 'review': 'POST',
                      'resolved': 'Closed', 'info': 'Need Info'}))
        self.addCleanup(profile.use, self.before)

    def test_priorities_stepped_and_pressing(self):
        self.assertEqual(update.step('Major', -1), 'Normal')
        self.assertEqual(update.step('Major', 1), 'Critical')
        self.assertTrue(profile.current.pressing('Blocker'))
        self.assertFalse(profile.current.pressing('Major'))
        self.assertEqual(profile.current.unowned(), ('New', 'ASSIGNED'))

    def test_statuses_proposed_by_what_they_mean(self):
        self.assertEqual(update.status_of('new/assigned'), 'ASSIGNED')
        self.assertEqual(update.status_of('triaged/pr-open'), 'POST')
        # A meaning it does not have is a status the scrub never proposes.
        self.assertEqual(profile.current.status('backport'), '')


if __name__ == '__main__':
    unittest.main()
