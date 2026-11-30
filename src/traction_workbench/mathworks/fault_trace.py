"""Compare observed peaks on original sample grids for one reviewed, timed injection."""
from __future__ import annotations

import math

import numpy as np

from ..errors import InputValidationError
from ..extensions.faultsim.engine import EVENT_BATCH_TOLERANCE_S
from ..studies.workbook import fingerprint
from .fault_link import prepare_screen, project_basis

SCHEMA = "twb-company-fault-trace/1"
CHANNELS = {"dc_link_voltage": ("v_dc", "V"), "motor_shaft_torque": ("T_shaft", "N*m")}


def _series(times, values, label, *, binary=False):
    try:
        t, v = np.asarray(times), np.asarray(values)
    except (TypeError, ValueError) as exc:
        raise InputValidationError("expected scalar samples", field=label) from exc
    if (t.ndim != 1 or v.ndim != 1 or t.size < 2 or t.size != v.size or t.dtype.kind not in "iuf"
            or v.dtype.kind not in ("biuf" if binary else "iuf") or not np.isfinite(t).all()
            or not np.isfinite(v).all() or np.any(t[1:] < t[:-1]) or t[-1] <= t[0]):
        raise InputValidationError("expected finite 1-D samples on a nondecreasing clock", field=label)
    if binary and not np.isin(v, (0, 1)).all():
        raise InputValidationError("expected a recorded 0/1 fault activity signal", field=label)
    return t.astype(float), v.astype(float)


def _peaks(t, v, start, end):
    select = (t >= start) & (t <= end)
    t, v = t[select], v[select]
    if len(t) < 2 or t[0] == t[-1]:
        return None
    return {"samples": len(t), "minimum": float(v.min()), "maximum": float(v.max()),
            "time_of_max_s": float(t[v.argmax()]),
            "largest_gap_s": float(np.diff(np.r_[start, t, end]).max())}


def compare_trace(inventory, binding, study, target):
    prepared = prepare_screen(inventory, binding, study.project)
    run = study.latest("protection")
    if not run or run["task"] != prepared.tasks["protection"] or study.tasks.get("protection") != run["task"]:
        raise InputValidationError("the study must contain the run of this reviewed binding", field="study")
    if not isinstance(target, dict) or target.get("schema") != SCHEMA:
        raise InputValidationError(f"expected {SCHEMA}", field="trace")
    if target.get("binding_sha256") != binding["binding_sha256"] or target.get("revision") != inventory["revision"]:
        raise InputValidationError("external trace belongs to a different binding or revision", field="trace")
    if target.get("fault") != binding["source"]:
        raise InputValidationError("logged model, element or fault differs from the mapping", field="trace.fault")
    for field in ("run_id", "signal_path", "activity_path", "release"):
        if not isinstance(target.get(field), str) or not target[field].strip():
            raise InputValidationError("source identification required", field=field)
    if target.get("origin") not in ("MATLAB_TIMESERIES", "SYNTHETIC_FIXTURE"):
        raise InputValidationError("declare the origin of this trace", field="origin")
    if target["signal_path"] == target["activity_path"]:
        raise InputValidationError("identify separate physical and fault-activity signals", field="signal_path")
    quantity = target.get("quantity")
    if not isinstance(quantity, str) or quantity not in CHANNELS or target.get("unit") != CHANNELS[quantity][1]:
        raise InputValidationError("declare dc_link_voltage [V] or motor_shaft_torque [N*m]", field="quantity/unit")
    ch, unit = CHANNELS[quantity]
    t, v = _series(target.get("time_s"), target.get("values"), "physical trace")
    ta, active = _series(target.get("activity_time_s"), target.get("fault_active"), "fault activity", binary=True)
    res = run["result"]
    ref_t, ref = _series(res["trace"]["t"], res["trace"][ch], "Python trace")
    out = {"schema": "twb-company-fault-comparison/1", "status": "INSUFFICIENT_EVIDENCE",
           "quantity": quantity, "unit": unit, "inventory_sha256": binding["inventory_sha256"],
           "binding_sha256": binding["binding_sha256"], "python_run": run["id"], "python_project": project_basis(study.project),
           "trace_sha256": fingerprint(target),
           "source": {k: target[k] for k in ("origin", "run_id", "revision", "release", "fault", "signal_path", "activity_path")},
           "safety_verdict": "NOT_ASSESSED", "issues": []}
    sc = binding["scenario"]
    request = sc.get("request") or {}
    command = sc["torque_Nm"] if sc.get("torque_Nm") is not None else request.get("T0_Nm")
    if request.get("kind", "constant") != "constant" or command is None:
        out["issues"].append("This trace comparison supports a declared constant shaft torque request.")
        return out
    conditions = target.get("conditions")
    expected = {"speed_rpm": sc["speed_rpm"], "torque_Nm": command}
    if not isinstance(conditions, dict) or any(
            isinstance(conditions.get(k), bool) or conditions.get(k) != v for k, v in expected.items()):
        raise InputValidationError("executed speed or shaft torque setpoint differs from the mapping", field="conditions")
    out["checked_setpoints"] = expected
    faults = [e for e in res["events"] if e["kind"] == "fault"]
    if res["status"] != "completed" or len(faults) != 1 or not res["fault_exposure"][0]["injected"]:
        out["issues"].append("Python run did not complete with one observed injection.")
        return out
    rises = np.flatnonzero(np.diff(active) == 1)
    if active[0] != 0 or len(rises) != 1:
        out["issues"].append("A logged false-to-true transition is needed for this single injection.")
        return out
    j = rises[0]
    py_event = float(faults[0]["t"])
    first_on = float(ta[j+1])
    end = binding["scenario"]["horizon_ms"] / 1000
    out["requested_end_s"] = end
    # The engine coalesces the scheduled end with a neighbouring discrete event.
    # Use that observed endpoint for both traces without extending either signal.
    if 0 < end - ref_t[-1] <= EVENT_BATCH_TOLERANCE_S:
        end = float(ref_t[-1])
    start = max(first_on, py_event)
    out["target_injection_bracket_s"] = [float(ta[j]), first_on]
    out["python_injection_s"] = py_event
    out["injection_delta_bracket_ms"] = [1000 * (float(ta[j]) - py_event), 1000 * (first_on - py_event)]
    # Only tolerate floating-point rounding of the serialized endpoint, never a missing sample interval.
    epsilon = 8 * math.ulp(float(end))
    if start >= end or any(x[0] > start + epsilon or x[-1] < end - epsilon for x in (t, ta, ref_t)):
        out["issues"].append("Both physical traces and the activity log must cover the common post-injection window.")
        return out
    a, b = _peaks(ref_t, ref, start, end), _peaks(t, v, start, end)
    if a is None or b is None:
        out["issues"].append("Two distinct physical sample times per signal are required inside the evaluation window.")
        return out
    out.update(status="COMPARED_AT_SAMPLES", window_s=[start, end], python=a, target=b,
               target_minus_python={k: b[k] - a[k] for k in ("minimum", "maximum")})
    return out
