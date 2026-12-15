"""채널별 SSE 팬아웃 허브.

채널: "ops", "unit:<district_code>"
큐에는 (event, data) 튜플이 들어가며 None 은 종료 신호.
"""
import json
import queue
import threading

UNIT_PREFIX = "unit:"


def format_event(event, data):
    return "event: %s\ndata: %s\n\n" % (event, json.dumps(data, ensure_ascii=False))


class SSEHub:
    def __init__(self):
        self._lock = threading.Lock()
        self._subs = {}  # channel -> [Queue]

    def subscribe(self, channel):
        q = queue.Queue(maxsize=500)
        with self._lock:
            self._subs.setdefault(channel, []).append(q)
        if channel.startswith(UNIT_PREFIX):
            self._announce_units()
        return q

    def unsubscribe(self, channel, q):
        with self._lock:
            lst = self._subs.get(channel)
            if lst and q in lst:
                lst.remove(q)
            if lst is not None and not lst:
                del self._subs[channel]
        if channel.startswith(UNIT_PREFIX):
            self._announce_units()

    def publish(self, channel, event, data):
        with self._lock:
            targets = list(self._subs.get(channel, []))
        for q in targets:
            try:
                q.put_nowait((event, data))
            except queue.Full:
                pass  # 느린 클라이언트는 이벤트를 놓친다 (서버는 막히지 않음)

    def publish_all_units(self, event, data):
        for ch in self._unit_channels():
            self.publish(ch, event, data)

    def connected_units(self):
        return sorted(ch[len(UNIT_PREFIX):] for ch in self._unit_channels())

    def _unit_channels(self):
        with self._lock:
            return [ch for ch, lst in self._subs.items() if ch.startswith(UNIT_PREFIX) and lst]

    def _announce_units(self):
        self.publish("ops", "unit_status", {"connected_units": self.connected_units()})

    def close_all(self):
        with self._lock:
            all_q = [q for lst in self._subs.values() for q in lst]
        for q in all_q:
            try:
                q.put_nowait(None)
            except queue.Full:
                pass
