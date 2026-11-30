"""Compare candidate PE systems at the same customer interfaces; optionally test a linked loss of the DC sink."""

from __future__ import annotations

import copy
import math
from bisect import bisect_left
from collections import defaultdict

import numpy as np

from .. import api, progress
from ..errors import InputValidationError, OutsideModelDomain
from ..extensions.faultsim.engine import EVENT_BATCH_TOLERANCE_S, PWM_MODELS
from ..identity import content_sha256
from ..project import Project
from .supplier_offer import GEAR_CHANGES, example_offer, offer_sections, run_offer

DYNAMIC = ("drive", "dc_source", "dc_link", "controller", "driveline", "fault_sim")


def _object(obj, keys, field):
    if not isinstance(obj, dict) or set(obj) - set(keys):
        raise InputValidationError("Unsupported or invalid input", field=field)
    return obj


def _number(obj, key, *, positive=False):
    v = obj.get(key)
    if (
        isinstance(v, bool)
        or not isinstance(v, (int, float))
        or not math.isfinite(v)
        or v < 0
        or (positive and v == 0)
    ):
        raise InputValidationError(
            "Expected a finite positive value" if positive else "Expected a finite nonnegative value", field=key
        )
    return float(v)


def sections(body):
    rfq = body.get("offer", {}) if isinstance(body, dict) else {}
    needed = set(offer_sections(rfq))
    if isinstance(body, dict) and body.get("fault") is not None:
        needed.update(DYNAMIC)
    return tuple(sorted(needed))


def example():
    offer = example_offer("drive_unit")
    regen = copy.deepcopy(offer["lines"][0])
    regen.update(
        id="REGEN-1",
        text="모터축 12000 rpm, -80 N·m, 인버터 단자 600 V.",
        shaft_speed_rpm=12000.0,
        shaft_torque_Nm=-80.0,
    )
    offer["lines"].append(regen)
    return {
        "offer": offer,
        "candidates": [
            {"name": "500 µF · 2 ms", "capacitance_uF": 500, "debounce_ms": 2},
            {"name": "500 µF · 0.2 ms", "capacitance_uF": 500, "debounce_ms": 0.2},
            {"name": "2,000 µF · 2 ms", "capacitance_uF": 2000, "debounce_ms": 2},
            {"name": "10 N·m 회생 제한", "capacitance_uF": 500, "debounce_ms": 2, "regen_limit_Nm": 10},
        ],
        "fault": {
            "line_id": "REGEN-1",
            "backup": "SM-OVSW",
            "disable": "SM-OV",
            "limit_V": 850.0,
            "basis": "Synthetic TSR-06 capacitor terminal limit. Synthetic setup matching bands: 1% of 600 V and 2 N·m.",
            "match_voltage_V": 6.0,
            "match_torque_Nm": 2.0,
            "match_hold_ms": 1.0,
            "open_ms": 10.0,
            "conditioning_ms": 10.0,
            "end_ms": 80.0,
            "step_us": 10.0,
        },
    }


def validate_fault_condition(fault, offer):
    """Validate the shared transient conditions used by the desktop and calculation."""
    _object(
        fault,
        {
            "line_id",
            "backup",
            "disable",
            "limit_V",
            "basis",
            "match_voltage_V",
            "match_torque_Nm",
            "open_ms",
            "end_ms",
            "step_us",
            "source_ocv_range_V",
            "conditioning_ms",
            "match_hold_ms",
            "additional_requirements",
            "pwm_model",
            "theta0_deg",
        },
        "fault",
    )
    for key in ("line_id", "backup", "basis"):
        if not isinstance(fault.get(key), str) or not fault[key].strip():
            raise InputValidationError("Specify the model ID or the engineering basis", field=key)
    if fault["line_id"] not in [row["id"] for row in offer["lines"]]:
        raise InputValidationError("Select an existing customer requirement", field="line_id")
    if fault.get("disable") is not None and (
        not isinstance(fault["disable"], str) or not fault["disable"].strip()
    ):
        raise InputValidationError("Specify a primary comparator ID or omit it", field="disable")
    for key in ("open_ms", "end_ms", "step_us", "limit_V"):
        _number(fault, key, positive=True)
    for key in ("match_voltage_V", "match_torque_Nm"):
        _number(fault, key)
    if "conditioning_ms" in fault:
        _number(fault, "conditioning_ms")
    if fault.get("pwm_model", "averaged") not in PWM_MODELS:
        raise InputValidationError("Choose averaged or switched PWM", field="pwm_model")
    if "theta0_deg" in fault and (type(fault["theta0_deg"]) not in (int, float) or not math.isfinite(fault["theta0_deg"])):
        raise InputValidationError("Specify a finite initial electrical angle in degrees", field="theta0_deg")
    hold_ms = _number(fault, "match_hold_ms", positive=True)
    if hold_ms > fault["open_ms"] + fault.get("conditioning_ms", 0.0):
        raise InputValidationError("Pre-fault matching window exceeds time to opening", field="match_hold_ms")
    gates = fault.get("additional_requirements", [])
    if (
        not isinstance(gates, list)
        or any(not isinstance(x, str) or not x.strip() for x in gates)
        or len(set(gates)) != len(gates)
    ):
        raise InputValidationError("Specify unique requirement IDs", field="additional_requirements")
    if "source_ocv_range_V" in fault:
        bounds = fault["source_ocv_range_V"]
        if (
            not isinstance(bounds, list)
            or len(bounds) != 2
            or any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in bounds)
            or bounds[0] > bounds[1]
        ):
            raise InputValidationError(
                "Supply a finite positive bench OCV range in V", field="source_ocv_range_V"
            )
    if fault["open_ms"] >= fault["end_ms"]:
        raise InputValidationError("Observe the trajectory before and after contactor opening", field="end_ms")


def _candidate(candidate, project, offer):
    _object(
        candidate,
        {"name", "project", "offer_changes", "debounce_ms", "capacitance_uF", "regen_limit_Nm"},
        "candidate",
    )
    if not isinstance(candidate.get("name"), str) or not candidate["name"].strip():
        raise InputValidationError("Name each design", field="candidate.name")
    if "project" in candidate:
        project = Project.from_dict(candidate["project"])
    for key in ("debounce_ms", "capacitance_uF", "regen_limit_Nm"):
        if key in candidate:
            _number(candidate, key, positive=key == "capacitance_uF")
    if "offer_changes" in candidate and not isinstance(candidate["offer_changes"], dict):
        raise InputValidationError("Expected physical offer design changes", field="offer_changes")
    if "capacitance_uF" in candidate and project.has("dc_link"):
        data = project.data("dc_link")
        if data["C_uF"] != candidate["capacitance_uF"]:
            data["C_uF"] = candidate["capacitance_uF"]
            project = project.with_section(
                "dc_link",
                data,
                {
                    "origin": "estimated",
                    "source": "Candidate effective capacitance",
                    "revision": "study",
                    "qualified": False,
                },
            )
    all_changes = {**offer["design"].get("changes", {}), **candidate.get("offer_changes", {})}
    gears = {key: val for key, val in all_changes.items() if key in GEAR_CHANGES}
    if gears and project.has("driveline") and offer["boundary"] in ("e_axle", "integrated"):
        data = project.data("driveline")
        stage = data.get("reducer")
        if stage:
            for key in gears:
                _number(gears, key, positive=True)
            old_ratio = stage["ratio"]
            stage.update({GEAR_CHANGES[key]: value for key, value in gears.items()})
            rom = data.get("rom") or {}
            if "gear_ratio" in gears and rom.get("ratio") is not None:
                # The downstream gearing and the inertias are unchanged for this single-stage design variation.
                rom["ratio"] *= stage["ratio"] / old_ratio
            project = project.with_section(
                "driveline",
                data,
                {
                    "origin": "estimated",
                    "source": "Candidate single-speed stage; other gearing fixed",
                    "revision": "study",
                    "qualified": False,
                },
            )
    return project


def _combine(states):
    if "FAIL" in states:
        return "FAIL"
    if "INPUT_REQUIRED" in states:
        return "INPUT_REQUIRED"
    return "PASS" if states and all(s == "PASS" for s in states) else "UNKNOWN"


def _service(line, limit):
    if limit is None:
        return "NOT_APPLICABLE"
    if line.get("mode") == "parked_charge":
        return "NOT_APPLICABLE"
    m = line["metrics"]
    rpm, torque = m.get("motor_speed_rpm"), m.get("motor_torque_Nm")
    if rpm is None or torque is None:
        return "UNKNOWN"
    if rpm * torque >= 0:
        return "NOT_APPLICABLE"
    return "PASS" if abs(torque) <= limit else "FAIL"


def _setup(f, candidate, project, offer, line):
    m = line["metrics"]
    rpm, required = m.get("motor_speed_rpm"), m.get("motor_torque_Nm")
    if offer["boundary"] not in ("drive_unit", "e_axle"):
        return (
            None,
            "The transient plant requires a motor shaft with an isolated traction DC link. Shared converter loads need their own model.",
        )
    if set(offer["design"].get("changes", {})) - GEAR_CHANGES.keys():
        return (
            None,
            "Implement the RFQ parameter changes in the candidate project to use the identical plant in both calculations.",
        )
    if any(not project.has(n) for n in DYNAMIC if n != "driveline"):
        return None, "The candidate lacks the dynamic motor, DC link, controller, source or fault model."
    if rpm is None or required is None or rpm * required >= 0 or m.get("dc_terminal_V") is None:
        return None, "A signed regenerative shaft operating point and loaded terminal voltage are required."
    mechanisms = {x["id"]: x for x in project.data("fault_sim")["mechanisms"]}
    if mechanisms.get(f["backup"], {}).get("kind") != "overvoltage_sw":
        return None, "The selected software overvoltage monitor is absent from this design."
    faults = []
    if f.get("disable"):
        if mechanisms.get(f["disable"], {}).get("kind") != "overvoltage_hw":
            return None, "The declared primary overvoltage comparator is absent from this design."
        faults.append({"kind": "mechanism_disabled", "t_ms": 0.0, "params": {"mechanism": f["disable"]}})
    faults.append({"kind": "battery_disconnect", "t_ms": f["open_ms"] + f.get("conditioning_ms", 0.0)})
    command = math.copysign(min(abs(required), candidate.get("regen_limit_Nm", abs(required))), required)
    sc = {
        "speed_rpm": rpm,
        "torque_Nm": command,
        "horizon_ms": f["end_ms"] + f.get("conditioning_ms", 0.0),
        "h_max_us": f["step_us"],
        "faults": faults,
    }
    for key in ("pwm_model", "theta0_deg"):
        if key in f:
            sc[key] = f[key]
    if "debounce_ms" in candidate:
        sc["overrides"] = {"mechanisms." + f["backup"] + ".params.debounce_ms": candidate["debounce_ms"]}
    raw = next(x for x in offer["lines"] if x["id"] == f["line_id"])
    for k in ("winding_temp_C", "magnet_temp_C"):
        if raw.get(k) is not None:
            sc[k] = raw[k]
    return sc, None


def _trim(project, scenario, fault, voltage, desired_torque):
    """Match the physical shaft at the fault instant using pre-fault trajectories. Only a declared bench may vary Voc."""
    sc = dict(scenario)
    bounds = fault.get("source_ocv_range_V")
    ocv = project.data("dc_source")["Vdc_nominal_V"]
    if bounds:
        sc["Voc_V"] = min(bounds[1], max(bounds[0], ocv))
    injection_ms = fault["open_ms"] + fault.get("conditioning_ms", 0.0)
    history = []
    for attempt in range(6):
        probe = {
            **sc,
            "horizon_ms": injection_ms,
            "h_max_us": fault["step_us"] / 2,
            "faults": [e for e in sc["faults"] if e["kind"] != "battery_disconnect"],
        }
        run = api.fault_sim(probe, project)
        trace = run["trace"]
        if (
            run["status"] != "completed"
            or not len(trace["t"])
            or trace["t"][-1] + EVENT_BATCH_TOLERANCE_S < injection_ms / 1000
        ):
            break
        first = max(0, bisect_left(trace["t"], (injection_ms - fault["match_hold_ms"]) / 1000) - 1)
        torque_span = np.asarray(trace["T_shaft"][first:])
        bus_span = np.asarray(trace["v_dc"][first:])
        shaft = (float(torque_span.min()) + float(torque_span.max())) / 2
        bus = (float(bus_span.min()) + float(bus_span.max())) / 2
        torque_ok = np.max(np.abs(torque_span - desired_torque)) <= fault["match_torque_Nm"]
        voltage_ok = np.max(np.abs(bus_span - voltage)) <= fault["match_voltage_V"]
        if not all(math.isfinite(v) for v in (shaft, bus)):
            break
        history.append(
            {
                "controller_command_Nm": sc["torque_Nm"],
                "source_ocv_V": sc.get("Voc_V", ocv),
                "shaft_Nm": shaft,
                "terminal_V": bus,
                "shaft_range_Nm": [float(torque_span.min()), float(torque_span.max())],
                "terminal_range_V": [float(bus_span.min()), float(bus_span.max())],
            }
        )
        torque_error, voltage_error = desired_torque - shaft, voltage - bus
        if torque_ok and voltage_ok:
            break
        if attempt == 5 or (
            len(history) > 1
            and abs(history[-2]["shaft_Nm"] - shaft) < 1e-9
            and abs(history[-2]["terminal_V"] - bus) < 1e-9
        ):
            break
        if not torque_ok:
            sc["torque_Nm"] += torque_error
        if bounds and not voltage_ok:
            sc["Voc_V"] = min(bounds[1], max(bounds[0], sc["Voc_V"] + voltage_error))
    return sc, history


def _observed(run, sc, f, requested_dc, desired_torque, capacitance):
    """Use the true capacitor port and an observed opening. Time to a command is separate from the physical response."""
    events, tr = run["events"], run["trace"]
    openings = [e for e in events if e["kind"] == "plant" and e["source"] == "contactor"]
    injected = [e for e in events if e["kind"] == "fault" and e["source"] == "battery_disconnect"]
    if len(injected) != 1 or not any(
        abs(e["t"] - injected[0]["t"]) <= EVENT_BATCH_TOLERANCE_S for e in openings
    ):
        return {"status": "UNKNOWN", "reason": "Contactor opening at the specified injection was not observed."}
    t0 = injected[0]["t"]
    t = tr["t"]
    i = bisect_left(t, t0 - EVENT_BATCH_TOLERANCE_S)
    if i < 1 or i >= len(t) or abs(t[i] - t0) > EVENT_BATCH_TOLERANCE_S:
        return {"status": "UNKNOWN", "reason": "No physical sample at contactor opening."}
    v0, shaft, rpm = (tr[k][i] for k in ("v_dc", "T_shaft", "speed_rpm"))
    values = np.asarray(tr["v_dc"][i:], dtype=float)
    if len(values) < 2 or not np.isfinite(values).all() or not all(math.isfinite(v) for v in (v0, shaft, rpm)):
        return {"status": "UNKNOWN", "reason": "Incomplete DC link or shaft observations."}
    peak_index = i + int(values.argmax())
    peak = float(values.max())
    net_energy = float(tr["dc_net_energy_J"][peak_index] - tr["dc_net_energy_J"][i])
    storage = 0.5 * capacitance * 1e-6 * (peak**2 - v0**2)
    balance_error = net_energy - storage
    det = next(
        (e for e in events if e["kind"] == "detection" and e["source"] == f["backup"] and e["t"] >= t0), None
    )
    act = next(
        (e for e in events if e["kind"] == "actuation" and e["source"] == f["backup"] and e["t"] >= t0), None
    )
    previous = tr["bridge_actual"][i - 1]
    response = next((t[j] for j in range(i, len(t)) if tr["bridge_actual"][j] != previous), None)
    window = t0 - f["match_hold_ms"] / 1000
    # Include the sample bracketing the beginning. A single matching sample cannot establish a settled point.
    first = max(0, bisect_left(t, window) - 1)
    pre_voltage = np.asarray(tr["v_dc"][first : i + 1])
    pre_torque = np.asarray(tr["T_shaft"][first : i + 1])
    pre_speed = np.asarray(tr["speed_rpm"][first : i + 1])
    pre_current = np.asarray(tr["i_bat"][first:i])
    vlim = f["limit_V"]
    if not all(
        np.isfinite(a).all() for a in (pre_voltage, pre_torque, pre_speed, pre_current)
    ) or not math.isfinite(net_energy):
        return {"status": "UNKNOWN", "reason": "Missing finite pre-fault or net energy evidence."}
    row = {
        "open_V": v0,
        "open_torque_Nm": shaft,
        "open_speed_rpm": rpm,
        "peak_V": peak,
        "peak_after_open_ms": (t[peak_index] - t0) * 1000,
        "headroom_J": 0.5 * capacitance * 1e-6 * (vlim**2 - v0**2),
        "energy_to_peak_J": storage,
        "integrated_net_input_J": net_energy,
        "interval_energy_residual_J": balance_error,
        "backup_detect_ms": (det["t"] - t0) * 1000 if det else None,
        "backup_command_ms": (act["t"] - t0) * 1000 if act else None,
        "actual_bridge_change_ms": (response - t0) * 1000 if response is not None else None,
        "energy_residual_J": run["summary"]["energy"]["dc_residual_J"],
        "pre_voltage_range_V": [float(pre_voltage.min()), float(pre_voltage.max())],
        "pre_torque_range_Nm": [float(pre_torque.min()), float(pre_torque.max())],
        "required_fault_verdicts": {
            k: run["verdicts"].get(k, "UNKNOWN") for k in f.get("additional_requirements", [])
        },
        "other_failed": sorted(k for k, v in run["verdicts"].items() if v == "FAIL"),
        "unknown_requirements": sorted(k for k, v in run["verdicts"].items() if v == "UNKNOWN"),
    }
    if (
        i <= first
        or t[first] > window + EVENT_BATCH_TOLERANCE_S
        or len(pre_current) == 0
        or not np.isfinite(pre_current).all()
        or pre_current.max() >= 0
        or not np.all(np.abs(pre_voltage - requested_dc) <= f["match_voltage_V"])
        or not np.all(np.abs(pre_torque - desired_torque) <= f["match_torque_Nm"])
        or not np.allclose(pre_speed, sc["speed_rpm"], rtol=1e-10, atol=1e-8)
    ):
        return {
            **row,
            "status": "UNKNOWN",
            "reason": "The observed pre-fault operating point is outside the declared matching band.",
        }
    margin_J = 0.5 * capacitance * 1e-6 * (vlim**2 - peak**2)
    if not math.isfinite(balance_error) or abs(balance_error) >= abs(margin_J):
        return {
            **row,
            "status": "UNKNOWN",
            "reason": "The independent DC energy balance does not resolve the margin to the limit.",
        }
    if peak > vlim:
        return {**row, "status": "FAIL", "reason": "Observed capacitor voltage exceeded the design limit."}
    if run["status"] != "completed" or t[-1] + EVENT_BATCH_TOLERANCE_S < sc["horizon_ms"] * 1e-3:
        return {
            **row,
            "status": "UNKNOWN",
            "reason": "The requested post-opening observation window did not complete.",
        }
    return {
        **row,
        "status": "PASS",
        "reason": "Observed voltage stayed within the limit over the specified horizon.",
    }


def _fault_case(f, candidate, project, offer, line):
    sc, issue = _setup(f, candidate, project, offer, line)
    if issue:
        return {"status": "UNKNOWN", "reason": issue}
    c = project.data("dc_link")["C_uF"]
    service_torque = sc["torque_Nm"]
    requested_dc = line["metrics"]["dc_terminal_V"]
    sc, trim = _trim(project, sc, f, requested_dc, service_torque)
    results = []
    for step in (f["step_us"], f["step_us"] / 2):
        inputs = {**sc, "h_max_us": step}
        run = api.fault_sim(inputs, project)
        results.append(_observed(run, inputs, f, requested_dc, service_torque, c))
    coarse, fine = results
    status = fine["status"] if coarse["status"] == fine["status"] else "UNKNOWN"
    difference = abs(coarse["peak_V"] - fine["peak_V"]) if "peak_V" in coarse and "peak_V" in fine else None
    margin = f["limit_V"] - fine["peak_V"] if "peak_V" in fine else None
    reason = fine["reason"]
    if coarse["status"] != fine["status"] or (
        difference is not None and margin is not None and abs(margin) <= difference
    ):
        status, reason = "UNKNOWN", "The design limit is unresolved under time-step refinement."
    voltage_status = status
    required = {}
    for key in f.get("additional_requirements", []):
        a = coarse.get("required_fault_verdicts", {}).get(key)
        b = fine.get("required_fault_verdicts", {}).get(key)
        required[key] = a if a == b and a in ("PASS", "FAIL") and voltage_status != "UNKNOWN" else "UNKNOWN"
    status = _combine([voltage_status, *required.values()])
    return {
        "status": status,
        "voltage_status": voltage_status,
        "required_fault_verdicts": required,
        "reason": reason,
        "scenario": {**sc, "h_max_us": f["step_us"] / 2},
        "capacitance_uF": c,
        "limit_V": f["limit_V"],
        "requested_dc_V": requested_dc,
        "required_shaft_Nm": line["metrics"]["motor_torque_Nm"],
        "tested_shaft_target_Nm": service_torque,
        "preconditioning": trim,
        "peak_shift_V": difference,
        "margin_V": margin,
        "coarse": coarse,
        "fine": fine,
    }


def limiting_check(lines, cap):
    """Select a violated or open condition first, then the tightest comparable single-sided relative margin."""
    choices = []
    for line in lines:
        checks = list(line["checks"])
        if line["regen_cap_status"] not in ("NOT_APPLICABLE", "UNKNOWN"):
            checks.append(
                {
                    "id": "regen_service",
                    "label": "회생 시 제공 가능한 모터축 토크",
                    "status": line["regen_cap_status"],
                    "actual": abs(line["required_motor_torque_Nm"]),
                    "limit": cap,
                    "unit": "N·m",
                    "sense": "upper",
                }
            )
        for check in checks:
            actual, limit = check["actual"], check["limit"]
            margin = None
            if (
                type(actual) in (int, float)
                and type(limit) in (int, float)
                and limit != 0
                and check.get("sense") in ("upper", "lower")
            ):
                margin = (limit - actual if check["sense"] == "upper" else actual - limit) / abs(limit)
            if check["status"] == "PASS" and margin is None:
                continue
            priority = {"FAIL": 0, "INPUT_REQUIRED": 1, "UNKNOWN": 2, "PASS": 3}.get(check["status"])
            if priority is not None:
                item = {
                    k: check.get(k)
                    for k in ("id", "label", "status", "actual", "limit", "unit", "sense", "detail")
                }
                item.update(line_id=line["id"], relative_margin=margin)
                choices.append(((priority, margin if margin is not None else math.inf), item))
    return min(choices, key=lambda item: item[0])[1] if choices else None


def compare(body, project):
    _object(body, {"offer", "candidates", "fault"}, "system")
    base, candidates, fault = body.get("offer"), body.get("candidates"), body.get("fault")
    if (
        not isinstance(base, dict)
        or not isinstance(base.get("design"), dict)
        or not isinstance(base.get("lines"), list)
    ):
        raise InputValidationError("A fixed RFQ and its operating conditions are required", field="offer")
    if not isinstance(candidates, list) or not candidates:
        raise InputValidationError("Specify at least one candidate", field="candidates")
    if any(not isinstance(line, dict) or not isinstance(line.get("id"), str) for line in base["lines"]):
        raise InputValidationError("Each customer requirement needs an ID", field="offer.lines")
    if fault is not None:
        validate_fault_condition(fault, base)
    customer = {k: base.get(k) for k in ("customer", "rfq_id", "revision", "boundary", "components", "lines")}
    rows, names = [], set()
    with progress.span(len(candidates), "System design candidates") as span:
        for cand in candidates:
            product = _candidate(cand, project, base)
            name = cand["name"]
            if name in names:
                raise InputValidationError("Candidate names must be unique", field="name")
            names.add(name)
            if "debounce_ms" in cand and fault is None:
                raise InputValidationError(
                    "Select the software monitor and fault case for the debounce change", field="fault"
                )
            offer = copy.deepcopy(base)
            offer["design"]["changes"] = {**offer["design"].get("changes", {}), **cand.get("offer_changes", {})}
            result = run_offer(offer, product)
            lines = []
            for line in result["lines"]:
                service = _service(line, cand.get("regen_limit_Nm"))
                status = _combine([line["verdict"]] + ([] if service == "NOT_APPLICABLE" else [service]))
                lines.append(
                    {
                        "id": line["id"],
                        "status": status,
                        "rfq_status": line["verdict"],
                        "regen_cap_status": service,
                        "required_motor_torque_Nm": line["metrics"].get("motor_torque_Nm"),
                        "metrics": line["metrics"],
                        "checks": line["checks"],
                    }
                )
            statuses = [result["verdict"]] + [line["status"] for line in lines]
            dynamic = None
            if fault is not None:
                source_line = next(x for x in result["lines"] if x["id"] == fault["line_id"])
                try:
                    dynamic = _fault_case(fault, cand, product, offer, source_line)
                except (InputValidationError, OutsideModelDomain) as exc:
                    dynamic = {"status": "UNKNOWN", "reason": str(exc)}
                statuses.append(dynamic["status"])
            rows.append(
                {
                    "name": name,
                    "status": _combine(statuses),
                    "nominal": _combine(statuses[:-1] if dynamic else statuses),
                    "lines": lines,
                    "fault": dynamic,
                    "project": product.identity(sections(body)),
                    "limiting_check": limiting_check(lines, cand.get("regen_limit_Nm")),
                    "configuration_sha256": result["configuration_sha256"],
                    "rfq_input_sha256": result["input_sha256"],
                }
            )
            span.step(name)
    # Preserve the stored scope for earlier studies using the default averaged plant.
    scope = ("Declared RFQ rows and optionally the selected post-opening capacitor-voltage case and named "
             "requirements; averaged PWM, ideal semiconductor switches, constant machine parameters.")
    if fault is not None and fault.get("pwm_model") == "switched":
        scope = ("Declared RFQ ports, post-opening capacitor voltage and named requirements under explicit carrier "
                 "switching with ideal switches and constant machine parameters. Every observed pre-fault shaft "
                 "torque and terminal voltage sample must meet its band.")
    return {
        "boundary": base["boundary"],
        "customer_requirements_sha256": content_sha256(customer),
        "next_tests": _next_tests(candidates, rows),
        "fault_condition": copy.deepcopy(fault),
        "scope": scope,
        "candidates": rows,
        "passing": [r["name"] for r in rows if r["status"] == "PASS"],
    }


def candidate_trajectory(study, name):
    from .workbook import Study

    run = study.latest("system")
    if not run or study.impact(run):
        raise InputValidationError("Recompute the current system design comparison first")
    row = next((r for r in run["result"]["candidates"] if r["name"] == name), None)
    if row is None or not (row.get("fault") or {}).get("scenario"):
        raise InputValidationError("This candidate has no linked transient trajectory")
    candidate = next(c for c in run["task"]["input"]["candidates"] if c["name"] == name)
    child = Study(_candidate(candidate, study.project, run["task"]["input"]["offer"]))
    child.set_task(
        "protection",
        {"scenario": row["fault"]["scenario"], "candidates": []},
        basis=f"System design {name} · {run['id']} · {run['result']['customer_requirements_sha256']}",
    )
    return child


def _next_tests(candidates, rows):
    """Adjacent sampled designs that differ on a single physical dimension and reverse a scoped decision."""
    groups = defaultdict(list)
    for candidate, result in zip(candidates, rows):
        for source in ("candidate", "offer_changes"):
            values = candidate if source == "candidate" else candidate.get("offer_changes", {})
            for key, value in values.items():
                if type(value) not in (float, int):
                    continue
                fixed = copy.deepcopy(candidate)
                fixed.pop("name")
                fixed.setdefault("offer_changes", {})
                del (fixed if source == "candidate" else fixed["offer_changes"])[key]
                group = (source, key, content_sha256(fixed))
                groups[group].append((value, result["status"], result["name"]))
    suggestions = []
    for (source, key, _), samples in groups.items():
        ordered = sorted(samples)
        for left, right in zip(ordered, ordered[1:]):
            if left[0] == right[0] or {left[1], right[1]} != {"PASS", "FAIL"}:
                continue
            midpoint = left[0] / 2 + right[0] / 2
            if left[0] < midpoint < right[0]:
                suggestions.append(
                    {
                        "field": key,
                        "source": source,
                        "low": list(left),
                        "high": list(right),
                        "test_value": midpoint,
                    }
                )
    return suggestions


def add_next_test(study, index):
    run = study.latest("system")
    if not run or study.impact(run):
        raise InputValidationError("Recompute the current candidate comparison")
    tests = run["result"]["next_tests"]
    if type(index) is not int or not 0 <= index < len(tests):
        raise InputValidationError("Select a sampled PASS/FAIL interval", field="next_test")
    test = tests[index]
    task = study.tasks["system"]
    body = copy.deepcopy(task["input"])
    cand = copy.deepcopy(next(c for c in body["candidates"] if c["name"] == test["low"][2]))
    target = cand if test["source"] == "candidate" else cand["offer_changes"]
    target[test["field"]] = test["test_value"]
    stem = f"{test['low'][2]} · {test['field']}={test['test_value']:.6g}"
    cand["name"] = stem
    existing = {c["name"] for c in body["candidates"]}
    i = 1
    while cand["name"] in existing:
        i += 1
        cand["name"] = f"{stem} ({i})"
    body["candidates"].append(cand)
    study.set_task("system", body, task["question"], task.get("sources"), task.get("basis"))
    return cand["name"]
