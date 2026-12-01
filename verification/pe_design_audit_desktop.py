"""Run the preregistered synthetic RFQ through the Qt workers, native study files, and cold CLI."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile
import shutil
import sys
import threading
import time

from pe_design_audit import (
    ASSEMBLY,
    HOT,
    bus_input,
    duty_input,
    decision_study,
    inputs,
    money_input,
    protocol,
    source,
)


def invoke(*args, as_json=True):
    command = [sys.executable, "-m", "traction_workbench.cli", "study", *map(str, args)]
    p = subprocess.run(command, capture_output=True, text=True, timeout=300)
    if p.returncode:
        raise RuntimeError(f"{command}: {p.stderr[-1500:]}")
    return json.loads(p.stdout) if as_json else p.stdout.strip()


def worker(window, key, launch):
    from PySide6.QtCore import QEventLoop, QTimer, Qt

    loop, timer, timeout = QEventLoop(), QTimer(), QTimer()
    timer.setTimerType(Qt.TimerType.PreciseTimer)
    timer.setInterval(20)
    ticks, threads, status, errors = [], [], [], []
    timer.timeout.connect(lambda: ticks.append(time.perf_counter()))
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)

    def start(topic, label):
        if topic == key:
            window.runner.active[key].signals.result.connect(
                lambda _: threads.append(threading.get_ident()),
                Qt.ConnectionType.DirectConnection,
            )

    def finish(topic, state):
        if topic == key:
            status.append(state)
            loop.quit()

    def error(label, message, tb):
        errors.append([label, message, tb])

    runner = window.runner
    runner.task_started.connect(start)
    runner.task_finished.connect(finish)
    runner.failed.connect(error)
    t = time.perf_counter()
    timer.start()
    timeout.start(180000)
    launch()
    returned = time.perf_counter()
    if not status:
        loop.exec()
    end = time.perf_counter()
    timer.stop()
    timeout.stop()
    runner.task_started.disconnect(start)
    runner.task_finished.disconnect(finish)
    runner.failed.disconnect(error)
    if (
        errors
        or status != ["ok"]
        or len(threads) != 1
        or threads[0] == threading.get_ident()
    ):
        raise RuntimeError(f"{key}: {errors}, {status}, worker {threads}")
    clock = [t, *ticks, end]
    return {
        "separate_worker": True,
        "elapsed_s": end - t,
        "launch_return_s": returned - t,
        "heartbeat_requested_ms": 20,
        "heartbeat_count": len(ticks),
        "max_event_interval_ms": 1000 * max(b - a for a, b in zip(clock, clock[1:])),
    }


def export_selected_brief(page, filename):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QFileDialog

    errors = []

    def choose():
        dlg = QApplication.activeModalWidget()
        if not isinstance(dlg, QFileDialog):
            errors.append("No standard Qt save dialog for decision brief")
            if dlg:
                dlg.reject()
            return
        try:
            label = next(v for v in dlg.nameFilters() if "인쇄용" in v)
            dlg.selectNameFilter(label)
            dlg.selectFile(str(filename))
            dlg.accept()
        except Exception as exc:
            errors.append(repr(exc))
            dlg.reject()

    QTimer.singleShot(100, choose)
    ok = page.export_report()
    assert ok is not False and not errors and filename.is_file(), (
        errors,
        ok,
        list(filename.parent.iterdir()),
    )


def main():
    from PySide6 import __version__ as pyside_version
    from PySide6.QtWidgets import QApplication
    from traction_workbench.desktop import theme
    from traction_workbench.desktop.main_window import MainWindow
    from traction_workbench.i18n import set_language
    from traction_workbench.studies import duty_evidence, inverse_design
    from traction_workbench.studies.workbook import Study

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument(
        "--extended",
        action="store_true",
        help="Capture joint decision, repair and test plan on new release",
    )
    args = p.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication([])
    app.setProperty("twb_selftest", True)
    set_language("ko")
    theme.apply(app, "light")

    def window():
        w = MainWindow()
        w.resize(1440, 900)
        w.show()
        app.processEvents()
        assert not w.runner.synchronous
        return w, w.pages["study"]

    def image(w, file):
        app.processEvents()
        assert w.grab().save(str(out / file))

    w, page = window()
    pr = protocol()
    proj = page.study.project
    inv = inputs(pr, proj, open_clause=True)
    runs = {}
    timing = {}
    shots = []

    def calculate(kind, body, sources=None):
        page.set_input(kind, body, sources=sources, basis="독립 합성 QA-EAX-58 / A")
        timing[kind] = worker(w, "study", page.run_btn.click)
        record = page.study.latest(kind)
        assert record and record["kind"] == kind
        runs[kind] = record["id"]
        return record

    parent = calculate("inverse_design", inv)
    assert parent["result"]["status"] == "UNKNOWN"
    energy = bus_input(pr)
    energy["min_regen_fraction"] = 1.0
    fault = calculate("bus_energy", energy)
    assert [c["status"] for c in fault["result"]["candidates"]] == [
        "FAIL",
        "PASS",
        "FAIL",
        "FAIL",
    ]
    image(w, "fault-control.png")
    shots.append("fault-control.png")
    d = duty_input(inv, pr, proj)
    d["acceptance"] = duty_evidence.example_acceptance()
    if args.extended:
        d["repair_policy"] = {"design_id": HOT, "cooling_from": [ASSEMBLY]}
        d["test_planning"] = {
            "budget_min": 80,
            "setup_min": 12,
            "overhead_min_per_run": 4,
            "changeover_min": 9,
            "overhead_basis": "QA synthetic rig estimate",
            "specimens": {HOT: "QA-P01", ASSEMBLY: "QA-P02"},
            "resources": {
                name: {"available": True, "source": "QA synthetic resource sheet"}
                for name in ("bench", "instruments", "operator")
            },
        }
    row = calculate("duty_envelope", d, {"inverse_design": parent["id"]})
    archive = out / "customer-study.twb-study.json"
    assert page.save_study(archive)
    html = out / "customer-review.html"
    page.export_report(html)
    assert html.is_file()
    w.hide()
    restored, pg = window()
    timing["open"] = worker(restored, "study_open", lambda: pg.request_open(archive))
    assert {r["kind"]: r["id"] for r in pg.study.runs} == runs
    pg.select_kind("duty_envelope")
    app.processEvents()
    for section, name in (
        [
            ("decision", "joint-design.png"),
            ("repairs", "repair.png"),
            ("test_plan", "test-plan.png"),
        ]
        if args.extended
        else [("queries", "local-duty.png")]
    ):
        v = pg.duty_view
        i = v.section.findData(section)
        assert i >= 0, section
        v.section.setCurrentIndex(i)
        app.processEvents()
        assert v.model.rowCount() > 0, (section, v.count.text())
        if section == "decision":
            v.select_design(ASSEMBLY)
        image(restored, name)
        shots.append(name)
    replays = {k: invoke("replay", archive, run) for k, run in runs.items()}
    assert all(
        r["identical_record"] and r["equal_observations"] and not r["differences"]
        for r in replays.values()
    )

    def file_hash(path):
        return sha256(path.read_bytes()).hexdigest()

    cold_html = out / "review-cold.html"
    invoke("report", archive, cold_html, as_json=False)
    assert file_hash(html) == file_hash(cold_html)
    cold_html.unlink()
    extra = {}
    if args.extended:
        summ = invoke("duty-decision", archive)
        decision = summ["decision"]
        saved_hash = file_hash(archive)
        assert (
            decision["query_model_fit_ids"] == [ASSEMBLY]
            and decision["model_fit_ids"] == []
        )
        extra["joint_cli_schema"] = decision["schema"]

        def brief_pair(current_page, source_path, kind):
            with tempfile.TemporaryDirectory(dir=out) as tmp:
                first = Path(tmp) / "study.html"
                second = Path(tmp) / "from-cold-CLI.html"
                export_selected_brief(current_page, first)
                invoke("duty-brief", source_path, second)
                assert first.read_bytes() == second.read_bytes(), (
                    "GUI/CLI decision sheet disagrees",
                    kind,
                )
                shutil.copy2(first, out / (kind + "-decision.html"))
                return file_hash(first)

        extra["briefs"] = {"mixed": brief_pair(pg, archive, "mixed")}
        numeric = decision_study(pr, proj, open_clause=False)
        numeric_run = numeric.run("duty_envelope")
        na = out / "numeric-brief-source.twb-study.json"
        numeric.save(na)
        timing["reopen_numeric"] = worker(
            restored, "study_open", lambda: pg.request_open(na)
        )
        pg.select_kind("duty_envelope")
        app.processEvents()
        assert pg.study.latest("duty_envelope")["id"] == numeric_run["id"]
        extra["briefs"]["numeric"] = brief_pair(pg, na, "numeric")
        option = row["result"]["repairs"]["design_options"][0]
        card = next(
            c for c in row["result"]["test_plan"]["cards"] if c.get("specimen_id")
        )
        with tempfile.TemporaryDirectory(dir=out) as stage:
            stage = Path(stage)
            child = stage / "proposed-cooler.twb-study.json"
            meta = stage / "acquisition-metadata.json"
            csv = stage / "acquisition-header.csv"
            invoke("duty-apply", archive, option["id"], "--out", child)
            proposed = Study.load(child)
            actual = proposed.latest("duty_envelope")
            assert actual["result"]["decision"]["model_fit_ids"] == []
            replay = invoke("replay", child, actual["id"])
            assert replay["identical_record"] and replay["equal_observations"]
            extra["repair_child"] = {
                "run": actual["id"],
                "task_basis": actual["task"]["basis"],
                "cold_replay": replay,
                "source_archive_unchanged": file_hash(archive) == saved_hash,
            }
            invoke(
                "duty-template",
                archive,
                card["design_ids"][0],
                card["id"],
                meta,
                "--csv-header",
                csv,
            )
            blank = json.loads(meta.read_text())
            assert (
                blank["unit_id"] == card["specimen_id"]
                and len(csv.read_text().splitlines()) == 1
            )
            extra["template"] = {
                "serial": blank["unit_id"],
                "card_id": card["id"],
                "csv_rows_of_observations": 0,
            }
            for fn in (child, meta, csv):
                shutil.copy2(fn, out / fn.name)

    # Use the selected full BOM to make a supplier response with its forecast in a separate ordinary study.
    offer, assembly = inverse_design.configuration(inv, proj, ASSEMBLY)
    offer["commercial"] = money_input(pr, 8000)
    commercial = Study(assembly)
    commercial.set_task("offer", offer)
    rv = commercial.run("offer")
    ca = out / "supplier-offer.twb-study.json"
    commercial.save(ca)
    offer_replay = invoke("replay", ca, rv["id"])
    assert offer_replay["identical_record"] and offer_replay["equal_observations"]
    invoke("report", ca, out / "supplier-response.html", as_json=False)
    assert rv["result"]["commercial"]["status"] == "CONDITIONAL_TARGET"
    result = {
        "environment": source(),
        "qt_platform": app.platformName(),
        "pyside": pyside_version,
        "input_origin": "manufactured QA-EAX-58 RFQ, catalog, active rig assumptions and financing; no physical acquisition",
        "archive_sha256": file_hash(archive),
        "report_sha256": file_hash(html),
        "gui_cold_report_bytes_equal": True,
        "worker_timings": timing,
        "run_ids": runs,
        "cold_cli_replays": replays,
        "images": shots,
        "supplier_replay": offer_replay,
        "supplier_commercial": {
            k: rv["result"]["commercial"][k]
            for k in (
                "origin",
                "currency",
                "confirmed_revenue",
                "conditional_revenue",
                "status",
            )
        },
        **extra,
    }
    (out / "desktop.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    )
    print(json.dumps({"archived": len(runs) + 1, "shots": shots, "status": "OK"}))
    restored.hide()


if __name__ == "__main__":
    main()
