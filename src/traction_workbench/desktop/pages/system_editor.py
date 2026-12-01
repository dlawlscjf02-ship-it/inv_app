"""Edit physical candidate changes without rewriting the customer's requirements."""

import copy

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QScrollArea,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...errors import InputValidationError
from ...i18n import tr
from ...io import drive_from_dict, inverter_from_dict
from ...project import Project, load_project
from ...studies.supplier_offer import offer_sections
from ...studies.rfq_scope import unmodelled_clauses
from ...studies.system_design import candidate_scope_approval, fault_line_ids, validate_fault_condition


class SystemEditor(QDialog):
    def __init__(self, page, body):
        super().__init__(page)
        self.body = copy.deepcopy(body)
        self.page = page
        self.setWindowTitle(
            tr("시스템 설계 후보와 공통 고장 조건", "System candidates and common fault condition")
        )
        self.resize(980, 660)
        layout = QVBoxLayout(self)
        offer = self.body["offer"]
        layout.addWidget(
            QLabel(f"{offer['rfq_id']} · {offer['boundary']} · " + ", ".join(r["id"] for r in offer["lines"]))
        )
        self.keys = [("name", tr("설계", "Design")), ("supplier", tr("공급사 (선택)", "Supplier (optional)"))]
        bounds = offer["boundary"]
        sections = offer_sections(offer)
        if "driveline" in sections:
            self.keys.extend([
                ("gear_ratio", tr("기어비", "Gear ratio")),
                ("gear_eta_forward", tr("감속기 구동 효율", "Gear motoring efficiency")),
                ("gear_eta_reverse", tr("감속기 회생 효율", "Gear regen efficiency")),
            ])
        if "drive" in sections or bounds == "inverter":
            self.keys.append(("inverter_current_peak_A", tr("인버터 한계 (A pk)", "Inverter limit (A pk)")))
        if bounds == "integrated":
            self.keys.extend([
                ("lv_max_output_A", tr("LV 출력 (A)", "LV output (A)")),
                ("lv_max_output_W", tr("LV 출력 (W)", "LV output (W)")),
                ("lv_efficiency", tr("DC/DC 효율 (0–1)", "DC/DC efficiency (0–1)")),
            ])
            if any(r.get("mode") == "parked_charge" for r in offer["lines"]):
                self.keys.extend([
                    ("obc_max_output_W", tr("OBC HV 출력 (W)", "OBC HV output (W)")),
                    ("obc_max_output_A", tr("OBC HV 출력 (A)", "OBC HV output (A)")),
                    ("obc_efficiency", tr("OBC 효율 (0–1)", "OBC efficiency (0–1)")),
                    ("pdu_max_current_A", tr("PDU 전류 정격 (A)", "PDU rating (A)")),
                    ("pdu_resistance_ohm", tr("PDU 가지 저항 (Ω)", "PDU branch resistance (Ω)")),
                ])
        self.offer_keys = {key for key, _ in self.keys if key not in ("name", "supplier")}
        drives_fault_plant = bounds in ("drive_unit", "e_axle")
        if drives_fault_plant or body.get("fault"):
            self.keys.extend([
                ("capacitance_uF", tr("유효 C (µF)", "Effective C (µF)")),
                ("debounce_ms", tr("백업 지연 (ms)", "Debounce (ms)")),
            ])
        if "drive" in sections and bounds != "inverter":
            self.keys.append(("regen_limit_Nm", tr("회생 한계 |N·m|", "Regen cap |N·m|")))
        self.table = QTableWidget(0, len(self.keys) + 1)
        self.table.setHorizontalHeaderLabels(
            [label for _, label in self.keys] + [tr("제품 자료", "Product revision")]
        )
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)
        self.originals = []
        for c in body["candidates"]:
            self.add_row(c)
        row = QHBoxLayout()
        for label, action in [
            (tr("후보 추가", "Add candidate"), lambda: self.add_row({})),
            (tr("다른 제품 개정 추가…", "Add project revision…"), self.add_project),
            (tr("선택 후보 삭제", "Remove row"), self.remove),
        ]:
            btn = QPushButton(label)
            btn.clicked.connect(lambda _=False, op=action: op())
            row.addWidget(btn)
        if bounds == "inverter":
            inv_button = QPushButton(tr("선택 후보의 인버터 사양·근거", "Selected inverter ratings and evidence"))
            inv_button.clicked.connect(self.edit_inverter)
            row.addWidget(inv_button)
        layout.addLayout(row)
        if any(unmodelled_clauses(line.get("text", ""), line.get("mode")) for line in offer["lines"]):
            approval = QPushButton(tr("선택 후보에 대한 고객의 범위 합의", "Customer scope agreement for selected candidate"))
            approval.clicked.connect(self.edit_approval)
            layout.addWidget(approval)
        self.enable_fault = QCheckBox(
            tr(
                "선택한 회생 운전점에서 배터리 접촉기 개방 시험",
                "Test battery contactor opening at selected regen points",
            )
        )
        layout.addWidget(self.enable_fault)
        self.fault_box = QWidget()
        form = QFormLayout(self.fault_box)
        existing = body.get("fault") or {}
        self.enable_fault.setEnabled(drives_fault_plant or bool(existing))
        if not drives_fault_plant:
            self.enable_fault.setToolTip(tr("이 과도 모델에는 독립된 구동 DC 링크와 모터축이 필요합니다.",
                                            "This transient model requires an isolated traction DC link and a motor shaft."))
        self.points = QListWidget()
        self.points.setMaximumHeight(105)
        selected = set(fault_line_ids(existing)) if existing else set()
        for point in offer["lines"]:
            item = QListWidgetItem(point["id"] + " · " + point.get("text", ""), self.points)
            item.setData(Qt.UserRole, point["id"])
            item.setToolTip(point.get("text", ""))
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if point["id"] in selected else Qt.Unchecked)
        form.addRow(tr("고장 시험할 고객 운전점 (복수 선택)", "Customer points for fault testing (select one or more)"), self.points)
        self.pwm = QComboBox()
        self.pwm.addItem(tr("PWM 평균 모델", "Averaged PWM"), "averaged")
        self.pwm.addItem(tr("캐리어 스위칭 모델", "Explicit carrier switching"), "switched")
        self.pwm.setCurrentIndex(self.pwm.findData(existing.get("pwm_model", "averaged")))
        form.addRow(tr("인버터 모델", "Inverter model"), self.pwm)
        self.fields = {}
        for key, label in [
            ("backup", tr("백업 과전압 메커니즘", "Backup OV mechanism")),
            ("disable", tr("상실시킬 주 비교기 (선택)", "Primary comparator to disable (optional)")),
            ("limit_V", tr("DC 링크 한계 (V)", "DC-link limit (V)")),
            ("match_voltage_V", tr("단자전압 각 샘플 허용폭 ±V", "Terminal band for every sample ±V")),
            ("match_torque_Nm", tr("축토크 각 샘플 허용폭 ±N·m", "Shaft band for every sample ±N·m")),
            ("theta0_deg", tr("초기 전기각 (°, 선택)", "Initial electrical angle (°, optional)")),
            ("match_hold_ms", tr("고장 전 일치 유지 (ms)", "Pre-fault matching window (ms)")),
            ("conditioning_ms", tr("시험 시계 시작 전 준비 시간 (ms)", "Pre-roll before test time zero (ms)")),
            ("open_ms", tr("접촉기 개방 (ms)", "Contactor opens (ms)")),
            ("end_ms", tr("관측 종료 (ms)", "End of observation (ms)")),
            ("step_us", tr("최대 스텝 (µs, 절반으로 재검산)", "Max step (µs, repeated at half step)")),
            ("basis", tr("정격과 일치 허용폭의 근거", "Source for rating and matching bands")),
        ]:
            if key in ("backup", "disable") and page.study.project.has("fault_sim"):
                descriptors = page.study.project.data("fault_sim").get("mechanisms", [])
                expected = "overvoltage_sw" if key == "backup" else "overvoltage_hw"
                names = [x["id"] for x in descriptors if x.get("kind") == expected]
                edit = QComboBox()
                edit.setEditable(True)
                edit.addItems(([""] if key == "disable" else []) + names)
                if existing.get(key):
                    edit.setCurrentText(existing[key])
            else:
                edit = QLineEdit(str(existing.get(key, "")))
            self.fields[key] = edit
            form.addRow(label, edit)
        self.extra_ids = QLineEdit(", ".join(existing.get("additional_requirements", [])))
        self.extra_ids.setPlaceholderText("FSR-02, TSR-06")
        form.addRow(tr("함께 판정할 요구 ID (선택)", "Other required fault IDs (optional)"), self.extra_ids)
        self.supply_range = QLineEdit(", ".join(str(v) for v in existing.get("source_ocv_range_V", [])))
        self.supply_range.setPlaceholderText(
            tr("빈칸은 프로젝트 전원 고정", "Blank keeps the project source fixed")
        )
        form.addRow(
            tr("조정 가능한 시험 전원 OCV 최소, 최대 (V)", "Adjustable bench OCV min, max (V)"),
            self.supply_range,
        )
        fault_scroll = QScrollArea()
        fault_scroll.setWidgetResizable(True)
        fault_scroll.setWidget(self.fault_box)
        layout.addWidget(fault_scroll, 1)
        self.enable_fault.toggled.connect(fault_scroll.setVisible)
        self.enable_fault.setChecked(bool(existing))
        fault_scroll.setVisible(bool(existing))
        self.note = QLabel(
            tr("빈 설계값은 해당 제품의 값을 사용합니다.", "Blank candidate values use the product definition.")
        )
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.accepted.connect(self.apply)
        box.rejected.connect(self.reject)
        layout.addWidget(box)

    def add_row(self, candidate):
        self.originals.append(copy.deepcopy(candidate))
        i = self.table.rowCount()
        self.table.insertRow(i)
        for j, (key, _) in enumerate(self.keys):
            value = candidate.get(key, candidate.get("offer_changes", {}).get(key, ""))
            self.table.setItem(i, j, QTableWidgetItem(str(value)))
        doc = candidate.get("project", {}).get("project")
        source = QTableWidgetItem(
            f"{doc['id']} · {doc['revision']}" if doc else tr("현재 제품", "Current product")
        )
        source.setFlags(source.flags() & ~Qt.ItemIsEditable)
        self.table.setItem(i, len(self.keys), source)

    def add_project(self):
        path, _ = QFileDialog.getOpenFileName(
            self, tr("후보 제품 개정", "Candidate project"), "", "Project (*.json)"
        )
        if path:
            try:
                project = load_project(path)
                self.add_row({"name": project.label, "project": project.to_dict()})
                self.table.selectRow(self.table.rowCount() - 1)
            except (OSError, ValueError) as exc:
                self.note.setText(str(exc))

    def edit_inverter(self):
        from .offer_editor import _field, _json_field, _json_value, _number
        row = self.table.currentRow()
        if row < 0:
            self.note.setText(tr("사양을 연결할 후보를 선택하세요.", "Select the product whose ratings you are entering."))
            return
        candidate = self.originals[row]
        stored = candidate.get("inverter", {})
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("후보 인버터 사양", "Candidate inverter ratings"))
        dialog.resize(590, 330)
        layout = QVBoxLayout(dialog)
        heading = QLabel(self.table.item(row, 0).text())
        heading.setTextFormat(Qt.PlainText)
        layout.addWidget(heading)
        form = QFormLayout()
        layout.addLayout(form)
        project = Project.from_dict(candidate["project"]) if "project" in candidate else None
        electrical = None
        if project is not None and project.has("drive"):
            unit = drive_from_dict(project.data("drive")).inverter
            model = QLabel(f"{project.label} · {unit.inverter_id} · {unit.current_limit_A_peak:g} A peak")
            model.setWordWrap(True)
            model.setTextFormat(Qt.PlainText)
            form.addRow(tr("제품 개정의 인버터", "Inverter from product revision"), model)
        else:
            electrical = _json_field(form, "candidate_electrical", "이 후보의 단품 인버터 전기 사양 (JSON)",
                                     "Standalone electrical specification for this candidate (JSON)", stored.get("electrical"))
        lo, hi = stored.get("frequency_range_Hz") or (None, None)
        minimum = _field(form, "candidate_frequency_min", "검증한 기본파 주파수 하한 (Hz)", "Applicable frequency minimum (Hz)", lo)
        maximum = _field(form, "candidate_frequency_max", "검증한 기본파 주파수 상한 (Hz)", "Applicable frequency maximum (Hz)", hi)
        source = _field(form, "candidate_frequency_source", "이 후보에 적용되는 사양서·개정", "Applicable source document and revision", stored.get("basis"))
        message = QLabel(tr("다른 제품 개정을 가져오면 그 제품의 정격과 기본파 모델 적용 범위를 사용합니다.",
                            "For an imported revision, use that product's current rating and evidence for the frequency range."))
        message.setWordWrap(True)
        layout.addWidget(message)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        layout.addWidget(buttons)

        def save():
            try:
                low, high = _number(minimum), _number(maximum)
                spec = {}
                if low is not None or high is not None or source.text().strip():
                    if low is None or high is None or not 0 <= low <= high or not source.text().strip():
                        raise InputValidationError(tr("기본파 주파수 범위와 해당 근거 문서를 함께 입력하세요.",
                                                      "Enter an ordered, nonnegative frequency range and its source."))
                    spec = {"frequency_range_Hz": [low, high], "basis": source.text().strip()}
                if electrical is not None:
                    body = _json_value(electrical, dict)
                    if body is not None:
                        inverter_from_dict(body)
                        spec["electrical"] = body
                if spec:
                    candidate["inverter"] = spec
                else:
                    candidate.pop("inverter", None)
                dialog.accept()
            except (ValueError, TypeError) as exc:
                message.setText(str(exc))

        buttons.accepted.connect(save)
        buttons.rejected.connect(dialog.reject)
        dialog.exec()

    def remove(self):
        i = self.table.currentRow()
        if i >= 0:
            self.originals.pop(i)
            self.table.removeRow(i)

    def candidate_at(self, index):
        candidate = copy.deepcopy(self.originals[index])
        changes = candidate.setdefault("offer_changes", {})
        for j, (key, _) in enumerate(self.keys):
            text = self.table.item(index, j).text().strip()
            dest = changes if key in self.offer_keys else candidate
            if text:
                dest[key] = text if key in ("name", "supplier") else float(text)
            else:
                dest.pop(key, None)
        if not candidate.get("name"):
            raise InputValidationError(tr("후보 이름을 입력하세요.", "Enter the candidate name."))
        return candidate

    def edit_approval(self):
        index = self.table.currentRow()
        if index < 0:
            self.note.setText(tr("후보를 선택하세요.", "Select the candidate."))
            return
        try:
            candidate = self.candidate_at(index)
        except ValueError as exc:
            self.note.setText(str(exc))
            return
        offer = self.body["offer"]
        records = self.originals[index].get("scope_exclusions", [])
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("후보별 고객 범위 합의", "Customer scope for this candidate"))
        form = QFormLayout(dialog)
        form.addRow(tr("설계", "Design"), QLabel(candidate["name"]))
        clause = QComboBox()
        clause.setObjectName("candidate_scope_clause")
        for line in offer["lines"]:
            for raw in unmodelled_clauses(line.get("text", ""), line.get("mode")):
                clause.addItem(f"{line['id']} · {raw}", (line["id"], raw))
        form.addRow(tr("고객 원문 조항", "Customer clause"), clause)
        reference = QLineEdit()
        reference.setObjectName("candidate_scope_reference")
        form.addRow(tr("고객 합의 문서·개정·조항", "Customer agreement, revision and clause"), reference)
        note = QLabel()
        note.setWordWrap(True)
        form.addRow(note)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        withdraw = buttons.addButton(tr("제외 철회", "Withdraw exclusion"), QDialogButtonBox.ActionRole)
        form.addRow(buttons)

        def selected():
            line_id, raw = clause.currentData()
            return next((r for r in records if r["line_id"] == line_id and r["clause"] == raw), None)
        def record(ref):
            line_id, raw = clause.currentData()
            return candidate_scope_approval(offer, candidate, self.page.study.project, line_id, raw, ref)
        def inspect():
            stored = selected()
            reference.setText(stored["reference"] if stored else "")
            valid = bool(stored and stored == record(stored["reference"]))
            note.setText(tr("현재 구성에 적용되는 제외", "Exclusion applies to this revision") if valid
                         else tr("미확정 · 이 제품과 조항에 해당하는 고객 합의가 필요합니다.",
                                 "Open. Supply an agreement that applies to this product and clause."))
            withdraw.setEnabled(bool(stored))
        def apply(remove=False):
            try:
                updated = [r for r in records if r != selected()]
                if not remove:
                    updated.append(record(reference.text()))
                if updated:
                    self.originals[index]["scope_exclusions"] = updated
                else:
                    self.originals[index].pop("scope_exclusions", None)
                dialog.accept()
            except (ValueError, TypeError) as exc:
                note.setText(str(exc))
        clause.currentIndexChanged.connect(inspect)
        buttons.accepted.connect(apply)
        withdraw.clicked.connect(lambda: apply(remove=True))
        buttons.rejected.connect(dialog.reject)
        inspect()
        dialog.exec()

    def apply(self):
        try:
            candidates = [self.candidate_at(i) for i in range(self.table.rowCount())]
            if len({c["name"] for c in candidates}) != len(candidates):
                raise InputValidationError(tr("후보마다 서로 다른 이름을 입력하세요.", "Enter a distinct name for each candidate."))
            if not candidates:
                raise InputValidationError(tr("후보를 하나 이상 추가하세요.", "Add at least one candidate."))
            fault = None
            if self.enable_fault.isChecked():
                fault = {
                    k: v
                    for k, v in (self.body.get("fault") or {}).items()
                    if k in ("additional_requirements", "source_ocv_range_V")
                }
                points = [self.points.item(i).data(Qt.UserRole) for i in range(self.points.count())
                          if self.points.item(i).checkState() == Qt.Checked]
                previous_fault = self.body.get("fault") or {}
                previous = fault_line_ids(previous_fault) if previous_fault else []
                points = [p for p in previous if p in points] + [p for p in points if p not in previous]
                if len(points) == 1 and "line_ids" not in previous_fault:
                    fault["line_id"] = points[0]
                else:
                    fault["line_ids"] = points
                if self.pwm.currentData() == "switched" or "pwm_model" in (self.body.get("fault") or {}):
                    fault["pwm_model"] = self.pwm.currentData()
                for k, edit in self.fields.items():
                    text = (edit.currentText() if isinstance(edit, QComboBox) else edit.text()).strip()
                    if k in ("disable", "conditioning_ms", "theta0_deg") and not text:
                        continue
                    fault[k] = text if k in ("backup", "disable", "basis") else float(text)
                ids = [x.strip() for x in self.extra_ids.text().split(",") if x.strip()]
                fault.pop("additional_requirements", None)
                if ids:
                    fault["additional_requirements"] = ids
                voltage = self.supply_range.text().strip()
                fault.pop("source_ocv_range_V", None)
                if voltage:
                    fault["source_ocv_range_V"] = [float(x.strip()) for x in voltage.split(",")]
                validate_fault_condition(fault, self.body["offer"])
            if fault is None and any("debounce_ms" in c for c in candidates):
                raise InputValidationError(
                    tr(
                        "백업 지연을 비교하려면 공통 고장 조건을 입력하세요.",
                        "Select a fault case to compare debounce.",
                    )
                )
            self.body.update(candidates=candidates, fault=fault)
        except (ValueError, TypeError) as exc:
            self.note.setText(str(exc))
            return
        self.accept()
