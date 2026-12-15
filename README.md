# 현장사진 바로전송(가칭) — 백엔드 (담당 1)

Python 3.9 ~ 3.15 **표준 라이브러리만** 사용합니다. `pip install`, node, 외부 DB, API 키가 필요 없습니다.
(`ffmpeg`가 있으면 30초 초과 동영상을 앞 30초로 물리 트리밍하고, 없으면 원본을 저장한 채 `play_cap_sec: 30`으로 응답합니다.)

## 실행

```bash
python3 server.py                 # http://localhost:8000
python3 server.py --port 8080     # 포트 변경
```

- 기본 접속 계정: `admin` / `119119` (`config/settings.json`)
- `/ops`(상황실)는 `allowed_ops_ips`(기본 `127.0.0.1`, `::1`)에서만 접근됩니다. 기본 바인딩도 `127.0.0.1`입니다.
- `static/` 화면 파일이 아직 없으면 `200 OK` 플레이스홀더(`placeholder for <파일명>`)를 돌려줍니다. 화면 파일을 `static/`에 넣으면 즉시 그 파일이 서빙됩니다.

## 테스트

```bash
python3 -m unittest discover -s tests -v    # 7/7 OK 기대
```

임시 포트(`port=0`)와 임시 `runtime` 디렉터리를 사용하므로 실제 `runtime/`을 건드리지 않습니다.

## 설정 (`config/settings.json`) — 재시작 없이 반영

파일 수정시각을 매 요청마다 확인해 자동 재로드합니다.

| 키 | 기본값 | 설명 |
| --- | --- | --- |
| `district_cutoff_max_items` | 5 | 자치구별 활성 자료 건수 한도. 도달하면 `429 DISTRICT_CUTOFF` |
| `district_cutoff_max_mb` | 50 | 자치구별 활성 자료 총 용량 한도(MB) |
| `single_upload_max_mb` | 30 | 단일 파일 한도(MB). 초과 시 `413` |
| `video_max_seconds` | 30 | 동영상 재생 상한(초) |
| `upload_token_ttl_minutes` | 30 | 촬영 링크 유효시간 |
| `media_retention_hours` | 24 | 자료 보관시간. 30초마다 파기 스레드가 만료 항목 삭제 |
| `enforce_ops_ip_whitelist` / `allowed_ops_ips` | true / 로컬 | 상황실 IP 제한 |
| `session_cookie_name` / `session_cookie_days` | `fp119_session` / 30 | 로그인 쿠키 |

컷오프는 "업로드 직전에 활성 건수 ≥ 한도 **또는** 활성 총용량 ≥ 한도"이면 막습니다.

## 동작 메모

- 세션 시크릿은 `runtime/.session_secret`에 저장되어 서버를 재시작해도 로그인 쿠키가 유지됩니다.
- 자료는 `runtime/media/`에 저장되고 인덱스는 메모리에만 있습니다. 서버 시작 시 이전 실행의 잔존 파일은 삭제합니다.
- 신고자 전화번호(`caller_phone`)는 읽지도, 저장하지도, 기록하지도 않습니다.
- 업로드 검사 순서: 토큰(410) → 컷오프(429) → 용량(413) → 매직바이트(400) → 무관 판정(422).
- SSE: `GET /api/ops/stream`, `GET /api/unit/stream?district=<code>`. 15초마다 `: keepalive`를 보냅니다. `ops` 채널은 연결 직후와 지휘차 연결/해제 때마다 `unit_status`를 받습니다.

## 파일 구성

```
server.py            HTTP 라우팅, 멀티파트 파서, SSE, 정적 파일/플레이스홀더, TTL 파기 스레드
app/auth.py          세션 쿠키·업로드 토큰 HMAC 서명, IP 화이트리스트
app/store.py         메모리 항목 저장, 파일 저장, 컷오프, 삭제/만료
app/sse_hub.py       채널별 SSE 팬아웃
app/triage_mock.py   spam/무관/장난 차단 + 재난 한 줄 요약 Mock
config/*.json        설정, 서울 25개 자치구
tests/test_e2e.py    E2E 7종
```
