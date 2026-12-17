from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QBrush, QColor, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from neis_v4.grades import EFFORT, GOOD, GRADE_LEVELS, NORMAL, StudentGrades, parse_grade_table

# 잘함이 아닌 칸은 눈에 띄게 색을 칠합니다.
LEVEL_COLORS = {GOOD: None, NORMAL: "#FFF4D6", EFFORT: "#FDE2E1"}
# 키보드 1·2·3으로 바로 바꿉니다.
LEVEL_KEYS = {Qt.Key_1: GOOD, Qt.Key_2: NORMAL, Qt.Key_3: EFFORT}


class GradeDelegate(QStyledItemDelegate):
    """칸을 두 번 누르면 잘함·보통·노력요함 목록이 열립니다."""

    def createEditor(self, parent, _option, _index):
        editor = QComboBox(parent)
        editor.addItems(GRADE_LEVELS)
        return editor

    def setEditorData(self, editor, index) -> None:
        editor.setCurrentText(index.data() or GOOD)
        editor.showPopup()

    def setModelData(self, editor, model, index) -> None:
        model.setData(index, editor.currentText())


class GradesDialog(QDialog):
    """학생(행) × 영역(열) 평가 결과 표. 처음에는 모두 잘함입니다."""

    def __init__(self, names: list[str], domains: list[str], grades: StudentGrades, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("학생별 평가 결과")
        self.setMinimumSize(560, 520)
        self.domains = list(domains)

        guide = QLabel(
            "학생마다 '잘함' 영역의 성취기준으로만 평어를 씁니다. "
            "잘함 영역이 없으면 '보통' 영역으로, 보통도 없으면 '노력요함' 영역으로 긍정적으로 씁니다.\n"
            "· 영역 이름(열 제목)을 누르면 그 영역 전체가, 학생 번호를 누르면 그 학생 전체가 선택됩니다.\n"
            "· 엑셀에서 복사한 결과는 시작 칸을 누르고 Ctrl+V로 붙여 넣으세요. (잘함·보통·노력요함, 잘·보·노, 상·중·하)\n"
            "· 키보드 1·2·3을 누르면 선택한 칸이 잘함·보통·노력요함으로 바뀝니다."
        )
        guide.setObjectName("MutedLabel")
        guide.setWordWrap(True)

        self.table = QTableWidget(len(names), len(domains))
        self.table.setHorizontalHeaderLabels(domains)
        self.table.setVerticalHeaderLabels([f"{number}  {name}" for number, name in enumerate(names, 1)])
        self.table.setItemDelegate(GradeDelegate(self.table))
        self.table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.horizontalHeader().setMinimumSectionSize(90)
        for row in range(len(names)):
            for column, domain in enumerate(domains):
                item = QTableWidgetItem(grades.get(row + 1, {}).get(domain, GOOD))
                item.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(row, column, item)
                self._paint(item)
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.installEventFilter(self)

        tools = QHBoxLayout()
        tools.addWidget(QLabel("선택한 칸을"))
        for level in GRADE_LEVELS:
            button = QPushButton(level)
            button.setProperty("variant", "secondary")
            button.clicked.connect(lambda _checked=False, value=level: self.set_selected(value))
            tools.addWidget(button)
        tools.addStretch(1)
        reset = QPushButton("모두 잘함으로")
        reset.setProperty("variant", "ghost")
        reset.clicked.connect(self.reset_all)
        tools.addWidget(reset)

        self.status = QLabel()
        self.status.setObjectName("MutedLabel")
        self.status.setWordWrap(True)

        buttons = QHBoxLayout()
        buttons.addWidget(self.status, 1)
        cancel = QPushButton("취소")
        cancel.setProperty("variant", "secondary")
        cancel.clicked.connect(self.reject)
        save = QPushButton("저장")
        save.setProperty("variant", "primary")
        save.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(save)

        layout = QVBoxLayout(self)
        layout.addWidget(guide)
        layout.addLayout(tools)
        layout.addWidget(self.table, 1)
        layout.addLayout(buttons)
        self._update_status()

    # ----- 값 읽기·바꾸기 -----
    def grades(self) -> StudentGrades:
        """잘함이 아닌 칸만 돌려줍니다 {학생 번호: {영역: 결과}}."""
        result: StudentGrades = {}
        for row in range(self.table.rowCount()):
            for column, domain in enumerate(self.domains):
                level = self.table.item(row, column).text()
                if level != GOOD:
                    result.setdefault(row + 1, {})[domain] = level
        return result

    def set_selected(self, level: str) -> None:
        items = self.table.selectedItems()
        if not items and self.table.currentItem():
            items = [self.table.currentItem()]
        for item in items:
            item.setText(level)

    def reset_all(self) -> None:
        for row in range(self.table.rowCount()):
            for column in range(self.table.columnCount()):
                self.table.item(row, column).setText(GOOD)

    def paste_text(self, text: str) -> None:
        values = parse_grade_table(text)
        if not values:
            self.status.setText("붙여 넣을 평가 결과(잘함·보통·노력요함)를 찾지 못했습니다.")
            return
        start_row = max(self.table.currentRow(), 0)
        start_column = max(self.table.currentColumn(), 0)
        filled = unknown = overflow = 0
        for row_offset, row_values in enumerate(values):
            for column_offset, level in enumerate(row_values):
                row, column = start_row + row_offset, start_column + column_offset
                if row >= self.table.rowCount() or column >= self.table.columnCount():
                    overflow += 1
                elif level is None:
                    unknown += 1
                else:
                    self.table.item(row, column).setText(level)
                    filled += 1
        note = f"붙여넣기 완료 · {filled}칸"
        if unknown:
            note += f" · 알아보지 못해 건너뛴 칸 {unknown}개"
        if overflow:
            note += f" · 표 밖이라 버린 칸 {overflow}개(학생 수·영역 수를 확인하세요)"
        self._update_status(note)

    # ----- 화면 -----
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.table and event.type() == QEvent.KeyPress:
            if event.matches(QKeySequence.Paste):
                self.paste_text(QApplication.clipboard().text())
                return True
            if event.key() in LEVEL_KEYS and not event.modifiers() & ~Qt.KeypadModifier:
                self.set_selected(LEVEL_KEYS[event.key()])
                return True
        return super().eventFilter(watched, event)

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if item.text() not in GRADE_LEVELS:
            item.setText(GOOD)
            return
        self._paint(item)
        self._update_status()

    @staticmethod
    def _paint(item: QTableWidgetItem) -> None:
        color = LEVEL_COLORS.get(item.text())
        item.setBackground(QBrush(QColor(color)) if color else QBrush())

    def _update_status(self, note: str = "") -> None:
        lower = sorted(self.grades())
        if lower:
            shown = ", ".join(map(str, lower[:10])) + (f" 외 {len(lower) - 10}명" if len(lower) > 10 else "")
            text = f"잘함이 아닌 영역이 있는 학생 {len(lower)}명 ({shown}번)"
        else:
            text = "모든 학생이 모든 영역 잘함입니다."
        self.status.setText(f"{note}\n{text}" if note else text)
