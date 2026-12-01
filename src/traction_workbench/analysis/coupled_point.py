"""Static minimum-current point with optional DC source and winding equilibrium.

A terminal-voltage specification already includes any upstream drop. With an OCV
specification the source is solved again at each trial winding temperature. The
lumped winding receives the three-phase copper loss exactly once. This equilibrium
screen does not assign a transient rating, time to limit, or junction temperature.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .. import progress
from ..errors import InputValidationError
from ..models.components import DriveModel
from ..physics import DriveKernel
from ..scenario import Scenario
from ..solvers.policy import PolicyEvaluator
from ..solvers.screens import em_torque_vs_current_limit
from ..validation import finite, integer
from .source import TheveninSource, resolve_terminal_voltage

SOURCE_TOL_V = 1e-6
THERMAL_TOL_K = 1e-6


@dataclass(frozen=True)
class WindingEquilibrium:
    R_K_per_W: float
    limit_C: float
    basis: str

    def __post_init__(self):
        r = finite("winding_thermal.R_K_per_W", self.R_K_per_W)
        if r < 0:
            raise InputValidationError("thermal resistance must be nonnegative", field="winding_thermal.R_K_per_W")
        if not isinstance(self.basis, str) or not self.basis.strip():
            raise InputValidationError("state the source of the winding-to-coolant path", field="winding_thermal.basis")
        object.__setattr__(self, "R_K_per_W", r)
        object.__setattr__(self, "limit_C", finite("winding_thermal.limit_C", self.limit_C))


def coupled_point(drive: DriveModel, scenario: Scenario, torque_Nm: float, *,
                  source: TheveninSource | None = None, winding: WindingEquilibrium | None = None,
                  max_iterations: int = 80) -> dict:
    """At a specified shaft torque. Scenario voltage is OCV iff a source is passed."""
    torque_Nm = finite("shaft_torque_Nm", torque_Nm)
    iterations = integer("max_iterations", max_iterations, 1)
    coolant = scenario.coolant_temp_C
    temperature = scenario.winding_temp_C
    if winding is not None:
        if coolant is None or temperature is not None:
            raise InputValidationError("equilibrium needs coolant_temp_C and solves its own winding_temp_C",
                                       field="winding_thermal")
        temperature = coolant
    out = {"verdict": "UNKNOWN", "reason": "", "metrics": {"current_rating_A": drive.inverter.current_limit_A_peak},
           "conditions": scenario.describe(),
           "shaft_torque_Nm": torque_Nm, "witness": None, "policy": None, "active": [], "violations": [],
           "source": None, "thermal": None, "thermal_iterations": 0}
    if source is not None:
        # Scenario carries the input boundary into the solver. Its generic
        # description assumes a terminal port, so relabel the supplied OCV.
        out["conditions"]["V_oc_V"] = scenario.Vdc_V
        out["conditions"]["Vdc_V_inverter_dc_terminal"] = None
    if winding is not None and coolant > winding.limit_C:
        out.update(verdict="FAIL", reason="coolant alone exceeds the winding limit; copper heat is nonnegative",
                   thermal={"coolant_C": coolant, "limit_C": winding.limit_C, "basis": winding.basis},
                   violations=["WINDING_TEMPERATURE"])
        return out
    # A positive winding resistance makes an electrical failure at a TRIAL temperature inconclusive.
    temperature_is_boundary = winding is None or winding.R_K_per_W == 0
    if not temperature_is_boundary:
        kernel = DriveKernel(drive, scenario.with_(winding_temp_C=coolant))
        if kernel.kind == "constant_dq" and drive.motor.flux.validity is None and not kernel.issues:
            independent = em_torque_vs_current_limit(kernel, torque_Nm)
            if independent.violated:
                out.update(verdict="FAIL", reason=independent.statement, screens=[independent.to_dict()])
                return out
    probe = None
    with progress.span(iterations if winding else 1, "source and winding equilibrium") as steps:
        for index in range(iterations if winding else 1):
            steps.step()
            sc = scenario.with_(winding_temp_C=temperature)
            if source is not None:
                source_run = resolve_terminal_voltage(drive, sc, source, torque_Nm, tol_V=SOURCE_TOL_V)
                out["source"] = source_run
                if source_run["status"] != "RESOLVED":
                    shaft_bound = torque_Nm * sc.omega_m > source_run.get("shaft_power_ceiling_W", math.inf)
                    if source_run["status"] == "NO_SOLUTION" and (temperature_is_boundary or shaft_bound):
                        out["verdict"] = "FAIL"
                    out["reason"] = source_run["reason"]
                    return out
                sc = sc.with_(Vdc_V=source_run["V_terminal_V"])
            solution = PolicyEvaluator(drive, sc).solve(torque_Nm)
            claim = solution.policy_claim
            out.update(policy=claim.to_dict(), reason=claim.detail,
                       screens=[s.to_dict() for s in solution.screens if s.violated])
            point = solution.point
            if point is None:
                if temperature_is_boundary:
                    out["verdict"] = claim.status.verdict
                return out
            if solution.model_issues or point.Tshaft_Nm is None or not dict(solution.acceptance).get("passed"):
                out["reason"] = "; ".join(i.message for i in solution.model_issues) or claim.detail
                return out
            cert = dict(solution.certificates).get("minimum_current", {})
            if not cert.get("certified"):
                # A direct terminal boundary permits rigorous objectives that
                # depend only on |i| even when the minimiser is not precisely located.
                fixed_terminal = source is None or source.R_eq_ohm == 0
                if not (temperature_is_boundary and fixed_terminal and cert.get("coverage_ok")
                        and cert.get("gap_A") is not None):
                    out["reason"] = claim.detail + " | minimum-current location unresolved for coupled metrics"
                    return out
            if not point.identities_ok:
                out["reason"] = "port power identity failed at the computed point"
                return out
            if winding is None:
                break
            target = coolant + winding.R_K_per_W * point.Pcu_W
            residual = target - temperature
            out["thermal_iterations"] = index + 1
            out["thermal"] = {"temperature_C": temperature, "coolant_C": coolant,
                              "three_phase_copper_loss_W": point.Pcu_W, "R_K_per_W": winding.R_K_per_W,
                              "residual_K": residual, "tolerance_K": THERMAL_TOL_K, "limit_C": winding.limit_C,
                              "basis": winding.basis}
            if residual == 0:
                out["thermal"]["bracket_C"] = [temperature, temperature]
                break
            if not math.isfinite(target):
                out["reason"] = "nonfinite winding equilibrium iterate"
                return out
            if abs(residual) <= THERMAL_TOL_K:
                if probe is not None:
                    prev_t, prev_residual = probe
                    if (residual > 0) != (prev_residual > 0):
                        out["thermal"]["bracket_C"] = sorted([prev_t, temperature])
                        break
                # A small change can be misleading near unit thermal loop gain.
                # Observe the other side within the declared temperature resolution.
                probe = (temperature, residual)
                temperature = max(coolant, temperature + math.copysign(THERMAL_TOL_K, residual))
            else:
                temperature = target
                probe = None
        else:
            out["reason"] = "winding equilibrium did not converge within the declared iteration budget"
            return out

    out.update(verdict=claim.status.verdict, witness=point.to_dict(),
               active=[c.name for c in point.active()], violations=[c.name for c in point.violations()])
    out["conditions"]["Vdc_V_inverter_dc_terminal"] = point.Vdc_V
    metrics = {"current_rating_A": drive.inverter.current_limit_A_peak,
               "current_margin_A": drive.inverter.current_limit_A_peak - point.i_peak_A,
               "voltage_margin_V": point.voltage_margin_V, "current_peak_A": point.i_peak_A,
               "terminal_voltage_V": point.Vdc_V, "dc_current_A": point.Idc_A,
               "copper_loss_W": point.Pcu_W, "inverter_loss_W": point.Pinv_W,
               "drive_loss_W": (None if point.Pinv_W is None or point.Prot_W is None
                               else point.Pcu_W + point.Pinv_W + point.Prot_W)}
    if source is not None and point.Idc_A is not None and metrics["drive_loss_W"] is not None:
        metrics["source_loss_W"] = source.R_eq_ohm * point.Idc_A ** 2
        metrics["system_loss_W"] = metrics["drive_loss_W"] + metrics["source_loss_W"]
        # Check the complete power boundary, including the source. Convert the
        # source-voltage residual tolerance to watts at the observed DC current.
        src_tol = abs(point.Idc_A) * SOURCE_TOL_V
        residual = scenario.Vdc_V * point.Idc_A - point.Pshaft_W - metrics["system_loss_W"]
        allowed = point.identity_tolerance_W + src_tol
        out["source_balance"] = {"pack_minus_shaft_and_losses_W": residual, "tolerance_W": allowed}
        if not math.isfinite(residual) or abs(residual) > allowed:
            out.update(verdict="UNKNOWN", reason="combined source and shaft port residual exceeds tolerance")
            return out
    if winding is not None:
        margin = winding.limit_C - temperature
        lo, hi = out["thermal"]["bracket_C"]
        metrics.update(winding_temp_C=temperature, winding_margin_K=margin)
        if winding.limit_C < lo:
            out.update(verdict="FAIL", reason="steady winding estimate exceeds the declared model limit")
            out["violations"].append("WINDING_TEMPERATURE")
        elif winding.limit_C < hi and out["verdict"] == "PASS":
            out.update(verdict="UNKNOWN", reason="winding margin lies inside the equilibrium resolution")
    out["metrics"] = metrics
    out["numerical_intervals"] = {}
    if cert.get("gap_A", 0.) > 0:
        # A traced map point can satisfy the solver's location tolerance while
        # still having a nonzero minimum-current bracket. Do not rank another
        # quantity more finely than we can bound it at the actual policy point.
        low, high = cert["lower_bound_I_A"], point.i_peak_A
        out["minimum_current_bracket_A"] = [low, high]
        bounds = {k: None for k in metrics}
        bounds["current_rating_A"] = [metrics["current_rating_A"]] * 2
        fixed_terminal = source is None or source.R_eq_ohm == 0
        if fixed_terminal:
            bounds["terminal_voltage_V"] = [point.Vdc_V] * 2
        if fixed_terminal and temperature_is_boundary:
            rating = metrics["current_rating_A"]
            bounds.update(current_peak_A=[low, high], current_margin_A=[rating - high, rating - low])
            lo_copper = point.Pcu_W * (low / high)**2 if high > 0 else 0.
            bounds["copper_loss_W"] = [lo_copper, point.Pcu_W]
            if drive.inverter.loss is not None and point.Pdc_W is not None:
                lo_inv = float(drive.inverter.loss.loss(low**2))
                lo_loss = lo_copper + lo_inv + point.Prot_W
                bounds.update(inverter_loss_W=[lo_inv, point.Pinv_W], drive_loss_W=[lo_loss, metrics["drive_loss_W"]],
                              dc_current_A=[(lo_loss + point.Pshaft_W) / point.Vdc_V, point.Idc_A])
                if source is not None:
                    bounds.update(source_loss_W=[0., 0.], system_loss_W=bounds["drive_loss_W"])
            if winding is not None:
                for key in ("winding_temp_C", "winding_margin_K"):
                    bounds[key] = [metrics[key]] * 2
        else:
            out.update(verdict="UNKNOWN", reason="the sampled current bracket has no propagated source/thermal bound")
        out["numerical_intervals"] = bounds
    return out
