"""세션 쿠키 / 업로드 토큰 서명·검증, Ops IP 화이트리스트."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time


def load_or_create_secret(runtime_dir):
    """runtime/.session_secret 을 읽고, 없으면 생성해서 재사용한다."""
    os.makedirs(runtime_dir, exist_ok=True)
    path = os.path.join(runtime_dir, ".session_secret")
    try:
        with open(path, "r", encoding="utf-8") as f:
            value = f.read().strip()
        if value:
            return value.encode("utf-8")
    except OSError:
        pass
    value = secrets.token_hex(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(value)
    return value.encode("utf-8")


def _b64e(raw):
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text):
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def _sig(secret, message):
    return hmac.new(secret, message.encode("utf-8"), hashlib.sha256).hexdigest()


# ---------------------------------------------------------------- 세션
def make_session_value(username, secret, days):
    exp = int(time.time()) + int(days * 86400)
    body = "%s.%d" % (_b64e(username.encode("utf-8")), exp)
    return "%s.%s" % (body, _sig(secret, "session:" + body))


def verify_session_value(value, secret):
    """유효하면 username, 아니면 None."""
    if not value or value.count(".") != 2:
        return None
    name_b64, exp_s, sig = value.split(".")
    body = "%s.%s" % (name_b64, exp_s)
    if not hmac.compare_digest(sig, _sig(secret, "session:" + body)):
        return None
    try:
        if int(exp_s) < time.time():
            return None
        return _b64d(name_b64).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None


def parse_cookie(header, name):
    if not header:
        return None
    for part in header.split(";"):
        key, _, val = part.strip().partition("=")
        if key == name:
            return val
    return None


def check_credentials(username, password, settings):
    ok_user = hmac.compare_digest(str(username or ""), str(settings["admin_user"]))
    ok_pass = hmac.compare_digest(str(password or ""), str(settings["admin_pass"]))
    return ok_user and ok_pass


# ---------------------------------------------------------------- 업로드 토큰
def make_upload_token(district_code, secret, ttl_minutes):
    exp = int(time.time()) + int(ttl_minutes * 60)
    payload = {"d": district_code, "e": exp, "n": secrets.token_hex(4)}
    body = _b64e(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    return "ut_%s.%s" % (body, _sig(secret, "upload:" + body)[:32]), exp


def verify_upload_token(token, secret):
    """유효하면 {'d':구코드,'e':만료epoch}, 만료·변조면 None."""
    if not token or not token.startswith("ut_") or token.count(".") != 1:
        return None
    body, sig = token[3:].split(".")
    if not hmac.compare_digest(sig, _sig(secret, "upload:" + body)[:32]):
        return None
    try:
        payload = json.loads(_b64d(body).decode("utf-8"))
        if int(payload["e"]) < time.time():
            return None
        return payload
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        return None


# ---------------------------------------------------------------- IP
def ip_allowed(ip, settings):
    if not settings.get("enforce_ops_ip_whitelist", True):
        return True
    ip = (ip or "").strip()
    if ip.startswith("::ffff:"):
        ip = ip[7:]
    return ip in settings.get("allowed_ops_ips", [])
