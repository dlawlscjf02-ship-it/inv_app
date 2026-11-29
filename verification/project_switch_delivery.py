"""Observe a real decision result finishing just after the active Qt window switches projects.

Run with QT_QPA_PLATFORM=offscreen and PYTHONPATH pointing to the checkout to compare.
The JSON output records the original project, any delivered result's project label and the worker outcome.
"""
from __future__ import annotations

import json
import platform
import threading
import time
from dataclasses import replace

import PySide6
from PySide6.QtWidgets import QApplication

from traction_workbench import __version__, service
from traction_workbench.desktop.main_window import MainWindow


def _until(app, complete):
    end = time.monotonic() + 60
    while not complete():
        if time.monotonic() > end:
            raise TimeoutError("decision worker did not reach the expected checkpoint")
        app.processEvents()
        time.sleep(0.002)
    app.processEvents()


def main():
    app = QApplication([])
    app.setProperty("twb_selftest", True)
    window = MainWindow()
    window.runner.synchronous = False
    case = window.pages["decision"]._case()[0]
    before = window.state.project
    computed, release = threading.Event(), threading.Event()
    delivered, outcomes = [], []
    main_thread = threading.get_ident()

    def calculate(progress, snapshot):
        record = service.evaluate_case(snapshot)
        computed.set()
        if not release.wait(60):
            raise TimeoutError("decision delivery was not released")
        return {"record": record}

    def show(output):
        delivered.append({"project_id": output["project_usage"]["project_id"],
                          "gui_thread": threading.get_ident() == main_thread})

    window.runner.task_finished.connect(lambda key, state: outcomes.append(state))
    try:
        window.runner.run("decision", "project switch probe", calculate, show, case)
        _until(app, computed.is_set)
        window.state.set_project(replace(before, id="AFTER"))
        release.set()
        _until(app, lambda: not window.runner.busy())
        print(json.dumps({"software": __version__, "python": platform.python_version(), "pyside": PySide6.__version__,
                          "computed_project": before.id, "opened_project": window.state.project.id,
                          "delivered": delivered, "outcomes": outcomes}, indent=2))
    finally:
        release.set()
        window.close()


if __name__ == "__main__":
    main()
