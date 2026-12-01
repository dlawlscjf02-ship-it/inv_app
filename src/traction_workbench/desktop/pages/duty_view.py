"""Selectable source-backed operating points, adaptive time brackets, design changes and test requests."""

from __future__ import annotations

import json

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from . import duty_selection

POINTS = {"cells", "queries"}
LABEL = {
    "PASS": ("충족", "Pass"),
    "FAIL": ("위반", "Fail"),
    "UNKNOWN": ("미확정", "Unknown"),
    "NOT_EVALUATED": ("미평가", "Not assessed"),
    "gained": ("새로 충족", "Gained"),
    "lost": ("충족 상실", "Lost"),
    "common_pass": ("공통 충족", "Both pass"),
    "common_fail": ("공통 위반", "Both fail"),
    "undetermined": ("미확정", "Unresolved"),
    "synthetic": ("합성", "Synthetic"),
    "measured": ("실측", "Measured"),
    "mixed": ("혼합", "Mixed"),
    "supplier": ("공급사", "Supplier"),
    "estimated": ("추정", "Estimated"),
    "company_model": ("회사 모델", "Company model"),
    "product": ("제품", "Product"),
    "customer": ("고객", "Customer"),
}
VIEWS = (
    ("queries", "고객 지정 조건", "Customer duties"),
    ("cells", "계산한 운전점", "Sampled operating points"),
    ("boundaries", "지속시간 경계", "Duration boundaries"),
    ("comparisons", "설계 변경 전후", "Design changes"),
    ("next_tests", "다음 시험", "Next tests"),
)
POINT_HEADERS = (
    "조건 / 요구",
    "설계",
    "부하 s",
    "모델",
    "시험 관측",
    "실측 입증",
    "변경 영향",
    "축 rpm",
    "축 N·m",
)
HEADERS = {
    "cells": POINT_HEADERS,
    "queries": POINT_HEADERS,
    "boundaries": ("조건", "설계", "모델 충족 / 위반 s", "시험 충족 / 위반 s", "실측 충족 / 위반 s"),
    "comparisons": ("비교 제품", "새로 충족", "충족 상실", "공통 충족", "공통 위반", "미확정"),
    "next_tests": ("시험", "설계", "부하 s", "관측량", "선택 근거"),
}
EN_HEADERS = {
    "cells": (
        "Condition",
        "Design",
        "Load s",
        "Model",
        "Observation",
        "Measured",
        "Change",
        "Shaft rpm",
        "Shaft N·m",
    ),
    "boundaries": (
        "Profile",
        "Design",
        "Model pass / fail s",
        "Observed pass / fail s",
        "Measured pass / fail s",
    ),
    "comparisons": ("Design", "Gained", "Lost", "Both pass", "Both fail", "Undetermined"),
    "next_tests": ("Test", "Design", "Load s", "Measure", "Reason"),
}
EN_HEADERS["queries"] = EN_HEADERS["cells"]
for _section, _columns in duty_selection.HEADERS.items():
    HEADERS[_section] = tuple(t[0] for t in _columns)
    EN_HEADERS[_section] = tuple(t[1] for t in _columns)


def word(value):
    return tr(*LABEL[value]) if value in LABEL else value


def observed(evidence):
    origins = sorted(
        {word(rec.get("origin") or "UNKNOWN") for rec in evidence.get("records", []) if rec.get("matched")}
    )
    if not origins:
        return tr("미관측", "Unobserved")
    return " / ".join(origins) + " " + word(evidence.get("observed_status", "UNKNOWN"))


def shown(value):
    if value is None or value == "":
        return "—"
    if isinstance(value, float):
        return f"{value:.7g}"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def category(row, design):
    matches = [x for x in row.get("comparisons", []) if x["design_id"] == design]
    return matches[0]["category"] if matches else None


def _key(row):
    return row.get("profile_id", row.get("id", ""))


class ResultTable(QAbstractTableModel):
    """Render only requested cells. Each entry points at immutable records in the selected run."""

    def __init__(self, parent):
        super().__init__(parent)
        self.section = "queries"
        self.rows = []

    def assign(self, section, rows):
        self.beginResetModel()
        self.section = section
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(HEADERS[self.section])

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return tr(HEADERS[self.section][section], EN_HEADERS[self.section][section])
        return None

    def values(self, entry):
        _, row, design, result = entry
        if self.section in duty_selection.SECTIONS:
            return duty_selection.values(self.section, design, row, word, shown)
        if self.section in POINTS:
            c = row["condition"]
            e = result.get("evidence", {})
            return (
                _key(row),
                design,
                c.get("load_s"),
                word(result["status"]),
                observed(e),
                word(e.get("status", "UNKNOWN")),
                word(category(row, design)),
                c.get("speed_rpm"),
                c.get("torque_Nm"),
            )
        if self.section == "boundaries":
            return (
                _key(row),
                design,
                *(
                    f"{shown(layer.get('longest_sampled_pass_s'))} / {shown(layer.get('first_sampled_fail_s'))}"
                    for layer in (row, row.get("observed", {}), row.get("physical", {}))
                ),
            )
        if self.section == "comparisons":
            return (
                design,
                *(row["counts"][key] for key in ("gained", "lost", "common_pass", "common_fail", "undetermined")),
            )
        return (
            row.get("title", _key(row)),
            design,
            row.get("condition", {}).get("load_s"),
            row.get("measure"),
            row.get("reason"),
        )

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        if role in (Qt.DisplayRole, Qt.ToolTipRole):
            return shown(self.values(self.rows[index.row()])[index.column()])
        if role == Qt.ForegroundRole and self.section in POINTS and index.column() in (3, 5):
            _, _, _, r = self.rows[index.row()]
            state = r["status"] if index.column() == 3 else r.get("evidence", {}).get("status", "UNKNOWN")
            if state in ("PASS", "FAIL"):
                return QColor("#176948" if state == "PASS" else "#a93529")
        return None


class DutyView(QWidget):
    selected = Signal()
    plot_requested = Signal()
    action_requested = Signal(str)

    def __init__(self):
        super().__init__()
        self.run = None
        self._query_id = None
        self._pending_section = None
        self._boundary_sample = None
        self._preferred = None
        self.fork_path = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        filters = QHBoxLayout()
        layout.addLayout(filters)
        self.section = QComboBox()
        self.section.setMinimumContentsLength(13)
        self.section.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.section.setAccessibleName(tr("운전 영역 근거 종류", "Duty result section"))
        for key, ko, en in VIEWS:
            self.section.addItem(tr(ko, en), key)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText(tr("조건명 또는 설계 찾기", "Find a condition or design"))
        self.filter.setClearButtonEnabled(True)
        self.outcome = QComboBox()
        self.outcome.setAccessibleName(tr("판정 또는 변경 영향", "Outcome or design change"))
        self.outcome.addItem(tr("모든 판정", "All outcomes"), None)
        for k in ("gained", "lost", "PASS", "FAIL", "UNKNOWN"):
            self.outcome.addItem(word(k), k)
        self.question_scope = QComboBox()
        for text, key in (
            (tr("고객 직접 질의", "Customer queries"), "direct"),
            (tr("모든 실물 질문", "All physical questions"), "all"),
            (tr("미배정된 질문", "Unassigned questions"), "deferred"),
        ):
            self.question_scope.addItem(text, key)
        self.question_scope.setVisible(False)
        self.question_scope.currentIndexChanged.connect(self.refresh)
        for widget in (self.section, self.outcome, self.question_scope, self.filter):
            filters.addWidget(widget, 1 if widget is self.filter else 0)
        self.table = QTableView()
        self.model = ResultTable(self.table)
        self.table.setModel(self.model)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        layout.addWidget(self.table, 3)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        self.count = QLabel()
        bar.addWidget(self.count, 1)
        self.show_plot = QPushButton(tr("선택 운전점 그래프", "Plot selected point"))
        self.show_plot.clicked.connect(self.plot_requested)
        bar.addWidget(self.show_plot)
        self.actions = []
        for _ in range(3):
            button = QPushButton()
            button.hide()
            button.clicked.connect(
                lambda checked=False, b=button: self.action_requested.emit(b.property("dutyAction"))
            )
            bar.addWidget(button)
            self.actions.append(button)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        layout.addWidget(self.detail, 2)
        self.section.currentIndexChanged.connect(self.refresh)
        self.filter.textChanged.connect(self.refresh)
        self.outcome.currentIndexChanged.connect(self.refresh)
        self.table.selectionModel().currentChanged.connect(self.inspect)

    def prefer_query(self, name):
        self._query_id = name

    def show_section(self, section):
        index = self.section.findData(section)
        if index >= 0:
            with QSignalBlocker(self.filter), QSignalBlocker(self.outcome):
                self.filter.clear()
                self.outcome.setCurrentIndex(0)
            self.section.setCurrentIndex(index)
            self.refresh()

    def after_calculation(self, section):
        self._pending_section = section

    def set_run(self, run, design, current=True):
        new = self.run is not run
        self.run = run
        self.current = current
        if new:
            self._boundary_sample = None
            self.fork_path = None
            with QSignalBlocker(self.section), QSignalBlocker(self.outcome), QSignalBlocker(self.filter):
                rich = isinstance(run["result"].get("decision"), dict)
                self.section.clear()
                for key, ko, en in (*duty_selection.VIEWS, *VIEWS) if rich else VIEWS:
                    if key == "source_rows" and not run["result"]["decision"]["scope"].get("source_lines"):
                        continue
                    self.section.addItem(tr(ko, en), key)
                first = (
                    self._pending_section
                    if rich and self._pending_section
                    else "decision"
                    if rich
                    else "queries"
                    if run["result"].get("queries")
                    else "cells"
                )
                self._pending_section = None
                self.section.setCurrentIndex(self.section.findData(first))
                self.outcome.setCurrentIndex(0)
                self.filter.clear()
                with QSignalBlocker(self.question_scope):
                    self.question_scope.setCurrentIndex(0 if run["result"].get("queries") else 1)
        self._preferred = design
        self.refresh()
        if self._query_id:
            found = self.select_point("queries", self._query_id, design)
            if found:
                self._query_id = None

    def entry(self):
        i = self.table.currentIndex().row()
        return self.model.rows[i] if 0 <= i < len(self.model.rows) else None

    def condition(self):
        row = self.entry()
        if row and self.section.currentData() == "boundaries" and self._boundary_sample:
            index, name, duration = self._boundary_sample
            if (row[0], row[2]) == (index, name):
                point = next(
                    (
                        entry["condition"]
                        for entry in self.run["result"]["cells"]
                        if entry["profile_id"] == row[1]["profile_id"]
                    ),
                    None,
                )
                if point:
                    return {**point, "load_s": duration}
        return row[1].get("condition") if row else None

    def design_id(self):
        row = self.entry()
        return row[2] if row else None

    def headline(self):
        entry = self.entry()
        if self.section.currentData() == "decision":
            return duty_selection.headline(self.run["result"]["decision"])
        if self.section.currentData() == "repairs" and entry:
            option = entry[1]
            return (
                duty_selection.change_label(option, shown)
                + "   |   "
                + tr("직접 질의", "Direct duties")
                + " "
                + word(option["after"]["status"])
                + " · "
                + tr("원 RFQ 포함", "Including source RFQ")
                + " "
                + duty_selection.source_word(option, word)
            )
        if not entry or self.section.currentData() not in POINTS:
            return self.run["result"]["summary"]
        _, row, design, result = entry
        condition = row["condition"]
        return (
            f"{design} · {shown(condition.get('torque_Nm'))} N·m · {shown(condition.get('load_s'))} s × {shown(condition.get('cycles'))}   |   "
            + tr("모델", "Model")
            + " "
            + word(result["status"])
            + " · "
            + tr("실측", "Measured")
            + " "
            + word(result.get("evidence", {}).get("status", "UNKNOWN"))
        )

    def select_design(self, design):
        if not design or self.design_id() == design:
            return
        active = self.entry()
        rows = self.model.rows
        i = next(
            (
                i
                for i, entry in enumerate(rows)
                if entry[2] == design
                and active
                and _key(active[1]) == _key(entry[1])
                and active[1].get("load_s") == entry[1].get("load_s")
            ),
            None,
        )
        if i is None:
            i = next((i for i, entry in enumerate(rows) if entry[2] == design), None)
        if i is not None:
            self.table.selectRow(i)

    def select_point(self, section, key, design, load_s=None):
        if self.section.currentData() != section:
            self.section.setCurrentIndex(self.section.findData(section))
        for i, (index, row, name, _) in enumerate(self.model.rows):
            if (
                _key(row) == key
                and name == design
                and (
                    load_s is None
                    or row.get("condition", {}).get("load_s") == load_s
                    or section == "boundaries"
                    and any(p["load_s"] == load_s for p in row["samples"])
                )
            ):
                if section == "boundaries" and load_s is not None:
                    self._boundary_sample = index, name, load_s
                self.table.selectRow(i)
                self.inspect()
                return True
        return False

    def refresh(self, *_):
        if not self.run:
            return
        s = self.section.currentData()
        rows = []
        old = self.entry()
        self.outcome.setVisible(s in POINTS)
        self.question_scope.setVisible(s == "test_questions")
        needle = self.filter.text().strip().casefold()
        outcome = self.outcome.currentData() if s in POINTS else None
        book = self.run["result"]
        data = duty_selection.records(book, s) if s in duty_selection.SECTIONS else book.get(s, [])
        for index, row in enumerate(data):
            if s == "test_questions":
                group = self.question_scope.currentData()
                if (
                    group == "direct"
                    and not row.get("query_ids")
                    or group == "deferred"
                    and (row.get("card_id") is not None or row.get("physical_status") != "UNKNOWN")
                ):
                    continue
            if s in duty_selection.SECTIONS:
                name = duty_selection.design_id(book, s, row)
                if s == "repairs" and not name:
                    name = (self.run["task"]["input"].get("repair_policy") or {}).get("design_id", "")
                entries = [(index, row, name, {})]
            elif s in POINTS:
                entries = [(index, row, r["design_id"], r) for r in row["results"]]
            elif s == "next_tests":
                entries = [(index, row, name, {}) for name in row.get("design_ids", [])]
            else:
                entries = [(index, row, row["design_id"], {})]
            for entry in entries:
                _, _, name, result = entry
                if (
                    needle
                    and needle
                    not in (
                        name
                        + " "
                        + str(_key(row))
                        + " "
                        + str(row.get("title", ""))
                        + " "
                        + str(result.get("limiter", ""))
                    ).casefold()
                ):
                    continue
                if outcome and outcome not in (result.get("status"), category(row, name)):
                    continue
                rows.append(entry)
        self.model.assign(s, rows)
        if s in duty_selection.SECTIONS and len(rows) <= 6:
            head = self.table.horizontalHeader().sizeHint().height()
            scroll = self.table.horizontalScrollBar().sizeHint().height()
            self.table.setMaximumHeight(
                head + max(1, len(rows)) * self.table.verticalHeader().defaultSectionSize() + scroll + 4
            )
        else:
            self.table.setMaximumHeight(16777215)
        widths = (
            (150, 121, 138, 116, 104)
            if s == "decision"
            else (184, 135, 120, 68, 133)
            if s == "repairs"
            else (195, 110, 110, 100, 105)
            if s in ("test_plan", "test_questions")
            else (120, 113, 60, 65, 84, 78, 79, 70, 70)
            if s in POINTS
            else (114, 126, 140, 140, 140)
            if s == "boundaries"
            else (148, 148, 118, 118, 95, 95)
        )
        for col, width in enumerate(widths):
            if col < self.model.columnCount():
                self.table.setColumnWidth(col, width)
        self.count.setText(f"{len(rows)} " + tr("개 기록", "records"))
        index = next((i for i, r in enumerate(rows) if old and r[1] is old[1] and r[2] == old[2]), None)
        if index is None:
            index = next((i for i, r in enumerate(rows) if r[2] == self._preferred), 0)
        if rows:
            self.table.selectRow(index)
        else:
            self.inspect()

    def inspect(self, *_):
        item = self.entry()
        s = self.section.currentData()
        self.show_plot.setVisible(s not in duty_selection.SECTIONS)
        actions = []
        if s == "decision":
            has_search = (
                item
                and self.run["task"]["input"].get("repair_policy", {}).get("design_id") == item[2]
                and self.run["result"].get("repairs")
            )
            actions = [
                (
                    "witness",
                    tr("요구·원인 열기", "Inspect requirement"),
                    bool(item and duty_selection.first_witness(item[1])),
                ),
                (
                    "repairs" if has_search else "search",
                    tr("계산한 변경안", "Evaluated changes")
                    if has_search
                    else tr("설계 변경 탐색", "Explore changes"),
                    bool(item and self.current),
                ),
                ("tests", tr("실물 시험 계획", "Plan bench tests"), True),
            ]
        elif s == "repairs":
            actions = [
                ("search", tr("변경 범위 편집", "Set search bounds"), self.current),
                (
                    "fork",
                    tr("선택안 새 연구로 검증", "Evaluate change in new study"),
                    bool(item and self.current),
                ),
            ]
            if self.fork_path:
                actions.append(("open_fork", tr("저장한 변경 연구 열기", "Open saved change study"), True))
        elif s in ("test_plan", "test_questions"):
            actions = [
                ("plan", tr("시간·시편 편집", "Edit budget and articles"), self.current),
                (
                    "questions" if s == "test_plan" else "tests",
                    tr("질의별 배정 확인", "Review duty assignments")
                    if s == "test_plan"
                    else tr("배정 시험 카드", "Assigned tests"),
                    True,
                ),
                (
                    "card",
                    tr("선택 시험 카드 저장", "Export selected card"),
                    bool(item and s == "test_plan" and self.current),
                ),
            ]
        for i, button in enumerate(self.actions):
            button.setVisible(i < len(actions))
            if i < len(actions):
                key, title, enabled = actions[i]
                button.setText(title)
                button.setProperty("dutyAction", key)
                button.setEnabled(enabled)
        self.show_plot.setEnabled(bool(item and s in (*POINTS, "boundaries", "next_tests")))
        if s in duty_selection.SECTIONS:
            self.detail.setPlainText(
                duty_selection.describe(
                    s, self.run["result"], item[1] if item else None, item[2] if item else None, word, shown
                )
            )
            self.selected.emit()
            return
        if not item:
            self.detail.clear()
            self.selected.emit()
            return
        _, row, design, r = item
        lines = []

        def line(k, v):
            lines.append(k + "   " + shown(v))

        if s in POINTS or s == "next_tests":
            c = row["condition"]
            line(tr("선택 조건", "Selected condition"), _key(row) + " · " + design)
            line(
                tr("감속기 출력축", "Reducer output"),
                f"{shown(c.get('speed_rpm'))} rpm   {shown(c.get('torque_Nm'))} N·m",
            )
            line(
                tr("인버터 DC 단자 · 냉각수 · 기어유", "Inverter DC terminal · coolant · gear oil"),
                f"{shown(c.get('dc_V'))} V   {shown(c.get('coolant_C'))} °C   {shown(c.get('oil_C'))} °C",
            )
            line(
                tr("부하 · 영토크 휴지 · 반복", "Load · zero-torque rest · cycles"),
                f"{shown(c.get('load_s'))} s   {shown(c.get('rest_s'))} s   × {shown(c.get('cycles'))}",
            )
            initial = c.get("initial") or {}
            if initial.get("kind") == "equilibrium":
                initial_text = (
                    tr("냉각수 평형", "Equilibrium with coolant") + f" ({shown(c.get('coolant_C'))} °C)"
                )
            elif initial.get("kind") == "steady_state_at":
                initial_text = (
                    tr("초기 정상 운전점", "Initial steady point")
                    + f" {shown(initial.get('speed_rpm'))} rpm · {shown(initial.get('torque_Nm'))} N·m"
                )
            else:
                initial_text = initial.get("nodes_C")
            line(tr("초기 열 상태", "Initial thermal state"), initial_text)
        if s in POINTS:
            e = r.get("evidence", {})
            line(
                tr("모델 · 부품 자료 종류", "Model · component data origin"),
                shown(word(r["status"])) + " · " + shown(word(r.get("origin"))),
            )
            limiting = next((item for item in r.get("checks", []) if item.get("id") == r.get("limiter")), {})
            line(tr("제한 요인", "Limiting constraint"), limiting.get("label") or r.get("limiter"))
            if limiting.get("actual") is not None and limiting.get("limit") is not None:
                line(
                    tr("계산값 / 한계", "Calculated / limit"),
                    f"{shown(limiting['actual'])} / {shown(limiting['limit'])} {limiting.get('unit', '')}",
                )
            line(tr("판정 근거", "Rationale"), r.get("detail"))
            line(
                tr("실측 입증 · 관측값 판정", "Measured evidence · observed verdict"),
                shown(word(e.get("status", "UNKNOWN"))) + " · " + observed(e),
            )
            for record in e.get("records", []):
                line(
                    tr("시험 기록", "Acquisition"),
                    f"{record.get('id')} · {record.get('origin')} · {word(record.get('status'))} · {record.get('reason', record.get('detail', ''))}",
                )
            if e.get("model_conflict"):
                line(tr("모델과 시험 불일치", "Model and observation disagree"), e["model_conflict"])
            for key, label, en in (
                ("winding_peak_C", "권선 최고 온도 (°C)", "Peak winding temperature (°C)"),
                ("junction_peak_C", "접합 최고 온도 (°C)", "Peak junction temperature (°C)"),
                ("min_thermal_margin_K", "가장 작은 열 여유 (K)", "Minimum thermal margin (K)"),
                ("current_peak_A", "상전류 피크 (A)", "Peak phase current (A)"),
                ("delivered_torque_Nm", "전달 출력축 토크 (N·m)", "Delivered output torque (N·m)"),
            ):
                if r.get("metrics", {}).get(key) is not None:
                    line(tr(label, en), r["metrics"][key])
            for check in r.get("checks", []):
                if check.get("status") in ("FAIL", "UNKNOWN"):
                    line(
                        shown(check.get("label", check.get("id"))),
                        f"{word(check['status'])} · {shown(check.get('actual'))} / {shown(check.get('limit'))} {check.get('unit', '')}",
                    )
            line(tr("제품 데이터 SHA-256", "Product data SHA-256"), r["design_key"])
        elif s == "boundaries":
            selected = self.condition()
            if selected:
                line(tr("그래프에서 선택한 시간 (s)", "Selected graph sample (s)"), selected["load_s"])
            line(tr("탐색한 시간 범위", "Investigated duration range"), f"{row['min_s']:g}…{row['max_s']:g} s")
            for label, layer in (
                (tr("모델", "Model"), row),
                (tr("시험 관측", "Observation"), row.get("observed", {})),
                (tr("실측 입증", "Measured"), row.get("physical", {})),
            ):
                line(
                    label + " · " + tr("최장 충족 / 첫 위반 표본 (s)", "Longest pass / first fail sample (s)"),
                    f"{shown(layer.get('longest_sampled_pass_s'))} / {shown(layer.get('first_sampled_fail_s'))}",
                )
                for b in layer.get("transitions", []):
                    line(
                        tr("전이 구간", "Transition bracket"),
                        f"{b['low_s']:g} s {word(b['low_status'])}  →  {b['high_s']:g} s {word(b['high_status'])}",
                    )
                line(label + " · " + tr("미확정 표본 (s)", "Unresolved samples (s)"), layer.get("unknown_s"))
            line(tr("시간 경계 해상도 (s)", "Boundary resolution (s)"), row.get("resolution_s"))
        elif s == "next_tests":
            line(tr("시험 계획 ID", "Test ID"), row["id"])
            for record in row.get("acquisitions", []):
                if record.get("required_changes"):
                    line(tr("시험 전 필요한 조치", "Required before testing"), record["required_changes"])
            for k, ko, en in (
                ("measure", "측정할 물리량", "Measurement"),
                ("predictions", "설계별 예측", "Predictions"),
                ("decision_rule", "결정 기준", "Decision rule"),
                ("reason", "시험 선정 근거", "Reason"),
            ):
                line(tr(ko, en), row.get(k))
        else:
            line(tr("비교 기준", "Compared against"), self.run["result"]["baseline_id"])
            for k, v in row["counts"].items():
                line(word(k), v)
        self.detail.setPlainText("\n".join(lines))
        self.selected.emit()
