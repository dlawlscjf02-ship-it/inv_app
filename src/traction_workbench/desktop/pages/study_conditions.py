"""Edit the shared operating conditions and objectives of every design on one form."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QLineEdit,
    QPlainTextEdit,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)
from PySide6.QtCore import Qt

from ...errors import InputValidationError
from ...i18n import tr
from ...io import parse_json
from ...validation import finite
from ...studies.review import display
from ...studies.design_experiment import METRICS
from ...studies.review import METRICS as METRIC_NAMES
from ..widgets import combo

POINT_FIELDS = (
    "id",
    "speed_rpm",
    "shaft_torque_Nm",
    "voltage_V",
    "voltage_port",
    "coolant_temp_C",
    "winding_temp_C",
    "magnet_temp_C",
)


class ExperimentConditions(QDialog):
    """Numeric cells keep their physical units. A blank optional temperature stays undeclared."""

    def __init__(self, parent, body):
        super().__init__(parent)
        self.original = body
        self.setWindowTitle(tr("설계 실험의 공통 조건", "Common experiment conditions"))
        self.resize(850, 590)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(tr("모든 후보에 적용할 운전점", "Operating points shared by every candidate")))
        self.points = QTableWidget(0, len(POINT_FIELDS))
        self.points.setHorizontalHeaderLabels(
            [
                tr("조건", "Point"),
                "rpm",
                "N·m",
                "V",
                tr("전압 포트", "Voltage port"),
                tr("냉각수 °C", "Coolant °C"),
                tr("권선 °C", "Winding °C"),
                tr("자석 °C", "Magnet °C"),
            ]
        )
        self.points.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.points.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        layout.addWidget(self.points, 1)
        for point in body.get("points", []):
            self.add_point(point)
        self._controls(layout, self.points, self.add_point)
        layout.addWidget(QLabel(tr("설계 목적과 최적화 방향", "Objectives and preferred directions")))
        self.objectives = QTableWidget(0, 2)
        self.objectives.setHorizontalHeaderLabels(
            [tr("지표와 단위", "Metric and units"), tr("선호 방향", "Direction")]
        )
        self.objectives.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        for key, direc in body.get("objectives", {}).items():
            self.add_objective(key, direc)
        layout.addWidget(self.objectives, 1)
        self._controls(layout, self.objectives, self.add_objective)
        self.cost_panel = QGroupBox(tr("후보별 비용", "Candidate costs"))
        cost_form = QFormLayout(self.cost_panel)
        self.cost_basis = QLineEdit(body.get("cost_basis", ""))
        cost_form.addRow(tr("공통 통화·수량·원가 출처", "Currency, quantity and source"), self.cost_basis)
        self.costs = QTableWidget(len(body.get("candidates", ())), 2)
        self.costs.setHorizontalHeaderLabels([tr("후보", "Candidate"), tr("비용 · 미확인은 공란", "Cost · blank if unknown")])
        self.costs.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.costs.setMaximumHeight(110)
        for i, candidate in enumerate(body.get("candidates", ())):
            name = QTableWidgetItem(candidate["id"])
            name.setFlags(name.flags() & ~Qt.ItemIsEditable)
            self.costs.setItem(i, 0, name)
            self.costs.setItem(i, 1, QTableWidgetItem(str(candidate.get("cost", ""))))
        cost_form.addRow(self.costs)
        layout.addWidget(self.cost_panel)
        self.objectives.model().rowsRemoved.connect(self.show_costs)
        self.show_costs()
        self.error = QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.validate)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @staticmethod
    def _controls(layout, table, add):
        bar = QHBoxLayout()
        plus = QPushButton(tr("행 추가", "Add row"))
        plus.clicked.connect(lambda checked=False: add())
        minus = QPushButton(tr("선택한 행 제거", "Remove row"))
        minus.clicked.connect(
            lambda checked=False: table.removeRow(table.currentRow()) if table.currentRow() >= 0 else None
        )
        bar.addWidget(plus)
        bar.addWidget(minus)
        bar.addStretch(1)
        layout.addLayout(bar)

    def add_point(self, point=None):
        point = point or {}
        row = self.points.rowCount()
        self.points.insertRow(row)
        for col, key in enumerate(POINT_FIELDS):
            if key == "voltage_port":
                choices = [
                    (tr("선택", "Select"), None),
                    (tr("인버터 단자", "Inverter terminal"), "inverter_dc_terminal"),
                    (tr("배터리 OCV", "Battery OCV"), "battery_ocv"),
                ]
                self.points.setCellWidget(row, col, combo(choices, point.get(key)))
            else:
                value = point.get(key)
                self.points.setItem(row, col, QTableWidgetItem("" if value is None else str(value)))

    def add_objective(self, metric=None, direction=None):
        row = self.objectives.rowCount()
        self.objectives.insertRow(row)
        self.objectives.setCellWidget(row, 0, combo([(METRIC_NAMES.get(k, k), k) for k in sorted(METRICS)], metric))
        self.objectives.setCellWidget(
            row, 1, combo([(tr("최소화", "Minimise"), "min"), (tr("최대화", "Maximise"), "max")], direction)
        )
        self.objectives.cellWidget(row, 0).currentIndexChanged.connect(self.show_costs)
        self.show_costs()

    def show_costs(self):
        if hasattr(self, "cost_panel"):
            active = any(self.objectives.cellWidget(i, 0).currentData() == "cost" for i in range(self.objectives.rowCount()))
            self.cost_panel.setVisible(active or "cost" in self.original.get("constraints", {}))

    def values(self):
        body = copy.deepcopy(self.original)
        points = []
        for row in range(self.points.rowCount()):
            point = {}
            for col, key in enumerate(POINT_FIELDS):
                if key == "voltage_port":
                    value = self.points.cellWidget(row, col).currentData()
                    if value is None:
                        raise InputValidationError(
                            tr("운전점마다 전압 포트를 선택하세요.", "Select a voltage port for each point.")
                        )
                else:
                    token = self.points.item(row, col).text().strip()
                    if not token:
                        if key in ("id", "speed_rpm", "shaft_torque_Nm", "voltage_V"):
                            raise InputValidationError(
                                tr(
                                    "운전점 이름·속도·축 토크·전압을 지정하세요.",
                                    "Enter the point name, speed, shaft torque and voltage.",
                                )
                            )
                        continue
                    value = token if key == "id" else float(token)
                point[key] = value
            points.append(point)
        objectives = {}
        for row in range(self.objectives.rowCount()):
            key = self.objectives.cellWidget(row, 0).currentData()
            if key in objectives:
                raise InputValidationError(
                    tr("같은 목적을 두 번 지정했습니다.", "An objective was specified more than once.")
                )
            objectives[key] = self.objectives.cellWidget(row, 1).currentData()
        if not points or not objectives or len({p["id"] for p in points}) != len(points):
            raise InputValidationError(
                tr(
                    "서로 다른 이름의 운전점과 목적 지표가 필요합니다.",
                    "Provide unique points and at least one objective.",
                )
            )
        body.update(points=points, objectives=objectives)
        if "cost" in objectives or "cost" in body.get("constraints", {}):
            body["cost_basis"] = self.cost_basis.text().strip()
            if not body["cost_basis"]:
                raise InputValidationError(tr("같은 통화·수량의 비용 비교 근거를 입력하세요.", "Enter a common currency, quantity and cost source."))
            for i, candidate in enumerate(body["candidates"]):
                value = self.costs.item(i, 1).text().strip()
                if value:
                    candidate["cost"] = finite("cost", float(value))
                else:
                    candidate.pop("cost", None)
        return body

    def validate(self):
        try:
            self.values()
        except ValueError as exc:
            self.error.setText(str(exc))
            return
        self.accept()


def _form_dialog(parent, title):
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    dlg.setMinimumWidth(480)
    layout = QVBoxLayout(dlg)
    form = QFormLayout()
    layout.addLayout(form)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    buttons.accepted.connect(dlg.accept)
    buttons.rejected.connect(dlg.reject)
    layout.addWidget(buttons)
    return dlg, form


def sensor_pulse_input(parent):
    dlg, form = _form_dialog(parent, tr("전압 센서 펄스 시험", "Voltage sensor pulse test"))
    note = QLabel(tr("선택한 운전점의 접촉기를 닫아 둔 채 전압 센서에 편차를 넣습니다. 시작 시각은 원래 개방 시각을 기준으로 합니다. 편차 0 V는 대조 시험입니다.",
                     "Keep the contactor closed and offset the voltage sensor at the selected point. Timing is relative to the original opening. Use 0 V for a control."))
    note.setWordWrap(True)
    form.addRow(note)
    offset, duration, shift = QLineEdit(), QLineEdit(), QLineEdit("0")
    for name, field in ((tr("센서 편차 (V)", "Sensor offset (V)"), offset), (tr("유지시간 (ms)", "Duration (ms)"), duration),
                        (tr("시작 시각 이동 (µs)", "Start shift (µs)"), shift)):
        form.addRow(name, field)
    if dlg.exec() != QDialog.Accepted:
        return None
    try:
        return tuple(float(field.text()) for field in (offset, duration, shift))
    except ValueError as exc:
        raise InputValidationError(tr("편차, 유지시간, 시각 이동을 숫자로 입력하세요.", "Enter numeric offset, duration and start shift.")) from exc


def input_summary(kind, body):
    if not body:
        return tr(
            "입력이 비어 있습니다. 예제를 열거나 조건을 입력하세요.", "Open an example or enter the study conditions."
        )
    if kind == "duty_envelope":
        return (tr("비교 기준", "Reference") + f"  {body.get('baseline_id', '')}\n"
                + tr("설계 · 운전점 · 고객 질의", "Designs · profiles · customer queries") +
                f"  {len(body.get('designs', []))} / {len(body.get('profiles', []))} / {len(body.get('queries', []))}\n"
                + tr("부하 지속시간 (s)", "Loaded durations (s)") + "  " + ", ".join(map(str, body.get("durations_s", [])[:8])))
    if kind == "inverse_design":
        rfq, cat = body.get("offer", {}), body.get("catalog", {})
        return (f"{rfq.get('rfq_id', '')} · {rfq.get('revision','')}\n" + tr("출력축 요구", "Output shaft requirements") +
                f" {len(rfq.get('lines', []))}\n" +
                " · ".join(f"{label} {len(cat.get(key, []))}" for key, label in
                           (("motors", tr("모터", "Motors")), ("inverters", tr("인버터", "Inverters")),
                            ("gears", tr("감속기", "Gears")), ("cooling", tr("냉각", "Cooling")))))
    if kind == "bus_energy":
        return (f"{body.get('mode', '')} · {body.get('initial_V', '?')} V  →  {body.get('max_V', '?')} V\n" +
                " · ".join(p.get("id","") for p in body.get("ports", [])) +
                f"\n{len(body.get('candidates', []))} " + tr("설계", "designs"))
    if kind == "peak_evidence":
        target = body.get("target", {})
        return (f"{target.get('point_id', '')} · {target.get('port', '')}\n" +
                tr("전압 한계", "Voltage limit") + f" {body.get('limit', {}).get('value_V', '?')} V · " +
                tr("계측 기록", "Acquisitions") + f" {len(body.get('captures', []))}")
    if kind == "decision_campaign":
        return (f"{body.get('id', '')} · {body.get('revision', '')} · {body.get('origin', '')}\n" +
                tr("시험 예산", "Budget") + f" {body.get('budget_min', '?')} min\n" +
                " / ".join(c.get("id", "") for c in body.get("candidates", [])))
    if kind == "system":
        rfq = body.get("offer", {})
        fault = body.get("fault")
        scope = tr("지정 고객 운전점", "Specified customer points")
        if isinstance(fault, dict):
            selected = fault.get("line_ids", [fault.get("line_id")])
            ids = ", ".join(p for p in selected if isinstance(p, str)) if isinstance(selected, list) else ""
            scope = tr("접촉기 개방 시험", "Contactor opening test") + (" · " + ids if ids else "")
        return f"{rfq.get('rfq_id', '')} · {rfq.get('boundary', '')} · {scope}\n" + ", ".join(c.get("name","") for c in body.get("candidates", []))
    if kind == "offer":
        from .offer_editor import offer_summary
        return offer_summary(body)
    if kind == "requirement":
        r = body.get("requirement") or {}
        cond, target = r.get("conditions", {}), r.get("target", {})

        def quantity(d):
            if not isinstance(d, dict):
                return display(d)
            return f"{display(d.get('value', d.get('range')))} {d.get('unit', '')}"

        return (
            f"{r.get('text', '')}\n\n"
            + tr("토크", "Torque")
            + "   "
            + quantity(target)
            + "\n"
            + tr("속도", "Speed")
            + "   "
            + quantity(cond.get("speed", {}))
            + "\n"
            + tr("전압", "Voltage")
            + "   "
            + quantity(cond.get("Vdc", {}))
            + "\n"
            + tr("요구 범위", "Scope")
            + "   "
            + {"static": tr("정적 운전점", "static"), "duration": tr("지속시간 포함", "with duration")}.get(
                body.get("scope"), tr("확인 필요", "clarify")
            )
        )
    if kind == "experiment":
        points = [
            "%s · %s rpm · %s N·m · %s V (%s)"
            % (
                p.get("id"),
                p.get("speed_rpm"),
                p.get("shaft_torque_Nm"),
                p.get("voltage_V"),
                "OCV" if p.get("voltage_port") == "battery_ocv" else tr("단자", "terminal"),
            )
            for p in body.get("points", [])
            if isinstance(p, dict)
        ]
        candidates = [
            f"{c.get('id')} · {c.get('reason', '')}" for c in body.get("candidates", []) if isinstance(c, dict)
        ]
        return (
            tr("고정 운전점", "Fixed points")
            + "\n"
            + "\n".join(points)
            + "\n\n"
            + tr("설계 후보", "Candidates")
            + "\n"
            + "\n".join(candidates)
        )
    if kind == "protection":
        sc = body.get("scenario") or {}
        return (
            f"{sc.get('speed_rpm', '?')} rpm · {sc.get('torque_Nm', 'profile')} N·m\n"
            + tr("관측 시간", "Horizon")
            + f"   {sc.get('horizon_ms', '?')} ms\n\n"
            + "\n".join(f"{x.get('t_ms', '?')} ms · {x.get('kind', '?')}" for x in sc.get("faults", []))
            + "\n\n"
            + tr("비교 전략", "Strategies")
            + "   "
            + ", ".join(body.get("candidates", []))
        )
    return (
        f"{body.get('source', '')}\n{body.get('conditions', '')}\n\n"
        + tr("기준 저항", "Reference resistance")
        + f"   {body.get('baseline_R_ohm', '?')} Ω\n"
        + tr("허용 전압 오차", "Allowed voltage error")
        + f"   {body.get('acceptance_V', '?')} V\n"
        + tr("기록 출처", "Observation origin")
        + "   "
        + str(body.get("origin", "?"))
    )


def edit_json(page):
    dlg, form = _form_dialog(page, tr("분석 입력", "Study inputs"))
    inp = QPlainTextEdit()
    inp.setPlainText(json.dumps(page.study.tasks.get(page.kind, {}).get("input", {}), indent=2, ensure_ascii=False))
    inp.setMinimumSize(520, 340)
    form.addRow(tr("단위·조건·출처를 포함한 입력", "Inputs, units and sources"), inp)
    if dlg.exec() == QDialog.Accepted:
        task = page.study.tasks.get(page.kind, {}) if page.kind in ("system", "inverse_design", "peak_evidence", "decision_campaign", "duty_envelope") else {}
        page._perform(lambda: page.set_input(page.kind, parse_json(inp.toPlainText()), sources=task.get("sources"),
                                             basis=task.get("basis")))


def edit_experiment(page):
    task = page.study.tasks.get("experiment", {})
    body = task.get("input") or {"candidates": [{"id": "기준안", "changes": {}, "reason": "현재 프로젝트"}]}
    dialog = ExperimentConditions(page, body)
    if dialog.exec() == QDialog.Accepted:
        # Editing the comparison conditions explicitly detaches the inherited requirement.
        # A fitted source remains bound to its observation record.
        links = dict(task.get("sources", {}))
        new = dialog.values()
        if new.get("points") != body.get("points"):
            links.pop("requirement", None)
        page._perform(lambda: page.set_input("experiment", new, sources=links))


def draft_from_words(page):
    from ...studies.requirement_study import draft_requirement

    dlg, form = _form_dialog(page, tr("요구 원문 해석", "Interpret requirement"))
    txt = QPlainTextEdit()
    txt.setPlainText(page.study.tasks.get("requirement", {}).get("input", {}).get("requirement", {}).get("text", ""))
    form.addRow(tr("고객 요구 원문", "Original customer text"), txt)
    if dlg.exec() == QDialog.Accepted:
        req_id = page.study.tasks.get("requirement", {}).get("input", {}).get("requirement", {}).get("id")
        draft = draft_requirement(txt.toPlainText(), req_id or "REQ-1")
        page.set_input("requirement", draft["body"])
        page.next_action.setText(
            " · ".join(map(str, draft["issues"]))
            if draft["issues"]
            else tr("해석한 단위와 조건을 확인하고 계산하세요.", "Review units and conditions, then evaluate.")
        )


def edit_requirement(page):
    body = copy.deepcopy(page.study.tasks.get("requirement", {}).get("input", {}))
    req = body.setdefault("requirement", {})
    cond = req.setdefault("conditions", {})
    target, speed, volts = req.get("target", {}), cond.get("speed", {}), cond.get("Vdc", {})
    # Preserve advanced quantities, ranges, tolerances and units through the full request editor.
    if (
        any(
            x and (x.get("unit") not in units or "range" in x)
            for x, units in ((target, ("N*m", "N·m", "Nm")), (speed, ("rpm",)), (volts, ("V",)))
        )
        or (set(target) - {"value", "unit", "torque"})
        or (set(speed) - {"value", "unit", "kind"})
        or (set(volts) - {"value", "unit", "port"})
    ):
        edit_json(page)
        return
    dlg, form = _form_dialog(page, tr("요구 정의", "Define requirement"))
    original = QLineEdit(req.get("text", ""))
    form.addRow(tr("고객 원문", "Original text"), original)
    # Blank input is missing. A typed zero is a valid torque or speed.
    val = [QLineEdit("" if d.get("value") is None else str(d["value"])) for d in (target, speed, volts)]
    types = [
        combo([(tr("확인 필요", "Clarify"), None)] + values, d.get(key))
        for d, key, values in (
            (
                target,
                "torque",
                [(tr("축 토크", "Shaft"), "shaft"), (tr("전자기 토크", "Electromagnetic"), "electromagnetic")],
            ),
            (
                speed,
                "kind",
                [(tr("기계 속도", "Mechanical"), "mechanical"), (tr("전기 속도", "Electrical"), "electrical")],
            ),
            (
                volts,
                "port",
                [
                    (tr("인버터 DC 단자", "Inverter terminal"), "inverter_dc_terminal"),
                    ("배터리 OCV", "battery_ocv"),
                ],
            ),
        )
    ]
    for name, field, typ in zip(("N·m", "rpm", "V"), val, types):
        line = QHBoxLayout()
        line.addWidget(field)
        line.addWidget(typ)
        form.addRow(name, line)
    scope = combo(
        [
            (tr("확인 필요", "Clarify"), None),
            (tr("정적 운전점", "Static"), "static"),
            (tr("지속시간 포함", "With duration"), "duration"),
        ],
        body.get("scope"),
    )
    form.addRow(tr("범위", "Scope"), scope)
    duration = req.get("duration") or {}
    if not isinstance(duration, dict) or duration.get("unit", "s") != "s":
        edit_json(page)
        return
    seconds = QLineEdit("" if duration.get("value") is None else str(duration["value"]))
    form.addRow(tr("지속시간 (s)", "Duration (s)"), seconds)
    if dlg.exec() != QDialog.Accepted:
        return
    req["id"] = req.get("id") or "REQ-1"
    req["text"] = original.text()
    for d, key, field, typ, unit, qual in zip(
        (req, cond, cond), ("target", "speed", "Vdc"), val, types, ("N*m", "rpm", "V"), ("torque", "kind", "port")
    ):
        new = {"unit": unit}
        if field.text().strip():
            new["value"] = float(field.text())
        if typ.currentData() is not None:
            new[qual] = typ.currentData()
        d[key] = new
    body["scope"] = scope.currentData()
    if seconds.text().strip():
        req["duration"] = {"value": float(seconds.text()), "unit": "s"}
    else:
        req.pop("duration", None)
    page.set_input("requirement", body)


def clone_candidate(page):
    from ...studies.design_experiment import DESIGN_VARIABLES

    body = copy.deepcopy(page.study.tasks.get("experiment", {}).get("input", {}))
    if not body.get("points") or not body.get("candidates"):
        raise InputValidationError("먼저 고정 운전점과 기준안을 입력하거나 요구에서 가져오세요.")
    dlg, form = _form_dialog(page, tr("후보 복제", "Clone candidate"))
    base = combo([(c["id"], i) for i, c in enumerate(body["candidates"])])
    name = QLineEdit()
    reason = QLineEdit()
    var = combo([(METRIC_NAMES.get(k, k), k) for k in sorted(DESIGN_VARIABLES)], "I_peak_max_A")
    value = QLineEdit()
    cost = QLineEdit()
    for title, field in (
        (tr("복제할 후보", "Copy from"), base),
        (tr("새 후보 이름", "Candidate name"), name),
        (tr("설계 가설", "Hypothesis"), reason),
        (tr("변경 변수", "Variable"), var),
        (tr("새 값 (표시 단위)", "New value (indicated unit)"), value),
    ):
        form.addRow(title, field)
    if "cost" in body.get("objectives", {}) or "cost" in body.get("constraints", {}) or any("cost" in r for r in body["candidates"]):
        cost.setPlaceholderText(tr("미확인은 공란", "Blank if unknown"))
        form.addRow(tr("신규 후보 비용", "New candidate cost"), cost)
    if dlg.exec() != QDialog.Accepted:
        return
    if (
        not name.text().strip()
        or name.text().strip() in [c["id"] for c in body["candidates"]]
        or not reason.text().strip()
    ):
        raise InputValidationError("서로 다른 후보 이름과 변경 이유를 입력하세요.")
    c = copy.deepcopy(body["candidates"][base.currentData()])
    c.update(id=name.text().strip(), reason=reason.text().strip())
    c.pop("cost", None)
    if cost.text().strip():
        c["cost"] = finite("cost", float(cost.text()))
    c["changes"][var.currentData()] = float(value.text())
    body["candidates"].append(c)
    task = page.study.tasks["experiment"]
    page.set_input("experiment", body, sources=task.get("sources"))


def choose_fault(page):
    from ...extensions.faultsim.study import SCENARIOS, scenario

    dlg, form = _form_dialog(page, tr("고장 조건 선택", "Fault scenario"))
    scenarios = combo([(tr(x["title"]["ko"], x["title"]["en"]), x["key"]) for x in SCENARIOS])
    form.addRow(tr("합성 시나리오", "Synthetic scenario"), scenarios)
    if dlg.exec() == QDialog.Accepted:
        page.set_input(
            "protection",
            {"scenario": scenario(scenarios.currentData()), "candidates": ["policy", "six_switch_off"]},
        )


def import_csv(page, filename, origin=None, source=None):
    body = copy.deepcopy(page.study.tasks.get("correlation", {}).get("input", {}))
    if not body:
        raise InputValidationError("시각 기준·센서·계측 허용오차를 포함한 입력을 먼저 준비하세요.")
    if origin is None:
        dlg, form = _form_dialog(page, tr("관측 출처와 계측 조건", "Observation provenance"))
        typ = combo(
            [
                (tr("합성", "Synthetic"), "synthetic"),
                (tr("실측", "Measured"), "measured"),
                (tr("외부 모델", "External model"), "external_model"),
            ]
        )
        source_field = QLineEdit(Path(filename).name)
        conditions = QLineEdit()
        sensors = QLineEdit(body.get("sensors", ""))
        clock = QLineEdit(body.get("clock", ""))
        error_fields = [
            (key, QLineEdit(str(body.get(key, ""))))
            for key in (
                "current_clock_offset_s",
                "max_skew_s",
                "slew_A_per_s",
                "voltage_error_V",
                "current_error_A",
                "acceptance_V",
            )
        ]
        for title, w in (
            (tr("자료 종류", "Origin"), typ),
            (tr("출처·개정", "Source and revision"), source_field),
            (tr("장비·온도·운전 조건", "Equipment and conditions"), conditions),
            (tr("센서와 측정 경계", "Sensors and ports"), sensors),
            (tr("시각 기준", "Clock reference"), clock),
        ):
            form.addRow(title, w)
        for label, (_, widget) in zip(
            (
                "전류 시각 오프셋 (s)",
                "허용 동기 오차 (s)",
                "전류 변화율 상한 (A/s)",
                "전압 계측 오차 (V)",
                "전류 계측 오차 (A)",
                "검증 허용 오차 (V)",
            ),
            error_fields,
        ):
            form.addRow(label, widget)
        if dlg.exec() != QDialog.Accepted:
            return
        body.update({key: float(field.text()) for key, field in error_fields})
        body.update(sensors=sensors.text(), clock=clock.text())
        origin, source = typ.currentData(), source_field.text()
        if not conditions.text().strip():
            raise InputValidationError("시험 장비와 운전 조건을 입력하세요.")
        body["conditions"] = conditions.text()
    body.update(csv_text=Path(filename).read_text(encoding="utf-8-sig"), origin=origin, source=source)
    page.set_input("correlation", body)
    page.next_action.setText(
        tr(
            "입력 전체에서 센서·동기·오차 설정을 확인하고 실행하세요.",
            "Review sensor, timing and error settings before running.",
        )
    )
