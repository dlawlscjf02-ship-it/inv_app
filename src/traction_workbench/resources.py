"""Data roots for the source checkout, PyInstaller and a regular wheel install."""
from __future__ import annotations

import sys
from importlib import metadata
from pathlib import Path


def data_roots():
    frozen = getattr(sys, "_MEIPASS", None)
    if frozen:
        yield Path(frozen)
    yield Path(__file__).resolve().parents[2]
    # RECORD uses paths relative to site-packages. Resolving the recorded data file also
    # handles --user and --target installs where the wheel's data root is not sys.prefix.
    try:
        installed = metadata.distribution("traction-workbench")
    except metadata.PackageNotFoundError:
        return
    marker = ("traction-workbench", "reference", "traction_workbench_spec_v1", "manifest.json")
    for item in installed.files or ():
        if item.parts[-4:] == marker:
            yield Path(installed.locate_file(item)).resolve().parents[2]
            return
