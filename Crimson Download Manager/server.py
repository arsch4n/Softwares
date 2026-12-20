#!/usr/bin/env python3
"""
Crimson Download Manager - download engine and local HTTP API.

Segmented, resumable downloads, server-side queues with a scheduler, and a token-protected
API on 127.0.0.1 used by the app window and the browser extension.
Runs on the Python 3.9 that ships with Apple's command line tools.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import http.client
import http.server
import json
import os
import re
import secrets
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime

try:
    import fcntl
except ImportError:
    fcntl = None

APP_ID = "crimson-download-manager"
VERSION = "1.2.3"
PORT_RANGE = range(38427, 38448)
PART_EXT = ".cdmpart"
EXT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "extension")
MIN_SPLIT = 1 << 20          # never split a segment with less than 2 MiB left
MAX_SEGMENTS = 64
MAX_RETRIES = 8
CHUNK = 128 * 1024
BACKOFF = float(os.environ.get("CDM_BACKOFF_SCALE", "1"))   # tests shrink retry delays
EXT_SCHEMES = ("chrome-extension://", "moz-extension://", "safari-web-extension://", "edge-extension://")
HTML_TYPES = ("text/html", "application/xhtml+xml")
HTML_ERR_MSG = "Server returned an HTML web page instead of the file - the link may have expired or require login cookies."
_TWO_PART_TLDS = {
    "co.uk", "org.uk", "ac.uk", "gov.uk", "com.au", "net.au", "org.au", "co.jp", "ne.jp", "or.jp",
    "com.br", "com.mx", "co.nz", "co.kr", "com.tw", "com.cn", "co.in", "com.sg", "co.za",
}

DEFAULT_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
              "(KHTML, like Gecko) Version/17.0 Safari/605.1.15")

DEFAULT_SETTINGS = {
    "downloadDir": "~/Downloads",
    "connections": 4,            # connections per download (1-16)
    "speedLimitKBps": 0,         # 0 = unlimited
    "notify": True,              # macOS notification on completion
    "captureMode": "auto",       # auto = start at once, ask = show "download info" dialog, off
    "allowInsecureTLS": False,
    "theme": "system",           # system | light | dark
}


def now_ts():
    return time.time()


def data_dir():
    d = os.environ.get("CDM_DATA_DIR")
    if not d:
        if sys.platform == "darwin":
            d = os.path.expanduser("~/Library/Application Support/Crimson Download Manager")
        else:
            d = os.path.join(os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share")), APP_ID)
    os.makedirs(d, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def expand_dir(p):
    p = (p or "").strip() or "~/Downloads"
    return os.path.abspath(os.path.expanduser(p))


_CTRL = re.compile(r"[\x00-\x1f\x7f]")


def sanitize_filename(name, fallback="download"):
    """Return a bare, safe file name (no directories, no control chars, bounded length)."""
    name = (name or "").replace("\\", "/").split("/")[-1]
    name = urllib.parse.unquote(name)
    if "/" in name or "\\" in name:
        parts = name.replace("\\", "/").split("/")
        # a decoded ../ walks up a directory: keep the last part; a plain "AC/DC" title keeps both
        name = parts[-1] if ".." in parts else "_".join(parts)
    name = _CTRL.sub("", name).replace(":", "_").strip().strip(".").strip()
    if not name:
        return fallback
    raw = name.encode("utf-8")
    if len(raw) > 180:
        root, ext = os.path.splitext(name)
        keep = max(1, 180 - len(ext.encode("utf-8")))
        name = root.encode("utf-8")[:keep].decode("utf-8", "ignore") + ext
    return name


def _unquote_header_name(raw, charset="utf-8"):
    low = raw.lower()
    if not ("..%2f" in low or "..%5c" in low or "../" in raw or "..\\" in raw):
        raw = re.sub(r"%2f|%5c", "_", raw, flags=re.I)      # a slash inside a title, not a path
    try:
        return urllib.parse.unquote(raw, encoding=charset, errors="replace")
    except LookupError:
        return urllib.parse.unquote(raw, errors="replace")


def filename_from_disposition(cd):
    if not cd:
        return None
    m = re.search(r"(?:^|[;\s])filename\*\s*=\s*(\"?)([^\";]+)\1", cd, re.I)
    if m:
        value = m.group(2).strip()
        if value.count("'") >= 2:
            charset, _, rest = value.split("'", 2)
            return _unquote_header_name(rest, charset.strip() or "utf-8")
        return _unquote_header_name(value)
    m = re.search(r'(?:^|[;\s])filename\s*=\s*"((?:[^"\\]|\\.)*)"', cd, re.I)
    if m:
        return re.sub(r"\\(.)", r"\1", m.group(1))
    m = re.search(r"(?:^|[;\s])filename\s*=\s*([^;]+)", cd, re.I)
    if m:
        return m.group(1).strip()
    return None


def filename_from_url(url):
    try:
        path = urllib.parse.urlparse(url).path
        last = urllib.parse.unquote(path.rstrip("/").split("/")[-1])
        if last:
            return last
    except Exception:
        pass
    return None


def split_ext(name):
    low = name.lower()
    for dbl in (".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst"):
        if low.endswith(dbl):
            return name[: -len(dbl)], name[-len(dbl):]
    return os.path.splitext(name)


CONTENT_TYPE_EXTS = {
    "application/zip": ".zip", "application/x-zip-compressed": ".zip",
    "audio/flac": ".flac", "audio/x-flac": ".flac",
    "audio/mpeg": ".mp3", "audio/mp3": ".mp3",
    "audio/mp4": ".m4a", "audio/x-m4a": ".m4a",
    "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/wave": ".wav",
    "audio/aiff": ".aiff", "audio/x-aiff": ".aiff", "audio/aac": ".aac",
    "audio/ogg": ".ogg", "audio/opus": ".opus",
    "application/x-7z-compressed": ".7z", "application/vnd.rar": ".rar", "application/x-rar-compressed": ".rar",
    "application/gzip": ".gz", "application/x-gzip": ".gz", "application/x-tar": ".tar",
    "application/x-bzip2": ".bz2", "application/x-xz": ".xz",
    "application/pdf": ".pdf", "application/epub+zip": ".epub",
    "application/x-apple-diskimage": ".dmg", "application/x-iso9660-image": ".iso",
    "video/mp4": ".mp4", "video/x-matroska": ".mkv", "video/quicktime": ".mov",
    "video/webm": ".webm", "video/x-msvideo": ".avi",
    "image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif", "image/webp": ".webp", "image/svg+xml": ".svg",
    "application/json": ".json", "text/plain": ".txt", "text/csv": ".csv",
}
TEMP_NAME_EXTS = (".crdownload", ".part", ".download", ".tmp", ".cdmpart")


def ext_from_content_type(ctype):
    return CONTENT_TYPE_EXTS.get((ctype or "").split(";")[0].strip().lower(), "")


def has_ext(name):
    return bool(re.search(r"\.[A-Za-z0-9]{1,8}$", name or ""))


def resolve_filename(url, cur_url=None, cd=None, ctype=None, hint=None):
    """Pick the best file name: Content-Disposition, then the URL, then the browser's hint, then Content-Type."""
    ext = ext_from_content_type(ctype)
    cd_name = filename_from_disposition(cd)
    if cd_name:
        name = sanitize_filename(cd_name)
        return sanitize_filename(name + ext) if ext and not has_ext(name) else name
    url_name = sanitize_filename(filename_from_url(url) or "", fallback="")
    cur_name = sanitize_filename(filename_from_url(cur_url) or "", fallback="") if cur_url and cur_url != url else ""
    hint_name = sanitize_filename(hint or "", fallback="")
    if hint_name.lower().endswith(TEMP_NAME_EXTS) or hint_name == "download":
        hint_name = ""
    for cand in (url_name, cur_name, hint_name):
        if cand and has_ext(cand):
            return cand
    base = hint_name or url_name or cur_name or "download"
    return sanitize_filename(base + ext) if ext and not has_ext(base) else base


def unique_name(directory, name, reserved=()):
    root, ext = split_ext(name)
    cand, i = name, 1
    while True:
        full = os.path.join(directory, cand)
        if not (os.path.exists(full) or os.path.exists(full + PART_EXT) or full in reserved):
            return cand
        cand = "%s (%d)%s" % (root, i, ext)
        i += 1


def human_http(code, reason):
    return "HTTP %s %s" % (code, reason or "")


_AFFILIATED_DOMAINS = (
    frozenset({"bandcamp.com", "bcbits.com"}),
)


def diag_log(event, **fields):
    parts = ["[cdm]", event]
    for k, v in fields.items():
        if v is not None and v != "":
            parts.append("%s=%s" % (k, str(v).replace("\n", " ")))
    try:
        sys.stderr.write(" ".join(parts) + "\n")
        sys.stderr.flush()
    except Exception:
        pass


def url_host(url):
    try:
        return (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:
        return ""


def registrable_domain(host):
    host = (host or "").strip(".").lower()
    if not host or "." not in host or ":" in host or re.fullmatch(r"\d+(?:\.\d+){3}", host):
        return None
    parts = host.split(".")
    if len(parts) >= 3 and ".".join(parts[-2:]) in _TWO_PART_TLDS:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def can_share_cookies(src_url, dst_url):
    su, du = urllib.parse.urlparse(src_url), urllib.parse.urlparse(dst_url)
    if su.scheme.lower() == "https" and du.scheme.lower() != "https":
        return False
    sh, dh = (su.hostname or "").lower(), (du.hostname or "").lower()
    if not sh or not dh:
        return False
    if sh in ("127.0.0.1", "localhost", "::1") or dh in ("127.0.0.1", "localhost", "::1"):
        return su.netloc.lower() == du.netloc.lower()
    if sh == dh:
        return True
    rs, rd = registrable_domain(sh), registrable_domain(dh)
    if not rs or not rd:
        return False
    if rs == rd:
        return True
    if su.scheme.lower() == "https" and du.scheme.lower() == "https":
        return any(rs in grp and rd in grp for grp in _AFFILIATED_DOMAINS)
    return False


def build_request_headers(hdr, target_url, base_url=None):
    hdr = hdr or {}
    h = {
        "User-Agent": hdr.get("ua") or DEFAULT_UA,
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "identity",
    }
    if hdr.get("referer"):
        h["Referer"] = hdr["referer"]
    ck = cookie_for_url(target_url, base_url or target_url, hdr)
    if ck:
        h["Cookie"] = ck
    return h


def cookie_for_url(target_url, base_url, hdr):
    if not hdr:
        return None
    tu = urllib.parse.urlparse(target_url)
    th = (tu.hostname or "").lower()
    by_host = hdr.get("cookies")
    if isinstance(by_host, dict) and th:
        if by_host.get(th) and can_share_cookies(target_url, target_url):
            return by_host[th]
        if tu.scheme.lower() == "https" or urllib.parse.urlparse(base_url).scheme.lower() == "http":
            for h, c in by_host.items():
                if c and can_share_cookies("%s://%s" % (tu.scheme or "https", h), target_url):
                    return c
    ck = hdr.get("cookie")
    if ck:
        if can_share_cookies(base_url, target_url):
            return ck
        orig = hdr.get("orig_url")
        if orig and can_share_cookies(orig, target_url):
            return ck
    return None


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Follow redirects while keeping cookies strictly within the same site."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            hdr = getattr(req, "_cdm_hdr", None)
            base_url = getattr(req, "_cdm_base_url", req.full_url)
            new._cdm_hdr = hdr
            new._cdm_base_url = base_url
            if urllib.parse.urlparse(newurl).netloc.lower() != urllib.parse.urlparse(req.full_url).netloc.lower():
                diag_log("redirect", from_host=url_host(req.full_url), to_host=url_host(newurl), status=code)
                for h in ("Cookie", "Authorization"):
                    new.headers.pop(h, None)
                    new.headers.pop(h.lower(), None)
                    new.unredirected_hdrs.pop(h, None)
                ck = cookie_for_url(newurl, base_url, hdr)
                if ck:
                    new.add_unredirected_header("Cookie", ck)
        return new


_PEM_CERT_RE = re.compile(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", re.S)
_SYSTEM_CA_PATHS = (
    "/etc/ssl/cert.pem",
    "/opt/homebrew/etc/ca-certificates/cert.pem",
    "/usr/local/etc/ca-certificates/cert.pem",
)


def resolve_ca_bundle():
    candidates = [
        os.environ.get("SSL_CERT_FILE"),
        os.environ.get("CDM_CA_BUNDLE"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "cacert.pem"),
    ]
    try:
        import certifi
        candidates.append(certifi.where())
    except Exception:
        pass
    candidates.extend(_SYSTEM_CA_PATHS)
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def _load_pem_certs_safely(ctx, pem_text):
    loaded = 0
    for block in _PEM_CERT_RE.findall(pem_text or ""):
        try:
            ctx.load_verify_locations(cadata=block + "\n")
            loaded += 1
        except ssl.SSLError:
            pass
    return loaded


def _load_macos_system_keychain(ctx):
    if sys.platform != "darwin":
        return 0
    try:
        res = subprocess.run(
            ["security", "find-certificate", "-a", "-p", "/Library/Keychains/System.keychain"],
            capture_output=True, text=True, timeout=3,
        )
        if res.returncode == 0 and res.stdout:
            return _load_pem_certs_safely(ctx, res.stdout)
    except Exception:
        pass
    return 0


def build_ssl_context(insecure=False, cafile=None, load_keychain=True):
    if insecure:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    ca = cafile or resolve_ca_bundle()
    ctx = ssl.create_default_context(cafile=ca) if ca else ssl.create_default_context()
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    if load_keychain and not cafile:
        _load_macos_system_keychain(ctx)
    return ctx


def build_opener(insecure=False):
    ctx = build_ssl_context(insecure=insecure)
    return urllib.request.build_opener(urllib.request.ProxyHandler(), _SafeRedirect(), urllib.request.HTTPSHandler(context=ctx))


def inspect_url(opener, url, headers, hint=None):
    """Read file metadata from response headers; try GET Range=0-0 if HEAD is rejected or omits Content-Disposition."""
    best = None
    hdr_ctx = headers.pop("_ctx", None) if isinstance(headers, dict) else None
    for method, extra in (("HEAD", {}), ("GET", {"Range": "bytes=0-0"}), ("GET", {})):
        if method == "GET" and not extra and best is not None:
            break
        req = urllib.request.Request(url, headers=dict(headers, **extra), method=method)
        req._cdm_hdr = hdr_ctx
        req._cdm_base_url = url
        try:
            resp = opener.open(req, timeout=5)
        except Exception:
            continue
        try:
            h = resp.headers
            ctype = (h.get("Content-Type") or "").split(";")[0].strip().lower()
            diag_log("inspect", method=method, host=url_host(url), final_host=url_host(resp.geturl()),
                     status=resp.status, ctype=ctype or "-")
            if ctype in HTML_TYPES:
                continue
            cd = h.get("Content-Disposition")
            final_url = resp.geturl() or url
            name = resolve_filename(url, final_url, cd, h.get("Content-Type"), hint)
            size = 0
            resumable = False
            m = re.match(r"\s*bytes\s+\d+-\d+/(\d+)", h.get("Content-Range") or "")
            if m and resp.status == 206:
                size = int(m.group(1))
                resumable = True
            elif (h.get("Content-Length") or "").isdigit() and (method == "HEAD" or resp.status == 200):
                size = int(h["Content-Length"])
                resumable = (method == "HEAD" and (h.get("Accept-Ranges") or "").lower() == "bytes")
            best = {
                "name": name, "size": size, "resumable": resumable, "method": method,
                "etag": h.get("ETag"), "last_modified": h.get("Last-Modified"), "cur_url": final_url,
            }
            if cd or has_ext(name):
                return best
        finally:
            try:
                resp.close()
            except Exception:
                pass
    return best


class RateLimiter:
    def __init__(self):
        self.rate = 0
        self.lock = threading.Lock()
        self.next = 0.0

    def set(self, bytes_per_sec):
        self.rate = max(0, int(bytes_per_sec))

    def consume(self, n, stop):
        r = self.rate
        if r <= 0:
            return
        with self.lock:
            now = time.monotonic()
            start = max(now, self.next)
            self.next = start + n / float(r)
            delay = start - now
        if delay > 0:
            stop.wait(delay)


def notify(title, message):
    if sys.platform != "darwin":
        return
    esc = lambda s: str(s).replace("\\", "\\\\").replace('"', '\\"')
    try:
        subprocess.Popen(
            ["osascript", "-e", 'display notification "%s" with title "%s"' % (esc(message), esc(title))],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


class Stopped(Exception):
    pass


class Fatal(Exception):
    pass


class Retryable(Exception):
    def __init__(self, msg, throttle=False, retry_after=0):
        super().__init__(msg)
        self.throttle = throttle
        self.retry_after = retry_after


class RangeUnsupported(Exception):
    pass


class ResourceChanged(Exception):
    pass


class RangeFallback(Exception):
    pass


class Seg:
    __slots__ = ("start", "end", "pos", "owned")

    def __init__(self, start, end, pos=None):
        self.start = start
        self.end = end            # inclusive; None = unknown length
        self.pos = start if pos is None else pos
        self.owned = False

    @property
    def done(self):
        return self.end is not None and self.pos > self.end

    def as_list(self):
        return [self.start, self.end, self.pos]


class _PrefetchedResp:
    """Reuses an open GET probe response so single-use signed URLs are not hit twice."""

    def __init__(self, resp, head):
        self._resp = resp
        self._buf = head
        self.status = resp.status
        self.headers = resp.headers
        self._url = resp.geturl()
        self._cdm_sock = getattr(resp, "_cdm_sock", None)

    def geturl(self):
        return self._url

    def read(self, n=-1):
        if self._buf:
            if n is None or n < 0 or n >= len(self._buf):
                out, self._buf = self._buf, b""
                if n is None or n < 0:
                    return out + self._resp.read()
                rem = n - len(out)
                return out + (self._resp.read(rem) if rem > 0 else b"")
            out, self._buf = self._buf[:n], self._buf[n:]
            return out
        return self._resp.read(n)

    def close(self):
        self._resp.close()


class Run:
    """One start->stop attempt of a Download. A fresh Run per start() avoids shared-flag races."""

    def __init__(self):
        self.stop = threading.Event()
        self.user = False          # stopped by the user (pause / remove / queue stop)
        self.exc = None
        self.lock = threading.Lock()
        self.socks = set()
        self.live = 0
        self.prefetched = None

    def fail(self, exc):
        with self.lock:
            if self.exc is None:
                self.exc = exc
        self.stop.set()
        self.abort()

    def abort(self):
        for s in list(self.socks):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass


class Download:
    def __init__(self, mgr, rec):
        self.mgr = mgr
        self.lock = threading.RLock()
        self.slock = threading.Lock()
        self.id = rec["id"]
        self.url = rec["url"]
        self.cur_url = rec.get("cur_url") or rec["url"]
        self.filename = rec.get("filename") or ""
        self.user_filename = bool(rec.get("user_filename"))
        self.filename_hint = rec.get("filename_hint") or ""
        self.resolved_name = ""
        self.save_dir = rec["save_dir"]
        self.path = rec.get("path") or ""
        self.total = rec.get("total")
        self.segs = [Seg(s, e, p) for s, e, p in rec.get("segs", [])]
        self.etag = rec.get("etag")
        self.last_modified = rec.get("last_modified")
        self.resumable = bool(rec.get("resumable", True))
        self.use_validators = rec.get("use_validators", True)
        self.changed_once = bool(rec.get("changed_once"))
        self.status = rec.get("status", "Queued")
        self.error = rec.get("error", "")
        self.note = ""
        self.queue_id = rec.get("queue_id", "main")
        self.created = rec.get("created", now_ts())
        self.completed_at = rec.get("completed_at")
        self.hdr = rec.get("hdr") or {}
        self.forced = bool(rec.get("forced"))
        self.connections = int(rec.get("connections") or 0)
        if rec.get("probed"):
            self.probed = True
            if not self.user_filename and self.filename:
                self.resolved_name = self.filename
        self.run = None
        self.coord = None
        self.speed = 0
        self.fd = None

    def record(self):
        return {
            "id": self.id, "url": self.url, "cur_url": self.cur_url, "filename": self.filename,
            "user_filename": self.user_filename, "filename_hint": self.filename_hint, "save_dir": self.save_dir, "path": self.path,
            "total": self.total, "segs": [s.as_list() for s in self.segs], "etag": self.etag,
            "last_modified": self.last_modified, "resumable": self.resumable,
            "use_validators": self.use_validators, "changed_once": self.changed_once,
            "status": self.status, "error": self.error, "queue_id": self.queue_id,
            "created": self.created, "completed_at": self.completed_at, "hdr": self.hdr,
            "forced": self.forced, "connections": self.connections,
        }

    def downloaded(self):
        if self.status == "Completed":
            return self.total or 0
        n = 0
        for s in list(self.segs):
            top = s.pos if s.end is None else min(s.pos, s.end + 1)
            n += max(0, top - s.start)
        return min(n, self.total) if self.total else n

    def view(self, detail=False):
        dl = self.downloaded()
        total = self.total or 0
        eta = 0
        if self.status == "Downloading" and self.speed > 0 and total > dl:
            eta = int((total - dl) / self.speed)
        d = {
            "id": self.id, "name": self.filename or filename_from_url(self.url) or "download", "url": self.url,
            "saveDir": self.save_dir, "path": self.path, "total": total, "downloaded": dl,
            "percent": min(100, int(dl * 100 / total)) if total else (100 if self.status == "Completed" else 0),
            "speed": self.speed if self.status == "Downloading" else 0, "eta": eta, "status": self.status,
            "error": self.error, "note": self.note if self.status == "Downloading" else "",
            "queueId": self.queue_id, "resumable": self.resumable, "created": self.created,
            "completedAt": self.completed_at,
        }
        if detail:
            d["segments"] = [s.as_list() for s in list(self.segs)]
            d["connections"] = self.run.live if (self.run and self.status == "Downloading") else 0
        return d

    @property
    def part_path(self):
        return self.path + PART_EXT

    def start(self, forced=False):
        with self.lock:
            if self.status == "Completed":
                return False
            if self.status == "Downloading" and self.run and not self.run.stop.is_set():
                if forced:
                    self.forced = True
                return True
            prev = self.coord
            run = Run()
            self.run = run
            self.status = "Downloading"
            self.error = ""
            self.note = "Connecting..."
            if forced:
                self.forced = True
            t = threading.Thread(target=self._coordinate, args=(run, prev), daemon=True)
            self.coord = t
            t.start()
        self.mgr.mark_dirty()
        return True

    def stop(self, new_status="Paused"):
        with self.lock:
            run = self.run
            if run is not None and not run.stop.is_set():
                run.user = True
                run.stop.set()
                run.abort()
            if self.status == "Downloading":
                self.status = new_status
                self.speed = 0
                self.note = ""
                if new_status == "Paused":
                    self.forced = False
        self.mgr.mark_dirty()

    def wait_stopped(self, timeout=15):
        t = self.coord
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout)

    def _coordinate(self, run, prev):
        try:
            if prev is not None and prev.is_alive():
                prev.join(60)
            for attempt in range(4):
                if run.stop.is_set():
                    return
                try:
                    self._prepare(run)
                    if run.stop.is_set():
                        return
                    self._transfer(run)
                    if run.exc is not None:
                        raise run.exc
                    if run.stop.is_set():
                        return
                    self._finalize(run)
                    return
                except RangeUnsupported:
                    if run.user:
                        return
                    diag_log("fallback", id=self.id, mode="single-get", reason="range-ignored")
                    self.note = "Server ignores byte ranges - restarting as a single stream"
                    self._reset_progress(single=True)
                    run.exc = None
                    run.stop.clear()
                except RangeFallback as e:
                    if run.user:
                        return
                    diag_log("fallback", id=self.id, mode="single-get", reason=e)
                    self.note = "Range requests rejected - switching to single connection"
                    self.cur_url = self.url
                    self._reset_progress(single=True)
                    run.exc = None
                    run.stop.clear()
                except ResourceChanged:
                    if run.user:
                        return
                    self.note = "File changed on the server - restarting"
                    if self.changed_once:
                        self.use_validators = False
                    self.changed_once = True
                    self._reset_progress(single=False, reprobe=True)
                    run.exc = None
                    run.stop.clear()
            raise Fatal("The server keeps changing or refusing range requests; try again later")
        except Stopped:
            return
        except Fatal as e:
            self._fail(run, str(e))
        except Exception as e:
            self._fail(run, "%s: %s" % (type(e).__name__, e))
        finally:
            if run.prefetched is not None:
                self._drop(run, run.prefetched)
                run.prefetched = None
            self._close_fd()
            self.mgr.mark_dirty()

    def _fail(self, run, msg):
        with self.lock:
            if run is self.run and not run.user:
                self.status = "Error"
                self.error = msg
                self.speed = 0
                self.note = ""
                diag_log("fail", id=self.id, downloaded=self.downloaded(), error=msg)
                if self.downloaded() == 0 and self.path and os.path.exists(self.part_path):
                    try:
                        os.remove(self.part_path)
                    except OSError:
                        pass
        self.mgr.notify_error(self)

    def _close_fd(self):
        fd, self.fd = self.fd, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def _reset_progress(self, single=False, reprobe=False):
        self._close_fd()
        self.segs = []
        if single:
            self.resumable = False
            self.use_validators = False
        if reprobe:
            self.path_locked = False
        try:
            if self.path and os.path.exists(self.part_path):
                os.remove(self.part_path)
        except OSError:
            pass
        if reprobe:
            self.etag = None
            self.last_modified = None
            self.total = None
            self.probed = False

    def _url_expects_html(self):
        ext = os.path.splitext(urllib.parse.urlparse(self.url).path)[1].lstrip(".").lower()
        return ext in ("html", "htm", "xhtml", "shtml")

    def _is_unexpected_html(self, ctype, first_bytes=b"", cd=None):
        if self._url_expects_html() and "attachment" not in (cd or "").lower():
            return False
        ctype_main = (ctype or "").split(";")[0].strip().lower()
        if ctype_main in HTML_TYPES:
            return True
        if first_bytes:
            head = first_bytes[:512].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
            if head.startswith((b"<!doctype html", b"<html", b"<head")) or (head.startswith(b"<!--") and b"<html" in head):
                return True
        return False

    def _req_headers(self, target_url=None):
        return build_request_headers(self.hdr, target_url or self.cur_url, self.url)

    def _validator(self):
        if not self.use_validators:
            return None
        if self.etag and not self.etag.startswith("W/"):
            return self.etag
        return self.last_modified

    def _open(self, headers, run=None):
        req = urllib.request.Request(self.cur_url, headers=headers)
        req._cdm_hdr = self.hdr
        req._cdm_base_url = self.url
        try:
            resp = self.mgr.opener.open(req, timeout=20)
        except urllib.error.HTTPError as e:
            code = e.code
            ra = e.headers.get("Retry-After") if e.headers else None
            reason = e.reason
            try:
                e.close()
            except Exception:
                pass
            if code in (429, 503):
                try:
                    wait = min(60, int(ra)) if ra else 0
                except ValueError:
                    wait = 0
                raise Retryable(human_http(code, reason), throttle=True, retry_after=wait)
            if code == 416:
                raise ResourceChanged()
            if code in (401, 403, 404, 410) and self.cur_url != self.url:
                self.cur_url = self.url
                raise Retryable("link expired, retrying the original address")
            if 500 <= code < 600:
                raise Retryable(human_http(code, reason))
            err = Fatal(human_http(code, reason))
            err.http_code = code
            raise err
        except urllib.error.URLError as e:
            r = getattr(e, "reason", None)
            if isinstance(r, ssl.SSLCertVerificationError):
                raise Fatal("TLS certificate problem (%s). You can allow insecure TLS in Settings." % r)
            raise Retryable(str(r or e))
        except (socket.timeout, ConnectionError, ssl.SSLError, http.client.HTTPException, OSError) as e:
            raise Retryable(str(e) or type(e).__name__)
        if run is not None:
            sock = getattr(getattr(resp, "fp", None), "raw", None)
            sock = getattr(sock, "_sock", None)
            if sock is not None:
                run.socks.add(sock)
                resp._cdm_sock = sock
        return resp

    def _drop(self, run, resp):
        sock = getattr(resp, "_cdm_sock", None)
        if sock is not None:
            run.socks.discard(sock)
        try:
            resp.close()
        except Exception:
            pass

    probed = False
    path_locked = False

    def _probe(self, run):
        last = None
        plain_get = False
        attempt = 0
        while attempt < 4:
            if run.stop.is_set():
                raise Stopped()
            h = self._req_headers()
            if not plain_get:
                h["Range"] = "bytes=0-0"
            try:
                resp = self._open(h, run)
            except ResourceChanged:           # 416 on an empty file
                resp = None
                total, resumable, hdr, ctype = 0, False, {}, ""
                self.cur_url = self.url
                break
            except Fatal as e:
                if not plain_get and getattr(e, "http_code", None) in (400, 403, 405, 501):
                    plain_get = True
                    continue
                raise
            except Retryable as e:
                last = e
                attempt += 1
                self.note = "Connecting (%d/4): %s" % (attempt, e)
                run.stop.wait(min(2 ** (attempt - 1), 8) * BACKOFF)
                continue
            keep = False
            try:
                status = resp.status
                hdr = resp.headers
                final_url = resp.geturl() or self.cur_url
                ctype = (hdr.get("Content-Type") or "").lower()
                cd = hdr.get("Content-Disposition") or ""
                diag_log("probe", id=self.id, method="GET" if plain_get else "GET-range", host=url_host(self.url),
                         final_host=url_host(final_url), status=status, ctype=(ctype.split(";")[0] or "-"))
                head = resp.read(512) if status == 200 else b""
                if self._is_unexpected_html(ctype, first_bytes=head, cd=cd):
                    self.cur_url = self.url
                    raise Fatal(HTML_ERR_MSG)
                self.cur_url = final_url
                cr = hdr.get("Content-Range") or ""
                m = re.match(r"\s*bytes\s+(\d+)-(\d+)/(\d+|\*)", cr)
                if status == 206 and m:
                    total = int(m.group(3)) if m.group(3).isdigit() else None
                    resumable = total is not None
                else:
                    cl = hdr.get("Content-Length") or ""
                    total = int(cl) if cl.isdigit() else None
                    resumable = False
                if status == 200 and (total is None or total > 0):
                    run.prefetched = _PrefetchedResp(resp, head)
                    keep = True
            finally:
                if not keep:
                    self._drop(run, resp)
            break
        else:
            raise Fatal("Could not connect: %s" % last)

        self.total = total
        self.resumable = resumable
        self.etag = hdr.get("ETag") if hdr else None
        self.last_modified = hdr.get("Last-Modified") if hdr else None
        if not self.user_filename or not self.filename:
            self.filename = resolve_filename(self.url, self.cur_url, hdr.get("Content-Disposition") if hdr else None,
                                             ctype, self.filename_hint)
            self.resolved_name = self.filename
        self.probed = True

    def _prepare(self, run):
        if not self.probed and not self.segs:
            self._probe(run)
        elif not self.probed:
            self.probed = True      # restored from disk with progress: trust stored info
        try:
            os.makedirs(self.save_dir, exist_ok=True)
        except OSError as e:
            raise Fatal("Cannot create folder %s (%s)" % (self.save_dir, e.strerror))
        if not self.path_locked or not self.path:
            if not self.path:
                with self.mgr.lock:
                    reserved = self.mgr.reserved_paths(exclude=self.id)
                    self.filename = unique_name(self.save_dir, self.filename or "download", reserved)
                    self.path = os.path.join(self.save_dir, self.filename)
            self.path_locked = True
        if self.total == 0:
            self.segs = []
            return
        if not self.segs:
            self._build_segs()
        # the .part file must exist and be consistent with recorded progress
        if any(s.pos > s.start for s in self.segs) and not os.path.exists(self.part_path):
            self._build_segs()
            self.note = "Partial file was missing - starting over"
        need = (self.total or 0) + 50 * 1024 * 1024
        try:
            free = shutil.disk_usage(self.save_dir).free
            if self.total and free < need - self.downloaded():
                raise Fatal("Not enough free disk space (need %s more)" % human_size(need - free))
        except OSError:
            pass

    def _build_segs(self):
        n = self.connections or self.mgr.settings["connections"]
        n = max(1, min(16, int(n)))
        if self.resumable and self.total and self.total >= 2 * MIN_SPLIT:
            n = min(n, max(1, self.total // MIN_SPLIT))
            size = -(-self.total // n)
            self.segs = [Seg(i * size, min(self.total - 1, (i + 1) * size - 1)) for i in range(n)
                         if i * size <= self.total - 1]
        elif self.total:
            self.segs = [Seg(0, self.total - 1)]
        else:
            self.segs = [Seg(0, None)]
        try:
            if os.path.exists(self.part_path):
                os.remove(self.part_path)
        except OSError:
            pass

    def _transfer(self, run):
        if self.total == 0:
            return
        flags = os.O_RDWR | os.O_CREAT
        self.fd = os.open(self.part_path, flags, 0o644)
        if self.total:
            if os.fstat(self.fd).st_size != self.total:
                if any(s.pos > s.start for s in self.segs) and os.fstat(self.fd).st_size < max(
                        (s.pos for s in self.segs), default=0):
                    self._build_segs()
                    os.close(self.fd)
                    self.fd = os.open(self.part_path, flags, 0o644)
                os.ftruncate(self.fd, self.total)
        for s in self.segs:
            s.owned = False
        if not self.resumable:
            for s in self.segs:
                s.pos = s.start      # cannot resume: start over
        want = 1
        if self.resumable and self.total and self.total >= 2 * MIN_SPLIT:
            want = max(1, min(16, int(self.connections or self.mgr.settings["connections"])))
        diag_log("transfer", id=self.id, mode="range" if self.resumable else "single-get",
                 conns=want, total=self.total, host=url_host(self.cur_url))
        threads = []
        for k in range(want):
            t = threading.Thread(target=self._slot, args=(run, self.fd), daemon=True)
            threads.append(t)
        with run.lock:
            run.live = len(threads)
        self.note = ""
        for t in threads:
            t.start()
        last, last_t = self.downloaded(), time.monotonic()
        while any(t.is_alive() for t in threads):
            time.sleep(0.25)
            now = time.monotonic()
            cur = self.downloaded()
            dt = now - last_t
            inst = (cur - last) / dt if dt > 0 else 0
            self.speed = int(0.6 * self.speed + 0.4 * inst) if self.speed else int(inst)
            last, last_t = cur, now
            self.mgr.mark_dirty()
        self.speed = 0
        for t in threads:
            t.join(5)

    def _claim(self):
        with self.slock:
            for s in self.segs:
                if not s.done and not s.owned:
                    s.owned = True
                    return s
            if not self.resumable or len(self.segs) >= MAX_SEGMENTS:
                return None
            cand, best = None, 0
            for s in self.segs:
                if not s.done and s.end is not None:
                    rem = s.end + 1 - s.pos
                    if rem > best:
                        cand, best = s, rem
            if cand is None or best < 2 * MIN_SPLIT:
                return None
            mid = cand.pos + best // 2
            new = Seg(mid, cand.end)
            new.owned = True
            cand.end = mid - 1
            self.segs = sorted(self.segs + [new], key=lambda x: x.start)
            return new

    def _release(self, seg):
        seg.owned = False

    def _slot(self, run, fd):
        seg = None
        attempts = 0
        throttled = 0
        try:
            while not run.stop.is_set():
                if seg is None:
                    seg = self._claim()
                    if seg is None:
                        return
                    attempts = 0
                try:
                    self._fetch(run, fd, seg)
                    attempts = 0
                    throttled = 0
                    self.note = ""
                    seg = None
                except Stopped:
                    if seg is not None:
                        self._release(seg)
                    return
                except Fatal as e:
                    if self.resumable and self.downloaded() == 0 and (
                            str(e) == HTML_ERR_MSG or getattr(e, "http_code", None) in (401, 403, 404, 410)):
                        raise RangeFallback(str(e))
                    raise
                except ResourceChanged:
                    if self.resumable and self.downloaded() == 0:
                        raise RangeFallback("HTTP 416 range rejected")
                    raise
                except Retryable as e:
                    attempts += 1
                    if e.throttle:
                        throttled += 1
                    if self.resumable and self.downloaded() == 0 and (
                            attempts > 1 or (throttled >= 2 and run.live == 1)):
                        raise RangeFallback(str(e))
                    if not self.resumable:
                        seg.pos = seg.start
                    if attempts > MAX_RETRIES:
                        raise Fatal("Gave up after %d retries: %s" % (MAX_RETRIES, e))
                    if throttled >= 3 and run.live > 1:
                        self._release(seg)       # server limits connections: let the others finish
                        seg = None
                        return
                    self.note = "Retrying (%d/%d): %s" % (attempts, MAX_RETRIES, e)
                    run.stop.wait(max(e.retry_after * BACKOFF, min(2 ** attempts, 30) * BACKOFF))
        except BaseException as e:           # includes Fatal / RangeUnsupported / ResourceChanged
            if not isinstance(e, Stopped):
                run.fail(e)
        finally:
            with run.lock:
                run.live -= 1

    def _adopt_name(self, resp, seg):
        """The download stream may name the file better than the probe did (Content-Disposition, Content-Type)."""
        if seg.start != 0 or self.user_filename or not self.resolved_name:
            return
        h = resp.headers
        resolved = resolve_filename(self.url, resp.geturl(), h.get("Content-Disposition"), h.get("Content-Type"),
                                    self.filename_hint)
        if resolved == self.resolved_name:
            return
        with self.mgr.lock:
            self.resolved_name = resolved
            name = unique_name(self.save_dir, resolved, self.mgr.reserved_paths(exclude=self.id))
            path = os.path.join(self.save_dir, name)
            if path == self.path:
                return
            try:
                if os.path.exists(self.part_path):
                    os.replace(self.part_path, path + PART_EXT)
            except OSError:
                return
            self.filename, self.path = name, path
        self.mgr.mark_dirty()

    def _fetch(self, run, fd, seg):
        start, end = seg.pos, seg.end
        if end is not None and start > end:
            return
        headers = self._req_headers()
        validator = self._validator()
        if self.resumable:
            headers["Range"] = "bytes=%d-%s" % (start, "" if end is None else end)
            if validator:
                headers["If-Range"] = validator
        if seg.start == 0 and run.prefetched is not None:
            resp, run.prefetched = run.prefetched, None
        else:
            resp = self._open(headers, run)
        try:
            status = resp.status
            ctype = resp.headers.get("Content-Type") or ""
            cd = resp.headers.get("Content-Disposition") or ""
            if self._is_unexpected_html(ctype, cd=cd):
                raise Fatal(HTML_ERR_MSG)
            self._adopt_name(resp, seg)
            if self.resumable:
                if status == 200:
                    peek = resp.read(512)
                    if self._is_unexpected_html(ctype, first_bytes=peek, cd=cd):
                        raise Fatal(HTML_ERR_MSG)
                    if validator:
                        raise ResourceChanged()
                    raise RangeUnsupported()
                if status != 206:
                    raise Fatal("Unexpected HTTP status %s" % status)
                m = re.match(r"\s*bytes\s+(\d+)-(\d+)/(\d+|\*)", resp.headers.get("Content-Range") or "")
                if not m or int(m.group(1)) != start:
                    raise Retryable("server returned the wrong byte range")
                if self.total and m.group(3).isdigit() and int(m.group(3)) != self.total:
                    raise ResourceChanged()
            elif status not in (200, 206):
                raise Fatal("Unexpected HTTP status %s" % status)
            first_chunk = True
            while True:
                if run.stop.is_set():
                    raise Stopped()
                end = seg.end
                if end is not None and seg.pos > end:
                    break
                n = CHUNK if end is None else min(CHUNK, end + 1 - seg.pos)
                try:
                    chunk = resp.read(n)
                except (socket.timeout, ConnectionError, ssl.SSLError, http.client.HTTPException, OSError) as e:
                    if run.stop.is_set():
                        raise Stopped()
                    raise Retryable(str(e) or type(e).__name__)
                if not chunk:
                    break
                if first_chunk:
                    first_chunk = False
                    if self._is_unexpected_html(ctype, first_bytes=chunk[:512], cd=cd):
                        raise Fatal(HTML_ERR_MSG)
                self.mgr.limiter.consume(len(chunk), run.stop)
                try:
                    os.pwrite(fd, chunk, seg.pos)
                except OSError as e:
                    raise Fatal("Disk error: %s" % (e.strerror or e))
                seg.pos += len(chunk)
        finally:
            self._drop(run, resp)
        if run.stop.is_set():
            raise Stopped()
        if seg.end is not None and seg.pos <= seg.end:
            raise Retryable("connection closed early")

    def _finalize(self, run):
        with self.lock:
            if run.stop.is_set():
                return
            if self.total == 0:
                open(self.part_path, "wb").close()
            else:
                if self.total is not None and not all(s.done for s in self.segs):
                    raise Fatal("Download ended before all data arrived")
                if self.total is None:
                    self.total = max((s.pos for s in self.segs), default=0)
                    if self.fd is not None:
                        os.ftruncate(self.fd, self.total)
                size = os.fstat(self.fd).st_size if self.fd is not None else os.path.getsize(self.part_path)
                if size != self.total:
                    raise Fatal("Size mismatch after download (%d of %d bytes)" % (size, self.total))
                os.fsync(self.fd)
            self._close_fd()
            final = self.path
            if os.path.exists(final):
                self.filename = unique_name(self.save_dir, self.filename, self.mgr.reserved_paths(exclude=self.id))
                final = os.path.join(self.save_dir, self.filename)
            os.replace(self.part_path, final)
            self.path = final
            self.status = "Completed"
            self.completed_at = now_ts()
            self.speed = 0
            self.note = ""
            self.error = ""
            self.segs = []
            self.hdr = {k: v for k, v in self.hdr.items() if k not in ("cookie", "cookies")}
            self.forced = False
        self.mgr.on_complete(self)

    def discard_files(self, remove_final=False):
        for p in (self.part_path if self.path else None, self.path if remove_final else None):
            if p and os.path.exists(p):
                try:
                    if p == self.path:
                        self.mgr.trash(p)
                    else:
                        os.remove(p)
                except OSError:
                    pass


def human_size(n):
    n = float(n)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return "%d %s" % (n, u) if u == "B" else "%.1f %s" % (n, u)
        n /= 1024


def parse_hhmm(s):
    try:
        h, m = str(s).split(":")[:2]
        h, m = int(h), int(m)
        if 0 <= h < 24 and 0 <= m < 60:
            return h * 60 + m
    except Exception:
        pass
    return None


def schedule_state(sch, now):
    """Return (kind, active) for a queue schedule at `now`.
    kind: 'window' (start+stop), 'start' (pulse), 'stop' (pulse) or None."""
    if not sch or not sch.get("enabled"):
        return None, False
    s, e = parse_hhmm(sch.get("start")), parse_hhmm(sch.get("stop"))
    days = sch.get("days")
    days = set(range(7)) if not days else set(int(x) for x in days)
    t = now.hour * 60 + now.minute
    today, yday = now.weekday(), (now.weekday() - 1) % 7
    if s is not None and e is not None and s != e:
        if s < e:
            return "window", (today in days and s <= t < e)
        return "window", ((today in days and t >= s) or (yday in days and t < e))
    if s is not None:
        return "start", (today in days and s <= t < s + 15)
    if e is not None:
        return "stop", (today in days and e <= t < e + 15)
    return None, False


class Manager:
    def __init__(self, ddir, clock=None):
        self.ddir = ddir
        self.clock = clock or datetime.now
        self.state_path = os.path.join(ddir, "state.json")
        self.lock = threading.RLock()
        self.dirty = threading.Event()
        self.limiter = RateLimiter()
        self.downloads = {}
        self.pending = {}            # captures waiting for confirmation
        self.pair_requests = {}
        self.stopping = False
        self.rt = {}                 # per-queue runtime schedule memory
        self.ui_token = secrets.token_urlsafe(24)
        self._load()
        self.opener = build_opener(self.settings["allowInsecureTLS"])
        self.limiter.set(self.settings["speedLimitKBps"] * 1024)
        threading.Thread(target=self._saver, daemon=True).start()
        threading.Thread(target=self._scheduler, daemon=True).start()

    def _load(self):
        data = {}
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            pass
        self.settings = dict(DEFAULT_SETTINGS)
        self.settings.update(data.get("settings", {}))
        self.queues = data.get("queues") or [self._new_queue("main", "Main")]
        for q in self.queues:
            q.setdefault("maxConcurrent", 2)
            q.setdefault("active", False)
            q.setdefault("schedule", {"enabled": False, "start": "02:00", "stop": "07:00", "days": [0, 1, 2, 3, 4, 5, 6]})
        self.paired = data.get("paired", [])
        for rec in data.get("downloads", []):
            try:
                d = Download(self, rec)
            except Exception:
                continue
            if d.status == "Downloading":
                qa = next((q for q in self.queues if q["id"] == d.queue_id and q.get("active")), None)
                d.status = "Queued" if (qa and not d.forced) else "Paused"
                d.forced = False
            self.downloads[d.id] = d

    def _new_queue(self, qid, name, max_concurrent=2):
        return {"id": qid, "name": name, "maxConcurrent": max_concurrent, "active": False,
                "schedule": {"enabled": False, "start": "02:00", "stop": "07:00", "days": [0, 1, 2, 3, 4, 5, 6]}}

    def mark_dirty(self):
        self.dirty.set()

    def _saver(self):
        while not self.stopping:
            self.dirty.wait(1.0)
            if self.dirty.is_set():
                self.dirty.clear()
                self.save()

    def save(self):
        with self.lock:
            data = {
                "version": 1, "settings": self.settings, "queues": self.queues, "paired": self.paired,
                "downloads": [d.record() for d in sorted(self.downloads.values(), key=lambda x: x.created)],
            }
        tmp = self.state_path + ".tmp"
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.state_path)
        except OSError:
            pass

    def reserved_paths(self, exclude=None):
        return {d.path for d in self.downloads.values() if d.path and d.id != exclude and d.status != "Completed"}

    def trash(self, path):
        if sys.platform == "darwin":
            try:
                subprocess.run(["osascript", "-e",
                                'tell application "Finder" to delete POSIX file "%s"' % path.replace('"', '\\"')],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
                return
            except Exception:
                pass
        try:
            os.remove(path)
        except OSError:
            pass

    def queue(self, qid):
        return next((q for q in self.queues if q["id"] == qid), None)

    def notify_error(self, d):
        if self.settings.get("notify"):
            notify("Download failed", "%s: %s" % (d.filename or "file", d.error))

    def on_complete(self, d):
        self.mark_dirty()
        if self.settings.get("notify"):
            notify("Download complete", d.filename)

    def add(self, items, queue_id="main", save_dir=None, start="later", from_capture=False):
        added, rejected = [], []
        q = self.queue(queue_id) or self.queues[0]
        sd = expand_dir(save_dir or self.settings["downloadDir"])
        with self.lock:
            for it in items:
                url = (it.get("url") or "").strip()
                p = urllib.parse.urlparse(url)
                if p.scheme not in ("http", "https") or not p.netloc:
                    rejected.append({"url": url, "reason": "Only http:// and https:// links are supported"})
                    continue
                rec = {
                    "id": uuid.uuid4().hex[:12], "url": url, "save_dir": sd, "queue_id": q["id"],
                    "created": now_ts() + len(added) * 1e-6,
                    "hdr": {k: v for k, v in (("referer", it.get("referer")), ("cookie", it.get("cookie")),
                                              ("cookies", it.get("cookiesByHost")), ("orig_url", it.get("originalUrl")),
                                              ("ua", it.get("userAgent"))) if v},
                }
                fn = it.get("filename")
                if fn and (not from_capture or it.get("userFilename") is True):
                    rec["filename"] = sanitize_filename(fn)
                    rec["user_filename"] = True
                else:
                    # a browser-supplied name is only a fallback: the server's own headers win
                    hint = it.get("filenameHint") or fn or ""
                    rec["filename_hint"] = sanitize_filename(hint, fallback="")
                    probed = it.get("probedFilename")
                    rec["filename"] = sanitize_filename(probed) if probed else resolve_filename(url, hint=hint)
                meta = it.get("probedMeta") if from_capture else None
                if isinstance(meta, dict) and meta.get("size") and meta.get("resumable"):
                    rec["total"] = int(meta["size"])
                    rec["resumable"] = True
                    rec["etag"] = meta.get("etag")
                    rec["last_modified"] = meta.get("last_modified")
                    if meta.get("cur_url"):
                        rec["cur_url"] = meta["cur_url"]
                    rec["probed"] = True
                d = Download(self, rec)
                self.downloads[d.id] = d
                added.append(d.id)
        for did in added:
            if start == "now":
                self.downloads[did].start(forced=True)
        self.mark_dirty()
        return added, rejected

    def act(self, action, ids, delete_file=False, queue_id=None):
        done = []
        for did in ids:
            d = self.downloads.get(did)
            if d is None:
                continue
            if action in ("start", "resume", "retry"):
                if d.status in ("Error", "Paused", "Queued"):
                    d.start(forced=True)
                    done.append(did)
            elif action == "pause":
                if d.status == "Downloading":
                    d.stop("Paused")
                    done.append(did)
                elif d.status == "Queued":
                    d.status = "Paused"
                    done.append(did)
            elif action == "queue":
                if d.status != "Completed":
                    if d.status == "Downloading":
                        d.stop("Queued")
                    elif d.status in ("Paused", "Error"):
                        d.status = "Queued"
                        d.error = ""
                    done.append(did)
            elif action == "move" and queue_id and self.queue(queue_id):
                d.queue_id = queue_id
                done.append(did)
            elif action == "redownload":
                d.stop("Paused")
                d.wait_stopped()
                d.discard_files(remove_final=bool(delete_file) and d.status == "Completed")
                d.status, d.error, d.segs, d.path, d.total = "Paused", "", [], "", None
                d.probed = False
                d.path_locked = False
                d.cur_url = d.url
                d.completed_at = None
                d.start(forced=True)
                done.append(did)
            elif action == "remove":
                d.stop("Paused")
                d.wait_stopped()
                d.discard_files(remove_final=bool(delete_file) and d.status == "Completed")
                with self.lock:
                    self.downloads.pop(did, None)
                done.append(did)
        self.mark_dirty()
        return done

    def queue_set_active(self, qid, active):
        q = self.queue(qid)
        if not q:
            return False
        q["active"] = bool(active)
        self.rt.setdefault(qid, {"prev": None, "fired": None, "worked": False})["worked"] = False
        if not active:
            for d in list(self.downloads.values()):
                if d.queue_id == qid and d.status == "Downloading" and not d.forced:
                    d.stop("Queued")
        self.mark_dirty()
        if active:
            self.tick()
        return True

    def queue_upsert(self, body):
        qid = body.get("id")
        q = self.queue(qid) if qid else None
        if q is None:
            q = self._new_queue("q_" + uuid.uuid4().hex[:8], "New queue")
            self.queues.append(q)
        if "name" in body:
            q["name"] = (str(body["name"]).strip() or "Queue")[:60]
        if "maxConcurrent" in body:
            q["maxConcurrent"] = max(1, min(16, int(body["maxConcurrent"])))
        if isinstance(body.get("schedule"), dict):
            s = body["schedule"]
            cur = q["schedule"]
            cur["enabled"] = bool(s.get("enabled", cur["enabled"]))
            for k in ("start", "stop"):
                if k in s:
                    cur[k] = s[k] if (s[k] == "" or parse_hhmm(s[k]) is not None) else cur[k]
            if "days" in s:
                cur["days"] = sorted({int(x) for x in s["days"] if 0 <= int(x) <= 6})
            self.rt.pop(q["id"], None)
        self.mark_dirty()
        return q

    def queue_delete(self, qid):
        if qid == "main" or not self.queue(qid):
            return False
        for did in [d.id for d in self.downloads.values() if d.queue_id == qid]:
            self.downloads[did].queue_id = "main"      # never delete downloads with a queue
        self.queues = [q for q in self.queues if q["id"] != qid]
        self.mark_dirty()
        return True

    def _scheduler(self):
        while not self.stopping:
            try:
                self.tick()
            except Exception:
                pass
            time.sleep(1.0)

    def tick(self, now=None):
        now = now or self.clock()
        with self.lock:
            for q in self.queues:
                kind, active = schedule_state(q["schedule"], now)
                rt = self.rt.setdefault(q["id"], {"prev": None, "fired": None, "worked": False})
                prev = rt["prev"]
                if kind == "window":
                    if active and prev is not True:
                        q["active"] = True
                        rt["worked"] = False
                    elif not active and prev is True:
                        self._deactivate(q)
                elif kind == "start":
                    key = now.strftime("%Y-%m-%d")
                    if active and rt["fired"] != key:
                        rt["fired"] = key
                        q["active"] = True
                        rt["worked"] = False
                elif kind == "stop":
                    key = now.strftime("%Y-%m-%d")
                    if active and rt["fired"] != key:
                        rt["fired"] = key
                        self._deactivate(q)
                rt["prev"] = active if kind else None
                if q.get("active"):
                    self._fill(q, rt)

    def _deactivate(self, q):
        q["active"] = False
        for d in list(self.downloads.values()):
            if d.queue_id == q["id"] and d.status == "Downloading" and not d.forced:
                d.stop("Queued")
        self.mark_dirty()

    def _fill(self, q, rt):
        items = sorted((d for d in self.downloads.values() if d.queue_id == q["id"]), key=lambda x: x.created)
        running = sum(1 for d in items if d.status == "Downloading")
        waiting = [d for d in items if d.status == "Queued"]
        for d in waiting:
            if running >= q["maxConcurrent"]:
                break
            d.start(forced=False)
            running += 1
        if running or waiting:
            rt["worked"] = True
        if running == 0 and not waiting and rt.get("worked"):
            rt["worked"] = False
            q["active"] = False
            self.mark_dirty()
            if self.settings.get("notify") and any(d.queue_id == q["id"] for d in items):
                notify("Queue finished", q["name"])

    def update_settings(self, body):
        s = self.settings
        if "downloadDir" in body:
            s["downloadDir"] = str(body["downloadDir"]).strip() or "~/Downloads"
        if "connections" in body:
            s["connections"] = max(1, min(16, int(body["connections"])))
        if "speedLimitKBps" in body:
            s["speedLimitKBps"] = max(0, int(body["speedLimitKBps"]))
            self.limiter.set(s["speedLimitKBps"] * 1024)
        if "notify" in body:
            s["notify"] = bool(body["notify"])
        if body.get("captureMode") in ("auto", "ask", "off"):
            s["captureMode"] = body["captureMode"]
        if body.get("theme") in ("system", "light", "dark"):
            s["theme"] = body["theme"]
        if "allowInsecureTLS" in body:
            s["allowInsecureTLS"] = bool(body["allowInsecureTLS"])
            self.opener = build_opener(s["allowInsecureTLS"])
        self.mark_dirty()

    @staticmethod
    def _hash(tok):
        return hashlib.sha256(tok.encode()).hexdigest()

    def auth(self, token):
        """Return 'ui', 'ext' or None."""
        if not token:
            return None
        if hmac.compare_digest(token, self.ui_token):
            return "ui"
        h = self._hash(token)
        for p in self.paired:
            if hmac.compare_digest(h, p["hash"]):
                p["last_seen"] = now_ts()
                return "ext"
        return None

    def pair_request(self, name, origin):
        with self.lock:
            now = now_ts()
            for rid in [r for r, v in self.pair_requests.items() if now - v["ts"] > 300]:
                self.pair_requests.pop(rid, None)
            if len(self.pair_requests) >= 5:
                raise Fatal("Too many pairing requests; approve or deny the pending ones first")
            rid = secrets.token_urlsafe(18)
            code = "%04d" % secrets.randbelow(10000)
            self.pair_requests[rid] = {"id": rid, "code": code, "name": (name or "Browser")[:60], "origin": origin or "",
                                       "ts": now, "status": "pending", "token": None}
            return rid, code

    def pair_resolve(self, rid_or_code, allow):
        with self.lock:
            r = self.pair_requests.get(rid_or_code) or next(
                (v for v in self.pair_requests.values() if v["code"] == rid_or_code), None)
            if r is None or r["status"] != "pending":
                return False
            if not allow:
                r["status"] = "denied"
                return True
            tok = "cdm_" + secrets.token_urlsafe(32)
            self.paired.append({"id": uuid.uuid4().hex[:8], "name": r["name"], "origin": r["origin"],
                                "hash": self._hash(tok), "created": now_ts(), "last_seen": None})
            r["status"] = "approved"
            r["token"] = tok
            self.mark_dirty()
            return True

    def pair_status(self, rid):
        with self.lock:
            r = self.pair_requests.get(rid)
            if r is None:
                return {"status": "unknown"}
            out = {"status": r["status"], "code": r["code"]}
            if r["status"] == "approved" and r["token"]:
                out["token"] = r["token"]
                r["token"] = None          # hand the token over exactly once
            return out

    def pair_revoke(self, pid):
        before = len(self.paired)
        self.paired = [p for p in self.paired if p["id"] != pid]
        self.mark_dirty()
        return len(self.paired) != before

    def capture(self, items, origin="", force_capture=False):
        mode = self.settings["captureMode"]
        if mode == "off":
            if not force_capture:
                return {"ok": False, "reason": "capture disabled in the app"}
            mode = "auto"
        if mode == "ask":
            ids, waits = [], []
            with self.lock:
                now = now_ts()
                for pid in [p for p, v in self.pending.items() if now - v["ts"] > 600]:
                    self.pending.pop(pid, None)
                for it in items:
                    p = urllib.parse.urlparse((it.get("url") or "").strip())
                    if p.scheme not in ("http", "https") or not p.netloc:
                        continue
                    pid = uuid.uuid4().hex[:10]
                    fn = resolve_filename(it["url"], hint=it.get("filenameHint") or it.get("filename"))
                    self.pending[pid] = {"id": pid, "item": it, "name": fn, "url": it["url"], "size": it.get("size") or 0,
                                         "ts": now, "origin": origin, "probed_name": ""}
                    evt = threading.Event()
                    threading.Thread(target=self._inspect_pending, args=(pid, evt), daemon=True).start()
                    waits.append(evt)
                    ids.append(pid)
            deadline = time.monotonic() + 0.8         # give fast HTTPS servers a moment to fill the real name
            for evt in waits:
                evt.wait(max(0.0, deadline - time.monotonic()))
            bring_to_front()
            return {"ok": True, "pending": ids}
        added, rejected = self.add(items, "main", None, start="now", from_capture=True)
        if added:
            bring_to_front()
            if self.settings.get("notify"):
                d = self.downloads[added[0]]
                notify("Added to Crimson", d.filename or d.url)
        return {"ok": bool(added), "ids": added, "rejected": rejected}

    def _inspect_pending(self, pid, evt):
        try:
            with self.lock:
                p = self.pending.get(pid)
                if p is None:
                    return
                it, url = dict(p["item"]), p["url"]
            hdr_ctx = {k: v for k, v in (("referer", it.get("referer")), ("cookie", it.get("cookie")),
                                         ("cookies", it.get("cookiesByHost")), ("orig_url", it.get("originalUrl")),
                                         ("ua", it.get("userAgent"))) if v}
            headers = build_request_headers(hdr_ctx, url, url)
            headers["_ctx"] = hdr_ctx
            info = inspect_url(self.opener, url, headers, it.get("filenameHint") or it.get("filename"))
            if info:
                with self.lock:
                    p = self.pending.get(pid)
                    if p is not None:
                        p["name"] = p["probed_name"] = info["name"]
                        if info["size"]:
                            p["size"] = info["size"]
                        if info["size"] and info.get("resumable"):
                            p["probed_meta"] = info
        except Exception:
            pass
        finally:
            evt.set()

    def capture_resolve(self, pid, action, save_dir=None, queue_id="main", filename=None, user_edited=None):
        with self.lock:
            p = self.pending.pop(pid, None)
        if p is None:
            return None
        if action == "cancel":
            return []
        it = dict(p["item"])
        is_override = bool(filename and filename.strip()) and (user_edited is not False)
        if is_override:
            it["filename"] = filename              # the user typed a name: it is kept as is
            it["userFilename"] = True
        elif p.get("probed_name"):
            it["probedFilename"] = p["probed_name"]
        if p.get("probed_meta"):
            it["probedMeta"] = p["probed_meta"]
        ids, _ = self.add([it], queue_id, save_dir, start="now" if action == "start" else "later", from_capture=True)
        return ids

    def state(self, detail=None):
        with self.lock:
            dls = sorted(self.downloads.values(), key=lambda x: x.created, reverse=True)
            views = [d.view(detail=(d.id == detail)) for d in dls]
            try:
                free = shutil.disk_usage(expand_dir(self.settings["downloadDir"])).free
            except OSError:
                free = 0
            return {
                "version": VERSION, "extensionPath": EXT_DIR, "downloads": views, "queues": self.queues, "settings": self.settings,
                "stats": {"speed": sum(v["speed"] for v in views), "active": sum(1 for v in views if v["status"] == "Downloading"),
                          "diskFree": free},
                "pending": list(self.pending.values()),
                "pairRequests": [{"id": r["id"], "code": r["code"], "name": r["name"], "origin": r["origin"]}
                                 for r in self.pair_requests.values() if r["status"] == "pending"],
                "paired": [{"id": p["id"], "name": p["name"], "origin": p["origin"], "created": p["created"],
                            "lastSeen": p.get("last_seen")} for p in self.paired],
            }

    def shutdown(self):
        self.stopping = True
        for d in list(self.downloads.values()):
            if d.status == "Downloading":
                d.stop("Paused" if d.forced else "Queued")
        for d in list(self.downloads.values()):
            d.wait_stopped(5)
        self.save()


FOCUS_PID = 0      # the app process to wake up (set only when launched with --focus-sigusr1)


def bring_to_front():
    if FOCUS_PID > 0:
        try:
            os.kill(FOCUS_PID, signal.SIGUSR1)
        except OSError:
            pass


STATIC = {
    "app.js": "application/javascript; charset=utf-8", "index.css": "text/css; charset=utf-8",
    "react.production.min.js": "application/javascript; charset=utf-8",
    "react-dom.production.min.js": "application/javascript; charset=utf-8",
    "app_icon.png": "image/png", "favicon.svg": "image/svg+xml",
}


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "CrimsonDM/" + VERSION
    protocol_version = "HTTP/1.0"
    mgr = None
    web_dir = None
    port = 0

    def log_message(self, *a):
        pass

    def _hosts(self):
        return {"127.0.0.1:%d" % self.port, "localhost:%d" % self.port, "[::1]:%d" % self.port}

    def _origin_kind(self):
        o = self.headers.get("Origin")
        if not o:
            return "none", ""
        if o in ("http://127.0.0.1:%d" % self.port, "http://localhost:%d" % self.port):
            return "self", o
        if o.startswith(EXT_SCHEMES):
            return "ext", o
        return "bad", o

    def _send(self, code, body, ctype="application/json", extra=None):
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        kind, origin = self._origin_kind()
        if kind == "ext":
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _guard(self):
        if self.headers.get("Host", "") not in self._hosts():
            self._send(403, {"error": "bad host"})
            return None
        kind, _ = self._origin_kind()
        if kind == "bad":
            self._send(403, {"error": "origin not allowed"})
            return None
        return kind

    def do_OPTIONS(self):
        kind = self._guard()
        if kind is None:
            return
        if kind != "ext":
            self._send(403, {"error": "no cross-origin access"})
            return
        _, origin = self._origin_kind()
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-CDM-Token")
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Vary", "Origin")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _role(self):
        return self.mgr.auth(self.headers.get("X-CDM-Token", ""))

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length", 0))
        except ValueError:
            n = 0
        if n > 5 * 1024 * 1024:
            return None
        raw = self.rfile.read(n) if n > 0 else b""
        try:
            return json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            return None

    def do_GET(self):
        kind = self._guard()
        if kind is None:
            return
        u = urllib.parse.urlparse(self.path)
        path, q = u.path, urllib.parse.parse_qs(u.query)
        m = self.mgr
        if path in ("/", "/index.html"):
            try:
                with open(os.path.join(self.web_dir, "index.html"), "r", encoding="utf-8") as f:
                    html = f.read().replace("__CDM_TOKEN__", m.ui_token)
            except OSError:
                return self._send(500, {"error": "index.html missing"})
            return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
        if path.lstrip("/") in STATIC:
            try:
                with open(os.path.join(self.web_dir, path.lstrip("/")), "rb") as f:
                    return self._send(200, f.read(), STATIC[path.lstrip("/")])
            except OSError:
                return self._send(404, {"error": "not found"})
        if path == "/api/ping":
            return self._send(200, {"app": APP_ID, "version": VERSION, "port": self.port})
        if path == "/api/pair/status":
            return self._send(200, m.pair_status((q.get("id") or [""])[0]))
        role = self._role()
        if path == "/api/state" and role == "ui":
            return self._send(200, m.state(detail=(q.get("detail") or [None])[0]))
        if path == "/api/ext/status" and role in ("ui", "ext"):
            st = m.state()
            return self._send(200, {"ok": True, "captureMode": m.settings["captureMode"], "active": st["stats"]["active"],
                                    "speed": st["stats"]["speed"], "version": VERSION})
        self._send(401 if role is None else 403, {"error": "unauthorized"})

    def do_POST(self):
        kind = self._guard()
        if kind is None:
            return
        path = urllib.parse.urlparse(self.path).path
        body = self._body()
        if body is None:
            return self._send(400, {"error": "invalid JSON"})
        m = self.mgr
        # pairing request: open to extensions only (never to web pages: they cannot forge Origin)
        if path == "/api/pair/request":
            if kind != "ext":
                return self._send(403, {"error": "only browser extensions may request pairing"})
            try:
                rid, code = m.pair_request(body.get("name"), self.headers.get("Origin"))
            except Fatal as e:
                return self._send(429, {"error": str(e)})
            return self._send(200, {"id": rid, "code": code})
        role = self._role()
        if role is None:
            return self._send(401, {"error": "unauthorized"})
        try:
            if path == "/api/capture" and role in ("ui", "ext"):
                items = body.get("items") or ([body] if body.get("url") else [])
                return self._send(200, m.capture(items[:200], self.headers.get("Origin", "")))
            if role != "ui":
                return self._send(403, {"error": "forbidden"})
            if path == "/api/focus":
                bring_to_front()
                return self._send(200, {"ok": True})
            if path == "/api/bridge":
                items = body.get("items") or ([body] if body.get("url") else [])
                return self._send(200, m.capture(items[:200], "crimson://", force_capture=True))
            if path == "/api/downloads":
                added, rejected = m.add(body.get("items") or [], body.get("queueId") or "main", body.get("saveDir"),
                                        body.get("start") or "later")
                return self._send(200, {"ids": added, "rejected": rejected})
            if path == "/api/action":
                done = m.act(body.get("action"), body.get("ids") or [], bool(body.get("deleteFile")), body.get("queueId"))
                return self._send(200, {"done": done})
            if path == "/api/queues":
                return self._send(200, m.queue_upsert(body))
            if path == "/api/queues/active":
                return self._send(200, {"ok": m.queue_set_active(body.get("id"), body.get("active"))})
            if path == "/api/queues/delete":
                return self._send(200, {"ok": m.queue_delete(body.get("id"))})
            if path == "/api/settings":
                m.update_settings(body)
                return self._send(200, {"ok": True})
            if path == "/api/capture/resolve":
                ids = m.capture_resolve(body.get("id"), body.get("action"), body.get("saveDir"),
                                        body.get("queueId") or "main", body.get("filename"),
                                        body.get("userEditedFilename"))
                return self._send(200, {"ok": ids is not None, "ids": ids or []})
            if path == "/api/pair/resolve":
                return self._send(200, {"ok": m.pair_resolve(body.get("id"), bool(body.get("allow")))})
            if path == "/api/pair/revoke":
                return self._send(200, {"ok": m.pair_revoke(body.get("id"))})
            if path == "/api/select-folder":
                return self._send(200, select_folder())
            if path == "/api/reveal":
                d = m.downloads.get(body.get("id"))
                p = d.path if d else ""
                target = p if p and os.path.exists(p) else (d.part_path if d and d.path and os.path.exists(d.part_path)
                                                           else (d.save_dir if d else ""))
                if target and os.path.exists(target):
                    subprocess.Popen(["open", "-R", target] if os.path.isfile(target) else ["open", target])
                    return self._send(200, {"ok": True})
                return self._send(200, {"ok": False, "error": "File not found"})
            if path == "/api/open":
                d = m.downloads.get(body.get("id"))
                if d and d.status == "Completed" and os.path.exists(d.path):
                    subprocess.Popen(["open", d.path])
                    return self._send(200, {"ok": True})
                return self._send(200, {"ok": False, "error": "File not found"})
            if path == "/api/reveal-extension":
                if os.path.isdir(EXT_DIR):
                    subprocess.Popen(["open", EXT_DIR])
                    return self._send(200, {"ok": True})
                return self._send(200, {"ok": False, "error": "Extension folder not found"})
            if path == "/api/open-folder":
                p = expand_dir(body.get("path") or m.settings["downloadDir"])
                if os.path.isdir(p):
                    subprocess.Popen(["open", p])
                    return self._send(200, {"ok": True})
                return self._send(200, {"ok": False, "error": "Folder does not exist"})
        except (ValueError, TypeError, KeyError) as e:
            return self._send(400, {"error": "bad request: %s" % e})
        self._send(404, {"error": "unknown endpoint"})


def select_folder():
    if sys.platform != "darwin":
        return {"success": False, "error": "Folder picker only available on macOS"}
    try:
        res = subprocess.run(
            ["osascript", "-e", 'POSIX path of (choose folder with prompt "Select download folder")'],
            capture_output=True, text=True, timeout=300)
        folder = res.stdout.strip()
        if folder:
            return {"success": True, "path": folder}
        return {"success": False, "error": "Selection canceled"}
    except Exception as e:
        return {"success": False, "error": str(e)}


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        _, exc, _ = sys.exc_info()
        if isinstance(exc, (BrokenPipeError, ConnectionResetError)):
            return
        super().handle_error(request, client_address)


def acquire_lock(ddir, wait=8.0):
    if fcntl is None:
        return None
    f = open(os.path.join(ddir, "server.lock"), "w")
    end = time.time() + wait
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            f.write(str(os.getpid()))
            f.flush()
            return f
        except OSError:
            if time.time() > end:
                return None
            time.sleep(0.2)


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--web-dir", default=os.environ.get("CDM_WEB_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "web"))
    ap.add_argument("--parent-pid", type=int, default=0)
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--focus-sigusr1", action="store_true", help="send SIGUSR1 to the parent to raise its window")
    args = ap.parse_args(argv)
    global FOCUS_PID
    FOCUS_PID = args.parent_pid if (args.focus_sigusr1 and args.parent_pid) else 0

    ddir = data_dir()
    lock = acquire_lock(ddir)
    if lock is None:
        print("CDM_ERROR another instance is running", flush=True)
        return 2
    mgr = Manager(ddir)
    Handler.mgr = mgr
    Handler.web_dir = args.web_dir
    srv = None
    for port in ([args.port] if args.port else list(PORT_RANGE)):
        try:
            srv = Server(("127.0.0.1", port), Handler)
            Handler.port = port
            break
        except OSError:
            continue
    if srv is None:
        print("CDM_ERROR no free port", flush=True)
        return 3
    info = os.open(os.path.join(ddir, "server.json"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(info, "w") as f:
        json.dump({"port": Handler.port, "pid": os.getpid(), "parent": args.parent_pid, "version": VERSION,
                   "uiToken": mgr.ui_token}, f)
    print("CDM_READY %d" % Handler.port, flush=True)

    def stop(*_):
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if args.parent_pid:
        def watch():
            while True:
                time.sleep(2)
                if not pid_alive(args.parent_pid):
                    stop()
                    return
        threading.Thread(target=watch, daemon=True).start()
    try:
        srv.serve_forever()
    finally:
        mgr.shutdown()
        try:
            os.remove(os.path.join(ddir, "server.json"))
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
