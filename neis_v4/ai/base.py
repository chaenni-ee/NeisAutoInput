from __future__ import annotations

import re
import time
from abc import ABC, abstractmethod
from dataclasses import replace

from neis_v4.models import GenerationRequest, GenerationResult


# 응답이 없을 때 무한정 기다리지 않도록 요청 1회당 최대 대기 시간(초)을 둡니다.
# AI 평어는 학생 전체를 한 번에 받으므로 학생 수가 많아도 넉넉하게 둡니다.
REQUEST_TIMEOUT_SECONDS = 300


def comment_length(text: str) -> int:
    """공백 포함 글자 수. NEIS 입력 표의 글자 수와 같은 방식으로 셉니다."""
    return len(text.strip())


def is_length_in_range(text: str, min_chars: int, max_chars: int) -> bool:
    return min_chars <= comment_length(text) <= max_chars


def _distance_from_range(text: str, min_chars: int, max_chars: int) -> int:
    length = comment_length(text)
    if length < min_chars:
        return min_chars - length
    return max(0, length - max_chars)


_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def count_sentences(text: str) -> int:
    """마침표(.!?) 뒤에 띄어쓰기가 오는 곳을 문장의 끝으로 보고 문장 수를 셉니다."""
    return len([part for part in _SENTENCE_END.split(text.strip()) if part.strip()])


def sentence_target(request: GenerationRequest) -> int | None:
    """문장 수를 맞춰야 하는 요청이면 그 수를, 아니면 None을 돌려줍니다. 창체 평어는 문장 수를 정하지 않습니다."""
    if request.activity_area or request.sentence_count < 1:
        return None
    return request.sentence_count


def per_sentence_chars(request: GenerationRequest) -> int:
    """목표 글자 수를 문장 수로 나눈 한 문장의 대략적인 길이. AI는 전체 길이보다 문장 길이를 더 잘 맞춥니다."""
    return round((request.min_chars + request.max_chars) / 2 / max(1, request.sentence_count))


def needs_fix(text: str, low: int, high: int, sentences: int | None = None) -> bool:
    """글자 수가 범위 밖이거나 문장 수가 다르면 True입니다."""
    if not is_length_in_range(text, low, high):
        return True
    return bool(sentences) and count_sentences(text) != sentences


class AIProviderError(RuntimeError):
    pass


# 다시 시도는 이 프로그램이 한 곳(call_with_retry)에서만 합니다. AI 회사 라이브러리의 자동 재시도는 끕니다.
# 둘 다 켜 두면 재시도가 곱으로 늘어(최대 9번) 응답이 없을 때 15분 넘게 기다릴 수 있었습니다.
SDK_MAX_RETRIES = 0
_TRANSIENT_STATUS = {429, 500, 502, 503, 504, 529}
_TRANSIENT_TEXT = re.compile(
    r"\b(?:429|50[0234]|529)\b|unavailable|high demand|rate limit|temporarily|overloaded"
)


def is_transient_error(exc: Exception) -> bool:
    """잠깐 기다리면 풀리는 오류(서버 혼잡·요청 한도)인지 봅니다.

    시간 초과는 다시 시도하지 않습니다. 이미 5분을 기다렸으므로 또 기다리게 하지 않고 바로 알립니다.
    """
    status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if isinstance(status, int):
        return status in _TRANSIENT_STATUS
    return bool(_TRANSIENT_TEXT.search(str(exc).lower()))


def call_with_retry(call, on_retry=None, sleep=time.sleep, attempts: int = 3):
    """서버 혼잡이면 1.2초, 2.4초 쉬었다가 최대 3번까지 시도합니다."""
    for attempt in range(attempts):
        try:
            return call()
        except Exception as exc:
            if attempt >= attempts - 1 or not is_transient_error(exc):
                raise
            if on_retry:
                on_retry(attempt + 1, attempts - 1)
            sleep(1.2 * (2**attempt))


def describe_error(exc: Exception) -> str:
    """자주 나는 AI 오류를 쉬운 한국어로 안내합니다.

    원문을 뒤에 붙여 두어야 행동발달 탭의 자동 재시도(429·503·timeout 등 글자 검사)가 계속 동작합니다.
    """
    original = str(exc).strip() or type(exc).__name__
    status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    lower = original.lower()
    kind = type(exc).__name__.lower()
    if status in (401, 403) or "api key" in lower and any(
        word in lower for word in ("invalid", "incorrect", "not valid", "expired")
    ):
        hint = "API 키가 거절되었습니다. 환경 설정 > API 키 관리에서 키가 맞는지, 사용 기간이 끝나지 않았는지 확인하세요."
    elif status == 429 or any(word in lower for word in ("rate limit", "quota", "resource_exhausted")):
        hint = "요청이 많거나 사용 한도를 넘었습니다. 1분쯤 뒤에 다시 시도하세요."
    elif "timeout" in kind or "timed out" in lower:
        hint = "응답이 너무 오래 걸려 멈췄습니다. 학생 수를 줄이거나 잠시 뒤에 다시 시도하세요."
    elif "connect" in kind or "certificate" in lower or "ssl" in lower:
        hint = (
            "AI 서버에 연결하지 못했습니다. 인터넷 연결을 확인하고, 학교망이라면 "
            "환경 설정의 'Windows 인증서 저장소 사용'을 켠 뒤 다시 실행해 보세요."
        )
    elif status in (500, 502, 503, 504, 529) or any(
        word in lower for word in ("overloaded", "unavailable", "high demand")
    ):
        hint = "AI 서버가 잠시 바쁩니다. 잠시 뒤에 다시 시도하세요."
    else:
        return original
    if len(original) > 300:
        original = original[:300] + "…"
    return f"{hint}\n(원문: {original})"


class AIProvider(ABC):
    name: str

    @abstractmethod
    def generate_comments(self, request: GenerationRequest) -> GenerationResult:
        raise NotImplementedError


def append_custom_prompt(prompt: str, custom_prompt: str) -> str:
    custom = custom_prompt.strip()
    if not custom:
        return prompt
    return (
        f"{prompt}\n\n"
        "# 사용자 추가 지시\n"
        "아래 지시는 기존 작성 규칙, 출력 형식, 안전 규칙과 충돌하지 않는 범위에서만 반영하십시오.\n"
        f"{custom}"
    )


def build_length_fix_prompt(request: GenerationRequest, repair_text: str = "") -> str:
    """목표 글자 수·문장 수를 벗어난 평어만 다시 다듬게 하는 지시문입니다.

    AI는 글자 수를 정확히 세지 못하므로 평어마다 길이가 조금씩 다른 후보를 여러 개 받고,
    프로그램이 직접 세어서 가장 잘 맞는 후보를 고릅니다(fix_comment_lengths).
    """
    low, high = request.min_chars, request.max_chars
    target = (low + high) // 2
    sentences = sentence_target(request)
    count = len(request.length_fix_lines)
    per_line = max(1, request.student_count // max(count, 1))
    lines = []
    for number, line in enumerate(request.length_fix_lines, 1):
        length = comment_length(line)
        hints = []
        if sentences:
            current = count_sentences(line)
            if current == sentences:
                hints.append(f"{sentences}문장 유지")
            else:
                hints.append(f"현재 {current}문장 → {sentences}문장으로 맞추기")
        if length > high:
            hints.append(f"현재 {length}자 → 약 {length - target}자 줄이기")
        elif length < low:
            hints.append(f"현재 {length}자 → 약 {target - length}자 늘리기")
        else:
            hints.append(f"현재 {length}자 → 글자 수는 비슷하게 유지")
        lines.append(f"{number}. [{', '.join(hints)}] {line.strip()}")
    repair = ""
    if repair_text:
        repair = f"""
# 보정 지시
아래 이전 출력은 줄 수가 맞지 않았습니다. 반드시 {request.student_count}줄만 다시 작성하십시오.
이전 출력:
{repair_text}
"""
    if per_line > 1:
        task = (
            f"아래 {count}개의 평어를 각각 공백 포함 {low}~{high}자(목표 약 {target}자)로 고쳐 쓰되, "
            f"평어 하나마다 길이가 조금씩 다른 후보를 {per_line}개씩 쓰십시오. "
            f"후보는 목표 범위의 짧은 쪽, 가운데, 긴 쪽에 고르게 걸치게 하십시오."
        )
        order = (
            f"1번 평어의 후보 {per_line}줄, 그다음 2번 평어의 후보 {per_line}줄처럼 입력 순서대로 "
            f"한 줄에 후보 하나씩, 정확히 {request.student_count}줄만 출력하십시오."
        )
    else:
        task = f"아래 {count}개의 평어를 각각 공백 포함 {low}~{high}자(목표 약 {target}자)로 고쳐 쓰십시오."
        order = f"입력 순서대로 한 줄에 평어 하나씩, 정확히 {request.student_count}줄만 출력하십시오."
    if sentences:
        keep = f"내용, 성취기준, 명사형 종결 어미('~함', '~음', '~임' 등)는 유지하고, 문장 수는 정확히 {sentences}문장으로 쓰십시오."
        sentence_rule = "6. 문장이 많으면 두 문장을 자연스럽게 합치고, 적으면 한 문장을 둘로 나누십시오.\n"
    else:
        keep = "내용, 문장 수, 활동 이름, 명사형 종결 어미('~함', '~음', '~임' 등)는 그대로 유지하십시오."
        sentence_rule = ""
    prompt = f"""
# 역할
당신은 초등학교 생활기록부 평어의 분량을 다듬는 교사 보조 전문가입니다.

# 작업
{task}
대괄호 안의 안내는 현재 글자 수·문장 수와 고칠 방향입니다. 출력에는 넣지 마십시오.

# 고칠 평어
{chr(10).join(lines)}
{repair}

# 규칙
1. {order}
2. {keep}
3. 길면 덜 중요한 수식어를 덜어 내고, 짧으면 활동의 구체적인 모습이나 그 의미를 보태십시오.
4. 모든 문장은 마침표(.)로 끝내십시오.
5. 번호, 불릿, 마크다운, 대괄호 안내, 빈 줄을 출력하지 마십시오.
{sentence_rule}""".strip()
    return append_custom_prompt(prompt, request.custom_prompt)


_LEVEL_GUIDE = {
    "보통": "보통 · 참여 태도와 성장 가능성 중심으로 긍정적으로",
    "노력요함": "노력요함 · 노력하는 모습과 앞으로의 성장 중심으로 긍정적으로",
}


def build_focus_section(request: GenerationRequest) -> str:
    """학생별로 쓸 영역을 알려 주는 부분. 학생별 평가 결과를 쓰지 않으면 빈 문자열입니다."""
    if not request.student_focus:
        return ""
    lines = []
    for number, focus in enumerate(request.student_focus, 1):
        line = f"- 학생 {number}: {', '.join(focus.domains)}"
        if focus.level in _LEVEL_GUIDE:
            line += f" ({_LEVEL_GUIDE[focus.level]})"
        lines.append(line)
    return f"""
# 학생별 반영 영역
출력의 n번째 줄은 아래 '학생 n'의 평어입니다. 각 학생은 적힌 영역의 성취기준만 사용하고, 적히지 않은 영역의 성취기준은 그 학생에게 쓰지 마십시오.
괄호 안내가 있는 학생은 그 안내에 맞게 쓰되, '잘함', '보통', '노력요함' 같은 평가 결과 단어와 부족함을 드러내는 표현은 쓰지 마십시오.
쓸 수 있는 성취기준이 문장 수보다 적으면 같은 성취기준을 다른 학습 활동이나 관점으로 나누어 쓰십시오.
아래 '문장별 성취기준 배분 규칙'의 '선택한 성취기준'은 그 학생이 쓸 수 있는 영역의 성취기준을 뜻합니다.
{chr(10).join(lines)}
"""


_AREA_GUIDE = {
    "자율·자치": "학급·학교 공동체 활동, 안전·예방 교육, 민주시민 활동에서 드러난 참여 태도, 배려, 책임감, 실천 의지",
    "동아리": "동아리 활동에서 익힌 기능과 흥미, 꾸준한 연습, 친구와의 협력, 발표나 작품으로 드러난 성장",
    "진로": "자기 이해, 직업 세계 이해, 진로 탐색과 설계 활동에서 드러난 흥미, 강점 발견, 꿈을 위한 다짐과 실천",
}


def build_activity_prompt(request: GenerationRequest, repair_text: str = "") -> str:
    """창의적 체험활동(자율·자치/동아리/진로) 특기사항 지시문입니다."""
    area = request.activity_area
    count = request.student_count
    per_student = max(1, min(request.activities_per_student, len(request.activities) or 1))
    activities = "\n".join(f"{index}. {activity}" for index, activity in enumerate(request.activities, 1))
    notes = [
        f"- 학생 {number}: {note.strip()}"
        for number, note in enumerate(request.student_notes, 1)
        if note.strip()
    ]
    notes_section = ""
    if notes:
        notes_section = (
            "\n# 학생별 메모\n출력의 n번째 줄은 '학생 n'의 평어입니다. 메모가 있는 학생은 그 내용을 자연스럽게 반영하십시오.\n"
            + "\n".join(notes)
            + "\n"
        )
    examples_section = ""
    if request.examples:
        examples_section = (
            "\n# 말투 참고 예시 (그대로 베끼지 말고 문장 구조와 표현을 바꾸어 쓰십시오)\n"
            + "\n".join(f"- {line}" for line in request.examples)
            + "\n"
        )
    previous = ""
    if request.previous_outputs:
        previous = (
            "\n# 이미 생성된 문장\n"
            + "\n".join(request.previous_outputs[-20:])
            + "\n위 문장과 표현·구조가 겹치지 않게 작성하십시오.\n"
        )
    repair = ""
    if repair_text:
        repair = f"""
# 보정 지시
아래 이전 출력은 줄 수가 맞지 않았습니다. 반드시 {count}줄만 다시 작성하십시오.
이전 출력:
{repair_text}
"""
    prompt = f"""
# 역할
당신은 초등학교 생활기록부 창의적 체험활동 '{area}활동' 특기사항을 작성하는 교사 보조 전문가입니다.

# 입력
- 학생 수: {count}명
- 학생 1인당 반영할 활동 수: {per_student}개
- 학생 1인당 글자 수: 공백 포함 {request.min_chars}~{request.max_chars}자
- 이 학교에서 실제로 한 활동 목록:
{activities}
{notes_section}{examples_section}{previous}{repair}
# 작성 규칙
1. 각 학생은 한 줄로만 출력하고, 전체 출력은 정확히 {count}줄이어야 합니다.
2. 학생마다 활동 목록에서 {per_student}개를 골라 쓰되, 학생끼리 활동 조합과 순서가 되도록 겹치지 않게 고르게 나누십시오.
3. 활동마다 '○○에 참여하여 ~함.'처럼 활동 이름과 그 활동에서 보인 구체적인 모습, 배우거나 느낀 점을 함께 쓰십시오.
4. 이 영역에서는 {_AREA_GUIDE.get(area, "활동에서 드러난 참여 태도와 성장")}이 드러나게 쓰십시오.
5. 종결 어미는 '~함', '~음', '~임', '~보임', '~다짐함' 등 명사형으로 끝내고, 모든 문장은 마침표(.)로 끝내십시오.
6. 각 줄은 공백 포함 {request.min_chars}~{request.max_chars}자로 쓰고 모든 학생의 분량을 비슷하게 맞추십시오.
7. 활동 목록과 메모에 없는 활동, 직책, 수상, 날짜, 사건을 지어내지 마십시오.
8. 학생 이름, 주어, 번호, 불릿, 마크다운, 빈 줄을 출력하지 마십시오.
9. 과장이나 부정적인 표현 없이 긍정적이고 객관적인 관찰 기록으로 쓰십시오.
""".strip()
    return append_custom_prompt(prompt, request.custom_prompt)


def build_prompt(request: GenerationRequest, repair_text: str = "") -> str:
    if request.length_fix_lines:
        return build_length_fix_prompt(request, repair_text)
    if request.activity_area:
        return build_activity_prompt(request, repair_text)
    standards = []
    for standard in request.standards:
        domain = f"[{standard.domain}] " if standard.domain else ""
        line = f"- {domain}{standard.code} {standard.description}"
        if standard.explanation and "해설 없음" not in standard.explanation:
            line += f"\n  해설: {standard.explanation}"
        standards.append(line)

    previous = ""
    if request.previous_outputs:
        previous = (
            "\n# 이미 생성된 문장\n"
            + "\n".join(request.previous_outputs[-20:])
            + "\n위 문장과 표현·구조가 겹치지 않게 작성하십시오."
        )

    repair = ""
    if repair_text:
        repair = f"""
# 보정 지시
아래 이전 출력은 줄 수가 맞지 않았습니다. 반드시 {request.student_count}줄만 다시 작성하십시오.
이전 출력:
{repair_text}
"""

    prompt = f"""
# 역할
당신은 초등학교 생활기록부 교과 학습 발달 상황을 작성하는 교사 보조 전문가입니다.

# 입력
- 학생 수: {request.student_count}명
- 학생 1인당 문장 수: {request.sentence_count}개
- 학생 1인당 글자 수: 공백 포함 {request.min_chars}~{request.max_chars}자
- 성취기준:
{chr(10).join(standards)}
{build_focus_section(request)}{previous}
{repair}

# 작성 규칙
1. 각 학생은 한 줄로만 출력하십시오.
2. 전체 출력은 정확히 {request.student_count}줄이어야 합니다.
3. 각 줄은 {request.sentence_count}개의 문장을 자연스럽게 이어 쓴 한 문단이어야 합니다.
4. 종결 어미는 반드시 '~함', '~음', '~임', '~보임', '~갖춤' 등 명사형으로 끝내십시오.
5. 부정적 표현보다 성장 가능성, 태도, 성취를 중심으로 작성하십시오.
6. 학생별 표현, 문장 구조, 서술어가 반복되지 않도록 다양하게 작성하십시오.
7. 번호, 불릿, 마크다운, 학생 라벨, 빈 줄을 출력하지 마십시오.
8. 모든 문장은 마침표(.)로 끝내십시오. 문장과 문장을 쉼표(,)로 이어 붙이지 말고 마침표로 나누십시오.
9. 성취기준과 관련된 학습 활동에서 드러난 구체적인 모습과 그 의미를 함께 담아 쓰십시오.
10. 각 줄은 공백 포함 {request.min_chars}~{request.max_chars}자로 작성하고, 모든 학생의 분량을 비슷하게 맞추십시오. 한 문장은 약 {per_sentence_chars(request)}자 안팎으로 쓰십시오.

# 문장별 성취기준 배분 규칙
1. 한 학생의 한 문장은 하나의 주요 성취기준을 중심으로 작성하십시오.
2. 선택한 성취기준 수가 학생 1인당 문장 수보다 많으면, 학생별로 성취기준을 무작위로 골라 문장 수만큼만 반영하십시오.
3. 선택한 성취기준 수와 학생 1인당 문장 수가 같으면, 각 문장에 서로 다른 성취기준을 하나씩 반영하십시오.
4. 학생 1인당 문장 수가 선택한 성취기준 수보다 많으면, 한 성취기준을 여러 문장에 사용할 수 있으나 가능한 한 고르게 순환 배분하십시오.
5. 학생 1인당 문장 수가 1개이면 각 줄은 정확히 1개 문장만 작성하고, 선택한 성취기준 중 하나만 중심으로 삼으십시오.
""".strip()
    return append_custom_prompt(prompt, request.custom_prompt)


# 글자 수 보정 때 평어 하나마다 받을 후보 수와 최대 반복 횟수
FIX_CANDIDATES = 3
FIX_ROUNDS = 2


def fix_comment_lengths(
    provider: "AIProvider",
    request: GenerationRequest,
    result: GenerationResult,
    rounds: int = FIX_ROUNDS,
) -> GenerationResult:
    """목표 글자 수·문장 수를 벗어난 평어만 모아 AI에게 다시 다듬게 합니다.

    AI는 글자 수를 정확히 세지 못해서 한 번 지시로는 학생마다 길이가 들쭉날쭉합니다.
    그래서 평어마다 후보를 여러 개 받아 프로그램이 직접 세어 가장 잘 맞는 것을 고르고,
    그래도 벗어난 평어는 최대 rounds번까지 다시 시도합니다.
    원래 평어보다 나은 후보가 없으면 원래 평어를 그대로 둡니다.
    """
    low, high = request.min_chars, request.max_chars
    sentences = sentence_target(request)

    def score(text: str) -> tuple[int, int]:
        wrong_sentences = abs(count_sentences(text) - sentences) if sentences else 0
        return (wrong_sentences, _distance_from_range(text, low, high))

    comments = list(result.comments)
    changed: set[int] = set()
    for attempt in range(rounds):
        indices = [index for index, comment in enumerate(comments) if needs_fix(comment, low, high, sentences)]
        if not indices:
            break
        fix_request = replace(
            request,
            student_count=len(indices) * FIX_CANDIDATES,
            previous_outputs=[],
            length_fix_lines=[comments[index] for index in indices],
        )
        try:
            fixed = provider.generate_comments(fix_request)
        except Exception:
            if attempt == 0:
                raise
            break  # 두 번째 시도가 실패해도 첫 번째로 고친 결과는 살립니다.
        if len(fixed.comments) != fix_request.student_count:
            break
        for slot, index in enumerate(indices):
            options = fixed.comments[slot * FIX_CANDIDATES:(slot + 1) * FIX_CANDIDATES]
            best = min(options, key=score)
            if score(best) < score(comments[index]):
                comments[index] = best
                changed.add(index)
    if not changed:
        return result
    return replace(result, comments=comments, length_fixed=len(changed))


_LIST_MARKER = re.compile(r"^\s*(?:[-*•]|\d+[.)](?!\d))\s*")


def parse_comments(text: str) -> list[str]:
    """Split AI output into one comment per line, dropping '-', '1.', '2)' markers."""
    comments = (_LIST_MARKER.sub("", line).strip() for line in text.splitlines())
    return [comment for comment in comments if comment]
