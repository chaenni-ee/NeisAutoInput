from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from neis_v4.ai.base import (
    COMMENT_MAX_CHARS,
    COMMENT_MIN_CHARS,
    AIProvider,
    build_prompt,
    comment_length,
    fix_comment_lengths,
    is_length_in_range,
)
from neis_v4.models import AchievementStandard, AppSettings, GenerationRequest, GenerationResult
from neis_v4.storage import Storage
from neis_v4.ui.ai_tab import AiTab, length_summary


def text_of(length: int) -> str:
    """가짜 평어: 원하는 글자 수의 문장을 만듭니다."""
    return ("가" * (length - 1)) + "."


def make_request(**overrides) -> GenerationRequest:
    values = dict(
        provider="OpenAI",
        model="test",
        standards=[AchievementStandard("[4국01-01]", "대화의 즐거움을 안다.")],
        student_count=3,
        sentence_count=3,
    )
    values.update(overrides)
    return GenerationRequest(**values)


class FakeProvider(AIProvider):
    name = "Fake"

    def __init__(self, replies: list[str]) -> None:
        self.replies = replies
        self.requests: list[GenerationRequest] = []

    def generate_comments(self, request: GenerationRequest) -> GenerationResult:
        self.requests.append(request)
        return GenerationResult(list(self.replies), "\n".join(self.replies))


class MemorySecrets:
    def get_api_key(self, provider: str) -> str:
        return ""

    def get_user_api_key(self, provider: str) -> str:
        return ""

    def uses_bundled_key(self, _provider: str) -> bool:
        return False

    def key_status_text(self, provider: str) -> str:
        return ""


class CommentLengthTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_target_is_130_to_140(self) -> None:
        self.assertEqual((COMMENT_MIN_CHARS, COMMENT_MAX_CHARS), (130, 140))

    def test_length_counts_spaces_but_not_edges(self) -> None:
        self.assertEqual(comment_length("  가 나.  "), 4)
        self.assertTrue(is_length_in_range(text_of(130)))
        self.assertTrue(is_length_in_range(text_of(140)))
        self.assertFalse(is_length_in_range(text_of(129)))
        self.assertFalse(is_length_in_range(text_of(141)))

    def test_prompt_asks_for_target_length(self) -> None:
        prompt = build_prompt(make_request())
        self.assertIn("공백 포함 130~140자", prompt)

    def test_length_fix_prompt_lists_only_given_lines_with_hints(self) -> None:
        prompt = build_prompt(make_request(student_count=2, length_fix_lines=[text_of(160), text_of(100)]))
        self.assertIn("현재 160자, 약 25자 줄이기", prompt)
        self.assertIn("현재 100자, 약 35자 늘리기", prompt)
        self.assertIn("정확히 2줄", prompt)
        self.assertNotIn("문장별 성취기준 배분 규칙", prompt)

    def test_fix_replaces_only_out_of_range_lines(self) -> None:
        original = GenerationResult([text_of(135), text_of(170), text_of(90)], "")
        provider = FakeProvider([text_of(138), text_of(132)])
        fixed = fix_comment_lengths(provider, make_request(), original)
        self.assertEqual([comment_length(c) for c in fixed.comments], [135, 138, 132])
        self.assertEqual(fixed.length_fixed, 2)
        self.assertEqual(provider.requests[0].student_count, 2)
        self.assertEqual(provider.requests[0].length_fix_lines, [text_of(170), text_of(90)])

    def test_fix_keeps_original_when_new_line_is_worse(self) -> None:
        original = GenerationResult([text_of(145)], "")
        fixed = fix_comment_lengths(FakeProvider([text_of(180)]), make_request(student_count=1), original)
        self.assertEqual(fixed.comments, [text_of(145)])
        self.assertEqual(fixed.length_fixed, 0)

    def test_fix_keeps_original_when_line_count_differs(self) -> None:
        original = GenerationResult([text_of(100), text_of(100)], "")
        fixed = fix_comment_lengths(FakeProvider([text_of(135)]), make_request(student_count=2), original)
        self.assertEqual(fixed.comments, original.comments)

    def test_fix_skips_request_when_all_in_range(self) -> None:
        provider = FakeProvider([])
        original = GenerationResult([text_of(130), text_of(140)], "")
        self.assertIs(fix_comment_lengths(provider, make_request(), original), original)
        self.assertEqual(provider.requests, [])

    def test_summary_shows_average_range_and_outside_lines(self) -> None:
        summary = length_summary([text_of(130), text_of(150), text_of(140)])
        self.assertIn("평균 140자", summary)
        self.assertIn("130~150자", summary)
        self.assertIn("범위 밖 1줄(2번)", summary)

    def test_tab_updates_summary_when_result_changes(self) -> None:
        tab = AiTab(Storage(), AppSettings(), MemorySecrets())
        tab.result.setPlainText(f"{text_of(135)}\n\n{text_of(100)}")
        # 빈 줄은 학생으로 세지 않으므로 두 번째 학생(2번)입니다.
        self.assertIn("범위 밖 1줄(2번)", tab.length_summary.text())
        tab.result.setPlainText("")
        self.assertEqual(tab.length_summary.text(), "")
        tab.close()


if __name__ == "__main__":
    unittest.main()
