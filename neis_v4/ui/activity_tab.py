from __future__ import annotations

import time
from dataclasses import replace
from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from neis_v4.activities import (
    AREAS,
    DEFAULT_TOPICS,
    add_default_topics,
    example_lines,
    merge_activities,
    normalize_work,
    parse_plan_text,
    pick_examples,
)
from neis_v4.ai.base import needs_fix, parse_comments
from neis_v4.models import AppSettings, GenerationRequest, GenerationResult
from neis_v4.secrets import SecretStore, no_key_message
from neis_v4.storage import Storage
from neis_v4.ui.ai_tab import (
    COMMENT_SECONDS,
    DEFAULT_COMMENT_SECONDS,
    CommentEditor,
    GenerationWorker,
    fit_message,
    length_summary,
    replace_lines,
    selected_line_numbers,
)
from neis_v4.ui.api_keys import ApiKeyManagerDialog
from neis_v4.ui.provider_controls import ModelSelector, ProviderSelector
from neis_v4.ui.theme import COLORS, icon
from neis_v4.ui.widgets import (
    ChoiceSegmentedControl,
    CompactNumberInput,
    NeisInputControls,
    NumberStepper,
    estimated_progress,
    set_faded_text,
)

# 창체 특기사항 목표 글자 수로 고를 수 있는 범위 (NEIS 진로활동 칸이 가장 커서 700자까지)
ACTIVITY_CHARS_LIMIT = (30, 700)


def _dialog_buttons(dialog: QDialog, ok_text: str) -> QHBoxLayout:
    row = QHBoxLayout()
    row.addStretch(1)
    cancel = QPushButton("취소")
    cancel.setProperty("variant", "secondary")
    cancel.clicked.connect(dialog.reject)
    ok = QPushButton(ok_text)
    ok.setProperty("variant", "primary")
    ok.clicked.connect(dialog.accept)
    row.addWidget(cancel)
    row.addWidget(ok)
    return row


class PlanPasteDialog(QDialog):
    """교육과정 운영계획의 창체 표를 붙여 넣으면 영역별 활동 목록으로 정리합니다."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("운영계획 붙여넣기")
        self.setMinimumSize(640, 520)
        guide = QLabel(
            "학교 교육과정 운영계획(한글·PDF)에서 창의적 체험활동 연간지도계획 표를 드래그해 복사(Ctrl+C)한 뒤 "
            "아래에 붙여 넣으세요(Ctrl+V). 자율·자치, 동아리, 진로 표를 한꺼번에 붙여 넣어도 됩니다.\n"
            "· '영역' 칸(자율자치활동·동아리활동·진로활동)을 보고 알아서 나눕니다.\n"
            "· '중국어 교육1, 2, 3'처럼 끝 번호만 다른 활동은 하나로 합칩니다."
        )
        guide.setObjectName("MutedLabel")
        guide.setWordWrap(True)
        self.text = QPlainTextEdit()
        self.text.setPlaceholderText("여기에 붙여 넣으세요.")
        self.preview = QLabel("")
        self.preview.setObjectName("MutedLabel")
        self.preview.setWordWrap(True)
        self.text.textChanged.connect(self._update_preview)
        layout = QVBoxLayout(self)
        layout.addWidget(guide)
        layout.addWidget(self.text, 1)
        layout.addWidget(self.preview)
        layout.addLayout(_dialog_buttons(self, "활동 목록에 추가"))

    def result_activities(self) -> dict[str, list[str]]:
        return parse_plan_text(self.text.toPlainText())

    def _update_preview(self) -> None:
        found = self.result_activities()
        counts = " · ".join(f"{area} {len(items)}개" for area, items in found.items())
        if any(found.values()):
            self.preview.setText(f"찾은 활동: {counts}")
        else:
            self.preview.setText("아직 찾은 활동이 없습니다. 표의 '영역' 칸까지 함께 복사했는지 확인하세요.")


class NotesDialog(QDialog):
    """학생별 메모(한 줄). 엑셀에서 한 열을 복사해 붙여 넣을 수 있습니다."""

    def __init__(self, area: str, names: list[str], notes: list[str], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"학생별 메모 · {area}")
        self.setMinimumSize(520, 520)
        guide = QLabel(
            "그 학생 평어에만 반영할 내용을 짧게 적으세요. 비워 두면 활동 목록만으로 씁니다.\n"
            "예: 학급 회장 / 우쿨렐레부 / 꿈: 수의사 / 발표를 즐김\n"
            "엑셀에서 메모 열을 복사한 뒤 시작 칸을 누르고 Ctrl+V로 붙여 넣을 수 있습니다. 학생 이름은 AI에 보내지 않습니다."
        )
        guide.setObjectName("MutedLabel")
        guide.setWordWrap(True)
        self.table = QTableWidget(len(names), 1)
        self.table.setHorizontalHeaderLabels(["메모"])
        self.table.setVerticalHeaderLabels([f"{number}  {name}" for number, name in enumerate(names, 1)])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        for row in range(len(names)):
            self.table.setItem(row, 0, QTableWidgetItem(notes[row] if row < len(notes) else ""))
        self.table.installEventFilter(self)
        layout = QVBoxLayout(self)
        layout.addWidget(guide)
        layout.addWidget(self.table, 1)
        layout.addLayout(_dialog_buttons(self, "저장"))

    def notes(self) -> list[str]:
        values = [self.table.item(row, 0).text().strip() for row in range(self.table.rowCount())]
        while values and not values[-1]:
            values.pop()
        return values

    def paste_text(self, text: str) -> None:
        lines = text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n").split("\n")
        start = max(self.table.currentRow(), 0)
        for offset, line in enumerate(lines):
            row = start + offset
            if row >= self.table.rowCount():
                break
            # 여러 열을 복사했으면 마지막 열(메모)을 씁니다.
            self.table.item(row, 0).setText(line.split("\t")[-1].strip())

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.table and event.type() == QEvent.KeyPress and event.matches(QKeySequence.Paste):
            self.paste_text(QApplication.clipboard().text())
            return True
        return super().eventFilter(watched, event)


class ExamplesDialog(QDialog):
    """내 예시 문장. 이 컴퓨터에만 저장되고, 고른 활동과 비슷한 문장 몇 개만 AI에 말투 참고로 보냅니다."""

    def __init__(self, area: str, text: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"내 예시 문장 · {area}")
        self.setMinimumSize(640, 520)
        guide = QLabel(
            "가지고 계신 예시 평어를 한 줄에 한 문장씩 붙여 넣으세요. 활동 이름 같은 짧은 제목 줄은 그대로 두어도 됩니다.\n"
            "평어를 만들 때 고른 활동과 비슷한 예시를 몇 개 골라 '이런 말투로 쓰라'고 보여 주고, 그대로 베끼지 않게 합니다.\n"
            "이 내용은 이 컴퓨터에만 저장되며 프로그램 파일이나 GitHub에 들어가지 않습니다."
        )
        guide.setObjectName("MutedLabel")
        guide.setWordWrap(True)
        self.text = QPlainTextEdit(text)
        self.count = QLabel()
        self.count.setObjectName("MutedLabel")
        self.text.textChanged.connect(self._update_count)
        layout = QVBoxLayout(self)
        layout.addWidget(guide)
        layout.addWidget(self.text, 1)
        layout.addWidget(self.count)
        layout.addLayout(_dialog_buttons(self, "저장"))
        self._update_count()

    def value(self) -> str:
        return self.text.toPlainText().strip()

    def _update_count(self) -> None:
        self.count.setText(f"예시 문장 {len(example_lines(self.text.toPlainText()))}개")


class ActivityTab(QWidget):
    settings_changed = Signal()
    api_keys_changed = Signal()
    # 바로 NEIS 자동 입력: (평어 목록, 이동 칸). 메인 창이 표에 넣고 입력을 시작합니다.
    auto_input_requested = Signal(list, int)
    stop_input_requested = Signal()

    def __init__(self, storage: Storage, settings: AppSettings, secrets: SecretStore, parent=None) -> None:
        super().__init__(parent)
        self.storage = storage
        self.settings = settings
        self.secrets = secrets
        self.work = normalize_work(storage.load_activity_work())
        self.area = AREAS[0]
        # 영역을 바꿔도 생성 결과가 사라지지 않게 영역별로 보관합니다(저장은 하지 않음).
        self.results: dict[str, str] = {area: "" for area in AREAS}
        self.comment_sink: Callable[[list[str]], int] | None = None
        self.student_names: Callable[[], list[str]] | None = None
        self.worker: GenerationWorker | None = None
        self._abandoned: list[GenerationWorker] = []
        self._worker_area = ""
        self._regenerate_lines: list[int] = []
        self._fitting = False
        self._requested_student_count = 0
        self._started_at = 0.0
        self._expected_seconds = 0.0
        self._retry_note = ""
        self._loading_list = False
        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(1000)
        self._elapsed_timer.timeout.connect(self._update_elapsed)

        self.provider = ProviderSelector()
        self.model = ModelSelector()
        self.key_button = QPushButton("API 키 관리")
        self.key_button.setProperty("variant", "secondary")
        self.key_button.setIcon(icon("key-round", COLORS["muted"]))
        self.key_status = QLabel()
        self.student_count = NumberStepper(1, 200, 1)
        self.student_count.setValue(settings.student_count)
        self.per_student = CompactNumberInput(1, 10, 3)
        self.per_student.setToolTip("학생 한 명의 평어에 넣을 활동 수입니다. 학생마다 다른 조합으로 고릅니다.")
        self.min_chars = CompactNumberInput(*ACTIVITY_CHARS_LIMIT, 250)
        self.max_chars = CompactNumberInput(*ACTIVITY_CHARS_LIMIT, 300)
        self.area_control = ChoiceSegmentedControl([(f"{area}활동", area) for area in AREAS])
        self.area_control.setValue(self.area)
        self.paste_button = QPushButton("운영계획 붙여넣기")
        self.paste_button.setProperty("variant", "secondary")
        self.paste_button.setIcon(icon("table-2", COLORS["muted"]))
        self.notes_button = QPushButton("학생별 메모")
        self.notes_button.setProperty("variant", "secondary")
        self.notes_button.setIcon(icon("users", COLORS["muted"]))
        self.examples_button = QPushButton("내 예시 문장")
        self.examples_button.setProperty("variant", "secondary")
        self.activity_list = QListWidget()
        self.activity_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.activity_list.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        self.activity_list.setMinimumHeight(200)
        self.new_activity = QLineEdit()
        self.new_activity.setPlaceholderText("활동 직접 추가 (예: 학급 다모임 - 학급 규칙 정하기)")
        self.add_button = QPushButton("추가")
        self.add_button.setProperty("variant", "secondary")
        self.check_all_button = QPushButton("모두 선택")
        self.check_all_button.setProperty("variant", "ghost")
        self.uncheck_all_button = QPushButton("모두 해제")
        self.uncheck_all_button.setProperty("variant", "ghost")
        self.delete_button = QPushButton("선택한 활동 삭제")
        self.delete_button.setProperty("variant", "ghost")
        self.defaults_button = QPushButton("기본 주제 넣기")
        self.defaults_button.setProperty("variant", "ghost")
        self.defaults_button.setToolTip("흔히 하는 창체 주제를 체크하지 않은 채로 목록 아래에 다시 넣습니다.")
        self.custom_prompt_toggle = QPushButton("▸ 사용자 프롬프트")
        self.custom_prompt_toggle.setCheckable(True)
        self.custom_prompt_toggle.setProperty("variant", "ghost")
        self.custom_prompt_toggle.setToolTip("이 영역의 평어에 덧붙일 지시를 적습니다. 영역마다 따로 기억합니다.")
        self.custom_prompt_note = QLabel("기존 작성 규칙과 충돌하지 않는 범위에서만 반영됩니다. 영역마다 따로 기억합니다.")
        self.custom_prompt_note.setObjectName("MutedLabel")
        self.custom_prompt_note.setWordWrap(True)
        self.custom_prompt_note.setVisible(False)
        self.custom_prompt = QPlainTextEdit()
        self.custom_prompt.setPlaceholderText("예: 공동체 의식을 강조, '~다짐함'은 자주 쓰지 않기, 꿈과 연결해 쓰기")
        self.custom_prompt.setFixedHeight(80)
        self.custom_prompt.setVisible(False)
        self.list_status = QLabel()
        self.list_status.setObjectName("MutedLabel")
        self.list_status.setWordWrap(True)

        self.result = CommentEditor(250, 300)
        self.result.setPlaceholderText("생성된 창체 평어가 여기에 표시됩니다.")
        self.result.student_names = lambda: self.student_names() if self.student_names else []
        self.length_summary = QLabel("")
        self.length_summary.setObjectName("MutedLabel")
        self.length_summary.setWordWrap(True)
        self.input_controls = NeisInputControls(settings.activity_tab_count)
        self.generate_button = QPushButton("평어 생성")
        self.generate_button.setProperty("variant", "primary")
        self.generate_button.setIcon(icon("sparkles", "#FFFFFF"))
        self.copy_button = QPushButton("결과 복사")
        self.copy_button.setProperty("variant", "secondary")
        self.copy_button.setIcon(icon("copy", COLORS["muted"]))
        self.apply_button = QPushButton("NEIS 표에 넣기")
        self.apply_button.setProperty("variant", "secondary")
        self.apply_button.setIcon(icon("arrow-right", COLORS["muted"]))
        self.regenerate_button = QPushButton("선택한 줄 다시 생성")
        self.regenerate_button.setProperty("variant", "secondary")
        self.regenerate_button.setIcon(icon("sparkles", COLORS["muted"]))
        self.regenerate_button.setToolTip("결과에서 마음에 들지 않는 줄을 드래그해 선택하거나 커서를 둔 뒤 누르세요.")
        self.fit_button = QPushButton("글자 수 맞추기")
        self.fit_button.setProperty("variant", "secondary")
        self.fit_button.setIcon(icon("settings-2", COLORS["muted"]))
        self.fit_button.setToolTip(
            "글자 수가 목표에서 벗어난 줄을 드래그해 선택하거나 커서를 둔 뒤 누르세요.\n"
            "내용은 그대로 두고 길이만 다듬습니다. 고른 줄 말고는 바뀌지 않습니다."
        )
        self.cancel_button = QPushButton("생성 취소")
        self.cancel_button.setProperty("variant", "secondary")
        self.status = QLabel("활동을 고른 뒤 평어를 생성하세요.")
        self.status.setObjectName("MutedLabel")
        self.status.setWordWrap(True)

        self.result_stack = QStackedWidget()
        self.empty_state = self._build_empty_state()
        self.loading_state = self._build_loading_state()
        self.result_stack.addWidget(self.empty_state)
        self.result_stack.addWidget(self.loading_state)
        self.result_stack.addWidget(self.result)

        self._build_layout()
        self._connect()
        self._load_area()
        self.refresh_from_settings()

    # ----- 화면 만들기 -----
    def _build_layout(self) -> None:
        self.setObjectName("AppPage")
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 14)
        root.setSpacing(12)
        title = QLabel("AI 창체 평어 생성")
        title.setObjectName("PageTitle")
        subtitle = QLabel("학교 교육과정의 창의적 체험활동을 바탕으로 자율·자치, 동아리, 진로 특기사항을 생성합니다.")
        subtitle.setObjectName("PageSubtitle")
        root.addWidget(title)
        root.addWidget(subtitle)
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._build_left())
        splitter.addWidget(self._build_right())
        splitter.setSizes([620, 700])
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        root.addWidget(splitter, 1)
        root.addWidget(self._build_action_bar())

    def _build_left(self) -> QWidget:
        left = QWidget()
        layout = QVBoxLayout(left)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        setup = QFrame()
        setup.setProperty("role", "Panel")
        setup_layout = QVBoxLayout(setup)
        setup_layout.setContentsMargins(14, 12, 14, 12)
        header = QHBoxLayout()
        heading = QLabel("1. AI와 생성 범위")
        heading.setObjectName("SectionTitle")
        header.addWidget(heading)
        header.addStretch(1)
        header.addWidget(self.key_status)
        header.addWidget(self.key_button)
        setup_layout.addLayout(header)
        provider_row = QHBoxLayout()
        provider_row.addWidget(QLabel("AI 서비스"))
        provider_row.addWidget(self.provider, 1)
        setup_layout.addLayout(provider_row)
        model_row = QHBoxLayout()
        model_row.addWidget(QLabel("사용 모델"))
        model_row.addWidget(self.model, 1)
        setup_layout.addLayout(model_row)
        counts = QHBoxLayout()
        counts.addWidget(QLabel("학생 수"))
        counts.addWidget(self.student_count)
        for count in (20, 25, 30):
            button = QPushButton(str(count))
            button.setProperty("variant", "ghost")
            button.clicked.connect(lambda _checked=False, value=count: self.student_count.setValue(value))
            counts.addWidget(button)
        counts.addStretch(1)
        setup_layout.addLayout(counts)
        layout.addWidget(setup)

        activities = QFrame()
        activities.setProperty("role", "Panel")
        box = QVBoxLayout(activities)
        box.setContentsMargins(14, 12, 14, 12)
        box.setSpacing(8)
        heading = QLabel("2. 영역과 활동")
        heading.setObjectName("SectionTitle")
        box.addWidget(heading)
        box.addWidget(self.area_control)
        tools = QHBoxLayout()
        tools.addWidget(self.paste_button)
        tools.addWidget(self.notes_button)
        tools.addWidget(self.examples_button)
        tools.addStretch(1)
        box.addLayout(tools)
        per_row = QHBoxLayout()
        per_row.addWidget(QLabel("학생당 활동 수"))
        per_row.addWidget(self.per_student)
        per_row.addSpacing(16)
        per_row.addWidget(QLabel("목표 글자 수"))
        per_row.addWidget(self.min_chars)
        per_row.addWidget(QLabel("~"))
        per_row.addWidget(self.max_chars)
        per_row.addWidget(QLabel("자"))
        per_row.addStretch(1)
        box.addLayout(per_row)
        box.addWidget(self.custom_prompt_toggle, 0, Qt.AlignLeft)
        box.addWidget(self.custom_prompt_note)
        box.addWidget(self.custom_prompt)
        list_tools = QHBoxLayout()
        list_tools.addWidget(QLabel("평어에 쓸 활동을 체크하세요"))
        list_tools.addStretch(1)
        list_tools.addWidget(self.check_all_button)
        list_tools.addWidget(self.uncheck_all_button)
        list_tools.addWidget(self.delete_button)
        list_tools.addWidget(self.defaults_button)
        box.addLayout(list_tools)
        box.addWidget(self.activity_list, 1)
        add_row = QHBoxLayout()
        add_row.addWidget(self.new_activity, 1)
        add_row.addWidget(self.add_button)
        box.addLayout(add_row)
        box.addWidget(self.list_status)
        layout.addWidget(activities, 1)

        container = QScrollArea()
        container.setObjectName("LeftColumnScroll")
        container.setWidgetResizable(True)
        container.setFrameShape(QFrame.NoFrame)
        container.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        container.setStyleSheet("QScrollArea#LeftColumnScroll { background: transparent; }")
        container.viewport().setAutoFillBackground(False)
        left.setAutoFillBackground(False)
        container.setMinimumWidth(470)
        container.setMaximumWidth(680)
        container.setWidget(left)
        return container

    def _build_right(self) -> QWidget:
        right = QWidget()
        right.setMinimumWidth(360)
        layout = QVBoxLayout(right)
        layout.setContentsMargins(0, 0, 0, 0)
        heading = QLabel("3. 생성 결과")
        heading.setObjectName("SectionTitle")
        self.result_heading = heading
        layout.addWidget(heading)
        layout.addWidget(self.result_stack, 1)
        input_row = QHBoxLayout()
        input_row.addWidget(self.length_summary, 1)
        input_row.addWidget(self.input_controls)
        layout.addLayout(input_row)
        return right

    def _build_action_bar(self) -> QWidget:
        bar = QFrame()
        bar.setProperty("role", "Dock")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.addWidget(self.status, 1)
        layout.addWidget(self.copy_button)
        layout.addWidget(self.fit_button)
        layout.addWidget(self.regenerate_button)
        layout.addWidget(self.apply_button)
        layout.addWidget(self.generate_button)
        return bar

    def _build_empty_state(self) -> QWidget:
        page = QFrame()
        page.setProperty("role", "Panel")
        layout = QVBoxLayout(page)
        layout.addStretch(1)
        image = QLabel()
        image.setPixmap(icon("sparkles", COLORS["blue"], 34).pixmap(34, 34))
        image.setAlignment(Qt.AlignCenter)
        title = QLabel("생성된 평어가 여기에 표시됩니다")
        title.setObjectName("SectionTitle")
        title.setAlignment(Qt.AlignCenter)
        detail = QLabel("기본 주제 중 우리 반이 한 활동을 체크하거나 '운영계획 붙여넣기'로 학교 활동을 불러오세요.")
        detail.setObjectName("MutedLabel")
        detail.setAlignment(Qt.AlignCenter)
        detail.setWordWrap(True)
        layout.addWidget(image)
        layout.addSpacing(8)
        layout.addWidget(title)
        layout.addWidget(detail)
        layout.addStretch(1)
        return page

    def _build_loading_state(self) -> QWidget:
        page = QFrame()
        page.setProperty("role", "Panel")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(80, 24, 80, 24)
        layout.addStretch(1)
        self.loading_title = QLabel("창체 평어를 생성하고 있습니다")
        self.loading_title.setObjectName("SectionTitle")
        self.loading_title.setAlignment(Qt.AlignCenter)
        self.elapsed_label = QLabel("0초 경과")
        self.elapsed_label.setObjectName("MutedLabel")
        self.elapsed_label.setAlignment(Qt.AlignCenter)
        self.elapsed_label.setWordWrap(True)
        self.loading_progress = QProgressBar()
        self.loading_progress.setRange(0, 100)
        self.loading_progress.setTextVisible(False)
        cancel_row = QHBoxLayout()
        cancel_row.addStretch(1)
        cancel_row.addWidget(self.cancel_button)
        cancel_row.addStretch(1)
        layout.addWidget(self.loading_title)
        layout.addWidget(self.elapsed_label)
        layout.addSpacing(12)
        layout.addWidget(self.loading_progress)
        layout.addSpacing(12)
        layout.addLayout(cancel_row)
        layout.addStretch(1)
        return page

    def _connect(self) -> None:
        self.provider.valueChanged.connect(self._on_provider_changed)
        self.model.modelChanged.connect(self._on_model_changed)
        self.key_button.clicked.connect(self._manage_api_keys)
        self.area_control.valueChanged.connect(self._on_area_changed)
        self.paste_button.clicked.connect(self._open_plan_paste)
        self.notes_button.clicked.connect(self._open_notes)
        self.examples_button.clicked.connect(self._open_examples)
        self.activity_list.itemChanged.connect(self._on_list_changed)
        self.add_button.clicked.connect(self._add_activity)
        self.new_activity.returnPressed.connect(self._add_activity)
        self.check_all_button.clicked.connect(lambda: self._check_all(True))
        self.uncheck_all_button.clicked.connect(lambda: self._check_all(False))
        self.delete_button.clicked.connect(self._delete_selected)
        self.defaults_button.clicked.connect(self._add_default_topics)
        self.per_student.valueChanged.connect(lambda value: self._set_state("per_student", value))
        self.min_chars.valueChanged.connect(self._on_min_chars_changed)
        self.max_chars.valueChanged.connect(self._on_max_chars_changed)
        self.student_count.valueChanged.connect(lambda _value: self._update_status_line())
        self.generate_button.clicked.connect(self._generate)
        self.regenerate_button.clicked.connect(self._regenerate_selected)
        self.fit_button.clicked.connect(self._fit_selected)
        self.custom_prompt_toggle.toggled.connect(self._toggle_custom_prompt)
        self.custom_prompt.textChanged.connect(self._on_custom_prompt_changed)
        self.copy_button.clicked.connect(self._copy_result)
        self.apply_button.clicked.connect(self._apply_result)
        self.cancel_button.clicked.connect(self._cancel_generation)
        self.result.textChanged.connect(self._on_result_changed)
        self.input_controls.start_requested.connect(self._request_auto_input)
        self.input_controls.stop_requested.connect(self.stop_input_requested.emit)
        self.input_controls.tab_count_changed.connect(self._on_input_tab_count_changed)

    # ----- 영역별 작업 -----
    @property
    def state(self) -> dict:
        return self.work[self.area]

    def _save_work(self) -> None:
        self.storage.save_activity_work(self.work)

    def _set_state(self, key: str, value) -> None:
        if self.state.get(key) != value:
            self.state[key] = value
            self._save_work()
        self._update_status_line()

    def _on_area_changed(self, area: str) -> None:
        if not area or area == self.area:
            return
        self.results[self.area] = self.result.toPlainText()
        self.area = area
        self._load_area()

    def _load_area(self) -> None:
        state = self.state
        self._loading_list = True
        self.activity_list.clear()
        for activity in state["activities"]:
            self._append_item(activity["text"], activity["checked"])
        self._loading_list = False
        for widget, key in ((self.per_student, "per_student"), (self.min_chars, "min_chars"), (self.max_chars, "max_chars")):
            widget.blockSignals(True)
            widget.setValue(state[key])
            widget.blockSignals(False)
        self.result.set_length_range(state["min_chars"], state["max_chars"])
        self.custom_prompt.blockSignals(True)
        self.custom_prompt.setPlainText(state["custom_prompt"])
        self.custom_prompt.blockSignals(False)
        self._update_custom_prompt_toggle()
        self.result_heading.setText(f"3. 생성 결과 · {self.area}활동")
        self.result.setPlainText(self.results[self.area])
        if self.worker and self._worker_area == self.area:
            self.result_stack.setCurrentWidget(self.loading_state)
        else:
            self._show_previous_result()
        self._update_status_line()

    def _append_item(self, text: str, checked: bool) -> None:
        item = QListWidgetItem(text)
        item.setFlags(item.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsEditable)
        item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
        self.activity_list.addItem(item)

    def _on_list_changed(self, _item=None) -> None:
        if self._loading_list:
            return
        activities = []
        for index in range(self.activity_list.count()):
            item = self.activity_list.item(index)
            text = " ".join(item.text().split())
            if text:
                activities.append({"text": text, "checked": item.checkState() == Qt.Checked})
        self.state["activities"] = activities
        self._save_work()
        self._update_status_line()

    def _add_activity(self) -> None:
        text = " ".join(self.new_activity.text().split())
        if not text:
            return
        if merge_activities(self.state, [text]):
            self._save_work()
            self._load_area()
        self.new_activity.clear()
        self.activity_list.scrollToTop()
        self._update_status_line()

    def _check_all(self, checked: bool) -> None:
        self._loading_list = True
        for index in range(self.activity_list.count()):
            self.activity_list.item(index).setCheckState(Qt.Checked if checked else Qt.Unchecked)
        self._loading_list = False
        self._on_list_changed()

    def _delete_selected(self) -> None:
        rows = sorted({self.activity_list.row(item) for item in self.activity_list.selectedItems()}, reverse=True)
        if not rows:
            QMessageBox.information(self, "선택 필요", "지울 활동을 목록에서 클릭해 선택하세요. (Ctrl·Shift로 여러 개 선택)")
            return
        self._loading_list = True
        for row in rows:
            self.activity_list.takeItem(row)
        self._loading_list = False
        self._on_list_changed()

    def _add_default_topics(self) -> None:
        added = add_default_topics(self.state, self.area)
        if not added:
            message = (
                "동아리는 학교마다 달라 기본 주제가 없습니다. 운영계획을 붙여 넣거나 직접 추가하세요."
                if not DEFAULT_TOPICS.get(self.area)
                else "기본 주제가 이미 모두 목록에 있습니다."
            )
            set_faded_text(self.status, message)
            return
        self._save_work()
        self._load_area()
        set_faded_text(self.status, f"기본 주제 {added}개를 넣었습니다. 우리 반이 실제로 한 활동만 체크하세요.")

    def _toggle_custom_prompt(self, _checked: bool) -> None:
        self._update_custom_prompt_toggle()

    def _update_custom_prompt_toggle(self) -> None:
        opened = self.custom_prompt_toggle.isChecked()
        written = " (작성됨)" if self.state["custom_prompt"].strip() else ""
        self.custom_prompt_toggle.setText(f"{'▾' if opened else '▸'} 사용자 프롬프트{written}")
        self.custom_prompt_note.setVisible(opened)
        self.custom_prompt.setVisible(opened)

    def _on_custom_prompt_changed(self) -> None:
        text = self.custom_prompt.toPlainText().strip()
        if text != self.state["custom_prompt"]:
            self.state["custom_prompt"] = text
            self._save_work()
        self._update_custom_prompt_toggle()

    def checked_activities(self) -> list[str]:
        return [item["text"] for item in self.state["activities"] if item["checked"]]

    def _on_min_chars_changed(self, value: int) -> None:
        if value > self.max_chars.value():
            self.max_chars.setValue(value)
        self._store_char_range()

    def _on_max_chars_changed(self, value: int) -> None:
        if value < self.min_chars.value():
            self.min_chars.setValue(value)
        self._store_char_range()

    def _store_char_range(self) -> None:
        low, high = self.min_chars.value(), self.max_chars.value()
        self.state["min_chars"], self.state["max_chars"] = low, high
        self._save_work()
        self.result.set_length_range(low, high)
        self._update_length_summary()

    # ----- 붙여넣기·메모·예시 창 -----
    def _open_plan_paste(self) -> None:
        dialog = PlanPasteDialog(self)
        if dialog.exec() != QDialog.Accepted:
            return
        found = dialog.result_activities()
        added = {area: merge_activities(self.work[area], items) for area, items in found.items()}
        self._save_work()
        self._load_area()
        if not any(added.values()):
            set_faded_text(self.status, "새로 추가한 활동이 없습니다. 이미 목록에 있거나 '영역' 칸을 찾지 못했습니다.")
            return
        summary = ", ".join(f"{area} {count}개" for area, count in added.items() if count)
        set_faded_text(self.status, f"활동을 추가했습니다: {summary}. 영역을 바꿔 가며 확인하세요.")

    def _names_for(self, count: int) -> list[str]:
        names = self.student_names() if self.student_names else []
        return [names[index] if index < len(names) and names[index] else f"학생 {index + 1}" for index in range(count)]

    def _open_notes(self) -> None:
        count = int(self.student_count.value())
        dialog = NotesDialog(self.area, self._names_for(count), self.state["notes"], self)
        if dialog.exec() != QDialog.Accepted:
            return
        # 학생 수보다 뒤에 있던 메모는 그대로 둡니다.
        kept = self.state["notes"][count:]
        notes = dialog.notes()
        if kept:
            notes = notes + [""] * (count - len(notes)) + kept
        self._set_state("notes", notes)

    def _open_examples(self) -> None:
        dialog = ExamplesDialog(self.area, self.state["examples"], self)
        if dialog.exec() == QDialog.Accepted:
            self._set_state("examples", dialog.value())

    def _update_status_line(self) -> None:
        checked = len(self.checked_activities())
        total = len(self.state["activities"])
        count = int(self.student_count.value())
        notes = sum(1 for note in self.state["notes"][:count] if note.strip())
        examples = len(example_lines(self.state["examples"]))
        self.list_status.setText(
            f"활동 {total}개 중 {checked}개 선택 · 학생별 메모 {notes}명 · 내 예시 문장 {examples}개"
        )
        self._update_buttons()

    # ----- AI 서비스 -----
    def refresh_from_settings(self) -> None:
        selected = self.provider.refresh_availability(self.secrets, self.settings.activity_provider)
        if selected:
            self.settings.activity_provider = selected
            self.model.set_provider(selected, self.settings.model_for(selected))
        else:
            self.model.clear()
        self.model.setEnabled(bool(selected))
        self._refresh_key_status()
        self._update_buttons()

    def refresh_api_keys(self) -> None:
        self.refresh_from_settings()

    def _on_provider_changed(self, provider: str) -> None:
        if not provider or not self.secrets.get_api_key(provider):
            return
        self.settings.activity_provider = provider
        self.settings.set_model(provider, self.model.set_provider(provider, self.settings.model_for(provider)))
        self._refresh_key_status()
        self.settings_changed.emit()

    def _on_model_changed(self, model_id: str) -> None:
        provider = self.provider.value()
        if provider:
            self.settings.set_model(provider, model_id)
            self.settings_changed.emit()

    def _refresh_key_status(self) -> None:
        provider = self.provider.value()
        if not provider:
            self.key_status.setText("API 키 없음")
            badge = "warning"
            set_faded_text(self.status, no_key_message())
        else:
            self.key_status.setText(self.secrets.key_status_text(provider))
            badge = "success"
        self.key_status.setProperty("badge", badge)
        self.key_status.style().unpolish(self.key_status)
        self.key_status.style().polish(self.key_status)

    def _manage_api_keys(self) -> None:
        dialog = ApiKeyManagerDialog(self.secrets, self)
        dialog.keys_changed.connect(self._on_api_keys_changed)
        dialog.exec()
        self.refresh_api_keys()

    def _on_api_keys_changed(self) -> None:
        self.refresh_api_keys()
        self.api_keys_changed.emit()

    # ----- 생성 -----
    def is_busy(self) -> bool:
        return self.worker is not None or any(worker.isRunning() for worker in self._abandoned)

    def _generate(self) -> None:
        self._start_generation([])

    def _regenerate_selected(self) -> None:
        cursor = self.result.textCursor()
        lines = selected_line_numbers(self.result.toPlainText(), cursor.selectionStart(), cursor.selectionEnd())
        if not lines:
            QMessageBox.information(self, "줄 선택 필요", "다시 생성할 줄을 결과에서 드래그해 선택하거나 그 줄에 커서를 두세요.")
            return
        self._start_generation(lines)

    def _fit_selected(self) -> None:
        cursor = self.result.textCursor()
        text = self.result.toPlainText()
        lines = selected_line_numbers(text, cursor.selectionStart(), cursor.selectionEnd())
        if not lines:
            QMessageBox.information(self, "줄 선택 필요", "글자 수를 맞출 줄을 결과에서 드래그해 선택하거나 그 줄에 커서를 두세요.")
            return
        all_lines = text.split("\n")
        low, high = self.state["min_chars"], self.state["max_chars"]
        targets = [index for index in lines if needs_fix(all_lines[index], low, high)]
        if not targets:
            QMessageBox.information(self, "이미 맞음", f"고른 줄은 이미 목표({low}~{high}자)에 맞습니다.")
            return
        self._start_generation(targets, fit_texts=[all_lines[index] for index in targets])

    def build_request(self, regenerate_lines: list[int]) -> GenerationRequest | None:
        activities = self.checked_activities()
        if not activities:
            QMessageBox.information(self, "활동 선택 필요", "평어에 쓸 활동을 하나 이상 체크하세요.")
            return None
        provider = self.provider.value()
        if not provider or not self.secrets.get_api_key(provider):
            QMessageBox.information(self, "API 키 필요", "선택한 AI 서비스의 API 키를 등록하세요.")
            return None
        notes = self.state["notes"]
        if regenerate_lines:
            lines = self.result.toPlainText().split("\n")
            previous = [line for index, line in enumerate(lines) if index not in regenerate_lines and line.strip()]
            numbers = [sum(1 for line in lines[: index + 1] if line.strip()) for index in regenerate_lines]
        else:
            previous = []
            numbers = list(range(1, int(self.student_count.value()) + 1))
        student_notes = [notes[number - 1] if number - 1 < len(notes) else "" for number in numbers]
        return GenerationRequest(
            provider=provider,
            model=self.model.model_id(),
            standards=[],
            student_count=len(numbers),
            sentence_count=self.state["per_student"],
            previous_outputs=previous,
            min_chars=self.state["min_chars"],
            max_chars=self.state["max_chars"],
            activity_area=self.area,
            activities=activities,
            activities_per_student=self.state["per_student"],
            student_notes=student_notes if any(note.strip() for note in student_notes) else [],
            examples=pick_examples(self.state["examples"], activities),
            custom_prompt=self.state["custom_prompt"],
        )

    def _start_generation(self, regenerate_lines: list[int], fit_texts: list[str] | None = None) -> None:
        if self.worker:
            return
        request = self.build_request(regenerate_lines)
        if not request:
            return
        if fit_texts:
            # 「글자 수 맞추기」: 내용은 두고 길이만 다듬습니다.
            request = replace(
                request,
                student_count=len(fit_texts),
                previous_outputs=[],
                student_notes=[],
                examples=[],
                length_fix_lines=fit_texts,
            )
        self._fitting = bool(fit_texts)
        self.settings.activity_provider = request.provider
        self.settings_changed.emit()
        self._requested_student_count = request.student_count
        self._regenerate_lines = list(regenerate_lines)
        self._worker_area = self.area
        if fit_texts:
            title = f"선택한 {len(fit_texts)}줄의 글자 수를 맞추고 있습니다"
        elif regenerate_lines:
            title = f"선택한 {request.student_count}줄을 다시 생성하고 있습니다"
        else:
            title = f"{self.area}활동 평어를 생성하고 있습니다"
        self.loading_title.setText(title)
        self.result_stack.setCurrentWidget(self.loading_state)
        set_faded_text(self.status, "생성 중...")
        self.worker = GenerationWorker(request, self.secrets.get_api_key(request.provider), self)
        self.worker.succeeded.connect(self._on_generated)
        self.worker.failed.connect(self._on_failed)
        self.worker.finished.connect(self._worker_finished)
        self.worker.retrying.connect(self._on_retrying)
        self._retry_note = ""
        self._started_at = time.monotonic()
        base, per_student = COMMENT_SECONDS.get(request.provider, DEFAULT_COMMENT_SECONDS)
        # 창체 평어는 교과 평어보다 길어서 넉넉하게 잡습니다.
        self._expected_seconds = (base + per_student * request.student_count) * 1.5
        self._update_elapsed()
        self._elapsed_timer.start()
        self.worker.start()
        self._update_buttons()

    def _update_elapsed(self) -> None:
        elapsed = time.monotonic() - self._started_at
        percent = estimated_progress(elapsed, self._expected_seconds)
        self.loading_progress.setValue(percent)
        remaining = int(self._expected_seconds - elapsed)
        if remaining > 0:
            text = f"약 {percent}% · {int(elapsed)}초 경과 · 약 {remaining}초 남음"
        else:
            text = f"{int(elapsed)}초 경과 · 예상보다 오래 걸리고 있습니다.\n응답이 없으면 5분 뒤 자동으로 멈추고 알려 드립니다."
        if self._retry_note:
            text += f"\n{self._retry_note}"
        self.elapsed_label.setText(text)

    def _on_retrying(self, message: str) -> None:
        self._retry_note = message
        self._update_elapsed()

    def _cancel_generation(self) -> None:
        worker = self.worker
        if not worker:
            return
        worker.succeeded.disconnect()
        worker.failed.disconnect()
        worker.finished.disconnect()
        worker.retrying.disconnect()
        self._abandoned.append(worker)
        worker.finished.connect(lambda done=worker: self._abandoned.remove(done))
        self._worker_finished()
        self._show_previous_result()
        set_faded_text(self.status, "생성을 취소했습니다. 이미 보낸 요청은 요금이 나올 수 있습니다.")

    def _worker_finished(self) -> None:
        self.worker = None
        self._elapsed_timer.stop()
        self._update_buttons()

    def _show_previous_result(self) -> None:
        has_result = bool(self.result.toPlainText().strip())
        self.result_stack.setCurrentWidget(self.result if has_result else self.empty_state)

    def _on_generated(self, result: GenerationResult) -> None:
        lines = self._regenerate_lines
        self._regenerate_lines = []
        fitting, self._fitting = self._fitting, False
        suffix = " · 자동 보정 1회 수행" if result.repaired else ""
        if result.length_fixed:
            suffix += f" · 글자 수 보정 {result.length_fixed}개"
        area = self._worker_area
        current = self.result.toPlainText() if area == self.area else self.results[area]
        if lines:
            if len(result.comments) != len(lines):
                QMessageBox.warning(
                    self, "평어 개수 확인",
                    f"{len(lines)}줄을 요청했지만 {len(result.comments)}개가 생성되어 기존 결과를 그대로 두었습니다.",
                )
                self._show_previous_result()
                return
            text = replace_lines(current, lines, result.comments)
            if fitting:
                message = f"{area}활동 " + fit_message(
                    result, self.work[area]["min_chars"], self.work[area]["max_chars"]
                )
            else:
                message = f"{area}활동 {len(lines)}줄을 다시 생성했습니다{suffix}"
        else:
            text = "\n".join(result.comments)
            message = f"{area}활동 평어 {len(result.comments)}개 생성 완료{suffix}"
        self.results[area] = text
        if area == self.area:
            self.result.setPlainText(text)
            self._show_previous_result()
        set_faded_text(self.status, message)
        requested = self._requested_student_count
        if not lines and requested and len(result.comments) != requested:
            QMessageBox.warning(
                self, "평어 개수 확인",
                f"학생 {requested}명을 요청했지만 평어가 {len(result.comments)}개 생성되었습니다.\n"
                "결과를 확인한 뒤 NEIS 입력 표에 넣거나 다시 생성하세요.",
            )

    def _on_failed(self, message: str) -> None:
        self._fitting = False
        self._regenerate_lines = []
        QMessageBox.critical(self, "생성 실패", message)
        self._show_previous_result()
        set_faded_text(self.status, "생성 실패")

    # ----- 결과 -----
    def _on_result_changed(self) -> None:
        self._update_length_summary()
        self._update_buttons()

    def _update_length_summary(self) -> None:
        lines = [line for line in self.result.toPlainText().split("\n") if line.strip()]
        self.length_summary.setText(length_summary(lines, self.state["min_chars"], self.state["max_chars"]))

    def _update_buttons(self) -> None:
        has_result = bool(self.result.toPlainText().strip()) and not self.worker
        ready = bool(self.checked_activities()) and bool(self.provider.value()) and not self.worker
        self.generate_button.setEnabled(ready)
        self.copy_button.setEnabled(has_result)
        self.apply_button.setEnabled(has_result)
        self.regenerate_button.setEnabled(has_result and ready)
        self.fit_button.setEnabled(has_result and ready)
        self.input_controls.button.setEnabled(has_result or self.input_controls.state != "idle")
        self.area_control.setEnabled(True)
        self.paste_button.setEnabled(not self.worker)

    def _copy_result(self) -> None:
        QApplication.clipboard().setText(self.result.toPlainText())
        set_faded_text(self.status, "생성 결과를 클립보드에 복사했습니다.")

    def _apply_result(self) -> None:
        comments = parse_comments(self.result.toPlainText())
        if not comments or not self.comment_sink:
            return
        count = self.comment_sink(comments)
        if count:
            set_faded_text(self.status, f"{self.area}활동 평어 {count}개를 NEIS 입력 표에 넣었습니다.")
        else:
            set_faded_text(self.status, "NEIS 표에 넣기를 취소했습니다.")

    def _on_input_tab_count_changed(self, count: int) -> None:
        self.settings.activity_tab_count = count
        self.settings_changed.emit()

    def _request_auto_input(self) -> None:
        comments = parse_comments(self.result.toPlainText())
        if comments:
            self.auto_input_requested.emit(comments, self.input_controls.value())

    def set_macro_status(self, state: str, text: str) -> None:
        self.input_controls.set_state(state)
        if text:
            set_faded_text(self.status, text)
        self._update_buttons()
