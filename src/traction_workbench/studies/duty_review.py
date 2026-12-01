"""Traceable projections of duty results for the desktop, offline engineering report and CSV."""
from __future__ import annotations

from collections import defaultdict
from html import escape

from ..identity import content_sha256
from .review import STATUS, _table, at_path, display

CATEGORIES = (("gained", "새로 충족"), ("lost", "충족 상실"), ("common_pass", "공통 충족"),
              ("common_fail", "공통 위반"), ("undetermined", "비교 미확정"))
METRICS = (("winding_peak_C", "권선 피크 (°C)"), ("junction_peak_C", "접합 피크 (°C)"),
           ("min_thermal_margin_K", "최소 열 여유 (K)"), ("current_peak_A", "상 피크 전류 (A)"),
           ("delivered_torque_Nm", "전달 출력축 토크 (N·m)"))
BOUNDARY_FIELDS = (("longest_sampled_pass_s", "최장 충족 표본 (s)"), ("first_sampled_fail_s", "최초 위반 표본 (s)"),
                   ("resolution_s", "시간 해상도 (s)"), ("transitions", "인접 판정 전환"), ("unknown_s", "미확정 표본 (s)"))


def _row(result, label, *path):
    return {"label": label, "path": list(path), "value": at_path(result, path)}


def _point_rows(result, group):
    for i, entry in enumerate(result[group]):
        key = entry["id"] if group == "queries" else entry["profile_id"]
        prefix = f"{key} · {entry['condition']['load_s']:g} s"
        yield _row(result, f"{prefix} · 시험 조건", group, i, "condition")
        for j, design in enumerate(entry["results"]):
            path = (group, i, "results", j)
            title = prefix + " · " + design["design_id"] + " · "
            for field, label in (("status", "모델 판정"), ("limiter", "지배 제약"), ("detail", "판정 근거"),
                                 ("design_key", "제품·제어·전원 지문")):
                yield _row(result, title + label, *path, field)
            for field, label in METRICS:
                if field in design["metrics"]:
                    yield _row(result, title + label, *path, "metrics", field)
            for field, label in (("first_limit", "모델 최초 한계와 발생 시각"), ("peaks", "부품별 피크·시각·회수"),
                                 ("limits", "시험과 대조한 제품의 온도 한계")):
                if field in design:
                    yield _row(result, title + label, *path, field)
            evidence = design["evidence"]
            for field, label in (("observed_status", "관측 판정"), ("status", "실측 판정"),
                                 ("matched_ids", "적용 시험"), ("model_observation_conflict", "계산·관측 불일치"),
                                 ("model_conflict", "계산·실측 불일치")):
                if field in evidence:
                    yield _row(result, title + label, *path, "evidence", field)
        yield _row(result, prefix + " · 기준안 대비", group, i, "comparisons")


def cell_evidence(result):
    """CSV carries the complete grid; the desktop loads each selected result directly."""
    return _point_rows(result, "cells")


def build(result):
    baseline = result["baseline_id"]
    rows = [_row(result, label, key) for key, label in (
        ("baseline_id", "비교 기준 설계"), ("scope", "적용 범위"), ("stats", "평가한 운전 조건"))]
    if result.get("source_rfq"):
        rows.append(_row(result, "원본 RFQ · 요구별 적용 범위와 가정", "source_rfq"))
    for i, design in enumerate(result["designs"]):
        rows.append(_row(result, design["id"] + " · 제품·제어·전원 지문", "designs", i, "design_key"))
    comparisons = {c["design_id"]: c["counts"] for c in result["comparisons"]}
    status_counts = result["stats"].get("baseline_status_counts")
    if status_counts is None:
        unique = {content_sha256(c["condition"]): c for c in result["cells"]}
        states = [r["status"] for c in unique.values() for r in c["results"] if r["design_id"] == baseline]
        status_counts = {s: states.count(s) for s in ("PASS", "FAIL", "UNKNOWN")}
    base_counts = {"gained": 0, "lost": 0, "common_pass": status_counts["PASS"],
                   "common_fail": status_counts["FAIL"], "undetermined": status_counts["UNKNOWN"]}
    matrix = {"headers": ["설계", *[label for _, label in CATEGORIES]], "rows": [], "targets": []}
    for design in result["designs"]:
        name = design["id"]
        counts = base_counts if name == baseline else comparisons[name]
        matrix["rows"].append([name, *[counts[k] for k, _ in CATEGORIES]])
        matrix["targets"].append(name)
    for i, edge in enumerate(result["boundaries"]):
        for key, label in BOUNDARY_FIELDS:
            if key in edge:
                rows.append(_row(result, f"{edge['profile_id']} · {edge['design_id']} · {label}", "boundaries", i, key))
        for layer, source in (("observed", "시험 기록"), ("physical", "적격 실측")):
            if layer in edge:
                for key, label in BOUNDARY_FIELDS:
                    if key in edge[layer] and key != "resolution_s":
                        rows.append(_row(result, f"{edge['profile_id']} · {edge['design_id']} · {source} · {label}",
                                         "boundaries", i, layer, key))
    rows.extend(_point_rows(result, "queries"))
    for i, test in enumerate(result["next_tests"]):
        rows.append(_row(result, "다음 시험 · " + test["id"], "next_tests", i))
    observation = f"기준 {baseline} · 모델이 평가한 표시 격자 {len(result['cells'])}점 · 고객 질의 {len(result['queries'])}건"
    return {"status": result["status"], "summary": result["summary"], "next": result["next_action"],
            "rows": rows, "matrix": matrix, "observation": observation}


def _sample_grid(result):
    """Render only evaluated samples. Independent profiles may have different axes."""
    profiles = defaultdict(list)
    for cell in result["cells"]:
        profiles[cell["profile_id"]].append(cell)
    parts = []
    for profile, cells in profiles.items():
        cells.sort(key=lambda c: c["load_s"])
        cond = cells[0]["condition"]
        parts.append(f"<h4>{escape(profile)} · {display(cond.get('speed_rpm'))} rpm · {display(cond.get('torque_Nm'))} N·m · "
                     f"{display(cond.get('cycles'))}회 · 휴지 {display(cond.get('rest_s'))} s</h4>")
        # Short column groups keep exact times legible on A4 and a laptop screen.
        for start in range(0, len(cells), 6):
            group = cells[start:start + 6]
            values = {d["id"]: [] for d in result["designs"]}
            for cell in group:
                for point in cell["results"]:
                    values[point["design_id"]].append(STATUS[point["status"]])
            parts.append(_table(["부하 시간", *[f"{c['load_s']:g} s" for c in group]],
                                [[name, *states] for name, states in values.items()]))
    return "".join(parts)


def _period(a, b):
    return f"{display(a)} → {display(b)} s"


def _limiting_constraint(point):
    checks = [c for c in point["checks"] if c["id"] == point["limiter"]]
    if not checks:
        return point["detail"]
    check = next((c for c in checks if c["status"] == point["status"]), checks[0])
    text = check.get("label") or point["limiter"]
    if check.get("actual") is not None and check.get("limit") is not None:
        text += f" {display(check['actual'])} / {display(check['limit'])} {check.get('unit', '')}"
    first = point.get("first_limit")
    if first and first.get("time_s") is not None:
        text += f" · 첫 한계 {display(first['time_s'])} s"
    return text


def html(result):
    sections = []
    source = result.get("source_rfq", {})
    source_lines = source.get("lines", [])
    if isinstance(source_lines, list) and source_lines:
        uses = {"duty_query": "고객 질의", "exploration": "탐색 조건", "external": "원본에서 별도 검토"}
        sections.append("<h3>원본 RFQ 요구의 적용 범위</h3>" + _table(["요구 ID", "요구 원문", "이 연구에서의 용도", "근거"],
                        [[line.get("id"), line.get("text"), uses.get(str(line.get("usage")), "용도 미정"), line.get("reason")]
                         for line in source_lines if isinstance(line, dict)]))
    if result.get("queries"):
        rows = []
        for q in result["queries"]:
            c = q["condition"]
            cond = f"{q['id']} · {display(c.get('torque_Nm'))} N·m · {display(c.get('load_s'))} s × {display(c.get('cycles'))}"
            for p in q["results"]:
                e = p["evidence"]
                rows.append([cond, p["design_id"], STATUS[p["status"]], STATUS.get(e.get("observed_status"), "미확정"),
                             STATUS.get(e.get("status"), "미확정"), p["metrics"].get("winding_peak_C"), _limiting_constraint(p)])
        sections.append('<h3>고객 운전 조건</h3><div class="duty-query-results">' + _table(
            ["요구", "설계", "모델", "시험 기록", "실측 근거", "권선 (°C)", "지배 제약"], rows) + "</div>")
    bounds = []
    for edge in result["boundaries"]:
        transitions = [f"{t['low_status']} → {t['high_status']} ({_period(t['low_s'], t['high_s'])})"
                       for t in edge["transitions"]]
        bounds.append([edge["profile_id"], edge["design_id"], edge["longest_sampled_pass_s"],
                       edge["first_sampled_fail_s"], edge["resolution_s"],
                       ", ".join(transitions) if transitions else "평가 범위에서 전환 없음"])
    if bounds:
        sections.append("<h3>지속시간 경계</h3><p>시간은 평가한 표본입니다. 격자 사이와 탐색 범위 밖은 별도 조건으로 조회하세요.</p>"
                        + _table(["운전 프로파일", "설계", "최장 충족 (s)", "최초 위반 (s)", "해상도 (s)", "인접 표본"], bounds))
    evidence = []
    for edge in result["boundaries"]:
        for key, title in (("observed", "시험 기록"), ("physical", "적격 실측")):
            layer = edge.get(key, {})
            if layer.get("longest_sampled_pass_s") is not None or layer.get("first_sampled_fail_s") is not None:
                evidence.append([edge["profile_id"], edge["design_id"], title, layer.get("longest_sampled_pass_s"),
                                 layer.get("first_sampled_fail_s")])
    if evidence:
        sections.append("<h3>시험으로 확인한 지속시간</h3>" + _table(
            ["프로파일", "설계", "근거", "최장 충족 표본 (s)", "최초 위반 표본 (s)"], evidence))
        if all(row[2] != "적격 실측" for row in evidence):
            sections.append("<p>현재 등록된 자료로 제품 실측의 충족 또는 위반을 확정한 지속시간 표본은 없습니다.</p>")
    else:
        sections.append("<p>기록으로 충족 또는 위반이 결정된 지속시간 표본은 아직 없습니다.</p>")
    if result["next_tests"]:
        rows = []
        for t in result["next_tests"]:
            c = t["condition"]
            duty = (f"{display(c['torque_Nm'])} N·m · {display(c['speed_rpm'])} rpm · "
                    f"{display(c['load_s'])} s × {display(c['cycles'])} · 휴지 {display(c['rest_s'])} s")
            rows.append([duty, " / ".join(t["design_ids"]), t["reason"], t["decision_rule"]])
        sections.append("<h3>다음 시험</h3>" + _table(["출력축 조건", "대상", "선정 이유", "판정할 것"], rows))
    sections.append("<details><summary>각 설계의 모델 운전 영역</summary>" + _sample_grid(result) + "</details>")
    return "".join(sections)
