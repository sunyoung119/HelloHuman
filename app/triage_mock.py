"""재난 사진 AI 요약 Mock (외부 API 없음).

파일명에 spam / 무관 / 장난 (대소문자 무관) 이 있으면 is_relevant=False.
"""
import unicodedata
import zlib

IRRELEVANT_KEYWORDS = ("spam", "무관", "장난")

_SCENARIOS = [
    {
        "key": "fire",
        "one_line_summary": "2층 창문 화염·검은 연기 분출, 주변 요구조자 2명 식별",
        "visible_casualties": 2,
        "secondary_hazards": ["외벽 낙하물 위험", "인접 상가 연소 확대"],
        "dispatch_note": "구급차 추가 확인 및 접근 주의",
    },
    {
        "key": "smoke",
        "one_line_summary": "건물 지붕 인근 다량의 백색 연기 확인, 화점 미확인",
        "visible_casualties": 0,
        "secondary_hazards": ["시야 불량", "연기 확산에 따른 인근 대피 필요"],
        "dispatch_note": "화점 확인 후 방수 위치 선정",
    },
    {
        "key": "traffic",
        "one_line_summary": "교차로 승용차 2대 충돌, 1대 전복, 부상자 1명 도로 위 확인",
        "visible_casualties": 1,
        "secondary_hazards": ["연료 누출 가능성", "후속 차량 2차 추돌 위험"],
        "dispatch_note": "교통 통제 요청 및 구급차 우선 배치",
    },
    {
        "key": "collapse",
        "one_line_summary": "건물 외벽 일부 붕괴, 잔해 도로 적치",
        "visible_casualties": 0,
        "secondary_hazards": ["추가 붕괴 위험", "가스 배관 파손 가능성"],
        "dispatch_note": "구조대 및 가스 차단 요원 동반 접근",
    },
    {
        "key": "flood",
        "one_line_summary": "지하 주차장 입구 침수, 차량 일부 잠김",
        "visible_casualties": 0,
        "secondary_hazards": ["감전 위험", "추가 수위 상승"],
        "dispatch_note": "배수 장비 확보 및 지하 진입 전 전원 차단 확인",
    },
]

_HINTS = (
    (("fire", "화재", "불"), "fire"),
    (("smoke", "연기"), "smoke"),
    (("crash", "traffic", "교통", "사고"), "traffic"),
    (("collapse", "붕괴"), "collapse"),
    (("flood", "침수"), "flood"),
)


def _norm(name):
    return unicodedata.normalize("NFC", name or "").lower()


def is_irrelevant_name(filename):
    name = _norm(filename)
    return any(k in name for k in IRRELEVANT_KEYWORDS)


def analyze(filename, media_kind="photo"):
    """triage 객체(MediaItem.triage 형식)를 반환한다."""
    if is_irrelevant_name(filename):
        return {
            "is_relevant": False,
            "one_line_summary": "재난·화재 현장과 무관한 자료로 판별됨",
            "visible_casualties": 0,
            "secondary_hazards": [],
            "dispatch_note": "전달 차단",
        }
    name = _norm(filename)
    chosen = None
    for words, key in _HINTS:
        if any(w in name for w in words):
            chosen = next(s for s in _SCENARIOS if s["key"] == key)
            break
    if chosen is None:
        chosen = _SCENARIOS[zlib.crc32(name.encode("utf-8")) % len(_SCENARIOS)]
    summary = chosen["one_line_summary"]
    if media_kind == "video":
        summary = "[영상] " + summary
    return {
        "is_relevant": True,
        "one_line_summary": summary,
        "visible_casualties": chosen["visible_casualties"],
        "secondary_hazards": list(chosen["secondary_hazards"]),
        "dispatch_note": chosen["dispatch_note"],
    }
