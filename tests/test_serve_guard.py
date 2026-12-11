"""serve takes what triages, writes or pushes only from its own pages: a POST with the
token its pages carry, naming this server, from no other site."""

import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from qa_triage import serve  # noqa: E402

TOKEN = 'the-token'


class Task:
    def __init__(self, number, arg):
        self.number, self.arg, self.run = number, arg, None


class Site:
    """What the handler asks of serve's Site, keeping what it was asked to do."""

    def __init__(self, directory):
        self.directory, self.proposal, self.problems = directory, None, []
        self.started, self.deepened, self.tasks = [], [], {}

    def start(self, arg):
        task = Task(len(self.tasks) + 1, arg)
        self.tasks[task.number] = task
        self.started.append(arg)
        return task

    def task_of_run(self, run):
        return self.start(run)

    def deep(self, task, again=False):
        self.deepened.append((task.number, again))
        return task

    def describe(self, task):
        return {'number': task.number, 'arg': task.arg}

    def reviewing(self, run):
        return False

    def mark(self, run, jobs, said):
        return [], 'runs/x.html'

    def entries_of(self, run):
        return []


class TestGuard(unittest.TestCase):
    def setUp(self):
        self.top = tempfile.mkdtemp(prefix='qa_triage-guard-')
        self.addCleanup(shutil.rmtree, self.top)
        with open(os.path.join(self.top, 'index.html'), 'w') as f:
            f.write('<!DOCTYPE html><html><head><title>t</title></head><body>home</body></html>')
        self.site = Site(self.top)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), serve.handler(self.site, TOKEN))
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def ask(self, method, path, headers=None, host=None):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        c.putrequest(method, path, skip_host=True)
        c.putheader('Host', host or f'127.0.0.1:{self.port}')
        for k, v in (headers or {}).items():
            c.putheader(k, v)
        c.putheader('Content-Length', '0')
        c.endheaders()
        r = c.getresponse()
        body = r.read().decode()
        c.close()
        return r.status, body

    def test_pages_carry_the_token(self):
        status, body = self.ask('GET', '/')
        self.assertEqual(status, 200)
        self.assertIn(f'<meta name="qa-token" content="{TOKEN}">', body)
        self.assertIn("'X-QA-Token'", body)

    def test_a_post_needs_the_token(self):
        self.assertEqual(self.ask('POST', '/triage?run=r1')[0], 403)
        self.assertEqual(self.ask('POST', '/triage?run=r1', {'X-QA-Token': 'wrong'})[0], 403)
        self.assertEqual(self.ask('POST', '/push', {'X-QA-Token': 'wrong'})[0], 403)
        self.assertEqual(self.ask('POST', '/mark')[0], 403)
        self.assertEqual(self.site.started, [])
        status, body = self.ask('POST', '/triage?run=r1',
                                {'X-QA-Token': TOKEN, 'Accept': 'application/json'})
        self.assertEqual((status, json.loads(body)['arg']), (200, 'r1'))
        self.assertEqual(self.site.started, ['r1'])
        status, _ = self.ask('POST', '/deep/1?again=1', {'X-QA-Token': TOKEN})
        self.assertEqual((status, self.site.deepened), (200, [(1, True)]))

    def test_a_link_triages_nothing(self):
        status, body = self.ask('GET', '/triage?run=r2')
        self.assertEqual(status, 200)
        self.assertIn('id="start"', body)
        self.assertIn('var RUN = "r2";', body)
        self.assertEqual(self.site.started, [])
        self.assertEqual(self.ask('GET', '/deep?run=r2')[0], 405)
        self.assertEqual(self.ask('GET', '/deep/1')[0], 405)
        self.assertEqual(self.site.deepened, [])

    def test_another_host_or_site_is_refused(self):
        # A site whose name resolves to 127.0.0.1 (DNS rebinding) names itself.
        self.assertEqual(self.ask('GET', '/', host=f'evil.example:{self.port}')[0], 403)
        self.assertEqual(self.ask('POST', '/triage?run=r3', {'X-QA-Token': TOKEN},
                                  host=f'evil.example:{self.port}')[0], 403)
        self.assertEqual(self.ask('POST', '/triage?run=r3', {
            'X-QA-Token': TOKEN, 'Origin': 'https://evil.example'})[0], 403)
        self.assertEqual(self.site.started, [])
        status, _ = self.ask('POST', '/triage?run=r3', {
            'X-QA-Token': TOKEN, 'Origin': f'http://localhost:{self.port}'},
            host=f'localhost:{self.port}')
        self.assertEqual((status, self.site.started), (303, ['r3']))

    def test_no_other_site_holds_a_page_in_a_frame(self):
        for path in ('/', '/nothing-here'):
            c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
            c.request('GET', path)
            r = c.getresponse()
            r.read()
            c.close()
            self.assertEqual(r.getheader('Content-Security-Policy'), "frame-ancestors 'self'")
            self.assertEqual(r.getheader('X-Frame-Options'), 'SAMEORIGIN')


NODE = shutil.which('node') or ('/opt/homebrew/bin/node'
                                if os.path.exists('/opt/homebrew/bin/node') else None)
# serve.GUARD's fetch() over a fake one, in a page of serve's: the token each request
# was sent with.
GUARD_RUN = """
var seen = [];
var document = {querySelector: function () { return {content: 'TOK'}; }};
var location = {href: 'http://127.0.0.1:8070/runs/x.html', origin: 'http://127.0.0.1:8070'};
var window = {fetch: function (u, o) { seen.push([u, (o.headers || {})['X-QA-Token'] || null]); }};
%s
window.fetch('/api/review/r/status');
window.fetch('push', {method: 'POST'});
window.fetch('triage?run=a', {method: 'POST', headers: {'Content-Type': 'x'}});
window.fetch('//evil.example/x');
window.fetch('https://evil.example/x', {method: 'POST'});
console.log(JSON.stringify(seen));
"""


@unittest.skipUnless(NODE, 'node is not installed')
class TestTheGuardSendsTheToken(unittest.TestCase):
    def test_to_serve_only(self):
        script = serve.GUARD.format(token='TOK').split('<script>', 1)[1].rsplit('</script>')[0]
        out = subprocess.run([NODE, '-e', GUARD_RUN % script], capture_output=True, text=True,
                             timeout=30, check=True).stdout
        self.assertEqual(json.loads(out), [
            ['/api/review/r/status', 'TOK'], ['push', 'TOK'], ['triage?run=a', 'TOK'],
            ['//evil.example/x', None], ['https://evil.example/x', None]])


if __name__ == '__main__':
    unittest.main()
