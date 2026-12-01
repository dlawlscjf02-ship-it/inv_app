"""Decision on all stated customer duties, with independent source, model and specimen scope."""

from __future__ import annotations

from ..identity import content_sha256

SCHEMA = "twb-duty-decision/1"
UNTESTED = "NOT_EVALUATED"
KNOWN = ("PASS", "FAIL")


def _all(states):
    """The empty set cannot demonstrate service. One known violation disproves a conjunction."""
    if not states:
        return UNTESTED
    if "FAIL" in states:
        return "FAIL"
    return "PASS" if all(s == "PASS" for s in states) else "UNKNOWN"


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _state(value):
    return value if value in KNOWN else "UNKNOWN"


def _coverage(result):
    queries = {q["id"]: content_sha256(q["condition"]) for q in result["queries"]}
    source = result.get("source_rfq")
    scope = {
        "status": "UNLINKED",
        "source_id": None,
        "revision": None,
        "source_lines": [],
        "open_ids": [],
        "full_rfq_status": UNTESTED,
        "meaning": "직접 질의, 원본에 열거된 요구, 시험품 실증을 구분합니다. 공급 승인·양산 편차·수명은 별도 평가입니다.",
    }
    if source is None:
        return scope
    scope.update(
        status="UNVERIFIED",
        source_id=source.get("id"),
        revision=source.get("revision"),
        rfq_sha256=source.get("rfq_sha256"),
        catalog_sha256=source.get("catalog_sha256"),
    )
    lines = source.get("lines")
    if not isinstance(lines, list) or not lines:
        return scope
    seen = set()
    for line in lines:
        if not isinstance(line, dict) or not _text(line.get("id")) or line["id"] in seen:
            scope["issue"] = "원본 요구 목록의 행 이름이 누락되거나 중복되었습니다."
            return scope
        name = line["id"]
        seen.add(name)
        usage = line.get("usage")
        wanted = line.get("condition_sha256")
        if usage != "duty_query":
            state = (
                "EXTERNAL"
                if usage == "external"
                else "EXPLORATION"
                if usage == "exploration"
                else "UNVERIFIED"
            )
        elif name not in queries:
            state = "REMOVED"
        elif not _text(wanted):
            state = "UNVERIFIED"
        elif wanted != queries[name]:
            state = "CHANGED"
        else:
            state = "MATCHED"
        scope["source_lines"].append(
            {
                "line_id": name,
                "usage": usage,
                "status": state,
                "reason": line.get("reason", ""),
                "text": line.get("text", ""),
                "condition_sha256": wanted,
                "query_id": name if state == "MATCHED" else None,
            }
        )
        if state != "MATCHED":
            scope["open_ids"].append(name)
    if all(_text(scope.get(k)) for k in ("source_id", "revision", "rfq_sha256", "catalog_sha256")):
        scope["status"] = "PARTIAL" if scope["open_ids"] else "MAPPED"
    return scope


def _requirement(i, q, key):
    entry = {
        "query_id": q["id"],
        "condition_sha256": content_sha256(q["condition"]),
        "model_status": "UNKNOWN",
        "observed_status": "UNKNOWN",
        "physical_status": "UNKNOWN",
        "limiter": None,
        "detail": "이 조립·제어의 직접 평가가 없습니다.",
        "limiting_check": {},
        "proof_path": None,
        "observations": [],
        "conflicts": [],
    }
    for j, row in enumerate(q["results"]):
        if row["design_key"] != key:
            continue
        path = ["queries", i, "results", j]
        e = row.get("evidence") or {}
        observed, physical = _state(e.get("observed_status")), _state(e.get("status"))
        refs = []
        validated = set(e.get("validated_ids", ()))
        failures = set(e.get("failed_ids", ()))
        unresolved = set(e.get("unresolved_validation_ids", ()))
        for k, rec in enumerate(e.get("records", [])):
            if not rec.get("matched") or not _text(rec.get("id")) or not _text(rec.get("unit_id")):
                continue
            raw = _state(rec.get("status"))
            if raw == "PASS" and not rec.get("complete"):
                raw = "UNKNOWN"
            witness = _state(rec.get("physical_status"))
            if rec.get("origin") != "measured":
                witness = "UNKNOWN"
            # Only independent, complete coverage can establish a positive. A qualified violation can occur
            # before the end of the requested cycle or while collecting data later used for calibration.
            if witness == "PASS" and (
                not rec.get("complete")
                or not rec.get("qualified_acquisition")
                or rec.get("role") != "validation"
                or not rec.get("independent_validation")
                or rec["id"] not in validated
                or e.get("unmeasured_limits")
            ):
                witness = "UNKNOWN"
            if witness == "FAIL" and rec["id"] not in failures:
                witness = "UNKNOWN"
            refs.append(
                {
                    "id": rec["id"],
                    "acquisition_id": rec.get("acquisition_id"),
                    "unit_id": rec["unit_id"],
                    "origin": rec.get("origin"),
                    "role": rec.get("role"),
                    "observed_status": raw,
                    "physical_status": witness,
                    "unresolved_validation": rec["id"] in unresolved,
                    "source_sha256": rec.get("source_sha256"),
                    "proof_path": [*path, "evidence", "records", k],
                }
            )
        # Older partial results may lack the original per-record verdict or provenance. They cannot be promoted.
        if observed in KNOWN and not any(r["observed_status"] == observed for r in refs):
            observed = "UNKNOWN"
        if physical in KNOWN and not any(r["physical_status"] == physical for r in refs):
            physical = "UNKNOWN"
        model = _state(row.get("status"))
        conflicts = []
        if model in KNOWN and physical in KNOWN and model != physical:
            conflicts.append("MODEL_PHYSICAL")
        if model in KNOWN and observed in KNOWN and model != observed:
            conflicts.append("MODEL_OBSERVED")
        if {"PASS", "FAIL"} <= {r["physical_status"] for r in refs}:
            conflicts.append("PHYSICAL_RECORDS")
        if {"PASS", "FAIL"} <= {r["observed_status"] for r in refs}:
            conflicts.append("OBSERVED_RECORDS")
        check = next((c for c in row.get("checks", []) if c.get("id") == row.get("limiter")), {})
        limit = {
            k: check[k]
            for k in ("id", "label", "status", "actual", "limit", "unit", "margin", "time_s", "phase")
            if check.get(k) is not None
        }
        entry.update(
            model_status=model,
            observed_status=observed,
            physical_status=physical,
            limiting_check=limit,
            limiter=row.get("limiter"),
            detail=row.get("detail"),
            proof_path=path,
            observations=refs,
            conflicts=conflicts,
        )
        break
    return entry


def _specimens(requirements, layer):
    """One physical assembly key outside this function, one identified specimen across every query inside it."""
    field = layer + "_status"
    per_query = _all([r[field] for r in requirements])
    joint = None
    failed = set()
    for r in requirements:
        passes, blocked = set(), set()
        for record in r["observations"]:
            unit, state = record["unit_id"], record[field]
            if state == "PASS":
                passes.add(unit)
            if state == "FAIL":
                failed.add(unit)
                blocked.add(unit)
            if layer == "physical" and record["unresolved_validation"]:
                blocked.add(unit)
        passing = passes - blocked
        joint = passing if joint is None else joint & passing
    joint = sorted(joint or ())
    status = "UNKNOWN" if per_query == "PASS" and not joint else per_query
    return status, per_query, joint, sorted(failed)


def _parent_records(source_model, source):
    """The caller verifies the immutable upstream artifact. Each admitted row must also name one run and specimen design."""
    selected = source.get("selected")
    if (
        not isinstance(source_model, dict)
        or not isinstance(selected, list)
        or not all(_text(i) for i in selected)
    ):
        return {}
    accepted = {}
    runs = set()
    for key, rows in source_model.items():
        if not isinstance(rows, dict):
            continue
        records = {
            name: {
                field: rec[field]
                for field in ("status", "run_id", "candidate_id", "reason", "basis")
                if field in rec
            }
            for name, rec in rows.items()
            if isinstance(rec, dict)
            and rec.get("status") in (*KNOWN, "UNKNOWN")
            and all(_text(rec.get(field)) for field in ("run_id", "candidate_id", "reason"))
        }
        candidates = {r["candidate_id"] for r in records.values()}
        if len(candidates) != 1 or candidates - set(selected):
            continue
        runs.update(r["run_id"] for r in records.values())
        accepted[key] = records
    return accepted if len(runs) == 1 else {}


def _source_rows(scope, requirements, verified):
    by_id = {r["query_id"]: r for r in requirements}
    out, mapped = [], []
    for line in scope["source_lines"]:
        name, state = line["line_id"], line["status"]
        parent = verified.get(name)
        row = {
            "line_id": name,
            "usage": line["usage"],
            "status": state,
            "query_id": line["query_id"],
            "model_status": "UNKNOWN",
            "physical_status": "UNKNOWN",
            "observed_status": "UNKNOWN",
            "reason": line["reason"],
            "parent": parent,
            "binding": "VERIFIED" if parent else "UNVERIFIED",
            "proof_path": None,
            "conflict": False,
        }
        if state == "MATCHED" and parent:
            r = by_id[name]
            mapped.append(r)
            # An upstream static current witness cannot decide a finite thermal hold under a changed cap.
            # Only its specifically requested, condition-identical direct replay can supply that row's verdict.
            replay = parent["status"] == "UNKNOWN" and parent.get("basis") == "direct_replay"
            row.update(
                model_status=r["model_status"] if replay else _all([r["model_status"], parent["status"]]),
                physical_status=r["physical_status"],
                observed_status=r["observed_status"],
                proof_path=r["proof_path"],
            )
            row["conflict"] = (
                parent["status"] in KNOWN
                and r["model_status"] in KNOWN
                and parent["status"] != r["model_status"]
            )
        elif state in ("EXTERNAL", "EXPLORATION") and parent:
            row.update(model_status=parent["status"], reason=parent["reason"])
        out.append(row)
    return out, mapped


def _candidate(result, info, aliases, scope, parents):
    key = info["design_key"]
    req = [_requirement(i, q, key) for i, q in enumerate(result["queries"])]
    model = _all([r["model_status"] for r in req])
    observed, observation_sum, observed_units, observed_failed = _specimens(req, "observed")
    physical, physical_sum, physical_units, physical_failed = _specimens(req, "physical")
    rows, mapped = _source_rows(scope, req, parents.get(key, {}))
    linked = scope["status"] != "UNLINKED"

    def source_verdict(field):
        if not linked:
            return UNTESTED
        if scope["status"] == "UNVERIFIED":
            return "UNKNOWN"
        states = [r[field] for r in rows]
        if field != "model_status" and mapped:
            states.append(_specimens(mapped, field.split("_")[0])[0])
        return _all(states)

    sm, so, sp = (source_verdict(field) for field in ("model_status", "observed_status", "physical_status"))

    def combined(local, original):
        if not linked:
            return local
        # An all-static RFQ has no hold queries. Its actual upstream model rows still answer that RFQ.
        if local == UNTESTED:
            return original if rows and parents.get(key) else UNTESTED
        return _all([local, original])

    conflicts = [
        {"query_id": r["query_id"], "kinds": r["conflicts"], "proof_path": r["proof_path"]}
        for r in req
        if r["conflicts"]
    ]
    conflicts.extend(
        {
            "query_id": r["line_id"],
            "kinds": ["SOURCE_MODEL"],
            "proof_path": r["proof_path"],
            "run_id": r["parent"]["run_id"],
        }
        for r in rows
        if r["conflict"]
    )
    return {
        "design_id": info["id"],
        "design_key": key,
        "aliases": aliases,
        "origin": info["origin"],
        "model_status": model,
        "observed_status": observed,
        "physical_status": physical,
        "observed_by_query_status": observation_sum,
        "physical_by_query_status": physical_sum,
        "observed_unit_ids": observed_units,
        "physical_unit_ids": physical_units,
        "observed_failed_unit_ids": observed_failed,
        "physical_failed_unit_ids": physical_failed,
        "source_model_status": sm,
        "source_observed_status": so,
        "source_physical_status": sp,
        "combined_model_status": combined(model, sm),
        "combined_observed_status": combined(observed, so),
        "combined_physical_status": combined(physical, sp),
        "requirements": req,
        "source_requirements": rows,
        "source_verified": bool(parents.get(key)),
        "open_source_model_ids": [r["line_id"] for r in rows if r["model_status"] == "UNKNOWN"],
        "conflicts": conflicts,
    }


def _recommend(candidates, query_count):
    def choice(status, group, reason, action, *, review=False):
        ids = [c["design_id"] for c in group]
        return {
            "status": status,
            "design_ids": [] if review else ids,
            "review_ids": ids if review else [],
            "reason": reason,
            "next_action": action,
        }

    if not query_count and not any(c["source_verified"] and c["source_requirements"] for c in candidates):
        return choice(
            "NO_QUERIES",
            [],
            "직접 계산한 고객 요구가 없습니다.",
            "고객이 요구하는 출력축 운전 조건과 유지시간·휴지·반복 횟수·초기 상태를 입력하세요.",
        )
    conflicted = [c for c in candidates if c["conflicts"]]
    proven = [
        c
        for c in candidates
        if not c["conflicts"]
        and c["combined_physical_status"] == "PASS"
        and c["combined_model_status"] != "FAIL"
    ]
    if conflicted and not proven:
        first = conflicted[0]
        q = first["conflicts"][0]
        return choice(
            "REVIEW_CONFLICT",
            conflicted,
            f"{first['design_id']}의 {q['query_id']}에서 판정 근거가 충돌합니다.",
            "해당 요구의 제한 원인과 원시 시험품·계측·모델 개정을 대조하고 독립 시험으로 재검증하세요.",
            review=True,
        )
    if proven:
        tie = len(proven) > 1
        action = choice(
            "QUALIFIED_TIE" if tie else "QUALIFIED_OPTION",
            proven,
            "표시한 설계에는 명시 요구를 모두 충족한 동일 시험품의 적격 실측이 있습니다.",
            "복수 후보의 검증 비용·손실·중량 조건을 비교하세요."
            if tie
            else "검증된 시험품 ID와 조건을 설계 선택 근거로 기록하고 양산 편차·수명 등 추가 승인 항목을 확인하세요.",
        )
        if conflicted:
            action["review_ids"] = [c["design_id"] for c in conflicted]
            action["next_action"] += " 별도 반증 검토 대상은 " + ", ".join(action["review_ids"]) + "입니다."
        return action
    model = [
        c
        for c in candidates
        if c["combined_model_status"] == "PASS" and c["combined_physical_status"] != "FAIL"
    ]
    if model:
        tie = len(model) > 1
        split = any(
            c["physical_by_query_status"] == "PASS" and c["physical_status"] == "UNKNOWN" for c in model
        )
        action = (
            "서로 다른 시험품의 기록만 존재합니다. 동일 시험품에서 미검증 요구를 채워 공동 충족을 확인하세요."
            if split
            else "같은 시험품·제어 개정에서 모든 요구를 검증하고 적격 원시 계측을 연결하세요."
        )
        if tie:
            action += " 현재 요구만으로 후보 간 우선순위를 정할 수 없습니다."
        return choice(
            "MODEL_TIE" if tie else "MODEL_SHORTLIST",
            model,
            "표시한 설계가 명시한 모든 조건에서 계산상 충족합니다. 시험품 전체 조건 검증은 열려 있습니다.",
            action,
        )
    pending_source = [
        c
        for c in candidates
        if c["model_status"] == "PASS"
        and c["source_model_status"] == "UNKNOWN"
        and c["combined_physical_status"] != "FAIL"
    ]
    if pending_source:
        names = sorted({i for c in pending_source for i in c["open_source_model_ids"]})
        return choice(
            "SOURCE_REQUIRED",
            pending_source,
            "직접 질의는 충족하지만 원본 요구의 동일 설계 판정이 열려 있습니다.",
            "원본 요구·개정과 설계를 대조하고 해당 행을 재평가하세요."
            + (" " + ", ".join(names) if names else ""),
        )
    if all(c["combined_physical_status"] == "FAIL" for c in candidates):
        return choice(
            "NO_QUALIFIED_OPTION",
            [],
            "각 후보에 적격 실측으로 확인한 위반 조건이 있습니다.",
            "위반한 시험품의 토크·열·전기 제한을 확인하고 변경 설계를 같은 조건에서 재검증하세요.",
        )
    if all(c["combined_model_status"] == "FAIL" for c in candidates):
        return choice(
            "NO_FEASIBLE_MODEL",
            [],
            "각 설계가 하나 이상의 요구를 위반합니다.",
            "후보별 위반 요구와 지배 제약을 확인하고 부품·제어·냉각을 변경해 전체 요구를 다시 계산하세요.",
        )
    records = [
        c
        for c in candidates
        if c["combined_observed_status"] == "PASS"
        and c["combined_model_status"] != "FAIL"
        and c["combined_physical_status"] != "FAIL"
    ]
    if records:
        return choice(
            "OBSERVATION_ONLY",
            records,
            "등록 파형에서는 시험품이 요구를 충족했지만 적격 실측·모델 근거가 충분하지 않습니다.",
            "해당 시험품의 계측 자격과 계산에 필요한 입력을 보완하세요.",
        )
    return choice(
        "INPUT_REQUIRED",
        [],
        "모든 요구를 함께 충족하는 후보를 판단할 근거가 부족합니다.",
        "후보별 미확정 요구의 계산 입력·실측 조건을 확인하고 재평가하세요.",
    )


def _counterexample(candidate):
    """A traceable service violation explaining why a candidate did not qualify."""
    for req in candidate["requirements"]:
        if req["physical_status"] == "FAIL":
            refs = [r for r in req["observations"] if r["physical_status"] == "FAIL"]
            return {
                "query_id": req["query_id"],
                "layer": "physical",
                "proof_path": req["proof_path"],
                "reason": "적격 위반 기록 " + ", ".join(r["id"] for r in refs),
            }
        if req["model_status"] == "FAIL":
            check = req["limiting_check"]
            reason = check.get("label") or req["limiter"] or req["detail"] or "해당 요구의 계산 기록"
            if isinstance(check.get("actual"), (int, float)) and isinstance(check.get("limit"), (int, float)):
                unit = check.get("unit", "")
                reason += f" {check['actual']:.5g} {unit} (한계 {check['limit']:.5g} {unit})"
            return {
                "query_id": req["query_id"],
                "layer": "model",
                "proof_path": req["proof_path"],
                "reason": reason,
            }
    for row in candidate["source_requirements"]:
        if row["model_status"] == "FAIL":
            return {
                "query_id": row["line_id"],
                "layer": "source_model",
                "parent": row["parent"],
                "reason": row["parent"]["reason"],
            }
    return None


def build(result, *, source_model=None):
    """Project only evaluated query records; optionally use verified, assembly-keyed rows of one parent run."""
    scope = _coverage(result)
    parent = _parent_records(source_model, result.get("source_rfq") or {})
    scope["parent_verified"] = bool(parent)
    groups = {}
    for info in result["designs"]:
        groups.setdefault(info["design_key"], []).append(info)
    candidates = [
        _candidate(result, infos[0], [d["id"] for d in infos[1:]], scope, parent) for infos in groups.values()
    ]
    count = len(result["queries"])
    rec = _recommend(candidates, count)
    rec["counterexamples"] = []
    for c in candidates:
        blocked = _counterexample(c)
        if blocked:
            rec["counterexamples"].append({"design_id": c["design_id"], **blocked})
    if rec["status"] in ("MODEL_SHORTLIST", "QUALIFIED_OPTION"):
        evidence = [f"{r['design_id']} · {r['query_id']} · {r['reason']}" for r in rec["counterexamples"]]
        rec["reason"] = f"{rec['design_ids'][0]} · " + rec["reason"]
        if evidence:
            rec["reason"] += " 위반한 대안은 " + " / ".join(evidence) + "입니다."
    rec["test_ref"] = None
    if rec["status"] in ("MODEL_SHORTLIST", "MODEL_TIE", "OBSERVATION_ONLY"):
        for i, test in enumerate(result.get("next_tests", [])):
            if test.get("query_ids") and set(test.get("design_ids", ())) & set(rec["design_ids"]):
                rec["test_ref"] = {
                    "id": test["id"],
                    "title": test["title"],
                    "query_ids": test["query_ids"],
                    "proof_path": ["next_tests", i],
                }
                rec["next_action"] += " 우선 시험은 " + test["title"] + "입니다."
                break
    decision = {
        "schema": SCHEMA,
        "status": rec["status"],
        "summary": rec["reason"],
        "next_action": rec["next_action"],
        "query_count": count,
        "candidates": candidates,
        "scope": scope,
        "recommendation": rec,
        "claim_scope": "모델은 표시된 설계·제어·운전 조건, 실측 공동 충족은 이름이 일치하는 시험품에 한정합니다.",
        "synthetic_design_ids": [c["design_id"] for c in candidates if c["origin"] == "synthetic"],
    }
    for layer in ("model", "observed", "physical"):
        decision["query_" + layer + "_fit_ids"] = [
            c["design_id"] for c in candidates if c[layer + "_status"] == "PASS"
        ]
        decision[layer + "_fit_ids"] = [
            c["design_id"] for c in candidates if c["combined_" + layer + "_status"] == "PASS"
        ]
    return decision
