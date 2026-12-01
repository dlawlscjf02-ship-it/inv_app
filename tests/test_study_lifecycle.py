"""Independent project-switch, real Qt worker and historical file acceptance for W3/W4."""
import copy
import os
import threading
import time
from dataclasses import replace
from pathlib import Path
from zipfile import ZipFile

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QFileDialog

from traction_workbench import api, service
from traction_workbench.desktop import workspace as ws
from traction_workbench.desktop.main_window import MainWindow
from traction_workbench.extensions.faultsim.campaign import load_records
from traction_workbench.i18n import language, set_language
from traction_workbench.project import Project, check_project, diff_projects, load_project, stale_sections


@pytest.fixture
def win():
    import matplotlib
    matplotlib.use("QtAgg")
    app = QApplication.instance() or QApplication([])
    previous_lang = language()
    set_language("ko")
    test_mode = app.property("twb_selftest")
    app.setProperty("twb_selftest", True)  # noninteractive dialogs; the runner below uses the real QThreadPool
    window = MainWindow()
    window.runner.synchronous = False
    window.show()
    app.processEvents()
    yield window
    window.close()
    app.processEvents()
    app.setProperty("twb_selftest", test_mode)
    set_language(previous_lang)


def drain(until, timeout=40):
    end = time.monotonic() + timeout
    while not until():
        QApplication.processEvents()
        if time.monotonic() > end:
            pytest.fail("Qt worker did not reach the expected event")
        time.sleep(0.002)
    QApplication.processEvents()


def test_open_study_from_menu_preserves_unsaved_question_on_cancel(win, tmp_path, monkeypatch):
    from traction_workbench.desktop.pages import study as study_page

    page = win.pages["study"]
    page.select_kind("requirement")
    saved = tmp_path / "previous.twb-study.json"
    assert page.save_study(saved)
    contents = saved.read_bytes()
    assert not page.export_report(saved)
    assert saved.read_bytes() == contents
    page.question.setPlainText("다음 개정에서 방전 한계를 변경하면 어떻게 되는가?")
    monkeypatch.setattr(study_page, "confirm", lambda *args: False)
    win.open_case(str(saved))
    assert page.study.tasks["requirement"]["question"] == page.question.toPlainText()
    assert "방전 한계" in page.question.toPlainText()


def test_project_switch_during_result_delivery_discards_old_run_and_can_save(win, tmp_path):
    """The historical runner labelled this exact decision as having run on AFTER."""
    page = win.pages["decision"]
    case, _ = page._case()
    ready, release = threading.Event(), threading.Event()
    callbacks, outcomes = [], []
    gui_thread = threading.get_ident()
    prior = win.state.project

    def evaluate(progress, data):
        assert threading.get_ident() != gui_thread
        record = service.evaluate_case(data)
        progress.partial({"record": record})
        ready.set()
        assert release.wait(40)
        return {"record": record}

    win.runner.task_finished.connect(lambda key, outcome: outcomes.append(outcome) if key == "decision" else None)
    try:
        win.runner.run("decision", "decision", evaluate, callbacks.append, case, on_partial=callbacks.append)
        assert ready.wait(40)  # partial already in the GUI queue; switch before it can draw
        win.show_page("project")
        win.state.set_project(replace(prior, id="AFTER"))
        assert win.save_workspace(str(tmp_path / "active.twb-workspace.json"))
    finally:
        release.set()
    drain(lambda: not win.runner.busy())
    assert outcomes == ["cancelled"] and not callbacks
    assert not win.usages.get("decision")
    assert ws.load(tmp_path / "active.twb-workspace.json")["project"]["project"]["id"] == "AFTER"
    win.show_page("decision")
    page.run_btn.click()
    drain(lambda: not win.runner.busy())
    assert page.result["record"]["project_context"]["project_id"] == "AFTER"


def test_cancel_edit_replace_and_close_with_late_messages(win, monkeypatch):
    from traction_workbench.desktop.pages import decision as page_module

    page = win.pages["decision"]
    win.show_page("decision")
    original = page_module._evaluate_task
    ready, release = threading.Event(), threading.Event()
    completed = threading.Event()
    started = []

    def delayed(progress, case, curves):
        started.append(case)
        if len(started) == 1:
            progress(0.01, "old progress")
            ready.set()
            try:
                assert release.wait(40)
                raise RuntimeError("error from cancelled run")
            finally:
                completed.set()
        return original(progress, case, curves)

    monkeypatch.setattr(page_module, "_evaluate_task", delayed)
    errors = []
    win.runner.failed.connect(lambda *args: errors.append(args))
    try:
        page.run_btn.click()
        assert ready.wait(40)
        win.cancel_current()
        assert page.run_btn.isEnabled() and not win.page_tasks("decision")
        page.torque.setValue(120.0)
        win.run_current()  # replace a still-running task through the visible page's action
        drain(lambda: page.result is not None and not win.runner.busy())
        assert page.result["record"]["requirement"]["target_Nm"] == 120.0
        assert not completed.is_set()
    finally:
        release.set()
    drain(completed.is_set)
    assert not errors

    # A queued result from an edited form can neither describe the new input nor overwrite the earlier record.
    ready.clear()
    late = []

    def evaluated(progress):
        ready.set()
        return {"record": {"otherwise": "late"}}

    win.runner.run("decision", "queued result", evaluated, late.append)
    assert ready.wait(40)
    page.torque.setValue(125.0)
    drain(lambda: not win.runner.busy())
    assert not late and win.input_changes("decision")
    assert page.result["record"]["requirement"]["target_Nm"] == 120.0

    ready.clear()
    win.runner.run("decision", "while closing", evaluated, late.append)
    assert ready.wait(40)
    win.close()
    drain(lambda: not win.runner.busy())
    assert not late and not errors


def test_files_really_written_by_7556c79_open_restore_and_replay(win, tmp_path, monkeypatch):
    # Four unaltered outputs of the GUI and engine from that historical checkout. See verification/capture_legacy_desktop.py.
    with ZipFile(Path(__file__).parent / "fixtures" / "desktop_7556c79.zip") as archive:
        for filename in ("legacy.twb-workspace.json", "project.json", "scenario.json", "counterexamples.json"):
            (tmp_path / filename).write_bytes(archive.read(filename))
    path = tmp_path / "legacy.twb-workspace.json"
    assert win.open_workspace(str(path))
    original = ws.load(path)
    rebuilt = ws.build(win)
    for key, saved_page in original["pages"].items():
        for group, entries in saved_page.items():
            for field, value in entries.items():
                assert rebuilt["pages"][key][group][field] == value, (key, group, field)
    assert not win.workspace_dirty()
    assert win.state.project.to_dict() == load_project(tmp_path / "project.json").to_dict()
    assert win.pages["decision"]._case()[0]["requirement"]["target"]["value"] == 123.5
    cell = win.pages["requirement_set"].table.item(0, 0)
    assert cell.flags() & Qt.ItemIsEditable and cell.flags() & Qt.ItemIsSelectable
    assert cell.data(Qt.CheckStateRole) is None
    page = win.pages["fault_sim"]
    record = load_records(tmp_path / "counterexamples.json")[0]
    assert record["code"] == {"version": "0.5.0", "commit": "7556c79", "dirty": False}
    assert page.counterexamples == [record]
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(tmp_path / "scenario.json"), ""))
    page._open_scenario()
    assert page.scenario() == record["scenario"]
    replay = api.fault_rerun({"record": record}, win.state.project)
    assert replay["stale_sections"] == [] and replay["reproduced"] and replay["metric_changes"] == {}
    assert {"TSR-03", "TSR-04"} <= set(replay["still_failing"])
    assert record["metrics"]["i_phase_peak_A"] == pytest.approx(933.2019273999069)
    output = tmp_path / "reviewed.twb-workspace.json"
    assert win.save_workspace(str(output))
    assert ws.load(output)["pages"]["fault_sim"]["data"]["counterexamples"] == [record]


def test_candidate_and_verification_selections_round_trip_without_visiting_the_tab(win, tmp_path):
    page = win.pages["fault_sim"]
    for widget in (page.cand_list, page.verif_list):
        item = next(widget.item(i) for i in range(widget.count()) if widget.item(i).checkState() == Qt.Checked)
        item.setCheckState(Qt.Unchecked)
    checked = lambda w: [w.item(i).data(Qt.UserRole) for i in range(w.count()) if w.item(i).checkState() == Qt.Checked]
    selected = page.candidates(), checked(page.verif_list)
    win.show_page("project")
    path = tmp_path / "choices.twb-workspace.json"
    assert win.save_workspace(str(path))
    fresh = MainWindow()
    try:
        assert fresh.open_workspace(str(path))
        reopened = fresh.pages["fault_sim"]
        assert (reopened.candidates(), checked(reopened.verif_list)) == selected
        assert ws.content(ws.build(fresh)) == ws.content(ws.load(path))
    finally:
        fresh.close()


def test_sources_are_scoped_and_missing_sections_are_visible_before_a_run(win):
    base = win.state.project
    prov = dict(base.sections["module"].provenance, revision="reviewed-again")
    edited = base.with_section("module", base.data("module"), prov)
    assert stale_sections(base.usage("module_losses"), edited) == ["module"]
    assert stale_sections(base.usage("decision"), edited) == []
    source_change = diff_projects(base, edited)["changed_sections"]["module"]
    assert source_change["change"] == "provenance" and source_change["paths"][0]["path"] == "provenance.revision"
    assert api.fault_product(edited).project is edited

    doc = base.to_dict()
    del doc["sections"]["module"]
    win.state.set_project(Project.from_dict(doc))
    scope = win.banners["power"]
    assert not scope.isHidden() and "합성 예제 입력" in scope.text()
    assert "합성 예제" not in win.banners["decision"].text()
    seen = win.note_result("module", win.pages["power"].module_body())
    assert seen["input_scope"] == "synthetic_example_prefills" and "MODULE" in seen["fallbacks"]
    assert "MODULE" not in win.note_result("decision", win.state.body()).get("fallbacks", {})

    doc["sections"] = {key: doc["sections"][key] for key in ("drive", "dc_source")}
    consistency = check_project(Project.from_dict(doc))
    assert consistency["status"] == "NOT_CHECKED"
    assert consistency["counts"]["OK"] == 0 and consistency["counts"]["NOT_CHECKED"] > 0
    assert check_project(base)["status"] == "OK"


def test_unrepresentable_fields_survive_resave_and_failed_write_preserves_file(win, tmp_path, monkeypatch):
    path = tmp_path / "work.twb-workspace.json"
    doc = ws.build(win)
    f = doc["pages"]["decision"]["fields"]
    f["retired_input"] = {"t": "num", "v": 4.5}
    f["torque"]["v"] = 1e9
    vdc = f["vdc_kind"]
    vdc["data"] = "unsupported_port_even_with_same_index"
    doc["pages"]["retired_page"] = {"data": {"retained_measurement": [0, 1]}}
    ws.save(doc, path)
    torque = win.pages["decision"].torque
    assert win.open_workspace(str(path)) and torque.value() != 1e9
    default_torque = torque.value()
    torque.setValue(159)
    assert win.save_workspace(str(path))
    after = ws.load(path)
    assert after["pages"]["retired_page"] == doc["pages"]["retired_page"]
    saved = after["pages"]["decision"]["fields"]
    assert saved["retired_input"] == f["retired_input"] and saved["vdc_kind"] == vdc and saved["torque"]["v"] == 159
    torque.setValue(default_torque)
    assert ws.build(win)["pages"]["decision"]["fields"]["torque"]["v"] == default_torque
    original = path.read_bytes()
    def interrupted(*_):
        raise OSError("out of space")

    monkeypatch.setattr(os, "replace", interrupted)
    torque.setValue(160)
    assert not win.save_workspace(str(path))
    assert path.read_bytes() == original and not list(path.parent.glob(".work.*"))


def test_failed_page_restore_leaves_previous_work_in_place(win):
    before = ws.build(win)
    other = copy.deepcopy(before)
    other["project"]["project"]["id"] = "incomplete-switch"
    other["pages"]["fault_sim"]["data"]["counterexamples"] = ["broken record"]
    with pytest.raises(ValueError, match="복원"):
        ws.apply(win, other)
    assert ws.content(ws.build(win)) == ws.content(before)


def test_linked_envelope_uses_recorded_temperature_and_signed_speed(drive, limits):
    import numpy as np
    from traction_workbench.models.components import TemperatureDependence
    from traction_workbench.scenario import Scenario
    from traction_workbench.viz.sweeps import envelope

    law = TemperatureDependence(0.00393, (-40.0, 200.0), "known copper coefficient for this fixture")
    drive = replace(drive, motor=replace(drive.motor, reference_winding_temp_C=20.0, rs_temperature=law))
    hot = Scenario("reverse at hot winding", -4000.0, 600.0, limits, winding_temp_C=120.0)
    env = envelope(drive, limits, 600.0, n=3, directions=(1,), condition=hot)
    assert env["x"][0] == drive.domain.speed_rpm[0] and env["x"][-1] == 0
    assert env["winding_temp_C"] == 120.0
    values = env["max"]
    reference_R = drive.motor.Rs_ohm * (1 + 0.00393 * 100.0)
    copper = 1.5 * reference_R * (values["id_A"]**2 + values["iq_A"]**2)
    observed = np.isfinite(values["Pcu_W"])
    assert observed.any()
    np.testing.assert_allclose(values["Pcu_W"][observed], copper[observed], rtol=1e-12)
    with pytest.raises(ValueError, match="selected condition"):
        envelope(drive, limits, 400.0, n=3, condition=hot)


def test_zero_and_absent_latency_budgets_have_distinct_widget_and_file_meaning(win):
    from traction_workbench.errors import InputValidationError
    page = win.pages["safety"]
    chain = api.example("TIMING", win.state.project)
    page.load_chain({**chain, "fdti_budget_ms": 0, "frti_budget_ms": None})
    body = page._timing_body()
    assert body["fdti_budget_ms"] == 0 and body["frti_budget_ms"] is None
    checks = {r["budget"]: r for r in api.timing(body)["budget_checks"]}
    assert checks["FDTI"]["allocated_s"] == 0 and checks["FDTI"]["ok"] is False and "FRTI" not in checks
    stored = ws.build(win)
    ws.apply(win, stored)
    assert page._timing_body()["fdti_budget_ms"] == 0
    # In v0.5.0 the widget encoded missing and zero both as zero; its old request was None.
    del stored["pages"]["safety"]["fields"]["f_fdti_on"]
    ws.apply(win, stored)
    assert page._timing_body()["fdti_budget_ms"] is None
    for key, value in (("frti_budget_ms", float("nan")), ("fdti_budget_ms", -1),
                       ("safe_event", chain["events"][0]), ("worst_case_attainable", "false")):
        with pytest.raises(InputValidationError):
            api.timing({**chain, key: value})


def test_fault_to_safe_lower_bound_refutes_even_when_upper_bound_is_missing():
    from traction_workbench.errors import InputValidationError
    from traction_workbench.extensions.timing import TimingChain, TimingItem, analyze_timing
    chain = TimingChain("known minimum", "test", 0.010, ("fault", "safe"),
                        (TimingItem("reaction", "fault", "safe", "test", None, min_s=0.011),))
    assert analyze_timing(chain)["claim"]["status"] == "INFEASIBLE"
    assert analyze_timing(replace(chain, ftti_s=0.012))["claim"]["status"] == "UNKNOWN"
    assert analyze_timing(replace(chain, ftti_s=0.012,
                                  items=(replace(chain.items[0], max_s=0.012),)))["claim"]["status"] == "FEASIBLE"
    contradictory = TimingItem("system", "fault", "safe", "other owner", 0.009)
    with pytest.raises(InputValidationError, match="contradictory"):
        analyze_timing(replace(chain, items=(*chain.items, contradictory)))


def test_malformed_project_data_cannot_replace_the_current_workspace(win, tmp_path):
    from traction_workbench.errors import InputValidationError

    path = tmp_path / "project.json"
    path.write_text('{"schema":"twb-project/1","sections":{},"sections":{}}')
    with pytest.raises(InputValidationError, match="duplicate"):
        load_project(path)
    original = win.state.project
    for limits in ([], {"discharge_power_max_W": "1e999"}, {"charge_current_max_A": False}):
        doc = ws.build(win)
        doc["project"]["sections"]["dc_source"]["data"]["limits"] = limits
        with pytest.raises(InputValidationError, match="limits"):
            ws.apply(win, doc)
        assert win.state.project is original


def test_unrelated_revision_keeps_draft_inputs_and_relying_page_updates(win):
    power = win.pages["power"]
    power.r_C.setValue(power.r_C.value() + 9)
    draft = power.r_C.value()
    p = win.state.project
    thermal = p.data("thermal")
    win.state.set_project(p.with_section("thermal", thermal, {"revision": "review-2"}))
    assert power.r_C.value() == draft
    link = p.data("dc_link")
    win.state.set_project(win.state.project.with_section("dc_link", {**link, "C_uF": link["C_uF"] + 17}))
    assert power.r_C.value() == link["C_uF"] + 17


def test_system_selection_from_current_rfq_runs_in_real_worker_and_reopens(win, tmp_path):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QTableWidgetItem
    from traction_workbench.desktop.pages.system_editor import SystemEditor
    from traction_workbench.studies.workbook import Study

    page = win.pages["study"]
    win.show_page("study")
    page.select_kind("offer")
    page.start()
    drain(lambda: page.study.latest("offer") is not None and not win.runner.busy())
    page.compare_req.click()
    assert page.kind == "system"
    source = page.study.tasks["system"]["sources"]["offer"]
    editor = SystemEditor(page, page.study.tasks["system"]["input"])
    editor.add_row({"name": "Lower current", "offer_changes": {"inverter_current_peak_A": 10.}})
    name_col = next(j for j,(key, _) in enumerate(editor.keys) if key == "name")
    editor.table.setItem(1, name_col, QTableWidgetItem("10 A design"))
    editor.apply()
    assert editor.result() == editor.DialogCode.Accepted
    page.set_input("system", editor.body, sources={"offer": source})
    beats = []
    timer = QTimer()
    timer.setInterval(1)
    timer.timeout.connect(lambda: beats.append(1))
    timer.start()
    page.start()
    drain(lambda: page.study.latest("system") is not None and not win.runner.busy())
    timer.stop()
    assert beats and page.system_table.rowCount() == 2
    assert page.system_table.item(1, 1).text() == "FAIL"
    assert page.system_table.item(1, 2).text().strip(" ·")
    assert not page.secondary.isEnabled()
    page.system_table.setCurrentCell(1, 0)
    assert page.target.currentData() == "10 A design"
    assert page.evidence.item(0, 0).text().startswith("10 A design")
    assert "candidates → 1" in page.details.toPlainText() and '"FAIL"' in page.details.toPlainText()
    page.target.setCurrentIndex(0)
    assert page.system_table.currentRow() == 0 and "candidates → 0" in page.details.toPlainText()
    path = tmp_path / "selected.twb-study.json"
    assert page.save_study(path)
    saved = Study.load(path)
    assert saved.tasks["system"]["sources"]["offer"] == source
    assert page.open_study(path) and page.kind == "system"
    assert page.system_table.rowCount() == 2


def test_parked_charger_ratings_can_be_changed_in_native_system_editor(win, tmp_path):
    from traction_workbench.desktop.pages.system_editor import SystemEditor
    from traction_workbench.studies.charging_offer import parked_example
    from traction_workbench.studies.workbook import Study

    page = win.pages["study"]
    win.show_page("study")
    offer = parked_example()
    line = offer["lines"][0]
    line.update(lv_output_W=2100, text=line["text"].replace("1,400 W", "2,100 W"))
    page.set_input("offer", offer)
    page.start()
    drain(lambda: page.study.latest("offer") is not None and not win.runner.busy())
    page.compare_req.click()
    editor = SystemEditor(page, page.study.tasks["system"]["input"])
    columns = {k: i for i, (k, _) in enumerate(editor.keys)}
    assert "gear_ratio" not in columns and not editor.enable_fault.isEnabled()
    for name, changes in [
        ("180 A", {"lv_max_output_A": 180}),
        ("180 A, 2.3 kW", {"lv_max_output_A": 180, "lv_max_output_W": 2300}),
        ("5.5 kW OBC", {"lv_max_output_A": 180, "lv_max_output_W": 2300, "obc_max_output_W": 5500}),
    ]:
        editor.add_row({})
        i = editor.table.rowCount() - 1
        editor.table.item(i, columns["name"]).setText(name)
        for key, value in changes.items():
            editor.table.item(i, columns[key]).setText(str(value))
    editor.apply()
    assert editor.result() == editor.DialogCode.Accepted
    page.set_input("system", editor.body, sources=page.study.tasks["system"]["sources"])
    page.start()
    drain(lambda: page.study.latest("system") is not None and not win.runner.busy())
    assert [page.system_table.item(i, 1).text() for i in range(4)] == ["FAIL", "FAIL", "PASS", "FAIL"]
    path = tmp_path / "two-ports.twb-study.json"
    assert page.save_study(path) and page.open_study(path)
    record = Study.load(path).latest("system")
    assert record["result"]["candidates"][-1]["limiting_check"]["id"] == "obc_dc_power"
    assert record["task"]["input"]["offer"]["lines"][0]["lv_output_W"] == 2100


def test_system_editor_switching_model_and_electrical_angle_roundtrip(win):
    from traction_workbench.desktop.pages.system_editor import SystemEditor
    from traction_workbench.studies.system_design import example

    page = win.pages["study"]
    editor = SystemEditor(page, example())
    editor.pwm.setCurrentIndex(editor.pwm.findData("switched"))
    editor.fields["theta0_deg"].setText("-60")
    editor.apply()
    assert editor.result() == editor.DialogCode.Accepted
    reopened = SystemEditor(page, editor.body)
    assert reopened.pwm.currentData() == "switched" and float(reopened.fields["theta0_deg"].text()) == -60
    assert reopened.body["fault"]["match_torque_Nm"] == 2


def test_extend_fault_coverage_from_native_worker_and_reopen_selected_waveform(win, tmp_path, monkeypatch):
    import json
    from PySide6.QtCore import QTimer
    from traction_workbench.desktop.pages.system_editor import SystemEditor
    from traction_workbench.studies.workbook import Study

    spec = json.loads((Path(__file__).resolve().parents[1] / "examples/rfq/regen_points.json").read_text(encoding="utf-8"))
    page = win.pages["study"]
    win.show_page("study")
    page.set_input("system", spec)
    editor = SystemEditor(page, spec)
    assert [editor.points.item(i).checkState() for i in range(2)] == [Qt.Checked, Qt.Unchecked]
    page.start()
    drain(lambda: page.study.latest("system") and not win.runner.busy())
    first = page.study.latest("system")
    assert "미시험 회생점 HIGH" in page.headline.text() and page.cover_regen.isVisible()
    page.cover_regen.click()
    assert page.study.impact(first) and not page.secondary.isEnabled()
    beats = []
    timer = QTimer()
    timer.timeout.connect(lambda: beats.append(1))
    timer.start(10)
    page.start()
    drain(lambda: len(page.study.runs) == 2 and not win.runner.busy())
    timer.stop()
    assert beats and not page.cover_regen.isVisible()
    assert page.system_table.item(0, 2).text() == "FAIL" and page.system_table.item(0, 3).text() == "HIGH"
    assert page.fault_point.currentData() == "HIGH" and page.execution_note.toolTip() == first["id"]
    path = tmp_path / "system.twb-study.json"
    assert page.save_study(path) and page.open_study(path)
    assert page.execution_note.isVisible() and "1 기존 근거 사용" in page.execution_note.text()
    editor = SystemEditor(page, page.study.tasks["system"]["input"])
    assert all(editor.points.item(i).checkState() == Qt.Checked for i in range(2))
    page.fault_point.setCurrentIndex(page.fault_point.findData("LOW"))
    visible = [r["path"][4] for r in page._evidence_rows if r["path"][2:4] == ["fault", "cases"]]
    assert visible and set(visible) == {"LOW"}
    wave = tmp_path / "low.twb-study.json"
    page.export_trajectory(wave)
    drain(lambda: wave.is_file() and not win.runner.busy())
    saved = Study.load(wave)
    low = page.study.latest("system")["result"]["candidates"][0]["fault"]["cases"]["LOW"]
    assert saved.latest("protection")["result"]["metrics"]["v_dc_max_V"] == low["fine"]["peak_V"]
    assert "LOW" in saved.tasks["protection"]["basis"]
    pulse_file = tmp_path / "closed-contactor.twb-study.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(pulse_file), ""))
    def enter_pulse():
        from PySide6.QtWidgets import QLineEdit
        dialog = QApplication.activeModalWidget()
        for field, value in zip(dialog.findChildren(QLineEdit), ("170", ".55", "-1"), strict=True):
            field.setText(value)
        dialog.accept()
    assert page.pulse_btn.isVisible() and page.pulse_btn.isEnabled()
    QTimer.singleShot(0, enter_pulse)
    page.pulse_btn.click()
    drain(lambda: pulse_file.is_file() and not win.runner.busy())
    result = Study.load(pulse_file).latest("protection")["result"]
    assert result["sensor_pulse"]["detected"] and result["sensor_pulse"]["bridge_changed"]
    assert "실제 브리지 전환" in page.next_action.text()


def test_system_english_display_preserves_physical_evidence_and_stored_questions(win, tmp_path):
    import json
    from traction_workbench.studies.review import csv_report, html_report, view
    from traction_workbench.studies.supplier_offer import example_offer
    from traction_workbench.studies.workbook import fingerprint

    page = win.pages["study"]
    offer = example_offer("inverter")
    offer["lines"][0]["text"] = "Phase current shall be 200 A peak. 공급 조립체의 질량은 64 kg 이하여야 한다."
    page.set_input("offer", offer)
    page.start()
    drain(lambda: page.study.latest("offer") is not None and not win.runner.busy())
    set_language("en")
    page.compare_req.click()
    assert page.question.toPlainText().startswith("Which designs meet")
    custom = "서명 원문 64 kg · Supplier engineering review"
    page.question.setPlainText(custom)
    page.select_kind("offer")
    page.compare_req.click()
    assert page.question.toPlainText() == custom
    task = page.study.tasks["system"]
    spec = copy.deepcopy(task["input"])
    spec["candidates"] = [{"name": "LIMIT-120", "offer_changes": {"inverter_current_peak_A": 120}},
                          {"name": "Current 250", "offer_changes": {"inverter_current_peak_A": 250}}]
    page.set_input("system", spec, sources=task["sources"], basis=task["basis"])
    page.start()
    drain(lambda: page.study.latest("system") is not None and not win.runner.busy())
    run = page.study.latest("system")
    canonical = fingerprint(run)
    assert "RFQ conditions · 0 of 2" in page.headline.text() and "phase current" in page.next_action.text().lower()
    assert "Fundamental phase current, peak" in page.system_table.item(0, 2).text()
    assert "Unassessed original customer clause" in page.system_table.item(1, 2).text()
    assert "64 kg" in page.system_table.item(1, 3).text() and "Undetermined" == page.system_table.item(1, 4).text()
    assert page.evidence.item(0, 1).text() == "FAIL"
    assert page.evidence.item(0, 0).text().endswith("Overall verdict in the evaluated scope")
    english = view(run, system_language="en")
    ko_report, ko_csv = html_report(page.study), csv_report(page.study)
    assert "검토 범위 종합" in ko_report and "검토 범위 종합" in ko_csv
    original = tmp_path / "bilingual.twb-study.json"
    page.save_study(original)
    before = original.read_bytes()
    set_language("ko")
    page.open_study(original)
    assert page.question.toPlainText() == custom and "설계 2개" in page.headline.text()
    page.start()
    drain(lambda: not win.runner.busy())
    korean = view(page.study.latest("system"))
    assert [(x["path"], x["value"]) for x in english["rows"]] == [(x["path"], x["value"]) for x in korean["rows"]]
    assert ko_report == html_report(page.study) and ko_csv == csv_report(page.study)
    assert page.study.latest("system")["id"] == run["id"] and fingerprint(page.study.latest("system")) == canonical
    assert original.read_bytes() == before

    # A saved extension keeps its exact evidence and identity, even if this build has no term for it.
    historical = json.loads(before)
    archived = next(r for r in historical["runs"] if r["id"] == run["id"])
    candidate = archived["result"]["candidates"][0]
    candidate["lines"][0]["checks"].append({"id": "independent_sensor_band", "label": "옛 센서 허용대",
                                             "status": "UNKNOWN", "supplier_extension": {"limit": "Δ=3"}})
    archived["environment"]["source_sha256"] = archived["binding"]["environment"]["source_sha256"] = "1" * 64
    archived["id"] = fingerprint({k: v for k, v in archived.items() if k != "id"})
    legacy_path = tmp_path / "historical-extension.twb-study.json"
    legacy_path.write_text(json.dumps(historical, ensure_ascii=False), encoding="utf-8")
    set_language("en")
    assert page.open_study(legacy_path)
    page.target.setCurrentIndex(0)
    assert page.question.toPlainText() == custom and page.headline.text().startswith("Historical")
    assert "Independent sensor band" in [row["label"].split(" · ")[-1] for row in page._evidence_rows]
    assert page.study.latest("system") == archived
