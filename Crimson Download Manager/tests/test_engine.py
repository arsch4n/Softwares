"""
End-to-end tests for the download engine. Run:  python3 -m unittest -v tests.test_engine   (from the project folder)
Spawns the real server.py against a deliberately hostile local origin (tests/origin.py).
"""
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import origin  # noqa: E402
import server as srvmod  # noqa: E402

EXT_ORIGIN = "chrome-extension://abcdefghijklmnopabcdefghijklmnop"


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Cdm:
    """A running server.py process + tiny API client."""

    def __init__(self, data_dir=None, env_extra=None):
        self.tmp = tempfile.mkdtemp(prefix="cdm_test_")
        self.data = data_dir or os.path.join(self.tmp, "data")
        self.dl = os.path.join(self.tmp, "downloads")
        os.makedirs(self.dl, exist_ok=True)
        self.web = os.path.join(self.tmp, "web")
        os.makedirs(self.web, exist_ok=True)
        with open(os.path.join(self.web, "index.html"), "w") as f:
            f.write('<meta name="cdm-token" content="__CDM_TOKEN__">')
        self.env_extra = env_extra or {}
        self.proc = None
        self.start()

    def start(self):
        env = dict(os.environ, CDM_DATA_DIR=self.data, CDM_BACKOFF_SCALE="0.02", **self.env_extra)
        self.proc = subprocess.Popen(
            [sys.executable, os.path.join(ROOT, "server.py"), "--web-dir", self.web, "--parent-pid", str(os.getpid())],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, text=True)
        line = self.proc.stdout.readline()
        m = re.match(r"CDM_READY (\d+)", line or "")
        assert m, "server did not start: %r" % line
        self.port = int(m.group(1))
        self.base = "http://127.0.0.1:%d" % self.port
        html = urllib.request.urlopen(self.base + "/").read().decode()
        self.token = re.search(r'content="([^"]+)"', html).group(1)

    def kill(self, sig=signal.SIGKILL):
        self.proc.send_signal(sig)
        self.proc.wait(10)

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def cleanup(self):
        self.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # API
    def req(self, method, path, body=None, token="ui", headers=None, raw=False):
        h = {"Content-Type": "application/json"}
        if token == "ui":
            h["X-CDM-Token"] = self.token
        elif token:
            h["X-CDM-Token"] = token
        h.update(headers or {})
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(self.base + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                b = resp.read()
                return resp.status, (b if raw else json.loads(b or b"{}")), resp.headers
        except urllib.error.HTTPError as e:
            b = e.read()
            try:
                return e.code, json.loads(b or b"{}"), e.headers
            except ValueError:
                return e.code, b, e.headers

    def state(self, detail=None):
        return self.req("GET", "/api/state" + ("?detail=%s" % detail if detail else ""))[1]

    def get(self, did, detail=False):
        for d in self.state(did if detail else None)["downloads"]:
            if d["id"] == did:
                return d
        return None

    def add(self, url, start="now", **kw):
        it = {"url": url}
        it.update(kw.pop("item", {}))
        body = {"items": [it], "saveDir": self.dl, "start": start}
        body.update(kw)
        s, r, _ = self.req("POST", "/api/downloads", body)
        assert s == 200 and r["ids"], r
        return r["ids"][0]

    def act(self, action, ids, **kw):
        return self.req("POST", "/api/action", dict(action=action, ids=ids if isinstance(ids, list) else [ids], **kw))[1]

    def wait(self, did, statuses=("Completed", "Error"), timeout=40):
        end = time.time() + timeout
        d = None
        while time.time() < end:
            d = self.get(did)
            if d and d["status"] in statuses:
                return d
            time.sleep(0.1)
        raise AssertionError("timeout waiting for %s, last=%s" % (statuses, d))

    def setting(self, **kw):
        self.req("POST", "/api/settings", kw)


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.org = origin.start()
        cls.o = "http://127.0.0.1:%d" % cls.org.server_address[1]
        cls.cdm = Cdm()

    @classmethod
    def tearDownClass(cls):
        cls.cdm.cleanup()
        cls.org.shutdown()

    def setUp(self):
        origin.reset()
        self.cdm.setting(connections=4, speedLimitKBps=0, captureMode="auto")

    def files(self):
        return sorted(f for f in os.listdir(self.cdm.dl))

    def clear(self):
        for f in os.listdir(self.cdm.dl):
            p = os.path.join(self.cdm.dl, f)
            os.remove(p) if os.path.isfile(p) else shutil.rmtree(p)


class TestEngine(Base):
    def test_01_segmented_download_is_correct(self):
        self.clear()
        did = self.cdm.add(self.o + "/range/big.bin?d=5")
        d = self.cdm.wait(did)
        self.assertEqual(d["status"], "Completed", d)
        self.assertEqual(sha(os.path.join(self.cdm.dl, "big.bin")), origin.SHA)
        self.assertEqual(self.files(), ["big.bin"], "no .cdmpart left behind")
        ranges = [h.get("Range") for p, h, _ in origin.LOG if p.startswith("/range/big.bin") and h.get("Range")]
        self.assertGreater(len(set(ranges)), 2, "should have used several ranged connections: %s" % ranges)

    def test_02_dynamic_splitting_uses_idle_connections(self):
        self.clear()
        self.cdm.setting(connections=8)
        did = self.cdm.add(self.o + "/range/split.bin?d=8")
        d = self.cdm.wait(did)
        self.assertEqual(d["status"], "Completed")
        self.assertEqual(sha(os.path.join(self.cdm.dl, "split.bin")), origin.SHA)

    def test_03_pause_is_fast_and_resume_is_exact(self):
        self.clear()
        self.cdm.setting(connections=2)
        did = self.cdm.add(self.o + "/range/pr.bin?d=40")
        time.sleep(0.8)
        t0 = time.time()
        self.cdm.act("pause", did)
        d = self.cdm.get(did)
        self.assertEqual(d["status"], "Paused")
        self.assertLess(time.time() - t0, 1.0)
        mid = d["downloaded"]
        self.assertGreater(mid, 0)
        self.assertLess(mid, origin.SIZE)
        time.sleep(0.6)
        self.assertEqual(self.cdm.get(did)["status"], "Paused", "must stay paused")
        self.cdm.act("resume", did)
        d = self.cdm.wait(did)
        self.assertEqual(d["status"], "Completed")
        self.assertEqual(sha(os.path.join(self.cdm.dl, "pr.bin")), origin.SHA)
        resumed = [h.get("Range") for p, h, _ in origin.LOG if p.startswith("/range/pr.bin") and h.get("If-Range")]
        self.assertTrue(resumed, "resume must send If-Range")

    def test_04_rapid_pause_resume_does_not_corrupt_or_double_count(self):
        self.clear()
        self.cdm.setting(connections=3)
        did = self.cdm.add(self.o + "/range/rapid.bin?d=25")
        for _ in range(5):
            time.sleep(0.35)
            self.cdm.act("pause", did)
            self.cdm.act("resume", did)
        d = self.cdm.wait(did)
        self.assertEqual(d["status"], "Completed", d)
        self.assertLessEqual(d["downloaded"], d["total"], "byte counter must never exceed total (V1.0 showed 9.7MB/6.3MB)")
        self.assertEqual(sha(os.path.join(self.cdm.dl, "rapid.bin")), origin.SHA)

    def test_05_server_that_lies_about_ranges(self):
        self.clear()
        did = self.cdm.add(self.o + "/lie/lie.bin?d=10")
        d = self.cdm.wait(did)
        self.assertEqual(d["status"], "Completed", d)
        self.assertEqual(sha(os.path.join(self.cdm.dl, "lie.bin")), origin.SHA)

    def test_06_no_range_server_pause_resume_restarts_correctly(self):
        self.clear()
        did = self.cdm.add(self.o + "/norange/nr.bin?d=30")
        time.sleep(0.7)
        self.cdm.act("pause", did)
        self.assertFalse(self.cdm.get(did)["resumable"])
        self.cdm.act("resume", did)
        d = self.cdm.wait(did)
        self.assertEqual(d["status"], "Completed", d)
        self.assertEqual(sha(os.path.join(self.cdm.dl, "nr.bin")), origin.SHA)

    def test_07_truncated_download_is_an_error_not_completed(self):
        self.clear()
        did = self.cdm.add(self.o + "/trunc/t.bin")
        d = self.cdm.wait(did, timeout=60)
        self.assertEqual(d["status"], "Error", "V1.0 marked this Completed")
        self.assertFalse(os.path.exists(os.path.join(self.cdm.dl, "t.bin")))

    def test_08_flaky_connection_is_retried(self):
        self.clear()
        did = self.cdm.add(self.o + "/flaky/f.bin")
        d = self.cdm.wait(did, timeout=60)
        self.assertEqual(d["status"], "Completed", d)
        self.assertEqual(sha(os.path.join(self.cdm.dl, "f.bin")), origin.SHA)

    def test_09_file_changed_on_server_during_pause(self):
        self.clear()
        self.cdm.setting(connections=2)
        did = self.cdm.add(self.o + "/changing/c.bin?d=40")
        time.sleep(0.8)
        self.cdm.act("pause", did)
        origin.STATE["version"] = 2
        self.cdm.act("resume", did)
        d = self.cdm.wait(did, timeout=60)
        self.assertEqual(d["status"], "Completed", d)
        self.assertEqual(sha(os.path.join(self.cdm.dl, "c.bin")), origin.SHA2, "must not splice old+new content")

    def test_10_same_name_never_clobbers_or_resumes_into_an_unrelated_file(self):
        self.clear()
        pre = os.path.join(self.cdm.dl, "setup.zip")
        with open(pre, "wb") as f:
            f.write(b"\0" * 2000000)
        did = self.cdm.add(self.o + "/range/setup.zip")
        d = self.cdm.wait(did)
        self.assertEqual(d["status"], "Completed")
        self.assertEqual(os.path.getsize(pre), 2000000, "existing file untouched")
        self.assertEqual(d["name"], "setup (1).zip")
        self.assertEqual(sha(os.path.join(self.cdm.dl, "setup (1).zip")), origin.SHA)

    def test_11_content_disposition_path_traversal_is_neutralised(self):
        self.clear()
        did = self.cdm.add(self.o + "/cd/x.bin")
        d = self.cdm.wait(did)
        self.assertEqual(d["status"], "Completed")
        self.assertEqual(self.files(), ["evil name.txt"])
        self.assertFalse(os.path.exists(os.path.join(self.cdm.tmp, "evil name.txt")))

    def test_12_user_supplied_filename_traversal_is_neutralised(self):
        self.clear()
        did = self.cdm.add(self.o + "/small/s.bin", item={"filename": "../../../tmp/pwned.txt"})
        d = self.cdm.wait(did)
        self.assertEqual(d["status"], "Completed")
        self.assertEqual(self.files(), ["pwned.txt"])

    def test_13_html_page_instead_of_file_is_reported(self):
        self.clear()
        did = self.cdm.add(self.o + "/html/archive.zip")
        d = self.cdm.wait(did)
        self.assertEqual(d["status"], "Error")
        self.assertIn("web page", d["error"])

    def test_14_http_errors_are_clear(self):
        self.clear()
        d = self.cdm.wait(self.cdm.add(self.o + "/status/404/x.bin"))
        self.assertEqual(d["status"], "Error")
        self.assertIn("404", d["error"])

    def test_15_unknown_length_stream(self):
        self.clear()
        did = self.cdm.add(self.o + "/nolen/n.bin")
        d = self.cdm.wait(did)
        self.assertEqual(d["status"], "Completed", d)
        self.assertEqual(os.path.getsize(os.path.join(self.cdm.dl, "n.bin")), 2 * 1024 * 1024)
        self.assertEqual(d["total"], 2 * 1024 * 1024)

    def test_16_empty_file(self):
        self.clear()
        d = self.cdm.wait(self.cdm.add(self.o + "/empty/e.txt"))
        self.assertEqual(d["status"], "Completed", d)
        self.assertEqual(os.path.getsize(os.path.join(self.cdm.dl, "e.txt")), 0)

    def test_17_connection_limit_503_does_not_fail_the_download(self):
        self.clear()
        self.cdm.setting(connections=8)
        did = self.cdm.add(self.o + "/limit/l.bin?d=5")
        d = self.cdm.wait(did, timeout=60)
        self.assertEqual(d["status"], "Completed", d)
        self.assertEqual(sha(os.path.join(self.cdm.dl, "l.bin")), origin.SHA)

    def test_18_cookies_not_leaked_to_a_different_host_on_redirect(self):
        self.clear()
        did = self.cdm.add(self.o + "/redirect/r.bin", item={"cookie": "session=SECRET"})
        d = self.cdm.wait(did)
        self.assertEqual(d["status"], "Completed", d)
        log = {p: (c, host) for p, c, host in json.loads(urllib.request.urlopen(self.o + "/_log").read())}
        self.assertEqual(log["/redirect/r.bin"][0], "session=SECRET")
        self.assertIsNone(log["/small/x.bin"][0], "cookie leaked to localhost (different host)")

    def test_19_speed_limit(self):
        self.clear()
        self.cdm.setting(speedLimitKBps=3000)
        t0 = time.time()
        d = self.cdm.wait(self.cdm.add(self.o + "/range/lim.bin"))
        self.assertEqual(d["status"], "Completed")
        self.assertGreater(time.time() - t0, 1.5, "6 MB at 3 MB/s should take >= ~2 s")

    def test_20_remove_and_delete_file(self):
        self.clear()
        did = self.cdm.add(self.o + "/small/keep.bin")
        self.cdm.wait(did)
        self.cdm.act("remove", did)
        self.assertEqual(self.files(), ["keep.bin"], "remove from list keeps the file (V1.0 deleted it)")
        did = self.cdm.add(self.o + "/range/gone.bin?d=40")
        time.sleep(0.5)
        self.cdm.act("remove", did, deleteFile=True)
        time.sleep(0.5)
        self.assertEqual(self.files(), ["keep.bin"], "partial file cleaned up")

    def test_21_default_tilde_folder_is_expanded(self):
        s, r, _ = self.cdm.req("POST", "/api/downloads", {"items": [{"url": self.o + "/small/tilde.bin"}], "saveDir": "~/cdm_tilde_test", "start": "now"})
        d = self.cdm.wait(r["ids"][0])
        self.assertEqual(d["status"], "Completed", d)
        p = os.path.expanduser("~/cdm_tilde_test/tilde.bin")
        self.assertTrue(os.path.exists(p), "V1.0 created a literal '~' folder")
        shutil.rmtree(os.path.expanduser("~/cdm_tilde_test"), ignore_errors=True)

    def test_22_server_stays_responsive_during_a_slow_request(self):
        self.clear()
        did = self.cdm.add(self.o + "/slowstart")
        t0 = time.time()
        for _ in range(3):
            self.cdm.state()
        self.assertLess(time.time() - t0, 1.5, "V1.0 blocked all API calls for the duration of the slow request")
        self.cdm.act("remove", did)


class TestNaming(Base):
    BC = "/bc/download/album/abc123/937235951?sig=1&ts=2"

    def capture(self, **item):
        s, r, _ = self.cdm.req("POST", "/api/capture", {"items": [item]})
        self.assertEqual(s, 200, r)
        return r

    def test_header_parsing(self):
        f = srvmod.filename_from_disposition
        self.assertEqual(f("attachment; filename*=UTF-8''Artist%20-%20Album.zip"), "Artist - Album.zip")
        self.assertEqual(f("attachment; filename=\"fallback.zip\"; filename*=UTF-8''Real%20Name.zip"), "Real Name.zip")
        self.assertEqual(f("attachment; filename*=UTF-8''AC%2FDC.zip"), "AC_DC.zip")
        self.assertEqual(f("attachment; filename=plain.zip"), "plain.zip")
        self.assertEqual(srvmod.sanitize_filename("..%2F..%2Fevil.txt"), "evil.txt")
        self.assertEqual(srvmod.sanitize_filename("a:b.zip"), "a_b.zip")

    def test_content_type_fills_a_missing_extension(self):
        r = srvmod.resolve_filename
        self.assertEqual(r("https://x/937235951", ctype="audio/flac"), "937235951.flac")
        self.assertEqual(r("https://x/937235951", ctype="audio/mpeg"), "937235951.mp3")
        self.assertEqual(r("https://x/937235951", ctype="application/zip"), "937235951.zip")
        self.assertEqual(r("https://x/937235951", ctype="application/octet-stream"), "937235951")
        self.assertEqual(r("https://x/a.bin", ctype="application/zip"), "a.bin")

    def test_extensionless_url_gets_name_from_content_disposition(self):
        self.clear()
        d = self.cdm.wait(self.cdm.add(self.o + self.BC, item={"filenameHint": "937235951"}))
        self.assertEqual(d["status"], "Completed", d)
        self.assertEqual(d["name"], "Artist - Album.zip")
        self.assertEqual(self.files(), ["Artist - Album.zip"])
        self.assertEqual(sha(os.path.join(self.cdm.dl, "Artist - Album.zip")), origin.SHA_SMALL)

    def test_browser_name_is_only_a_fallback(self):
        self.clear()
        self.cdm.setting(downloadDir=self.cdm.dl)
        ids = self.capture(url=self.o + self.BC, filenameHint="wrong.zip", filename="wrong.zip")["ids"]
        d = self.cdm.wait(ids[0])
        self.assertEqual(d["status"], "Completed", d)
        self.assertEqual(d["name"], "Artist - Album.zip")

    def test_ask_mode_preview_shows_the_real_name_and_it_is_what_gets_saved(self):
        self.clear()
        self.cdm.setting(captureMode="ask")
        try:
            self.capture(url=self.o + self.BC, filenameHint="937235951")
            pend = self.cdm.state()["pending"]
            self.assertEqual(pend[0]["name"], "Artist - Album.zip")
            self.assertEqual(pend[0]["size"], len(origin.SMALL))
            ids = self.cdm.req("POST", "/api/capture/resolve",
                               {"id": pend[0]["id"], "action": "start", "saveDir": self.cdm.dl})[1]["ids"]
            self.assertEqual(self.cdm.wait(ids[0])["name"], "Artist - Album.zip")
            self.assertEqual(self.files(), ["Artist - Album.zip"])
        finally:
            self.cdm.setting(captureMode="auto")

    def test_a_name_typed_by_the_user_is_kept(self):
        self.clear()
        self.cdm.setting(captureMode="ask")
        try:
            self.capture(url=self.o + self.BC)
            pid = self.cdm.state()["pending"][0]["id"]
            ids = self.cdm.req("POST", "/api/capture/resolve",
                               {"id": pid, "action": "start", "saveDir": self.cdm.dl,
                                "filename": "mine.zip", "userEditedFilename": True})[1]["ids"]
            self.assertEqual(self.cdm.wait(ids[0])["name"], "mine.zip")
        finally:
            self.cdm.setting(captureMode="auto")

    def test_unedited_fallback_in_modal_still_resolves_server_filename(self):
        self.clear()
        self.cdm.setting(captureMode="ask")
        try:
            self.capture(url=self.o + self.BC, filenameHint="937235951")
            pid = self.cdm.state()["pending"][0]["id"]
            ids = self.cdm.req("POST", "/api/capture/resolve",
                               {"id": pid, "action": "start", "saveDir": self.cdm.dl,
                                "filename": "937235951", "userEditedFilename": False})[1]["ids"]
            d = self.cdm.wait(ids[0])
            self.assertEqual(d["status"], "Completed", d)
            self.assertEqual(d["name"], "Artist - Album.zip")
            self.assertEqual(self.files(), ["Artist - Album.zip"])
        finally:
            self.cdm.setting(captureMode="auto")

    def test_extension_comes_from_content_type_when_nothing_else_has_one(self):
        self.clear()
        d = self.cdm.wait(self.cdm.add(self.o + "/flac/937235951"))
        self.assertEqual(d["status"], "Completed", d)
        self.assertEqual(self.files(), ["937235951.flac"])


class TestAuthAndHtmlGuard(Base):
    def test_cookie_domain_rules(self):
        self.assertTrue(srvmod.can_share_cookies("https://bandcamp.com/a", "https://popplers5.bandcamp.com/b"))
        self.assertTrue(srvmod.can_share_cookies("https://a.co.uk/1", "https://b.a.co.uk/2"))
        self.assertFalse(srvmod.can_share_cookies("https://bandcamp.com/a", "https://evil.example/b"))
        self.assertFalse(srvmod.can_share_cookies("https://a.co.uk/1", "https://b.co.uk/2"))
        self.assertFalse(srvmod.can_share_cookies("https://bandcamp.com/a", "http://popplers5.bandcamp.com/b"))
        self.assertFalse(srvmod.can_share_cookies("http://127.0.0.1:8000/a", "http://localhost:8000/b"))

    def test_auth_download_succeeds_with_forwarded_headers_and_fails_without_them(self):
        self.clear()
        url = self.o + "/auth/937235951"
        bad_id = self.cdm.add(url)
        bad = self.cdm.wait(bad_id)
        self.assertEqual(bad["status"], "Error", bad)
        self.assertIn("HTML", bad["error"])
        self.assertIn("web page", bad["error"])
        self.assertEqual(self.files(), [], "223 KB HTML login page must never be saved")

        origin.reset()
        good_id = self.cdm.add(url, item={"cookie": "sess=ok", "referer": "https://bandcamp.com/album/x",
                                           "userAgent": "Mozilla/5.0 CustomBrowser/1.0"})
        good = self.cdm.wait(good_id)
        self.assertEqual(good["status"], "Completed", good)
        self.assertEqual(good["name"], "937235951.zip")
        self.assertEqual(sha(os.path.join(self.cdm.dl, "937235951.zip")), origin.SHA_SMALL)
        reqs = [h for p, h, _ in origin.LOG if p.startswith("/auth/937235951")]
        self.assertTrue(reqs and all(h.get("Cookie") == "sess=ok" and h.get("Referer") == "https://bandcamp.com/album/x"
                                     and "CustomBrowser/1.0" in (h.get("User-Agent") or "") for h in reqs), reqs)

    def test_mid_download_expiry_redirect_to_html_never_overwrites_partial_file(self):
        self.clear()
        self.cdm.setting(connections=1)
        did = self.cdm.add(self.o + "/expire/album.zip?d=40")
        time.sleep(0.7)
        self.cdm.act("pause", did)
        mid = self.cdm.get(did)
        self.assertGreater(mid["downloaded"], 0)
        part = os.path.join(self.cdm.dl, "album.zip.cdmpart")
        self.assertTrue(os.path.exists(part))
        before = open(part, "rb").read(mid["downloaded"])

        origin.STATE["expired"] = True
        self.cdm.act("resume", did)
        d = self.cdm.wait(did)
        self.assertEqual(d["status"], "Error", d)
        self.assertIn("HTML", d["error"])
        self.assertFalse(os.path.exists(os.path.join(self.cdm.dl, "album.zip")))
        self.assertEqual(open(part, "rb").read(mid["downloaded"]), before, "partial binary data must remain intact")

    def test_single_use_url_rejecting_range_reuses_probe_stream(self):
        self.clear()
        did = self.cdm.add(self.o + "/noretry-range/track.zip")
        d = self.cdm.wait(did)
        self.assertEqual(d["status"], "Completed", d)
        self.assertEqual(sha(os.path.join(self.cdm.dl, "track.zip")), origin.SHA_SMALL)

    def test_affiliated_domain_cookie_sharing(self):
        self.assertTrue(srvmod.can_share_cookies("https://bandcamp.com/a", "https://p4.bcbits.com/b"))
        self.assertFalse(srvmod.can_share_cookies("https://bandcamp.com/a", "http://p4.bcbits.com/b"))
        self.assertFalse(srvmod.can_share_cookies("https://bandcamp.com/a", "https://evil.example/b"))

    def test_parallel_range_redirected_to_html_falls_back_to_single_get(self):
        self.clear()
        self.cdm.setting(connections=8, downloadDir=self.cdm.dl, captureMode="ask")
        try:
            url = self.o + "/bc-strict/download/album/abc/937235951?sig=1"
            s, r, _ = self.cdm.req("POST", "/api/capture", {"items": [{
                "url": url, "referer": "https://bandcamp.com/album/abductor",
                "cookie": "sess=ok", "userAgent": "Mozilla/5.0 Chrome/158.0",
            }]})
            self.assertEqual(s, 200, r)
            pend = self.cdm.state()["pending"]
            self.assertEqual(pend[0]["name"], "Embryoroom - ABDUCTOR.zip")
            self.assertEqual(pend[0]["size"], origin.SIZE)
            ids = self.cdm.req("POST", "/api/capture/resolve", {
                "id": pend[0]["id"], "action": "start", "saveDir": self.cdm.dl, "userEditedFilename": False,
            })[1]["ids"]
            d = self.cdm.wait(ids[0], timeout=60)
            self.assertEqual(d["status"], "Completed", d)
            self.assertEqual(d["name"], "Embryoroom - ABDUCTOR.zip")
            self.assertEqual(sha(os.path.join(self.cdm.dl, "Embryoroom - ABDUCTOR.zip")), origin.SHA)
            # Only 1 probe request (ask-mode inspect_url) should have run with Range: bytes=0-0 (no duplicate pre-start probe)
            probes = [h for p, h, _ in origin.LOG if p.startswith("/bc-strict/") and h.get("Range") == "bytes=0-0"]
            self.assertEqual(len(probes), 1, probes)
            plain_gets = [h for p, h, _ in origin.LOG if p.startswith("/bc-strict/") and not h.get("Range")]
            self.assertEqual(len(plain_gets), 1, plain_gets)
            self.assertEqual(plain_gets[0].get("Referer"), "https://bandcamp.com/album/abductor")
        finally:
            self.cdm.setting(captureMode="auto")

    def test_single_get_fallback_still_blocks_html_if_link_truly_expired(self):
        self.clear()
        self.cdm.setting(connections=4)
        did = self.cdm.add(self.o + "/bc-expired/937235951?sig=bad")
        d = self.cdm.wait(did)
        self.assertEqual(d["status"], "Error", d)
        self.assertIn("HTML", d["error"])
        self.assertEqual(self.files(), [], "HTML must never be saved when single-GET also returns HTML")


class TestQueues(Base):
    def test_queue_respects_max_concurrent_and_auto_advances(self):
        self.clear()
        s, q, _ = self.cdm.req("POST", "/api/queues", {"name": "Q", "maxConcurrent": 1})
        qid = q["id"]
        ids = [self.cdm.add(self.o + "/range/q%d.bin?d=3" % i, start="later", queueId=qid) for i in range(3)]
        self.assertTrue(all(self.cdm.get(i)["status"] == "Queued" for i in ids))
        self.cdm.req("POST", "/api/queues/active", {"id": qid, "active": True})
        peak = 0
        end = time.time() + 60
        while time.time() < end:
            sts = [self.cdm.get(i)["status"] for i in ids]
            peak = max(peak, sts.count("Downloading"))
            if all(s == "Completed" for s in sts):
                break
            time.sleep(0.05)
        self.assertEqual([self.cdm.get(i)["status"] for i in ids], ["Completed"] * 3)
        self.assertEqual(peak, 1, "never more than maxConcurrent at once")
        end = time.time() + 5
        while time.time() < end and {x["id"]: x for x in self.cdm.state()["queues"]}[qid]["active"]:
            time.sleep(0.2)
        qs = {x["id"]: x for x in self.cdm.state()["queues"]}
        self.assertFalse(qs[qid]["active"], "queue deactivates itself once its work is done")

    def test_stopping_a_queue_requeues_running_items_and_keeps_progress(self):
        self.clear()
        qid = self.cdm.req("POST", "/api/queues", {"name": "Q2", "maxConcurrent": 2})[1]["id"]
        did = self.cdm.add(self.o + "/range/qs.bin?d=150", start="later", queueId=qid)
        self.cdm.req("POST", "/api/queues/active", {"id": qid, "active": True})
        time.sleep(1.0)
        self.assertEqual(self.cdm.get(did)["status"], "Downloading")
        self.cdm.req("POST", "/api/queues/active", {"id": qid, "active": False})
        d = self.cdm.get(did)
        self.assertEqual(d["status"], "Queued")
        self.assertGreater(d["downloaded"], 0)
        self.cdm.req("POST", "/api/queues/active", {"id": qid, "active": True})
        d = self.cdm.wait(did, timeout=60)
        self.assertEqual(d["status"], "Completed")
        self.assertEqual(sha(os.path.join(self.cdm.dl, "qs.bin")), origin.SHA)

    def test_deleting_a_queue_never_deletes_downloads(self):
        qid = self.cdm.req("POST", "/api/queues", {"name": "Tmp"})[1]["id"]
        did = self.cdm.add(self.o + "/small/qd.bin", start="later", queueId=qid)
        self.assertTrue(self.cdm.req("POST", "/api/queues/delete", {"id": qid})[1]["ok"])
        d = self.cdm.get(did)
        self.assertIsNotNone(d)
        self.assertEqual(d["queueId"], "main")


class TestSchedule(unittest.TestCase):
    sch = {"enabled": True, "start": "02:00", "stop": "07:00", "days": [0, 1, 2, 3, 4, 5, 6]}

    def at(self, h, m, day=0):
        return datetime(2026, 12, 7 + day, h, m)      # 2026-12-07 is a Monday

    def test_window(self):
        ss = srvmod.schedule_state
        self.assertEqual(ss(self.sch, self.at(1, 59)), ("window", False))
        self.assertEqual(ss(self.sch, self.at(2, 0)), ("window", True))
        self.assertEqual(ss(self.sch, self.at(6, 59)), ("window", True))
        self.assertEqual(ss(self.sch, self.at(7, 0)), ("window", False))

    def test_overnight_window(self):
        s = dict(self.sch, start="23:00", stop="06:00")
        ss = srvmod.schedule_state
        self.assertTrue(ss(s, self.at(23, 30))[1])
        self.assertTrue(ss(s, self.at(2, 0))[1])
        self.assertFalse(ss(s, self.at(12, 0))[1])

    def test_days_of_week(self):
        s = dict(self.sch, days=[5, 6])           # weekend only
        self.assertFalse(srvmod.schedule_state(s, self.at(3, 0, day=0))[1])   # Monday
        self.assertTrue(srvmod.schedule_state(s, self.at(3, 0, day=5))[1])    # Saturday

    def test_disabled(self):
        self.assertEqual(srvmod.schedule_state(dict(self.sch, enabled=False), self.at(3, 0)), (None, False))

    def test_tick_edge_triggers_and_survives_missed_seconds(self):
        tmp = tempfile.mkdtemp()
        try:
            os.environ["CDM_DATA_DIR"] = tmp
            clock = {"now": self.at(1, 0)}
            m = srvmod.Manager(tmp, clock=lambda: clock["now"])
            q = m.queues[0]
            m.queue_upsert({"id": q["id"], "schedule": self.sch})
            m.tick()
            self.assertFalse(q["active"])
            clock["now"] = self.at(2, 0)                    # first tick we see is exactly at start...
            m.tick()
            self.assertTrue(q["active"])
            q["active"] = False                              # user stops it manually inside the window
            clock["now"] = self.at(3, 0)
            m.tick()
            self.assertFalse(q["active"], "manual stop must not be undone inside the same window")
            clock["now"] = self.at(7, 0)
            m.tick()
            clock["now"] = self.at(2, 0, day=1)             # next night
            m.tick()
            self.assertTrue(q["active"])
            m.stopping = True
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_tick_catches_start_even_if_a_minute_was_throttled_away(self):
        tmp = tempfile.mkdtemp()
        try:
            os.environ["CDM_DATA_DIR"] = tmp
            clock = {"now": self.at(1, 59)}
            m = srvmod.Manager(tmp, clock=lambda: clock["now"])
            q = m.queues[0]
            m.queue_upsert({"id": q["id"], "schedule": self.sch})
            m.tick()
            clock["now"] = self.at(2, 4)                    # timer was suspended (App Nap / sleep) past 02:00
            m.tick()
            self.assertTrue(q["active"], "V1.0 matched the exact second only and would have missed this")
            m.stopping = True
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestSecurity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.org = origin.start()
        cls.o = "http://127.0.0.1:%d" % cls.org.server_address[1]
        cls.cdm = Cdm()

    @classmethod
    def tearDownClass(cls):
        cls.cdm.cleanup()
        cls.org.shutdown()

    def setUp(self):
        origin.reset()

    @unittest.skipUnless(os.path.exists("/proc/net/tcp"), "needs Linux /proc")
    def test_binds_loopback_only(self):
        hexport = "%04X" % self.cdm.port
        rows = [l.split() for l in open("/proc/net/tcp").read().splitlines()[1:]]
        mine = [r for r in rows if r[1].endswith(":" + hexport) and r[3] == "0A"]      # LISTEN
        self.assertTrue(mine, "server not listening?")
        self.assertTrue(all(r[1].startswith("0100007F") for r in mine), "must listen on 127.0.0.1 only: %s" % mine)

    def test_requires_token(self):
        self.assertEqual(self.cdm.req("GET", "/api/state", token=None)[0], 401)
        self.assertEqual(self.cdm.req("GET", "/api/state", token="nope")[0], 401)
        self.assertEqual(self.cdm.req("POST", "/api/downloads", {"items": []}, token=None)[0], 401)

    def test_rejects_foreign_host_header_dns_rebinding(self):
        s, _, _ = self.cdm.req("GET", "/api/state", headers={"Host": "evil.example:%d" % self.cdm.port})
        self.assertEqual(s, 403)

    def test_rejects_web_page_origins(self):
        for path, body in (("/api/downloads", {"items": []}), ("/api/capture", {"url": self.o + "/small/a.bin"})):
            s, _, _ = self.cdm.req("POST", path, body, headers={"Origin": "https://evil.example", "Content-Type": "text/plain"})
            self.assertEqual(s, 403, path)
        s, _, _ = self.cdm.req("OPTIONS", "/api/capture", headers={"Origin": "https://evil.example"})
        self.assertEqual(s, 403)

    def test_text_plain_csrf_without_token_is_rejected(self):
        s, _, _ = self.cdm.req("POST", "/api/downloads", {"items": [{"url": self.o + "/small/a.bin"}], "saveDir": "/tmp", "start": "now"},
                               token=None, headers={"Content-Type": "text/plain"})
        self.assertEqual(s, 401)

    def test_only_extensions_may_request_pairing(self):
        self.assertEqual(self.cdm.req("POST", "/api/pair/request", {"name": "x"}, token=None,
                                      headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.cdm.req("POST", "/api/pair/request", {"name": "x"}, token=None)[0], 403,
                         "no Origin => not a browser extension")

    def test_pairing_and_capture_flow(self):
        c = self.cdm
        s, r, h = c.req("POST", "/api/pair/request", {"name": "Chrome"}, token=None, headers={"Origin": EXT_ORIGIN})
        self.assertEqual(s, 200)
        self.assertEqual(h.get("Access-Control-Allow-Origin"), EXT_ORIGIN)
        rid, code = r["id"], r["code"]
        self.assertRegex(code, r"^\d{4}$")
        st = c.req("GET", "/api/pair/status?id=" + rid, token=None, headers={"Origin": EXT_ORIGIN})[1]
        self.assertEqual(st["status"], "pending")
        self.assertNotIn("token", st)
        self.assertEqual(c.state()["pairRequests"][0]["code"], code)
        self.assertTrue(c.req("POST", "/api/pair/resolve", {"id": rid, "allow": True})[1]["ok"])
        st = c.req("GET", "/api/pair/status?id=" + rid, token=None, headers={"Origin": EXT_ORIGIN})[1]
        self.assertEqual(st["status"], "approved")
        tok = st["token"]
        self.assertIsNone(c.req("GET", "/api/pair/status?id=" + rid, token=None)[1].get("token"), "token is handed out once")
        # extension token: can capture + check status, cannot read state or add arbitrary downloads
        s, r, _ = c.req("POST", "/api/capture", {"url": self.o + "/small/cap.bin", "filename": "cap.bin",
                                                  "referer": "https://site.example/", "saveDir": "/etc", "size": 5},
                        token=tok, headers={"Origin": EXT_ORIGIN})
        self.assertEqual(s, 200, r)
        d = c.wait(r["ids"][0])
        self.assertEqual(d["status"], "Completed")
        self.assertTrue(os.path.exists(os.path.join(os.path.expanduser("~/Downloads"), "cap.bin")) or d["saveDir"] != "/etc")
        self.assertNotEqual(d["saveDir"], "/etc", "extension must not choose the folder")
        self.assertEqual(c.req("GET", "/api/state", token=tok)[0], 403)
        self.assertEqual(c.req("POST", "/api/downloads", {"items": []}, token=tok)[0], 403)
        self.assertEqual(c.req("POST", "/api/action", {"action": "remove", "ids": [d["id"]]}, token=tok)[0], 403)
        # revoke
        pid = [p for p in c.state()["paired"] if p["name"] == "Chrome"][0]["id"]
        c.req("POST", "/api/pair/revoke", {"id": pid})
        self.assertEqual(c.req("POST", "/api/capture", {"url": self.o + "/small/x.bin"}, token=tok,
                               headers={"Origin": EXT_ORIGIN})[0], 401)
        try:
            os.remove(d["path"])
        except OSError:
            pass

    def test_capture_ask_mode_queues_a_confirmation(self):
        c = self.cdm
        c.setting(captureMode="ask")
        rid = c.req("POST", "/api/pair/request", {"name": "T"}, token=None, headers={"Origin": EXT_ORIGIN})[1]["id"]
        c.req("POST", "/api/pair/resolve", {"id": rid, "allow": True})
        tok = c.req("GET", "/api/pair/status?id=" + rid, token=None)[1]["token"]
        r = c.req("POST", "/api/capture", {"url": self.o + "/small/ask.bin"}, token=tok, headers={"Origin": EXT_ORIGIN})[1]
        self.assertTrue(r["pending"])
        pend = c.state()["pending"]
        self.assertEqual(pend[0]["name"], "ask.bin")
        ids = c.req("POST", "/api/capture/resolve", {"id": pend[0]["id"], "action": "start", "saveDir": c.dl})[1]["ids"]
        self.assertEqual(c.wait(ids[0])["status"], "Completed")
        c.setting(captureMode="auto")

    def test_static_whitelist_does_not_serve_source(self):
        for p in ("/server.py", "/state.json", "/../server.py", "/%2e%2e/server.py"):
            s, body, _ = self.cdm.req("GET", p, token=None, raw=True)
            self.assertNotEqual(s, 200, p)
            self.assertNotIn(b"def main", body if isinstance(body, bytes) else json.dumps(body).encode())


class TestPersistence(unittest.TestCase):
    def test_kill_9_then_restart_resumes_without_corruption(self):
        org = origin.start()
        o = "http://127.0.0.1:%d" % org.server_address[1]
        origin.reset()
        c = Cdm()
        try:
            c.setting(connections=3)
            did = c.add(o + "/range/persist.bin?d=200")
            time.sleep(1.2)
            before = c.get(did)["downloaded"]
            self.assertGreater(before, 0)
            time.sleep(1.2)                       # let the saver flush
            c.kill(signal.SIGKILL)
            c.start()                             # same data dir
            d = c.get(did)
            self.assertIsNotNone(d, "download list survives a crash (V1.0 lost server state)")
            self.assertIn(d["status"], ("Paused", "Queued"))
            self.assertGreater(d["downloaded"], 0)
            c.act("resume", did)
            d = c.wait(did, timeout=60)
            self.assertEqual(d["status"], "Completed", d)
            self.assertEqual(sha(os.path.join(c.dl, "persist.bin")), origin.SHA)
        finally:
            c.cleanup()
            org.shutdown()

    def test_sigterm_pauses_and_saves(self):
        org = origin.start()
        o = "http://127.0.0.1:%d" % org.server_address[1]
        origin.reset()
        c = Cdm()
        try:
            did = c.add(o + "/range/term.bin?d=200")
            time.sleep(0.8)
            c.kill(signal.SIGTERM)
            c.start()
            d = c.get(did)
            self.assertIn(d["status"], ("Paused", "Queued"))
            c.act("resume", did)
            self.assertEqual(c.wait(did, timeout=60)["status"], "Completed")
            self.assertEqual(sha(os.path.join(c.dl, "term.bin")), origin.SHA)
        finally:
            c.cleanup()
            org.shutdown()

    def test_orphan_server_exits_when_parent_dies(self):
        tmp = tempfile.mkdtemp()
        web = os.path.join(tmp, "web")
        os.makedirs(web)
        open(os.path.join(web, "index.html"), "w").write("x")
        parent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        env = dict(os.environ, CDM_DATA_DIR=os.path.join(tmp, "d"))
        p = subprocess.Popen([sys.executable, os.path.join(ROOT, "server.py"), "--web-dir", web, "--parent-pid", str(parent.pid)],
                             stdout=subprocess.PIPE, env=env, text=True)
        try:
            self.assertTrue(p.stdout.readline().startswith("CDM_READY"))
            parent.kill()
            parent.wait()
            p.wait(timeout=10)
            self.assertIsNotNone(p.returncode)
        finally:
            if p.poll() is None:
                p.kill()
            shutil.rmtree(tmp, ignore_errors=True)


class TestTLS(unittest.TestCase):
    def test_ca_bundle_resolution_priority(self):
        bundled = os.path.join(ROOT, "cacert.pem")
        self.assertTrue(os.path.isfile(bundled))
        with tempfile.TemporaryDirectory() as td:
            f1 = os.path.join(td, "user.pem")
            f2 = os.path.join(td, "bundle.pem")
            shutil.copyfile(bundled, f1)
            shutil.copyfile(bundled, f2)
            old_ssl = os.environ.get("SSL_CERT_FILE")
            old_cdm = os.environ.get("CDM_CA_BUNDLE")
            try:
                os.environ["SSL_CERT_FILE"] = f1
                os.environ["CDM_CA_BUNDLE"] = f2
                self.assertEqual(srvmod.resolve_ca_bundle(), f1)
                os.environ.pop("SSL_CERT_FILE", None)
                self.assertEqual(srvmod.resolve_ca_bundle(), f2)
                os.environ.pop("CDM_CA_BUNDLE", None)
                self.assertEqual(srvmod.resolve_ca_bundle(), bundled)
            finally:
                if old_ssl is not None:
                    os.environ["SSL_CERT_FILE"] = old_ssl
                else:
                    os.environ.pop("SSL_CERT_FILE", None)
                if old_cdm is not None:
                    os.environ["CDM_CA_BUNDLE"] = old_cdm
                else:
                    os.environ.pop("CDM_CA_BUNDLE", None)

    def test_ssl_context_verifies_and_skips_malformed_certs(self):
        import ssl
        bundled = os.path.join(ROOT, "cacert.pem")
        ctx = srvmod.build_ssl_context(insecure=False, cafile=bundled, load_keychain=False)
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertGreater(ctx.cert_store_stats().get("x509_ca", 0), 50)

        with open(bundled, encoding="utf-8") as f:
            first_pem = srvmod._PEM_CERT_RE.search(f.read()).group(0)
        bad_pem = "-----BEGIN CERTIFICATE-----\nNOTVALIDBASE64!!!\n-----END CERTIFICATE-----\n"
        c2 = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.assertEqual(srvmod._load_pem_certs_safely(c2, bad_pem + "\n" + first_pem), 1)
        if sys.platform == "darwin":
            ctx_mac = srvmod.build_ssl_context(insecure=False)
            self.assertTrue(ctx_mac.check_hostname)
            self.assertEqual(ctx_mac.verify_mode, ssl.CERT_REQUIRED)


if __name__ == "__main__":
    unittest.main(verbosity=2)
