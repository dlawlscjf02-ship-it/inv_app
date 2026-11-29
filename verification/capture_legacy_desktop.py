"""Capture a historical workspace using the released application's own GUI file writers.

Example (run in the detached historical worktree with the GUI dependencies installed):
    QT_QPA_PLATFORM=offscreen PYTHONPATH=src python /path/to/current/verification/capture_legacy_desktop.py /tmp/files

The checked-in archive tests/fixtures/desktop_7556c79.zip holds four unmodified output files.
Timestamps describe the capture session. Verdicts and physical values come from the historical engine.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QFileDialog

from traction_workbench import api
from traction_workbench.desktop.main_window import MainWindow
from traction_workbench.extensions.faultsim import campaign
from traction_workbench.extensions.faultsim.study import scenario
from traction_workbench.i18n import set_language


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    out = parser.parse_args().output
    base = Path(api.__file__).resolve().parents[2]
    sha = subprocess.check_output(["git", "-C", str(base), "rev-parse", "HEAD"], text=True).strip()
    if sha != "7556c79dae8100051b8a8e136107134107e3adbc":
        parser.error("PYTHONPATH must point at the historical checkout")
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    app.setProperty("twb_selftest", True)
    set_language("ko")
    window = MainWindow()
    project = window.state.project.as_revision("LEGACY-A", "independent compatibility fixture from baseline")
    window.state.set_project(project)
    window.pages["decision"].torque.setValue(123.5)
    page = window.pages["fault_sim"]
    page.set_scenario(scenario("sw_short_ls"))
    with patch.object(QFileDialog, "getSaveFileName", return_value=(str(out / "scenario.json"), "")):
        page._save_scenario()
    saved = json.loads((out / "scenario.json").read_text(encoding="utf-8"))["scenario"]
    product = api.fault_product(project)
    run = campaign.run_one(product, saved)
    assert "FAIL" in run["verdicts"].values()
    page.counterexamples = [campaign.counterexample_record(product, saved, run)]
    assert page.counterexamples[0]["code"]["dirty"] is False
    with patch.object(QFileDialog, "getSaveFileName", return_value=(str(out / "counterexamples.json"), "")):
        page._cx_save()
    window.pages["project"].save_project(str(out / "project.json"))
    assert window.save_workspace(str(out / "legacy.twb-workspace.json"))
    window.close()


if __name__ == "__main__":
    main()
