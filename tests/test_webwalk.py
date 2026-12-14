"""The walk-through of the review in the browser (webreview.py): the steps of a result,
the files they point at, read through the viewer's Documents, and the routes of them."""

import dataclasses
import gzip
import json
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

import test_webreview as base  # noqa: E402
from fakes import RUN, job, problems  # noqa: E402

from qa_triage import viewer, walk, webreview  # noqa: E402
from qa_triage.sources import Hit, LocalJobFiles  # noqa: E402
from qa_triage.tree.core import Finding, Step  # noqa: E402
from triage_core import places  # noqa: E402

LOG = [f'2026-10-22T20:43:{n % 60:02} line {n}' for n in range(1, 601)]
LOG[119] = 'ERROR: test_list_enabled_module failed'
LOG[299] = 'ERROR: again'
LOG[499] = 'failure_reason: "Command failed"'
LOG[549] = 'x' * 5000
OSD = [f'osd line {n}' for n in range(1, 801)]


def make_archive(top):
    """The archive of jobs 1 to 4 under top, as a mounted archive has it: a
    teuthology.log, and a gzipped daemon log."""
    for id_ in '1234':
        where = os.path.join(top, RUN, id_)
        os.makedirs(os.path.join(where, 'remote', 'h1', 'log'))
        with open(os.path.join(where, 'teuthology.log'), 'w') as f:
            f.write(''.join(line + '\n' for line in LOG))
        with gzip.open(os.path.join(where, 'remote', 'h1', 'log', 'ceph-osd.0.log.gz'),
                       'wt') as f:
            f.write(''.join(line + '\n' for line in OSD))
        with open(os.path.join(where, 'remote', 'h1', 'log', 'ceph.log'), 'w') as f:
            f.write('cluster log\n')


class Walking(base.Hosting):
    """A host whose review has the results of FakeReview, with steps to walk, over an
    archive in a temporary directory."""

    def setUp(self):
        super().setUp()
        self.top = os.path.join(self.cache, 'archive')
        make_archive(self.top)
        self.evidence = os.path.join(self.cache, 'evidence-of-the-judge')
        os.makedirs(self.evidence)
        with open(os.path.join(self.evidence, 'checks.txt'), 'w') as f:
            f.write('check one\ncheck two\n')

    def build(self, args, problems_, judge, analyst):
        fake = base.FakeReview()
        self.made.append(fake)
        fake.session.files = {i: LocalJobFiles(job(i), self.top) for i in '1234'}
        [p] = problems({'id': '100', 'title': 'x', 'kind': 'test', 'match': {'reason': 'x'},
                        'tracker': 'https://tracker.ceph.com/issues/100',
                        'confirm': [{'file': 'teuthology.log', 'pattern': 'ERROR'}],
                        'exclude': [{'file': 'remote/*/log/ceph-*.log*', 'pattern': 'boom'}]})
        r = fake.results[0]
        hit = Hit('teuthology.log', 120, 'ERROR: test_list_enabled_module failed', (7, 31))
        r.finding = Finding(path=['root'], steps=[
            Step('root', 'What failed?', 'a test', 'a test failed', [hit])], conclusive=True)
        r.checks = [('100', 'exclude', p.exclude[0], [])]
        r.opinion = {'judge': 'claude:haiku', 'agrees': True, 'explanation': 'It is 100.',
                     'walkthrough': [{'title': 'The checks', 'do': 'Read them.', 'evidence': [
                         {'file': 'checks.txt', 'text': 'check two', 'shows': 'the second'}]}]}
        r.workdir = self.evidence
        return fake, lambda say: None

    def host(self, **kw):
        return super().host(build=self.build, **kw)

    def group_of(self, host, job_id):
        return next(g['number'] for g in host.groups() if job_id in [j['id'] for j in g['jobs']])

    def link(self, host, n, part=None, title=None, file=None, at=0):
        """(step index, link index) of a link of the walk of group n."""
        steps = host.walk(n)['steps']
        for i, step in enumerate(steps):
            for j, link in enumerate(step.get('links') or []):
                if (part in (None, step['part']) and title in (None, step['title']) and
                        file in (None, link['file'])):
                    if at == 0:
                        return i, j
                    at -= 1
        self.fail(f'no such link in {steps}')

    def settled(self, host, doc, start, count, **kw):
        """lines(), asked again while it says that some are not here yet."""
        for _ in range(200):
            got = host.lines(doc, start, count, **kw)
            if not got['pending']:
                return got
            time.sleep(0.02)
        self.fail('the lines did not come')


class TestTheWalk(Walking):
    def test_the_walk_as_json(self):
        host = self.ready()
        n = self.group_of(host, '1')
        found = host.walk(n)
        self.assertEqual((found['number'], found['job'], found['jobs']), (n, '1', ['1', '2']))
        self.assertTrue(found['title'].startswith(f'Walk through group {n}, job 1 (1 of 2): '))
        self.assertIn('TR 100', found['title'])
        self.assertEqual(found['parts'], walk.PARTS)
        parts = [s['part'] for s in found['steps']]
        self.assertEqual(parts[0], 'failure')
        self.assertEqual(parts[-1], 'verdict')
        self.assertIn('records', parts)
        first = found['steps'][0]['links'][-1]
        self.assertEqual((first['file'], first['last'], first['line'], first['evidence'],
                          first['other_job']), ('teuthology.log', True, -1, False, False))
        tree = next(s for s in found['steps'] if s['part'] == 'tree')
        self.assertEqual((tree['node'], tree['links'][0]['where'], tree['links'][0]['text']),
                         ('root', 'teuthology.log:120', 'ERROR: test_list_enabled_module failed'))
        evidence = next(link for s in found['steps'] for link in s['links']
                        if link['evidence'])
        self.assertEqual((evidence['file'], evidence['job']), ('checks.txt', '1'))
        self.assertIn('# Walkthrough of job 1', found['markdown'])
        self.assertIn('1. **What failed.', found['steps'][0]['copy'])
        # Nothing of this machine's is said.
        said = json.dumps(found)
        for private in (self.cache, self.evidence, self.top):
            self.assertNotIn(private, said)
        self.assertEqual(host.walk(n, '2')['job'], '2')
        self.assertEqual(host.walk(n, '2')['jobs'], ['1', '2'])

    def test_a_job_that_is_not_the_groups_is_not_found(self):
        host = self.ready()
        n = self.group_of(host, '1')
        with self.assertRaises(webreview.HostError) as e:
            host.walk(n, '3')
        self.assertEqual(e.exception.code, 404)
        with self.assertRaises(webreview.HostError) as e:
            host.walk(99)
        self.assertEqual(e.exception.code, 404)

    def test_a_retriage_makes_the_steps_again(self):
        host = self.ready()
        n = self.group_of(host, '1')
        host.walk(n)
        kept = host._walks['1']
        self.assertIs(host._walks['1'], kept)
        host.walk(n)
        self.assertIs(host._walks['1'], kept)
        host.review.results[0] = dataclasses.replace(host.review.results[0])
        host.walk(n)
        self.assertIsNot(host._walks['1'], kept)


class TestTheLog(Walking):
    def opened(self, host, n, **find):
        i, j = self.link(host, n, **find)
        return host.open_link(n, '1', i, j)

    def test_a_link_with_a_line_opens_at_it(self):
        host = self.ready()
        n = self.group_of(host, '1')
        found = self.opened(host, n, part='tree')
        self.assertEqual((found['target'], found['pattern'], found['find'], found['name'],
                          found['job'], found['ignore_case'], found['glob']),
                         (120, 'test_list_enabled_module', None, 'teuthology.log', '1',
                          False, None))
        self.assertEqual(found['url'], f'{places.archive()}/{RUN}/1/teuthology.log')
        got = self.settled(host, found['doc'], 118, 5, pattern=found['pattern'])
        self.assertEqual([x['n'] for x in got['lines']], [118, 119, 120, 121, 122])
        self.assertEqual(got['lines'][0]['text'], LOG[117])
        self.assertEqual(got['lines'][2]['spans'], [[7, 31]])
        self.assertEqual(got['lines'][1]['spans'], [])
        self.assertIsNone(got['error'])
        # Opening it again is the same file.
        self.assertEqual(self.opened(host, n, part='tree')['doc'], found['doc'])

    def test_lines_are_asked_for_until_they_are_here(self):
        host = self.ready()
        n = self.group_of(host, '1')
        found = self.opened(host, n, part='tree')
        with mock.patch.object(webreview, 'WAIT_LINES', 0):
            first = host.lines(found['doc'], 200, 10)
        self.assertTrue(first['pending'])
        self.assertEqual(first['lines'], [])
        got = self.settled(host, found['doc'], 200, 10)
        self.assertEqual([x['n'] for x in got['lines']], list(range(200, 210)))
        # Over a block's end too, and to the end of the file.
        got = self.settled(host, found['doc'], 590, 50)
        self.assertEqual([x['n'] for x in got['lines']], list(range(590, 601)))
        self.assertTrue(got['end'])
        deadline = time.time() + 5
        while host.lines(found['doc'], 1, 1)['total'] is None and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(host.lines(found['doc'], 1, 1)['total'], 600)

    def test_a_long_line_is_cut(self):
        host = self.ready()
        n = self.group_of(host, '1')
        found = self.opened(host, n, part='tree')
        got = self.settled(host, found['doc'], 549, 3, pattern='xx')
        line = got['lines'][1]
        self.assertEqual(line['n'], 550)
        self.assertTrue(line['text'].startswith('x' * webreview.CUT))
        self.assertIn('5,000 characters long', line['text'])
        self.assertTrue(line['spans'] and line['spans'][0] == [0, 2])
        self.assertLessEqual(max(e for _, e in line['spans']), webreview.CUT)
        # No more lines than the limit, whatever is asked.
        got = self.settled(host, found['doc'], 1, 5000)
        self.assertEqual(len(got['lines']), webreview.MOST_LINES)

    def test_find_from_the_start_and_back_from_the_end(self):
        host = self.ready()
        n = self.group_of(host, '1')
        found = self.opened(host, n, part='failure', at=1)
        # The last line its regex finds: the page looks back from the end.
        self.assertEqual((found['target'], found['find']),
                         (None, {'back': True, 'start': viewer.END}))
        last = host.find(found['doc'], found['pattern'], False, found['find']['start'], True)
        self.assertEqual((last['done'], last['line']), (True, 500))
        self.assertIn('failure_reason', last['text'])
        # Next from line 1, and the one after that; none after the last.
        first = host.find(found['doc'], 'ERROR', False, 1, False)
        self.assertEqual(first['line'], 120)
        second = host.find(found['doc'], 'ERROR', False, 121, False)
        self.assertEqual(second['line'], 300)
        none = host.find(found['doc'], 'ERROR', False, 301, False)
        self.assertEqual((none['done'], none['line']), (True, None))
        # Back from line 300 is 120; ignoring case finds what a case does not.
        back = host.find(found['doc'], 'ERROR', False, 300, True)
        self.assertEqual(back['line'], 120)
        self.assertIsNone(host.find(found['doc'], 'error', False, 1, False)['line'])
        self.assertEqual(host.find(found['doc'], 'error', True, 1, False)['line'], 120)
        # Asking the same again gives the same.
        self.assertEqual(host.find(found['doc'], 'ERROR', False, 1, False)['line'], 120)

    def test_a_find_goes_on_while_it_is_not_done(self):
        host = self.ready()
        n = self.group_of(host, '1')
        found = self.opened(host, n, part='tree')
        with mock.patch.object(webreview, 'WAIT_FIND', 0):
            said = host.find(found['doc'], 'ERROR', False, 1, False)
        # Not landed yet, it says how it is going; asked again it lands.
        self.assertIn('ERROR', said['said'])
        for _ in range(200):
            said = host.find(found['doc'], 'ERROR', False, 1, False)
            if said['done']:
                break
        self.assertEqual(said['line'], 120)

    def test_filter(self):
        host = self.ready()
        n = self.group_of(host, '1')
        found = self.opened(host, n, part='tree')
        for _ in range(100):
            got = host.filter(found['doc'], 'ERROR', False, 0)
            if got['done']:
                break
        self.assertEqual([h[0] for h in got['hits']], [120, 300])
        self.assertEqual(got['hits'][0][2], [[0, 5]])
        self.assertEqual((got['count'], got['done']), (2, True))
        self.assertEqual(host.filter(found['doc'], 'ERROR', False, 1)['hits'][0][0], 300)
        self.assertEqual(host.filter(found['doc'], 'error', True, 0)['count'], 2)
        self.assertEqual(host.filter(found['doc'], 'nothing like it', False, 0)['hits'], [])

    def test_a_regex_that_is_not_one(self):
        host = self.ready()
        n = self.group_of(host, '1')
        found = self.opened(host, n, part='tree')
        for call in (lambda: host.lines(found['doc'], 1, 5, pattern='(', ignore_case=False),
                     lambda: host.find(found['doc'], '(', False, 1, False),
                     lambda: host.filter(found['doc'], '[', False, 0),
                     lambda: host.find(found['doc'], '', False, 1, False)):
            with self.assertRaises(webreview.HostError) as e:
                call()
            self.assertEqual(e.exception.code, 400)
        self.assertIn('Not a regex', str(e.exception) if False else
                      self.regex_error(host, found['doc']))

    def regex_error(self, host, doc):
        with self.assertRaises(webreview.HostError) as e:
            host.find(doc, '(', False, 1, False)
        return str(e.exception)

    def test_an_unknown_file(self):
        host = self.ready()
        with self.assertRaises(webreview.HostError) as e:
            host.lines(999, 1, 5)
        self.assertEqual(e.exception.code, 404)

    def test_evidence_is_read_from_its_directory(self):
        host = self.ready()
        n = self.group_of(host, '1')
        found = self.opened(host, n, file='checks.txt')
        self.assertIsNone(found['url'])
        self.assertNotIn(self.evidence, json.dumps(found))
        got = self.settled(host, found['doc'], 1, 5)
        self.assertEqual([x['text'] for x in got['lines']], ['check one', 'check two'])
        self.assertNotIn(self.evidence, json.dumps(got))

    def test_a_glob_opens_the_first_file_it_matches(self):
        host = self.ready()
        n = self.group_of(host, '1')
        found = self.opened(host, n, part='records')
        self.assertEqual((found['name'], found['glob'], found['target']),
                         ('remote/h1/log/ceph-osd.0.log.gz', None, None))
        self.assertEqual(found['find'], {'back': False, 'start': 1})
        # Two files match.
        link = walk.Link('remote/*/log/*', 0, 'x', job='1')
        host._walks['1'][1][0].links.append(link)
        found = host.open_link(n, '1', 0, len(host._walks['1'][1][0].links) - 1)
        self.assertEqual((found['name'], found['glob']), ('remote/h1/log/ceph-osd.0.log.gz', 2))
        link.file = 'remote/*/nothing/*'
        with self.assertRaises(webreview.HostError) as e:
            host.open_link(n, '1', 0, len(host._walks['1'][1][0].links) - 1)
        self.assertEqual(e.exception.code, 404)

    def test_a_link_that_is_not_there(self):
        host = self.ready()
        n = self.group_of(host, '1')
        for step, link in ((99, 0), (0, 99), (-1, 0), (0, -1)):
            with self.assertRaises(webreview.HostError) as e:
                host.open_link(n, '1', step, link)
            self.assertEqual(e.exception.code, 404, (step, link))
        with self.assertRaises(webreview.HostError) as e:
            host.open_link(n, '3', 0, 0)
        self.assertEqual(e.exception.code, 404)

    def test_a_link_naming_a_path_out_of_the_job_is_refused(self):
        host = self.ready()
        n = self.group_of(host, '1')
        host.walk(n)
        for name in ('../../etc/passwd', '/etc/passwd'):
            host._walks['1'][1][0].links.append(walk.Link(name, 5, job='1'))
            with self.assertRaises(webreview.HostError) as e:
                host.open_link(n, '1', 0, len(host._walks['1'][1][0].links) - 1)
            self.assertEqual(e.exception.code, 400, name)


class TestOtherFiles(Walking):
    def test_the_files_of_a_job(self):
        host = self.ready()
        n = self.group_of(host, '1')
        got = host.job_files(n, '1')
        paths = [f['path'] for f in got['files']]
        self.assertEqual(paths, ['remote/h1/log/ceph-osd.0.log.gz', 'remote/h1/log/ceph.log',
                                 'teuthology.log'])
        self.assertTrue(all(isinstance(f.get('size'), int) for f in got['files']))
        got = host.job_files(n, '2', 'remote/*/log/ceph-osd.*')
        self.assertEqual([f['path'] for f in got['files']], ['remote/h1/log/ceph-osd.0.log.gz'])
        self.assertEqual(host.job_files(n, '1', 'nope*')['files'], [])
        for bad in ('/etc/*', '../*', 'a/../../b'):
            with self.assertRaises(webreview.HostError) as e:
                host.job_files(n, '1', bad)
            self.assertEqual(e.exception.code, 400, bad)
        with self.assertRaises(webreview.HostError) as e:
            host.job_files(n, '3')
        self.assertEqual(e.exception.code, 404)

    def test_only_a_listed_file_opens(self):
        host = self.ready()
        n = self.group_of(host, '1')
        # Not listed yet: refused, though it is there.
        with self.assertRaises(webreview.HostError) as e:
            host.open_file(n, '1', 'teuthology.log')
        self.assertEqual(e.exception.code, 400)
        host.job_files(n, '1')
        found = host.open_file(n, '1', 'teuthology.log')
        self.assertEqual((found['name'], found['job'], found['target'], found['pattern'],
                          found['find']), ('teuthology.log', '1', None, '', None))
        self.assertEqual(found['url'], f'{places.archive()}/{RUN}/1/teuthology.log')
        # The same file, named another way.
        self.assertEqual(host.open_file(n, '1', 'remote/../teuthology.log')['doc'],
                         found['doc'])
        for bad in ('/etc/passwd', '../x', '../../etc/passwd', 'remote/h1/../../../x',
                    'remote/h1/log/ceph-mon.a.log', ''):
            with self.assertRaises(webreview.HostError) as e:
                host.open_file(n, '1', bad)
            self.assertEqual(e.exception.code, 400, bad)
        with self.assertRaises(webreview.HostError) as e:
            host.open_file(n, '3', 'teuthology.log')
        self.assertEqual(e.exception.code, 404)
        # What is listed for a job is not for another.
        with self.assertRaises(webreview.HostError) as e:
            host.open_file(n, '2', 'teuthology.log')
        self.assertEqual(e.exception.code, 400)


class TestTheLimits(Walking):
    def test_the_oldest_readers_are_closed(self):
        host = self.ready()
        host.most_readers = 2
        n = self.group_of(host, '1')
        closed = []
        real = viewer.Reader.close

        def close(reader):
            closed.append(reader)
            real(reader)
        with mock.patch.object(viewer.Reader, 'close', close):
            docs = {}
            for id_ in '12':
                host.job_files(n, id_)
                docs[id_] = host.open_file(n, id_, 'teuthology.log')['doc']
            self.assertEqual(closed, [])
            # A third reader: the oldest, of job 1, goes, with its files.
            third = host._opened(('x', 3), lambda: viewer.LocalShelf(), '', 'f', '1')
            self.assertEqual(len(closed), 1)
            self.assertIs(closed[0].__class__, viewer.Reader)
            with self.assertRaises(webreview.HostError) as e:
                host.lines(docs['1'], 1, 1)
            self.assertEqual(e.exception.code, 404)
            self.assertEqual(host.lines(docs['2'], 1, 1)['lines'][0]['n'], 1)
            self.assertIn(third.id, host._docs)
            # Using a reader makes it the newest: job 2's is kept for a fourth.
            host.lines(docs['2'], 1, 1)
            host._opened(('x', 4), lambda: viewer.LocalShelf(), '', 'g', '1')
            self.assertEqual(len(closed), 2)
            self.assertNotIn(('x', 3), host._readers)
            self.assertIn('2', host._readers)
            host.shutdown()
            self.assertEqual(len(closed), 4)
            self.assertEqual((host._readers, host._docs), ({}, {}))

    def test_the_oldest_files_are_dropped(self):
        host = self.ready()
        host.most_docs = 3
        n = self.group_of(host, '1')
        host.job_files(n, '1')
        first = host.open_file(n, '1', 'teuthology.log')['doc']
        for rel in ('remote/h1/log/ceph.log', 'remote/h1/log/ceph-osd.0.log.gz'):
            host.open_file(n, '1', rel)
        self.assertEqual(len(host._docs), 3)
        # A line asked of the first makes it the newest.
        host.lines(first, 1, 1)
        host._opened('1', lambda: viewer.LocalShelf(), '', 'a-fourth', '1')
        self.assertEqual(len(host._docs), 3)
        self.assertIn(first, host._docs)
        self.assertEqual(len(host._readers), 1)

    def test_a_search_ends_with_its_file(self):
        host = self.ready()
        n = self.group_of(host, '1')
        host.job_files(n, '1')
        doc = host.open_file(n, '1', 'teuthology.log')['doc']
        host.find(doc, 'ERROR', False, 1, False)
        entry = host._docs[doc]
        [search] = entry.searches.values()
        self.assertTrue(search.going())
        host.close_files()
        self.assertFalse(search.going())

    def test_a_new_search_cancels_the_old_of_its_kind(self):
        host = self.ready()
        n = self.group_of(host, '1')
        host.job_files(n, '1')
        doc = host.open_file(n, '1', 'teuthology.log')['doc']
        host.find(doc, 'ERROR', False, 1, False)
        [old] = host._docs[doc].searches.values()
        host.find(doc, 'again', False, 1, False)
        self.assertFalse(old.going())
        self.assertEqual(len(host._docs[doc].searches), 1)


class TestTheRoutes(base.Served):
    def setUp(self):
        super().setUp()
        self.top = os.path.join(self.cache, 'archive')
        make_archive(self.top)
        walking = Walking()
        walking.top, walking.made, walking.evidence = self.top, self.made, os.path.join(
            self.cache, 'evidence')
        os.makedirs(walking.evidence)
        with open(os.path.join(walking.evidence, 'checks.txt'), 'w') as f:
            f.write('check one\ncheck two\n')
        self.site.review_build = walking.build

    def error(self, path, status):
        got, text = self.get(path)
        self.assertEqual(got, status, path)
        said = json.loads(text)
        self.assertEqual(list(said), ['error'], path)
        return said['error']

    def test_the_walk_routes_need_the_review_open(self):
        for path in ('walk/1', 'link/1?job=1&step=0&link=0', 'jobfiles/1?job=1',
                     'file/1?job=1&path=teuthology.log', 'lines?doc=1', 'find?doc=1&pattern=x',
                     'filter?doc=1&pattern=x'):
            self.assertIn('not open', self.error(f'/api/review/{RUN}/{path}', 409), path)

    def test_the_walk_and_its_files(self):
        self.open_review()
        [group] = [g for g in self.get(f'/api/review/{RUN}/groups')[1]
                   if len(g['jobs']) == 2]
        n = group['number']
        status, found = self.get(f'/api/review/{RUN}/walk/{n}')
        self.assertEqual((status, found['job'], found['jobs']), (200, '1', ['1', '2']))
        self.assertEqual(self.get(f'/api/review/{RUN}/walk/{n}?job=2')[1]['job'], '2')
        steps = found['steps']
        i = next(i for i, s in enumerate(steps) if s['part'] == 'tree')
        status, opened = self.get(f'/api/review/{RUN}/link/{n}?job=1&step={i}&link=0')
        self.assertEqual((status, opened['target'], opened['name']), (200, 120, 'teuthology.log'))
        status, got = self.get(f'/api/review/{RUN}/lines?doc={opened["doc"]}&start=119&count=3'
                               '&pattern=ERROR&i=1')
        self.assertEqual(status, 200)
        self.assertEqual([x['n'] for x in got['lines']], [119, 120, 121])
        self.assertEqual(got['lines'][1]['spans'], [[0, 5]])
        status, got = self.get(f'/api/review/{RUN}/find?doc={opened["doc"]}&pattern=ERROR'
                               '&start=121')
        self.assertEqual((status, got['line'], got['done']), (200, 300, True))
        status, got = self.get(f'/api/review/{RUN}/find?doc={opened["doc"]}&pattern=ERROR'
                               '&start=300&back=1')
        self.assertEqual((status, got['line']), (200, 120))
        status, got = self.get(f'/api/review/{RUN}/filter?doc={opened["doc"]}&pattern=ERROR'
                               '&offset=0')
        self.assertEqual(status, 200)
        self.assertEqual([h[0] for h in got['hits']], [120, 300])
        status, files = self.get(f'/api/review/{RUN}/jobfiles/{n}?job=1&glob=*')
        self.assertEqual([f['path'] for f in files['files']], ['teuthology.log'])
        status, other = self.get(f'/api/review/{RUN}/file/{n}?job=1&path=teuthology.log')
        self.assertEqual((status, other['doc']), (200, opened['doc']))

    def test_bad_requests_are_said_in_json(self):
        self.open_review()
        [group] = [g for g in self.get(f'/api/review/{RUN}/groups')[1]
                   if len(g['jobs']) == 2]
        n, run = group['number'], f'/api/review/{RUN}'
        self.assertIn('No group 77', self.error(f'{run}/walk/77', 404))
        self.assertIn('No job 3', self.error(f'{run}/walk/{n}?job=3', 404))
        self.assertIn('No job 3', self.error(f'{run}/link/{n}?job=3&step=0&link=0', 404))
        self.assertIn('not a number', self.error(f'{run}/link/{n}?job=1&step=x&link=0', 400))
        self.assertIn('not a number', self.error(f'{run}/link/{n}?job=1&link=0', 400))
        self.assertIn('Say which job', self.error(f'{run}/link/{n}?step=0&link=0', 400))
        self.assertIn('No link', self.error(f'{run}/link/{n}?job=1&step=99&link=0', 404))
        self.assertIn('not a file', self.error(f'{run}/jobfiles/{n}?job=1&glob=../x', 400))
        self.assertIn('not one of the files', self.error(
            f'{run}/file/{n}?job=1&path=teuthology.log', 400))
        self.assertIn('not a file', self.error(f'{run}/file/{n}?job=1&path=/etc/passwd', 400))
        self.assertIn('not a number', self.error(f'{run}/lines?doc=x', 400))
        self.assertIn('No file 9 is open', self.error(f'{run}/lines?doc=9', 404))
        self.assertIn('No file 9 is open', self.error(f'{run}/find?doc=9&pattern=x', 404))
        self.assertIn('No file 9 is open', self.error(f'{run}/filter?doc=9&pattern=x', 404))
        self.assertIn('not a number', self.error(f'{run}/find?doc=9&pattern=x&start=a', 400))
        self.assertIn('Not found', self.error(f'{run}/nothing', 404))
        steps = self.get(f'{run}/walk/{n}')[1]['steps']
        i = next(i for i, s in enumerate(steps) if s['part'] == 'tree')
        doc = self.get(f'{run}/link/{n}?job=1&step={i}&link=0')[1]['doc']
        self.assertIn('Not a regex', self.error(f'{run}/lines?doc={doc}&pattern=(', 400))
        self.assertIn('Not a regex', self.error(f'{run}/find?doc={doc}&pattern=(', 400))
        self.assertIn('Not a regex', self.error(f'{run}/filter?doc={doc}&pattern=[', 400))
        # A post is not a read.
        self.assertEqual(self.ask('POST', f'{run}/walk/{n}', {})[0], 404)

    def test_the_old_errors_are_json_too(self):
        run = f'/api/review/{RUN}'
        self.assertEqual(self.error(f'{run}/groups', 409),
                         'The review is not open: open it first.')
        status, text = self.ask('GET', '/api/review/nope/status')
        self.assertEqual((status, json.loads(text)), (404, {'error': 'No such run: nope'}))
        self.open_review()
        self.assertIn('No group 77', self.error(f'{run}/group/77', 404))
        status, text = self.ask('POST', f'{run}/agree', {'group': 'x'})
        self.assertEqual(status, 400)
        self.assertIn('Say which group', json.loads(text)['error'])


class TestThePage(unittest.TestCase):
    def test_there_is_a_walk_through_tab(self):
        self.assertIn("['walk', 'Walk-through']", webreview.SCRIPT)
        self.assertIn("'/walk/'", webreview.SCRIPT)

    def node(self, probe):
        import shutil as which
        import subprocess
        node = which.which('node') or ('/opt/homebrew/bin/node' if os.path.exists(
            '/opt/homebrew/bin/node') else None)
        if not node:
            self.skipTest('no node to run the page\'s script')
        found = [re.search(r'  function %s\(.*?\n  \}' % name, webreview.SCRIPT, re.S)
                 for name in ('esc', 'marked', 'rowHeadline')]
        self.assertTrue(all(found))
        out = subprocess.run([node, '-e', '\n'.join(f.group(0) for f in found) + '\n' + probe],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout

    def test_marked_escapes_the_text_and_marks_the_spans(self):
        out = self.node('process.stdout.write(marked(\'a<b "c" & d\\\'\', [[1, 4], [6, 7]]));')
        self.assertEqual(out, 'a<mark>&lt;b </mark>&quot;c<mark>&quot;</mark> &amp; d&#39;')

    def test_a_row_does_not_say_its_record_twice(self):
        out = self.node("process.stdout.write([rowHeadline({record: {label: 'TR 3'}, "
                        "headline: 'TR 3: a hang (new, sure)'}), rowHeadline({record: null, "
                        "headline: 'New issue: TR 3: x'}), rowHeadline({record: {label: "
                        "'TR 3'}, headline: 'TR 33: y'})].join('|'));")
        self.assertEqual(out, 'a hang (new, sure)|New issue: TR 3: x|TR 33: y')

    def test_marked_trusts_nothing_in_the_text(self):
        out = self.node('process.stdout.write(marked(\'<img src=x onerror=alert(1)>\', '
                        '[[0, 4], [3, 9], [2, 1], [50, 60]]));')
        self.assertNotIn('<img', out)
        self.assertNotIn('<script', out)
        self.assertEqual(out.replace('<mark>', '').replace('</mark>', ''),
                         '&lt;img src=x onerror=alert(1)&gt;')
        self.assertEqual(self.node('process.stdout.write(marked(\'\', []));'), '')
        self.assertEqual(self.node('process.stdout.write(marked(null, null));'), '')


if __name__ == '__main__':
    unittest.main()
