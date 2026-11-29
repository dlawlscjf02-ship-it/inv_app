"""Exercise ordinary Qt controls, the real worker, archived projects, the CLI file contract and offline outputs."""

from __future__ import annotations

import argparse
import json
import os
import platform
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QEventLoop, QTimer, Qt
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit

from traction_workbench.desktop import theme, workspace
from traction_workbench.desktop.main_window import MainWindow
from traction_workbench.i18n import set_language
from traction_workbench.studies.workbook import Study, example_input, runtime


def exercise(out):
    out.mkdir(parents=True, exist_ok=True)
    set_language("ko")
    app = QApplication.instance() or QApplication([])
    app.setProperty("twb_selftest", True)  # isolates personal preferences; the task runner stays asynchronous
    theme.apply(app, "light")
    window = MainWindow()
    window.resize(1360, 860)
    window.show()
    app.processEvents()
    assert window.current_page() == "study" and not window.runner.synchronous
    page = window.pages["study"]
    checks, timings = {}, {}

    def capture(name):
        app.processEvents()
        assert window.grab().save(str(out / (name + ".png")))

    def run(kind, label):
        page.select_kind(kind)
        loop = QEventLoop()
        outcome = []
        ticks = []
        clock = time.monotonic()

        def end(key, state):
            if key == "study":
                outcome.append(state)
                loop.quit()

        pulse = QTimer()
        pulse.setTimerType(Qt.PreciseTimer)
        pulse.setInterval(20)
        pulse.timeout.connect(lambda: ticks.append(time.monotonic() - clock))
        deadline = QTimer()
        deadline.setSingleShot(True)
        deadline.timeout.connect(loop.quit)
        window.runner.task_finished.connect(end)
        pulse.start()
        deadline.start(90000)
        page.run_btn.click()
        click = time.monotonic() - clock
        if not outcome:
            loop.exec()
        pulse.stop()
        deadline.stop()
        window.runner.task_finished.disconnect(end)
        elapsed = time.monotonic() - clock
        timings[label] = {
            "click_return_s": click,
            "worker_and_display_s": elapsed,
            "heartbeat_s": 0.020,
            "largest_timer_gap_s": max(b - a for a, b in zip([0] + ticks, ticks + [elapsed])),
        }
        assert outcome == ["ok"], (label, outcome, page.next_action.text())
        r = page.study.latest(kind)
        assert r and not page.study.impact(r) and page.record_btn.isEnabled()
        return r

    def choose(target, reason):
        page.target.setCurrentIndex(page.target.findData(target))
        page.disposition.setCurrentIndex(page.disposition.findData("adopt"))
        page.reason.setText(reason)
        page.record_btn.click()
        assert page.study.choices[-1]["reason"] == reason
        page.tabs.setCurrentIndex(0)

    w1 = run("requirement", "W1")
    c = w1["result"]["conditions"][0]
    assert w1["result"]["verdict"] == "PASS" and abs(c["shaft_torque_Nm"] - 150) < 0.001
    page.query.setText("판정 근거")
    page.answer_btn.click()
    assert w1["result"]["record"]["record_id"] in page.details.toPlainText()
    checks["W1"] = {
        "verdict": "PASS",
        "margin_Nm": c["margin_Nm"],
        "shaft_torque_Nm": c["shaft_torque_Nm"],
        "dc_power_W": c["dc_power_W"],
        "id_peak_A": c["id_peak_A"],
        "iq_peak_A": c["iq_peak_A"],
    }
    capture("requirement")
    page.compare_req.click()
    assert page.kind == "experiment"

    def enter_candidate():
        dlg = QApplication.activeModalWidget()
        assert isinstance(dlg, QDialog)
        name, reason, value = dlg.findChildren(QLineEdit)
        name.setText("상전류 650 A")
        reason.setText("전류 정격 변경이 동일 요구에서 전압 제한에 미치는 영향을 확인한다.")
        value.setText("650")
        dlg.accept()

    QTimer.singleShot(0, enter_candidate)
    page.quick.click()
    assert page.study.tasks["experiment"]["input"]["candidates"][-1]["changes"] == {"I_peak_max_A": 650}
    linked = run("experiment", "linked_requirement")
    assert linked["result"]["candidates"][0]["verdict"] == "PASS"
    assert page.study.tasks["experiment"]["sources"]["requirement"] == w1["id"]
    page.set_input("experiment", example_input("experiment"), basis="합성 설계 실험")
    w2 = run("experiment", "W2")
    base, amp, pack = w2["result"]["candidates"][:3]
    assert pack["intervals"]["system_loss_W"][1] < base["intervals"]["system_loss_W"][0]
    assert amp["intervals"]["current_margin_A"][0] > base["intervals"]["current_margin_A"][0]
    choose(pack["id"], "지정한 두 운전점에서 손실 상한이 기준안의 하한보다 작다. 공급사 비용과 열시험은 열려 있다.")
    page.tabs.setCurrentIndex(1)
    app.processEvents()
    assert page.chart.figure.axes
    metric = page.graph_metric.findData("system_loss_W")
    if metric >= 0:
        page.graph_metric.setCurrentIndex(metric)
    capture("alternatives")
    page.target.setCurrentIndex(page.target.findData(pack["id"]))
    assert page.continue_btn.isEnabled()
    page.continue_btn.click()
    iteration = run("experiment", "adopted_reference")
    assert iteration["result"]["candidates"][0]["intervals"] == pack["intervals"]
    page.study.restore_inputs(w2["id"])
    page.input_changed()
    checks["W2"] = {
        "evaluations": w2["result"]["point_evaluations"],
        "front": w2["result"]["front"],
        "baseline_intervals": base["intervals"],
        "selected": pack["id"],
        "selected_intervals": pack["intervals"],
    }
    page.tabs.setCurrentIndex(0)
    page.set_input("protection", example_input("protection"), basis="합성 회생 배터리 차단 시험")
    w3 = run("protection", "W3")
    compare = w3["result"]["comparison"]["rows"]
    assert [x["overall"] for x in compare] == ["PASS", "FAIL"]
    assert compare[0]["metrics"]["v_dc_max_V"] < 850 < compare[1]["metrics"]["v_dc_max_V"]
    choose("policy", "같은 고장 조건에서 기본 정책만 DC 링크 요구를 만족했다.")
    page.tabs.setCurrentIndex(1)
    idx = page.graph_metric.findData("v_dc")
    if idx >= 0:
        page.graph_metric.setCurrentIndex(idx)
    capture("protection")
    checks["W3"] = {
        r["candidate"]: {"verdict": r["overall"], "v_dc_max_V": r["metrics"]["v_dc_max_V"]} for r in compare
    }
    page.tabs.setCurrentIndex(0)
    body = example_input("correlation")
    page.set_input("correlation", body, basis="합성 DC 전원 시험")
    csv_path = out / "observations.csv"
    csv_path.write_text(body["csv_text"], encoding="utf-8")
    page.import_csv(csv_path, origin="synthetic", source=body["source"])
    measured = run("correlation", "correlation")
    assert measured["result"]["holdout"]["status"] == "PASS"
    choose("correlation", "독립 검증 전류 범위에서 보정 결과를 채택한다.")
    page.tabs.setCurrentIndex(1)
    capture("correlation")
    checks["correlation"] = {"parameter": measured["result"]["parameter"], "holdout": measured["result"]["holdout"]}
    page.tabs.setCurrentIndex(0)
    filename = out / "design-review.twb-study.json"
    assert page.save_study(filename)
    first_ids = [r["id"] for r in page.study.runs]
    window.close()
    window = MainWindow()
    window.resize(1360, 860)
    window.show()
    page = window.pages["study"]
    assert page.open_study(filename)
    assert first_ids == [r["id"] for r in page.study.runs] and len(page.study.choices) == 3
    p = window.state.project
    dc = p.data("dc_source")
    dc["limits"]["discharge_power_max_W"] = 50_000
    revised = p.with_section("dc_source", dc).as_revision("B", "가상 고객 조건에서 방전 허용 전력을 50 kW로 낮춤")
    window.state.set_project(revised)
    assert page.study.impact(w1) and page.study.impact(w2) and not page.study.impact(measured)
    before = list(page.study.impact(w1))
    w4 = run("requirement", "W4")
    assert w4["result"]["verdict"] == "FAIL"
    assert page.study.replay(w1["id"])["result"]["verdict"] == "PASS"
    page.tabs.setCurrentIndex(2)
    capture("impact")
    checks["W4"] = {
        "before": w1["result"]["verdict"],
        "after": w4["result"]["verdict"],
        "change_paths": before,
        "unaffected_correlation": not page.study.impact(measured),
        "archived_project_replay": "PASS",
    }
    assert page.save_study(filename)
    assert page.export_report(out / "review.html") and page.export_report(out / "evidence.csv")
    # The original workspace entry point must include the study, including its old project and decisions.
    file = out / "handover.twb-workspace.json"
    assert window.save_workspace(str(file))
    ws = workspace.load(file)
    assert len(ws["pages"]["study"]["data"]["study_workspace"]["document"]["choices"]) == 3
    assert Study.load(filename).latest("requirement")["result"]["verdict"] == "FAIL"
    summary = {
        "environment": runtime(),
        "platform": platform.platform(),
        "backend": os.environ.get("QT_QPA_PLATFORM"),
        "window_px": [window.width(), window.height()],
        "scale": window.devicePixelRatioF(),
        "dpi": window.logicalDpiX(),
        "checks": checks,
        "timings": timings,
        "saved_run_count": len(page.study.runs),
    }
    (out / "workflow-results.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    window.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    with tempfile.TemporaryDirectory(prefix="twb-study-profile-") as profile:
        for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "TWB_DATA_DIR"):
            os.environ[key] = profile
        exercise(args.out.resolve())
