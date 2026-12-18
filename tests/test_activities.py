from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog

from neis_v4.activities import (
    AUTONOMY,
    CAREER,
    CLUB,
    merge_activities,
    DEFAULT_TOPICS,
    add_default_topics,
    new_area_state,
    normalize_work,
    parse_plan_text,
    pick_examples,
)
from neis_v4.ai.base import build_prompt
from neis_v4.models import AppSettings, GenerationRequest, GenerationResult
from neis_v4.storage import Storage
from neis_v4.ui.activity_tab import ActivityTab, NotesDialog, PlanPasteDialog

# 가짜 운영계획 (PDF에서 복사하면 칸이 공백으로 붙고, 비고 칸이 다음 줄로 넘어갑니다)
PDF_TEXT = """주 날 짜 요일 학습주제 활동내용 차시 영역 비고
1 3.3 화 시업식 개학식, 선생님 소개 1/1 자율자치활동
(7생)생활안전, (7재)재난
14 6.4 목 세계시민외국어교육 실용 중국어 교육1 1/1 자율자치활동
15 6.9 화 세계시민외국어교육 실용 중국어 교육2 1/1 자율자치활동
19 12.22 화 직업 안전 교육 극한직업! 1/1 자율자치활동
진로교육, (7직)직업
4 3.26 목 문화예술교육 즐거운 우쿨렐레교실 1 1/1 동아리활동
5 4.2 목 문화예술교육 즐거운 우쿨렐레교실 2 1/1 동아리활동
5 4.1 수 표준화검사 성격검사 1/1 진로활동 진로교육
7 10.1 목 가을맞이 운동회 학년군 운동회 "-" 자율자치활동"""

# 한글·엑셀 표를 복사하면 칸이 탭으로 나뉩니다.
TABLE_TEXT = (
    "주\t날짜\t요일\t학습주제\t활동내용\t차시\t영역\t비고\n"
    "1\t3.3\t화\t시업식\t개학식\t1/1\t자율자치활동\t진로교육\n"
    "11\t5.14\t목\t꿈 찾기\t버킷리스트 작성하기\t1/1\t진로활동\t진로교육\n"
)


class MemorySecrets:
    def get_api_key(self, provider: str) -> str:
        return "key" if provider == "OpenAI" else ""

    def get_user_api_key(self, provider: str) -> str:
        return self.get_api_key(provider)

    def uses_bundled_key(self, _provider: str) -> bool:
        return False

    def key_status_text(self, provider: str) -> str:
        return ""


class PlanParseTest(unittest.TestCase):
    def test_pdf_text_is_split_by_area_and_numbers_merged(self) -> None:
        found = parse_plan_text(PDF_TEXT)
        self.assertEqual(
            found[AUTONOMY],
            [
                "시업식 개학식, 선생님 소개",
                "세계시민외국어교육 실용 중국어 교육",
                "직업 안전 교육 극한직업!",
                "가을맞이 운동회 학년군 운동회",
            ],
        )
        self.assertEqual(found[CLUB], ["문화예술교육 즐거운 우쿨렐레교실"])
        # 비고 칸의 '진로교육'은 영역으로 보지 않습니다.
        self.assertEqual(found[CAREER], ["표준화검사 성격검사"])

    def test_table_copy_uses_topic_and_content_cells(self) -> None:
        found = parse_plan_text(TABLE_TEXT)
        self.assertEqual(found[AUTONOMY], ["시업식 - 개학식"])
        self.assertEqual(found[CAREER], ["꿈 찾기 - 버킷리스트 작성하기"])
        self.assertEqual(found[CLUB], [])

    def test_text_without_area_finds_nothing(self) -> None:
        self.assertEqual(parse_plan_text("그냥 메모\n학급 회의"), {AUTONOMY: [], CLUB: [], CAREER: []})


class ActivityWorkTest(unittest.TestCase):
    def test_merge_skips_duplicates(self) -> None:
        state = new_area_state()
        self.assertEqual(merge_activities(state, ["시업식", "학급임원선거", "시업식", ""]), 2)
        self.assertEqual(merge_activities(state, ["시업식"]), 0)
        self.assertEqual([item["text"] for item in state["activities"]], ["시업식", "학급임원선거"])

    def test_normalize_fills_defaults_and_fixes_bad_values(self) -> None:
        work = normalize_work({CLUB: {"min_chars": 400, "max_chars": 100, "per_student": 99, "activities": [{"text": " "}]}})
        self.assertEqual(set(work), {AUTONOMY, CLUB, CAREER})
        self.assertEqual((work[CLUB]["min_chars"], work[CLUB]["max_chars"]), (250, 300))
        self.assertEqual(work[CLUB]["per_student"], 10)
        self.assertEqual(work[CLUB]["activities"], [])
        self.assertEqual(normalize_work("깨짐")[AUTONOMY]["per_student"], 3)

    def test_new_work_shows_unchecked_default_topics(self) -> None:
        work = normalize_work({})
        self.assertIn("학급임원선거", [item["text"] for item in work[AUTONOMY]["activities"]])
        self.assertTrue(work[CAREER]["activities"])
        self.assertEqual(work[CLUB]["activities"], [])
        self.assertFalse(any(item["checked"] for area in (AUTONOMY, CLUB, CAREER) for item in work[area]["activities"]))

    def test_saved_empty_list_stays_empty_and_defaults_can_be_readded(self) -> None:
        work = normalize_work({AUTONOMY: {"activities": []}})
        self.assertEqual(work[AUTONOMY]["activities"], [])
        merge_activities(work[AUTONOMY], ["우리 반 다모임"])
        self.assertEqual(add_default_topics(work[AUTONOMY], AUTONOMY), len(DEFAULT_TOPICS[AUTONOMY]))
        self.assertEqual(work[AUTONOMY]["activities"][0]["text"], "우리 반 다모임")
        self.assertEqual(add_default_topics(work[AUTONOMY], AUTONOMY), 0)

    def test_storage_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            storage = Storage(Path(folder))
            self.assertEqual(storage.load_activity_work(), {})
            work = normalize_work({})
            merge_activities(work[CAREER], ["진로 검사"])
            storage.save_activity_work(work)
            self.assertEqual(normalize_work(storage.load_activity_work())[CAREER]["activities"][0]["text"], "진로 검사")

    def test_pick_examples_prefers_related_lines(self) -> None:
        examples = "\n".join(
            [
                "시업식",
                "시업식에 참여하여 새 학기를 맞이하는 각오를 다지고 즐겁게 생활할 것을 다짐함.",
                "학급임원선거에 참여하여 공약을 꼼꼼히 살펴보고 책임감 있게 한 표를 행사함.",
                "자살예방교육에 참여하여 자신과 친구의 소중함을 알고 배려하는 말을 실천함.",
            ]
        )
        picked = pick_examples(examples, ["학급임원선거 - 학급 회장 선거"])
        self.assertEqual(len(picked), 1)
        self.assertIn("학급임원선거", picked[0])
        self.assertEqual(pick_examples("", ["시업식"]), [])


class ActivityPromptTest(unittest.TestCase):
    def test_prompt_contains_school_context(self) -> None:
        request = GenerationRequest(
            provider="OpenAI", model="m", standards=[], student_count=3, sentence_count=3,
            min_chars=200, max_chars=250, activity_area=CAREER,
            activities=["표준화검사 성격검사", "꿈 찾기 - 버킷리스트"], activities_per_student=5,
            student_notes=["", "꿈: 수의사"], examples=["버킷리스트 작성 활동에 참여하여 꿈을 구체화함."],
        )
        prompt = build_prompt(request)
        self.assertIn("'진로활동' 특기사항", prompt)
        self.assertIn("1. 표준화검사 성격검사\n2. 꿈 찾기 - 버킷리스트", prompt)
        # 활동이 2개뿐이면 학생당 활동 수도 2개로 줄입니다.
        self.assertIn("반영할 활동 수: 2개", prompt)
        self.assertIn("- 학생 2: 꿈: 수의사", prompt)
        self.assertNotIn("- 학생 1:", prompt)
        self.assertIn("그대로 베끼지 말고", prompt)
        self.assertIn("공백 포함 200~250자", prompt)
        self.assertIn("정확히 3줄", prompt)
        self.assertNotIn("성취기준", prompt)

    def test_line_count_repair_keeps_activity_prompt(self) -> None:
        request = GenerationRequest(
            provider="OpenAI", model="m", standards=[], student_count=2, sentence_count=1,
            activity_area=AUTONOMY, activities=["시업식"],
        )
        prompt = build_prompt(request, repair_text="한 줄뿐")
        self.assertIn("반드시 2줄만", prompt)
        self.assertIn("자율·자치활동", prompt)


class ActivityTabTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.storage = Storage(Path(self.folder.name))
        self.settings = AppSettings(activity_provider="OpenAI")
        self.tab = ActivityTab(self.storage, self.settings, MemorySecrets())
        self.tab.student_count.setValue(3)

    def tearDown(self) -> None:
        self.tab.worker = None
        self.tab.close()
        self.folder.cleanup()

    def paste_plan(self, text: str) -> None:
        with patch.object(PlanPasteDialog, "exec", return_value=QDialog.Accepted), patch.object(
            PlanPasteDialog, "result_activities", return_value=parse_plan_text(text)
        ):
            self.tab._open_plan_paste()

    def test_paste_fills_every_area_and_is_saved(self) -> None:
        self.paste_plan(PDF_TEXT)
        # 붙여 넣은 4개가 맨 위에(체크), 기본 주제는 그 아래에(체크 안 함) 있습니다.
        self.assertEqual(self.tab.activity_list.count(), 4 + len(DEFAULT_TOPICS[AUTONOMY]))
        self.assertEqual(self.tab.activity_list.item(4).checkState(), Qt.Unchecked)
        self.assertIn("자율·자치 4개", self.tab.status.text())
        self.tab.area_control.button(CLUB).click()
        self.assertEqual(self.tab.activity_list.item(0).text(), "문화예술교육 즐거운 우쿨렐레교실")
        saved = normalize_work(Storage(Path(self.folder.name)).load_activity_work())
        self.assertEqual(len(saved[CAREER]["activities"]), 1 + len(DEFAULT_TOPICS[CAREER]))

    def test_unchecked_activities_are_not_sent(self) -> None:
        self.paste_plan(PDF_TEXT)
        self.tab.activity_list.item(1).setCheckState(Qt.Unchecked)
        request = self.tab.build_request([])
        self.assertEqual(request.activity_area, AUTONOMY)
        self.assertEqual(len(request.activities), 3)
        self.assertNotIn("세계시민외국어교육 실용 중국어 교육", request.activities)
        self.assertEqual(request.student_count, 3)
        self.assertEqual(request.student_notes, [])
        self.assertFalse(
            normalize_work(Storage(Path(self.folder.name)).load_activity_work())[AUTONOMY]["activities"][1]["checked"]
        )

    def test_add_and_delete_activity(self) -> None:
        self.tab.new_activity.setText("  학급 다모임  ")
        self.tab._add_activity()
        self.assertEqual(self.tab.checked_activities(), ["학급 다모임"])
        self.tab.activity_list.item(0).setSelected(True)
        self.tab._delete_selected()
        self.assertEqual(self.tab.checked_activities(), [])
        self.assertFalse(self.tab.generate_button.isEnabled())

    def test_settings_are_per_area(self) -> None:
        self.tab.max_chars.setValue(500)
        self.tab.min_chars.setValue(400)
        self.tab.area_control.button(CAREER).click()
        self.assertEqual((self.tab.min_chars.value(), self.tab.max_chars.value()), (250, 300))
        self.tab.area_control.button(AUTONOMY).click()
        self.assertEqual((self.tab.min_chars.value(), self.tab.max_chars.value()), (400, 500))
        self.assertEqual((self.tab.result.min_chars, self.tab.result.max_chars), (400, 500))

    def test_results_are_kept_per_area(self) -> None:
        self.tab.result.setPlainText("자율 평어")
        self.tab.area_control.button(CLUB).click()
        self.assertEqual(self.tab.result.toPlainText(), "")
        self.tab.area_control.button(AUTONOMY).click()
        self.assertEqual(self.tab.result.toPlainText(), "자율 평어")

    def test_notes_follow_student_numbers_when_regenerating(self) -> None:
        self.paste_plan(PDF_TEXT)
        self.tab.state["notes"] = ["학급 회장", "", "환경 지킴이"]
        request = self.tab.build_request([])
        self.assertEqual(request.student_notes, ["학급 회장", "", "환경 지킴이"])
        self.tab.result.setPlainText("평어 1\n\n평어 2\n평어 3")
        request = self.tab.build_request([3])
        self.assertEqual(request.student_count, 1)
        self.assertEqual(request.student_notes, ["환경 지킴이"])
        self.assertEqual(request.previous_outputs, ["평어 1", "평어 2"])

    def test_generate_starts_worker(self) -> None:
        self.paste_plan(PDF_TEXT)
        with patch("neis_v4.ui.activity_tab.GenerationWorker") as worker_class:
            self.tab._generate()
        request = worker_class.call_args.args[0]
        self.assertEqual(request.activity_area, AUTONOMY)
        self.assertEqual(self.tab.result_stack.currentWidget(), self.tab.loading_state)

    def test_fit_sends_only_selected_out_of_range_line(self) -> None:
        self.paste_plan(PDF_TEXT)
        short, good = "가" * 99 + ".", "나" * 279 + "."
        self.tab.result.setPlainText(f"{good}\n{short}")
        cursor = self.tab.result.textCursor()
        cursor.setPosition(0)
        cursor.setPosition(len(self.tab.result.toPlainText()), cursor.MoveMode.KeepAnchor)
        self.tab.result.setTextCursor(cursor)
        with patch("neis_v4.ui.activity_tab.GenerationWorker") as worker_class:
            self.tab._fit_selected()
        request = worker_class.call_args.args[0]
        self.assertEqual(request.length_fix_lines, [short])
        self.assertEqual(request.student_count, 1)
        self.assertEqual(request.examples, [])
        self.tab.worker = None
        fixed = "다" * 269 + "."
        self.tab._on_generated(GenerationResult([fixed], "", length_fixed=1))
        self.assertEqual(self.tab.result.toPlainText(), f"{good}\n{fixed}")
        self.assertIn("글자 수를 다듬었습니다", self.tab.status.text())

    def test_custom_prompt_is_per_area_saved_and_sent(self) -> None:
        self.paste_plan(PDF_TEXT)
        self.tab.custom_prompt_toggle.click()
        self.assertTrue(self.tab.custom_prompt.isVisibleTo(self.tab))
        self.tab.custom_prompt.setPlainText("공동체 의식을 강조")
        self.assertIn("작성됨", self.tab.custom_prompt_toggle.text())
        request = self.tab.build_request([])
        self.assertEqual(request.custom_prompt, "공동체 의식을 강조")
        self.assertIn("공동체 의식을 강조", build_prompt(request))
        self.tab.area_control.button(CAREER).click()
        self.assertEqual(self.tab.custom_prompt.toPlainText(), "")
        self.assertNotIn("작성됨", self.tab.custom_prompt_toggle.text())
        saved = normalize_work(Storage(Path(self.folder.name)).load_activity_work())
        self.assertEqual(saved[AUTONOMY]["custom_prompt"], "공동체 의식을 강조")
        self.assertEqual(saved[CAREER]["custom_prompt"], "")

    def test_notes_dialog_paste(self) -> None:
        dialog = NotesDialog(CLUB, ["학생 1", "학생 2", "학생 3"], ["메모"])
        dialog.table.setCurrentCell(1, 0)
        dialog.paste_text("1\t학생 2\t우쿨렐레부\n2\t학생 3\t축구부\n4\t넘침\t버림")
        self.assertEqual(dialog.notes(), ["메모", "우쿨렐레부", "축구부"])
        dialog.close()


if __name__ == "__main__":
    unittest.main()
