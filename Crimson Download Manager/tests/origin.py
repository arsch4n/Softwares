"""A deliberately badly-behaved HTTP origin used to test the download engine."""
import hashlib
import http.server
import json
import random
import re
import socketserver
import threading
import time
import urllib.parse

SIZE = 6 * 1024 * 1024
DATA = random.Random(42).randbytes(SIZE)
DATA2 = random.Random(43).randbytes(SIZE)          # "new version" of the file
SMALL = random.Random(44).randbytes(300 * 1024)
SHA = hashlib.sha256(DATA).hexdigest()
SHA2 = hashlib.sha256(DATA2).hexdigest()
SHA_SMALL = hashlib.sha256(SMALL).hexdigest()

LOG = []                       # (path, headers dict) of every request
COUNTERS = {}
STATE = {"version": 1, "expired": False}   # version 2 makes /changing serve DATA2; expired breaks /expire links
LOGIN_PAGE = (b"<!DOCTYPE html><html><head><title>Log in</title></head><body>"
              + b"x" * (223 * 1024) + b"</body></html>")
LIVE = {"n": 0, "max": 0}
LOCK = threading.Lock()


def reset():
    with LOCK:
        LOG.clear()
        COUNTERS.clear()
        STATE.update(version=1, expired=False)
        LIVE.update(n=0, max=0)


class H(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *a):
        pass

    def _body_for(self, path):
        if path.startswith(("/small", "/bc/", "/auth/", "/flac/", "/noretry-range/")):
            return SMALL
        if path.startswith("/changing") and STATE["version"] == 2:
            return DATA2
        return DATA

    def _etag(self, path):
        if path.startswith("/changing"):
            return '"v%d"' % STATE["version"]
        return '"abc123"'

    def do_HEAD(self):
        self.send_response(405)             # some CDNs refuse HEAD
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        path, q = u.path, urllib.parse.parse_qs(u.query)
        hdrs = {k: v for k, v in self.headers.items()}
        with LOCK:
            LOG.append((self.path, hdrs, self.headers.get("Host", "")))
            COUNTERS[path] = COUNTERS.get(path, 0) + 1
            n = COUNTERS[path]
        delay = float((q.get("d") or ["0"])[0]) / 1000.0           # per-64KB delay
        if path == "/_log":
            return self._json([(p, h.get("Cookie"), host) for p, h, host in LOG])
        if path.startswith("/status/"):
            code = int(path.split("/")[2])
            self.send_response(code)
            if code == 503:
                self.send_header("Retry-After", "0")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/slowstart":
            time.sleep(8)
            return self._plain(b"x")
        if path.startswith("/html/"):
            return self._plain(b"<html>login please</html>", "text/html")
        if path == "/page/login":
            return self._plain(LOGIN_PAGE, "text/html; charset=utf-8")
        if path.startswith("/auth/") and not (
                "sess=ok" in (self.headers.get("Cookie") or "") and self.headers.get("Referer")):
            return self._redirect("/page/login")          # missing browser context: bounce to a login page
        if path.startswith("/expire/") and STATE["expired"]:
            return self._redirect("/page/login")          # the signed link has run out
        if path.startswith("/empty"):
            if self.headers.get("Range"):
                self.send_response(416)
                self.send_header("Content-Range", "bytes */0")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            return self._plain(b"", "application/octet-stream")
        if path.startswith("/nolen"):
            body = self._body_for(path)[:2 * 1024 * 1024]
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.end_headers()                       # no Content-Length: read until close
            self.wfile.write(body)
            return
        if path.startswith("/redirect/"):
            self.send_response(302)
            self.send_header("Location", "http://localhost:%d/small/x.bin" % self.server.server_address[1])
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path.startswith("/noretry-range/"):
            if self.headers.get("Range"):
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if n > 2:
                self.send_response(410)             # single-use link: second non-ranged GET would fail
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        if path.startswith("/bc-strict/"):
            rng = self.headers.get("Range")
            if rng and rng != "bytes=0-0":
                return self._redirect("/page/login")          # parallel Range workers redirected to 223 KB HTML
        if path.startswith("/bc-expired/"):
            rng = self.headers.get("Range")
            if rng != "bytes=0-0":
                return self._redirect("/page/login")          # both multi-Range and single-GET return 223 KB HTML
        if path.startswith("/ctrl/"):
            pass

        body = self._body_for(path)
        total = len(body)
        honor = path.startswith(("/range", "/flaky", "/changing", "/small", "/limit", "/cd", "/ctrl", "/slowrange",
                                 "/bc/", "/bc-strict/", "/bc-expired/", "/auth/", "/flac/", "/expire/", "/noretry-range/"))
        if path.startswith("/limit"):
            with LOCK:
                if LIVE["n"] >= 2:
                    self.send_response(503)
                    self.send_header("Retry-After", "0")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                LIVE["n"] += 1
                LIVE["max"] = max(LIVE["max"], LIVE["n"])
        try:
            rng = self.headers.get("Range")
            status, start, end = 200, 0, total - 1
            extra = {}
            if path.startswith(("/lie",)):
                extra["Accept-Ranges"] = "bytes"                      # claims support, ignores Range
            if honor and rng:
                ir = self.headers.get("If-Range")
                if ir and ir != self._etag(path):
                    pass                                              # validator mismatch -> full 200
                else:
                    m = re.match(r"bytes=(\d+)-(\d*)", rng)
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else total - 1
                    end = min(end, total - 1)
                    status = 206
                    extra["Content-Range"] = "bytes %d-%d/%d" % (start, end, total)
            if honor:
                extra["Accept-Ranges"] = "bytes"
                extra["ETag"] = self._etag(path)
                extra["Last-Modified"] = "Wed, 01 Jan 2025 00:00:00 GMT"
            if path.startswith("/cd/"):
                extra["Content-Disposition"] = 'attachment; filename="../../evil name.txt"'
            if path.startswith("/bc/"):
                extra["Content-Disposition"] = "attachment; filename*=UTF-8''Artist%20-%20Album.zip"
            if path.startswith(("/bc-strict/", "/bc-expired/")):
                extra["Content-Disposition"] = 'attachment; filename="Embryoroom - ABDUCTOR.zip"'
            ctype = "application/octet-stream"
            if path.startswith(("/bc/", "/bc-strict/", "/bc-expired/", "/auth/", "/noretry-range/")):
                ctype = "application/zip"
            elif path.startswith("/flac/"):
                ctype = "audio/flac"
            piece = body[start:end + 1]
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(piece)))
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            if path.startswith("/trunc"):
                self.wfile.write(piece[:1000000])
                return                                               # closes early
            drop_at = None
            if path.startswith("/flaky") and n <= 3 and len(piece) > 2 * 65536:
                drop_at = len(piece) // 3
            i = 0
            while i < len(piece):
                if drop_at is not None and i >= drop_at:
                    return                                           # connection dies mid-body
                self.wfile.write(piece[i:i + 65536])
                i += 65536
                if delay:
                    time.sleep(delay)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            if path.startswith("/limit"):
                with LOCK:
                    LIVE["n"] -= 1

    def _plain(self, b, ctype="application/octet-stream"):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _redirect(self, location):
        self.send_response(302)
        self.send_header("Location", "http://127.0.0.1:%d%s" % (self.server.server_address[1], location))
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _json(self, obj):
        self._plain(json.dumps(obj).encode(), "application/json")


class T(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    request_queue_size = 64


def start(port=0):
    srv = T(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
