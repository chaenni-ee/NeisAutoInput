from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

from neis_v4.ai.base import build_prompt
from neis_v4.grades import (
    EFFORT,
    GOOD,
    NORMAL,
    build_student_focus,
    domains_of,
    focus_for,
    normalize_grade,
    parse_grade_table,
    students_with_lower_grades,
)
from neis_v4.models import AchievementStandard, AppSettings, GenerationRequest, StudentFocus
from neis_v4.storage import Storage
from neis_v4.ui.ai_tab import AiTab
from neis_v4.ui.grades_dialog import GradesDialog

DOMAINS = ["듣기·말하기", "읽기", "쓰기"]


class MemorySecrets:
    def __init__(self, values: dict[str, str] | None = None) -> None:
        self.values = dict(values or {})

    def get_api_key(self, provider: str) -> str:
        return self.values.get(provider, "")

    def get_user_api_key(self, provider: str) -> str:
        return self.get_api_key(provider)

    def uses_bundled_key(self, _provider: str) -> bool:
        return False

    def key_status_text(self, provider: str) -> str:
        return ""


class GradeLogicTest(unittest.TestCase):
    def test_normalize_aliases(self) -> None:
        self.assertEqual(normalize_grade(" 잘함 "), GOOD)
        self.assertEqual(normalize_grade("보"), NORMAL)
        self.assertEqual(normalize_grade("노력 요함"), EFFORT)
        self.assertEqual(normalize_grade("하"), EFFORT)
        self.assertIsNone(normalize_grade("학생 1"))

    def test_parse_skips_header_and_name_columns(self) -> None:
        text = "번호\t이름\t듣기·말하기\t읽기\r\n1\t학생 1\t잘함\t보통\r\n2\t학생 2\t노\t??\r\n"
        self.assertEqual(parse_grade_table(text), [[GOOD, NORMAL], [EFFORT, None]])

    def test_parse_plain_grid(self) -> None:
        self.assertEqual(parse_grade_table("잘함\t보통\n보통\t잘함"), [[GOOD, NORMAL], [NORMAL, GOOD]])

    def test_focus_prefers_good_then_normal_then_effort(self) -> None:
        self.assertEqual(focus_for({"읽기": NORMAL}, DOMAINS), StudentFocus(GOOD, ["듣기·말하기", "쓰기"]))
        all_lower = {"듣기·말하기": EFFORT, "읽기": NORMAL, "쓰기": NORMAL}
        self.assertEqual(focus_for(all_lower, DOMAINS), StudentFocus(NORMAL, ["읽기", "쓰기"]))
        all_effort = {domain: EFFORT for domain in DOMAINS}
        self.assertEqual(focus_for(all_effort, DOMAINS), StudentFocus(EFFORT, DOMAINS))

    def test_all_good_keeps_old_behavior(self) -> None:
        self.assertEqual(build_student_focus({}, [1, 2, 3], DOMAINS), [])
        # 지금 고른 영역이 아닌 다른 영역의 결과는 무시합니다.
        self.assertEqual(build_student_focus({1: {"문법": NORMAL}}, [1, 2], DOMAINS), [])

    def test_focus_follows_given_student_numbers(self) -> None:
        grades = {3: {"읽기": NORMAL}}
        focus = build_student_focus(grades, [3, 5], DOMAINS)
        self.assertEqual(focus[0].domains, ["듣기·말하기", "쓰기"])
        self.assertEqual(focus[1].domains, DOMAINS)

    def test_lower_students_and_domains(self) -> None:
        grades = {2: {"읽기": NORMAL}, 4: {"문법": EFFORT}, 9: {"쓰기": EFFORT}}
        self.assertEqual(students_with_lower_grades(grades, 5, DOMAINS), [2])
        standards = [
            AchievementStandard("[a]", "", domain="읽기"),
            AchievementStandard("[b]", "", domain="쓰기"),
            AchievementStandard("[c]", "", domain="읽기"),
            AchievementStandard("[d]", ""),
        ]
        self.assertEqual(domains_of(standards), ["읽기", "쓰기", "영역 없음"])


class GradePromptTest(unittest.TestCase):
    def make_request(self, focus: list[StudentFocus]) -> GenerationRequest:
        return GenerationRequest(
            provider="OpenAI",
            model="test",
            standards=[AchievementStandard("[4국02-01]", "중심 생각을 파악한다.", domain="읽기")],
            student_count=len(focus) or 2,
            sentence_count=2,
            student_focus=focus,
        )

    def test_prompt_lists_domains_per_student(self) -> None:
        prompt = build_prompt(
            self.make_request(
                [
                    StudentFocus(GOOD, ["듣기·말하기", "쓰기"]),
                    StudentFocus(NORMAL, ["읽기"]),
                    StudentFocus(EFFORT, ["쓰기"]),
                ]
            )
        )
        self.assertIn("# 학생별 반영 영역", prompt)
        self.assertIn("- 학생 1: 듣기·말하기, 쓰기\n", prompt)
        self.assertIn("- 학생 2: 읽기 (보통 · 참여 태도와 성장 가능성 중심으로 긍정적으로)", prompt)
        self.assertIn("- 학생 3: 쓰기 (노력요함 · 노력하는 모습", prompt)
        self.assertIn("평가 결과 단어", prompt)

    def test_prompt_without_grades_is_unchanged(self) -> None:
        prompt = build_prompt(self.make_request([]))
        self.assertNotIn("학생별 반영 영역", prompt)


class GradeStorageTest(unittest.TestCase):
    def test_roundtrip_keeps_only_non_good(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            storage = Storage(Path(folder))
            self.assertEqual(storage.load_ai_grades(), {})
            storage.save_ai_grades({"3~4학년군|국어": {2: {"읽기": NORMAL}, 5: {}}, "빈 교과": {}})
            self.assertEqual(storage.load_ai_grades(), {"3~4학년군|국어": {2: {"읽기": NORMAL}}})

    def test_broken_file_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            storage = Storage(Path(folder))
            storage.ai_grades_path.write_text("{깨진 파일", encoding="utf-8")
            self.assertEqual(storage.load_ai_grades(), {})


class GradesDialogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def make_dialog(self, grades=None) -> GradesDialog:
        return GradesDialog(["학생 1", "학생 2", "학생 3"], DOMAINS, grades or {})

    def test_starts_all_good_and_loads_saved(self) -> None:
        dialog = self.make_dialog({2: {"쓰기": EFFORT}})
        self.assertEqual(dialog.table.item(0, 0).text(), GOOD)
        self.assertEqual(dialog.grades(), {2: {"쓰기": EFFORT}})
        self.assertIn("학생 1명 (2번)", dialog.status.text())
        dialog.close()

    def test_column_selection_and_buttons(self) -> None:
        dialog = self.make_dialog()
        dialog.table.selectColumn(1)
        dialog.set_selected(NORMAL)
        self.assertEqual(dialog.grades(), {1: {"읽기": NORMAL}, 2: {"읽기": NORMAL}, 3: {"읽기": NORMAL}})
        dialog.reset_all()
        self.assertEqual(dialog.grades(), {})
        dialog.close()

    def test_number_keys_change_selection(self) -> None:
        dialog = self.make_dialog()
        dialog.table.setCurrentCell(2, 2)
        dialog.eventFilter(dialog.table, QKeyEvent(QEvent.KeyPress, Qt.Key_3, Qt.NoModifier))
        self.assertEqual(dialog.grades(), {3: {"쓰기": EFFORT}})
        dialog.close()

    def test_paste_from_selected_cell(self) -> None:
        dialog = self.make_dialog()
        dialog.table.setCurrentCell(1, 1)
        dialog.paste_text("보통\t노력요함\t보통\n잘함\t보")
        self.assertEqual(dialog.grades(), {2: {"읽기": NORMAL, "쓰기": EFFORT}, 3: {"쓰기": NORMAL}})
        self.assertIn("표 밖이라 버린 칸 1개", dialog.status.text())
        dialog.close()

    def test_unknown_text_falls_back_to_good(self) -> None:
        dialog = self.make_dialog()
        dialog.table.item(0, 0).setText("아무거나")
        self.assertEqual(dialog.table.item(0, 0).text(), GOOD)
        dialog.close()


class AiTabGradesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.storage = Storage(Path(self.folder.name))
        self.tab = AiTab(self.storage, AppSettings(ai_provider="OpenAI"), MemorySecrets({"OpenAI": "key"}))
        self.tab.student_count.setValue(3)
        self.tab.standard_cards[0].check.setChecked(True)
        self.domain = domains_of(self.tab._selected_standards())[0]

    def tearDown(self) -> None:
        self.tab.worker = None
        self.tab.close()
        self.folder.cleanup()

    def test_button_needs_standards(self) -> None:
        self.assertTrue(self.tab.grades_button.isEnabled())
        self.assertIn("모든 학생 잘함", self.tab.grades_status.text())
        self.tab._clear_standard_selection()
        self.assertFalse(self.tab.grades_button.isEnabled())

    def test_dialog_result_is_saved_and_sent(self) -> None:
        with patch.object(GradesDialog, "exec", return_value=GradesDialog.Accepted), patch.object(
            GradesDialog, "grades", return_value={2: {self.domain: NORMAL}}
        ):
            self.tab._open_grades()
        self.assertIn("학생 1명 (2번)", self.tab.grades_status.text())
        self.assertEqual(
            Storage(Path(self.folder.name)).load_ai_grades()[self.tab._grades_key()],
            {2: {self.domain: NORMAL}},
        )
        with patch("neis_v4.ui.ai_tab.GenerationWorker") as worker_class:
            self.tab._generate()
        request = worker_class.call_args.args[0]
        self.assertEqual(len(request.student_focus), 3)
        self.assertEqual(request.student_focus[1], StudentFocus(NORMAL, [self.domain]))
        self.assertEqual(request.student_focus[0].level, GOOD)

    def test_regenerate_maps_lines_to_student_numbers(self) -> None:
        self.tab.grades_store[self.tab._grades_key()] = {3: {self.domain: EFFORT}}
        self.tab.result.setPlainText("평어 1\n\n평어 2\n평어 3")
        cursor = self.tab.result.textCursor()
        cursor.setPosition(len("평어 1\n\n평어 2\n"))
        self.tab.result.setTextCursor(cursor)
        with patch("neis_v4.ui.ai_tab.GenerationWorker") as worker_class:
            self.tab._regenerate_selected()
        request = worker_class.call_args.args[0]
        self.assertEqual(request.student_count, 1)
        self.assertEqual(request.student_focus, [StudentFocus(EFFORT, [self.domain])])

    def test_other_domains_are_kept_when_saving(self) -> None:
        self.tab.grades_store[self.tab._grades_key()] = {1: {"다른 영역": EFFORT, self.domain: NORMAL}}
        with patch.object(GradesDialog, "exec", return_value=GradesDialog.Accepted), patch.object(
            GradesDialog, "grades", return_value={}
        ):
            self.tab._open_grades()
        self.assertEqual(self.tab._current_grades(), {1: {"다른 영역": EFFORT}})

    def test_names_come_from_roster_but_not_prompt(self) -> None:
        self.tab.student_names = lambda: ["학생 가", "", "학생 다"]
        self.assertEqual(self.tab._names_for(4), ["학생 가", "학생 2", "학생 다", "학생 4"])


if __name__ == "__main__":
    unittest.main()
