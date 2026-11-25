"""bug_scrub, and the parts of triage_core it is the first to use: the evidence of a
directory, the tracker's lists, snapshots of issues, its tree's nodes, and feature
requests."""

import os
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

from triage_core import learned, requests, tree, web
from triage_core.evidence import Directory, Hit

from bug_scrub import scrub, signature, sightings, snapshot
from bug_scrub.tree import core

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIBRARY = os.path.join(ROOT, 'bug_scrub_library')
TAKEN = '2026-11-25T00:00:00Z'
NAMES = {'status': {1: 'New', 2: 'In Progress', 11: 'Need More Info', 13: 'Fix Under Review',
                    18: 'Triaged'},
         'tracker': {1: 'Bug', 2: 'Feature'}, 'priority': {4: 'Normal', 6: 'Urgent'}}
RUN = 'someone-2026-11-20_10:00:00-rados-main-distro-default-trial'


def issue(status='New', kind='Bug', assigned=None, prs='', description='', journals=(),
          subject='osd: an assert in recovery', number=1000, backport='squid'):
    return {'id': number, 'subject': subject, 'project': {'id': 36, 'name': 'RADOS'},
            'tracker': {'id': 1, 'name': kind}, 'status': {'id': 1, 'name': status},
            'priority': {'id': 4, 'name': 'Normal'}, 'author': {'id': 1, 'name': 'A Reporter'},
            'assigned_to': {'id': 2, 'name': assigned} if assigned else None,
            'created_on': '2026-10-01T10:00:00Z', 'updated_on': '2026-11-20T10:00:00Z',
            'description': description, 'relations': [], 'journals': list(journals),
            'custom_fields': [{'id': 21, 'name': 'Pull request ID', 'value': prs},
                              {'id': 2, 'name': 'Backport', 'value': backport}]}


def pull(number, state='open', updated='2026-11-20T00:00:00Z', merged='', closed='',
         body='Fixes: https://tracker.ceph.com/issues/1000'):
    return {'number': number, 'title': f'osd: fix {number}', 'state': state, 'draft': False,
            'author': 'a-dev', 'base': 'main', 'created': '2026-10-02T00:00:00Z',
            'updated': updated, 'merged': merged, 'closed': closed, 'labels': ['core'],
            'merge_commit': '', 'body': body}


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


if __name__ == '__main__':
    unittest.main()
