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
    decision = result.get("decision")
    if decision:
        rows.extend(_row(result, label, "decision", key) for key, label in (
            ("recommendation", "전체 요구에 대한 선택 근거"), ("scope", "원본 요구와 직접 질의의 대응"),
            ("model_fit_ids", "모델에서 모든 명시 요구를 충족한 설계"), ("physical_fit_ids", "동일 시험품에서 확인한 설계")))
        for i, candidate in enumerate(decision["candidates"]):
            for key in ("combined_model_status", "combined_observed_status", "combined_physical_status",
                        "physical_unit_ids", "requirements", "source_requirements", "conflicts"):
                rows.append(_row(result, f"{candidate['design_id']} · {key}", "decision", "candidates", i, key))
    repairs = result.get("repairs")
    if repairs:
        rows.append(_row(result, "변경안 탐색 조건과 출처", "repairs", "policy"))
        for key, label in (("design_options", "설계 변경"), ("requirement_options", "고객 협의")):
            for i, opt in enumerate(repairs[key]):
                rows.append(_row(result, label + " · " + opt["title"], "repairs", key, i, "trace"))
    plan = result.get("test_plan")
    if plan:
        rows.append(_row(result, "시편별 벤치 비용", "test_plan", "budget"))
        for i, card in enumerate(plan["cards"]):
            rows.append(_row(result, "실물 시험 인계 · " + card["title"], "test_plan", "cards", i, "condition"))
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


def _decision_html(decision):
    rec = decision["recommendation"]
    names = ", ".join(rec["design_ids"])
    parts = ['<h3>전체 고객 요구를 함께 충족하는 설계</h3>',
             "<p><strong>" + escape(names or rec["reason"]) + "</strong>" +
             (" · " + escape(rec["reason"]) if names else "") + "</p>",
             "<p>" + escape(rec["next_action"]) + "</p>"]
    rows = []
    for c in decision["candidates"]:
        problems = [r["line_id"] for r in c["source_requirements"] if r["model_status"] != "PASS"]
        problems.extend(r["query_id"] for r in c["requirements"] if r["model_status"] != "PASS")
        rows.append([c["design_id"], STATUS.get(c["combined_model_status"], "미평가"),
                     STATUS.get(c["combined_observed_status"], "미평가"),
                     STATUS.get(c["combined_physical_status"], "미평가"),
                     ", ".join(c["physical_unit_ids"]) or "—", ", ".join(dict.fromkeys(problems)) or "—"])
    parts.append(_table(["조립·제어", "전체 모델", "시험 기록", "적격 실측", "공동 검증 시편", "모델 위반·미확정 요구"], rows))
    parts.append("<p>" + escape(decision["claim_scope"]) + "</p>")
    return "".join(parts)


def _action_html(result):
    parts = []
    repairs = result.get("repairs")
    if repairs:
        parts.append("<h3>허용한 변경 범위에서 다시 계산한 결과</h3><p>" + escape(repairs["summary"]) + "</p>")
        rows = []
        for group, label in (("design_options", "설계 변경"), ("requirement_options", "고객 협의 필요")):
            for opt in repairs[group]:
                pre, post = opt["before"], opt["after"]
                rows.append([label, opt["title"], STATUS.get(pre["status"], pre["status"]),
                             STATUS.get(post["status"], post["status"]),
                             STATUS.get(post.get("joint_status"), "원본 별도 확인"), opt["target_id"]])
        if rows:
            parts.append(_table(["구분", "변경", "변경 전 질의", "변경 후 질의", "원본까지 포함", "파생안"], rows))
    plan = result.get("test_plan")
    if plan:
        b = plan["budget"]
        parts.append("<h3>실물 시험 인계</h3><p>" + escape(plan["summary"]) + "</p>")
        parts.append(_table(["예산 (분)", "시편별 취득 (회)", "파형 (초)", "준비 포함 최소 (분)", "예상 합계 (분)"],
                            [[b["budget_min"], b["planned_runs"], b["run_time_s"],
                              b["known_lower_bound_min"], b["estimated_min"]]]))
        if b["unknown_cost_terms"]:
            labels = {"setup_min": "첫 세팅", "overhead_min_per_run": "실행당 준비·복원", "changeover_min": "시험품 교체"}
            parts.append("<p>추가로 확인할 시간 · " + ", ".join(labels[k] for k in b["unknown_cost_terms"]) + "</p>")
        parts.append(_table(["시험품", "부하 조건", "확인할 요구", "취득 (초)", "다음 행동"],
                            [[c["specimen_id"], c["title"], ", ".join(c["query_ids"]) or "모델 탐색",
                              c["required_duration_s"], c["next_action"]] for c in plan["cards"]]))
    return "".join(parts)


def brief_html(study, run=None):
    """A self-contained decision sheet for the selected run, including what blocks an engineering commitment."""
    from ..errors import InputValidationError
    run = run or study.latest("duty_envelope")
    if not run or run["kind"] != "duty_envelope" or not run["result"].get("decision"):
        raise InputValidationError("고객 설계 결정을 요약하려면 이 버전에서 운전 영역을 계산하세요.")
    result, decision = run["result"], run["result"]["decision"]
    rfq = result.get("source_rfq") or {}
    title = rfq.get("id") or run["task"]["question"]
    rec = decision["recommendation"]
    changes = study.impact(run)
    chosen = ", ".join(rec["design_ids"])
    layer = "합성 설계" if all(c["origin"] == "synthetic" for c in decision["candidates"]) else "제품별 출처는 연구 기록 참조"
    rows = []
    for cand in decision["candidates"]:
        issues = []
        for q in cand["requirements"]:
            if q["model_status"] != "PASS":
                point = at_path(result, q["proof_path"]) if q["proof_path"] else None
                issues.append(q["query_id"] + " · " + (_limiting_constraint(point) if point else q["detail"]))
        for s in cand["source_requirements"]:
            if s["model_status"] != "PASS" and s["query_id"] is None:
                issues.append(s["line_id"] + " · " + (s["text"] if "text" in s else s["reason"]))
        if cand["conflicts"]:
            issues.insert(0, "판정 불일치 · " + cand["conflicts"][0]["query_id"])
        if not issues:
            issues.append("실증 시편 " + ", ".join(cand["physical_unit_ids"]) if cand["physical_unit_ids"] else
                          "전체 질의를 함께 검증한 시편 근거 대기")
        displayed = issues[0] + (f" · 외 {len(issues)-1}건" if len(issues) > 1 else "")
        rows.append([cand["design_id"], STATUS.get(cand["combined_model_status"], "미평가"),
                     STATUS.get(cand["combined_physical_status"], "미평가"), displayed])
    parts = [f'<div class="eyebrow">PE 설계 결정 · {escape(layer)}</div><h1>{escape(title)}</h1>',
             '<p class="meta">' + escape(f"원본 개정 {rfq.get('revision', '미연결')} · "
             f"직접 질의 {decision['query_count']}건 · 조립·제어 {len(rows)}종") + '</p>']
    if changes:
        parts.append('<p class="notice">저장 시점의 판정입니다. 현재 입력·환경 차이 ' +
                     escape(str(len(changes))) + '건이 있어 재검증이 필요합니다.</p>')
    parts.append('<section class="answer"><h2>' + escape(chosen or rec["reason"]) + '</h2>'
                 + ('<p>' + escape(rec["reason"]) + '</p>' if chosen else '')
                 + '<p>' + escape(rec["next_action"]) + '</p></section>')
    parts.append(_table(["조립체와 제어", "전체 모델", "적격 실측", "결정 근거 또는 미확정 항목"], rows))
    repairs = result.get("repairs")
    if repairs:
        options = repairs["design_options"] + repairs["requirement_options"]
        detail = []
        for opt in options:
            after = opt["after"]
            witness = opt.get("current_witness") or {}
            evidence = (" · " + str(witness["query_id"]) + " " + display(witness["required_A_peak"]) + " A peak 필요"
                        if witness.get("required_A_peak") is not None else "")
            detail.append([opt["title"], "고객 협의 필요" if opt["requires_customer_agreement"] else "설계·제어 변경",
                           STATUS.get(after["status"], "미평가"), STATUS.get(after["joint_status"], "미평가") + evidence])
        parts.append("<h2>검산한 변경안</h2>" + (_table(["변경", "권한", "직접 질의", "원본 포함 모델"], detail)
                                             if detail else "<p>" + escape(repairs["summary"]) + "</p>"))
    plan = result.get("test_plan") or {}
    if plan:
        b = plan["budget"]
        estimated = (f"준비 포함 {display(b['estimated_min'])}분" if b["estimated_min"] is not None else
                     f"알려진 비용 {display(b['known_lower_bound_min'])}분 이상 · 미입력 준비시간 확인 필요")
        parts.append("<h2>다음 시험</h2><p>" + escape(f"{b['planned_runs']}회 · 파형 {display(b['run_time_s'])}초 · {estimated}") + "</p>")
        if plan["cards"]:
            card = plan["cards"][0]
            parts.append('<p>' + escape(card["title"] + " · " + (card["specimen_id"] or "시편 지정 필요")
                                        + " · " + card["next_action"]) + '</p>')
        outside = [r["line_id"] for r in decision["scope"]["source_lines"] if r["status"] != "MATCHED"]
        if outside:
            parts.append('<p>운전 파형 외 별도 확인 대상 · ' + escape(", ".join(outside)) + '</p>')
    actions = study.current_choices(run["id"])
    if actions:
        from .review import ACTIONS
        parts.append("<h2>엔지니어 결정 이력</h2>" + _table(["대상", "선택", "근거"],
                     [[v["target"], ACTIONS[v["action"]], v["reason"]] for v in actions.values()]))
    parts.append('<footer>Traction Workbench ' + escape(run["environment"]["software"]) + ' · 실행 '
                 + escape(run["id"]) + '</footer>')
    css = """*{box-sizing:border-box}html{color:#162735;background:#eef1f2;font:15px/1.48 'Noto Sans CJK KR','Malgun Gothic',sans-serif}
body{max-width:900px;margin:24px auto;background:white;padding:38px 44px}h1{font-size:27px;line-height:1.25;margin:0}
.eyebrow,.meta,footer{color:#4a6373}.eyebrow{font-size:13px;margin-bottom:6px}p{margin:5px 0 10px}h2{font-size:17px;margin:14px 0 6px}
.answer{border-left:4px solid #286b70;padding:2px 14px;background:#f0f7f6;margin:17px 0}.answer h2{margin:6px 0}
.notice{color:#714715}table{border-collapse:collapse;width:100%;margin:7px 0 14px;table-layout:auto}th,td{text-align:left;vertical-align:top;
border-bottom:1px solid #d9e1e4;padding:7px;overflow-wrap:anywhere}th{font-size:12px;background:#eef3f4}td{font-size:13px}
td:nth-child(2),td:nth-child(3){white-space:nowrap}footer{margin-top:20px;border-top:1px solid #9bafba;padding-top:7px;font-size:10px;overflow-wrap:anywhere}
@page{size:A4;margin:13mm}@media print{html{background:white;font-size:10.4pt}body{max-width:none;padding:0;margin:0}
h1{font-size:19pt}h2{break-after:avoid}tr,.answer{break-inside:avoid}th,td{font-size:9pt;padding:4px}thead{display:table-header-group}}
@media(max-width:650px){body{margin:0;padding:14px}th,td{padding:4px}}"""
    return ('<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>' + escape(title) + ' · 설계 결정</title><style>' + css + '</style><body>' + "".join(parts) + "</body></html>")


def html(result):
    sections = []
    if result.get("decision"):
        sections.append(_decision_html(result["decision"]))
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
    sections.append(_action_html(result))
    if result["next_tests"]:
        rows = []
        for t in result["next_tests"]:
            c = t["condition"]
            duty = (f"{display(c['torque_Nm'])} N·m · {display(c['speed_rpm'])} rpm · "
                    f"{display(c['load_s'])} s × {display(c['cycles'])} · 휴지 {display(c['rest_s'])} s")
            rows.append([duty, " / ".join(t["design_ids"]), t["reason"], t["decision_rule"]])
        title = "모델 경계를 확인할 탐색 조건" if result.get("test_plan") else "다음 시험"
        sections.append(f"<h3>{title}</h3>" + _table(["출력축 조건", "대상", "선정 이유", "판정할 것"], rows))
    sections.append("<details><summary>각 설계의 모델 운전 영역</summary>" + _sample_grid(result) + "</details>")
    return "".join(sections)
