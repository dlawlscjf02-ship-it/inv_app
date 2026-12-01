"""RFQ definition at the supplier's physical delivery boundary."""

from __future__ import annotations

import copy
import json
import math

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...errors import InputValidationError
from ...files import parse_json
from ...i18n import tr
from ...studies.rfq_scope import exclusion_record, unmodelled_clauses
from ..widgets import combo


BOUNDARIES = {
    "inverter": (
        "인버터 단품",
        "Standalone inverter",
        "DC 입력 단자 → 3상 AC 출력 단자",
        "DC input → three-phase AC terminals",
    ),
    "drive_unit": (
        "인버터·모터",
        "Inverter and motor",
        "인버터 DC 단자 → 모터 출력축",
        "Inverter DC terminal → motor shaft",
    ),
    "e_axle": (
        "PE / e-axle",
        "PE / e-axle",
        "인버터 DC 단자 → 모터 → 감속기 출력축",
        "Inverter DC terminal → motor → reducer output shaft",
    ),
    "integrated": (
        "컨버터 통합",
        "Integrated converter system",
        "주행 시 감속기 출력축·저전압 DC 출력 / 정차 충전 시 AC 입력 → 배터리·저전압 출력",
        "Traction: reducer shaft and LV DC output / Parked charge: AC grid to battery and LV output",
    ),
}
# key, Korean label, English label. Units belong to the physical port.
VDC = ("dc_terminal_V", "인버터 DC 단자 전압 (V)", "Inverter DC terminal voltage (V)")
INVERTER = (
    VDC,
    ("phase_current_peak_A", "출력 상전류 피크 (A peak)", "Output phase current (A peak)"),
    ("line_line_voltage_rms_V", "출력 선간전압 실효값 (V RMS)", "Output line-to-line voltage (V RMS)"),
    ("signed_power_factor", "부호 있는 역률 (−1 … 1)", "Signed power factor (−1 … 1)"),
    ("electrical_frequency_Hz", "AC 출력 전기 주파수 (Hz)", "Electrical output frequency (Hz)"),
    ("junction_temp_C", "스위치 접합 온도 (°C)", "Switch junction temperature (°C)"),
)
REDUCER = (
    ("output_speed_rpm", "감속기 출력축 속도 (rpm)", "Reducer output shaft speed (rpm)"),
    ("output_torque_Nm", "감속기 출력축 토크 (N·m)", "Reducer output shaft torque (N·m)"),
    ("oil_temp_C", "감속기 오일 온도 (°C)", "Reducer oil temperature (°C)"),
)
SHAFT = (
    ("shaft_speed_rpm", "모터축 속도 (rpm)", "Motor shaft speed (rpm)"),
    ("shaft_torque_Nm", "모터축 토크 (N·m)", "Motor shaft torque (N·m)"),
)
TEMPS = (
    ("winding_temp_C", "권선 온도 (°C)", "Winding temperature (°C)"),
    ("magnet_temp_C", "자석 온도 (°C)", "Magnet temperature (°C)"),
    ("coolant_temp_C", "냉각수 온도 (°C)", "Coolant temperature (°C)"),
)
LV = (
    ("lv_output_V", "저전압 출력 단자 전압 (V)", "LV output terminal voltage (V)"),
    ("lv_output_W", "동시에 필요한 저전압 출력 (W)", "Simultaneous LV output power (W)"),
)
CHARGE_FIELDS = (
    ("grid_voltage_rms_V", "계통 입력 전압 실효값 (V RMS)", "AC input voltage (V RMS)"),
    ("grid_frequency_Hz", "계통 주파수 (Hz)", "Grid frequency (Hz)"),
    ("grid_power_factor", "계통 입력 역률 (0 … 1)", "AC input power factor (0 … 1)"),
    (
        "grid_max_line_current_rms_A",
        "공급 계통 허용 선전류 (A RMS)",
        "Supply grid maximum line current (A RMS)",
    ),
    ("battery_terminal_V", "배터리 충전 단자 전압 (V)", "Battery terminal voltage (V)"),
    ("battery_charge_A", "배터리 유입 충전 전류 (A)", "Positive current into battery (A)"),
)
COMPONENT_NAMES = (
    ("traction_inverter", "인버터", "Traction inverter"),
    ("motor", "모터", "Motor"),
    ("reducer", "감속기", "Reducer"),
    ("hv_lv_dcdc", "고전압 → 저전압 DC/DC", "HV to LV DC/DC"),
    ("obc", "차량 탑재 충전기 (OBC)", "On-board charger (OBC)"),
    ("pdu", "전력 분배 장치 (PDU)", "Power distribution unit (PDU)"),
)


def _text(value):
    return "" if value is None else str(value)


def _put(obj, key, value):
    if value is None or value == "":
        if obj.get(key) is not None and obj.get(key) != "":
            obj.pop(key)
    else:
        obj[key] = value


def _number(edit):
    token = edit.text().strip()
    if not token:
        return None
    try:
        value = float(token)
        if math.isfinite(value):
            return value
    except (ValueError, OverflowError):
        pass
    edit.setFocus()
    raise InputValidationError(
        tr("유한한 숫자를 입력하세요.", "Enter a finite number."), field=edit.accessibleName()
    )


def _scroll(body):
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.NoFrame)
    scroll.setWidget(body)
    return scroll


def _field(form, key, ko, en, value=None, *, hint=None):
    label = tr(ko, en)
    edit = QLineEdit(_text(value))
    edit.setObjectName(key)
    edit.setAccessibleName(label)
    edit.setPlaceholderText(hint or tr("미확정", "Undeclared"))
    form.addRow(label, edit)
    return edit


def _stored_choice(items, current):
    if current is not None and all(current != value for _, value in items):
        items.append((tr("저장된 값", "Stored value") + " · " + str(current), current))
    return combo(items, current)


def _group(layout, ko, en):
    box = QGroupBox(tr(ko, en))
    form = QFormLayout(box)
    form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
    layout.addWidget(box)
    return form


def _json_field(form, key, ko, en, value):
    field = QPlainTextEdit()
    field.setObjectName(key)
    field.setAccessibleName(tr(ko, en))
    field.setMaximumHeight(82)
    if value is not None:
        field.setPlainText(json.dumps(value, ensure_ascii=False, indent=2))
    form.addRow(tr(ko, en), field)
    return field


def _json_value(field, expected):
    token = field.toPlainText().strip()
    if not token:
        return None
    try:
        value = parse_json(token)
        if not isinstance(value, expected):
            raise ValueError(tr("JSON 객체가 필요합니다.", "A JSON object is required.") if expected is dict
                             else tr("JSON 배열이 필요합니다.", "A JSON array is required."))
    except ValueError as exc:
        field.setFocus()
        raise InputValidationError(str(exc), field=field.accessibleName()) from None
    return value


class OfferLine(QWidget):
    def __init__(self, boundary, data, rfq_context):
        super().__init__()
        self.original = copy.deepcopy(data)
        self.boundary = boundary
        self.rfq_context = rfq_context
        self.exclusions = copy.deepcopy(data.get("scope_exclusions", []))
        layout = QVBoxLayout(self)
        customer = _group(layout, "원문과 사용 시간", "Customer wording and duration")
        self.code = _field(customer, "id", "요구 번호", "Requirement ID", data.get("id"))
        self.question = QPlainTextEdit(_text(data.get("text")))
        self.question.setObjectName("text")
        self.question.setMaximumHeight(60)
        self.question.setPlaceholderText(
            tr("고객 원문의 수치, 단위 및 요구 조건", "Customer wording, quantities, units and conditions")
        )
        customer.addRow(tr("요구 원문", "Customer wording"), self.question)
        scope = "continuous" if data.get("duration_s") == "continuous" else data.get("scope")
        self.scope = _stored_choice(
            [
                (tr("범위 확인 필요", "Clarify scope"), None),
                (tr("정적 운전점", "Static point"), "static"),
                (tr("지속시간 요구", "Duration"), "duration"),
                (tr("연속 정격", "Continuous"), "continuous"),
            ],
            scope,
        )
        customer.addRow(tr("검토 범위", "Review scope"), self.scope)
        self.duration = _field(
            customer,
            "duration_s",
            "유지 시간 (s)",
            "Duration (s)",
            None if scope == "continuous" else data.get("duration_s"),
        )
        self.scope.currentIndexChanged.connect(
            lambda: customer.setRowVisible(self.duration, self.scope.currentData() == "duration")
        )
        customer.setRowVisible(self.duration, scope == "duration")

        if boundary == "integrated":
            initial_mode = data.get("mode")
            modes = [
                (tr("합의 필요", "Clarify mode"), None),
                (tr("주행과 저전압 공급", "Traction and LV supply"), "traction_and_lv"),
                (tr("정차 AC 충전", "Parked AC charging"), "parked_charge"),
            ]
            if initial_mode is not None and initial_mode not in {value for _, value in modes}:
                modes.append((f"{initial_mode} · " + tr("별도 모드", "Other mode"), initial_mode))
            self.mode = combo(modes, initial_mode)
            self.mode.setObjectName("mode")
            customer.addRow(tr("운전 모드", "Operating mode"), self.mode)
        operating = _group(
            layout, "고객이 요구하는 단자·축 조건", "Customer operating point at the named ports"
        )
        self.operating, self.lv = {}, {}
        motor = (data.get("traction") or {}) if boundary == "integrated" else data
        specs = (
            INVERTER
            if boundary == "inverter"
            else (VDC, *(SHAFT if boundary == "drive_unit" else REDUCER), *TEMPS)
        )
        for key, ko, en in specs:
            self.operating[key] = _field(operating, key, ko, en, motor.get(key))
        if boundary != "inverter":
            self.port = _field(
                operating,
                "output_port",
                "고객 축 포트 식별자",
                "Customer shaft port ID",
                motor.get("output_port"),
                hint="motor_shaft"
                if boundary == "drive_unit"
                else tr("기어 모델에 선언한 출력축 명칭", "Output shaft ID in the gear model"),
            )
            self.initial = _field(
                operating,
                "initial_state",
                "시험 시작 시 열 상태",
                "Initial thermal state",
                motor.get("initial_state"),
            )
        if boundary == "integrated":
            for key, ko, en in LV:
                value = data.get(key) if data.get("mode") == "traction_and_lv" else None
                self.lv[key] = _field(operating, key, ko, en, value)
            charging = _group(
                layout,
                "교류 입력·배터리 충전·저전압 출력",
                "Grid input, battery charging and auxiliary output",
            )
            charge = data.get("charge") or {}
            self.phases = _stored_choice(
                [
                    (tr("선택", "Select"), None),
                    (tr("단상", "Single phase"), 1),
                    (tr("평형 3상", "Balanced three-phase"), 3),
                ],
                charge.get("grid_phases"),
            )
            self.phases.setObjectName("grid_phases")
            charging.addRow(tr("계통 상 수", "Grid phases"), self.phases)
            self.voltage_basis = _stored_choice(
                [
                    (tr("선택", "Select"), None),
                    (tr("단상 두 입력 단자 사이", "Across single-phase input"), "across_input"),
                    (tr("3상 선간", "Three-phase line to line"), "line_line"),
                ],
                charge.get("grid_voltage_basis"),
            )
            self.voltage_basis.setObjectName("grid_voltage_basis")
            charging.addRow(tr("AC 전압 측정 포트", "AC voltage measurement port"), self.voltage_basis)
            self.charging = {
                key: _field(charging, key, ko, en, charge.get(key)) for key, ko, en in CHARGE_FIELDS
            }
            self.charge_lv = {key: _field(charging, key, ko, en,
                                          data.get(key) if data.get("mode") == "parked_charge" else None)
                              for key, ko, en in LV}

            def show_mode():
                operating.parentWidget().setVisible(self.mode.currentData() == "traction_and_lv")
                charging.parentWidget().setVisible(self.mode.currentData() == "parked_charge")

            self.mode.currentIndexChanged.connect(show_mode)
            show_mode()
        acceptance = _group(layout, "인수 기준과 후속 시험", "Acceptance criteria and follow-up tests")
        self.loss = _field(
            acceptance,
            "max_loss_W",
            "허용 총 손실 상한 (W)",
            "Maximum allowed total loss (W)",
            data.get("max_loss_W"),
        )
        self.efficiency = _field(
            acceptance,
            "min_efficiency",
            "요구 효율 하한 (0 … 1)",
            "Minimum required efficiency (0 … 1)",
            data.get("min_efficiency"),
        )
        self.reference = _field(
            acceptance,
            "evidence_ref",
            "근거 문서·시험 성적서",
            "Document or test reference",
            data.get("evidence_ref"),
        )
        self.next_test = _field(
            acceptance, "next_test", "대기 중인 실물 시험", "Pending physical test", data.get("next_test")
        )
        self.open_clauses = QPlainTextEdit("\n".join(data.get("open_clauses") or []))
        self.open_clauses.setObjectName("open_clauses")
        self.open_clauses.setMaximumHeight(64)
        self.open_clauses.setPlaceholderText(
            tr("고객과 합의가 필요한 조항을 줄마다 입력", "One unresolved customer clause per line")
        )
        acceptance.addRow(tr("미합의 조항", "Open clauses"), self.open_clauses)
        exception = _group(layout, "원문 중 별도 확인할 조항", "Customer clauses outside the structured checks")
        self.scope_group = exception.parentWidget()
        self.clause = QComboBox()
        self.clause.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.clause.setMinimumContentsLength(25)
        exception.addRow(tr("검토 조항", "Clause"), self.clause)
        self.scope_note = QLabel()
        self.scope_note.setTextFormat(Qt.PlainText)
        self.scope_note.setWordWrap(True)
        exception.addRow(self.scope_note)
        self.scope_reference = _field(exception, "scope_reference", "고객 합의 문서·개정·조항", "Customer agreement, revision and clause", None)
        self.register_scope = QPushButton(tr("선택 조항에 고객의 인수 범위 제외 등록", "Record customer's scope exclusion for this clause"))
        self.remove_scope = QPushButton(tr("제외 철회 · 미확정으로 복원", "Withdraw exclusion and reopen clause"))
        buttons = QHBoxLayout()
        buttons.addWidget(self.register_scope)
        buttons.addWidget(self.remove_scope)
        exception.addRow(buttons)
        self.register_scope.clicked.connect(self._register_scope)
        self.remove_scope.clicked.connect(self._withdraw_scope)
        self.clause.currentIndexChanged.connect(self._scope_status)
        self.question.textChanged.connect(self.refresh_clauses)
        if self.boundary == "integrated":
            self.mode.currentIndexChanged.connect(self.refresh_clauses)
        for edit in self.findChildren(QLineEdit):
            if edit is not self.scope_reference:
                edit.textChanged.connect(self._scope_status)
        for box in self.findChildren(QComboBox):
            if box is not self.clause:
                box.currentIndexChanged.connect(self._scope_status)
        self.refresh_clauses()
        layout.addStretch()

    def refresh_clauses(self):
        was = self.clause.currentText()
        self.clause.blockSignals(True)
        self.clause.clear()
        mode = self.mode.currentData() if self.boundary == "integrated" else None
        self.clause.addItems(unmodelled_clauses(self.question.toPlainText(), mode))
        if self.clause.findText(was) >= 0:
            self.clause.setCurrentText(was)
        self.clause.blockSignals(False)
        self.scope_group.setVisible(self.clause.count() > 0)
        self._scope_status()

    def _scope_status(self):
        clause = self.clause.currentText()
        if not clause:
            return
        self.clause.setToolTip(clause)
        stored = next((entry for entry in self.exclusions if entry["clause"] == clause), None)
        self.remove_scope.setEnabled(stored is not None)
        if not stored:
            self.scope_note.setText(clause + "\n" + tr("미확정 · 별도 근거로 검토하거나 고객이 제외한 범위의 문서를 연결하세요.",
                                                       "Open. Review separately or record the customer's document excluding this clause."))
            return
        try:
            valid = stored == exclusion_record(clause, stored["reference"], self.rfq_context(), self.values())
        except (ValueError, TypeError):
            valid = False
        status = (tr("고객 합의로 제외", "Excluded by customer agreement") if valid else
                  tr("미확정 · 현재 원문·요구 또는 개정에서 재확인 필요", "Open. Reconfirm the changed RFQ, wording or conditions."))
        self.scope_note.setText(f"{clause}\n{status} · {stored['reference']}")

    def _register_scope(self):
        clause = self.clause.currentText()
        try:
            entry = exclusion_record(clause, self.scope_reference.text(), self.rfq_context(), self.values())
        except (ValueError, TypeError) as exc:
            self.scope_note.setText(str(exc))
            return
        self.exclusions = [old for old in self.exclusions if old["clause"] != clause] + [entry]
        self._scope_status()

    def _withdraw_scope(self):
        self.exclusions = [old for old in self.exclusions if old["clause"] != self.clause.currentText()]
        self._scope_status()

    def values(self):
        line = copy.deepcopy(self.original)
        if self.exclusions or "scope_exclusions" in line:
            line["scope_exclusions"] = copy.deepcopy(self.exclusions)
        for key, value in (
            ("id", self.code.text().strip()),
            ("text", self.question.toPlainText().strip()),
            ("evidence_ref", self.reference.text().strip()),
            ("next_test", self.next_test.text().strip()),
            ("scope", "duration" if self.scope.currentData() == "continuous" else self.scope.currentData()),
        ):
            _put(line, key, value)
        if not line.get("id"):
            raise InputValidationError(tr("요구 번호를 입력하세요.", "Enter a requirement ID."), field="id")
        scope = self.scope.currentData()
        _put(
            line,
            "duration_s",
            "continuous"
            if scope == "continuous"
            else _number(self.duration)
            if scope == "duration"
            else None,
        )
        _put(line, "max_loss_W", _number(self.loss))
        _put(line, "min_efficiency", _number(self.efficiency))
        clauses = [c.strip() for c in self.open_clauses.toPlainText().splitlines() if c.strip()]
        if clauses or "open_clauses" in line:
            line["open_clauses"] = clauses
        if self.boundary == "integrated":
            mode = self.mode.currentData()
            _put(line, "mode", mode)
            if mode != self.original.get("mode"):
                for key in ("traction", "charge", *self.lv):
                    line.pop(key, None)
            if mode == "parked_charge":
                charge = line.setdefault("charge", {})
                _put(charge, "grid_phases", self.phases.currentData())
                _put(charge, "grid_voltage_basis", self.voltage_basis.currentData())
                for key, field in self.charging.items():
                    _put(charge, key, _number(field))
                for key, field in self.charge_lv.items():
                    _put(line, key, _number(field))
            if mode != "traction_and_lv":
                return line
        operating = line.setdefault("traction", {}) if self.boundary == "integrated" else line
        for key, field in self.operating.items():
            _put(operating, key, _number(field))
        if self.boundary != "inverter":
            _put(operating, "output_port", self.port.text().strip())
            _put(operating, "initial_state", self.initial.text().strip())
        if self.boundary == "integrated":
            for key, field in self.lv.items():
                _put(line, key, _number(field))
        return line


class BoundaryForm(QWidget):
    def __init__(self, kind, body, rfq_context):
        super().__init__()
        self.kind, self.original = kind, copy.deepcopy(body)
        self.rfq_context = rfq_context
        self.rows = []
        layout = QVBoxLayout(self)
        ports = BOUNDARIES[kind]
        legend = QLabel(tr(ports[2], ports[3]))
        legend.setTextFormat(Qt.PlainText)
        legend.setWordWrap(True)
        layout.addWidget(legend)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        lines = QWidget()
        form = QVBoxLayout(lines)
        self.lines = QStackedWidget()
        self.line_choice = QComboBox()
        self.line_choice.setAccessibleName(tr("요구 선택", "Selected requirement"))
        self.line_choice.currentIndexChanged.connect(self.lines.setCurrentIndex)
        bar = QHBoxLayout()
        bar.addWidget(QLabel(tr("요구 선택", "Requirement")))
        bar.addWidget(self.line_choice, 1)
        plus, minus = (
            QPushButton(tr("요구 추가", "Add requirement")),
            QPushButton(tr("요구 삭제", "Remove requirement")),
        )
        plus.clicked.connect(lambda: self.add_line())
        minus.clicked.connect(self.remove_line)
        bar.addWidget(plus)
        bar.addWidget(minus)
        form.addLayout(bar)
        form.addWidget(self.lines, 1)
        for row in body.get("lines", []):
            self.add_line(row)
        if not self.rows and "lines" not in body:
            self.add_line()
        self.line_choice.setCurrentIndex(0)
        self.tabs.addTab(lines, tr("고객 요구", "Customer requirements"))

        product = QWidget()
        page = QVBoxLayout(product)
        if kind == "inverter":
            s = body.get("inverter", {})
            f = _group(page, "인버터 단품 정격", "Inverter specification")
            self.hz = self.range_fields(
                f, "frequency_range_Hz", "전기 주파수", "Electrical frequency", "Hz", s
            )
            self.basis = _field(f, "basis", "사양서·시험 근거", "Specification or test basis", s.get("basis"))
            self.inverter_electrical = _json_field(f, "electrical", "단품 인버터 전기 사양 (JSON)",
                                                    "Standalone inverter electrical model (JSON)", s.get("electrical"))
        if kind == "integrated":
            f = _group(
                page, "공급 범위와 고전압 → 저전압 컨버터 정격", "Supply scope and HV to LV converter limits"
            )
            self.components = {}
            for key, ko, en in COMPONENT_NAMES:
                box = QCheckBox(tr(ko, en))
                box.setObjectName(key)
                box.setChecked(key in body.get("components", []))
                f.addRow(box)
                self.components[key] = box
            others = [key for key in body.get("components", []) if key not in self.components]
            self.other_components = _field(
                f,
                "other_components",
                "추가 공급 구성품 (쉼표 구분)",
                "Other supplied components (comma-separated)",
                ", ".join(others),
            )
            def show_supply():
                names = [box.text() for box in self.components.values() if box.isChecked()]
                names.extend(x.strip() for x in self.other_components.text().split(",") if x.strip())
                selection = ", ".join(names) or tr("확인 필요", "Clarify scope")
                legend.setText(tr("공급 품목", "Supplied components") + f" ({len(names)})  " + selection +
                               "\n" + tr(ports[2], ports[3]))

            for box in self.components.values():
                box.toggled.connect(show_supply)
            self.other_components.textChanged.connect(show_supply)
            show_supply()
            s = body.get("lv_converter", {})
            self.high = self.range_fields(f, "input_range_V", "고전압 입력", "HV input", "V", s)
            self.low = self.range_fields(f, "output_range_V", "저전압 출력", "LV output", "V", s)
            self.converter = {
                k: _field(f, k, ko, en, s.get(k))
                for k, ko, en in (
                    ("max_output_W", "연속 출력 한계 (W)", "Continuous output limit (W)"),
                    ("max_output_A", "출력 전류 한계 (A)", "Output current limit (A)"),
                    ("efficiency", "컨버터 효율 (0 … 1)", "Converter efficiency (0 … 1)"),
                )
            }
            self.basis = _field(
                f, "basis", "효율·정격의 출처", "Efficiency and rating source", s.get("basis")
            )
            charger = _group(page, "정차 충전 제품 정격", "Parked charging specifications")
            self.charge_specs = {
                key: _json_field(charger, key, ko, en, body.get(key))
                for key, ko, en in (
                    (
                        "obc",
                        "OBC 계통·고전압 정격과 근거 (JSON)",
                        "OBC AC and HV ratings and evidence (JSON)",
                    ),
                    (
                        "pdu",
                        "PDU 배터리 경로 정격과 근거 (JSON)",
                        "PDU battery branch ratings and evidence (JSON)",
                    ),
                )
            }
        annex = _group(page, "제안 설계와 정격 근거", "Proposed design and rating evidence")
        design = body.get("design") or {}
        self.design_name = _field(
            annex, "design.name", "고정한 제안 설계안", "Fixed design name", design.get("name")
        )
        self.changes = _json_field(
            annex, "changes", "변경한 설계값 (JSON)", "Design changes (JSON)", design.get("changes")
        )
        self.changes.setPlaceholderText('{"inverter_current_peak_A": 600}')
        if kind != "inverter":
            self.ratings = _json_field(
                annex,
                "ratings",
                "축·열 정격표와 시험 근거 (JSON)",
                "Shaft and thermal rating records (JSON)",
                body.get("ratings"),
            )
        page.addStretch()
        self.tabs.addTab(_scroll(product), tr("제품 정격·설계안", "Product ratings and design"))

    def range_fields(self, form, key, ko, en, unit, source):
        bounds = source.get(key) or [None, None]
        return (
            _field(form, key + "_min", f"{ko} 최솟값 ({unit})", f"{en} minimum ({unit})", bounds[0]),
            _field(form, key + "_max", f"{ko} 최댓값 ({unit})", f"{en} maximum ({unit})", bounds[1]),
        )

    def add_line(self, data=None):
        if data is None:
            numbers = {row.code.text().strip() for row in self.rows}
            i = 1
            while f"R-{i}" in numbers:
                i += 1
            data = {"id": f"R-{i}"}
        editor = OfferLine(self.kind, data, self.rfq_context)
        self.rows.append(editor)
        scroller = _scroll(editor)
        index = self.lines.addWidget(scroller)
        self.line_choice.addItem(_text(data.get("id")) or "…")
        editor.code.textChanged.connect(
            lambda value: self.line_choice.setItemText(self.lines.indexOf(scroller), value or "…")
        )
        self.line_choice.setCurrentIndex(index)

    def remove_line(self):
        i = self.lines.currentIndex()
        if i >= 0:
            widget = self.lines.widget(i)
            self.lines.removeWidget(widget)
            self.line_choice.removeItem(i)
            self.lines.setCurrentIndex(self.line_choice.currentIndex())
            self.rows.pop(i)
            widget.deleteLater()

    @staticmethod
    def _bounds(fields):
        values = [_number(f) for f in fields]
        if values == [None, None]:
            return None
        if None in values or values[0] > values[1]:
            raise InputValidationError(
                tr(
                    "최솟값과 최댓값을 모두 입력하고 순서를 확인하세요.",
                    "Enter both ends of the range in increasing order.",
                ),
                field=fields[0].accessibleName(),
            )
        return values

    def values(self):
        d = copy.deepcopy(self.original)
        d["boundary"] = self.kind
        lines = []
        for i, editor in enumerate(self.rows):
            try:
                lines.append(editor.values())
            except ValueError:
                self.tabs.setCurrentIndex(0)
                self.line_choice.setCurrentIndex(i)
                raise
        if len({line["id"] for line in lines}) != len(lines):
            raise InputValidationError(
                tr("각 요구에 고유한 번호를 입력하세요.", "Use a unique ID for each requirement.")
            )
        d["lines"] = lines
        try:
            self._read_product(d)
        except ValueError:
            self.tabs.setCurrentIndex(1)
            raise
        return d

    def _read_product(self, d):
        if self.kind in ("inverter", "integrated"):
            key = "inverter" if self.kind == "inverter" else "lv_converter"
            limits = dict(d.get(key) or {})
            if self.kind == "inverter":
                _put(limits, "frequency_range_Hz", self._bounds(self.hz))
                _put(limits, "electrical", _json_value(self.inverter_electrical, dict))
            else:
                _put(limits, "input_range_V", self._bounds(self.high))
                _put(limits, "output_range_V", self._bounds(self.low))
                for name, edit in self.converter.items():
                    _put(limits, name, _number(edit))
                selected = [key for key, box in self.components.items() if box.isChecked()]
                selected.extend(x.strip() for x in self.other_components.text().split(",") if x.strip())
                original_order = self.original.get("components", [])
                d["components"] = [key for key in original_order if key in selected]
                d["components"].extend(key for key in selected if key not in original_order)
                for name, edit in self.charge_specs.items():
                    _put(d, name, _json_value(edit, dict))
            _put(limits, "basis", self.basis.text().strip())
            if limits or key in d:
                d[key] = limits
        design = copy.deepcopy(d.get("design") or {})
        _put(design, "name", self.design_name.text().strip())
        _put(design, "changes", _json_value(self.changes, dict))
        if design:
            d["design"] = design
        else:
            d.pop("design", None)
        if self.kind != "inverter":
            _put(d, "ratings", _json_value(self.ratings, list))


class RevenueRows(QWidget):
    def __init__(self, key, title, columns, records):
        super().__init__()
        self.columns = columns
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.checked = QCheckBox(title)
        self.checked.setObjectName(key + "_declared")
        layout.addWidget(self.checked)
        details = QWidget()
        table_layout = QVBoxLayout(details)
        table_layout.setContentsMargins(0, 0, 0, 0)
        self.table = QTableWidget(0, len(columns))
        self.table.setObjectName(key)
        self.table.setHorizontalHeaderLabels([tr(ko, en) for _, ko, en in columns])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.horizontalHeader().setDefaultSectionSize(106)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setMinimumHeight(92)
        self.table.setMaximumHeight(165)
        table_layout.addWidget(self.table)
        controls = QHBoxLayout()
        for title, action in (
            (tr("행 추가", "Add row"), self.add_row),
            (tr("선택한 행 삭제", "Remove row"), self.remove_row),
        ):
            button = QPushButton(title)
            button.clicked.connect(lambda checked=False, slot=action: slot())
            controls.addWidget(button)
        controls.addStretch()
        table_layout.addLayout(controls)
        layout.addWidget(details)
        for row in records or []:
            self.add_row(row)
        self.checked.setChecked(isinstance(records, list))
        self.checked.toggled.connect(details.setEnabled)
        details.setEnabled(self.checked.isChecked())

    def add_row(self, row=None):
        row = row or {}
        i = self.table.rowCount()
        self.table.insertRow(i)
        for j, (key, _, _) in enumerate(self.columns):
            value = (row.get("period") or {}).get(key) if key in ("start", "end") else row.get(key)
            item = QTableWidgetItem(_text(value))
            item.setData(Qt.UserRole, value)
            if j == 0:
                item.setData(Qt.UserRole + 1, row)
            self.table.setItem(i, j, item)

    def remove_row(self):
        i = self.table.currentRow()
        if i >= 0:
            self.table.removeRow(i)

    def values(self):
        if not self.checked.isChecked():
            return None
        records = []
        for i in range(self.table.rowCount()):
            row = copy.deepcopy(self.table.item(i, 0).data(Qt.UserRole + 1) or {})
            for j, (key, _, _) in enumerate(self.columns):
                item = self.table.item(i, j)
                raw = item.text().strip() if item is not None else ""
                original = item.data(Qt.UserRole) if item is not None else None
                if raw == _text(original):
                    continue
                field = row.setdefault("period", {}) if key in ("start", "end") else row
                _put(field, key, raw)
                if key in ("start", "end") and not field:
                    row.pop("period")
            records.append(row)
        return records


class CommercialForm(QWidget):
    def __init__(self, commercial):
        super().__init__()
        self.original = copy.deepcopy(commercial)
        c = commercial or {}
        layout = QVBoxLayout(self)
        self.enabled = QCheckBox(
            tr("이번 RFQ에 사업 검토 포함", "Include a commercial assessment for this RFQ")
        )
        self.enabled.setObjectName("commercial_enabled")
        layout.addWidget(self.enabled)
        body = QWidget()
        fields = QVBoxLayout(body)
        fields.setContentsMargins(0, 0, 0, 0)
        f = _group(fields, "비교 기간과 회계 근거", "Comparable periods and accounting evidence")
        self.origin = combo(
            [
                (tr("출처 선택", "Select origin"), None),
                (tr("회사 제공 자료", "Company-supplied"), "company"),
                (tr("합성 예제", "Synthetic example"), "synthetic"),
            ],
            c.get("origin"),
        )
        f.addRow(tr("사업 정보 출처", "Commercial data origin"), self.origin)
        self.currency = _field(f, "currency", "통화 (예 KRW)", "Currency (e.g. KRW)", c.get("currency"))
        self.scale = _field(
            f,
            "amount_scale",
            "기준·확정 매출 표시 단위의 배수",
            "Scale of baseline and confirmed amounts",
            c.get("amount_scale"),
            hint=tr("원 단위 1, 천원 단위 1000", "1 for units, 1000 for thousands"),
        )
        self.period = {}
        for parent, k, ko, en in (
            ("baseline", "start", "기준 기간 시작", "Baseline start"),
            ("baseline", "end", "기준 기간 종료", "Baseline end"),
            ("target", "start", "목표 기간 시작", "Target start"),
            ("target", "end", "목표 기간 종료", "Target end"),
        ):
            self.period[parent, k] = _field(
                f, parent + "." + k, ko, en, (c.get(parent) or {}).get(k), hint="YYYY-MM-DD"
            )
        for key, ko, en in (
            ("revenue", "기준 기간 매출", "Baseline revenue"),
            ("source", "기준 매출 출처", "Baseline source"),
        ):
            self.period["baseline", key] = _field(
                f, "baseline." + key, ko, en, (c.get("baseline") or {}).get(key)
            )
        qualifiers = (
            ("allocation_id", "공급 물량 ID", "Allocated volume ID"),
            ("currency", "통화", "Currency"),
            ("start", "인도 시작일", "Delivery from"),
            ("end", "인도 종료일", "Delivery to"),
            ("source", "근거", "Source"),
        )
        self.confirmed = RevenueRows(
            "confirmed",
            tr("확정 매출 목록 확인 (0건 포함)", "Confirmed list reviewed, including zero entries"),
            (("id", "건 ID", "ID"), ("amount", "확정 매출", "Confirmed amount"), *qualifiers),
            c.get("confirmed"),
        )
        self.open_rows = RevenueRows(
            "open",
            tr("잔여 RFQ 목록 확인 (0건 포함)", "Open RFQs reviewed, including zero entries"),
            (
                ("id", "건 ID", "ID"),
                ("open_units", "잔여 수량 (대)", "Open units"),
                ("calloff_units", "기간 내 인도 요청량 (대)", "Period call-off (units)"),
                ("unit_price", "단가 (기본 통화/대)", "Price (currency/unit)"),
                *qualifiers,
            ),
            c.get("open"),
        )
        fields.addWidget(self.confirmed)
        fields.addWidget(self.open_rows)
        fields.addStretch()
        layout.addWidget(body)
        self.enabled.setChecked(commercial is not None)
        self.enabled.toggled.connect(body.setEnabled)
        body.setEnabled(self.enabled.isChecked())

    def values(self):
        if not self.enabled.isChecked():
            return None
        from ...studies.business_case import revenue_case, revenue_template

        c = copy.deepcopy(self.original) if self.original is not None else revenue_template()
        c["origin"] = self.origin.currentData()
        c["currency"] = self.currency.text().strip() or None
        raw = self.scale.text().strip()
        if raw != _text(c.get("amount_scale")):
            c["amount_scale"] = raw or None
        for (parent, key), field in self.period.items():
            section = c.get(parent) or {}
            token = field.text().strip()
            before = section.get(key)
            section[key] = before if token == _text(before) else token or None
            c[parent] = section
        c["confirmed"], c["open"] = self.confirmed.values(), self.open_rows.values()
        revenue_case(c)
        return c


class OfferEditor(QDialog):
    def __init__(self, parent, current, *, offer_examples=True):
        super().__init__(parent)
        self.setWindowTitle(
            tr(
                "고객 RFQ · 공급 경계와 검증 조건",
                "Customer RFQ · supply boundary and verification conditions",
            )
        )
        self.resize(760, 710)
        self.forms = {}
        self.output = None
        layout = QVBoxLayout(self)
        f = QFormLayout()
        self.boundary = combo(
            [(tr(v[0], v[1]), k) for k, v in BOUNDARIES.items()], current.get("boundary", "e_axle")
        )
        self.boundary.setObjectName("boundary")
        self.boundary.setAccessibleName(tr("공급 제품 경계", "Supply boundary"))
        f.addRow(tr("공급 제품 경계", "Supply boundary"), self.boundary)
        layout.addLayout(f)
        header = QHBoxLayout()
        self.metadata = {}
        for name, ko, en in (
            ("rfq_id", "RFQ 번호", "RFQ ID"),
            ("revision", "개정", "Revision"),
            ("customer", "고객", "Customer"),
            ("supplier", "공급사 (선택)", "Supplier (optional)"),
        ):
            form = QFormLayout()
            self.metadata[name] = _field(form, name, ko, en, current.get(name))
            header.addLayout(form, 2 if name != "revision" else 1)
        layout.addLayout(header)
        self.product = QWidget()
        self.product_layout = QVBoxLayout(self.product)
        self.product_layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.product, 1)
        self.commercial = CommercialForm(current.get("commercial"))
        self.private_page = _scroll(self.commercial)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.setTextFormat(Qt.PlainText)
        self.error.setAccessibleName(tr("입력 오류", "Input error"))
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText(tr("검토 조건 적용", "Apply conditions"))
        buttons.button(QDialogButtonBox.Cancel).setText(tr("취소", "Cancel"))
        if offer_examples:
            self.open_example = buttons.addButton(
                tr("경계별 합성 RFQ", "Boundary RFQ example"),
                QDialogButtonBox.ActionRole,
            )
            self.open_example.clicked.connect(self._example)
            self.open_parked = buttons.addButton(
                tr("6품 정차 충전 합성 RFQ", "Six-component charging example"), QDialogButtonBox.ActionRole
            )
            self.open_parked.clicked.connect(self._parked_example)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        kind = current.get("boundary", "e_axle")
        if kind not in BOUNDARIES:
            raise InputValidationError(
                tr("저장된 공급 제품 경계를 확인하세요.", "Check the stored supply boundary."),
                field="boundary",
            )
        self.forms[kind] = BoundaryForm(kind, current, self._rfq_context)
        self.product_layout.addWidget(self.forms[kind])
        self.boundary.currentIndexChanged.connect(self._select)
        self._select()
        for field in self.metadata.values():
            field.textChanged.connect(self._refresh_scope)

    def _rfq_context(self):
        return {"boundary": self.boundary.currentData(), **{key: edit.text().strip() for key, edit in self.metadata.items()}}

    def _refresh_scope(self):
        for row in self.forms[self.boundary.currentData()].rows:
            row._scope_status()

    def _example(self):
        from ...studies.supplier_offer import example_offer

        doc = example_offer(self.boundary.currentData())
        self._open_template(doc)

    def _parked_example(self):
        from ...studies.charging_offer import parked_example

        self._open_template(parked_example())

    def _open_template(self, doc):
        example = OfferEditor(self, doc, offer_examples=False)
        if example.exec() == QDialog.Accepted:
            self.output = example.output
            super().accept()

    def _select(self):
        kind = self.boundary.currentData()
        if hasattr(self, "section"):
            self.section.removeTab(self.section.indexOf(self.private_page))
        if kind not in self.forms:
            self.forms[kind] = BoundaryForm(kind, {}, self._rfq_context)
            self.product_layout.addWidget(self.forms[kind])
        for key, pane in self.forms.items():
            pane.setVisible(key == kind)
        if hasattr(self, "open_parked"):
            self.open_parked.setVisible(kind == "integrated")
        self.section = self.forms[kind].tabs
        self.section.addTab(
            self.private_page, tr("사내 사업 검토 (선택)", "Internal commercial assessment (optional)")
        )
        self.section.setCurrentIndex(0)
        self.error.clear()

    def values(self):
        data = self.forms[self.boundary.currentData()].values()
        for key, edit in self.metadata.items():
            _put(data, key, edit.text().strip())
        try:
            commercial = self.commercial.values()
        except ValueError:
            self.section.setCurrentWidget(self.private_page)
            raise
        _put(data, "commercial", commercial)
        return data

    def accept(self):
        try:
            self.output = self.values()
        except (TypeError, ValueError) as exc:
            self.error.setText(str(exc))
            return
        super().accept()


def edit_offer(parent, current: dict) -> dict | None:
    try:
        dlg = OfferEditor(parent, current)
    except (TypeError, ValueError, AttributeError, IndexError) as exc:
        from ..widgets import error_box

        error_box(
            parent,
            tr("RFQ 양식을 열 수 없습니다", "Could not open RFQ form"),
            tr(
                "입력 전체에서 저장된 RFQ 항목의 형식을 확인하세요.",
                "Check the structure in the full RFQ input editor.",
            ),
            str(exc),
        )
        return None
    if dlg.exec() == QDialog.Accepted:
        return dlg.output
    return None


def offer_summary(body: dict) -> str:
    kind = body.get("boundary")
    if kind not in BOUNDARIES:
        return tr(
            "공급 제품 경계와 고객 요구를 선택하세요.", "Select a supply boundary and customer requirement."
        )
    names = BOUNDARIES[kind]
    lines = [
        tr(names[0], names[1]) + "  ·  " + tr(names[2], names[3]),
        " · ".join(_text(body.get(k)) for k in ("rfq_id", "revision", "customer") if body.get(k)),
    ]
    if kind == "integrated":
        labels = {k: tr(ko, en) for k, ko, en in COMPONENT_NAMES}
        components = body.get("components") or []
        lines.append(
            tr("공급 품목", "Supplied components")
            + f" ({len(components)})   "
            + ", ".join(labels.get(k, k) for k in components)
        )
    for row in body.get("lines", []):
        lines.append(f"{_text(row.get('id'))}  {_text(row.get('text'))}".strip())
        if kind == "integrated" and row.get("mode") == "parked_charge":
            point, fields = row.get("charge") or {}, CHARGE_FIELDS
            if point.get("grid_phases") is not None:
                lines.append(
                    tr("정차 충전 · 계통 상 수 ", "Parked charge · grid phases ") + str(point["grid_phases"])
                )
        else:
            point = row.get("traction", {}) if kind == "integrated" else row
            fields = INVERTER if kind == "inverter" else (VDC, *(SHAFT if kind == "drive_unit" else REDUCER))
        details = [
            f"{tr(ko, en)} {_text(point[key])}" for key, ko, en in fields if point.get(key) is not None
        ]
        if kind == "integrated":
            details.extend(
                f"{tr(ko, en)} {_text(row[key])}" for key, ko, en in LV if row.get(key) is not None
            )
        if details:
            lines.append("  ·  ".join(details))
        if row.get("next_test"):
            lines.append(tr("대기 중인 시험", "Pending test") + "  " + str(row["next_test"]))
    return "\n".join(x for x in lines if x)
