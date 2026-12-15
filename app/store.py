"""메모리 항목 저장소 + runtime/media 파일 관리.

신고자 전화번호는 어떤 형태로도 이 모듈에 전달·저장되지 않는다.
컷오프(건수/용량)·보관시간·단일파일 한도는 settings 를 매 호출마다 읽어 적용한다.
"""
import os
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
MB = 1024 * 1024

_EXT = {
    "image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif",
    "image/webp": ".webp", "image/heic": ".heic",
    "video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm",
}


def now_kst():
    return datetime.now(KST)


def iso(dt):
    return dt.isoformat(timespec="seconds")


def epoch_to_iso(ts):
    return iso(datetime.fromtimestamp(ts, KST))


class CutoffError(Exception):
    pass


class MediaStore:
    def __init__(self, media_dir, settings_getter):
        self.media_dir = media_dir
        self._settings = settings_getter
        self._items = {}  # item_id -> dict (내부 키는 '_' 접두)
        self._lock = threading.RLock()
        os.makedirs(media_dir, exist_ok=True)

    # ------------------------------------------------------------ 시작 정리
    def clear_orphans(self):
        """이전 실행에서 남은 파일 제거 (메모리 인덱스가 없으므로 접근 불가한 자료)."""
        for name in os.listdir(self.media_dir):
            path = os.path.join(self.media_dir, name)
            if os.path.isfile(path):
                try:
                    os.unlink(path)
                except OSError:
                    pass

    # ------------------------------------------------------------ 컷오프
    def usage(self, district_code):
        with self._lock:
            cnt, size = 0, 0
            for it in self._items.values():
                if it["status"] == "active" and it["district_code"] == district_code:
                    cnt += 1
                    size += it["size_bytes"]
            return cnt, size

    def _cutoff_locked(self, district_code):
        s = self._settings()
        cnt, size = self.usage(district_code)
        return cnt >= int(s["district_cutoff_max_items"]) or size >= s["district_cutoff_max_mb"] * MB

    def is_cutoff(self, district_code):
        with self._lock:
            return self._cutoff_locked(district_code)

    # ------------------------------------------------------------ 추가
    def add_item(self, district_code, district_name, media_kind, mime_type,
                 original_name, data, duration_sec, trimmed, triage):
        s = self._settings()
        with self._lock:
            if self._cutoff_locked(district_code):
                raise CutoffError()
            now = now_kst()
            item_id = "m_%s_%s" % (now.strftime("%Y%m%d"), secrets.token_hex(4))
            while item_id in self._items:
                item_id = "m_%s_%s" % (now.strftime("%Y%m%d"), secrets.token_hex(4))
            path = os.path.join(self.media_dir, item_id + _EXT.get(mime_type, ".bin"))
            with open(path, "wb") as f:
                f.write(data)
            expires = now + timedelta(hours=s["media_retention_hours"])
            item = {
                "item_id": item_id,
                "district_code": district_code,
                "district_name": district_name,
                "media_kind": media_kind,
                "mime_type": mime_type,
                "original_name": original_name,
                "size_bytes": len(data),
                "duration_sec": duration_sec,
                "play_cap_sec": int(s["video_max_seconds"]),
                "trimmed_to_30s": bool(trimmed),
                "media_url": "/api/media/" + item_id,
                "created_at": iso(now),
                "expires_at": iso(expires),
                "status": "active",
                "triage": triage,
                "_path": path,
                "_expires_ts": expires.timestamp(),
                "_created_ts": now.timestamp(),
            }
            self._items[item_id] = item
            return item

    @staticmethod
    def public(item):
        return {k: v for k, v in item.items() if not k.startswith("_")}

    # ------------------------------------------------------------ 조회
    def list_active(self, district_code=None):
        with self._lock:
            rows = [it for it in self._items.values()
                    if it["status"] == "active"
                    and (district_code is None or it["district_code"] == district_code)]
        rows.sort(key=lambda it: it["_created_ts"], reverse=True)
        return rows

    def get_active(self, item_id):
        with self._lock:
            it = self._items.get(item_id)
            return it if it and it["status"] == "active" else None

    # ------------------------------------------------------------ 삭제/만료
    def _remove_file(self, item):
        try:
            os.unlink(item["_path"])
        except FileNotFoundError:
            pass
        except OSError:
            pass

    def delete(self, item_id):
        with self._lock:
            it = self._items.get(item_id)
            if not it or it["status"] != "active":
                return None
            self._remove_file(it)
            it["status"] = "deleted"
            return it

    def expire_all(self):
        with self._lock:
            out = []
            for it in self._items.values():
                if it["status"] == "active":
                    self._remove_file(it)
                    it["status"] = "expired"
                    out.append(it)
            return out

    def purge_expired(self, now_ts=None):
        now_ts = time.time() if now_ts is None else now_ts
        with self._lock:
            out = []
            for it in self._items.values():
                if it["status"] == "active" and it["_expires_ts"] <= now_ts:
                    self._remove_file(it)
                    it["status"] = "expired"
                    out.append(it)
            return out
