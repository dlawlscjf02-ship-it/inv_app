"""Plan one independent acquisition per physical article and waveform, retaining every unresolved question."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
import math
import sys

from ..errors import InputValidationError
from ..identity import content_sha256
from ..validation import finite
from .duty_evidence import DESIGN_ORIGINS, FIXED, LIMIT_ORIGINS, OUTPUT_PORT, REVISIONS, TOLS


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _options(options, design_ids, max_cards):
    opts = {} if options is None else options
    if not isinstance(opts, dict) or set(opts) - {
        "budget_min",
        "setup_min",
        "overhead_min_per_run",
        "changeover_min",
        "overhead_basis",
        "specimens",
        "resources",
        "card_limit",
    }:
        raise InputValidationError("시험 계획 입력 키를 확인하세요.", field="test_planning")
    minutes = {}
    for key in ("budget_min", "setup_min", "overhead_min_per_run", "changeover_min"):
        v = opts.get(key)
        if v is not None and (
            type(v) not in (int, float) or v < 0 or v > sys.float_info.max or not math.isfinite(v)
        ):
            raise InputValidationError("유한한 0 이상의 분을 입력하세요.", field="test_planning." + key)
        minutes[key] = None if v is None else float(v)
    basis = opts.get("overhead_basis")
    if (
        basis is not None
        and not isinstance(basis, str)
        or any(minutes[key] is not None for key in ("setup_min", "overhead_min_per_run", "changeover_min"))
        and not _text(basis)
    ):
        raise InputValidationError(
            "시편 장착·초기 열상태 준비·취득 준비·복구 시간의 추정 근거를 입력하세요.",
            field="test_planning.overhead_basis",
        )
    specimens = opts.get("specimens", {})
    if (
        not isinstance(specimens, dict)
        or set(specimens) - design_ids
        or any(not _text(v) for v in specimens.values())
    ):
        raise InputValidationError(
            "현재 설계 ID와 실제 시험품 일련번호를 연결하세요.", field="test_planning.specimens"
        )
    card_limit = opts.get("card_limit", max_cards)
    if type(card_limit) is not int or not 1 <= card_limit <= 20:
        raise InputValidationError(
            "제안할 독립 취득 상한을 1~20회로 지정하세요.", field="test_planning.card_limit"
        )
    return minutes, basis, specimens, _resource_gaps(opts.get("resources", {})), card_limit


@dataclass(frozen=True)
class _Wave:
    """Decimal load/rest endpoints match the original waveform contract of duty_evidence."""

    load: Decimal
    rest: Decimal
    cycles: int

    @property
    def first_load(self):
        return self.load if self.rest else self.load * self.cycles

    @property
    def duration(self):
        return (self.load + self.rest) * self.cycles

    def includes(self, other):
        if not other.rest:
            return other.first_load <= self.first_load
        if not self.rest or self.load != other.load:
            return False
        if other.cycles == 1:
            return other.rest <= self.rest
        return self.rest == other.rest and self.cycles >= other.cycles


class _PrefixCounts:
    """Count covered schedules without materialising the quadratic pairwise coverage matrix."""

    def __init__(self, waves):
        self.continuous = []
        self.first_rest = defaultdict(list)
        self.repeated = defaultdict(list)
        for w in waves:
            if not w.rest:
                self.continuous.append(w.first_load)
            elif w.cycles == 1:
                self.first_rest[w.load].append(w.rest)
            else:
                self.repeated[w.load, w.rest].append(w.cycles)
        for row in (self.continuous, *self.first_rest.values(), *self.repeated.values()):
            row.sort()

    def count(self, w):
        n = bisect_right(self.continuous, w.first_load)
        if w.rest:
            n += bisect_right(self.first_rest.get(w.load, ()), w.rest)
            n += bisect_right(self.repeated.get((w.load, w.rest), ()), w.cycles)
        return n


def consolidate_comparisons(proposals):
    """Keep model discriminators and their original predictions while requesting a shared waveform once."""
    groups = defaultdict(list)
    for order, proposal in enumerate(proposals):
        c = proposal["condition"]
        targets = sorted((a["design_key"], a["target"]) for a in proposal["acquisitions"])
        key = content_sha256([proposal["port"], proposal["acceptance"], targets, {k: c[k] for k in FIXED}])
        w = _Wave(Decimal(str(c["load_s"])), Decimal(str(c["rest_s"])), c["cycles"])
        groups[key].append((order, w, proposal))
    output = []
    for items in groups.values():
        keep = []
        for order, w, p in sorted(items, key=lambda item: (-item[1].duration, item[0])):
            group = next((entry for outer, entry in keep if outer.includes(w)), None)
            if group is None:
                group = []
                keep.append((w, group))
            group.append((order, p))
        for _, group in keep:
            _, longest = group[0]
            card = dict(longest)
            card["query_ids"] = sorted({q for _, item in group for q in item["query_ids"]})
            card["comparison_points"] = [
                {k: item[k] for k in ("id", "condition", "query_ids", "predictions", "reason", "acquisitions")}
                for _, item in sorted(group)
            ]
            output.append((min(order for order, _ in group), card))
    return [card for _, card in sorted(output)]


def _assessment(e, specimen):
    records = [r for r in e.get("records", ()) if r.get("matched")]
    # Each record was assessed with the complete archive (duplicate/run origin and calibration checks still apply).
    if specimen is not None:
        records = [r for r in records if r.get("unit_id") == specimen]
    accepted_failures = set(e.get("failed_ids", ()))
    measured = [r for r in records if r.get("origin") == "measured" and _text(r.get("unit_id"))]
    failed = [r["id"] for r in measured if r.get("physical_status") == "FAIL" and r["id"] in accepted_failures]
    if failed:
        return "FAIL", records, failed
    accepted_passes = set(e.get("validated_ids", ()))
    passed = [
        r["id"]
        for r in measured
        if r.get("physical_status") == "PASS"
        and r.get("complete")
        and r.get("qualified_acquisition")
        and r.get("independent_validation")
        and r.get("role") == "validation"
        and r["id"] in accepted_passes
    ]
    unresolved = set(e.get("unresolved_validation_ids", ()))
    if passed and not e.get("unmeasured_limits") and not any(r["id"] in unresolved for r in records):
        return "PASS", records, passed
    return "UNKNOWN", records, []


def link_source_scope(plan, scope):
    """Keep unmapped, revised or external source requirements visible without scheduling an unrelated dynamometer run."""
    outstanding = set(scope.get("open_ids", ()))
    plan["source_scope_status"] = scope.get("status")
    plan["outside_duty_requirements"] = [
        dict(row) for row in scope.get("source_lines", ()) if row["line_id"] in outstanding
    ]
    if outstanding:
        plan["summary"] += f" · 원본 요구 별도 검토 {len(outstanding)}건"
        if plan["status"] in ("RFQ_RESOLVED", "RESOLVED_SCOPE"):
            plan["status"] = "OPEN_SOURCE_SCOPE"
            plan["next_action"] = "남은 원본 요구의 전용 시험 또는 변경된 운전 조건을 연결하세요. " + ", ".join(
                sorted(outstanding)
            )


def _not_ready(c, info, limits, e, acceptance, specimen):
    conditions = [k for k in (*FIXED, "load_s", "rest_s", "cycles") if c.get(k) is None]
    if conditions:
        return ["요구 운전 조건을 확정하세요. " + ", ".join(conditions)], False
    if (c["initial"] or {}).get("kind") not in ("equilibrium", "steady_state_at", "node_temperatures"):
        return ["재현 가능한 초기 열 상태를 지정하세요."], False
    initial = c["initial"]
    if initial["kind"] == "steady_state_at" and any(initial.get(k) is None for k in ("speed_rpm", "torque_Nm")):
        return ["시험 전 정상상태의 사전부하 속도와 부호 있는 토크를 지정하세요."], False
    if initial["kind"] == "node_temperatures" and not initial.get("nodes_C"):
        return ["초기 열 상태의 관리 노드별 온도를 지정하세요."], False
    tasks = []
    if initial["kind"] == "node_temperatures":
        nodes = initial["nodes_C"]
        if set(nodes) != {"winding", "junction"} or any(
            not isinstance(v, list) or len(v) != 1 for v in nodes.values()
        ):
            tasks.append("지정한 내부 열 상태를 확인할 계측 근거와 초기화 절차를 별도로 확보하세요.")
    if info.get("origin") not in DESIGN_ORIGINS or info.get("catalog_origin") == "synthetic":
        tasks.append("실제 조립체·제어·DC 전원 자료를 등록하고 설계 지문을 다시 계산하세요.")
    if not all(_text(info["identity"].get(k)) for k in REVISIONS):
        tasks.append("시험품의 조립 개정과 제어 펌웨어 개정을 확인하세요.")
    if specimen is None:
        tasks.append("시험할 시편 일련번호와 설치 상태를 지정하세요.")
    if (
        acceptance.get("port") != OUTPUT_PORT
        or acceptance.get("origin") not in LIMIT_ORIGINS
        or not _text(acceptance.get("source"))
        or any(acceptance.get(k) is None for k in TOLS)
    ):
        tasks.append("공급 출력축, RFQ 허용대와 승인 출처를 확인하세요.")
    if any(limits.get(k) is None for k in ("winding_C", "junction_C")):
        tasks.append("시험에 적용할 권선·접합 온도 정격을 확보하세요.")
    if e.get("unmeasured_limits"):
        tasks.append(
            "추가 관리 노드의 계측과 별도 인수 결과를 연결하세요. " + ", ".join(e["unmeasured_limits"])
        )
    return tasks, True


def _question(c, row, query_ids, info, specimen, acceptance, *, suggested=False):
    e = row["evidence"]
    physical, records, proved = _assessment(e, specimen)
    if suggested and physical == "PASS" and e["status"] != "PASS":
        # Suggesting an available prior article must never discard an unresolved observation on another unit.
        physical, proved = "UNKNOWN", []
    observed = (
        e["observed_status"]
        if specimen is None
        else next((s for s in ("FAIL", "PASS") if any(r["status"] == s for r in records)), "UNKNOWN")
    )
    tested_units = sorted({r["unit_id"] for r in records if r["id"] in proved and _text(r.get("unit_id"))})
    ids = [r["id"] for r in records]
    sources = [r["id"] for r in records if r.get("origin") != "measured"]
    state = {"PASS": "VERIFIED", "FAIL": "REFUTED", "UNKNOWN": "DEFERRED"}[physical]
    tasks, valid = _not_ready(c, info, row.get("limits") or {}, e, acceptance, specimen)
    if suggested and physical == "UNKNOWN":
        tasks.append(f"기존 근거의 동일 시편 {specimen}의 현재 상태와 재사용 가능 여부를 확인하세요.")
    if physical == "UNKNOWN" and any(
        r.get("origin") == "measured"
        and r.get("complete")
        and r.get("role") == "validation"
        and not r.get("qualified_acquisition")
        for r in records
    ):
        tasks.insert(0, "기존 원시 기록의 시험품·계측 교정·센서 대상·시간 근거부터 확인하고 재평가하세요.")
    if not valid:
        state = "PREREQUISITES"
    reason = (
        "같은 취득 이력을 현재 요구에 재평가한 실물 근거를 참조하세요."
        if proved
        else "등록 파형은 실물 인수의 남은 질문을 닫지 않습니다."
        if sources
        else "요구한 시편·구성·부하 이력을 충족하는 독립 실측이 필요합니다."
    )
    key = content_sha256(
        {
            "design_key": row["design_key"],
            "identity": info["identity"],
            "specimen_id": specimen,
            "port": info["port"],
            "condition": c,
        }
    )
    q = {
        "id": key,
        "design_id": row["design_id"],
        "design_ids": [row["design_id"]],
        "design_key": row["design_key"],
        "specimen_id": specimen,
        "specimen_selection": "prior_evidence"
        if suggested
        else "user"
        if specimen is not None
        else "unassigned",
        "all_specimens_status": e["status"],
        "identity": info["identity"],
        "port": info["port"],
        "query_ids": list(query_ids),
        "condition": c,
        "physical_status": physical,
        "observed_status": observed,
        "model_status": row["status"],
        "state": state,
        "card_id": None,
        "reason": reason,
        "source_capture_ids": ids,
        "qualified_capture_ids": proved,
        "tested_specimens": tested_units,
        "limits": row.get("limits") or {},
        "prerequisites": tasks,
        "other_specimen_capture_ids": [
            r["id"]
            for r in e.get("records", ())
            if specimen is not None and r.get("matched") and r.get("unit_id") != specimen
        ],
        "other_design_capture_count": e.get("other_design_count", 0),
        "scope": "지정한 시편" if specimen else "원자료에 식별된 시험품에서 확인한 조건",
        "next_action": tasks[0] if tasks and not proved else reason,
    }
    return q, valid


def _card(q, covered, duration, acceptance):
    c = q["condition"]
    id_ = content_sha256(["duty-independent-acquisition/1", q["id"], acceptance, q["limits"]])
    query_ids = sorted({label for target in covered for label in target["query_ids"]})
    reason = (
        f"독립 취득 1회로 같은 시편·초기상태의 질문 {len(covered)}개에 대해 공통 부하 이력을 재평가할 수 있습니다."
        if len(covered) > 1
        else "해당 시편의 RFQ 부하 이력을 독립 취득해 현재 실측 미확정을 해소합니다."
    )
    rule = (
        "원시 파형을 각 요구 구간으로 다시 잘라 토크·속도·권선·접합 온도와 오차를 대조합니다. 이른 위반은 위반 시각까지 "
        "동일한 이력을 요구하는 긴 질의를 반증할 수 있습니다. 짧은 시험의 성공이나 짧은 요구 이후의 위반은 다른 구간의 결론을 보장하지 않습니다."
    )
    prereqs = q["prerequisites"]
    return {
        "id": id_,
        "title": f"{q['design_id']} · {c['speed_rpm']:g} rpm · {c['torque_Nm']:g} N·m · {c['load_s']:g} s × {c['cycles']}",
        "design_id": q["design_id"],
        "design_ids": list(q["design_ids"]),
        "design_key": q["design_key"],
        "specimen_id": q["specimen_id"],
        "specimen_selection": q["specimen_selection"],
        "identity": q["identity"],
        "port": q["port"],
        "condition": c,
        "query_ids": query_ids,
        "source_capture_ids": sorted({i for target in covered for i in target["source_capture_ids"]}),
        "required_duration_s": float(duration),
        "acceptance": acceptance,
        "temperature_limits_C": q["limits"],
        "prerequisites": prereqs,
        "measure": "동기화한 출력축 속도·토크, 인버터 단자전압, 냉각수·유온, 권선·접합 온도와 부하 시작·끝",
        "decision_rule": rule,
        "reason": reason,
        "covers_question_ids": [target["id"] for target in covered],
        "status": "PREREQUISITES" if prereqs else "PROPOSED",
        "next_action": prereqs[0]
        if prereqs
        else "시험품과 인터록·중단 기준을 확인하고 동기화된 독립 CSV를 취득하세요.",
    }


RESOURCES = {
    "bench": "벤치 및 동력계",
    "instruments": "유효한 교정·범위의 지정 계측기",
    "operator": "유자격 작업자",
}


def _resource_gaps(resources):
    if not isinstance(resources, dict) or set(resources) - set(RESOURCES):
        raise InputValidationError(
            "벤치·계측기·작업자 가용 근거를 지정하세요.", field="test_planning.resources"
        )
    gaps = []
    for key, label in RESOURCES.items():
        record = resources.get(key, {})
        if (
            not isinstance(record, dict)
            or set(record) - {"available", "source"}
            or (record.get("available") is not None and type(record["available"]) is not bool)
            or (record.get("source") is not None and not isinstance(record["source"], str))
        ):
            raise InputValidationError(
                "가용 여부와 확인 출처를 지정하세요.", field="test_planning.resources." + key
            )
        if record.get("available") is False:
            gaps.append(label + "의 가용 일정을 다시 잡으세요.")
        elif record.get("available") is not True or not _text(record.get("source")):
            gaps.append(label + "의 자격·가용 근거를 확인하세요.")
    return gaps


def _prior_articles(points, specimens):
    """Retain one actual article across the direct RFQs. Never choose a survivor to hide an adverse observation."""
    supports, adverse = defaultdict(lambda: defaultdict(set)), set()
    for c, rows, queries in points:
        if not queries:
            continue
        for row in rows:
            name, key = row["design_id"], row["design_key"]
            if name in specimens:
                continue
            e = row["evidence"]
            status, records, ids = _assessment(e, None)
            if status == "FAIL":
                adverse.add(key)
            elif e["status"] == "PASS" and status == "PASS":
                criterion = content_sha256(c)
                accepted = set(ids)
                for rec in records:
                    if rec["id"] in accepted:
                        supports[key][rec["unit_id"]].add(criterion)
    return {
        key: min(counts, key=lambda unit: (-len(counts[unit]), unit))
        for key, counts in supports.items()
        if key not in adverse
    }


def build_plan(condition_rows, acceptance, *, designs, options=None, max_cards=5):
    """Prioritise explicit RFQs, or unresolved exploration when there are no RFQs. No planned run is evidence."""
    metadata = {d["id"]: d for d in designs}
    minutes, basis, specimens, resource_gaps, limit_cards = _options(options, set(metadata), max_cards)
    budget, setup, per_run, swap = (
        minutes[k] for k in ("budget_min", "setup_min", "overhead_min_per_run", "changeover_min")
    )

    def as_dec(x):
        return Decimal(0) if x is None else Decimal(str(x))

    budget_cap, setup_cost, overhead, swap_cost = map(as_dec, (budget, setup, per_run, swap))
    by_id, waves, groups, benches, split, margins = {}, {}, {}, {}, {}, {}
    condition_rows = list(condition_rows)
    suggested = _prior_articles(condition_rows, specimens)
    direct = False
    for c, rows, query_ids in condition_rows:
        direct |= bool(query_ids)
        model_split = {"PASS", "FAIL"} <= {r["status"] for r in rows}
        for row in rows:
            info = metadata[row["design_id"]]
            inferred = row["design_id"] not in specimens and row["design_key"] in suggested
            specimen = suggested[row["design_key"]] if inferred else specimens.get(row["design_id"])
            q, valid = _question(c, row, query_ids, info, specimen, acceptance or {}, suggested=inferred)
            k = q["id"]
            previous = by_id.get(k)
            if previous is not None:
                for value in q["design_ids"]:
                    if value not in previous["design_ids"]:
                        previous["design_ids"].append(value)
                previous["query_ids"] = sorted(set(previous["query_ids"]) | set(query_ids))
                continue
            by_id[k] = q
            if q["physical_status"] != "UNKNOWN" or not valid:
                continue
            q["prerequisites"].extend(resource_gaps)
            if q["prerequisites"]:
                q["next_action"] = q["prerequisites"][0]
            bench = (row["design_key"], info["port"], specimen, *(info["identity"].get(s) for s in REVISIONS))
            benches[k] = bench
            groups[k] = (bench, content_sha256({f: c[f] for f in FIXED}))
            waves[k] = _Wave(Decimal(str(c["load_s"])), Decimal(str(c["rest_s"])), c["cycles"])
            split[k] = model_split
            margin = (row.get("metrics") or {}).get("min_thermal_margin_K")
            margins[k] = abs(margin) if margin is not None else math.inf
    open_ids = set(waves)
    active = {k for k in open_ids if by_id[k]["query_ids"] or not direct}
    used_benches, selected = {}, []
    cost = Decimal(0)
    while active and len(selected) < limit_cards:
        by_group = defaultdict(list)
        for k in active:
            by_group[groups[k]].append(k)
        counts = {group: _PrefixCounts(waves[k] for k in keys) for group, keys in by_group.items()}
        best = None
        for k in active:
            w, bench, q = waves[k], benches[k], by_id[k]
            new_setup = not selected
            changeover = bool(selected) and bench not in used_benches
            extra = w.duration / 60 + overhead + setup_cost * new_setup + swap_cost * changeover
            if budget is not None and cost + extra > budget_cap:
                continue
            # An RFQ list defines the plan's scope. Prefix count represents questions, never probability of success.
            rank = (
                -counts[groups[k]].count(w),
                bool(q["prerequisites"]),
                extra if budget is not None else 0,
                not split[k],
                margins[k],
                extra,
                k,
            )
            if best is None or rank < best[0]:
                best = rank, k, extra
        if best is None:
            break
        _, k, extra = best
        covered = sorted(i for i in open_ids if groups[i] == groups[k] and waves[k].includes(waves[i]))
        q = by_id[k]
        card = _card(q, [by_id[i] for i in covered], waves[k].duration, acceptance or {})
        selected.append((benches[k], card))
        used_benches.setdefault(benches[k], len(used_benches))
        for i in covered:
            target = by_id[i]
            target.update(
                card_id=card["id"],
                state="PREREQUISITES" if card["prerequisites"] else "PLANNED",
                reason="같은 시편·초기 상태의 시험에서 공통 부하 구간을 취득한 뒤 다시 판정합니다.",
                next_action=card["next_action"],
            )
        active.difference_update(covered)
        open_ids.difference_update(covered)
        cost += extra
    # Order chosen runs by article/build, preserving the priority order inside each block. Restore the specified
    # initial condition before *every* run. The changeover estimate therefore incurs one charge between groups.
    cards = [card for _, card in sorted(selected, key=lambda pair: used_benches[pair[0]])]
    previous = None
    for index, card in enumerate(cards):
        block = (card["design_key"], card["specimen_id"], tuple(card["identity"].get(k) for k in REVISIONS))
        allocation = {
            "run_min": float(Decimal(str(card["required_duration_s"])) / 60),
            "overhead_min_per_run": per_run,
            "setup_min": setup if index == 0 else 0.0,
            "changeover_min": swap if previous is not None and previous != block else 0.0,
        }
        known = finite("test_planning.run_cost_min", sum(as_dec(v) for v in allocation.values()))
        card["cost"] = dict(allocation, known_lower_bound_min=known)
        card["estimated_min"] = known if None not in allocation.values() else None
        previous = block
    run_s = sum((Decimal(str(card["required_duration_s"])) for card in cards), Decimal(0))
    changes = max(0, len(used_benches) - 1)
    unknown_terms = []
    if cards:
        if setup is None:
            unknown_terms.append("setup_min")
        if per_run is None:
            unknown_terms.append("overhead_min_per_run")
        if changes and swap is None:
            unknown_terms.append("changeover_min")
    for k in open_ids:
        target = by_id[k]
        if direct and not target["query_ids"]:
            reason = "명시된 RFQ 질문을 먼저 검토합니다. 이 탐색 조건의 실물 질문은 남아 있습니다."
        elif len(cards) >= limit_cards:
            reason = f"이번 계획의 취득 {limit_cards}회 상한에 도달했습니다."
        else:
            reason = "알려진 취득·준비 시간만으로 남은 벤치 예산을 초과합니다."
        target.update(
            reason=reason, next_action=target["prerequisites"][0] if target["prerequisites"] else reason
        )
    questions = list(by_id.values())
    states = Counter(q["state"] for q in questions)
    open_questions = [q for q in questions if q["physical_status"] == "UNKNOWN"]
    focus = [q for q in open_questions if q["query_ids"]] if direct else open_questions
    run_total = finite("test_planning.run_time_s", run_s)
    known_total = finite("test_planning.known_lower_bound_min", cost)
    title = f"독립 취득 {len(cards)}회 · 부하·휴지 {run_total:g} s · " + (
        f"실측 미확정 RFQ {len(focus)}건 · 탐색 {len(open_questions) - len(focus)}건"
        if direct
        else f"실측 미확정 {len(focus)}건"
    )
    if not focus:
        status = "RFQ_RESOLVED" if direct and open_questions else "RESOLVED_SCOPE"
        action = "질의가 참조한 실제 시험품·설계 개정과 원자료 근거를 검토하세요."
    elif not cards:
        status = "BUDGET_LIMITED" if active else "PREREQUISITES"
        action = next((q["reason"] for q in focus if q["state"] == "DEFERRED"), focus[0]["next_action"])
    elif any(c["prerequisites"] for c in cards):
        status = "PREREQUISITES"
        action = cards[0]["next_action"]
    elif budget is not None and unknown_terms:
        status = "BUDGET_UNCONFIRMED"
        action = "초기 준비·시험별 복원·교체 시간 중 미입력 항목을 확인한 뒤 벤치 배정을 확정하세요."
    else:
        status = "PROPOSED"
        action = cards[0]["next_action"]
    return {
        "status": status,
        "summary": title,
        "next_action": action,
        "counts": dict(states),
        "cards": cards,
        "questions": questions,
        "rfq_open_count": sum(bool(q["query_ids"]) for q in open_questions),
        "suggested_specimens": suggested,
        "unassigned_open_count": sum(q["card_id"] is None for q in open_questions),
        "selection_basis": "현재 RFQ 질문을 우선하고, 동일 이력을 재평가할 수 있는 질문 수, 선행조건, 예산이 있을 때 추가 소요시간, 모델 판정 차이와 열 여유 순으로 선택합니다.",
        "budget": {
            "budget_min": budget,
            "setup_min": setup,
            "overhead_min_per_run": per_run,
            "overhead_basis": basis,
            "changeover_min": swap,
            "changeovers": changes,
            "card_limit": limit_cards,
            "planned_runs": len(cards),
            "run_time_s": run_total,
            "known_lower_bound_min": known_total,
            "estimated_min": known_total if not unknown_terms else None,
            "remaining_min": float(budget_cap - cost) if budget is not None and not unknown_terms else None,
            "unknown_cost_terms": unknown_terms,
        },
        "resource_gaps": resource_gaps,
        "scope": "각 시험품에서 부하·통전 휴지와 초기상태 복원을 포함해 따로 취득합니다. 예상 비용은 입력한 벤치 시간입니다. 실물 인수는 취득·교정·재평가 후 시험한 시편과 구간에서 성립합니다.",
    }
