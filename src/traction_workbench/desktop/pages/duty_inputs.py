"""Unit-labelled editors for profiles, exact customer queries, thermal starting states and product controls."""

from __future__ import annotations

import copy
import math
import re

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...errors import InputValidationError
from ...i18n import tr
from .decision_inputs import DecisionInputs

FIELDS = (
    ("id", "조건명", "Profile"),
    ("speed_rpm", "출력축 rpm", "Output rpm"),
    ("torque_Nm", "출력축 N·m", "Output N·m"),
    ("dc_V", "DC 단자 V", "DC terminal V"),
    ("coolant_C", "냉각수 °C", "Coolant °C"),
    ("oil_C", "기어유 °C", "Gear oil °C"),
    ("rest_s", "영토크 휴지 s", "Zero-torque rest s"),
    ("cycles", "반복 회수", "Cycles"),
)
INITIAL = {
    "equilibrium": ("냉각수 온도와 평형", "Equilibrium with coolant"),
    "steady_state_at": ("지정 운전점의 정상 온도", "Steady state at a specified point"),
    "node_temperatures": ("층별 초기 온도", "Initial layer temperatures"),
}


def _value(raw, field):
    if field == "id":
        if raw.strip():
            return raw.strip()
    else:
        if not raw.strip() and field in {k for k, _, _ in FIELDS if k != "id"}:
            return None
        try:
            value = float(raw)
        except (ValueError, TypeError):
            value = math.nan
        if math.isfinite(value):
            if field == "cycles" and value.is_integer() and value >= 1:
                return int(value)
            if field != "cycles":
                return value
    raise InputValidationError(tr("입력값을 확인하세요", "Check this value") + f" · {field}")


def _list(text):
    words = [word for word in re.split(r"[\s,]+", text.strip()) if word]
    if not words:
        raise InputValidationError(tr("하나 이상의 값을 입력하세요.", "Enter at least one value."))
    return [_value(word, "value") for word in words]


def _widget(dialog, layout):
    error = QLabel()
    error.setWordWrap(True)
    layout.addWidget(error)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)

    def accept():
        try:
            dialog.read()
        except (KeyError, ValueError, TypeError) as exc:
            error.setText(str(exc))
        else:
            dialog.accept()

    buttons.accepted.connect(accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    dialog.buttons = buttons
    dialog.error = error


class DesignPair(QDialog):
    def __init__(self, parent, reference, candidates):
        super().__init__(parent)
        self.reference = reference
        self.setWindowTitle(tr("운전 영역을 비교할 제품", "Products for the envelope comparison"))
        self.setMinimumWidth(500)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        form.addRow(tr("선택한 기준 제품", "Selected reference"), QLabel(reference))
        self.alternative = QComboBox()
        for name in sorted(candidates, key=lambda value: value == reference):
            self.alternative.addItem(name, name)
        form.addRow(tr("비교 제품", "Comparison product"), self.alternative)
        self.limit = QLineEdit()
        self.limit.setPlaceholderText(
            tr("공란이면 선택 제품의 정격 사용", "Leave empty to use the selected product rating")
        )
        form.addRow(tr("비교 제품 제어 상한 (A 피크)", "Comparison control cap (peak A)"), self.limit)
        _widget(self, layout)

    def read(self):
        self.cap = _value(self.limit.text(), "current_limit_A_peak") if self.limit.text().strip() else None
        if (
            self.cap is not None
            and self.cap < 0
            or self.alternative.currentData() == self.reference
            and self.cap is None
        ):
            raise InputValidationError(
                tr(
                    "다른 조합을 선택하거나 비교할 제어 상한을 0 A 이상으로 입력하세요.",
                    "Select different hardware or enter a nonnegative current cap.",
                )
            )


class InitialEditor(QDialog):
    def __init__(self, parent, initial):
        super().__init__(parent)
        self.setWindowTitle(tr("반복 시작 시 열 상태", "Thermal state before the first cycle"))
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.mode = QComboBox()
        self.mode.addItem(tr("근거 미입력", "Unspecified"), None)
        for value, label in INITIAL.items():
            self.mode.addItem(tr(*label), value)
        self.mode.setCurrentIndex(self.mode.findData(initial.get("kind")))
        form.addRow(tr("초기 상태", "Initial state"), self.mode)
        self.fields = {}
        for key, label, value in (
            ("speed_rpm", tr("출력축 속도 (rpm)", "Output speed (rpm)"), initial.get("speed_rpm")),
            ("torque_Nm", tr("출력축 토크 (N·m)", "Output torque (N·m)"), initial.get("torque_Nm")),
            (
                "winding",
                tr("권선 층별 온도 (°C)", "Winding layer temperatures (°C)"),
                initial.get("nodes_C", {}).get("winding"),
            ),
            (
                "junction",
                tr("접합 층별 온도 (°C)", "Junction layer temperatures (°C)"),
                initial.get("nodes_C", {}).get("junction"),
            ),
        ):
            widget = QLineEdit(
                ", ".join(map(str, value)) if isinstance(value, list) else "" if value is None else str(value)
            )
            form.addRow(label, widget)
            self.fields[key] = widget

        def update():
            mode = self.mode.currentData()
            for key, field in self.fields.items():
                form.setRowVisible(
                    field,
                    mode == ("steady_state_at" if key in ("speed_rpm", "torque_Nm") else "node_temperatures"),
                )

        self.mode.currentIndexChanged.connect(update)
        update()
        _widget(self, layout)

    def read(self):
        kind = self.mode.currentData()
        if kind is None:
            self.initial = None
            return
        if kind not in INITIAL:
            raise InputValidationError(tr("초기 열 상태를 선택하세요.", "Select the thermal starting condition."))
        self.initial = {"kind": kind}
        if kind == "steady_state_at":
            self.initial.update({k: _value(self.fields[k].text(), k) for k in ("speed_rpm", "torque_Nm")})
        if kind == "node_temperatures":
            self.initial["nodes_C"] = {k: _list(self.fields[k].text()) for k in ("winding", "junction")}


def _initial_button(parent, initial):
    b = QPushButton()

    def show_value(value):
        b.initial = copy.deepcopy(value)
        b.setText(
            tr(*INITIAL[value["kind"]])
            if value and value.get("kind") in INITIAL
            else tr("초기 상태 미정", "Initial state unspecified")
        )

    show_value(initial)

    def edit():
        dlg = InitialEditor(parent, b.initial or {})
        if dlg.exec() == QDialog.Accepted:
            show_value(dlg.initial)

    b.clicked.connect(edit)
    return b


class QueryInputs(QDialog):
    def __init__(self, parent, body, selected=None):
        super().__init__(parent)
        self.setWindowTitle(tr("고객의 운전점과 반복 부하를 직접 계산", "Evaluate an exact customer duty"))
        self.setMinimumWidth(440)
        self.original = copy.deepcopy(body)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.existing = QComboBox()
        self.existing.addItem(tr("새 고객 조건", "New customer duty"), None)
        for entry in body.get("queries", []):
            self.existing.addItem(entry["id"], entry)
        form.addRow(tr("조회할 요구", "Customer duty"), self.existing)
        self.fields = {}
        self.initial_holder = QHBoxLayout()
        for key, ko, en in (*FIELDS, ("load_s", "부하 지속시간 s", "Loaded seconds")):
            field = QLineEdit()
            self.fields[key] = field
            form.addRow(tr(ko, en), field)
        form.addRow(tr("초기 열 상태", "Initial thermal state"), self.initial_holder)
        self.initial = None
        start = dict(selected or body["profiles"][0])
        start["id"] = ""

        def load():
            row = self.existing.currentData() or start
            for key, field in self.fields.items():
                field.setText("" if row.get(key) is None else str(row[key]))
            if self.initial:
                self.initial_holder.removeWidget(self.initial)
                self.initial.deleteLater()
            self.initial = _initial_button(self, row.get("initial", {}))
            self.initial_holder.addWidget(self.initial)

        self.existing.currentIndexChanged.connect(load)
        queries = body.get("queries", [])
        if selected:
            for i, entry in enumerate(queries):
                if all(entry.get(k) == v for k, v in selected.items() if k != "id"):
                    self.existing.setCurrentIndex(i + 1)
                    break
        elif queries:
            self.existing.setCurrentIndex(1)
        load()
        _widget(self, layout)

    def read(self):
        row = {_key: _value(field.text(), _key) for _key, field in self.fields.items()}
        if (
            row["load_s"] <= 0
            or row["rest_s"] is not None
            and row["rest_s"] < 0
            or row["dc_V"] is not None
            and row["dc_V"] <= 0
        ):
            raise InputValidationError(
                tr(
                    "부하시간과 전압은 양수, 휴지시간은 0 이상으로 입력하세요.",
                    "Use positive load time and voltage, and nonnegative rest.",
                )
            )
        self.entry = dict(row, initial=copy.deepcopy(self.initial.initial))


class DutyInputs(QDialog):
    def __init__(self, parent, body, *, focus=None, design=None):
        super().__init__(parent)
        from .duty_planning_inputs import BenchSettings, SearchBounds

        self.setWindowTitle(tr("제품 운전 영역의 조건과 설계 제어", "Product operating conditions and controls"))
        self.resize(900, 550)
        self.body = copy.deepcopy(body)
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs, 1)
        profile_tab = QWidget()
        form = QVBoxLayout(profile_tab)
        tabs.addTab(profile_tab, tr("운전점·반복 부하", "Operating points and repeated duty"))
        self.profiles = QTableWidget(0, len(FIELDS) + 1)
        self.profiles.setHorizontalHeaderLabels(
            [tr(ko, en) for _, ko, en in FIELDS] + [tr("초기 열 상태", "Initial thermal state")]
        )
        self.profiles.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.profiles.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.profiles.setSelectionMode(QAbstractItemView.SingleSelection)
        self.profiles.verticalHeader().hide()
        for i, width in enumerate((110, 92, 100, 88, 84, 84, 102, 82, 154)):
            self.profiles.setColumnWidth(i, width)
        for p in self.body.get("profiles", []):
            self.add_profile(p)
        form.addWidget(self.profiles, 1)
        bar = QHBoxLayout()
        form.addLayout(bar)
        for ko, en, action in (
            ("운전점 추가", "Add profile", lambda: self.add_profile({})),
            ("선택 운전점 복제", "Duplicate profile", self.clone),
            ("선택 운전점 삭제", "Remove profile", self.remove),
        ):
            button = QPushButton(tr(ko, en))
            button.clicked.connect(action)
            bar.addWidget(button)
        bar.addStretch(1)
        settings = QFormLayout()
        form.addLayout(settings)
        self.durations = QLineEdit(", ".join(map(str, self.body.get("durations_s", []))))
        settings.addRow(
            tr("해석할 부하 지속시간 (s) · 쉼표 구분", "Evaluated durations (s), comma separated"), self.durations
        )
        self.resolution = QLineEdit(str(self.body.get("resolution_s", "")))
        settings.addRow(tr("시간 경계 해상도 (s)", "Duration boundary resolution (s)"), self.resolution)
        products = QWidget()
        pf = QVBoxLayout(products)
        tabs.addTab(products, tr("비교 제품·제어", "Products and controls"))
        self.controls = QTableWidget(0, 5)
        self.controls.setHorizontalHeaderLabels(
            [
                tr("설계", "Design"),
                tr("제어 개정", "Control revision"),
                tr("상전류 상한 (A 피크)", "Phase current cap (A peak)"),
                tr("제어 정책", "Control policy"),
                tr("조립체 개정", "Assembly revision"),
            ]
        )
        self.controls.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.controls.verticalHeader().hide()
        self.baseline = QComboBox()
        for r, product in enumerate(self.body.get("designs", [])):
            self.baseline.addItem(product["id"], product["id"])
            self.controls.insertRow(r)
            control = product.get("control") or {}
            for col, value in enumerate(
                (
                    product["id"],
                    control.get("revision"),
                    control.get("current_limit_A_peak"),
                    control.get("policy", "minimum_current"),
                    product.get("revision"),
                )
            ):
                item = QTableWidgetItem("" if value is None else str(value))
                if col in (0, 3):
                    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                item.setToolTip(item.text())
                self.controls.setItem(r, col, item)
        self.baseline.setCurrentIndex(self.baseline.findData(self.body.get("baseline_id")))
        bf = QFormLayout()
        bf.addRow(tr("비교 기준 제품", "Reference product"), self.baseline)
        pf.addLayout(bf)
        pf.addWidget(self.controls, 1)
        self.acceptance = QPushButton(tr("고객 계측 허용범위와 포트 편집", "Edit acceptance tolerances and port"))
        self.acceptance.clicked.connect(self.edit_acceptance)
        pf.addWidget(self.acceptance)
        self.search = SearchBounds(body, design if focus == "search" else None)
        self.planning = BenchSettings(body)
        tabs.addTab(self.search, tr("허용할 설계·요구 변경", "Allowed design and requirement changes"))
        tabs.addTab(self.planning, tr("실물 시험 시간·시편", "Bench time and test articles"))
        self._initial_settings = (self.search.values(), self.planning.values())
        self.focus = focus
        if focus in ("search", "plan"):
            tabs.setCurrentWidget(self.search if focus == "search" else self.planning)
        _widget(self, layout)

    def edit_acceptance(self):
        from ...studies.duty_evidence import example_acceptance

        data = self.body.get("acceptance")
        if data is None:
            template = example_acceptance()
            data = {key: None for key in template}
            data.update(source="", port=template["port"])
        dlg = DecisionInputs(self, self.acceptance.text(), data)
        if dlg.exec() == QDialog.Accepted:
            self.body["acceptance"] = dlg.body

    def add_profile(self, p):
        row = self.profiles.rowCount()
        self.profiles.insertRow(row)
        for c, (key, _, _) in enumerate(FIELDS):
            self.profiles.setItem(row, c, QTableWidgetItem("" if p.get(key) is None else str(p[key])))
        self.profiles.setCellWidget(row, len(FIELDS), _initial_button(self, p.get("initial", {})))
        self.profiles.selectRow(row)

    def profile(self, row):
        values = {key: _value(self.profiles.item(row, c).text(), key) for c, (key, _, _) in enumerate(FIELDS)}
        values["initial"] = copy.deepcopy(self.profiles.cellWidget(row, len(FIELDS)).initial)
        if (
            values["rest_s"] is not None
            and values["rest_s"] < 0
            or values["dc_V"] is not None
            and values["dc_V"] <= 0
        ):
            raise InputValidationError(
                tr(
                    "DC 전압은 양수, 휴지시간은 0 이상으로 입력하세요.",
                    "Use a positive DC voltage and nonnegative rest.",
                )
            )
        return values

    def clone(self):
        row = self.profiles.currentRow()
        if row >= 0:
            try:
                p = self.profile(row)
            except ValueError as exc:
                self.error.setText(str(exc))
                return
            p["id"] += "-2"
            self.add_profile(p)

    def remove(self):
        row = self.profiles.currentRow()
        if row >= 0:
            self.profiles.removeRow(row)

    def read(self):
        profiles = [self.profile(r) for r in range(self.profiles.rowCount())]
        if not profiles or len({p["id"] for p in profiles}) != len(profiles):
            raise InputValidationError(
                tr("서로 다른 이름의 운전점이 필요합니다.", "Give each operating point a unique name.")
            )
        durations = _list(self.durations.text())
        res = _value(self.resolution.text(), "resolution_s")
        if min(durations) <= 0 or res <= 0 or len(set(durations)) != len(durations):
            raise InputValidationError(
                tr(
                    "서로 다른 양의 지속시간과 양의 경계 해상도를 입력하세요.",
                    "Provide distinct positive durations and a positive boundary resolution.",
                )
            )
        body = copy.deepcopy(self.body)
        for r, d in enumerate(body["designs"]):
            control = d.setdefault("control", {})
            assembly = self.controls.item(r, 4).text().strip()
            if assembly:
                d["revision"] = assembly
            else:
                d.pop("revision", None)
            rev = self.controls.item(r, 1).text().strip()
            if rev:
                control["revision"] = rev
            else:
                control.pop("revision", None)
            val = self.controls.item(r, 2).text().strip()
            cap = _value(val, "current_limit_A_peak") if val else None
            if cap is not None and cap < 0:
                raise InputValidationError(
                    tr("상전류 제한은 0 A 이상이어야 합니다.", "Use a nonnegative phase current cap.")
                )
            if cap is not None or "current_limit_A_peak" in control:
                control["current_limit_A_peak"] = cap
        body.update(
            profiles=profiles, durations_s=durations, resolution_s=res, baseline_id=self.baseline.currentData()
        )
        for i, (key, value, tab) in enumerate(
            (("repair_policy", self.search.values(), "search"), ("test_planning", self.planning.values(), "plan"))
        ):
            if value != self._initial_settings[i] or self.focus == tab:
                if value is None:
                    body.pop(key, None)
                else:
                    body[key] = value
        self.body = body
