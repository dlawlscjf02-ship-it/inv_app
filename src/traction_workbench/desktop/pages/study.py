"""Project-centred decision studies. Numerical work and durable records are shared with the CLI."""

from __future__ import annotations

import json
from html import escape
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ...errors import InputValidationError
from ...i18n import language, tr
from ...io import write_file
from ...studies.system_terms import check_title
from ...studies.system_design import add_untested_regen_points, fault_cases, untested_regen_lines
from ...studies.review import (
    ACTIONS,
    LABELS,
    STATUS,
    at_path,
    choices_for,
    csv_report,
    display,
    evidence_text,
    html_report,
    view,
)
from ...studies.workbook import (
    QUESTIONS,
    SUFFIX,
    Study,
    apply_correlated_source,
    example_input,
    execute,
    experiment_from_requirement,
    sections_for,
    system_from_offer,
)
from ...studies.pe_review import KINDS as DECISION_KINDS
from ..widgets import PlotPanel, combo, confirm, primary_button
from . import study_open
from . import study_conditions as editors
from . import decision_actions
from . import duty_actions
from .duty_view import DutyView

ENGLISH = {
    "requirement": "Requirement fit",
    "experiment": "Design comparison",
    "protection": "Fault response",
    "correlation": "Measurement correlation",
    "offer": "Component RFQ response",
    "system": "System design selection",
    "inverse_design": "PE parts from customer RFQ",
    "bus_energy": "Common DC link energy paths",
    "peak_evidence": "Voltage margin and bench evidence",
    "decision_campaign": "Design selection trials",
    "duty_envelope": "Product duty envelope",
}
PROJECT_ORIGIN = {
    "synthetic": "합성 예제",
    "mixed": "혼합 자료",
    "measured": "측정 자료",
    "supplier": "공급사 자료",
    "estimated": "추정 자료",
}


def _action_label(key):
    english = {"adopt": "Adopt", "reject": "Reject", "defer": "Defer", "withdraw": "Withdraw previous choice"}
    return tr(ACTIONS[key], english[key])


def _default_question(kind):
    if kind == "system":
        return tr(QUESTIONS[kind], "Which designs meet the customer's operating points and fault requirements?")
    return QUESTIONS[kind]


def _button(layout, title, callback):
    btn = QPushButton(title)
    btn.clicked.connect(lambda _checked=False: callback())
    layout.addWidget(btn)
    return btn


def _plain(text=""):
    label = QLabel(text)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return label


def _table(headers):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.verticalHeader().hide()
    t.setAlternatingRowColors(True)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    return t


def _rows(table, rows, *, lang="ko"):
    table.setRowCount(len(rows))
    for i, values in enumerate(rows):
        for j, value in enumerate(values):
            line = display(value, lang)
            item = QTableWidgetItem(line if len(line) <= 140 else line[:137] + "…")
            item.setToolTip(line)
            table.setItem(i, j, item)


def _work(progress, kind, task, project, previous=None):
    progress(0.01, tr(LABELS[kind], ENGLISH[kind]) if kind == "system" else LABELS[kind], until=0.98)
    receipt = {}
    run = execute(kind, task, project, previous, execution=receipt)
    progress(1, tr("계산 완료", "Computed") if kind == "system" else "계산 완료")
    return run, receipt


class StudyPage(QWidget):
    workspace_data = ("study_workspace",)

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.study = Study(win.state.project)
        self.kind = "offer"
        self.file_path = None
        self._shown = None
        self._evidence_rows = []
        self._system_evidence = {}
        self._restoring = False
        self._generation = 0
        self.chart = None
        self._unsaved_notes = {}
        self._derived_duty = None
        self._stale_duty_sources = []
        self._duty_disposition_for = None
        self._campaign_disposition_for = None
        if win.state.project.origin == "synthetic":
            self.study.set_task(self.kind, example_input(self.kind), basis="합성 예제 조건")
            self.study.set_task("requirement", example_input("requirement"), basis="합성 예제 조건")
        self._saved_study = self._document_signature()
        main = QVBoxLayout(self)
        header = QHBoxLayout()
        self.context = _plain()
        header.addWidget(self.context, 1)
        _button(header, tr("연구 열기", "Open study"), self.open_study)
        _button(header, tr("연구 저장", "Save study"), self.save_study)
        _button(header, tr("내부 검토 자료 저장", "Export internal review"), self.export_report)
        main.addLayout(header)
        split = QSplitter()
        main.addWidget(split, 1)
        left = QWidget()
        form = QVBoxLayout(left)
        self.kind_box = combo([(tr(v, ENGLISH[k]), k) for k, v in LABELS.items()], self.kind)
        form.addWidget(self.kind_box)
        self.question = QPlainTextEdit()
        self.question.setFixedHeight(58)
        self.question.setTabChangesFocus(True)
        form.addWidget(_plain(tr("결정할 질문", "Engineering question")))
        form.addWidget(self.question)
        self.conditions = _plain()
        self.conditions.setAlignment(Qt.AlignTop)
        self.conditions.setMinimumHeight(84)
        form.addWidget(self.conditions)
        self.quick = _button(form, "", self.quick_edit)
        self.refine_design = _button(form, tr("다음 경계 후보 추가", "Add next boundary case"), self._add_boundary)
        self.cover_regen = _button(form, tr("미시험 회생점 추가", "Add untested regen points"), self._cover_regen)
        self.secondary = _button(form, "", self.secondary_action)
        self.candidate_response_button = _button(form, tr("선택 후보 고객 회신 저장", "Export selected candidate response"),
                                                 lambda: self._perform(self.export_selected_customer))
        self.transfer = _button(form, "", self._related_action)
        self.duty_measurements = QPushButton(tr("시험 기록 인계·가져오기", "Transfer test evidence"))
        form.addWidget(self.duty_measurements)
        self.duty_menu = QMenu(self.duty_measurements)
        for ko, en, action in (
            ("선택한 조건의 시험 CSV 가져오기", "Import a test CSV for this point", duty_actions.import_csv),
            ("선택한 시험의 계측 양식 저장", "Export a metadata template for this test", duty_actions.export_request),
            ("다른 연구의 시험 기록 가져오기", "Import evidence from another study", duty_actions.import_bundle),
            ("시험 기록을 다음 연구에 인계", "Export evidence for another study", duty_actions.export_bundle),
        ):
            self.duty_menu.addAction(tr(ko, en)).triggered.connect(
                lambda checked=False, func=action: self._perform(lambda: func(self)))
        self.duty_measurements.setMenu(self.duty_menu)
        self.harness = _button(form, tr("연결된 MATLAB 하니스 실행", "Run local MATLAB harness"),
                               lambda: self._perform(lambda: decision_actions.run_harness(self)))
        self.related_menu = QMenu(self.transfer)
        for title, en, fn in (
            ("출력축 토크 인수시험", "Delivery torque test", lambda: decision_actions.service(self, from_system=True)),
            ("선택 피크를 실물 근거와 비교", "Assess peak against bench evidence", lambda: decision_actions.link_peak(self)),
            ("두 후보를 구분할 시험 선택", "Plan discriminating trials", lambda: decision_actions.link_campaign(self)),
        ):
            self.related_menu.addAction(tr(title, en)).triggered.connect(lambda checked=False, action=fn: self._perform(action))
        self.pulse_btn = _button(form, tr("선택 후보 전압 센서 펄스 시험", "Test voltage sensor pulse"), self._voltage_pulse)
        self.edit_points = _button(
            form,
            tr("고정 운전점과 목적", "Fixed points and objectives"),
            lambda: editors.edit_experiment(self),
        )
        more = QHBoxLayout()
        self.example_btn = _button(more, tr("예제 조건", "Example"), self.load_example)
        self.charge_example = _button(more, tr("정차 충전 예제", "Charging example"),
                                      lambda: self.load_example('repair' if self.kind == 'duty_envelope' else 'parked_charging'))
        _button(more, tr("입력 전체", "Edit inputs"), lambda: editors.edit_json(self))
        form.addLayout(more)
        self.run_btn = primary_button(tr("현재 조건으로 계산", "Evaluate conditions"))
        self.run_btn.clicked.connect(self.start)
        form.addWidget(self.run_btn)
        self.fresh_faults = QCheckBox(tr("모든 고장 운전점 새로 계산", "Recompute all fault cases"))
        form.addWidget(self.fresh_faults)
        self.execution_note = _plain()
        form.addWidget(self.execution_note)
        self.compare_req = _button(
            form,
            tr("같은 요구로 대안 비교", "Compare designs for this requirement"),
            lambda: self._perform(self._compare_from_current),
        )
        self.to_tool = _button(form, tr("전문 분석 화면 열기", "Open specialist tool"), self.specialist)
        form.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(left)
        scroll.setMinimumWidth(270)
        split.addWidget(scroll)
        right = QWidget()
        rv = QVBoxLayout(right)
        self.headline = _plain()
        font = QFont(self.headline.font())
        font.setPointSizeF(15)
        font.setBold(True)
        self.headline.setFont(font)
        rv.addWidget(self.headline)
        self.key_observation = _plain()
        self.key_observation.setStyleSheet("font-weight:600; padding: 3px 0")
        rv.addWidget(self.key_observation)
        self.next_action = _plain()
        rv.addWidget(self.next_action)
        self.tabs = QTabWidget()
        self.tabs.setUsesScrollButtons(False)
        self.tabs.tabBar().setExpanding(False)
        rv.addWidget(self.tabs, 1)
        facts = QWidget()
        fl = QVBoxLayout(facts)
        self.system_table = _table([tr("설계", "Design"), tr("고객 요구", "RFQ"), tr("고장 시 전압", "Fault voltage"),
                                    tr("피크 (V)", "Peak (V)"), tr("전압 여유 (V)", "Margin (V)"), tr("검토 범위 종합", "Combined")])
        self.system_table.setMaximumHeight(190)
        self.system_table.currentCellChanged.connect(lambda row, *_: self._select_system_row(row))
        fl.addWidget(self.system_table)
        self.decision_table = _table([])
        self.decision_table.setMinimumHeight(100)
        self.decision_table.setMaximumHeight(200)
        self.decision_table.currentCellChanged.connect(self._select_decision_row)
        fl.addWidget(self.decision_table)
        self.duty_view = DutyView()
        self.duty_view.selected.connect(self._duty_point_changed)
        self.duty_view.action_requested.connect(lambda action: self._perform(lambda: duty_actions.selected_action(self,action)))
        self.duty_view.plot_requested.connect(lambda: self.tabs.setCurrentWidget(self.graph_page))
        fl.addWidget(self.duty_view, 1)
        self.fault_point = QComboBox()
        self.fault_point.setAccessibleName(tr("근거와 저장할 파형의 고장 운전점", "Fault point for evidence and waveform export"))
        self.fault_point.currentIndexChanged.connect(self._show_fault_point)
        fl.addWidget(self.fault_point)
        self.evidence = _table([tr("근거", "Evidence"), tr("관측값", "Observed value")])
        fl.addWidget(self.evidence, 3)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        fl.addWidget(self.details, 2)
        qa = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText(
            tr(
                "판정 근거, 설계 대안, 다음 시험 또는 실측 근거",
                "Rationale, alternatives, next test or measured evidence",
            )
        )
        qa.addWidget(self.query, 1)
        self.answer_btn = _button(qa, tr("근거 조회", "Ask"), self.ask)
        self.query.returnPressed.connect(self.ask)
        fl.addLayout(qa)
        self.tabs.addTab(facts, tr("판단 근거", "Evidence"))
        self.graph_page = QWidget()
        self.graph_layout = QVBoxLayout(self.graph_page)
        self.graph_metric = QComboBox()
        self.graph_layout.addWidget(self.graph_metric)
        self.graph_note = _plain()
        self.graph_layout.addWidget(self.graph_note)
        self.tabs.addTab(self.graph_page, tr("운전점·파형", "Points & signals"))
        hist = QWidget()
        hl = QVBoxLayout(hist)
        self.change_filter = QComboBox()
        hl.addWidget(self.change_filter)
        self.change_filter.currentIndexChanged.connect(self._show_filtered_history)
        self.history = _table(
            [
                tr("분석", "Study"),
                tr("판정", "Verdict"),
                tr("현재 입력 대비", "Currency"),
            ]
        )
        self.history.setMaximumHeight(180)
        hl.addWidget(self.history)
        self.impact_text = QTextBrowser()
        hl.addWidget(self.impact_text)
        self.restore_btn = _button(
            hl,
            tr(
                "선택한 기록의 조건을 현재 제품에 복원",
                "Restore selected inputs on current product",
            ),
            self.restore_selected,
        )
        self.tabs.addTab(hist, tr("이력·변경 영향", "History & impact"))
        choice = QFrame()
        cl = QHBoxLayout(choice)
        cl.setContentsMargins(0, 2, 0, 2)
        self.target = QComboBox()
        self.target.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.target.setMinimumContentsLength(10)
        cl.addWidget(self.target)
        self.disposition = combo([(_action_label(k), k) for k in ACTIONS])
        cl.addWidget(self.disposition)
        self.reason = QLineEdit()
        self.reason.setPlaceholderText(tr("선택한 이유 또는 추가로 필요한 시험", "Reason or required test"))
        cl.addWidget(self.reason, 1)
        self.record_btn = _button(cl, tr("선택 기록", "Record"), self.record_choice)
        rv.addWidget(choice)
        self.continue_btn = _button(
            rv,
            tr(
                "채택한 후보를 다음 실험의 기준으로",
                "Use adopted candidate as next reference",
            ),
            self.continue_selected,
        )
        split.addWidget(right)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([315, 780])
        self.kind_box.currentIndexChanged.connect(self._kind_changed)
        self.question.textChanged.connect(lambda: self._edit_question(self.question.toPlainText()))
        self.reason.textChanged.connect(self._note_changed)
        self.target.currentIndexChanged.connect(self._enable_continue)
        self.target.currentIndexChanged.connect(self._show_system_candidate)
        self.target.currentIndexChanged.connect(self._decision_evidence)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.graph_metric.currentIndexChanged.connect(self._plot)
        self.history.cellClicked.connect(self._inspect_history)
        self.evidence.currentCellChanged.connect(self._inspect_evidence)
        win.track_inputs("study", self.question)
        win.state.project_changed.connect(self._project_changed)
        win.runner.task_finished.connect(self._finished)
        self.refresh()

    def select_kind(self, kind):
        i = self.kind_box.findData(kind)
        if i < 0:
            raise InputValidationError("지원하지 않는 분석 종류입니다.")
        self.kind_box.setCurrentIndex(i)

    def ask(self):
        from ...studies.requirement_study import answer_requirement

        run = self._shown
        if run and self.study.impact(run):
            self.details.setPlainText(tr("현재 입력으로 재계산하세요.", "Re-evaluate the current inputs."))
            return
        answer = self._perform(lambda: answer_requirement(run["result"] if run else None, self.query.text()))
        if answer:
            self.details.setPlainText(
                answer["text"]
                + "\n"
                + " · ".join(answer["citations"])
                + ("\n" + answer["record_id"] if "record_id" in answer else "")
            )

    def _kind_changed(self):
        self.kind = self.kind_box.currentData()
        self.refresh()
        self._dirty()

    def _dirty(self):
        if not self._restoring:
            self.win.study_edited()

    def _note_changed(self, text):
        if not self._restoring:
            self._unsaved_notes[self.kind] = text
            self._dirty()

    def _edit_question(self, text):
        t = self.study.tasks.get(self.kind)
        if t is None:
            self.study.set_task(self.kind, {}, text)
        else:
            t["question"] = text
        self.input_changed()

    def _project_changed(self):
        self.study.project = self.win.state.project
        self.input_changed()

    def input_changed(self):
        self._generation += 1
        self.win.runner.cancel("study")
        self.refresh()
        self._dirty()

    def set_input(self, kind, body, question=None, sources=None, basis=None):
        title = question or self.study.tasks.get(kind, {}).get("question") or _default_question(kind)
        self.study.set_task(kind, body, title, sources, basis)
        self.select_kind(kind)
        self.input_changed()

    def load_example(self, energy_mode=None):
        if self.kind in self.study.tasks and not confirm(
            self,
            tr("조건 교체", "Replace inputs"),
            tr(
                "현재 분석의 입력을 합성 예제 조건으로 교체할까요?",
                "Replace these inputs with synthetic conditions?",
            ),
        ):
            return
        if self.kind == "bus_energy" and energy_mode:
            from ...studies.bus_energy import example
            body = example(energy_mode)
        elif self.kind == 'duty_envelope' and energy_mode == 'repair':
            from ...studies.duty_repair import example
            body = example()
        else:
            body = example_input(self.kind)
        self.set_input(
            self.kind,
            body,
            QUESTIONS[self.kind],
            basis="합성 예제 조건",
        )

    def _perform(self, fn):
        try:
            return fn()
        except (ValueError, TypeError, KeyError, OSError) as exc:
            self.show_error(str(exc))
            return None

    def show_error(self, message):
        self.headline.setText(tr("입력 또는 실행을 확인하세요", "Check the input or execution"))
        self.next_action.setText(message)
        self.record_btn.setEnabled(False)

    def quick_edit(self):
        if self.kind == "duty_envelope":
            return self._perform(lambda: duty_actions.edit(self))
        if self.kind in DECISION_KINDS:
            return self._perform(lambda: decision_actions.edit(self))
        self._perform(
            {
                "requirement": lambda: editors.edit_requirement(self),
                "experiment": lambda: editors.clone_candidate(self),
                "protection": self._from_fault_page,
                "correlation": self._import_observations,
                "offer": self._edit_offer,
                "system": self._edit_system,
            }[self.kind]
        )

    def secondary_action(self):
        def action():
            if self.kind == "requirement":
                editors.draft_from_words(self)
            elif self.kind == "experiment":
                self._confirm_transfer(experiment_from_requirement)
            elif self.kind == "protection":
                editors.choose_fault(self)
            elif self.kind == "offer":
                self.export_customer()
            elif self.kind == "system":
                self.export_trajectory()
            elif self.kind == "duty_envelope":
                duty_actions.query(self)
            elif self.kind in DECISION_KINDS:
                fn = {"inverse_design": decision_actions.fork_candidate, "bus_energy": decision_actions.link_campaign,
                      "peak_evidence": decision_actions.add_capture, "decision_campaign": decision_actions.export_plan}[self.kind]
                fn(self)
            else:
                self._confirm_transfer(apply_correlated_source)

        self._perform(action)

    def _related_action(self):
        if self.kind == 'duty_envelope' and self._derived_duty and self._derived_duty[:2] == (self.study,self._generation):
            return self.request_open(self._derived_duty[2])
        action = {"offer": decision_actions.start_inverse, "protection": decision_actions.service,
                  "inverse_design": duty_actions.from_inverse,
                  "decision_campaign": decision_actions.import_observations}.get(self.kind)
        if action:
            self._perform(lambda: action(self))

    def _add_boundary(self):
        from PySide6.QtWidgets import QInputDialog
        from ...studies.system_design import add_next_test
        run = self.study.latest("system")
        if not run:
            return
        tests = run["result"]["next_tests"]
        options = [f"{i+1}. {t['field']} = {t['test_value']:.6g} · {t['low'][2]} / {t['high'][2]}" for i,t in enumerate(tests)]
        if options:
            label, ok = QInputDialog.getItem(self, tr("다음 경계 시험", "Next boundary test"),
                                             tr("다른 설계값을 고정한 후보", "Candidate with other inputs held fixed"), options, 0, False)
            if ok and self._perform(lambda: add_next_test(self.study, options.index(label))):
                self.input_changed()

    def _compare_from_current(self):
        if self.kind == "offer":
            system_from_offer(self.study, default_question=_default_question("system"))
            self.select_kind("system")
            self.input_changed()
        else:
            self._confirm_transfer(experiment_from_requirement)

    def _edit_system(self):
        from .system_editor import SystemEditor
        task = self.study.tasks.get("system", {})
        body = task.get("input", {})
        if not body.get("offer"):
            system_from_offer(self.study, default_question=_default_question("system"))
            task = self.study.tasks["system"]
            body = task["input"]
        dlg = SystemEditor(self, body)
        if dlg.exec():
            self.set_input("system", dlg.body, task.get("question"), task.get("sources"), task.get("basis"))

    def _cover_regen(self):
        def extend():
            added = add_untested_regen_points(self.study)
            self.input_changed()
            self.next_action.setText(tr("추가한 고장 운전점", "Added fault points") + " · " + ", ".join(added) +
                                     tr(" · 현재 조건으로 계산하세요.", " · Evaluate the updated comparison."))
        self._perform(extend)

    def _voltage_pulse(self):
        def run():
            pulse = editors.sensor_pulse_input(self)
            if pulse is not None:
                self.export_trajectory(sensor_pulse=pulse)
        self._perform(run)

    def export_trajectory(self, path=None, *, sensor_pulse=None, output_service=None):
        from ...studies.system_design import candidate_trajectory
        parent = self.study
        source = parent.latest("system")
        candidate, point = self.target.currentData(), self.fault_point.currentData()
        child = candidate_trajectory(parent, candidate, point, sensor_pulse=sensor_pulse)
        if output_service is not None:
            from ...studies.decision_flows import apply_service
            apply_service(child, output_service)
        if path is None:
            path, _ = QFileDialog.getSaveFileName(self, tr("후보의 고장 파형 연구 저장", "Save candidate fault trajectory"),
                                                  ("sensor-pulse" if sensor_pulse is not None else "candidate") + SUFFIX, "Engineering study (*.twb-study.json)")
        if not path:
            return
        def compute(progress):
            progress(0, tr("선택한 설계와 초기조건으로 재계산", "Replaying candidate and its initial condition"))
            run = child.run("protection")
            child.save(path, create=True)
            return str(path), (view(run)["summary"] if sensor_pulse is not None or output_service is not None else "")
        def show_saved(saved):
            if (self.study is parent and self.kind == "system" and parent.latest("system") is source and
                    self.target.currentData() == candidate and self.fault_point.currentData() == point and not parent.impact(source)):
                self.next_action.setText(tr("파형 연구 저장 · ", "Trajectory saved · ") + " · ".join(filter(None, saved)))
        self.win.runner.run("system_trajectory", tr("후보 고장 파형", "Candidate trajectory"), compute,
                            show_saved, on_error=lambda msg, tb: self.show_error(msg))

    def _edit_offer(self):
        from .offer_editor import edit_offer
        task = self.study.tasks.get("offer", {})
        body = edit_offer(self, task.get("input", {}))
        if body is not None:
            self.set_input("offer", body, task.get("question"), basis=task.get("basis"))

    def _customer_destination(self, path, lang, candidate=False):
        lang = lang or language()
        if path is None:
            filters = {"en": "English (*.html)", "ko": "한국어 (*.html)"}
            caption = (tr("선택 후보 고객 회신 저장", "Export selected candidate response") if candidate
                       else tr("고객용 RFQ 기술 회신 저장", "Save customer RFQ response"))
            path, choice = QFileDialog.getSaveFileName(self, caption,
                    "candidate-rfq-response.html" if candidate else "rfq-response.html", ";;".join(filters.values()), filters[lang])
            lang = next((code for code, title in filters.items() if title == choice), lang)
        return (path if path and self._export_path(path, {".html"}) else None), lang

    def export_customer(self, path=None, lang=None):
        from ...studies.offer_review import standalone_customer_html
        run = self.study.latest("offer")
        if run is None or self.study.impact(run):
            self.show_error(tr("현재 조건의 RFQ를 먼저 평가하세요.", "Evaluate the current RFQ first."))
            return False
        path, lang = self._customer_destination(path, lang)
        if path:
            return self._perform(lambda: write_file(path, standalone_customer_html(self.study, run, lang)))
        return False

    def export_selected_customer(self, path=None, lang=None):
        from ...studies.customer_response import prepare_candidate_response, replay_customer_response
        study, run, name = self.study, self._shown, self.target.currentData()
        prepared = prepare_candidate_response(study, run, name)
        path, lang = self._customer_destination(path, lang, candidate=True)
        if not path:
            return False

        def compute(progress):
            progress(0, tr("선택한 제품과 고객 조건으로 재계산", "Re-evaluating the selected product and customer conditions"))
            return replay_customer_response(prepared, lang)

        def publish(report):
            if (self.study is not study or self.kind != "system" or self._shown is not run or
                    self.target.currentData() != name):
                self.show_error(tr("선택한 후보가 변경되었습니다. 현재 후보에서 다시 내보내세요.",
                                   "Selection changed. Export the current candidate again."))
                return
            def save():
                prepare_candidate_response(study, run, name)
                write_file(path, report)
                self.next_action.setText(tr("고객 회신 저장", "Customer response saved") + f" · {name} · {path}")
            self._perform(save)

        self.win.runner.run("system_customer_response", tr("선택 후보 고객 회신", "Selected candidate response"),
                            compute, publish, on_error=lambda msg, tb: self.show_error(msg))
        return True

    def _export_path(self, path, suffixes):
        dest = Path(path).resolve()
        if (self.file_path and dest == Path(self.file_path).resolve()) or dest.suffix.lower() not in suffixes:
            self.show_error(tr("연구 원본과 다른 보고서 파일을 선택하세요.", "Choose a separate report file.")
                            + " (" + ", ".join(sorted(suffixes)) + ")")
            return False
        return True

    def _confirm_transfer(self, fn):
        if "experiment" in self.study.tasks and not confirm(
            self,
            tr("설계 실험 갱신", "Update experiment"),
            tr(
                "설계 실험의 비교 조건을 선택한 근거에 연결할까요?",
                "Connect the experiment to this evidence?",
            ),
        ):
            return
        fn(self.study)
        self.select_kind("experiment")
        self.input_changed()

    def _from_fault_page(self):
        missing = self.win.page_unavailable("fault_sim")
        if missing:
            self.show_error(missing)
            return
        pg = self.win.pages["fault_sim"]
        self.set_input("protection", {"scenario": pg.scenario(), "candidates": pg.candidates()})

    def _import_observations(self):
        filename, _ = QFileDialog.getOpenFileName(
            self, tr("관측 CSV 가져오기", "Import observations"), "", "CSV (*.csv)"
        )
        if not filename:
            return
        self.import_csv(filename)

    def import_csv(self, filename, origin=None, source=None):
        editors.import_csv(self, filename, origin, source)

    def specialist(self):
        key = {
            "requirement": "decision",
            "experiment": "design",
            "protection": "fault_sim",
            "correlation": "project",
            "offer": "project",
            "system": "project",
        }.get(self.kind, "project")
        if self.kind == "protection" and self.kind in self.study.tasks and not self.win.page_unavailable(key):
            sc = self.study.tasks[self.kind]["input"].get("scenario")
            if sc:
                self.win.pages[key].set_scenario(sc, ask=True)
        self.win.show_page(key)

    def start(self):
        if self.kind == 'duty_envelope' and self._stale_duty_sources:
            return self._perform(lambda: duty_actions.derive_copy(self))
        try:
            kind, task, project = self.study.arguments(self.kind)
            if not task["question"].strip():
                raise InputValidationError("결정할 질문을 입력하세요.")
        except ValueError as exc:
            self.show_error(str(exc))
            return
        doc, generation = self.study, self._generation
        self.run_btn.setEnabled(False)
        self.record_btn.setEnabled(False)
        self.headline.setText(tr("계산 중", "Computing"))
        self.next_action.setText(
            tr(
                "다른 분석 화면으로 이동할 수 있습니다. Esc로 중지합니다.",
                "Other tools remain available. Press Esc to cancel.",
            )
        )

        def accept(output):
            if self.study is doc and generation == self._generation:
                run, receipt = output
                self.study.add_run(run, project, receipt)
                self.refresh()
                self._dirty()

        self.win.runner.run(
            "study",
            tr(LABELS[kind], ENGLISH[kind]),
            _work,
            accept,
            kind,
            task,
            project,
            doc.latest("system") if kind == "system" and not self.fresh_faults.isChecked() else None,
            on_error=lambda msg, tb: self.show_error(msg),
        )

    def _finished(self, key, outcome):
        if key == "study":
            self.run_btn.setEnabled(True)
            if outcome == "ok" and self._shown is not None:
                self.record_btn.setEnabled(not self.study.impact(self._shown))
            if outcome == "cancelled":
                self.refresh()
                self.next_action.setText(
                    tr(
                        "실행을 취소했습니다. 입력을 확인하고 다시 실행할 수 있습니다.",
                        "Run cancelled. Review inputs and run again.",
                    )
                )

    def refresh(self):
        self._changes = self.study.impacts_by_run()
        self._restoring = True
        task = self.study.tasks.get(self.kind, {})
        title = task.get("question", _default_question(self.kind))
        if self.question.toPlainText() != title:
            with QSignalBlocker(self.question):
                self.question.setPlainText(title)
        self.reason.setText(self._unsaved_notes.get(self.kind, ""))
        self._restoring = False
        body = task.get("input", {})
        p = self.study.project
        needed = set(sections_for(self.kind, body))
        if self.kind == "protection":
            needed.discard("driveline")
        missing = sorted(n for n in needed if not p.has(n))
        if "drive" in needed and p.drive_reference_error:
            missing.append(tr("저장한 드라이브의 원본 참조 파일", "archived drive reference files"))
        origin_en = {"synthetic": "Synthetic example", "mixed": "Mixed data", "measured": "Measured data",
                     "supplier": "Supplier data", "estimated": "Estimated data"}
        origin = PROJECT_ORIGIN.get(p.origin, p.origin)
        if self.kind == "system":
            origin = tr(origin, origin_en.get(p.origin, p.origin))
        context = f"{origin}  ·  {p.label}"
        if task.get("basis"):
            basis = task["basis"]
            if self.kind == "system" and basis == "합성 예제 조건" and "sources" not in task:
                basis = tr(basis, "Synthetic example conditions")
            context += "   |   " + basis
        if missing:
            context += tr("   |   필요 자료 ", "   |   Required data ") + ", ".join(missing)
        if self.study.runs:
            context += tr("   |   저장된 실행 ", "   |   Recorded runs ") + str(len(self.study.runs))
        self.context.setText(context)
        try:
            self.conditions.setText(editors.input_summary(self.kind, body))
        except (AttributeError, ValueError, TypeError) as exc:
            self.conditions.setText(tr("입력 구조를 확인하세요", "Check the request structure") + f" ({exc})")
        actions = {
            "requirement": (
                "요구 정의 편집",
                "고객 원문에서 초안",
                "Define requirement",
                "Draft from text",
            ),
            "experiment": (
                "설계 후보 복제",
                "판정한 요구에서 시작",
                "Clone candidate",
                "Use evaluated requirement",
            ),
            "protection": (
                "전문 화면의 조건 가져오기",
                "고장 시나리오 선택",
                "Use fault tool inputs",
                "Choose fault scenario",
            ),
            "correlation": (
                "관측 CSV 가져오기",
                "보정한 전원을 설계 실험에 적용",
                "Import observation CSV",
                "Use fitted source",
            ),
            "system": ("시스템 설계 후보 편집", "선택 후보 파형 연구 저장", "Edit design candidates", "Save candidate trajectory"),
            "offer": ("고객 RFQ·공급 경계 편집", "고객용 기술 회신 저장", "Edit RFQ and supply boundary", "Export customer response"),
            "inverse_design": ("부품 카탈로그·고객 조건 편집", "선택한 조합의 제품 연구 저장", "Edit parts and RFQ", "Save selected product study"),
            "bus_energy": ("전력 포트·보호 개입 편집", "두 후보를 구분할 시험 선택", "Edit power ports and interventions", "Plan discriminating trials"),
            "peak_evidence": ("피크·계측 오차 근거 편집", "시험 파형 CSV 추가", "Edit peak and error bounds", "Add measured CSV"),
            "decision_campaign": ("후보별 예측·시험 시간 편집", "등록한 시험 카드 내보내기", "Edit predictions and time budget", "Export preregistered cards"),
            "duty_envelope": ("운전 조건·설계 제어 편집", "고객의 운전점·지속시간 조회", "Edit operating conditions and controls", "Evaluate a customer duty"),
        }
        a, b, c, d = actions[self.kind]
        self.quick.setText(tr(a, c))
        self.secondary.setText(tr(b, d))
        self.charge_example.setVisible(self.kind in ('bus_energy','duty_envelope'))
        self.charge_example.setText(tr('변경안 예제','Repair example') if self.kind == 'duty_envelope' else tr('정차 충전 예제','Charging example'))
        self.example_btn.setText(tr("구동 예제", "Drive example") if self.kind == "bus_energy" else tr("예제 조건", "Example"))
        self.to_tool.setText(tr("프로젝트 자료 열기", "Open project data") if self.kind in {"offer", "correlation", "system"} | DECISION_KINDS
                             else tr("전문 분석 화면 열기", "Open specialist analysis"))
        run = self.study.latest(self.kind)
        same_run = self._shown is run
        if self.kind == "decision_campaign" and not same_run:
            self._campaign_disposition_for = None
        self._shown = run
        current_run = bool(run and not self._changes[run["id"]])
        self.candidate_response_button.setVisible(self.kind == "system")
        self.candidate_response_button.setEnabled(current_run and self.kind == "system")
        self.secondary.setEnabled(current_run if self.kind in ("inverse_design", "bus_energy", "decision_campaign", "offer") else True)
        self.tabs.setTabVisible(1, self.kind not in ("offer", "system", "inverse_design", "decision_campaign", "peak_evidence"))
        self.transfer.setMenu(self.related_menu if self.kind == "system" else None)
        related = {"offer": ("이 RFQ로 PE 부품 역설계", "Search PE parts for this RFQ"),
                   "protection": ("고객 출력축 토크 요구 편집", "Edit delivered torque criteria"),
                   "decision_campaign": ("시험 결과 가져와 판정", "Import and judge test results"),
                   "inverse_design": ("선택 부품으로 운전 영역 비교", "Compare the selected products' envelopes"),
                   "system": ("선택 후보로 후속 시험", "Follow up on selected design")}
        self.transfer.setVisible(self.kind in related and (self.kind != "offer" or body.get("boundary") == "e_axle"))
        if self.kind in related:
            self.transfer.setText(tr(*related[self.kind]))
        self.transfer.setEnabled(bool(body) if self.kind == "protection" else current_run)
        duty = self.kind == "duty_envelope"
        self._stale_duty_sources = []
        if duty and task.get('sources'):
            self._stale_duty_sources = ([v for v in self._changes[run['id']] if v.split('.',1)[0] in task['sources']]
                                        if run else self.study.source_changes(task,kind=self.kind))
        self.run_btn.setText(tr('원 RFQ부터 다시 계산 · 별도 연구', 'Revalidate source RFQ in a new study') if self._stale_duty_sources
                             else tr('현재 조건으로 계산','Evaluate conditions'))
        if duty and self._derived_duty and self._derived_duty[:2] == (self.study,self._generation):
            self.transfer.setText(tr('재검증한 연구 열기', 'Open revalidated study'))
            self.transfer.show()
            self.transfer.setEnabled(True)
        self.duty_measurements.setVisible(duty)
        self.duty_measurements.setEnabled(bool(duty and body))
        self.duty_menu.actions()[0].setEnabled(current_run)
        self.duty_menu.actions()[1].setEnabled(current_run)
        self.duty_view.setVisible(duty and run is not None)
        self.disposition.setItemText(self.disposition.findData('adopt'),
                                     tr('검토안 채택','Select for review') if duty else _action_label('adopt'))
        self.evidence.setVisible(not duty)
        self.details.setVisible(not duty)
        self.harness.setVisible(self.kind == "decision_campaign")
        self.harness.setEnabled(bool(self.kind == "decision_campaign" and current_run and
                                      run["result"]["origin"] != "bench" and any(c.get("mapping") for c in run["result"]["cards"])))
        self.system_table.setVisible(self.kind == "system" and run is not None)
        self.decision_table.hide()
        self.fault_point.setVisible(False)
        self.pulse_btn.setVisible(False)
        self.fresh_faults.setVisible(bool(self.kind == "system" and body.get("fault") and run))
        receipt = self.study.last_execution
        archived = bool(run and receipt.get("run") != run["id"])
        if archived:
            receipt = self.study.fault_reuse.get(run["id"], {})
        show_receipt = bool(run and receipt.get("run") == run["id"] and not self._changes.get(run["id"]))
        self.execution_note.setVisible(show_receipt)
        if show_receipt:
            origin = tr("최초 저장 시", "When first recorded") if archived else tr("이번 실행", "This execution")
            self.execution_note.setText(origin + f" · {len(receipt['computed_fault_cases'])} " +
                                        tr("신규 계산", "computed") + f" · {len(receipt['reused_fault_cases'])} " + tr("기존 근거 사용", "reused"))
            self.execution_note.setToolTip(receipt.get("reused_from_run") or "")
        self.refine_design.setVisible(self.kind == "system" and bool(run and run["result"].get("next_tests")))
        self.refine_design.setEnabled(bool(run and not self._changes.get(run["id"])))
        self.cover_regen.setVisible(bool(self.kind == "system" and run and
                                        untested_regen_lines(run["task"]["input"]["offer"], run["result"]["fault_condition"])))
        self.cover_regen.setEnabled(bool(run and not self._changes.get(run["id"])))
        self.edit_points.setVisible(self.kind == "experiment")
        self.compare_req.setVisible(self.kind in ("requirement", "offer") and run is not None)
        self.compare_req.setText(tr("이 고객 요구로 시스템 설계 비교", "Compare systems on this RFQ") if self.kind == "offer" else
                                 tr("같은 요구로 대안 비교", "Compare designs for this requirement"))
        self.query.setVisible(self.kind == "requirement")
        self.answer_btn.setVisible(self.kind == "requirement")
        self._evidence_rows = []
        self._decision_rows = []
        self._decision_targets = []
        self._system_evidence = {}
        self.evidence.clearContents()
        self.evidence.setRowCount(0)
        self.details.clear()
        same_kind = getattr(self, "_target_kind", None) == self.kind
        selected = self.target.currentData() if same_kind and (same_run or self.kind != "decision_campaign") else None
        self._target_kind = self.kind
        self.target.clear()
        self.record_btn.setEnabled(False)
        if run:
            changes = self._changes[run["id"]]
            v = view(run, system_language=language())
            if self.kind == "system":
                for row in v["rows"]:
                    if row["path"][0] == "candidates":
                        self._system_evidence.setdefault(row["path"][1], []).append(row)
            self.headline.setText((tr("이전 결과 · ", "Historical · ") if changes else "") + v["summary"])
            self.next_action.setText(
                (tr("재계산 필요 · ", "Re-evaluate · ") + ", ".join(changes[:4])) if changes else v["next"]
            )
            if self.kind != "system" and self.kind not in DECISION_KINDS:
                self._evidence_rows = v["rows"]
                _rows(self.evidence, [(r["label"], evidence_text(r)) for r in self._evidence_rows])
            for target in choices_for(run):
                self.target.addItem(LABELS.get(target, target), target)
            options = self.study.current_choices(run["id"])
            keep = (
                selected
                if self.target.findData(selected) >= 0
                else next(reversed(options), None)
                if options
                else None
            )
            if keep is None and self.kind == "decision_campaign":
                keep = run["result"].get("selected")
            if keep is not None:
                self.target.setCurrentIndex(self.target.findData(keep))
            result = run["result"]
            if duty:
                joint = result.get('decision') or {}
                recommendation = joint.get('recommendation', {})
                preferred = recommendation.get('design_ids') or []
                if self.duty_view.run is not run and not options and preferred and self.target.findData(preferred[0]) >= 0:
                    self.target.setCurrentIndex(self.target.findData(preferred[0]))
                self.duty_view.set_run(run, self.target.currentData(), current=not changes)
                if joint:
                    obs = tr('전체 질의', 'Customer duties') + f" {joint['query_count']} · " + tr('검토한 조립·제어', 'Product builds') + f" {len(joint['candidates'])} · " + tr('실측 공동 충족 후보', 'Jointly verified products') + f" {len(joint.get('physical_fit_ids',[]))}"
                    if not changes:
                        self.next_action.setText(recommendation.get('next_action') or joint.get('next_action') or v['next'])
                else:
                    obs = tr("저장된 표본의 결과입니다. 현재 조건으로 계산하면 전체 고객 조건의 후보·변경안·실물 시험을 검토할 수 있습니다.",
                             "These are the recorded samples. Evaluate current inputs to review all customer duties, changes and bench tests.")
            elif self.kind in DECISION_KINDS:
                matrix = v["matrix"]
                if matrix["rows"]:
                    self.decision_table.setVisible(True)
                    with QSignalBlocker(self.decision_table):
                        self.decision_table.setColumnCount(len(matrix["headers"]))
                        self.decision_table.setHorizontalHeaderLabels(matrix["headers"])
                        _rows(self.decision_table, matrix["rows"])
                        head = self.decision_table.horizontalHeader()
                        head.setSectionResizeMode(QHeaderView.Stretch)
                        if self.kind == "inverse_design":
                            head.setSectionResizeMode(0, QHeaderView.Interactive)
                            self.decision_table.setColumnWidth(0, 212)
                            head.setSectionResizeMode(1, QHeaderView.ResizeToContents)
                            head.setSectionResizeMode(2, QHeaderView.ResizeToContents)
                            head.setSectionResizeMode(6, QHeaderView.ResizeToContents)
                        elif self.kind == "decision_campaign":
                            for column in (0, 1, 5, 6, 7, 8, 9):
                                head.setSectionResizeMode(column, QHeaderView.ResizeToContents)
                self._decision_targets = matrix["targets"]
                self._decision_rows = v["rows"]
                if selected is None and not options and self.kind == "inverse_design" and result["feasible"]:
                    self.target.setCurrentIndex(self.target.findData(result["feasible"][0]))
                self._decision_evidence()
                obs = v.get("observation", "")
            elif self.kind == "requirement":
                cs = result.get("conditions") or []
                obs = (
                    tr("축 토크 능력 여유", "Shaft torque margin") + "   " + display(cs[0]["margin_Nm"]) + " N·m"
                    if len(cs) == 1 and cs[0].get("margin_Nm") is not None
                    else ""
                )
            elif self.kind == "experiment":
                obs = (
                    tr("운전점 계산 ", "Point evaluations ")
                    + str(result["point_evaluations"])
                    + tr("건 · 선언한 조건 범위", " · declared study conditions")
                )
            elif self.kind == "protection":
                service = result.get("output_service")
                obs = (service["port"] if service else
                    tr("실제 상전류 피크", "Actual phase current peak")
                    + "   "
                    + display(result["metrics"]["i_phase_peak_A"])
                    + " A"
                )
            elif self.kind == "system":
                candidates = result["candidates"]
                if result["fault_condition"]:
                    headers = [tr("설계","Design"), tr("고객 요구","RFQ"), tr("고장 조건","Fault case"),
                               tr("제한 운전점","Limiting point"), tr("전압 피크 (V)","Peak (V)"),
                               tr("전압 여유 (V)","Margin (V)"), tr("검토 범위 종합","Combined")]
                    values = []
                    for c in candidates:
                        cases = fault_cases(c, result["fault_condition"])
                        point = c["fault"].get("limiting_line_id", next(iter(cases)))
                        case = cases[point]
                        values.append((c["name"], c["nominal"], c["fault"]["status"], point,
                                       case.get("fine", {}).get("peak_V"), case.get("margin_V"), c["status"]))
                else:
                    headers = [tr("설계","Design"), tr("고객 요구","RFQ"), tr("제약 · 운전점","Constraint · point"),
                               tr("계산값","Observed"), tr("요구값","Limit"), tr("단위","Unit")]
                    values = []
                    for c in candidates:
                        ch = c["limiting_check"] or {}
                        constraint = " · ".join(part for part in (ch.get("line_id"), check_title(ch, language())) if part) or "—"
                        values.append((c["name"], c["nominal"], constraint,
                                       ch.get("actual"), tr("명시적 무제한", "Declared unbounded") if ch.get("limit") == "명시적 무제한"
                                       else ch.get("limit"), ch.get("unit") or "—"))
                with QSignalBlocker(self.system_table):
                    self.system_table.setColumnCount(len(headers))
                    self.system_table.setHorizontalHeaderLabels(headers)
                    _rows(self.system_table, values, lang=language())
                    head = self.system_table.horizontalHeader()
                    head.setSectionResizeMode(QHeaderView.ResizeToContents)
                    if not result["fault_condition"]:
                        for col, chars in ((0, 21), (3, 15), (4, 12)):
                            head.setSectionResizeMode(col, QHeaderView.Interactive)
                            self.system_table.setColumnWidth(col, self.fontMetrics().horizontalAdvance("0" * chars) + 16)
                        head.setSectionResizeMode(2, QHeaderView.Stretch)
                    else:
                        head.setSectionResizeMode(0, QHeaderView.Stretch)
                    vertical = self.system_table.verticalHeader()
                    vertical.setMaximumSectionSize(2 * self.fontMetrics().lineSpacing() + 14)
                    vertical.setSectionResizeMode(QHeaderView.ResizeToContents)
                self._show_system_candidate()
                obs = tr("검토 조건을 충족한 후보", "Candidates meeting the selected conditions") + " · " + (", ".join(result["passing"]) or "—")
            elif self.kind == "offer":
                obs = v.get("observation") or result["rfq_id"]
            else:
                hold = result["holdout"]
                obs = (
                    tr("독립 검증 RMSE", "Holdout RMSE")
                    + "   "
                    + display(hold["baseline"]["rmse_V"])
                    + " → "
                    + display(hold["calibrated"]["rmse_V"])
                    + " V"
                    if "calibrated" in hold
                    else hold["reason"]
                )
            chosen = " · ".join(_action_label(c["action"]) + " " + LABELS.get(t, t) for t, c in options.items())
            self.key_observation.setText("   |   ".join(x for x in (obs, chosen) if x))
            self.record_btn.setEnabled(not changes and "study" not in self.win.runner.running())
            if v["rows"]:
                self.evidence.selectRow(0)
        else:
            self.key_observation.clear()
            self.headline.setText(tr("첫 판정을 준비하세요", "Prepare the first result"))
            self.next_action.setText(
                tr(
                    "왼쪽에서 요구와 단위를 확인한 뒤 계산하세요.",
                    "Review the conditions and run.",
                )
                if body
                else tr("이 분석의 입력을 선택하세요.", "Choose inputs for this analysis.")
            )
        self._enable_continue()
        self._refresh_history()
        self._tab_changed()

    def _inspect_evidence(self, row, *_):
        if self._shown is None or row < 0:
            return
        rows = self._evidence_rows
        if row >= len(rows):
            return
        p = rows[row]["path"]
        value = at_path(self._shown["result"], p)
        self.details.setPlainText(" → ".join(map(str, p)) + "\n" + json.dumps(value, ensure_ascii=False, indent=2))

    def _select_decision_row(self, row, *_):
        targets = getattr(self, "_decision_targets", [])
        if self.kind in DECISION_KINDS and 0 <= row < len(targets):
            self.target.setCurrentIndex(self.target.findData(targets[row]))
            self._follow_bus_row(row)

    def _follow_bus_row(self, row):
        if self.kind != "bus_energy" or self._shown is None or row < 0:
            return
        for i, candidate in enumerate(self._shown["result"]["candidates"]):
            if row < len(candidate["runs"]):
                self._pending_bus_curve = (self._shown["id"], i, row)
                if self.tabs.currentWidget() is self.graph_page:
                    self._tab_changed()
                return
            row -= len(candidate["runs"])

    def _decision_evidence(self, *_):
        if self.kind not in DECISION_KINDS or self._shown is None:
            return
        if self.kind == "duty_envelope":
            if self.duty_view.run is self._shown:
                self.duty_view.select_design(self.target.currentData())
            return
        choice = self.target.currentData()
        source = self._shown["result"]
        rows = getattr(self, "_decision_rows", [])
        if self.kind == "decision_campaign" and rows and choice:
            saved = self.study.current_choices(self._shown["id"]).get(choice, {}).get("action")
            selection = (id(self._shown), choice, saved)
            if self._campaign_disposition_for != selection:
                self._campaign_disposition_for = selection
                suggested = ("reject" if choice in source.get("excluded", []) else
                             "adopt" if choice == source.get("selected") else "defer")
                self.disposition.setCurrentIndex(self.disposition.findData(saved or suggested))
        if self.kind in ("inverse_design", "bus_energy"):
            key = "id" if self.kind == "inverse_design" else "name"
            rows = [r for r in rows if r["path"][0] != "candidates" or source["candidates"][r["path"][1]][key] == choice]
        self._evidence_rows = rows
        targets = getattr(self, "_decision_targets", [])
        if choice in targets and self.decision_table.currentRow() not in [i for i, name in enumerate(targets) if name == choice]:
            with QSignalBlocker(self.decision_table):
                self.decision_table.selectRow(targets.index(choice))
            self._follow_bus_row(targets.index(choice))
        with QSignalBlocker(self.evidence):
            _rows(self.evidence, [(r["label"], evidence_text(r)) for r in rows])
            self.evidence.selectRow(0)
        self._inspect_evidence(0)

    def _duty_point_changed(self):
        if self.kind == "duty_envelope":
            design = self.duty_view.design_id()
            if design and self.target.findData(design) >= 0 and self.target.currentData() != design:
                self.target.setCurrentIndex(self.target.findData(design))
            if self._shown is not None and self.duty_view.run is self._shown:
                historical = self._changes.get(self._shown["id"])
                self.headline.setText((tr("이전 결과 · ", "Historical · ") if historical else "") + self.duty_view.headline())
                decision = self._shown['result'].get('decision')
                selected = (self._shown['id'], design)
                if decision and design and self._duty_disposition_for != selected:
                    self._duty_disposition_for = selected
                    choice = self.study.current_choices(self._shown['id']).get(design)
                    rec = decision['recommendation']
                    fit = rec['status'] in ('MODEL_SHORTLIST','MODEL_TIE','QUALIFIED_OPTION','QUALIFIED_TIE') and design in rec['design_ids']
                    mode = choice['action'] if choice else 'adopt' if fit else 'defer'
                    self.disposition.setCurrentIndex(self.disposition.findData(mode))
            if self.tabs.currentWidget() is self.graph_page:
                self._tab_changed()

    def _refresh_history(self):
        self._affected = self.study.impacts_by_input(self._changes)
        selected = self.change_filter.currentData()
        with QSignalBlocker(self.change_filter):
            self.change_filter.clear()
            self.change_filter.addItem(
                tr("모든 실행 · 변경 경로로 필터", "All runs · filter by changed input"),
                None,
            )
            for key, ids in self._affected.items():
                self.change_filter.addItem(f"{key}  ({len(ids)})", key)
            if selected in self._affected:
                self.change_filter.setCurrentIndex(self.change_filter.findData(selected))
        self._show_filtered_history()

    def _show_filtered_history(self):
        allowed = self._affected.get(self.change_filter.currentData())
        self._history = [r for r in reversed(self.study.runs) if allowed is None or r["id"] in allowed]
        rows = []
        for r in self._history:
            status = view(r)["status"]
            name = LABELS[r["kind"]]
            status_label = STATUS.get(status, status)
            if self.kind == "system":
                name = tr(name, ENGLISH[r["kind"]])
                status_label = tr(status_label, status)
            current = tr("이전 조건", "Historical") if self._changes[r["id"]] else tr("일치", "Current")
            rows.append((name, status_label, current))
        _rows(self.history, rows)
        if self._history:
            idx = next((i for i, r in enumerate(self._history) if r is self._shown), 0)
            self.history.selectRow(idx)
            self._inspect_history(idx)
        else:
            self.impact_text.clear()

    def _inspect_history(self, index, *_):
        if index < 0 or index >= len(self._history):
            return
        r = self._history[index]
        changes = self._changes[r["id"]]
        all_runs = list(reversed(self.study.runs))
        pos = next(i for i, item in enumerate(all_runs) if item is r)
        previous = next((p for p in all_runs[pos + 1 :] if p["kind"] == r["kind"]), None)

        def e(x):
            return escape(display(x))

        current_view = view(r, system_language=language())
        parts = [
            f"<b>{e(r['task']['question'])}</b><p>{e(current_view['summary'])}</p>",
            "<p>" + e(", ".join(changes) if changes else tr("현재 입력과 일치", "Current inputs match")) + "</p>",
        ]
        if previous:
            paths = self.study.compare_inputs(previous, r)
            if paths:
                parts.append(
                    "<b>"
                    + tr("직전 실행에서 바뀐 입력", "Inputs changed since prior run")
                    + "</b><p>"
                    + "<br>".join(e(p) for p in paths[:20])
                    + (" …" if len(paths) > 20 else "")
                    + "</p>"
                )
            prev = {x["label"]: x["value"] for x in view(previous, system_language=language())["rows"]}
            parts.append("<b>" + tr("직전 실행과 달라진 근거", "Evidence changed since prior run") + "</b>")
            delta = [
                f"{e(x['label'])} · {e(prev[x['label']])} → {e(x['value'])}"
                for x in current_view["rows"]
                if x["label"] in prev and prev[x["label"]] != x["value"]
            ]
            parts.append("<p>" + ("<br>".join(delta) or tr("같음", "same")) + "</p>")
        proj = self.study.projects[r["project_ref"]]
        parts.append("<b>" + tr("입력 자료와 출처", "Inputs and provenance") + "</b>")
        for n in r["binding"]["sections"]:
            s = proj["sections"].get(n) or {}
            parts.append("<p>" + e(n) + " · " + e(s.get("provenance")) + "</p>")
        for c in self.study.choices:
            if c["run_id"] == r["id"]:
                parts.append(f"<p>{e(_action_label(c['action']))} · {e(c['target'])} · {e(c['reason'])}</p>")
        parts.append("<p>SHA-256 · " + e(r["id"]) + "</p>")
        self.impact_text.setHtml("".join(parts))

    def _select_system_row(self, row):
        if self.kind == "system" and 0 <= row < self.target.count():
            self.target.setCurrentIndex(row)

    def _show_system_candidate(self, *_):
        if self.kind != "system":
            return
        run = self._shown
        index = self.target.currentIndex()
        candidates = run["result"]["candidates"] if run else []
        if index < 0 or index >= len(candidates):
            self.secondary.setEnabled(False)
            self.candidate_response_button.setEnabled(False)
            return
        self.candidate_response_button.setEnabled(not self._changes[run["id"]])
        candidate = candidates[index]
        with QSignalBlocker(self.system_table):
            self.system_table.selectRow(index)
        cases = fault_cases(candidate, run["result"]["fault_condition"])
        with QSignalBlocker(self.fault_point):
            self.fault_point.clear()
            for point, case in cases.items():
                peak = case.get("fine", {}).get("peak_V")
                text = tr("파형 운전점", "Waveform point") + f" · {point} · {case['status']}"
                self.fault_point.addItem(text + (f" · {peak:.2f} V" if peak is not None else ""), point)
            if cases:
                point = candidate["fault"].get("limiting_line_id", next(iter(cases)))
                self.fault_point.setCurrentIndex(self.fault_point.findData(point))
        self.fault_point.setVisible(len(cases) > 1)
        self._show_fault_point()

    def _show_fault_point(self, *_):
        run, index = self._shown, self.target.currentIndex()
        if self.kind != "system" or run is None or not 0 <= index < len(run["result"]["candidates"]):
            return
        candidate = run["result"]["candidates"][index]
        cases = fault_cases(candidate, run["result"]["fault_condition"])
        point = self.fault_point.currentData()
        self.secondary.setEnabled(bool(cases.get(point, {}).get("scenario")) and not self._changes[run["id"]])
        self.pulse_btn.setVisible(bool(cases.get(point, {}).get("scenario")))
        self.pulse_btn.setEnabled(self.secondary.isEnabled())
        self._evidence_rows = [r for r in self._system_evidence.get(index, [])
                               if r["path"][2:4] != ["fault", "cases"] or r["path"][4] == point]
        with QSignalBlocker(self.evidence):
            _rows(self.evidence, [(r["label"], evidence_text(r, language())) for r in self._evidence_rows])
            self.evidence.selectRow(0)
        self._inspect_evidence(0)

    def _enable_continue(self):
        show = self.kind == "experiment" and self._shown is not None
        self.continue_btn.setVisible(show)
        if show:
            active = self.study.current_choices(self._shown["id"]).get(self.target.currentData(), {})
            self.continue_btn.setEnabled(active.get("action") == "adopt" and not self._changes[self._shown["id"]])

    def continue_selected(self):
        def onward():
            self.study.continue_candidate(self._shown["id"], self.target.currentData())
            self.input_changed()
            self.next_action.setText(
                tr(
                    "선택한 설계를 기준안으로 복제했습니다. 다음 후보를 추가하고 같은 조건에서 계산하세요.",
                    "The adopted design is the new reference. Add a candidate and evaluate.",
                )
            )

        self._perform(onward)

    def restore_selected(self):
        i = self.history.currentRow()
        if not 0 <= i < len(self._history):
            return
        if not confirm(
            self,
            tr("조건 복원", "Restore conditions"),
            tr(
                "선택한 실행의 입력으로 이 분석을 교체할까요? 저장된 실행과 결정은 이력에서 확인할 수 있습니다.",
                "Restore this analysis's archived inputs? The recorded runs and decisions remain in history.",
            ),
        ):
            return
        kind = self.study.restore_inputs(self._history[i]["id"])
        self.select_kind(kind)
        self.input_changed()

    def record_choice(self):
        if self._shown and self._perform(
            lambda: self.study.decide(
                self._shown["id"],
                self.disposition.currentData(),
                self.target.currentData(),
                self.reason.text(),
            )
        ):
            self.reason.clear()
            self.refresh()
            self.tabs.setCurrentIndex(2)
            self._dirty()

    def _tab_changed(self, *_):
        if self.tabs.currentWidget() is not self.graph_page:
            return
        if self.chart is None:
            self.chart = PlotPanel(min_height=160)
            self.graph_layout.addWidget(self.chart, 1)
            self.chart.clicked.connect(self._inspect_plot)
        from .study_plot import quantities

        self.graph_metric.blockSignals(True)
        previous = self.graph_metric.currentData()
        self.graph_metric.clear()
        if self._shown:
            duty_selected = None
            if self.kind == "duty_envelope":
                from . import duty_plot
                duty_selected = duty_plot.selection(self.duty_view)
            for label, key in quantities(self._shown, duty_selected):
                self.graph_metric.addItem(label, key)
            pending = getattr(self, "_pending_bus_curve", None)
            if self.kind == "bus_energy" and pending and pending[0] == self._shown["id"]:
                series = "power" if str(previous).startswith("power/") else "voltage"
                previous = f"{series}/{pending[1]}/{pending[2]}"
                self._pending_bus_curve = None
            idx = self.graph_metric.findData(previous)
            if idx >= 0:
                self.graph_metric.setCurrentIndex(idx)
        self.graph_metric.blockSignals(False)
        self._plot()

    def _plot(self, *_):
        if self.chart is None:
            return
        from .study_plot import columns, draw

        if self._shown and self.graph_metric.currentData():
            run, key = self._shown, self.graph_metric.currentData()
            if self.kind == "duty_envelope":
                from . import duty_plot
                selected = duty_plot.selection(self.duty_view)
                self.chart.draw(draw, run, key, selected, name=self.kind, csv=lambda: columns(run, key, selected))
                if key.startswith("trace/"):
                    from . import duty_trace
                    self.graph_note.setText(duty_trace.note(run,key))
                    return
                self.graph_note.setText(duty_plot.context(run,key,selected))
                return
            self.chart.draw(draw, run, key, name=self.kind, csv=lambda: columns(run, key))
            self.graph_note.setText(
                tr(
                    "점을 선택하면 같은 기록의 입력과 관측값을 확인할 수 있습니다.",
                    "Select a point to inspect its input and observation.",
                )
            )
        else:
            self.chart.placeholder(tr("표시할 관측값이 없습니다.", "No observations to display."))
            self.graph_note.clear()

    def _inspect_plot(self, x, y):
        from .study_plot import inspect_point

        if self._shown and self.graph_metric.currentData():
            if self.kind == "duty_envelope":
                from . import duty_plot
                key = self.graph_metric.currentData()
                if key.startswith("trace/"):
                    from . import duty_trace
                    self.graph_note.setText(duty_trace.inspect(self._shown,key,x,y))
                    return
                point = duty_plot.hit(self._shown, key, x, y, duty_plot.selection(self.duty_view))
                if point:
                    self.duty_view.select_point(point["source_group"], point["condition_id"], point["design_id"], point["load_s"])
                self.graph_note.setText(duty_plot.inspect(point))
                return
            self.graph_note.setText(inspect_point(self._shown, self.graph_metric.currentData(), x, y))

    def redraw(self):
        if self.chart:
            self.chart.redraw()

    def _document_signature(self):
        return study_open.signature(self.study)

    def save_study(self, path=None):
        if path is None:
            path, _ = QFileDialog.getSaveFileName(
                self,
                tr("연구 저장", "Save study"),
                self.file_path or "study" + SUFFIX,
                "Engineering study (*.twb-study.json)",
            )
        if path and self._perform(lambda: self.study.save(path)):
            self.file_path = str(path)
            self._saved_study = self._document_signature()
            self.next_action.setText(tr("연구 저장 완료 · ", "Saved · ") + str(path))
            return True
        return False

    def open_study(self, path=None):
        """The button opens in the background. A supplied path retains the synchronous API."""
        if path is None:
            path, _ = QFileDialog.getOpenFileName(
                self, tr("연구 열기", "Open study"), "", "Engineering study (*.json)"
            )
            return bool(path and self.request_open(path))
        if not path:
            return False
        self.win.runner.cancel(study_open.KEY)
        new = self._perform(lambda: Study.load(path))
        if new is None:
            return False
        if not study_open.can_replace(self, confirm):
            return False
        return study_open.install(self, path, study_open.Prepared("study", new, study_open.signature(new)))

    def request_open(self, path, *, generic=False):
        return study_open.request(self, path, generic=generic, confirm=confirm)

    def export_report(self, path=None):
        brief = False
        brief_run = self._shown
        history_row = self.history.currentRow()
        if self.tabs.currentIndex() == 2 and 0 <= history_row < len(self._history):
            brief_run = self._history[history_row]
        if path is None:
            filters = ['HTML (*.html)', 'CSV (*.csv)']
            brief_filter = tr('현재 고객 설계 결정 요약 · 인쇄용 HTML (*.html)', 'Current customer design decision · printable HTML (*.html)')
            if brief_run is not self._shown:
                brief_filter = tr('선택 이력의 고객 설계 결정 · 인쇄용 HTML (*.html)', 'Selected historic design decision · printable HTML (*.html)')
            if brief_run and brief_run['kind'] == 'duty_envelope':
                filters = [tr('전체 연구 이력 HTML (*.html)', 'Complete study history HTML (*.html)'), brief_filter,
                           tr('전체 연구 이력 CSV (*.csv)', 'Complete study history CSV (*.csv)')]
            path, selected = QFileDialog.getSaveFileName(
                self,
                tr("검토 자료 내보내기", "Export review"),
                "study.html",
                ';;'.join(filters),
            )
            brief = bool(brief_run and brief_run['kind'] == 'duty_envelope' and selected == brief_filter)
        if path:
            if not self._export_path(path, {'.html'} if brief else {".csv", ".html"}):
                return False
            if brief:
                from ...studies.duty_review import brief_html
                return self._perform(lambda: write_file(path, brief_html(self.study, brief_run)))
            render = csv_report if Path(path).suffix.lower() == ".csv" else html_report
            return self._perform(lambda: write_file(path, render(self.study)))

    @property
    def study_workspace(self):
        return {
            "document": self.study.to_dict(),
            "kind": self.kind,
            "notes": dict(self._unsaved_notes),
        }

    def workspace_compare_data(self):
        """Mutable study inputs plus identities of immutable, verified project and result snapshots."""
        return {
            "study_workspace": {
                "kind": self.kind,
                "notes": self._unsaved_notes,
                "tasks": self.study.tasks,
                "choices": self.study.choices,
                "runs": [r["id"] for r in self.study.runs],
                "projects": sorted(self.study.projects),
            }
        }

    @study_workspace.setter
    def study_workspace(self, data):
        self._pending_document = data

    def after_workspace_restore(self):
        data = getattr(self, "_pending_document", None)
        if data:
            restored = Study.from_dict(data["document"])
            restored.project = self.win.state.project
            self.study = restored
            self.file_path = None
            self._unsaved_notes = dict(data.get("notes", {}))
            self.select_kind(data["kind"])
            self._pending_document = None
            self._saved_study = self._document_signature()
        self.input_changed()

    def reset_for_workspace(self):
        self.study = Study(self.win.state.project)
        self.file_path = None
        self._unsaved_notes.clear()
        self._saved_study = self._document_signature()
        self.select_kind("requirement")
        self.input_changed()
