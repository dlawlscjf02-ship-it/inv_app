"""Compare alternative assemblies under the same finite output-shaft duty and independent measurements."""
from __future__ import annotations

import copy
import math

from .. import progress
from ..errors import InputValidationError
from ..identity import content_sha256
from ..project import Project
from .inverse_design import example as inverse_example
from .supplier_offer import OUTPUT_PORT

SCHEMA = "twb-duty-envelope/1"
CONDITION = ("speed_rpm", "torque_Nm", "dc_V", "coolant_C", "oil_C", "rest_s", "cycles", "initial")
CATEGORIES = ("gained", "lost", "common_pass", "common_fail", "undetermined")
MAX_DESIGNS = 8
MAX_PROFILES = 64
MAX_QUERIES = 128
MAX_DURATIONS = 128
MAX_EVALUATIONS = 4096
MAX_CYCLE_STEPS = 300_000
MAX_PROPOSALS = 5


def example(project=None):
    """A repeated 900 N·m output duty separates cooling changes from a current cap that reduces service torque."""
    from .duty_evidence import example_acceptance
    from .duty_workflow import catalog_design
    catalog = inverse_example(project)

    def assembly(name, cooling, cap=None):
        return catalog_design(catalog, f"M140 / I280 / G9 / {cooling}", label=name, current_limit_A=cap)

    single = {"id": "단회", "speed_rpm": 250., "torque_Nm": 900., "dc_V": 600., "coolant_C": 65.,
              "oil_C": 65., "rest_s": 0., "cycles": 1, "initial": {"kind": "equilibrium"}}
    repeated = {**single, "id": "6회 반복", "rest_s": 5., "cycles": 6}
    regen = {**single, "id": "회생 3회", "speed_rpm": 500., "torque_Nm": -300., "rest_s": 5., "cycles": 3}
    return {"schema": SCHEMA, "baseline_id": "C140",
            "designs": [assembly("C140", "C140"), assembly("C30", "C30"), assembly("C30 · 155 A", "C30", 155.)],
            "profiles": [single, repeated, regen], "durations_s": [2., 10., 30., 45.], "resolution_s": 2.,
            "queries": [{**repeated, "id": "고객 요구 · 35초 반복", "load_s": 35.}],
            "acceptance": example_acceptance(OUTPUT_PORT), "evidence": {"captures": []}}


def _require(ok, field, msg):
    if not ok:
        raise InputValidationError(msg, field=field)


def _object(raw, fields, label):
    _require(isinstance(raw, dict), label, "객체를 입력하세요.")
    extra = set(raw) - set(fields)
    _require(not extra, label, f"지원하지 않는 입력 필드 {sorted(map(str, extra))}")


def _number(value, label):
    try:
        ok = type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        ok = False
    _require(ok, label, "유한한 수치가 필요합니다.")
    return float(value)


def _named_rows(raw, limit, label, *, minimum=1):
    _require(isinstance(raw, list) and minimum <= len(raw) <= limit, label,
             f"{minimum}~{limit}개의 행을 입력하세요.")
    ids = set()
    for row in raw:
        name = row.get("id") if isinstance(row, dict) else None
        _require(isinstance(name, str) and name.strip() and name not in ids, label, "고유한 ID를 입력하세요.")
        ids.add(name)
    return raw


def _condition(raw, query=False):
    fields = (*CONDITION, "id", "load_s") if query else (*CONDITION, "id")
    _object(raw, fields, "queries" if query else "profiles")
    c = {k: copy.deepcopy(raw.get(k)) for k in CONDITION}
    for k in CONDITION:
        if c[k] is None or k == "initial":
            continue
        c[k] = _number(c[k], k)
        if k in ("coolant_C", "oil_C"):
            _require(c[k] >= -273.15, k, "절대영도보다 낮은 온도를 입력할 수 없습니다.")
        if k == "dc_V":
            _require(c[k] > 0, k, "양의 단자전압이 필요합니다.")
        if k == "rest_s":
            _require(c[k] >= 0, k, "휴지 시간은 0 이상이어야 합니다.")
        if k == "cycles":
            _require(c[k].is_integer() and 1 <= c[k] <= 500, k, "1~500 범위의 정수 반복 횟수가 필요합니다.")
            c[k] = int(c[k])
    if query:
        c["load_s"] = _number(raw.get("load_s"), "queries.load_s")
        _require(c["load_s"] > 0, "queries.load_s", "실제로 토크를 전달할 양의 부하 시간이 필요합니다.")
    return c


def _axis(body, maximum):
    values = body.get("durations_s")
    _require(isinstance(values, list) and 1 <= len(values) <= MAX_DURATIONS, "durations_s",
             f"1~{MAX_DURATIONS}개의 부하 시간을 입력하세요.")
    durations = sorted(_number(v, "durations_s") for v in values)
    _require(durations[0] > 0 and len(set(durations)) == len(durations), "durations_s",
             "서로 다른 양의 부하 시간을 입력하세요.")
    resolution = _number(body.get("resolution_s"), "resolution_s")
    _require(resolution > 0, "resolution_s", "경계 탐색의 양의 시간 간격을 지정하세요.")
    samples = [durations[0]]
    for low, high in zip(durations, durations[1:]):
        ratio = (high - low) / resolution
        _require(math.isfinite(ratio) and ratio <= maximum, "resolution_s",
                 "탐색 예산을 초과합니다. 해상도나 운전 범위를 조정하세요.")
        n = max(1, math.ceil(ratio))
        _require(len(samples) + n <= maximum, "resolution_s", "설계·운전점 수와 시간 해상도가 유한 탐색 예산을 넘습니다.")
        for i in range(1, n):
            value = low + (high - low) * (i / n)
            _require(samples[-1] < value < high, "resolution_s", "시간 해상도가 수치로 구분할 수 있는 간격보다 작습니다.")
            samples.append(value)
        samples.append(high)
    return durations, samples, resolution


def _design_info(design, kernel, project):
    catalog_origin = design.get("catalog", {}).get("origin")
    default_origin = catalog_origin if catalog_origin == project.origin else "mixed"
    return {"id": design["id"], "design_key": kernel.design_key, "origin": getattr(kernel, "origin", default_origin),
            "catalog_origin": catalog_origin,
            "port": OUTPUT_PORT,
            "identity": {"assembly_revision": design.get("revision"), "control_revision": (design.get("control") or {}).get("revision")}}


def _cell_status(a, b):
    if a not in ("PASS", "FAIL") or b not in ("PASS", "FAIL"):
        return "undetermined"
    if a == b:
        return "common_pass" if a == "PASS" else "common_fail"
    return "gained" if b == "PASS" else "lost"


def _comparison(rows, base):
    b = next(r for r in rows if r["design_id"] == base)
    return [{"design_id": r["design_id"], "baseline_id": base, "category": _cell_status(b["status"], r["status"]),
             "baseline_status": b["status"], "candidate_status": r["status"], "baseline_limiter": b["limiter"],
             "candidate_limiter": r["limiter"]} for r in rows if r["design_id"] != base]


def _boundary(series, resolution, field):
    """One source at a time. A model limit and a measured witness can identify different constraints."""
    passes = [s["load_s"] for s in series if s[field] == "PASS"]
    failures = [s["load_s"] for s in series if s[field] == "FAIL"]
    unknown = [s["load_s"] for s in series if s[field] == "UNKNOWN"]
    transitions = []
    for lo, hi in zip(series, series[1:]):
        if {lo[field], hi[field]} == {"PASS", "FAIL"}:
            t = {"low_s": lo["load_s"], "high_s": hi["load_s"], "low_status": lo[field], "high_status": hi[field]}
            if field == "status":
                t.update(low_limiter=lo["limiter"], high_limiter=hi["limiter"])
            else:
                refs = "observed_witness_ids" if field == "observed_status" else "physical_witness_ids"
                t.update(low_ids=lo[refs], high_ids=hi[refs])
            transitions.append(t)
    if unknown:
        state = "UNRESOLVED"
    elif transitions:
        state = "BRACKETED"
    elif passes:
        state = "OPEN_ABOVE"
    else:
        state = "NO_SAMPLED_PASS"
    return {"status": state, "min_s": series[0]["load_s"], "max_s": series[-1]["load_s"], "resolution_s": resolution,
            "longest_sampled_pass_s": max(passes, default=None), "first_sampled_fail_s": min(failures, default=None),
            "transitions": transitions, "unknown_s": unknown}


def _sample(hold, row, sources):
    """Keep verdict-specific original-record references without copying the acquisition into every boundary sample."""
    e = row["evidence"]
    physical_ids = (e["validated_ids"] if e["status"] == "PASS" else e["failed_ids"] if e["status"] == "FAIL" else [])
    observed = e["observed_status"]
    observed_ids = [r["id"] for r in e["records"] if observed != "UNKNOWN" and r["matched"] and r["status"] == observed]
    return {"load_s": hold, "status": row["status"], "limiter": row["limiter"], "sources": sources,
            "observed_status": observed, "physical_status": e["status"], "matched_ids": e["matched_ids"],
            "observed_witness_ids": observed_ids, "physical_witness_ids": physical_ids,
            "model_observation_conflict": e["model_observation_conflict"], "model_conflict": e["model_conflict"]}


def _new_acquisition(row):
    verdict = row["evidence"]
    if verdict["status"] in ("PASS", "FAIL") or verdict.get("conflict"):
        return None
    matched = [r for r in verdict.get("records", []) if r.get("matched")]
    synthetic = row.get("catalog_origin", row.get("origin")) == "synthetic"
    if synthetic and any(r.get("status") == "FAIL" or (r.get("complete") and r.get("status") == "PASS") for r in matched):
        return None
    changes = []
    for record in matched:
        if not synthetic and (record.get("origin") == "synthetic" or record.get("role") == "calibration"):
            changes.append("이전 합성·보정 자료와 다른 독립 실물 검증 run을 취득하세요.")
        elif not record.get("complete") and record.get("covered_s", 0) > 0:
            changes.append(f"기존 자료와 일치하는 이력은 {record['covered_s']:g} s입니다. 같은 초기 상태에서 요구한 마지막 부하·휴지까지 끊김 없이 계측하세요.")
            changes.extend(record.get("issues", [])[:1])
        elif record.get("issues"):
            changes.append("이전 기록의 관측 공백을 수정하세요. " + " · ".join(record["issues"][:2]))
        elif not record.get("complete"):
            changes.append("이전 기록이 끝난 뒤의 부하와 최종 휴지까지 연속 계측하세요.")
        elif not record.get("qualified_acquisition"):
            changes.append("기존 파형의 시험품·교정·개정 근거를 보완하거나 이를 확인할 독립 시험을 수행하세요.")
    if verdict.get("unmeasured_limits"):
        changes.append("미관측 관리 노드에 계측 채널을 추가하세요. " + ", ".join(verdict["unmeasured_limits"]))
    return {"design_id": row["design_id"], "design_key": row["design_key"],
            "target": "synthetic_validation" if synthetic else "independent_bench_validation",
            "previous_capture_ids": [r["id"] for r in matched], "required_changes": list(dict.fromkeys(changes))}


def _proposal(condition, rows, query_ids, acceptance):
    """Recommend an acquisition only when it has a named decision criterion and an untested physical setup."""
    if any(condition.get(k) is None for k in (*CONDITION, "load_s")):
        return None
    unique = {}
    for row in rows:
        unique.setdefault(row["design_key"], row)
    group = list(unique.values())
    # A source/model contradiction on an already covered setup needs investigation, not a duplicate bench run.
    targets = [(r, _new_acquisition(r)) for r in group]
    pending = [r for r, acquisition in targets if acquisition is not None]
    if not pending:
        return None
    statuses = {r["status"] for r in group}
    split = {"PASS", "FAIL"} <= statuses
    predictions = []
    for r in group:
        m = r["metrics"]
        peaks = {k: m[k] for k in ("winding_peak_C", "junction_peak_C", "magnet_peak_C", "min_thermal_margin_K",
                                     "current_peak_A", "control_limit_A_peak", "delivered_torque_Nm") if m.get(k) is not None}
        limit_check = next((x for x in r["checks"] if x["id"] == r["limiter"]), {})
        cause = {k: limit_check[k] for k in ("id", "actual", "limit", "unit", "margin", "time_s", "cycle", "phase")
                 if limit_check.get(k) is not None}
        e = r["evidence"]
        predictions.append({"design_id": r["design_id"], "design_key": r["design_key"], "model_status": r["status"],
                            "observed_status": e["observed_status"], "physical_status": e["status"],
                            "matched_ids": e["matched_ids"], "model_observation_conflict": e["model_observation_conflict"],
                            "model_conflict": e["model_conflict"],
                            "limiter": r["limiter"], "limiting_check": cause, "metrics": peaks, "limits": r["limits"]})
    margins = [abs(r["metrics"]["min_thermal_margin_K"]) for r in pending
               if r["metrics"].get("min_thermal_margin_K") is not None]
    has_limit = any(any(x is not None for x in r["limits"].values()) for r in pending)
    # A model lacking even a decision limit cannot specify what empirical result would change this decision.
    if not split and not (margins and has_limit):
        return None
    ids = [r["design_id"] for r in pending]
    acquisitions = [a for _, a in targets if a is not None]
    physical = sorted(({k: v for k, v in a.items() if k != "design_id"} for a in acquisitions), key=lambda a: a["design_key"])
    key = content_sha256({"condition": condition, "acquisitions": physical, "acceptance": acceptance})
    if split:
        reason = "동일 출력축 운전에서 설계별 충족·위반 예측이 갈립니다."
    elif "UNKNOWN" in statuses:
        reason = "미확정 제한 원인을 모델만으로 닫을 수 없습니다. 같은 부하 이력에서 정격온도와 실제 출력축 응답을 확인합니다."
    else:
        reason = "계산된 열 여유가 작은 미시험 조건에서 실제 허용온도와 토크 추종을 대조합니다."
    title = f"{condition['speed_rpm']:g} rpm · {condition['torque_Nm']:g} N·m · {condition['load_s']:g} s × {condition['cycles']}"
    return {"id": key, "title": title, "condition": copy.deepcopy(condition), "design_ids": ids, "query_ids": list(query_ids),
            "port": OUTPUT_PORT, "measure": "감속기 출력축 토크·속도, DC 단자전압, 냉각수·유온, 권선·접합 온도의 전 주기 파형",
            "decision_rule": f"출력축 {condition['torque_Nm']:g} N·m 부하 {condition['load_s']:g} s, 영토크 휴지 "
                             f"{condition['rest_s']:g} s를 {condition['cycles']}회 적용한 뒤 실측 토크 추종과 각 정격온도의 오차 포함 "
                             "상·하한을 대조합니다. 관측 위반은 해당 설계의 이 조건을 제외합니다.",
            "required_duration_s": (condition["load_s"] + condition["rest_s"]) * condition["cycles"],
            "acceptance": copy.deepcopy(acceptance),
            "acquisitions": acquisitions,
            "qualification": "실물 판단에는 시험품·제어 개정, 승인된 추종 허용대와 계측 채널의 교정 근거가 필요합니다.",
            "predictions": predictions, "reason": reason, "remaining_min_margin_K": min(margins, default=None),
            "kind": "opposite_model_verdicts" if split else "verify_temperature_margin"}


def evaluate(body, project=None, *, parent=None, version_proof=None):
    from . import duty_evidence, duty_physics

    _object(body, ("schema", "designs", "profiles", "durations_s", "resolution_s", "queries", "evidence",
                   "acceptance", "baseline_id", "source_rfq", "repair_policy", "test_planning"), "duty_envelope")
    _require(body.get("schema") == SCHEMA, "schema", f"{SCHEMA} 형식이 필요합니다.")
    _require(isinstance(project, Project) and project.has("dc_source"), "project.dc_source", "활성 프로젝트의 실제 DC 전원 자료가 필요합니다.")
    designs = _named_rows(body.get("designs"), MAX_DESIGNS, "designs", minimum=2)
    profiles = _named_rows(body.get("profiles"), MAX_PROFILES, "profiles")
    queries = _named_rows(body.get("queries", []), MAX_QUERIES, "queries", minimum=0)
    baseline = body.get("baseline_id", designs[0]["id"])
    _require(baseline in [d["id"] for d in designs], "baseline_id", "비교 기준 설계를 지정하세요.")
    normalized = {p["id"]: _condition(p) for p in profiles}
    direct = {p["id"]: _condition(p, query=True) for p in queries}
    available = (MAX_EVALUATIONS // len(designs) - len(queries)) // len(profiles)
    _require(available >= 1, "duty_envelope", "설계·운전점·질의 조합이 평가 예산을 넘습니다.")
    durations, holds, resolution = _axis(body, available)
    evidence = duty_evidence.prepare_evidence(body.get("evidence", {"captures": []}))
    accept = body.get("acceptance")
    _require(accept is None or isinstance(accept, dict), "acceptance", "추종 허용대와 근거를 객체로 입력하세요.")
    _require("source_rfq" not in body or isinstance(body["source_rfq"], dict), "source_rfq", "원본 요구 연결을 객체로 입력하세요.")
    kernels, metadata = {}, []
    for d in designs:
        k = duty_physics.prepare(project, d)
        if version_proof is not None:
            k.version_proof = version_proof
        metadata.append(_design_info(d, k, project))
        kernels.setdefault(k.design_key, k)
    # The archive may suggest a new *duration*, never its disposition. Every alternative at that duration
    # is evaluated with the current schedule, input sources and acceptance limits. A different history or
    # specimen cannot introduce new boundary times, and existing evidence cannot widen the exploration range.
    registered, schedules = {}, {}
    for label, base in normalized.items():
        durations_from_records = set()
        for info in metadata:
            candidates = duty_evidence.candidate_holds(evidence, info["design_key"], base, identity=info["identity"], port=info["port"])
            durations_from_records.update(t for t in candidates if holds[0] <= t <= holds[-1])
        registered[label] = durations_from_records
        schedules[label] = sorted(set(holds) | durations_from_records)
    total = sum(map(len, schedules.values())) + len(queries)
    _require(total * len(designs) <= MAX_EVALUATIONS, "evidence", "시험 기록의 지속시간을 포함한 설계·운전점 수가 탐색 예산을 넘습니다. 범위를 나누세요.")
    cycle_work = sum(len(schedules[label]) * (base.get("cycles") or 1) for label, base in normalized.items())
    cycle_work += sum(c.get("cycles") or 1 for c in direct.values())
    _require(len(designs) * cycle_work <= MAX_CYCLE_STEPS, "cycles", "전체 후보의 반복 주기가 실행 예산을 넘습니다. 범위를 나누세요.")
    # The immutable model and assessment are cached only within this evaluation; new source or raw capture starts
    # a new cache. Two display names of the same assembly share physics and keep their own presentation rows.
    physics, assessments = {}, {}
    hits = 0
    visible = set(durations)
    displays, exact = [], []
    by_condition = {}

    def result(info, c, token):
        nonlocal hits
        key = info["design_key"]
        kernel = kernels[key]
        slot = key, token
        if slot in physics:
            hits += 1
        else:
            physics[slot] = kernel.evaluate(c)
        p = physics[slot]
        if slot not in assessments:
            extra = kernel.evidence_condition(c)
            thermal_limits = extra.get("temperature_limits_C") or {
                "winding_C": extra.get("winding_limit_C"), "junction_C": extra.get("junction_limit_C")}
            evidence_origin = "synthetic" if info["catalog_origin"] == "synthetic" else info["origin"]
            assessments[slot] = thermal_limits, duty_evidence.assess(
                evidence, key, c, model_status=p["status"], limits=thermal_limits, design_origin=evidence_origin,
                acceptance=accept, identity=info["identity"], compact=True)
        bound, bench = assessments[slot]
        return {**p, "design_id": info["id"], "design_key": key, "origin": info["origin"],
                "catalog_origin": info["catalog_origin"], "limits": bound, "evidence": bench}

    def point(c):
        token = content_sha256(c)
        rows = [result(info, c, token) for info in metadata]
        return token, rows

    with progress.span(total, "반복 부하 운전영역") as steps:
        for label, base in normalized.items():
            for hold in schedules[label]:
                steps.step(f"{label} · {hold:g} s")
                c = {**base, "load_s": hold}
                token, rows = point(c)
                if hold in visible:
                    displays.append({"profile_id": label, "load_s": hold, "condition": c,
                                     "results": rows, "comparisons": _comparison(rows, baseline)})
                by_condition.setdefault(token, (c, rows, []))
        for label, c in direct.items():
            steps.step(f"질의 {label} · {c['load_s']:g} s")
            token, rows = point(c)
            exact.append({"id": label, "condition": c, "results": rows, "comparisons": _comparison(rows, baseline)})
            by_condition.setdefault(token, (c, rows, []))[2].append(label)
    # A customer's measured-duration request is also a newly evaluated sample. Use it to narrow the profile's
    # boundary when inside the declared range, including when it reveals re-entry between regular mesh points.
    # Hashing only matching profiles prevents importing a result with another rest, starting state, or cycle count.
    samples = {}
    for c, rows, query_ids in by_condition.values():
        if holds[0] <= c["load_s"] <= holds[-1]:
            setup = content_sha256({k: c[k] for k in CONDITION})
            samples.setdefault(setup, {})[c["load_s"]] = (rows, query_ids)
    boundaries, sample_counts = [], {}
    for label, c in normalized.items():
        ordered = sorted(samples[content_sha256(c)].items())
        sample_counts[label] = len(ordered)
        series_by_design = {d["id"]: [] for d in designs}
        for hold, (rows, query_ids) in ordered:
            sources = []
            if hold in holds:
                sources.append("display_grid" if hold in visible else "boundary_mesh")
            if query_ids:
                sources.append("customer_query")
            if hold in registered[label]:
                sources.append("capture_duration")
            for row in rows:
                series_by_design[row["design_id"]].append(_sample(hold, row, sources))
        for design_id, series in series_by_design.items():
            observed = _boundary(series, resolution, "observed_status")
            observed["model_conflict_s"] = [s["load_s"] for s in series if s["model_observation_conflict"]]
            physical = _boundary(series, resolution, "physical_status")
            physical["model_conflict_s"] = [s["load_s"] for s in series if s["model_conflict"]]
            boundaries.append({"profile_id": label, "design_id": design_id, **_boundary(series, resolution, "status"),
                               "samples": series, "observed": observed, "physical": physical})
    summaries = []
    grid_unique = {content_sha256(cell["condition"]): cell for cell in displays}
    baseline_counts = dict.fromkeys(("PASS", "FAIL", "UNKNOWN"), 0)
    for cell in grid_unique.values():
        status = next(row["status"] for row in cell["results"] if row["design_id"] == baseline)
        baseline_counts[status] += 1
    for i in (d["id"] for d in designs if d["id"] != baseline):
        counts = dict.fromkeys(CATEGORIES, 0)
        for cell in grid_unique.values():
            category = next(r["category"] for r in cell["comparisons"] if r["design_id"] == i)
            counts[category] += 1
        summaries.append({"design_id": i, "baseline_id": baseline, "counts": counts})
    proposals = []
    for c, rows, source_queries in by_condition.values():
        trial = _proposal(c, rows, source_queries, accept)
        if trial:
            proposals.append(trial)

    def priority(t):
        return (t["kind"] != "opposite_model_verdicts", not bool(t["query_ids"]),
                math.inf if t["remaining_min_margin_K"] is None else t["remaining_min_margin_K"], t["id"])

    tests, distinct = [], set()
    for trial in sorted(proposals, key=priority):
        # Keep a distinct decision and operating profile; select the nearest-to-limit duration for equivalent trials.
        setup = {k: v for k, v in trial["condition"].items() if k != "load_s"}
        bucket = content_sha256([setup, trial["design_ids"], [(p["design_id"], p["model_status"], p["limiter"])
                                                           for p in trial["predictions"]]])
        if bucket in distinct:
            continue
        distinct.add(bucket)
        tests.append(trial)
        if len(tests) >= MAX_PROPOSALS:
            break
    from .duty_test_plan import build_plan, consolidate_comparisons, link_source_scope
    scope = ("감속기 출력축의 부호 있는 속도·토크와 지정한 DC 단자·냉각·유온 경계에서 통전 영토크 휴지를 포함한 "
             "유한 주기를 평가합니다. 각 표본에서 모델, 등록 기록, 적격 실측의 경계와 불일치를 표시합니다. "
             "획득·상실 수치는 서로 다른 표시 표본 수입니다. 점 사이와 탐색 범위 밖의 연속 운전능력은 추가 근거가 필요합니다.")
    action = (tests[0]["reason"] + " " + tests[0]["measure"] + "을 취득하세요." if tests else
              "미확정 셀의 제한 원인과 이미 취득한 시험의 개정·계측·포트 근거를 확인하세요.")
    conflict = next(((r, c) for c, rows, _ in by_condition.values() for r in rows
                     if r["evidence"].get("model_conflict") or r["evidence"].get("conflict")), None)
    if conflict:
        r, c = conflict
        action = f"{r['design_id']}의 {c['load_s']:g} s 조건에서 실측 근거가 충돌합니다. 원시 파형과 모델·시험품 개정을 대조하세요."
    else:
        observed_conflict = next(((r, c) for c, rows, _ in by_condition.values() for r in rows
                                  if r["evidence"]["model_observation_conflict"]), None)
        if observed_conflict:
            r, c = observed_conflict
            action = (f"{r['design_id']}의 {c['load_s']:g} s에서 모델과 등록 기록의 판정이 다릅니다. "
                      "모델 경계조건과 원시 파형을 대조하고 독립 실물 시험으로 확인하세요.")
    electric_caches = [kernel.electrical_cache_info() for kernel in kernels.values()]
    out = {"status": "COMPARED", "summary": f"후보 {len(designs)}개 · 표시한 운전 조건 {len(displays)}개 · 직접 질의 {len(exact)}개",
           "baseline_id": baseline, "scope": scope, "next_action": action, "designs": metadata, "cells": displays,
           "queries": exact, "boundaries": boundaries, "comparisons": summaries, "next_tests": tests,
           "model_comparison_runs": consolidate_comparisons(tests),
           "stats": {"physics_evaluations": len(physics), "physics_cache_hits": hits, "base_samples_per_profile": len(holds),
                     "boundary_samples_by_profile": sample_counts,
                     "electrical_cache_hits": sum(info["hits"] for info in electric_caches),
                     "electrical_cache_misses": sum(info["misses"] for info in electric_caches),
                     "baseline_status_counts": baseline_counts,
                     "unique_grid_conditions": len(grid_unique), "max_evaluations": MAX_EVALUATIONS,
                     "max_spacing_s": max((b-a for a, b in zip(holds, holds[1:])), default=0.)}}
    if "source_rfq" in body:
        out["source_rfq"] = copy.deepcopy(body["source_rfq"])
        if parent is not None:
            out["source_rfq"]["lines"] = parent["lines"]
    out["test_plan"] = build_plan(by_condition.values(), accept, designs=metadata,
                                  options=body.get("test_planning"), max_cards=MAX_PROPOSALS)
    from .duty_decision import build
    from .duty_workflow import model_rows, repair_source_check
    source_model = None
    if parent is not None:
        _require(content_sha256(project.sections["dc_source"]) == parent["dc_sha256"], "dc_source",
                 "원본 RFQ의 전원 개정으로 다시 연결해야 합니다.")
        source_model = {info["design_key"]: model_rows(parent, d) for d, info in zip(designs, metadata)}
    out["decision"] = build(out, source_model=source_model)
    link_source_scope(out["test_plan"], out["decision"]["scope"])
    if "repair_policy" in body:
        from . import duty_repair
        out["repairs"] = duty_repair.evaluate(body, project, body["repair_policy"],
                                              source_check=repair_source_check(parent, body))
    return out
