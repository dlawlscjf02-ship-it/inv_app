"""Application-wide state: the active PROJECT (system review R2) - one set of product data for every page - and, from
it, the active drive model and DC source limits.

Editing the drive or the limits on the model page does not detach them from the project: the edit becomes a
modified working copy of the project (``Project.with_section``), so every result still names the product data it
was computed from and results computed before the edit are marked stale.
"""

from __future__ import annotations

import copy

from PySide6.QtCore import QObject, Signal

from .. import api
from .. import service as S
from ..errors import DriveReferenceUnavailable, InputValidationError
from ..io import drive_from_dict
from ..models.components import DriveModel
from ..project import LIMIT_KEYS, Project, builtin_project
from ..scenario import DcSourceLimits  # noqa: F401 - the type of AppState.limits

BUILTIN_DRIVES = ("SYNTH_IPMSM_200KW_REF_V1", "MANUFACTURED_FLUX_MAP_TEST_DRIVE")

# Page inputs that can be populated from synthetic examples when optional product data is missing.
# The analysis banner and saved result must describe only the relevant example forms.
ANALYSIS_EXAMPLES = {
    "ftti": ("TIMING",), "safe_state": ("SAFE_STATE",), "discharge": ("PROTECTION",),
    "thermal_duration": ("THERMAL",), "module_losses": ("MODULE",), "lifetime": ("MISSION", "MODULE"),
    "dc_link_ripple": ("RIPPLE",), "protection": ("PROTECTION",),
    "module_ab": ("EFFICIENCY", "MODULE", "MODULE_SIC", "REDUCER"),
    "efficiency": ("EFFICIENCY", "REDUCER"), "oew": ("OEW",), "emi": ("EMI",),
    "pwm": ("PWM", "MODULE", "MODULE_SIC"), "driveline": ("DRIVELINE",),
}


class AppState(QObject):
    drive_changed = Signal()
    project_changed = Signal()

    def __init__(self, project: Project | None = None):
        super().__init__()
        if project is None:
            try:
                project = builtin_project()
            except DriveReferenceUnavailable:
                # Keep File/Open and the history viewer available on an installation missing its demo pack.
                from ..examples import SYNTHETIC_PROJECT
                project = Project.from_dict(SYNTHETIC_PROJECT, capture_references=False, allow_unavailable_drive=True)
        self.project = project
        self.reload_all_inputs = False
        self.fallbacks: dict = {}               # example -> why the built-in example stood in (section missing)
        self._adopt(self.project)
        self.drive_source = "project" if self.drive is not None else ""

    def _adopt(self, p: Project) -> None:
        spec = p.data("drive") if p.has("drive") else None
        self.drive: DriveModel | None = (drive_from_dict(copy.deepcopy(spec))
                                         if spec is not None and not p.drive_reference_error else None)
        self.drive_spec = spec if self.drive is not None else None
        self.drive_label = (spec.get("builtin") or self.drive.drive_id) if self.drive is not None else ""
        self.limits_dict = p.limits_dict()
        self.limits: DcSourceLimits = p.dc_limits()

    # -- project --------------------------------------------------------------
    def set_project(self, p: Project, *, reload_inputs=False) -> None:
        """Switch the product data of every page (pages reload their product inputs; older results go stale)."""
        self.reload_all_inputs = (reload_inputs or self.project.id != p.id or self.project.origin != p.origin
                                  or self.project.purpose != p.purpose or self.project.has("drive") != p.has("drive"))
        self._adopt(p)
        self.project = p
        if self.reload_all_inputs:
            self.fallbacks = {}
        self.drive_source = "project" if self.drive is not None else ""
        self.project_changed.emit()
        self.drive_changed.emit()
        self.reload_all_inputs = False

    def example(self, name: str) -> dict:
        """Bind the example to the active project. Historical drive demos record fallback; supplier data is explicit."""
        try:
            ex = api.example(name, self.project)
            self.fallbacks.pop(name, None)
            return ex
        except InputValidationError as exc:
            if self.project.purpose == "supplier_offer":
                raise
            self.fallbacks[name] = str(exc)
            return api.example(name)

    def example_inputs(self, analysis: str) -> dict:
        return {name: self.fallbacks[name] for name in ANALYSIS_EXAMPLES.get(analysis, ()) if name in self.fallbacks}

    # -- drive / limits (edits of the project's drive and dc_source sections) ---
    def set_drive(self, spec: dict, label: str | None = None, source: str = "builtin") -> None:
        p = self.project.with_section("drive", spec)             # validates the drive as a project section
        self._adopt(p)
        self.project = p
        self.drive_label = label or self.drive.drive_id
        self.drive_source = source
        self.project_changed.emit()
        self.drive_changed.emit()

    def set_limits(self, d: dict) -> None:
        clean = {k: (None if d.get(k) in (None, "") else float(d[k])) for k in LIMIT_KEYS}
        p = self.project.with_section("dc_source", {**self.project.data("dc_source"), "limits": clean})
        self._adopt(p)
        self.project = p
        self.project_changed.emit()
        self.drive_changed.emit()

    # -- helpers ----------------------------------------------------------------
    def info(self) -> dict:
        return S.drive_info(self.drive) if self.drive is not None else {}

    def speed_max(self) -> float:
        if self.drive is None:
            raise InputValidationError("a drive model is required to obtain its speed range", field="sections.drive")
        lo, hi = self.drive.domain.speed_rpm
        return max(abs(lo), abs(hi))

    def is_flux_map(self) -> bool:
        return self.drive is not None and type(self.drive.motor.flux).__name__ == "FluxMapModel"

    def body(self, *, require_drive=True, **extra) -> dict:
        """Build requests with the current product data. A run's provenance snapshot can omit the drive."""
        b = {"limits": self.limits_dict}
        if self.drive_spec is not None:
            b["drive"] = self.drive_spec
        elif require_drive:
            raise InputValidationError(self.project.drive_reference_error or "this calculation needs the project's drive model",
                                       field="sections.drive")
        b.update(extra)
        return b
