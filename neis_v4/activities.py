"""창의적 체험활동(창체) 평어: 교육과정 운영계획 붙여넣기 해석, 활동 목록, 예시 문장 고르기."""
from __future__ import annotations

import re

AUTONOMY, CLUB, CAREER = "자율·자치", "동아리", "진로"
AREAS = (AUTONOMY, CLUB, CAREER)

# 영역별 기본값. 화면에서 영역마다 바꿀 수 있고 cc_work.json에 저장됩니다.
DEFAULT_MIN_CHARS = 250
DEFAULT_MAX_CHARS = 300
DEFAULT_PER_STUDENT = 3

# 운영계획 표의 '영역' 칸. 비고 칸의 '진로교육' 같은 말과 헷갈리지 않게 '…활동'까지 봅니다.
_AREA_PATTERN = re.compile(r"(자율\s*[·ㆍ.]?\s*자치\s*활동|자율\s*활동|동아리\s*활동|진로\s*활동)")
_WEEKDAYS = set("월화수목금토일")
_JUNK_CELL = re.compile(r'^(\d+|\d{1,2}\s*[./]\s*\d{1,2}|\d+\s*/\s*\d+|"?-"?|주|날\s*짜|요일|차시)$')
_LINE_HEAD = re.compile(r"^\s*\d+\s+\d{1,2}\s*[./]\s*\d{1,2}\s+[월화수목금토일]\s+")
_LINE_TAIL = re.compile(r'\s*(\d+\s*/\s*\d+|"-")\s*$')
# '실용 중국어 교육3', '우쿨렐레교실 12'처럼 끝 번호만 다른 활동은 하나로 합칩니다.
_TRAILING_NUMBER = re.compile(r"\s*\d+\s*$")


def area_of(text: str) -> str | None:
    match = _AREA_PATTERN.search(text)
    if not match:
        return None
    word = match.group(1)
    if word.startswith("자율"):
        return AUTONOMY
    if word.startswith("동아리"):
        return CLUB
    return CAREER


def _clean_activity(parts: list[str]) -> str:
    parts = [_TRAILING_NUMBER.sub("", " ".join(part.split())) for part in parts]
    parts = [part for part in parts if part]
    # 학습주제와 활동내용이 같으면 한 번만 씁니다.
    unique: list[str] = []
    for part in parts:
        if part not in unique:
            unique.append(part)
    return " - ".join(unique)


def _activity_from_cells(cells: list[str]) -> tuple[str, str] | None:
    """한글·엑셀 표를 복사한 줄(칸이 탭으로 나뉨): 영역 칸 앞의 학습주제·활동내용을 씁니다."""
    for index, cell in enumerate(cells):
        if _AREA_PATTERN.fullmatch(cell.strip()):
            area = area_of(cell)
            parts = [
                part.strip() for part in cells[:index]
                if part.strip() and not _JUNK_CELL.match(part.strip()) and part.strip() not in _WEEKDAYS
            ]
            activity = _clean_activity(parts)
            return (area, activity) if area and activity else None
    return None


def _activity_from_line(line: str) -> tuple[str, str] | None:
    """PDF에서 복사한 줄(칸이 공백으로 붙음): '주 날짜 요일'과 '차시'를 떼고 영역 앞 글을 씁니다."""
    match = _AREA_PATTERN.search(line)
    if not match:
        return None
    before = _LINE_TAIL.sub("", _LINE_HEAD.sub("", line[: match.start()]))
    activity = _clean_activity([before])
    area = area_of(match.group(1))
    return (area, activity) if area and activity else None


def parse_plan_text(text: str) -> dict[str, list[str]]:
    """운영계획의 창체 표를 복사한 글에서 영역별 활동 목록을 뽑습니다(순서 유지, 중복 제거)."""
    result: dict[str, list[str]] = {area: [] for area in AREAS}
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if not raw.strip():
            continue
        found = _activity_from_cells(raw.split("\t")) if "\t" in raw else None
        found = found or _activity_from_line(raw.replace("\t", " "))
        if found and found[1] not in result[found[0]]:
            result[found[0]].append(found[1])
    return result


def _grams(text: str) -> set[str]:
    compact = re.sub(r"[^0-9A-Za-z가-힣]", "", text)
    return {compact[index : index + 2] for index in range(len(compact) - 1)}


def example_lines(text: str) -> list[str]:
    """예시 문장 칸에서 평어 문장만 고릅니다(짧은 제목 줄은 뺍니다)."""
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return [line for line in lines if len(line) >= 20]


def pick_examples(text: str, activities: list[str], per_activity: int = 2, limit: int = 12) -> list[str]:
    """고른 활동과 낱말이 많이 겹치는 예시 문장을 활동마다 몇 개씩 고릅니다."""
    lines = example_lines(text)
    chosen: list[str] = []
    for activity in activities:
        grams = _grams(activity)
        if not grams:
            continue
        scored = sorted(
            ((len(grams & _grams(line)), index) for index, line in enumerate(lines)),
            key=lambda item: (-item[0], item[1]),
        )
        picked = 0
        for score, index in scored:
            if score < 2 or picked >= per_activity:
                break
            if lines[index] not in chosen:
                chosen.append(lines[index])
                picked += 1
        if len(chosen) >= limit:
            break
    return chosen[:limit]


def new_area_state() -> dict:
    return {
        "activities": [],
        "examples": "",
        "notes": [],
        "min_chars": DEFAULT_MIN_CHARS,
        "max_chars": DEFAULT_MAX_CHARS,
        "per_student": DEFAULT_PER_STUDENT,
    }


def normalize_work(raw: dict) -> dict[str, dict]:
    """저장 파일을 읽어 영역마다 빠진 값을 기본값으로 채웁니다."""
    work: dict[str, dict] = {}
    for area in AREAS:
        state = new_area_state()
        value = raw.get(area, {}) if isinstance(raw, dict) else {}
        if isinstance(value, dict):
            state["activities"] = [
                {"text": str(item.get("text", "")).strip(), "checked": bool(item.get("checked", True))}
                for item in value.get("activities", [])
                if isinstance(item, dict) and str(item.get("text", "")).strip()
            ]
            state["examples"] = str(value.get("examples", ""))
            state["notes"] = [str(note) for note in value.get("notes", [])] if isinstance(value.get("notes"), list) else []
            for key in ("min_chars", "max_chars", "per_student"):
                try:
                    state[key] = int(value.get(key, state[key]))
                except (TypeError, ValueError):
                    pass
            if not 30 <= state["min_chars"] <= state["max_chars"] <= 700:
                state["min_chars"], state["max_chars"] = DEFAULT_MIN_CHARS, DEFAULT_MAX_CHARS
            state["per_student"] = min(10, max(1, state["per_student"]))
        work[area] = state
    return work


def merge_activities(state: dict, activities: list[str]) -> int:
    """새 활동을 목록 끝에 (체크한 채로) 붙입니다. 이미 있는 활동은 건너뜁니다. 붙인 개수를 돌려줍니다."""
    existing = {item["text"] for item in state["activities"]}
    added = 0
    for activity in activities:
        if activity and activity not in existing:
            state["activities"].append({"text": activity, "checked": True})
            existing.add(activity)
            added += 1
    return added
