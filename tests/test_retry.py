"""A busy server's errors, such as qa-proxy's 503s, are tried again."""
import io
import unittest
import urllib.error
from unittest import mock

from qa_triage import sources


def error(code):
    return urllib.error.HTTPError('https://qa-proxy.ceph.com/x', code, 'busy', {},
                                  io.BytesIO())


class TestRetry(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(sources.time, 'sleep')
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)

    def test_busy_server_tried_again(self):
        page = io.BytesIO(b'ok')
        with mock.patch.object(sources.urllib.request, 'urlopen',
                               side_effect=[error(503), error(502), page]) as urlopen:
            self.assertIs(sources._open('https://qa-proxy.ceph.com/x'), page)
        self.assertEqual(urlopen.call_count, 3)
        self.assertEqual(self.sleep.call_count, 2)

    def test_busy_server_gives_up(self):
        with mock.patch.object(sources.urllib.request, 'urlopen',
                               side_effect=[error(503)] * sources.RETRIES) as urlopen:
            with self.assertRaises(urllib.error.HTTPError) as found:
                sources._open('https://qa-proxy.ceph.com/x')
        self.assertEqual(found.exception.code, 503)
        self.assertEqual(urlopen.call_count, sources.RETRIES)

    def test_dropped_connection_tried_again(self):
        page = io.BytesIO(b'ok')
        dropped = urllib.error.URLError(OSError('[SSL: UNEXPECTED_EOF_WHILE_READING]'))
        with mock.patch.object(sources.urllib.request, 'urlopen',
                               side_effect=[dropped, page]) as urlopen:
            self.assertIs(sources._open('https://qa-proxy.ceph.com/x'), page)
        self.assertEqual(urlopen.call_count, 2)

    def test_text_read_dropped_tried_again(self):
        class Dropped(io.BytesIO):
            def read(self, *args):
                raise ConnectionResetError('reset')
        with mock.patch.object(sources.urllib.request, 'urlopen',
                               side_effect=[Dropped(), io.BytesIO(b'text')]):
            self.assertEqual(sources._get_text('https://pulpito.ceph.com/x'), 'text')

    def test_other_errors_are_not_tried_again(self):
        with mock.patch.object(sources.urllib.request, 'urlopen',
                               side_effect=[error(404)]) as urlopen:
            with self.assertRaises(urllib.error.HTTPError):
                sources._open('https://qa-proxy.ceph.com/x')
        self.assertEqual(urlopen.call_count, 1)
        self.sleep.assert_not_called()


if __name__ == '__main__':
    unittest.main()
