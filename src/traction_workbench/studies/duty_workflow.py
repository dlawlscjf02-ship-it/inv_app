"""Carry a selected bill of materials into a duty study and reuse original acquisitions across RFQs."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import errno
import json
import os
from pathlib import Path

from ..errors import InputValidationError
from ..files import load_json_file, write_file
from ..identity import content_sha256
from ..validation import finite
from .inverse_design import selected_catalog
from .supplier_offer import OUTPUT_PORT, wording_checks
from .workbook import fingerprint

LIBRARY = "twb-duty-evidence-library/1"
CONDITION_FIELDS = {"output_speed_rpm": "speed_rpm", "output_torque_Nm": "torque_Nm",
                    "dc_terminal_V": "dc_V", "coolant_temp_C": "coolant_C", "oil_temp_C": "oil_C"}
EQUILIBRIUM = {"equilibrium_at_coolant", "coolant_equilibrium"}


def catalog_design(source, candidate, *, label=None, current_limit_A=None):
    """Give the same parts and controller scenario the same physical identity in every RFQ."""
    catalog = selected_catalog(source, candidate)
    cap = None if current_limit_A is None else finite("current_limit_A", current_limit_A)
    if cap is not None and cap < 0:
        raise InputValidationError("제어 전류 상한은 0 이상이어야 합니다.", field="current_limit_A")
    name = candidate if cap is None else f"{candidate} · {cap:g} A peak"
    design = {"id": label or name, "catalog": catalog, "control": {"current_limit_A_peak": cap}}
    if catalog["origin"] == "synthetic":
        design["revision"] = "synthetic-BOM-" + content_sha256(catalog)[:12]
        design["control"]["revision"] = "synthetic-catalogue-current-limit" if cap is None else "synthetic-current-study"
    return design


def from_inverse(inverse_input, baseline_candidate, alternative_candidate, project=None, *, alternative_limit_A=None):
    """Start a comparison with the source RFQ's output port and signed conditions.

    The exploration durations are study settings. Only a complete finite hold is also a customer query.
    """
    baseline = catalog_design(inverse_input, baseline_candidate)
    alternative = catalog_design(inverse_input, alternative_candidate, current_limit_A=alternative_limit_A)
    if baseline["id"] == alternative["id"]:
        raise InputValidationError("다른 부품 조합 또는 변경할 제어 전류 상한을 지정하세요.", field="alternative")
    offer = inverse_input["offer"]
    profiles, queries, lines, holds = _transfer_lines(offer)
    durations = sorted(set([min(holds) / 2, *holds, max(holds) * 1.5])) if holds else [5., 15., 30.]
    return {"schema": "twb-duty-envelope/1", "baseline_id": baseline["id"], "designs": [baseline, alternative],
            "profiles": profiles, "durations_s": durations, "resolution_s": (durations[-1] - durations[0]) / 12,
            "queries": queries, "evidence": {"captures": []}, "acceptance": {"port": OUTPUT_PORT},
            "source_rfq": {"id": offer["rfq_id"], "revision": offer["revision"], "rfq_sha256": content_sha256(offer),
                           "catalog_sha256": content_sha256(inverse_input["catalog"]),
                           "selected": [baseline_candidate, alternative_candidate], "lines": lines,
                           "assumptions": ["탐색 프로파일은 냉각수 평형에서 단회 부하로 시작합니다.",
                                           "유지시간 격자와 분해능은 편집 가능한 탐색 설정입니다.",
                                           "고객 질의에는 명시된 유한 유지시간만 옮깁니다. 나머지 요구는 원본 RFQ에서 검토합니다."]}}


def _transfer_lines(offer):
    profiles, queries, lines, holds = [], [], [], []
    for line in offer["lines"]:
        row = {"id": line["id"], "usage": "external", "reason": "", "text": line.get("text", "")}
        lines.append(row)
        missing = [field for field in CONDITION_FIELDS if line.get(field) is None]
        if line.get("output_port") != OUTPUT_PORT or missing or line.get("scope") not in ("static", "duration"):
            row["reason"] = "별도 검토할 공급 포트·요구 종류 또는 누락된 조건" + (" · " + ", ".join(missing) if missing else "")
            continue
        profile = {dst: finite(src, line[src]) for src, dst in CONDITION_FIELDS.items()}
        profile.update(id=line["id"], rest_s=0., cycles=1, initial={"kind": "equilibrium"})
        profiles.append(profile)
        row.update(usage="exploration", reason="냉각수 평형에서 단회 부하를 가하는 탐색 조건")
        open_wording = wording_checks(line, "e_axle", offer)
        if open_wording:
            row["reason"] += " · " + " ".join(c["detail"] for c in open_wording)
            continue
        duration = line.get("duration_s")
        if line["scope"] != "duration" or type(duration) not in (int, float) or duration <= 0:
            continue
        holds.append(finite("duration_s", duration))
        explicit_start = line.get("initial_state") in EQUILIBRIUM and all(
            line.get(key) is None or line[key] == profile["coolant_C"] for key in ("winding_temp_C", "magnet_temp_C"))
        if not explicit_start:
            row["reason"] += " · RFQ의 초기 열상태를 별도로 확인해야 합니다."
            continue
        if any(line.get(key) is not None for key in ("max_loss_W", "min_efficiency")):
            row["reason"] += " · 추가 요구는 원본 RFQ에서 판정합니다."
            continue
        queries.append(dict(profile, load_s=duration))
        row.update(usage="duty_query", reason="RFQ에 명시된 출력축·경계온도·유지시간의 단회 요구",
                   condition_sha256=content_sha256({k: v for k, v in queries[-1].items() if k != "id"}))
    if not profiles:
        raise InputValidationError("이 RFQ에는 출력축 속도·토크, 단자 전압, 냉각수·오일 온도가 명시된 운전점이 없습니다.",
                                   field="offer.lines")
    return profiles, queries, lines, holds


def source_changes(body, parent):
    source = body.get("source_rfq")
    if not isinstance(source, dict):
        return ["source_rfq"]
    result = parent["result"]
    changes = [key for key in ("rfq_sha256", "catalog_sha256") if source.get(key) != result.get(key)]
    changes.extend(key for key, original in (("id", result["rfq_id"]), ("revision", result["revision"]))
                   if source.get(key) != original)
    selected = source.get("selected")
    candidate_ids = {c["id"] for c in result["candidates"]}
    if (not isinstance(selected, list) or len(selected) != 2 or
            any(not isinstance(s, str) or s not in candidate_ids for s in selected)):
        changes.append("selected")
    lines = _transfer_lines(parent["task"]["input"]["offer"])[2]
    supplied = source.get("lines")
    # 0.8 receipts did not store the direct condition digest. Reconstruct it from the archived RFQ.
    legacy = [{k: v for k, v in line.items() if k != "condition_sha256"} for line in lines]
    if supplied != lines and supplied != legacy:
        changes.append("lines")
    return changes


def parent_context(parent, body, project):
    """Build worker arguments from one immutable upstream run. Editable RFQ text never supplies a verdict."""
    changes = source_changes(body, parent)
    if changes:
        raise InputValidationError("원본 RFQ 인계 내역이 저장 실행과 다릅니다. " + ", ".join(changes))
    req = parent["task"]["input"]
    candidates = {c["id"]: c for c in parent["result"]["candidates"]}
    catalogs = {}
    scopes = {line["id"]: line.get("scope") for line in req["offer"]["lines"]}
    for name in dict.fromkeys(body["source_rfq"]["selected"]):
        original = catalog_design(req, name)
        rows = {}
        for point in candidates[name]["points"]:
            status = point["status"] if point["status"] in ("PASS", "FAIL") else "UNKNOWN"
            issue = next((c for c in point["checks"] if c["status"] != "PASS" and
                          (status != "FAIL" or c["status"] == "FAIL")), None)
            reason = (f"{issue['label']} · {issue.get('detail') or issue['status']}" if issue else
                      "원본 역설계 실행에서 이 조합의 명시 제약을 모두 계산해 충족했습니다.")
            rows[point["line_id"]] = {"status": status, "reason": reason, "run_id": parent["id"], "candidate_id": name,
                                      "scope": scopes[point["line_id"]],
                                      "current_A_peak": point["metrics"].get("witness_current_peak_A")}
        catalogs[content_sha256(original["catalog"])] = {"revision": original.get("revision"), "rows": rows,
                                                         "control": original["control"]}
    return {"lines": _transfer_lines(req["offer"])[2], "catalogs": catalogs,
            "dc_sha256": content_sha256(project.sections["dc_source"])}


def model_rows(parent, design):
    """Reuse exact BOM static minima under the stated current policy. A hold requires its own thermal replay."""
    from .duty_physics import current_cap_check
    catalog = parent["catalogs"].get(content_sha256(design.get("catalog")))
    if not catalog or catalog["revision"] != design.get("revision"):
        return {}
    control = design.get("control") or {}
    if control.get("policy", "minimum_current") != "minimum_current":
        return {}
    cap = control.get("current_limit_A_peak")
    rows = {}
    for name, original in catalog["rows"].items():
        row = {k: original[k] for k in ("status", "reason", "run_id", "candidate_id")}
        if original["scope"] == "static":
            row["required_current_A_peak"] = original["current_A_peak"]
        if cap is not None:
            peak = original["current_A_peak"]
            if original["scope"] != "static":
                row.update(status="UNKNOWN", basis="direct_replay",
                           reason="제어 변경 후 원래 부하 이력으로 지속시간·온도를 다시 계산해야 합니다.")
            elif peak is None:
                if row["status"] != "FAIL":
                    row.update(status="UNKNOWN", reason="원본 운전점의 최소전류 근거가 없어 제어 상한을 비교할 수 없습니다.")
            else:
                check = current_cap_check(peak, cap)
                if check["status"] == "FAIL":
                    row["status"] = "FAIL"
                row["reason"] += f" · 원본 최소전류 {peak:.6g} A peak, 변경 제어 상한 {cap:g} A peak ({check['status']})"
        rows[name] = row
    return rows


def repair_source_check(parent, body):
    """Keep every source requirement that will not be solved directly in this particular repair trial."""
    from .duty_envelope import _condition
    if parent is None:
        return None
    queries = {q["id"]: content_sha256(_condition(q, query=True)) for q in body.get("queries", [])}

    def check(design):
        prior = model_rows(parent, design)
        requirements = []
        for line in parent["lines"]:
            name = line["id"]
            if line["usage"] == "duty_query":
                if queries.get(name) == line["condition_sha256"]:
                    continue
                row = {"status": "UNKNOWN", "reason": "원본과 현재 질의 조건이 다릅니다."}
            else:
                row = prior.get(name, {"status": "UNKNOWN", "reason": "이 조립체의 원본 요구 해석 근거가 필요합니다."})
            requirements.append({"id": name, **row})
        states = [r["status"] for r in requirements]
        status = "FAIL" if "FAIL" in states else "UNKNOWN" if "UNKNOWN" in states else "PASS"
        return {"scope": "original_untransferred", "status": status, "requirements": requirements}
    return check


def fork_repair(study, option_id):
    """Open a derived study with the verified change pending. Retain the parent inputs, evidence and decisions."""
    from .decision_flows import current
    from .duty_repair import materialize
    from .workbook import Study
    run = current(study, "duty_envelope")
    task = run["task"]
    body = task["input"]
    policy = body.get("repair_policy")
    plans = run["result"].get("repairs") or {}
    if not policy or not any(r["id"] == option_id for group in ("design_options", "requirement_options")
                             for r in plans.get(group, [])):
        raise InputValidationError("현재 실행에서 검산한 변경안 ID를 선택하세요.", field="option_id")
    ref = task.get("sources", {}).get("inverse_design")
    linked = None
    if ref:
        parent = next(r for r in study.runs if r["id"] == ref)
        linked = parent_context(parent, body, study.project)
    revised = materialize(body, study.project, policy, option_id, source_check=repair_source_check(linked, body))
    revised.pop("repair_policy", None)
    derived = Study.from_dict(study.to_dict())
    derived.set_task("duty_envelope", revised, task["question"], task.get("sources"),
                     basis=f"변경안 {option_id} · 원본 실행 {run['id']}")
    return derived


def revalidate(study):
    """Replay the dependency chain into a new study, keeping edits to duties, raw captures and earlier choices."""
    from .workbook import Study, changed_paths
    kind = "duty_envelope"
    if kind not in study.tasks:
        raise InputValidationError("재검증할 운전 영역 입력이 없습니다.", field=kind)
    derived = Study.from_dict(study.to_dict())
    history = {r["id"]: r for r in derived.runs}
    refreshed = {}

    def refresh(task_kind, task):
        sources = {}
        for name, ref in task.get("sources", {}).items():
            if ref not in refreshed:
                original = history[ref]["task"]
                edited = derived.tasks.get(name)
                if edited is None or original["input"] != edited["input"]:
                    paths = changed_paths(original["input"], (edited or {}).get("input"), name)
                    raise InputValidationError("원본 요구 또는 카탈로그가 수정되었습니다. 변경한 원본으로 새로 인계하세요. "
                                               + ", ".join(paths[:4]), field=name)
                refreshed[ref] = refresh(name, original)["id"]
            sources[name] = refreshed[ref]
        derived.set_task(task_kind, task["input"], task["question"], sources, task.get("basis"))
        return derived.run(task_kind)

    refresh(kind, derived.tasks[kind])
    return derived


def export_evidence(body):
    """A portable library contains acquisitions, never inherited decisions or customer tolerances."""
    from .duty_evidence import merge_evidence as combine
    evidence = combine({"captures": []}, body.get("evidence", {"captures": []}))
    return {"schema": LIBRARY, "sha256": fingerprint(evidence), "evidence": deepcopy(evidence)}


def merge_evidence(body, portable_evidence):
    from .duty_evidence import merge_evidence as combine
    if (not isinstance(portable_evidence, dict) or portable_evidence.get("schema") != LIBRARY
            or set(portable_evidence) != {"schema", "sha256", "evidence"}
            or portable_evidence["sha256"] != fingerprint(portable_evidence["evidence"])):
        raise InputValidationError("운전 영역 시험 자료의 형식 또는 내용 지문이 일치하지 않습니다.", field="library")
    evidence = combine(body.get("evidence", {"captures": []}), portable_evidence["evidence"])
    return {**body, "evidence": evidence}


def carry_forward(study, new_body):
    """Reissue the signed RFQ at its new revision and preserve separately entered engineering questions."""
    from .duty_envelope import MAX_QUERIES, _condition
    previous = study.tasks.get("duty_envelope")
    if previous is None:
        return new_body
    old = previous["input"]
    body = merge_evidence(new_body, export_evidence(old))
    old_source = old.get("source_rfq") or {}
    source = body["source_rfq"]
    if not old_source or source["id"] != old_source.get("id"):
        return body
    old_ref = previous.get("sources", {}).get("inverse_design")
    prior = next((r for r in study.runs if r["id"] == old_ref), None)
    current = study.latest("inverse_design")
    # Suppliers can use the same RFQ number for distinct customers. A new contract starts with its own duties.
    if source["rfq_sha256"] != old_source.get("rfq_sha256"):
        if not prior or not current or (prior["result"]["rfq_sha256"] != old_source.get("rfq_sha256") or
                current["result"]["rfq_sha256"] != source["rfq_sha256"] or
                prior["task"]["input"]["offer"]["customer"] != current["task"]["input"]["offer"]["customer"]):
            return body
    previous_lines = (_transfer_lines(prior["task"]["input"]["offer"])[2] if prior else old_source.get("lines", []))
    if source["rfq_sha256"] == old_source.get("rfq_sha256") and old.get("acceptance"):
        body["acceptance"] = deepcopy(old["acceptance"])
    previous_direct = {r["id"]: r.get("condition_sha256") for r in previous_lines if r.get("usage") == "duty_query"}
    by_name = {q["id"]: content_sha256(_condition(q, query=True)) for q in body["queries"]}
    reserved = {r["id"] for r in source["lines"]}
    queries, carried = list(body["queries"]), []
    for q in old.get("queries", []):
        name = q["id"]
        digest = content_sha256(_condition(q, query=True))
        if name in previous_direct and digest == previous_direct[name]:
            continue  # The signed new revision owns changed, retained and retired originals.
        if by_name.get(name) == digest:
            continue
        target = name
        if target in reserved or target in by_name:
            target = name + " · 이전 연구 추가 조건"
            i = 2
            while target in reserved or target in by_name:
                target = f"{name} · 이전 연구 추가 조건 {i}"
                i += 1
        queries.append({**deepcopy(q), "id": target})
        by_name[target] = digest
        carried.append({"from": name, "id": target, "condition_sha256": digest})
    if len(queries) > MAX_QUERIES:
        raise InputValidationError(f"새 원문과 이전 연구 추가 조건이 {MAX_QUERIES}행을 넘습니다. 연구를 나누세요.", field="queries")
    if carried:
        source = {**source, "carried_queries": carried, "prior_rfq_sha256": old_source["rfq_sha256"]}
    return {**body, "queries": queries, "source_rfq": source}


@contextmanager
def _library_writer(path):
    # Use a stable inode beside the atomically replaced library. Process exit releases the OS lock.
    with path.with_name("." + path.name + ".lock").open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                if handle.tell() == 0:
                    handle.write(b"\0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            raise InputValidationError("다른 세션이 시험 자료를 저장하고 있습니다. 완료 후 다시 저장하세요.", field="library") from exc
        yield


def save_library(body, path):
    """Merge all acquisitions atomically; an interrupted writer cannot discard earlier records or block a retry."""
    path = Path(path).resolve()
    with _library_writer(path):
        if path.exists():
            original = load_json_file(path)
            # Keep the team's existing acquisition order for repeated imports and exports.
            validated = merge_evidence({"evidence": {"captures": []}}, original)
            body = merge_evidence(validated, export_evidence(body))
            combined = export_evidence(body)
            if original == combined:
                return combined
        else:
            combined = export_evidence(body)
        write_file(path, json.dumps(combined, ensure_ascii=False, allow_nan=False, indent=2) + "\n")
        return combined


def with_query(body, name, condition):
    if not isinstance(name, str) or not name.strip() or not isinstance(condition, dict):
        raise InputValidationError("고객 질의 이름과 운전 조건 객체를 지정하세요.", field="query")
    if condition.get("id", name) != name:
        raise InputValidationError("파일의 질의 ID와 지정한 이름이 다릅니다.", field="query.id")
    queries = [q for q in body.get("queries", []) if q["id"] != name]
    return {**body, "queries": [*queries, {**condition, "id": name}]}
