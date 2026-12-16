"""People's marks of failed jobs on serve's pages: what they say, how the run's page
shows them, and the commits and the branch that propose them."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import yaml

from qa_triage import marks, proposal, runpage, serve
from qa_triage.db import Problem

RUN = 'vshankar-2026-12-07_17:48:43-fs-wip-vshankar-testing-20261207.160749-distro-default-trial'
TRACKER = 'https://tracker.ceph.com/issues/72673'
PR = 'https://github.com/ceph/ceph/pull/74718'
MAIL = 'https://lists.ceph.io/hyperkitty/list/dev@ceph.io/thread/ABC/'


def entry(job, verdict='new', **more):
    return dict({'run': RUN, 'job': job, 'status': 'fail', 'verdict': verdict,
                 'description': 'fs/multiclient/{tasks/cephfs_misc_tests}',
                 'reason': 'Test failure: test_unsafe_replay', 'baseline': [],
                 'notes': [], 'suspects': [], 'blamed': [], 'tree': None}, **more)


def git(directory, *args):
    return subprocess.run(['git', '-C', directory, *args], check=True, capture_output=True,
                          text=True).stdout.strip()


class TestCheck(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual([marks.kind_of(u) for u in (TRACKER, PR, MAIL, 'https://x.org/')],
                         ['tracker', 'pr', 'mail', 'other'])
        self.assertEqual(marks.short({'kind': 'pr', 'url': PR}), '#74718')

    def test_regression_needs_a_pr(self):
        mark, wrong = marks.check('regression', [TRACKER], by='Xiubo')
        self.assertIsNone(mark)
        self.assertIn('A regression needs the link of the PR that caused it', wrong)
        mark, wrong = marks.check('regression', [PR, '', PR], by='Xiubo')
        self.assertEqual(wrong, [])
        self.assertEqual(mark['links'], [{'kind': 'pr', 'url': PR}])

    def test_known_needs_a_link_and_everyone_a_name(self):
        _, wrong = marks.check('known', [], by='')
        self.assertEqual(len(wrong), 2)
        _, wrong = marks.check('new', ['javascript:alert(1)'], by='Xiubo')
        self.assertTrue(wrong[0].startswith('Not a web link'))
        self.assertEqual(marks.check('new', [], by='Xiubo')[1], [])

    def test_saved_and_taken_back(self):
        with tempfile.TemporaryDirectory() as folder:
            mark, _ = marks.check('new', [MAIL], by='Xiubo')
            marks.save(folder, ['1', '2'], mark)
            found = marks.attach([entry('1'), entry('3')], marks.load(folder))
            self.assertEqual(found[0]['mark']['what'], 'new')
            self.assertNotIn('mark', found[1])
            marks.save(folder, ['1', '2'], None)
            self.assertEqual(marks.load(folder), {})


class TestRunPage(unittest.TestCase):
    def test_marked_groups_move(self):
        regression, _ = marks.check('regression', [PR], by='Xiubo')
        new, _ = marks.check('new', [], by='Xiubo')
        self.assertEqual(runpage.section_of(entry('1', mark=regression)), 'caused')
        self.assertEqual(runpage.section_of(entry('1', mark=new)), 'confirmed-new')
        self.assertEqual(runpage.section_of(entry('1')), 'regression')

    def test_other_testing_branches_and_a_kind_that_fails_often(self):
        elsewhere = entry('1', peers=[['other-run', '5', True]])
        often = entry('2', reason='other', often='osd_type/crimson')
        self.assertEqual(runpage.section_of(elsewhere), 'elsewhere')
        self.assertEqual(runpage.section_of(often), 'often')
        # main failing it the same way comes first.
        self.assertEqual(runpage.section_of(dict(elsewhere, baseline=[['main', '3', True]])),
                         'on-main')
        # Every section has its short name, for its chip, and the page shows them.
        self.assertEqual(set(runpage.SHORT), {key for key, *_ in runpage.SECTIONS})
        page = runpage.render([elsewhere, often], editable=True)
        self.assertIn('<details class="sec" id="elsewhere">', page)
        self.assertIn('>Fails often<b>1</b>', page)

    def test_folded_with_a_button_only_where_served(self):
        mark, _ = marks.check('regression', [PR], by='Xiubo')
        results = [entry('1', mark=mark), entry('2', reason='other')]
        page = runpage.render(results, editable=True)
        self.assertIn('<details class="sec" id="caused">', page)
        self.assertNotIn('<details class="sec" id="caused" open', page)
        self.assertIn('>Change</a>', page)
        self.assertIn('>Triage</a>', page)
        self.assertIn('href="https://github.com/ceph/ceph/pull/74718"', page)
        self.assertIn("content:'\\25b8'", page)
        self.assertNotIn('/mark?', runpage.render(results))


class TestScripts(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'node checks the scripts')
    def test_pages_scripts_parse(self):
        from qa_triage import index
        with tempfile.TemporaryDirectory() as top:
            index.write([], top, triage='local', runs=[(RUN, [entry('1')], {'fail': 1}, True)])
            with open(os.path.join(top, 'index.html')) as f:
                page = f.read()
            for n, script in enumerate(re.findall(r'<script>(.*?)</script>', page, re.S)):
                path = os.path.join(top, f'{n}.js')
                with open(path, 'w') as f:
                    f.write(script)
                p = subprocess.run(['node', '--check', path], capture_output=True, text=True)
                self.assertEqual(p.returncode, 0, p.stderr)


class TestServe(unittest.TestCase):
    def test_finished(self):
        self.assertTrue(serve.finished({'pass': 3, 'fail': 1}))
        self.assertFalse(serve.finished({'pass': 3, 'running': 1}))
        self.assertFalse(serve.finished(None))

    def test_launcher(self):
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.dict(os.environ, {'XDG_DATA_HOME': ''}):
            entry, launch, icon = serve.install_launcher(
                ['--archive', 'https', '--set', 'git=/a b'], 8071, home=home)
            with open(entry) as f:
                self.assertIn(f'Exec={launch}\n', f.read())
            with open(launch) as f:
                said = f.read()
            self.assertIn("--set 'git=/a b' serve --port 8071 --open >>", said)
            self.assertTrue(os.access(launch, os.X_OK))
            self.assertTrue(entry.startswith(os.path.join(home, '.local', 'share')))
        self.assertFalse(serve.running(1))

    def test_done_until_triaged_again(self):
        with tempfile.TemporaryDirectory() as top:
            runs = os.path.join(top, 'runs')
            os.makedirs(os.path.join(runs, RUN))
            with open(os.path.join(runs, RUN, serve.quick_file()), 'w') as f:
                json.dump({'statuses': {'pass': 3, 'fail': 2},
                           'entries': [entry('1'), entry('2')]}, f)
            with open(os.path.join(runs, RUN, 'results.json'), 'w') as f:
                json.dump([entry('1')], f)
            site = serve.Site([], os.path.join(top, 'site'), runs, [])
            # A job that failed was not read: not done, and synced.
            self.assertEqual(site.triaged()[0][3], 'partly')
            site.make()
            with open(os.path.join(top, 'site', 'index.html')) as f:
                page = f.read()
            self.assertIn('>Sync new failures</button>', page)
            with open(os.path.join(runs, RUN, 'results.json'), 'w') as f:
                json.dump([entry('1'), entry('2')], f)
            site.make()
            with open(os.path.join(top, 'site', 'index.html')) as f:
                page = f.read()
            self.assertIn('Deep triage done', page)
            self.assertIn('data-full="1"', page)
            self.assertIn('>Triage again</button>', page)

    def test_merge_keeps_what_was_read(self):
        with tempfile.TemporaryDirectory() as top:
            runs = os.path.join(top, 'runs')
            os.makedirs(os.path.join(runs, RUN))
            where = os.path.join(runs, RUN, 'results.json')
            with open(where, 'w') as f:
                json.dump([entry('1'), entry('2')], f)
            added = os.path.join(top, 'added.json')
            with open(added, 'w') as f:
                json.dump([entry('3'), entry('2', verdict='duplicate')], f)
            site = serve.Site([], os.path.join(top, 'site'), runs, [])
            site._merge(RUN, added)
            with open(where) as f:
                found = {e['job']: e['verdict'] for e in json.load(f)}
            self.assertEqual(found, {'1': 'new', '2': 'duplicate', '3': 'new'})

    def test_mark(self):
        with tempfile.TemporaryDirectory() as top:
            runs = os.path.join(top, 'runs')
            os.makedirs(os.path.join(runs, RUN))
            with open(os.path.join(runs, RUN, 'results.json'), 'w') as f:
                json.dump([entry('1'), entry('2')], f)
            site = serve.Site([], os.path.join(top, 'site'), runs, [])
            wrong, page = site.mark(RUN, ['1'], {'what': 'regression', 'links': [PR],
                                                 'by': 'Xiubo'})
            self.assertEqual(wrong, [])
            self.assertTrue(page.endswith('#job-1'))
            self.assertEqual(site.entries_of(RUN)[0]['mark']['what'], 'regression')
            self.assertEqual(site.mark(RUN, ['9'], {'what': 'new', 'by': 'Xiubo'})[0],
                             ['No such run or jobs'])
            self.assertEqual(site.mark('../x', ['1'], {'what': 'new', 'by': 'Xiubo'})[0],
                             ['No such run or jobs'])


class TestProposal(unittest.TestCase):
    def setUp(self):
        self.top = tempfile.TemporaryDirectory()
        self.addCleanup(self.top.cleanup)
        top = self.top.name
        self.remote = os.path.join(top, 'remote.git')
        subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', self.remote], check=True)
        self.repo = os.path.join(top, 'repo')
        subprocess.run(['git', 'clone', '-q', self.remote, self.repo], check=True,
                       capture_output=True)
        git(self.repo, 'config', 'user.name', 'Tester')
        git(self.repo, 'config', 'user.email', 'tester@example.com')
        os.makedirs(os.path.join(self.repo, 'library', 'labels'))
        with open(os.path.join(self.repo, 'library', 'labels', '.keep'), 'w'):
            pass
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', 'start')
        git(self.repo, 'push', '-q', 'origin', 'HEAD:main')
        git(self.repo, 'remote', 'set-head', 'origin', 'main')
        self.proposal = proposal.Proposal(os.path.join(self.repo, 'library', 'labels'),
                                          os.path.join(top, 'cache'))

    def test_commit_and_push(self):
        record = Problem('72673', TRACKER, 'a known problem', 'product', {}, [])
        mark, _ = marks.check('known', [TRACKER, MAIL], note='Seen before', by='Xiubo')
        first = self.proposal.commit(RUN, [entry('1'), entry('2')], mark, [record])
        self.assertTrue(first)
        label = os.path.join(self.proposal.tree, 'library', 'labels',
                             RUN.replace(':', '_') + '.yaml')
        with open(label) as f:
            data = yaml.safe_load(f)
        self.assertEqual(data['jobs']['1']['problem'], '72673')
        self.assertEqual(data['jobs']['2']['links'], [TRACKER, MAIL])
        body = git(self.proposal.tree, 'log', '-1', '--format=%B')
        self.assertIn('Signed-off-by: Tester <tester@example.com>', body)
        self.assertIn(f'Mailing list: {MAIL}', body)
        self.assertNotIn('Co-Authored-By', body)
        # The checkout the library is read from is left as it was.
        self.assertFalse(os.path.exists(os.path.join(self.repo, 'library', 'labels',
                                                     RUN.replace(':', '_') + '.yaml')))
        regression, _ = marks.check('regression', [PR], by='Xiubo')
        self.proposal.commit(RUN, [entry('3')], regression, [record])
        with open(label) as f:
            self.assertEqual(yaml.safe_load(f)['jobs']['3']['pr'], 74718)
        status = self.proposal.status()
        self.assertEqual(len(status['commits']), 2)
        said = self.proposal.push(gh='')
        self.assertIn('Pushed', said)
        self.assertIn(status['branch'], git(self.remote, 'branch'))
        self.assertEqual(self.proposal.status()['commits'], [])
        self.assertIn('Pushed before', serve.changes_page(self.proposal))
        # The next mark starts a new branch.
        self.proposal.commit(RUN, [entry('4')], regression, [])
        self.assertNotEqual(self.proposal.status()['branch'], status['branch'])

    def test_marked_again_and_taken_back(self):
        new, _ = marks.check('new', [], by='Xiubo')
        known, _ = marks.check('known', [TRACKER], by='Xiubo')
        self.proposal.commit(RUN, [entry('1')], new, [])
        self.proposal.commit(RUN, [entry('1')], known, [])
        commits = self.proposal.commits()
        self.assertEqual(len(commits), 1)
        self.assertTrue(commits[0]['subject'].endswith('a known problem'))
        page = serve.changes_page(self.proposal)
        self.assertIn(commits[0]['id'], page)
        self.assertIsNone(self.proposal.commit(RUN, [entry('1')], None, []))
        self.assertEqual(self.proposal.commits(), [])

    def test_summary_of(self):
        self.assertEqual(proposal.summary_of("['Connection closed by h port 22', 'x']"),
                         'Connection closed by h port 22')
        self.assertEqual(len(proposal.summary_of('a ' * 300)), 200)
        self.assertEqual(proposal.summary_of(None), '')


if __name__ == '__main__':
    unittest.main()
