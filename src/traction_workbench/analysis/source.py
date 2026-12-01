"""Optional DC source coupling (engineering review 6198099, priority 2).

The requirement's Vdc is normally the INVERTER DC TERMINAL voltage: a customer's guaranteed minimum terminal voltage
already contains the source drop and nothing is subtracted again.  When only the battery open-circuit voltage (OCV)
is known, the terminal voltage follows from a declared Thevenin source

    V_inv = V_oc - R_eq * I_dc,   I_dc = P_dc / V_inv   ->   V_inv^2 - V_oc V_inv + R_eq P_dc = 0,

with P_dc the policy point's DC power at V_inv (the point depends on the voltage it gets): the upper root
V_inv = (V_oc + sqrt(V_oc^2 - 4 R_eq P_dc)) / 2 is the operating point.  Signs follow the port convention: motoring
P_dc > 0 lowers the terminal voltage, regeneration P_dc < 0 raises it above V_oc.

Losses are passive, so every operating point has P_dc >= P_shaft. For the declared Thevenin law (i) the source
delivers at most max I(V_oc - R_eq I) over the characterised current interval, and (ii) no operating point
under this law sees a terminal voltage above V_hi = (V_oc + sqrt(V_oc^2 - 4 R_eq P_shaft))/2
- above the OCV for regeneration (engineering review 2 of 63a2b61, F-04 / F-14).

The fixed point is found by iterating V <- f(V) (the upper root at the policy point's P_dc(V)) DOWNWARD from V_hi.
With the I^2-form loss (quadratic surrogate: on the torque curve P_dc depends on I^2 only) the minimum current can
only fall as the voltage budget grows, so f is non-decreasing and f(V_hi) <= V_hi: the iterates fall monotonically
and never pass below the largest fixed point V* (the stable, highest-voltage operating point).  The iteration either
converges to V*, or reaches an iterate without a policy point - electrical feasibility only shrinks with the voltage
budget, so then no fixed point exists (a proof).  Without the I^2 form (datasheet module loss, Vdc-dependent switching)
the same iteration runs, but leaving the existence set proves nothing.  Electrical infeasibility AT V_hi is a proof
for every loss model.  Outside the declared validity of the source model (OCV range, DC current range where R_eq was
characterised) nothing is resolved.  No electrochemical model.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from ..errors import InputValidationError
from ..scenario import Scenario
from ..settings import DEFAULT_SETTINGS, NumericalSettings
from ..solvers.policy import PolicyEvaluator
from ..status import Status
from ..validation import finite as _finite, integer, interval

MAX_TRANSFER_REL_TOL = 1e-12       # relative band around V_oc^2 / (4 R_eq): the proof and the root share it


@dataclass(frozen=True)
class TheveninSource:
    R_eq_ohm: float
    basis: str
    valid_current_A: tuple | None = None         # (I_min, I_max) signed DC current (charge < 0) where R_eq holds
    valid_ocv_V: tuple | None = None
    label: str = ""

    def __post_init__(self):
        r = _finite("R_eq_ohm", self.R_eq_ohm)
        if r < 0:
            raise InputValidationError("the source resistance must be >= 0", field="R_eq_ohm")
        object.__setattr__(self, "R_eq_ohm", r)
        if not isinstance(self.basis, str) or not self.basis.strip():
            raise InputValidationError("a source model needs its basis (pack data / measurement at SOC, temperature)",
                                       field="source.basis")
        for name in ("valid_current_A", "valid_ocv_V"):
            v = getattr(self, name)
            if v is not None:
                object.__setattr__(self, name, interval(name, v))

    def max_transfer_W(self, V_oc: float) -> float:
        """Maximum discharge power of the declared law within its characterised current range."""
        R = self.R_eq_ohm
        if self.valid_current_A is None:
            return math.inf if R == 0 else V_oc ** 2 / (4.0 * R)
        low, high = self.valid_current_A
        current = high if R == 0 else min(max(V_oc / (2.0 * R), low), high)
        return max(0., current * (V_oc - R * current))

    def describe(self) -> dict:
        return {"kind": "thevenin", "R_eq_ohm": self.R_eq_ohm, "basis": self.basis,
                "valid_current_A": self.valid_current_A, "valid_ocv_V": self.valid_ocv_V, "label": self.label}


def _upper_root(V_oc: float, R: float, P: float) -> float:
    return 0.5 * (V_oc + math.sqrt(V_oc ** 2 - 4.0 * R * P))


def _check_source_current(result: dict, source: TheveninSource) -> dict:
    if source.valid_current_A is None:
        return result
    current = result["I_dc_A"]
    if current is None:
        return {**result, "status": "NOT_RESOLVED", "reason": "I_dc is unknown within a bounded source model"}
    if not source.valid_current_A[0] <= current <= source.valid_current_A[1]:
        return {**result, "status": "OUTSIDE_SOURCE_MODEL",
                "reason": f"I_dc {current:.4g} A outside the current range {list(source.valid_current_A)} A "
                          "where the source was characterised"}
    return result


def _source_exclusion(result, scenario, source, shaft_W, reason):
    """A contradiction of a finite calibration domain can exclude only currents covered by that law."""
    domain = source.valid_current_A
    ceiling = result["max_transfer_W"]
    if domain is not None:
        limits = scenario.source_limits
        if (limits.discharge_power_max_W is not None and
                shaft_W > limits.discharge_power_max_W * (1 + MAX_TRANSFER_REL_TOL)):
            ceiling = limits.discharge_power_max_W
            reason = (f"The requested {shaft_W:.6g} W shaft power exceeds the declared {ceiling:.6g} W "
                      "terminal discharge power rating even before drive losses.")
        else:
            # Positive shaft power requires nonnegative DC current. With negative shaft power,
            # losses can still consume the mechanical input: both current signs are possible.
            low = 0. if shaft_W >= 0 else -(limits.charge_current_max_A if limits.charge_current_max_A is not None else math.inf)
            high = limits.discharge_current_max_A if limits.discharge_current_max_A is not None else math.inf
            if domain[0] > low or high > domain[1]:
                return {**result, "status": "OUTSIDE_SOURCE_MODEL",
                        "reason": f"No solution of the declared source law in its characterised range {list(domain)} A. "
                                  "Source behaviour at other admissible currents needs evidence. " + reason}
            reason += f" The declared DC current ratings restrict all admissible currents to [{low:g}, {high:g}] A."
    return {**result, "status": "NO_SOLUTION", "shaft_power_ceiling_W": ceiling, "reason": reason}


def _source_point(solution):
    """A conditional witness can illustrate the drive, but cannot close a source loop."""
    pt = solution.point
    if pt is None or solution.model_issues or pt.Tshaft_Nm is None:
        return None
    if not dict(solution.acceptance).get("passed"):
        return None
    if not dict(solution.certificates).get("minimum_current", {}).get("certified"):
        return None
    return pt


def resolve_terminal_voltage(drive, scenario: Scenario, source: TheveninSource, T_request: float,
                             settings: NumericalSettings = DEFAULT_SETTINGS, max_iter: int = 200,
                             tol_V: float = 1e-6) -> dict:
    """The inverter terminal voltage of the policy point for ``T_request`` when ``scenario.Vdc_V`` is the source OCV.

    status: RESOLVED | NO_SOLUTION (proven: the shaft power exceeds the source's maximum transfer, or no operating
    point exists at any terminal voltage the source can give) | NOT_RESOLVED (neither resolved nor proven absent) |
    OUTSIDE_SOURCE_MODEL (OCV or the resulting current outside the declared validity).  ``V_terminal_max_V`` is the
    model-free ceiling V_hi; ``history_V`` the iterates from it; ``monotone`` whether the I^2 argument holds."""
    max_iter = integer("source.max_iter", max_iter, 1)
    tol_V = _finite("source.tol_V", tol_V)
    if tol_V <= 0:
        raise InputValidationError("iteration tolerance must be positive", field="source.tol_V")
    T_request = _finite("T_request_Nm", T_request)
    V_oc = float(scenario.Vdc_V)
    R = source.R_eq_ohm
    out = {"V_oc_V": V_oc, "R_eq_ohm": R, "source": source.describe(), "max_transfer_W": source.max_transfer_W(V_oc)}
    if source.valid_ocv_V is not None and not (source.valid_ocv_V[0] <= V_oc <= source.valid_ocv_V[1]):
        return {**out, "status": "OUTSIDE_SOURCE_MODEL",
                "reason": f"OCV {V_oc:g} V outside the source model's validity {list(source.valid_ocv_V)} V"}
    w = scenario.speed_rpm * 2.0 * math.pi / 60.0
    p_shaft = T_request * w
    p_max = out["max_transfer_W"]
    # The observed range gives a necessary power bound. The double root of the
    # quadratic is a different boundary when its vertex is outside that range.
    band = MAX_TRANSFER_REL_TOL * p_max if math.isfinite(p_max) else math.inf
    if math.isfinite(p_max) and p_shaft > p_max + band:
        scope = "in the characterised current range" if source.valid_current_A is not None else "under the declared source law"
        reason = f"The shaft power {p_shaft:.6g} W exceeds the maximum DC power {p_max:.6g} W {scope} before drive losses."
        return _source_exclusion({**out, "P_shaft_W": p_shaft}, scenario, source, p_shaft, reason)
    full_peak = math.inf if R == 0 else V_oc ** 2 / (4.0 * R)
    if math.isfinite(full_peak) and p_shaft >= full_peak * (1 - MAX_TRANSFER_REL_TOL):
        return {**out, "status": "NOT_RESOLVED", "P_shaft_W": p_shaft, "boundary": True,
                "reason": f"the shaft power {p_shaft:.6g} W equals the source's maximum transfer V_oc^2 / (4 R_eq) = "
                          f"{full_peak:.6g} W within the numerical tolerance ({MAX_TRANSFER_REL_TOL:g} relative): only a "
                          f"lossless drive at V_oc / 2 could meet it - neither proven impossible nor resolved"}
    if R == 0.0:
        # an ideal source: the terminal voltage is the OCV whatever the point draws - the drive side decides alone
        pt = _source_point(PolicyEvaluator(drive, scenario, settings).solve(T_request))
        pdc = None if pt is None else pt.Pdc_W
        return _check_source_current({
            **out, "status": "RESOLVED", "V_terminal_V": V_oc, "V_terminal_max_V": V_oc, "sag_V": 0.0,
            "P_dc_W": pdc, "I_dc_A": None if pdc is None else pdc / V_oc, "iterations": 0, "history_V": [V_oc],
            "residual_V": 0.0, "method": "ideal source (R_eq = 0): no drop",
            "direction": "unknown" if pdc is None else "none" if pdc == 0 else "discharge" if pdc > 0 else "charge",
        }, source)
    V_hi = _upper_root(V_oc, R, p_shaft)
    out.update({"P_shaft_W": p_shaft, "V_terminal_max_V": V_hi,
                "bound": f"Under the declared source law P_dc >= P_shaft = {p_shaft:.4g} W (passive losses), "
                         f"giving V_hi = {V_hi:.4g} V as the terminal ceiling within the model domain"
                         + (" (above the OCV: regeneration)" if V_hi > V_oc else "")})
    ev = PolicyEvaluator(drive, scenario.with_(Vdc_V=V_hi), settings)
    monotone = ev.k.i2_dc is not None and not ev.k.pointwise_loss
    out["monotone"] = monotone
    out["method"] = ("fixed-point iteration downward from V_hi; " + (
        "I^2-form loss: the map is non-decreasing, so the iterates fall to the largest fixed point and an iterate "
        "without a policy point proves that none exists" if monotone else
        f"{ev.k.loss_label}: no I^2 monotonicity - an iterate without a policy point proves nothing"))
    sol = ev.solve(T_request)
    V, hist = V_hi, [V_hi]
    for k in range(max_iter):
        pt = _source_point(sol)
        if pt is None or pt.Pdc_W is None:
            elec = sol.electrical.status
            proven = sol.point is None and elec is Status.INFEASIBLE and (k == 0 or monotone)
            where = (f"at V_hi = {V_hi:.4g} V, the highest terminal voltage any operating point can see on this "
                     f"source" if k == 0 else f"at the iterate {V:.4g} V (iterating down from V_hi = {V_hi:.4g} V)")
            if proven:
                reason = (f"no electrical solution {where}; the voltage budget only shrinks below it"
                          + ("" if k == 0 else ", and with the I^2-form loss every fixed point would lie at "
                                               "or below each iterate")
                          + f": no operating point exists on this source law (no operating point can see more "
                            f"than {V_hi:.4g} V at this shaft power under that law)")
                return _source_exclusion({**out, "V_last_V": V, "iterations": k, "history_V": hist},
                                         scenario, source, p_shaft, reason)
            probs = [] if pt is None else list((pt.inverter_loss_detail or {}).get("problems") or [])
            qualifiers = [i.message for i in sol.model_issues]
            explanation = "; ".join(qualifiers) if qualifiers else sol.policy_claim.detail
            why = (f"P_dc is not established ({ev.k.loss_label}" + (f": {'; '.join(probs)}" if probs else "") + ")"
                   if pt is not None else
                   f"the policy point is not established ({sol.policy_claim.status.value}: "
                   f"{explanation})")
            return {**out, "status": "NOT_RESOLVED", "V_last_V": V, "iterations": k, "history_V": hist,
                    "reason": f"{why} {where}"
                              + ("" if k == 0 or monotone else f" - without the I^2 argument ({ev.k.loss_label}) "
                                                                "this does not prove that no fixed point exists")
                              + f"; no operating point can see more than {V_hi:.4g} V at this shaft power"}
        disc = V_oc ** 2 - 4.0 * R * pt.Pdc_W
        if disc < 0:
            trial = {**out, "V_last_V": V, "iterations": k, "history_V": hist, "P_dc_W": pt.Pdc_W}
            reason = (f"P_dc {pt.Pdc_W:.4g} W at {V:.4g} V exceeds the source law's quadratic maximum "
                      f"{full_peak:.4g} W.")
            if monotone:
                return _source_exclusion(trial, scenario, source, p_shaft, reason +
                                         " With the I^2-form loss P_dc only grows as voltage falls.")
            return {**trial, "status": "NOT_RESOLVED", "reason": reason}
        V_new = _upper_root(V_oc, R, pt.Pdc_W)
        if monotone and V_new > V + max(tol_V, 1e-9 * V):
            monotone = False          # a numerically non-monotone step (e.g. an uncertified point): no proof from here
            out["monotone"] = False
        hist.append(V_new)
        if abs(V_new - V) <= tol_V:
            V = V_new
            break
        V = V_new
        sol = PolicyEvaluator(drive, scenario.with_(Vdc_V=V), settings).solve(T_request)
    else:
        return {**out, "status": "NOT_RESOLVED", "V_last_V": V, "iterations": max_iter, "history_V": hist,
                "reason": f"the terminal-voltage iteration from V_hi = {V_hi:.4g} V did not converge in {max_iter} "
                          f"steps (last change {abs(hist[-1] - hist[-2]):.3g} V) - close to the source's maximum "
                          f"transfer the map is ill-conditioned"}
    # the point AT the resolved voltage (the one the requirement is judged at); at a capability edge it can be lost
    sol = PolicyEvaluator(drive, scenario.with_(Vdc_V=V), settings).solve(T_request)
    pt = _source_point(sol)
    if pt is None or pt.Pdc_W is None:
        return {**out, "status": "NOT_RESOLVED", "V_last_V": V, "iterations": len(hist) - 1, "history_V": hist,
                "reason": f"at the fixed point {V:.6g} V the policy point is not established "
                          f"({sol.policy_claim.status.value}: {sol.policy_claim.detail})"}
    I = pt.Pdc_W / V
    residual = V - V_oc + R * I
    if not math.isfinite(residual) or abs(residual) > tol_V:
        return {**out, "status": "NOT_RESOLVED", "V_last_V": V, "residual_V": residual,
                "iterations": len(hist) - 1, "history_V": hist,
                "reason": f"source port residual {residual:.6g} V exceeds {tol_V:g} V at the returned point"}
    steps = [abs(b - a) for a, b in zip(hist, hist[1:])]
    ratio = next((steps[i + 1] / steps[i] for i in range(len(steps) - 2, -1, -1)
                  if steps[i] > 100 * tol_V and i + 1 < len(steps)), None)
    res = {**out, "status": "RESOLVED", "V_terminal_V": V, "I_dc_A": I, "P_dc_W": pt.Pdc_W,
           "sag_V": V_oc - V, "residual_V": residual, "iterations": len(hist) - 1, "history_V": hist, "contraction": ratio,
           "direction": "discharge" if pt.Pdc_W > 0 else "charge" if pt.Pdc_W < 0 else "none",
           "fixed_point": ("the largest fixed point (approached from above: stable)" if out["monotone"] else
                           "a fixed point (the I^2 argument does not hold: uniqueness not shown)")}
    return _check_source_current(res, source)


def source_from_dict(d: dict | None) -> TheveninSource | None:
    if not d:
        return None
    kind = str(d.get("kind", "thevenin")).lower()
    if kind != "thevenin":
        raise InputValidationError("source model kind must be 'thevenin' (no electrochemical model)",
                                   field="source_model.kind")
    if d.get("R_eq_mohm") in (None, "") and d.get("R_eq_ohm") in (None, ""):
        raise InputValidationError("the Thevenin source needs R_eq (R_eq_mohm or R_eq_ohm)", field="source_model")
    R = (_finite("R_eq_ohm", d["R_eq_ohm"]) if d.get("R_eq_ohm") not in (None, "")
         else _finite("R_eq_mohm", d["R_eq_mohm"]) * 1e-3)
    if d.get("R_eq_ohm") not in (None, "") and d.get("R_eq_mohm") not in (None, ""):
        ohms = _finite("R_eq_mohm", d["R_eq_mohm"]) * 1e-3
        if not math.isclose(ohms, R, rel_tol=4 * math.ulp(1.), abs_tol=0.):
            raise InputValidationError("ohm and milliohm source resistances disagree", field="source_model")
    return TheveninSource(R, d.get("basis", ""), d.get("valid_current_A"), d.get("valid_ocv_V"),
                          str(d.get("label", "")))
