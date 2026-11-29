"""Evaluate and reopen four supplier boundaries with the shipping Qt controls and write their actual replies."""
from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QLineEdit

from traction_workbench.desktop import theme
from traction_workbench.desktop.main_window import MainWindow
from traction_workbench.i18n import set_language
from traction_workbench.studies.business_case import example_revenue
from traction_workbench.studies.charging_offer import parked_example
from traction_workbench.studies.supplier_offer import example_offer
from traction_workbench.studies.workbook import runtime


def exercise(out):
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication([])
    app.setProperty("twb_selftest", True)
    set_language("ko")
    theme.apply(app, "light")
    window = MainWindow()
    window.resize(1360, 860)
    window.show()
    app.processEvents()
    assert not window.runner.synchronous
    page = window.pages["study"]
    rows = []
    internal_marker = "사내 원장 검증용 식별자"
    for design in ("inverter", "drive_unit", "e_axle", "integrated-baseline", "integrated", "six-in-one"):
        boundary = "integrated" if design == "six-in-one" else design.split("-")[0]
        request = parked_example() if design == "six-in-one" else example_offer(boundary)
        if boundary == "integrated" and design != "six-in-one":
            request["lv_converter"]["max_output_W"] = 1000
            request["design"]["name"] = "합성 1 kW 컨버터 기준안"
            if design == "integrated":
                request["design"] = {"name": "합성 2.5 kW 컨버터 대안", "changes": {"lv_max_output_W": 2500}}
            commercial = example_revenue()
            commercial["baseline"]["source"] = internal_marker
            request["commercial"] = commercial
        page.set_input("offer", request, basis="합성 RFQ 인수용 입력")
        rfq_id = "DEMO-RFQ-" + ("6IN1-CHARGE" if design == "six-in-one" else boundary.upper())
        observed = []

        def edit():
            dialog = app.activeModalWidget()
            if dialog is None:
                return
            field = dialog.findChild(QLineEdit, "rfq_id")
            field.setText(rfq_id)
            if design == "integrated":
                assert dialog.grab().save(str(out / "rfq-editor.png"))
            if design == "six-in-one":
                assert dialog.grab().save(str(out / "charge-editor.png"))
            observed.append(field.text())
            dialog.accept()
            if dialog.isVisible():
                dialog.reject()  # propagate a validation failure to the outer assertion

        QTimer.singleShot(20, edit)
        page.quick.click()
        assert observed == [rfq_id] and page.study.tasks["offer"]["input"]["rfq_id"] == rfq_id
        loop = QEventLoop()
        outcomes = []

        def finish(key, state):
            if key == "study":
                outcomes.append(state)
                loop.quit()

        deadline = QTimer(singleShot=True)
        deadline.timeout.connect(loop.quit)
        window.runner.task_finished.connect(finish)
        deadline.start(120_000)
        start = time.monotonic()
        page.run_btn.click()
        if not outcomes:
            loop.exec()
        elapsed = time.monotonic() - start
        deadline.stop()
        window.runner.task_finished.disconnect(finish)
        assert outcomes == ["ok"], (outcomes, page.next_action.text())
        run = page.study.latest("offer")
        result = run["result"]
        assert result["boundary"] == boundary and result["lines"] and result["rfq_id"] == rfq_id
        page.disposition.setCurrentIndex(page.disposition.findData("defer"))
        page.reason.setText("독립 벤치 시험 후 고객 확약 범위를 검토한다.")
        page.record_btn.click()
        assert page.study.choices[-1]["run_id"] == run["id"]
        page.tabs.setCurrentIndex(0)
        reply = out / f"{design}.html"
        assert page.export_customer(reply)
        rendered = reply.read_text(encoding="utf-8")
        assert rfq_id in rendered and internal_marker not in rendered
        rows.append({"boundary": boundary, "offered_design": result["offered_design"], "id": run["id"],
                     "verdict": result["verdict"], "elapsed_s": elapsed,
                     "lines": [{"id": line["id"], "verdict": line["verdict"], "metrics": line["metrics"]}
                               for line in result["lines"]], "commercial": result.get("commercial")})
    assert [entry["verdict"] for entry in rows[-3:]] == ["FAIL", "PASS", "PASS"]
    first, second = page.study.runs[-3:-1]
    assert first["task"]["input"]["lines"] == second["task"]["input"]["lines"]
    assert window.grab().save(str(out / "rfq-study.png"))
    study_file = out / "supplier.twb-study.json"
    assert page.save_study(study_file)
    assert page.export_report(out / "internal.html")
    assert internal_marker in (out / "internal.html").read_text(encoding="utf-8")
    window.close()
    other = MainWindow()
    assert other.pages["study"].open_study(study_file)
    restored = other.pages["study"].study
    assert [r["id"] for r in restored.runs] == [r["id"] for r in rows]
    assert len(restored.choices) == len(rows) and not restored.impact(restored.runs[-1])
    assert restored.replay(restored.runs[-1]["id"])["result"] == restored.runs[-1]["result"]
    other.close()
    (out / "results.json").write_text(json.dumps({"environment": runtime(), "runs": rows},
                                                 ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    with tempfile.TemporaryDirectory(prefix="twb-rfq-profile-") as profile:
        for variable in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "TWB_DATA_DIR"):
            os.environ[variable] = profile
        exercise(parser.parse_args().out.resolve())
