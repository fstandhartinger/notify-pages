import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import server


class TestAskqMedia(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.token = 'T' * 40
        state = patch.multiple(server, DIR=self.directory.name, TOKEN=self.token, _misses={})
        state.start()
        self.addCleanup(state.stop)
        app = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.addCleanup(app.server_close)
        thread = threading.Thread(target=app.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(app.shutdown)
        self.base = 'http://127.0.0.1:%d' % app.server_port
        self.page = 'A' * 32
        self.api = f'/api/pages/{self.page}'
        self.reader = f'/p/{self.page}'

    def call(self, method, path, data=None, auth=False, **headers):
        if auth:
            headers['Authorization'] = 'Bearer ' + self.token
        if isinstance(data, dict):
            data = json.dumps(data).encode()
        r = urllib.request.Request(self.base + path, data, headers, method=method)
        try:
            out = urllib.request.urlopen(r, timeout=2)
        except urllib.error.HTTPError as error:
            out = error
        with out:
            return out.code, out.headers, out.read()

    def page_put(self, enabled=False, expires=None):
        body = {'html': '<html>' + server.MEDIA_SLOT + '</html>', 'askq_media': enabled,
                'expires': expires if expires is not None else time.time() + 60}
        self.assertEqual(self.call('PUT', self.api, body, auth=True)[0], 200)

    def test_capability_range_and_expiry(self):
        video = b'\0\0\0\x18ftypisom0123456789'
        self.page_put()
        self.assertNotIn('media-src', self.call('GET', self.reader)[1]['Content-Security-Policy'])
        params = {'Content-Type': 'video/mp4'}
        self.assertEqual(self.call('PUT', self.api + '/media/video', video, **params)[0], 401)
        self.assertEqual(self.call('PUT', self.api + '/media/video', video, auth=True, **params)[0], 404)
        self.page_put(enabled=True)
        self.assertEqual(self.call('PUT', self.api + '/media/video', b'<html>', auth=True, **params)[0], 400)
        self.assertEqual(self.call('PUT', self.api + '/media/video', video, auth=True, **params)[0], 200)
        code, hdr, body = self.call('GET', self.reader + '/media/video', Range='bytes=0-1')
        self.assertEqual((code, body), (206, video[:2]))
        self.assertEqual(hdr['Cache-Control'], 'no-store')
        self.assertEqual(hdr['Content-Range'], f'bytes 0-1/{len(video)}')
        self.assertEqual(self.call('GET', self.reader + '/media/video', Range='bytes=-3')[2], video[-3:])
        self.assertEqual(self.call('GET', self.reader + '/media/video', Range='bytes=99-')[0], 416)
        self.assertEqual(self.call('HEAD', self.reader + '/media/video')[1]['Content-Length'], str(len(video)))
        _, page_headers, html = self.call('GET', self.reader)
        self.assertIn("media-src 'self'", page_headers['Content-Security-Policy'])
        self.assertIn(b'<video controls playsinline', html)
        self.assertEqual(self.call('GET', '/p/' + 'B' * 32 + '/media/video')[0], 404)
        self.page_put(enabled=True, expires=time.time() - 1)
        self.assertEqual(self.call('GET', self.reader + '/media/video')[0], 404)

    def test_voice_fallback_and_missing_media_report(self):
        self.page_put(enabled=True)
        voice = b'ID3synthetic'
        self.assertEqual(self.call('PUT', self.api + '/media/voice', voice, auth=True,
                                   **{'Content-Type': 'audio/mpeg'})[0], 200)
        self.assertIn(b'<audio controls', self.call('GET', self.reader)[2])
        request = {'ids': [self.page], 'media': {self.page: ['voice', 'video']}}
        report = json.loads(self.call('POST', '/api/missing', request, auth=True)[2])
        self.assertEqual(report, {'missing': [], 'missing_media': {self.page: ['video']}})
        self.assertEqual(self.call('DELETE', self.api, auth=True)[0], 200)
        self.assertEqual(self.call('GET', self.reader + '/media/voice')[0], 404)
        self.assertFalse(Path(server._media_path(self.page, 'voice')).exists())

    def test_logs_hide_page_link_keys(self):
        for path in (self.api, self.api + '/media/video', self.reader, self.reader + '/media/video'):
            self.assertNotIn(self.page, server.Handler.logkit_path_mask(path))

    def test_chapter_data_is_validated_and_rendered_as_text(self):
        self.page_put(enabled=True)
        video = b'\0\0\0\x18ftypisom0123456789'
        self.assertEqual(self.call('PUT', self.api + '/media/video', video, auth=True,
                                   **{'Content-Type': 'video/mp4'})[0], 200)
        params = {'Content-Type': 'application/json'}
        path = self.api + '/media/chapters'
        self.assertEqual(self.call('PUT', path, b'[{"seconds":false,"label":"A"}]', auth=True, **params)[0], 400)
        self.assertEqual(self.call('PUT', path, b'[{"seconds":10,"label":"A"},{"seconds":0,"label":"B"}]',
                                   auth=True, **params)[0], 400)
        chapter = json.dumps([{'seconds': 12, 'label': 'Option "A" <B>'}]).encode()
        self.assertEqual(self.call('PUT', path, chapter, auth=True, **params)[0], 200)
        rendered = self.call('GET', self.reader)[2]
        self.assertIn(b'data-askq-time="12"', rendered)
        self.assertIn(b'Option &quot;A&quot; &lt;B&gt;', rendered)
        self.assertNotIn(b'<B>', rendered)
