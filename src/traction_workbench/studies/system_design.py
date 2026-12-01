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
from ..extensions.faultsim.protection import debounce_activations
from ..identity import content_sha256
from ..io import drive_from_dict, inverter_from_dict
from ..project import Project
from .rfq_scope import exclusion_record, unmodelled_clauses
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


def fault_line_ids(fault):
    """Read the original single-point contract and the explicit multipoint contract."""
    if fault is None:
        return []
    if ("line_id" in fault) == ("line_ids" in fault):
        raise InputValidationError("Select one or more RFQ points using line_id or line_ids", field="line_ids")
    ids = fault.get("line_ids", [fault.get("line_id")])
    if (not isinstance(ids, list) or not ids or any(not isinstance(key, str) or not key.strip() for key in ids)
            or len(set(ids)) != len(ids)):
        raise InputValidationError("Specify distinct, nonempty RFQ point IDs", field="line_ids")
    return list(ids)


def untested_regen_lines(offer, fault):
    """Identify other signed regenerative customer shaft points, independently of a candidate's capability."""
    if fault is None or offer.get("boundary") not in ("drive_unit", "e_axle"):
        return []
    prefix = "shaft" if offer["boundary"] == "drive_unit" else "output"
    tested = set(fault_line_ids(fault))
    result = []
    for line in offer["lines"]:
        speed, torque = line.get(prefix + "_speed_rpm"), line.get(prefix + "_torque_Nm")
        if (line["id"] not in tested and type(speed) in (float, int) and type(torque) in (float, int)
                and math.isfinite(speed) and math.isfinite(torque) and speed * torque < 0):
            result.append(line["id"])
    return result


def validate_fault_condition(fault, offer):
    """Validate the shared transient conditions used by the desktop and calculation."""
    _object(
        fault,
        {
            "line_id",
            "line_ids",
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
    for key in ("backup", "basis"):
        if not isinstance(fault.get(key), str) or not fault[key].strip():
            raise InputValidationError("Specify the model ID or the engineering basis", field=key)
    if set(fault_line_ids(fault)) - {row["id"] for row in offer["lines"]}:
        raise InputValidationError("Select existing customer operating points", field="line_ids")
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
        {"name", "project", "offer_changes", "inverter", "debounce_ms", "capacitance_uF", "regen_limit_Nm", "scope_exclusions", "supplier"},
        "candidate",
    )
    if not isinstance(candidate.get("name"), str) or not candidate["name"].strip():
        raise InputValidationError("Name each design", field="candidate.name")
    if "supplier" in candidate and (not isinstance(candidate["supplier"], str) or not candidate["supplier"].strip()):
        raise InputValidationError("Enter the public supplier name.", field="candidate.supplier")
    if "project" in candidate:
        project = Project.from_dict(candidate["project"], capture_references=False)
    if "inverter" in candidate and offer["boundary"] != "inverter":
        raise InputValidationError("Candidate inverter specifications require the standalone inverter boundary.",
                                   field="candidate.inverter")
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


def _candidate_inverter(offer, candidate, project):
    """An imported product owns its ratings. Keep the RFQ terminals and requested AC conditions fixed."""
    reference = offer.get("inverter", {})
    if "inverter" in candidate:
        spec = candidate["inverter"]
        _object(spec, {"electrical", "frequency_range_Hz", "basis"}, "candidate.inverter")
        if "electrical" in spec and not isinstance(spec["electrical"], dict):
            raise InputValidationError("A standalone electrical specification must be an object.", field="candidate.inverter.electrical")
        if "project" not in candidate and "electrical" not in spec:
            return copy.deepcopy({**reference, **spec})
        if "project" in candidate and project.has("drive") and "electrical" in spec:
            rated = drive_from_dict(project.data("drive")).inverter
            if content_sha256(inverter_from_dict(spec["electrical"])) != content_sha256(rated):
                raise InputValidationError("The candidate card conflicts with its imported project inverter. "
                                           "Select one product revision.", field="candidate.inverter.electrical")
            spec = {key: value for key, value in spec.items() if key != "electrical"}
        return copy.deepcopy(spec)
    if "project" in candidate:
        # The source document and frequency range describe the reference article, even
        # when its electrical ratings came from the active project's drive section.
        return {}
    return copy.deepcopy(reference)


def candidate_scope_approval(base, candidate, project, line_id, clause, reference):
    product = _candidate(candidate, project, base)
    return _candidate_exclusion(base, candidate, product, line_id, clause, reference)


def _candidate_exclusion(base, candidate, project, line_id, clause, reference):
    """Identify approval for this customer clause on this particular offered product."""
    line = next((line for line in base["lines"] if line["id"] == line_id), None)
    if line is None:
        raise InputValidationError("Select a customer RFQ line.", field="line_id")
    approved = exclusion_record(clause, reference, base, line)
    physical = {k: v for k, v in candidate.items() if k not in ("project", "scope_exclusions", "offer_changes")}
    physical["offer_changes"] = candidate.get("offer_changes", {})
    physical["product"] = project.digest()
    # Capture the common product data used by variants that inherit an RFQ electrical card.
    common = {k: v for k, v in base.items() if k not in ("lines", "commercial")}
    return {"line_id": line_id, **approved,
            "candidate_sha256": content_sha256([physical, common, approved])}


def _candidate_offer(base, cand, product):
    offer = copy.deepcopy(base)
    offer["design"]["name"] = cand["name"]
    if "project" in cand or "electrical" in cand.get("inverter", {}):
        offer.pop("supplier", None)
    if "supplier" in cand:
        offer["supplier"] = cand["supplier"]
    if offer["boundary"] == "inverter":
        offer["inverter"] = _candidate_inverter(offer, cand, product)
        if "project" in cand:
            # Reference design changes belong to its product, not to the fixed customer request.
            offer["design"]["changes"] = {}
        elif "electrical" in cand.get("inverter", {}):
            offer["design"].get("changes", {}).pop("inverter_current_peak_A", None)
    offer["design"]["changes"] = {**offer["design"].get("changes", {}), **cand.get("offer_changes", {})}
    records = cand.get("scope_exclusions", [])
    if not isinstance(records, list):
        raise InputValidationError("Specify customer-approved exclusions by line.", field="candidate.scope_exclusions")
    by_id = {line["id"]: line for line in offer["lines"]}
    for record in records:
        fields = {"line_id", "clause", "reference", "sha256", "candidate_sha256"}
        if not isinstance(record, dict) or set(record) != fields or any(not isinstance(v, str) for v in record.values()):
            raise InputValidationError("Invalid candidate scope approval.", field="candidate.scope_exclusions")
        line = by_id.get(record["line_id"])
        if not line:
            continue
        if record["clause"] not in unmodelled_clauses(line.get("text", ""), line.get("mode")):
            continue
        current = _candidate_exclusion(base, cand, product, line["id"], record["clause"], record["reference"])
        if record == current:
            line.setdefault("scope_exclusions", []).append({k: record[k] for k in ("clause", "reference", "sha256")})
    return offer


def customer_requirements_digest(offer):
    return content_sha256({k: offer.get(k) for k in ("customer", "rfq_id", "revision", "boundary", "components", "lines")})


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
    window_complete = bool(run["status"] == "completed" and t[-1] + EVENT_BATCH_TOLERANCE_S >= sc["horizon_ms"] * 1e-3)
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
        return {**row, "status": "FAIL", "window_complete": window_complete,
                "reason": "Observed capacitor voltage exceeded the design limit."}
    if not window_complete:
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
    difference = abs(coarse["peak_V"] - fine["peak_V"]) if "peak_V" in coarse and "peak_V" in fine else None
    margin = f["limit_V"] - fine["peak_V"] if "peak_V" in fine else None
    qualified_runs = all(obs["status"] in ("PASS", "FAIL") for obs in (coarse, fine))
    status, reason = fine["status"], fine["reason"]
    if not qualified_runs:
        status = "UNKNOWN"
        reason = fine["reason"] if fine["status"] == "UNKNOWN" else coarse["reason"]
    elif coarse["status"] != fine["status"] or (
        difference is not None and margin is not None and abs(margin) <= difference
    ):
        status, reason = "UNKNOWN", "The design limit is unresolved under time-step refinement."
    voltage_status = status
    required = {}
    for key in f.get("additional_requirements", []):
        a = coarse.get("required_fault_verdicts", {}).get(key)
        b = fine.get("required_fault_verdicts", {}).get(key)
        # Each trajectory must qualify at the requested point. Its named TSR has its own threshold.
        required[key] = a if qualified_runs and a == b and a in ("PASS", "FAIL") else "UNKNOWN"
    status = _combine([voltage_status, *required.values()])
    open_requirements = [f"{key}={value}" for key, value in required.items() if value != "PASS"]
    if open_requirements:
        reason += " Additional requirement verdicts were " + ", ".join(open_requirements) + "."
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


def fault_cases(candidate, condition):
    """Expose real trajectories by RFQ point, including single-point studies saved by earlier releases."""
    fault = candidate.get("fault")
    if not fault or not condition:
        return {}
    if "cases" in fault:
        return {point: fault["cases"][point] for point in fault_line_ids(condition)}
    return {fault_line_ids(condition)[0]: fault}


def _limiting_point(cases):
    order = {"FAIL": 0, "INPUT_REQUIRED": 1, "UNKNOWN": 2, "PASS": 3}

    def priority(key):
        case = cases[key]
        margin = case.get("margin_V")
        return order[case["status"]], math.inf if margin is None else margin

    return min(cases, key=priority)


def _prior_cases(previous, body, project_ref, environment, *, current_project=None):
    """Permit reuse only from an intact run of this implementation under identical numerical conditions."""
    from .workbook import fingerprint

    if not previous or not body.get("fault") or previous["kind"] != "system":
        return {}
    if not environment.get("source_sha256") or previous["environment"] != environment:
        return {}
    prior = previous["task"]["input"]
    if not prior.get("fault") or previous["project_ref"] != project_ref:
        return {}
    if current_project is not None:
        from .workbook import _legacy_candidates, _legacy_drive_change
        if _legacy_candidates(previous) or _legacy_drive_change(previous, current_project, current_project):
            return {}
    def common(spec):
        condition = {k: v for k, v in spec["fault"].items() if k not in ("line_ids", "line_id")}
        return fingerprint([spec["offer"], condition])

    if common(prior) != common(body) or previous["id"] != fingerprint({k: v for k, v in previous.items() if k != "id"}):
        return {}
    result = {}
    for candidate, row in zip(prior["candidates"], previous["result"]["candidates"], strict=True):
        signature = fingerprint(candidate)
        for point, case in fault_cases(row, prior["fault"]).items():
            extra = case.get("required_fault_verdicts", {})
            verdicts = [case.get("status"), case.get("voltage_status")]
            verdicts.extend(extra.get(req) for req in prior["fault"].get("additional_requirements", []))
            if case.get("scenario") and all(v in ("PASS", "FAIL") for v in verdicts):
                result[signature, point] = case
    return result


def validate_reuse_receipt(receipt, run, source):
    """Check saved case lineage against both immutable runs, even on a different machine."""
    from .workbook import fingerprint

    body = run["task"]["input"]
    if (run["kind"] != "system" or not body.get("fault") or receipt["reused_from_run"] != source["id"]
            or receipt["run"] != run["id"] or run["id"] == source["id"] or not receipt["reused_fault_cases"]):
        raise InputValidationError("Invalid source for reused fault evidence")
    available = _prior_cases(source, body, run["project_ref"], run["environment"])
    names = {c["name"]: fingerprint(c) for c in body["candidates"]}
    by_name = {c["name"]: fault_cases(c, body["fault"]) for c in run["result"]["candidates"]}
    expected = {(name, point) for name in names for point in fault_line_ids(body["fault"])}
    all_pairs = receipt["computed_fault_cases"] + receipt["reused_fault_cases"]
    if len(all_pairs) != len(expected) or {tuple(pair) for pair in all_pairs} != expected:
        raise InputValidationError("The saved execution does not cover the selected candidates and points")
    for name, point in receipt["reused_fault_cases"]:
        old = available.get((names[name], point))
        if old is None or fingerprint(old) != fingerprint(by_name[name][point]):
            raise InputValidationError("The two runs disagree on the source of a reused fault case")


def _evaluate_fault_points(fault, candidate, product, offer, lines, prior_cases, calculated, reused):
    from .workbook import fingerprint

    points = fault_line_ids(fault)
    signature = fingerprint(candidate)
    by_point = {line["id"]: line for line in lines}
    condition = {k: v for k, v in fault.items() if k not in ("line_ids", "line_id")}
    cases = {}
    with progress.span(len(points), "Fault operating points") as tests:
        for point in points:
            tests.step(point)
            key = signature, point
            if key in prior_cases:
                cases[point] = copy.deepcopy(prior_cases[key])
                reused.append([candidate["name"], point])
                continue
            try:
                cases[point] = _fault_case({**condition, "line_id": point}, candidate, product, offer, by_point[point])
            except (InputValidationError, OutsideModelDomain) as exc:
                cases[point] = {"status": "UNKNOWN", "reason": str(exc)}
            calculated.append([candidate["name"], point])
    if len(points) == 1:
        return cases[points[0]]
    return {"status": _combine([case["status"] for case in cases.values()]),
            "limiting_line_id": _limiting_point(cases), "cases": cases}


def evaluate_system_candidate(base, cand, product, fault, prior_cases, calculated, reused):
    """Evaluate one physical candidate, retaining its complete RFQ response for customer handoff."""
    offer = _candidate_offer(base, cand, product)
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
    dynamic, monitor_period = None, None
    if fault is not None:
        dynamic = _evaluate_fault_points(fault, cand, product, offer, result["lines"], prior_cases,
                                         calculated, reused)
        statuses.append(dynamic["status"])
        if "debounce_ms" in cand and product.has("fault_sim"):
            mechanisms = product.data("fault_sim")["mechanisms"]
            monitor_period = next((m.get("period_ms") for m in mechanisms if m["id"] == fault["backup"]
                                          and m["kind"] == "overvoltage_sw"), None)
    row = {
        "name": cand["name"],
        "status": _combine(statuses),
        "nominal": _combine(statuses[:-1] if dynamic else statuses),
        "lines": lines,
        "fault": dynamic,
        "project": product.identity(sorted(set(result["source"]["sections"]) | (set(DYNAMIC) if fault else set()))),
        "limiting_check": limiting_check(lines, cand.get("regen_limit_Nm")),
        "configuration_sha256": result["configuration_sha256"],
        "rfq_input_sha256": result["input_sha256"],
    }
    if offer["boundary"] == "inverter":
        for line in result["lines"]:
            witness = line["evidence"]
            if "inverter_id" in witness:
                row["inverter_rating"] = {
                    "inverter_id": witness["inverter_id"],
                    "source": ("candidate.inverter.electrical" if "inverter" in cand
                               and witness["rating_source"] == "inverter.electrical" else witness["rating_source"]),
                    "electrical_sha256": witness["inverter_electrical_sha256"],
                    "frequency_basis": offer["inverter"].get("basis", ""),
                }
                if "inverter_current_peak_A" in offer["design"]["changes"]:
                    row["inverter_rating"]["proposed_current_peak_A"] = offer["design"]["changes"]["inverter_current_peak_A"]
                break
    return row, result, offer, monitor_period


def compare(body, project, *, previous=None, execution=None):
    from .workbook import fingerprint, runtime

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
    points = fault_line_ids(fault)
    prior_cases = {}
    if previous and points:
        current_project = project.to_dict()
        prior_cases = _prior_cases(previous, body, fingerprint(current_project), runtime(), current_project=current_project)
    calculated, reused = [], []
    rows, names, monitor_periods = [], set(), {}
    with progress.span(len(candidates), "System design candidates") as span:
        for cand in candidates:
            product = _candidate(cand, project, base)
            name = cand["name"]
            span.step(name)
            if name in names:
                raise InputValidationError("Candidate names must be unique", field="name")
            names.add(name)
            if "debounce_ms" in cand and fault is None:
                raise InputValidationError(
                    "Select the software monitor and fault case for the debounce change", field="fault"
                )
            row, _, _, period = evaluate_system_candidate(base, cand, product, fault, prior_cases, calculated, reused)
            rows.append(row)
            if period is not None:
                monitor_periods[name] = period
    if execution is not None and points:
        execution.update(computed_fault_cases=calculated, reused_fault_cases=reused,
                         reused_from_run=previous["id"] if reused else None)
    # Preserve the stored scope for earlier studies using the default averaged plant.
    scope = ("Declared RFQ rows and optionally the selected post-opening capacitor-voltage case and named "
             "requirements; averaged PWM, ideal semiconductor switches, constant machine parameters.")
    if fault is not None and fault.get("pwm_model") == "switched":
        scope = ("Declared RFQ ports, post-opening capacitor voltage and named requirements under explicit carrier "
                 "switching with ideal switches and constant machine parameters. Every observed pre-fault shaft "
                 "torque and terminal voltage sample must meet its band.")
    if len(points) > 1:
        scope = ("Every declared RFQ row and the selected post-opening capacitor-voltage and named requirements "
                 "at each of the specified operating points. " + fault.get("pwm_model", "averaged") +
                 " PWM, ideal switches and constant machine parameters.")
    next_tests, resolved = _next_tests(candidates, rows, monitor_periods)
    result = {
        "boundary": base["boundary"],
        "customer_requirements_sha256": customer_requirements_digest(base),
        "next_tests": next_tests,
        "fault_condition": copy.deepcopy(fault),
        "scope": scope,
        "candidates": rows,
        "passing": [r["name"] for r in rows if r["status"] == "PASS"],
    }
    untested = untested_regen_lines(base, fault)
    if untested:
        result["untested_regen_points"] = untested
    if resolved:
        result["resolved_debounce_intervals"] = resolved
    return result


def candidate_trajectory(study, name, line_id=None, *, sensor_pulse=None):
    from .workbook import Study

    run = study.latest("system")
    if not run or study.impact(run):
        raise InputValidationError("Recompute the current system design comparison first")
    row = next((r for r in run["result"]["candidates"] if r["name"] == name), None)
    cases = fault_cases(row or {}, run["result"]["fault_condition"])
    if len(cases) > 1 and line_id is None:
        raise InputValidationError("Select the RFQ point for the trajectory: " + ", ".join(cases), field="line_id")
    point = line_id if line_id is not None else next(iter(cases), None)
    case = cases.get(point, {})
    if not case.get("scenario"):
        raise InputValidationError("This candidate has no linked transient trajectory")
    candidate = next(c for c in run["task"]["input"]["candidates"] if c["name"] == name)
    child = Study(_candidate(candidate, study.project, run["task"]["input"]["offer"]))
    request = {"scenario": case["scenario"], "candidates": []}
    basis = f"System design {name} · {point} · {run['id']} · {run['result']['customer_requirements_sha256']}"
    question = None
    if sensor_pulse is not None:
        from .sensor_pulse import substitute_opening
        if not isinstance(sensor_pulse, (list, tuple)) or len(sensor_pulse) != 3:
            raise InputValidationError("Supply offset (V), duration (ms) and timing shift (µs).")
        request["scenario"] = substitute_opening(case["scenario"], *sensor_pulse)
        request["pulse_monitor"] = run["result"]["fault_condition"]["backup"]
        question = f"{name} · {point} · 접촉기가 닫힌 상태에서 전압 센서 펄스가 보호 검출과 실제 브리지 전환을 일으키는가?"
        basis += " · sensor-only offset in place of the scheduled opening"
    child.set_task("protection", request, question, basis=basis)
    return child


def add_untested_regen_points(study):
    """Extend the existing fault contract to the remaining known regenerative RFQ points."""
    run = study.latest("system")
    if not run or study.impact(run):
        raise InputValidationError("Recompute the current system comparison before extending its coverage")
    task = study.tasks["system"]
    body = copy.deepcopy(task["input"])
    fault = body.get("fault")
    remaining = untested_regen_lines(body["offer"], fault)
    if not remaining:
        raise InputValidationError("No additional signed regenerative RFQ points were found")
    points = fault_line_ids(fault) + remaining
    fault.pop("line_id", None)
    fault["line_ids"] = points
    study.set_task("system", body, task["question"], task.get("sources"), task.get("basis"))
    return remaining


def _next_tests(candidates, rows, monitor_periods):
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
    suggestions, resolved = [], []
    for (source, key, _), samples in groups.items():
        ordered = sorted(samples)
        for left, right in zip(ordered, ordered[1:]):
            if left[0] == right[0] or {left[1], right[1]} != {"PASS", "FAIL"}:
                continue
            midpoint = left[0] / 2 + right[0] / 2
            period = monitor_periods.get(left[2])
            if key == "debounce_ms" and period and period == monitor_periods.get(right[2]):
                low_count, high_count = (debounce_activations(value * .001, period * .001)
                                         for value in (left[0], right[0]))
                if high_count <= low_count + 1:
                    resolved.append({"period_ms": period, "low": list(left), "high": list(right),
                                     "low_consecutive_samples": low_count, "high_consecutive_samples": high_count})
                    continue
                if high_count > low_count + 1:
                    middle_count = debounce_activations(midpoint * .001, period * .001)
                    if middle_count in (low_count, high_count):
                        midpoint = ((low_count + high_count) // 2) * period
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
    return suggestions, resolved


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
    marker = f" · {test['field']}="
    base_name = test["low"][2].partition(marker)[0]
    stem = f"{base_name}{marker}{test['test_value']:.6g}"
    cand["name"] = stem
    existing = {c["name"] for c in body["candidates"]}
    i = 1
    while cand["name"] in existing:
        i += 1
        cand["name"] = f"{stem} ({i})"
    body["candidates"].append(cand)
    study.set_task("system", body, task["question"], task.get("sources"), task.get("basis"))
    return cand["name"]
