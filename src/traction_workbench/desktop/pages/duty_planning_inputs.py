"""Editable engineering search bounds and bench resources attached to the normal duty input form."""

import math
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGridLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr


def numeric(widget, name):
    raw = widget.text().strip()
    if not raw:
        return None
    try:
        v = float(raw)
    except ValueError:
        v = math.nan
    if not math.isfinite(v) or v < 0:
        raise ValueError(tr("0 이상의 유한값이 필요합니다.", "Enter a finite nonnegative value.") + " · " + name)
    return v


def field(value=None):
    return QLineEdit("" if value is None else str(value))


class SearchBounds(QWidget):
    def __init__(self, body, design=None):
        super().__init__()
        policy = body.get("repair_policy") or {}
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.design = QComboBox()
        self.names = [d["id"] for d in body.get("designs", [])]
        for name in self.names:
            self.design.addItem(name, name)
        selected = design or policy.get("design_id") or body.get("baseline_id")
        self.design.setCurrentIndex(self.design.findData(selected))
        form.addRow(tr("변경할 설계", "Design to change"), self.design)
        grid = QGridLayout()
        layout.addLayout(grid)
        self.fields = {}
        for i, title in enumerate(
            (
                tr("허용 변경", "Allow change"),
                tr("최소", "Min"),
                tr("최대", "Max"),
                tr("간격", "Step"),
                tr("허용 근거", "Basis"),
            )
        ):
            grid.addWidget(QLabel(title), 0, i)
        for i, (key, title) in enumerate(
            (
                ("current_A_peak", tr("전류 상한 (A 피크)", "Current cap (A peak)")),
                ("requirement", tr("고객과 협의할 시간 (s)", "Proposed customer timing (s)")),
            ),
            1,
        ):
            raw = policy.get(key) or {}
            check = QCheckBox(title)
            check.setChecked(bool(raw))
            grid.addWidget(check, i, 0)
            items = {k: field(raw.get(k)) for k in ("min", "max", "step", "basis")}
            for c, box in enumerate(items.values(), 1):
                grid.addWidget(box, i, c)
                box.setEnabled(check.isChecked())
                check.toggled.connect(box.setEnabled)
            self.fields[key] = (check, items)
        row = QFormLayout()
        layout.addLayout(row)
        self.revision = field((policy.get("current_A_peak") or {}).get("revision"))
        row.addRow(tr("새 제어 개정 (있을 때)", "New control revision, if assigned"), self.revision)
        current_check = self.fields["current_A_peak"][0]
        self.revision.setEnabled(current_check.isChecked())
        current_check.toggled.connect(self.revision.setEnabled)
        self.query = QComboBox()
        for q in body.get("queries", []):
            self.query.addItem(q["id"], q["id"])
        self.timing = QComboBox()
        self.timing.addItem(tr("부하 지속시간 (s)", "Load time (s)"), "load_s")
        self.timing.addItem(tr("영토크 휴지시간 (s)", "Zero-torque rest (s)"), "rest_s")
        req = policy.get("requirement") or {}
        if req:
            self.query.setCurrentIndex(self.query.findData(req.get("query_id")))
            self.timing.setCurrentIndex(self.timing.findData(req.get("field")))
        req_check = self.fields["requirement"][0]
        for label, widget in (
            (tr("협의 대상 고객 질의", "Customer duty to renegotiate"), self.query),
            (tr("협의 대상 시간", "Proposed time change"), self.timing),
        ):
            row.addRow(label, widget)
            widget.setEnabled(req_check.isChecked())
            req_check.toggled.connect(widget.setEnabled)
        self.cooling = QListWidget()
        self.cooling.setMaximumHeight(95)
        for name in self.names:
            item = QListWidgetItem(name)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if name in policy.get("cooling_from", []) else Qt.Unchecked)
            self.cooling.addItem(item)
        row.addRow(tr("냉각 제원을 가져올 후보", "Candidates supplying cooling data"), self.cooling)
        self.combine = QCheckBox(tr("선택한 냉각 부품과 전류 설정을 함께 변경", "Also test the selected coolers with each current setting"))
        self.combine.setChecked(bool(policy.get("combine_cooling_current")))
        def enable_pairs():
            self.combine.setEnabled(current_check.isChecked() and any(
                self.cooling.item(i).checkState() == Qt.Checked for i in range(self.cooling.count())))
        current_check.toggled.connect(enable_pairs)
        self.cooling.itemChanged.connect(enable_pairs)
        enable_pairs()
        row.addRow(self.combine)
        layout.addStretch()

    def values(self):
        result = {"design_id": self.design.currentData()}
        for k, (check, boxes) in self.fields.items():
            if not check.isChecked():
                continue
            vals = {name: numeric(boxes[name], name) for name in ("min", "max", "step")}
            if None in vals.values() or vals["step"] <= 0 or vals["max"] < vals["min"]:
                raise ValueError(
                    tr(
                        "탐색의 최소·최대와 양수 간격을 확인하세요.",
                        "Check the search minimum, maximum and positive step.",
                    )
                )
            if boxes["basis"].text().strip():
                vals["basis"] = boxes["basis"].text().strip()
            if k == "current_A_peak" and self.revision.text().strip():
                vals["revision"] = self.revision.text().strip()
            if k == "requirement":
                if self.query.currentData() is None:
                    raise ValueError(
                        tr("협의할 고객 질의가 필요합니다.", "Select the customer duty to renegotiate.")
                    )
                vals.update(query_id=self.query.currentData(), field=self.timing.currentData())
            result[k] = vals
        donors = [
            self.cooling.item(i).text()
            for i in range(self.cooling.count())
            if self.cooling.item(i).checkState() == Qt.Checked
        ]
        if donors:
            result["cooling_from"] = donors
        if self.combine.isEnabled() and self.combine.isChecked():
            result["combine_cooling_current"] = True
        return result if len(result) > 1 else None


class BenchSettings(QWidget):
    def __init__(self, body):
        super().__init__()
        raw = body.get("test_planning") or {}
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.inputs = {}
        for key, title in (
            ("budget_min", tr("사용 가능 시간 (분)", "Available bench time (min)")),
            ("setup_min", tr("캠페인 최초 준비 (분)", "Initial setup (min)")),
            ("overhead_min_per_run", tr("취득당 추가 시간 (분)", "Overhead per acquisition (min)")),
            ("changeover_min", tr("시편 교체당 시간 (분)", "Changeover per specimen (min)")),
            ("overhead_basis", tr("작업 시간 근거", "Timing source")),
            ("card_limit", tr("제안할 취득 수 상한", "Maximum acquisitions to propose")),
        ):
            self.inputs[key] = field(raw.get(key))
            form.addRow(title, self.inputs[key])
        self.articles = QTableWidget(len(body.get("designs", [])), 2)
        self.articles.setHorizontalHeaderLabels(
            [tr("설계", "Design"), tr("실물 시편 ID", "Physical specimen ID")]
        )
        self.articles.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        for i, d in enumerate(body.get("designs", [])):
            name = d["id"]
            item = QTableWidgetItem(name)
            item.setFlags(item.flags() & ~Qt.ItemIsEditable)
            self.articles.setItem(i, 0, item)
            self.articles.setItem(i, 1, QTableWidgetItem((raw.get("specimens") or {}).get(name, "")))
        layout.addWidget(self.articles, 1)
        self.resources = QTableWidget(3, 3)
        self.resources.setHorizontalHeaderLabels(
            [tr("시험 자원", "Resource"), tr("가용 여부", "Available"), tr("확인 근거", "Source")]
        )
        self.resources.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.resource_keys = ("bench", "instruments", "operator")
        for i, (k, name) in enumerate(
            zip(
                self.resource_keys,
                (tr("시험대", "Bench"), tr("교정 계측기", "Calibrated instruments"), tr("작업자", "Operator")),
            )
        ):
            item = QTableWidgetItem(name)
            item.setFlags(item.flags() & ~Qt.ItemIsEditable)
            self.resources.setItem(i, 0, item)
            resource = (raw.get("resources") or {}).get(k, {})
            box = QComboBox()
            for label, data in (
                (tr("미확인", "Unknown"), None),
                (tr("가용", "Available"), True),
                (tr("불가", "Unavailable"), False),
            ):
                box.addItem(label, data)
            box.setCurrentIndex(box.findData(resource.get("available")))
            self.resources.setCellWidget(i, 1, box)
            self.resources.setItem(i, 2, QTableWidgetItem(resource.get("source") or ""))
        layout.addWidget(self.resources, 1)

    def values(self):
        result = {}
        for k, w in self.inputs.items():
            if not w.text().strip():
                continue
            value = w.text().strip() if k == "overhead_basis" else numeric(w, k)
            if k == "card_limit":
                if not value.is_integer() or not 1 <= value <= 20:
                    raise ValueError(
                        tr("취득 수 상한은 1~20의 정수입니다.", "Use an integer acquisition limit from 1 to 20.")
                    )
                value = int(value)
            result[k] = value
        specimens = {
            self.articles.item(i, 0).text(): self.articles.item(i, 1).text().strip()
            for i in range(self.articles.rowCount())
            if self.articles.item(i, 1).text().strip()
        }
        if specimens:
            result["specimens"] = specimens
        resources = {}
        for i, k in enumerate(self.resource_keys):
            available = self.resources.cellWidget(i, 1).currentData()
            source = self.resources.item(i, 2).text().strip()
            if available is not None or source:
                resources[k] = {"available": available, "source": source}
        if resources:
            result["resources"] = resources
        return result or None
