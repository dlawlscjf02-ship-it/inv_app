"""Desktop operations that carry an RFQ, independent capture or trial into a saved design decision."""
from __future__ import annotations

import copy
from pathlib import Path

from PySide6.QtWidgets import QDialog, QFileDialog, QInputDialog, QMessageBox

from ...errors import InputValidationError
from ...files import load_json_file
from ...i18n import tr
from ...studies import decision_flows as flows
from ...studies.workbook import QUESTIONS, SUFFIX, example_input
from .decision_inputs import DecisionInputs


def _body(page, kind):
    return page.study.tasks.get(kind, {}).get("input", {})


def _set(page, kind, body):
    task = page.study.tasks.get(kind, {})
    page.set_input(kind, body, task.get("question"), sources=task.get("sources"), basis=task.get("basis"))


def _open_json(page, title):
    name, _ = QFileDialog.getOpenFileName(page, title, "", "JSON (*.json)")
    return load_json_file(name) if name else None


def edit(page):
    kind = page.kind
    body = _body(page, kind)
    if not body:
        body = _open_json(page, tr("분석 입력 가져오기 · 합성 입력은 ‘예제 조건’에서 열기", "Import inputs; use Example for synthetic data"))
        if body is None:
            return
    dialog = DecisionInputs(page, page.kind_box.currentText(), body)
    if dialog.exec() == QDialog.Accepted:
        _set(page, kind, dialog.body)


def start_inverse(page):
    existing = _body(page, "inverse_design").get("catalog")
    box = QMessageBox(page)
    box.setWindowTitle(tr("비교할 PE 부품", "PE parts to compare"))
    box.setText(tr("이 고객 RFQ에 적용할 부품 카탈로그를 선택하세요.", "Choose a catalogue to evaluate against this RFQ."))
    file = box.addButton(tr("카탈로그 파일", "Catalogue file"), QMessageBox.AcceptRole)
    keep = box.addButton(tr("현재 카탈로그", "Current catalogue"), QMessageBox.ActionRole) if existing else None
    demo = box.addButton(tr("합성 카탈로그", "Synthetic catalogue"), QMessageBox.ActionRole)
    box.addButton(QMessageBox.Cancel)
    box.exec()
    clicked = box.clickedButton()
    if clicked is file:
        catalog = _open_json(page, file.text())
        if catalog is None:
            return
    elif keep is not None and clicked is keep:
        catalog = existing
    elif clicked is demo:
        catalog = example_input("inverse_design")["catalog"]
    else:
        return
    flows.inverse_from_offer(page.study, catalog)
    page.select_kind("inverse_design")
    page.input_changed()


def fork_candidate(page):
    from ...project import Project
    source = flows.current(page.study, "inverse_design")
    candidate = page.target.currentData()
    project = page.study.project.to_dict()
    filename, _ = QFileDialog.getSaveFileName(page, tr("이 조합의 제품·RFQ 저장", "Save this product and RFQ"),
                                               "pe-candidate" + SUFFIX, "Engineering study (*.twb-study.json)")
    if not filename:
        return
    parent = page.study
    def work(progress):
        progress(.05, tr("선택 조합의 공급 경계 검토", "Checking the selected configuration"))
        child = flows.build_inverse_candidate(source, Project.from_dict(project), candidate)
        child.run("inverse_design")
        child.save(filename, create=True)
        return filename
    def saved(dest):
        if page.study is parent and page._shown is source:
            page.next_action.setText(tr("선택한 부품과 RFQ 연구 저장 · ", "Saved product and RFQ study · ") + dest)
    page.win.runner.run("catalog_product", page.secondary.text(), work, saved, on_error=lambda msg, tb: page.show_error(msg))


def link_peak(page):
    flows.peak_from_system(page.study, page.target.currentData(), page.fault_point.currentData())
    page.select_kind("peak_evidence")
    page.input_changed()


def add_capture(page):
    from ...studies.peak_evidence import capture_template
    body = copy.deepcopy(_body(page, "peak_evidence"))
    if not body:
        raise InputValidationError("시스템 설계의 피크를 연결하거나 검증 대상을 먼저 입력하세요.")
    name, _ = QFileDialog.getOpenFileName(page, tr("시각·전압·속도·토크 계측 파일", "Measured voltage, speed and torque vs time"), "", "CSV (*.csv)")
    if not name:
        return
    capture = capture_template(body, role="holdout")
    capture.update(samples_csv=Path(name).read_text(encoding="utf-8-sig"), source=Path(name).name)
    dialog = DecisionInputs(page, tr("계측 출처와 시험 조건", "Acquisition provenance and conditions"), capture)
    if dialog.exec() == QDialog.Accepted:
        body.setdefault("captures", []).append(dialog.body)
        _set(page, "peak_evidence", body)


def link_campaign(page):
    from ...studies.pe_review import choices
    source = page.kind
    run = flows.current(page.study, source)
    first = page.target.currentData()
    names = choices(run) if source == "bus_energy" else [c["name"] for c in run["result"]["candidates"]]
    others = [name for name in names if name != first]
    if not first or not others:
        raise InputValidationError("같은 요구에서 비교할 후보 두 개를 먼저 계산하세요.")
    other, ok = QInputDialog.getItem(page, tr("두 후보를 구분할 시험", "Discriminating trials"),
                                     tr("기준 후보", "Reference") + f"  {first}\n" + tr("비교 후보", "Second candidate"), others, 0, False)
    if not ok:
        return
    corner = None
    if source == "bus_energy":
        candidate = next(c for c in run["result"]["candidates"] if c["name"] == first)
        corners = [case["corner"] for case in candidate["runs"]]
        if len(corners) > 1:
            corner, ok = QInputDialog.getItem(page, tr("공통 편차 조건", "Shared corner"), tr("조건", "Corner"), corners, 0, False)
            if not ok:
                return
        elif corners:
            corner = corners[0]
    flows.campaign_from_run(page.study, source, [first, other], corner)
    page.select_kind("decision_campaign")
    page.input_changed()


def export_plan(page):
    from ...mathworks.fault_link import save_new_json
    run = flows.current(page.study, "decision_campaign")
    filename, _ = QFileDialog.getSaveFileName(page, tr("사전 등록한 시험 계획 저장", "Save preregistered plan"), "decision-plan.json", "JSON (*.json)")
    if filename:
        save_new_json(run["result"]["plan"], filename)
        page.next_action.setText(tr("시험 카드 저장 · ", "Test cards saved · ") + filename)


def import_observations(page):
    doc = _open_json(page, tr("등록한 카드의 시험 결과", "Observations from the registered cards"))
    if doc is not None:
        flows.update_campaign(page.study, doc)
        page.input_changed()
        page.start()


def run_harness(page):
    from ...mathworks.campaign_runner import run_registered
    from ...mathworks.package import find_runtimes
    run = flows.current(page.study, "decision_campaign")
    if not any(r["kind"] == "matlab" for r in find_runtimes()):
        raise InputValidationError("이 PC에서 MATLAB 실행 파일을 찾을 수 없습니다. ‘등록한 시험 카드 내보내기’로 회사 PC에 전달하세요.")
    adapter, _ = QFileDialog.getOpenFileName(page, tr("회사 하니스에 연결하는 어댑터 함수", "Select your installed harness adapter factory"), "", "MATLAB (*.m)")
    if not adapter:
        return
    base = str(Path(page.file_path or adapter).resolve().parent)
    folder = QFileDialog.getExistingDirectory(page, tr("회사 시험 기록을 저장할 폴더", "Save run and original observations in"), base)
    if not folder:
        return
    study = page.study
    def execute(progress):
        return run_registered(run["result"]["plan"], adapter, folder, progress=progress)
    def accept(result):
        file, batch = result
        if page.study is study and page.kind == "decision_campaign" and page._shown is run and not study.impact(run):
            def import_result():
                if not batch.get("observations"):
                    details = " · ".join(dict.fromkeys(a.get("detail", "") for a in batch.get("attempts", [])))
                    raise InputValidationError(f"회수한 관측 0건 · {file} · {details}")
                flows.update_campaign(study, batch)
                page.input_changed()
                page.start()
            page._perform(import_result)
    page.win.runner.run("registered_harness", tr("등록한 회사 시험", "Registered company tests"), execute, accept,
                        on_error=lambda msg, tb: page.show_error(msg))


def service(page, from_system=False):
    if not from_system:
        contract = flows.service_draft(page.study)
    else:
        options = [tr("실제 접촉기 개방", "Physical contactor opening"), tr("전압 센서 편차", "Voltage sensor offset")]
        choice, ok = QInputDialog.getItem(page, tr("출력 토크 인수시험", "Output torque acceptance"), tr("사건", "Event"), options, 0, False)
        if not ok:
            return
        mode = "opening" if choice == options[0] else "sensor_pulse"
        contract = flows.service_draft(page.study, candidate=page.target.currentData(), point=page.fault_point.currentData(), mode=mode)
    dialog = DecisionInputs(page, tr("공급축 요구 · 기준 시각과 인수 조건", "Delivery shaft, event and acceptance criteria"), contract)
    if dialog.exec() != QDialog.Accepted:
        return
    if from_system:
        pulse = None
        if mode == "sensor_pulse":
            from .study_conditions import sensor_pulse_input
            pulse = sensor_pulse_input(page)
            if pulse is None:
                return
        page.export_trajectory(sensor_pulse=pulse, output_service=dialog.body)
    else:
        flows.apply_service(page.study, dialog.body)
        page.input_changed()
