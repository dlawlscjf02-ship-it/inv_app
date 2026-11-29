"""A supplier can open motorless product data, answer an RFQ, and reopen the actual study and workspace."""
import copy
import os
import sys
import time
from pathlib import Path

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.project import Project, builtin_project, check_project, load_project, save_project
from traction_workbench.studies.charging_offer import parked_example
from traction_workbench.studies.supplier_offer import example_offer, run_offer

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "rfq" / "charging_supplier_project.json"


def test_explicit_purpose_keeps_the_existing_project_contract(tmp_path):
    project = load_project(EXAMPLE)
    assert project.purpose == "supplier_offer"
    assert set(project.sections) == {"dc_source"}
    assert project.dc_limits().charge_current_max_A == 20
    assert check_project(project)["status"] == "NOT_CHECKED"
    revision = project.as_revision("B", "new RFQ revision")
    target = tmp_path / "project.json"
    save_project(revision, target)
    assert load_project(target).to_dict() == revision.to_dict()
    assert revision.purpose == project.purpose
    legacy = builtin_project()
    assert "purpose" not in legacy.to_dict()["project"]
    assert Project.from_dict(legacy.to_dict()).digest() == legacy.digest()
    for change, missing in (("no purpose", "drive"), ("misspelled", "purpose"), ("no DC", "dc_source"),
                            ("bad supplied drive", "drive")):
        raw = project.to_dict()
        if change == "no purpose":
            del raw["project"]["purpose"]
        elif change == "misspelled":
            raw["project"]["purpose"] = "supplier_offerr"
        elif change == "no DC":
            del raw["sections"]["dc_source"]
        else:
            raw["sections"]["drive"] = {"data": {}}
        with pytest.raises(InputValidationError, match=missing):
            Project.from_dict(raw)


def test_parked_charge_uses_the_declared_dc_limits_only():
    project = load_project(EXAMPLE)
    case = parked_example()
    result = run_offer(case, project)
    assert result["verdict"] == "PASS" and set(result["source"]["sections"]) == {"dc_source"}
    metrics = result["lines"][0]["metrics"]
    assert (metrics["battery_charge_A"], metrics["battery_charge_power_W"]) == (10., 4000.)
    dc = project.data("dc_source")
    dc["limits"]["charge_power_max_W"] = 3000.
    assert run_offer(case, project.with_section("dc_source", dc))["verdict"] == "FAIL"
    dc["limits"]["charge_power_max_W"] = None
    assert run_offer(case, project.with_section("dc_source", dc))["verdict"] == "UNKNOWN"


@pytest.fixture
def qt_windows(monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    import matplotlib
    matplotlib.use("QtAgg")
    from PySide6.QtWidgets import QApplication
    from traction_workbench.desktop.main_window import MainWindow
    from traction_workbench.desktop.state import AppState

    app = QApplication.instance() or QApplication([])
    original = app.property("twb_selftest")
    app.setProperty("twb_selftest", True)
    errors, windows = [], []
    monkeypatch.setattr(sys, "excepthook", lambda t, exc, _tb: errors.append((t.__name__, str(exc))))

    def create(project=None):
        win = MainWindow(AppState(project) if project else None)
        windows.append(win)
        win.runner.synchronous = False
        win.show()
        app.processEvents()
        return win

    yield create, app
    for win in windows:
        win.close()
    app.processEvents()
    app.setProperty("twb_selftest", original)
    assert errors == [], "exceptions from Qt callbacks"


def test_motorless_projects_open_run_and_reopen_in_qt(qt_windows, tmp_path):
    create, app = qt_windows
    from traction_workbench.desktop import workspace

    win = create()
    win.open_project(str(EXAMPLE))
    app.processEvents()
    assert win.state.drive is win.state.drive_spec is None
    assert win.state.limits_dict["charge_power_max_W"] == 8000
    mode, value, _scale = win.pages["model"].lim_fields["discharge_power_max_W"]
    assert mode.currentData() == "missing" and value.isHidden()
    for key in ("decision", "design", "protection", "fault_sim"):
        win.show_page(key)
        assert win.pages[key].isHidden() and not win.pages[key].isEnabled()
        assert not win.banners[key].isHidden()
        assert ("dc_link" if key == "protection" else "drive") in win.banners[key].text()
        assert win.run_targets(key) == []
        win.run_current()
    assert not win.runner.busy() and not win.state.fallbacks
    with pytest.raises(InputValidationError, match="drive"):
        win.state.body()
    with pytest.raises(InputValidationError, match="sections.controller"):
        win.state.example("MODULE")

    win.show_page("study")
    study = win.pages["study"]
    study.select_kind("protection")
    study.quick_edit()
    assert "drive" in study.next_action.text()
    study.specialist()
    assert win.current_page() == "fault_sim" and not win.runner.busy()
    win.show_page("study")
    study.set_input("offer", parked_example(), basis="DEMO RFQ · synthetic")
    win.run_current()
    assert "study" in win.runner.active
    deadline = time.monotonic() + 25
    while win.runner.busy() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.002)
    assert not win.runner.busy()
    run = study.study.latest("offer")
    assert run and run["result"]["verdict"] == "PASS"
    assert set(run["binding"]["sections"]) == {"dc_source"}
    study_path, ws_path = tmp_path / "charge.twb-study.json", tmp_path / "charge.twb-workspace.json"
    assert study.save_study(str(study_path))
    assert win.save_workspace(str(ws_path))
    saved = workspace.load(ws_path)
    assert set(saved["project"]["sections"]) == {"dc_source"} and "decision" not in saved["pages"]
    assert saved["drive_label"] == saved["drive_source"] == ""
    assert not win.workspace_dirty()
    for kind in ("study", "workspace"):
        other = create()
        assert (other.pages["study"].open_study(str(study_path)) if kind == "study"
                else other.open_workspace(str(ws_path)))
        assert other.state.drive is None and other.state.project.id == "DEMO-CHARGE-SUPPLIER"
        reopened = other.pages["study"].study
        assert reopened.latest("offer") == run
        assert reopened.replay(run["id"]) == run
        assert "decision" not in workspace.build(other)["pages"]
        if kind == "workspace":
            assert not other.workspace_dirty()


def test_direct_partial_window_adds_real_hardware_and_preserves_supplier_inverter(qt_windows):
    from traction_workbench.desktop.pages.offer_editor import OfferEditor

    create, app = qt_windows
    motorless = load_project(EXAMPLE)
    legacy = builtin_project()
    # The module datasheet, controller, and bidirectional DC limits are explicitly provided for the inverter.
    for name in ("module", "controller", "dc_source"):
        motorless = motorless.with_section(name, legacy.data(name), legacy.sections[name].provenance)
    win = create(motorless)
    case = example_offer("inverter")
    editor = OfferEditor(win, copy.deepcopy(case))
    assert editor.values() == case and "electrical" in case["inverter"]
    result = run_offer(editor.values(), win.state.project)
    assert result["verdict"] == "PASS" and set(result["source"]["sections"]) == {"dc_source", "module", "controller"}
    assert result["lines"][0]["evidence"]["rating_source"] == "inverter.electrical"
    assert "drive" not in win.state.project.sections and win.page_unavailable("decision")
    with_capacitor = motorless.with_section("dc_link", legacy.data("dc_link"), legacy.sections["dc_link"].provenance)
    win.state.set_project(with_capacitor)
    prot = win.pages["protection"]
    assert not win.page_unavailable("protection") and not prot.tabs.isTabEnabled(1)
    assert "drive" in prot.tabs.tabToolTip(1)
    with pytest.raises(InputValidationError, match="drive"):
        prot.asc_body()
    # A complete drive project brings back the original tools and removes the sparse-project gate.
    win.state.set_project(legacy, reload_inputs=True)
    win.show_page("decision")
    app.processEvents()
    assert win.run_targets("decision") and win.pages["decision"].isEnabled()
    assert not win.page_unavailable("protection") and prot.tabs.isTabEnabled(1)
