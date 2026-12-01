"""Real asynchronous desktop paths for a customer hold, selected product, trace upload and handover."""

import copy
import hashlib
import json
import os
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QFileDialog

from traction_workbench.desktop import theme
from traction_workbench.desktop.main_window import MainWindow
from traction_workbench.desktop.pages import duty_plot
from traction_workbench.desktop.pages.decision_inputs import DecisionInputs
from traction_workbench.desktop.pages.duty_inputs import DutyInputs, QueryInputs, DesignPair
from traction_workbench.desktop.pages.study_plot import columns
from traction_workbench.studies.duty_evidence import example as synthetic_capture
from traction_workbench.studies.workbook import Study


@pytest.fixture(scope="module")
def app():
    q = QApplication.instance() or QApplication([])
    q.setProperty("twb_selftest", True)
    theme.apply(q, "light")
    yield q


@pytest.fixture
def desk(app):
    win = MainWindow()
    # Other desktop self-tests can leave the class in synchronous mode. Exercise this window's real worker.
    win.runner.synchronous = False
    win.resize(1320, 860)
    win.show()
    win.show_page("study")
    app.processEvents()
    assert not win.runner.synchronous
    yield win, win.pages["study"]
    win.close()
    app.processEvents()


def settle(app, win):
    ticks = []
    timer = QTimer(interval=10)
    timer.timeout.connect(lambda: ticks.append(time.monotonic()))
    timer.start()
    began = time.monotonic()
    while win.runner.running() and time.monotonic() - began < 120:
        app.processEvents()
        time.sleep(0.003)
    app.processEvents()
    timer.stop()
    assert not win.runner.running()
    return ticks


def operate(app, cls, edit, action):
    results = []

    def accept():
        dialog = app.activeModalWidget()
        try:
            assert isinstance(dialog, cls), type(dialog)
            edit(dialog)
            dialog.buttons.button(QDialogButtonBox.Ok).click()
            assert not dialog.isVisible(), dialog.error.text()
            results.append(True)
        except BaseException as exc:
            results.append(exc)
            if dialog:
                dialog.reject()

    QTimer.singleShot(30, accept)
    action()
    assert results
    if results[0] is not True:
        raise results[0]


def shot(widget, name):
    folder = os.environ.get("TWB_DUTY_DESKTOP_EVIDENCE")
    if folder:
        target = Path(folder)
        target.mkdir(exist_ok=True, parents=True)
        QApplication.processEvents()
        assert widget.grab().save(str(target / name))


def example(app, win, p):
    p.select_kind("duty_envelope")
    p.example_btn.click()
    p.run_btn.click()
    assert settle(app, win)
    source = p.study.latest("duty_envelope")
    assert source and not p.study.impact(source), p.next_action.text()
    return source


def test_customer_hold_chart_boundary_and_reopen(app, desk, tmp_path):
    win, p = desk
    run = example(app, win, p)
    v = p.duty_view
    assert v.section.currentData() == "decision" and v.model.rowCount() == 3
    assert v.design_id() == p.target.currentData() == "C30"
    assert run["result"]["decision"]["recommendation"]["status"] == "MODEL_SHORTLIST"
    assert "C30" in p.headline.text() and (
        "실측 미확정" in p.headline.text() or "Physical fit unresolved" in p.headline.text()
    )
    shot(win, "13-joint-product-decision.png")
    v.show_section("queries")
    entries = {name: r for _, _, name, r in v.model.rows}
    assert {name: r["status"] for name, r in entries.items()} == {
        "C140": "FAIL",
        "C30": "PASS",
        "C30 · 155 A": "FAIL",
    }
    assert all(r["evidence"]["status"] == "UNKNOWN" for r in entries.values())
    assert v.select_point("queries", "고객 요구 · 35초 반복", "C30")
    assert "35 s" in v.detail.toPlainText() and p.target.currentData() == "C30"
    shot(win, "01-customer-35s.png")

    def edit_conditions(d):
        assert len(d.body["designs"]) == 3 and d.profiles.rowCount() == 3
        d.profiles.item(0, 4).setText("70")
        d.controls.item(2, 2).setText("156")
        shot(d, "02-operating-inputs.png")

    operate(app, DutyInputs, edit_conditions, p.quick.click)
    updated = p.study.tasks["duty_envelope"]["input"]
    assert updated["profiles"][0]["coolant_C"] == 70
    assert updated["designs"][2]["control"]["current_limit_A_peak"] == 156
    assert p.study.impact(run)

    def add_query(d):
        d.existing.setCurrentIndex(0)
        d.fields["id"].setText("customer-34.75")
        d.fields["load_s"].setText("34.75")
        shot(d, "03-exact-customer-query.png")

    operate(app, QueryInputs, add_query, p.secondary.click)
    settle(app, win)
    run = p.study.latest("duty_envelope")
    assert run["result"]["queries"][-1]["id"] == "customer-34.75"
    assert v.select_point("queries", "customer-34.75", "C30")
    v.show_plot.click()
    app.processEvents()
    assert p.tabs.currentWidget() is p.graph_page and p.graph_metric.currentData() == "duration"
    chosen = duty_plot.selection(v)
    data = columns(run, "duration", chosen)
    assert set(data["source_type"]) >= {"boundary_sample", "customer_query", "display_sample"}
    assert set(data["run_id"]) == {run["id"]} and 34.75 in data["load_s"]
    assert all(x in ("PASS", "FAIL", "UNKNOWN") for x in data["model_status"])
    assert "plot error" not in " ".join(t.get_text() for ax in p.chart.figure.axes for t in ax.texts)
    shot(win, "04-evaluated-duration-samples.png")
    p._inspect_plot(34.75, 1.0)
    assert "34.75 s" in p.graph_note.text() and p.duty_view.design_id() == "C30"
    p._inspect_plot(33.0, 0.51)
    assert "추가 검증" in p.graph_note.text() or "Intervening" in p.graph_note.text()
    p.tabs.setCurrentIndex(0)
    v.section.setCurrentIndex(v.section.findData("boundaries"))
    assert v.model.rowCount() == len(run["result"]["boundaries"])
    edge = next(b for b in run["result"]["boundaries"] if b["transitions"])
    assert v.select_point("boundaries", edge["profile_id"], edge["design_id"], edge["transitions"][0]["low_s"])
    assert v.condition()["load_s"] == edge["transitions"][0]["low_s"]
    shot(win, "05-duration-brackets.png")
    v.section.setCurrentIndex(v.section.findData("next_tests"))
    assert v.condition() and v.model.rowCount()
    shot(win, "06-next-acquisition.png")
    v.section.setCurrentIndex(v.section.findData("comparisons"))
    assert v.model.rowCount() == 2
    target = tmp_path / "comparison.twb-study.json"
    assert p.save_study(target)
    assert p.export_report(str(tmp_path / "comparison.html")) and p.export_report(
        str(tmp_path / "comparison.csv")
    )
    assert "customer-34.75" in (tmp_path / "comparison.html").read_text()
    p.request_open(str(target))
    settle(app, win)
    assert p.study.latest("duty_envelope")["id"] == run["id"] and p.duty_view.model.rowCount() > 0
    assert Study.load(target).runs[-1]["result"]["boundaries"] == run["result"]["boundaries"]


def test_csv_reuse_component_handover_and_source_identity(app, desk, tmp_path, monkeypatch):
    win, p = desk
    run = example(app, win, p)
    v = p.duty_view
    assert v.select_point("queries", "고객 요구 · 35초 반복", "C30")
    design = next(d for d in run["result"]["designs"] if d["id"] == "C30")
    record = synthetic_capture(
        design["design_key"], v.condition(), identity=design["identity"], port=design["port"]
    )["captures"][0]
    raw = b"\xef\xbb\xbf" + record.pop("samples_csv").replace("\n", "\r\n").encode("utf-8")
    wave = tmp_path / "acquisition.csv"
    wave.write_bytes(raw)
    meta = tmp_path / "capture-metadata.json"
    meta.write_text(json.dumps(record, ensure_ascii=False))
    library = tmp_path / "shared-library.json"
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileName",
        lambda _p, _title, _start, rule: (str(wave if "*.csv" in rule else meta), rule),
    )

    def metadata(d):
        assert d.body["design_key"] == design["design_key"] and d.body["identity"] == design["identity"]
        d.tree.setCurrentItem(d.items[()])
        d.import_btn.click()
        assert d.body["origin"] == "synthetic"
        shot(d, "07-register-acquisition.png")

    operate(app, DecisionInputs, metadata, p.duty_menu.actions()[0].trigger)
    settle(app, win)
    run = p.study.latest("duty_envelope")
    captures = p.study.tasks["duty_envelope"]["input"]["evidence"]["captures"]
    assert len(captures) == 1 and hashlib.sha256(raw).hexdigest() in json.dumps(captures[0])
    result = next(r for r in run["result"]["queries"][0]["results"] if r["design_id"] == "C30")
    assert result["evidence"]["observed_status"] == "PASS" and result["evidence"]["status"] == "UNKNOWN"
    assert v.select_point("queries", "고객 요구 · 35초 반복", "C30")
    shot(win, "08-observed-vs-measured.png")
    assert "합성" in v.model.data(v.model.index(v.table.currentIndex().row(), 4))
    v.show_plot.click()
    app.processEvents()
    channel = "trace/0/temperature"
    assert p.graph_metric.findData(channel) >= 0
    p.graph_metric.setCurrentIndex(p.graph_metric.findData(channel))
    app.processEvents()
    acquired = p.chart._csv()
    assert set(acquired["raw_sha256"]) == {hashlib.sha256(raw).hexdigest()}
    assert len(acquired["t_s"]) == len(raw.splitlines()) - 1 and acquired["t_s"][0] == 0
    p._inspect_plot(0, 65)
    assert record["id"] in p.graph_note.text() and "°C" in p.graph_note.text()
    shot(win, "10-original-temperature-series.png")
    p.graph_metric.setCurrentIndex(p.graph_metric.findData("duration_observed"))
    app.processEvents()
    plotted = duty_plot.points(run, "duration_observed", duty_plot.selection(v))
    assert any(pt["design_id"] == "C30" and pt["load_s"] == 35 and pt["mark"] == "PASS" for pt in plotted)
    assert all(
        pt["mark"] == "UNKNOWN" for pt in duty_plot.points(run, "duration_physical", duty_plot.selection(v))
    )
    shot(win, "11-observed-duration.png")
    p.tabs.setCurrentIndex(0)
    v.section.setCurrentIndex(v.section.findData("boundaries"))
    assert v.select_point("boundaries", "6회 반복", "C30")
    edge = v.entry()[1]
    assert edge["observed"]["longest_sampled_pass_s"] == 35
    assert edge["physical"]["longest_sampled_pass_s"] is None
    shot(win, "12-model-observed-physical-boundaries.png")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(library), "JSON"))
    p.duty_menu.actions()[3].trigger()
    assert library.exists()
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(library), "JSON"))
    p.duty_menu.actions()[2].trigger()
    settle(app, win)
    assert len(p.study.tasks["duty_envelope"]["input"]["evidence"]["captures"]) == 1
    p.select_kind("inverse_design")
    p.example_btn.click()
    p.run_btn.click()
    settle(app, win)
    inverse = p.study.latest("inverse_design")
    first = p.target.currentData()
    second = next(d["id"] for d in inverse["result"]["candidates"] if d["id"] != first)

    def choose(d):
        assert d.reference == first
        d.alternative.setCurrentIndex(d.alternative.findData(second))
        shot(d, "09-choose-product-pair.png")

    operate(app, DesignPair, choose, p.transfer.click)
    case = p.study.tasks["duty_envelope"]
    assert p.kind == "duty_envelope" and case["sources"] == {"inverse_design": inverse["id"]}
    assert [d["id"] for d in case["input"]["designs"]] == [first, second] and len(
        case["input"]["evidence"]["captures"]
    ) == 1
    p.run_btn.click()
    settle(app, win)
    fresh = p.study.latest("duty_envelope")
    assert fresh["task"]["sources"]["inverse_design"] == inverse["id"]
    # Signed output port and the same assembly, control and operating condition admit a shared load prefix.
    # The new RFQ declares no tracking tolerances, so even this identified trace cannot approve the new duty.
    matched_durations = []
    for cell in fresh["result"]["cells"]:
        for entry in cell["results"]:
            evidence = entry["evidence"]
            assert evidence["observed_status"] == evidence["status"] == "UNKNOWN"
            same_request = (entry["design_key"] == design["design_key"] and
                            all(cell["condition"][k] == record["condition"][k]
                                for k in ("speed_rpm", "torque_Nm", "dc_V", "coolant_C", "oil_C", "initial")))
            assert evidence["matched_ids"] == ([record["id"]] if same_request else [])
            if same_request:
                shared = evidence["records"][0]["shared_profile_s"]
                assert shared == min(cell["load_s"], record["condition"]["load_s"])
                matched_durations.append(shared)
    assert 30 in matched_durations and any(
        entry["design_key"] != design["design_key"] for entry in fresh["result"]["designs"]
    )
    saved = tmp_path / "linked.twb-study.json"
    assert p.save_study(saved) and Study.load(saved).latest("duty_envelope")["id"] == fresh["id"]
    folder = os.environ.get("TWB_DUTY_DESKTOP_EVIDENCE")
    if folder:
        from PySide6 import __version__ as qt_binding

        receipt = {
            "environment": run["environment"],
            "qt_binding": qt_binding,
            "normal_async": not win.runner.synchronous,
            "acquisition_run_id": run["id"],
            "rfq_handover_run_id": fresh["id"],
            "new_rfq_source_run": inverse["id"],
            "component_ids": [first, second],
            "test_origin": record["origin"],
            "exact_csv_sha256": hashlib.sha256(raw).hexdigest(),
            "captured_samples": len(acquired["t_s"]),
            "measured_status": result["evidence"]["status"],
            "observed_status": result["evidence"]["observed_status"],
            "model_status": result["status"],
            "envelope_duration_s": {
                "model": edge["longest_sampled_pass_s"],
                "observed": edge["observed"]["longest_sampled_pass_s"],
                "physical": edge["physical"]["longest_sampled_pass_s"],
            },
            "scope": "Synthetic source, offscreen desktop, actual saved CSV and waveform model; no hardware approval.",
        }
        (Path(folder) / "qa-receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")


def test_unknown_condition_edit_preserves_missing_data(app, desk):
    win, p = desk
    run = example(app, win, p)
    body = copy.deepcopy(run["task"]["input"])
    body["profiles"][0]["oil_C"] = None
    body["queries"][0]["torque_Nm"] = None
    d = DutyInputs(p, body)
    d.read()
    assert d.body["profiles"][0]["oil_C"] is None
    d.controls.item(0, 4).setText("customer test article rev B")
    d.controls.item(0, 1).setText("controller firmware rev C")
    d.controls.item(0, 2).setText("0")
    d.read()
    assert d.body["designs"][0]["revision"] == "customer test article rev B"
    assert d.body["designs"][0]["control"]["revision"] == "controller firmware rev C"
    assert d.body["designs"][0]["control"]["current_limit_A_peak"] == 0
    pair = DesignPair(p, "A", ["A"])
    pair.limit.setText("0")
    pair.read()
    assert pair.cap == 0
    q = QueryInputs(p, body)
    q.read()
    assert q.entry["torque_Nm"] is None
    p.set_input("duty_envelope", body)
    p.run_btn.click()
    settle(app, win)
    run = p.study.latest("duty_envelope")
    assert all(r["status"] == "UNKNOWN" for r in run["result"]["queries"][0]["results"])
    assert p.duty_view.section.currentData() == "decision" and run["result"]["decision"]["model_fit_ids"] == []
    p.duty_view.show_section("queries")
    assert p.duty_view.model.data(p.duty_view.model.index(0, 8)) == "—"
    assert not duty_plot.points(run, "model", ("queries", 0, "C140"))


def test_large_result_grid_uses_virtual_rows_and_retains_sample_identity(app, desk):
    win, p = desk
    run = example(app, win, p)
    from traction_workbench.desktop.pages.duty_view import DutyView

    # A rendering-only scale test populated with independent row IDs and the original physical witnesses.
    count = 1365
    base = run["result"]["cells"][0]
    displayed = {
        **run,
        "result": {
            **run["result"],
            "queries": [],
            "cells": [{**base, "profile_id": f"SCALE-{i:04}"} for i in range(count)],
        },
    }
    view = DutyView()
    view.resize(730, 480)
    view.show()
    began = time.monotonic()
    view.set_run(displayed, "C30")
    view.show_section("cells")
    app.processEvents()
    elapsed = time.monotonic() - began
    assert view.model.rowCount() == 4095
    assert view.table.indexWidget(view.model.index(4094, 0)) is None
    view.filter.setText("SCALE-1364")
    assert view.model.rowCount() == 3 and view.select_point("cells", "SCALE-1364", "C30")
    assert view.entry()[1]["profile_id"] == "SCALE-1364"
    folder = os.environ.get("TWB_DUTY_DESKTOP_EVIDENCE")
    if folder:
        (Path(folder) / "grid-render.json").write_text(
            json.dumps(
                {
                    "scope": "Qt rendering only; the source operating result is repeated under unique UI row IDs",
                    "design_rows": 4095,
                    "elapsed_s": elapsed,
                    "widget_width_px": view.width(),
                    "filtered_rows": view.model.rowCount(),
                },
                indent=2,
            )
        )
    view.close()


def duty_action(v, key):
    return next(b for b in v.actions if b.property("dutyAction") == key and not b.isHidden())


def test_joint_decision_repair_is_recomputed_and_saved_as_a_separate_study(app, desk, tmp_path, monkeypatch):
    win, p = desk
    p.select_kind("duty_envelope")
    p.charge_example.click()
    p.run_btn.click()
    settle(app, win)
    v = p.duty_view
    original = p.study.latest("duty_envelope")
    assert (
        v.section.currentData() == "decision" and original["result"]["decision"]["status"] == "NO_FEASIBLE_MODEL"
    )
    assert original["result"]["decision"]["model_fit_ids"] == []
    target = original["result"]["repairs"]["design_id"]
    v.select_design(target)
    duty_action(v, "witness").click()
    assert v.section.currentData() == "queries" and v.design_id() == target and v.entry()[3]["status"] == "FAIL"
    assert "155" in v.detail.toPlainText()
    v.show_section("decision")
    v.select_design(target)
    duty_action(v, "repairs").click()
    option = v.entry()[1]
    assert option["change"]["from"] == 155
    expected_peak = max(q["metrics"]["current_peak_A"] for q in option["after"]["queries"])
    # The supported 5 A grid must clear the higher of both independent demand currents.
    import math

    assert option["change"]["to"] == math.ceil(expected_peak / 5) * 5 == 235
    assert {q["status"] for q in option["after"]["queries"]} == {"PASS"}
    assert "235" in v.detail.toPlainText()
    shot(win, "14-recomputed-control-change.png")
    parent_file = tmp_path / "origin.twb-study.json"
    assert p.save_study(parent_file)
    original_bytes = parent_file.read_bytes()
    child_file = tmp_path / "validated-child.twb-study.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(child_file), "JSON"))
    duty_action(v, "fork").click()
    assert settle(app, win)
    assert p.file_path == str(parent_file) and p.study.latest("duty_envelope")["id"] == original["id"]
    assert child_file.is_file(), p.next_action.text()
    derived = Study.load(child_file)
    child = derived.latest("duty_envelope")
    assert child["id"] != original["id"] and option["target_id"] in child["result"]["decision"]["model_fit_ids"]
    assert child["result"]["decision"]["physical_fit_ids"] == []
    assert parent_file.read_bytes() == original_bytes
    duty_action(v, "open_fork").click()
    settle(app, win)
    assert p.file_path == str(child_file) and p.target.currentData() == option["target_id"]
    p.disposition.setCurrentIndex(p.disposition.findData("adopt"))
    p.reason.setText("두 요구의 모델 충족을 확인해 제어 검토안으로 채택. 동일 시편 실측 필요.")
    p.record_btn.click()
    assert p.study.current_choices(child["id"])[option["target_id"]]["action"] == "adopt"
    assert p.save_study(child_file)
    assert p.export_report(str(tmp_path / "design-choice.html"))
    assert "동일 시편 실측 필요" in (tmp_path / "design-choice.html").read_text()
    brief = tmp_path / "current-decision.html"

    def choose_brief(_owner, _title, _name, filters):
        options = filters.split(";;")
        assert len(options) == 3 and options[0].endswith("(*.html)") and options[2].endswith("(*.csv)")
        return str(brief), next(f for f in options if "인쇄" in f or "printable" in f)

    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose_brief)
    assert p.export_report()
    assert child["id"] in brief.read_text() and "동일 시편 실측 필요" in brief.read_text()
    p.tabs.setCurrentIndex(2)
    p.history.selectRow(next(i for i, run in enumerate(p._history) if run["id"] == original["id"]))
    prior = tmp_path / "prior-decision.html"
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        lambda _w, _t, _p, filters: (
            str(prior),
            next(f for f in filters.split(";;") if "이력의" in f or "historic" in f),
        ),
    )
    assert p.export_report() and original["id"] in prior.read_text() and child["id"] not in prior.read_text()
    reopened = Study.load(child_file)
    assert (
        len(reopened.current_choices(child["id"])) == 1
        and reopened.impact(reopened.latest("duty_envelope")) == []
    )


def test_native_search_bounds_and_real_bench_card_assignment(app, desk, tmp_path, monkeypatch):
    win, p = desk
    real = example(app, win, p)
    v = p.duty_view
    v.select_design("C30 · 155 A")

    def range_editor(d):
        assert d.focus == "search" and d.search.design.currentData() == "C30 · 155 A"
        enabled, fields = d.search.fields["current_A_peak"]
        enabled.setChecked(True)
        for key, value in (
            ("min", "160"),
            ("max", "175"),
            ("step", "5"),
            ("basis", "합성 캘리브레이션, 검토 가능한 제어 설정"),
        ):
            fields[key].setText(value)
        d.search.revision.setText("SW-TEST-A")

    operate(app, DutyInputs, range_editor, duty_action(v, "search").click)
    settle(app, win)
    revised = p.study.latest("duty_envelope")
    assert not p.study.impact(revised) and revised["id"] != real["id"]
    assert v.section.currentData() == "repairs" and v.entry()[1]["change"]["to"] == 170
    assert revised["task"]["input"]["repair_policy"]["current_A_peak"]["revision"] == "SW-TEST-A"
    v.show_section("decision")
    v.select_design("C30")
    duty_action(v, "tests").click()

    def bench_editor(d):
        fields = d.planning.inputs
        for k, value in (
            ("budget_min", "12"),
            ("setup_min", "2"),
            ("overhead_min_per_run", "2"),
            ("changeover_min", "1"),
            ("overhead_basis", "검산용 합성 시험 시간"),
            ("card_limit", "2"),
        ):
            fields[k].setText(value)
        for i in range(d.planning.articles.rowCount()):
            name = d.planning.articles.item(i, 0).text()
            d.planning.articles.item(i, 1).setText("PL-ARTICLE-" + name)
        for i in range(3):
            d.planning.resources.cellWidget(i, 1).setCurrentIndex(1)
            d.planning.resources.item(i, 2).setText("합성 가용성 검증")

    operate(app, DutyInputs, bench_editor, duty_action(v, "plan").click)
    settle(app, win)
    run = p.study.latest("duty_envelope")
    plan = run["result"]["test_plan"]
    assert v.section.currentData() == "test_plan" and 0 < len(plan["cards"]) <= 2
    assert plan["budget"]["estimated_min"] <= 12 and plan["budget"]["remaining_min"] >= 0
    card = v.entry()[1]
    assert card["specimen_id"].startswith("PL-ARTICLE") and card["query_ids"]
    shot(win, "15-physical-bench-budget.png")
    export = tmp_path / "assigned-bench.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(export), "JSON"))
    duty_action(v, "card").click()
    doc = json.loads(export.read_text())
    assert doc["source_run"] == run["id"] and doc["card"] == card
    assert (
        doc["capture_template"]["unit_id"] == card["specimen_id"]
        and doc["capture_template"]["condition"] == card["condition"]
    )
    duty_action(v, "questions").click()
    assert all(row[1]["query_ids"] for row in v.model.rows)
    v.question_scope.setCurrentIndex(v.question_scope.findData("deferred"))
    assert v.model.rowCount() and all(row[1]["card_id"] is None for row in v.model.rows)
    assert run["result"]["decision"]["physical_fit_ids"] == []


def test_linked_older_study_revalidates_in_a_new_file_and_protects_changed_rfq(app, desk, tmp_path, monkeypatch):
    from traction_workbench.studies import duty_workflow, inverse_design, workbook
    from traction_workbench.project import builtin_project

    win, p = desk
    historical = os.environ.get("TWB_PL_ARCHIVE")
    archive_path = tmp_path / "old-linked-study.json"
    if historical:
        archive_path.write_bytes(Path(historical).read_bytes())
    else:
        saved = Study(builtin_project())
        example = inverse_design.example()
        stamped = {**workbook.runtime(), "software": "older-ui-acceptance-fixture"}
        with monkeypatch.context() as patch:
            patch.setattr(workbook, "runtime", lambda: stamped)
            saved.set_task("inverse_design", example)
            parent = saved.run("inverse_design")
            body = duty_workflow.from_inverse(example, "M140 / I280 / G9 / C140", "M140 / I280 / G9 / C30")
            saved.set_task("duty_envelope", body, sources={"inverse_design": parent["id"]})
            saved.run("duty_envelope")
            saved.save(archive_path)
    original_bytes = archive_path.read_bytes()
    win.open_file(str(archive_path))
    settle(app, win)
    assert p.file_path == str(archive_path) and p._stale_duty_sources and p.run_btn.isEnabled()
    assert "RFQ" in p.run_btn.text()
    old = p.study.latest("duty_envelope")
    old_inverse = p.study.latest("inverse_design")
    if "decision" not in old["result"]:
        assert p.duty_view.section.currentData() in ("cells", "queries")
    fresh_file = tmp_path / "revalidated-study.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(fresh_file), "JSON"))
    p.run_btn.click()
    assert settle(app, win)
    assert p.file_path == str(archive_path) and fresh_file.is_file(), p.next_action.text()
    assert p.transfer.isEnabled() and p.transfer.isVisible() and archive_path.read_bytes() == original_bytes
    p.transfer.click()
    settle(app, win)
    fresh = p.study.latest("duty_envelope")
    parent = p.study.latest("inverse_design")
    assert p.file_path == str(fresh_file) and fresh["id"] != old["id"] and parent["id"] != old_inverse["id"]
    assert not p.study.impact(fresh) and p.duty_view.section.currentData() == "decision"
    assert (
        old["id"] in {r["id"] for r in p.study.runs}
        and fresh["task"]["sources"]["inverse_design"] == parent["id"]
    )
    shot(win, "16-revalidated-linked-study.png")
    # An edited customer contract requires new selection; a copied old approval must never appear.
    win.open_file(str(archive_path))
    settle(app, win)
    p.study.tasks["inverse_design"]["input"]["offer"]["revision"] = "DIFFERENT-CUSTOMER-REV"
    p.input_changed()
    assert p._stale_duty_sources
    bad_file = tmp_path / "must-not-exist.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(bad_file), "JSON"))
    p.run_btn.click()
    settle(app, win)
    assert not bad_file.exists() and p.study.latest("duty_envelope")["id"] == old["id"]
    assert "카탈로그" in p.next_action.text() or "RFQ" in p.next_action.text()
    assert archive_path.read_bytes() == original_bytes


def test_repair_keeps_unproven_original_customer_clause_visible_in_first_rows(app, desk):
    from traction_workbench.studies import inverse_design, duty_workflow

    win, p = desk
    rfq = inverse_design.example()
    original_line = next(line for line in rfq["offer"]["lines"] if line["id"] == "HIGH")
    original_line["open_clauses"] = ["250000 start-stop cycles; gear whine <= 68 dBA at 0.5 m."]
    p.study.set_task("inverse_design", rfq)
    parent = p.study.run("inverse_design")
    hot, cooled = "M140 / I280 / G9 / C140", "M140 / I280 / G9 / C30"
    body = duty_workflow.from_inverse(rfq, hot, cooled)
    body["repair_policy"] = {"design_id": hot, "cooling_from": [cooled]}
    p.set_input("duty_envelope", body, sources={"inverse_design": parent["id"]})
    p.run_btn.click()
    settle(app, win)
    v = p.duty_view
    assert v.section.currentData() == "decision"
    v.select_design(cooled)
    duty_action(v, "witness").click()
    assert (
        v.section.currentData() == "source_rows"
        and v.entry()[1]["line_id"] == "HIGH"
        and "68 dBA" in v.detail.toPlainText()
    )
    v.show_section("decision")
    v.select_design(hot)
    duty_action(v, "repairs").click()
    option = v.entry()[1]
    assert option["after"]["status"] == "PASS" and option["after"]["joint_status"] == "UNKNOWN"
    assert "C140 → C30" in p.headline.text() and ("미확정" in p.headline.text() or "Unknown" in p.headline.text())
    lines = v.detail.toPlainText().splitlines()
    assert "250000" in lines[1] and "68 dBA" in lines[1] and "125" in lines[2]
    assert "donor_id" not in v.detail.toPlainText() and "source_card" not in v.detail.toPlainText()
    shot(win, "17-protected-source-repair.png")


def test_revised_rfq_handover_retains_repeat_query_and_raw_trial(app, desk, tmp_path):
    from traction_workbench.studies.duty_workflow import export_evidence
    from traction_workbench.studies import duty_evidence

    win, p = desk
    hot, cool = "M140 / I280 / G9 / C140", "M140 / I280 / G9 / C30"

    def transfer():
        p.target.setCurrentIndex(p.target.findData(hot))

        def pick(dialog):
            dialog.alternative.setCurrentIndex(dialog.alternative.findData(cool))

        operate(app, DesignPair, pick, p.transfer.click)
        assert p.kind == "duty_envelope"

    p.select_kind("inverse_design")
    p.example_btn.click()
    p.run_btn.click()
    settle(app, win)
    transfer()
    p.run_btn.click()
    settle(app, win)

    def add_repeat(dialog):
        dialog.existing.setCurrentIndex(1)
        for key, value in [
            ("id", "REPEAT"),
            ("speed_rpm", "260"),
            ("rest_s", "5"),
            ("load_s", "35"),
            ("cycles", "6"),
        ]:
            dialog.fields[key].setText(value)

    operate(app, QueryInputs, add_repeat, p.secondary.click)
    settle(app, win)
    original = p.study.latest("duty_envelope")
    query = next(q for q in original["result"]["queries"] if q["id"] == "REPEAT")
    info = next(d for d in original["result"]["designs"] if d["id"] == cool)
    raw = duty_evidence.example(
        info["design_key"], query["condition"], identity=info["identity"], port=info["port"]
    )
    body = copy.deepcopy(original["task"]["input"])
    body["evidence"] = raw
    body["acceptance"] = duty_evidence.example_acceptance(info["port"])
    p.set_input("duty_envelope", body, sources=original["task"]["sources"])
    p.run_btn.click()
    settle(app, win)
    preserved = export_evidence(p.study.tasks["duty_envelope"]["input"])
    capture_id = raw["captures"][0]["id"]
    assert p.duty_view.select_point("queries", "REPEAT", cool)
    prior = p.duty_view.entry()[3]["evidence"]
    assert prior["matched_ids"] == [capture_id] and prior["observed_status"] == "PASS" and prior["status"] == "UNKNOWN"
    latest = p.study.latest("duty_envelope")["id"]
    parent = copy.deepcopy(p.study.tasks["inverse_design"]["input"])
    parent["offer"]["revision"] = "B"
    low = next(line for line in parent["offer"]["lines"] if line["id"] == "LOW")
    assert low["duration_s"] == 30 and "30 s" in low["text"]
    low.update(duration_s=28, text=low["text"].replace("30 s", "28 s"), evidence_ref="DEMO-INVERSE / B / LOW")
    p.set_input("inverse_design", parent)
    p.run_btn.click()
    settle(app, win)
    new_source = p.study.latest("inverse_design")["id"]
    transfer()
    assert "REPEAT" in p.next_action.text()
    task = p.study.tasks["duty_envelope"]
    questions = {q["id"]: q for q in task["input"]["queries"]}
    assert questions["LOW"]["load_s"] == 28 and questions["REPEAT"]["load_s"] == 35
    assert task["sources"]["inverse_design"] == new_source and task["input"]["source_rfq"]["revision"] == "B"
    assert [q["from"] for q in task["input"]["source_rfq"]["carried_queries"]] == ["REPEAT"]
    assert set(questions) == {"LOW", "REPEAT"} and export_evidence(task["input"]) == preserved
    assert task["input"]["acceptance"] == {"port": info["port"]}
    p.run_btn.click()
    settle(app, win)
    result = p.study.latest("duty_envelope")
    assert result["id"] != latest and not p.study.impact(result)
    assert result["result"]["decision"]["query_count"] == 2
    assert p.duty_view.select_point("queries", "REPEAT", cool)
    pending = p.duty_view.entry()[3]["evidence"]
    assert pending["matched_ids"] == [capture_id] and pending["observed_status"] == pending["status"] == "UNKNOWN"
    assert any("RFQ 허용대" in reason for reason in pending["records"][0]["issues"])
    # Enter the new revision's independently supplied example tolerances in the normal product inputs.
    bands = {**body["acceptance"], "source": "DEMO-INVERSE / B / acceptance", "speed_rpm": 4.0}

    def edit_bands(dialog):
        assert dialog.body["port"] == info["port"] and dialog.body["speed_rpm"] is None
        for key, value in bands.items():
            dialog.items[key,].setText(1, str(value))

    operate(app, DutyInputs, lambda d: operate(app, DecisionInputs, edit_bands, d.acceptance.click), p.quick.click)
    assert p.study.tasks["duty_envelope"]["input"]["acceptance"] == bands
    p.run_btn.click()
    settle(app, win)
    result = p.study.latest("duty_envelope")
    assert p.duty_view.select_point("queries", "REPEAT", cool)
    verified = p.duty_view.entry()[3]["evidence"]
    assert verified["matched_ids"] == [capture_id] and verified["observed_status"] == "PASS"
    assert verified["status"] == "UNKNOWN" and verified["records"][0]["source_sha256"] == prior["records"][0]["source_sha256"]
    shot(win, "18-revised-rfq-preserves-repeat.png")
    saved = tmp_path / "revised-rfq.twb-study.json"
    assert p.save_study(saved)
    again = Study.load(saved)
    assert (
        again.latest("duty_envelope")["id"] == result["id"]
        and export_evidence(again.tasks["duty_envelope"]["input"]) == preserved
    )
