import json
import os
import re
import tempfile
import unittest
from unittest import mock

from fakes import FakeJudge, RUN, job, problems, record

from qa_triage import db, report
from qa_triage.agents import (CascadeJudge, CommandJudge, JudgeError, extract_verdict,
                              make_judge)
from qa_triage.fingerprint import compact, fingerprint, template, to_regex
from qa_triage.fixcheck import fix_in_build, parse_version
from qa_triage.graph import Result
from qa_triage import cli, sources
from qa_triage.sources import (_ENTRY, find_qa_tracker, job_name, parse_run_page, pr_numbers,
                              run_name, size_bytes)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestDatabase(unittest.TestCase):
    def test_shipped_records_are_valid(self):
        self.assertTrue(db.load(os.path.join(ROOT, 'problems')))

    def test_missing_confirm(self):
        r = record()
        del r['confirm']
        with self.assertRaisesRegex(ValueError, 'missing "confirm"'):
            db.parse(r)

    def test_bad_regex(self):
        with self.assertRaisesRegex(ValueError, 'record'):
            db.parse(record(pattern='('))

    def test_duplicate_ids(self):
        with self.assertRaisesRegex(ValueError, 'duplicate problem ids'):
            problems(record('1'), dict(record('1'), tracker='x'))


class TestFingerprint(unittest.TestCase):
    def test_pgs(self):
        self.assertEqual(template('PG 3.bs0 marked LAGGY; acting [3,2147483647,2]'),
                         template('PG 2.0s0 marked LAGGY; acting [3,1,2]'))

    def test_hosts_and_numbers_masked(self):
        a = job(reason='Command failed on trial045 with status 2: osd pool create 64')
        b = job(reason='Command failed on smithi123 with status 2: osd pool create 128')
        self.assertEqual(fingerprint(a), fingerprint(b))

    def test_to_regex_matches_variants(self):
        regex = to_regex("Command failed on trial045 with status 2: 'k=4 m=2'")
        self.assertTrue(re.search(regex, "Command failed on trial155 with status 2: 'k=8 m=3'"))
        self.assertFalse(re.search(regex, "Command failed on trial155 with status 2: 'other'"))

    def test_compact(self):
        lines = [(1, '2026-10-13T02:00:00.000 a 10.0.0.1 failed'),
                 (2, '2026-10-13T02:00:01.000 a 10.0.0.2 failed'),
                 (3, '2026-10-13T02:00:02.000 b failed')]
        self.assertEqual(compact(lines), [
            '1: 2026-10-13T02:00:00.000 a 10.0.0.1 failed  (+1 similar)',
            '3: 2026-10-13T02:00:02.000 b failed'])

    def test_uuid_masked_whole(self):
        self.assertEqual(template('id 3e40af3c-fdec-4412-ad6c-95e5ad2cf49a'), 'id <uuid>')


class TestFixCheck(unittest.TestCase):
    def test_parse_version(self):
        self.assertEqual(parse_version('ceph-21.3.0-4162.gf64c8d74.el10'),
                         ('21.3.0', 4162, 'f64c8d74'))
        self.assertIsNone(parse_version('nothing here'))

    def test_older_build_cannot_have_fix(self):
        fix = db.Fix(pr='x', fixed_in='v21.3.0-4449-g05a7656731')
        self.assertFalse(fix_in_build(fix, ('21.3.0', 4162, 'f64c8d74')))
        self.assertIsNone(fix_in_build(fix, ('21.3.0', 5000, 'f64c8d74')))
        self.assertIsNone(fix_in_build(fix, ('22.0.0', 10, 'f64c8d74')))


class TestAgents(unittest.TestCase):
    VERDICT = {'verdict': 'new', 'problem': None, 'evidence': [], 'summary': 's'}

    def test_verdict_in_a_message(self):
        out = json.dumps({'type': 'result', 'stats': {'cost': 0.02},
                          'message': 'Here:\n```json\n' + json.dumps(self.VERDICT) +
                                          '\n```'})
        self.assertEqual(extract_verdict(out), self.VERDICT)

    def test_claude_output(self):
        out = json.dumps({'type': 'result', 'result': 'done',
                          'structured_output': self.VERDICT})
        self.assertEqual(extract_verdict(out), self.VERDICT)

    def test_no_verdict(self):
        self.assertIsNone(extract_verdict('{"a": 1} and {not json'))

    def test_cascade_stops_when_sure(self):
        unsure = FakeJudge(dict(self.VERDICT, verdict='unsure'), 'cheap')
        sure = FakeJudge(self.VERDICT, 'strong')
        never = FakeJudge(self.VERDICT, 'never')
        verdict = CascadeJudge([unsure, sure, never])('/nonexistent', {})
        self.assertEqual(verdict['judge'], 'strong')
        self.assertEqual(never.calls, [])

    def test_make_judge(self):
        self.assertIsNone(make_judge('none'))
        self.assertEqual(make_judge('claude:haiku,goose+files').name, 'claude:haiku,goose+files')
        self.assertTrue(make_judge('goose+files').files)
        self.assertEqual(make_judge('cmd:my-agent --x a,b').argv, ['my-agent', '--x', 'a,b'])
        with self.assertRaises(ValueError):
            make_judge('nobody')

    def test_agent_error_is_shown(self):
        judge = make_judge("cmd:sh -c 'echo started; echo API key is required >&2; exit 1'")
        with tempfile.TemporaryDirectory() as workdir:
            with self.assertRaisesRegex(JudgeError, r'\(exit 1\): API key is required;'):
                judge.ask(workdir, 'a prompt')

    def test_an_agent_that_ran_out_of_turns(self):
        class Agent(CommandJudge):
            resumes = True

            def session(self, output):
                return output['stats']['task_id']

            def cost(self, output):
                return output['stats']['cost']

        # It reports the error, then its session and cost, each on a line.
        agent = Agent(['sh', '-c', 'echo \'{"type": "error"}\'; '
                                   'echo \'{"stats": {"task_id": "t1", "cost": 2.5}}\''])
        with tempfile.TemporaryDirectory() as workdir:
            with self.assertRaises(JudgeError) as caught:
                agent.ask(workdir, 'a prompt')
        self.assertEqual((caught.exception.session, caught.exception.cost), ('t1', 2.5))

    def test_doubt_sessions(self):
        resumed = make_judge('claude+files').command('/w', 'doubt', 'session-1')
        self.assertEqual(resumed[-2:], ['--resume', 'session-1'])
        claude = make_judge('claude+files').command('/w', 'doubt')
        self.assertIn('"assessment"', claude[claude.index('--json-schema') + 1])
        self.assertNotIn('--resume', claude)
        # A person can go on with the session in Claude Code itself; not with a command.
        self.assertEqual(make_judge('claude:opus+files').interactive('/w', 'session-1'),
                         ['claude', '--resume', 'session-1', '--model', 'opus'])
        self.assertIsNone(make_judge('cmd:cat').interactive('/w', 'session-1'))
        self.assertEqual(extract_verdict('x {"assessment": "right"} y', 'assessment'),
                         {'assessment': 'right'})
        # Agents write regexes with escapes that JSON does not allow.
        self.assertEqual(extract_verdict(r'{"verdict": "new", "p": "a\'b \\S \S \d"}'),
                         {'verdict': 'new', 'p': r"a\'b \S \S \d"})


class TestSources(unittest.TestCase):
    def test_run_name(self):
        for arg in (RUN, f'https://pulpito.ceph.com/{RUN}/',
                    f'https://qa-proxy.ceph.com/teuthology/{RUN}/631086/teuthology.log',
                    f'/a/{RUN}/631086'):
            self.assertEqual(run_name(arg), RUN)
        with self.assertRaisesRegex(ValueError, 'names no run'):
            run_name('https://pulpito.ceph.com/?branch=wip-x')

    def test_the_runs_of_a_branch(self):
        branch = 'https://pulpito.ceph.com/?branch=wip-x'
        other = RUN.replace('23:32:34', '20:00:00')
        page = (f'<a href="/">pulpito</a><a href="/nodes/">nodes</a><tr class="danger">'
                f'<td><a href="/{RUN}">someone</a></td><td><a href="/{RUN}">x</a></td></tr>')
        with mock.patch.object(sources, '_get_text', return_value=page) as get:
            self.assertEqual(cli.the_run(branch), RUN)
            get.assert_called_once_with(branch)
            # A run's page with a query is the run's.
            self.assertEqual(cli.the_run(f'https://pulpito.ceph.com/{RUN}/?status=fail'), RUN)
        page += f'<tr><td><a href="/{other}/">them</a></td></tr>'
        with mock.patch.object(sources, '_get_text', return_value=page):
            self.assertEqual(cli.the_run(branch, lambda runs: runs[1]), other)
            with self.assertRaisesRegex(ValueError, f'lists 2 runs; give one of them:\n  {RUN}'):
                cli.the_run(branch, lambda runs: None)
        with mock.patch.object(sources, '_get_text', return_value='nothing'):
            with self.assertRaisesRegex(ValueError, 'lists no runs'):
                cli.the_run(branch)

    def test_job_name(self):
        for arg in (f'{RUN}/631086', f'https://pulpito.ceph.com/{RUN}/631086/',
                    f'https://qa-proxy.ceph.com/teuthology/{RUN}/631086/teuthology.log'):
            self.assertEqual(job_name(arg), (RUN, '631086'))
        with self.assertRaises(ValueError):
            job_name(RUN)

    def test_parse_run_page(self):
        page = ('<tr class="job job_fail" data-toggle="collapse" data-target="#631086">'
                '<td data-title="Description">rados/basic/{a &amp; b}</td></tr>'
                '<tr class="tablesorter-childRow x"><td><p class="code-text">Command '
                'failed\n  with status 1</p></td></tr>')
        [j] = parse_run_page(RUN, page)
        self.assertEqual((j.id, j.status, j.description, j.reason),
                         ('631086', 'fail', 'rados/basic/{a & b}',
                          'Command failed with status 1'))

    def test_find_qa_tracker(self):
        branch = 'wip-x-testing-20261012.132505-main'
        issues = {
            branch: [],
            'wip-x-testing': [
                {'id': 1, 'custom_fields': [{'name': 'QA Runs',
                                             'value': 'wip-x-testing-20261002.1-main'}]},
                {'id': 2, 'custom_fields': [{'name': 'QA Runs', 'value': branch}],
                 'description': '"PR #71826":https://github.com/ceph/ceph/pull/71826 and '
                                'https://github.com/ceph/ceph/pull/72236'}]}
        with mock.patch.object(sources, '_issues',
                               lambda q: issues[q.rpartition('~')[2]]):
            issue = find_qa_tracker(branch)
        self.assertEqual(issue['id'], 2)
        self.assertEqual(pr_numbers(issue), {'71826', '72236'})

    def test_listing(self):
        page = ('<pre><a href="../">../</a>\r\n'
                '<a href="trial004/">trial004/</a>     13-Oct-2026 03:37      -\r\n'
                '<a href="x.log.gz">x.log.gz</a>     13-Oct-2026 03:37   836088\r\n')
        self.assertEqual(_ENTRY.findall(page), [('trial004/', '-'), ('x.log.gz', '836088')])
        self.assertEqual(size_bytes('1.5M'), 3 << 19)


class TestReport(unittest.TestCase):
    def test_qa_comment(self):
        [p] = problems(record())
        results = [Result(job('1'), verdict='duplicate', problem=p),
                   Result(job('2'), verdict='duplicate', problem=p),
                   Result(job('3', reason='x' * 300), verdict='new', group='3'),
                   Result(job('4', reason='x' * 300), verdict='new', group='3')]
        text = report.qa_comment(RUN, results)
        self.assertIn("1. ['1', '2'] - https://tracker.ceph.com/issues/100 - problem 100", text)
        self.assertIn("1. ['3', '4'] - " + 'x' * 200 + '...', text)

    def test_draft_record(self):
        r = Result(job('3', reason='Command failed on trial1 with status 2'), verdict='new',
                   agent={'summary': 'it broke', 'suggested_checks': [
                       {'file': 'teuthology.log', 'pattern': 'broke'}]})
        text = report.draft_record(RUN, [r])
        self.assertIn('Command failed on \\S+ with status \\d+', text)
        self.assertIn(f'{RUN}/3', text)


if __name__ == '__main__':
    unittest.main()
