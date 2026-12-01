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
        open_wording = wording_checks(line, "e_axle")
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
        row.update(usage="duty_query", reason="RFQ에 명시된 출력축·경계온도·유지시간의 단회 요구")
    if not profiles:
        raise InputValidationError("이 RFQ에는 출력축 속도·토크, 단자 전압, 냉각수·오일 온도가 명시된 운전점이 없습니다.",
                                   field="offer.lines")
    durations = sorted(set([min(holds) / 2, *holds, max(holds) * 1.5])) if holds else [5., 15., 30.]
    return {"schema": "twb-duty-envelope/1", "baseline_id": baseline["id"], "designs": [baseline, alternative],
            "profiles": profiles, "durations_s": durations, "resolution_s": (durations[-1] - durations[0]) / 12,
            "queries": queries, "evidence": {"captures": []},
            "source_rfq": {"id": offer["rfq_id"], "revision": offer["revision"], "rfq_sha256": content_sha256(offer),
                           "catalog_sha256": content_sha256(inverse_input["catalog"]),
                           "selected": [baseline_candidate, alternative_candidate], "lines": lines,
                           "assumptions": ["탐색 프로파일은 냉각수 평형에서 단회 부하로 시작합니다.",
                                           "유지시간 격자와 분해능은 편집 가능한 탐색 설정입니다.",
                                           "고객 질의에는 명시된 유한 유지시간만 옮깁니다. 나머지 요구는 원본 RFQ에서 검토합니다."]}}


def source_changes(body, parent):
    source = body.get("source_rfq")
    if not isinstance(source, dict):
        return ["source_rfq"]
    return [key for key in ("rfq_sha256", "catalog_sha256") if source.get(key) != parent["result"].get(key)]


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
