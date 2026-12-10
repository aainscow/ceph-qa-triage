"""The library's index: a web site of every record, a page for each suite."""
import datetime
import json
import os
import re
import tempfile
import unittest

from qa_triage import index
from qa_triage.db import Fix, Problem

RADOS = 'skanta-2026-11-04_12:54:04-rados-wip-bharath9-testing-20261104.043109-main-distro-' \
        'default-trial'
OLD_RADOS = 'jenkins-build-2026-10-20_06:05:39-rados-main-distro-default-trial'
FS = 'vshankar-2026-12-07_17:48:43-fs-wip-vshankar-testing-20261207.160749-distro-default-trial'
CRIMSON = 'jenkins-build-2026-11-01_06:05:39-crimson-rados-main-distro-default-trial'
WHEN = datetime.datetime(2026, 12, 8, 11, 30, tzinfo=datetime.timezone.utc)


def problem(pid, kind='product', examples=(), trees=(), **more):
    return Problem(pid, f'https://tracker.ceph.com/issues/{pid}', f'problem {pid}', kind,
                   {}, [], trees=tuple(trees), examples=list(examples),
                   source=f'/lib/problems/{pid}-problem.yaml', **more)


RECORDS = [
    problem('10', examples=[f'{RADOS}/1'], trees=['crash/assert/specific'],
            facts={'daemon_type': re.compile('^osd$')}, notes='why <it> fails',
            fixes=[Fix('https://github.com/ceph/ceph/pull/7', 'main', 'v21.0.0-1')]),
    problem('11', kind='test', examples=[f'{RADOS}/2', f'{OLD_RADOS}/6', f'{CRIMSON}/3'],
            trees=['workunit']),
    problem('12', examples=[f'{FS}/4'], trees=['crash']),
    problem('13', kind='infra', examples=[f'{FS}/5']),
    problem('14', examples=[f'{OLD_RADOS}/7'], trees=['crash']),
]


def site(records=RECORDS, source=index.SOURCE):
    with tempfile.TemporaryDirectory() as out:
        paths = index.write(records, out, source=source, when=WHEN)
        pages = {}
        for path in paths:
            with open(path) as f:
                pages[os.path.basename(path)] = f.read()
        return [os.path.basename(p) for p in paths], pages


class TestIndex(unittest.TestCase):
    def test_suite_is_where_most_examples_ran(self):
        found = problem('1', examples=[f'{RADOS}/1', f'{OLD_RADOS}/2', f'{CRIMSON}/3'])
        self.assertEqual(index.suite(found), 'rados')
        self.assertEqual(index.suite(problem('2', examples=[f'{FS}/9'])), 'fs')
        self.assertEqual(index.suite(problem('3')), index.NO_SUITE)
        # A tie goes to the first by name.
        self.assertEqual(index.suite(problem('4', examples=[f'{RADOS}/1', f'{FS}/2'])), 'fs')

    def test_last_seen_is_the_newest_example(self):
        self.assertEqual(index.last_seen(problem('1', examples=[f'{OLD_RADOS}/2',
                                                                f'{RADOS}/1'])),
                         '2026-11-04')
        self.assertEqual(index.last_seen(problem('2')), '')

    def test_a_page_for_each_suite_the_most_records_first(self):
        names, pages = site(RECORDS + [problem('15')])
        self.assertEqual(names, ['index.html', 'rados.html', 'fs.html', 'no-example.html',
                                 index.RECORDS_JS])
        home = pages['index.html']
        # A card for each suite, leading to its page, in that order.
        cards = re.findall(r'<a class="card suite" href="([^"]+)"', home)
        self.assertEqual(cards, names[1:-1])
        self.assertIn('<span class="big">3</span>', home)
        self.assertIn('<b>1</b>with a fix', home)
        self.assertIn('last seen 2026-11-04', home)
        self.assertIn('last seen never', home)
        # The home page lists no record: a suite's page does.
        self.assertNotIn('TR 10', home)

    def test_suite_page_groups_by_kind_and_tree(self):
        page = site()[1]['rados.html']
        self.assertIn('href="index.html"', page)
        self.assertIn('product / crash (2)', page)
        self.assertIn('test / workunit (1)', page)
        self.assertLess(page.index('product / crash'), page.index('test / workunit'))
        # The newest seen first.
        self.assertLess(page.index('TR 10'), page.index('TR 14'))
        row = re.search(r'<tr id="r-10">.*?</tr>',
                        page).group(0)
        self.assertIn(f'{index.SOURCE}/10-problem.yaml', row)
        self.assertIn('<span class="daemon">osd</span>', row)
        self.assertIn('https://github.com/ceph/ceph/pull/7', row)
        self.assertIn('v21.0.0-1', row)
        # The notes, escaped, open from the title.
        self.assertIn('<pre>why &lt;it&gt; fails</pre>', row)
        row = re.search(r'<tr id="r-11">.*?</tr>',
                        page).group(0)
        self.assertIn('also crimson 1', row)
        self.assertNotIn('TR 12', page)

    def test_record_of_no_tree(self):
        page = site()[1]['fs.html']
        self.assertIn(f'infra / {index.NO_TREE} (1)', page)

    def test_text_is_escaped(self):
        found = problem('1', examples=[f'{RADOS}/1'])
        found.title = '<script>alert(1)</script>'
        page = site([found])[1]['rados.html']
        self.assertNotIn('<script>alert', page)
        self.assertIn('&lt;script&gt;', page)

    def test_no_source_no_file_link(self):
        page = site(source='')[1]['rados.html']
        self.assertNotIn('>yaml</a>', page)

    def test_home_page_searches_every_record(self):
        names, pages = site()
        home = pages['index.html']
        self.assertIn('<input id="search"', home)
        self.assertIn(f'<script src="{index.RECORDS_JS}"></script>', home)
        records = pages[index.RECORDS_JS]
        self.assertTrue(records.startswith('var RECORDS = '))
        data = {r['id']: r for r in json.loads(records[len('var RECORDS = '):-2])}
        self.assertEqual(sorted(data), ['10', '11', '12', '13', '14'])
        found = data['10']
        self.assertEqual(found['page'], 'rados.html#r-10')
        self.assertEqual(found['suite'], 'rados')
        self.assertEqual(found['daemon'], 'osd')
        self.assertEqual(found['notes'], 'why <it> fails')
        # The jobs and fixes are searched, though the page does not show them.
        self.assertIn(f'{RADOS}/1', found['more'])
        self.assertIn('https://github.com/ceph/ceph/pull/7', found['more'])
        # Each result leads to the record's row on its suite's page.
        self.assertIn('<tr id="r-10">', pages['rados.html'])
        self.assertIn('<tr id="r-12">', pages['fs.html'])

    def test_records_js_cannot_end_a_script(self):
        found = problem('1', examples=[f'{RADOS}/1'])
        found.notes = '</script><script>alert(1)</script>'
        self.assertNotIn('</script>', index.records_js([found]))

    def test_page_of(self):
        self.assertEqual(index.page_of('rados'), 'rados.html')
        self.assertEqual(index.page_of(index.NO_SUITE), 'no-example.html')


if __name__ == '__main__':
    unittest.main()
