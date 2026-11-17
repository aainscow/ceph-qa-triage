import os
import subprocess
import tempfile
import unittest

from qa_triage import share

ENV = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t',
           GIT_COMMITTER_EMAIL='t@t', GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')


def git(*args):
    return subprocess.run(['git', *args], check=True, capture_output=True, text=True,
                          env=ENV).stdout.strip()


class TestShare(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='qa_triage-share-')
        self.env = os.environ.copy()
        os.environ.update({k: v for k, v in ENV.items() if k.startswith('GIT_')})
        # The shared library, as a bare repository, with a record in it.
        self.remote = os.path.join(self.root, 'qa-triage-db.git')
        seed = os.path.join(self.root, 'seed')
        os.makedirs(os.path.join(seed, 'problems'))
        with open(os.path.join(seed, 'problems', '100-a.yaml'), 'w') as f:
            f.write('id: "100"\n')
        git('init', '-q', '-b', 'main', seed)
        git('-C', seed, 'add', '-A')
        git('-C', seed, 'commit', '-q', '-m', 'seed')
        git('clone', '-q', '--bare', seed, self.remote)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)

    def test_a_library_in_a_directory_of_a_branch(self):
        # As a pull request into a bigger repository holds it: the library is a
        # directory of one of its branches.
        big = os.path.join(self.root, 'big')
        os.makedirs(os.path.join(big, 'src', 'other'))
        os.makedirs(os.path.join(big, 'lib', 'db', 'problems'))
        for rel, text in (('src/other/code.c', 'int x;\n'),
                          ('lib/db/problems/100-a.yaml', 'id: "100"\n')):
            with open(os.path.join(big, rel), 'w') as f:
                f.write(text)
        git('init', '-q', '-b', 'main', big)
        git('-C', big, 'add', '-A')
        git('-C', big, 'commit', '-q', '-m', 'big')
        git('-C', big, 'branch', 'wip-db')
        bare = os.path.join(self.root, 'big.git')
        git('clone', '-q', '--bare', big, bare)
        git('-C', bare, 'config', 'uploadpack.allowFilter', 'true')
        db = f'file://{bare}#wip-db:lib/db'
        self.assertEqual(share.parse(db), (f'file://{bare}', 'wip-db', 'lib/db'))
        cache = os.path.join(self.root, 'cache')
        directory = share.update(db, cache, [].append)
        self.assertEqual(directory, os.path.join(cache, 'db', 'big-wip-db', 'lib', 'db'))
        self.assertTrue(os.path.exists(os.path.join(directory, 'problems', '100-a.yaml')))
        # Only the library's directory is there.
        self.assertFalse(os.path.exists(os.path.join(cache, 'db', 'big-wip-db', 'src')))
        self.assertTrue(share.nested(directory))
        # A record and a node, which is pushed to the branch too: those who
        # may push to it cannot make branches beside it.
        with open(os.path.join(directory, 'problems', '200-b.yaml'), 'w') as f:
            f.write('id: "200"\n')
        os.makedirs(os.path.join(directory, 'nodes'))
        with open(os.path.join(directory, 'nodes', 'n.py'), 'w') as f:
            f.write('EXAMPLES = {}\n')
        self.assertEqual(share.changes(directory), {'problems': ['problems/200-b.yaml'],
                                                    'nodes': ['nodes/n.py']})
        self.assertRegex(share.publish(directory, 'Learned 200'), r'^Pushed 1 records, 1 nodes '
                                                                  r'to ')
        self.assertEqual(git('-C', bare, 'show', 'wip-db:lib/db/problems/200-b.yaml'), 'id: "200"')
        self.assertEqual(git('-C', bare, 'rev-parse', 'main'), git('-C', big, 'rev-parse', 'main'))

    def test_taking_and_sharing(self):
        cache = os.path.join(self.root, 'cache')
        said = []
        url = f'file://{self.remote}'
        directory = share.update(url, cache, said.append)
        self.assertEqual(directory, os.path.join(cache, 'db', 'qa-triage-db'))
        self.assertTrue(os.path.exists(os.path.join(directory, 'problems', '100-a.yaml')))
        self.assertEqual(share.update(url, cache, said.append), directory)
        # Something learned: a new record and a node.
        with open(os.path.join(directory, 'problems', '200-b.yaml'), 'w') as f:
            f.write('id: "200"\n')
        os.makedirs(os.path.join(directory, 'nodes'))
        with open(os.path.join(directory, 'nodes', 'crash.py'), 'w') as f:
            f.write('EXAMPLES = {}\n')
        self.assertEqual(share.summary(share.changes(directory)), '1 records, 1 nodes')
        # A change to a file it has, not staged: git status begins its line with a
        # space, which is not the path's.
        with open(os.path.join(directory, 'problems', '100-a.yaml'), 'a') as f:
            f.write('# changed\n')
        self.assertIn('problems/100-a.yaml', share.changes(directory)['problems'])
        subprocess.run(['git', '-C', directory, 'checkout', '--', 'problems/100-a.yaml'],
                       check=True)
        # Updating sets what was never shared aside, where git keeps it: the library is
        # not held back for it. stash pop brings it back, to share.
        share.update(url, cache, said.append)
        self.assertIn('had 1 records, 1 nodes changed here and never shared', said[-1])
        self.assertEqual(share.changes(directory), {})
        self.assertIn('qa_triage: 1 records, 1 nodes not shared, set aside on',
                      git('-C', directory, 'stash', 'list'))
        git('-C', directory, 'stash', 'pop', '-q')
        done = share.share(directory, gh=False)
        self.assertRegex(done, r'Pushed 1 records, 1 nodes as learned/\S+ to ')
        branch = done.split(' as ')[1].split(' ')[0]
        self.assertIn(f'refs/heads/{branch}', git('ls-remote', self.remote))
        # Still used here, while it is reviewed; and nothing more to share.
        self.assertTrue(os.path.exists(os.path.join(directory, 'problems', '200-b.yaml')))
        self.assertEqual(share.share(directory), 'Nothing to share: the library has no changes.')
        # Once merged, updating takes it, and keeps nothing twice.
        merge = os.path.join(self.root, 'merge')
        git('clone', '-q', self.remote, merge)
        git('-C', merge, 'merge', '-q', '--squash', f'origin/{branch}')
        git('-C', merge, 'commit', '-q', '-m', 'Merge what was learned')
        git('-C', merge, 'push', '-q', 'origin', 'main')
        share.update(url, cache, said.append)
        self.assertEqual(git('-C', directory, 'status', '--porcelain'), '')
        self.assertEqual(git('-C', directory, 'rev-parse', 'HEAD'),
                         git('-C', merge, 'rev-parse', 'HEAD'))

    def test_sync_and_publish(self):
        mine, theirs = os.path.join(self.root, 'mine'), os.path.join(self.root, 'theirs')
        for clone in (mine, theirs):
            git('clone', '-q', self.remote, clone)
        self.assertEqual(share.root(os.path.join(mine, 'problems')), os.path.realpath(mine))
        self.assertFalse(share.sync(mine))
        # Someone else learns something, and publishes it at once.
        with open(os.path.join(theirs, 'problems', '200-b.yaml'), 'w') as f:
            f.write('id: "200"\n')
        self.assertRegex(share.publish(theirs, 'Learned 200'), r'^Pushed 1 records to ')
        # Here, a change in progress is set aside while the library is brought up to
        # date, and put back.
        with open(os.path.join(mine, 'problems', '300-c.yaml'), 'w') as f:
            f.write('id: "300"\n')
        self.assertTrue(share.sync(mine))
        self.assertTrue(os.path.exists(os.path.join(mine, 'problems', '200-b.yaml')))
        self.assertTrue(os.path.exists(os.path.join(mine, 'problems', '300-c.yaml')))
        # Theirs moves on again before this is published: it is rebased onto it.
        with open(os.path.join(theirs, 'problems', '400-d.yaml'), 'w') as f:
            f.write('id: "400"\n')
        share.publish(theirs, 'Learned 400')
        self.assertRegex(share.publish(mine, 'Learned 300'), r'^Pushed 1 records to ')
        self.assertEqual(git('-C', mine, 'log', '--format=%s', '-3').splitlines(),
                         ['Learned 300', 'Learned 400', 'Learned 200'])
        self.assertEqual(share.publish(mine, 'again'),
                         'Nothing to publish: the library has no changes.')

    def test_a_change_is_committed_as_it_is_written(self):
        # A lesson's change is committed here at once, with what it is from, and nothing
        # else; publish pushes it. If someone pushed first, it is taken back, for the
        # checks again; if the push fails otherwise, it stays committed here.
        mine, theirs = os.path.join(self.root, 'mine'), os.path.join(self.root, 'theirs')
        for clone in (mine, theirs):
            git('clone', '-q', self.remote, clone)
        with open(os.path.join(mine, 'problems', '300-c.yaml'), 'w') as f:
            f.write('id: "300"\n')
        with open(os.path.join(mine, 'problems', '100-a.yaml'), 'a') as f:
            f.write('# a change of someone else here, not the lesson\n')
        message = f'Learned 300\n\n{share.TRAILER}: run/1'
        commit = share.commit_here(mine, ['problems/300-c.yaml'], message)
        self.assertEqual(git('-C', mine, 'rev-parse', 'HEAD'), commit)
        self.assertEqual(git('-C', mine, 'show', '--name-only', '--format=', 'HEAD'),
                         'problems/300-c.yaml')
        self.assertIn(f'{share.TRAILER}: run/1', git('-C', mine, 'log', '-1', '--format=%B'))
        self.assertIsNone(share.commit_here(mine, ['problems/300-c.yaml'], message))
        self.assertEqual(share.ahead(mine), {'problems': ['problems/300-c.yaml']})
        # Someone pushed first: taken back, to be checked again with theirs.
        with open(os.path.join(theirs, 'problems', '200-b.yaml'), 'w') as f:
            f.write('id: "200"\n')
        share.publish(theirs, 'Learned 200')
        with self.assertRaises(share.Moved):
            share.publish(mine, message, checked=True, own=['problems/300-c.yaml'])
        self.assertEqual(share.ahead(mine), {})
        # Made again on theirs, and pushed: only what the lesson wrote.
        git('-C', mine, 'stash', '-q')
        git('-C', mine, 'pull', '-q', '--rebase')
        git('-C', mine, 'stash', 'pop', '-q')
        with open(os.path.join(mine, 'problems', '300-c.yaml'), 'w') as f:
            f.write('id: "300"\n')
        share.commit_here(mine, ['problems/300-c.yaml'], message)
        self.assertRegex(share.publish(mine, message, checked=True, own=['problems/300-c.yaml']),
                         r'^Pushed 1 records to ')
        self.assertEqual(git('-C', theirs, 'ls-remote', self.remote, 'main').split()[0],
                         git('-C', mine, 'rev-parse', 'HEAD'))
        # Someone else's change here is neither committed nor pushed with it.
        self.assertIn('problems/100-a.yaml', share.changes(mine)['problems'])
        self.assertEqual(share.ahead(mine), {})

    def test_several_at_once_clone_it_once(self):
        # qa_triage started several times at once on an empty cache: each waits for
        # the one before, and finds its clone.
        import concurrent.futures
        cache = os.path.join(self.root, 'cache')
        db = f'file://{self.remote}'
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            got = list(pool.map(lambda _: share.update(db, cache, say=lambda *a: None),
                                range(4)))
        self.assertEqual(len(set(got)), 1)
        self.assertTrue(os.path.isdir(os.path.join(got[0], 'problems')))

    def test_commits_not_pushed_are_left_for_the_person(self):
        # A lesson's commit, not pushed: bringing the library up to date leaves it on
        # the library it was made on, and says whose it is, for qa_triage to ask the
        # person; it is pushed, onto what others pushed since, or deleted.
        cache, said = os.path.join(self.root, 'cache'), []
        url = f'file://{self.remote}'
        mine = share.update(url, cache, said.append)
        theirs = os.path.join(self.root, 'theirs')
        git('clone', '-q', self.remote, theirs)
        self.assertEqual(share.unpushed(mine), [])
        with open(os.path.join(mine, 'problems', '300-c.yaml'), 'w') as f:
            f.write('id: "300"\n')
        share.commit_here(mine, ['problems/300-c.yaml'],
                          f'Learned from r1/5: it is 300\n\nApproved.\n\n{share.TRAILER}: r1/5')
        # One made before commits had the trailer, by its subject; and one by hand.
        with open(os.path.join(mine, 'problems', '400-d.yaml'), 'w') as f:
            f.write('id: "400"\n')
        share.commit_here(mine, ['problems/400-d.yaml'], 'Learned from r2/7: it is 400')
        with open(os.path.join(mine, 'problems', '500-e.yaml'), 'w') as f:
            f.write('id: "500"\n')
        share.commit_here(mine, ['problems/500-e.yaml'], 'My own')
        with open(os.path.join(theirs, 'problems', '200-b.yaml'), 'w') as f:
            f.write('id: "200"\n')
        share.publish(theirs, 'Learned 200')
        before = git('-C', mine, 'rev-parse', 'HEAD')
        share.update(url, cache, said.append)
        self.assertEqual(git('-C', mine, 'rev-parse', 'HEAD'), before)
        self.assertEqual([(c['run'], c['job'], c['subject']) for c in share.unpushed(mine)],
                         [('r1', '5', 'Learned from r1/5: it is 300'),
                          ('r2', '7', 'Learned from r2/7: it is 400'), (None, None, 'My own')])
        self.assertEqual(share.behind(mine), 1)
        # Pushed: onto theirs.
        self.assertEqual(share.push_unpushed(mine), f'Pushed 3 changes to {url}.')
        self.assertEqual(git('-C', theirs, 'pull', '-q') or
                         git('-C', theirs, 'log', '--format=%s').splitlines(),
                         ['My own', 'Learned from r2/7: it is 400', 'Learned from r1/5: it is 300',
                          'Learned 200', 'seed'])
        self.assertEqual((share.unpushed(mine), share.behind(mine)), ([], 0))
        # Deleted: the library is as everyone has it; a change not committed stays.
        with open(os.path.join(mine, 'problems', '600-f.yaml'), 'w') as f:
            f.write('id: "600"\n')
        share.commit_here(mine, ['problems/600-f.yaml'], f'x\n\n{share.TRAILER}: r3/1')
        with open(os.path.join(mine, 'problems', '100-a.yaml'), 'a') as f:
            f.write('# mine\n')
        share.drop_unpushed(mine, said.append)
        self.assertEqual(share.unpushed(mine), [])
        self.assertFalse(os.path.exists(os.path.join(mine, 'problems', '600-f.yaml')))
        self.assertEqual(share.changes(mine), {'problems': ['problems/100-a.yaml']})
        # One whose change the remote has, as a squashed pull request of it: not one.
        git('-C', mine, 'checkout', '-q', '--', '.')
        with open(os.path.join(mine, 'problems', '700-g.yaml'), 'w') as f:
            f.write('id: "700"\n')
        share.commit_here(mine, ['problems/700-g.yaml'], f'x\n\n{share.TRAILER}: r4/1')
        with open(os.path.join(theirs, 'problems', '700-g.yaml'), 'w') as f:
            f.write('id: "700"\n')
        share.publish(theirs, 'Merged 700')
        share.update(url, cache, said.append)
        self.assertEqual(share.unpushed(mine), [])
        self.assertEqual(git('-C', mine, 'log', '-1', '--format=%s'), 'Merged 700')

    def test_changes_not_pushed_pushed_without_those_the_person_drops(self):
        # Three lessons' commits, not pushed: a record (300), an edit of it, and another
        # record (400). Without the first, which the person drops, the edit does not
        # go on, and is set aside, for the analyst to make again; the last goes on, and
        # is checked there, as it is not on what it was made on; then pushed.
        cache, said = os.path.join(self.root, 'cache'), []
        url = f'file://{self.remote}'
        mine = share.update(url, cache, said.append)

        def lesson(name, text, job, mode='w'):
            with open(os.path.join(mine, 'problems', name), mode) as f:
                f.write(text)
            return share.commit_here(mine, [f'problems/{name}'],
                                     f'Learned from r/{job}: {name}\n\n{share.TRAILER}: r/{job}')
        first = lesson('300-c.yaml', 'id: "300"\n', 1)
        lesson('300-c.yaml', 'title: c\n', 2, 'a')
        lesson('400-d.yaml', 'id: "400"\n', 3)
        with open(os.path.join(mine, 'problems', '100-a.yaml'), 'a') as f:
            f.write('# not committed\n')
        tested = []

        def test(commit):
            tested.append((commit['job'], sorted(share.touched(mine, commit['sha']))))
            return []
        done = share.push_kept(mine, [first[:8]], test, said.append)
        self.assertEqual([c['job'] for c in done['pushed']], ['3'])
        self.assertEqual([c['job'] for c in done['dropped']], ['1'])
        [(failed, why)] = done['failed']
        self.assertEqual(failed['job'], '2')
        self.assertIn('problems/300-c.yaml', why[0])
        self.assertEqual(tested, [('3', ['problems/400-d.yaml'])])
        self.assertEqual(done['said'], f'Pushed 1 change to {url}. Not pushed, as you chose: 1 '
                                       f'change, kept for you to inspect (git -C {mine} for-each-ref '
                                       f'{share.DROPPED_REFS}). Set aside: 1 change that could not be '
                                       'applied to the library as it is now, or failed its checks '
                                       'there.')
        self.assertEqual((share.unpushed(mine), share.behind(mine)), ([], 0))
        self.assertFalse(os.path.exists(os.path.join(mine, 'problems', '300-c.yaml')))
        # Neither is lost; what was not committed is still there.
        self.assertEqual(git('-C', mine, 'rev-parse', f'{share.DROPPED_REFS}{first}'), first)
        self.assertEqual(git('-C', mine, 'rev-parse', f'{share.UNAPPLIED_REFS}{failed["sha"]}'),
                         failed['sha'])
        self.assertEqual(share.file_at(mine, failed['sha'], 'problems/300-c.yaml'),
                         'id: "300"\ntitle: c\n')
        self.assertIn('+title: c', share.shown(mine, failed['sha']))
        self.assertEqual(share.changes(mine), {'problems': ['problems/100-a.yaml']})
        share.forget_unapplied(mine, failed['sha'])
        self.assertEqual(git('-C', mine, 'for-each-ref', share.UNAPPLIED_REFS), '')

        # One that fails its checks, once on a library others pushed to since, is set
        # aside too; what was not committed is put back.
        theirs = os.path.join(self.root, 'theirs')
        git('clone', '-q', self.remote, theirs)
        with open(os.path.join(theirs, 'problems', '200-b.yaml'), 'w') as f:
            f.write('id: "200"\n')
        share.publish(theirs, 'Learned 200')
        lesson('500-e.yaml', 'id: "500"\n', 4)
        lesson('600-f.yaml', 'id: "600"\n', 5)
        done = share.push_kept(mine, (), lambda c: ['FAIL  it'] if c['job'] == '4' else [],
                               said.append)
        self.assertEqual(([c['job'] for c in done['pushed']], done['failed'][0][1]),
                         (['5'], ['FAIL  it']))
        self.assertEqual(git('-C', theirs, 'pull', '-q') or
                         git('-C', theirs, 'log', '--format=%s').splitlines()[:2],
                         ['Learned from r/5: 600-f.yaml', 'Learned 200'])
        self.assertEqual(share.changes(mine), {'problems': ['problems/100-a.yaml']})
        # A check that cannot run, as when the library needs a newer qa_triage, stops
        # the push: the commits stay here, as they were, and so does what was not
        # committed.
        first = lesson('640-i.yaml', 'id: "640"\n', 8)
        kept = lesson('650-h.yaml', 'id: "650"\n', 7)

        def cannot(commit):
            raise ValueError('needs a newer qa_triage')
        with self.assertRaisesRegex(ValueError, 'newer qa_triage'):
            share.push_kept(mine, [first], cannot, said.append)
        self.assertEqual(git('-C', mine, 'rev-parse', 'HEAD'), kept)
        self.assertEqual([c['sha'] for c in share.unpushed(mine)], [first, kept])
        self.assertEqual(share.changes(mine), {'problems': ['problems/100-a.yaml']})
        share.push_kept(mine)
        # Dropping them all leaves the library as everyone has it.
        dropped = lesson('700-g.yaml', 'id: "700"\n', 6)
        self.assertEqual(share.push_kept(mine, [dropped])['said'],
                         f'Not pushed, as you chose: 1 change, kept for you to inspect (git -C {mine} '
                         f'for-each-ref {share.DROPPED_REFS}). The library matches what '
                         'everyone else has.')
        self.assertEqual(share.unpushed(mine), [])

    def test_what_qa_triage_does_as_it_starts_with_commits_not_pushed(self):
        from qa_triage import cli
        mine, theirs = os.path.join(self.root, 'mine'), os.path.join(self.root, 'theirs')
        for clone in (mine, theirs):
            git('clone', '-q', self.remote, clone)
        said, answers = [], []

        def start(run, terminal=True):
            del said[:]
            return cli.unpushed_here(mine, run, terminal, say=said.append,
                                     ask=lambda prompt: answers.pop(0))

        def lesson(name, job):
            with open(os.path.join(mine, 'problems', name), 'w') as f:
                f.write(f'id: "{name}"\n')
            share.commit_here(mine, [f'problems/{name}'],
                              f'Learned from {job}: it is {name}\n\n{share.TRAILER}: {job}')

        # 1. None: it opens, and says nothing.
        self.assertTrue(start('r1'))
        self.assertEqual(said, [])
        # 2. This run's, on the library as everyone has it: it says so, and opens.
        lesson('300-c.yaml', 'r1/5')
        self.assertTrue(start('r1'))
        self.assertIn('1 change learned from this run, committed here and not pushed yet.',
                      said[0])
        self.assertIn('job 5: it is 300-c.yaml', said[1])
        # 3. Others pushed since: not the latest library; it opens, as it is.
        with open(os.path.join(theirs, 'problems', '200-b.yaml'), 'w') as f:
            f.write('id: "200"\n')
        share.publish(theirs, 'Learned 200')
        git('-C', mine, 'fetch', '-q')
        self.assertTrue(start('r1'))
        self.assertTrue(said[0].startswith('Warning: you are not using the latest library.'))
        self.assertIn('Others have pushed 1 change since', said[0])
        # A command of no one run: it says so, and goes on.
        self.assertTrue(start(None))
        self.assertIn('has 1 change committed here and never pushed, from 1 run', said[0])
        self.assertIn('press A in the review of any run to push or drop each', said[0])
        # qa_triage pending lists it, and says how to push it.
        import argparse
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.cmd_pending(argparse.Namespace(cache=os.path.join(self.root, 'cache'),
                                               labels=os.path.join(self.root, 'labels'),
                                               library=mine, problems=None), None)
        self.assertTrue(out.getvalue().startswith(
            'Changes kept in the library here and never pushed (1), as when a push failed: '
            'no one else has them. Press A in the review of any run to push or drop each:\n'),
            out.getvalue())
        self.assertIn('job 5: it is 300-c.yaml', out.getvalue())
        # 4. Another run's: exit, to finish it first...
        answers[:] = ['?', 'e']
        self.assertFalse(start('r2'))
        self.assertIn('made while you reviewed another run:', said[0])
        self.assertEqual(said[1], '  r1:')
        self.assertIn('with qa_triage https://pulpito.ceph.com/r1/ (press W there to push or drop each one)',
                      '\n'.join(said))
        self.assertEqual(said[-1], 'To finish that run: qa_triage https://pulpito.ceph.com/r1/')
        self.assertEqual(len(share.unpushed(mine)), 1)
        # ... or open this run with them, whose A asks about them ...
        answers[:] = ['o']
        self.assertTrue(start('r2'))
        self.assertIn('  o  open this run with them (press A in its review', '\n'.join(said))
        self.assertEqual(len(share.unpushed(mine)), 1)
        # ... with no one to ask, it goes on with them ...
        self.assertTrue(start('r2', terminal=False))
        self.assertIn('There is no terminal to ask you what to do with them', said[-1])
        # ... or delete them, this run's too, and the library is brought up to date.
        lesson('400-d.yaml', 'r2/1')
        answers[:] = ['d']
        self.assertTrue(start('r2'))
        self.assertIn("delete all 2, this run's too", '\n'.join(said))
        self.assertEqual(said[-1], 'Deleted the 2 changes. The library is now as everyone else has it.')
        self.assertEqual((share.unpushed(mine), share.behind(mine)), ([], 0))
        self.assertTrue(os.path.exists(os.path.join(mine, 'problems', '200-b.yaml')))

    def test_a_change_takes_nothing_else_with_it(self):
        # A change made here before, and not shared, stays as it is: a lesson's commit
        # has what the lesson wrote, and the tree-path files, which are bookkeeping.
        mine = os.path.join(self.root, 'mine')
        git('clone', '-q', self.remote, mine)
        for name in ('problems/200-b.yaml', 'problems/300-c.yaml', 'paths/run.yaml'):
            os.makedirs(os.path.dirname(os.path.join(mine, name)), exist_ok=True)
            with open(os.path.join(mine, name), 'w') as f:
                f.write('id: "x"\n')
        share.publish(mine, 'Learned 300', own=['problems/300-c.yaml'])
        self.assertEqual(git('-C', mine, 'log', '-1', '--format=%B').strip(), 'Learned 300')
        self.assertEqual(sorted(git('-C', mine, 'show', '--name-only', '--format=',
                                    'HEAD').split()),
                         ['paths/run.yaml', 'problems/300-c.yaml'])
        self.assertEqual(share.changes(mine), {'problems': ['problems/200-b.yaml']})

    def test_a_checked_change_is_pushed_only_onto_what_it_was_checked_against(self):
        mine, theirs = os.path.join(self.root, 'mine'), os.path.join(self.root, 'theirs')
        for clone in (mine, theirs):
            git('clone', '-q', self.remote, clone)
        # Someone else pushes while a change here is checked against the library as
        # it was.
        with open(os.path.join(theirs, 'problems', '200-b.yaml'), 'w') as f:
            f.write('id: "200"\n')
        share.publish(theirs, 'Learned 200')
        with open(os.path.join(mine, 'problems', '100-a.yaml'), 'w') as f:
            f.write('id: "100"\ntitle: mine\n')
        with self.assertRaisesRegex(share.Moved, r'the library changed while this change was '
                                                 r'checked: \w+ t: Learned 200$'):
            share.publish(mine, 'Learned 100', checked=True)
        # It was not merged with theirs: it was taken back, to be checked again.
        self.assertEqual(git('-C', mine, 'status', '--porcelain'), '')
        self.assertEqual(git('-C', mine, 'log', '--format=%s').splitlines(), ['seed'])
        self.assertEqual(git('-C', self.remote, 'log', '--format=%s', 'main').splitlines(),
                         ['Learned 200', 'seed'])
        # Made again on theirs, it is pushed.
        self.assertTrue(share.sync(mine))
        with open(os.path.join(mine, 'problems', '100-a.yaml'), 'w') as f:
            f.write('id: "100"\ntitle: mine\n')
        self.assertRegex(share.publish(mine, 'Learned 100', checked=True), r'^Pushed ')
        self.assertEqual(git('-C', self.remote, 'log', '--format=%s', 'main').splitlines(),
                         ['Learned 100', 'Learned 200', 'seed'])

    def test_publishing_where_main_is_not_taken(self):
        # A remote that takes no push to main is proposed to instead.
        hook = os.path.join(self.remote, 'hooks', 'pre-receive')
        with open(hook, 'w') as f:
            f.write('#!/bin/sh\nwhile read old new ref; do\n'
                    '  [ "$ref" = refs/heads/main ] && echo "main is protected" && exit 1\n'
                    'done\nexit 0\n')
        os.chmod(hook, 0o755)
        mine = os.path.join(self.root, 'mine')
        git('clone', '-q', self.remote, mine)
        with open(os.path.join(mine, 'problems', '300-c.yaml'), 'w') as f:
            f.write('id: "300"\n')
        said = []
        done = share.publish(mine, 'Learned 300', said.append, gh=False)
        self.assertIn('rejected the push', said[0])
        self.assertRegex(done, r'Pushed 1 records as learned/\S+ to ')

    def test_code_is_proposed_for_review(self):
        mine = os.path.join(self.root, 'mine')
        git('clone', '-q', self.remote, mine)
        main = git('-C', mine, 'rev-parse', 'HEAD')
        os.makedirs(os.path.join(mine, 'nodes'))
        with open(os.path.join(mine, 'nodes', 'crash.py'), 'w') as f:
            f.write('EXAMPLES = {}\n')
        done = share.publish(mine, 'Learned a node', gh=False)
        self.assertRegex(done, r'^Pushed 1 nodes as learned/\S+ to .* until someone '
                               r'has reviewed and merged it\.$')
        branch = done.split(' as ')[1].split(' ')[0]
        # Proposed on a branch; main, here and there, is as it was, without it.
        self.assertIn(f'refs/heads/{branch}', git('ls-remote', self.remote))
        self.assertEqual(git('-C', mine, 'rev-parse', 'HEAD'), main)
        self.assertEqual(git('-C', self.remote, 'rev-parse', 'main'), main)
        self.assertFalse(os.path.exists(os.path.join(mine, 'nodes', 'crash.py')))

    def test_a_fork_for_who_may_not_push(self):
        gh = os.path.join(self.root, 'gh')
        with open(gh, 'w') as f:
            f.write('#!/bin/sh\ncase "$1 $2" in\n  "api user") echo lee ;;\n'
                    '  "repo fork") echo "$3" >> ' + os.path.join(self.root, 'forked') + ' ;;\n'
                    'esac\n')
        os.chmod(gh, 0o755)
        self.assertEqual(share._fork('git@github.com:aainscow/qa-triage-db.git', gh),
                         ('lee', 'git@github.com:lee/qa-triage-db.git'))
        self.assertEqual(share._fork('https://github.com/aainscow/qa-triage-db', gh),
                         ('lee', 'https://github.com/lee/qa-triage-db'))
        with open(os.path.join(self.root, 'forked')) as f:
            self.assertEqual(f.read().split(), ['aainscow/qa-triage-db'] * 2)
        # Not a fork of one's own, nor of what is not on GitHub.
        self.assertIsNone(share._fork('git@github.com:lee/qa-triage-db.git', gh))
        self.assertIsNone(share._fork(f'file://{self.remote}', gh))

    def test_a_library_with_no_remote(self):
        directory = os.path.join(self.root, 'mine')
        git('clone', '-q', self.remote, directory)
        git('-C', directory, 'remote', 'remove', 'origin')
        with open(os.path.join(directory, 'problems', '300-c.yaml'), 'w') as f:
            f.write('id: "300"\n')
        self.assertIn('It has no remote', share.share(directory))
        self.assertEqual(git('-C', directory, 'status', '--porcelain'), '')


if __name__ == '__main__':
    unittest.main()
