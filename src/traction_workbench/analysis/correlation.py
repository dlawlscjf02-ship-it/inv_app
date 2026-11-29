"""Fit the workbench's static DC-source law to independent acquisitions.

I is positive from pack to inverter. At fixed SOC, temperature and settling
conditions, OCV - V_terminal = R_eq * I + b. The common differential channel
offset b is a nuisance parameter; it is never exported as pack resistance or
as an adjustment to physical OCV. All uncertainty inputs are absolute bounds.
"""

from __future__ import annotations

import csv
import hashlib
import io
import math

import numpy as np
from scipy.optimize import linprog
from scipy.spatial import ConvexHull, QhullError

from .. import progress
from ..errors import InputValidationError
from ..validation import finite
from .source import TheveninSource


SCHEMA = "twb-source-correlation/1"
COLUMNS = ("run", "split", "t_i_s", "t_v_s", "i_dc_A", "ocv_V", "v_terminal_V")
PORTS = {"current_convention": "positive_to_inverter", "voltage_boundary": "inverter_dc_terminal",
         "ocv_reference": "source_open_circuit"}
SYNTHETIC_CSV = """run,split,t_i_s,t_v_s,i_dc_A,ocv_V,v_terminal_V
A,fit,0,0,-80,400,403
A,fit,1,1,0,400,399.8
A,fit,2,2,40,400,398.2
A,fit,3,3,80,400,396.6
B,holdout,0,0,-60,400,402.21
B,holdout,1,1,10,400,399.39
B,holdout,2,2,60,400,397.4
"""


def example_correlation() -> dict:
    """Portable, explicitly synthetic reference with independent holdout rows."""
    return {
        "schema": SCHEMA, **PORTS, "origin": "synthetic", "source": "SYNTH-SOURCE-01, revision 1",
        "conditions": "합성 전원 400 V, SOC 50%, 25 °C, 정상상태 전류 평탄 구간",
        "sensors": "휴지 OCV 기준, 인버터 DC 단자 전압 및 팩→인버터 방향 전류, 공통 센서 설정",
        "clock": "동일 트리거 기준 초, 전류·전압 채널 동시 기록",
        "current_clock_offset_s": 0.0, "max_skew_s": 0.001, "slew_A_per_s": 1.0,
        "baseline_R_ohm": 0.08, "voltage_error_V": 0.025, "current_error_A": 0.05,
        "acceptance_V": 0.1, "candidate_R_ohm": [0.04, 0.08], "test_levels_A": [-60, 0, 60],
        "csv_text": SYNTHETIC_CSV,
    }


def _number(key, value, nonnegative=True):
    if isinstance(value, bool):
        raise InputValidationError("실수값이 필요합니다", field=key)
    x = finite(key, value)
    if nonnegative and x < 0:
        raise InputValidationError("0 이상이어야 합니다", field=key)
    return x


def _input(request):
    if not isinstance(request, dict) or request.get("schema") != SCHEMA:
        raise InputValidationError(f"지원하는 입력 버전은 {SCHEMA}입니다", field="schema")
    m = {"schema": SCHEMA}
    if request.get("origin") not in ("measured", "synthetic", "external_model"):
        raise InputValidationError("measured, synthetic 또는 external_model을 지정하세요", field="origin")
    m["origin"] = request["origin"]
    for key, expected in PORTS.items():
        if request.get(key, expected) != expected:
            raise InputValidationError(f"이 모델의 측정 경계와 부호는 {expected}입니다", field=key)
        m[key] = expected
    for key in ("source", "conditions", "sensors", "clock"):
        value = request.get(key)
        if not isinstance(value, str) or not value.strip():
            raise InputValidationError("출처·조건·센서와 시간 기준을 명시하세요", field=key)
        m[key] = value.strip()
    for key in ("voltage_error_V", "current_error_A", "max_skew_s", "slew_A_per_s",
                "baseline_R_ohm", "acceptance_V"):
        m[key] = _number(key, request.get(key))
    m["current_clock_offset_s"] = _number("current_clock_offset_s", request.get("current_clock_offset_s", 0),
                                          nonnegative=False)
    for key in ("candidate_R_ohm", "test_levels_A"):
        value = request.get(key, [])
        if not isinstance(value, (list, tuple)):
            raise InputValidationError("목록을 입력하세요", field=key)
        m[key] = [_number(key, v, nonnegative=key == "candidate_R_ohm") for v in value]
    if len(m["candidate_R_ohm"]) not in (0, 2):
        raise InputValidationError("비교할 저항 두 개를 지정하거나 빈 목록을 사용하세요", field="candidate_R_ohm")
    resources = request.get("resources", {})
    if not isinstance(resources, dict):
        raise InputValidationError("장비·시간·비용 조건은 객체로 입력하세요", field="resources")
    m["resources"] = {}
    for key in ("minutes_per_level", "available_minutes", "cost_per_level", "budget"):
        if key in resources:
            m["resources"][key] = _number(key, resources[key])
    if "equipment" in resources:
        if not isinstance(resources["equipment"], str):
            raise InputValidationError("사용할 장비명을 입력하세요", field="resources.equipment")
        m["resources"]["equipment"] = resources["equipment"]
    if extra := set(resources) - set(m["resources"]):
        raise InputValidationError("지원하지 않는 시험 제약 " + ", ".join(sorted(extra)), field="resources")
    if extra := set(request) - set(m) - {"csv_text"}:
        raise InputValidationError("정의되지 않은 입력 " + ", ".join(sorted(extra)), field="request")
    return m


def _read_rows(text, m):
    if not isinstance(text, str):
        raise InputValidationError("단위가 포함된 CSV 원문이 필요합니다", field="csv_text")
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff"), newline=""), strict=True)
    try:
        if sorted(reader.fieldnames or []) != sorted(COLUMNS):
            raise InputValidationError("필요한 CSV 열은 " + ", ".join(COLUMNS), field="csv_text")
        with progress.span(max(1, text.count("\n")), "시각·단위 검증") as steps:
            return _aligned_rows(reader, m, steps)
    except csv.Error as exc:
        raise InputValidationError(str(exc), field=f"csv_text[{reader.line_num}]") from exc


def _aligned_rows(reader, m, steps):
    rows, runs = [], {}
    for record in reader:
        steps.step()
        line = f"csv_text[{reader.line_num}]"
        if None in record or any(value is None or not value.strip() for value in record.values()):
            raise InputValidationError("빈 값 또는 열 개수가 맞지 않습니다", field=line)
        run, split = record["run"].strip(), record["split"].strip()
        if split not in ("fit", "holdout"):
            raise InputValidationError("split은 fit 또는 holdout입니다", field=line)
        obs = {k: _number(f"{line}.{k}", record[k], nonnegative=False) for k in COLUMNS[2:]}
        if min(obs["ocv_V"], obs["v_terminal_V"]) <= 0:
            raise InputValidationError("DC 포트 전압은 양수여야 합니다", field=line)
        previous = runs.get(run)
        if previous:
            if previous[0] != split:
                raise InputValidationError("한 측정 run을 보정과 검증에 섞을 수 없습니다", field=line)
            if obs["t_i_s"] <= previous[1] or obs["t_v_s"] <= previous[2]:
                raise InputValidationError("run 안의 채널 시간은 엄격히 증가해야 합니다", field=line)
        runs[run] = (split, obs["t_i_s"], obs["t_v_s"])
        skew = abs(obs["t_i_s"] + m["current_clock_offset_s"] - obs["t_v_s"])
        row = {"run": run, "split": split, **obs, "line": reader.line_num, "skew_s": skew,
               "effective_current_error_A": m["current_error_A"] + m["slew_A_per_s"] * skew,
               "drop_V": obs["ocv_V"] - obs["v_terminal_V"], "excluded": None}
        if not all(math.isfinite(row[key]) for key in ("skew_s", "effective_current_error_A", "drop_V")):
            raise InputValidationError("정합 후 수치 범위를 초과했습니다", field=line)
        if skew > m["max_skew_s"]:
            row["excluded"] = "CLOCK_SKEW"
        rows.append(row)
    # A different run label on an exact copy of a calibration acquisition is
    # insufficient holdout evidence. One repeated operating point in a new
    # sequence is allowed.
    sequences = {}
    for row in rows:
        sequences.setdefault(row["run"], []).append(row)
    def signature(seq):
        t0 = seq[0]["t_i_s"]
        return tuple((s["t_i_s"] - t0, s["t_v_s"] - t0, s["i_dc_A"], s["ocv_V"],
                      s["v_terminal_V"]) for s in seq)
    training = {signature(seq) for seq in sequences.values() if seq[0]["split"] == "fit"}
    for seq in sequences.values():
        if seq[0]["split"] == "holdout" and signature(seq) in training:
            for row in seq:
                row["excluded"] = "DUPLICATE_ACQUISITION"
    return rows


def _test_card(m):
    """Differencing the voltage drops at two settled currents cancels the common offset."""
    card = {"kind": "two_current_contrast", "conditions": m["conditions"], "sensors": m["sensors"],
            "clock": m["clock"], "max_skew_s": m["max_skew_s"], "resources": m["resources"],
            "quantity": "Δ(OCV − 인버터 DC 단자 전압) [V]", "current_sign": "팩 방전 방향이 양수 [A]",
            "action": "별도 run에서 두 전류 평탄 구간을 기록하고 holdout으로 추가해 다시 계산하세요."}
    levels, candidates = sorted(set(m["test_levels_A"])), m["candidate_R_ohm"]
    if len(levels) < 2 or len(candidates) != 2:
        return {**card, "status": "NEEDS_INPUT", "reason": "비교할 두 저항과 승인된 두 가지 이상의 시험 전류가 필요합니다."}
    lo, hi = levels[0], levels[-1]
    # For these two constant-R candidates only, |R1-R2| * (hi-lo) grows with current span.
    span = hi - lo
    ui = m["current_error_A"] + m["slew_A_per_s"] * m["max_skew_s"]
    intervals = []
    for resistance in candidates:
        dv = resistance * span
        error = 2 * (m["voltage_error_V"] + resistance * ui)
        intervals.append({"R_ohm": resistance, "delta_drop_V": dv, "band_V": [dv - error, dv + error]})
    separation = abs(candidates[0] - candidates[1]) * span
    disjoint = (intervals[0]["band_V"][1] < intervals[1]["band_V"][0] or
                intervals[1]["band_V"][1] < intervals[0]["band_V"][0])
    card.update({"status": "DISCRIMINATING" if disjoint else "OVERLAP", "levels_A": [lo, hi],
                 "predictions": intervals, "separation_V": separation,
                 "voltage_error_per_sample_must_be_below_V": max(0., (separation - 2 * sum(candidates) * ui) / 4),
                 "rule": "각 후보 구간 밖의 측정 차이는 해당 후보의 반례입니다. 구간이 겹치면 두 후보가 남을 수 있습니다."})
    limits = []
    for per_level, budget in (("minutes_per_level", "available_minutes"), ("cost_per_level", "budget")):
        resources = m["resources"]
        if budget in resources:
            if per_level not in resources:
                limits.append(f"{budget} 판단에 {per_level} 입력이 필요합니다.")
            elif 2 * resources[per_level] > resources[budget]:
                limits.append(f"두 구간에 {2 * resources[per_level]:g}이 필요하여 {budget} 한계를 넘습니다.")
    if limits:
        card.update({"status": "RESOURCE_LIMIT", "resource_gaps": limits,
                     "action": "비교 시험 전에 시간·비용 제약을 해소하거나 측정 조건을 수정하세요."})
    elif not disjoint:
        card["action"] = "현 장비의 오차 구간이 겹칩니다. 표기된 필요 분해능과 허용 가능한 시험 전류를 재검토하세요."
    return card


def _fit(rows, m):
    """Project all bounded-error measurement strips onto R >= 0.

    A point can satisfy row i when drop_i is in
    [b + R(I_i-uI_i) - uV, b + R(I_i+uI_i) + uV]. A fit exists exactly
    when all rows' strips intersect. The offset is freely signed.
    """
    if len(rows) < 2:
        return None, "서로 다른 전류의 유효 보정 관측이 두 개 이상 필요합니다."
    i = np.array([r["i_dc_A"] for r in rows])
    d = np.array([r["drop_V"] for r in rows])
    u = np.array([r["effective_current_error_A"] for r in rows])
    if np.max(i - u) <= np.min(i + u):
        return None, "보정 전류 오차 범위가 공통 전류를 포함해 저항과 채널 편차를 분리할 수 없습니다."
    uv = m["voltage_error_V"]
    ones = np.ones_like(i)
    a = np.vstack((np.column_stack((i - u, ones)), np.column_stack((-i - u, -ones))))
    rhs = np.concatenate((d + uv, -d + uv))
    limits = []
    with progress.span(2, "저항의 측정 가능 범위") as steps:
        for objective in ([1, 0], [-1, 0]):
            steps.step()
            solution = linprog(objective, A_ub=a, b_ub=rhs, bounds=[(0, None), (None, None)], method="highs")
            if solution.status == 2:
                return None, "선언한 오차 안에서 모든 보정 관측을 설명하는 수동 저항과 공통 편차가 없습니다."
            if not solution.success:
                return None, "측정 범위에서 저항 구간의 유한한 양 끝을 구하지 못했습니다."
            limits.append(float(solution.x[0]))
    # The least-squares centre is for plotting; the projected interval is retained separately.
    centered = i - i.mean()
    nominal = float(centered @ (d - d.mean()) / (centered @ centered))
    r = min(max(nominal, limits[0]), limits[1])
    b_lo, b_hi = np.max(d - uv - r * (i + u)), np.min(d + uv - r * (i - u))
    roundoff = 64 * np.finfo(float).eps * max(max(abs(x["ocv_V"]) for x in rows), max(abs(d)), 1.)
    if not np.all(np.isfinite([r, b_lo, b_hi, *limits])) or b_lo > b_hi + roundoff:
        return None, "유한한 물리 해 또는 오차 구간의 교집합을 수치적으로 확인하지 못했습니다."
    b = min(max(float(np.mean(d - r * i)), b_lo), b_hi)
    return {"R_eq_ohm": r, "R_interval_ohm": limits, "channel_offset_V": float(b),
            "offset_meaning": "OCV와 단자 전압의 공통 차동 편차. 센서별 편차와 OCV 기준 오류는 별도로 식별되지 않습니다.",
            "fit_runs": sorted({row["run"] for row in rows}), "n_fit": len(rows)}, None


def _support(fit):
    """Convex hull of the sampled (current, OCV) in scaled coordinates, including a single OCV plane."""
    xy = np.unique(np.array([(s["i_dc_A"], s["ocv_V"]) for s in fit]), axis=0)
    base = xy[0]
    span = np.ptp(xy, axis=0)
    scale = np.where(span > 0, span, 1.)
    z = (xy - base) / scale
    eps = 64 * np.finfo(float).eps
    direction = z[np.argmax(np.linalg.norm(z, axis=1))]
    direction = direction / np.linalg.norm(direction)
    normal = np.array([-direction[1], direction[0]])
    if np.max(abs(z @ normal)) <= eps:
        projection = z @ direction
        lo, hi = min(projection), max(projection)
        def inside(point):
            p = (point - base) / scale
            return abs(p @ normal) <= eps and lo - eps <= p @ direction <= hi + eps
    else:
        equations = ConvexHull(z).equations
        def inside(point):
            p = (point - base) / scale
            return np.all(equations[:, :2] @ p + equations[:, 2] <= eps)
    domain = {"current_A": [float(np.min(xy[:, 0])), float(np.max(xy[:, 0]))],
              "ocv_V": [float(np.min(xy[:, 1])), float(np.max(xy[:, 1]))],
              "method": "전류·OCV 보정점의 볼록껍질 및 선언한 정상상태·센서 조건"}
    return inside, domain


def _candidate_check(rows, m):
    """Independent holdout with an unknown common offset: disjoint offset intervals refute a candidate."""
    comparisons = []
    selected = [s for s in rows if s["split"] == "holdout" and s["excluded"] is None]
    for r in m["candidate_R_ohm"]:
        entry = {"R_ohm": r, "status": "UNTESTED"}
        if len({s["i_dc_A"] for s in selected}) >= 2:
            offset = [s["drop_V"] - r * s["i_dc_A"] for s in selected]
            allowance = [m["voltage_error_V"] + r * s["effective_current_error_A"] +
                         _voltage_roundoff(s, r) for s in selected]
            lo = max(range(len(selected)), key=lambda j: offset[j] - allowance[j])
            hi = min(range(len(selected)), key=lambda j: offset[j] + allowance[j])
            overlap = [offset[lo] - allowance[lo], offset[hi] + allowance[hi]]
            entry.update({"status": "COMPATIBLE_WITH_SAMPLES" if overlap[0] <= overlap[1] else "REFUTED",
                          "offset_lower_V": overlap[0], "offset_upper_V": overlap[1],
                          "limiting_csv_lines": [selected[lo]["line"], selected[hi]["line"]]})
        comparisons.append(entry)
    return comparisons


def _voltage_roundoff(row, r):
    # OCV - terminal, R*I, subtraction of the fitted offset, and a final difference.
    # Guard six binary64 operations on the port voltage scale. Keep it distinct from instrument uncertainty.
    scale = max(abs(row["ocv_V"]), abs(row["v_terminal_V"]), abs(r * row["i_dc_A"]))
    return 8 * math.ulp(scale)


def _metrics(rows, m):
    selected = [s for s in rows if s["split"] == "holdout" and s["excluded"] is None]
    excluded = [s["line"] for s in rows if s["excluded"] is not None]
    out = {"runs": sorted({s["run"] for s in selected}), "n": len(selected), "excluded_csv_lines": excluded,
           "acceptance_V": m["acceptance_V"], "scope": "별도 run의 관측점에서 보정 모델의 단자전압 오차 한계"}
    if not selected:
        return {**out, "status": "UNKNOWN", "reason": "보정 영역과 시각 조건 안에 독립 검증점이 없습니다."}
    for prefix in ("baseline", "offset_only", "calibrated"):
        residuals = [s[f"{prefix}_residual_V"] for s in selected]
        out[prefix] = {"mean_residual_V": float(np.mean(residuals)), "rmse_V": math.hypot(*residuals) / math.sqrt(len(selected)),
                       "max_abs_V": max(abs(x) for x in residuals)}
    # The fitted channel offset is fixed before holdout. One definite violation is sufficient.
    fail = max(selected, key=lambda s: s["absolute_error_interval_V"][0])
    worst = max(selected, key=lambda s: s["absolute_error_interval_V"][1])
    if fail["absolute_error_interval_V"][0] > m["acceptance_V"]:
        status, reason = "FAIL", f"검증 CSV {fail['line']}행은 계측 오차를 감안해도 허용 오차를 초과합니다."
    elif excluded or worst["absolute_error_interval_V"][1] > m["acceptance_V"]:
        status, reason = "UNKNOWN", "제외된 관측 또는 허용 오차와 겹치는 계측 오차가 남아 있습니다."
    else:
        status, reason = "PASS", "모든 독립 검증점의 오차 상한이 입력한 허용 오차 이내입니다."
    out.update({"status": status, "reason": reason, "worst_upper_error_V": worst["absolute_error_interval_V"][1],
                "worst_csv_line": worst["line"], "violation_csv_line": fail["line"] if status == "FAIL" else None})
    out["regions"] = {}
    for name, sign in (("charge", -1), ("idle", 0), ("discharge", 1)):
        region = [s for s in selected if np.sign(s["i_dc_A"]) == sign]
        out["regions"][name] = {"n": len(region), "max_abs_V": max((abs(s["calibrated_residual_V"]) for s in region),
                                                                   default=None)}
    return out


def run_correlation(request: dict) -> dict:
    """Evaluate one source calibration. The request, including the CSV, can be serialized for replay."""
    m = _input(request)
    text = request.get("csv_text")
    rows = _read_rows(text, m)
    fit = [s for s in rows if s["split"] == "fit" and s["excluded"] is None]
    param, reason = _fit(fit, m)
    result = {"schema": SCHEMA, "source": m["source"], "origin": m["origin"], "conditions": m["conditions"],
              "csv_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "rows": rows, "parameter": param,
              "qualification": "제출된 별도 run의 정적 DC 전원 모델 상관", "source_model": None,
              "next_test": _test_card(m), "settings": m, "domain": None, "candidate_checks": []}
    if param is None:
        result["holdout"] = {"status": "UNKNOWN", "n": 0, "reason": reason}
        # Two specified physical hypotheses can still be separated by a scheduled test
        # when no calibrated model exists yet. Use only the user's designated setpoints.
        prescribed = set(m["test_levels_A"])
        if len(prescribed) >= 2:
            result["candidate_checks"] = _candidate_check([s for s in rows if s["i_dc_A"] in prescribed], m)
    else:
        try:
            inside, result["domain"] = _support(fit)
        except QhullError:
            result["holdout"] = {"status": "UNKNOWN", "n": 0, "reason": "보정점의 전류·전압 적용 경계를 확인할 수 없습니다."}
        else:
            r, b = param["R_eq_ohm"], param["channel_offset_V"]
            baseline_offset = math.fsum(s["drop_V"] - m["baseline_R_ohm"] * s["i_dc_A"] for s in fit) / len(fit)
            param["offset_at_baseline_R_V"] = baseline_offset
            for s in rows:
                if s["split"] == "holdout" and s["excluded"] is None and not inside(np.array([s["i_dc_A"], s["ocv_V"]])):
                    s["excluded"] = "OUTSIDE_FIT_DOMAIN"
                if s["excluded"] is not None:
                    continue
                s["baseline_terminal_V"] = s["ocv_V"] - m["baseline_R_ohm"] * s["i_dc_A"]
                s["offset_only_terminal_V"] = s["baseline_terminal_V"] - baseline_offset
                s["physical_terminal_V"] = s["ocv_V"] - r * s["i_dc_A"]
                s["calibrated_terminal_V"] = s["physical_terminal_V"] - b
                for label in ("baseline", "offset_only", "calibrated"):
                    s[f"{label}_residual_V"] = s["v_terminal_V"] - s[f"{label}_terminal_V"]
                abs_res = abs(s["calibrated_residual_V"])
                s["numerical_roundoff_V"] = _voltage_roundoff(s, r)
                allowance = m["voltage_error_V"] + r * s["effective_current_error_A"] + s["numerical_roundoff_V"]
                s["absolute_error_interval_V"] = [max(0., abs_res - allowance), abs_res + allowance]
            result["candidate_checks"] = _candidate_check(rows, m)
            result["holdout"] = _metrics(rows, m)
    h = result["holdout"]
    result["status"] = h["status"]
    result["summary"] = f"{h['status']} · {h['reason']}"
    eliminations = [x for x in result["candidate_checks"] if x["status"] == "REFUTED"]
    card = result["next_test"]
    card["remaining_R_ohm"] = [x["R_ohm"] for x in result["candidate_checks"] if x["status"] != "REFUTED"]
    if not result["candidate_checks"]:
        card["remaining_R_ohm"] = list(m["candidate_R_ohm"])
    card["decision_state"] = "OPEN"
    if eliminations and len(card["remaining_R_ohm"]) == 1:
        card.update({"decision_state": "DISTINGUISHED_ON_HOLDOUT",
                     "action": "현재 검증점에서 두 후보를 구분했습니다. 출처·운전 조건이 바뀌면 새 run으로 확인하세요."})
    elif eliminations and not card["remaining_R_ohm"]:
        card.update({"decision_state": "BOTH_REFUTED",
                     "action": "독립 관측이 두 후보를 모두 반증합니다. 계측 조건과 정상상태 전원 모델을 다시 검토하세요."})
    # The existing source reader supports rectangular validity only. At one OCV the sampled hull is an interval.
    observed = [s["i_dc_A"] for s in rows if s["split"] == "holdout" and s["excluded"] is None]
    if h["status"] == "PASS" and len(set(observed)) >= 2 and result["domain"]["ocv_V"][0] == result["domain"]["ocv_V"][1]:
        basis = (f"{m['origin']} | {m['source']} | {m['conditions']} | R interval {param['R_interval_ohm']} ohm | "
                 f"{result['csv_sha256']}")
        src = TheveninSource(param["R_eq_ohm"], basis, [min(observed), max(observed)], result["domain"]["ocv_V"],
                             label="정상상태 전원 모델의 공칭 추정값")
        result["source_model"] = {**src.describe(), "valid_current_A": list(src.valid_current_A),
                                  "valid_ocv_V": list(src.valid_ocv_V)}
    return result
