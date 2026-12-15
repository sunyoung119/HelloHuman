# 「현장사진 바로전송(가칭)」 3인 분업 병렬 개발 계획서 (`plan.md`)

## 1. 프로젝트 개요 및 시연 전제

- **목표**: `01_userflow.html`과 `02_system_diagram.html`(오후 회의 확정안)의 최소 웹 중계 구조를 3명이 각자 AI(LLM)로 독립 개발한 뒤, **코드 충돌 없이 파일 복사(또는 Git 병합)만으로 5분 안에 통합 시연**할 수 있게 설계한다.
- **시연 환경**: Mac 노트북 1대에서 `http://localhost:8000` 서버 1개를 실행하고, 브라우저 창 3개(**창 A: 신고자**, **창 B: 지휘차 공용폰**, **창 C: 상황실**)와 로컬에 저장한 샘플 사진·동영상으로 시연한다.
- **제로 의존성(Zero External Dependency)**:
  - 백엔드: **Python 3.9~3.15 표준 라이브러리만 사용** (`pip install` 외부 패키지 불필요, 외부 RDB·`node`·`ffmpeg` 필수 의존 없음; 단 `ffmpeg`가 설치된 PC면 앞 30초 물리 트리밍, 미설치 시 플레이어 `0~30초` 컷 폴백).
  - 프런트엔드: **빌드 과정 없는 순수 HTML / CSS / Vanilla JS** (`<canvas>` 이미지 압축 + `EventSource` SSE + `Service Worker / Notification API` + 인앱 도착 배너).
  - 외부 API 키 미사용: SMS 발송 시뮬레이터(링크 즉시 열기/복사), 재난 사진 AI 요약 Mock(파일명 `spam`/`무관`/`장난` 자동 차단 + 재난 한 줄 요약), `24시간 만료 즉시 실행` 스위치를 내장한다.
- **범위 제외**: MCP 서버(`02_1`), 타 소방서 재전송, 자치구 1:1 외 예외 처리, 통계 대시보드.

---

## 2. 3인 분업 절대 규칙 (무충돌 병합 원칙)

1. **파일 소유권 엄수 (Zero File Overlap)**: 각 담당자는 아래 표에서 본인에게 허락된 파일만 생성·수정하며, 다른 담당자의 파일은 절대 만들거나 건드리지 않는다.
2. **인터페이스 계약 일점일획 엄수**: 엔드포인트 경로, 쿠키 이름(`fp119_session`), JSON 키 이름, 에러 코드(`IRRELEVANT_MEDIA`, `DISTRICT_CUTOFF`, `LINK_EXPIRED`, `MEDIA_GONE`), SSE `event:` 이름을 임의로 바꾸지 않는다.
3. **병합 전 단독 동작 검증**:
   - **담당 1**: `static/` 화면 파일이 아직 없어도 `tests/test_e2e.py` 7종이 100% 통과해야 한다. (`server.py`는 `static/` 파일이 디스크에 있으면 서빙하고, 아직 없으면 간단한 `200 OK` 플레이스홀더 HTML을 반환)
   - **담당 2 · 담당 3**: 백엔드 서버가 아직 없어도 브라우저에서 `?mock=1`(및 `?mock=expired`, `?mock=cutoff`)로 열어 UI·압축·알림 배너·만료 화면을 먼저 검증한 뒤 합친다.

### 담당별 파일 소유권 및 프롬프트 매트릭스

| 담당 | 맡은 역할 | 생성·수정 허용 파일 (타 트랙 파일 수정 금지) | 단독 실행용 복붙 프롬프트 |
| :---: | :--- | :--- | :--- |
| **1번** | **백엔드 코어 + 자동 E2E 테스트** | `config/settings.json`, `config/districts.json`, `app/__init__.py`, `app/auth.py`, `app/triage_mock.py`, `app/store.py`, `app/sse_hub.py`, `server.py`, `tests/test_e2e.py`, `README.md` | [prompt_1_backend.md](file:///Users/temp/tmp_file/field-photo-proto/prompts/prompt_1_backend.md) |
| **2번** | **창 A: 신고자 무인증 업로드 화면** | `static/caller.html` *(단일 파일 내 `<style>`·`<script>` 완전 자립, `styles.css` 참조 금지)* | [prompt_2_caller_ui.md](file:///Users/temp/tmp_file/field-photo-proto/prompts/prompt_2_caller_ui.md) |
| **3번** | **창 B 지휘차 · 창 C 상황실 · 런처 · 로그인** | `static/styles.css`, `static/launcher.html`, `static/login.html`, `static/ops.html`, `static/unit.html`, `static/sw.js` | [prompt_3_ops_and_unit_ui.md](file:///Users/temp/tmp_file/field-photo-proto/prompts/prompt_3_ops_and_unit_ui.md) |

> *(참고: `runtime/media/`와 `runtime/.session_secret`은 서버 실행 시 자동 생성되는 런타임 폴더입니다.)*

---

## 3. 공통 고정 인터페이스 계약서 (3명 공통 준수)

### 3-1. 페이지 라우트 및 정적 서빙 규약
- `GET /` → `static/launcher.html` (무인증)
- `GET /login` → `static/login.html` (무인증, `?next=/ops` 또는 `?next=/unit` 지원)
- `GET /ops` → 상황실 IP 화이트리스트(`127.0.0.1`, `::1`) + 쿠키 `fp119_session` 검증. 미인증 시 `302 /login?next=/ops`, 인증 시 `static/ops.html`
- `GET /unit` → 쿠키 `fp119_session` 검증. 미인증 시 `302 /login?next=/unit`, 인증 시 `static/unit.html`
- `GET /u/<token>` → **무인증 `200 OK`로 항상 `static/caller.html` 서빙** (서버 HTML 템플릿 치환 없음. `caller.html`이 URL 경로 `/u/<token>`에서 토큰을 추출해 `GET /api/public/link-info/<token>` 호출)
- `GET /sw.js` → `static/sw.js` (`Content-Type: application/javascript; charset=utf-8`, `Service-Worker-Allowed: /`)
- `GET /static/<filename>` → `static/<filename>` (경로 이탈 차단, `.css`/`.js`/`.html` 적절한 MIME 반환)

### 3-2. 서울 25개 자치구 고정 목록 (`GET /api/districts` — 무인증)
응답 (`200 OK`):
```json
{
  "ok": true,
  "districts": [
    {"code": "jongno", "name": "종로구"},
    {"code": "jung", "name": "중구"},
    {"code": "yongsan", "name": "용산구"},
    {"code": "seongdong", "name": "성동구"},
    {"code": "gwangjin", "name": "광진구"},
    {"code": "dongdaemun", "name": "동대문구"},
    {"code": "jungnang", "name": "중랑구"},
    {"code": "seongbuk", "name": "성북구"},
    {"code": "gangbuk", "name": "강북구"},
    {"code": "dobong", "name": "도봉구"},
    {"code": "nowon", "name": "노원구"},
    {"code": "eunpyeong", "name": "은평구"},
    {"code": "seodaemun", "name": "서대문구"},
    {"code": "mapo", "name": "마포구"},
    {"code": "yangcheon", "name": "양천구"},
    {"code": "gangseo", "name": "강서구"},
    {"code": "guro", "name": "구로구"},
    {"code": "geumcheon", "name": "금천구"},
    {"code": "yeongdeungpo", "name": "영등포구"},
    {"code": "dongjak", "name": "동작구"},
    {"code": "gwanak", "name": "관악구"},
    {"code": "seocho", "name": "서초구"},
    {"code": "gangnam", "name": "강남구"},
    {"code": "songpa", "name": "송파구"},
    {"code": "gangdong", "name": "강동구"}
  ]
}
```
모든 화면의 기본 선택 자치구는 `"jongno"` (`"종로구"`)로 통일한다.

### 3-3. 표준 `MediaItem` JSON 객체 규격
```json
{
  "item_id": "m_20261215_a1b2c3d4",
  "district_code": "jongno",
  "district_name": "종로구",
  "media_kind": "photo",
  "mime_type": "image/jpeg",
  "original_name": "sample_fire.jpg",
  "size_bytes": 245120,
  "duration_sec": null,
  "play_cap_sec": 30,
  "trimmed_to_30s": false,
  "media_url": "/api/media/m_20261215_a1b2c3d4",
  "created_at": "2026-12-15T10:20:05+09:00",
  "expires_at": "2026-12-16T10:20:05+09:00",
  "status": "active",
  "triage": {
    "is_relevant": true,
    "one_line_summary": "2층 창문 화염·검은 연기 분출, 주변 요구조자 2명 식별",
    "visible_casualties": 2,
    "secondary_hazards": ["외벽 낙하물 위험", "인접 상가 연소 확대"],
    "dispatch_note": "구급차 추가 확인 및 접근 주의"
  }
}
```
(`media_kind`는 `"photo"` 또는 `"video"`.)

### 3-4. REST API 명세
1. **`POST /api/login`** (`application/json`)
   - 요청: `{"username": "admin", "password": "119119"}`
   - 응답 `200`: `{"ok": true, "username": "admin"}` + `Set-Cookie: fp119_session=<signed>; HttpOnly; Path=/; SameSite=Lax; Max-Age=2592000`
   - 응답 `401`: `{"ok": false, "error": "INVALID_CREDENTIALS", "message": "아이디 또는 비밀번호가 올바르지 않습니다."}`
2. **`POST /api/logout`**
   - 응답 `200`: `{"ok": true}` + `fp119_session` 만료 쿠키(`Max-Age=0`)
3. **`GET /api/session`**
   - 응답 `200`: `{"ok": true, "authenticated": true, "username": "admin"}` 또는 `{"ok": true, "authenticated": false, "username": null}`
4. **`POST /api/links`** (인증 + 상황실 IP 허용, `application/json`)
   - 요청: `{"district_code": "jongno", "caller_phone": "010-0000-0000"}` (`caller_phone` 선택, 검증·발송 시뮬레이션 후 즉시 폐기, 절대 저장 금지)
   - 응답 `201`: `{"ok": true, "token": "ut_...", "district_code": "jongno", "district_name": "종로구", "upload_path": "/u/ut_...", "expires_at": "<ISO8601>", "ttl_minutes": 30}`
5. **`GET /api/public/link-info/<token>`** (무인증)
   - 응답 `200`: `{"ok": true, "status": "active", "district_code": "jongno", "district_name": "종로구", "expires_at": "<ISO8601>", "video_max_seconds": 30, "single_upload_max_mb": 30, "retention_hours": 24}`
   - 응답 `410`: `{"ok": false, "status": "expired", "error": "LINK_EXPIRED", "message": "촬영 링크 유효시간(30분)이 만료되었거나 유효하지 않은 링크입니다."}`
   - 응답 `429`: `{"ok": false, "status": "cutoff", "error": "DISTRICT_CUTOFF", "message": "현장 출동대가 도착하여 추가 사진·영상 접수가 마감되었습니다."}`
6. **`POST /api/uploads/<token>`** (무인증, `multipart/form-data`: 필드 `file`, 선택 필드 `duration_sec`)
   - 응답 `201`: `{"ok": true, "status": "delivered", "message": "119 출동대와 상황실로 전달되었습니다.", "item": <MediaItem>}`
   - 응답 `422` (파일명에 `spam`, `무관`, `장난` 포함 시): `{"ok": false, "status": "blocked", "error": "IRRELEVANT_MEDIA", "message": "재난·화재 현장과 무관한 자료로 판별되어 지휘차 전달이 자동 차단되었습니다."}`
   - 응답 `429` (자치구 활성 5건 이상 또는 50MB 이상 도달 시): `{"ok": false, "status": "cutoff", "error": "DISTRICT_CUTOFF", "message": "현장 출동대가 도착하여 추가 사진·영상 접수가 마감되었습니다."}`
   - 응답 `410` (만료·변조 토큰): `{"ok": false, "status": "expired", "error": "LINK_EXPIRED", "message": "촬영 링크 유효시간(30분)이 만료되었습니다."}`
   - 응답 `400` / `413` (지원하지 않는 매직바이트 또는 30MB 초과): `{"ok": false, "status": "invalid", "error": "INVALID_FILE", "message": "사진 또는 동영상 파일(최대 30MB)만 전송할 수 있습니다."}`
7. **`GET /api/ops/items`** (인증 + 상황실 IP)
   - 응답 `200`: `{"ok": true, "items": [<MediaItem>, ...], "connected_units": ["jongno"]}`
8. **`GET /api/unit/items?district=<code>`** (인증)
   - 응답 `200`: `{"ok": true, "district_code": "jongno", "district_name": "종로구", "items": [<MediaItem>, ...]}`
9. **`GET /api/media/<item_id>`** (인증)
   - 활성 상태: `200 OK` 또는 `206 Partial Content` (`Range: bytes=start-end` 지원), `Accept-Ranges: bytes`, `Cache-Control: no-store, no-cache, must-revalidate`, `Pragma: no-cache`, `Content-Disposition: inline`
   - 삭제·만료 상태: `410 Gone` JSON `{"ok": false, "error": "MEDIA_GONE", "message": "24시간 보관 기한 경과(또는 상황실 조치)로 자동 삭제된 현장 자료입니다."}`
10. **`DELETE /api/ops/items/<item_id>`** (인증 + 상황실 IP)
    - 응답 `200`: `{"ok": true, "item_id": "<item_id>", "reason": "manual_delete"}`
11. **`POST /api/ops/demo-expire`** (인증 + 상황실 IP)
    - 응답 `200`: `{"ok": true, "purged_count": <int>}`

### 3-5. 실시간 SSE 이벤트 규격 (`text/event-stream`)
- 엔드포인트: `GET /api/ops/stream` (상황실), `GET /api/unit/stream?district=<code>` (지휘차)
- 반드시 **`event: <이름>\ndata: <JSON>\n\n`** 형식으로 송출하며, 프런트엔드는 `es.addEventListener("<이름>", ...)`로 수신한다:
  - `connected`: `{"ok": true, "channel": "ops" | "unit", "district_code": "jongno" | null}`
  - `item_added`: `{"item": <MediaItem>}`
  - `item_deleted`: `{"item_id": "m_...", "district_code": "jongno", "reason": "manual_delete" | "ttl_expired"}`
  - `all_expired`: `{"purged_count": 3, "reason": "demo_expire_24h"}`
  - `unit_status` (`ops` 채널 전용): `{"connected_units": ["jongno"]}`

---

## 4. 5분 통합 병합 및 시연 체크리스트

1. **파일 모으기 (병합 충돌 0건)**:
   - 작업 폴더 `/Users/temp/tmp_file/field-photo-proto` 안에 1번·2번·3번 담당자가 만든 파일들을 각자 경로 그대로 복사한다(서로 겹치는 파일이 0개이므로 덮어쓰기 충돌 없음).
   - 최종 폴더 구조 확인:
     - `server.py`, `app/*.py`, `config/*.json`, `tests/test_e2e.py`, `README.md` (1번)
     - `static/caller.html` (2번)
     - `static/styles.css`, `static/launcher.html`, `static/login.html`, `static/ops.html`, `static/unit.html`, `static/sw.js` (3번)
2. **통합 자동 테스트 실행**:
   ```bash
   cd /Users/temp/tmp_file/field-photo-proto
   python3 -m unittest discover -s tests -v
   ```
   (`7/7` 통과 확인)
3. **서버 기동 및 브라우저 3창 시연**:
   ```bash
   python3 server.py
   ```
   - `http://localhost:8000` 접속 → **창 C(`/ops`)**와 **창 B(`/unit`)** 나란히 띄우기 → `admin` / `119119` 로그인
   - 창 B 오른쪽 위 관할 구가 `종로구`인지 확인 후 `[알림 켜기]` 클릭
   - 런처의 `[신고자 화면 열기]` 클릭(실제 서비스에서는 위치확인 문자에 실려 가는 신고자 링크, 시연은 `종로구`로 접수) → `[미리 찍어놓은 사진 전송하기]`로 샘플 사진 선택 → `[119로 전송]`
   - 창 B 도착 팝업·AI 요약·미리보기 + 창 C 실시간 카드 동시 확인 후, 창 C의 `[24시간 만료 실행]` 버튼으로 자동 삭제 검증
