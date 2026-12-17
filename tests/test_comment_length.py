from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from neis_v4.ai.base import (
    AIProvider,
    build_prompt,
    comment_length,
    fix_comment_lengths,
    is_length_in_range,
)
from neis_v4.models import AI_CHARS_LIMIT, AchievementStandard, AppSettings, GenerationRequest, GenerationResult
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

    def test_default_target_is_130_to_140(self) -> None:
        settings = AppSettings()
        self.assertEqual((settings.ai_min_chars, settings.ai_max_chars), (130, 140))
        request = make_request()
        self.assertEqual((request.min_chars, request.max_chars), (130, 140))

    def test_length_counts_spaces_but_not_edges(self) -> None:
        self.assertEqual(comment_length("  가 나.  "), 4)
        self.assertTrue(is_length_in_range(text_of(130), 130, 140))
        self.assertTrue(is_length_in_range(text_of(140), 130, 140))
        self.assertFalse(is_length_in_range(text_of(129), 130, 140))
        self.assertFalse(is_length_in_range(text_of(141), 130, 140))

    def test_prompt_uses_custom_range(self) -> None:
        prompt = build_prompt(make_request(min_chars=200, max_chars=220))
        self.assertIn("공백 포함 200~220자", prompt)
        self.assertNotIn("130~140", prompt)

    def test_fix_uses_custom_range(self) -> None:
        original = GenerationResult([text_of(135), text_of(210)], "")
        provider = FakeProvider([text_of(205)])
        fixed = fix_comment_lengths(provider, make_request(min_chars=200, max_chars=220), original)
        self.assertEqual([comment_length(c) for c in fixed.comments], [205, 210])
        self.assertEqual(provider.requests[0].length_fix_lines, [text_of(135)])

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
        summary = length_summary([text_of(130), text_of(150), text_of(140)], 130, 140)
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

    def test_tab_range_inputs_update_settings_and_summary(self) -> None:
        settings = AppSettings()
        tab = AiTab(Storage(), settings, MemorySecrets())
        saved: list[tuple[int, int]] = []
        tab.settings_changed.connect(lambda: saved.append((settings.ai_min_chars, settings.ai_max_chars)))
        tab.result.setPlainText(text_of(205))
        self.assertIn("범위 밖 1줄", tab.length_summary.text())
        tab.max_chars.setValue(220)
        tab.min_chars.setValue(200)
        self.assertEqual((settings.ai_min_chars, settings.ai_max_chars), (200, 220))
        self.assertEqual(saved[-1], (200, 220))
        self.assertEqual((tab.result.min_chars, tab.result.max_chars), (200, 220))
        self.assertIn("목표 200~220자", tab.length_summary.text())
        self.assertNotIn("범위 밖", tab.length_summary.text())
        tab.close()

    def test_min_above_max_raises_max(self) -> None:
        settings = AppSettings()
        tab = AiTab(Storage(), settings, MemorySecrets())
        tab.min_chars.setValue(300)
        self.assertEqual((settings.ai_min_chars, settings.ai_max_chars), (300, 300))
        tab.max_chars.setValue(250)
        self.assertEqual((settings.ai_min_chars, settings.ai_max_chars), (250, 250))
        tab.close()

    def test_range_is_saved_and_bad_values_fall_back(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            storage = Storage(Path(folder))
            settings = AppSettings(ai_min_chars=180, ai_max_chars=200)
            storage.save_settings(settings)
            loaded = storage.load_settings()
            self.assertEqual((loaded.ai_min_chars, loaded.ai_max_chars), (180, 200))
            for low, high in ((150, 100), (0, 140), (130, AI_CHARS_LIMIT[1] + 1), ("abc", 140)):
                storage.config_path.write_text(
                    json.dumps({"ai_min_chars": low, "ai_max_chars": high}), encoding="utf-8"
                )
                loaded = storage.load_settings()
                self.assertEqual((loaded.ai_min_chars, loaded.ai_max_chars), (130, 140), (low, high))


if __name__ == "__main__":
    unittest.main()
