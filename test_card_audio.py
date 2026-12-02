"""Card audio (2 Dec 2026): any card page may carry one voice track; free-text and sign-in-less presses are queued."""
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

import server

TOKEN = "t" * 40
MP3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\xff\xfb" + b"\x00" * 400


def call(url, method, path, body=None, headers=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(url + path, method=method, data=data,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


class CardAudio(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = server.DIR, server.TOKEN
        server.DIR, server.TOKEN = self.tmp.name, TOKEN
        server._presses.clear(); server._press_hits.clear(); server._misses.clear()
        self.http = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.http.server_address[1]
        self.auth = {"Authorization": "Bearer " + TOKEN}
        self.page = "c" * 32

    def tearDown(self):
        self.http.shutdown(); self.http.server_close()
        server.DIR, server.TOKEN = self.old
        self.tmp.cleanup()

    def put(self, **extra):
        body = {"html": "<html><body>x<!--STATE--></body></html>", "expires": time.time() + 600, **extra}
        self.assertEqual(call(self.url, "PUT", "/api/pages/" + self.page, body, self.auth)[0], 200)

    def test_voice_only_on_card_audio_pages(self):
        self.put()
        voice = {"Content-Type": "audio/mpeg", **self.auth}
        self.assertEqual(call(self.url, "PUT", "/api/pages/%s/media/voice" % self.page, headers=voice, raw=MP3)[0], 404)
        self.put(card_audio=True)
        code, headers, _ = call(self.url, "GET", "/p/" + self.page)
        self.assertIn("media-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(call(self.url, "PUT", "/api/pages/%s/media/voice" % self.page, headers={"Content-Type": "audio/mpeg"}, raw=MP3)[0], 401)
        self.assertEqual(call(self.url, "PUT", "/api/pages/%s/media/voice" % self.page, headers=voice, raw=b"<html>" * 20)[0], 400)
        self.assertEqual(call(self.url, "PUT", "/api/pages/%s/media/voice" % self.page, headers=voice, raw=MP3)[0], 200)
        png = {"Content-Type": "image/png", **self.auth}
        self.assertEqual(call(self.url, "PUT", "/api/pages/%s/media/picture" % self.page, headers=png,
                              raw=b"\x89PNG\r\n\x1a\n" + b"0" * 50)[0], 404)          # only the voice slot
        code, headers, body = call(self.url, "GET", "/p/%s/media/voice" % self.page)
        self.assertEqual((code, body), (200, MP3))
        code, headers, body = call(self.url, "GET", "/p/%s/media/voice" % self.page, headers={"Range": "bytes=0-9"})
        self.assertEqual((code, len(body)), (206, 10))
        self.assertEqual(call(self.url, "GET", "/p/%s/media/picture" % self.page)[0], 404)
        # a footer re-upload without the flag keeps nothing it should not: the flag must be sent again (Sandy always does)
        self.put(card_audio=True)
        self.assertEqual(call(self.url, "GET", "/p/%s/media/voice" % self.page)[0], 200)
        # the server never injects the askq block into card pages
        self.assertNotIn(b"askq-media", call(self.url, "GET", "/p/" + self.page)[2])

    def test_text_and_signin_less_presses(self):
        self.put(decision_n=3, state={"decision": {"open": True}})
        press = lambda body: call(self.url, "POST", "/api/press/" + self.page, body)
        self.assertEqual(press({"choice": 1})[0], 200)                                   # no Mini App sign-in: still queued
        self.assertEqual(press({"choice": 1, "init_data": "short"})[0], 400)
        code, _, body = press({"text": "  Bitte erst nächste Woche  "})
        self.assertEqual(code, 200)
        self.assertEqual(press({"text": ""})[0], 400)
        self.assertEqual(press({"text": "x" * 1001})[0], 400)
        self.assertEqual(press({"text": "a", "choice": 1})[0], 400)
        got = json.loads(call(self.url, "GET", "/api/presses", headers=self.auth)[2])["presses"]
        self.assertEqual(sorted((p.get("choice"), p.get("text"), p["init_data"]) for p in got if p.get("text")),
                         [(None, "Bitte erst nächste Woche", "")])
        pid = json.loads(body)["id"]
        self.assertEqual(call(self.url, "POST", "/api/presses/%s/result" % pid, {"status": "confirm", "label": "Text"}, self.auth)[0], 200)
        self.assertNotIn("text", server._presses[pid])
        self.assertEqual(json.loads(call(self.url, "GET", "/api/press/%s/%s" % (self.page, pid))[2])["status"], "confirm")

    def test_text_ask_without_choices(self):
        self.put(state={"decision": {"open": True}})
        self.assertEqual(call(self.url, "POST", "/api/press/" + self.page, {"text": "ok"})[0], 409)   # no reply flag
        self.put(reply_text=True, state={"decision": {"open": True}})
        self.assertEqual(call(self.url, "POST", "/api/press/" + self.page, {"text": "ok"})[0], 200)
        self.assertEqual(call(self.url, "POST", "/api/press/" + self.page, {"choice": 0})[0], 409)    # no buttons here
        call(self.url, "PUT", "/api/pages/%s/state" % self.page, {"state": {"decision": {"open": False}, "closed": "zu"}}, self.auth)
        self.assertEqual(call(self.url, "POST", "/api/press/" + self.page, {"text": "ok"})[0], 409)
        self.put(state={"decision": {"open": True}})                                    # re-upload keeps the flag and the closed state
        self.assertEqual(call(self.url, "POST", "/api/press/" + self.page, {"text": "ok"})[0], 409)


if __name__ == "__main__":
    unittest.main()
