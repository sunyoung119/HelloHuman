#!/usr/bin/env python3
"""현장사진 바로전송(가칭) 백엔드 — 표준 라이브러리 전용.

실행:  python3 server.py [--port 8000] [--host 127.0.0.1]
"""
import argparse
import html
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Empty
from urllib.parse import parse_qs, unquote, urlsplit

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from app import auth, triage_mock  # noqa: E402
from app.sse_hub import SSEHub, format_event  # noqa: E402
from app.store import MB, CutoffError, MediaStore, epoch_to_iso  # noqa: E402

DEFAULT_SETTINGS = {
    "port": 8000,
    "admin_user": "admin",
    "admin_pass": "119119",
    "session_cookie_name": "fp119_session",
    "session_cookie_days": 30,
    "enforce_ops_ip_whitelist": True,
    "allowed_ops_ips": ["127.0.0.1", "::1"],
    "upload_token_ttl_minutes": 30,
    "media_retention_hours": 24,
    "single_upload_max_mb": 30,
    "video_max_seconds": 30,
    "district_cutoff_max_items": 5,
    "district_cutoff_max_mb": 50,
}


class Settings:
    """settings.json 을 수정시각 기준으로 자동 재로드 (재시작 없이 값 변경 반영)."""

    def __init__(self, path):
        self.path = path
        self._mtime = None
        self._data = dict(DEFAULT_SETTINGS)
        self._lock = threading.Lock()

    def get(self):
        try:
            mtime = os.stat(self.path).st_mtime_ns
        except OSError:
            return self._data
        if mtime != self._mtime:
            with self._lock:
                try:
                    with open(self.path, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    data = dict(DEFAULT_SETTINGS)
                    data.update(loaded)
                    self._data = data
                    self._mtime = mtime
                except (OSError, ValueError):
                    pass  # 깨진 설정은 이전 값을 유지
        return self._data


# ------------------------------------------------------------------ 메시지
MSG_LOGIN_FAIL = "아이디 또는 비밀번호가 올바르지 않습니다."
MSG_CUTOFF = "현장 출동대가 도착하여 추가 사진·영상 접수가 마감되었습니다."
MSG_BLOCKED = "재난·화재 현장과 무관한 자료로 판별되어 지휘차 전달이 자동 차단되었습니다."
MSG_DELIVERED = "119 출동대와 상황실로 전달되었습니다."
MSG_INVALID_FILE = "사진 또는 동영상 파일(최대 %dMB)만 전송할 수 있습니다."
MSG_MEDIA_GONE = "24시간 보관 기한 경과(또는 상황실 조치)로 자동 삭제된 현장 자료입니다."


def msg_expired(ttl, short=False):
    if short:
        return "촬영 링크 유효시간(%d분)이 만료되었습니다." % ttl
    return "촬영 링크 유효시간(%d분)이 만료되었거나 유효하지 않은 링크입니다." % ttl


# ------------------------------------------------------------------ 파일 판별
def sniff_media(data):
    """(media_kind, mime_type) 또는 None."""
    if data[:3] == b"\xff\xd8\xff":
        return "photo", "image/jpeg"
    if data[:4] == b"\x89PNG":
        return "photo", "image/png"
    if data[:4] == b"GIF8":
        return "photo", "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "photo", "image/webp"
    if data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand in (b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"heim", b"heis"):
            return "photo", "image/heic"
        if brand == b"qt  ":
            return "video", "video/quicktime"
        return "video", "video/mp4"
    if data[:4] == b"\x1aE\xdf\xa3":
        return "video", "video/webm"
    return None


_BOUNDARY_RE = re.compile(r'boundary=(?:"([^"]+)"|([^;\s]+))', re.I)
_NAME_RE = re.compile(r'(?:^|[;\s])name="([^"]*)"')
_FILENAME_RE = re.compile(r'filename="([^"]*)"')


def parse_multipart(body, content_type):
    """[(field_name, filename|None, bytes)] — cgi 모듈 없이 직접 파싱."""
    m = _BOUNDARY_RE.search(content_type or "")
    if not m:
        return None
    delim = b"--" + (m.group(1) or m.group(2)).encode("latin-1", "replace")
    parts = []
    for chunk in body.split(delim)[1:]:
        if chunk.startswith(b"--"):
            break
        if chunk.startswith(b"\r\n"):
            chunk = chunk[2:]
        head, sep, content = chunk.partition(b"\r\n\r\n")
        if not sep:
            continue
        if content.endswith(b"\r\n"):
            content = content[:-2]
        disp = ""
        for line in head.decode("utf-8", "replace").split("\r\n"):
            if line.lower().startswith("content-disposition"):
                disp = line
        nm = _NAME_RE.search(disp)
        fn = _FILENAME_RE.search(disp)
        parts.append((nm.group(1) if nm else "", fn.group(1) if fn else None, content))
    return parts


def clean_filename(name):
    name = (name or "").replace("\\", "/").split("/")[-1]
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()
    return (name or "upload")[:120]


_VIDEO_EXT = {"video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm"}


def maybe_trim_video(data, mime, duration, cap):
    """ffmpeg 가 있으면 앞 cap 초만 남긴다. (data, trimmed, duration_sec)"""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or (duration is not None and duration <= cap):
        return data, False, duration
    ext = _VIDEO_EXT.get(mime, ".mp4")
    try:
        with tempfile.TemporaryDirectory() as td:
            src, dst = os.path.join(td, "in" + ext), os.path.join(td, "out" + ext)
            with open(src, "wb") as f:
                f.write(data)
            r = subprocess.run([ffmpeg, "-y", "-i", src, "-t", str(cap), "-c", "copy", dst],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
            if r.returncode == 0 and os.path.isfile(dst) and os.path.getsize(dst) > 0:
                with open(dst, "rb") as f:
                    out = f.read()
                return out, (duration is not None and duration > cap), float(cap)
    except (OSError, subprocess.SubprocessError):
        pass
    return data, False, duration


# ------------------------------------------------------------------ 앱
class App:
    def __init__(self, host="127.0.0.1", port=None, runtime_dir=None, base_dir=BASE_DIR,
                 keepalive_sec=15, purge_interval_sec=30):
        self.base_dir = base_dir
        self.static_dir = os.path.join(base_dir, "static")
        self.runtime_dir = runtime_dir or os.path.join(base_dir, "runtime")
        self.keepalive_sec = keepalive_sec
        self.purge_interval_sec = purge_interval_sec
        self.verbose = bool(os.environ.get("FP119_VERBOSE"))
        self.settings = Settings(os.path.join(base_dir, "config", "settings.json"))
        with open(os.path.join(base_dir, "config", "districts.json"), "r", encoding="utf-8") as f:
            self.districts = json.load(f)["districts"]
        self.district_names = {d["code"]: d["name"] for d in self.districts}
        media_dir = os.path.join(self.runtime_dir, "media")
        os.makedirs(media_dir, exist_ok=True)
        self.secret = auth.load_or_create_secret(self.runtime_dir)
        self.store = MediaStore(media_dir, self.settings.get)
        self.store.clear_orphans()
        self.hub = SSEHub()
        if port is None:
            port = self.settings.get()["port"]
        self.httpd = ThreadingHTTPServer((host, port), Handler)
        self.httpd.daemon_threads = True
        self.httpd.app = self
        self._stop = threading.Event()
        self._threads = []

    @property
    def port(self):
        return self.httpd.server_address[1]

    def start(self):
        for target in (self.httpd.serve_forever, self._purger):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self._threads.append(t)

    def serve_forever(self):
        t = threading.Thread(target=self._purger, daemon=True)
        t.start()
        try:
            self.httpd.serve_forever()
        finally:
            self._stop.set()

    def stop(self):
        self._stop.set()
        self.hub.close_all()
        self.httpd.shutdown()
        self.httpd.server_close()

    def _purger(self):
        while not self._stop.wait(self.purge_interval_sec):
            for it in self.store.purge_expired():
                self.broadcast_deleted(it, "ttl_expired")

    def broadcast_deleted(self, item, reason):
        data = {"item_id": item["item_id"], "district_code": item["district_code"], "reason": reason}
        self.hub.publish("ops", "item_deleted", data)
        self.hub.publish("unit:" + item["district_code"], "item_deleted", data)


# ------------------------------------------------------------------ HTTP
_MEDIA_RE = re.compile(r"^/api/media/([A-Za-z0-9_]+)$")
_LINKINFO_RE = re.compile(r"^/api/public/link-info/([^/]+)$")
_UPLOAD_RE = re.compile(r"^/api/uploads/([^/]+)$")
_DELETE_RE = re.compile(r"^/api/ops/items/([A-Za-z0-9_]+)$")
_CALLER_RE = re.compile(r"^/u/[^/]+/?$")
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


class Handler(BaseHTTPRequestHandler):
    server_version = "FP119/1.0"
    protocol_version = "HTTP/1.0"

    @property
    def app(self):
        return self.server.app

    def log_message(self, fmt, *args):
        if self.app.verbose:
            sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    # ---------------------------------------------------------- 응답 헬퍼
    def _send(self, status, body=b"", ctype="application/json; charset=utf-8", headers=()):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _json(self, status, obj, headers=()):
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), headers=headers)

    def _read_body(self, limit):
        """본문을 읽는다. limit 초과면 읽고 버린 뒤 None."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > limit:
            remaining = min(length, 512 * MB)
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
            return None
        return self.rfile.read(length) if length else b""

    # ---------------------------------------------------------- 인증 헬퍼
    def _user(self):
        s = self.app.settings.get()
        value = auth.parse_cookie(self.headers.get("Cookie"), s["session_cookie_name"])
        return auth.verify_session_value(value, self.app.secret)

    def _ops_ip_ok(self):
        return auth.ip_allowed(self.client_address[0], self.app.settings.get())

    def _api_guard(self, ops=False):
        """API 가드. 통과하면 username, 아니면 응답을 이미 보내고 None."""
        if ops and not self._ops_ip_ok():
            self._json(403, {"ok": False, "error": "IP_NOT_ALLOWED",
                             "message": "상황실 허용 IP에서만 사용할 수 있습니다."})
            return None
        user = self._user()
        if not user:
            self._json(401, {"ok": False, "error": "UNAUTHORIZED", "message": "로그인이 필요합니다."})
            return None
        return user

    def _cookie_header(self, value, max_age):
        name = self.app.settings.get()["session_cookie_name"]
        return ("Set-Cookie", "%s=%s; HttpOnly; Path=/; SameSite=Lax; Max-Age=%d" % (name, value, max_age))

    # ---------------------------------------------------------- 디스패치
    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _dispatch(self, method):
        try:
            parts = urlsplit(self.path)
            path, query = parts.path, parse_qs(parts.query)
            if method == "GET":
                self._route_get(path, query)
            elif method == "POST":
                self._route_post(path)
            else:
                self._route_delete(path)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception:
            traceback.print_exc()
            try:
                self._json(500, {"ok": False, "error": "SERVER_ERROR", "message": "서버 내부 오류"})
            except OSError:
                pass

    def _not_found(self):
        self._json(404, {"ok": False, "error": "NOT_FOUND", "message": "찾을 수 없는 경로입니다."})

    # ---------------------------------------------------------- GET
    def _route_get(self, path, query):
        if path == "/":
            return self._serve_static("launcher.html")
        if path == "/login":
            return self._serve_static("login.html")
        if path in ("/ops", "/unit"):
            return self._page_guarded(path)
        if _CALLER_RE.match(path):
            return self._serve_static("caller.html")
        if path == "/sw.js":
            return self._serve_static("sw.js", extra=[("Service-Worker-Allowed", "/")])
        if path.startswith("/static/"):
            return self._serve_static(unquote(path[len("/static/"):]))
        if path == "/api/districts":
            return self._json(200, {"ok": True, "districts": self.app.districts})
        if path == "/api/session":
            user = self._user()
            return self._json(200, {"ok": True, "authenticated": bool(user), "username": user})
        m = _LINKINFO_RE.match(path)
        if m:
            return self._link_info(m.group(1))
        if path == "/api/ops/items":
            if not self._api_guard(ops=True):
                return
            return self._json(200, {"ok": True,
                                    "items": [self.app.store.public(i) for i in self.app.store.list_active()],
                                    "connected_units": self.app.hub.connected_units()})
        if path == "/api/unit/items":
            if not self._api_guard():
                return
            code = self._district_param(query)
            if code is None:
                return
            return self._json(200, {"ok": True, "district_code": code,
                                    "district_name": self.app.district_names[code],
                                    "items": [self.app.store.public(i) for i in self.app.store.list_active(code)]})
        m = _MEDIA_RE.match(path)
        if m:
            return self._media(m.group(1))
        if path == "/api/ops/stream":
            if not self._api_guard(ops=True):
                return
            return self._stream("ops", None)
        if path == "/api/unit/stream":
            if not self._api_guard():
                return
            code = self._district_param(query)
            if code is None:
                return
            return self._stream("unit:" + code, code)
        self._not_found()

    def _district_param(self, query):
        code = (query.get("district") or [""])[0]
        if code not in self.app.district_names:
            self._json(400, {"ok": False, "error": "INVALID_DISTRICT", "message": "올바른 자치구 코드가 아닙니다."})
            return None
        return code

    # ---------------------------------------------------------- 화면
    def _page_guarded(self, path):
        if path == "/ops" and not self._ops_ip_ok():
            return self._send(403, "상황실 허용 IP에서만 접근할 수 있습니다.".encode("utf-8"),
                              "text/plain; charset=utf-8")
        if not self._user():
            return self._send(302, b"", "text/plain; charset=utf-8",
                              [("Location", "/login?next=" + path), ("Cache-Control", "no-store")])
        self._serve_static(path[1:] + ".html")

    def _serve_static(self, rel, extra=()):
        root = os.path.realpath(self.app.static_dir)
        if (not rel or rel.startswith("/") or "\\" in rel or "\x00" in rel
                or ".." in rel.split("/")):
            return self._send(403, b"forbidden", "text/plain; charset=utf-8")
        full = os.path.realpath(os.path.join(root, rel))
        if full != root and not full.startswith(root + os.sep):
            return self._send(403, b"forbidden", "text/plain; charset=utf-8")
        ext = os.path.splitext(rel)[1].lower()
        headers = [("Cache-Control", "no-cache")] + list(extra)
        if os.path.isfile(full):
            with open(full, "rb") as f:
                body = f.read()
            return self._send(200, body, self._ctype(ext, full), headers)
        name = os.path.basename(rel)
        if ext == ".js":
            body = ("// placeholder for %s\n" % name).encode("utf-8")
        elif ext == ".css":
            body = ("/* placeholder for %s */\n" % name).encode("utf-8")
        elif ext in (".html", ".htm"):
            body = ('<!doctype html><html lang="ko"><head><meta charset="utf-8">'
                    "<title>placeholder for %s</title></head><body><p>placeholder for %s</p></body></html>"
                    % (html.escape(name), html.escape(name))).encode("utf-8")
        else:
            return self._not_found()
        self._send(200, body, self._ctype(ext, full), headers)

    @staticmethod
    def _ctype(ext, full):
        fixed = {".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8",
                 ".js": "application/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
                 ".json": "application/json; charset=utf-8", ".svg": "image/svg+xml"}
        if ext in fixed:
            return fixed[ext]
        return mimetypes.guess_type(full)[0] or "application/octet-stream"

    # ---------------------------------------------------------- 링크 정보
    def _link_info(self, token):
        app = self.app
        s = app.settings.get()
        payload = auth.verify_upload_token(token, app.secret)
        code = payload["d"] if payload else None
        if not payload or code not in app.district_names:
            return self._json(410, {"ok": False, "status": "expired", "error": "LINK_EXPIRED",
                                    "message": msg_expired(s["upload_token_ttl_minutes"])})
        if app.store.is_cutoff(code):
            return self._json(429, {"ok": False, "status": "cutoff", "error": "DISTRICT_CUTOFF",
                                    "message": MSG_CUTOFF})
        self._json(200, {"ok": True, "status": "active", "district_code": code,
                         "district_name": app.district_names[code],
                         "expires_at": epoch_to_iso(payload["e"]),
                         "video_max_seconds": s["video_max_seconds"],
                         "single_upload_max_mb": s["single_upload_max_mb"],
                         "retention_hours": s["media_retention_hours"]})

    # ---------------------------------------------------------- 미디어
    def _media(self, item_id):
        if not self._api_guard():
            return
        item = self.app.store.get_active(item_id)
        gone = {"ok": False, "error": "MEDIA_GONE", "message": MSG_MEDIA_GONE}
        if not item:
            return self._json(410, gone)
        try:
            f = open(item["_path"], "rb")
        except OSError:
            return self._json(410, gone)
        with f:
            total = os.fstat(f.fileno()).st_size
            start, end, status = 0, total - 1, 200
            rng = self.headers.get("Range")
            m = _RANGE_RE.match(rng.strip()) if rng else None
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = min(int(m.group(2)), total - 1) if m.group(2) else total - 1
                else:
                    start = max(total - int(m.group(2)), 0)
                if start >= total or start > end:
                    return self._send(416, b"", "text/plain; charset=utf-8",
                                      [("Content-Range", "bytes */%d" % total)])
                status = 206
            length = end - start + 1 if total else 0
            self.send_response(status)
            self.send_header("Content-Type", item["mime_type"])
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Content-Disposition", "inline")
            if status == 206:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, total))
            self.end_headers()
            f.seek(start)
            left = length
            while left > 0:
                chunk = f.read(min(65536, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    # ---------------------------------------------------------- SSE
    def _stream(self, channel, district_code):
        app = self.app
        q = app.hub.subscribe(channel)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self._sse_write(format_event("connected", {
                "ok": True, "channel": "ops" if district_code is None else "unit",
                "district_code": district_code}))
            if channel == "ops":
                self._sse_write(format_event("unit_status", {"connected_units": app.hub.connected_units()}))
            while True:
                try:
                    msg = q.get(timeout=app.keepalive_sec)
                except Empty:
                    self._sse_write(": keepalive\n\n")
                    continue
                if msg is None:
                    break
                self._sse_write(format_event(msg[0], msg[1]))
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            app.hub.unsubscribe(channel, q)

    def _sse_write(self, text):
        self.wfile.write(text.encode("utf-8"))
        self.wfile.flush()

    # ---------------------------------------------------------- POST
    def _route_post(self, path):
        if path == "/api/login":
            return self._login()
        if path == "/api/logout":
            self._read_body(65536)
            return self._json(200, {"ok": True}, [self._cookie_header("", 0)])
        if path == "/api/links":
            return self._create_link()
        m = _UPLOAD_RE.match(path)
        if m:
            return self._upload(m.group(1))
        if path == "/api/ops/demo-expire":
            self._read_body(65536)
            if not self._api_guard(ops=True):
                return
            items = self.app.store.expire_all()
            data = {"purged_count": len(items), "reason": "demo_expire_24h"}
            self.app.hub.publish("ops", "all_expired", data)
            self.app.hub.publish_all_units("all_expired", data)
            return self._json(200, {"ok": True, "purged_count": len(items)})
        self._read_body(65536)
        self._not_found()

    def _json_body(self):
        raw = self._read_body(65536)
        if raw is None:
            return None
        try:
            obj = json.loads(raw.decode("utf-8") or "{}")
            return obj if isinstance(obj, dict) else None
        except ValueError:
            return None

    def _login(self):
        body = self._json_body()
        if body is None:
            return self._json(400, {"ok": False, "error": "BAD_REQUEST", "message": "JSON 본문이 필요합니다."})
        s = self.app.settings.get()
        if not auth.check_credentials(body.get("username"), body.get("password"), s):
            return self._json(401, {"ok": False, "error": "INVALID_CREDENTIALS", "message": MSG_LOGIN_FAIL})
        value = auth.make_session_value(s["admin_user"], self.app.secret, s["session_cookie_days"])
        self._json(200, {"ok": True, "username": s["admin_user"]},
                   [self._cookie_header(value, int(s["session_cookie_days"] * 86400))])

    def _create_link(self):
        body = self._json_body()  # caller_phone 은 읽지도, 저장하지도, 기록하지도 않는다
        if not self._api_guard(ops=True):
            return
        code = (body or {}).get("district_code")
        if code not in self.app.district_names:
            return self._json(400, {"ok": False, "error": "INVALID_DISTRICT",
                                    "message": "올바른 자치구 코드가 아닙니다."})
        ttl = self.app.settings.get()["upload_token_ttl_minutes"]
        token, exp = auth.make_upload_token(code, self.app.secret, ttl)
        self._json(201, {"ok": True, "token": token, "district_code": code,
                         "district_name": self.app.district_names[code],
                         "upload_path": "/u/" + token, "expires_at": epoch_to_iso(exp),
                         "ttl_minutes": ttl})

    # ---------------------------------------------------------- 업로드
    def _upload(self, token):
        app = self.app
        s = app.settings.get()
        max_bytes = int(s["single_upload_max_mb"] * MB)
        invalid = {"ok": False, "status": "invalid", "error": "INVALID_FILE",
                   "message": MSG_INVALID_FILE % s["single_upload_max_mb"]}
        body = self._read_body(max_bytes + MB)  # 멀티파트 오버헤드 여유 1MB

        payload = auth.verify_upload_token(token, app.secret)
        code = payload["d"] if payload else None
        if not payload or code not in app.district_names:
            return self._json(410, {"ok": False, "status": "expired", "error": "LINK_EXPIRED",
                                    "message": msg_expired(s["upload_token_ttl_minutes"], short=True)})
        cutoff = {"ok": False, "status": "cutoff", "error": "DISTRICT_CUTOFF", "message": MSG_CUTOFF}
        if app.store.is_cutoff(code):
            return self._json(429, cutoff)
        if body is None:
            return self._json(413, invalid)
        parts = parse_multipart(body, self.headers.get("Content-Type", ""))
        file_part = next((p for p in (parts or []) if p[0] == "file" and p[1] is not None), None)
        if not file_part or not file_part[2]:
            return self._json(400, invalid)
        _, filename, data = file_part
        if len(data) > max_bytes:
            return self._json(413, invalid)
        sniffed = sniff_media(data)
        if not sniffed:
            return self._json(400, invalid)
        kind, mime = sniffed
        name = clean_filename(filename)

        triage = triage_mock.analyze(name, kind)
        if not triage["is_relevant"]:
            return self._json(422, {"ok": False, "status": "blocked", "error": "IRRELEVANT_MEDIA",
                                    "message": MSG_BLOCKED})

        duration, trimmed = None, False
        if kind == "video":
            raw = next((p[2] for p in parts if p[0] == "duration_sec"), b"").decode("utf-8", "replace").strip()
            try:
                duration = float(raw) if raw else None
                if duration is not None and (duration < 0 or duration != duration):
                    duration = None
            except ValueError:
                duration = None
            data, trimmed, duration = maybe_trim_video(data, mime, duration, int(s["video_max_seconds"]))

        try:
            item = app.store.add_item(code, app.district_names[code], kind, mime, name,
                                      data, duration, trimmed, triage)
        except CutoffError:
            return self._json(429, cutoff)
        pub = app.store.public(item)
        event = {"item": pub}
        app.hub.publish("ops", "item_added", event)
        app.hub.publish("unit:" + code, "item_added", event)
        self._json(201, {"ok": True, "status": "delivered", "message": MSG_DELIVERED, "item": pub})

    # ---------------------------------------------------------- DELETE
    def _route_delete(self, path):
        m = _DELETE_RE.match(path)
        if not m:
            return self._not_found()
        if not self._api_guard(ops=True):
            return
        item = self.app.store.delete(m.group(1))
        if not item:
            return self._json(404, {"ok": False, "error": "NOT_FOUND", "message": "이미 삭제되었거나 없는 항목입니다."})
        self.app.broadcast_deleted(item, "manual_delete")
        self._json(200, {"ok": True, "item_id": item["item_id"], "reason": "manual_delete"})


def main():
    ap = argparse.ArgumentParser(description="현장사진 바로전송 서버")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=None)
    args = ap.parse_args()
    app = App(host=args.host, port=args.port)
    print("서버 시작: http://localhost:%d  (종료: Ctrl+C)" % app.port)
    try:
        app.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.stop()


if __name__ == "__main__":
    main()
