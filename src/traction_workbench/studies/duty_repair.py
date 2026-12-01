"""Replay authorized component and controller changes against the registered duties and source obligations."""

from __future__ import annotations

import copy
from decimal import Decimal

from .. import progress
from ..errors import InputValidationError
from ..identity import content_sha256
from ..project import Project
from . import duty_evidence, duty_physics
from .duty_envelope import (
    MAX_CYCLE_STEPS,
    MAX_DESIGNS,
    MAX_EVALUATIONS,
    MAX_QUERIES,
    _condition,
    _named_rows,
    _number,
    _object,
    _require,
)
from .supplier_offer import OUTPUT_PORT

MAX_SETTINGS = 512
ALGORITHM = "twb-duty-repair/1"
WITNESS = (
    "required_current_A",
    "current_peak_A",
    "hardware_current_limit_A_peak",
    "control_limit_A_peak",
    "voltage_margin_V",
    "winding_peak_C",
    "junction_peak_C",
    "magnet_peak_C",
    "min_thermal_margin_K",
    "delivered_torque_Nm",
    "peak_cycle",
    "peak_time_s",
    "total_time_s",
)
SCOPE = "명시된 고객 질의 전부에 대한 원본 물리 모델의 유한 계산. 각 탐색은 한 항목만 바꿉니다."
COMBINED_SCOPE = ("명시한 단일 변경과 허용한 냉각 부품별 이산 전류 설정을 같은 고객 요구에서 검산합니다. "
                  "시간 협의안은 원래 설계에서 별도로 계산합니다.")


def example(project=None):
    """Manufactured low/high requirements. Neither of the two original assemblies meets both."""
    from .duty_envelope import example as duty_example

    body = duty_example(project)
    hot, _, limited = body["designs"]
    body["designs"] = [hot, limited]
    direct = body["queries"][0]
    body["queries"].append({**copy.deepcopy(direct), "id": "고속 고객 요구", "speed_rpm": 1600.0, "torque_Nm": 110.0})
    body["repair_policy"] = {
        "design_id": limited["id"],
        "current_A_peak": {
            "min": 160.0,
            "max": 245.0,
            "step": 5.0,
            "basis": "합성 제어 캘리브레이션 허용 범위. 5 A 간격의 설정만 비교.",
        },
    }
    return body


def _grid(spec, name):
    _object(spec, ("min", "max", "step", "basis"), name)
    if "basis" in spec:
        _require(isinstance(spec["basis"], str) and spec["basis"].strip(), name, "변경 범위의 근거를 적으세요.")
    lo, hi, step = (Decimal(str(_number(spec.get(k), name + "." + k))) for k in ("min", "max", "step"))
    _require(0 <= lo <= hi and step > 0, name, "0 이상 허용 범위와 양의 설정 간격이 필요합니다.")
    _require(hi - lo < MAX_SETTINGS * step, name, f"한 변경에는 최대 {MAX_SETTINGS}개 설정을 지정할 수 있습니다.")
    values = [float(lo + i * step) for i in range(int((hi - lo) / step) + 1)]
    _require(len(set(values)) == len(values), name, "수치로 구별할 수 있는 설정 간격이 필요합니다.")
    return values


def _overall(states):
    if "FAIL" in states:
        return "FAIL"
    return "PASS" if states and all(s == "PASS" for s in states) else "UNKNOWN"


def _card(part, origin):
    return {**{k: part.get(k) for k in ("id", "revision", "source")}, "origin": part.get("origin", origin)}


def _read_case(kernel, design, queries, archive, acceptance, cache):
    rows = []
    identity = {
        "assembly_revision": design.get("revision"),
        "control_revision": design.get("control", {}).get("revision"),
    }
    for name, c in queries.items():
        key = (kernel.design_key, content_sha256(c))
        if key not in cache:
            p = kernel.evaluate(c)
            evidence = duty_evidence.assess(
                archive,
                kernel.design_key,
                c,
                model_status=p["status"],
                limits=kernel.limits,
                design_origin=kernel.origin,
                identity=identity,
                acceptance=acceptance,
                compact=True,
            )
            conflict = evidence["model_conflict"] or evidence["model_observation_conflict"] or evidence["conflict"]
            governing = next((v for v in p["checks"] if v["id"] == p["limiter"]), {})
            metrics = {k: p["metrics"][k] for k in WITNESS if p["metrics"].get(k) is not None}
            cache[key] = {
                "condition": c,
                "status": "UNKNOWN" if conflict else p["status"],
                "model_status": p["status"],
                "physical_status": evidence["status"],
                "observed_status": evidence["observed_status"],
                "matched_ids": evidence["matched_ids"],
                "conflict": conflict,
                "limiter": "evidence.conflict" if conflict else p["limiter"],
                "detail": "같은 구성의 관측과 계산 또는 관측끼리 충돌합니다." if conflict else p["detail"],
                "limiting_check": governing,
                "metrics": metrics,
            }
        rows.append({"id": name, **cache[key]})
    return {
        "status": _overall([r["status"] for r in rows]),
        "design_id": design["id"],
        "design_key": kernel.design_key,
        "origin": kernel.origin,
        "physical_status": _overall([r["physical_status"] for r in rows]),
        "queries": rows,
    }


def _changes(designs, base, queries, policy):
    """Only user-declared settings. Sort each scalar by the engineering decision it actually answers."""
    changes = []
    cap = base.get("control", {}).get("current_limit_A_peak")
    if "current_A_peak" in policy:
        spec = policy["current_A_peak"]
        _object(spec, ("min", "max", "step", "basis", "revision"), "current_A_peak")
        if "revision" in spec:
            _require(
                isinstance(spec["revision"], str) and spec["revision"].strip(),
                "current_A_peak.revision",
                "검토할 변경 제어 개정을 입력하세요.",
            )
        for value in _grid({k: v for k, v in spec.items() if k != "revision"}, "current_A_peak"):
            if value != cap:
                changes.append(
                    {
                        "kind": "current",
                        "field": "current_limit_A_peak",
                        "from": cap,
                        "to": value,
                        "unit": "A peak",
                        "basis": spec.get("basis"),
                        "control_revision": spec.get("revision"),
                        "title": f"제어 상한 {value:g} A peak",
                    }
                )
    if "cooling_from" in policy:
        names = policy["cooling_from"]
        _require(
            isinstance(names, list)
            and all(isinstance(n, str) and n in designs for n in names)
            and len(names) == len(set(names)),
            "cooling_from",
            "허용할 냉각카드의 원본 설계 ID를 고유하게 지정하세요.",
        )
        original = base["catalog"]["cooling"][0]
        for name in names:
            donor = designs[name]["catalog"]
            card = donor["cooling"][0]
            if base["catalog"]["origin"] == donor["origin"] and original == card:
                continue
            changes.append(
                {
                    "kind": "cooling",
                    "field": "cooling_card",
                    "from": original["id"],
                    "to": card["id"],
                    "unit": None,
                    "donor_id": name,
                    "source_card": _card(card, donor["origin"]),
                    "title": f"냉각계 {card['id']} (원본 {name})",
                }
            )
    if "requirement" in policy:
        spec = policy["requirement"]
        _object(spec, ("query_id", "field", "min", "max", "step", "basis"), "requirement")
        field, name = spec.get("field"), spec.get("query_id")
        _require(
            isinstance(name, str) and name in queries and field in ("rest_s", "load_s"),
            "requirement",
            "실제 등록된 고객 질의와 변경할 부하시간 또는 휴지시간이 필요합니다.",
        )
        _require(len(queries) < MAX_QUERIES, "requirement", "원본 질의와 협의 조건을 함께 저장할 한 행이 필요합니다.")
        values = _grid({k: v for k, v in spec.items() if k not in ("field", "query_id")}, "requirement")
        old = queries[name][field]
        _require(old is not None, field, "고객이 현재 요구하는 시간을 먼저 지정하세요.")
        if field == "load_s":
            _require(values[0] > 0 and spec["max"] <= old, field, "고객 부하시간의 양의 단축 범위를 선언하세요.")
            values.reverse()
        else:
            _require(values[0] >= old, field, "고객의 기존 휴지시간 이상의 범위를 선언하세요.")
        label = "부하" if field == "load_s" else "휴지"
        for value in values:
            if value != old:
                changes.append(
                    {
                        "kind": "requirement",
                        "field": field,
                        "from": old,
                        "to": value,
                        "unit": "s",
                        "query_id": name,
                        "basis": spec.get("basis"),
                        "title": f"{name} · {label} {value:g} s 협의안",
                    }
                )
    return changes


def _variant(original, designs, change):
    if change["kind"] == "cooling_current":
        cooled = _variant(original, designs, change["cooling"])
        return _variant(cooled, designs, change["current"])
    d = copy.deepcopy(original)
    if change["kind"] == "current":
        d.setdefault("control", {})["current_limit_A_peak"] = change["to"]
        # A proposed calibration has no measured firmware identity until a real revision is named.
        if change["control_revision"] is None:
            d["control"].pop("revision", None)
        else:
            d["control"]["revision"] = change["control_revision"]
    elif change["kind"] == "cooling":
        donor = designs[change["donor_id"]]
        cat = donor["catalog"]
        d["catalog"]["cooling"] = copy.deepcopy(cat["cooling"])
        if cat["origin"] != d["catalog"]["origin"]:
            d["catalog"]["cooling"][0].setdefault("origin", cat["origin"])
        # A donor assembly revision identifies this BOM only when every card is identical.
        if d["catalog"] == cat and donor.get("revision") is not None:
            d["revision"] = donor["revision"]
        else:
            d.pop("revision", None)
    return d


def _modified_queries(queries, change):
    if change["kind"] != "requirement":
        return queries
    name = change["query_id"]
    return {**queries, name: {**queries[name], change["field"]: change["to"]}}


def _target_id(body, change, variant):
    if change["kind"] == "requirement":
        labels = {q["id"] for q in body["queries"]}
        name = change["title"]
    else:
        for d in body["designs"]:
            if {k: v for k, v in d.items() if k != "id"} == {k: v for k, v in variant.items() if k != "id"}:
                return d["id"]
        labels = {d["id"] for d in body["designs"]}
        name = variant["id"] + " → " + change["title"]
    if name not in labels:
        return name
    i = 2
    while f"{name} ({i})" in labels:
        i += 1
    return f"{name} ({i})"


def _coverage(body, queries):
    source = body.get("source_rfq") or {}
    _require(
        isinstance(source, dict)
        and isinstance(source.get("lines", []), list)
        and all(isinstance(row, dict) and isinstance(row.get("id"), str) for row in source.get("lines", [])),
        "source_rfq",
        "원 RFQ와 운전영역에 연결된 요구 행을 확인하세요.",
    )
    pending = [
        dict(row) for row in source.get("lines", []) if row.get("usage") != "duty_query" or row["id"] not in queries
    ]
    return {
        "port": OUTPUT_PORT,
        "query_ids": list(queries),
        "source_rfq_id": source.get("id"),
        "source_rfq_revision": source.get("revision"),
        "source_rfq_sha256": source.get("rfq_sha256"),
        "unverified_source_lines": pending,
        "source_rfq_revalidated": False,
        "scope": SCOPE,
    }


def _with_source(case, design, check, cache):
    """Every source row the caller could not transfer into this duty remains protected, even for a concession."""
    if check is None:
        return {**case, "source_check": None, "protected_source_status": "UNKNOWN", "joint_status": "UNKNOWN"}
    key = case["design_key"]
    if key not in cache:
        source = check(copy.deepcopy(design))
        valid = ("PASS", "FAIL", "UNKNOWN")
        _require(
            isinstance(source, dict)
            and source.get("status") in valid
            and isinstance(source.get("requirements"), list)
            and all(
                isinstance(r, dict) and isinstance(r.get("id"), str) and r.get("status") in valid
                for r in source["requirements"]
            ),
            "source_check",
            "원본 요구별 식별자·판정과 집계 결과가 필요합니다.",
        )
        rows = source["requirements"]
        _require(
            not any(r["status"] == "FAIL" for r in rows) or source["status"] == "FAIL",
            "source_check",
            "원본 위반을 포함하는 집계는 FAIL이어야 합니다.",
        )
        _require(
            source["status"] != "PASS" or all(r["status"] == "PASS" for r in rows),
            "source_check",
            "미확정 원본 행이 있는 집계를 PASS로 승격할 수 없습니다.",
        )
        cache[key] = copy.deepcopy(source)
    source = cache[key]
    status = source["status"]
    return {
        **case,
        "source_check": source,
        "protected_source_status": status,
        "joint_status": status if not case["queries"] and source["requirements"] else _overall([case["status"], status]),
    }


def _protect_observations(before, after):
    """Changing the calibration key cannot explain a registered failure the baseline model did not predict."""
    rows = []
    for old, new in zip(before["queries"], after["queries"]):
        unexplained = old["conflict"] or (old["observed_status"] == "FAIL" and old["model_status"] != "FAIL")
        if unexplained and new["status"] == "PASS" and new["physical_status"] != "PASS":
            detail = "원본 구성의 관측과 계산이 충돌합니다. 설정 변경 후 이 원인을 해소한 독립 실측이 필요합니다."
            new = {
                **new,
                "status": "UNKNOWN",
                "limiter": "repair.previous_conflict",
                "model_limiting_check": new["limiting_check"],
                "limiting_check": {
                    "id": "repair.previous_conflict",
                    "status": "UNKNOWN",
                    "detail": detail,
                    "capture_ids": old["matched_ids"],
                },
                "original_capture_ids": old["matched_ids"],
                "detail": detail,
            }
        rows.append(new)
    return {**after, "queries": rows, "status": _overall([q["status"] for q in rows])}


def _current_witness(after, change, rating):
    currents = [
        (q["metrics"]["current_peak_A"], q["id"], "finite_duty")
        for q in after["queries"]
        if q["metrics"].get("current_peak_A") is not None
    ]
    for q in (after["source_check"] or {}).get("requirements", []):
        if q.get("required_current_A_peak") is not None:
            currents.append(
                (_number(q["required_current_A_peak"], "required_current_A_peak"), q["id"], "original_static_point")
            )
    peak, name, basis = max(currents, default=(None, None, None))
    previous = change["from"] if change["from"] is not None else rating
    return {
        "required_A_peak": peak,
        "query_id": name,
        "basis": basis,
        "setting_A_peak": change["to"],
        "setting_margin_A": change["to"] - peak if peak is not None else None,
        "rating_A_peak": rating,
        "remaining_to_rating_A": rating - change["to"],
        "change_A": change["to"] - min(rating, previous),
    }


def evaluate(body, project, policy, *, source_check=None):
    """Find the smallest verified current setting, nearest schedule amendment, or a named replacement cooler.

    The search is discrete. Every retained option replays every specified customer query, including hot starts,
    powered rests, electrical service and declared thermal uncertainty. Paired hardware/control edits require
    explicit authorization. A timing concession always keeps the original hardware and controller.
    """
    _object(policy, ("design_id", "current_A_peak", "cooling_from", "requirement", "combine_cooling_current"), "repair")
    combined = policy.get("combine_cooling_current", False)
    _require(type(combined) is bool and (not combined or policy.get("current_A_peak") and policy.get("cooling_from")),
             "combine_cooling_current", "냉각과 전류를 함께 변경하려면 전류 범위와 허용한 냉각 부품을 지정하세요.")
    _require(
        isinstance(body, dict) and body.get("schema") == "twb-duty-envelope/1",
        "body",
        "제품 운전영역 연구가 필요합니다.",
    )
    _require(isinstance(project, Project) and project.has("dc_source"), "dc_source", "활성 전원 모델이 필요합니다.")
    ds = {d["id"]: d for d in _named_rows(body.get("designs"), MAX_DESIGNS, "designs")}
    name = policy.get("design_id")
    _require(isinstance(name, str) and name in ds, "design_id", "재설계할 원본 설계를 선택하세요.")
    queries = {
        q["id"]: _condition(q, query=True)
        for q in _named_rows(body.get("queries", []), MAX_QUERIES, "queries", minimum=0)
    }
    base = ds[name]
    kernel = duty_physics.prepare(project, base)
    archive = duty_evidence.prepare_evidence(body.get("evidence", {"captures": []}))
    cache, source_cache = {}, {}
    baseline = _read_case(kernel, base, queries, archive, body.get("acceptance"), cache)
    baseline = _with_source(baseline, base, source_check, source_cache)
    # A bookmarked repair survives a bench budget, plot mesh, or presentation change. Only operative evidence,
    # named donor hardware, protected schedules and their source, allowed edits and the actual replay bind it.
    donors = policy.get("cooling_from")
    used_donors = (
        {n: ds[n]["catalog"] for n in donors if isinstance(n, str) and n in ds} if isinstance(donors, list) else {}
    )
    protected = {
        "queries": queries,
        "acceptance": body.get("acceptance"),
        "evidence": body.get("evidence", {"captures": []}),
        "source_rfq": body.get("source_rfq"),
        "cooling_donors": used_donors,
    }
    hashes = {
        "algorithm": "twb-duty-repair/2" if combined else ALGORITHM,
        "protected_input_sha256": content_sha256(protected),
        "policy_sha256": content_sha256(policy),
        "base_design_key": kernel.design_key,
    }
    result = {
        "status": "INPUT_REQUIRED",
        "summary": "",
        "next_action": "",
        "design_id": name,
        "policy": copy.deepcopy(policy),
        "scope": COMBINED_SCOPE if combined else SCOPE,
        **hashes,
        "body_sha256": content_sha256(body),
        "coverage": _coverage(body, queries),
        "baseline": baseline,
        "design_options": [],
        "requirement_options": [],
        "attempts": [],
    }
    result["coverage"]["source_check_available"] = source_check is not None
    if combined:
        result["coverage"]["scope"] = COMBINED_SCOPE
    hardware = kernel.drive.inverter.current_limit_A_peak if kernel.drive else None
    inv = base["catalog"]["inverters"][0]
    result["current_rating"] = {
        "value": hardware,
        "unit": "A peak",
        "source_card": _card(inv, base["catalog"]["origin"]),
    }
    source_only = not queries and bool((baseline["source_check"] or {}).get("requirements"))
    if not queries and not source_only:
        result.update(
            summary="재계산할 고객 유한 운전 요구가 없습니다.",
            next_action="출력축·온도·부하·휴지·반복수·시작조건을 포함한 고객 질의를 등록하세요.",
        )
        return result
    changes = _changes(ds, base, queries, policy)
    if combined:
        current_edits = [e for e in changes if e["kind"] == "current"]
        coolers = [e for e in changes if e["kind"] == "cooling"]
        changes.extend({"kind": "cooling_current", "current": current, "cooling": cooler,
                        "title": f"{cooler['title']} · {current['title']}"}
                       for cooler in coolers for current in current_edits)
    if baseline["joint_status"] == "PASS" or baseline["status"] == "PASS" and source_check is None:
        result.update(
            status="NO_CHANGE",
            summary="원본 모델이 등록한 고객 운전 질의를 모두 충족합니다.",
            next_action="계산에 사용한 조립체·제어와 해당 조건의 실측을 대조하세요.",
        )
        if body.get("source_rfq") and baseline["protected_source_status"] != "PASS":
            result["next_action"] += " 원 RFQ에 남은 의무와 근거를 확인하세요."
        return result
    if not changes:
        result.update(
            summary="탐색하도록 지정한 변경 설정이 없습니다.",
            next_action="제어 상한 범위·간격, 출처가 있는 냉각카드 또는 고객과 협의할 시간 범위를 지정하세요.",
        )
        return result
    work = len(changes) * max(1, len(queries))
    _require(
        work <= MAX_EVALUATIONS
        and len(changes) * sum(c.get("cycles") or 1 for c in queries.values()) <= MAX_CYCLE_STEPS,
        "repair",
        "설정·고객 요구·반복 횟수가 탐색 예산을 초과합니다. 허용 범위나 간격을 조정하세요.",
    )
    accepted, unresolved, provisional = set(), set(), {}
    verified_cooling = set()
    base_cap = base.get("control", {}).get("current_limit_A_peak")
    if base_cap is None:
        base_cap = hardware
    with progress.span(len(changes), "설계 변경과 고객 요구 재검산") as job:
        for change in changes:
            kind = change["kind"]
            paired = kind == "cooling_current"
            group = (kind, change["cooling"]["donor_id"]) if paired else kind
            current = change["current"] if paired else change if kind == "current" else None
            if kind != "cooling" and group in accepted:
                continue
            # This exact cooler already restores service without increasing the current cap.
            # Different coolers can trade cost or thermal margin; compare each separately.
            if paired and group[1] in verified_cooling and base_cap is not None and current["to"] >= base_cap:
                continue
            job.step(change["title"])
            if current and (hardware is None or current["to"] > hardware):
                state = "UNKNOWN" if hardware is None else "OUTSIDE_RATING"
                result["attempts"].append(
                    {
                        "change": change,
                        "status": state,
                        "reason": "인버터 상 피크 정격을 확인할 수 없습니다."
                        if hardware is None
                        else f"인버터의 {hardware:g} A peak 정격을 초과합니다.",
                        "queries": [],
                    }
                )
                if hardware is None:
                    unresolved.add(group)
                continue
            variant = _variant(base, ds, change)
            target = _target_id(body, change, variant)
            if kind != "requirement":
                variant["id"] = target
            trial = kernel if kind == "requirement" else duty_physics.prepare(project, variant)
            after = _read_case(
                trial, variant, _modified_queries(queries, change), archive, body.get("acceptance"), cache
            )
            after = _protect_observations(baseline, after)
            replaced_anchor = None
            if kind == "requirement" and any(
                r.get("id") == change["query_id"]
                and r.get("usage") == "duty_query"
                and r.get("condition_sha256") == content_sha256(queries[change["query_id"]])
                for r in (body.get("source_rfq") or {}).get("lines", [])
            ):
                replaced_anchor = change["query_id"]
            after = _with_source(after, variant, source_check, source_cache)
            source_state = after["protected_source_status"]
            state = source_state if source_only or source_state == "FAIL" else after["status"]
            if paired and (body.get("source_rfq") or source_check is not None):
                state = after["joint_status"]
            result["attempts"].append(
                {
                    "change": change,
                    "status": state,
                    "direct_status": after["status"],
                    "joint_status": after["joint_status"],
                    "source_check": after["source_check"],
                    "queries": [
                        {k: q[k] for k in ("id", "status", "model_status", "limiter", "limiting_check")}
                        for q in after["queries"]
                    ],
                }
            )
            if state != "PASS":
                if state == "UNKNOWN":
                    unresolved.add(group)
                continue
            trace = {
                **hashes,
                "change": change,
                "after_design_key": trial.design_key,
                "source_checks_sha256": content_sha256([baseline["source_check"], after["source_check"]]),
                "physical_replay_sha256": content_sha256([baseline["queries"], after["queries"]]),
            }
            token = content_sha256(trace)
            retained_designs = list(ds)
            if kind != "requirement" and target not in ds and len(ds) == MAX_DESIGNS:
                retained_designs = list(dict.fromkeys([body.get("baseline_id", next(iter(ds))), name]))
            skipped_unknown = (
                kind == "current"
                and baseline["status"] == "UNKNOWN"
                and change["from"] is not None
                and policy["current_A_peak"]["min"] <= change["from"] < change["to"]
            )
            option = {
                "id": token,
                "title": change["title"],
                "kind": kind,
                "change": change,
                "before": baseline,
                "after": after,
                "trace": trace,
                "protected_requirements": "all_other_direct_queries" if kind == "requirement" else "all_direct_queries",
                "unchanged_query_ids": [q for q in queries if q != change.get("query_id")],
                "replaced_source_anchor": replaced_anchor,
                "coverage_status": "DIRECT_AND_PROTECTED_SOURCE" if source_state == "PASS" else "DIRECT_ONLY",
                "design": variant,
                "materialization": {
                    "retained_design_ids": retained_designs,
                    "retained_query_ids": list(queries),
                    "authority": "customer_agreement_pending"
                    if kind == "requirement"
                    else "engineering_model_comparison",
                },
                "requires_customer_agreement": kind == "requirement",
                "smallest_on_declared_grid": (kind == "current" and group not in unresolved and not skipped_unknown),
                "nearest_requirement_on_declared_grid": (kind == "requirement" and kind not in unresolved),
                "target_id": target,
            }
            dest = "requirement_options" if kind == "requirement" else "design_options"
            if current:
                option["current_witness"] = _current_witness(after, current, hardware)
            if source_check is not None and source_state == "UNKNOWN" and kind != "cooling":
                provisional.setdefault(group, (dest, option))
                unresolved.add(group)
                continue
            result[dest].append(option)
            accepted.add(group)
            if kind == "cooling" and (source_check is None or source_state == "PASS"):
                verified_cooling.add(change["donor_id"])
    for kind, (dest, option) in provisional.items():
        if kind not in accepted:
            result[dest].append(option)
    if result["design_options"]:
        result.update(
            status="MODEL_REPAIR",
            summary=("원본 정적 운전점 요구를 함께 충족한 설계 변경이 있습니다." if source_only else
                     "등록된 고객 유한 질의를 전부 재계산해 충족한 설계 변경이 있습니다."),
            next_action="변경안을 별도 비교안으로 열고 같은 조립·제어 개정에서 요구 운전과 실측을 대조하세요.",
        )
    elif result["requirement_options"]:
        result.update(
            status="REQUIREMENT_ONLY",
            summary="기존 설계에서 고객 운전 조건을 변경한 경우에만 충족안을 확인했습니다.",
            next_action="원 요구를 보존하고 별도 협의안의 부하·휴지시간을 고객과 합의하세요.",
        )
    elif unresolved:
        result.update(
            status="UNRESOLVED",
            summary="허용 설정에서 모든 고객 질의를 충족하는 설계를 확인하지 못했습니다. 미확정 결과가 있습니다.",
            next_action="미확정 운전점의 제한 근거와 관측 충돌을 확인한 뒤 다시 계산하세요.",
        )
    else:
        result.update(
            status="NO_VERIFIED_REPAIR",
            summary=("허용한 단일 변경과 냉각·전류 조합 중 모든 등록 질의를 충족하는 설정이 없습니다." if combined else
                     "허용한 단일 변경 중 모든 등록 질의를 충족하는 설정이 없습니다."),
            next_action="실패한 각 고객점의 지배 제약을 확인하고 실제 지원 가능한 다른 부품이나 설정을 검토하세요.",
        )
    if result["coverage"]["unverified_source_lines"] and not all(
        o["coverage_status"] == "DIRECT_AND_PROTECTED_SOURCE"
        for o in result["design_options"] + result["requirement_options"]
    ):
        result["next_action"] += " 원 RFQ에서 이 유한 판정에 포함되지 않은 행도 재검증하세요."
    return result


def materialize(body, project, policy, option_id, *, source_check=None):
    """Replay an identified proposal before creating an editable ordinary duty study; never mutate the original."""
    result = evaluate(body, project, policy, source_check=source_check)
    for option in [*result["design_options"], *result["requirement_options"]]:
        if option["id"] != option_id:
            continue
        child = copy.deepcopy(body)
        change = option["change"]
        target = option["target_id"]
        # A fork replays as an ordinary duty comparison. Preserve the original policy in the parent study.
        child.pop("repair_policy", None)
        if option["kind"] == "requirement":
            q = next(q for q in child["queries"] if q["id"] == change["query_id"])
            child["queries"].append({**copy.deepcopy(q), "id": target, change["field"]: change["to"]})
        else:
            designs = {d["id"]: d for d in child["designs"]}
            if target not in designs:
                name = policy["design_id"]
                variant = _variant(designs[name], designs, change)
                variant["id"] = target
                if len(designs) < MAX_DESIGNS:
                    child["designs"].append(variant)
                else:
                    # A full parent already occupies all comparison slots. Make a focused fork that keeps
                    # the original baseline and the edited assembly side by side with the proposed change.
                    retained = {child.get("baseline_id", child["designs"][0]["id"]), name}
                    child["designs"] = [d for d in child["designs"] if d["id"] in retained] + [variant]
                    planning = child.get("test_planning") or {}
                    if "specimens" in planning:
                        planning["specimens"] = {k: v for k, v in planning["specimens"].items() if k in retained}
        return child
    raise InputValidationError(
        "현재 전원·설계·질의·허용 범위에서 재현되지 않는 변경안입니다. 다시 계산하세요.", field="option_id"
    )
