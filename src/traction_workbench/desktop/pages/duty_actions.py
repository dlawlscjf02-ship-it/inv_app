"""Carry selected inverse-design parts, exact customer duties and original test acquisitions into the study."""

from __future__ import annotations

import copy
from pathlib import Path

from PySide6.QtWidgets import QDialog, QFileDialog

from ...errors import InputValidationError
from ...files import load_json_file
from ...i18n import tr
from ...studies.decision_flows import current
from ...studies.workbook import Study
from ..widgets import confirm
from .decision_inputs import DecisionInputs


def _body(page):
    return page.study.tasks.get("duty_envelope", {}).get("input", {})


def _set(page, body, *, calculate=False):
    task = page.study.tasks.get("duty_envelope", {})
    page.set_input("duty_envelope", body, task.get("question"), task.get("sources"), task.get("basis"))
    if calculate:
        page.start()


def from_inverse(page):
    from ...studies.duty_workflow import carry_forward, from_inverse as build
    from .duty_inputs import DesignPair

    run = current(page.study, "inverse_design")
    first = page.target.currentData()
    candidates = [c["id"] for c in run["result"]["candidates"]]
    if first not in candidates:
        raise InputValidationError(
            tr("기준이 될 역설계 후보를 선택하세요.", "Select an inverse-design candidate as the reference.")
        )
    pair = DesignPair(page, first, candidates)
    if pair.exec() != QDialog.Accepted:
        return
    existing = _body(page)
    if existing and not confirm(
        page,
        tr("비교 제품 및 운전 조건 변경", "Change products and operating conditions"),
        tr(
            "선택한 RFQ의 계약 조건으로 연구를 갱신할까요? 같은 고객·RFQ에 추가한 질의를 보존하고, 시험 원자료는 새 조건에 맞는지 다시 확인합니다.",
            "Use the selected RFQ's contract, retain added duties for the same customer and RFQ, and recheck the raw acquisitions against the new conditions?",
        ),
    ):
        return
    body = build(
        run["task"]["input"],
        first,
        pair.alternative.currentData(),
        project=page.study.project,
        alternative_limit_A=pair.cap,
    )
    body = carry_forward(page.study, body)
    page.set_input("duty_envelope", body, sources={"inverse_design": run["id"]}, basis=run["result"]["rfq_id"])
    retained = [q["id"] for q in body["source_rfq"].get("carried_queries", [])]
    if retained:
        page.next_action.setText(
            tr("새 RFQ와 함께 인계한 사용자 질의 · ", "User duties carried into the new RFQ · ")
            + ", ".join(retained)
        )


def edit(page, focus=None):
    from .duty_inputs import DutyInputs

    body = _body(page)
    if not body:
        filename, _ = QFileDialog.getOpenFileName(
            page, tr("제품과 운전 조건 입력 파일", "Product and duty inputs"), "", "JSON (*.json)"
        )
        if not filename:
            return
        body = load_json_file(filename)
    view = page.duty_view
    selected = view.design_id() if view.run is page._shown else None
    dialog = DutyInputs(page, body, focus=focus, design=selected)
    if dialog.exec() == QDialog.Accepted:
        if focus:
            view.after_calculation("repairs" if focus == "search" else "test_plan")
        _set(page, dialog.body, calculate=bool(focus))


def query(page):
    from .duty_inputs import QueryInputs

    body = _body(page)
    if not body or not body.get("profiles"):
        raise InputValidationError(
            tr("제품과 기준 운전점을 먼저 설정하세요.", "Define the products and an operating profile first.")
        )
    run = page._shown
    selected = (
        page.duty_view.condition() if run and page.duty_view.run is run and not page.study.impact(run) else None
    )
    dialog = QueryInputs(page, body, selected)
    if dialog.exec() == QDialog.Accepted:
        edited = copy.deepcopy(body)
        rows = edited.setdefault("queries", [])
        index = next((i for i, row in enumerate(rows) if row["id"] == dialog.entry["id"]), len(rows))
        if index < len(rows):
            rows[index] = dialog.entry
        else:
            rows.append(dialog.entry)
        page.duty_view.prefer_query(dialog.entry["id"])
        _set(page, edited, calculate=True)


def _capture(page):
    from ...studies.duty_evidence import capture_template

    run = current(page.study, "duty_envelope")
    condition = page.duty_view.condition()
    design_id = page.duty_view.design_id()
    if not condition or not design_id or "load_s" not in condition:
        raise InputValidationError(
            tr(
                "실제로 시험한 설계와 운전점을 표에서 선택하세요.",
                "Select the tested design and a specific duty in the table.",
            )
        )
    design = next(d for d in run["result"]["designs"] if d["id"] == design_id)
    meta = capture_template(
        design["design_key"], copy.deepcopy(condition), identity=design["identity"], port=design["port"]
    )
    if page.duty_view.section.currentData() in ("test_plan", "test_questions"):
        article = page.duty_view.entry()[1].get("specimen_id")
        if article:
            meta["unit_id"] = article
    return meta


def export_request(page):
    from ...mathworks.fault_link import save_new_json

    meta = _capture(page)
    name, _ = QFileDialog.getSaveFileName(
        page,
        tr("이 시험의 계측 양식과 CSV 열 이름 저장", "Save this test metadata and CSV headers"),
        "duty-test.json",
        "JSON (*.json)",
    )
    if name:
        save_new_json(meta, name)
        page.next_action.setText(
            tr("시험의 포트·운전 조건과 원본 CSV 열 이름 저장 · ", "Saved ports, conditions and CSV headers · ")
            + name
        )


def import_csv(page):
    from ...studies.duty_evidence import import_capture

    meta = _capture(page)
    name, _ = QFileDialog.getOpenFileName(
        page,
        tr("선택 조건의 원본 시험 시계열", "Original test acquisition for the selected duty"),
        "",
        "CSV (*.csv)",
    )
    if not name:
        return
    body = copy.deepcopy(_body(page))
    meta.pop("samples_csv", None)
    meta.setdefault("source", "")
    if not meta["source"]:
        meta["source"] = Path(name).name
    dialog = DecisionInputs(
        page, tr("시험품·개정·역할과 계측 오차", "Test article, revision, purpose and uncertainty"), meta
    )
    if dialog.exec() == QDialog.Accepted:
        body["evidence"] = import_capture(body.get("evidence", {}), dialog.body, Path(name).read_bytes())
        _set(page, body, calculate=True)


def import_bundle(page):
    from ...studies.duty_workflow import export_evidence, merge_evidence

    name, _ = QFileDialog.getOpenFileName(
        page,
        tr("인계받은 시험 기록 또는 저장 연구", "Portable evidence or a saved study"),
        "",
        "Evidence and studies (*.json)",
    )
    if not name:
        return
    doc = load_json_file(name)
    if isinstance(doc, dict) and "tasks" in doc:
        saved = Study.load(name)
        task = saved.tasks.get("duty_envelope")
        if not task:
            raise InputValidationError(
                tr("이 연구에 운전 영역 시험 기록이 없습니다.", "The selected study contains no duty evidence.")
            )
        doc = export_evidence(task["input"])
    _set(page, merge_evidence(_body(page), doc), calculate=True)


def export_bundle(page):
    from ...studies.duty_workflow import save_library

    body = _body(page)
    if not body.get("evidence", {}).get("captures"):
        raise InputValidationError(
            tr(
                "인계할 원본 시험 기록을 먼저 등록하세요.",
                "Register the original acquisition before handing it over.",
            )
        )
    name, _ = QFileDialog.getSaveFileName(
        page,
        tr("시험 원본과 적용 조건 인계", "Export acquisitions and applicability"),
        "duty-evidence.json",
        "JSON (*.json)",
    )
    if name:
        save_library(body, name)
        page.next_action.setText(tr("시험 기록 저장 · ", "Evidence saved · ") + name)


def selected_action(page, action):
    from . import duty_selection

    view = page.duty_view
    if action == "repairs":
        view.show_section("repairs")
        return
    if action in ("tests", "questions"):
        design = view.design_id()
        view.show_section("test_plan" if action == "tests" else "test_questions")
        view.select_design(design)
        return
    if action == "witness":
        row = view.entry()
        if row:
            witness = duty_selection.first_witness(row[1])
            if witness:
                section, key = witness
                view.show_section(section)
                view.select_point(section, key, row[2])
        return
    if action in ("search", "plan"):
        return edit(page, focus=action)
    if action == "card":
        from ...mathworks.fault_link import save_new_json

        entry = view.entry()
        run = current(page.study, "duty_envelope")
        if not entry or view.section.currentData() != "test_plan":
            raise InputValidationError(
                tr("저장할 시험 카드를 선택하세요.", "Select the acquisition card to export.")
            )
        name, _ = QFileDialog.getSaveFileName(
            page,
            tr("시편별 시험 카드 저장", "Save specimen test card"),
            "bench-acquisition.json",
            "JSON (*.json)",
        )
        if name:
            save_new_json(
                {
                    "schema": "twb-duty-bench-card/1",
                    "source_run": run["id"],
                    "card": entry[1],
                    "budget": run["result"]["test_plan"]["budget"],
                    "capture_template": _capture(page),
                },
                name,
            )
            page.next_action.setText(tr("시험 카드 저장 · ", "Test card saved · ") + name)
        return
    if action == "open_fork":
        return page.request_open(view.fork_path)
    if action == "fork":
        current(page.study, "duty_envelope")
        entry = view.entry()
        if not entry or view.section.currentData() != "repairs":
            raise InputValidationError(tr("계산된 변경안을 선택하세요.", "Select an evaluated change."))
        return derive_copy(page, option_id=entry[1]["id"])


def derive_copy(page, *, option_id=None):
    from ...studies.duty_workflow import fork_repair, revalidate
    from . import study_open

    title = (
        tr("변경안의 검증 연구를 새 파일로 저장", "Save the evaluated change as a new study")
        if option_id
        else tr("원 RFQ부터 재검증할 연구를 새 파일로 저장", "Save a new study revalidated from the source RFQ")
    )
    default_name = "design-change.twb-study.json" if option_id else "revalidated-duty.twb-study.json"
    name, _ = QFileDialog.getSaveFileName(page, title, default_name, "Study (*.json)")
    if not name:
        return
    source = page.study.to_dict()
    # Runs and projects are immutable. Copy the small editable leaves before dispatch to the worker.
    source = {
        **source,
        "tasks": copy.deepcopy(source["tasks"]),
        "choices": list(source["choices"]),
        "runs": list(source["runs"]),
        "projects": dict(source["projects"]),
    }
    probe = study_open.stamp(page)

    def compute(progress):
        progress(0.03, tr("원 실행과 변경 근거 확인", "Verify the source run and change"))
        snapshot = Study.from_dict(source)
        if option_id:
            child = fork_repair(snapshot, option_id)
            progress(0.45, tr("변경안에 전체 요구 재계산", "Re-evaluate all duties on the changed design"))
            fresh = child.run("duty_envelope")
        else:
            progress(
                0.12, tr("연결한 원 RFQ와 설계·운전 조건 재계산", "Re-evaluate the source RFQ, design and duties")
            )
            child = revalidate(snapshot)
            fresh = child.latest("duty_envelope")
        progress(0.95, tr("별도 연구 저장", "Save the separate study"))
        child.save(name, create=True)
        return fresh["id"]

    def ready(run_id):
        if study_open.stamp(page) == probe:
            if option_id:
                page.duty_view.fork_path = name
                page.duty_view.inspect()
            else:
                page._derived_duty = (page.study, page._generation, name)
                page.refresh()
            page.next_action.setText(
                tr("새 재검증 연구 저장 · ", "Revalidated study saved · ") + f"{name} · {run_id[:12]}"
            )

    page.win.runner.run("duty_fork", title, compute, ready, on_error=lambda message, _: page.show_error(message))
