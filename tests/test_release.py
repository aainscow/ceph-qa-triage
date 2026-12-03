import datetime
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import yaml

from qa_triage import baseline, pack, release, report
from qa_triage.agents import CascadeJudge
from qa_triage.db import parse
from qa_triage.graph import Result
from qa_triage.sources import Job

RUN = 'yuriw-2026-11-30_23:25:55-rados-umbrella-release-distro-default-trial'
LAST = 'yuriw-2026-10-23_17:09:01-rados-umbrella-release-distro-default-trial'
ENDED = datetime.datetime(2026, 10, 23, 17, 9, 1)
# Runs people answered, before and after the last release's runs ended, and after RUN.
OLD = ['yuriw-2026-0%d-01_10:00:00-rados-main-distro-default-smithi' % m for m in (6, 7, 8)]
LATE = 'yuriw-2026-11-20_10:00:00-rados-umbrella-distro-default-trial'
AFTER = 'yuriw-2026-12-02_10:00:00-rados-umbrella-distro-default-trial'


def record(pid='70714', title='mon crashes in misc.sh', also=()):
    return parse({'id': pid, 'tracker': f'https://tracker.ceph.com/issues/{pid}',
                  'title': title, 'kind': 'product', 'tree': 'crash/assert',
                  'also': list(also)})


def result(job='1', problem=None, verdict='duplicate', baseline_=(), new_since=''):
    r = Result(Job(RUN, job, 'fail', 'rados/singleton/{all/misc}', 'Command failed'))
    r.problem, r.verdict, r.sure = problem, verdict, bool(problem)
    r.baseline, r.new_since = list(baseline_), new_since
    return r


def answer(**kw):
    return dict({'verdict': 'duplicate', 'problem': '70714', 'confidence': 'high',
                 'doubts': 'none', 'summary': 'mon crash', 'quotes_found': True,
                 'passed_too': False, 'agrees': True}, **kw)


def sightings(runs):
    return {'70714': [release.Sighting(run, baseline.scheduled(run), 'people', 1)
                      for run in runs]}


class TestSightings(unittest.TestCase):
    def test_people_and_the_tool_before_the_run_only(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'memory'))
            for run in OLD[:2] + [AFTER]:
                with open(os.path.join(d, 'memory', run.replace(':', '_') + '.yaml'),
                          'w') as f:
                    yaml.safe_dump({'run': run, 'normalisation': 9,
                                    'signatures': {'a | b': {'70714': 2}}}, f)
            results = os.path.join(d, 'results.json')
            with open(results, 'w') as f:
                json.dump([{'run': OLD[1], 'job': '5', 'problem': '70714'},
                           {'run': LATE, 'job': '6', 'problem': '70714'},
                           {'run': LATE, 'job': '7', 'problem': '70714'},
                           {'run': LATE, 'job': '8', 'problem': '1',
                            'verdict': 'ambiguous'},
                           {'run': RUN, 'job': '9', 'problem': '70714'}], f)
            found = release.sightings(os.path.join(d, 'memory'), [results], RUN)
        self.assertEqual([(s.run, s.who, s.jobs) for s in found['70714']],
                         [(LATE, 'the tool', 2), (OLD[1], 'people', 2),
                          (OLD[0], 'people', 2)])
        self.assertNotIn('1', found)

    def test_a_records_also_counts(self):
        found = {'70714': [release.Sighting(OLD[0], baseline.scheduled(OLD[0]), 'people', 1)],
                 '111': [release.Sighting(OLD[1], baseline.scheduled(OLD[1]), 'people', 1),
                         release.Sighting(OLD[0], baseline.scheduled(OLD[0]), 'the tool', 1)]}
        self.assertEqual([s.run for s in release.seen(found, record(also=['111']))],
                         [OLD[1], OLD[0]])
        self.assertEqual(release.seen(found, None), [])


class TestDecide(unittest.TestCase):
    def decide(self, rs, said, runs=OLD, judged=True):
        return release.decide(rs, said, sightings(runs), 'v21.2.0', ENDED, judged)

    def test_known_and_seen_in_many_runs_before_needs_no_one(self):
        self.assertEqual(self.decide([result(problem=record())], answer()), (True, []))

    def test_no_judge_or_no_answer(self):
        rs = [result(problem=record())]
        self.assertEqual(self.decide(rs, None, judged=False),
                         (False, ['no AI was asked (the judge is none)']))
        rs[0].notes.append('the judge timed out')
        self.assertEqual(self.decide(rs, None),
                         (False, ['the AI gave no answer: the judge timed out']))

    def test_new_or_unsure_is_for_a_person(self):
        rs = [result(problem=record())]
        self.assertEqual(self.decide(rs, answer(verdict='new', confidence='low')),
                         (False, ['the AI says it is new: no known problem fits']))
        self.assertEqual(self.decide(rs, answer(verdict='unsure')),
                         (False, ['the AI cannot tell what it is']))

    def test_not_highly_sure(self):
        self.assertEqual(self.decide([result(problem=record())], answer(confidence='medium')),
                         (False, ['the AI is only medium sure it is TR 70714']))

    def test_quotes(self):
        rs = [result(problem=record())]
        self.assertEqual(self.decide(rs, answer(quotes_found=False))[1],
                         ['a line the AI quotes is not in the logs'])
        self.assertEqual(self.decide(rs, answer(passed_too=True))[1],
                         ['a job of the run that passed logs every line the AI quotes too'])

    def test_only_the_ai_places_it(self):
        rs = [result(verdict='new')]
        self.assertEqual(self.decide(rs, answer(agrees=False)),
                         (False, ['only the AI places it in TR 70714: the tree, the records '
                                  'and the memory did not']))

    def test_the_ai_and_the_tool_disagree(self):
        rs = [result(problem=record('111', 'other'))]
        self.assertIn('the AI says TR 70714, but the tree and the records say TR 111',
                      self.decide(rs, answer(agrees=False))[1])

    def test_a_poor_track_record(self):
        with mock.patch.dict(report.PRECISION, {'70714': {'right': 5, 'placed': 10}}):
            self.assertEqual(self.decide([result(problem=record())], answer())[1],
                             ['the tool placed jobs in TR 70714 rightly only 5 of the 10 '
                              'times people answered'])
        with mock.patch.dict(report.PRECISION, {'70714': {'right': 19, 'placed': 20}}):
            self.assertTrue(self.decide([result(problem=record())], answer())[0])

    def test_seen_after_its_fix(self):
        rs = [result(problem=record(), verdict='seen-after-fix')]
        self.assertEqual(self.decide(rs, answer())[1],
                         ['its fix is in this build, yet it failed: the fix may not work'])

    def test_seen_in_too_few_runs(self):
        self.assertEqual(self.decide([result(problem=record())], answer(), OLD[:2])[1],
                         ['seen in only 2 earlier runs'])

    def test_seen_only_since_the_runs_compared_with(self):
        late = [LATE, 'yuriw-2026-11-21_10:00:00-rados-umbrella-distro-default-trial',
                'yuriw-2026-11-22_10:00:00-rados-umbrella-distro-default-trial']
        self.assertEqual(self.decide([result(problem=record())], answer(), late)[1],
                         ['first seen after v21.2.0, on 2026-11-20: it may be new since then'])

    def test_failed_the_same_way_in_the_runs_compared_with(self):
        rs = [result(problem=record(), baseline_=[(LAST, '4', True)])]
        self.assertEqual(self.decide(rs, answer(), []), (True, []))


class TestTheJudgesEvidence(unittest.TestCase):
    def test_history(self):
        found = sightings(OLD + [LATE])
        text = release.history_text([('70714', 'mon crash'), ('99', 'other')], found,
                                    'v21.2.0', ENDED)
        self.assertIn('70714 "mon crash": 4 earlier runs, 3 of them before v21.2.0:', text)
        self.assertIn(f'  2026-11-20  people    {LATE} (1 job)', text)
        self.assertIn('99 "other": 0 earlier runs, 0 of them before v21.2.0.', text)

    def test_comparison(self):
        r = result(baseline_=[(LAST, '4', True), (LAST, '5', False)])
        self.assertEqual(release.comparison_text(r, "v21.2.0's own runs", 2),
                         "# How this job's test did in v21.2.0's own runs.\n"
                         'Passed it: 2 times.\n'
                         f'Failed it the same way: {LAST}/4\n'
                         f'Failed it another way: {LAST}/5\n')
        self.assertIn('They did not run this test.',
                      release.comparison_text(result(), 'x', 0))

    def test_the_task_and_schema(self):
        task = pack.releasing('v21.2.0', "v21.2.0's own runs")
        self.assertIn("comparison.txt: how this job's test did in v21.2.0's own runs", task)
        self.assertIn('"high" only if the logs show', task)
        def log_evidence(files, workdir):
            with open(os.path.join(workdir, 'excerpts.txt'), 'w') as f:
                f.write('1: FAILED\n')

        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(pack, '_log_evidence', log_evidence):
            files = mock.MagicMock()
            files.base = 'https://x/'
            prompts = pack.build(d, files, result(), [], task=task,
                                 extra={'history.txt': 'H\n', 'comparison.txt': 'C\n'},
                                 blind=True, kind='release')
            self.assertEqual(prompts['kind'], 'release')
            self.assertIn('"confidence"', prompts['inline'])
            self.assertIn('=== history.txt ===\nH\n', prompts['inline'])
            # The judge's other prompts are as they were: no history, no confidence.
            plain = pack.build(d, files, result(), [])
            self.assertNotIn('history.txt', plain['inline'])
            self.assertNotIn('"confidence"', plain['inline'])
            self.assertFalse(os.path.exists(os.path.join(d, 'history.txt')))


class TestACascade(unittest.TestCase):
    def judge(self, name, said):
        j = mock.MagicMock(return_value=dict(said, cost=1))
        j.name = name
        return j

    def test_goes_on_until_a_judge_is_highly_sure(self):
        cheap = self.judge('cheap', answer(confidence='medium'))
        dear = self.judge('dear', answer())
        got = CascadeJudge([cheap, dear])('w', {'inline': 'p', 'kind': 'release'})
        self.assertEqual(got['confidence'], 'high')
        self.assertEqual(got['costs'], [('cheap', 1), ('dear', 1)])

    def test_a_verdict_without_confidence_stops_it(self):
        cheap = self.judge('cheap', {'verdict': 'duplicate', 'problem': '1'})
        dear = self.judge('dear', answer())
        CascadeJudge([cheap, dear])('w', {'inline': 'p'})
        dear.assert_not_called()


class TestTheReview(unittest.TestCase):
    def groups(self):
        known = result('1', record())
        known.release = {'cleared': True, 'why': [], 'seen': 4, 'before': 3,
                         'answer': answer()}
        new = result('2', verdict='new', new_since='v21.2.0')
        new.release = {'cleared': False, 'why': ['the AI says it is new: no known problem fits'],
                       'answer': answer(verdict='new', summary='osd crash in foo',
                                        doubts='not seen before')}
        return [[known], [new]]

    def test_lines(self):
        out = release.lines(RUN, self.groups(), 'v21.2.0')
        self.assertEqual(out[0], 'For a person to review: 1 group (1 jobs)')
        self.assertEqual(out[2], '1. 2: not a known problem: osd crash in foo')
        self.assertEqual(out[3], '   new since v21.2.0')
        self.assertEqual(out[4], '   Why a person: the AI says it is new: no known problem fits')
        self.assertEqual(out[5], "   The AI's doubts: not seen before")
        self.assertIn('- 1: TR 70714 "mon crashes in misc.sh"; seen in 4 earlier runs, 3 of '
                      'them before v21.2.0', out)
        linked = '\n'.join(release.lines(RUN, self.groups(), 'v21.2.0', link_jobs=True))
        self.assertIn('[TR 70714](https://tracker.ceph.com/issues/70714)', linked)
        self.assertIn(f'[2](https://pulpito.ceph.com/{RUN}/2/)', linked)

    def test_the_verdict(self):
        every = self.groups()
        self.assertEqual(release.verdict_line(every),
                         '1 of 2 groups of failures (1 of 2 jobs) need a person, as they '
                         'may be regressions.')
        self.assertTrue(release.verdict_line(every[:1]).startswith('No regressions found'))
        self.assertEqual(release.verdict_line([]), 'No failed or dead jobs: nothing to review.')

    def test_write(self):
        with tempfile.TemporaryDirectory() as d:
            md, js = release.write(d, RUN, self.groups(), [], 'v21.2.0', 'Claude (haiku)')
            with open(js) as f:
                got = json.load(f)
            with open(md) as f:
                text = f.read()
        self.assertEqual([g['needs_a_person'] for g in got['groups']], [False, True])
        self.assertEqual(got['groups'][1]['new_since'], ['2'])
        self.assertEqual(got['groups'][0]['ai']['confidence'], 'high')
        self.assertIn('The AI (Claude (haiku)) was asked', text)


class TestSince(unittest.TestCase):
    def test_notes_name_the_runs(self):
        whose = baseline.named_runs(
            [LAST, 'yuriw-2026-10-14_18:39:24-rados-x-distro-default-trial'])
        self.assertEqual(whose, 'the runs of 2026-10-14 to 2026-10-23')
        r = result()
        baseline.compare(r, {}, whose, {baseline.test_of(r.job.description): 2}, whose)
        self.assertEqual(r.notes, [f'new since {whose}: they passed this test 2 times'])
        self.assertEqual(r.new_since, whose)
        self.assertEqual(report.new_since([r]),
                         f"New since {whose}, which passed these jobs' tests: 1.")
        r = result()
        baseline.compare(r, {baseline.test_of(r.job.description): [(LAST, '4', 'Command failed')]},
                         whose, {}, whose)
        self.assertEqual(r.notes, [f'{whose} failed this test the same way, so it is not new '
                                   f'since them: {LAST}/4'])

    def test_compare_with_runs(self):
        from qa_triage import cli
        triage = SimpleNamespace()
        jobs = [Job(LAST, '1', 'fail', 'rados/singleton/{all/misc}', 'x'),
                Job(LAST, '2', 'pass', 'rados/singleton/{all/misc}', '')]
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(cli, 'list_jobs', return_value=jobs):
            line = cli.compare_with_runs(triage, [f'https://pulpito.ceph.com/{LAST}/'], d,
                                         say=lambda *_: None)
        self.assertEqual(triage.base, 'the runs of 2026-10-23')
        self.assertEqual(triage.base_whose, triage.base)
        self.assertEqual(triage.base_until, ENDED)
        self.assertEqual(sum(triage.base_passes.values()), 1)
        self.assertTrue(line[0].startswith('Compared with the runs of 2026-10-23, as --since '
                                           'named them: 1 runs'))


if __name__ == '__main__':
    unittest.main()
