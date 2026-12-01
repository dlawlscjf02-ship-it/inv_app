"""Company model inventory and reviewed, project-specific fast fault screening."""
import json
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QPushButton,
                               QTableView, QTabWidget, QVBoxLayout, QWidget)

from ..files import load_json_file
from ..i18n import tr
from ..mathworks.fault_link import KEY_FIELDS, bind_fault, inspect_inventory, prepare_screen, project_basis, save_new_json
from ..mathworks.fault_trace import compare_trace
from ..studies.workbook import Study
from .widgets import KeyValueTable
from .worker import TaskRunner


def _compute(progress, study):
    progress(0, tr("Python 고장 궤적 계산", "Computing Python fault trajectory"))
    study.run("protection")
    return study


class ArchitectureRows(QAbstractTableModel):
    """Expose the original export columns, including company stereotypes, without making a widget per cell."""
    def __init__(self, parent):
        super().__init__(parent)
        self.rows, self.columns = [], []

    def replace(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.columns = list(dict.fromkeys(key for row in rows for key in row))
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def data(self, index, role=Qt.DisplayRole):
        if index.isValid() and role in (Qt.DisplayRole, Qt.ToolTipRole):
            value = self.rows[index.row()].get(self.columns[index.column()])
            return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        return None

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal and 0 <= section < len(self.columns):
            return self.columns[section]
        return super().headerData(section, orientation, role)


class CompanyFaultDialog(QDialog):
    def __init__(self, page):
        super().__init__(page)
        self.page = page
        self.project = page.win.state.project
        self.settings = page.win.settings
        self.prefix = "company-fault/" + self.project.digest() + "/"
        self.inventory_path = self.binding_path = self.result_path = None
        self.bound_source = None
        self.review, self.tables = {}, {}
        self.setWindowTitle(tr("회사 모델 고장 연결", "Company model faults"))
        self.resize(880, 440)
        lay = QVBoxLayout(self)
        self.note = QLabel(tr("MATLAB에서 내보낸 인벤토리를 열고, 검토한 고장을 현재 Python 시나리오에 연결하세요.",
                              "Open the MATLAB inventory and link a reviewed fault to the current Python scenario."))
        self.note.setWordWrap(True)
        self.note.setTextFormat(Qt.PlainText)
        lay.addWidget(self.note)
        self.table = KeyValueTable(headers=[tr("소유 모델", "Model"), tr("모델 요소", "Model element"),
                                            tr("고장", "Fault"), tr("주입 위치 유형", "Domain"),
                                            tr("트리거", "Trigger"), tr("설정 시각 [ms]", "Scheduled [ms]")])
        self.tabs = QTabWidget()
        self.tabs.addTab(self.table, tr("등록 고장", "Configured faults"))
        architecture = QWidget()
        column = QVBoxLayout(architecture)
        self.table_choice = QComboBox()
        self.structure = QTableView()
        self.rows = ArchitectureRows(self.structure)
        self.structure.setModel(self.rows)
        self.table_choice.currentIndexChanged.connect(
            lambda _: self.rows.replace(self.tables.get(self.table_choice.currentText(), [])))
        column.addWidget(self.table_choice)
        column.addWidget(self.structure)
        self.tabs.addTab(architecture, tr("아키텍처 원본 표", "Architecture tables"))
        lay.addWidget(self.tabs)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.buttons = {}
        for group in ((("inventory", tr("인벤토리 열기…", "Open inventory…"), self.choose_inventory),
                       ("bind", tr("선택 고장 연결…", "Link selected fault…"), self.create_binding),
                       ("binding", tr("기존 연결 열기…", "Open binding…"), self.choose_binding)),
                      (("run", tr("Python 선별 실행·저장", "Run Python screen and save"), self.start),
                       ("result", tr("연구 결과 열기", "Open study result"), self.open_result),
                       ("compare", tr("상세 모델 파형 대조…", "Compare detailed trace…"), self.choose_trace))):
            row = QHBoxLayout()
            for key, label, action in group:
                button = QPushButton(label)
                button.clicked.connect(lambda _=False, f=action: f())
                self.buttons[key] = button
                row.addWidget(button)
            row.addStretch()
            lay.addLayout(row)
        self.runner = TaskRunner(self)
        self.runner.task_finished.connect(lambda *_: self._buttons())
        self.finished.connect(lambda *_: self.runner.close())
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.tabs.currentChanged.connect(self._buttons)
        saved = self.settings.value(self.prefix + "inventory")
        bound = self.settings.value(self.prefix + "binding")
        if saved and self.open_inventory(saved) and bound:
            self.open_binding(bound)
        self._buttons()

    def _buttons(self, *_):
        busy = self.runner.busy()
        self.tabs.setEnabled(not busy)
        i = self.table.currentRow()
        faults = self.review.get("faults", [])
        eligible = (0 <= i < len(faults) and faults[i]["trigger"] == "Timed"
                    and faults[i]["has_behavior"] and faults[i]["start_s"] is not None)
        self.buttons["inventory"].setEnabled(not busy)
        self.buttons["binding"].setEnabled(bool(self.inventory_path) and not busy)
        self.buttons["bind"].setEnabled(eligible and self.tabs.currentIndex() == 0 and not busy)
        self.buttons["run"].setEnabled(bool(self.binding_path) and not busy)
        self.buttons["result"].setEnabled(bool(self.result_path) and not busy)
        self.buttons["compare"].setEnabled(bool(self.binding_path) and not busy)

    def _selection_changed(self):
        i = self.table.currentRow()
        if self.bound_source and (i < 0 or any(self.review["faults"][i][k] != v for k, v in self.bound_source.items())):
            self.binding_path = self.bound_source = self.result_path = None
            self.settings.remove(self.prefix + "binding")
            self.status.setText(tr("선택한 고장에 맞는 연결을 여세요.", "Open a binding for the selected fault."))
        self._buttons()

    def choose_inventory(self):
        path, _ = QFileDialog.getOpenFileName(self, tr("회사 모델 인벤토리", "Company inventory"), "", "JSON (*.json)")
        if path:
            self.open_inventory(path)

    def open_inventory(self, path):
        self.inventory_path = self.binding_path = self.result_path = self.bound_source = None
        self.review = {}
        self.tables = {}
        self.table_choice.clear()
        self.table.set_rows([])
        self.settings.remove(self.prefix + "binding")
        self.settings.remove(self.prefix + "inventory")
        try:
            doc = load_json_file(path)
            review = inspect_inventory(doc)
        except (OSError, ValueError) as exc:
            self.note.setText(tr("인벤토리를 다시 선택하세요.", "Select an inventory."))
            self.status.setText(str(exc))
            self._buttons()
            return False
        self.inventory_path, self.review = str(Path(path).resolve()), review
        self.tables = doc["tables"]
        self.table_choice.addItems(list(self.tables))
        self.settings.setValue(self.prefix + "inventory", self.inventory_path)
        counts = review["table_counts"]
        self.note.setText(tr("{} · 개정 {} · 모델 {}개 · 구성요소 {}개 · 포트 {}개 · 연결 {}개 · 등록 고장 {}개",
                             "{} · revision {} · {} models · {} components · {} ports · {} connections · {} faults")
                          .format(review["architecture_model"], review["revision"], len(review["models"]),
                                  counts.get("components", "—"), counts.get("ports", "—"),
                                  counts.get("connections", "—"), len(review["faults"])) + " · " + review["origin"]
                          + "\n" + tr("계산에 쓸 Python 설계 · ", "Python design for screening · ") + project_basis(self.project))
        self.table.set_rows([(r["model"], r["element"], r["name"], r["domain"], r["trigger"],
                              "—" if r["start_s"] is None else format(r["start_s"] * 1000, ".9g"))
                             for r in review["faults"]])
        self.status.setText("\n".join(review["issues"]) or tr(
            "선택한 모델 목록을 읽었습니다. 동작이 정의된 Timed 고장 한 개를 연결할 수 있습니다.",
            "Inspected the listed models. A single Timed fault with assigned behavior can be linked."))
        self._buttons()
        return True

    def create_binding(self):
        selected = self.review["faults"][self.table.currentRow()]
        why, ok = QInputDialog.getText(self, tr("연결 근거", "Mapping basis"), tr(
            "회사 고장과 현재 Python 시나리오에서 같은 물리 효과·운전점·시간 원점을 쓰는 근거",
            "Basis for the same physical effect, operating point and time origin in both models"))
        if not ok:
            return
        path, _ = QFileDialog.getSaveFileName(self, tr("새 연결 파일", "New binding"), "fault.binding.json", "JSON (*.json)")
        if not path:
            return
        try:
            doc = load_json_file(self.inventory_path)
            if inspect_inventory(doc)["inventory_sha256"] != self.review["inventory_sha256"]:
                raise ValueError(tr("인벤토리가 변경되었습니다. 다시 열어 확인하세요.", "Inventory changed. Reopen it."))
            binding = bind_fault(doc, self.project, {k: selected[k] for k in KEY_FIELDS}, self.page.scenario(), why)
            save_new_json(binding, path)
        except (OSError, ValueError) as exc:
            self.status.setText(str(exc))
            return
        self.open_binding(path)

    def choose_binding(self):
        path, _ = QFileDialog.getOpenFileName(self, tr("검토한 연결", "Reviewed binding"), "", "JSON (*.json)")
        if path:
            self.open_binding(path)

    def _prepare(self, path):
        binding = load_json_file(path)
        if not isinstance(binding, dict) or binding.get("inventory_sha256") != self.review["inventory_sha256"]:
            raise ValueError(tr("인벤토리가 변경되었습니다. 다시 열어 확인하세요.", "Inventory changed. Reopen it."))
        return prepare_screen(load_json_file(self.inventory_path), binding, self.page.win.state.project), binding

    def open_binding(self, path):
        self.binding_path = self.result_path = self.bound_source = None
        self.settings.remove(self.prefix + "binding")
        try:
            _, binding = self._prepare(path)
        except (OSError, ValueError) as exc:
            self.status.setText(str(exc))
            self._buttons()
            return False
        self.binding_path = str(Path(path).resolve())
        self.bound_source = binding["source"]
        row = next(i for i, f in enumerate(self.review["faults"]) if all(f[k] == v for k, v in self.bound_source.items()))
        self.table.selectRow(row)
        self.settings.setValue(self.prefix + "binding", self.binding_path)
        self.status.setText(tr("연결 파일의 시나리오로 계산해 같은 폴더에 새 연구를 저장합니다. ",
                               "Runs the bound scenario and saves a new study next to the binding. ") + self.binding_path)
        self._buttons()
        return True

    def start(self):
        try:
            study, _ = self._prepare(self.binding_path)
        except (OSError, ValueError) as exc:
            self.status.setText(str(exc))
            self.binding_path = self.result_path = None
            self._buttons()
            return
        self.result_path = None
        self.status.setText(tr("Python 선별 계산 중…", "Running Python screen…"))
        self.runner.run("screen", "Python", _compute, self._finished, study,
                        on_error=lambda msg, tb: self.status.setText(msg))
        self._buttons()

    def _finished(self, study):
        path = Path(self.binding_path)
        out = path.with_name(path.stem + "-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".twb-study.json")
        try:
            current, _ = self._prepare(path)
            if current.tasks != study.tasks:
                raise ValueError(tr("계산 중 연결이 변경되었습니다. 다시 실행하세요.", "Binding changed. Run again."))
            study.save(out, create=True)
        except (OSError, ValueError) as exc:
            self.status.setText(str(exc))
            return
        self.result_path = str(out)
        self.status.setText(tr("Python 선별 결과 저장 · Simulink 상세 실행 전 · ", "Python screen saved · Simulink not run · ")
                            + out.name)

    def choose_trace(self):
        study_path = self.result_path
        if not study_path:
            study_path, _ = QFileDialog.getOpenFileName(self, tr("대조할 선별 연구", "Linked screening study"),
                                                        str(Path(self.binding_path).parent), "Study (*.twb-study.json)")
        if not study_path:
            return
        path, _ = QFileDialog.getOpenFileName(self, tr("상세 모델 파형", "Detailed model trace"),
                                              str(Path(study_path).parent), "JSON (*.json)")
        if not path:
            return
        out, _ = QFileDialog.getSaveFileName(self, tr("새 파형 비교 결과", "New waveform comparison"),
                                             str(Path(path).with_suffix(".comparison.json")), "JSON (*.json)")
        if not out:
            return
        inventory_path, binding_path = self.inventory_path, self.binding_path
        project = self.page.win.state.project

        def compute(progress):
            progress(0, tr("같은 운전 조건의 파형 대조", "Comparing sampled signals"))
            inventory = load_json_file(inventory_path)
            binding = load_json_file(binding_path)
            prepare_screen(inventory, binding, project)
            return compare_trace(inventory, binding, Study.load(study_path), load_json_file(path))

        def show(comparison):
            try:
                _, current = self._prepare(self.binding_path)
                if current["binding_sha256"] != comparison["binding_sha256"]:
                    raise ValueError(tr("대조 중 연결이 변경되었습니다.", "Binding changed during comparison."))
                save_new_json(comparison, out)
            except (OSError, ValueError) as exc:
                self.status.setText(str(exc))
                return
            if comparison["issues"]:
                self.status.setText(" · ".join(comparison["issues"]))
            else:
                delta = comparison["target_minus_python"]["maximum"]
                self.status.setText(tr("관측 최댓값 차이 (상세−Python)", "Sampled peak delta (target−Python)")
                                    + f" {delta:+.5g} {comparison['unit']} · {out}")
        self.runner.run("compare", tr("상세 파형 대조", "Trace comparison"), compute, show,
                        on_error=lambda msg, tb: self.status.setText(msg))
        self._buttons()

    def open_result(self):
        win = self.page.win
        self.accept()
        win.show_page("study")
        win.pages["study"].request_open(self.result_path)
