"""bug_scrub, and the parts of triage_core it is the first to use: the evidence of a
directory, the tracker's lists, snapshots of issues, and its tree's nodes."""

import os
import re
import shutil
import tempfile
import unittest

from triage_core import learned, tree, web
from triage_core.evidence import Directory, Hit

from bug_scrub import scrub, snapshot
from bug_scrub.tree import core

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIBRARY = os.path.join(ROOT, 'bug_scrub_library')
TAKEN = '2026-11-25T00:00:00Z'
NAMES = {'status': {1: 'New', 2: 'In Progress', 11: 'Need More Info', 13: 'Fix Under Review',
                    18: 'Triaged'},
         'tracker': {1: 'Bug', 2: 'Feature'}, 'priority': {4: 'Normal', 6: 'Urgent'}}


def issue(status='New', kind='Bug', assigned=None, prs='', description='', journals=(),
          subject='osd: an assert in recovery', number=1000):
    return {'id': number, 'subject': subject, 'project': {'id': 36, 'name': 'RADOS'},
            'tracker': {'id': 1, 'name': kind}, 'status': {'id': 1, 'name': status},
            'priority': {'id': 4, 'name': 'Normal'}, 'author': {'id': 1, 'name': 'A Reporter'},
            'assigned_to': {'id': 2, 'name': assigned} if assigned else None,
            'created_on': '2026-10-01T10:00:00Z', 'updated_on': '2026-11-20T10:00:00Z',
            'description': description, 'relations': [], 'journals': list(journals),
            'custom_fields': [{'id': 21, 'name': 'Pull request ID', 'value': prs},
                              {'id': 2, 'name': 'Backport', 'value': 'squid'}]}


def pull(number, state='open', updated='2026-11-20T00:00:00Z', merged='', closed=''):
    return {'number': number, 'title': f'osd: fix {number}', 'state': state, 'draft': False,
            'author': 'dev', 'base': 'main', 'created': '2026-10-02T00:00:00Z',
            'updated': updated, 'merged': merged, 'closed': closed, 'labels': ['core'],
            'merge_commit': '', 'body': 'Fixes: the assert'}


def entry(who, when, notes='', status=None):
    details = [{'property': 'attr', 'name': 'status_id', 'old_value': str(status[0]),
                'new_value': str(status[1])}] if status else []
    return {'id': 1, 'user': {'id': 3, 'name': who}, 'created_on': when, 'notes': notes,
            'details': details}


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

    def test_a_pr_github_could_not_give_is_said_so(self):
        where = snapshot.write(self.cache, issue(prs='5'), {'5': {'error': 'no answer'}}, NAMES)
        self.assertEqual(Directory(where).text('pr/5/error.txt'), 'no answer\n')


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

    def walk(self, made, pulls=None):
        where = snapshot.write(self.cache, made, pulls or {}, NAMES, TAKEN)
        r = scrub.explain(where)
        self.assertEqual(r.finding.uncited(), [])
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
            return self.walk(issue(status='Fix Under Review', prs='9'), {'9': pull(9, **pr)})
        self.assertEqual(self.walk(issue(status='Fix Under Review')).action, 'set-pr')
        self.assertEqual(fix().finding.where, 'fix-under-review/in-review')
        self.assertEqual(fix(updated='2026-08-01T00:00:00Z').action, 'ping-pr')
        r = fix(state='merged', merged='2026-11-20T00:00:00Z')
        self.assertEqual((r.finding.where, r.action), ('fix-under-review/merged', 'check-upkeep'))
        self.assertEqual(fix(state='merged', merged='2026-11-24T20:00:00Z').action, 'leave')
        self.assertEqual(fix(state='closed', closed='2026-11-01T00:00:00Z').action, 'new-fix')
        r = self.walk(issue(status='Fix Under Review', prs='9'), {'9': {'error': 'no'}})
        self.assertEqual((r.finding.conclusive, r.action), (False, 'undecided'))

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
        r = self.walk(issue(status='In Progress', prs='9'), {'9': pull(9)})
        self.assertEqual((r.finding.where, r.action), ('in-progress/pr-open', 'set-status'))
        r = self.walk(issue(status='In Progress', prs='9'),
                      {'9': pull(9, state='merged', merged='2026-11-01T00:00:00Z')})
        self.assertEqual(r.action, 'check-upkeep')

    def test_a_status_no_node_asks_about_is_undecided(self):
        r = self.walk(issue(status='Pending Backport'))
        self.assertEqual((r.finding.conclusive, r.finding.grows_at, r.action),
                         (False, 'pending-backport', 'undecided'))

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


if __name__ == '__main__':
    unittest.main()
