"""Data roots for the source checkout, PyInstaller and a regular wheel install."""
from __future__ import annotations

import sys
from importlib import metadata
from pathlib import Path


def data_roots():
    frozen = getattr(sys, "_MEIPASS", None)
    if frozen:
        yield Path(frozen)
    module_parent = Path(__file__).resolve().parents[1]
    if module_parent.name == "src":
        yield module_parent.parent
    # pip --target moves both the module and share/ into its destination. RECORD
    # may still point outside the relocated directory at a removed staging prefix.
    yield module_parent / "share" / "traction-workbench"
    # Normal and --user installations record data paths relative to site-packages.
    try:
        installed = metadata.distribution("traction-workbench")
    except metadata.PackageNotFoundError:
        return
    marker = ("traction-workbench", "reference", "traction_workbench_spec_v1", "manifest.json")
    for item in installed.files or ():
        if item.parts[-4:] == marker:
            yield Path(installed.locate_file(item)).resolve().parents[2]
            return
