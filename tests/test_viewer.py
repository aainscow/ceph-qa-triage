import gzip
import io
import os
import re
import shutil
import tempfile
import threading
import time
import unittest
import zlib

from fakes import RUN, job

from qa_triage import archive_host, panes, viewer, walk
from qa_triage.archive_host import Book
from qa_triage.graph import Result
from qa_triage.sources import Hit, SshJobFiles
from qa_triage.tree.core import Finding, Step

# Runs here the command that ssh would run on the host ($1).
FAKE_SSH = ['sh', '-c', 'exec sh -c "$2"', 'ssh']


def text(lines):
    return ''.join(f'{line}\n' for line in lines).encode()


def book(data, span=1 << 12):
    """A Book of data, with marks every span bytes, so that small files have many."""
    b = Book(io.BytesIO(data), len(data))
    b.span, b.chunk = span, 256
    return b


class TestBook(unittest.TestCase):
    """A file's lines, read from any line, as they are read through."""

    LINES = [f'line {n} ' + 'x' * (n % 37) for n in range(1, 20001)]

    def check(self, b, lines):
        # Read from the start, and from places before and after the marks it made.
        self.assertEqual([t.decode() for _, t in b.numbered(1)], lines)
        self.assertGreater(len(b.marks), 3)
        self.assertEqual(b.total, len(lines))
        for start in (1, 2, 777, 5000, 12345, len(lines) - 1, len(lines)):
            got = b.lines(start, 5)
            self.assertEqual(got['lines'], lines[start - 1:start + 4], start)
        self.assertEqual(b.lines(len(lines) + 1, 5)['lines'], [])

    def test_plain(self):
        self.check(book(text(self.LINES)), self.LINES)

    def test_gzipped(self):
        self.check(book(gzip.compress(text(self.LINES))), self.LINES)

    def test_jump_before_reading_through(self):
        # A jump far in reads on to it, making the marks as it goes; one back uses them.
        b = book(gzip.compress(text(self.LINES)))
        self.assertEqual(b.lines(15000, 2)['lines'], self.LINES[14999:15001])
        self.assertIsNone(b.total)
        self.assertGreaterEqual(b.known, 15000)
        self.assertEqual(b.lines(3, 1)['lines'], [self.LINES[2]])
        self.assertEqual(b.count()['total'], len(self.LINES))

    def test_members(self):
        # gzip files of several members, as concatenated logs are.
        data = gzip.compress(text(self.LINES[:7000])) + gzip.compress(text(self.LINES[7000:]))
        self.check(book(data), self.LINES)

    def test_truncated_and_unended(self):
        # A .gz file cut short ends where it breaks; a last line with no \n is a line.
        data = gzip.compress(text(self.LINES))
        b = book(data[:len(data) // 2])
        got = [t.decode() for _, t in b.numbered(1)]
        self.assertEqual(got[:-1], self.LINES[:len(got) - 1])
        self.assertEqual(b.total, len(got))
        b = book(b'one\ntwo\nthree')
        self.assertEqual(b.lines(2, 5)['lines'], ['two', 'three'])
        self.assertEqual(b.total, 3)
        self.assertEqual(book(b'').count()['total'], 0)

    def test_long_line(self):
        # A line longer than many marks' span is one line, and is cut when shown.
        long = 'y' * 50000
        lines = ['before', long, 'after']
        b = book(text(lines), span=1000)
        self.assertEqual(b.lines(1, 3)['lines'],
                         ['before', long[:archive_host.MAX_TEXT], 'after'])
        self.assertEqual(b.lines(3, 1)['lines'], ['after'])

    def test_find_and_filter(self):
        b = book(gzip.compress(text(self.LINES)))
        regex = re.compile(r'^line 1234\d ')
        self.assertEqual(b.find(regex, 1)['line'], 12340)
        self.assertEqual(b.find(regex, 12341)['line'], 12341)
        self.assertEqual(b.find(regex, 12350), {'line': None})
        # Back: the last before the line, from marks before it.
        self.assertEqual(b.find(regex, 19000, back=True)['line'], 12349)
        self.assertEqual(b.find(regex, 12345, back=True)['line'], 12344)
        self.assertEqual(b.find(regex, 12340, back=True), {'line': None})
        found = b.filter(re.compile(r'^line 7\d\d '), 1, 50)
        self.assertEqual([n for n, _ in found['hits']], list(range(700, 750)))
        self.assertEqual(found['next'], 750)
        rest = b.filter(re.compile(r'^line 7\d\d '), found['next'], 500)
        self.assertEqual([n for n, _ in rest['hits']], list(range(750, 800)))
        self.assertIsNone(rest['next'])
        # Out of time, it says where to go on from.
        slow = b.find(re.compile('never'), 1, budget=0)
        self.assertIsNone(slow['line'])
        self.assertGreater(slow['next'], 1)

    def test_serve(self):
        top = tempfile.mkdtemp(prefix='qa_triage-viewer-')
        self.addCleanup(shutil.rmtree, top)
        with gzip.open(os.path.join(top, 'teuthology.log.gz'), 'wb') as f:
            f.write(text(self.LINES))
        requests = [{'seq': 1, 'op': 'open', 'root': top, 'path': 'teuthology.log'},
                    {'seq': 2, 'op': 'lines', 'id': 1, 'start': 10, 'count': 2},
                    {'seq': 3, 'op': 'find', 'id': 1, 'pattern': 'line 99 ', 'start': 1},
                    {'seq': 4, 'op': 'lines', 'id': 7, 'start': 1, 'count': 1},
                    {'seq': 5, 'op': 'open', 'root': top, 'path': '../etc/passwd'}]
        out = io.BytesIO()
        archive_host.serve(io.BytesIO(b''.join(
            archive_host.json.dumps(r).encode() + b'\n' for r in requests)), out)
        answers = [archive_host.json.loads(line) for line in out.getvalue().splitlines()]
        # The archive gzipped it since: it is opened by the name it has now.
        self.assertEqual(answers[0]['path'], 'teuthology.log.gz')
        self.assertEqual(answers[1]['lines'], self.LINES[9:11])
        self.assertEqual(answers[2]['line'], 99)
        self.assertIn('no file 7 is open', answers[3]['error'])
        self.assertIn('outside the job directory', answers[4]['error'])
        self.assertEqual([a['seq'] for a in answers], [1, 2, 3, 4, 5])


def settle(reader, test, timeout=20):
    """Until the reader has done what was asked, and test() is true."""
    end = time.time() + timeout
    while time.time() < end:
        if not reader.busy and test():
            return True
        time.sleep(0.02)
    return False


class TestLocalShelf(unittest.TestCase):
    def test_closing_waits_for_a_request_opening_a_book(self):
        # The reader's thread may be in a request, adding a book, when the shelf is
        # closed: close waits for it, then closes every book, the one added too.
        shelf = viewer.LocalShelf(opener=lambda root, rel: (io.BytesIO(b'a\n'), rel, 2))
        opened = io.BytesIO()
        shelf.lock.acquire()
        closing = threading.Thread(target=shelf.close)
        closing.start()
        closing.join(0.2)
        self.assertTrue(closing.is_alive())
        shelf.books['added'] = Book(opened, 0)
        shelf.lock.release()
        closing.join(5)
        self.assertFalse(closing.is_alive())
        self.assertTrue(opened.closed)
        self.assertEqual(shelf.books, {})


class TestViewer(unittest.TestCase):
    """The viewer, over a session of archive_host.py's serve, run here as ssh would run
    it on the archive's host."""

    LINES = [f'2026-10-22T20:43:{n % 60:02}.000 osd.{n % 3} line {n}' for n in range(1, 3001)]

    def setUp(self):
        self.top = tempfile.mkdtemp(prefix='qa_triage-viewer-')
        self.addCleanup(shutil.rmtree, self.top)
        log = os.path.join(self.top, RUN, '1', 'remote', 'h1', 'log')
        os.makedirs(log)
        with gzip.open(os.path.join(log, 'ceph-osd.0.log.gz'), 'wb') as f:
            f.write(text(self.LINES + ['\tFAILED assert(x)\x1b']))
        self.files = SshJobFiles(job('1'), 'host', self.top, ssh=FAKE_SSH)
        self.reader = viewer.Reader(viewer.shelf_for(self.files))
        self.addCleanup(self.reader.close)
        self.doc = viewer.Document(self.reader, self.files.root, 'remote/h1/log/ceph-osd.0.log')

    def test_lines(self):
        view = viewer.View(self.doc, 1500, r'osd\.2', 0)
        rows = view.rows(10, 80)
        # Not here yet: fetched in the background.
        self.assertIn(('…', 'waiting'), rows[0][0])
        self.assertTrue(settle(self.reader, lambda: all(
            ('…', 'waiting') not in pieces for pieces, _ in view.rows(10, 80))))
        rows = view.rows(10, 80)
        numbers = [n for _, n in rows]
        self.assertIn(1500, numbers)
        pieces, _ = rows[numbers.index(1500)]
        # The line the step points at, chosen, what the regex finds in it found.
        self.assertEqual(pieces[0], (' 1500 ', 'chosen'))
        self.assertTrue(any(s == 'target' and t.endswith('osd.0 line 1500') for t, s in pieces))
        found = [t for pieces, _ in rows for t, s in pieces if s == 'found']
        self.assertTrue(found and all(t == 'osd.2' for t in found))
        # The name the archive has it by now, and how many lines it has, once counted.
        self.assertEqual(self.doc.name, 'remote/h1/log/ceph-osd.0.log.gz')
        self.assertTrue(settle(self.reader, lambda: self.doc.total == 3001))
        self.assertIn('line 1,500 of 3,001', view.title())
        # A tab and a terminal's escape are shown as a terminal can.
        view.goto(3001)
        self.assertTrue(settle(self.reader, lambda: view.chosen_line()[1] is not None))
        last = [t for pieces, n in view.rows(10, 80) if n == 3001 for t, _ in pieces]
        self.assertEqual(''.join(last[1:]), '        FAILED assert(x)·')

    def test_wrap_and_scroll(self):
        view = viewer.View(self.doc, 1, None)
        settle(self.reader, lambda: view.chosen_line()[1] is not None)
        view.wrap = True
        rows = view.rows(6, 30)
        self.assertEqual([n for _, n in rows], [1, 1, 2, 2, 3, 3])
        view.wrap = False
        view.left = 11
        rows = view.rows(3, 30)
        self.assertTrue(rows[0][0][1][0].startswith('20:43:01'))
        view.move(20)
        self.assertEqual(view.cursor, 21)
        self.assertLessEqual(view.top, 21)
        self.assertGreater(view.top + view.height, 21)

    def test_search_and_filter(self):
        # The last line a regex finds, from the end back, as teuthology's summary is.
        view = viewer.View(self.doc, 1, r'osd\.1 line', 0)
        view.search(back=True, start=viewer.END)
        self.assertTrue(settle(self.reader, lambda: view.cursor == 2998))
        self.assertEqual(view.target, 2998)
        view = viewer.View(self.doc, 1, r'line 2999$', 0)
        view.search()
        self.assertTrue(settle(self.reader, lambda: view.cursor == 2999))
        view.set_pattern('line 5$')
        view.search(back=True)
        self.assertTrue(settle(self.reader, lambda: view.cursor == 5))
        view.search()
        self.assertTrue(settle(self.reader, lambda: view.said.startswith('No line after')))
        view.set_filter(r'osd\.1 line 1\d$')
        self.assertTrue(settle(self.reader, lambda: view.filter.done[0]))
        self.assertEqual([n for n, _ in view.filter.hits], [10, 13, 16, 19])
        self.assertEqual([n for _, n in view.rows(10, 80)], [10, 13, 16, 19])
        self.assertIn('filter', view.title())
        view.move(2)
        view.leave_filter()
        self.assertEqual((view.filter, view.cursor), (None, 16))

    def test_session_ends(self):
        # The host's session ends: the next request opens another, and the file again.
        view = viewer.View(self.doc, 10, None)
        settle(self.reader, lambda: view.chosen_line()[1] is not None)
        self.reader.shelf.p.kill()
        self.reader.shelf.p.wait()
        view.goto(2800)
        self.assertTrue(settle(self.reader, lambda: view.chosen_line()[1] is not None))
        self.assertEqual(view.chosen_line()[1], self.LINES[2799])


class TestWalk(unittest.TestCase):
    def result(self):
        from fakes import problems
        [p] = problems({'id': '70669', 'title': 'test_list_enabled_module', 'kind': 'test',
                        'tracker': 'https://tracker.ceph.com/issues/70669',
                        'match': {'reason': 'x'},
                        'confirm': [{'file': 'teuthology.log', 'pattern': 'Max retries'}]})
        r = Result(job('1', reason='Command failed (workunit test x) with status 1'),
                   verdict='duplicate', problem=p, sure=True, path=['records'])
        hit = Hit('teuthology.log', 120, 'ERROR: test_list_enabled_module', (7, 31))
        r.finding = Finding(path=['root', 'test'], steps=[
            Step('root', 'What failed?', 'a test', 'a test failed', [hit])], conclusive=True)
        check = p.confirm[0]
        r.checks = [('70669', 'confirm', check,
                     [Hit('teuthology.log.gz', 130, 'Max retries exceeded', (0, 11))]),
                    ('70669', 'exclude', check, [])]
        r.opinion = {'judge': 'claude:haiku', 'agrees': True, 'explanation': 'It is 70669.',
                     'walkthrough': [{'title': 'The error', 'do': 'Read it.',
                                      'evidence': [
                                          {'file': 'excerpts.txt', 'text': '120: ERROR: x',
                                           'shows': 'the error',
                                           'lines': [['teuthology.log', 120,
                                                      'ERROR: test_list_enabled_module',
                                                      [0, 6]]]},
                                          {'file': 'excerpts.txt', 'text': 'never located'},
                                          {'file': 'checks.txt', 'text': 'a check'}]}]}
        r.workdir = '/evidence'
        return r

    def test_steps(self):
        steps = walk.steps(self.result())
        self.assertEqual([s.part for s in steps],
                         ['failure', 'agent', 'agent', 'tree', 'records', 'records', 'verdict'])
        failure = steps[0]
        # Where the tree says to start reading, and teuthology's summary, the last line
        # that has failure_reason.
        self.assertEqual(failure.links[0].where, 'teuthology.log:120')
        self.assertEqual((failure.links[1].file, failure.links[1].line,
                          failure.links[1].pattern),
                         ('teuthology.log', walk.LAST, '^failure_reason:'))
        judged = steps[2]
        self.assertEqual(judged.title, 'The error')
        located, unlocated, evidence = judged.links
        self.assertEqual((located.where, located.pattern, located.shows),
                         ('teuthology.log:120', 'ERROR:', 'the error'))
        # Where the logs have it is not known: the viewer finds it.
        self.assertEqual((unlocated.file, unlocated.line, unlocated.pattern),
                         ('teuthology.log', 0, 'never\\ located'))
        self.assertEqual((evidence.file, evidence.evidence), ('checks.txt', '/evidence'))
        tree = steps[3]
        self.assertEqual((tree.links[0].where, tree.links[0].pattern),
                         ('teuthology.log:120', 'test_list_enabled_module'))
        # A check's own regex; one that found nothing points at its file.
        confirm, exclude = steps[4], steps[5]
        self.assertEqual((confirm.links[0].where, confirm.links[0].pattern),
                         ('teuthology.log.gz:130', 'Max retries'))
        self.assertIn('found nothing', exclude.title)
        self.assertEqual((exclude.links[0].file, exclude.links[0].line), ('teuthology.log', 0))
        self.assertIn('TR 70669', steps[-1].text)
        text = walk.markdown(steps, RUN, '1', 'trial200:/a', chosen=2)
        self.assertIn('**<- the person is on this step**', text.split('\n3. ')[1].split('\n')[0])
        self.assertIn('regex /Max retries/', text)


class TestPanes(unittest.TestCase):
    def test_detect(self):
        which = {'tmux': '/usr/bin/tmux', 'osascript': '/usr/bin/osascript'}.get
        self.assertEqual(panes.detect({'TMUX': '/tmp/t,1,0', 'TERM_PROGRAM': 'iTerm.app'},
                                      'darwin', which), 'tmux')
        self.assertEqual(panes.detect({'TERM_PROGRAM': 'iTerm.app'}, 'darwin', which), 'iterm2')
        # Over ssh, iTerm2 is on another machine.
        self.assertEqual(panes.detect({'TERM_PROGRAM': 'iTerm.app', 'SSH_CONNECTION': 'x'},
                                      'darwin', which), 'here')
        self.assertEqual(panes.detect({}, 'linux', which), 'here')
        self.assertEqual(panes.chosen('here', {'TMUX': 'x'}), 'here')

    def test_open_beside(self):
        directory = tempfile.mkdtemp(prefix='qa_triage-panes-')
        self.addCleanup(shutil.rmtree, directory)
        ran = []

        def run(argv, **kw):
            ran.append(argv)
            return type('P', (), {'returncode': 0, 'stderr': '', 'stdout': ''})()
        env = {'TMUX': 'x', 'TMUX_PANE': '%3', 'PATH': '/bin'}
        done = panes.open_beside('tmux', ['lnav', 'a b'], '/work', said=['hello'],
                                 env={'BOB_API_KEY': '~/.bob key'}, directory=directory,
                                 environ=env, run=run)
        self.assertEqual(done, (True, 'opened in a tmux pane beside this one'))
        argv = ran[0]
        self.assertEqual(argv[:6], ['tmux', 'split-window', '-h', '-t', '%3', '-c'])
        script = argv[-1].split()[-1]
        with open(script) as f:
            body = f.read()
        self.assertIn("lnav 'a b'", body)
        # The key is read from its file as the pane starts; it is not in the script.
        self.assertIn('export BOB_API_KEY="$(cat \'~/.bob key\')"', body)
        self.assertIn("printf \"%s\\n\" hello", body)
        self.assertEqual(panes.open_beside('here', ['x'], '/'), None)
        ran.clear()
        panes.open_beside('iterm2', ['claude'], '/w', directory=directory,
                          environ={'ITERM_SESSION_ID': 'w0t0p0:ABC-1'}, run=run)
        self.assertEqual(ran[0][:2], ['osascript', '-e'])
        self.assertIn('if unique id of s is "ABC-1"', ran[0][2])
        self.assertIn('split vertically with default profile command "/bin/sh ', ran[0][2])

    def test_script_runs(self):
        directory = tempfile.mkdtemp(prefix='qa_triage-panes-')
        self.addCleanup(shutil.rmtree, directory)
        path = panes.script(['sh', '-c', 'echo "$GREETING" > out'], directory, said=['hi'],
                            env={'GREETING': os.path.join(directory, 'key')},
                            directory=directory, environ={'PATH': os.environ['PATH']})
        with open(os.path.join(directory, 'key'), 'w') as f:
            f.write('from the file')
        import subprocess
        p = subprocess.run(['sh', path], capture_output=True, text=True,
                           env={'PATH': os.environ['PATH']})
        self.assertEqual(p.stdout, 'hi\n')
        with open(os.path.join(directory, 'out')) as f:
            self.assertEqual(f.read(), 'from the file\n')
        # It removes itself as it starts.
        self.assertFalse(os.path.exists(path))


class TestAMissingFile(unittest.TestCase):
    def test_a_file_the_job_does_not_have_is_named(self):
        # Not FileNotFoundError and the path on the archive's host: the file, and that
        # the job has none.
        top = tempfile.mkdtemp()
        os.makedirs(os.path.join(top, 'remote', 'trial009', 'log'))
        rel = 'remote/trial095/log/ceph-mgr.x.log.gz'
        found = archive_host.answer_book({}, {'op': 'open', 'root': top, 'path': rel,
                                              'seq': 3})
        self.assertEqual(found, {'error': f"{rel} is not in this job's archive", 'seq': 3})


if __name__ == '__main__':
    unittest.main()
