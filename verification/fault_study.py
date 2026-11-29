"""Reproduce the protection study on the built-in synthetic project and write its review artifacts.

Run with the source on PYTHONPATH. --desktop exercises the real asynchronous Qt work queue.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from traction_workbench import api
from traction_workbench.decision import jsonable
from traction_workbench.extensions.faultsim import campaign
from traction_workbench.extensions.faultsim.study import load_scenario, save_scenario, scenario
from traction_workbench.files import write_file
from traction_workbench.project import builtin_project


def evidence(path, *, desktop=False, chromium=None):
    path.mkdir(parents=True, exist_ok=True)
    project = builtin_project()
    sc = scenario("ov_path_lost")
    save_scenario(path / "compound-scenario.json", sc)
    outcome = api.fault_sim(load_scenario(path / "compound-scenario.json"), project)
    blocked = [e for e in outcome["events"] if e["kind"] == "reaction_blocked"]
    acts = [e for e in outcome["events"] if e["kind"] == "actuation"]
    assert any(e["source"] == "SM-OV" for e in blocked)
    assert any(e["source"] == "SM-OVSW" for e in acts)
    assert any(e["active_fault_indices"] == [0, 1] and e["kind"] == "reaction_blocked"
               for e in outcome["fault_exposure"][1]["observations"])

    comparison = api.fault_compare({**scenario("ov_regen"), "protection": False,
                                    "reaction_override": "six_switch_off", "candidates": ["policy", "six_switch_off"]}, project)
    assert comparison["passing_candidates"] == ["policy"]
    short = api.fault_sim({"example": "sw_short", "horizon_ms": 16, "reaction_override": "six_switch_off",
                           "overrides": {"requirements.tsr.TSR-03.criterion": {
                               "type": "safe_state", "origin": "fault", "within_ms": 4, "hold_ms": 0,
                               "conditions": [{"quantity": "bridge_in", "values": ["six_switch_off"]}]}}}, project)
    trace = short["trace"]
    i = next(i for i, (c, a) in enumerate(zip(trace["bridge"], trace["bridge_actual"])) if c == 3 and a == -1)
    judgment = next(t for t in short["evaluation"]["tsr"] if t["id"] == "TSR-03")
    assert judgment["verdict"] == "FAIL"
    base = scenario("ov_regen")
    base["horizon_ms"] = 25
    base["faults"][:0] = [{"kind": "mechanism_disabled", "t_ms": 0, "params": {"mechanism": name}}
                         for name in ("SM-OVSW", "SM-SUM")]
    inputs = {"base": base, "axes": [{"path": "overrides.mechanisms.SM-OV.params.threshold_V", "values": [800, 880]}],
              "requirements": ["TSR-06"], "boundary_refinements": 3, "minimize_counterexamples": True, "max_runs": 30}
    result = api.fault_campaign(inputs, project)
    assert result["scope"]["region"] == "NOT_ESTABLISHED"
    assert any(b["requirement"] == "TSR-06" and b["verdicts"] == ["PASS", "FAIL"] for b in result["boundaries"])
    proof = next(r for r in result["reductions"] if r["single_deletion_minimal"] and r["remaining_faults"] == 2)
    save_path = path / "counterexamples.json"
    campaign.save_records(save_path, result["counterexamples"])
    witness = next(r for r in campaign.load_records(save_path) if r["id"] == proof["witness"])
    repeated = api.fault_rerun({"record": witness}, project)
    assert repeated["reproduced"] and "TSR-06" in repeated["still_failing"]
    reference = api.fault_validation({"quick": True}, project)
    assert reference["passed"] == reference["total"] > 0
    matrix = api.fault_verification({"keys": ["ov_regen", "ov_path_lost", "res_lost"]}, project)
    html = api.fault_report({"matrix": matrix, "counterexamples": [witness]}, project)
    assert "복합 고장의 활성 구간" in html and "SM-OVSW" in html and witness["id"] in html
    write_file(path / "safety-case.html", html)
    report = {"study": "synthetic gate-level protection and DC-link requirements",
              "scope": outcome["evaluation"]["scope"], "project": outcome["project"], "code": outcome["code"],
              "run": {"scenario_digest": outcome["scenario_digest"], "events": outcome["events"],
                      "fault_exposure": outcome["fault_exposure"], "metrics": outcome["metrics"],
                      "precision": outcome["precision"], "verdicts": outcome["verdicts"]},
              "shorted_switch": {"time_s": trace["t"][i], "command_code": trace["bridge"][i],
                                 "effective_code": trace["bridge_actual"][i], "requirement": judgment},
              "comparison": [{"candidate": r["candidate"], "overall": r["overall"], "metrics": r["metrics"],
                              "failing": r["failing"], "unknown": r["unknown"]} for r in comparison["rows"]],
              "campaign": {k: result[k] for k in ("spec","boundaries","scope","coverage","reductions")},
              "replay": repeated, "independent_plant_checks": reference}
    if desktop:
        report["desktop"] = capture_desktop(path / "fault-waveforms.png", sc, outcome["verdicts"])
    if chromium:
        report["report_render"] = render_report(path, chromium)
    write_file(path / "study.json", json.dumps(jsonable(report, arrays=True), allow_nan=False, indent=2, ensure_ascii=False))
    print(json.dumps({"candidates": [r["overall"] for r in comparison["rows"]], "scope": result["scope"],
                      "target": proof["requirement"], "faults_after_deletion": proof["remaining_faults"],
                      "replayed": repeated["reproduced"], "plant_checks": int(reference["passed"])}))


def capture_desktop(path, sc, expected_verdicts):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication
    from traction_workbench.desktop import theme
    from traction_workbench.desktop.main_window import MainWindow
    from traction_workbench.desktop.worker import TaskRunner
    from traction_workbench.i18n import set_language
    import time
    app = QApplication.instance() or QApplication([])
    app.setProperty("twb_selftest", True)
    set_language("ko")
    theme.apply(app, "light")
    TaskRunner.synchronous = False
    win = MainWindow()
    win.resize(1520, 960)
    win.show()
    win.show_page("fault_sim")
    page = win.pages["fault_sim"]
    page.set_scenario(sc)
    page.tabs.setCurrentWidget(page.p_wave)
    app.processEvents()
    loop = QEventLoop()
    outcomes = []
    def finished(key, status):
        if key == "fault_sim":
            outcomes.append(status)
            loop.quit()
    win.runner.task_finished.connect(finished)
    ticks = []
    timer = QTimer()
    timer.timeout.connect(lambda: ticks.append(time.monotonic()))
    timer.start(25)
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    timeout.start(120000)
    start = time.monotonic()
    page.run()
    loop.exec()
    elapsed = time.monotonic() - start
    timeout.stop()
    timer.stop()
    assert outcomes == ["ok"] and page.last["verdicts"] == expected_verdicts and ticks
    app.processEvents()
    assert win.grab().save(str(path))
    win.close()
    return {"platform": app.platformName(), "screen_px": [1520, 960], "worker_outcome": outcomes[0],
            "elapsed_s": elapsed, "event_loop_ticks": len(ticks)}


def render_report(path, chromium):
    """Render the saved, reopened report with the external browser supplied by the verifier."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chromium, args=["--no-sandbox", "--disable-dev-shm-usage"])
        page = browser.new_page(viewport={"width": 1320, "height": 880}, device_scale_factor=1)
        page.set_content((path / "safety-case.html").read_text(encoding="utf-8"))
        page.evaluate("document.fonts.ready")
        heading = page.get_by_role("heading", name="복합 고장의 활성 구간에서 관측한 사건")
        heading.evaluate("el => el.scrollIntoView({block:'start'})")
        assert heading.is_visible()
        table = heading.locator("xpath=following::table[1]")
        observed = table.inner_text()
        assert all(token in observed for token in ("SM-OVSW", "path HW lost", "ASC-low via SW", "활성 고장 1, 2"))
        page.screenshot(path=str(path / "fault-report.png"))
        version = browser.version
        browser.close()
        return {"engine": "Chromium", "version": version, "screen_px": [1320, 880],
                "section": "simultaneous fault exposure and ordered response"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--desktop", action="store_true")
    parser.add_argument("--chromium", metavar="EXECUTABLE", help="render the stored HTML with Playwright and Chromium")
    args = parser.parse_args()
    evidence(args.directory, desktop=args.desktop, chromium=args.chromium)
