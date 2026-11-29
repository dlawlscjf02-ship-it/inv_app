"""Safety requirements on the simulated trajectory: SG -> FSR -> TSR, judged on the PLANT TRUTH.

The monitors of the simulation are safety mechanisms (they read sensors); the requirements here are the judge (they
read the true torque, currents and voltages).  A requirement never passes because a mechanism fired, only because the
physical quantity stayed where the requirement allows it.

Requirement structure (project data):

* safety goal (SG): text, ASIL, FTTI, the hazard it addresses (``accel`` / ``decel`` torque, ``component``, ...),
  its safe state and operating situation (declared text) and optionally a vehicle-level criterion;
* functional safety requirement (FSR): the SG(s) it serves, its ASIL, the mechanisms allocated to it, the declared
  FDTI and FRTI budgets, which TSR defines its physical safe condition, the driver warning / degradation and the
  verification methods (declared);
* technical safety requirement (TSR): one criterion on one physical quantity with its allowed range, time origin,
  time window and hold / tolerance condition, its ASIL, the element it is allocated to (HW / SW part), the
  verification methods and the rationale of its value (declared):

  ``torque_window``      the true shaft torque inside a dynamic window around the vehicle's request: the union
                         of [T - w, T + w] around every request value of the last ``delay_s`` (message period and
                         latency) and around the delayed request's first-order response (``response_tau_s``),
                         w = max(abs, rel |T|); with ``reduction_allowed`` any torque between zero and the request
                         is acceptable (loss of propulsion is an availability matter); side ``accel`` / ``decel`` /
                         ``both`` relative to the direction of motion; a violation is an excursion longer than
                         ``tolerance_s`` or an excess impulse above ``impulse_Nms``;
  ``bound``              a quantity (v_dc, |i_phase|, battery charging current, torque, |torque|, speed, the
                         d-axis current i_d - demagnetisation -, the braking torque opposing the rotation) within
                         [min, max], optionally tolerated for ``tolerance_s``;
  ``safe_state``         after the origin (detection or fault) the conditions (|T| <= x, |i| <= y, v_dc <= z,
                         bridge state in a set) are reached within ``within_s`` and then hold for ``hold_s``;
  ``no_false_reaction``  without a fault, no mechanism detects and nothing reacts (availability / nuisance);
  ``timing``             the FSR's measured FDTI / FRTI / FHTI against its budgets and the SG's FTTI.

Event definitions (one trajectory):

  t_F  the injection time of the first PRIMARY fault (latent faults - a disabled mechanism, a lost path, a welded
       contactor - are injected earlier and wait for a demand);
  t_V  the first violation onset of a hazard-related TSR of the FSR at or after t_F;
  t_D  the first detection at or after t_F by a mechanism ALLOCATED to the FSR (a mechanism's trip, not its
       reaction);
  t_R  the first reaction actuation at or after t_D;
  t_S  the first instant at or after t_D from which the FSR's safe condition holds for its hold time;
  FDTI = t_D - t_F,  FRTI = t_S - t_D,  FHTI = t_S - t_F.

Verdicts carry their scope (``scenario``: this trajectory only), the evidence (times, values, sample resolution) and
the model dependencies.  A violation observed on the valid part of the trajectory is a FAIL even when the run later
leaves the model; the model's end before the window closes, a horizon too short for a hold, or a margin inside the
numerical / model allowance is UNKNOWN - never a PASS.  Inverter-level evidence is not a vehicle safety approval.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from ...errors import InputValidationError
from .labels import fault_text, quantity_label

_trapezoid = getattr(np, "trapezoid", None) or np.trapz      # numpy < 2.0 compatibility
CRITERIA = ("torque_window", "bound", "safe_state", "no_false_reaction", "timing")
QUANTITIES = {"v_dc": "V", "i_phase_abs": "A", "i_bat_charge": "A", "torque": "N*m", "torque_abs": "N*m",
              "speed": "rpm", "i_d": "A", "torque_brake": "N*m"}
# torque = shaft torque (air gap minus rotational loss); torque_brake = the shaft torque opposing the rotation
ASIL_LEVELS = ("QM", "A", "B", "C", "D")
VERIFICATION_METHODS = ("simulation", "analysis", "review", "HIL", "bench test", "vehicle test", "fault injection")
LATENT_KINDS = ("mechanism_disabled", "path_lost", "contactor_stuck")
PASS, FAIL, UNKNOWN, NA = "PASS", "FAIL", "UNKNOWN", "NOT_APPLICABLE"
ORDER = {FAIL: 3, UNKNOWN: 2, PASS: 1, NA: 0}
BRIDGE_STATES = {"pwm": 0, "asc_low": 1, "asc_high": 2, "six_switch_off": 3, "off": 4}
WINDOW_FIELDS = {"origin", "start_s", "end_s", "tolerance_s"}
CRITERION_FIELDS = {
    "bound": WINDOW_FIELDS | {"quantity", "min", "max"},
    "torque_window": WINDOW_FIELDS | {"side", "abs_Nm", "rel", "delay_s", "response_tau_s",
                                      "reduction_allowed", "impulse_Nms"},
    "safe_state": {"origin", "within_s", "hold_s", "conditions"}, "timing": set(), "no_false_reaction": set(),
}


def _finite(v, field):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise InputValidationError(f"expected a finite number (got {v!r})", field=field)


def _limits(c, field):
    if c.get("quantity") not in QUANTITIES:
        raise InputValidationError(f"quantity must be one of {list(QUANTITIES)}", field=field)
    lo, hi = c.get("min"), c.get("max")
    if lo is None and hi is None:
        raise InputValidationError("a physical bound needs max and/or min", field=field)
    for key in ("min", "max"):
        if c.get(key) is not None:
            _finite(c[key], f"{field}.{key}")
    if lo is not None and hi is not None and lo > hi:
        raise InputValidationError("minimum exceeds maximum", field=field)


@dataclass(frozen=True)
class SafetyGoal:
    sg_id: str
    text: str
    asil: str = ""
    ftti_s: float | None = None
    hazard: str = ""
    vehicle: dict | None = None       # {"max_delta_v_mps": ..} judged on the rigid-driveline indicator
    safe_state: str = ""              # the safe state of the goal (declared text)
    situation: str = ""               # the operating situation of the hazard (declared text)

    def __post_init__(self):
        _positive_time(self.ftti_s, f"safety_goals.{self.sg_id}.ftti_ms", "the FTTI")
        if self.vehicle and self.vehicle.get("max_delta_v_mps") is not None:
            v = self.vehicle["max_delta_v_mps"]
            field = f"safety_goals.{self.sg_id}.vehicle.max_delta_v_mps"
            _finite(v, field)
            if v < 0:
                raise InputValidationError("expected a nonnegative speed change", field=field)


def _positive_time(v, field: str, what: str) -> None:
    if v is not None and not (math.isfinite(v) and v > 0):
        raise InputValidationError(f"{what} must be a finite time > 0 ms (got {v * 1e3:g} ms)", field=field)


@dataclass(frozen=True)
class FSR:
    fsr_id: str
    sg: tuple
    text: str
    mechanisms: tuple = ()
    fdti_budget_s: float | None = None
    frti_budget_s: float | None = None
    safe_state: str | None = None     # the TSR that defines the physical safe condition
    asil: str = ""
    warning: str = ""                 # driver warning / degradation concept (declared text)
    allocation: tuple = ()            # architectural elements it is allocated to
    verification: tuple = ()          # declared verification methods

    def __post_init__(self):
        _positive_time(self.fdti_budget_s, f"fsr.{self.fsr_id}.fdti_budget_ms", "the FDTI budget")
        _positive_time(self.frti_budget_s, f"fsr.{self.fsr_id}.frti_budget_ms", "the FRTI budget")


@dataclass(frozen=True)
class TSR:
    tsr_id: str
    fsr: str
    text: str
    criterion: dict
    level: str = "inverter"           # inverter | component
    asil: str = ""
    allocation: str = ""              # the HW / SW element that implements it
    verification: tuple = ()
    rationale: str = ""               # where its value comes from

    def __post_init__(self):
        c = self.criterion or {}
        if c.get("type") not in CRITERIA:
            raise InputValidationError(f"criterion type must be one of {CRITERIA}", field=f"tsr.{self.tsr_id}.type")
        for k, v in c.items():                    # times (s inside), window widths: finite and not negative
            if (k.endswith("_s") or k in ("abs_Nm", "rel", "impulse_Nms")) and v is not None:
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
                    shown = f"{v * 1e3:g} ms" if k.endswith("_s") and isinstance(v, (int, float)) else repr(v)
                    key = k[:-2] + "_ms" if k.endswith("_s") else k        # the name in the data
                    raise InputValidationError(f"{key} must be a finite number >= 0 (got {shown})",
                                               field=f"tsr.{self.tsr_id}.criterion.{key}")
        field = f"tsr.{self.tsr_id}.criterion"
        extra = c.keys() - CRITERION_FIELDS[c["type"]] - {"type"}
        if extra:
            raise InputValidationError("unsupported criterion field or unit: " + ", ".join(sorted(extra)), field=field)
        if c["type"] in ("bound", "torque_window"):
            if c.get("origin", "t0") not in ("t0", "fault", "detection"):
                raise InputValidationError("origin must be t0, fault or detection", field=f"{field}.origin")
            if c.get("end_s") is not None and c["end_s"] < (c.get("start_s") or 0.0):
                raise InputValidationError("window end precedes its start", field=f"{field}.end_ms")
        if c["type"] == "bound":
            _limits(c, field)
        if c["type"] == "torque_window":
            if "reduction_allowed" in c and not isinstance(c["reduction_allowed"], bool):
                raise InputValidationError("expected true or false", field=f"{field}.reduction_allowed")
            if c.get("side", "both") not in ("accel", "decel", "both"):
                raise InputValidationError("side must be accel, decel or both", field=f"tsr.{self.tsr_id}.side")
            if c.get("abs_Nm") is None:
                raise InputValidationError("a torque window needs abs_Nm", field=f"tsr.{self.tsr_id}.abs_Nm")
        if c["type"] == "safe_state":
            if not isinstance(c.get("conditions"), (list, tuple)) or not c["conditions"]:
                raise InputValidationError("a safe state needs its conditions", field=f"tsr.{self.tsr_id}.conditions")
            for i, cond in enumerate(c["conditions"]):
                where = f"{field}.conditions.{i}"
                if not isinstance(cond, dict):
                    raise InputValidationError("expected a physical condition", field=where)
                allowed = {"quantity", "values"} if cond.get("quantity") == "bridge_in" else {"quantity", "max", "min"}
                if cond.keys() - allowed:
                    raise InputValidationError("unsupported condition field or unit", field=where)
                if cond.get("quantity") == "bridge_in":
                    values = cond.get("values")
                    if not isinstance(values, (list, tuple)) or not values or any(
                        not isinstance(v, str) or v not in BRIDGE_STATES for v in values
                    ):
                        raise InputValidationError(f"select a bridge state from {list(BRIDGE_STATES)}", field=where)
                else:
                    _limits(cond, where)
            if c.get("origin", "detection") not in ("detection", "fault"):
                raise InputValidationError("safe-state origin must be detection or fault",
                                           field=f"tsr.{self.tsr_id}.origin")
        if self.level not in ("inverter", "component"):
            raise InputValidationError("level must be inverter or component", field=f"tsr.{self.tsr_id}.level")


@dataclass(frozen=True)
class RequirementSet:
    goals: tuple
    fsrs: tuple
    tsrs: tuple
    basis: str = ""

    def __post_init__(self):
        g = {x.sg_id for x in self.goals}
        f = {x.fsr_id for x in self.fsrs}
        for x in self.fsrs:
            for s in x.sg:
                if s not in g:
                    raise InputValidationError(f"FSR {x.fsr_id} names an undeclared safety goal {s}", field="fsr.sg")
        for x in self.tsrs:
            if x.fsr not in f:
                raise InputValidationError(f"TSR {x.tsr_id} names an undeclared FSR {x.fsr}", field="tsr.fsr")
        t = {x.tsr_id: x for x in self.tsrs}
        for x in self.fsrs:
            if x.safe_state is not None:
                target = t.get(x.safe_state)
                if target is None or target.criterion["type"] != "safe_state" or target.fsr != x.fsr_id:
                    raise InputValidationError(f"FSR {x.fsr_id} needs its own physical safe-state TSR ({x.safe_state})",
                                               field="fsr.safe_state")

    def goal(self, i):
        return next(x for x in self.goals if x.sg_id == i)

    def fsr(self, i):
        return next(x for x in self.fsrs if x.fsr_id == i)

    def tsr(self, i):
        return next(x for x in self.tsrs if x.tsr_id == i)


def _tuple(v) -> tuple:
    if v is None or v == "":
        return ()
    if isinstance(v, str):
        return tuple(x.strip() for x in v.split(",") if x.strip())
    return tuple(str(x) for x in v)


def requirements_from_dict(d: dict) -> RequirementSet:
    def ms(v, field):
        if v is None or v == "":
            return None
        try:
            if isinstance(v, bool):
                raise ValueError
            return float(v) * 1e-3
        except (TypeError, ValueError, OverflowError) as exc:
            raise InputValidationError("expected a time in milliseconds", field=field) from exc

    goals = tuple(SafetyGoal(str(g["id"]), str(g.get("text", "")), str(g.get("asil", "")), ms(g.get("ftti_ms"), "ftti_ms"),
                             str(g.get("hazard", "")), g.get("vehicle"), str(g.get("safe_state", "")),
                             str(g.get("situation", ""))) for g in d.get("safety_goals") or [])
    fsrs = tuple(FSR(str(f["id"]), _tuple(f.get("sg")), str(f.get("text", "")), _tuple(f.get("mechanisms")),
                     ms(f.get("fdti_budget_ms"), "fdti_budget_ms"), ms(f.get("frti_budget_ms"), "frti_budget_ms"),
                     f.get("safe_state") or None,
                     str(f.get("asil", "")), str(f.get("warning", "")), _tuple(f.get("allocation")),
                     _tuple(f.get("verification")))
                 for f in d.get("fsr") or [])
    tsrs = []
    for t in d.get("tsr") or []:
        c = dict(t.get("criterion") or {})
        for k in list(c):
            if k.endswith("_ms"):                     # criterion times in ms in the data, s inside
                if k[:-3] + "_s" in c:
                    raise InputValidationError("time given in both ms and s", field=f"tsr.{t['id']}.criterion.{k}")
                c[k[:-3] + "_s"] = ms(c[k], f"tsr.{t['id']}.criterion.{k}")
                del c[k]
        tsrs.append(TSR(str(t["id"]), str(t["fsr"]), str(t.get("text", "")), c, str(t.get("level", "inverter")),
                        str(t.get("asil", "")), str(t.get("allocation", "")), _tuple(t.get("verification")),
                        str(t.get("rationale", ""))))
    for i, x in enumerate(list(goals) + list(fsrs) + tsrs):
        a = getattr(x, "asil", "")
        if a and a not in ASIL_LEVELS:
            raise InputValidationError(f"ASIL must be one of {ASIL_LEVELS} (or blank)", field="requirements.asil")
    ids = [x.sg_id for x in goals] + [x.fsr_id for x in fsrs] + [x.tsr_id for x in tsrs]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        raise InputValidationError(f"requirement ids must be unique ({', '.join(dup)} repeated)",
                                   field="requirements")
    return RequirementSet(goals, fsrs, tuple(tsrs), str(d.get("basis", "")))


# --------------------------------------------------------------------------------------------------- evaluation

def _worst(*vs):
    return max(vs, key=lambda v: ORDER[v]) if vs else NA


def _intervals(t, g):
    """Contiguous intervals where g > 0 on samples (t, g), with linearly interpolated crossing times."""
    out = []
    n = len(t)
    i = 0
    while i < n:
        if g[i] > 0:
            if i == 0:
                a = t[0]
            else:
                a = t[i - 1] + (t[i] - t[i - 1]) * (0 - g[i - 1]) / (g[i] - g[i - 1]) if g[i] != g[i - 1] else t[i]
            j = i
            while j + 1 < n and g[j + 1] > 0:
                j += 1
            if j + 1 < n:
                b = t[j] + (t[j + 1] - t[j]) * g[j] / (g[j] - g[j + 1]) if g[j] != g[j + 1] else t[j + 1]
                closed = True
            else:
                b, closed = t[j], False
            out.append((a, b, i, j, closed))
            i = j + 1
        else:
            i += 1
    return out


def _lagged(t, r, tau):
    if not len(t) or not tau or tau <= 0:
        return np.array(r, dtype=float)
    y = np.empty(len(r))
    y[0] = r[0]
    for k in range(1, len(r)):
        a = 1.0 - math.exp(-(t[k] - t[k - 1]) / tau)
        y[k] = y[k - 1] + a * (r[k] - y[k - 1])
    return y


def _sampling_allowance(x):
    """Sample-curvature estimate, max |second difference| / 8 (uniformly sampled quadratic).
    This numerical screening allowance is not a continuous-time bound for arbitrary waveforms."""
    if len(x) < 3:
        return 0.0
    d2 = np.abs(np.diff(np.asarray(x, dtype=float), 2))
    return float(np.max(d2)) / 8.0 if d2.size else 0.0


def quantity_signal(name, read, speed_sign):
    """Quantity on the safety judge's port and sign convention, shared with plots."""
    if name == "v_dc":
        return read("v_dc")
    if name == "i_phase_abs":
        return np.maximum.reduce([np.abs(read(k)) for k in ("i_a", "i_b", "i_c")])
    if name == "i_bat_charge":
        return -read("i_bat")
    if name == "torque":
        return read("T_shaft")
    if name == "torque_abs":
        return np.abs(read("T_shaft"))
    if name == "speed":
        return read("speed_rpm")
    if name == "i_d":
        return read("i_d")
    if name == "torque_brake":
        return -speed_sign * read("T_shaft")
    raise InputValidationError(f"unknown quantity {name}", field="criterion.quantity")


class _Unobserved(ValueError):
    """The result lacks a usable observation for this criterion."""


class Evaluator:
    """Judges one simulation result against a requirement set."""

    def __init__(self, result, reqs: RequirementSet, setup, model_allowance: dict | None = None):
        self.r, self.q, self.s = result, reqs, setup
        tr = result.trace
        try:
            self.t = np.asarray(tr.get("t", []), dtype=float)
        except (TypeError, ValueError):
            self.t = np.empty(0)
        self.clock_shape = self.t.shape
        if self.t.ndim != 1 or not np.all(np.isfinite(self.t)) or np.any(np.diff(self.t) <= 0):
            self.t = np.empty(0)
        self.exit_s = next((e["t"] for e in result.events if e["kind"] == "out_of_model"), None)
        if self.exit_s is not None:
            # At this event the requested post-event state is outside the physical model.
            # A left-limit sample recorded at the same timestamp cannot prove a closed endpoint.
            self.t = self.t[:self.t.searchsorted(self.exit_s)]
        self.tr = tr
        self.valid_end = float(self.t[-1]) if len(self.t) else 0.0
        self.completed = result.status == "completed"
        self.allow = dict(model_allowance or {})
        for name, value in self.allow.items():
            _finite(value, f"model_allowance.{name}")
            if value < 0:
                raise InputValidationError("allowance must be nonnegative", field=f"model_allowance.{name}")
        faults = result.setup_echo.get("faults") or []
        injected = [(e["source"], e["t"]) for e in result.events if e["kind"] == "fault"]
        if not injected and "pwm_model" not in result.setup_echo:
            # Isolated evaluator fixtures may supply injected faults directly. A plant
            # scenario schedule alone cannot prove injection if the run stopped early.
            injected = [(f["kind"], f["t_s"]) for f in faults if f["t_s"] <= self.valid_end]
        self.t_F = min((t for kind, t in injected if kind not in LATENT_KINDS), default=None)
        self.has_fault = self.t_F is not None
        self.any_injected = bool(injected)
        self.detections = [e for e in result.events if e["kind"] == "detection"]
        self.actuations = [e for e in result.events if e["kind"] == "actuation"]
        self.bridge_changes = [e for e in result.events if e["kind"] == "bridge"]
        self.speed_sign = 1.0 if setup.speed_rpm >= 0 else -1.0
        self.h = float(setup.h_max_s)

    # -- signals -----------------------------------------------------------------------------------------------
    def _signal(self, key):
        try:
            values = np.asarray(self.tr[key], dtype=float)
        except (KeyError, ValueError, TypeError) as exc:
            raise _Unobserved(f"missing or unreadable observations for {key}") from exc
        if values.shape != self.clock_shape:
            raise _Unobserved(f"observations for {key} do not align with the time samples")
        return values[:self.t.size]

    def quantity(self, name):
        return quantity_signal(name, self._signal, self.speed_sign)

    def window(self, c):
        """The dynamic allowed window on the samples: bands around every request value of the last ``delay_s``
        (the healthy drive may lag the intent by that pure delay: message period, latency) and around the
        delayed request filtered by the normal first-order response ``response_tau_s``."""
        req = self.s.request
        d = float(c.get("delay_s") or 0.0)
        t = self.t
        r = np.array([req(x) for x in t], dtype=float)
        if d > 0:
            bps = req.breakpoints()
            r_lo, r_hi = r.copy(), r.copy()
            for k, x in enumerate(t):
                vals = [r[k], req(max(0.0, x - d))]
                for b in bps:
                    if x - d < b <= x:
                        vals += [req(b - 1e-12), req(b)]
                r_lo[k], r_hi[k] = min(vals), max(vals)
            rd = np.array([req(max(0.0, x - d)) for x in t], dtype=float)
        else:
            r_lo = r_hi = rd = r
        lag = _lagged(t, rd, c.get("response_tau_s"))
        a, rel = float(c["abs_Nm"]), float(c.get("rel") or 0.0)
        w_lo = np.maximum(a, rel * np.abs(r_lo))
        w_hi = np.maximum(a, rel * np.abs(r_hi))
        w_l = np.maximum(a, rel * np.abs(lag))
        lo, hi = np.minimum(r_lo - w_lo, lag - w_l), np.maximum(r_hi + w_hi, lag + w_l)
        if c.get("reduction_allowed", False):
            # any torque between zero and the request is acceptable: less propulsion or less braking than asked is
            # judged by availability requirements, not as unintended acceleration / deceleration
            lo, hi = np.minimum(lo, -a), np.maximum(hi, a)
        return lo, hi

    def origin(self, c, fsr: FSR | None = None):
        o = c.get("origin", "detection" if c["type"] == "safe_state" else "t0")
        if o == "t0":
            return 0.0
        if o == "fault":
            return self.t_F
        if o == "detection":
            return self.t_D(fsr)
        raise InputValidationError(f"unknown origin {o}", field="criterion.origin")

    def t_D(self, fsr: FSR | None):
        t0 = self.t_F if self.t_F is not None else 0.0
        allowed = set(fsr.mechanisms) if fsr is not None else None
        for e in self.detections:
            if e["t"] >= t0 - 1e-12 and (allowed is None or e["source"] in allowed):
                return e["t"]
        return None

    def t_R(self, after, fsr):
        for e in self.actuations:
            if after is not None and e["source"] in fsr.mechanisms and e["t"] >= after - 1e-12:
                return e["t"]
        return None

    def _scope(self):
        s = self.s
        faults = "; ".join(f"{fault_text(f['kind'], f.get('params'))} at {f['t_s'] * 1e3:.4g} ms"
                           for f in self.r.setup_echo.get("faults", [])) or "no fault"
        return {"kind": "scenario",
                "text": f"this trajectory only: {s.speed_rpm:g} rpm, request {s.request.to_dict()['kind']} "
                        f"{s.request(0.0):g} N*m, Vdc(oc) {s.dc.V_oc:g} V, theta0 {math.degrees(s.theta0):.1f} deg, "
                        f"{s.pwm_model} PWM, faults: {faults}"}

    def _end_note(self, b):
        if self.exit_s is not None and b >= self.exit_s:
            return f"the simulation left the model at {self.exit_s * 1e3:.4g} ms ({self.r.stop_reason})"
        if not self.completed and self.valid_end < b - 1e-12:
            return f"the simulation left the model at {self.valid_end * 1e3:.4g} ms ({self.r.stop_reason})"
        if self.valid_end < b - 1e-12:
            return f"the horizon ends at {self.valid_end * 1e3:.4g} ms"
        return None

    def _time_problem(self):
        if not self.t.size:
            return "no finite, strictly increasing trace clock"
        if self.r.status not in ("completed", "stopped_out_of_model"):
            return f"unusable simulation status {self.r.status}"
        return None

    # -- criteria ----------------------------------------------------------------------------------------------
    def eval_tsr(self, tsr: TSR) -> dict:
        c = tsr.criterion
        fsr = self.q.fsr(tsr.fsr)
        typ = c["type"]
        base = {"id": tsr.tsr_id, "fsr": tsr.fsr, "sg": list(fsr.sg), "text": tsr.text, "level": tsr.level,
                "type": typ, "criterion": c, "scope": self._scope(), "asil": tsr.asil, "allocation": tsr.allocation,
                "verification": list(tsr.verification), "rationale": tsr.rationale}
        try:
            problem = self._time_problem()
            if problem:
                raise _Unobserved(problem)
            if typ in ("bound", "torque_window"):
                a, b = self._span(c, fsr)
                if a is None:
                    v = NA if self.completed else UNKNOWN
                    return {**base, "verdict": v, "reason": "ORIGIN_NOT_OBSERVED",
                            "detail": f"the {c['origin']} defining this window was not observed"}
                out = self._bound(c, a, b) if typ == "bound" else self._torque_window(c, a, b)
            elif typ == "safe_state":
                out = self._safe_state(c, fsr)
            elif typ == "no_false_reaction":
                out = self._no_false_reaction()
            else:
                out = self._timing(fsr)
        except _Unobserved as exc:
            out = {"verdict": UNKNOWN, "reason": "WINDOW_NOT_OBSERVED", "detail": str(exc)}
        return {**base, **out}

    def _span(self, c, fsr=None):
        o = self.origin(c, fsr)
        if o is None:
            return None, None
        a = o + float(c.get("start_s") or 0.0)
        e = c.get("end_s")
        b = o + float(e) if e is not None else self.s.horizon_s
        return a, b

    def _observations(self, a, b, *series):
        """Contiguous finite portions of a requested analog window. An interval with no actual
        sample is unobserved. Interpolate its boundaries only from adjacent accepted samples."""
        t = self.t
        first = t.searchsorted(math.nextafter(a, -math.inf))
        stop = t.searchsorted(math.nextafter(b, math.inf), side="right")
        if first >= stop:
            raise _Unobserved(f"no samples in the evaluation window [{a:g}, {b:g}] s")
        left = first - 1 if first and t[first] > a else first
        right = stop + 1 if stop < t.size and t[stop - 1] < b else stop
        tt = t[left:right]
        raw = [x[left:right] for x in series]
        valid = np.logical_and.reduce([np.isfinite(x) for x in raw])
        indices = np.flatnonzero(valid)
        note = self._end_note(b)
        cuts = (np.diff(indices) != 1) | (np.diff(tt[indices]) > self.h + 1e-12)
        portions = []
        for segment in np.split(indices, np.flatnonzero(cuts) + 1):
            if not segment.size:
                continue
            ts = tt[segment]
            inside = (ts >= math.nextafter(a, -math.inf)) & (ts <= math.nextafter(b, math.inf))
            times = ts[inside]
            if not times.size:
                continue
            if ts[0] < a < times[0]:
                times = np.r_[a, times]
            if times[-1] < b < ts[-1]:
                times = np.r_[times, b]
            portions.append((times, [np.interp(times, ts, x[segment]) for x in raw]))
        if not portions:
            raise _Unobserved("the evaluation window has no usable observations")
        if (len(portions) != 1 or portions[0][0][0] > a + 1e-12 or portions[-1][0][-1] < b - 1e-12):
            note = note or "part of the requested window or signal is unobserved"
        return portions, note

    def _judge_observations(self, judge, c, a, b, *series):
        portions, end = self._observations(a, b, *series)
        results = [judge(c, a, b, tt, *signals, end) for tt, signals in portions]
        # No timing, impulse or interpolation spans a missing sample. A counterexample
        # independently sustained within any observed portion still establishes FAIL.
        return max(results, key=lambda x: ORDER[x["verdict"]])

    def _torque_window(self, c, a, b):
        lo, hi = self.window(c)
        T = self.quantity("torque")
        side = c.get("side", "both")
        acc = (T - hi) if self.speed_sign > 0 else (lo - T)
        dec = (lo - T) if self.speed_sign > 0 else (T - hi)
        g = acc if side == "accel" else dec if side == "decel" else np.maximum(acc, dec)
        return self._judge_observations(self._torque_segment, c, a, b, g, T)

    def _torque_segment(self, c, a, b, tt, gg, torque, end):
        tol = float(c.get("tolerance_s") or 0.0)
        imp_lim = c.get("impulse_Nms")
        allowance = _sampling_allowance(torque) + float(self.allow.get("torque_Nm", 0.0))
        ivs = _intervals(tt, gg)
        fail_iv = None

        def excursion(interval, excess):
            ta, tb, i, j, closed = interval
            dur = tb - ta
            imp = float(_trapezoid(excess[i:j + 1], tt[i:j + 1]))
            imp += 0.5 * ((tt[i] - ta) * excess[i] + (tb - tt[j]) * excess[j])
            return {"start_s": ta, "end_s": tb, "duration_s": dur,
                    "max_excess_Nm": float(np.max(excess[i:j + 1])), "impulse_Nms": imp,
                    "closed": closed}

        items = [excursion(iv, gg) for iv in ivs]
        worst = max(items, key=lambda x: x["duration_s"], default=None)
        lower = gg - allowance
        for iv in _intervals(tt, lower):
            item = excursion(iv, lower)
            if tol == 0 or item["duration_s"] > tol + 2 * self.h or (
                    imp_lim is not None and item["impulse_Nms"] > imp_lim):
                fail_iv = item
                break
        ev = {"window_s": [a, b], "observed_s": [float(tt[0]), float(tt[-1])],
              "excursions": len(ivs), "worst": worst, "sample_allowance_Nm": allowance,
              "max_excess_Nm": float(np.max(gg)) if gg.size else None}
        if fail_iv is not None:
            fail_iv["t_hazard_s"] = fail_iv["start_s"] + tol
            return {"verdict": FAIL, "t_violation_s": fail_iv["start_s"], "evidence": ev, "counter": fail_iv,
                    "detail": f"torque outside the allowed window for {fail_iv['duration_s'] * 1e3:.3g} ms from "
                              f"{fail_iv['start_s'] * 1e3:.4g} ms (tolerated {tol * 1e3:g} ms; max excess "
                              f"{fail_iv['max_excess_Nm']:.1f} N*m, impulse {fail_iv['impulse_Nms']:.3g} N*m*s)"}
        # an excursion still open at the end of the valid trace, or margins inside the allowance, stay undecided
        open_iv = [iv for iv in ivs if not iv[4]]
        near = gg.size and float(np.max(gg)) > -allowance
        if end or open_iv:
            why = end or "an excursion is still open at the end of the trace"
            return {"verdict": UNKNOWN, "evidence": ev, "reason": "WINDOW_NOT_OBSERVED",
                    "detail": f"no violation on the observed part, but {why} (window to {b * 1e3:.4g} ms)"}
        if worst and (tol == 0 or worst["duration_s"] + 2 * self.h > tol or
                      (imp_lim is not None and any(item["impulse_Nms"] > imp_lim for item in items))):
            return {"verdict": UNKNOWN, "evidence": ev, "reason": "WITHIN_NUMERICAL_ALLOWANCE",
                    "detail": "excursion duration exceeds tolerance inside the timing resolution"}
        if near and not ivs and float(np.max(gg)) > -allowance:
            return {"verdict": UNKNOWN, "evidence": ev, "reason": "WITHIN_NUMERICAL_ALLOWANCE",
                    "detail": f"the torque comes within {-float(np.max(gg)):.3g} N*m of the window edge, inside the "
                              f"sample / model allowance {allowance:.3g} N*m"}
        return {"verdict": PASS, "evidence": ev,
                "detail": (f"{len(ivs)} excursion(s), longest {worst['duration_s'] * 1e3:.3g} ms <= tolerated "
                           f"{tol * 1e3:g} ms" if ivs else "the torque stays inside the allowed window")}

    def _bound(self, c, a, b):
        return self._judge_observations(self._bound_segment, c, a, b, self.quantity(c["quantity"]))

    def _bound_segment(self, c, a, b, tt, yy, end):
        q = c["quantity"]
        tol = float(c.get("tolerance_s") or 0.0)
        allowance = _sampling_allowance(yy) + float(self.allow.get(q, 0.0))
        unit = QUANTITIES[q]
        res = []
        for lim_key, sign in (("max", 1.0), ("min", -1.0)):
            lim = c.get(lim_key)
            if lim is None:
                continue
            g = sign * (yy - float(lim))
            ivs = _intervals(tt, g)
            k = int(np.argmax(g))
            peak = {"value": float(yy[k]), "t_s": float(tt[k]), "limit": float(lim), "kind": lim_key}
            bad = [iv for iv in _intervals(tt, g - allowance) if tol == 0 or iv[1] - iv[0] > tol + 2 * self.h]
            res.append((lim_key, float(lim), g, ivs, bad, peak))
        ev = {"window_s": [a, b], "observed_s": [float(tt[0]), float(tt[-1])],
              "sample_allowance": allowance, "unit": unit,
              "extremes": [r[5] for r in res]}
        for lim_key, lim, g, ivs, bad, peak in res:
            if bad:
                iv = bad[0]
                k = iv[2] + int(np.argmax(g[iv[2]:iv[3] + 1]))
                peak = {"value": float(yy[k]), "t_s": float(tt[k]), "limit": lim, "kind": lim_key}
                return {"verdict": FAIL, "t_violation_s": iv[0], "evidence": ev,
                        "counter": {"start_s": iv[0], "end_s": iv[1], "peak": peak},
                        "detail": f"{quantity_label(q)} {'above' if lim_key == 'max' else 'below'} "
                                  f"{lim:g} {unit} from "
                                  f"{iv[0] * 1e3:.4g} ms (extreme {peak['value']:.4g} {unit} at "
                                  f"{peak['t_s'] * 1e3:.4g} ms)"}
        for lim_key, lim, g, ivs, bad, peak in res:
            if ivs and tol > 0 and all(iv[4] and iv[1] - iv[0] + 2 * self.h <= tol for iv in ivs):
                continue
            if float(np.max(g)) > -allowance:
                return {"verdict": UNKNOWN, "evidence": ev, "reason": "WITHIN_NUMERICAL_ALLOWANCE",
                        "detail": f"{quantity_label(q)} extreme {peak['value']:.5g} {unit} is within the "
                                  f"sample / model allowance "
                                  f"{allowance:.3g} {unit} of the limit {lim:g} {unit}"}
        if end:
            return {"verdict": UNKNOWN, "evidence": ev, "reason": "WINDOW_NOT_OBSERVED",
                    "detail": f"inside the bound on the observed part, but {end} (window to {b * 1e3:.4g} ms)"}
        ext = "; ".join(f"{p['kind']} {p['value']:.5g} {unit} (limit {p['limit']:g})" for p in ev["extremes"])
        return {"verdict": PASS, "evidence": ev, "detail": f"inside the bound: {ext}"}

    def _safe_observations(self, c):
        """Observed truth and validity of the conjunction, aligned to the trajectory clock."""
        ok = np.ones(len(self.t), dtype=bool)
        known_as_false = np.zeros(len(self.t), dtype=bool)
        for cond in c.get("conditions") or []:
            q = cond["quantity"]
            try:
                if q == "bridge_in":
                    # A plant trace needs the effective channel. Standalone observations
                    # can supply their measured switch state directly as 'bridge'.
                    simulated = "leg_cmds" in self.tr or "pwm_model" in self.r.setup_echo
                    key = "bridge_actual" if "bridge_actual" in self.tr or simulated else "bridge"
                    y = self._signal(key)
                else:
                    y = self.quantity(q)
            except _Unobserved:
                ok[:] = False
                continue
            if q == "bridge_in":
                codes = {BRIDGE_STATES[v] for v in cond["values"]}
                if codes & {3, 4}:
                    codes.update((3, 4))  # gates off and six-switch-off denote all transistors off
                matches = np.isin(y, list(codes))
                ok &= matches
                known_as_false |= np.isin(y, [-1, *BRIDGE_STATES.values()]) & ~matches
                continue
            allowance = self.allow.get(q, 0.0)
            valid = np.isfinite(y)
            ok &= valid
            if cond.get("max") is not None:
                margin = float(cond["max"]) - y
                ok &= margin >= 0 if not allowance else margin > allowance
                known_as_false |= valid & (margin < -allowance)
            if cond.get("min") is not None:
                margin = y - float(cond["min"])
                ok &= margin >= 0 if not allowance else margin > allowance
                known_as_false |= valid & (margin < -allowance)
        return ok, ok | known_as_false

    def _safe_run(self, c, after):
        """First confirmed hold, or the start of a hold still open at the end of valid observations."""
        hold = float(c.get("hold_s") or 0.0)
        ok, known = self._safe_observations(c)
        start = int(np.searchsorted(self.t, math.nextafter(after, -math.inf)))
        t, ok, known = self.t[start:], ok[start:], known[start:]
        if not t.size:
            raise _Unobserved(f"no observations at or after {after:g} s")
        gap = np.r_[False, np.diff(t) > self.h + 1e-12]
        interrupted = np.flatnonzero(~known | gap)
        observed_to = None
        if t[0] <= after + 1e-12 and known[0]:
            last = int(interrupted[0]) - 1 if interrupted.size else len(t) - 1
            observed_to = float(t[last])
        idx = np.flatnonzero(ok & known)
        cuts = (np.diff(idx) != 1) | gap[idx[1:]]
        partial = None
        for segment in np.split(idx, np.flatnonzero(cuts) + 1):
            if not segment.size:
                continue
            i, j = int(segment[0]), int(segment[-1])
            if t[j] >= math.nextafter(t[i] + hold, -math.inf):
                # A valid witnessed hold remains useful after a gap. An earlier unresolved
                # hold affects a missed deadline, so retain that candidate as well.
                return float(t[i]), float(t[j]), True, observed_to, partial
            if partial is None and (j == len(t) - 1 or gap[j + 1] or not known[j + 1]):
                partial = (float(t[i]), float(t[j]))
        first, last = partial if partial is not None else (None, None)
        return first, last, False, observed_to, partial

    def _safe_state(self, c, fsr):
        o = self.origin(c, fsr)
        if o is None:
            if not self.completed:
                return {"verdict": UNKNOWN, "reason": "ORIGIN_NOT_OBSERVED",
                        "detail": "the run ended before the trigger could be established"}
            if not self.has_fault:
                return {"verdict": NA, "detail": "no fault in this scenario: no safe state is demanded"}
            return {"verdict": NA, "reason": "NOT_TRIGGERED",
                    "detail": "no detection by an allocated mechanism: no safe state was demanded (whether one "
                              "was needed is judged by the FSR's timing and hazard requirements)"}
        within = c.get("within_s")
        hold = float(c.get("hold_s") or 0.0)
        tS, t_last, held, observed_to, partial = self._safe_run(c, o)
        deadline = math.inf if within is None else o + within
        timely = tS is not None and tS <= math.nextafter(deadline, math.inf)
        ev = {"origin_s": o, "within_s": within, "hold_s": hold, "t_safe_s": tS,
              "last_safe_sample_s": t_last, "observed_to_s": observed_to}
        if held and timely:
            limit = f"deadline {within * 1e3:g} ms" if within is not None else "no deadline specified"
            return {"verdict": PASS, "evidence": ev, "t_safe_s": tS,
                    "detail": f"safe condition from {tS * 1e3:.4g} ms ({(tS - o) * 1e3:.3g} ms after the origin, "
                              f"{limit}) and held {hold * 1e3:g} ms"}
        if partial is not None and partial[0] <= math.nextafter(deadline, math.inf):
            tS = partial[0]
            ev.update(t_safe_s=tS, last_safe_sample_s=partial[1])
            return {"verdict": UNKNOWN, "evidence": ev, "reason": "HOLD_NOT_OBSERVED", "t_safe_s": tS,
                    "detail": f"safe condition reached at {tS * 1e3:.4g} ms but the trace ends before the "
                              f"{hold * 1e3:g} ms hold is observed" + (f" ({self.r.stop_reason})"
                                                                      if not self.completed else "")}
        # no start inside [origin, deadline] can still hold: every run of the condition that began there was seen to
        # break before its hold (``t_S`` skips those), and none is still running at the end of the trace - decided
        # as soon as the deadline is observed, whatever the hold time
        if observed_to is not None and observed_to >= math.nextafter(deadline, -math.inf):
            if tS is not None and any(k["quantity"] != "bridge_in" for k in c["conditions"]):
                i = self.t.searchsorted(tS)
                if i and self.t[i - 1] < deadline < tS:
                    return {"verdict": UNKNOWN, "reason": "WITHIN_NUMERICAL_ALLOWANCE", "evidence": ev,
                            "detail": "the deadline falls between the last unsafe and first safe samples"}
            first = tS if tS is not None else None
            return {"verdict": FAIL, "evidence": ev, "t_violation_s": deadline,
                    "counter": {"deadline_s": deadline, "first_safe_s": first},
                    "detail": f"the safe condition is not reached and held within {within * 1e3:g} ms of the origin "
                              f"at {o * 1e3:.4g} ms" + (f" (first reached {first * 1e3:.4g} ms)" if first is not None else
                                                        f" (not reached by {observed_to * 1e3:.4g} ms)")}
        return {"verdict": UNKNOWN, "evidence": ev, "reason": "WINDOW_NOT_OBSERVED",
                "detail": ("observation at the origin is missing" if observed_to is None else
                           f"not reached on the continuously observed part through {observed_to * 1e3:.4g} ms")}

    def _no_false_reaction(self):
        if self.any_injected:
            return {"verdict": NA, "detail": "a fault is injected: this availability requirement applies to "
                                             "fault-free scenarios"}
        if self.detections or self.actuations:
            e = (self.detections or self.actuations)[0]
            return {"verdict": FAIL, "t_violation_s": e["t"], "counter": e,
                    "detail": f"false detection without a fault: {e['source']} at {e['t'] * 1e3:.4g} ms - {e['text']}"}
        end = self._end_note(self.s.horizon_s)
        if self.t[0] > 1e-12 or np.any(np.diff(self.t) > self.h + 1e-12):
            end = "the event observation has a gap"
        if end:
            return {"verdict": UNKNOWN, "reason": "WINDOW_NOT_OBSERVED", "detail": f"no reaction, but {end}"}
        return {"verdict": PASS, "detail": "no detection and no reaction over the horizon (this trajectory)"}

    def _timing(self, fsr: FSR):
        tl = self.fsr_timeline(fsr)
        out, verdicts = [], []
        for key, budget in (("FDTI", fsr.fdti_budget_s), ("FRTI", fsr.frti_budget_s)):
            v = tl.get(key)
            if budget is None:
                continue
            if v is None:
                lo = tl.get(f"{key}_min")
                if lo is not None and lo > budget + 2 * self.h:
                    verdicts.append(FAIL)                # the lower bound already exceeds the budget
                    out.append(f"{key} >= {lo * 1e3:.4g} ms > budget {budget * 1e3:g} ms (safe condition not reached "
                               f"and held by the end of the observed trace)")
                    continue
                verdicts.append(UNKNOWN if tl["need"] else NA)
                out.append(f"{key} not measured ({tl['why']})")
            else:
                ok = v <= budget + 1e-12
                if abs(v - budget) <= 2 * self.h:
                    verdicts.append(UNKNOWN)
                    out.append(f"{key} {v * 1e3:.4g} ms within the sample resolution of the budget {budget * 1e3:g} ms")
                else:
                    verdicts.append(PASS if ok else FAIL)
                    out.append(f"{key} {v * 1e3:.4g} ms {'<=' if ok else '>'} budget {budget * 1e3:g} ms")
        ftti = [self.q.goal(g).ftti_s for g in fsr.sg if self.q.goal(g).ftti_s]
        if ftti:
            F = min(ftti)
            v = tl.get("FHTI")
            if v is None:
                lo = tl.get("FHTI_min")
                if lo is not None and lo > F + 2 * self.h:
                    verdicts.append(FAIL)
                    out.append(f"FHTI >= {lo * 1e3:.4g} ms > FTTI {F * 1e3:g} ms (safe condition not reached and "
                               f"held by the end of the observed trace)")
                else:
                    verdicts.append(UNKNOWN if tl["need"] else NA)
                    out.append(f"FHTI not measured ({tl['why']})")
            else:
                ok = v <= F + 1e-12
                verdicts.append(PASS if ok else FAIL)
                out.append(f"FHTI {v * 1e3:.4g} ms {'<=' if ok else '>'} FTTI {F * 1e3:g} ms")
        v = _worst(*verdicts) if verdicts else NA
        return {"verdict": v, "timeline": tl, "detail": "; ".join(out) or tl["why"]}

    def fsr_timeline(self, fsr: FSR) -> dict:
        """t_F, t_V, t_D, t_R, t_S and FDTI / FRTI / FHTI of one FSR on this trajectory."""
        tl = {"t_F": self.t_F, "t_V": None, "t_D": None, "t_R": None, "t_S": None, "FDTI": None, "FRTI": None,
              "FHTI": None, "need": False, "why": "", "undetected": False}
        problem = self._time_problem()
        if problem:
            tl.update(need=True, why=problem)
            return tl
        if self.t_F is None:
            tl["why"] = "no primary fault in this scenario"
            return tl
        hz = [t for t in self.q.tsrs if t.fsr == fsr.fsr_id and t.criterion["type"] in ("torque_window", "bound")]
        tv = []
        unobserved = False
        for t in hz:
            r = self.eval_tsr(t)
            unobserved |= r["verdict"] == UNKNOWN
            if r.get("t_violation_s") is not None and r["t_violation_s"] >= self.t_F:
                tv.append(r["t_violation_s"])
            elif r.get("counter", {}).get("end_s", -math.inf) >= self.t_F:
                tv.append(self.t_F)           # a violation already present at injection
        tl["t_V"] = min(tv) if tv else None
        tD = self.t_D(fsr)
        tl["t_D"] = tD
        tl["need"] = tl["t_V"] is not None or tD is not None or unobserved
        if tD is None:
            if tl["t_V"] is not None:
                tl["undetected"] = True
                tl["FDTI_min"] = tl["FHTI_min"] = self.valid_end - self.t_F
                tl["why"] = (f"a hazard-related requirement is violated from {tl['t_V'] * 1e3:.4g} ms and no "
                             f"allocated mechanism ({', '.join(fsr.mechanisms) or 'any'}) detected the fault")
            elif unobserved:
                tl["why"] = "coverage of the hazard window is incomplete and no allocated detection is observed"
            else:
                tl["why"] = "no violation and no detection: the fault needs no handling by this FSR here"
            return tl
        tl["FDTI"] = max(0.0, tD - self.t_F)            # a detection at the fault instant (rounding) is 0
        tl["t_R"] = self.t_R(tD, fsr)
        if fsr.safe_state is None:
            tl["why"] = "no safe-state requirement declared for this FSR (FRTI needs a physical safe condition)"
            return tl
        c = self.q.tsr(fsr.safe_state).criterion
        try:
            tS, _last, held, observed_to, partial = self._safe_run(c, tD)
        except _Unobserved as exc:
            tl["why"] = str(exc)
            return tl
        if observed_to is None:
            tl["why"] = "the physical observation at detection is missing"
            return tl
        if tS is not None and held and tS <= observed_to and partial is None:
            tl["t_S"] = tS
            tl["FRTI"] = max(0.0, tS - tD)
            tl["FHTI"] = max(0.0, tS - self.t_F)
            tl["why"] = "measured"
        else:
            # not measured, but bounded below: t_S is at least the start of a run still holding at the end of the
            # observed trace, or the end itself when the condition is false there
            lo = min(tS, observed_to) if tS is not None else observed_to
            if partial is not None:
                lo = min(lo, partial[0])
            tl["FRTI_min"] = max(0.0, lo - tD)
            tl["FHTI_min"] = max(0.0, lo - self.t_F)
            tl["why"] = ("safe condition not reached and held in the trace" + (f" ({self.r.stop_reason})"
                                                                              if not self.completed else "")
                         + f"; FRTI >= {tl['FRTI_min'] * 1e3:.4g} ms")
        return tl

    # -- the whole set -----------------------------------------------------------------------------------------
    def evaluate(self) -> dict:
        tsr = [self.eval_tsr(t) for t in self.q.tsrs]
        by_fsr = {}
        for r in tsr:
            by_fsr.setdefault(r["fsr"], []).append(r)
        fsr = []
        for f in self.q.fsrs:
            items = by_fsr.get(f.fsr_id, [])
            tl = self.fsr_timeline(f)
            v = _worst(*[r["verdict"] for r in items]) if items else UNKNOWN
            fsr.append({"id": f.fsr_id, "sg": list(f.sg), "text": f.text, "mechanisms": list(f.mechanisms),
                        "verdict": v, "timeline": tl, "tsr": [r["id"] for r in items], "safe_state": f.safe_state,
                        "budgets": {"FDTI_s": f.fdti_budget_s, "FRTI_s": f.frti_budget_s}, "asil": f.asil,
                        "warning": f.warning, "allocation": list(f.allocation),
                        "verification": list(f.verification)})
        sg = []
        for g in self.q.goals:
            fs = [x for x in fsr if g.sg_id in x["sg"]]
            v = _worst(*[x["verdict"] for x in fs]) if fs else UNKNOWN
            ind = self.vehicle_indicator(g)
            sg.append({"id": g.sg_id, "text": g.text, "asil": g.asil, "ftti_s": g.ftti_s, "hazard": g.hazard,
                       "safe_state": g.safe_state, "situation": g.situation,
                       "inverter_evidence": v, "fsr": [x["id"] for x in fs], "vehicle": ind,
                       "statement": "inverter-level evidence on this trajectory - not a vehicle safety approval "
                                    "(vehicle dynamics, driver controllability and the item's other elements are "
                                    "outside this simulation)"})
        windows = {}
        for t in self.q.tsrs:
            if t.criterion["type"] == "torque_window":
                lo, hi = self.window(t.criterion)
                windows[t.tsr_id] = {"lo": lo, "hi": hi, "side": t.criterion.get("side", "both")}
        return {"tsr": tsr, "fsr": fsr, "sg": sg, "scope": self._scope(), "windows": windows,
                "event_definitions": {
                    "t_F": "injection of the first primary fault",
                    "t_V": "first violation onset of a hazard-related TSR of the FSR",
                    "t_D": "first detection by a mechanism allocated to the FSR at or after t_F",
                    "t_R": "first reaction actuation from an allocated mechanism at or after t_D",
                    "t_S": "first instant from which the FSR's safe condition holds for its hold time",
                    "FDTI": "t_D - t_F", "FRTI": "t_S - t_D", "FHTI": "t_S - t_F"},
                "sample_step_s": self.h}

    def vehicle_indicator(self, g: SafetyGoal):
        veh = getattr(self.s, "vehicle", None)
        if not veh or g.hazard not in ("accel", "decel"):
            return {"status": "NOT_EVALUATED",
                    "detail": "no vehicle equivalent declared" if not veh else "not a torque hazard"}
        m_eq, ratio, r = veh["m_eq_kg"], veh["ratio"], veh["wheel_radius_m"]
        try:
            problem = self._time_problem()
            if problem:
                raise _Unobserved(problem)
            err = self.quantity("torque") - self._signal("T_request")
            portions, partial = self._observations(0, self.s.horizon_s, err)
        except _Unobserved as exc:
            return {"status": "NOT_EVALUATED", "detail": str(exc)}
        scale = ratio * self.speed_sign / (r * m_eq) * (1.0 if g.hazard == "accel" else -1.0)
        accel = [(t, values[0] * scale) for t, values in portions]
        dv = sum(float(_trapezoid(np.maximum(a, 0.0), t)) for t, a in accel)
        out = {"status": "INDICATOR", "max_accel_error_mps2": max(float(np.max(a)) for _, a in accel),
               "delta_v_mps": dv, "basis": veh.get("basis", ""),
               "observed_intervals_s": [[float(t[0]), float(t[-1])] for t, _ in accel],
               "detail": "rigid-driveline equivalent (no shaft compliance, tyre slip or vehicle dynamics): an "
                         "indicator, not a vehicle-level verdict"}
        crit = g.vehicle or {}
        if crit.get("max_delta_v_mps") is not None:
            lim = float(crit["max_delta_v_mps"])
            out["criterion"] = f"delta v <= {lim:g} m/s (declared)"
            out["indicator_verdict"] = FAIL if dv > lim else UNKNOWN if partial else PASS
        if partial:
            out["detail"] += f". Partial integration: {partial}"
        return out


def evaluate(result, reqs: RequirementSet, setup, model_allowance: dict | None = None) -> dict:
    return Evaluator(result, reqs, setup, model_allowance).evaluate()
