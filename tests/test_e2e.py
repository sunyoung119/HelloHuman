"""E2E 테스트 7종 (표준 라이브러리 unittest).

실행:  python3 -m unittest discover -s tests -v
서버를 임시 포트(port=0)·임시 runtime 디렉터리로 띄우므로 실제 runtime/ 은 건드리지 않는다.
컷오프 한도는 config/settings.json 값을 읽어 사용하므로 값을 바꿔도 테스트가 유효하다.
"""
import http.client
import json
import os
import queue
import shutil
import socket
import sys
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import server  # noqa: E402
from app import auth  # noqa: E402

with open(os.path.join(ROOT, "config", "settings.json"), encoding="utf-8") as _f:
    SETTINGS = json.load(_f)
COOKIE = SETTINGS["session_cookie_name"]

JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x01" * 600 + b"\xff\xd9"
MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x02" * 800


def multipart(filename, content, fields=None):
    boundary = "----fp119testboundary"
    out = b""
    for k, v in (fields or {}).items():
        out += ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (boundary, k, v)).encode()
    out += ("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\n"
            "Content-Type: application/octet-stream\r\n\r\n" % (boundary, filename)).encode("utf-8")
    out += content + b"\r\n--%s--\r\n" % boundary.encode()
    return out, "multipart/form-data; boundary=" + boundary


class SSEClient:
    def __init__(self, port, path, cookie):
        self.conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        self.conn.request("GET", path, headers={"Cookie": "%s=%s" % (COOKIE, cookie)})
        self.resp = self.conn.getresponse()
        self.status = self.resp.status
        self.headers = {k.lower(): v for k, v in self.resp.getheaders()}
        self.events = queue.Queue()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        ev, data = None, []
        try:
            while True:
                line = self.resp.readline()
                if not line:
                    break
                line = line.decode("utf-8").rstrip("\r\n")
                if line == "":
                    if ev:
                        self.events.put((ev, json.loads("\n".join(data))))
                    ev, data = None, []
                elif line.startswith(":"):
                    continue
                elif line.startswith("event:"):
                    ev = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].strip())
        except Exception:
            pass

    def wait_for(self, name, timeout=5, pred=None):
        """name 이벤트를 기다린다 (그 전의 다른 이벤트는 버림). 없으면 queue.Empty."""
        import time
        end = time.time() + timeout
        while True:
            ev, data = self.events.get(timeout=max(end - time.time(), 0.01))
            if ev == name and (pred is None or pred(data)):
                return data

    def close(self):
        try:
            self.conn.sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        self.conn.close()


class E2ETest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = tempfile.mkdtemp(prefix="fp119_rt_")
        cls.app = server.App(port=0, runtime_dir=cls.runtime, keepalive_sec=1)
        cls.app.start()
        cls.port = cls.app.port
        cls.media_dir = os.path.join(cls.runtime, "media")
        cls.cookie = None
        cls.item_ids = []

    @classmethod
    def tearDownClass(cls):
        cls.app.stop()
        shutil.rmtree(cls.runtime, ignore_errors=True)

    # ---------------------------------------------------------- helpers
    def req(self, method, path, body=None, headers=None, cookie=None):
        h = dict(headers or {})
        if cookie:
            h["Cookie"] = "%s=%s" % (COOKIE, cookie)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, path, body=body, headers=h)
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r, data

    def jreq(self, method, path, obj=None, cookie=None):
        body = json.dumps(obj).encode() if obj is not None else None
        r, data = self.req(method, path, body, {"Content-Type": "application/json"}, cookie)
        return r, json.loads(data.decode("utf-8")) if data else None

    def login(self):
        if not E2ETest.cookie:
            r, j = self.jreq("POST", "/api/login",
                             {"username": SETTINGS["admin_user"], "password": SETTINGS["admin_pass"]})
            self.assertEqual(r.status, 200, j)
            E2ETest.cookie = r.getheader("Set-Cookie").split(";")[0].split("=", 1)[1]
        return E2ETest.cookie

    def new_link(self, code="jongno"):
        r, j = self.jreq("POST", "/api/links", {"district_code": code}, self.login())
        self.assertEqual(r.status, 201, j)
        return j["token"]

    def upload(self, token, filename, content, fields=None):
        body, ctype = multipart(filename, content, fields)
        r, data = self.req("POST", "/api/uploads/" + token, body, {"Content-Type": ctype})
        return r, json.loads(data.decode("utf-8"))

    def media_files(self):
        return [f for f in os.listdir(self.media_dir) if os.path.isfile(os.path.join(self.media_dir, f))]

    # ---------------------------------------------------------- 1
    def test_1_auth_and_long_cookie(self):
        for path in ("/ops", "/unit"):
            r, _ = self.req("GET", path)
            self.assertEqual(r.status, 302)
            self.assertEqual(r.getheader("Location"), "/login?next=" + path)
        r, j = self.jreq("GET", "/api/media/m_20260101_deadbeef")
        self.assertEqual(r.status, 401)
        r, j = self.jreq("GET", "/api/ops/items")
        self.assertEqual(r.status, 401)

        r, j = self.jreq("POST", "/api/login", {"username": "admin", "password": "wrong"})
        self.assertEqual(r.status, 401)
        self.assertEqual(j["error"], "INVALID_CREDENTIALS")

        r, j = self.jreq("POST", "/api/login", {"username": SETTINGS["admin_user"],
                                                "password": SETTINGS["admin_pass"]})
        self.assertEqual(r.status, 200)
        sc = r.getheader("Set-Cookie")
        self.assertIn(COOKIE + "=", sc)
        self.assertIn("Max-Age=2592000", sc)
        self.assertIn("HttpOnly", sc)
        self.assertIn("SameSite=Lax", sc)
        self.assertIn("Path=/", sc)
        E2ETest.cookie = sc.split(";")[0].split("=", 1)[1]

        r, j = self.jreq("GET", "/api/session", cookie=self.cookie)
        self.assertTrue(j["authenticated"])
        self.assertEqual(j["username"], "admin")
        r, _ = self.req("GET", "/ops", cookie=self.cookie)
        self.assertEqual(r.status, 200)
        r, _ = self.req("GET", "/unit", cookie=self.cookie)
        self.assertEqual(r.status, 200)
        # 재시작 후에도 쿠키 유지: 동일 runtime 의 시크릿이 그대로 재사용되는가
        again = auth.load_or_create_secret(self.runtime)
        self.assertEqual(auth.verify_session_value(self.cookie, again), "admin")
        # 자치구 목록
        r, j = self.jreq("GET", "/api/districts")
        self.assertEqual(len(j["districts"]), 25)

    # ---------------------------------------------------------- 2
    def test_2_link_and_phone_not_stored(self):
        phone = "010-9999-8888"
        r, j = self.jreq("POST", "/api/links", {"district_code": "jongno", "caller_phone": phone}, self.login())
        self.assertEqual(r.status, 201)
        self.assertEqual(j["district_name"], "종로구")
        self.assertEqual(j["ttl_minutes"], SETTINGS["upload_token_ttl_minutes"])
        self.assertEqual(j["upload_path"], "/u/" + j["token"])
        self.assertNotIn(phone, json.dumps(j))
        r, info = self.jreq("GET", "/api/public/link-info/" + j["token"])
        self.assertEqual(r.status, 200)
        self.assertEqual(info["district_code"], "jongno")
        r, _ = self.req("GET", "/u/" + j["token"])
        self.assertEqual(r.status, 200)
        r, bad = self.jreq("GET", "/api/public/link-info/ut_forged.abc")
        self.assertEqual(r.status, 410)
        self.assertEqual(bad["error"], "LINK_EXPIRED")
        r, _ = self.req("GET", "/u/ut_forged.abc")
        self.assertEqual(r.status, 200)  # 껍데기는 항상 200

        digits = phone.replace("-", "")
        for base, _, files in os.walk(self.runtime):
            for fn in files:
                with open(os.path.join(base, fn), "rb") as f:
                    blob = f.read()
                self.assertNotIn(phone.encode(), blob)
                self.assertNotIn(digits.encode(), blob)
        dump = repr(self.app.store.__dict__) + repr(self.app.hub.__dict__)
        self.assertNotIn(phone, dump)
        self.assertNotIn(digits, dump)

    # ---------------------------------------------------------- 3
    def test_3_upload_and_sse_isolation(self):
        c = self.login()
        ops = SSEClient(self.port, "/api/ops/stream", c)
        jongno = SSEClient(self.port, "/api/unit/stream?district=jongno", c)
        gangnam = SSEClient(self.port, "/api/unit/stream?district=gangnam", c)
        try:
            for cl in (ops, jongno, gangnam):
                self.assertEqual(cl.status, 200)
                self.assertTrue(cl.headers["content-type"].startswith("text/event-stream"))
                self.assertEqual(cl.headers["cache-control"], "no-cache")
                self.assertEqual(cl.headers["x-accel-buffering"], "no")
            self.assertEqual(ops.wait_for("connected")["channel"], "ops")
            self.assertEqual(jongno.wait_for("connected")["district_code"], "jongno")
            gangnam.wait_for("connected")
            st = ops.wait_for("unit_status", pred=lambda d: "jongno" in d["connected_units"]
                              and "gangnam" in d["connected_units"])
            self.assertIn("jongno", st["connected_units"])

            token = self.new_link("jongno")
            r, j = self.upload(token, "sample_fire.jpg", JPEG)
            self.assertEqual(r.status, 201, j)
            self.assertEqual(j["status"], "delivered")
            item = j["item"]
            self.assertEqual(item["media_kind"], "photo")
            self.assertEqual(item["mime_type"], "image/jpeg")
            self.assertEqual(item["district_code"], "jongno")
            self.assertTrue(item["triage"]["is_relevant"])
            self.assertTrue(item["triage"]["one_line_summary"])
            self.assertEqual(item["media_url"], "/api/media/" + item["item_id"])
            E2ETest.item_ids.append(item["item_id"])

            self.assertEqual(ops.wait_for("item_added")["item"]["item_id"], item["item_id"])
            self.assertEqual(jongno.wait_for("item_added")["item"]["item_id"], item["item_id"])

            r, j = self.upload(token, "clip.mp4", MP4, {"duration_sec": "12.5"})
            self.assertEqual(r.status, 201, j)
            self.assertEqual(j["item"]["media_kind"], "video")
            self.assertEqual(j["item"]["play_cap_sec"], 30)
            self.assertEqual(j["item"]["duration_sec"], 12.5)
            E2ETest.item_ids.append(j["item"]["item_id"])
            self.assertEqual(ops.wait_for("item_added")["item"]["media_kind"], "video")
            self.assertEqual(jongno.wait_for("item_added")["item"]["media_kind"], "video")

            with self.assertRaises(queue.Empty):  # 타 구 1:1 격리
                gangnam.wait_for("item_added", timeout=1.5)

            r, lst = self.jreq("GET", "/api/unit/items?district=jongno", cookie=c)
            self.assertEqual(len(lst["items"]), 2)
            r, lst = self.jreq("GET", "/api/unit/items?district=gangnam", cookie=c)
            self.assertEqual(lst["items"], [])
            r, lst = self.jreq("GET", "/api/ops/items", cookie=c)
            self.assertEqual(len(lst["items"]), 2)
            self.assertIn("jongno", lst["connected_units"])
        finally:
            for cl in (ops, jongno, gangnam):
                cl.close()

    # ---------------------------------------------------------- 4
    def test_4_media_headers_and_range(self):
        item_id = self.item_ids[0]
        r, data = self.req("GET", "/api/media/" + item_id, cookie=self.cookie)
        self.assertEqual(r.status, 200)
        self.assertEqual(data, JPEG)
        self.assertEqual(r.getheader("Cache-Control"), "no-store, no-cache, must-revalidate")
        self.assertEqual(r.getheader("Pragma"), "no-cache")
        self.assertEqual(r.getheader("Content-Disposition"), "inline")
        self.assertEqual(r.getheader("Accept-Ranges"), "bytes")
        r, data = self.req("GET", "/api/media/" + item_id, headers={"Range": "bytes=0-31"}, cookie=self.cookie)
        self.assertEqual(r.status, 206)
        self.assertEqual(data, JPEG[:32])
        self.assertEqual(r.getheader("Content-Range"), "bytes 0-31/%d" % len(JPEG))
        self.assertIn("no-store", r.getheader("Cache-Control"))
        r, data = self.req("GET", "/api/media/" + item_id, headers={"Range": "bytes=10-"}, cookie=self.cookie)
        self.assertEqual(r.status, 206)
        self.assertEqual(data, JPEG[10:])

    # ---------------------------------------------------------- 5
    def test_5_irrelevant_blocked(self):
        token = self.new_link("jongno")
        before = sorted(self.media_files())
        c = self.cookie
        ops = SSEClient(self.port, "/api/ops/stream", c)
        try:
            ops.wait_for("connected")
            for name in ("spam_test.jpg", "SPAM.jpg", "무관한사진.jpg", "장난.jpg"):
                r, j = self.upload(token, name, JPEG)
                self.assertEqual(r.status, 422, name)
                self.assertEqual(j["error"], "IRRELEVANT_MEDIA")
                self.assertEqual(j["status"], "blocked")
            with self.assertRaises(queue.Empty):
                ops.wait_for("item_added", timeout=1)
        finally:
            ops.close()
        self.assertEqual(sorted(self.media_files()), before)
        # 파일 검증: 가짜 매직바이트 → 400, 한도 초과 → 413
        r, j = self.upload(token, "fake.jpg", b"not an image at all")
        self.assertEqual((r.status, j["error"]), (400, "INVALID_FILE"))
        big = b"\xff\xd8\xff" + b"0" * int(SETTINGS["single_upload_max_mb"] * 1024 * 1024)
        r, j = self.upload(token, "big.jpg", big)
        self.assertEqual((r.status, j["error"]), (413, "INVALID_FILE"))
        self.assertEqual(sorted(self.media_files()), before)

    # ---------------------------------------------------------- 6
    def test_6_district_cutoff(self):
        max_items = int(SETTINGS["district_cutoff_max_items"])
        token = self.new_link("jongno")
        r, lst = self.jreq("GET", "/api/unit/items?district=jongno", cookie=self.cookie)
        count = len(lst["items"])
        while count < max_items:
            r, j = self.upload(token, "scene_%d.jpg" % count, JPEG)
            self.assertEqual(r.status, 201, j)
            count += 1
        r, j = self.upload(token, "one_more.jpg", JPEG)
        self.assertEqual(r.status, 429)
        self.assertEqual(j["error"], "DISTRICT_CUTOFF")
        r, info = self.jreq("GET", "/api/public/link-info/" + token)
        self.assertEqual(r.status, 429)
        self.assertEqual(info["status"], "cutoff")
        self.assertEqual(info["error"], "DISTRICT_CUTOFF")
        # 다른 구는 영향 없음
        other = self.new_link("gangnam")
        r, _ = self.jreq("GET", "/api/public/link-info/" + other)
        self.assertEqual(r.status, 200)

    # ---------------------------------------------------------- 7
    def test_7_demo_expire(self):
        c = self.cookie
        self.assertGreater(len(self.media_files()), 0)
        ops = SSEClient(self.port, "/api/ops/stream", c)
        unit = SSEClient(self.port, "/api/unit/stream?district=jongno", c)
        try:
            ops.wait_for("connected")
            unit.wait_for("connected")
            r, j = self.jreq("POST", "/api/ops/demo-expire", {}, c)
            self.assertEqual(r.status, 200)
            self.assertGreaterEqual(j["purged_count"], 1)
            ev = ops.wait_for("all_expired")
            self.assertEqual(ev["reason"], "demo_expire_24h")
            self.assertEqual(ev["purged_count"], j["purged_count"])
            self.assertEqual(unit.wait_for("all_expired")["purged_count"], j["purged_count"])
        finally:
            ops.close()
            unit.close()
        self.assertEqual(self.media_files(), [])
        r, j = self.jreq("GET", "/api/media/" + self.item_ids[0], cookie=c)
        self.assertEqual(r.status, 410)
        self.assertEqual(j["error"], "MEDIA_GONE")
        r, lst = self.jreq("GET", "/api/ops/items", cookie=c)
        self.assertEqual(lst["items"], [])
        # 컷오프도 해제되어 다시 접수 가능
        token = self.new_link("jongno")
        r, _ = self.jreq("GET", "/api/public/link-info/" + token)
        self.assertEqual(r.status, 200)


if __name__ == "__main__":
    unittest.main()
