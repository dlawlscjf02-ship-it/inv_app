"""Edit catalogue parts, schedules, evidence and acceptance criteria with their physical units."""
from __future__ import annotations

import copy
import json
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QPushButton, QStyledItemDelegate, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from ...files import load_json_file, parse_json
from ...i18n import tr

_NAMES = {
    "offer": "고객 RFQ", "catalog": "부품 카탈로그", "motors": "모터", "inverters": "인버터",
    "gears": "감속기", "cooling": "냉각계", "ratings": "정격과 적용 범위", "drive": "구동계 모델",
    "limits": "한계", "lines": "고객 요구", "design": "설계", "candidates": "설계 후보",
    "parts": "부품", "id": "식별자", "name": "이름", "source": "자료 출처", "basis": "적용 근거",
    "origin": "자료 종류", "revision": "개정", "mode": "운전 모드", "scope": "적용 범위",
    "initial_V": "초기 전압 (V)", "capacitance_uF": "유효 정전용량 (µF)", "min_V": "전압 하한 (V)",
    "max_V": "전압 상한 (V)", "horizon_ms": "관측 시간 (ms)", "valid_voltage_V": "유효 전압 범위 (V)",
    "ports": "전력 포트", "corners": "편차 조건", "state": "연결 상태", "schedule": "시간별 포트 조건",
    "at_ms": "기준 시각 (ms)", "power_W": "버스 유입 전력 (W)", "trip_V": "동작 전압 (V)",
    "delay_ms": "작동 지연 (ms)", "current_limit_A": "포트 전류 한계 (A)",
    "regen_fraction": "작동 후 회생 전력 비율", "regen_factor": "회생 전력 배수", "samples_csv": "원본 계측 CSV",
    "captures": "파형과 계측 조건", "budget_min": "시험 예산 (분)", "cases": "시험 조건",
    "safe_band_Nm": "안전 토크 범위 (N·m)", "deadline_ms": "안전 토크 도달 시한 (ms)",
    "hold_ms": "유지 시간 (ms)", "target_Nm": "고객 목표 토크 (N·m)", "tolerance_Nm": "허용 편차 (N·m)",
    "max_interruption_ms": "최대 연속 이탈 시간 (ms)", "max_sample_gap_ms": "허용 표본 간격 (ms)",
    "observe_ms": "관측 시간 (ms)", "prehold_ms": "주입 전 확인 시간 (ms)", "port": "관측 포트",
    "oil_temp_C": "감속기 오일 온도 (°C)", "limit_V": "전압 한계 (V)", "conditions": "운전 조건",
    "evidence": "근거", "observations": "관측 결과", "predictions": "예측", "kind": "종류",
    "conditions_basis": "시험품·설정·환경 확인 근거", "event_basis": "실제 접점 개방의 시각 근거",
    "role": "시험 역할", "max_slew_V_per_ms": "물리 전압 변화율 상계 (V/ms)", "slew_source": "변화율 상계 출처",
    "linear_range_V": "센서 선형 범위 (V)", "event_bracket_ms": "마지막 닫힘과 첫 개방 시각 (ms)",
    "accuracy_V": "전압 계측 오차 (V)", "time_error_ms": "시각 오차 (ms)", "budget_basis": "시험 비용·예산의 근거",
    "reference_dut_id": "기준 시험품 ID", "reference_in_scope": "기준 시험품의 적용 범위 포함 여부",
    "samples": "시계열 표본", "tests": "시험 조건", "cost_min": "후보 한 건의 시험 시간 (분)",
    "acquisition_id": "원본 취득 식별자", "unit_id": "실제 시험품 식별자", "design_key": "대상 제품·제어 SHA-256",
    "identity": "시험 구성과 개정", "assembly_revision": "조립체 개정", "control_revision": "제어 개정",
    "sign_convention": "측정 포트 부호 규약", "condition": "운전 조건", "initial": "초기 열 상태",
    "speed_rpm": "속도 (rpm)", "torque_Nm": "축 토크 (N·m)", "dc_V": "인버터 DC 단자 (V)",
    "coolant_C": "냉각수 (°C)", "oil_C": "감속기 오일 (°C)", "cycles": "회수",
    "load_s": "부하 지속시간 (s)", "rest_s": "반복 사이 영토크 휴지 (s)", "initial_C": "초기 온도 허용편차 (K)",
    "transition_s": "상태 전환 허용시간 (s)", "setup_basis": "시험품 구성 및 장비 근거",
    "initial_basis": "초기 열 상태 관측 근거", "load_basis": "실제 부하 인가 근거", "clock_basis": "시각 원점과 동기 근거",
    "metrology": "계측 교정과 오차 한계", "qualified": "명시한 계측 근거 확인",
    "interpolation_source": "표본 간 불확도 상계의 출처", "time_error_s": "시각 오차 (s)", "max_gap_s": "최대 표본 간격 (s)",
    "channels": "측정 채널과 적용 범위", "error": "절대 계측 오차 (채널 단위)",
    "interpolation_error": "표본 간 절대 오차 한계 (채널 단위)", "linear_range": "센서 선형 범위 [최소, 최대]",
    "measurement_of": "측정한 실제 위치", "method": "측정 방법",
}


def field_label(key):
    if isinstance(key, int):
        return f"[{key + 1}]"
    fallback = key.replace("_", " ")
    return tr(_NAMES.get(key, fallback), fallback)


def _formatted(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


class _ValueEditor(QStyledItemDelegate):
    def createEditor(self, parent, option, index):
        choices = index.data(Qt.UserRole)
        if choices:
            box = QComboBox(parent)
            box.addItems(choices)
            return box
        return super().createEditor(parent, option, index)

    def setEditorData(self, editor, index):
        if isinstance(editor, QComboBox):
            editor.setCurrentText(index.data(Qt.EditRole))
        else:
            super().setEditorData(editor, index)

    def setModelData(self, editor, model, index):
        if isinstance(editor, QComboBox):
            model.setData(index, editor.currentText(), Qt.EditRole)
        else:
            super().setModelData(editor, model, index)


class DecisionInputs(QDialog):
    """Nested quantities have typed, editable leaves. Raw files and CSV traces can be imported at their own node."""

    def __init__(self, parent, title, document):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(890, 610)
        self.body = copy.deepcopy(document)
        layout = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("항목, 부품명 또는 단위로 찾기", "Find a field, component or unit"))
        layout.addWidget(self.search)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels([tr("항목 · 단위", "Quantity / units"), tr("값 · 출처", "Value / source")])
        self.tree.setAlternatingRowColors(True)
        self.tree.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tree.setItemDelegateForColumn(1, _ValueEditor(self.tree))
        self.rename = QShortcut(QKeySequence("F2"), self.tree)
        self.rename.activated.connect(lambda: self._edit(self.tree.currentItem(), 1))
        self.tree.header().setSectionResizeMode(0, QHeaderView.Interactive)
        self.tree.setColumnWidth(0, 350)
        layout.addWidget(self.tree, 1)
        self.error = QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.duplicate = QPushButton(tr("목록 행 복제", "Duplicate list row"))
        self.remove = QPushButton(tr("목록 행 삭제", "Remove list row"))
        self.import_btn = QPushButton(tr("선택 항목 파일 가져오기", "Import into selected field"))
        for button, action in ((self.duplicate, self._duplicate), (self.remove, self._remove), (self.import_btn, self._import)):
            controls.addWidget(button)
            button.clicked.connect(action)
        controls.addStretch(1)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        controls.addWidget(self.buttons)
        self.buttons.accepted.connect(self._accept)
        self.buttons.rejected.connect(self.reject)
        self.tree.itemDoubleClicked.connect(self._edit)
        self.tree.currentItemChanged.connect(self._selection)
        self.search.textChanged.connect(self._filter)
        self._rebuild(())

    def _at(self, path):
        node = self.body
        for step in path:
            node = node[step]
        return node

    def _set(self, path, value):
        if path:
            self._at(path[:-1])[path[-1]] = value
        else:
            self.body = value

    def _rebuild(self, focus):
        self.tree.clear()
        self.items = {}
        def populate(parent, path, value):
            key = path[-1] if path else self.windowTitle()
            label = field_label(key)
            if len(path) == 1 and "transition_s" in self.body and key in ("speed_rpm", "torque_Nm", "dc_V", "coolant_C", "oil_C"):
                label += tr(" 허용 편차", " tolerance")
            group = isinstance(value, (list, dict))
            if isinstance(key, int) and isinstance(value, dict):
                label += "   " + str(next((value[k] for k in ("name", "id", "line_id", "case_id", "source") if value.get(k)), ""))
            contents = (f"{len(value)}" if group else _formatted(value))
            item = QTreeWidgetItem([label, contents])
            parent.addChild(item)
            self.items[path] = item
            item.setData(0, Qt.UserRole, list(path))
            item.setToolTip(0, " / ".join(map(str, path)))
            if not group:
                item.setFlags(item.flags() | Qt.ItemIsEditable)
                if key == "role" and "metrology" in self.body:
                    choices = ["calibration", "validation"]
                elif key == "role":
                    choices = ["normal", "challenge", "held_out"] if "tests" in path else ["fit", "holdout"]
                elif key == "origin":
                    choices = (["synthetic", "measured", "company_model", "estimated"] if "metrology" in self.body else
                               ["customer", "engineering", "approved", "supplier", "product", "measured", "mixed", "synthetic"]
                               if "transition_s" in self.body and "port" in self.body else
                               ["bench", "detailed_model", "synthetic_replay"] if self.body.get("schema") == "twb-decision-campaign/1" else
                               ["synthetic", "measured", "supplier", "estimated", "fea"] if "catalog" in path else
                               ["synthetic", "measured", "external_model", "supplier", "analysis", "estimated", "mixed"])
                elif key == "method" and "metrology" in path:
                    choices = ["direct", "calibrated_indirect"]
                elif key == "measurement_of" and "metrology" in path:
                    choices = ["winding", "junction"]
                elif key == "slew_method" or key == "method" and "bounds" in path:
                    choices = ["absolute_bound"]
                elif key == "event_channel":
                    choices = ["contact_feedback", "verified_current_interruption"]
                elif type(value) is bool or key == "reference_in_scope":
                    choices = ["true", "false"]
                else:
                    choices = []
                if choices:
                    item.setData(1, Qt.UserRole, list(dict.fromkeys(["", *choices, contents])))
            for k, v in (value.items() if isinstance(value, dict) else enumerate(value) if group else ()):
                populate(item, path + (k,), v)
            if len(path) <= 1:
                item.setExpanded(True)
        populate(self.tree.invisibleRootItem(), (), self.body)
        self.tree.setCurrentItem(self.items.get(focus, self.items[()]))
        self._filter(self.search.text())

    def _edit(self, item, column):
        if item and item.flags() & Qt.ItemIsEditable:
            self.tree.editItem(item, 1)

    def _read_fields(self):
        # Work on a copy so an invalid cell never commits only part of an edit.
        updated = copy.deepcopy(self.body)
        for path, item in self.items.items():
            old = self._at(path)
            if isinstance(old, (list, dict)) or item.text(1) == _formatted(old):
                continue
            raw = item.text(1)
            try:
                if isinstance(old, str):
                    value = raw
                elif old is None:
                    literal = raw.strip()
                    if literal and (literal[0] in '0123456789-.[{"' or literal in ("true", "false", "null", "NaN", "Infinity")):
                        value = parse_json(literal)
                    else:
                        value = literal or None
                else:
                    value = parse_json(raw) if raw.strip() else None
                    if isinstance(value, (list, dict)):
                        raise ValueError(tr("단일 값을 입력하세요.", "Enter a single value."))
                    if type(old) in (int, float) and value is not None and type(value) not in (int, float):
                        raise ValueError(tr("유한한 수치가 필요합니다.", "Enter a finite number."))
                    if type(old) is bool and type(value) is not bool:
                        raise ValueError("true / false")
            except ValueError as exc:
                self.tree.setCurrentItem(item)
                raise ValueError(f"{item.text(0)} · {exc}") from exc
            node = updated
            for step in path[:-1]:
                node = node[step]
            node[path[-1]] = value
        self.body = updated

    def _path(self):
        item = self.tree.currentItem()
        return tuple(item.data(0, Qt.UserRole) or ()) if item else ()

    def _selection(self, *_):
        path = self._path()
        list_row = bool(path and isinstance(path[-1], int))
        self.duplicate.setEnabled(list_row)
        self.remove.setEnabled(list_row)
        self.import_btn.setEnabled(isinstance(self._at(path), (list, dict)) or (path and path[-1] == "samples_csv") or False)

    def _modify(self, operation):
        try:
            self._read_fields()
            focus = operation(self._path())
            if focus is not None:
                self.error.clear()
                self._rebuild(focus)
        except (OSError, UnicodeError, ValueError) as exc:
            self.error.setText(str(exc))

    def _duplicate(self):
        def apply(path):
            values, index = self._at(path[:-1]), path[-1] + 1
            values.insert(index, copy.deepcopy(values[index - 1]))
            return (*path[:-1], index)
        self._modify(apply)

    def _remove(self):
        def apply(path):
            self._at(path[:-1]).pop(path[-1])
            return path[:-1]
        self._modify(apply)

    def _import(self):
        def apply(path):
            is_csv = bool(path and path[-1] == "samples_csv")
            filename, _ = QFileDialog.getOpenFileName(self, self.import_btn.text(), "", "CSV (*.csv)" if is_csv else "JSON (*.json)")
            if not filename:
                return None
            value = Path(filename).read_text(encoding="utf-8-sig") if is_csv else load_json_file(filename)
            if not isinstance(value, type(self._at(path))):
                raise ValueError(tr("가져올 자료 구조가 선택 항목과 다릅니다.", "The file has a different structure from this field."))
            self._set(path, value)
            return path
        self._modify(apply)

    def _filter(self, value):
        needle = value.strip().casefold()
        matched = set()
        for path, item in self.items.items():
            if not needle or needle in (item.text(0) + " " + item.text(1) + " " + item.toolTip(0)).casefold():
                matched.update(path[:depth] for depth in range(len(path) + 1))
        for path, item in self.items.items():
            item.setHidden(path not in matched)
            if needle and path in matched:
                item.setExpanded(True)

    def _accept(self):
        try:
            self._read_fields()
        except ValueError as exc:
            self.error.setText(str(exc))
            return
        self.accept()
