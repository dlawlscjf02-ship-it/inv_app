"""Exercise the ordinary Korean desktop in a fresh process, including real asynchronous workers.

Set PYTHONPATH to the desired checkout's src, use one Python environment for both
versions and pass distinct output directories. Setup/import/font-cache time is
included in startup. Repeat measurements on the same machine for comparisons.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import tempfile
import time
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--workflows", action="store_true", help="also run the candidate, fault and reopen workflows")
    parser.add_argument("--scale", type=float, default=1)
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="twb-desktop-") as profile:
        for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
            os.environ[name] = profile
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        os.environ["QT_SCALE_FACTOR"] = str(args.scale)
        benchmark(out, args.workflows, Path(profile))


def benchmark(out, workflows, profile):
    start = time.perf_counter()
    from importlib.metadata import version
    from PySide6.QtCore import QEventLoop, QTimer, Qt
    from PySide6.QtWidgets import QApplication
    import matplotlib
    matplotlib.use("QtAgg")
    from traction_workbench.desktop import theme
    from traction_workbench.desktop.main_window import MainWindow
    from traction_workbench.i18n import set_language
    from traction_workbench.identity import implementation

    app = QApplication([])
    set_language("ko")
    theme.apply(app, "light")
    window = MainWindow()
    window.resize(1440, 900)
    window.show()
    app.processEvents()
    startup = time.perf_counter() - start
    assert not window.runner.synchronous
    first_page = window.current_page()
    window.show_page("decision")
    page = window.pages["decision"]
    page.presets.setCurrentIndex(page.presets.findData("ts012_600"))
    app.processEvents()

    def worker(key, action, observe, cancel_after_ms=None):
        done = {}
        ticks = []
        events = {}
        t0 = time.perf_counter()
        loop = QEventLoop()
        timer = QTimer()
        timer.setTimerType(Qt.TimerType.PreciseTimer)
        timer.setInterval(20)

        def tick():
            ticks.append(time.perf_counter() - t0)
            if "first_result_s" not in events and observe():
                events["first_result_s"] = ticks[-1]

        def started(k, _label):
            if k == key:
                events["busy_feedback_s"] = time.perf_counter() - t0

        def finished(k, outcome):
            if k == key:
                done["outcome"] = outcome
                QTimer.singleShot(0, loop.quit)

        def cancel():
            events["cancel_clicked_s"] = time.perf_counter() - t0
            events["cancel_accepted"] = window.runner.cancel(key)
            events["cancel_feedback_s"] = time.perf_counter() - t0 - events["cancel_clicked_s"]

        deadline = QTimer()
        deadline.setSingleShot(True)
        deadline.timeout.connect(loop.quit)
        timer.timeout.connect(tick)
        window.runner.task_started.connect(started)
        window.runner.task_finished.connect(finished)
        timer.start()
        deadline.start(180000)
        if cancel_after_ms is not None:
            events["cancel_timer_due_s"] = time.perf_counter() - t0 + cancel_after_ms / 1000
            QTimer.singleShot(cancel_after_ms, cancel)
        action()
        if not done:
            loop.exec()
        elapsed = time.perf_counter() - t0
        timer.stop()
        deadline.stop()
        window.runner.task_started.disconnect(started)
        window.runner.task_finished.disconnect(finished)
        if not done:
            raise TimeoutError(f"{key} did not complete in 180 seconds")
        if done["outcome"] != ("cancelled" if cancel_after_ms is not None else "ok"):
            raise RuntimeError(f"{key}: {done}")
        if cancel_after_ms is not None:
            events["cancel_dispatch_lateness_s"] = events["cancel_clicked_s"] - events["cancel_timer_due_s"]
            events["cancel_to_worker_finished_s"] = elapsed - events["cancel_clicked_s"]
        if observe() and "first_result_s" not in events:
            events["first_result_s"] = elapsed
        beats = [0.0, *ticks, elapsed]
        gaps = [b - a for a, b in zip(beats, beats[1:])]
        return {**done, **events, "worker_and_display_s": elapsed,
                "max_event_loop_gap_s": max(gaps), "median_event_loop_gap_s": statistics.median(gaps),
                "heartbeat_period_s": 0.020, "heartbeat_count": len(ticks)}

    def screenshot(name):
        app.processEvents()
        if not window.grab().save(str(out / name)):
            raise OSError(f"window capture failed: {name}")

    runs = []
    for _ in range(2):
        previous = page.result
        perf = worker("decision", page.run_btn.click, lambda: page.result is not None and page.result is not previous)
        rec = page.result["record"]
        cond = rec["conditions"][0]
        witness = cond["requirement_witness"]
        assert rec["verdict"]["verdict"] == "PASS" and witness is not None
        runs.append({**perf, "verdict": rec["verdict"]["verdict"], "requested_torque_Nm": witness["torque_Nm"],
                     "id_A": witness["id_A"], "iq_A": witness["iq_A"],
                     "capability_margin_Nm": cond["torque_capability_margin_Nm"]})
    screenshot("requirement.png")
    cancel = worker("decision", page.run_btn.click, lambda: False, cancel_after_ms=20)
    result = {"implementation": implementation(), "platform": platform.platform(), "python": platform.python_version(),
              "qt": version("PySide6-Essentials"), "matplotlib": version("matplotlib"),
              "numpy": version("numpy"), "scipy": version("scipy"), "QPA": app.platformName(),
              "dpi": window.logicalDpiX(), "scale": window.devicePixelRatio(), "screen_px": [
                  window.grab().width(), window.grab().height()],
              "main_window_ready_s": startup, "first_page": first_page, "decision": runs,
              "cancel": cancel, "fixture": "ts012_600, shipped synthetic project",
              "timing_basis": "New process, shared library/font caches. First and repeat full Qt evaluations."}
    if sys.platform.startswith("linux"):
        import resource
        result["peak_RSS_through_decision_MiB"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024

    if workflows:
        window.show_page("requirement_set")
        rs = window.pages["requirement_set"]
        rs.cands.setPlainText("charge 150 kW: charge_power_max_W=150000, charge_current_max_A=400\n"
                              "current 250 A: I_peak_max_A=250")
        result["candidates"] = worker("requirement_set", rs.run_btn.click, lambda: rs.result)
        cs = rs.result["candidates"]["candidates"]
        result["candidates"]["outcomes"] = {c["name"]: [c["improves"], c["worsens"]] for c in cs}
        assert result["candidates"]["outcomes"]["charge 150 kW"][0] == ["REQ-B"]
        rs.tabs.setCurrentWidget(rs.cand_table)
        screenshot("candidates.png")
        window.show_page("fault_sim")
        fs = window.pages["fault_sim"]
        fs.preset.setCurrentIndex(fs.preset.findData("res_lost"))
        fs._load_preset()
        result["fault"] = worker("fault_sim", fs.run_btn.click, lambda: fs.last)
        result["fault"]["TSR-06"] = fs.last["verdicts"]["TSR-06"]
        assert result["fault"]["TSR-06"] == "FAIL"
        fs.tabs.setCurrentWidget(fs.tab_req)
        fs.t_req.selectRow(next(r for r in range(fs.t_req.rowCount()) if fs.t_req.item(r, 0).text() == "TSR-06"))
        screenshot("fault.png")

        old_scenario = fs.scenario()
        saved = profile / "example.twb-workspace.json"
        assert window.save_workspace(str(saved))
        assert window.open_workspace(str(saved))
        assert fs.scenario() == old_scenario
        result["workspace_reopen"] = {"schema": json.loads(saved.read_text(encoding="utf-8"))["schema"],
                                      "same_scenario": True, "bytes": saved.stat().st_size}
    (out / "metrics.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                                      encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    window.close()


if __name__ == "__main__":
    main()
