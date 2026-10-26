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

    def test_taking_and_sharing(self):
        cache = os.path.join(self.root, 'cache')
        said = []
        url = f'file://{self.remote}'
        directory = share.update(url, cache, said.append)
        self.assertEqual(directory, os.path.join(cache, 'db', 'qa-triage-db'))
        self.assertTrue(os.path.exists(os.path.join(directory, 'problems', '100-a.yaml')))
        self.assertEqual(share.update(url, cache, said.append), directory)
        # Something learned: a new record and a learned node.
        with open(os.path.join(directory, 'problems', '200-b.yaml'), 'w') as f:
            f.write('id: "200"\n')
        os.makedirs(os.path.join(directory, 'nodes'))
        with open(os.path.join(directory, 'nodes', 'crash.py'), 'w') as f:
            f.write('EXAMPLES = {}\n')
        self.assertEqual(share.summary(share.changes(directory)), '1 records, 1 learned nodes')
        # Not updated over it.
        share.update(url, cache, said.append)
        self.assertIn('has changes not shared yet', said[-1])
        done = share.share(directory, gh=False)
        self.assertRegex(done, r'Pushed 1 records, 1 learned nodes as learned/\S+ to ')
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

    def test_a_library_with_no_remote(self):
        directory = os.path.join(self.root, 'mine')
        git('clone', '-q', self.remote, directory)
        git('-C', directory, 'remote', 'remove', 'origin')
        with open(os.path.join(directory, 'problems', '300-c.yaml'), 'w') as f:
            f.write('id: "300"\n')
        self.assertIn('which has no remote', share.share(directory))
        self.assertEqual(git('-C', directory, 'status', '--porcelain'), '')


if __name__ == '__main__':
    unittest.main()
