"""Presentation of a joint customer decision, evaluated changes and physical bench assignments."""

from ...i18n import tr

VIEWS = (
    ("decision", "전체 고객 조건", "All customer duties"),
    ("source_rows", "원 RFQ 조항과 판정", "Source RFQ clauses and evidence"),
    ("repairs", "검산한 변경안", "Evaluated changes"),
    ("test_plan", "실물 시험 계획", "Physical test plan"),
    ("test_questions", "질의별 시험 배정", "Test assignments"),
)
HEADERS = {
    "decision": (
        ("설계", "Design"),
        ("직접 질의 모델", "Model · queries"),
        ("원요구 포함 모델", "Model · with source"),
        ("동일 시편 실측", "Same article · measured"),
        ("실측 시편", "Test articles"),
    ),
    "source_rows": (
        ("원요구", "Source line"),
        ("설계", "Design"),
        ("원요구 모델", "Source model"),
        ("실측", "Measured"),
        ("직접 질의", "Direct query"),
    ),
    "repairs": (
        ("검토한 변경", "Evaluated change"),
        ("직접 질의 전 → 후", "Direct duties · before → after"),
        ("원 RFQ 포함", "Including source RFQ"),
        ("실측", "Measured"),
        ("원 설계", "Base design"),
    ),
    "test_plan": (
        ("취득 카드", "Acquisition"),
        ("설계", "Design"),
        ("시편", "Specimen"),
        ("취득당 예상 분", "Acquisition min"),
        ("담당 요구", "Customer duties"),
    ),
    "test_questions": (
        ("고객 질의", "Customer duties"),
        ("설계", "Design"),
        ("실측", "Measured"),
        ("시험 배정", "Plan"),
        ("시편", "Specimen"),
    ),
}
SECTIONS = set(HEADERS)


def records(result, section):
    if section == "decision":
        return result.get("decision", {}).get("candidates", [])
    if section == "source_rows":
        return [
            {**r, "design_id": c["design_id"], "id": r["line_id"]}
            for c in result["decision"]["candidates"]
            for r in c["source_requirements"]
        ]
    if section == "repairs":
        book = result.get("repairs") or {}
        return [*book.get("design_options", []), *book.get("requirement_options", [])]
    plan = result.get("test_plan") or {}
    return plan.get("cards" if section == "test_plan" else "questions", [])


def design_id(result, section, row):
    if section == "repairs":
        return (result.get("repairs") or {}).get("design_id") or row.get("design_id") or ""
    return row.get("design_id") or next(iter(row.get("design_ids", [])), "")


def _names(names):
    return ", ".join(str(value) for value in names or [])


def headline(decision):
    recommendation = decision["recommendation"]
    labels = {
        "MODEL_SHORTLIST": ("전체 등록 요구 · 모델 충족 후보", "All registered duties · model-fit candidate"),
        "MODEL_TIE": ("전체 등록 요구 · 복수 모델 후보", "All duties · multiple model-fit candidates"),
        "QUALIFIED_OPTION": (
            "전체 등록 요구 · 동일 시편 실측 충족",
            "All registered duties · same article verified",
        ),
        "QUALIFIED_TIE": ("전체 등록 요구 · 복수 실측 후보", "All duties · multiple verified candidates"),
        "REVIEW_CONFLICT": ("모델·시험 충돌 · 판단 보류", "Model and test conflict · decision pending"),
        "NO_FEASIBLE_MODEL": ("전체 요구를 함께 충족한 모델 후보 없음", "No model candidate meets all duties"),
        "SOURCE_REQUIRED": ("원 고객 요구 재검증 필요", "Reverify the source customer requirements"),
        "NO_QUERIES": ("판단할 고객 요구를 입력하세요", "Enter the customer duties to decide"),
        "INPUT_REQUIRED": ("전체 등록 요구 충족 미확정", "Joint fit remains unresolved"),
        "OBSERVATION_ONLY": (
            "시험 관측만 확인 · 실측 미확정",
            "Observations available · physical fit unresolved",
        ),
        "NO_QUALIFIED_OPTION": ("전체 요구를 실증한 후보 없음", "No candidate verified for all duties"),
    }
    status = recommendation.get("status")
    text = tr(*labels[status]) if status in labels else str(status or "")
    ids = recommendation.get("design_ids") or []
    if ids:
        text += " · " + _names(ids[:2]) + (f" (+{len(ids) - 2})" if len(ids) > 2 else "")
    if status in ("MODEL_SHORTLIST", "MODEL_TIE"):
        text += "   |   " + tr("실측 미확정", "Physical fit unresolved")
    return text


def state_text(state):
    labels = {
        "VERIFIED": ("실측 입증", "Verified"),
        "REFUTED": ("실측 위반", "Refuted"),
        "PLANNED": ("취득 배정", "Assigned"),
        "PREREQUISITES": ("시험 전 입력 필요", "Prerequisites"),
        "DEFERRED": ("이번 계획에서 보류", "Deferred in this plan"),
        "UNKNOWN": ("미확정", "Unknown"),
    }
    return tr(*labels[state]) if state in labels else state


def change_text(kind):
    labels = {
        "current": ("제어 전류 상한", "Current cap"),
        "cooling": ("냉각 변경", "Cooling change"),
        "cooling_current": ("냉각 부품과 제어 전류 상한", "Cooler and current cap"),
        "requirement": ("고객 요구 협의안", "Proposed customer requirement"),
    }
    return tr(*labels[kind]) if kind in labels else kind


def change_label(option, shown):
    c = option["change"]
    name = change_text(option.get("kind"))
    if option.get("kind") == "cooling_current":
        cooler, cap = c["cooling"], c["current"]
        return f"{cooler['from']} → {cooler['to']} · {shown(cap['from'])} → {shown(cap['to'])} A peak"
    if option.get("kind") == "requirement":
        name = (
            tr("협의 부하시간", "Proposed load time")
            if c.get("field") == "load_s"
            else tr("협의 휴지시간", "Proposed rest time")
        )
    return f"{name} {shown(c.get('from'))} → {shown(c.get('to'))} {c.get('unit') or ''}".strip()


def source_word(row, word):
    case = row["after"]
    if case.get("source_check") is None:
        return tr("미검증", "Unverified")
    return word(case.get("joint_status", "UNKNOWN"))


def values(section, design, row, word, shown):
    if section == "decision":
        return (
            design,
            word(row.get("model_status", "UNKNOWN")),
            tr("원본 미연결", "No source linked")
            if row.get("source_model_status") == "NOT_EVALUATED"
            else word(row.get("combined_model_status", "UNKNOWN")),
            word(row.get("combined_physical_status", "UNKNOWN")),
            _names(row.get("physical_unit_ids")),
        )
    if section == "repairs":
        return (
            change_label(row, shown),
            word(row["before"]["status"]) + " → " + word(row["after"]["status"]),
            source_word(row, word),
            word(row["after"].get("physical_status", "UNKNOWN")),
            design,
        )
    if section == "source_rows":
        return (
            row.get("line_id"),
            design,
            word(row.get("model_status", "UNKNOWN")),
            word(row.get("physical_status", "UNKNOWN")),
            row.get("query_id"),
        )
    if section == "test_plan":
        return (
            row.get("title"),
            design,
            row.get("specimen_id"),
            row.get("estimated_min"),
            _names(row.get("query_ids")),
        )
    return (
        _names(row.get("query_ids")),
        design,
        word(row.get("physical_status", "UNKNOWN")),
        state_text(row.get("state")),
        row.get("specimen_id"),
    )


def first_query(row):
    """Link to a concrete failed or open requirement before a successful point."""
    duties = row.get("requirements", [])
    for key, target in (
        ("model_status", "FAIL"),
        ("physical_status", "FAIL"),
        ("model_status", "UNKNOWN"),
        ("physical_status", "UNKNOWN"),
    ):
        for duty in duties:
            if duty.get(key) == target:
                return duty.get("query_id")
    return duties[0].get("query_id") if duties else None


def first_witness(row):
    for key, state in (("physical_status", "FAIL"), ("model_status", "FAIL"), ("model_status", "UNKNOWN")):
        for section, entries, identifier in (
            ("queries", row.get("requirements", []), "query_id"),
            ("source_rows", row.get("source_requirements", []), "line_id"),
        ):
            for q in entries:
                if q.get(key) == state:
                    return section, q[identifier]
    key = first_query(row)
    return ("queries", key) if key else None


def describe(section, book, row, design, word, shown):
    if section == "source_rows":
        if not row:
            return ""
        source = next(
            (s for s in book["decision"]["scope"]["source_lines"] if s["line_id"] == row["line_id"]), {}
        )
        p = row.get("parent") or {}
        return "\n".join(
            str(v)
            for v in (
                row["line_id"] + " · " + design,
                source.get("text"),
                row.get("reason"),
                p.get("reason"),
                tr("원본 실행 · ", "Source run · ") + str(p["run_id"]) if p.get("run_id") else None,
            )
            if v
        )
    if section == "decision":
        decision = book["decision"]
        scope = decision.get("scope", {})
        scope_name = {
            "UNLINKED": tr("원 RFQ 미연결", "No source RFQ"),
            "UNVERIFIED": tr("원본 대조 필요", "Source verification needed"),
            "MAPPED": tr("직접 대응", "Mapped to direct duties"),
            "PARTIAL": tr("직접 대응 일부", "Partially mapped"),
        }.get(scope.get("status"))
        lines = [str(decision.get("summary") or "")]
        lines.append(
            tr("비교한 요구 범위", "Compared scope")
            + "   "
            + " · ".join(str(v) for v in (scope.get("source_id"), scope.get("revision"), scope_name) if v)
        )
        if scope.get("open_ids"):
            lines.append(
                tr("직접 질의에서 확인하지 않은 원본 행", "Source lines outside the direct queries")
                + "   "
                + _names(scope["open_ids"])
            )
        if row:
            lines.append(tr("선택 설계", "Selected design") + "   " + design)
            if row.get("aliases"):
                lines.append(
                    tr("같은 조립·제어의 표시명", "Names for the same assembly and control")
                    + "   "
                    + _names(row["aliases"])
                )
            if row.get("open_source_model_ids"):
                lines.append(
                    tr("모델 미확정 원요구", "Unresolved source model lines")
                    + "   "
                    + _names(row["open_source_model_ids"])
                )
            for item in row.get("requirements", []):
                lines.append(
                    f"{item.get('query_id')}   {tr('모델', 'Model')} {word(item.get('model_status', 'UNKNOWN'))} · "
                    f"{tr('실측', 'Measured')} {word(item.get('physical_status', 'UNKNOWN'))} · {item.get('detail') or item.get('limiter') or ''}"
                )
            for req in row.get("source_requirements", []):
                lines.append(
                    f"{tr('원요구', 'Source requirement')} {req.get('line_id')}   {word(req.get('model_status', 'UNKNOWN'))} · {req.get('reason') or ''}"
                )
            if row.get("conflicts"):
                for conflict in row["conflicts"]:
                    lines.append(
                        tr("모델·실측 불일치", "Model and test conflict")
                        + "   "
                        + str(conflict.get("query_id") or "")
                        + " · "
                        + _names(conflict.get("kinds"))
                    )
        return "\n".join(s for s in lines if s)
    if section == "repairs":
        repairs = book.get("repairs") or {}
        lines = []
        if row:
            after = row["after"]
            lines.append(
                change_label(row, shown)
                + "   |   "
                + tr("직접 질의", "Direct duties")
                + " "
                + word(after["status"])
                + " · "
                + tr("원 RFQ 포함", "Including source RFQ")
                + " "
                + source_word(row, word)
            )
            coverage = repairs.get("coverage") or {}
            conditions = {s.get("id"): s for s in coverage.get("unverified_source_lines", [])}
            source_check = after.get("source_check") or {}
            open_rows = [s for s in source_check.get("requirements", []) if s["status"] != "PASS"]
            if source_check:
                for item in open_rows:
                    reason = (conditions.get(item["id"]) or {}).get("reason") or item.get("reason")
                    lines.append(
                        f"{tr('원요구', 'Source requirement')} {item['id']} {word(item['status'])} · {reason or ''}"
                    )
            elif coverage.get("source_rfq_id"):
                lines.append(
                    tr("원 요구 별도 검증 필요 · ", "Source RFQ needs separate verification · ")
                    + _names(conditions)
                )
            else:
                lines.append(
                    tr(
                        "원 RFQ 미연결 · 등록한 직접 질의에서 계산했습니다.",
                        "No source RFQ linked · evaluated on the registered direct duties.",
                    )
                )
            governing = next((q for q in row["before"].get("queries", []) if q["status"] == "FAIL"), None)
            if governing:
                check = governing.get("limiting_check") or {}
                if check.get("actual") is not None and check.get("limit") is not None:
                    lines.append(
                        f"{tr('변경 전 지배 제약', 'Limiting constraint before change')} · {governing['id']} · {check.get('label') or governing['limiter']}   {shown(check['actual'])} / {shown(check['limit'])} {check.get('unit', '')}"
                    )
            for side, label in (("before", tr("변경 전", "Before")), ("after", tr("변경 후", "After"))):
                for q in row.get(side, {}).get("queries", []):
                    lines.append(
                        f"{label} · {q.get('id')}   {word(q.get('status', 'UNKNOWN'))} · {q.get('detail') or q.get('limiter') or ''}"
                    )
                    check = q.get("limiting_check") or {}
                    if check.get("actual") is not None and check.get("limit") is not None:
                        lines.append(
                            f"  {check.get('label') or q.get('limiter')}   {shown(check['actual'])} / {shown(check['limit'])} {check.get('unit', '')}"
                        )
            if row.get("requires_customer_agreement"):
                lines.append(
                    tr(
                        "고객 협의 필요 · 원래 요구는 별도 연구에 보존됩니다.",
                        "Customer agreement required · original duty retained in the parent study.",
                    )
                )
        else:
            lines.append(
                str(
                    repairs.get("summary")
                    or tr(
                        "허용하는 변경과 탐색 범위를 정하면 같은 고객 조건을 다시 계산합니다.",
                        "Set allowable changes and search ranges to recalculate the customer duties.",
                    )
                )
            )
        lines.extend([str(repairs.get("next_action") or "")])
        if not row and repairs.get("attempts"):
            lines.append(tr("검토한 변경 수", "Evaluated variants") + "   " + str(len(repairs["attempts"])))
        return "\n".join(s for s in lines if s)
    plan = book.get("test_plan") or {}
    lines = [str(plan.get("summary") or ""), str(plan.get("next_action") or "")]
    budget = plan.get("budget", {})
    for key, label in (
        ("budget_min", tr("시험 예산 (분)", "Budget (min)")),
        ("estimated_min", tr("계획 시간 (분)", "Estimated time (min)")),
        ("run_time_s", tr("부하·휴지 운전시간 (s)", "Operating time (s)")),
        ("remaining_min", tr("남은 시간 (분)", "Remaining (min)")),
    ):
        lines.append(label + "   " + shown(budget.get(key)))
    if budget.get("unknown_cost_terms"):
        lines.append(
            tr("현재 확인된 하한 (분)", "Known lower bound (min)")
            + "   "
            + shown(budget.get("known_lower_bound_min"))
        )
    if row:
        if row.get("specimen_selection") == "prior_evidence":
            lines.append(
                tr("기존 취득 근거에서 제안한 시편", "Specimen proposed from earlier tests")
                + "   "
                + shown(row.get("specimen_id"))
            )
        elif row.get("specimen_selection") == "user":
            lines.append(
                tr("사용자가 지정한 시편", "User-specified specimen") + "   " + shown(row.get("specimen_id"))
            )
        for key, label in (
            ("specimen_id", tr("시험품", "Specimen")),
            ("port", tr("측정 경계", "Measurement port")),
            ("condition", tr("운전 조건", "Test conditions")),
            ("reason", tr("시험 선정 근거", "Rationale")),
            ("prerequisites", tr("시험 전 조치", "Prerequisites")),
            ("measure", tr("취득 물리량", "Measure")),
            ("decision_rule", tr("판정 기준", "Decision rule")),
            ("source_capture_ids", tr("기존 취득 기록", "Prior captures")),
            ("other_specimen_capture_ids", tr("다른 시편의 취득 기록", "Captures on other articles")),
            ("required_duration_s", tr("필요 운전시간 (s)", "Required seconds")),
            ("card_id", tr("배정 카드", "Assigned card")),
        ):
            if row.get(key) is not None and row.get(key) != []:
                if key == "condition":
                    c = row[key]
                    lines.append(
                        label
                        + f"   {shown(c.get('speed_rpm'))} rpm · {shown(c.get('torque_Nm'))} N·m · {shown(c.get('dc_V'))} V · "
                        f"{tr('냉각수/기어유', 'Coolant/oil')} {shown(c.get('coolant_C'))}/{shown(c.get('oil_C'))} °C · "
                        f"{tr('부하/휴지', 'Load/rest')} {shown(c.get('load_s'))}/{shown(c.get('rest_s'))} s × {shown(c.get('cycles'))}"
                    )
                elif isinstance(row[key], list):
                    lines.append(label + "   " + "\n   ".join(map(str, row[key])))
                else:
                    lines.append(label + "   " + shown(row[key]))
    return "\n".join(s for s in lines if s)
