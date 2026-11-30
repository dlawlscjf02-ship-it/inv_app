"""Probe the backup voltage monitor with a sensor pulse and the DC source still connected."""

from __future__ import annotations

import copy
import math
from bisect import bisect_left

from ..errors import InputValidationError
from ..extensions.faultsim.engine import EVENT_BATCH_TOLERANCE_S


def substitute_opening(scenario, offset_V, duration_ms, shift_us):
    """Keep the candidate's warmed-up operating point, latent fault and full observation horizon."""
    for name, value in (("offset_V", offset_V), ("duration_ms", duration_ms), ("shift_us", shift_us)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise InputValidationError("Enter a finite sensor pulse parameter", field=name)
    if duration_ms <= 0:
        raise InputValidationError("Pulse duration must be positive. Use zero voltage offset for a control.", field="duration_ms")
    sc = copy.deepcopy(scenario)
    opens = [f for f in sc["faults"] if f["kind"] == "battery_disconnect"]
    if len(opens) != 1:
        raise InputValidationError("A unique contactor opening is required as the timing reference.")
    start = opens[0]["t_ms"] + shift_us / 1000
    if not 0 < start < start + duration_ms < sc["horizon_ms"]:
        raise InputValidationError("Observe a pre-pulse sample, the entire pulse and its clearance inside the horizon.")
    sc["faults"][sc["faults"].index(opens[0])] = {
        "kind": "sensor", "t_ms": start,
        "params": {"target": "vdc_monitor", "mode": "offset", "value": offset_V, "duration_ms": duration_ms},
    }
    return sc


def observe(run, monitor):
    """Report events and plant truth only for the completed injected trajectory, without an immunity verdict."""
    events, trace = run["events"], run["trace"]
    pulse = [e for e in events if e["kind"] == "fault" and e["source"] == "sensor" and
             e["fault"]["params"].get("target") == "vdc_monitor" and e["fault"]["params"].get("mode") == "offset"]
    result = {"monitor": monitor, "status": "UNKNOWN"}
    if len(pulse) != 1:
        return {**result, "reason": "A single injected monitor voltage pulse was not observed."}
    injected = pulse[0]
    start = injected["t"]
    duration = injected["fault"]["params"].get("duration_s")
    t = trace["t"]
    i = bisect_left(t, start - EVENT_BATCH_TOLERANCE_S)
    horizon = run["scenario"]["horizon_ms"] / 1000
    cleared = any(e["kind"] == "fault_cleared" and e["source"] == "sensor" and
                  e.get("fault") == injected.get("fault") and duration is not None and
                  abs(e["t"] - start - duration) <= EVENT_BATCH_TOLERANCE_S for e in events)
    if not (run["status"] == "completed" and cleared and 0 < i < len(t) and
            abs(t[i] - start) <= EVENT_BATCH_TOLERANCE_S and t[-1] >= horizon - EVENT_BATCH_TOLERANCE_S):
        return {**result, "reason": "Need the pre-pulse sample, injection, clearance and the full observation horizon."}
    if any(e["kind"] == "plant" and e["source"] == "contactor" for e in events):
        return {**result, "reason": "The contactor changed state during the closed-contactor experiment."}
    signals = [trace.get(k, ()) for k in ("v_dc", "bridge_actual", "T_shaft", "speed_rpm")]
    if any(len(signal) != len(t) or not all(math.isfinite(x) for x in signal[i-1:]) for signal in signals):
        return {**result, "reason": "Physical voltage or actual bridge-state samples are incomplete."}
    bridge = trace["bridge_actual"]
    detection = next((e["t"] for e in events if e["kind"] == "detection" and e["source"] == monitor
                      and e["t"] >= start - EVENT_BATCH_TOLERANCE_S), None)
    prior_detections = any(e["kind"] == "detection" and e["source"] == monitor and
                           e["t"] < start - EVENT_BATCH_TOLERANCE_S for e in events)
    if prior_detections:
        return {**result, "reason": "The selected monitor had already detected a fault before the pulse."}
    changed = next((t[j] for j in range(i, len(t)) if bridge[j] != bridge[i - 1]), None)
    actuation = next((e for e in events if e["kind"] == "actuation" and e["source"] == monitor
                      and e["t"] >= start - EVENT_BATCH_TOLERANCE_S), None)
    last = len(t) if detection is None else bisect_left(t, detection + EVENT_BATCH_TOLERANCE_S)
    return {"status": "OBSERVED", "monitor": monitor, "offset_V": injected["fault"]["params"]["value"],
            "duration_ms": duration * 1000, "start_ms": start * 1000, "observed_until_ms": t[-1] * 1000,
            "detected": detection is not None, "bridge_changed": changed is not None,
            "pre_pulse_voltage_V": trace["v_dc"][i - 1], "pre_pulse_shaft_Nm": trace["T_shaft"][i - 1],
            "pre_pulse_rpm": trace["speed_rpm"][i - 1],
            "detection_after_start_ms": None if detection is None else (detection - start) * 1000,
            "monitor_actuation_after_start_ms": None if actuation is None else (actuation["t"] - start) * 1000,
            "actual_bridge_after_start_ms": None if changed is None else (changed - start) * 1000,
            "physical_peak_through_detection_or_end_V": max(trace["v_dc"][i:last])}
