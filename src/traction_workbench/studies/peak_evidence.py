"""Transfer a calculated capacitor-terminal peak at one RFQ point to a conditional physical enclosure.

Acquisitions are whole, event-aligned records of the same reference device. A finite
set of measured peaks gives empirical coverage only. A physical enclosure additionally
requires independently justified absolute bounds on repeatability/model discrepancy,
component variation, and numerical error. All bounds add in volts, without assumptions
about independence or a confidence level.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
import csv
import hashlib
import io
import math
from functools import lru_cache

from ..errors import InputValidationError
from ..validation import finite, interval
from .workbook import fingerprint


PORT = "dc_link_capacitor_terminals"
EVENT = "physical_battery_contactor_open"
COLUMNS = ("t_ms", "v_cap_V", "speed_rpm", "shaft_torque_Nm")
IDENTITY_FIELDS = ("configuration_id", "point_id", "fault_id", "environment_id", "reference_dut_id", "port", "event")
POINT_FIELDS = ("speed_rpm", "shaft_torque_Nm", "bus_V", "hold_ms", "horizon_ms",
                "match_rpm", "match_torque_Nm", "match_voltage_V")
SENSOR_FIELDS = ("accuracy_V", "time_error_ms", "max_slew_V_per_ms", "max_sample_gap_ms", "speed_error_rpm",
                 "torque_error_Nm")
ACQUISITION_FIELDS = tuple(k for k in SENSOR_FIELDS if k != "max_slew_V_per_ms")
BOUND_KEYS = ("residual", "part", "numeric")
PHYSICAL_ORIGINS = {"measured", "supplier", "analysis", "estimated", "mixed"}
NUMERICAL = {"PASS", "FAIL", "UNKNOWN"}


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _fields(record, allowed, label):
    if not isinstance(record, dict) or set(record).difference(allowed):
        raise InputValidationError("Check the input names and measurement units.", field=label)


def _source_types(record, label):
    for key in ("origin", "source", "basis", "method", "slew_method", "slew_source"):
        if record.get(key) is not None and not isinstance(record[key], str):
            raise InputValidationError("Use text for an evidence source or method.", field=label + "." + key)
    if record.get("qualified") is not None and type(record["qualified"]) is not bool:
        raise InputValidationError("Use true, false or null for evidence qualification.", field=label + ".qualified")


def _number(data, key, *, signed=False, positive=False):
    if data.get(key) is None:
        return None
    value = finite(key, data[key])
    if (not signed and value < 0) or (positive and value <= 0):
        raise InputValidationError("Check the sign and SI units of this value.", field=key)
    return value


def _blank_source():
    return {"origin": None, "source": "", "basis": "", "qualified": False}


def _blank_evidence():
    return {"sensor": {**dict.fromkeys(SENSOR_FIELDS), "linear_range_V": None, "slew_method": None, "slew_source": "",
                       **_blank_source()},
            "bounds": {key: {"value_V": None, "method": None, **_blank_source()} for key in BOUND_KEYS},
            "captures": []}


def capture_template(body, role="holdout"):
    """Provide import columns and expected matching IDs; the operator confirms these against the bench record."""
    if role not in ("fit", "holdout"):
        raise InputValidationError("Choose fit or holdout.", field="role")
    return {"id": "", "acquisition_id": "", "role": role, "origin": None, "source": "", "event_basis": "",
            "event_channel": None, "event_bracket_ms": None, "conditions_basis": "",
            "conditions": {k: body["target"].get(k) for k in IDENTITY_FIELDS},
            "samples_csv": ",".join(COLUMNS) + "\n"}


def _fixture_trace(peak, dt=.05):
    rows = [",".join(COLUMNS)]
    for i in range(-20, 41):
        t = round(i * dt, 6)
        v = 600. if t <= 0 else 600. + (peak - 600.) * max(0., 1. - abs(t - 1.))
        rows.append(f"{t:.6f},{v:.6f},12000,-80")
    return "\n".join(rows) + "\n"


def example():
    """Editable synthetic traces for the calculation. Their known content always stays synthetic."""
    source = {"origin": "synthetic", "qualified": False, "source": "DEMO-PEAK-A", "basis": "계산 검산용 합성 예"}
    body = {
        "target": {"configuration_id": "DEMO-INV-A/500uF", "point_id": "REGEN-1", "fault_id": "DEMO-OPEN/OVSW",
                   "environment_id": "DEMO-25C/source-A", "reference_dut_id": "DEMO-DUT-01", "port": PORT,
                   "event": EVENT, "speed_rpm": 12000, "shaft_torque_Nm": -80, "bus_V": 600, "hold_ms": 1.,
                   "horizon_ms": 2., "match_rpm": 10, "match_torque_Nm": 2, "match_voltage_V": 3, "required_shaft_Nm": -80,
                   "reference_in_scope": None},
        "nominal": {"peak_V": 800., "coarse_peak_V": 799.5, "status": "PASS", "point_established": True,
                    "window_complete": True, **source},
        "limit": {"value_V": 850., **source},
        "sensor": {"accuracy_V": 1., "time_error_ms": .001, "max_slew_V_per_ms": 250., "max_sample_gap_ms": .06,
                   "speed_error_rpm": 1., "torque_error_Nm": .2, "linear_range_V": [0., 1000.],
                   "slew_method": "absolute_bound", "slew_source": "DEMO-PORT-SLOPE-BOUND", **source},
        "bounds": {key: {"value_V": value, "method": "absolute_bound", **source}
                   for key, value in zip(BOUND_KEYS, (4., 5., 2.))},
        "captures": [],
    }
    for role, peak in (("fit", 803.), ("holdout", 804.)):
        row = capture_template(body, role)
        row.update(id="DEMO-" + role, acquisition_id="DEMO-ACQ-" + role, origin="synthetic",
                   source="DEMO-" + role + ".csv", event_basis="합성 접촉기 개방을 t=0으로 정렬",
                   event_channel="contact_feedback", event_bracket_ms=[-.0005, .0005],
                   conditions_basis="합성 모델·시료·시험 환경과 일치", samples_csv=_fixture_trace(peak))
        body["captures"].append(row)
    return body


def _fixed_projection(body):
    t = body["target"]
    # Laboratory identity and measured matching tolerances may be assigned after the model is run.
    keep = ("configuration_id", "point_id", "fault_id", "event", "port", "speed_rpm", "shaft_torque_Nm", "bus_V",
            "hold_ms", "horizon_ms", "match_torque_Nm", "match_voltage_V", "required_shaft_Nm")
    return fingerprint([body["nominal"], {k: t.get(k) for k in keep}, body["limit"]["value_V"]])


def from_system_run(run, candidate_name, line_id):
    """Construct an empty bench evidence request from one intact computed system candidate and RFQ point."""
    from .system_design import fault_cases
    if (not isinstance(run, dict) or run.get("kind") != "system" or
            run.get("id") != fingerprint({k: v for k, v in run.items() if k != "id"})):
        raise InputValidationError("Select an intact, stored system run.", field="system_run")
    result, task = run["result"], run["task"]["input"]
    candidate = next((c for c in result["candidates"] if c["name"] == candidate_name), None)
    fault = result.get("fault_condition")
    case = fault_cases(candidate or {}, fault).get(line_id)
    if not case or not case.get("scenario") or case.get("fine", {}).get("peak_V") is None:
        raise InputValidationError("Select a computed contactor-opening case at this candidate and RFQ point.", field="line_id")
    sc = case["scenario"]
    settings = next(c for c in task["candidates"] if c["name"] == candidate_name)
    model = candidate["project"]
    dynamic_setup = {k: v for k, v in fault.items() if k not in ("line_id", "line_ids", "limit_V", "basis", "additional_requirements")}
    config_id = fingerprint([model.get("sections"), candidate["configuration_sha256"],
                             {k: v for k, v in settings.items() if k not in ("name", "project")}])
    t = {"configuration_id": config_id, "point_id": line_id,
         "fault_id": fingerprint([dynamic_setup, sc["faults"], sc.get("overrides"), sc.get("pwm_model", "averaged"),
                                  sc.get("theta0_deg"), sc.get("winding_temp_C"), sc.get("magnet_temp_C")]),
         "port": PORT, "event": EVENT, "environment_id": "", "reference_dut_id": "",
         "speed_rpm": sc["speed_rpm"], "shaft_torque_Nm": case.get("tested_shaft_target_Nm"), "bus_V": case["requested_dc_V"],
         "required_shaft_Nm": case["required_shaft_Nm"],
         "hold_ms": fault["match_hold_ms"], "horizon_ms": fault["end_ms"] - fault["open_ms"],
         "match_rpm": None, "match_torque_Nm": fault["match_torque_Nm"], "match_voltage_V": fault["match_voltage_V"],
         "reference_in_scope": None}
    fine, coarse = case["fine"], case.get("coarse", {})
    project_origin = model.get("project_origin")
    nominal = {"peak_V": fine["peak_V"], "coarse_peak_V": coarse.get("peak_V"),
               "status": case.get("voltage_status", "UNKNOWN"),
               "point_established": all(x.get("status") in ("PASS", "FAIL") for x in (fine, coarse)),
               "window_complete": all(x.get("window_complete", x.get("status") == "PASS") is True for x in (fine, coarse)),
               "origin": project_origin, "source": run["id"],
               "basis": f"{candidate_name} · {line_id} · {result['scope']}", "qualified": False}
    out = {"target": t, "nominal": nominal,
           "limit": {"value_V": case["limit_V"], "origin": project_origin, "source": fault.get("basis", ""),
                     "basis": "", "qualified": False}, **_blank_evidence()}
    embedded = settings.get("project")
    out["system_link"] = {"run_id": run["id"], "candidate": candidate_name, "line_id": line_id,
                          "project_ref": run["project_ref"], "project_origin": project_origin,
                          "base_project": run["binding"].get("project"), "base_sections": run["binding"]["sections"],
                          "section_names": sorted(model.get("sections", {})),
                          "embedded_origins": {k: v.get("provenance", {}).get("origin") for k, v in embedded["sections"].items()
                                               if k in model.get("sections", {})} if embedded else None,
                          "projection_sha256": _fixed_projection(out)}
    return out


def system_link_changes(body, run):
    """Allow new bench evidence while identifying edits to the linked model or its archived source."""
    link = body.get("system_link") if isinstance(body, dict) else None
    if not isinstance(link, dict):
        return ["system_link"]
    try:
        fixed = from_system_run(run, link.get("candidate"), link.get("line_id"))
        from .workbook import changed_paths
        changed = changed_paths(fixed["system_link"], link, "system_link")
        if _fixed_projection(body) != fixed["system_link"]["projection_sha256"]:
            changed.append("system_link.model_or_rfq_projection")
        return changed
    except (KeyError, TypeError, InputValidationError):
        return ["system_link.source"]


def _read(text):
    if not isinstance(text, str):
        raise InputValidationError("Supply CSV text with measured units.", field="samples_csv")
    records = csv.reader(io.StringIO(text.lstrip("\ufeff")))
    if next(records, None) != list(COLUMNS):
        raise InputValidationError("Expected CSV columns " + ",".join(COLUMNS), field="samples_csv")
    rows = []
    for line, raw in enumerate(records, 2):
        if not raw:
            continue
        if len(raw) != len(COLUMNS):
            raise InputValidationError("Malformed peak observation row.", field=f"samples_csv[{line}]")
        record = tuple(finite(f"samples_csv[{line}].{key}", x) or 0. for key, x in zip(COLUMNS, raw))
        if record[1] < 0 or rows and record[0] <= rows[-1][0]:
            raise InputValidationError("Require nonnegative terminal voltage and strictly increasing time.", field=f"samples_csv[{line}]")
        rows.append(record)
    return rows


@lru_cache(maxsize=1)
def _demonstration_digests():
    return {fingerprint(_read(c["samples_csv"])) for c in example()["captures"]}


def _valid_source(record):
    return (record.get("qualified") is True and _text(record.get("origin")) and record["origin"] in PHYSICAL_ORIGINS
            and _text(record.get("source")) and _text(record.get("basis")))


def _gap_exceeds(a, b, cap):
    return b-a > cap + math.ulp(a) + math.ulp(b) + math.ulp(cap)


def _interval_check(interval_V, allowed_V):
    lo, hi = interval_V
    a, b = allowed_V
    if hi < a or lo > b:
        return "FAIL"
    return "PASS" if a <= lo <= hi <= b else "UNKNOWN"


def _combined_checks(states):
    return "FAIL" if "FAIL" in states else "PASS" if states == {"PASS"} else "UNKNOWN"


def _check_fit_spread(fit, discrepancy):
    # Compare each true peak with the mean of these same peaks. Its own contribution
    # cancels in part. In particular a single fit peak differs from its own mean by zero.
    n = len(fit)
    anchor = fit[0]["peak_band_V"][0]
    lo_mean, hi_mean = (math.fsum((r["peak_band_V"][side] - anchor)/n for r in fit) for side in (0, 1))
    for r in fit:
        lo, hi = r["peak_band_V"]
        own_width = (hi - lo)/n
        delta = [math.fsum([lo-anchor, -hi_mean, own_width]), math.fsum([hi-anchor, -lo_mean, -own_width])]
        r["deviation_from_fit_mean_V"] = delta
        r["fit_repeatability"] = _interval_check(delta, [-discrepancy, discrepancy])
    return _combined_checks({r["fit_repeatability"] for r in fit})


def _slew_conflict(segment, sensor):
    """Check every pair against a bounded-slope curve, including correlated adjacent sensor offsets, in O(n)."""
    slope, error, sync = (sensor[k] for k in ("max_slew_V_per_ms", "accuracy_V", "time_error_ms"))
    allowance = finite("slew_allowance_V", 2*error + 2*slope*sync)
    t0, v0 = segment[0][:2]
    lowest = highest = 0.
    for time, volts, _, _ in segment[1:]:
        travel = finite("slew_travel_V", slope*(time-t0))
        lower, upper = volts-v0-travel, volts-v0+travel
        rounding = 4*(math.ulp(volts) + math.ulp(v0) + math.ulp(travel) + math.ulp(allowance))
        if lower - lowest > allowance + rounding or highest - upper > allowance + rounding:
            return True
        lowest, highest = min(lowest, lower), max(highest, upper)
    return False


def _bench(row, target, sensor):
    _fields(row, ("id", "acquisition_id", "role", "origin", "source", "event_basis", "event_channel", "event_bracket_ms",
                  "conditions_basis", "conditions", "samples_csv"),
            "captures")
    if row.get("role") not in ("fit", "holdout"):
        raise InputValidationError("Specify a capture with a fit/holdout role.", field="captures")
    issues = []
    csv_text = row.get("samples_csv")
    data = _read(csv_text) if csv_text else []
    captured = {key: row.get(key) for key in ("id", "acquisition_id", "role", "origin", "source", "event_basis",
                                               "event_channel", "conditions_basis")}
    if any(x is not None and not isinstance(x, str) for x in captured.values()):
        raise InputValidationError("Supply acquisition IDs and evidence references as text.", field="captures")
    result = {**captured, "source_sha256": hashlib.sha256(csv_text.encode()).hexdigest() if csv_text else None,
              "samples_sha256": fingerprint(data), "n_samples": len(data), "issues": issues, "peak_band_V": None,
              "observed_lower_V": None, "sample_peak_V": None, "measured": False}
    if not all(_text(row.get(k)) for k in ("id", "acquisition_id", "source", "event_basis", "conditions_basis")):
        issues.append("원자료·시험품 구성/환경 대조·물리 접촉기 개방 시각의 취득 근거를 연결하세요.")
    conditions = row.get("conditions", {})
    _fields(conditions, IDENTITY_FIELDS, "conditions")
    result["conditions"] = {k: conditions.get(k) for k in IDENTITY_FIELDS}
    for key in IDENTITY_FIELDS:
        if not _text(target.get(key)) or conditions.get(key) != target.get(key):
            issues.append("계측 구성·고장·RFQ점·시험품 환경을 대조하세요. " + key)
    if target.get("port") != PORT or target.get("event") != EVENT:
        issues.append("커패시터 양단의 실제 접촉기 개방 사건에 계측을 정렬하세요.")
    bracket = row.get("event_bracket_ms")
    if bracket is not None and not isinstance(bracket, (list, tuple)):
        raise InputValidationError("Supply last-closed and first-open event times in ms.", field="event_bracket_ms")
    edge = list(interval("event_bracket_ms", bracket)) if bracket is not None else None
    result["event_bracket_ms"] = edge
    if (row.get("event_channel") not in ("contact_feedback", "verified_current_interruption")
            or edge is None or sensor.get("time_error_ms") is None or max(map(abs, edge)) > sensor["time_error_ms"]):
        issues.append("물리 접점 피드백 또는 검증한 전류 단절의 개방 시각 범위가 시간 정렬 오차 이내인지 확인하세요.")
    if result["samples_sha256"] in _demonstration_digests():
        result["known_synthetic_trace"] = True
    result["measured"] = row.get("origin") == "measured" and not result.get("known_synthetic_trace", False)
    if (not data or any(target.get(k) is None for k in POINT_FIELDS) or
            any(sensor.get(k) is None for k in ACQUISITION_FIELDS) or sensor.get("linear_range_V") is None):
        issues.append("단자 파형·동시 축 계측, 운전점과 계측 오차 상계를 입력하세요.")
        return result
    t = [s[0] for s in data]
    first = bisect_right(t, -target["hold_ms"]) - 1
    zero = bisect_left(t, 0.)
    after = bisect_left(t, target["horizon_ms"])
    # Samples before injection establish the loaded shaft condition. Do not use post-opening torque to prove it.
    pre = data[max(first, 0):bisect_right(t, 0.)]
    if (first < 0 or len(pre) < 2 or -pre[-1][0] > sensor["max_sample_gap_ms"] or
            any(_gap_exceeds(a[0], b[0], sensor["max_sample_gap_ms"]) for a, b in zip(pre, pre[1:]))):
        issues.append("개방 전의 지정된 유지 창과 취득 간격을 계측 파형으로 덮으세요.")
        return result
    ranges = {"bus_V": [min(r[1] for r in pre), max(r[1] for r in pre)],
              "speed_rpm": [min(r[2] for r in pre), max(r[2] for r in pre)],
              "shaft_torque_Nm": [min(r[3] for r in pre), max(r[3] for r in pre)]}
    result["pre_observed"] = ranges
    for key, tol, error in (("bus_V", "match_voltage_V", "accuracy_V"), ("speed_rpm", "match_rpm", "speed_error_rpm"),
                            ("shaft_torque_Nm", "match_torque_Nm", "torque_error_Nm")):
        lo, hi = ranges[key]
        if lo - sensor[error] < target[key] - target[tol] or hi + sensor[error] > target[key] + target[tol]:
            issues.append("계측 오차를 포함한 개방 전 운전점이 지정 범위를 벗어납니다. " + key)
    relevant = data[max(first, 0):after+1]
    rail_lo, rail_hi = sensor["linear_range_V"]
    if any(min(v-rail_lo, rail_hi-v) <= sensor["accuracy_V"] for _, v, _, _ in relevant):
        issues.append("파형이 교정된 선형 전압 범위의 경계·포화에 걸립니다. 적정 범위로 재취득하세요.")
    if issues:
        return result
    sync = sensor["time_error_ms"]
    interior = [r[1] for r in data[zero:after+1] if sync <= r[0] <= target["horizon_ms"] - sync]
    if not interior:
        issues.append("시간 정렬 오차를 고려한 평가 창 내부에 확실한 샘플이 없습니다.")
        return result
    segment = data[bisect_right(t, 0.) - 1:after+1]
    if sensor["max_slew_V_per_ms"] is not None and _slew_conflict(segment, sensor):
        issues.append("관측 전압 변화가 계측 오차와 선언한 최대 전압 변화율을 초과합니다.")
        return result
    # Every such sample was definitely taken inside the physical window. Its lower bound can already prove a breach.
    result["observed_lower_V"] = max(0., max(interior) - sensor["accuracy_V"])
    if sensor["max_slew_V_per_ms"] is None:
        issues.append("샘플 사이의 피크 상한을 계산할 물리 전압 변화율 상계가 필요합니다.")
        return result
    if after == len(data):
        issues.append("평가 창 끝까지 계측을 연장하세요.")
        return result
    if len(segment) < 2:
        issues.append("개방 후 전체 평가창의 파형이 필요합니다.")
        return result
    slew, accuracy = sensor["max_slew_V_per_ms"], sensor["accuracy_V"]
    gap = max(b[0] - a[0] for a, b in zip(segment, segment[1:]))
    result["max_observed_gap_ms"] = gap
    if any(_gap_exceeds(a[0], b[0], sensor["max_sample_gap_ms"]) for a, b in zip(segment, segment[1:])):
        issues.append("평가 창에 기록된 최대 샘플 간격이 시험 절차의 상한을 넘습니다.")
    if not issues:
        sample_peak = max(r[1] for r in segment)
        result["sample_peak_V"] = sample_peak
        # The nearest nominal sample to any in-window time is at most gap/2 away. Add clock uncertainty.
        upper = finite("peak_upper_V", sample_peak + accuracy + slew*(gap/2 + sync))
        result["peak_band_V"] = [result["observed_lower_V"], upper]
    return result


def _linked_blockers(link, body, project):
    if (not isinstance(link, dict) or not isinstance(link.get("section_names"), list)
            or any(not _text(k) for k in link["section_names"])
            or not _text(link.get("run_id")) or link.get("projection_sha256") != _fixed_projection(body)):
        raise InputValidationError("The linked nominal result or RFQ physics changed. Relink the stored system run.",
                                   field="system_link")
    origins = link.get("embedded_origins")
    if origins is None and project is not None:
        doc = project.to_dict()
        if (link.get("base_project") != {"id": project.id, "origin": project.origin}
                or not isinstance(link.get("base_sections"), dict) or
                any(digest != fingerprint(doc["sections"].get(n)) for n, digest in link["base_sections"].items())):
            return ["연결한 시스템 실행에 사용한 제품 또는 동역학 섹션의 개정이 다릅니다."]
        origins = {k: project.sections[k].provenance.get("origin") for k in link["section_names"] if project.has(k)}
    if (not isinstance(origins, dict) or not isinstance(link.get("section_names"), list)
            or set(origins) != set(link["section_names"]) or
            not all(_text(v) and v in PHYSICAL_ORIGINS for v in origins.values())):
        return ["동역학 모델 입력별 실제 제품 출처와 개정을 연결하세요."]
    return []


def evaluate(body, project=None):
    """Evaluate one RFQ point. Numeric results never authorize hardware use or certify a product."""
    _fields(body, ("target", "nominal", "limit", "sensor", "bounds", "captures", "system_link"), "peak_evidence")
    refs = {"origin", "source", "basis", "qualified"}
    _fields(body.get("target"), (*IDENTITY_FIELDS, *POINT_FIELDS, "reference_in_scope", "required_shaft_Nm"), "target")
    _fields(body.get("nominal"), refs | {"peak_V", "coarse_peak_V", "status", "point_established", "window_complete"}, "nominal")
    _fields(body.get("limit"), refs | {"value_V"}, "limit")
    _fields(body.get("sensor"), refs | set(SENSOR_FIELDS) | {"linear_range_V", "slew_method", "slew_source"}, "sensor")
    _fields(body.get("bounds"), BOUND_KEYS, "bounds")
    for key in ("nominal", "limit", "sensor"):
        _source_types(body[key], key)
    target, nominal, limit, sensor = (dict(body[k]) for k in ("target", "nominal", "limit", "sensor"))
    for key in POINT_FIELDS:
        target[key] = _number(target, key, signed=key in ("speed_rpm", "shaft_torque_Nm"),
                              positive=key in ("bus_V", "hold_ms", "horizon_ms"))
    requested_torque = _number(target, "required_shaft_Nm", signed=True)
    for key in SENSOR_FIELDS:
        sensor[key] = _number(sensor, key, positive=key == "max_sample_gap_ms")
    if sensor.get("linear_range_V") is not None:
        if not isinstance(sensor["linear_range_V"], (tuple, list)):
            raise InputValidationError("Supply [minimum, maximum] calibrated voltages.", field="sensor.linear_range_V")
        lo, hi = interval("sensor.linear_range_V", sensor["linear_range_V"])
        if lo == hi:
            raise InputValidationError("Specify a nonempty calibrated voltage range.", field="sensor.linear_range_V")
        sensor["linear_range_V"] = [lo, hi]
    n = _number(nominal, "peak_V", positive=True)
    coarse = _number(nominal, "coarse_peak_V", positive=True)
    ceiling = _number(limit, "value_V", positive=True)
    if not isinstance(nominal.get("status", "UNKNOWN"), str) or nominal.get("status", "UNKNOWN") not in NUMERICAL:
        raise InputValidationError("Invalid nominal verdict.", field="nominal.status")
    bounds = {}
    for key in BOUND_KEYS:
        bound = body["bounds"].get(key, {})
        _fields(bound, refs | {"value_V", "method"}, "bounds." + key)
        _source_types(bound, "bounds." + key)
        bounds[key] = {**bound, "value_V": _number(bound, "value_V")}
    rows = body.get("captures", [])
    if not isinstance(rows, list):
        raise InputValidationError("Specify a list of independent acquisitions.", field="captures")
    records = [_bench(r, target, sensor) for r in rows]
    # Digest numerical samples as well as original bytes: a re-saved CSV is still the same acquisition.
    for key in ("id", "acquisition_id", "samples_sha256"):
        groups = {}
        for r in records:
            if r[key]:
                groups.setdefault(r[key], []).append(r)
        for siblings in groups.values():
            if len(siblings) > 1:
                ambiguous = len({s["samples_sha256"] for s in siblings}) > 1 or any(s["origin"] == "synthetic" for s in siblings)
                for r in siblings:
                    r["issues"].append("독립 취득과 중복되는 기록입니다. " + key)
                    r["peak_band_V"] = None
                    # A duplicate cannot validate calibration. An unambiguous, independently sourced breach still occurred.
                    if ambiguous:
                        r["observed_lower_V"] = None
    issues = []
    if body.get("system_link") is not None:
        issues.extend(_linked_blockers(body["system_link"], body, project))
    elif project is not None and project.origin not in PHYSICAL_ORIGINS:
        issues.append("실제 제품의 모델 개정과 프로젝트 출처를 선택하세요.")
    if not _text(nominal.get("source")) or not _text(nominal.get("origin")) or nominal["origin"] not in PHYSICAL_ORIGINS:
        issues.append("합성 예제를 실제 제품 모델의 출처와 개정으로 교체하세요.")
    if requested_torque is not None and target["shaft_torque_Nm"] != requested_torque:
        issues.append(f"시험한 축 토크 {target['shaft_torque_Nm']} N·m와 RFQ 요구 {requested_torque:g} N·m가 다릅니다. 요구점에서 다시 검증하세요.")
    if not _valid_source(limit) or ceiling is None:
        issues.append("고객 요구 또는 부품 허용 피크의 승인 출처와 적용 포트를 연결하세요.")
    if not _valid_source(sensor) or any(sensor[k] is None for k in ACQUISITION_FIELDS) or sensor.get("linear_range_V") is None:
        issues.append("계측 교정·동특성, 시간 정렬 및 샘플 간격 상계를 확인하세요.")
    direct_allowed = not issues and target.get("reference_in_scope") is True
    if body.get("system_link") is None and not _valid_source(nominal):
        issues.append("독립 입력한 계산값을 승인된 제품 해석·개정 또는 저장한 시스템 실행에 연결하세요.")
    point_ok = n is not None and coarse is not None and nominal.get("point_established") is True
    nominal_ok = point_ok and nominal.get("window_complete") is True
    if not nominal_ok:
        issues.append("같은 RFQ 운전점에 정합하고 평가창 끝까지 완주한 두 수치 해의 단자 피크를 연결하세요.")
    nominal_status = "UNKNOWN"
    if (point_ok and ceiling is not None and nominal.get("status") in ("PASS", "FAIL")
            and (nominal_ok or min(n, coarse) > ceiling)
            and (n <= ceiling) == (coarse <= ceiling) and (coarse == n or abs(n-ceiling) > abs(coarse-n))):
        nominal_status = "PASS" if n <= ceiling else "FAIL"
    # A trace alone may disprove the matching physical target even if a transferable model bound is unavailable.
    for r in records:
        if not r["measured"]:
            issues.append(f"{r['id'] or '기록'}에 실제 시험품의 독립 취득 원자료를 연결하세요.")
        issues.extend(f"{r['id'] or '기록'} · {s}" for s in r["issues"])
    for key, bound in bounds.items():
        if (bound["value_V"] is None or bound.get("method") != "absolute_bound" or
                not _valid_source(bound)):
            issues.append(f"{key} 전압 오차의 독립 절대 상계와 적용 범위·출처를 확인하세요.")
    acquisition_refs = {r[k] for r in records for k in ("id", "acquisition_id", "source", "source_sha256", "samples_sha256")
                        if _text(r.get(k))}
    for key, label in (("residual", "반복 편차"), ("part", "부품 편차"), ("numeric", "수치해 오차")):
        if bounds[key].get("source") in acquisition_refs:
            issues.append(f"기준 시편의 보정·보류 파형과 별도로 {label}의 절대 상계를 정당화한 근거가 필요합니다.")
    if body.get("system_link") and bounds["numeric"].get("source") == body["system_link"]["run_id"]:
        issues.append("원천 실행의 두 계산 간 피크 차이와 별도로, 세분화·수렴에 대한 수치해의 절대 오차 근거를 연결하세요.")
    if (sensor.get("slew_method") != "absolute_bound" or not _text(sensor.get("slew_source")) or
            sensor.get("slew_source") in acquisition_refs or sensor["max_slew_V_per_ms"] is None):
        issues.append("샘플 사이의 미관측 과도까지 덮는 단자 전압 변화율의 독립 절대 상계를 연결하세요.")
    fit = [r for r in records if r["peak_band_V"] and r["role"] == "fit"]
    holdout = [r for r in records if r["peak_band_V"] and r["role"] == "holdout"]
    if not fit or not holdout:
        issues.append("같은 구성과 운전점에서 서로 다른 보정 및 보류 시험을 각각 취득하세요.")
    observed = [r["peak_band_V"] for r in records if r["peak_band_V"]]
    empirical = [min(p[0] for p in observed), max(p[1] for p in observed)] if observed else None
    band = bias = repeat_band = mean_peak = None
    validation = fit_check = "UNKNOWN"
    if fit and nominal_ok:
        # Interval means enclose the unknown mean physical discrepancy of the calibration runs.
        mean_peak = [math.fsum(r["peak_band_V"][k]/len(fit) for r in fit) for k in (0, 1)]
        bias = [value-n for value in mean_peak]
        discrepancy = bounds["residual"]["value_V"]
        if discrepancy is not None:
            repeat_band = [max(0., mean_peak[0] - discrepancy), finite("repeat_upper_V", mean_peak[1] + discrepancy)]
            fit_check = _check_fit_spread(fit, discrepancy)
            for r in fit:
                if r["fit_repeatability"] != "PASS":
                    lo, hi = r["deviation_from_fit_mean_V"]
                    state = "밖에 있습니다" if r["fit_repeatability"] == "FAIL" else "안팎에 걸칩니다"
                    issues.append(f"{r['id']} · 보정 평균 대비 편차 [{lo:g}, {hi:g}] V가 반복 허용대 ±{discrepancy:g} V {state}. "
                                  "원시 파형·시험 조건과 상계의 근거를 다시 확인하세요.")
            for r in holdout:
                r["validation"] = _interval_check(r["peak_band_V"], repeat_band)
            validation = _combined_checks({r["validation"] for r in holdout})
            if all(bounds[k]["value_V"] is not None for k in ("part", "numeric")):
                extension = finite("part_and_numeric_V", bounds["part"]["value_V"] + bounds["numeric"]["value_V"])
                band = [max(0., repeat_band[0] - extension), finite("conditional_upper_V", repeat_band[1] + extension)]
    if validation != "PASS":
        issues.append("독립 보류 시험의 계측 전압대 전체가 기준 시험품의 잔차 상계에 드는지 확인하세요.")
    issues = list(dict.fromkeys(issues))
    physical = band if not issues else None
    contributions = {"fit_sensor": (mean_peak[1]-mean_peak[0])/2 if mean_peak else None,
                     **{k: bounds[k]["value_V"] for k in BOUND_KEYS}}
    witness = next((r for r in records if direct_allowed and r["measured"] and
                    r["observed_lower_V"] is not None and r["observed_lower_V"] > ceiling), None)
    if witness or physical and physical[0] > ceiling:
        status = "FAIL"
        action = "해당 포트·운전점의 한계 위반을 검토하고 설계 또는 보호 동작을 수정한 뒤 같은 시험을 반복하세요."
    elif physical and physical[1] <= ceiling:
        status, action = "PASS", "이 전압 범위를 해당 구성·운전점·평가창의 증거로 기록하세요."
    else:
        status = "UNKNOWN"
        if issues:
            action = issues[0]
        else:
            label = {"fit_sensor": "기준 시험의 계측·샘플 간격", "residual": "같은 조건에서의 모델 잔차",
                     "part": "부품·개체 편차", "numeric": "모델 수치해 오차"}
            largest = max(contributions, key=contributions.get)
            action = f"전압대가 한계와 겹칩니다. {label[largest]}의 ±{contributions[largest]:g} V 상계를 좁힐 시험 또는 검산을 수행하세요."
    evidence = {"target": target, "nominal": nominal, "limit": limit, "sensor": sensor, "bounds": bounds,
                "captures": records, "fit_ids": [r["id"] for r in fit], "holdout_ids": [r["id"] for r in holdout],
                "fit_bias_band_V": bias, "reference_repeat_band_V": repeat_band, "fit_repeatability_status": fit_check,
                "holdout_status": validation,
                "uncertainty_contributions_V": contributions,
                "step_shift_V": abs(coarse-n) if coarse is not None and n is not None else None,
                "direct_violation_id": witness["id"] if witness else None, "issues": issues, "system_link": body.get("system_link")}
    evidence["bound_definitions"] = {
        "sensor": "선형 범위에서 프로브·대역폭을 포함한 전압 오차, 개방 기준 동기 오차, 샘플 사이의 실제 단자 변화율 상계.",
        "residual": "같은 기준 시료·조건의 반복 시험에서 보정 기록의 실제 평균 피크와 달라질 수 있는 절대 전압.",
        "part": "기준 시료에서 대상 부품 편차·규정된 환경 범위로 이동할 때의 추가 피크 변화 상계.",
        "numeric": "선택한 모델·수치해의 절대 피크 오차 상계. 두 시간 간격의 계산 차이는 수렴 진단값.",
    }
    summary = {"PASS": "지정한 RFQ점의 근거를 갖춘 물리 피크 상한이 허용값 이내입니다.",
               "FAIL": "같은 포트·운전점의 물리 피크 하한이 허용값을 초과합니다.",
               "UNKNOWN": "지정한 RFQ점의 물리 피크와 허용값 관계가 아직 결정되지 않았습니다."}[status]
    if status == "UNKNOWN" and fit_check == "FAIL":
        summary = "기준 시편의 보정 기록이 반복 편차 상계를 위반해 실물 피크 판정을 보류합니다."
    visible = []
    if n is not None:
        visible.append(f"계산 피크 {n:g} V")
    if band:
        label = "물리 전압대" if physical else "입력 가정의 예측대"
        if fit_check == "FAIL":
            label = "보정 기록이 반증한 가정의 예측대"
        visible.append(f"{label} {band[0]:g}–{band[1]:g} V")
    if ceiling is not None:
        visible.append(f"허용 {ceiling:g} V")
    scope = (f"{target.get('point_id') or '지정 RFQ점'} · 접촉기 물리 개방 직후 커패시터 양단 · "
             f"평가창 0–{target['horizon_ms']:g} ms" if target["horizon_ms"] is not None else "실제 개방 시점 이후의 평가창 확인 필요")
    if target["shaft_torque_Nm"] is not None:
        scope += f" · 시험 축 토크 {target['shaft_torque_Nm']:g} N·m"
    if requested_torque is not None and requested_torque != target["shaft_torque_Nm"]:
        scope += f" · 고객 요구 {requested_torque:g} N·m"
    return {"status": status, "physical_status": status, "nominal_status": nominal_status,
            "nominal_peak_V": n, "limit_V": ceiling, "empirical_band_V": empirical, "conditional_band_V": band,
            "physical_band_V": physical, "summary": summary, "next_action": action, "scope": scope,
            "observation": " · ".join(visible), "evidence": evidence}
