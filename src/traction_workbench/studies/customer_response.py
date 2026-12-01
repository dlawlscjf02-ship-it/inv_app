"""Customer-facing technical response for an explicitly selected system product."""
from __future__ import annotations

import json
from html import escape

from ..errors import InputValidationError
from ..project import Project
from .offer_review import METRICS, _STYLE, _table, render_customer, verify_current
from .system_design import _candidate, customer_requirements_digest, evaluate_system_candidate, fault_cases, untested_regen_lines
from .workbook import fingerprint


def prepare_candidate_response(study, run, name):
    verify_current(study, run, "system")
    spec = run["task"]["input"]
    offer = spec["offer"]
    project = study.projects.get(run["project_ref"])
    if project is None or fingerprint(project) != run["project_ref"]:
        raise InputValidationError("The original product snapshot has changed.", field="project_ref")
    if (study.project.id, study.project.revision) != (project["project"]["id"], project["project"]["revision"]):
        raise InputValidationError("The product revision changed. Evaluate the current comparison.", field="project.revision")
    offer_id = run["task"].get("sources", {}).get("offer")
    if offer_id:
        parent = study.latest("offer")
        if not parent or parent["id"] != offer_id:
            raise InputValidationError("Relink the current RFQ revision and evaluate the comparison.", field="offer")
        verify_current(study, parent, "offer")
    else:
        active = study.tasks.get("offer", {}).get("input", {})
        if (active.get("rfq_id"), active.get("customer")) == (offer["rfq_id"], offer["customer"]):
            if {k: v for k, v in active.items() if k != "commercial"} != offer:
                raise InputValidationError("The current RFQ differs from the comparison. Relink and evaluate it.", field="offer")
    digest = run["result"]["customer_requirements_sha256"]
    if customer_requirements_digest(offer) != digest:
        raise InputValidationError("The stored customer terms differ from the RFQ.", field="offer")
    candidate = next((c for c in spec["candidates"] if c["name"] == name), None)
    row = next((r for r in run["result"]["candidates"] if r["name"] == name), None)
    if candidate is None or row is None:
        raise InputValidationError("Select an evaluated candidate by its exact name.", field="candidate")
    return project, offer, candidate, spec.get("fault"), row, run["id"], digest


def replay_customer_response(prepared, language):
    project, base, candidate, fault, saved, run_id, customer_digest = prepared
    active = Project.from_dict(project, capture_references=False)
    product = _candidate(candidate, active, base)
    row, response, offer, _ = evaluate_system_candidate(base, candidate, product, fault, {}, [], [])
    if fingerprint(saved) != fingerprint(row):
        raise InputValidationError("The selected product or result differs from the replay. Re-evaluate the comparison.",
                                   field="candidate")
    context = {"row": row, "candidate": candidate, "fault": fault, "customer_digest": customer_digest,
               "changes": response["design_changes"], "untested": untested_regen_lines(base, fault) if fault else []}
    return render_customer(response, offer, run_id, "", language, context)


def candidate_customer_html(study, run, name, language="ko"):
    return replay_customer_response(prepare_candidate_response(study, run, name), language)


def _v(value, lang="en"):
    if value is None or value == "":
        return "Undetermined" if lang == "en" else "미확정"
    if isinstance(value, bool):
        return (("Yes" if value else "No") if lang == "en" else ("예" if value else "아니오"))
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_v(v, lang) for v in value) + "]"
    if lang == "en" and value == "명시적 무제한":
        return "Declared unbounded"
    return escape(str(value), quote=True)


def _json(value):
    return "<pre>" + escape(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)) + "</pre>"


def structured_lines(offer, lang):
    heading = "Original structured customer requirements" if lang == "en" else "구조화한 고객 요구 원문"
    return "<section><details><summary>" + heading + "</summary>" + _json(offer["lines"]) + "</details></section>"


def _state(state):
    return f'<strong class="verdict {state.lower()}">{_v(state)}</strong>'


def exclusion_summary(lines, lang):
    """Summarise only the customer exclusions verified for this result, grouped by clause and agreement."""
    approved = {}
    for line in lines:
        for record in line["evidence"].get("customer_scope_exclusions", []):
            key = (record["clause"], record["reference"])
            occurrences = approved.setdefault(key, [])
            if line["id"] not in occurrences:
                occurrences.append(line["id"])
    label = "Customer-approved exclusions" if lang == "en" else "고객 합의 제외"
    count = str(len(approved)) + ("" if lang == "en" else "건")
    parts = [f'<div id="scope-disposition"><p><b>{label}</b> · {count}</p>']
    if approved:
        parts.append("<ul>")
        for (clause, reference), line_ids in approved.items():
            excerpt = clause if len(clause) <= 120 else clause[:119].rstrip() + "…"
            parts.append("<li>" + _v(", ".join(line_ids)) + " · " + _v(reference) + " · " + _v(excerpt) + "</li>")
        parts.append("</ul>")
    return "".join(parts) + "</div>"


def selection_html(context, lang, rfq_summary):
    def label(ko, en):
        return en if lang == "en" else ko
    row, candidate = context["row"], context["candidate"]
    identity = row["project"]
    parts = ['<section class="summary" id="selected-candidate"><h2>' +
             label("선택 후보의 시스템 판정", "Selected candidate system result") + ' · ' + _state(row["status"]) + '</h2>', rfq_summary,
             '<p>' + label("제품 프로젝트", "Product project") + ' · ' + _v(identity["project_id"]) +
             ' · ' + label("개정", "revision") + ' ' + _v(identity["revision"]) + '</p>',
             '<p>' + label("제품 스냅샷", "Product snapshot") + ' SHA-256 <code>' + _v(identity["project_digest"]) + '</code></p>']
    rating = row.get("inverter_rating")
    if rating:
        parts.append('<p>' + label("인버터 제품", "Inverter product") + ' · <b>' + _v(rating["inverter_id"]) + '</b> · ' +
                     label("전기 사양", "Electrical specification") + ' SHA-256 <code>' + _v(rating["electrical_sha256"]) + '</code></p>')
        parts.append('<p>' + label("기본파 주파수 적용 근거", "Fundamental-frequency applicability source") + ' · ' +
                     _v(rating.get("frequency_basis"), lang) + '</p>')
    changes = {**context.get("changes", {}), **{k: candidate[k] for k in ("capacitance_uF", "debounce_ms", "regen_limit_Nm") if k in candidate}}
    if changes:
        parts.append('<p><b>' + label("적용한 설계 변경", "Applied design changes") + '</b></p>' + _json(changes))
    if "regen_limit_Nm" in candidate:
        caps = [(_v(line["id"]), _v(line["required_motor_torque_Nm"], lang), _v(candidate["regen_limit_Nm"]), _state(line["regen_cap_status"]))
                for line in row["lines"]]
        parts.append(_table([label("요구", "Line"), label("요구 모터축 토크 (N·m)", "Required motor-shaft torque (N·m)"),
                            label("회생 토크 절댓값 한계 (N·m)", "Regen torque magnitude limit (N·m)"), label("판정", "Result")], caps))
    fault = context.get("fault")
    if fault:
        parts.append('<h3>' + label("선택한 고장 조건", "Selected fault conditions") + '</h3>')
        for point, case in fault_cases(row, fault).items():
            fine = case.get("fine") or {}
            parts.append('<p>' + _v(point) + ' · ' + _state(case["status"]) + ' · ' + label("최대 DC 링크 전압", "Peak DC-link voltage") +
                         ' ' + _v(fine.get("peak_V"), lang) + ' V · ' + label("한계", "limit") + ' ' + _v(fault["limit_V"]) +
                         ' V · ' + _v(case.get("reason"), lang) + '</p>')
            for rid, verdict in case.get("required_fault_verdicts", {}).items():
                parts.append('<p>' + _v(rid) + ' · ' + _state(verdict) + '</p>')
    if context["untested"]:
        parts.append('<p>' + label("고장 미평가 회생 운전점", "Regenerative points without a fault evaluation") +
                     ' · ' + _v(context["untested"]) + '</p>')
    parts.append('<p>' + label("공통 고객 조건", "Common RFQ requirements") + ' SHA-256 <code>' +
                 _v(context["customer_digest"]) + '</code></p></section>')
    return "".join(parts)


BOUNDARIES = {"inverter": "Standalone traction inverter", "drive_unit": "Motor and inverter drive unit",
              "e_axle": "E-axle with reduction gear", "integrated": "Integrated propulsion and converter assembly"}
SENSE = {"upper": "Maximum ≤", "lower": "Minimum ≥", "interval": "Inclusive range", "match": "Required value",
         "evidence": "Required evidence"}
CHECKS = {"current": "Fundamental phase current, peak", "voltage": "Phase command voltage after modulation reserve",
          "frequency": "Fundamental electrical frequency applicability", "loss_model": "Device loss-curve applicability",
          "definition": "Required operating conditions and measurement ports", "inverter_data": "Selected inverter electrical specification",
          "unmodelled_scope": "Unassessed original customer clause", "no_in_scope_clause": "Customer acceptance criteria in scope",
          "open_clauses": "Customer clauses requiring separate acceptance evidence", "supply_dc": "Supply voltage and DC terminal boundary",
          "supply_port": "Specified delivery boundary", "drive_data": "Drive model and ratings", "duration": "Inverter duration rating",
          "switching": "Switching frequency and electrical model applicability", "thermal": "Thermal duty evidence",
          "efficiency": "Efficiency across the supplied ports", "loss": "Total loss across the supplied ports",
          "dc_charge": "DC charging power", "dc_discharge": "DC discharging power", "time": "Required time scope",
          "text": "Original customer requirement", "torque_witness": "Calculated delivered shaft torque"}
NAMES = {"dc": "DC", "ac": "AC", "hv": "HV", "lv": "LV", "pdu": "PDU", "obc": "OBC", "pwm": "PWM", "rms": "RMS",
         "Nm": "N·m", "C": "°C", "A": "A", "V": "V", "W": "W", "Hz": "Hz", "VA": "VA", "rpm": "rpm"}
SCOPES = {"static": "Static operating point at the declared temperatures", "duration": "Duration rating"}
MODES = {"traction_and_lv": "Simultaneous traction and LV supply", "parked_charge": "Parked charging and LV supply"}
ORIGIN = {"synthetic": "Synthetic example data", "estimated": "Estimated data", "supplier": "Supplier data",
          "manufacturer": "Manufacturer data", "measured": "Measured input data", "external_model": "External model",
          "datasheet": "Datasheet", "mixed": "Mixed sources"}
ACTIONS = {"unmodelled_scope": "Obtain evidence for the quoted clause or a documented customer scope agreement.",
           "no_in_scope_clause": "Specify at least one applicable customer acceptance criterion.",
           "open_clauses": "Agree the listed acceptance criteria and supply evidence for each open item.",
           "frequency": "Provide a documented applicable fundamental-frequency range for this exact product revision and operating point.",
           "inverter_data": "Supply this product revision's electrical specification and applicable fundamental-frequency range.",
           "definition": "Complete the missing structured operating conditions and measurement ports.",
           "duration": "Supply a validated duration rating or test at the specified initial temperature and cooling conditions."}


def _name(key):
    return " ".join(NAMES.get(token, token) for token in key.split("_"))


def check_name(key):
    if key in CHECKS:
        return CHECKS[key]
    if key.startswith("wording_"):
        return "Original wording and structured " + _name(key.removeprefix("wording_"))
    words = _name(key)
    return words[:1].upper() + words[1:]


def check_action(check):
    if check["status"] == "PASS" or check["status"] == "NOT_APPLICABLE":
        return ""
    if check["status"] == "FAIL":
        return "Revise the design to meet this limit and evaluate the same RFQ point."
    if check["id"].startswith("wording_"):
        return "Reconcile the quoted customer value, unit and port with the structured RFQ input."
    return ACTIONS.get(check["id"], "Confirm the required operating condition and the applicable rating or test evidence for this check.")


def _ports_and_loss_scope(boundary, line):
    values, evidence = line["metrics"], line["evidence"]
    if boundary == "inverter":
        paragraphs = ["The supplied ports are the inverter HV DC terminals and the balanced three-phase fundamental AC terminals. "
                      "The AC quantities use line-to-line RMS voltage and peak phase current. Motor torque and axle output are outside this acceptance boundary."]
        if "loss_directions_W" in evidence:
            paragraphs.append(f'At signed power factor {_v(values["signed_power_factor"])}, the calculation considers leading and lagging phase current '
                              f'with {_v(evidence.get("curve_value_kind"))} device curves, {_v(evidence["modulation"])} modulation '
                              f'and {_v(values["switching_frequency_Hz"])} Hz switching frequency. Positive DC power denotes discharge.')
        if "external_driver_power_W" in values:
            watts = values["external_driver_power_W"]
            if watts:
                paragraphs.append(f'The gate driver draws {_v(watts)} W outside the supplied HV DC terminals. '
                                  'The reported loss and efficiency cover power conversion between the HV DC and AC ports.')
            else:
                paragraphs.append('External gate-driver power is 0 W. Reported loss and efficiency cover the HV DC and AC ports.')
    elif line.get("mode") == "parked_charge":
        paragraphs = ["During parked charging, AC grid input supplies battery charging, the low-voltage load and conversion and conduction loss. "
                      "Positive battery charging power flows into the battery. Traction shaft output is outside this operating mode."]
    elif boundary == "integrated":
        paragraphs = ["The traction and low-voltage branches share the HV DC terminals. Delivered outputs are gearbox-shaft power and simultaneous LV terminal power. "
                      "Positive shared DC power denotes discharge."]
    else:
        shaft = "gearbox output shaft" if boundary == "e_axle" else "motor shaft"
        paragraphs = [f"The delivery boundary extends from the HV DC inverter terminals to the {shaft}. Positive DC power denotes discharge."]
    return '<h3>Supply boundary and model applicability</h3>' + "".join("<p>" + p + "</p>" for p in paragraphs)


def english_html(r, offer, run_id, selection):
    source = r["source"]
    parts = ['<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
             '<title>' + _v(r["rfq_id"]) + ' · Customer RFQ technical response</title><style>' + _STYLE + '</style></head><body>',
             '<header><p class="meta">Customer · ' + _v(r["customer"]) + ' · RFQ ' + _v(r["rfq_id"]) +
             ' · revision ' + _v(r["revision"]) + '</p><h1>Customer RFQ technical response</h1><p><b>' +
             BOUNDARIES[r["boundary"]] + '</b></p><p>Supplier · ' + (_v(r["supplier"]) if r.get("supplier") else "Name not supplied") +
             '</p><p>Offered design · <b>' + _v(r["offered_design"]) + '</b></p></header>']
    if r["components"]:
        parts.append('<p>Declared components · ' + ", ".join(_v(_name(v)) for v in r["components"]) + '</p>')
    verdict = '<p><b>RFQ requirements result</b> · ' + _state(r["verdict"]) + '</p>' + exclusion_summary(r["lines"], "en")
    if selection:
        parts.append(selection_html(selection, "en", verdict))
        verdict = ""
    parts.append('<div class="summary">' + verdict +
                 '<p>Model calculation at the specified operating points. Warranty and release require agreed physical test evidence.</p></div>')
    for i, (line, raw) in enumerate(zip(r["lines"], offer["lines"], strict=True)):
        parts.extend([f'<section id="line-{i}"><h2>' + _v(line["id"]) + ' · ' + _state(line["verdict"]) + '</h2>',
                      '<p><b>Original customer wording</b> · ' + _v(line["text"]) + '</p>',
                      '<p>Scope · ' + _v(SCOPES.get(line["scope"], line["scope"])) + '</p>'])
        if line.get("mode"):
            parts.append('<p>Operating mode · ' + _v(MODES.get(line["mode"], line["mode"])) + '</p>')
        if line["duration_s"] is not None:
            duration = "Continuous" if line["duration_s"] == "continuous" else _v(line["duration_s"]) + " s"
            parts.append('<p>Requested duration · ' + duration + '</p>')
        parts.append(_ports_and_loss_scope(r["boundary"], line))
        if line["evidence_ref"]:
            parts.append('<p>Customer document · ' + _v(line["evidence_ref"]) + '</p>')
        for entry in line["evidence"].get("customer_scope_exclusions", []):
            parts.append('<p><b>Customer-approved scope exclusion</b> · ' + _v(entry["clause"]) +
                         ' · Agreement ' + _v(entry["reference"]) + '</p>')
        open_items, checks = [], []
        for j, c in enumerate(line["checks"]):
            title, prefix = check_name(c["id"]), f"result.lines[{i}].checks[{j}]"
            cells = (f'{_v(title)}<small>{_v(c["id"])}</small>', f'<span data-path="{prefix}.actual">{_v(c["actual"])}</span>',
                     _v(SENSE.get(c.get("sense"), "Criterion")) + f' <span data-path="{prefix}.limit">{_v(c["limit"])}</span>',
                     _v(c["unit"]) if c["unit"] else "—", _state(c["status"]))
            checks.append(cells)
            action = check_action(c)
            if action:
                open_items.append('<li>' + _state(c["status"]) + ' · ' + _v(title) +
                                  (' · ' + _v(c["actual"]) if c["actual"] is not None else '') + ' · ' + action + '</li>')
        if open_items:
            parts.append('<h3>Open items and required actions</h3><ul>' + "".join(open_items) + '</ul>')
        if raw.get("open_clauses"):
            parts.append('<p>Declared open customer clauses · ' + _v(raw["open_clauses"]) + '</p>')
        if raw.get("next_test"):
            parts.append('<p>Requested follow-up test · ' + _v(raw["next_test"]) + '</p>')
        if checks:
            parts.append(_table(["Requirement or rating", "Calculated or observed", "Criterion", "Unit", "Result"], checks))
        metrics = [(_v(_name(k)), f'<span data-path="result.lines[{i}].metrics.{k}">{_v(line["metrics"][k])}</span>')
                   for k in METRICS if k in line["metrics"]]
        if metrics:
            parts.append('<h3>Calculated quantities</h3>' + _table(["Quantity and unit", "Value"], metrics))
        parts.append('<details><summary>Original technical rationale and source details</summary>' +
                     _json({k: line[k] for k in ("interfaces", "assumptions", "qualification", "next_actions")}) +
                     _json([{"id": c["id"], "label": c["label"], "detail": c["detail"]} for c in line["checks"]]) +
                     '</details></section>')
    if not r["lines"]:
        parts.append('<p>Specify customer requirements and operating points for evaluation.</p>')
    parts.extend([structured_lines(offer, "en"), '<section><h2>Technical sources and revision trace</h2><p>' +
                  _v(ORIGIN.get(source.get("origin"), source.get("origin"))) + ' · ' + _v(source["project_id"]) +
                  ' · revision ' + _v(source["revision"]) + '</p>',
                  _table(["Technical source", "Input SHA-256"], [(_v(_name(k)), _v(v)) for k, v in sorted(source["sections"].items())]),
                  '<p>Technical RFQ input SHA-256 <code>' + _v(r["input_sha256"]) + '</code></p>',
                  '<p>Evaluated configuration SHA-256 <code>' + _v(r["configuration_sha256"]) + '</code></p>',
                  '<p>Recorded evaluation SHA-256 <code>' + _v(run_id) + '</code></p></section></body></html>'])
    return "".join(parts)
