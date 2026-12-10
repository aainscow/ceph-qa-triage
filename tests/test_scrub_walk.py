"""The bug scrub's walk, as the RADOS scrub's people do it
(https://pad.ceph.com/p/bug_scrub_brainstorm): from the last scrub, by priority, each
issue's latest update, where its PR is, the comment that says so, its status, PR
field and owner put right; a newly filed Urgent issue flagged for a person, and an
issue from teuthology that nobody owns given to whoever on the team wrote the code it
names."""

import datetime
import os
import shutil
import tempfile
import unittest

from test_scrub import LIBRARY, NAMES, TAKEN, FakeTracker, FakeUI, entry, issue, pull
from triage_core import learned
from triage_core.evidence import Directory

from bug_scrub import code, developers, lookups, profile, pulls, scrub, screen, snapshot, update
from bug_scrub.tree import core

QA_RUN = 'https://tracker.ceph.com/issues/83392'
BATCH = 'wip-bharath21-testing-20261121.045313-main'


def comment(body, when='2026-11-21T04:53:38Z', user='SrinivasaBharath'):
    return {'user': user, 'when': when, 'body': body}


class TestWhereAPRIs(unittest.TestCase):
    """What GitHub's comments and reviews of a PR say of where it is."""

    def test_the_qa_batches_it_is_in(self):
        said = [comment(f'This PR has been added to [{BATCH}]({QA_RUN}).'),
                comment(f'This PR has been removed from [{BATCH}]({QA_RUN}).',
                        '2026-11-25T09:27:35Z'),
                comment(f'This PR has been added to [{BATCH}]({QA_RUN}).', '2026-11-25T12:21:34Z')]
        self.assertEqual(pulls.batches(said), [{'name': BATCH, 'tracker': 83392,
                                                'added': '2026-11-25T12:21:34Z'}])
        self.assertEqual(pulls.batches(said[:2]), [])
        self.assertIsNone(pulls.approved(said))
        approved = said + [comment('RADOS Approved: https://tracker.ceph.com/projects/rados/wiki/'
                                   'MAIN#x', '2026-12-02T11:30:58Z', 'CJamesIBM')]
        self.assertEqual(pulls.approved(approved)['by'], 'CJamesIBM')

    def test_what_each_reviewer_thinks_now(self):
        reviews = [{'user': 'a', 'state': 'CHANGES_REQUESTED', 'when': '1'},
                   {'user': 'b', 'state': 'COMMENTED', 'when': '2'},
                   {'user': 'a', 'state': 'APPROVED', 'when': '3'},
                   {'user': 'c', 'state': 'CHANGES_REQUESTED', 'when': '4'},
                   {'user': 'c', 'state': 'DISMISSED', 'when': '5'}]
        self.assertEqual(pulls.verdicts(reviews), [{'user': 'a', 'state': 'APPROVED', 'when': '3'}])

    def test_read_with_its_qa_run_s_status(self):
        class GitHub:
            def pull(self, number):
                return pull(number, labels=['core', 'needs-qa', 'wip-bharath21-testing'])

            def reviews(self, number):
                return []

            def comments(self, number):
                return [comment(f'This PR has been added to [{BATCH}]({QA_RUN}).')]
        found = pulls.read(GitHub(), 72259, lambda n: {'status': 'QA Needs Approval',
                                                       'assigned': 'Laura Flores'})
        self.assertEqual(pulls.lines(found), [
            'reviews: none that approve or ask for changes',
            f'qa batch: {BATCH}, tracker 83392 (QA Needs Approval, Laura Flores), added '
            '2026-11-21'])


class TestTheCodeAnIssueNames(unittest.TestCase):
    FILES = ['src/osd/PeeringState.cc', 'src/osd/PeeringState.h', 'src/osd/PrimaryLogPG.cc',
             'src/include/interval_set.h', 'qa/workunits/rados/test.sh',
             'qa/tasks/ceph_manager.py', 'qa/standalone/scrub/osd-scrub-repair.sh']

    def test_the_most_telling_first(self):
        description = '\n'.join([
            'Seen in https://pulpito.ceph.com/someone-2026-11-20_10:00:00-rados-main-distro-x/',
            '/build/ceph-20.3.0/src/include/interval_set.h: 504: FAILED ceph_assert(!empty())',
            ' 3: (PrimaryLogPG::do_sparse_read(OpContext*)+0x2c) [0x55]',
            ' 4: (std::vector<int>::at(unsigned long)+0x1)',
            'File "/home/teuthworker/src/github.com_ceph_ceph-ci_abc/qa/tasks/ceph_manager.py"',
            'workunit rados/test.sh failed',
            '/build/ceph/src/osd/PeeringState.cc: In function \'void f()\''])
        self.assertEqual(code.named('osd: an assert', description, self.FILES), [
            ('src/osd/PeeringState.cc', 'the file of a failed assert', 7),
            ('qa/workunits/rados/test.sh', 'a workunit it ran', 6),
            ('src/osd/PrimaryLogPG.cc', 'the file of PrimaryLogPG, whose '
                                        'PrimaryLogPG::do_sparse_read it names', 3),
            ('src/include/interval_set.h', 'the file of a failed assert', 2)])
        self.assertEqual(code.named('', 'nothing here', self.FILES), [])

    def test_from_teuthology(self):
        self.assertTrue(code.from_teuthology(issue(description='https://pulpito.ceph.com/'
                                                   'a-2026-11-20_10:00:00-rados-main-distro-x/1')))
        made = issue()
        made['custom_fields'].append({'id': 1, 'name': 'Source', 'value': 'Q/A'})
        self.assertTrue(code.from_teuthology(made))
        self.assertFalse(code.from_teuthology(issue()))

    def test_who_wrote_it_kept_a_week(self):
        asked = []

        class GitHub:
            def files(self, ref='main'):
                asked.append('files')
                return TestTheCodeAnIssueNames.FILES

            def commits(self, path, since):
                asked.append(path)
                return [{'login': 'sseshasa'}, {'login': 'sseshasa'}, {'login': 'bill-scales'},
                        {'login': '', 'name': 'No Login'}]
        cache = tempfile.mkdtemp(prefix='bug_scrub-code-')
        self.addCleanup(shutil.rmtree, cache)
        today = datetime.date(2026, 12, 3)
        found = code.History(GitHub(), cache, today).context(
            'x', '/b/src/osd/PeeringState.cc: 12: FAILED ceph_assert(x)')
        self.assertEqual(found, {'named': [['src/osd/PeeringState.cc', 'the file of a failed '
                                            'assert', 1]],
                                 'since': '2025-12-03',
                                 'authors': {'src/osd/PeeringState.cc': [
                                     ['sseshasa', 2], ['bill-scales', 1], ['No Login', 1]]}})
        code.History(GitHub(), cache, today).context('x', 'src/osd/PeeringState.cc: 12: FAILED')
        self.assertEqual(asked, ['files', 'src/osd/PeeringState.cc'])


class TestTheLastScrub(unittest.TestCase):
    def test_the_day_the_scrub_s_people_updated_many_issues(self):
        def by(person, when):
            made = entry(person[1], when, 'Bump up')
            made['user']['id'] = person[0]
            return made
        laura, junior = (13065, 'Laura Flores'), (10217, 'Kamoltat (Junior) Sirivadhna')
        made = [issue(number=n, journals=[by(laura, '2026-11-18T20:00:00Z'),
                                          by(junior if n % 2 else laura, '2026-11-25T21:00:00Z')])
                for n in range(1, 7)]
        day, why = scrub.last_scrub(made, datetime.date(2026, 12, 3))
        self.assertEqual(day, '2026-11-25')
        self.assertIn('changed or commented on 6 of these issues that day', why)
        self.assertIn('Laura Flores', why)
        # Not a day on which they updated fewer, nor today's.
        self.assertEqual(scrub.last_scrub(made[:4], datetime.date(2026, 12, 3))[0], None)
        self.assertEqual(scrub.last_scrub(made, datetime.date(2026, 11, 25))[0], '2026-11-18')
        # Issues tagged as scrubbed say it, though fewer.
        tagged = entry('Someone', '2026-11-30T10:00:00Z')
        tagged['details'] = [{'property': 'attr', 'name': 'tag_list', 'old_value': '',
                              'new_value': 'scrubbed-2026-11-30'}]
        self.assertEqual(scrub.last_scrub(made + [issue(number=9, journals=[tagged])],
                                          datetime.date(2026, 12, 3)),
                         ('2026-11-30', '1 issue were tagged scrubbed-2026-11-30'))


class Base(unittest.TestCase):
    def setUp(self):
        self.cache = tempfile.mkdtemp(prefix='bug_scrub-walk-')
        self.addCleanup(shutil.rmtree, self.cache)
        separate = learned.separate()
        separate.__enter__()
        self.addCleanup(separate.__exit__, None, None, None)
        core.use(os.path.join(LIBRARY, 'nodes'))
        self.assertEqual(learned.UNLOADED, {})

    def walk(self, made, pulls=None, context=None):
        where = snapshot.write(os.path.join(self.cache, 'issues'), made, pulls or {}, NAMES, TAKEN,
                               context)
        r = scrub.explain(where)
        for finding in r.findings.values():
            self.assertEqual(finding.uncited(), [])
        return r


# PR 72259 as the pad's example has it: in a QA batch that waits for approval, by
# Kamoltat, while Radek is assigned the issue.
IN_QA = {'labels': ['core', 'needs-qa', 'wip-bharath21-testing'], 'author': 'kamoltat',
         'person': 'Kamoltat (Junior) Sirivadhna', 'reviews': [],
         'qa': [{'name': BATCH, 'tracker': 83392, 'added': '2026-11-25T12:21:34Z',
                 'status': 'QA Needs Approval', 'assigned': 'Laura Flores'}]}


class TestTheNodes(Base):
    def test_where_its_pr_is(self):
        def where(**pr):
            r = self.walk(issue(status='Fix Under Review', prs='72259', assigned='A Dev'),
                          {'72259': pull(72259, **pr)})
            found = r.findings['pr']
            return found.where, found.facts.get('comment')
        self.assertEqual(where(**IN_QA), ('pr/qa-approval', 'PR is waiting for QA approval.'))
        testing = dict(IN_QA, qa=[dict(IN_QA['qa'][0], status='QA Testing')])
        self.assertEqual(where(**testing), ('pr/qa-testing', 'PR is in QA testing.'))
        self.assertEqual(where(labels=['core', 'needs-qa'], reviews=[]),
                         ('pr/needs-qa', 'PR is waiting to be added to a QA batch.'))
        self.assertEqual(where(reviews=[]), ('pr/in-review', 'PR is waiting for review.'))
        self.assertEqual(where(reviews=[{'user': 'x', 'state': 'CHANGES_REQUESTED',
                                         'when': '2026-11-20'}]),
                         ('pr/changes-requested', 'PR has changes requested.'))
        self.assertEqual(where(reviews=[{'user': 'x', 'state': 'APPROVED', 'when': '2026-11-20'}]),
                         ('pr/approved', 'PR is approved, and needs the needs-qa label to be '
                                         'tested.'))
        self.assertEqual(where(draft=True), ('pr/draft', 'PR is still a draft.'))
        self.assertEqual(where(mergeable='dirty'),
                         ('pr/conflicts', 'PR needs a rebase: it has merge conflicts.'))
        self.assertEqual(where(**dict(IN_QA, approved={'by': 'CJamesIBM', 'when': '2026-12-02',
                                                       'text': 'RADOS Approved: x'})),
                         ('pr/rados-approved', 'PR is RADOS approved, and ready to merge.'))
        # A snapshot that did not read its QA batches still has its labels.
        self.assertEqual(where(labels=['core', 'wip-bharath21-testing']),
                         ('pr/in-qa', 'PR is in a QA batch.'))
        merged = self.walk(issue(status='Fix Under Review', prs='9', assigned='A Dev'),
                           {'9': pull(9, state='merged', merged='2026-11-20T00:00:00Z')})
        self.assertEqual((merged.findings['pr'].where, merged.findings['pr'].facts['action']),
                         ('pr/merged', 'leave'))

    def test_its_owner_is_who_wrote_its_pr(self):
        r = self.walk(issue(status='Fix Under Review', prs='72259', assigned='Radoslaw Zarzynski'),
                      {'72259': pull(72259, **IN_QA)})
        found = r.findings['fields']
        self.assertEqual((found.where, found.facts['owner'], found.facts['owner_pr']),
                         ('fields/wrong-owner', 'Kamoltat (Junior) Sirivadhna', 72259))
        # Not if they own it already, nor for a PR closed.
        r = self.walk(issue(status='Fix Under Review', prs='72259',
                            assigned='Kamoltat (Junior) Sirivadhna'),
                      {'72259': pull(72259, **IN_QA)})
        self.assertFalse(r.findings['fields'].conclusive)

    def test_a_pr_its_comments_link_to(self):
        linked = entry('A Dev', '2026-11-19T00:00:00Z', 'Fix: https://github.com/ceph/ceph/pull/77')
        made = issue(status='In Progress', assigned='A Dev', journals=[linked])
        self.assertEqual(snapshot.linked_prs(made), [(77, 'journal/0001.md')])
        r = self.walk(made, {'77': pull(77, person='A Dev', linked='journal/0001.md')})
        found = r.findings['fields']
        self.assertEqual((found.where, found.facts['pr']), ('fields/pr-not-named', 77))
        self.assertIn('whose description links to this issue', found.steps[-1].says)
        self.assertEqual(r.findings['pr'].where, 'pr/in-review')
        self.assertIn('linked in a comment', r.findings['pr'].steps[-1].says)
        # A PR that does not say it fixes it may be the one that broke it: for a person.
        r = self.walk(made, {'77': pull(77, person='A Dev', linked='journal/0001.md',
                                        body='Speeds up recovery.')})
        found = r.findings['fields']
        self.assertEqual((found.where, 'pr' in found.facts), ('fields/pr-not-named', False))
        self.assertIn('if that PR fixes it', found.steps[-1].says)
        self.assertFalse(r.findings['pr'].conclusive)
        self.assertEqual(update.propose(r).fields, {})
        # Nor one closed without merging, though it says it fixes it.
        r = self.walk(made, {'77': pull(77, state='closed', closed='2026-11-20T00:00:00Z',
                                        person='A Dev', linked='journal/0001.md')})
        self.assertNotIn('pr', r.findings['fields'].facts)

    def test_a_newly_filed_urgent_issue_is_for_a_person(self):
        made = dict(issue(), priority={'id': 6, 'name': 'Urgent'})
        r = self.walk(made)
        self.assertEqual((r.finding.where, r.action), ('urgent-new', 'flag'))
        # Filed since the last scrub, though triaged already.
        made = dict(issue(status='Triaged', assigned='A Dev'), priority={'id': 6, 'name': 'Urgent'},
                    created_on='2026-11-20T00:00:00Z')
        r = self.walk(made, context={'since': '2026-11-18T00:00:00Z'})
        self.assertEqual(r.action, 'flag')
        self.assertEqual(self.walk(made, context={'since': '2026-11-21T00:00:00Z'}).finding.where,
                         'triaged/no-pr')

    def test_who_on_the_team_wrote_the_code_it_names(self):
        context = {'code': {'named': [['src/osd/PeeringState.cc', 'the file of a failed assert', 3]],
                            'since': '2025-12-03',
                            'authors': {'src/osd/PeeringState.cc': [['sseshasa', 13],
                                                                    ['outsider', 9],
                                                                    ['bill-scales', 7]]},
                            'team': {'sseshasa': 'Sridhar Seshasayee', 'bill-scales': 'Bill Scales'}}}
        r = self.walk(issue(), context=context)
        found = r.findings['owner']
        self.assertEqual((found.where, found.facts['candidates']),
                         ('owner/code', {'Sridhar Seshasayee': 13, 'Bill Scales': 7}))
        self.assertIn('assign', [a for a, _, _ in r.suggestions()])
        self.assertEqual(Directory(r.where).text('code/history.txt').splitlines(), [
            'named: src/osd/PeeringState.cc, the file of a failed assert, description.md:3',
            'since: 2025-12-03',
            'authors: src/osd/PeeringState.cc: sseshasa 13 = Sridhar Seshasayee; outsider 9; '
            'bill-scales 7 = Bill Scales'])
        self.assertFalse(self.walk(issue(assigned='A Dev'), context=context)
                         .findings['owner'].conclusive)

    def test_comments_as_the_scrub_s_people_write_them(self):
        seen = {'since': '2026-11-18T00:00:00Z', 'seen': [
            ['2026-11-20T10:00:00Z', 'someone-2026-11-20_10:00:00-rados-main-distro-default-x/7',
             'Jo']]}
        r = self.walk(issue(assigned='A Dev'), context=seen)
        self.assertEqual(update.propose(r).notes,
                         'Bump up: Seen in 1 QA run since the last scrub, on 2026-11-18.')
        r = self.walk(issue(status='Fix Under Review', prs='72259', assigned='A Dev'),
                      {'72259': pull(72259, **IN_QA)}, context=seen)
        self.assertEqual(update.propose(r).notes, 'PR is waiting for QA approval.\nBump up: Seen in '
                                                  '1 QA run since the last scrub, on 2026-11-18.')
        # A status moved on, or a person to decide, says nothing by itself.
        self.assertEqual(update.propose(self.walk(issue())).notes, '')
        self.assertEqual(update.propose(self.walk(
            dict(issue(), priority={'id': 6, 'name': 'Urgent'}))).notes, '')

    def test_what_is_sent_does_every_step_at_once(self):
        r = self.walk(issue(status='Fix Under Review', prs='72259', assigned='Radoslaw Zarzynski'),
                      {'72259': pull(72259, **IN_QA)})
        u = update.propose(r)
        self.assertEqual((u.notes, u.assignee, u.why_assignee, u.status),
                         ('PR is waiting for QA approval.', 'Kamoltat (Junior) Sirivadhna',
                          'they wrote PR 72259', ''))
        self.assertIn('QA Needs Approval', u.why['comment'])
        lines = update.describe(u, r.issue, why=True)
        self.assertIn('Assigned to: Radoslaw Zarzynski -> Kamoltat (Junior) Sirivadhna (they wrote '
                      'PR 72259)', lines)
        self.assertEqual(lines[-2:-1], ['  PR is waiting for QA approval.'])
        self.assertTrue(lines[-1].startswith('    why: PR 72259 is in QA batch'))
        # A PR a comment links to is named, and the issue is Fix Under Review.
        linked = entry('A Dev', '2026-11-19T00:00:00Z', 'https://github.com/ceph/ceph/pull/77')
        r = self.walk(issue(status='In Progress', assigned='A Dev', journals=[linked]),
                      {'77': pull(77, person='A Dev', linked='journal/0001.md', reviews=[])})
        u = update.propose(r)
        self.assertEqual((u.fields, u.status, u.notes, u.assignee),
                         ({'Pull request ID': '77'}, 'Fix Under Review', 'PR is waiting for review.',
                          ''))
        self.assertEqual(u.why['status'], 'PR 77 fixes it, and is open')


class TestTheSpread(unittest.TestCase):
    def test_by_who_wrote_the_code(self):
        team = [developers.Developer('sseshasa', 'Sridhar Seshasayee', 1, 9, {'osd': 3}, load=4),
                developers.Developer('bill-scales', 'Bill Scales', 2, 9, {'osd': 3}, load=2),
                developers.Developer('other', 'An Other', 3, 20, {'mon': 9}, load=0)]
        wrote = {'Sridhar Seshasayee': 13, 'Bill Scales': 7}
        given = developers.spread([(1, ['osd'], wrote), (2, ['osd'], wrote), (3, ['mon'])], team)
        self.assertEqual(given[1][0], 'Bill Scales')
        self.assertIn('7 of their commits are to the code it names', given[1][1])
        self.assertEqual(given[2][0], 'Sridhar Seshasayee')
        self.assertEqual(given[3][0], 'An Other')


class TestTheLookups(unittest.TestCase):
    def test_who_a_pr_s_author_is_on_the_tracker(self):
        class GitHub:
            def user(self, login):
                return {'kamoltat': 'Kamoltat Sirivadhna'}.get(login, 'Someone Else')

        class Tracker:
            got = 0

            def get(self, path, **params):
                Tracker.got += 1
                return {'memberships': [{'user': {'id': 1, 'name': 'Kamoltat (Junior) Sirivadhna'}},
                                        {'group': {'id': 2, 'name': 'A group'}}],
                        'total_count': 2}
        cache = tempfile.mkdtemp(prefix='bug_scrub-lookups-')
        self.addCleanup(shutil.rmtree, cache)
        found = lookups.Lookups(Tracker(), GitHub(), cache, 'rados',
                                [developers.Developer('bill-scales', 'Bill Scales')])
        self.assertEqual(found.person('kamoltat'), 'Kamoltat (Junior) Sirivadhna')
        self.assertEqual(found.person('bill-scales'), 'Bill Scales')
        self.assertEqual(found.person('stranger'), '')
        self.assertEqual(Tracker.got, 1)


class TestTheWalkOnScreen(Base):
    def setUp(self):
        super().setUp()
        # Tags in the tracker's own Tags (tag_list); see test_scrub's TestTagsInAField.
        self.addCleanup(profile.use, profile.use(profile.Profile()))
        urgent = dict(issue(number=1), priority={'id': 6, 'name': 'Urgent'},
                      updated_on='2026-11-24T10:00:00Z')
        in_qa = dict(issue(number=2, status='Fix Under Review', prs='72259',
                           assigned='Radoslaw Zarzynski',
                           journals=[entry('Radoslaw Zarzynski', '2026-11-18T21:00:00Z',
                                           'Went into QA.')]),
                     updated_on='2026-11-18T21:00:00Z')
        high = dict(issue(number=3, assigned='A Dev'), priority={'id': 5, 'name': 'High'},
                    updated_on='2026-11-20T10:00:00Z')
        old = dict(issue(number=4, assigned='A Dev'), updated_on='2026-10-01T10:00:00Z')
        pulls_of = {2: {'72259': pull(72259, **IN_QA)}}
        self.results = [scrub.explain(snapshot.write(os.path.join(self.cache, 'issues'), m,
                                                     pulls_of.get(m['id'], {}), NAMES, TAKEN))
                        for m in (urgent, in_qa, high, old)]
        self.directory = os.path.join(self.cache, 'scrubs', 'test')
        self.model = screen.Model(self.results, 'test', self.directory, FakeTracker(key='k'),
                                  key='k', by='A Person',
                                  last={'day': '2026-11-18', 'why': 'Laura Flores changed or '
                                                                    'commented on 9 of these '
                                                                    'issues that day'})
        # What is sent goes to a fake tracker, never to the real one.
        self.writer = FakeTracker(key='k')
        self.model.writer = lambda: self.writer

    def test_from_the_last_scrub_by_priority(self):
        rows = self.model.rows()
        self.assertEqual([r.text for r in rows if r.key is None], [
            'Needs a person now (1)', 'High (1)', 'Normal (1)',
            'Not updated since the last scrub, by what they need (1)'])
        # The rest is a group a need; a group of one is its issue's row.
        self.assertEqual([r.key for r in rows if r.key and r.key[0] == 'i'],
                         [('i', 1), ('i', 3), ('i', 2), ('i', 4)])
        self.assertIn('⚑', next(r.text for r in rows if r.key == ('i', 1)))
        self.assertIn('The scrub since 2026-11-18 (Laura Flores changed or commented on 9 of these '
                      'issues that day; D changes it): 3 issues updated, 0 sent',
                      self.model.summary())
        # D moves the last scrub, and so what the scrub walks through.
        self.model.set_since(FakeUI(asked=['2026-11-19']), ('i', 1))
        self.assertEqual([r.key for r in self.model.rows() if r.key and r.key[0] == 'i'],
                         [('i', 1), ('i', 3), ('i', 2), ('i', 4)])
        self.assertEqual([r.text for r in self.model.rows() if r.key is None][-1],
                         'Not updated since the last scrub, by what they need (2)')
        self.assertEqual(screen.State(self.directory).since, '2026-11-19')
        self.model.set_since(FakeUI(asked=['not a day']), ('i', 1))
        self.assertEqual(self.model.since(), '2026-11-19')

    def test_r_scrubs_again_as_of_the_day_d_gave(self):
        scrub.save(self.results, self.directory, '2026-11-25T00:00:00Z',
                   last={'day': '2026-11-18', 'why': 'found'})
        asked = []

        def rescrub(since):
            asked.append(since)
            scrub.save(self.results, self.directory, '2026-12-01T00:00:00Z',
                       last={'day': since, 'why': 'as you gave it'})
            return self.results

        def opened():
            return screen.Model(self.results, 'test', self.directory, FakeTracker(key='k'),
                                rescrub, last=scrub.last_scrub_kept(self.directory))
        model, ui = opened(), FakeUI(asked=['2026-10-01'])
        model.set_since(ui, ('i', 1))
        self.assertEqual(ui.said, ['The scrub walks through what was updated since 2026-10-01. '
                                   'What it says was seen or filed since is as of 2026-11-18: r '
                                   'scrubs again as of this one.'])
        # The day holds as the review opens this scrub again; r scrubs again as of it,
        # and then it is the new scrub's own.
        self.assertEqual(opened().since(), '2026-10-01')
        model.again(FakeUI(), ('i', 1))
        self.assertEqual(asked, ['2026-10-01'])
        self.assertEqual((model.since(), model.since_why(), model.state.since),
                         ('2026-10-01', 'as you gave it', ''))
        # A day given for an older scrub of the list is not a newer one's.
        model.set_since(FakeUI(asked=['2026-09-01']), ('i', 1))
        self.assertEqual(opened().since(), '2026-09-01')
        scrub.save(self.results, self.directory, '2026-12-03T00:00:00Z',
                   last={'day': '2026-12-02', 'why': 'found'})
        self.assertEqual(opened().since(), '2026-12-02')

    def test_the_steps_for_an_issue(self):
        steps = self.model.steps(self.model.result(2))
        self.assertEqual(steps[1], '  1. Latest update: 2026-11-18 21:00, Radoslaw Zarzynski: '
                                   '"Went into QA." (at the last scrub)')
        self.assertTrue(steps[2].startswith(f'  2. Its PR: PR 72259 is in QA batch {BATCH}'))
        self.assertEqual(steps[3], '  3. Comment: "PR is waiting for QA approval."')
        self.assertIn('     Status: Fix Under Review, as it is', steps)
        self.assertIn('     Pull request ID: 72259, as it is', steps)
        self.assertIn('     Assigned to: Radoslaw Zarzynski ⇒ Kamoltat (Junior) Sirivadhna: they '
                      'wrote PR 72259', steps)
        flagged = self.model.steps(self.model.result(1))
        self.assertTrue(flagged[1].startswith('  ⚑ Needs a person now: newly filed as Urgent: '
                                              'It is Urgent, and still New'))
        # The right-hand pane says why each change is suggested.
        title, lines = self.model.side(('i', 2))
        texts = [line[0] if isinstance(line, tuple) else line for line in lines]
        self.assertTrue(any(t.startswith('⇒       why: PR 72259 is in QA batch') for t in texts))

    def test_sent_then_the_next(self):
        class UI(FakeUI):
            chosen_key = None

            def select(self, key):
                self.chosen_key = key
        ui = UI(yes=True)
        self.model.users = lambda: {7: 'Kamoltat (Junior) Sirivadhna'}
        self.model.update(ui, ('i', 3))
        (method, url, body), = self.writer.sent
        self.assertEqual((method, url), ('PUT', 'https://tracker.ceph.com/issues/3.json'))
        self.assertEqual(ui.chosen_key, ('i', 2))
        self.assertIn('✉', next(r.text for r in self.model.rows() if r.key == ('i', 3)))
        self.assertIn('1 sent', self.model.summary())


if __name__ == '__main__':
    unittest.main()
