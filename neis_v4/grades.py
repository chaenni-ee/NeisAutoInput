"""교과 평어의 학생별 평가 결과(잘함·보통·노력요함)를 다룹니다.

학생마다 '잘함' 영역의 성취기준만 골라 쓰게 합니다. 잘함 영역이 없으면 보통, 보통도 없으면 노력요함 영역을 씁니다.
"""
from __future__ import annotations

from neis_v4.models import AchievementStandard, StudentFocus

GOOD, NORMAL, EFFORT = "잘함", "보통", "노력요함"
GRADE_LEVELS = (GOOD, NORMAL, EFFORT)
NO_DOMAIN = "영역 없음"

# 엑셀·NEIS에서 붙여 넣을 때 알아보는 표기입니다. 공백은 지우고 비교합니다.
_ALIASES = {
    GOOD: {"잘함", "잘", "상", "◎", "A", "a"},
    NORMAL: {"보통", "보", "중", "○", "B", "b"},
    EFFORT: {"노력요함", "노력", "노", "하", "△", "C", "c"},
}

# 학생 번호(1부터) → {영역: 평가 결과}. 잘함은 기본값이라 저장하지 않습니다.
StudentGrades = dict[int, dict[str, str]]


def normalize_grade(text: str) -> str | None:
    token = "".join(str(text).split())
    for level, aliases in _ALIASES.items():
        if token in aliases:
            return level
    return None


def domains_of(standards: list[AchievementStandard]) -> list[str]:
    """선택한 성취기준의 영역 이름을 처음 나온 순서대로 돌려줍니다."""
    domains: list[str] = []
    for standard in standards:
        domain = standard.domain or NO_DOMAIN
        if domain not in domains:
            domains.append(domain)
    return domains


def focus_for(grades: dict[str, str], domains: list[str]) -> StudentFocus:
    """학생 1명이 쓸 영역: 잘함 영역 → 없으면 보통 영역 → 없으면 노력요함 영역."""
    for level in GRADE_LEVELS:
        chosen = [domain for domain in domains if grades.get(domain, GOOD) == level]
        if chosen:
            return StudentFocus(level, chosen)
    return StudentFocus(GOOD, list(domains))


def build_student_focus(
    grades: StudentGrades, numbers: list[int], domains: list[str]
) -> list[StudentFocus]:
    """학생 번호 순서대로 쓸 영역을 만듭니다. 모두 잘함이면 빈 목록(기존과 같은 생성)을 돌려줍니다."""
    focus = [focus_for(grades.get(number, {}), domains) for number in numbers]
    if all(item.level == GOOD and item.domains == domains for item in focus):
        return []
    return focus


def students_with_lower_grades(grades: StudentGrades, count: int, domains: list[str]) -> list[int]:
    """선택한 영역 중 잘함이 아닌 결과가 있는 학생 번호."""
    return [
        number for number in range(1, count + 1)
        if any(grades.get(number, {}).get(domain, GOOD) != GOOD for domain in domains)
    ]


def parse_grade_table(text: str) -> list[list[str | None]]:
    """엑셀에서 복사한 표(탭으로 구분)를 평가 결과 표로 바꿉니다.

    - 평가 결과가 하나도 없는 줄(제목 줄 등)은 건너뜁니다.
    - 모든 줄의 첫 칸이 평가 결과가 아니면(학생 이름·번호 칸) 그 칸을 뺍니다.
    - 알아보지 못한 칸은 None입니다.
    """
    rows = [line.split("\t") for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    rows = [row for row in rows if any(normalize_grade(cell) for cell in row)]
    while rows and all(len(row) > 1 and normalize_grade(row[0]) is None for row in rows):
        rows = [row[1:] for row in rows]
    return [[normalize_grade(cell) for cell in row] for row in rows]
