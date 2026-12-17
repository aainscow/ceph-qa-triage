"""bug_scrub, and the parts of triage_core it is the first to use: the evidence of a
directory, the tracker's lists, snapshots of issues, its tree's nodes, and feature
requests."""

import argparse
import contextlib
import datetime
import io
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import unittest
from unittest import mock

import yaml

import example
import triage_core.screen
from triage_core import learned, places, requests, tree, web
from triage_core.evidence import Directory, Hit

from bug_scrub import (answers, developers, judge, learn, profile, screen, scrub, signature,
                       sightings, snapshot, summary, tags, update)
from bug_scrub.tree import core

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIBRARY = example.SCRUB_LIBRARY
TAKEN = '2026-11-25T00:00:00Z'
NAMES = {'status': {1: 'New', 2: 'In Progress', 11: 'Need More Info', 13: 'Fix Under Review',
                    18: 'Triaged'},
         'tracker': {1: 'Bug', 2: 'Feature'}, 'priority': {4: 'Normal', 6: 'Urgent'}}
RUN = 'someone-2026-11-20_10:00:00-rados-main-distro-default-trial'


def issue(status='New', kind='Bug', assigned=None, prs='', description='', journals=(),
          subject='osd: an assert in recovery', number=1000, backport='squid', tags=''):
    return {'id': number, 'subject': subject, 'project': {'id': 36, 'name': 'RADOS'},
            'tracker': {'id': 1, 'name': kind}, 'status': {'id': 1, 'name': status},
            'priority': {'id': 4, 'name': 'Normal'}, 'author': {'id': 1, 'name': 'A Reporter'},
            'assigned_to': {'id': 2, 'name': assigned} if assigned else None,
            'created_on': '2026-10-01T10:00:00Z', 'updated_on': '2026-11-20T10:00:00Z',
            'description': description, 'relations': [], 'journals': list(journals),
            'custom_fields': [{'id': 21, 'name': 'Pull request ID', 'value': prs},
                              {'id': 2, 'name': 'Backport', 'value': backport},
                              {'id': 31, 'name': 'Tags (freeform)', 'value': tags}]}


def pull(number, state='open', updated='2026-11-20T00:00:00Z', merged='', closed='',
         body='Fixes: https://tracker.ceph.com/issues/1000', **more):
    return dict({'number': number, 'title': f'osd: fix {number}', 'state': state, 'draft': False,
                 'author': 'a-dev', 'base': 'main', 'created': '2026-10-02T00:00:00Z',
                 'updated': updated, 'merged': merged, 'closed': closed, 'labels': ['core'],
                 'merge_commit': '', 'body': body}, **more)


def entry(who, when, notes='', status=None):
    details = [{'property': 'attr', 'name': 'status_id', 'old_value': str(status[0]),
                'new_value': str(status[1])}] if status else []
    return {'id': 1, 'user': {'id': 3, 'name': who}, 'created_on': when, 'notes': notes,
            'details': details}


def first(r):
    """What the answer to the first question, what the issue needs first, says to do."""
    return r.finding.facts.get('action') if r.finding.conclusive else 'undecided'


class TestEvidence(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='bug_scrub-evidence-')
        self.addCleanup(shutil.rmtree, self.root)
        os.makedirs(os.path.join(self.root, 'pr', '7'))
        with open(os.path.join(self.root, 'issue.txt'), 'w') as f:
            f.write('status: New\npriority: High\nstatus: New again\n')
        with open(os.path.join(self.root, 'pr', '7', 'pr.txt'), 'w') as f:
            f.write('state: open\n')
        self.files = Directory(self.root)

    def test_reads_files_by_glob(self):
        self.assertEqual([rel for rel, _ in self.files.glob('*')], ['issue.txt'])
        self.assertEqual([rel for rel, _ in self.files.glob('pr/*/pr.txt')], ['pr/7/pr.txt'])
        self.assertEqual(self.files.search('pr/*/pr.txt', re.compile('state')),
                         [Hit('pr/7/pr.txt', 1, 'state: open')])
        self.assertEqual(self.files.search('issue.txt', re.compile('^status'), max_hits=1),
                         [Hit('issue.txt', 1, 'status: New')])
        self.assertEqual(self.files.tail('issue.txt', 1), [Hit('issue.txt', 3, 'status: New again')])
        self.assertEqual([h.line for h in self.files.between('issue.txt', 2, 3)], [2, 3])

    def test_scans_landmarks_in_one_pass(self):
        marks = self.files.scan('issue.txt', {'status': ('^status: ', ['status: ']),
                                              'none': ('^nothing', ['nothing'])}, 1, 1)
        self.assertEqual(marks['status'][0], 2)
        self.assertEqual([h.line for h in marks['status'][1]], [1, 3])
        self.assertNotIn('none', marks)

    def test_reads_nothing_outside_its_directory(self):
        with self.assertRaises(ValueError):
            list(self.files.lines('../outside'))


class TestTracker(unittest.TestCase):
    def test_a_list_is_its_page_s_url_or_query(self):
        tracker = web.Tracker()
        self.assertEqual(tracker.query('https://tracker.ceph.com/projects/rados/issues?'
                                       'set_filter=1&f%5B%5D=status_id'),
                         ('projects/rados/issues.json', 'set_filter=1&f%5B%5D=status_id'))
        self.assertEqual(tracker.query('?status_id=1'), ('issues.json', 'status_id=1'))
        self.assertEqual(tracker.query('status_id=1&f%5B%5D=x'), ('issues.json', 'status_id=1&f%5B%5D=x'))
        # A path with no site keeps its project, as answers.query's does.
        self.assertEqual(tracker.query('projects/rados/issues?set_filter=1'),
                         ('projects/rados/issues.json', 'set_filter=1'))
        self.assertEqual(tracker.query('projects/rados/issues.json?set_filter=1'),
                         ('projects/rados/issues.json', 'set_filter=1'))
        self.assertEqual(tracker.query('issues.json?status_id=1'), ('issues.json', 'status_id=1'))
        with self.assertRaises(ValueError):
            tracker.query('https://tracker.ceph.com/issues/80327')

    def test_reads_every_page(self):
        pages = {0: [{'id': 1}, {'id': 2}], 2: [{'id': 3}]}

        def get(url, headers):
            offset = int(re.search(r'offset=(\d+)', url).group(1))
            return '{"issues": %s, "total_count": 3}' % str(pages.get(offset, [])).replace(
                "'", '"')
        tracker = web.Tracker(get=get)
        self.assertEqual([i['id'] for i in tracker.issues('?status_id=1', page=2)], [1, 2, 3])

    def test_an_issue_s_tags_are_its_page_s(self):
        link = ('<span class="tag-label-color"><a href="/projects/rados/issues?fields%5B%5D='
                'issue_tags&amp;set_filter=1&amp;values%5Bissue_tags%5D%5B%5D={0}">{0}</a></span>')
        page = (f'<div class="sidebar-tags"><h3>Tags</h3>{link.format("everyone-s")}</div>'
                '<div id="content"><a href="/issues/83026">#83026</a>'
                '<div class=" attribute"><div class="label">Tags:</div><div class="value">'
                f'{link.format("low-hanging-fruit")} {link.format("test-failure")}</div></div>')
        tracker = web.Tracker(get=lambda url, headers: page)
        # Its own, not the project's in the sidebar.
        self.assertEqual(tracker.tags(83026), ['low-hanging-fruit', 'test-failure'])
        self.assertEqual(web.tags_of(page.replace('low-hanging-fruit', 'x').split(
            '<div class=" attribute">')[0], 83026), [])
        # A page that is not the issue's, as a bot check's, says nothing of its tags.
        for answer in ('', '<html>challenge</html>'):
            with self.assertRaises(ValueError):
                web.Tracker(get=lambda url, headers, a=answer: a).tags(83026)
        asked = []

        def get(url, headers):
            asked.append(url)
            return '{"issues": [{"id": 7}], "total_count": 1}'
        self.assertEqual(web.Tracker(get=get).tagged('teuthology-top-10', 'rados'), [7])
        self.assertIn('projects/rados/issues.json?set_filter=1', asked[0])
        self.assertIn('v%5Bissue_tags%5D%5B%5D=teuthology-top-10', asked[0])


class TestSnapshot(unittest.TestCase):
    def setUp(self):
        self.cache = tempfile.mkdtemp(prefix='bug_scrub-snapshots-')
        self.addCleanup(shutil.rmtree, self.cache)

    def test_an_issue_as_text_files_a_line_a_field(self):
        journals = [entry('A Dev', '2026-10-05T00:00:00Z', 'Which version?', status=(1, 11))]
        where = snapshot.write(self.cache, issue(prs='72259', journals=journals),
                               {'72259': pull(72259)}, NAMES, TAKEN)
        found, files = snapshot.read(where)
        self.assertEqual((found.id, found.status, found.assigned), (1000, 'New', 'nobody'))
        self.assertEqual(found.path, f'1000/{os.path.basename(where)}')
        text = files.text('issue.txt').splitlines()
        self.assertIn('Pull request ID: 72259', text)
        self.assertEqual(text[-1], f'snapshot: {TAKEN}')
        self.assertEqual(files.text('history.txt').splitlines(), [
            '2026-10-05T00:00:00Z A Dev: status: New -> Need More Info',
            '2026-10-05T00:00:00Z A Dev: commented: Which version?'])
        self.assertIn('Which version?', files.text('journal/0001.md'))
        self.assertIn('state: open', files.text('pr/72259/pr.txt').splitlines())

    def test_the_same_issue_is_the_same_snapshot(self):
        one = snapshot.write(self.cache, issue(), {}, NAMES, TAKEN)
        self.assertEqual(snapshot.write(self.cache, issue(), {}, NAMES, '2027-01-01T00:00:00Z'),
                         one)
        with open(os.path.join(one, 'issue.txt')) as f:
            self.assertIn(f'snapshot: {TAKEN}', f.read())
        self.assertNotEqual(snapshot.write(self.cache, issue(status='Triaged'), {}, NAMES), one)
        self.assertNotEqual(snapshot.write(self.cache, issue(), {}, NAMES, TAKEN,
                                           {'since': '2026-11-18'}), one)

    def test_what_the_scrub_knew_besides_is_in_it(self):
        where = snapshot.write(self.cache, issue(), {}, NAMES, TAKEN, {
            'since': '2026-11-18T00:00:00Z', 'seen': [['2026-11-20T10:00:00Z', f'{RUN}/7', 'Jo']],
            'search': {'signatures': [['assert', 'x > y']], 'query': 'x > y',
                       'found': [{'id': 5, 'title': 'Bug #5 (New): x > y', 'description': 'z'}]}})
        files = Directory(where)
        self.assertIn('last scrub: 2026-11-18T00:00:00Z', files.text('issue.txt').splitlines())
        self.assertEqual(files.text('seen/qa_triage.txt'),
                         f'2026-11-20T10:00:00Z {RUN}/7: settled in this issue by Jo\n')
        self.assertEqual(files.text('related/search.txt').splitlines(), [
            'signature: assert: x > y', 'query: x > y', 'found: 5: Bug #5 (New): x > y',
            'excerpt: 5: z'])

    def test_its_tags_as_its_history_and_the_scrub_found_them(self):
        tagged = entry('A Dev', '2026-11-01T00:00:00Z')
        tagged['details'] = [{'property': 'attr', 'name': 'tag_list', 'old_value': '',
                              'new_value': 'test-failure, low-hanging-fruit'}]
        where = snapshot.write(self.cache, issue(journals=[tagged]), {}, NAMES, TAKEN,
                               {'tags': ['teuthology-top-10', 'test-failure']})
        self.assertIn('Tags: test-failure, low-hanging-fruit, teuthology-top-10',
                      Directory(where).text('issue.txt').splitlines())
        self.assertIn('Tags: ', Directory(snapshot.write(self.cache, issue(), {}, NAMES, TAKEN))
                      .text('issue.txt').splitlines())

    def test_an_issue_not_updated_lately_is_not_read_again(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        stamp = now.strftime('%Y-%m-%dT%H:%M:%SZ')
        old = dict(issue(), updated_on='2026-01-05T10:00:00Z')
        where = snapshot.write(self.cache, old, {}, NAMES, stamp,
                               {'seen': [], 'tags': ['data-integrity']})
        item = {'id': 1000, 'updated_on': old['updated_on']}
        self.assertEqual(scrub.reusable(self.cache, item, [], {'tags': ['data-integrity']}), where)
        # Not if what the scrub knows of it changed, nor if it was updated since.
        self.assertIsNone(scrub.reusable(self.cache, item, [], {'tags': []}))
        self.assertIsNone(scrub.reusable(self.cache, item, [['x', 'y', 'z']],
                                         {'tags': ['data-integrity']}))
        self.assertIsNone(scrub.reusable(self.cache, dict(item, updated_on='2026-01-06T00:00:00Z'),
                                         [], {'tags': ['data-integrity']}))
        # Nor if it was updated lately: its PRs and the last scrub matter to it then.
        recent = dict(issue(), updated_on=stamp)
        snapshot.write(self.cache, recent, {}, NAMES, stamp, {'seen': []})
        self.assertIsNone(scrub.reusable(self.cache, {'id': 1000, 'updated_on': stamp}, [], {}))
        counted = []

        class Counting:
            def count(self, arg):
                counted.append(arg)
                return 1
        made = (now - datetime.timedelta(days=2)).strftime('%Y-%m-%dT%H:%M:%SZ')
        listed = [{'id': 1, 'status': {'name': 'New'}, 'author': {'id': 5, 'name': 'Jo'},
                   'created_on': made},
                  {'id': 2, 'status': {'name': 'New'}, 'author': {'id': 5, 'name': 'Jo'},
                   'created_on': made},
                  {'id': 3, 'status': {'name': 'New'}, 'author': {'id': 6, 'name': 'Old'},
                   'created_on': '2025-01-01T00:00:00Z'}]
        self.assertEqual(scrub.reporters_of(Counting(), listed),
                         {1: {'name': 'Jo', 'issues': 1}, 2: {'name': 'Jo', 'issues': 1}})
        self.assertEqual(counted, ['issues.json?author_id=5&status_id=*'])

    def test_a_snapshot_is_used_again_only_as_of_the_same_last_scrub(self):
        old = dict(issue(), updated_on='2026-01-05T10:00:00Z')
        read = []

        class Listing:
            def issues(self, query):
                return [dict(old)]

            def issue(self, number, include=''):
                read.append(number)
                return dict(old)

            def search(self, words, limit=10):
                return []

        def scrubbed(since):
            return [scrub.since_of(r.where)
                    for r in scrub.scrub(Listing(), None, 'q', self.cache, NAMES, since=since)]
        self.assertEqual(scrubbed('2026-11-18T00:00:00Z'), ['2026-11-18T00:00:00Z'])
        self.assertEqual(scrubbed('2026-11-18T00:00:00Z'), ['2026-11-18T00:00:00Z'])
        self.assertEqual(read, [1000])
        # A walk from further back: what was seen or filed since is as of that day, so
        # the issue is read again, though it was not updated lately.
        self.assertEqual(scrubbed('2026-10-01T00:00:00Z'), ['2026-10-01T00:00:00Z'])
        self.assertEqual(read, [1000, 1000])

    def test_a_pr_github_could_not_give_is_said_so(self):
        where = snapshot.write(self.cache, issue(prs='5'), {'5': {'error': 'no answer'}}, NAMES)
        self.assertEqual(Directory(where).text('pr/5/error.txt'), 'no answer\n')


class TestSignature(unittest.TestCase):
    def test_what_tells_a_failure_apart(self):
        self.assertEqual(signature.signatures('FAILED ceph_assert(osd_weight.count(i.first))'),
                         [('assert', 'osd_weight.count(i.first)')])
        found = signature.signatures('ceph_abort_msg("unexpected error") in '
                                     'BlueStore::_txc_add_transaction')
        self.assertEqual(found, [('abort', 'unexpected error'),
                                 ('function', 'BlueStore::_txc_add_transaction')])
        # An abort's message is shared by many: the search adds the function.
        self.assertEqual(signature.query(found), 'unexpected error BlueStore::_txc_add_transaction')
        self.assertEqual(signature.query(signature.signatures(
            'mon-bind.sh: TEST_mon_client_connect fails')), 'TEST_mon_client_connect')
        self.assertFalse(signature.telling('!empty()'))
        self.assertFalse(signature.telling('current_best'))


class TestSightings(unittest.TestCase):
    def test_where_qa_triage_settled_jobs_in_each_issue(self):
        library = tempfile.mkdtemp(prefix='bug_scrub-qa-library-')
        self.addCleanup(shutil.rmtree, library)
        os.makedirs(os.path.join(library, 'labels'))
        with open(os.path.join(library, 'labels', 'run.yaml'), 'w') as f:
            yaml.safe_dump({'run': RUN, 'jobs': {'7': {'problem': '1000', 'by': 'Jo'},
                                                 '8': {'problem': 'PR123'},
                                                 '9': {'problem': None}}}, f)
        self.assertEqual(dict(sightings.index(library)),
                         {1000: [('2026-11-20T10:00:00Z', f'{RUN}/7', 'Jo')]})
        self.assertEqual(dict(sightings.index(os.path.join(library, 'none'))), {})


class TestNodes(unittest.TestCase):
    """The library's nodes, in a tree of their own: what each answers, for issues made
    up to take each of its branches."""

    def setUp(self):
        self.cache = tempfile.mkdtemp(prefix='bug_scrub-nodes-')
        self.addCleanup(shutil.rmtree, self.cache)
        separate = learned.separate()
        separate.__enter__()
        self.addCleanup(separate.__exit__, None, None, None)
        core.use(os.path.join(LIBRARY, 'nodes'))
        self.assertEqual(learned.UNLOADED, {})

    def walk(self, made, pulls=None, context=None):
        where = snapshot.write(self.cache, made, pulls or {}, NAMES, TAKEN, context)
        r = scrub.explain(where)
        for finding in r.findings.values():
            self.assertEqual(finding.uncited(), [])
        return r

    def test_a_bug_that_reports_data_corruption_needs_a_person(self):
        r = self.walk(issue(status='Fix Under Review', prs='9',
                            description='After the split, reads return stale data.'),
                      {'9': pull(9)})
        self.assertEqual((r.finding.where, r.action), ('escalate', 'escalate'))
        self.assertIn('return stale data', r.says)

    def test_data_loss_named_only_as_what_to_prevent_is_not_reported(self):
        for made in (issue(kind='Feature', description='This would avoid data loss.'),
                     issue(description='There was no data loss, only a slow op.'),
                     issue(description='A change to prevent silent data corruption.')):
            self.assertEqual(self.walk(made).finding.where, 'new/unassigned')

    def test_new_issues(self):
        self.assertEqual(self.walk(issue()).action, 'triage')
        r = self.walk(issue(assigned='A Dev'))
        self.assertEqual((r.finding.where, r.action), ('new/assigned', 'set-status'))
        self.assertEqual(self.walk(issue(prs='7')).finding.where, 'new/has-pr')

    def test_where_a_fix_under_review_is(self):
        def fix(**pr):
            return self.walk(issue(status='Fix Under Review', prs='9', assigned='A Dev'),
                             {'9': pull(9, **pr)})
        self.assertEqual(self.walk(issue(status='Fix Under Review')).action, 'set-pr')
        self.assertEqual(fix().finding.where, 'fix-under-review/in-review')
        self.assertEqual(fix(updated='2026-08-01T00:00:00Z').action, 'ping-pr')
        r = fix(state='merged', merged='2026-11-20T00:00:00Z')
        self.assertEqual((r.finding.where, r.action), ('fix-under-review/merged', 'check-upkeep'))
        self.assertEqual(fix(state='merged', merged='2026-11-24T20:00:00Z').action, 'leave')
        self.assertEqual(fix(state='closed', closed='2026-11-01T00:00:00Z').action, 'new-fix')
        r = self.walk(issue(status='Fix Under Review', prs='9'), {'9': {'error': 'no'}})
        self.assertEqual((r.finding.conclusive, first(r)), (False, 'undecided'))

    def test_need_more_info(self):
        asked = entry('A Dev', '2026-10-01T00:00:00Z', status=(2, 11))
        r = self.walk(issue(status='Need More Info', journals=[asked]))
        self.assertEqual((r.finding.where, r.action), ('need-more-info/no-answer', 'ping-or-close'))
        self.assertIn('55 days', r.says)
        again = entry('A Dev', '2026-10-02T00:00:00Z', 'Any news?')
        self.assertEqual(self.walk(issue(status='Need More Info', journals=[asked, again])).action,
                         'ping-or-close')
        answer = entry('A Reporter', '2026-10-03T00:00:00Z', 'It is 19.2.3.')
        self.assertEqual(self.walk(issue(status='Need More Info', journals=[asked, answer])).action,
                         'review-answer')
        lately = entry('A Dev', '2026-11-20T00:00:00Z', status=(2, 11))
        self.assertEqual(self.walk(issue(status='Need More Info', journals=[lately])).action,
                         'leave')

    def test_in_progress_and_triaged(self):
        self.assertEqual(self.walk(issue(status='Triaged')).finding.where, 'triaged/no-pr')
        r = self.walk(issue(status='In Progress', prs='9', assigned='A Dev'), {'9': pull(9)})
        self.assertEqual((r.finding.where, r.action), ('in-progress/pr-open', 'set-status'))
        r = self.walk(issue(status='In Progress', prs='9', assigned='A Dev'),
                      {'9': pull(9, state='merged', merged='2026-11-01T00:00:00Z')})
        self.assertEqual(r.action, 'check-upkeep')

    def test_a_status_no_node_asks_about_is_undecided(self):
        r = self.walk(issue(status='Pending Backport'))
        self.assertEqual((r.finding.conclusive, r.finding.grows_at, r.action),
                         (False, 'pending-backport', 'undecided'))

    def test_seen_in_teuthology_since_the_last_scrub(self):
        since = {'since': '2026-11-18T00:00:00Z'}
        r = self.walk(issue(assigned='A Dev'), context=dict(since, seen=[
            ['2026-11-10T00:00:00Z', f'{RUN.replace("11-20", "11-10")}/6', 'Jo'],
            ['2026-11-20T10:00:00Z', f'{RUN}/7', 'Jo']]))
        self.assertEqual((r.findings['seen'].where, r.action), ('seen/again', 'bump'))
        self.assertIn('Seen in 1 QA run since the last scrub, on 2026-11-18', r.says)
        self.assertIn('its priority may need to go up', r.says)
        # Tagged low-hanging-fruit, it is not said its priority may go up, nor raised for
        # data loss: its priority is as the scrub's people chose it.
        tagged = {'id': 2, 'user': {'id': 3, 'name': 'A Dev'}, 'created_on': '2026-11-01T00:00:00Z',
                  'notes': '', 'details': [{'property': 'attr', 'name': 'tag_list',
                                            'old_value': '', 'new_value': 'low-hanging-fruit'}]}
        r = self.walk(issue(assigned='A Dev', journals=[tagged]), context=dict(since, seen=[
            ['2026-11-20T10:00:00Z', f'{RUN}/7', 'Jo']]))
        self.assertIn('it is tagged low-hanging-fruit, so its priority stays', r.says)
        self.assertNotIn('go up', r.says)
        lost = self.walk(issue(status='Fix Under Review', prs='9', journals=[tagged],
                               description='After the split, reads return stale data.'),
                         {'9': pull(9)})
        self.assertEqual((lost.action, update.propose(lost).priority), ('escalate', ''))
        link = f'Again: https://pulpito.ceph.com/{RUN}/8'
        r = self.walk(issue(assigned='A Dev', journals=[
            entry('A Dev', '2026-11-19T00:00:00Z', link)]), context=since)
        self.assertEqual(r.action, 'bump')
        r = self.walk(issue(assigned='A Dev', journals=[
            entry('A Dev', '2026-11-01T00:00:00Z', link)]), context=since)
        self.assertNotIn('seen', [c for _, c, _ in r.suggestions()])

    def test_another_issue_that_names_the_same_failure(self):
        def search(what, title, related=()):
            made = issue(assigned='A Dev')
            made['relations'] = [{'issue_id': 1000, 'issue_to_id': n, 'relation_type': 'relates'}
                                 for n in related]
            return self.walk(made, context={'search': {
                'signatures': [['assert', what]], 'query': what,
                'found': [{'id': 42052, 'title': title, 'description': ''}]}})
        r = search('osd_weight.count(i.first)', 'Bug #42052 (Resolved): mgr/balancer FAILED '
                                                'ceph_assert(osd_weight.count(i.first))')
        self.assertEqual((r.findings['duplicate'].where, r.action),
                         ('duplicate/closed', 'check-duplicate'))
        self.assertEqual(r.findings['duplicate'].facts['duplicate'], 42052)
        self.assertEqual(search('osd_weight.count(i.first)', 'Bug #42052 (New): FAILED '
                                'ceph_assert(osd_weight.count(i.first))').findings['duplicate'].where,
                         'duplicate/open')
        # Not for a signature that says too little, nor an issue it is related to already.
        self.assertFalse(search('!empty()', 'Bug #42052 (New): ceph_assert(!empty())')
                         .findings['duplicate'].conclusive)
        self.assertFalse(search('osd_weight.count(i.first)', 'Bug #42052 (New): FAILED '
                                'ceph_assert(osd_weight.count(i.first))', related=[42052])
                         .findings['duplicate'].conclusive)

    def test_a_look_alike_issue_is_only_a_note_and_a_persons_relation_moves_the_status(self):
        # Scrubbing #84500, bug_scrub proposed Duplicate, a relation and a comment, because
        # #1984 (Can't reproduce, from 2011) named the same assert. A look-alike is a guess:
        # it is said, for a person to look at, and changes nothing.
        made = issue(assigned='A Dev')
        r = self.walk(made, context={'search': {
            'signatures': [['assert', 'recovery_ops_active > 0']],
            'query': 'recovery_ops_active > 0',
            'found': [{'id': 1984, 'title': "Bug #1984 (Can't reproduce): FAILED "
                                            'ceph_assert(recovery_ops_active > 0)',
                       'description': ''}]}})
        self.assertEqual(r.findings['duplicate'].where, 'duplicate/closed')
        self.assertIn('#1984', r.findings['duplicate'].steps[-1].says)
        u = update.propose(r, 'check-duplicate', 'may duplicate #1984', {'duplicate': 1984})
        # No status, no relation (payload relates duplicate_of) and no comment.
        self.assertEqual((u.status, u.duplicate_of, u.notes), ('', 0, ''))
        # A person related it as the duplicate of #5 and left it New: the status follows,
        # and the relation, which is there, is not made again.
        made = issue(assigned='A Dev')
        made['relations'] = [{'issue_id': 1000, 'issue_to_id': 5, 'relation_type': 'duplicates'}]
        r = self.walk(made)
        self.assertEqual((r.findings['duplicate'].where, r.findings['duplicate'].facts['action'],
                          r.findings['duplicate'].facts['duplicate']),
                         ('duplicate/related', 'mark-duplicate', 5))
        u = update.propose(r, 'mark-duplicate', 'related as a duplicate of #5', {'duplicate': 5})
        self.assertEqual((u.status, u.duplicate_of), ('Duplicate', 0))
        self.assertTrue(u.notes.startswith('Bug scrub: '))
        # The judge's word alone is no relation: without one, nothing moves.
        bare = self.walk(issue(assigned='A Dev'))
        u = update.propose(bare, 'mark-duplicate', 'a duplicate of #5', {'duplicate': 5})
        self.assertEqual((u.status, u.duplicate_of), ('', 0))
        # Not for an issue that others duplicate (the relation the other way), nor for one
        # whose status says Duplicate, or closed, already.
        made = issue(assigned='A Dev')
        made['relations'] = [{'issue_id': 5, 'issue_to_id': 1000, 'relation_type': 'duplicates'}]
        self.assertNotEqual(self.walk(made).findings['duplicate'].where, 'duplicate/related')
        for status in ('Duplicate', 'Resolved'):
            made = issue(status=status, assigned='A Dev')
            made['relations'] = [{'issue_id': 1000, 'issue_to_id': 5,
                                  'relation_type': 'duplicates'}]
            self.assertNotEqual(self.walk(made).findings['duplicate'].where, 'duplicate/related')

    def test_fields_and_prs_out_of_order_say_who_should_fix_them(self):
        def fields(made, pulls):
            return self.walk(made, pulls).findings['fields']
        self.assertFalse(fields(issue(status='Fix Under Review', prs='9', assigned='A Dev'),
                                {'9': pull(9)}).conclusive)
        found = fields(issue(status='Fix Under Review', prs='9', assigned='A Dev'),
                       {'9': pull(9, body='A fix.')})
        self.assertEqual((found.where, found.facts['owner']), ('fields/pr-unlinked', 'A Dev'))
        found = fields(issue(status='Fix Under Review', prs='9', backport=''), {'9': pull(9)})
        self.assertEqual((found.where, found.facts['problems'], found.facts['owner']),
                         ('fields/no-backport', ['no-backport', 'unowned-fix'],
                          'a-dev (on GitHub)'))
        found = fields(issue(status='In Progress', journals=[
            entry('A Dev', '2026-11-19T00:00:00Z', 'https://github.com/ceph/ceph/pull/77')]), {})
        self.assertEqual((found.where, found.facts['owner']), ('fields/pr-not-named', 'A Dev'))

    def test_a_newly_proposed_pr_asks_whoever_owns_the_issue_to_look(self):
        # Laura Flores on #80327: its field names PR 72259, and a later comment links PR
        # 75081, whose description says it fixes the issue. The field is left as it is: the
        # scrub's note asks whoever owns the issue, by their login, to decide.
        def made(login='adev'):
            out = issue(status='Fix Under Review', prs='9', assigned='A Dev', journals=[
                entry('B Dev', '2026-12-10T00:00:00Z', 'https://github.com/ceph/ceph/pull/12')])
            if login:
                out['assigned_to']['login'] = login
            return out
        proposed = pull(12, draft=True, linked='journal/0001.md')
        r = self.walk(made(), {'9': pull(9), '12': proposed})
        found = r.findings['fields']
        self.assertEqual((found.where, found.facts['proposed']), ('fields/pr-proposed', 12))
        self.assertIn('whoever owns it should review PR 12', found.steps[-1].says)
        u = update.propose(r)
        self.assertNotIn(snapshot.PR_FIELD, u.fields)
        self.assertIn(f'@adev, please review the newly proposed PR {places.pulls()}/12 and '
                      'update the Pull request ID field as necessary.', u.notes)
        # With no login, the note names who it is assigned to.
        u = update.propose(self.walk(made(login=None), {'9': pull(9), '12': proposed}))
        self.assertIn('A Dev, please review the newly proposed PR', u.notes)
        # Not for a PR the comments link to that does not say it fixes the issue (it may
        # be the change that broke it), nor for one closed without merging.
        for other in (pull(12, body='The change that broke it.', linked='journal/0001.md'),
                      pull(12, state='closed', linked='journal/0001.md')):
            self.assertNotEqual(self.walk(made(), {'9': pull(9), '12': other})
                                .findings['fields'].where, 'fields/pr-proposed')

    def test_a_pr_that_cannot_be_read_says_why(self):
        # Laura's scrub said only "PR N could not be read": with no sign-in, GitHub allows
        # 60 requests an hour, and a scrub uses them up in a few issues.
        r = self.walk(issue(status='Fix Under Review', prs='9', assigned='A Dev'), {'9': {
            'error': f'GitHub could not say: {web.ANONYMOUS}'}})
        says = r.findings['pr'].steps[-1].says
        self.assertIn('PR 9 could not be read: GitHub could not say: GitHub allows only 60', says)
        self.assertIn('gh auth login', says)

    def test_the_library_s_examples_take_their_paths(self):
        self.assertEqual(scrub.verify(LIBRARY), [])

    def test_the_list_shows_the_most_pressing_first(self):
        results = [self.walk(issue(number=n, **made)) for n, made in enumerate((
            {'status': 'Triaged'}, {'description': 'silent data corruption'}, {}), 1)]
        self.assertEqual([(action, [r.issue.id for r in rs])
                          for action, rs in scrub.groups(results)],
                         [('escalate', [2]), ('triage', [3]), ('leave', [1])])


class TestSeparate(unittest.TestCase):
    def test_a_tree_of_its_own_leaves_the_one_before_as_it_was(self):
        nodes, marks, modules = dict(tree.NODES), dict(tree.LANDMARKS), set(learned.MODULES)
        with learned.separate():
            self.assertEqual((tree.NODES, learned.MODULES), ({}, {'re'}))
            core.use(os.path.join(LIBRARY, 'nodes'))
            self.assertIn('fix-under-review', tree.NODES)
        self.assertEqual((tree.NODES, tree.LANDMARKS, learned.MODULES), (nodes, marks, modules))


NAMES_TOO = {'status': {**NAMES['status'], 3: 'Resolved'}, 'tracker': NAMES['tracker'],
             'priority': {4: 'Normal', 5: 'High', 6: 'Urgent'}}
WHEN = '2026-11-20T12:00:00Z'


def resolved(**made):
    """An issue that Laura resolved at WHEN, after its fix merged three hours before:
    as it is now, its PR, and her answer."""
    now = issue(status='Resolved', prs='9', backport='', assigned='A Dev', **made)
    now['closed_on'] = WHEN
    now['journals'] = [entry('A Dev', '2026-11-01T00:00:00Z', 'A fix: PR 9.'),
                       dict(entry('Laura Flores', WHEN, status=(13, 3)), id=2,
                            user={'id': 13065, 'name': 'Laura Flores'})]
    pulls = {'9': pull(9, state='merged', merged='2026-11-20T09:00:00Z',
                       updated='2026-11-20T09:00:00Z')}
    return now, pulls


class TestAnswers(unittest.TestCase):
    def test_what_people_did(self):
        now, _ = resolved()
        self.assertEqual([(a.who, a.actions) for a in answers.answers_of(
            now, NAMES_TOO, {13065}, '2026-11-01')], [('Laura Flores', [['close', 'Resolved']])])
        self.assertEqual(answers.answers_of(now, NAMES_TOO, {13065}, '2026-11-21'), [])
        details = [{'property': 'attr', 'name': 'status_id', 'old_value': '1', 'new_value': '11'},
                   {'property': 'relation', 'name': 'duplicates', 'new_value': '5'},
                   {'property': 'attr', 'name': 'assigned_to_id', 'new_value': '7'},
                   {'property': 'attr', 'name': 'priority_id', 'old_value': '4', 'new_value': '6'},
                   {'property': 'cf', 'name': '2', 'old_value': '', 'new_value': 'squid'}]
        self.assertEqual(answers.actions_of({'details': details, 'notes': 'Which version?'},
                                            issue(), NAMES_TOO),
                         [['ask-info', ''], ['duplicate', '5'], ['assign', '7'],
                          ['priority-up', 'Urgent'], ['fix-fields', 'Backport'], ['comment', '']])

    def test_an_issue_as_it_was_before(self):
        now = issue(status='Need More Info', assigned='B Dev', backport='squid')
        now['relations'] = [{'issue_id': 1000, 'issue_to_id': 5, 'relation_type': 'duplicates'}]
        now['closed_on'] = 'never'
        now['journals'] = [
            dict(entry('A Dev', '2026-11-01T00:00:00Z', 'Early.'), id=1),
            {'id': 2, 'user': {'id': 9, 'name': 'B Dev'}, 'created_on': '2026-11-10T00:00:00Z',
             'notes': '', 'details': [
                 {'property': 'attr', 'name': 'status_id', 'old_value': '1', 'new_value': '11'},
                 {'property': 'attr', 'name': 'assigned_to_id', 'old_value': None,
                  'new_value': '9'},
                 {'property': 'cf', 'name': '2', 'old_value': '', 'new_value': 'squid'},
                 {'property': 'relation', 'name': 'duplicates', 'new_value': '5'}]}]
        old = answers.as_of(now, '2026-11-10T00:00:00Z', NAMES_TOO)
        self.assertEqual((old['status']['name'], old['assigned_to'], old['relations']),
                         ('New', None, []))
        self.assertEqual([f['value'] for f in old['custom_fields'] if f['name'] == 'Backport'], [''])
        self.assertEqual(([j['id'] for j in old['journals']], old['updated_on']),
                         ([1], '2026-11-01T00:00:00Z'))
        self.assertNotIn('closed_on', old)
        self.assertEqual(now['status']['name'], 'Need More Info')

    def test_a_pr_as_it_was_before(self):
        merged = pull(9, state='merged', merged='2026-11-20T09:00:00Z')
        self.assertEqual(answers.pull_as_of(merged, '2026-11-20T10:00:00Z')['state'], 'merged')
        before = answers.pull_as_of(merged, '2026-11-19T00:00:00Z', '2026-11-18T23:59:59Z')
        self.assertEqual((before['state'], before['merged'], before['updated']),
                         ('open', '', '2026-11-18T23:59:59Z'))
        self.assertIsNone(answers.pull_as_of(merged, '2026-10-01T00:00:00Z'))


class FakeAnalyst:
    """Gives the answers it was given, in turn, and keeps the prompts it was asked."""
    name, unit, cumulative_cost = 'fake', 'coins', False

    def __init__(self, *said):
        self.said, self.prompts = list(said), []

    def ask(self, workdir, prompt, kind='doubt', session=None, tag=None):
        self.prompts.append(prompt)
        return dict(self.said.pop(0), session='s1', cost=1)


REFINE = '''from bug_scrub.tree.common import value
from bug_scrub.tree.core import done, node, unknown

EXAMPLES = {THE_CASE: 'fix-under-review/merged-just-now/resolved'}


@node('fix-under-review/merged-just-now', 'Does any release need the fix backported?')
def merged_just_now(ctx):
    backport = ctx.first('backport')
    if value(backport):
        return unknown('releases need it backported')
    return done('resolved', 'Its fix merged, and its Backport field names no release: it can '
                'be Resolved', backport, ctx.first('status'), action='close')
'''


class TestLearn(unittest.TestCase):
    def setUp(self):
        self.cache = tempfile.mkdtemp(prefix='bug_scrub-learn-')
        self.addCleanup(shutil.rmtree, self.cache)
        separate = learned.separate()
        separate.__enter__()
        self.addCleanup(separate.__exit__, None, None, None)
        core.use(os.path.join(LIBRARY, 'nodes'))
        now, pulls = resolved()
        self.answer, = answers.answers_of(now, NAMES_TOO, {13065}, '2026-11-01')
        answers.take(self.answer, now, pulls, {}, [], NAMES_TOO, os.path.join(self.cache, 'issues'))

    def test_scores_what_people_did(self):
        scored = learn.score([self.answer])
        self.assertEqual((scored['actions'], scored['agreed'], scored['kinds']),
                         (1, 0, {'close': (0, 1)}))
        (key, found), = scored['wrong']
        # The tree said to leave it, as the upkeep moves it, and to fill in its Backport.
        self.assertEqual(key, ('close', 'Resolved', 'fix-fields',
                               'fix-under-review/merged-just-now'))

    def test_a_lesson_is_checked_and_waits_for_a_person(self):
        lesson = learn.Lesson(self.answer, None, LIBRARY, self.cache, [self.answer],
                              say=lambda line: None)
        code = REFINE.replace('THE_CASE', repr(lesson.example))
        status = os.path.join('evidence', 'issue.txt')
        lesson.analyst = FakeAnalyst(
            {'assessment': 'teach', 'summary': 'no backport', 'quotes': [
                {'file': status, 'text': 'status: Fix Under Review'}],
             'nodes': [{'file': 'merged-just-now.py', 'code': 'import os\n' + code}]},
            {'assessment': 'teach', 'summary': 'Merged, and no backport: Resolved.', 'quotes': [
                {'file': status, 'text': 'status: Fix Under Review'}],
             'nodes': [{'file': 'merged-just-now.py', 'code': code}]})
        said, wrong = lesson.run()
        self.assertEqual(wrong, [])
        self.assertIn('it may not import os', lesson.analyst.prompts[1])
        self.assertIn('Laura Flores did next: close Resolved', lesson.analyst.prompts[0])
        (key, held), = learn.waiting(self.cache)
        self.assertEqual((held['cost'], held['gained']), (2, 1))
        # Approved, it is written to the library and committed, alone.
        library = os.path.join(self.cache, 'repo', 'bug_scrub_library')
        shutil.copytree(LIBRARY, library)
        root = os.path.dirname(library)
        for args in (('init', '-q'), ('config', 'user.name', 'A Person'),
                     ('config', 'user.email', 'a.person@localhost'), ('add', '.'),
                     ('commit', '-qm', 'the library')):
            subprocess.run(['git', '-C', root, *args], check=True, capture_output=True)
        learn.approve(self.cache, key, library, root)
        shown = subprocess.run(['git', '-C', root, 'show', '--name-only', '--format=%s', 'HEAD'],
                               capture_output=True, text=True, check=True).stdout
        self.assertIn('Learned from #1000, as Laura Flores did on 2026-11-20', shown)
        self.assertIn('bug_scrub_library/nodes/merged-just-now.py', shown)
        self.assertIn(f'bug_scrub_library/snapshots/{lesson.example}/issue.txt', shown)
        self.assertEqual(learn.waiting(self.cache), [])

    def test_a_quote_that_is_not_in_the_snapshot_fails(self):
        lesson = learn.Lesson(self.answer, FakeAnalyst(), LIBRARY, self.cache, [self.answer])
        lesson.prepare()
        code = REFINE.replace('THE_CASE', repr(lesson.example))
        self.assertEqual(lesson.check({'assessment': 'teach', 'quotes': [
            {'file': 'evidence/issue.txt', 'text': 'status: Resolved'}],
            'nodes': [{'file': 'merged-just-now.py', 'code': code}]}),
            ['the quote "status: Resolved" is not a line of evidence/issue.txt'])
        self.assertEqual(lesson.check({'assessment': 'person-knew-more'}), [])


class FakeUI:
    """What a screen asks the person, answered as given: choose and ask take their
    answers in turn, confirm answers yes as yes says."""

    def __init__(self, chosen=(), asked=(), yes=True):
        self.chosen, self.asked, self.yes = list(chosen), list(asked), yes
        self.said, self.copied, self.opened, self.shown = [], [], [], []

    def say(self, text):
        self.said.append(text)

    def choose(self, title, options, chosen=0, body=()):
        self.shown.append((title, options, list(body)))
        return self.chosen.pop(0)

    def ask(self, question, text='', secret=False):
        self.secret = secret
        return self.asked.pop(0)

    def confirm(self, title, lines, yes='Yes'):
        self.shown.append((title, [yes], list(lines)))
        return self.yes

    def copy(self, text):
        self.copied.append(text)

    def open_url(self, url):
        self.opened.append(url)

    def work(self, title, do, then=None):
        """The work, at once, not in the background."""
        self.said.append(title)
        result = do()
        if then:
            then(result)


class FakeTracker(web.Tracker):
    """A tracker that keeps what it is sent, names what an issue's ids name, and has
    tags on every issue, as someone else may have tagged it since its snapshot."""

    def __init__(self, key=None, tags='keep-me'):
        self.sent, self.now_tags = [], tags
        super().__init__(key=key, send=lambda url, method, body, headers:
                         self.sent.append((method, url, body)) or '{}')

    def issue(self, number, include=''):
        return {'id': number, 'custom_fields': [{'id': 31, 'name': 'Tags (freeform)',
                                                 'value': self.now_tags}]}

    def tags(self, number):
        return update.split(self.now_tags)

    def get(self, path, **params):
        if path.endswith('issue_categories.json'):
            return {'issue_categories': [{'id': 116, 'name': 'EC Pools'}]}
        if path.endswith('versions.json'):
            return {'versions': [{'id': 9, 'name': 'v21.0.0', 'status': 'open'}]}
        if path.endswith('memberships.json'):
            return {'memberships': [{'user': {'id': 14637, 'name': 'Alex Ainscow'}},
                                    {'group': {'id': 1, 'name': 'A group'}}], 'total_count': 2}
        raise AssertionError(f'the fake tracker has no {path}')

    def names(self):
        return {'status': {1: 'New', 3: 'Resolved', 13: 'Fix Under Review', 14: 'Pending Backport',
                           18: 'Triaged', 10: 'Duplicate'},
                'tracker': {1: 'Bug'}, 'priority': {4: 'Normal', 5: 'High', 6: 'Urgent'}}


class TestTagsInAField(unittest.TestCase):
    """tracker.ceph.com's scrub tags in "Tags (freeform)", commas between them."""

    def setUp(self):
        self.addCleanup(profile.use, profile.use(profile.Profile(tags_field='Tags (freeform)')))

    def test_split(self):
        self.assertEqual(snapshot.split_field('memory leak, memcg,, memcg '), ['memory leak', 'memcg'])
        self.assertEqual(update.split_kept('Ubuntu 26.04, scrubbed-2026-12-09'),
                         ['Ubuntu 26.04', 'scrubbed-2026-12-09'])
        self.assertEqual(snapshot.field_tags(issue(tags='erasure-code, lrc')), ['erasure-code', 'lrc'])
        profile.use(profile.Profile())
        self.assertEqual(snapshot.field_tags(issue(tags='erasure-code, lrc')), [])

    def test_the_tracker_finds_a_tag_in_the_field(self):
        asked = []

        class Tracker(web.Tracker):
            def get(self, path, **params):
                asked.append(path)
                if path == 'projects/rados/issues.json':
                    return {'issues': [{'id': 1, 'custom_fields': [
                        {'id': 2, 'name': 'Backport'}, {'id': 31, 'name': 'Tags (freeform)'}]}]}
                def tagged(n, value):
                    return {'id': n, 'custom_fields': [{'id': 31, 'value': value}]}
                return {'issues': [tagged(5, 'teuthology-top-10, lrc'),
                                   tagged(6, 'teuthology-top-10-old'), tagged(7, None)],
                        'total_count': 3}
        found = Tracker().tagged('teuthology-top-10', 'rados', field='Tags (freeform)')
        # The filter finds the text in the field; only an issue with it as a tag counts.
        self.assertEqual(found, [5])
        self.assertIn('cf_31', asked[-1])
        self.assertIn('op%5Bcf_31%5D=~', asked[-1])
        self.assertEqual(tags.held(Tracker(), 'rados')[tags.HIT_LIST], [5])


class TestReviewScreen(unittest.TestCase):
    """The review's full screen: its model's rows and keys, and the screen itself, with
    a window that draws nowhere."""

    def setUp(self):
        self.cache = tempfile.mkdtemp(prefix='bug_scrub-screen-')
        self.addCleanup(shutil.rmtree, self.cache)
        # Tags in the tracker's own Tags (tag_list), as a Jira keeps its labels; see
        # test_tracker_ceph_com_tags_in_tags_freeform for tracker.ceph.com's field.
        self.addCleanup(profile.use, profile.use(profile.Profile()))
        separate = learned.separate()
        separate.__enter__()
        self.addCleanup(separate.__exit__, None, None, None)
        core.use(os.path.join(LIBRARY, 'nodes'))
        made = [issue(number=1), issue(number=2), issue(number=3, assigned='A Dev'),
                issue(number=4, status='Fix Under Review', prs='9', assigned='A Dev',
                      description='Reads return stale data.')]
        self.results = [scrub.explain(snapshot.write(os.path.join(self.cache, 'issues'), m,
                                                     {'9': pull(9)} if m['id'] == 4 else {},
                                                     NAMES, TAKEN)) for m in made]
        self.directory = os.path.join(self.cache, 'scrubs', 'test')
        self.model = screen.Model(self.results, 'test', self.directory, FakeTracker(), by='A Person')
        # By what they need, as qa_triage groups jobs; the tags order is tested on its own.
        self.model.order = 'action'

    def texts(self):
        return [row.text for row in self.model.rows()]

    def test_groups_as_qa_triage_does(self):
        rows = self.model.rows()
        self.assertEqual([r.text for r in rows if r.key is None], [
            'Needs a person now: a bug that reports data corruption or loss (1)',
            'Needs triage: new, and nobody owns it (2)', 'Its status could move on (1)'])
        group = next(r.key for r in rows if r.key and r.key[0] == 'g')
        self.assertIn('  2 issues  It is New, and assigned to nobody', self.texts()[3])
        self.assertEqual(self.model.toggle(group, True), group)
        self.assertEqual([t.split('#')[1].split()[0] for t in self.texts() if '[ ] #' in t
                          and t.startswith('      ')], ['1', '2'])
        # - on an issue in it closes it, and chooses the group.
        self.assertEqual(self.model.toggle(('i', 1), False), group)
        self.assertIsNone(self.model.toggle(('i', 1), None))
        self.model.order = 'owner'
        self.assertEqual([r.text for r in self.model.rows() if r.key is None],
                         ['A Dev (2)', 'nobody (2)'])
        self.model.order = 'issue'
        self.assertEqual(len([r for r in self.model.rows() if r.key]), 4)

    def test_a_shard_is_every_nth_issue_by_number(self):
        self.assertEqual((scrub.shard('2/4'), scrub.shard('1 of 3')), ((2, 4), (1, 3)))
        for wrong in ('0/4', '5/4', '2', 'a/b'):
            with self.assertRaises(ValueError):
                scrub.shard(wrong)
        self.assertEqual([n for n in range(1, 10) if scrub.in_shard(n, (2, 4))], [1, 5, 9])
        self.assertEqual([n for n in range(1, 10) if scrub.in_shard(n, (4, 4))], [3, 7])
        self.assertTrue(scrub.in_shard('PROJ-9', (2, 4)) and scrub.in_shard(6, None))
        half = screen.Model(self.results, 'test', self.directory, FakeTracker(), shard=(1, 2))
        self.assertEqual(sorted(r.issue.id for r in half.results), [2, 4])
        self.assertEqual(len(half.everything), 4)
        self.assertEqual(half.title(), 'bug_scrub review  test  shard 1 of 2')
        self.assertIn('2 open in shard 1 of 2, of 4 in all', half.summary())

    def test_agree_and_disagree_are_kept_and_learned_from(self):
        ui = FakeUI(chosen=[[a for a, _ in scrub.ACTIONS].index('close')], asked=['a dup'])
        self.model.agree(ui, ('i', 3))
        self.model.disagree(ui, ('i', 1))
        again = screen.State(self.directory)
        self.assertEqual(again.agreed, {3: 'set-status'})
        self.assertEqual((again.said[1]['action'], again.said[1]['why'], again.said[1]['by']),
                         ('close', 'a dup', 'A Person'))
        group = next(r.key for r in self.model.rows() if r.key and r.key[0] == 'g')
        self.assertIn('[-]   2 issues', next(r.text for r in self.model.rows() if r.key == group))
        self.model.toggle(group, True)
        self.assertIn('[✗] #1 ', next(t for t in self.texts() if '#1 ' in t))
        said, = learn.said(self.cache)
        self.assertEqual((said.issue, said.actions, said.who), (1, [['should', 'close']],
                                                                'A Person'))
        result = scrub.explain(said.where)
        self.assertEqual(learn.agreement(said, result), ([], [['should', 'close']]))
        self.assertEqual(learn.score([said])['wrong'][0][0][:2], ('should', 'close'))

    def test_an_update_is_sent_only_once_seen_and_agreed(self):
        escalated = ('i', 4)
        u = update.propose(self.model.result(4))
        self.assertEqual((u.action, u.priority, u.tag), ('escalate', 'Urgent', update.today()))
        # Its tags are the tracker's own, all of them, as the issue has them.
        self.assertEqual(update.payload(u, FakeTracker().names(), {}, {}, ['keep-me'])[0],
                         {'priority_id': 6, 'notes': u.notes,
                          'tag_list': f'keep-me, scrubbed-{u.tag}'})
        # Without a key, nothing is sent: the update is on the clipboard.
        ui = FakeUI()
        self.model.update(ui, escalated)
        self.assertEqual((self.model.tracker.sent, len(ui.copied)), ([], 1))
        self.assertIn('Priority: Normal -> Urgent', ui.copied[0])
        # With a key, it is sent only once the person has seen it and said yes.
        self.model.key = 'secret'
        writer = FakeTracker(key='secret', tags='keep-me, scrubbed-2026-01-01')
        self.model.writer = lambda: writer
        self.model.update(FakeUI(yes=False), escalated)
        self.assertEqual(writer.sent, [])
        # The person changes its status, on the right: enter on the field.
        statuses = ['as it is'] + sorted(FakeTracker().names()['status'].values())
        self.assertTrue(self.model.pick(FakeUI(chosen=[statuses.index('Triaged')]), escalated,
                                        screen.edit('status')))
        self.assertEqual(screen.State(self.directory).drafts[4][1].status, 'Triaged')
        side = self.model.side(escalated)[1]
        self.assertIn('⇒ To send, as you changed it', [l[0] for l in side if isinstance(l, tuple)])
        ui = FakeUI()
        self.model.update(ui, escalated)
        # The tags are as the issue's page has them now, the old scrubbed tag replaced.
        (method, url, body), = writer.sent
        self.assertEqual((method, url), ('PUT', 'https://tracker.ceph.com/issues/4.json'))
        self.assertEqual(body['issue'], {'status_id': 18, 'priority_id': 6, 'notes': u.notes,
                                         'tag_list': f'keep-me, scrubbed-{u.tag}'})
        confirm = ui.shown[-1]
        self.assertIn('Status: Fix Under Review -> Triaged', confirm[2])
        self.assertTrue(any('PUT https://tracker.ceph.com/issues/4.json' in l for l in confirm[2]))
        self.assertEqual(screen.State(self.directory).sent[0]['issue'], 4)
        self.assertIn('✉', next(t for t in self.texts() if '#4 ' in t))
        # Sent, what was changed is no longer waiting.
        self.assertEqual(screen.State(self.directory).drafts, {})

    def test_tracker_ceph_com_tags_in_tags_freeform(self):
        self.addCleanup(profile.use, profile.use(profile.Profile(tags_field='Tags (freeform)')))
        escalated = ('i', 4)
        u = update.propose(self.model.result(4))
        # Its tags go in the field, commas between, a tag with a space in it kept whole.
        self.assertEqual(update.payload(u, FakeTracker().names(), {}, {'Tags (freeform)': 31},
                                        ['memory leak'])[0],
                         {'priority_id': 6, 'notes': u.notes, 'custom_fields': [
                             {'id': 31, 'value': f'memory leak, scrubbed-{u.tag}'}]})
        with self.assertRaisesRegex(ValueError, r'no field Tags \(freeform\)'):
            update.payload(u, FakeTracker().names(), {}, {}, [])
        # The pane shows them on the field's line; the tracker's own Tags are not edited.
        side = [l[0] for l in self.model.side(escalated)[1] if isinstance(l, tuple)]
        self.assertIn(f'  Tags (freeform):    ⇒ scrubbed-{u.tag}', side)
        self.assertFalse(screen.editable('Tags'))
        self.assertTrue(screen.editable('Tags (freeform)'))
        # Sent, the field is read again first: what others wrote in it since is kept,
        # and no tag_list is sent, which tracker.ceph.com answers with HTTP 500.
        self.model.key = 'secret'
        writer = FakeTracker(key='secret', tags='Ubuntu 26.04, scrubbed-2026-01-01')
        self.model.writer = lambda: writer
        self.model.update(FakeUI(), escalated)
        (method, url, body), = writer.sent
        self.assertEqual(body['issue'], {'priority_id': 6, 'notes': u.notes, 'custom_fields': [
            {'id': 31, 'value': f'Ubuntu 26.04, scrubbed-{u.tag}'}]})

    def test_every_field_can_be_changed(self):
        r, key = self.model.result(3), ('i', 3)
        names = [name for name, _ in self.model.fields_of(r)]
        for name in ('subject', 'status', 'priority', 'assigned to', 'Backport', 'Tags',
                     'duplicates', 'comment'):
            self.assertIn(name, names)
        self.assertNotIn('author', names)
        self.assertFalse(screen.editable('created'))
        self.model.pick(FakeUI(asked=['osd: a better subject']), key, screen.edit('subject'))
        self.model.pick(FakeUI(asked=['squid, tentacle']), key, screen.edit('Backport'))
        self.model.pick(FakeUI(asked=['low-hanging-fruit, scrubbed-2026-11-26']), key,
                        screen.edit('Tags'))
        self.model.pick(FakeUI(asked=['#77']), key, screen.edit('duplicates'))
        self.model.pick(FakeUI(asked=['Seen again.']), key, screen.edit('comment'))
        people = self.model.choices(r, 'people')
        self.assertEqual(people[0], update.NOBODY)
        self.assertIn('Alex Ainscow', people)
        self.model.pick(FakeUI(chosen=[1 + people.index('Alex Ainscow')]), key,
                        screen.edit('assigned to'))
        u = self.model.draft(r)
        self.assertEqual((u.subject, u.fields, u.add, u.tag, u.duplicate_of, u.notes, u.assignee),
                         ('osd: a better subject', {'Backport': 'squid, tentacle'},
                          ['low-hanging-fruit'], '2026-11-26', 77, 'Seen again.', 'Alex Ainscow'))
        fields, duplicate = update.payload(u, FakeTracker().names(), {14637: 'Alex Ainscow'},
                                           {'Backport': 2}, ['user-dev'])
        # Its status as the tree recommended, and the rest as the person changed it.
        self.assertEqual(fields, {'status_id': 18, 'assigned_to_id': 14637,
                                  'subject': 'osd: a better subject',
                                  'custom_fields': [{'id': 2, 'value': 'squid, tentacle'}],
                                  'tag_list': 'user-dev, low-hanging-fruit, scrubbed-2026-11-26',
                                  'notes': 'Seen again.'})
        self.assertEqual(duplicate, 77)
        # Its category, from the project's, and a tag taken off.
        self.model.pick(FakeUI(asked=['']), key, screen.edit('Tags'))
        self.assertEqual(self.model.draft(r).add, [])
        self.assertEqual(self.model.choices(r, 'category'), ['EC Pools'])
        u = update.Update(3, category='EC Pools', remove=['user-dev'], assignee=update.NOBODY)
        self.assertEqual(update.payload(u, dict(FakeTracker().names(), category={116: 'EC Pools'}),
                                        {}, {}, ['user-dev', 'x'])[0],
                         {'category_id': 116, 'assigned_to_id': '', 'tag_list': 'x'})
        # e does as enter on the right does; and it can go back to what was recommended.
        fields = self.model.fields_of(r)
        self.model.edit_chosen(FakeUI(chosen=[len(fields)]), key)
        self.assertFalse(self.model.draft(r).edited)

    def test_tagging_what_was_agreed(self):
        self.model.agree(FakeUI(), ('i', 3))
        self.model.key = 'secret'
        writer = FakeTracker(key='secret', tags='user-dev')
        self.model.writer = lambda: writer
        self.model.tag_agreed(FakeUI(yes=False), None)
        self.assertEqual(writer.sent, [])
        ui = FakeUI()
        self.model.tag_agreed(ui, None)
        (method, url, body), = writer.sent
        day = update.today()
        # Only the tag, its other tags kept, and no one mailed of it.
        self.assertEqual(body['issue'], {'tag_list': f'user-dev, scrubbed-{day}',
                                         'suppress_mail': '1'})
        self.assertIn('#3 ', ui.shown[0][2][-1])
        # Tagged today, it is not tagged again.
        self.model.tag_agreed(ui, None)
        self.assertEqual(len(writer.sent), 1)
        self.assertEqual(update.tagged('a, scrubbed-2026-01-01 b', '2026-11-25'),
                         'a, b, scrubbed-2026-11-25')

    def test_the_judge_is_asked_only_by_a_person(self):
        class Judge:
            name, unit = 'fake-judge', 'coins'

            def __init__(self, quote):
                self.quote, self.asked = quote, 0

            def ask(self, workdir, prompt, kind='verdict', session=None, tag=None):
                self.asked += 1
                return {'verdict': 'close', 'summary': 'It is done.', 'why': '', 'cost': 1,
                        'quotes': [{'file': 'evidence/issue.txt', 'text': self.quote}]}
        made = issue(number=5, status='Pending Backport')
        r = scrub.explain(snapshot.write(os.path.join(self.cache, 'issues'), made, {}, NAMES,
                                         TAKEN))
        self.assertEqual(r.action, 'undecided')
        self.model.results.append(r)
        self.model.judge = Judge('status: Rejected')
        ui = FakeUI()
        self.model.judge_chosen(ui, ('i', 5))
        # A quote the snapshot does not have: kept, but the tree's answer stands.
        self.assertFalse(self.model.state.judged[5]['checked'])
        self.assertEqual(self.model.action_of(r), 'undecided')
        self.model.judge = Judge('status: Pending Backport')
        self.model.judge_all(FakeUI(yes=False), None)
        self.assertEqual(self.model.judge.asked, 0)
        self.model.judge_chosen(ui, ('i', 5))
        self.assertTrue(self.model.state.judged[5]['checked'])
        self.assertEqual(self.model.action_of(r), 'close')
        self.assertIn('◆#5', next(t for t in self.texts() if '#5 ' in t))
        self.assertTrue(any(line.startswith('The judge (fake-judge) says: Could be closed')
                            for line in self.model.detail(('i', 5))))
        self.assertEqual(self.model.proposal(r).status, 'Resolved')
        self.assertEqual([k for k, _, _ in self.model.costly_keys()], ['i', 'I', 'j', 'J', 'l'])

    def test_an_ai_summary_is_asked_for_only_by_a_person(self):
        class Summariser:
            name = 'fake-summariser'

            def __init__(self):
                self.asked = []

            def ask(self, workdir, prompt, kind='verdict', session=None, tag=None):
                self.asked.append((kind, prompt))
                return {'summary': 'Reads of an erasure coded pool can return stale data.',
                        'area': 'OSD reads', 'serious': 'critical',
                        'why_serious': 'it returns wrong data', 'seen': 'not seen in QA runs',
                        'regression': 'likely', 'why_regression': 'it began this month',
                        'cost': '$0.04',
                        'quotes': [{'file': 'evidence/description.md',
                                    'text': 'Reads return stale data.'}]}
        r = self.model.result(4)
        # After the scrub's steps for it.
        steps = len(self.model.steps(r))
        self.assertEqual(self.model.detail(('i', 4))[steps],
                         'No AI summary yet: i asks for one (it costs).')
        nobody = FakeUI()
        self.model.summarise_chosen(nobody, ('i', 4))
        self.assertIn('No AI agent', ' '.join(nobody.said))
        self.model.summariser = Summariser()
        self.model.summaries = os.path.join(self.cache, 'summaries')
        # I asks first; no, and nothing is asked.
        self.model.summarise_recent(FakeUI(yes=False), None)
        self.assertEqual(self.model.summariser.asked, [])
        # i or j on a group asks first too, as each of its issues costs.
        group = next(k for _, _, groups in self.model.sections() for k, rs in groups
                     if len(rs) > 1)
        no = FakeUI(yes=False)
        self.model.summarise_chosen(no, group)
        self.model.judge = self.model.summariser
        self.model.judge_chosen(no, group)
        self.model.judge = None
        self.assertEqual(self.model.summariser.asked, [])
        self.assertIn('nothing is sent to the tracker', no.shown[0][2][0])
        self.assertTrue(no.shown[0][0].startswith('Summarise the ') and
                        no.shown[1][0].startswith('Judge the '))
        ui = FakeUI()
        self.model.summarise_chosen(ui, ('i', 4))
        (kind, prompt), = self.model.summariser.asked
        self.assertEqual(kind, 'summary')
        self.assertTrue(prompt.startswith(f'You are helping a bug scrub of {scrub.TRACKER}.'))
        # A site's own scrub tool names its tracker, which the agents are told.
        with mock.patch.object(scrub, 'TRACKER', "A Site's Jira"):
            self.assertIn("a bug scrub of A Site's Jira. Summarise", summary.prompt(
                r, self.model.facts(r)))
            self.assertIn("a bug scrub of A Site's Jira decide", judge.prompt(r))
        # It is told what is known, to say how often it is seen from that.
        self.assertIn('Data integrity: it reports "return stale data"', prompt)
        detail = self.model.detail(('i', 4))
        self.assertEqual(detail[steps:steps + 3], ['AI summary (fake-summariser, $0.04)',
                                      '  Reads of an erasure coded pool can return stale data.',
                                      '  Area: OSD reads'])
        self.assertIn('  Regression: likely: it began this month', detail)
        self.assertIn('S:crit R?', next(t for t in self.texts() if '#4 ' in t))
        self.assertIn('Summarised 1 of 1, for 0.04 in all.', ui.said)
        # Kept by its snapshot: a review of it later has it, without asking again.
        again = screen.Model(self.results, 'test', self.directory, FakeTracker(), cache=self.cache)
        self.assertTrue(summary.kept(os.path.join(self.cache, 'summaries'), r)['checked'])
        self.assertEqual(again.detail(('i', 4))[len(again.steps(r))],
                         'AI summary (fake-summariser, $0.04)')

    def test_links_and_folds(self):
        links = self.model.links('PR 72259 and #80327; Pull request ID: 72259, 72300; '
                                 'see https://example.invalid/x and relation: duplicates 77785')
        self.assertEqual([url for _, _, url in links], [
            'https://github.com/ceph/ceph/pull/72259', 'https://tracker.ceph.com/issues/80327',
            'https://github.com/ceph/ceph/pull/72259', 'https://github.com/ceph/ceph/pull/72300',
            'https://example.invalid/x', 'https://tracker.ceph.com/issues/77785'])
        # The comments, as the website shows them, each open at first; and the history,
        # each entry folded to a line at first.
        made = issue(number=6, journals=[entry('A Dev', f'2026-11-0{n}T00:00:00Z', f'Note {n}.')
                                         for n in range(1, 4)] +
                     [entry('A Dev', '2026-11-04T00:00:00Z', status=(1, 18))])
        r = scrub.explain(snapshot.write(os.path.join(self.cache, 'issues'), made, {}, NAMES,
                                         TAKEN))
        self.model.results.append(r)

        def blocks(comments):
            return [line for line in self.model.side(('i', 6))[1]
                    if isinstance(line, tuple) and len(line) == 3 and isinstance(line[2], tuple)
                    and len(line[2]) == 3 and line[2][1].startswith('comment:') == comments]
        lines = [l[0] if isinstance(l, tuple) else l for l in self.model.side(('i', 6))[1]]
        self.assertIn('Comments (3, newest first; enter opens or closes one)', lines)
        self.assertIn('History (4 entries, newest first; enter opens or closes one)', lines)
        self.assertEqual([h[0][2] for h in blocks(True)], ['▾', '▾', '▾'])
        self.assertIn('2026-11-03 00:00  A Dev', blocks(True)[0][0])
        self.assertIn('      Note 2.', lines)
        heads = blocks(False)
        self.assertEqual([h[0][2] for h in heads], ['▸', '▸', '▸', '▸'])
        # Newest first.
        self.assertIn('A Dev: status: New -> Triaged', heads[0][0])
        self.assertIn('A Dev: Note 1.', heads[3][0])
        self.model.fold(('i', 6), heads[0][2], None)
        self.model.fold(('i', 6), blocks(True)[1][2], None)
        self.assertEqual([h[0][2] for h in blocks(False)], ['▾', '▸', '▸', '▸'])
        self.assertEqual([h[0][2] for h in blocks(True)], ['▾', '▸', '▾'])
        # An edit's handle is not a fold.
        self.model.fold(('i', 6), screen.edit('status'), None)

    def test_an_issue_tagged_as_scrubbed_was_last_scrubbed_then(self):
        tagged = issue(number=7, assigned='A Dev', tags='user-dev, scrubbed-2026-11-21', journals=[
            entry('A Dev', '2026-11-20T00:00:00Z', f'https://pulpito.ceph.com/{RUN}/1')])
        r = scrub.explain(snapshot.write(os.path.join(self.cache, 'issues'), tagged, {}, NAMES,
                                         TAKEN, {'since': '2026-11-18T00:00:00Z'}))
        # Seen on the 20th: after the list's last scrub, but before the issue's own.
        self.assertFalse(r.findings['seen'].conclusive)
        self.assertIn('since 2026-11-21', r.findings['seen'].steps[-1].says)

    def test_the_mouse(self):
        class Window:
            def getmaxyx(self):
                return 40, 160

            def addnstr(self, y, x, text, n, attr=0):
                pass
            erase = refresh = keypad = timeout = lambda self, *a: None
        copied = []
        real = triage_core.screen.copy
        self.addCleanup(setattr, triage_core.screen, 'copy', real)
        triage_core.screen.copy = lambda text: copied.append(text) or 'a test'
        ui = triage_core.screen.Screen(Window(), self.model)
        ui.draw()

        def mouse(y, x, pressed=True, motion=False):
            ui.event = triage_core.screen.Pointer(0, y, x, pressed, motion)
            ui.handle(triage_core.screen.MOUSE)
        # A drag of the line under the list makes the list taller.
        below = ui.divider
        mouse(below, 10)
        mouse(below + 4, 10, motion=True)
        mouse(below + 4, 10, pressed=False)
        ui.draw()
        self.assertEqual(ui.divider, below + 4)
        # A drag of the right-hand pane's edge makes it wider.
        mouse(10, ui.edge)
        mouse(10, ui.edge - 16, motion=True)
        mouse(10, ui.edge - 16, pressed=False)
        self.assertEqual(ui.side_share, (160 - (160 - 160 * 45 // 100 - 16)) * 100 // 160)
        ui.draw()
        # A drag over text copies it, as it is shown, from its pane alone.
        mouse(2, 1)
        mouse(3, 30, motion=True)
        mouse(3, 30, pressed=False)
        self.assertEqual(copied, [ui.shown(2)[1:].rstrip()[:ui.edge - 1].rstrip() + '\n' +
                                  ui.shown(3)[:31].rstrip()])
        self.assertTrue(copied[0].startswith('Needs a person now'))
        self.assertNotIn('│', copied[0])
        # A double click on a group opens it.
        group = next(y for y, key in ui.rows_at.items() if key and key[0] == 'g')
        mouse(group, 5)
        mouse(group, 5, pressed=False)
        mouse(group, 5)
        mouse(group, 5, pressed=False)
        self.assertIn(ui.rows_at[group], self.model.open)

    def test_recommendations_in_the_tracker_pane(self):
        title, lines = self.model.side(('i', 4))
        suggested = [text for text, colour, *_ in [l if isinstance(l, tuple) else (l, '')
                                                   for l in lines] if colour == 'suggest']
        self.assertEqual(suggested[0], '⇒ Recommended: Needs a person now: a bug that reports '
                                       'data corruption or loss')
        self.assertIn('⇒   Priority: Normal -> Urgent', suggested)
        # The tree did not read the priority to decide this: not marked ▶, but changed.
        self.assertIn('  priority: Normal   ⇒ Urgent', suggested)
        self.assertIn(f'  Tags:    ⇒ scrubbed-{update.today()}', suggested)
        # Nothing is recommended for what needs nothing.
        leave = issue(number=8, status='In Progress', assigned='A Dev')
        r = scrub.explain(snapshot.write(os.path.join(self.cache, 'issues'), leave, {}, NAMES,
                                         TAKEN))
        self.model.results.append(r)
        self.assertFalse(any('Recommended' in str(l) for l in self.model.side(('i', 8))[1]))

    def test_the_tags_bug_scrub_keeps(self):
        def run(day):
            return f'https://pulpito.ceph.com/someone-2026-11-{day}_10:00:00-rados-main-distro-default-trial/1'
        made = [(issue(number=10, assigned='A Dev', journals=[
                    entry('A Dev', '2026-11-21T00:00:00Z', ' '.join(run(d) for d in ('01', '10', '20')))]),
                 {}),
                (issue(number=11, assigned='A Dev', journals=[
                    entry('A Dev', '2026-11-21T00:00:00Z', f'{run("19")} {run("20")}')]),
                 {'tags': [tags.HIT_LIST]}),
                (issue(number=12, assigned='A Dev', journals=[
                    entry('A Dev', '2026-11-21T00:00:00Z', run('20'))]), {}),
                (dict(issue(number=13, assigned='A Dev'), relations=[
                    {'issue_id': n, 'issue_to_id': 13, 'relation_type': 'duplicates'}
                    for n in (20, 21, 22)]), {}),
                (dict(issue(number=14), created_on='2026-11-20T00:00:00Z'),
                 {'reporter': {'name': 'Someone New', 'issues': 1}}),
                # Someone's runs of their own branch: they reproduced it, no more.
                (issue(number=15, assigned='A Dev', journals=[entry('A Dev', '2026-11-21T00:00:00Z', ' '.join(
                    f'https://pulpito.ceph.com/dev-2026-11-{d}_10:00:00-rados-wip-dev-idea-'
                    'distro-default-trial/1' for d in ('18', '19', '20')))]), {})]
        for m, context in made:
            self.model.results.append(scrub.explain(snapshot.write(
                os.path.join(self.cache, 'issues'), m, {}, NAMES, TAKEN, context)))
        self.model.held = {tags.HIT_LIST: [99, 11]}
        known = {f.issue: f for f in (self.model.facts(r) for r in self.model.results)}
        self.assertEqual((known[10].window, known[10].first_seen, known[10].last_seen),
                         (3, '2026-11-01', '2026-11-20'))
        self.assertEqual(known[13].duplicated_by, [20, 21, 22])
        self.assertEqual(known[15].runs, {})
        self.assertEqual(known[4].corruption, 'return stale data')
        self.assertTrue(known[14].new)
        self.assertEqual([f.issue for f in tags.hit_list(known.values())], [10, 11])
        self.assertEqual([c.line().split(':')[0:2] for c in self.model.tag_plan()], [
            ['#4', ' +data-integrity'], ['#10', ' +teuthology-top-10'], ['#13', ' +many-duplicates'],
            ['#14', ' +new-reporter'], ['#99', ' -teuthology-top-10']])
        # One of two who split the scrub has only the odd issues, but the top ten of the
        # whole list, and plans the tag changes of its issues alone.
        odd = screen.Model(self.model.everything, 'test', self.directory, FakeTracker(),
                           held=self.model.held, shard=(2, 2))
        self.assertEqual(sorted(r.issue.id for r in odd.results), [1, 3, 11, 13, 15])
        self.assertEqual(odd.top(), [10, 11])
        self.assertEqual([c.issue for c in odd.tag_plan()], [13, 99])
        odd.order = 'tags'
        rows = odd.rows()
        self.assertTrue(next(r.text for r in rows if r.key is None).startswith(
            'Teuthology top ten: seen in the most QA runs in the last four weeks (1)'))
        self.assertIn('★2 ', next(r.text for r in rows if '#11 ' in r.text))
        # The tags order: the top ten first, by rank, then the other tags, then the rest.
        self.model.order = 'tags'
        rows = self.model.rows()
        self.assertEqual([r.text.split(':')[0] for r in rows if r.key is None], [
            'Teuthology top ten', 'Data integrity', 'Many duplicates', 'New reporters',
            'Updated in the last 21 days, by what they need (5)'])
        texts = [r.text for r in rows]
        self.assertIn('★3 osd: an assert', next(t for t in texts if '#10 ' in t))
        self.assertIn('!! ', next(t for t in texts if '#4 ' in t))
        self.assertIn('×3 ', next(t for t in texts if '#13 ' in t))
        self.assertIn('+new ', next(t for t in texts if '#14 ' in t))
        self.assertIn('  Seen in 3 QA runs: 3 in the last 28 days, 1 in the last 7; first '
                      '2026-11-01, last 2026-11-20', self.model.detail(('i', 10)))
        self.assertIn('5 tag changes to send (T)', self.model.summary())
        # T sends them all at once, once the person says yes; each only tags its issue.
        self.model.send_tags(FakeUI(), None)
        self.assertEqual(self.model.tracker.sent, [])
        self.model.key = 'secret'
        writer = FakeTracker(key='secret', tags=f'keep-me, {tags.HIT_LIST}')
        self.model.writer = lambda: writer
        self.model.send_tags(FakeUI(yes=False), None)
        self.assertEqual(writer.sent, [])
        self.model.send_tags(FakeUI(), None)
        self.assertEqual([(url.rsplit('/', 1)[1], body['issue']) for _, url, body in writer.sent][-1],
                         ('99.json', {'tag_list': 'keep-me', 'suppress_mail': '1'}))
        self.assertEqual(writer.sent[0][2]['issue'],
                         {'tag_list': f'keep-me, {tags.HIT_LIST}, data-integrity',
                          'suppress_mail': '1'})
        self.assertEqual(self.model.tag_plan(), [])

    def test_proposals(self):
        result = self.model.result(1)
        self.assertEqual((update.propose(result).status, update.propose(result).action),
                         ('Triaged', 'triage'))
        u = update.Update(5, duplicate_of=7, notes='Same.')
        tracker = FakeTracker(key='k')
        tracker.sent.clear()
        update.send(tracker, u, tracker.names(), {}, {})
        self.assertEqual([(method, url, body) for method, url, body in tracker.sent], [
            ('POST', 'https://tracker.ceph.com/issues/5/relations.json',
             {'relation': {'issue_to_id': 7, 'relation_type': 'duplicates'}}),
            ('PUT', 'https://tracker.ceph.com/issues/5.json', {'issue': {'notes': 'Same.'}})])
        with self.assertRaises(ValueError):
            update.payload(update.Update(5, status='Nonsense'), tracker.names(), {}, {})

    def test_the_screen_draws_and_takes_keys(self):
        pieces = {}

        class Window:
            def getmaxyx(self):
                return 30, 100

            def addnstr(self, y, x, text, n, attr=0):
                pieces.setdefault(y, {})[x] = text[:n]

            def erase(self):
                pieces.clear()
            refresh = keypad = timeout = lambda self, *a: None

        def line(y):
            out = ''
            for x, text in sorted(pieces.get(y, {}).items()):
                out = out[:x].ljust(x) + text + out[x + len(text):]
            return out.rstrip()
        ui = triage_core.screen.Screen(Window(), self.model)
        ui.draw()
        self.assertTrue(line(0).startswith(' bug_scrub review  test'))
        self.assertTrue(line(2).startswith(' Needs a person now'))
        self.assertTrue(line(3).startswith('>  1 [ ] #4'))
        self.assertIn('space agree', ''.join(line(y) for y in range(24, 30)))
        # The keys that cost AI, on lines of their own.
        self.assertIn('Costs AI:  i summarise', [line(y).split('│')[0].strip()
                                                 for y in range(22, 30)])
        for code in (triage_core.screen.curses.KEY_DOWN, ord('+')):
            self.assertTrue(ui.handle(code))
        ui.draw()
        self.assertTrue(any(line(y).startswith('       [ ] #1') for y in range(30)))
        ui.handle(ord(' '))
        self.assertEqual(set(self.model.state.agreed), {1, 2})
        self.assertFalse(ui.handle(ord('q')))
        # 100 columns is too narrow for the tracker's pane on the right: tab goes from the
        # list to the details, and back.
        self.assertFalse(any('on the tracker' in line(y) for y in range(30)))
        ui.handle(9)
        ui.handle(9)
        self.assertEqual(ui.focus, 'list')

    def test_the_tracker_on_the_right(self):
        pieces = {}

        class Window:
            def getmaxyx(self):
                return 40, 160

            def addnstr(self, y, x, text, n, attr=0):
                pieces.setdefault(y, {})[x] = text[:n]

            def erase(self):
                pieces.clear()
            refresh = keypad = timeout = lambda self, *a: None

        def right(y):
            return ''.join(text for x, text in sorted(pieces.get(y, {}).items()) if x > 88)
        ui = triage_core.screen.Screen(Window(), self.model)
        ui.draw()
        # The issue chosen, #4, as the tracker shows it, the lines the tree read marked.
        self.assertIn('#4 on the tracker', right(2))
        self.assertIn('#4 osd: an assert in recovery', right(3))
        shown = [right(y) for y in range(3, 37)]
        self.assertIn('▶ status: Fix Under Review', shown)
        self.assertIn('  Backport: squid', shown)
        # Further down the pane, as its lines say.
        below = [line for line, _, _ in ui.side_lines]
        self.assertIn('▶ Reads return stale data.', below)
        self.assertIn('PR 9: https://github.com/ceph/ceph/pull/9', below)
        # tab: the details, then the tracker's pane, whose lines the keys scroll.
        ui.handle(9)
        ui.handle(9)
        self.assertEqual(ui.focus, 'side')
        ui.handle(triage_core.screen.curses.KEY_DOWN)
        ui.draw()
        # The keys move a line of the pane; the list stays put.
        self.assertTrue(right(2).startswith('> #4 on the tracker: line 2 of '))
        self.assertEqual(ui.selected, 0)
        # enter on a line that is no block's opens nothing, and breaks nothing; on a
        # field, it asks what it should be (here, the person says nothing).
        asked = []
        ui.choose = lambda title, *a, **k: asked.append(title)
        ui.ask = lambda question, *a, **k: asked.append(question)
        for line_at in range(0, len(ui.side_lines)):
            ui.side_line = line_at
            self.assertTrue(ui.handle(10))
        self.assertIn('#4: status (now Fix Under Review)', asked)
        self.assertEqual(self.model.state.drafts, {})
        self.assertEqual(triage_core.screen.parts(('a', 'sure')), ('a', 'sure', None))
        # v hides it, and the keys go back to the list.
        ui.handle(ord('v'))
        ui.draw()
        self.assertEqual((ui.focus, right(2)), ('list', ''))
        title, lines = self.model.side(next(r.key for r in self.model.rows()
                                            if r.key and r.key[0] == 'g'))
        self.assertEqual(title, '#1 on the tracker, the first of 2')

    def test_new_issues_are_spread_among_active_developers(self):
        Developer = developers.Developer
        devs = [Developer('a', 'Ann Osd', 1, merged=20, areas={'osd': 15, 'scrub': 3}, load=2),
                Developer('b', 'Bo Mon', 2, merged=10, areas={'mon': 9}, load=1),
                Developer('c', 'Cy Busy', 3, merged=30, areas={'osd': 20}, load=40)]
        self.model.developers = devs
        for n in (21, 22):
            self.model.results.append(scrub.explain(snapshot.write(
                os.path.join(self.cache, 'issues'),
                dict(issue(number=n), created_on='2026-11-20T00:00:00Z'), {}, NAMES, TAKEN)))
        given = self.model.owners()
        # #21 and #22 are new, and nobody owns them. #1 and #2 nobody owns either, but
        # they are not new; #3 is A Dev's, and #4 has a PR.
        self.assertEqual(sorted(given), [21, 22])
        # Both are in osd: the first to Ann, whose PRs are there and who has little
        # assigned; the second spread to whoever is next, not Ann again.
        self.assertEqual(given[21][0], 'Ann Osd')
        self.assertNotEqual(given[22][0], 'Ann Osd')
        u = self.model.proposal(self.model.result(21))
        self.assertEqual(u.assignee, 'Ann Osd')
        self.assertIn('Assigned to: nobody -> Ann Osd (20 core PRs merged in 90 days (15 in osd);'
                      ' 2 open issues assigned)', update.describe(u, self.model.result(21).issue))
        self.assertEqual(self.model.choices(self.model.result(21), 'people')[:4],
                         [update.NOBODY, 'Bo Mon', 'Ann Osd', 'Cy Busy'])
        fields, _ = update.payload(u, FakeTracker().names(), {1: 'Ann Osd'}, {}, [])
        self.assertEqual(fields['assigned_to_id'], 1)
        # The areas of a PR's title, and of an issue.
        self.assertEqual(developers.areas_of_title('osd/scrubber: fix a race'), ['osd', 'scrub'])
        self.assertEqual(developers.areas_of_title('mon,osd: two'), ['mon', 'osd'])
        self.assertEqual(developers.areas_of_title('no colon here'), [])
        self.assertEqual(developers.areas_of_issue('FastEC: peering resets a shard', 'EC Pools'),
                         ['erasure-code'])

    def test_who_the_active_developers_are(self):
        class GitHub:
            repo = 'ceph/ceph'

            def get(self, path):
                if path.startswith('search/issues?'):
                    self.asked = path
                    return {'items': [{'user': {'login': 'ann'}, 'title': 'osd: one'},
                                      {'user': {'login': 'ann'}, 'title': 'osd/scrub: two'},
                                      {'user': {'login': 'bot[bot]'}, 'title': 'x: y'},
                                      {'user': {'login': 'zed'}, 'title': 'mon: not a member'}]}
                return {'name': {'users/ann': 'Ann Ósd', 'users/zed': 'Zed'}[path]}

        class Tracker:
            def get(self, path, **params):
                return {'memberships': [{'user': {'id': 7, 'name': 'Ann Osd'}}],
                        'total_count': 1}

            def count(self, arg):
                self.counted = arg
                return 4
        github, tracker = GitHub(), Tracker()
        devs = developers.read(tracker, github, 'rados', datetime.date(2026, 11, 26))
        self.assertEqual([(d.login, d.name, d.tracker_id, d.merged, d.areas, d.load) for d in devs],
                         [('ann', 'Ann Osd', 7, 2, {'osd': 2, 'scrub': 1}, 4)])
        self.assertIn('merged%3A%3E%3D2026-08-28', github.asked)
        self.assertEqual(tracker.counted,
                         'projects/rados/issues.json?assigned_to_id=7&status_id=o')
        # Kept a week, and read again after.
        path = os.path.join(self.cache, 'developers.json')
        fetched = []

        def fetch():
            fetched.append(1)
            return devs
        day = datetime.date(2026, 11, 26)
        self.assertEqual(developers.cached(path, fetch, day), devs)
        self.assertEqual(developers.cached(path, fetch, day + datetime.timedelta(days=6)), devs)
        self.assertEqual(len(fetched), 1)
        developers.cached(path, fetch, day + datetime.timedelta(days=7))
        self.assertEqual(len(fetched), 2)


class TestGitHubAndLogins(unittest.TestCase):
    def test_github_is_read_signed_in_or_says_how_to_be(self):
        asked = []

        def refuse(url, headers=None):
            asked.append(headers)
            raise urllib.error.HTTPError(url, 403, 'rate limit exceeded', {}, None)
        with mock.patch.object(web, 'get_text', refuse), \
                mock.patch.object(web.shutil, 'which', return_value=None):
            github = web.GitHub(environ={})
            self.assertFalse(github.access()[1])
            self.assertIn('60 requests an hour', github.access()[0])
            with self.assertRaises(web.NotSignedIn) as e:
                github.pull(9)
            self.assertIn('gh auth login', str(e.exception))
            # With a token from the environment, it is sent, and a refusal is GitHub's own.
            github = web.GitHub(environ={'GH_TOKEN': 'abc'})
            self.assertTrue(github.access()[1])
            with self.assertRaises(urllib.error.HTTPError):
                github.pull(9)
            self.assertEqual(asked[-1]['Authorization'], 'Bearer abc')
        # gh, where it is signed in to github.com, and asked of github.com whatever host
        # it uses by default (a github.ibm.com sign-in, say).
        ran = []

        def run(argv, **_):
            ran.append(argv)
            return subprocess.CompletedProcess(argv, 0, '{"number": 9}', '')
        with mock.patch.object(web.shutil, 'which', return_value='/usr/bin/gh'), \
                mock.patch.object(web.subprocess, 'run', run):
            github = web.GitHub(environ={})
            self.assertEqual(github.get('repos/ceph/ceph/pulls/9'), {'number': 9})
            self.assertTrue(github.access()[1])
        self.assertEqual(ran, [['gh', 'auth', 'status', '--hostname', 'github.com'],
                               ['gh', 'api', '--hostname', 'github.com', 'repos/ceph/ceph/pulls/9']])

    def test_check_says_how_github_is_read(self):
        from bug_scrub.cli import github_checks

        class GitHub:
            def access(self):
                return 'with no sign-in: ...', False

            def get(self, path):
                return {'resources': {'core': {'remaining': 3, 'limit': 60}}}
        self.assertEqual(github_checks(GitHub()), ['GitHub: read with no sign-in: ...',
                                                   'GitHub: 3 of 60 requests left this hour'])

    def test_a_snapshot_names_the_assignee_by_their_login(self):
        gets = []

        def get(url, headers=None):
            gets.append(url)
            if '/users/2.json' in url:
                return '{"user": {"id": 2, "login": "adev", "firstname": "A"}}'
            raise urllib.error.HTTPError(url, 404, 'not found', {}, None)
        tracker = web.Tracker(get=get)
        self.assertEqual((tracker.login(2), tracker.login(2), tracker.login(3)),
                         ('adev', 'adev', None))
        self.assertEqual(sum('/users/2.json' in g for g in gets), 1)
        cache = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, cache)

        class GitHub:
            def pull(self, number):
                return pull(number)
        made = issue(assigned='A Dev', subject='a subject with nothing to search for')
        _, files = snapshot.take(tracker, GitHub(), 1000, cache, NAMES, issue=made)
        self.assertIn('assigned login: adev', files.lines(snapshot.MAIN))


class TestCommandLine(unittest.TestCase):
    def test_reviewing_is_what_it_does_unless_told_otherwise(self):
        from bug_scrub.cli import with_command
        self.assertEqual(with_command([]), ['review'])
        self.assertEqual(with_command(['rados']), ['review', 'rados'])
        url = 'https://tracker.ceph.com/projects/rados/issues?set_filter=1'
        self.assertEqual(with_command(['--cache', '/c', url]), ['--cache', '/c', 'review', url])
        self.assertEqual(with_command(['--library=/l']), ['--library=/l', 'review'])
        self.assertEqual(with_command(['review', '--plain']), ['review', '--plain'])
        self.assertEqual(with_command(['run', 'rados']), ['run', 'rados'])
        self.assertEqual(with_command(['--help']), ['--help'])

    def test_a_day_for_the_scrub_before_is_a_scrub_of_its_own(self):
        from bug_scrub import cli
        directory = tempfile.mkdtemp(prefix='bug_scrub-cli-')
        self.addCleanup(shutil.rmtree, directory)

        def review(**given):
            return argparse.Namespace(**dict({'command': 'review', 'fresh': False,
                                              'again': False, 'since': None}, **given))
        # Not scrubbed yet: the review scrubs it.
        self.assertFalse(cli.opens_last(review(), directory))
        scrub.save([], directory)
        # Scrubbed: the review opens that scrub, unless told to scrub it again, or given
        # the day of the scrub before, however long ago, which is read as of that day.
        self.assertTrue(cli.opens_last(review(), directory))
        self.assertFalse(cli.opens_last(review(fresh=True), directory))
        self.assertFalse(cli.opens_last(review(since='2026-10-01'), directory))
        self.assertFalse(cli.opens_last(review(command='run'), directory))
        with self.assertRaisesRegex(ValueError, '--since reads every issue again'):
            cli.run(review(again=True, since='2026-10-01'))
        self.assertEqual(cli.since_day('2026-10-01'), '2026-10-01')
        for wrong in ('10-01', '2026-13-01', '2026-10-01T00:00:00Z'):
            with self.assertRaises(argparse.ArgumentTypeError):
                cli.since_day(wrong)


class TestRequests(unittest.TestCase):
    def test_a_request_is_a_file_committed_alone(self):
        root = tempfile.mkdtemp(prefix='bug_scrub-requests-')
        self.addCleanup(shutil.rmtree, root)

        def git(*args):
            return subprocess.run(['git', '-C', root, *args], capture_output=True, text=True,
                                  check=True).stdout
        git('init', '-q')
        git('config', 'user.name', 'A Person')
        git('config', 'user.email', 'a.person@localhost')
        with open(os.path.join(root, 'other.txt'), 'w') as f:
            f.write('someone else\'s change\n')
        git('add', 'other.txt')
        path = requests.write(root, 'bug_scrub', 'Suggest an owner', 'From who scrubs.',
                              requests.person(root), today='2026-11-25')
        self.assertEqual(os.path.relpath(path, root),
                         'feature-requests/2026-11-25-suggest-an-owner.md')
        requests.commit(root, path)
        self.assertEqual(git('show', '--name-only', '--format=%s', 'HEAD').split(),
                         ['Feature', 'request:', 'Suggest', 'an', 'owner',
                          'feature-requests/2026-11-25-suggest-an-owner.md'])
        self.assertIn('A  other.txt', git('status', '--short'))
        (path, fields, text), = requests.listed(root)
        self.assertEqual((fields['by'], fields['status'], text),
                         ('A Person', 'proposed', 'From who scrubs.'))
        with self.assertRaises(ValueError):
            requests.write(root, 'bug_scrub', 'No text', ' ', 'A Person')

    def test_a_request_is_pushed_alone_and_made_again_onto_theirs(self):
        from bug_scrub import cli
        top = tempfile.mkdtemp(prefix='bug_scrub-requests-push-')
        self.addCleanup(shutil.rmtree, top)

        def git(where, *args):
            return subprocess.run(['git', '-C', where, *args], capture_output=True, text=True,
                                  check=True).stdout.strip()

        def clone(name):
            where = os.path.join(top, name)
            subprocess.run(['git', 'clone', '-q', remote, where], check=True, capture_output=True)
            git(where, 'config', 'user.name', f'Person {name}')
            git(where, 'config', 'user.email', f'{name}@localhost')
            return where

        def put(where, name, text, message):
            with open(os.path.join(where, name), 'w') as f:
                f.write(text)
            git(where, 'add', name)
            git(where, 'commit', '-q', '-m', message)
            git(where, 'push', '-q', 'origin', 'HEAD:main')
        remote = os.path.join(top, 'remote.git')
        subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', remote], check=True)
        other = clone('other')
        put(other, 'README.md', 'the tool\n', 'seed')
        mine = clone('mine')
        # The person is on a branch of their own, with changes staged and not.
        git(mine, 'checkout', '-q', '-b', 'work')
        with open(os.path.join(mine, 'wip.txt'), 'w') as f:
            f.write('staged\n')
        git(mine, 'add', 'wip.txt')
        with open(os.path.join(mine, 'README.md'), 'a') as f:
            f.write('changed\n')
        path = requests.write(mine, 'bug_scrub', 'Push requests', 'So others see them.',
                              'A Person', today='2026-12-08')
        requests.commit(mine, path)
        self.assertFalse(requests.pushed(mine, path))
        self.assertIsNone(requests.publish(mine, path))
        # On the remote's main: one commit, of the request alone, on what it had.
        self.assertEqual(git(remote, 'log', '--format=%s', 'main').splitlines(),
                         ['Feature request: Push requests', 'seed'])
        self.assertEqual(git(remote, 'show', '--name-only', '--format=', 'main'),
                         'feature-requests/2026-12-08-push-requests.md')
        # Here, nothing moved: the branch, the index and the working tree.
        self.assertEqual(git(mine, 'branch', '--show-current'), 'work')
        self.assertEqual(sorted(line.strip() for line in
                                git(mine, 'status', '--short').splitlines()),
                         ['A  wip.txt', 'M README.md'])
        self.assertTrue(requests.pushed(mine, path))
        self.assertIsNone(requests.publish(mine, path))
        self.assertEqual(len(git(remote, 'log', '--format=%s', 'main').splitlines()), 2)
        # Someone pushed first: it is made again, on top of theirs.
        git(other, 'pull', '-q', 'origin', 'main')
        put(other, 'other.txt', 'theirs\n', 'theirs')
        again = requests.write(mine, 'bug_scrub', 'Another', 'More.', 'A Person',
                               today='2026-12-08')
        requests.commit(mine, again)
        self.assertIsNone(requests.publish(mine, again))
        self.assertEqual(git(remote, 'log', '--format=%s', 'main').splitlines(),
                         ['Feature request: Another', 'theirs', 'Feature request: Push requests',
                          'seed'])
        # Someone pushes between its fetch and its push: its push is refused, and it is
        # made again on top of theirs.
        real, raced = requests._git, []

        def racing(root, *args, **kw):
            out = real(root, *args, **kw)
            if args[:1] == ('fetch',) and not raced:
                raced.append(True)
                git(other, 'pull', '-q', 'origin', 'main')
                put(other, 'race.txt', 'first\n', 'raced')
            return out
        racer = requests.write(mine, 'bug_scrub', 'Raced', 'Again.', 'A Person',
                               today='2026-12-08')
        requests.commit(mine, racer)
        with mock.patch.object(requests, '_git', racing):
            self.assertIsNone(requests.publish(mine, racer))
        self.assertEqual(git(remote, 'log', '--format=%s', 'main').splitlines()[:2],
                         ['Feature request: Raced', 'raced'])
        # From the command line: pushed when filed, unless --no-push; requests says which
        # are here only, and --push sends them.
        with mock.patch.object(cli, 'ROOT', mine), contextlib.redirect_stdout(io.StringIO()) as out:
            cli.request(argparse.Namespace(command='request', title='Third', text='Yes.',
                                           no_push=True))
            cli.request(argparse.Namespace(command='requests', push=False))
        self.assertIn('nothing was pushed (requests --push sends it)', out.getvalue())
        self.assertIn('Third  (feature-requests/', out.getvalue())
        self.assertIn('[here only: requests --push sends it]', out.getvalue())
        self.assertIn('4 feature requests open, 1 not pushed.', out.getvalue())
        with mock.patch.object(cli, 'ROOT', mine), contextlib.redirect_stdout(io.StringIO()) as out:
            cli.request(argparse.Namespace(command='requests', push=True))
            cli.request(argparse.Namespace(command='request', title='Fourth', text='Too.',
                                           no_push=False))
        self.assertIn('Pushed: Third', out.getvalue())
        self.assertIn('and pushed it to origin\'s main, for whoever works on bug_scrub to see. It '
                      'only asks for the feature: nothing is built until someone agrees with you '
                      'what it is.', out.getvalue())
        self.assertEqual(git(remote, 'log', '-1', '--format=%s', 'main'),
                         'Feature request: Fourth')
        # A checkout that is a directory of a bigger repository, as ceph's, pushes none.
        inner = os.path.join(mine, 'tool')
        os.makedirs(inner)
        lone = requests.write(inner, 'bug_scrub', 'Inner', 'No.', 'A Person', today='2026-12-08')
        self.assertIn('a directory of a bigger repository', requests.publish(inner, lone))


if __name__ == '__main__':
    unittest.main()
