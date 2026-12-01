"""Choose comparative tests before inspecting external evidence, then decide per physical configuration."""
from __future__ import annotations

import copy
from hashlib import sha256
import itertools
import json
import math

from ..errors import InputValidationError
from . import campaign_controls as controls
from ..extensions.protection import ov_peak_after_trigger

SCHEMA = "twb-decision-campaign/1"
PLAN = "twb-decision-plan/1"
OBSERVATION = "twb-decision-observation/1"
BATCH = "twb-decision-observations/1"
ORIGINS = ("bench", "detailed_model", "synthetic_replay")
ROLES = ("normal", "challenge", "held_out")


def _check(ok, field, message):
    if not ok:
        raise InputValidationError(message, field=field)


def _obj(value, keys, field):
    _check(isinstance(value, dict) and not set(value) - set(keys.split()), field, "Unknown field or expected object.")
    return value


def _text(value, field):
    _check(isinstance(value, str) and bool(value.strip()), field, "A source, identifier or description is required.")
    return value


def _num(value, field, *, positive=False, nonnegative=False, integer=False):
    try:
        finite = type(value) in (float, int) and math.isfinite(value)
    except OverflowError:
        finite = False
    _check(finite and (not integer or type(value) is int)
           and (not positive or value > 0) and (not nonnegative or value >= 0), field, "Invalid numerical bound.")
    return value


def _rows(value, field, *, empty=False):
    _check(isinstance(value, list) and (empty or value), field, "Expected an explicit list.")
    return value


def _interval(values, field, *, open_bounds=False, strict=False):
    _check(isinstance(values, list) and len(values) == 2, field, "Supply two ordered bounds.")
    lo, hi = values
    for v in values:
        if v is not None or not open_bounds:
            _num(v, field)
    _check(any(v is not None for v in values) and (None in values or (lo < hi if strict else lo <= hi)),
           field, "Empty or reversed interval.")
    return values


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def _sha(s):
    return sha256(s.encode("utf-8")).hexdigest()


def _signal(window=(0., .01)):
    return {"quantity": "dc_link_voltage", "port": "capacitor_dc_terminal", "unit": "V", "statistic": "max",
            "time_origin": "start_of_acquisition", "window_s": list(window), "max_gap_s": .0004,
            "uncertainty_abs": 1., "slew_bound_per_s": 23000.,
            "basis": "Synthetic acquisition specification: ±1 V, 2.5 kHz minimum; voltage ramp ≤23 kV/s."}


def example():
    """Two physical capacitor alternatives under the same energy pulse. All origins are declared synthetic."""
    candidates = [{"id": "C500", "specimen_id": "DEMO-WB-C500-A", "configuration": {"capacitance_uF": 500}},
                  {"id": "C1000", "specimen_id": "DEMO-WB-C1000-A", "configuration": {"capacitance_uF": 1000}}]
    tests = []
    for key, role, energy, cost in (("NORMAL", "normal", 0., 2), ("MILD", "challenge", 8., 3),
                                    ("REGEN", "challenge", 40., 4), ("HOLD", "held_out", 35., 4)):
        predictions = []
        for c in candidates:
            value = ov_peak_after_trigger(c["configuration"]["capacitance_uF"] * 1e-6, 600., energy)
            predictions.append({"candidate_id": c["id"], "interval": [value, value],
                                "source_ref": "Python capacitor energy balance · ideal, constant C"})
        tests.append({"id": key, "role": role, "cost_min": cost,
                      "conditions": {"initial_voltage_V": 600., "delivered_energy_J": energy, "pulse_duration_s": .01},
                      "signal": _signal(), "accept": [594., 606.] if role == "normal" else [None, 700.],
                      "basis": "Synthetic declared normal starting range or maximum capacitor terminal voltage.",
                      "procedure": "Apply the stated initial DC voltage. Log capacitor-terminal voltage for the "
                                   "entire synchronized pulse. For the normal control apply zero pulse energy.",
                      "predictions": predictions, "mapping": {"harness_id": "DEMO-ENERGY", "case_key": key,
                      "revision": "MODEL-A", "signal_path": "Demo/TestBus/Cap_V"}})
    return {"schema": SCHEMA, "id": "DC-ENERGY", "revision": "A", "question": "Which capacitor can meet 700 V?",
            "prior_choice": "C500", "origin": "synthetic_replay", "budget_min": 20, "candidates": candidates,
            "tests": tests, "observations": [], "basis": "Synthetic capacitor energy experiment at 600 V."}


def _bound_status(bounds, accept):
    if accept is None:
        return "UNKNOWN"
    lo, hi = bounds
    a, b = accept
    if (a is not None and hi is not None and hi < a) or (b is not None and lo is not None and lo > b):
        return "FAIL"
    if (a is None or lo is not None and lo >= a) and (b is None or hi is not None and hi <= b):
        return "PASS"
    return "UNKNOWN"


def _conditions(v):
    """Compare logged setpoints semantically, preserving Boolean versus numeric quantities."""
    if isinstance(v, dict):
        return {_text(k, "conditions.key"): _conditions(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_conditions(x) for x in v]
    if type(v) is bool or v is None:
        return v
    if isinstance(v, str):
        return _text(v, "conditions")
    return float(_num(v, "conditions"))


def _operating_point(conditions):
    """Acquisition labels and notes cannot make an identical physical stimulus a held-out operating point."""
    def physical(x):
        if isinstance(x, dict):
            return {k: physical(v) for k, v in x.items() if k not in ("point_id", "name", "basis", "procedure", "note")}
        if isinstance(x, list):
            return [physical(v) for v in x]
        return x
    return _canonical(physical(_conditions(conditions)))


def _validate_test(t, ids):
    _obj(t, "id role cost_min conditions signal accept basis procedure predictions mapping control_id", "tests")
    for k in ("id", "basis", "procedure"):
        _text(t.get(k), k)
    _check(t.get("role") in ROLES, "role", "Choose a normal control, challenge, or held-out case.")
    if "control_id" in t:
        _check(t["role"] != "normal", "control_id", "A normal control cannot depend on another control.")
        _text(t["control_id"], "control_id")
    _check("cost_min" in t, "cost_min", "Supply a duration in minutes, or null if still unknown.")
    if t["cost_min"] is not None:
        _num(t["cost_min"], "cost_min", positive=True, integer=True)
    if t.get("accept") is not None:
        _interval(t["accept"], "accept", open_bounds=True)
    conditions = t.get("conditions")
    _check(isinstance(conditions, dict) and len(conditions) > 0, "conditions", "Explicit executed setpoints are required.")
    _conditions(conditions)
    s = _obj(t.get("signal"), "quantity port unit statistic time_origin window_s max_gap_s uncertainty_abs "
             "slew_bound_per_s basis", "signal")
    for k in ("quantity", "port", "unit", "time_origin", "basis"):
        _text(s.get(k), "signal." + k)
    allowed = ("min", "max", "range") if t["role"] == "normal" else ("min", "max")
    _check(s.get("statistic") in allowed, "statistic", "Declare the minimum, maximum or normal full-window range.")
    _interval(s.get("window_s"), "window_s", strict=True)
    if s.get("max_gap_s") is not None:
        _num(s["max_gap_s"], "max_gap_s", positive=True)
    if s.get("uncertainty_abs") is not None:
        _num(s["uncertainty_abs"], "uncertainty_abs", nonnegative=True)
    if s.get("slew_bound_per_s") is not None:
        _num(s["slew_bound_per_s"], "slew_bound_per_s", nonnegative=True)
    mapping = t.get("mapping")
    if mapping is not None:
        _obj(mapping, "harness_id revision case_key signal_path", "mapping")
        for k in ("harness_id", "revision", "case_key", "signal_path"):
            _text(mapping.get(k), "mapping." + k)
    seen = set()
    for p in _rows(t.get("predictions"), "predictions", empty=True):
        _obj(p, "candidate_id interval source_ref", "prediction")
        c = _text(p.get("candidate_id"), "prediction.candidate_id")
        _check(c in ids and c not in seen, c, "Unknown or repeated prediction for this configuration.")
        _interval(p.get("interval"), "prediction.interval", open_bounds=True)
        _text(p.get("source_ref"), "prediction.source_ref")
        seen.add(c)


def _rank(t):
    """Count resolvable candidate pairs, accounting for anticipated instrument resolution at this port."""
    e = t["signal"]["uncertainty_abs"]
    if e is None:
        return 0, 0
    sides, intervals = [], []
    for p in t["predictions"]:
        lo, hi = p["interval"]
        intervals.append((None if lo is None else lo - e, None if hi is None else hi + e))
        sides.append(_bound_status(intervals[-1], t["accept"]))
    split = sum({a, b} == {"PASS", "FAIL"} for a, b in itertools.combinations(sides, 2))
    apart = sum((a[1] is not None and b[0] is not None and a[1] < b[0]) or
                (b[1] is not None and a[0] is not None and b[1] < a[0])
                for a, b in itertools.combinations(intervals, 2))
    return split, apart


def _legacy_schedule(tests, n, budget):
    """Fund a normal-control block, then a decision-changing block and a held-out block if jointly affordable."""
    normal = next(t for t in tests if t["role"] == "normal")
    challenge = [t for t in tests if t["role"] == "challenge"]
    holdout = [t for t in tests if t["role"] == "held_out"]

    def order(t):
        split, apart = _rank(t)
        return (-split / t["cost_min"], -apart / t["cost_min"], t["cost_min"], t["id"])

    if n * normal["cost_min"] > budget:
        return []
    selected = [normal]
    remaining = budget - n * normal["cost_min"]
    challenges = sorted(challenge, key=order)
    holders = sorted(holdout, key=order)
    pair = next(((c, h) for c in challenges for h in holders if n * (c["cost_min"] + h["cost_min"]) <= remaining), None)
    if pair:
        c, h = pair
        selected.extend((c, h))
        remaining -= n * (c["cost_min"] + h["cost_min"])
    for t in challenges + holders:
        cost = n * t["cost_min"]
        if t not in selected and cost <= remaining:
            selected.append(t)
            remaining -= cost
    return selected


def _placeholder(specimen_id, configuration):
    if configuration.get("source_kind") in ("system", "bus_energy"):
        return specimen_id == "model-" + _sha(_canonical(configuration))[:24]
    return specimen_id in {"DEMO-WB-C500-A", "DEMO-WB-C1000-A", "SYN-Axle-A", "SYN-Axle-B"}


def seal(body, project=None):
    """Seal stimulus, signal, acceptance, prior choice, predictions and schedule before adding observations."""
    _obj(body, "schema id revision question origin basis candidates tests budget_min budget_basis prior_choice observations "
         "plan_sha256 source", "campaign")
    _check(body.get("schema") == SCHEMA, "schema", f"Expected {SCHEMA}.")
    if "source" in body:
        src = body["source"]
        _check(isinstance(src, dict) and isinstance(src.get("projection_sha256"), str) and
               src["projection_sha256"] == _sha(_canonical(_projection(body, src))), "source",
               "Source-linked predictions or their operating point changed. Re-import the computed source run.")
    for key in ("id", "revision", "question", "basis"):
        _text(body.get(key), key)
    _check(body.get("origin") in ORIGINS, "origin", "Choose bench, detailed_model or synthetic_replay.")
    candidates = _rows(body.get("candidates"), "candidates")
    _check(len(candidates) >= 2, "candidates", "At least two explicitly identified hardware/configuration alternatives.")
    ids, specimens = [], set()
    for candidate in candidates:
        _obj(candidate, "id specimen_id configuration", "candidate")
        ident = _text(candidate.get("id"), "candidate.id")
        specimen = _text(candidate.get("specimen_id"), "candidate.specimen_id")
        _check(ident not in ids and specimen not in specimens, "candidates", "Use distinct candidates and specimens.")
        _check(isinstance(candidate.get("configuration"), dict) and bool(candidate["configuration"]), ident,
               "Identify the actual configuration under test.")
        ids.append(ident)
        specimens.add(specimen)
    _check(body.get("prior_choice") in ids, "prior_choice", "Declare the initial preferred candidate.")
    _check("budget_min" in body, "budget_min", "Declare the actual time budget or null.")
    budget = body["budget_min"]
    if budget is not None:
        _num(budget, "budget_min", nonnegative=True, integer=True)
    if "budget_basis" in body:
        _check(isinstance(body["budget_basis"], str), "budget_basis", "Identify the actual duration and budget basis.")
    tests = _rows(body.get("tests"), "tests")
    for t in tests:
        _validate_test(t, ids)
    _check(len({t["id"] for t in tests}) == len(tests), "tests", "Test IDs must be unique.")
    _check(any(t["role"] == "normal" for t in tests) and any(t["role"] == "challenge" for t in tests),
           "tests", "Declare a normal control for each measured path and a comparative challenge.")
    for held in (t for t in tests if t["role"] == "held_out"):
        _check(all(_operating_point(held["conditions"]) != _operating_point(t["conditions"])
                   for t in tests if t["id"] != held["id"] and
                   (t["role"] != "held_out" or controls.objective(t) == controls.objective(held))),
               "held_out", "A held-out operating condition must be distinct from the other planned cases.")
    gaps = []
    if budget is None:
        gaps.append("사용할 수 있는 실제 시험 예산(분)을 입력하세요.")
    for t in tests:
        if t["cost_min"] is None:
            gaps.append(f'{t["id"]}에서 시험품 하나를 준비·계측하는 데 필요한 실제 시간(분)을 입력하세요.')
    if body["origin"] != "synthetic_replay":
        if not body.get("budget_basis", "").strip():
            gaps.append("예산과 시험별 소요시간의 근거를 budget_basis에 입력하세요.")
        for t in tests:
            if t["accept"] is None or t["signal"]["uncertainty_abs"] is None:
                gaps.append(f'{t["id"]}의 허용 범위와 계측기 불확실도 근거를 입력하세요.')
    control, control_gaps = controls.bindings(tests, _operating_point)
    ready = [t for t in tests if t["cost_min"] is not None and (body["origin"] == "synthetic_replay" or
             (t["accept"] is not None and t["signal"]["uncertainty_abs"] is not None))]
    ready_ids = {t["id"] for t in ready}
    usable = {t: n for t, n in control.items() if t in ready_ids and n in ready_ids}
    funded = budget is not None and (body["origin"] == "synthetic_replay" or bool(body.get("budget_basis", "").strip()))
    hardware_gap = body["origin"] == "bench" and any(_placeholder(c["specimen_id"], c["configuration"]) for c in candidates)
    if hardware_gap:
        control_gaps.append("실물 시험품의 일련번호를 현재 계산 모델의 임시 specimen_id 대신 등록하세요.")
    selected = controls.schedule(ready, len(candidates), budget, usable, _rank) if funded and not hardware_gap else []

    def manifest_for(selected, notes):
        cards = []
        for t in selected:
            for c in candidates:
                card = {k: t[k] for k in ("role", "cost_min", "conditions", "signal", "accept", "basis", "procedure")}
                card.update(id="card-" + _sha(_canonical([t["id"], c["id"]]))[:16], test_id=t["id"],
                            candidate_id=c["id"], specimen_id=c["specimen_id"], configuration=c["configuration"],
                            mapping=t.get("mapping"))
                if "control_id" in t:
                    card["control_id"] = t["control_id"]
                cards.append(card)
        manifest = {k: v for k, v in body.items() if k not in ("observations", "plan_sha256")}
        manifest.update(cards=cards, scheduled_tests=[t["id"] for t in selected])
        if notes:
            manifest["planning_gaps"] = notes
        return _canonical(manifest)

    payload = manifest_for(selected, gaps + control_gaps)
    digest = _sha(payload)
    if "plan_sha256" in body and body["plan_sha256"] != digest:
        # Previously committed cards and observations keep the original budget and SHA.
        # Their decisions still pass through today's path-specific control checks.
        _check(sum(t["role"] == "normal" for t in tests) == 1 and all("control_id" not in t for t in tests),
               "plan_sha256", "The sealed plan changed. Start a new campaign revision.")
        original = [] if gaps else _legacy_schedule(tests, len(candidates), budget)
        payload = manifest_for(original, gaps)
        digest = _sha(payload)
        _check(body["plan_sha256"] == digest, "plan_sha256", "The sealed plan changed. Start a new campaign revision.")
    return {"schema": PLAN, "plan_sha256": digest, "manifest_json": payload}


def _fault_window(o, card):
    signal = card["signal"]
    c = card["conditions"]
    failures = c.get("faults", [])
    sustained = c.get("battery_isolated") is True or isinstance(failures, list) and any(
        isinstance(e, dict) and e.get("kind") == "battery_disconnect" for e in failures)
    if signal["time_origin"] != "observed_contactor_opening":
        if sustained:
            return o, {}, ["The registered battery disconnection needs a window aligned to the witnessed opening."], None
        return o, {}, [], None
    event = o.get("reference_event")
    if event is None:
        return o, {}, ["Observe the physical contactor on the same time base."], None
    _obj(event, "quantity unit signal_path time_s active basis complete_transitions", "reference_event")
    _check(event.get("quantity") == "main_contactor_open" and event.get("unit") == "1", "reference_event",
           "Identify the actual contactor position signal.")
    _text(event.get("basis"), "reference_event.basis")
    _check(_text(event.get("signal_path"), "reference_event.signal_path") != o["signal_path"], "reference_event",
           "The response and contactor position need separate physical channels.")
    if "complete_transitions" in event:
        _check(type(event["complete_transitions"]) is bool, "complete_transitions", "Identify the transition logger.")
    ts = _rows(event.get("time_s"), "reference_event.time_s")
    state = _rows(event.get("active"), "reference_event.active")
    _check(len(ts) == len(state) and all(x in (0, 1) and type(x) in (int, bool) for x in state),
           "reference_event", "Expected one Boolean position per timestamp.")
    for x in ts:
        _num(x, "reference_event.time_s")
    _check(all(a < b for a, b in zip(ts, ts[1:])), "reference_event", "Expected an increasing clock.")
    clock = _num(o.get("time_error_s", 0), "time_error_s", nonnegative=True)
    opening = next((i for i in range(1, len(ts)) if not state[i-1] and state[i]), None)
    if opening is None or state[0]:
        return o, {}, ["One observed closed-to-open contactor transition is required."], None
    edge = [ts[opening-1], ts[opening]]
    details = {"reference_event_bracket_s": edge}
    if not edge[0] <= 0 <= edge[1] or max(map(abs, edge)) > clock:
        return o, details, ["The physical transition does not locate zero within the stated clock uncertainty."], None
    if not sustained:
        return o, details, [], None
    if event.get("complete_transitions") is not True:
        return o, details, ["A registered disconnect needs a position log covering all transitions through the test."], None
    end = ts[-1] - clock
    close = next((i for i in range(opening+1, len(ts)) if not state[i]), None)
    if close is not None:
        end = min(end, math.nextafter(ts[close] - clock, -math.inf))
    details["verified_open_until_s"] = end
    if end >= signal["window_s"][1]:
        return o, details, [], None
    message = "Position evidence ends or the contactor recloses before the registered fault window is complete."
    if "trace" not in o:
        return o, details, [message], None  # a held peak has no timestamp locating it inside the valid prefix
    trace = o["trace"]
    _obj(trace, "time_s values", "trace")
    time = _rows(trace.get("time_s"), "trace.time_s", empty=True)
    values = _rows(trace.get("values"), "trace.values", empty=True)
    _check(len(time) == len(values), "trace", "Timestamps and recorded values must have equal length.")
    # Validate the source in full before restricting use to the witnessed physical state.
    for t, v in zip(time, values):
        _num(t, "trace.time_s")
        _num(v, "trace.values")
    _check(all(a < b for a, b in zip(time, time[1:])), "trace.time_s", "A strictly increasing clock is required.")
    n = sum(t + clock <= end for t in time)
    return {**o, "trace": {"time_s": time[:n], "values": values[:n]}}, details, [], message


def _check_observation(o, card, plan_hash, origin, prediction_refs):
    _obj(o, "schema plan_sha256 card_id candidate_id specimen_id test_id run_id origin source_ref source_revision acquisition_ref "
         "signal_path conditions quantity port unit time_unit time_origin used_to_fit uncertainty_abs basis "
         "time_error_s clock_error_model reference_event conditions_basis trace measurement", "observation")
    _check(o.get("schema") == OBSERVATION and o.get("plan_sha256") == plan_hash, "observation", "Wrong plan or schema.")
    for k, val in (("card_id", card["id"]), ("candidate_id", card["candidate_id"]), ("test_id", card["test_id"]),
                   ("specimen_id", card["specimen_id"]), ("origin", origin), ("time_unit", "s")):
        _check(o.get(k) == val, k, "Recorded run does not match the sealed test or specimen.")
    s = card["signal"]
    for k in ("quantity", "port", "unit", "time_origin"):
        _check(o.get(k) == s[k], k, "Recorded channel, units or clock differ from the plan.")
    recorded = o.get("conditions")
    _check(isinstance(recorded, dict) and _canonical(_conditions(recorded)) == _canonical(_conditions(card["conditions"])),
           "conditions", "Executed setpoints differ from the planned operating point.")
    for k in ("run_id", "source_ref", "source_revision", "signal_path", "basis"):
        _text(o.get(k), k)
    if "acquisition_ref" in o:
        _text(o["acquisition_ref"], "acquisition_ref")
    if card["mapping"] and origin != "bench":
        m = card["mapping"]
        _check(o["source_revision"] == m["revision"] and o["signal_path"] == m["signal_path"], "mapping",
               "Recorded model revision or signal path differs from the declared harness mapping.")
    _check(type(o.get("used_to_fit")) is bool, "used_to_fit", "Declare whether this acquisition fitted a prediction.")
    err = _num(o.get("uncertainty_abs"), "uncertainty_abs", nonnegative=True)
    _check(("trace" in o) != ("measurement" in o), "observation", "Supply one raw trace or a bounded measurement.")
    usable, event_details, event_issues, incomplete = _fault_window(o, card)
    bounds, details, issues = _observed_interval(usable, s, err)
    details.update(event_details)
    issues.extend(event_issues)
    if incomplete:
        details.setdefault("coverage_issues", []).append(incomplete)
    for value in bounds:
        if value is not None:
            _num(value, "derived observation interval")
    if origin != "synthetic_replay" and not (isinstance(o.get("conditions_basis"), str) and o["conditions_basis"].strip()):
        issues.append("Identify the log or build record confirming actual hardware, setup and operating conditions.")
    if card["mapping"] and origin == "bench":
        m = card["mapping"]
        if o["signal_path"] != m["signal_path"] or o["source_revision"] != m["revision"]:
            issues.append("The acquired channel or instrument revision differs from the preregistered bench mapping.")
    if origin == "bench" and _placeholder(card["specimen_id"], card["configuration"]):
        issues.append("A model placeholder cannot identify the physical test article. Record the actual specimen.")
    if card["accept"] is None:
        issues.append("Define a normal-control acceptance interval from an independent material specification.")
    if o["used_to_fit"] or o["source_ref"] in prediction_refs:
        issues.append("Independent acquisition is required; this record was fitted or shares its prediction source.")
    if s.get("uncertainty_abs") is None:
        issues.append("Declare a sourced instrument uncertainty allowance before sealing the plan.")
    elif err > s["uncertainty_abs"]:
        issues.append("Observed uncertainty exceeds the instrument allowance fixed before testing.")
    status = _bound_status(bounds, card["accept"])
    if s["statistic"] == "range" and card["accept"] is not None:
        a, b = card["accept"]
        low, high = details["minimum_interval"], details["maximum_interval"]
        if (a is not None and low[1] is not None and low[1] < a or
                b is not None and high[0] is not None and high[0] > b):
            status = "FAIL"
    if status != "FAIL" and details.get("coverage_issues"):
        issues.extend(details["coverage_issues"])
    if issues:
        status = "UNKNOWN"
    return {"card_id": card["id"], "test_id": card["test_id"], "candidate_id": card["candidate_id"],
            "specimen_id": card["specimen_id"], "role": card["role"], "origin": origin, "unit": s["unit"],
            "run_id": o["run_id"], "status": status, "observed_interval": bounds, "issues": issues,
            "source_ref": o["source_ref"], "source_revision": o["source_revision"], "signal_path": o["signal_path"],
            "acquisition_ref": o.get("acquisition_ref"),
            "quantity": s["quantity"], "port": s["port"], "observation_sha256": _sha(_canonical(o)), **details}


def _observed_interval(o, s, err):
    a, b = s["window_s"]
    issues = []
    if s["statistic"] == "range":
        if "measurement" in o:
            m = _obj(o["measurement"], "minimum maximum method window_s statistic", "measurement")
            _check(m.get("method") == "bounded_range" and m.get("statistic") == "range" and
                   _interval(m.get("window_s"), "measurement.window_s", strict=True) == s["window_s"],
                   "measurement", "The normal band needs both instrument-bounded extrema over the registered window.")
            lo, hi = _interval([m.get("minimum"), m.get("maximum")], "measurement.range")
            minimum, maximum = [lo-err, lo+err], [hi-err, hi+err]
            details = {"method": "bounded_range", "coverage_complete": True}
        else:
            minimum, lower, lower_issues = _observed_interval(o, {**s, "statistic": "min"}, err)
            maximum, upper, upper_issues = _observed_interval(o, {**s, "statistic": "max"}, err)
            issues = list(dict.fromkeys(lower_issues + upper_issues))
            details = {"method": "trace", "samples": upper["samples"], "coverage_complete": upper["coverage_complete"],
                       "coverage_issues": upper.get("coverage_issues", []),
                       "minimum_time_s": lower.get("extremum_time_s"), "maximum_time_s": upper.get("extremum_time_s")}
        details.update(minimum_interval=minimum, maximum_interval=maximum)
        return [minimum[0], maximum[1]], details, issues
    if "measurement" in o:
        m = _obj(o["measurement"], "value method window_s statistic", "measurement")
        v = _num(m.get("value"), "measurement.value")
        _check(m.get("method") == "bounded_extremum" and m.get("statistic") == s["statistic"], "measurement",
               "Provide an instrument-bounded extremum over the full agreed window, with its uncertainty basis.")
        _check(_interval(m.get("window_s"), "measurement.window_s", strict=True) == s["window_s"], "measurement",
               "The instrument measurement used a different observation window.")
        return [v - err, v + err], {"value": v, "method": "bounded_extremum"}, issues
    trace = _obj(o["trace"], "time_s values", "trace")
    sync = o.get("time_error_s")
    if sync is None:
        if o["origin"] != "synthetic_replay":
            issues.append("Declare the time uncertainty relative to the planned reference clock.")
        sync = 0.
    _num(sync, "time_error_s", nonnegative=True)
    model = o.get("clock_error_model")
    _check(model in ("common_offset", "per_sample") or sync == 0 and model is None, "clock_error_model",
           "Declare a common time offset or independently bounded per-sample timestamp error.")
    t = _rows(trace.get("time_s"), "trace.time_s", empty=True)
    v = _rows(trace.get("values"), "trace.values", empty=True)
    _check(len(t) == len(v), "trace", "Timestamps and recorded values must have equal length.")
    for seq, field in ((t, "time_s"), (v, "values")):
        for x in seq:
            _num(x, field)
    _check(all(t0 < t1 for t0, t1 in zip(t, t[1:])), "trace.time_s", "A strictly increasing clock is required.")
    inside = [(x, y) for x, y in zip(t, v) if a <= x - sync and x + sync <= b]
    if not inside:
        return [None, None], {"samples": 0, "coverage_complete": False}, ["No certain sample in the declared window."]
    coverage = []
    if len(inside) < 2 or t[0] + sync > a or t[-1] - sync < b:
        coverage.append("Insufficient sampled coverage of the entire declared window.")
    ti = [x for x, _ in inside]
    gaps = [right - left for left, right in zip(ti, ti[1:])]
    interior_gap = max(gaps, default=0.) + (2 * sync if model == "per_sample" else 0.)
    largest = max(ti[0] - a + sync, b - ti[-1] + sync, interior_gap)
    eps = 8 * max(math.ulp(abs(a)), math.ulp(abs(b)))
    if s.get("max_gap_s") is None:
        coverage.append("Declare a maximum acquisition gap for this trace before sealing.")
    elif largest > s["max_gap_s"] + eps:
        coverage.append("A sampling gap exceeds the declared acquisition spacing.")
    radius = max(ti[0] - a + sync, b - ti[-1] + sync, interior_gap / 2)
    i, peak = (max if s["statistic"] == "max" else min)(inside, key=lambda p: p[1])
    slew = s.get("slew_bound_per_s")
    if slew is not None:
        # A bounded true signal must intersect every sample's uncertainty interval under the same Lipschitz
        # constant. Propagating both envelope bounds also catches contradictions spanning several samples.
        # Independent timestamp errors can move a sample off its nominal time by at most S*sync.
        # A common clock shift preserves all elapsed times and cannot absorb a measured jump.
        envelope = err + (slew * sync if model == "per_sample" else 0.)
        lo, hi = inside[0][1] - envelope, inside[0][1] + envelope
        for (t0, _), (t1, val) in zip(inside, inside[1:]):
            span = slew * (t1 - t0)
            lo, hi = max(lo - span, val - envelope), min(hi + span, val + envelope)
            tol = 8 * max(math.ulp(abs(lo)), math.ulp(abs(hi)), math.ulp(abs(val)), math.ulp(span))
            if lo > hi + tol:
                issues.append("Recorded changes contradict the declared slew bound and sensor uncertainty.")
                break
    if s["statistic"] == "max":
        bounds = [peak - err, None if slew is None or coverage else peak + err + slew * radius]
    else:
        bounds = [None if slew is None or coverage else peak - err - slew * radius, peak + err]
    return bounds, {"samples": len(ti), "value": peak, "extremum_time_s": i, "max_gap_s": largest,
                    "cover_radius_s": radius, "time_error_s": sync, "clock_error_model": model, "method": "trace",
                    "coverage_complete": not coverage, "coverage_issues": coverage}, issues


def _read_evidence(body, manifest, digest):
    lookup = {card["id"]: card for card in manifest["cards"]}
    predictions = {p["source_ref"] for t in manifest["tests"] for p in t["predictions"]}
    by_candidate = {(t["id"], p["candidate_id"]): p for t in manifest["tests"] for p in t["predictions"]}
    evidence, runs, card_ids = [], set(), set()
    acquisitions = {}
    for o in _rows(body.get("observations", []), "observations", empty=True):
        _check(isinstance(o, dict) and isinstance(o.get("card_id"), str) and o["card_id"] in lookup,
               "observation.card_id", "This card is outside the sealed, budgeted schedule.")
        card = lookup[o["card_id"]]
        row = _check_observation(o, card, digest, manifest["origin"], predictions)
        prediction = by_candidate.get((card["test_id"], card["candidate_id"]))
        row["prediction_check"] = "NO_COMPARABLE_EVIDENCE"
        if prediction and not row["issues"] and row["observed_interval"] != [None, None]:
            a, b = row["observed_interval"]
            lo, hi = prediction["interval"]
            disjoint = a is not None and hi is not None and a > hi or b is not None and lo is not None and b < lo
            row["prediction_check"] = "OUTSIDE_PREDICTED_INTERVAL" if disjoint else "INTERVALS_OVERLAP"
            row["prediction_source"] = prediction["source_ref"]
            row["predicted_interval"] = prediction["interval"]
        _check(row["run_id"] not in runs and row["card_id"] not in card_ids, "observations",
               "Each committed card and independent acquisition must have a unique record.")
        runs.add(row["run_id"])
        card_ids.add(row["card_id"])
        evidence.append(row)
        locator = None
        if o.get("acquisition_ref"):
            # An immutable file + record/trigger locator can identify a channel independently of card labels.
            locator = ("record", o["acquisition_ref"], o["signal_path"])
        elif o["origin"] != "synthetic_replay" and "trace" in o:
            # A generic source label and identical raw samples do not establish two independent acquisitions.
            numeric_trace = {k: [float(x) for x in v] for k,v in o["trace"].items()}
            locator = ("trace", o["source_ref"], o["signal_path"], _sha(_canonical(numeric_trace)))
        if locator is not None:
            acquisitions.setdefault(locator, []).append(row)
    for rows in acquisitions.values():
        if len(rows) > 1:
            for row in rows:
                row["status"] = "UNKNOWN"
                row["prediction_check"] = "NO_COMPARABLE_EVIDENCE"
                row["issues"].append("Cards share the same recorded channel. Supply separate acquisition references "
                                     "(raw file and trigger/record index) for independently repeated trials.")
    return evidence


def attach(body, observation_or_batch, project=None):
    """Validate and append external runs atomically. Re-importing identical records is idempotent."""
    request = copy.deepcopy(body)
    plan = seal(request, project)
    records = observation_or_batch
    if isinstance(records, dict) and records.get("schema") == BATCH:
        _check(records.get("plan_sha256") == plan["plan_sha256"], "batch", "The batch belongs to another plan.")
        records = _rows(records.get("observations"), "observations", empty=True)
    elif isinstance(records, dict):
        records = [records]
    records = _rows(records, "observations", empty=True)
    request["plan_sha256"] = plan["plan_sha256"]
    items = request.setdefault("observations", [])
    _rows(items, "observations", empty=True)
    seen = {_sha(_canonical(item)) for item in items}
    for o in records:
        signature = _sha(_canonical(o))
        if signature not in seen:
            items.append(copy.deepcopy(o))
            seen.add(signature)
    _read_evidence(request, json.loads(plan["manifest_json"]), plan["plan_sha256"])
    return request


def evaluate(body, project=None):
    if isinstance(body, dict) and body.get("observations"):
        _check("plan_sha256" in body, "plan_sha256", "Attach observations to their previously registered plan.")
    plan = seal(body, project)
    m = json.loads(plan["manifest_json"])
    evidence = _read_evidence(body, m, plan["plan_sha256"])
    scheduled = set(m["scheduled_tests"])
    evidence_by_card = {e["card_id"]: e for e in evidence}
    control, control_gaps = controls.bindings(m["tests"], _operating_point)
    rows = controls.assess(m["candidates"], m["tests"], m["cards"], evidence, control)
    supported = [r["id"] for r in rows if r["status"] == "SUPPORTED_AT_TESTED_POINTS"]
    excluded = [r["id"] for r in rows if r["status"] == "EXCLUDED_AT_TESTED_POINT"]
    survivors = [r["id"] for r in rows if r["id"] not in excluded]
    chosen = (m["prior_choice"] if m["prior_choice"] in supported else
              survivors[0] if len(survivors) == 1 and survivors[0] in supported else None)
    status = ("REVERSAL" if chosen and m["prior_choice"] in excluded else "SUPPORTED" if chosen or (survivors and set(survivors) == set(supported)) else
              "ALL_EXCLUDED" if not survivors else "EVIDENCE_REQUIRED")
    tests = []
    for t in m["tests"]:
        split, apart = _rank(t)
        tests.append({"id": t["id"], "role": t["role"], "scheduled": t["id"] in scheduled,
                      "cost_min": None if t["cost_min"] is None else t["cost_min"] * len(rows), "opposite_limit_pairs": split,
                      "resolved_response_pairs": apart, "predictions": t["predictions"], "accept": t["accept"],
                      "unit": t["signal"]["unit"], "port": t["signal"]["port"], "quantity": t["signal"]["quantity"],
                      "statistic": t["signal"]["statistic"], "control_test_id": control.get(t["id"])})
    used = sum(c["cost_min"] for c in m["cards"])
    gaps = list(dict.fromkeys([*m.get("planning_gaps", []), *control_gaps]))
    if not gaps and not m["cards"]:
        gaps.append("모든 후보의 정상 대조군을 수행할 예산부터 확보하세요.")
    if not any(t["role"] == "held_out" for t in m["tests"]):
        gaps.append("모델 보정에 쓰지 않을 별도 검증 운전점을 등록하세요.")
    for t in m["tests"]:
        if t["id"] in scheduled and (t["accept"] is None or t["signal"]["uncertainty_abs"] is None):
            gaps.append(f'{t["id"]} 시험의 허용 범위와 계측 불확실도 근거를 입력하세요.')
    for t in m["tests"]:
        if t["role"] == "challenge" and not any(h["role"] == "held_out" and controls.objective(h) == controls.objective(t)
                                                for h in m["tests"]):
            gaps.append(f'{t["id"]} · {controls.describe(t)}의 같은 극값을 독립적으로 확인할 별도 운전점을 등록하세요.')
    unverified = next(((r, p) for r in rows if r["id"] in survivors for p in r["unverified_controls"]
                       if p["reason"] != "CONTROL_NOT_RUN"), None)
    unresolved = next((e for e in evidence if e["candidate_id"] in survivors and
                       (e["issues"] or e["role"] == "normal" and e["status"] != "PASS")), None)
    outstanding = next((c for c in m["cards"] if c["candidate_id"] in survivors and c["id"] not in evidence_by_card), None)
    unfunded = next((t for t in m["tests"] if t["role"] == "challenge" and t["id"] not in scheduled and
                     any(t["id"] in r["pending_validation_for"] for r in rows if r["id"] in survivors)), None)
    if chosen:
        action = f'{chosen} 후보의 채택 근거와 적용한 시험 포트·운전 범위를 결정 문서에 남기세요.'
    elif status == "SUPPORTED":
        action = " · ".join(supported) + " 후보가 등록한 관측 기준을 충족합니다. 차이를 결정할 추가 기준이나 선택 이유를 기록하세요."
    elif status == "ALL_EXCLUDED":
        action = "제거된 후보별 관측 한계 위반을 열고 설계 변경 후 새 시험 개정을 등록하세요."
    elif unverified:
        r, v = unverified
        action = (f'{r["id"]} · {v["test_id"]}의 {v["quantity"]} / {v["port"]} [{v["unit"]}] 측정 경로를 확인하세요. '
                  "같은 시험품·신호 경로·계측 개정의 정상 대조를 검토하고 필요한 카드를 새 개정에 등록하세요.")
    elif unresolved:
        action = f'{unresolved["candidate_id"]} · {unresolved["test_id"]}의 계측 또는 정상 대조 조건을 재검토하세요.'
    elif outstanding:
        action = f'{outstanding["candidate_id"]} · {outstanding["test_id"]} 카드의 독립 관측을 수집하세요.'
    elif gaps:
        action = gaps[0]
    elif unfunded:
        action = (f'{unfunded["id"]} · {controls.describe(unfunded)}의 정상 대조·외란·독립 검증점을 '
                  "다음 시험 예산에 편성하세요.")
    else:
        action = "미사용 검증점과 후보별 정상 대조군을 모두 수행할 예산을 확보해 새 개정을 등록하세요."
    return {"status": status, "summary": f'{m["origin"]} · {len(evidence)}/{len(m["cards"])} 시험 기록 · '
                                        f'{used}/{m["budget_min"] if m["budget_min"] is not None else "미입력"} min',
            "next_action": action, "gaps": gaps,
            "plan": plan, "cards": m["cards"], "tests": tests, "candidates": rows, "evidence": evidence,
            "plan_sha256": plan["plan_sha256"], "prior_choice": m["prior_choice"], "selected": chosen,
            "excluded": excluded, "supported": supported, "origin": m["origin"], "budget_min": m["budget_min"], "scheduled_min": used,
            "scope": "Independent observations of each named specimen at the scheduled ports and conditions. "
                     "Synthetic replay and detailed-model records retain their own evidence class."}


def _selection(run, kind, candidate_ids):
    from .workbook import fingerprint
    _check(isinstance(run, dict) and run.get("kind") == kind and run.get("id") ==
           fingerprint({k: v for k, v in run.items() if k != "id"}), "run", "Select an intact computed study run.")
    _check(isinstance(candidate_ids, (list, tuple)) and len(candidate_ids) >= 2 and
           all(isinstance(k, str) for k in candidate_ids) and len(set(candidate_ids)) == len(candidate_ids),
           "candidates", "Select at least two distinct candidates.")
    body = run["task"]["input"]
    specs = {v["name"]: v for v in body["candidates"]}
    rows = {v["name"]: v for v in run["result"]["candidates"]}
    _check(all(i in specs and i in rows for i in candidate_ids), "candidates", "The saved run lacks this candidate.")
    candidates = []
    for ident in candidate_ids:
        configuration = {"source_kind": kind, "project_ref": run["project_ref"], "candidate": specs[ident]}
        if kind == "bus_energy":
            configuration["nominal_capacitance_uF"] = body.get("capacitance_uF")
        candidates.append({"id": ident, "specimen_id": "model-" + _sha(_canonical(configuration))[:24],
                           "configuration": copy.deepcopy(configuration)})
    return body, [rows[i] for i in candidate_ids], candidates


def _linked_test(ident, role, conditions, accept, duration_s, clock, predictions, basis):
    return {"id": ident, "role": role, "conditions": conditions, "cost_min": None, "accept": accept,
            "basis": basis, "predictions": predictions, "mapping": None,
            "procedure": ("Record an independent run at the same capacitor terminals, clock and operating point. "
                          "Keep the identified hardware configuration and raw channel provenance."),
            "signal": {"quantity": "dc_link_voltage", "port": "capacitor_dc_terminal", "unit": "V",
                       "statistic": "range" if role == "normal" else "max", "time_origin": clock, "window_s": [0., duration_s], "max_gap_s": None,
                       "uncertainty_abs": None, "slew_bound_per_s": None,
                       "basis": "Supply instrument accuracy, time resolution and any physically justified slew bound."}}


def _linked_body(run, candidates, tests, normal, gaps):
    source = {"kind": run["kind"], "run_id": run["id"], "project_ref": run["project_ref"],
              "candidate_ids": [c["id"] for c in candidates], "test_ids": [t["id"] for t in tests],
              "gaps": gaps + ["Identify the corresponding actual specimen, instrument and harness revision.",
                              "Provide acquisition uncertainty, timing and actual setup costs before sealing."]}
    tests = [normal, *tests]
    result = {"schema": SCHEMA, "id": run["kind"] + "-" + run["id"][:12], "revision": "1",
            "question": "Which selected design meets the registered capacitor terminal peak criterion?",
            "prior_choice": candidates[0]["id"], "origin": "detailed_model", "candidates": candidates,
            "budget_min": None, "budget_basis": "", "tests": tests, "observations": [],
            "basis": "Derived from a saved model result. Enter actual available minutes, preparation and "
                     "acquisition durations, their source, and measurement bounds before scheduling.",
            "source": source}
    source["projection_sha256"] = _sha(_canonical(_projection(result, source)))
    return result


def _projection(body, src):
    """Inputs tied to the computed source; instrument, budget, specimen serials and new independent cases are editable."""
    ids, points = src.get("candidate_ids"), src.get("test_ids")
    _check(isinstance(ids, list) and isinstance(points, list) and points, "source", "Missing linked source identifiers.")
    rows = [t for t in body.get("tests", []) if isinstance(t, dict) and t.get("id") in points]
    candidates = [r for r in body.get("candidates", []) if isinstance(r, dict) and r.get("id") in ids]
    return {"kind": src.get("kind"), "run_id": src.get("run_id"), "project_ref": src.get("project_ref"),
            "ids": ids, "points": points, "configurations": [{k: c.get(k) for k in ("id", "configuration")} for c in candidates],
            "tests": [{**{k: t.get(k) for k in ("id", "conditions", "accept", "predictions", "role")},
                       "signal": {k: (t.get("signal") or {}).get(k) for k in
                                  ("quantity", "port", "unit", "statistic", "window_s", "time_origin")}} for t in rows]}


def source_changes(body, source_run):
    """Re-derive source-bound quantities even when an edited file substitutes its own projection hash."""
    src = body.get("source") or {}
    try:
        if source_run["kind"] == "system":
            original = from_system(source_run, src.get("candidate_ids"))
        else:
            original = from_bus_run(source_run, src.get("candidate_ids"), (src.get("test_ids") or [None])[0])
        if _projection(body, src) == _projection(original, original["source"]):
            return []
    except (KeyError, TypeError, ValueError):
        pass
    return ["source operating point, candidate configuration or voltage prediction"]


def from_system(run, candidate_ids):
    """Bind actual comparable refined capacitor peak predictions from a saved traction system study."""
    from .system_design import fault_cases, fault_line_ids
    raw, rows, candidates = _selection(run, "system", candidate_ids)
    f = raw.get("fault")
    _check(isinstance(f, dict), "system.fault", "The source study has no dynamic capacitor-voltage cases.")
    projected = [fault_cases(row, f) for row in rows]
    tests, gaps = [], []
    for point in fault_line_ids(f):
        cases = [r.get(point) or {} for r in projected]
        if not all(case.get("voltage_status") in ("PASS", "FAIL") and case.get("scenario") and
                   all(case.get(res, {}).get("status") in ("PASS", "FAIL") and
                       case[res].get("window_complete", case[res]["status"] == "PASS") is True and
                       type(case[res].get("peak_V")) in (float, int) for res in ("fine", "coarse"))
                   for case in cases):
            gaps.append(f"{point}: one or more selected configurations lack a resolved physical peak.")
            continue
        conditions, predictions, windows = [], [], []
        for c, case in zip(candidates, cases):
            sc = case["scenario"]
            openings = [e for e in sc["faults"] if e["kind"] == "battery_disconnect"]
            if len(openings) != 1:
                break
            opening_ms = openings[0]["t_ms"]
            windows.append((sc["horizon_ms"] - opening_ms) / 1000)
            cond = {"point_id": point, "initial_dc_V": case["requested_dc_V"], "shaft_speed_rpm": sc["speed_rpm"],
                    "shaft_torque_Nm": case["tested_shaft_target_Nm"], "injection_ms": opening_ms,
                    "faults": copy.deepcopy(sc["faults"]), "pwm_model": sc.get("pwm_model", "averaged")}
            for key in ("winding_temp_C", "magnet_temp_C", "theta0_deg"):
                if key in sc:
                    cond[key] = sc[key]
            conditions.append(cond)
            peaks = [case["fine"]["peak_V"], case["coarse"]["peak_V"]]
            # Legacy fault records certify an observed exceedance even if a solve terminated early.
            # The observed high value cannot supply an upper bound for the rest of that horizon.
            upper = max(peaks) if all(case[r]["status"] == "PASS" for r in ("coarse", "fine")) else None
            predictions.append({"candidate_id": c["id"], "interval": [min(peaks), upper], "source_ref": run["id"]})
        if len(conditions) != len(cases) or any(x != conditions[0] for x in conditions) or len(set(windows)) != 1:
            gaps.append(f"{point}: commanded operating points, physical opening, or observation windows differ.")
            continue
        if any(_operating_point(t["conditions"]) == _operating_point(conditions[0]) for t in tests):
            gaps.append(f"{point}: this physical stimulus repeats an existing point.")
            continue
        tests.append(_linked_test(point, "challenge" if not tests else "held_out", conditions[0], [None, f["limit_V"]],
                                  windows[0], "observed_contactor_opening", predictions, f["basis"]))
    _check(tests, "system.fault", "No selected common operating point has comparable, completed voltage evidence.")
    ctl = copy.deepcopy(tests[0]["conditions"])
    ctl.update(faults=[], injection_ms=None)
    ctl["point_id"] = "normal"
    normal = _linked_test("normal-control", "normal", ctl, None, tests[0]["signal"]["window_s"][1],
                          "start_of_normal_hold", [], "Enter the healthy terminal-voltage band from the product or "
                          "bench procedure. Record its minimum and maximum throughout the independent no-fault hold.")
    gaps.append("Supply the sourced healthy voltage band for the entire normal hold.")
    if len(tests) < 2:
        gaps.append("Specify a separate held-out operating condition before supporting a candidate.")
    return _linked_body(run, candidates, tests, normal, gaps)


def from_bus_run(run, candidate_ids, corner=None):
    """Bind each candidate's observed, complete external-bus voltage peak at the very same named corners."""
    raw, rows, candidates = _selection(run, "bus_energy", candidate_ids)
    corner_specs = run["result"]["scope"].get("corners") or raw.get("corners") or []
    _check(corner_specs, "corner", "The saved source lacks the executed corner definitions.")
    corners = [v["name"] for v in corner_specs]
    selected = corners[0] if corner is None else corner
    _check(selected in corners, "corner", "Choose a declared corner in the source study.")
    ordered = [selected, *(name for name in corners if name != selected)]
    tests, gaps = [], []
    horizon = raw["horizon_ms"]
    for name in ordered:
        source = [next((item for item in row["runs"] if item["corner"] == name), {}) for row in rows]
        signatures = {s.get("condition_sha256") for s in source}
        _check(len(signatures) == 1, "bus_energy.corner", "Candidate traces do not share the same registered stimulus.")
        if not all(s.get("complete") is True and s.get("observed_until_ms") == horizon and
                   s.get("status") in ("PASS", "FAIL") and type(s.get("peak_V")) in (int, float) for s in source):
            if name == selected:
                raise InputValidationError("The chosen corner lacks a complete capacitor trajectory for every candidate.",
                                           field="bus_energy.corner")
            gaps.append(f"{name}: incomplete voltage evidence.")
            continue
        cond = {"mode": raw["mode"], "initial_V": raw["initial_V"], "horizon_ms": horizon,
                "ports": copy.deepcopy(raw["ports"]),
                "corner": copy.deepcopy(next(v for v in corner_specs if v["name"] == name))}
        if any(_operating_point(t["conditions"]) == _operating_point(cond) for t in tests):
            gaps.append(f"{name}: this corner repeats the same physical setpoints.")
            continue
        predictions = [{"candidate_id": c["id"], "interval": [s["peak_V"], s["peak_V"]], "source_ref": run["id"]}
                       for c, s in zip(candidates, source)]
        tests.append(_linked_test(name, "challenge" if name == selected else "held_out", cond, [None, raw["max_V"]],
                                  horizon / 1000, "start_of_acquisition", predictions,
                                  str(raw.get("basis", "")) + " Positive terminal power enters the common HV capacitor."))
    ctl = copy.deepcopy(tests[0]["conditions"])
    for port in ctl["ports"]:
        port["schedule"] = [v for v in port["schedule"] if v["at_ms"] == 0]
    ctl["procedure"] = "hold initial port states without the scheduled disturbance"
    normal = _linked_test("normal-control", "normal", ctl, None, horizon / 1000, "start_of_acquisition", [],
                          "Specify a sourced no-fault capacitor voltage acceptance band and acquire a control run.")
    gaps.append("Define and measure the normal no-disturbance band; the faulted run provides no normal qualification.")
    if len(tests) < 2:
        gaps.append("Add a distinct held-out operating condition.")
    return _linked_body(run, candidates, tests, normal, gaps)
