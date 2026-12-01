"""Shared desktop/CLI design study. Every hardware row must run the entire duty set.

Ranges specify the samples actually run. An uncertainty row is one admissible
joint realisation applied to every operating point, not independent marginal
endpoints. First reduce each objective at its worst required operating point,
then report its range across the declared realisations. A FAIL preserves a
particular counterexample. Only complete, feasible designs enter the front.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import replace

from .. import progress
from ..analysis import variation
from ..analysis.coupled_point import SOURCE_TOL_V, THERMAL_TOL_K, WindingEquilibrium, coupled_point
from ..analysis.machine_design import ScalingSpec, scale_drive
from ..analysis.source import source_from_dict
from ..catalogue import candidate_ratings, catalogue_ratings, rating_checks, rating_detail, rating_evidence
from ..decision import jsonable
from ..errors import InputValidationError
from ..identity import content_sha256, implementation
from ..io import drive_from_dict, limits_from_dict
from ..project import LIMIT_KEYS, limits_from
from ..scenario import DcSourceLimits, Scenario
from ..settings import DEFAULT_SETTINGS
from ..units import Conversions
from ..validation import finite, integer, interval

# All four source limits refer to the average power/current at the inverter terminal.
DESIGN_VARIABLES = {"I_peak_max_A", "voltage_reserve_fraction", "id_min_A", *LIMIT_KEYS,
                    "R_eq_ohm", "R_K_per_W", "k_turns"}
UNCERTAIN_VARIABLES = set(variation.PARAMETERS) - {"voltage_budget_scale"} | {"R_eq_ohm", "R_K_per_W"}
METRICS = {"current_margin_A", "current_rating_A", "current_peak_A", "voltage_margin_V", "terminal_voltage_V",
           "dc_current_A", "drive_loss_W", "source_loss_W", "system_loss_W", "inverter_loss_W", "copper_loss_W",
           "winding_temp_C", "winding_margin_K", "cost"}
POINT_FIELDS = {"id", "speed_rpm", "shaft_torque_Nm", "voltage_V", "voltage_port", "winding_temp_C",
                "magnet_temp_C", "coolant_temp_C"}
SCOPE = ("최소전류 정책 · 지정한 운전점과 공동 불확실성 표본에서의 정적 모델 판정. "
         "각 목적의 가장 불리한 운전점을 먼저 구한 뒤 표본 간 범위를 비교한다. "
         "표본 사이의 영역과 하드웨어 인증은 미평가.")


def example_experiment() -> dict:
    return {
        "points": [
            {"id": "저속", "speed_rpm": 3000, "shaft_torque_Nm": 100, "voltage_V": 600, "voltage_port": "battery_ocv"},
            {"id": "고속", "speed_rpm": 12000, "shaft_torque_Nm": 150, "voltage_V": 600, "voltage_port": "battery_ocv"},
        ],
        "source_model": {"R_eq_ohm": 0.07, "basis": "합성 설계 실험용 등가 팩, 같은 개방회로 전압"},
        "candidates": [
            {"id": "기준안", "changes": {}, "reason": "기준 인버터와 소스의 운전 여유를 확인한다."},
            {"id": "전류 정격 상향", "changes": {"I_peak_max_A": 650}, "reason": "정격 상향 시 전류 여유와 손실을 비교한다."},
            {"id": "소스 저항 저감", "changes": {"R_eq_ohm": 0.03}, "reason": "전압 강하와 약계자 전류를 함께 줄인다."},
        ],
        "uncertainty": [{"id": "저항 증가", "factors": {"R_eq_ohm": 1.25, "Rs_ohm": 1.1}}],
        "objectives": {"system_loss_W": "min", "current_margin_A": "max", "current_rating_A": "min"},
    }


def _fields(data, allowed, name, required=()):
    if not isinstance(data, dict):
        raise InputValidationError("expected an object", field=name)
    extra, missing = set(data) - set(allowed), set(required) - set(data)
    if extra or missing:
        raise InputValidationError(f"unknown fields {sorted(extra)}; missing fields {sorted(missing)}", field=name)


def _rows(value, name):
    if not isinstance(value, list) or not value:
        raise InputValidationError("supply at least one entry", field=name)
    seen = set()
    for row in value:
        label = row.get("id") if isinstance(row, dict) else None
        if not isinstance(label, str) or not label.strip() or label in seen:
            raise InputValidationError("each entry needs a unique nonempty id", field=name)
        seen.add(label)
    return value


def _variables(changes, allowed, label):
    _fields(changes, allowed, label)
    return {p: finite(p, value) for p, value in changes.items()}


def _axis(spec, name, budget):
    if isinstance(spec, dict):
        _fields(spec, {"min", "max", "count"}, name, {"min", "max", "count"})
        low, high = interval(name, (spec["min"], spec["max"]))
        n = integer(name + ".count", spec["count"], 2)
        if n > budget:
            raise InputValidationError("axis exceeds the declared point-evaluation budget", field="max_evaluations")
        if low == high:
            raise InputValidationError("range endpoints must differ", field=name)
        return [low + (high - low) * i / (n - 1) for i in range(n - 1)] + [high]
    if not isinstance(spec, list) or not spec:
        raise InputValidationError("supply a nonempty list or min, max and count", field=name)
    values = [finite(name, x) for x in spec]
    if len(set(values)) != len(values):
        raise InputValidationError("repeated axis value", field=name)
    return values


def _candidates(exp, budget):
    rows = []
    for candidate in _rows(exp["candidates"], "candidates"):
        _fields(candidate, {"id", "reason", "changes", "cost"}, "candidate", {"reason", "changes"})
        if not isinstance(candidate["reason"], str) or not candidate["reason"].strip():
            raise InputValidationError("state the design hypothesis", field="candidate.reason")
        row = {**candidate, "changes": _variables(candidate["changes"], DESIGN_VARIABLES, "candidate.changes")}
        if "cost" in row:
            row["cost"] = finite("cost", row["cost"])
        rows.append(row)
    if rows[0]["changes"]:
        raise InputValidationError("the first row is the unmodified reference", field="candidates[0].changes")
    grid = exp.get("grid", {})
    _fields(grid, DESIGN_VARIABLES, "grid")
    names = sorted(grid)
    if names:
        axes = [_axis(grid[key], key, budget) for key in names]
        if math.prod(map(len, axes)) > budget:
            raise InputValidationError("grid exceeds the declared point-evaluation budget", field="max_evaluations")
        known = {tuple(sorted(r["changes"].items())) for r in rows}
        for values in itertools.product(*axes):
            key = tuple(zip(names, values))
            if key not in known:
                label = ", ".join(f"{name}={value!r}" for name, value in key)
                rows.append({"id": label, "reason": "지정 설계변수 격자 표본", "changes": dict(key)})
    return _rows(rows, "candidates")


def _limits(limits_spec):
    if limits_spec is None:
        return DcSourceLimits()
    if not isinstance(limits_spec, dict):
        raise InputValidationError("expected project SI limits or declared-unit source limits", field="limits")
    if set(limits_spec) <= set(LIMIT_KEYS):
        return DcSourceLimits(**limits_from(limits_spec), source="project DC limits")
    _fields(limits_spec, {"discharge_power_max", "charge_power_max", "discharge_current_max",
                         "charge_current_max", "source"}, "source_limits")
    return limits_from_dict(limits_spec, Conversions())


def _inputs(exp, limits):
    pts = []
    for row in _rows(exp["points"], "points"):
        _fields(row, POINT_FIELDS, "point", {"speed_rpm", "shaft_torque_Nm", "voltage_V", "voltage_port"})
        if row["voltage_port"] not in ("battery_ocv", "inverter_dc_terminal"):
            raise InputValidationError("select battery_ocv or inverter_dc_terminal", field="voltage_port")
        temps = {k: row[k] for k in ("winding_temp_C", "magnet_temp_C", "coolant_temp_C") if k in row}
        pts.append((Scenario(row["id"], row["speed_rpm"], row["voltage_V"], limits, **temps),
                    finite("shaft_torque_Nm", row["shaft_torque_Nm"]), row["voltage_port"]))
    uncertainty = exp.get("uncertainty", [])
    if not isinstance(uncertainty, list):
        raise InputValidationError("expected a list of joint realisations", field="uncertainty")
    realisations = [{"id": "nominal", "factors": {}}]
    for row in uncertainty:
        _fields(row, {"id", "factors"}, "uncertainty", {"id", "factors"})
        factors = _variables(row["factors"], UNCERTAIN_VARIABLES, "uncertainty.factors")
        if not factors or any(v < 0 for v in factors.values()):
            raise InputValidationError("declare nonnegative multipliers for a joint realisation", field="uncertainty")
        realisations.append({"id": row["id"], "factors": factors})
    return pts, _rows(realisations, "uncertainty")


def _condition(drive, sc, source, winding, candidate, factors):
    changes = candidate["effective_changes"].copy()
    scaling = None
    if "k_turns" in changes:
        ratio = changes.pop("k_turns")
        drive, scaling = scale_drive(drive, ScalingSpec(candidate["id"], k_turns=ratio, basis=candidate["reason"]))
        if scaling["derived"] and winding is not None and "R_K_per_W" not in changes:
            raise InputValidationError("a changed winding invalidates its thermal path; supply candidate R_K_per_W",
                                       field="candidate.changes")
    for variable in sorted(changes.keys() | factors.keys()):
        if variable == "R_eq_ohm":
            if source is None:
                raise InputValidationError("source resistance needs an OCV point and source_model", field=variable)
            value = changes.get(variable, source.R_eq_ohm) * factors.get(variable, 1.0)
            source = replace(source, R_eq_ohm=value)
        elif variable == "R_K_per_W":
            if winding is None:
                raise InputValidationError("winding-to-coolant resistance needs winding_thermal", field=variable)
            value = changes.get(variable, winding.R_K_per_W) * factors.get(variable, 1.0)
            winding = replace(winding, R_K_per_W=value)
        else:
            base = changes[variable] if variable in changes else variation.get_value(drive, sc, variable)
            if base is None or not math.isfinite(base):
                raise InputValidationError("a multiplier needs a declared finite base value", field=variable)
            drive, sc = variation.apply(drive, sc, variable, base * factors.get(variable, 1.0))
    return drive, sc, source, winding, scaling


def _criteria(exp):
    objectives = exp["objectives"]
    _fields(objectives, METRICS, "objectives")
    if not objectives or any(v not in ("min", "max") for v in objectives.values()):
        raise InputValidationError("declare at least one min or max objective", field="objectives")
    limits = exp.get("constraints", {})
    _fields(limits, METRICS, "constraints")
    result = {}
    for metric, bounds in limits.items():
        row = _variables(bounds, {"min", "max"}, "constraints." + metric)
        if not row or row.get("min", -math.inf) > row.get("max", math.inf):
            raise InputValidationError("supply ordered minimum or maximum", field=metric)
        result[metric] = row
    if "cost" in (objectives.keys() | result.keys()) and not (isinstance(exp.get("cost_basis"), str) and exp["cost_basis"].strip()):
        raise InputValidationError("supply a common currency, quantity basis and cost source", field="cost_basis")
    return objectives, result


def _check_limits(run, bounds):
    checks = []
    for metric, limits in bounds.items():
        value = run["metrics"].get(metric)
        for which, threshold in limits.items():
            span = _metric_interval(run, metric)
            resolution = _resolution(metric, abs(threshold))
            verdict = "UNKNOWN"
            if span is not None:
                lower, upper = ((span[0] - threshold, span[1] - threshold) if which == "min"
                                else (threshold - span[1], threshold - span[0]))
                if lower >= resolution:
                    verdict = "PASS"
                elif upper < -resolution:
                    verdict = "FAIL"
            if verdict == "FAIL" or verdict == "UNKNOWN" and run["verdict"] == "PASS":
                run.update(verdict=verdict, reason=f"{metric} = {value}, {which} {threshold}")
            checks.append({"metric": metric, "value": value, "interval": span, "resolution": resolution,
                           which: threshold, "verdict": verdict})
    run["constraint_checks"] = checks


def _metric_interval(row, metric):
    value = row["metrics"].get(metric)
    return row.get("numerical_intervals", {}).get(metric, None if value is None else [value, value])


def _objective_evidence(objectives, batches):
    spans, witnesses = {}, {}
    for metric, direction in objectives.items():
        witnesses[metric] = {}
        for rows in batches:
            values = [row["metrics"].get(metric) for row in rows]
            intervals = [_metric_interval(row, metric) for row in rows]
            if any(s is None for s in intervals):
                continue
            worst = max if direction == "min" else min
            index = worst(range(len(values)), key=values.__getitem__)
            row = rows[index]
            witnesses[metric][row["realisation"]] = {"point": row["point_id"], "value": values[index],
                                                     "interval": [worst(i[0] for i in intervals),
                                                                  worst(i[1] for i in intervals)]}
        ranges = [r["interval"] for r in witnesses[metric].values()]
        spans[metric] = [min(s[0] for s in ranges), max(s[1] for s in ranges)] if len(ranges) == len(batches) else None
    return spans, witnesses


def _relation(left, right, direction, metric):
    if left is None or right is None:
        return "unavailable"
    # A numerical difference inside the solver's acceptance resolution cannot separate candidates.
    tol = _resolution(metric, max(abs(x) for x in left + right))
    if max(left[1], right[1]) - min(left[0], right[0]) <= tol:
        return "equal"
    if left[1] < right[0] - tol:
        return "improved" if direction == "min" else "worse"
    if left[0] > right[1] + tol:
        return "worse" if direction == "min" else "improved"
    return "overlap"


def _resolution(metric, scale):
    if metric == "cost" or metric == "current_rating_A":
        return 0.0  # exact declared design input
    s = DEFAULT_SETTINGS
    if metric.endswith("_W"):
        return max(s.power_identity_abs_W, s.power_identity_rel * scale)
    if metric.endswith("_V"):
        return max(SOURCE_TOL_V, s.constraint_rel_tol * scale)
    if metric.endswith(("_K", "_C")):
        return THERMAL_TOL_K
    return max(s.current_abs_tol_A, s.constraint_rel_tol * scale)


def _paired(left, right, metric):
    a, b = left["objective_witnesses"][metric], right["objective_witnesses"][metric]
    return {key: a[key]["value"] - row["value"] for key, row in b.items() if key in a}


def _effects(left, right, objectives):
    effects = {}
    for metric, direction in objectives.items():
        a, b = left["intervals"][metric], right["intervals"][metric]
        effect = _relation(a, b, direction, metric)
        if effect == "overlap":
            # Two identical responses can vary widely with a common environment.
            # Only label equality when the whole paired response agrees.
            tol = _resolution(metric, max(abs(v) for v in a + b))
            paired = _paired(left, right, metric)
            located = all(r["interval"][1] - r["interval"][0] <= tol for c in (left, right)
                          for r in c["objective_witnesses"][metric].values())
            if located and paired and all(abs(delta) <= tol for delta in paired.values()):
                effect = "equal"
        effects[metric] = effect
    return effects


def _compare(candidates, objectives):
    comparisons = []
    feasible = [c for c in candidates if c["verdict"] == "PASS" and all(c["intervals"].values())]
    for row in candidates:
        row["dominated_by"] = []
        row["rankable"] = any(row is c for c in feasible)
        for other in feasible if row["rankable"] else ():
            if row is other:
                continue
            effects = set(_effects(other, row, objectives).values())
            if "improved" in effects and effects <= {"improved", "equal"}:
                row["dominated_by"].append(other["id"])
        if row is not candidates[0]:
            base = candidates[0]
            comparisons.append({"candidate": row["id"], "baseline": base["id"],
                                "effects": _effects(row, base, objectives),
                                "candidate_minus_baseline": {m: _paired(row, base, m) for m in objectives},
                                "verdict": [base["verdict"], row["verdict"]]})
    return comparisons, [c["id"] for c in feasible if not c["dominated_by"]]


def _transitions(rows, variable):
    by_value = {r["changes"][variable]: r["verdict"] for r in rows if set(r["changes"]) == {variable}}
    values = sorted(by_value)
    return [[a, b] for a, b in zip(values, values[1:]) if by_value[a] != by_value[b]]


def run_experiment(drive_spec: dict, limits_spec: dict | None, experiment: dict) -> dict:
    """Run and return JSON-safe evidence. No implicit product is substituted for absent input."""
    if not isinstance(drive_spec, dict) or not drive_spec:
        raise InputValidationError("select a drive or explicitly open the example", field="drive")
    _fields(experiment, {"points", "candidates", "objectives", "constraints", "uncertainty", "source_model",
                         "reference_changes",
                         "winding_thermal", "max_iterations", "grid", "cost_basis", "refinement_rounds",
                         "max_evaluations"}, "experiment",
            {"points", "candidates", "objectives"})
    drive, limits = drive_from_dict(drive_spec), _limits(limits_spec)
    catalogue = catalogue_ratings(drive_spec)
    objectives, constraints = _criteria(experiment)
    points, realisations = _inputs(experiment, limits)
    budget = integer("max_evaluations", experiment.get("max_evaluations", 2048), 1)
    evaluations_per_design = len(points) * len(realisations)
    candidates = _candidates(experiment, budget // evaluations_per_design)
    reference = _variables(experiment.get("reference_changes", {}), DESIGN_VARIABLES, "reference_changes")
    if len(candidates) * evaluations_per_design > budget:
        raise InputValidationError("requested comparisons exceed max_evaluations", field="max_evaluations")
    refinements = integer("refinement_rounds", experiment.get("refinement_rounds", 0), 0)
    grid = experiment.get("grid", {})
    variable = next(iter(grid)) if len(grid) == 1 else None
    if refinements and variable is None:
        raise InputValidationError("local refinement needs one grid axis", field="grid")
    source_spec = experiment.get("source_model")
    if source_spec is not None:
        _fields(source_spec, {"kind", "basis", "R_eq_ohm", "R_eq_mohm", "label", "valid_ocv_V", "valid_current_A"},
                "source_model", {"basis"})
    source = source_from_dict(source_spec)
    if any(port == "battery_ocv" for _, _, port in points) != (source is not None):
        raise InputValidationError("state a source model for OCV points; terminal-only studies specify the terminal",
                                   field="source_model")
    thermal_spec = experiment.get("winding_thermal")
    winding = None
    if thermal_spec is not None:
        _fields(thermal_spec, {"R_K_per_W", "limit_C", "basis"}, "winding_thermal", {"R_K_per_W", "limit_C", "basis"})
        winding = WindingEquilibrium(**thermal_spec)
    max_iter = integer("max_iterations", experiment.get("max_iterations", 80), 1)
    total = len(candidates) * evaluations_per_design

    def evaluate(candidate, steps):
        candidate = {**candidate, "effective_changes": {**reference, **candidate["changes"]}}
        bound = candidate_ratings(catalogue, drive, candidate["effective_changes"])
        if (winding is not None and "k_turns" in candidate["changes"]
                and candidate["changes"]["k_turns"] != reference.get("k_turns", 1.) and "R_K_per_W" not in candidate["changes"]):
            raise InputValidationError("supply the thermal path for the new winding", field="candidate.changes.R_K_per_W")
        batches = []
        for state in realisations:
            batch = []
            for scenario, torque, port in points:
                steps.step(candidate["id"] + " / " + scenario.scenario_id + " / " + state["id"])
                d, sc, src, th, scaling = _condition(drive, scenario, source, winding, candidate, state["factors"])
                proposed_cap = d.inverter.current_limit_A_peak
                card_cap = drive.inverter.current_limit_A_peak
                capped = bound and bound.get("bound", {}).get("inverter") and proposed_cap > card_cap
                if capped:
                    # A joint realisation can derate the fixed part, but cannot authorise operation above its card.
                    d = replace(d, inverter=replace(d.inverter, current_limit_A_peak=card_cap))
                run = coupled_point(d, sc, torque, source=src if port == "battery_ocv" else None,
                                    winding=th, max_iterations=max_iter)
                if capped:
                    run["catalogue_current_cap"] = {"proposed_A_peak": proposed_cap, "applied_A_peak": card_cap}
                if "cost" in candidate:
                    run["metrics"]["cost"] = candidate["cost"]
                _check_limits(run, constraints)
                if bound:
                    direct_voltage = port == "inverter_dc_terminal" or src.R_eq_ohm == 0
                    terminal = sc.Vdc_V if direct_voltage else run["metrics"].get("terminal_voltage_V")
                    checks = rating_checks(bound, {"motor_speed_rpm": sc.speed_rpm, "motor_torque_Nm": torque,
                                                   "dc_terminal_V": terminal},
                                           voltage_tolerance=0. if direct_voltage else SOURCE_TOL_V)
                    run["catalogue_checks"] = checks
                    issue = next((q for status in ("FAIL", "UNKNOWN") for q in checks if q["status"] == status), None)
                    if issue and (issue["status"] == "FAIL" or run["verdict"] == "PASS"):
                        run.update(verdict=issue["status"], reason=rating_detail(issue))
                run.update(point_id=sc.scenario_id, voltage_port=port, realisation=state["id"],
                           drive_sha256=content_sha256(d), scaling=scaling)
                batch.append(run)
            batches.append(batch)
        rows = list(itertools.chain.from_iterable(batches))
        witness = next((r for status in ("FAIL", "UNKNOWN") for r in rows if r["verdict"] == status), None)
        spans, witnesses = _objective_evidence(objectives, batches)
        return {**candidate, **({"catalogue": rating_evidence(bound)} if bound else {}),
                "verdict": "PASS" if witness is None else witness["verdict"],
                "deciding_point": None if witness is None else witness["point_id"],
                "deciding_realisation": None if witness is None else witness["realisation"],
                "detail": f"입력한 {len(rows)}개 조건에서 제약 충족" if witness is None else witness["reason"],
                "intervals": spans, "objective_witnesses": witnesses, "points": rows}

    with progress.span(total, "fixed-design comparisons") as steps:
        results = [evaluate(candidate, steps) for candidate in candidates]

    brackets, rounds_done = [], 0
    for _ in range(refinements):
        brackets = _transitions(results, variable)
        if not brackets:
            break
        mids = [(lo + (hi - lo) / 2) for lo, hi in brackets]
        mids = [v for v, (lo, hi) in zip(mids, brackets) if lo < v < hi]
        if not mids or len(mids) * evaluations_per_design + total > budget:
            break
        with progress.span(len(mids) * evaluations_per_design, "local transition refinement") as steps:
            for value in mids:
                label = f"{variable}={value!r}"
                if any(c["id"] == label for c in results):
                    raise InputValidationError("refinement id conflicts with a named design", field="candidate.id")
                candidate = {"id": label, "changes": {variable: value}, "reason": "서로 다른 판정 사이의 중점"}
                results.append(evaluate(candidate, steps))
        total += len(mids) * evaluations_per_design
        rounds_done += 1
    if variable is not None:
        brackets = _transitions(results, variable)
    comparisons, front = _compare(results, objectives)
    return jsonable({
        "schema": "traction-workbench/design-comparison@1", "scope": SCOPE, "front": front,
        "baseline": results[0]["id"], "reference_changes": reference, "candidates": results,
        "comparisons": comparisons, "objectives": objectives,
        **({"cost_basis": experiment["cost_basis"]} if experiment.get("cost_basis") else {}),
        "constraints": constraints, "realisations": realisations, "point_evaluations": total,
        "coverage": "complete for the enumerated designs, operating points and joint realisations only",
        "refinement": {"variable": variable, "rounds_requested": refinements, "rounds_completed": rounds_done,
                       "sampled_status_transition_brackets": brackets, "max_evaluations": budget,
                       "remaining": "unsampled interiors can contain additional transitions"},
        "method": "bounded grid and explicit alternatives; no continuous or global optimality certificate",
        "loss_ownership": {"drive": "three-phase copper + rotational + inverter",
                           "source": "R_eq * Idc^2 only on OCV points; P_pack = V_oc * Idc",
                           "winding": "when declared, copper heat only; returns to prescribed coolant",
                           "control": "ideal static minimum-current policy; dynamics and switching harmonics outside scope"},
        "drive": {"id": drive.drive_id, "revision": drive.revision, "provenance": drive.provenance.to_dict()},
        "model_inputs_sha256": content_sha256((drive, limits, experiment, catalogue) if catalogue else
                                              (drive, limits, experiment)), "implementation": implementation(),
        "settings": {**DEFAULT_SETTINGS.to_dict(), "source_tol_V": SOURCE_TOL_V,
                     "winding_equilibrium_tol_K": THERMAL_TOL_K, "winding_max_iterations": max_iter},
    })
