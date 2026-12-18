from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from neis_v4.ai.base import (
    AIProvider,
    FIX_CANDIDATES,
    build_prompt,
    comment_length,
    count_sentences,
    fix_comment_lengths,
    needs_fix,
    is_length_in_range,
)
from neis_v4.models import AI_CHARS_LIMIT, AchievementStandard, AppSettings, GenerationRequest, GenerationResult
from neis_v4.storage import Storage
from neis_v4.ui import ai_tab as ai_tab_module
from neis_v4.ui.ai_tab import AiTab, GenerationWorker, fit_message, gutter_labels, length_summary


def text_of(length: int) -> str:
    """가짜 평어: 원하는 글자 수의 문장을 만듭니다."""
    return ("가" * (length - 1)) + "."


def make_request(**overrides) -> GenerationRequest:
    values = dict(
        provider="OpenAI",
        model="test",
        standards=[AchievementStandard("[4국01-01]", "대화의 즐거움을 안다.")],
        student_count=3,
        sentence_count=1,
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
        provider = FakeProvider([text_of(180), text_of(205), text_of(150)])
        fixed = fix_comment_lengths(provider, make_request(min_chars=200, max_chars=220), original)
        self.assertEqual([comment_length(c) for c in fixed.comments], [205, 210])
        self.assertEqual(provider.requests[0].length_fix_lines, [text_of(135)])
        self.assertEqual(provider.requests[0].student_count, FIX_CANDIDATES)
        self.assertEqual(len(provider.requests), 1)

    def test_prompt_asks_for_target_length(self) -> None:
        prompt = build_prompt(make_request())
        self.assertIn("공백 포함 130~140자", prompt)

    def test_length_fix_prompt_lists_only_given_lines_with_hints(self) -> None:
        prompt = build_prompt(make_request(student_count=2, length_fix_lines=[text_of(160), text_of(100)]))
        self.assertIn("현재 160자 → 약 25자 줄이기", prompt)
        self.assertIn("현재 100자 → 약 35자 늘리기", prompt)
        self.assertIn("정확히 2줄", prompt)
        self.assertNotIn("문장별 성취기준 배분 규칙", prompt)

    def test_length_fix_prompt_asks_for_candidates_and_sentence_count(self) -> None:
        line = "가" * 60 + ". " + "나" * 60 + "."
        prompt = build_prompt(make_request(student_count=6, sentence_count=3, length_fix_lines=[line, text_of(100)]))
        self.assertIn("후보를 3개씩", prompt)
        self.assertIn("정확히 6줄", prompt)
        self.assertIn("현재 2문장 → 3문장으로 맞추기", prompt)
        self.assertIn("정확히 3문장", prompt)

    def test_prompt_gives_per_sentence_length(self) -> None:
        prompt = build_prompt(make_request(sentence_count=3, min_chars=200, max_chars=220))
        self.assertIn("한 문장은 약 70자", prompt)

    def test_count_sentences(self) -> None:
        self.assertEqual(count_sentences("발표함. 협력함. 3.5배를 계산함."), 3)
        self.assertEqual(count_sentences("마침표 없는 문장"), 1)
        self.assertEqual(count_sentences(""), 0)
        self.assertTrue(needs_fix("발표함. 협력함.", 1, 100, sentences=3))
        self.assertFalse(needs_fix("발표함. 협력함.", 1, 100, sentences=2))

    def test_fix_picks_best_candidate_for_each_line(self) -> None:
        original = GenerationResult([text_of(135), text_of(170), text_of(90)], "")
        provider = FakeProvider([text_of(150), text_of(138), text_of(160), text_of(100), text_of(132), text_of(120)])
        fixed = fix_comment_lengths(provider, make_request(), original)
        self.assertEqual([comment_length(c) for c in fixed.comments], [135, 138, 132])
        self.assertEqual(fixed.length_fixed, 2)
        self.assertEqual(provider.requests[0].student_count, 2 * FIX_CANDIDATES)
        self.assertEqual(provider.requests[0].length_fix_lines, [text_of(170), text_of(90)])

    def test_fix_tries_again_for_lines_still_out_of_range(self) -> None:
        class TwoRounds(FakeProvider):
            def generate_comments(self, request):
                self.requests.append(request)
                length = 110 if len(self.requests) == 1 else 136
                replies = [text_of(length)] * request.student_count
                return GenerationResult(replies, "")

        provider = TwoRounds([])
        fixed = fix_comment_lengths(provider, make_request(), GenerationResult([text_of(90)], ""))
        self.assertEqual([comment_length(c) for c in fixed.comments], [136])
        self.assertEqual(len(provider.requests), 2)
        self.assertEqual(provider.requests[1].length_fix_lines, [text_of(110)])

    def test_fix_keeps_first_round_when_second_round_fails(self) -> None:
        class FailSecond(FakeProvider):
            def generate_comments(self, request):
                self.requests.append(request)
                if len(self.requests) > 1:
                    raise RuntimeError("서버 오류")
                return GenerationResult([text_of(110)] * request.student_count, "")

        fixed = fix_comment_lengths(FailSecond([]), make_request(), GenerationResult([text_of(90)], ""))
        self.assertEqual([comment_length(c) for c in fixed.comments], [110])

    def test_fix_corrects_sentence_count(self) -> None:
        three = "가" * 40 + ". " + "나" * 40 + ". " + "다" * 50 + "."
        two = "가" * 60 + ". " + "나" * 72 + "."
        provider = FakeProvider([three, two, three])
        fixed = fix_comment_lengths(provider, make_request(sentence_count=2), GenerationResult([three], ""))
        self.assertEqual(fixed.comments, [two])

    def test_activity_requests_do_not_check_sentence_count(self) -> None:
        provider = FakeProvider([])
        original = GenerationResult(["가" * 60 + ". " + "나" * 72 + "."], "")
        request = make_request(sentence_count=3, activity_area="진로", activities=["진로 검사"])
        self.assertIs(fix_comment_lengths(provider, request, original), original)

    def test_fix_keeps_original_when_new_line_is_worse(self) -> None:
        original = GenerationResult([text_of(145)], "")
        fixed = fix_comment_lengths(FakeProvider([text_of(180)] * 3), make_request(student_count=1), original)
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


class KeySecrets(MemorySecrets):
    def get_api_key(self, provider: str) -> str:
        return "test-key"


def two_sentences(length: int) -> str:
    first = "가" * 40 + "."
    return first + " " + "나" * (length - len(first) - 2) + "."


class FitButtonTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.settings = AppSettings(ai_provider="OpenAI", ai_sentence_count=2)
        self.tab = AiTab(Storage(Path(self.folder.name)), self.settings, KeySecrets())
        self.tab.refresh_api_keys()

    def tearDown(self) -> None:
        self.tab.worker = None
        self.tab.close()
        self.folder.cleanup()

    def put_cursor_on_line(self, line: int) -> None:
        cursor = self.tab.result.textCursor()
        cursor.setPosition(len("\n".join(self.tab.result.toPlainText().split("\n")[:line])) + (1 if line else 0))
        self.tab.result.setTextCursor(cursor)

    def test_sentence_count_is_remembered(self) -> None:
        self.assertEqual(self.tab.sentence_count.value(), "2")
        self.tab.sentence_count.button("4").click()
        self.assertEqual(self.settings.ai_sentence_count, 4)
        self.assertEqual(self.tab.result.sentence_count, 4)
        storage = Storage(Path(self.folder.name))
        storage.save_settings(self.settings)
        self.assertEqual(storage.load_settings().ai_sentence_count, 4)
        storage.config_path.write_text(json.dumps({"ai_sentence_count": 9}), encoding="utf-8")
        self.assertEqual(storage.load_settings().ai_sentence_count, 3)

    def test_summary_lists_lines_with_wrong_sentence_count(self) -> None:
        self.tab.result.setPlainText(f"{two_sentences(135)}\n{text_of(135)}")
        self.assertIn("2문장이 아닌 줄 1개(2번)", self.tab.length_summary.text())

    def test_fit_does_nothing_when_line_already_fits(self) -> None:
        self.tab.result.setPlainText(two_sentences(135))
        self.put_cursor_on_line(0)
        with patch.object(ai_tab_module.QMessageBox, "information") as info, patch.object(GenerationWorker, "start"):
            self.tab._fit_selected()
        info.assert_called_once()
        self.assertIsNone(self.tab.worker)

    def test_fit_sends_only_selected_line_and_replaces_it(self) -> None:
        self.tab.result.setPlainText(f"{two_sentences(170)}\n{two_sentences(100)}\n{two_sentences(135)}")
        self.put_cursor_on_line(1)
        with patch.object(GenerationWorker, "start"):
            self.tab._fit_selected()
        request = self.tab.worker.request
        self.assertEqual(request.length_fix_lines, [two_sentences(100)])
        self.assertEqual((request.min_chars, request.max_chars, request.sentence_count), (130, 140, 2))
        self.tab.worker = None
        self.tab._on_generated(GenerationResult([two_sentences(136)], "", length_fixed=1))
        lines = self.tab.result.toPlainText().split("\n")
        self.assertEqual(lines, [two_sentences(170), two_sentences(136), two_sentences(135)])
        self.assertIn("1줄 중 1줄의 글자 수를 다듬었습니다", self.tab.status.text())

    def test_worker_fit_mode_returns_best_candidates(self) -> None:
        class Fake(FakeProvider):
            def __init__(self, _key):
                super().__init__([text_of(120), text_of(138), text_of(160)])

        request = make_request(student_count=1, length_fix_lines=[text_of(100)])
        worker = GenerationWorker(request, "key")
        results = []
        worker.succeeded.connect(results.append)
        with patch.object(ai_tab_module, "OpenAIProvider", Fake):
            worker.run()
        self.assertEqual([comment_length(c) for c in results[0].comments], [138])

    def test_gutter_shows_student_number_name_and_length(self) -> None:
        self.assertEqual(
            gutter_labels(3, "학생 3", text_of(135), 130, 140, None, rows=2),
            [("3번 학생 3", False), ("135자", False)],
        )
        self.assertEqual(gutter_labels(3, "학생 3", text_of(150), 130, 140, None, rows=1), [("3번 150자", True)])
        self.assertEqual(gutter_labels(4, "", text_of(135), 130, 140, None, rows=2)[0], ("4번", False))
        self.assertEqual(
            gutter_labels(1, "학생 1", text_of(135), 130, 140, 2, rows=3)[2], ("1문장", True)
        )
        self.assertEqual(
            gutter_labels(1, "학생 1", text_of(135), 130, 140, 2, rows=2)[1], ("135자·1문장", True)
        )

    def test_tab_gutter_reads_names_from_neis_table(self) -> None:
        self.tab.student_names = lambda: ["학생 1", "학생 2"]
        self.assertEqual(self.tab.result.student_names(), ["학생 1", "학생 2"])
        self.tab.student_names = None
        self.assertEqual(self.tab.result.student_names(), [])

    def test_fit_message_reports_lines_left(self) -> None:
        result = GenerationResult([text_of(135), text_of(100)], "", length_fixed=2)
        self.assertIn("아직 1줄은 목표 밖", fit_message(result, 130, 140))
        unchanged = GenerationResult([text_of(100)], "", length_fixed=0)
        self.assertIn("그대로 두었습니다", fit_message(unchanged, 130, 140))


if __name__ == "__main__":
    unittest.main()
