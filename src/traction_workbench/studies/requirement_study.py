"""From a customer's words to a scoped shaft-torque decision on a specific project.

The free-text reader accepts a deliberately small vocabulary of signed, single-point
requirements. File/API requests use the existing unit-tagged case format, including
bands, voltage intervals and rating envelopes. All numbers in explanations come from
the decision engine or the independent shaft-power necessary condition.
"""

from __future__ import annotations

import copy
import math
import re
import unicodedata

from ..analysis.rating import binding
from ..catalogue import catalogue_ratings
from ..decision import evaluate_requirement, jsonable
from ..errors import InputValidationError
from ..identity import content_sha256
from ..io import case_from_dict, drive_from_dict, rating_from_dict
from ..project import Project
from ..requirement_set import decision_row, summarize
from ..service import resolve_case_source
from ..units import Conversions, quantity, speed_rpm

_NUMBER = r"[+\-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)(?:[eE][+\-]?\d+)?"
_QUANTITY = re.compile(
    r"(?<![\w.,])(" + _NUMBER + r")\s*(kN\*m|N[·* ]?m|rpm|rad/s|Hz|kV|mV|V|ms|us|min|s|초)(?![a-zA-Z])",
    re.IGNORECASE)
_TERMS = {
    "torque": {"shaft": r"모터\s*축|축(?:의|에서)?|\b(?:motor\s+)?shaft\b",
               "electromagnetic": r"전자기|\belectromagnetic\b"},
    "speed": {"mechanical": r"기계(?:적)?(?=\s|속도|\d)|\bmechanical\b",
              "electrical": r"전기(?:적)?(?=\s|속도|\d)|\belectrical\b"},
    "voltage": {"inverter_dc_terminal": r"인버터\s*DC\s*단(?:자)?|\binverter\s+DC\s+terminal\b",
                "battery_ocv": r"배터리\s*(?:OCV|개방\s*전압)|\bbattery\s+OCV\b"},
    "scope": {"static": r"정적|정상\s*상태|\bstatic\b|\bsteady[- ]state\b",
              "continuous": r"연속|\bcontinuously?\b|\bcontinuous\b"},
    "direction": {"motoring": r"구동(?!계|기)|\bmotoring\b", "braking": r"회생(?:\s*제동)?|제동|\b(?:regen(?:erative)?|braking)\b"},
}
_FILLER = re.compile(
    r"에서|으로|요구(?:한다)?|토크|속도|전압|단일|유지(?:한다)?|달성(?:한다)?|가능(?:한가)?|[을를의에와과]|"
    r"\b(?:torque|speed|voltage|at|and|for|hold|deliver|with|is|can|be|met|sustain)\b|[\s,:;.?@()/]+",
    re.IGNORECASE)
_REQUIRED = {
    "torque": "축 토크 값·단위·정의(shaft)를 지정하세요.",
    "speed": "속도 값·단위와 기계/전기 기준을 지정하세요.",
    "voltage": "DC 전압 값·단위와 측정 단자를 지정하세요.",
}
_VERDICT_KO = {"PASS": "충족", "FAIL": "위반", "UNKNOWN": "미확정"}


def _object(value, path):
    if not isinstance(value, dict):
        raise InputValidationError("expected an object", field=path)
    return value


def _fields(obj, allowed, path):
    unexpected = sorted(set(obj) - set(allowed))
    if unexpected:
        raise InputValidationError(f"unsupported field(s) {unexpected}", field=path)


def _read_words(text):
    """Parse only supported clauses. Residual clauses remain verbatim for review."""
    rest = unicodedata.normalize("NFKC", text).replace("−", "-")
    quantities = {"torque": [], "speed": [], "voltage": [], "duration": []}
    unit_groups = {"torque": ("kN*m", "N*m", "N·m", "Nm", "N m"), "speed": ("rpm", "rad/s", "Hz"),
                   "voltage": ("kV", "mV", "V"), "duration": ("ms", "us", "min", "s", "초")}
    unit_lookup = {unit.lower(): (group, unit) for group, units in unit_groups.items() for unit in units}

    def quantity(match):
        number, spelling = match.groups()
        group, unit = unit_lookup[spelling.lower()]
        # SI prefix case matters (MV is not mV). Leave unknown spellings for review.
        if group in ("voltage", "torque") and spelling != unit:
            return match.group()
        quantities[group].append({"value": float(number.replace(",", "")), "unit": "s" if unit == "초" else unit})
        return " "

    rest = _QUANTITY.sub(quantity, rest)
    terms = {}
    for group, patterns in _TERMS.items():
        terms[group] = []
        for name, pattern in patterns.items():
            rest, matched = re.subn(pattern, " ", rest, flags=re.IGNORECASE)
            if matched:
                terms[group].append(name)
    rest = _FILLER.sub(" ", rest)
    return quantities, terms, " ".join(rest.split())


def draft_requirement(text: str, req_id: str = "REQ-1") -> dict:
    """Preserve the words, extract a signed point request, and flag every unparsed clause."""
    if not isinstance(text, str) or not text.strip():
        raise InputValidationError("original requirement text is required", field="text")
    quantities, terms, residual = _read_words(text)
    fields, issues, unresolved = {}, [], []
    for group in ("torque", "speed", "voltage", "duration"):
        values = quantities[group]
        if len(values) == 1:
            fields[group] = values[0]
        elif len(values) > 1:
            unresolved.append(f"{group} 값이 여러 개입니다. 범위·허용대·개별 요구 중 하나로 구조화하세요.")
        if len(terms.get(group, [])) > 1:
            unresolved.append(f"{group} 정의가 서로 다릅니다.")
    target, speed, voltage = (fields.get(key, {}) for key in ("torque", "speed", "voltage"))
    for group, field, key in (("torque", target, "torque"), ("speed", speed, "kind"), ("voltage", voltage, "port")):
        if len(terms[group]) == 1:
            field[key] = terms[group][0]
        if group not in fields or key not in field:
            issues.append(_REQUIRED[group])
    req = {"id": req_id, "text": text, "target": target, "conditions": {"speed": speed, "Vdc": voltage}}
    body = {"requirement": req}
    if "duration" in fields:
        req["duration"] = fields["duration"]
        body["scope"] = "duration"
        if terms["scope"]:
            unresolved.append("원문의 정적·연속 조건과 유지 시간 중 적용할 조건을 지정하세요.")
    elif terms["scope"] == ["static"]:
        body["scope"] = "static"
    elif terms["scope"] == ["continuous"]:
        req["duration"], body["scope"] = "continuous", "duration"
    else:
        issues.append("정적 운전점 또는 요구 지속시간을 지정하세요.")
        if len(terms["scope"]) > 1:
            unresolved.append("정적 운전점과 연속 운전이 모두 적혀 있습니다.")
    if len(terms["direction"]) == 1:
        body["direction"] = terms["direction"][0]
        if target.get("value") is not None and speed.get("value") is not None:
            mode = _shaft_mode(target["value"], speed["value"])
            if mode != body["direction"]:
                unresolved.append("요구한 구동·제동 방향과 입력 RPM·축 토크의 부호가 다릅니다.")
    elif len(terms["direction"]) > 1:
        unresolved.append("구동과 제동을 각각의 요구로 지정하세요.")
    if target.get("torque") == "electromagnetic":
        unresolved.append("전자기 토크와 축 토크를 연결할 손실·정의가 필요합니다.")
    if voltage.get("port") == "battery_ocv":
        issues.append("배터리 개방전압을 선언했습니다. 적용 범위와 근거가 있는 source_model을 입력하세요.")
    if residual:
        unresolved.append("추가 해석이 필요한 원문 구절: " + residual)
    for group, values in quantities.items():
        if any(not math.isfinite(v["value"]) for v in values):
            raise InputValidationError("non-finite value", field=group)
    if unresolved:
        body["unresolved"] = unresolved
    return {"body": body, "issues": issues + unresolved, "ready": not issues and not unresolved, "text": text}


def example_requirement() -> dict:
    return draft_requirement("정적 축 토크 150 N·m, 기계 12000 rpm, 인버터 DC 단자 600 V", "REQ-TS-012")["body"]


def _shaft_mode(torque, speed):
    if speed == 0:
        return "standstill"
    if torque == 0:
        return "zero_torque"
    return "motoring" if (torque > 0) == (speed > 0) else "braking"


def _validate_request(body):
    _object(body, "study")
    _fields(body, ("requirement", "scope", "direction", "ratings", "source_model", "error_budget",
                   "unresolved", "question"), "study")
    req = _object(body.get("requirement"), "requirement")
    _fields(req, ("id", "revision", "text", "source", "quantity", "port", "target", "conditions", "Vdc_quantifier",
                  "operator", "band", "duration",
                  "exclusions"), "requirement")
    if not all(isinstance(req.get(k), str) and req[k].strip() for k in ("id", "text")):
        raise InputValidationError("id and original text are required", field="requirement")
    scope = body.get("scope")
    if scope not in (None, "static", "duration"):
        raise InputValidationError("scope must be static or duration", field="scope")
    if scope == "static" and req.get("duration") is not None:
        raise InputValidationError("a static-only request conflicts with its stated duration", field="scope")
    if body.get("direction") not in (None, "motoring", "braking", "standstill", "zero_torque"):
        raise InputValidationError("unknown shaft power direction", field="direction")
    conditions = _object(req.get("conditions", {}), "requirement.conditions")
    _fields(conditions, ("speed", "Vdc", "initial_state", "coolant_temp", "winding_temp", "magnet_temp",
                         "switching_frequency"), "requirement.conditions")
    open_items = body.get("unresolved", [])
    if not isinstance(open_items, list) or any(not isinstance(x, str) or not x.strip() for x in open_items):
        raise InputValidationError("expected a list of open clauses", field="unresolved")
    issues = list(open_items)
    for group, data, definition in (("torque", req.get("target"), "torque"),
                                    ("speed", conditions.get("speed"), "kind"),
                                    ("voltage", conditions.get("Vdc"), "port")):
        data = {} if data is None else _object(data, group)
        allowed = {"value", "unit", definition}
        optional = {"torque": {"port"}, "voltage": {"quantifier"}}.get(group, set())
        _fields(data, allowed | optional, group)
        if any(data.get(k) is None or data.get(k) == "" for k in allowed):
            issues.append(_REQUIRED[group])
    voltage = conditions.get("Vdc") or {}
    if voltage.get("port") == "battery_ocv" and not body.get("source_model"):
        issues.append("배터리 개방전압과 인버터 단자 사이의 전원 모델·근거를 입력하세요.")
    if body.get("source_model") and voltage.get("port") != "battery_ocv":
        raise InputValidationError("source_model only applies to a declared battery_ocv port", field="source_model")
    if not isinstance(body.get("ratings", []), list):
        raise InputValidationError("ratings must be an array", field="ratings")
    # The typed engine cannot discharge an additional waveform, efficiency or power
    # requirement named in the original sentence. Do not report the simpler question
    # as the customer's answer. Independent clauses belong in their own analysis.
    _, _, leftover = _read_words(req["text"])
    if re.search(r"효율|리플|고장\s*시|안전\s*상태|\b(?:efficiency|ripple|overshoot|THD|FTTI)\b|%"
                 r"|\d\s*(?:kW|MW|A(?:rms|pk)?)(?![a-zA-Z])", leftover, re.IGNORECASE):
        issues.append("원문의 추가 요구를 별도 제약으로 구조화하세요. " + leftover)
    if re.search(r"또는|\bor\b", leftover, re.IGNORECASE):
        issues.append("선택 조건을 하나의 정적 운전점으로 판단할 수 없습니다. 각 조건을 명시하세요.")
    return req, issues


def _check_reading(req, body, pole_pairs):
    """Cross-check point values whose meaning is unambiguous in the bounded language.

    A customer can specify a braking torque as an unsigned magnitude. The typed
    shaft target carries the sign. Free prose outside this reader remains the
    operator's declared interpretation; the text is always kept with the run.
    """
    values, terms, _ = _read_words(req["text"])
    if any(len(v) > 1 for v in (*terms.values(), *values.values())):
        return
    speed, vdc = req["conditions"]["speed"], req["conditions"]["Vdc"]
    definitions = (("torque", req["target"]["torque"]), ("speed", speed["kind"]), ("voltage", vdc["port"]))
    for group, actual in definitions:
        if terms[group] and terms[group][0] != actual:
            raise InputValidationError("구조화한 정의가 원문과 다릅니다.", field=group)
    conversions = Conversions()
    mechanical_rpm = speed_rpm(speed, "requirement.speed", conversions, pole_pairs)

    def same_quantity(a, b):
        # Only conversion arithmetic is involved. Allow a few floating-point roundoff steps.
        return abs(a - b) <= 4 * max(math.ulp(a), math.ulp(b))

    if values["torque"]:
        written = quantity(values["torque"][0], "torque", "text.target")
        actual = quantity(req["target"], "torque", "requirement.target")
        if written > 0 and terms["direction"] == ["braking"] and _shaft_mode(actual, mechanical_rpm) == "braking":
            written = math.copysign(written, actual)
        if not same_quantity(written, actual):
            raise InputValidationError("구조화한 축 토크가 원문의 값과 다릅니다.", field="target")
    if values["speed"] and terms["speed"]:
        written = speed_rpm({**values["speed"][0], "kind": terms["speed"][0]}, "text.speed", conversions, pole_pairs)
        if not same_quantity(written, mechanical_rpm):
            raise InputValidationError("구조화한 속도가 원문의 값과 다릅니다.", field="speed")
    if values["voltage"] and not isinstance(vdc["value"], (list, tuple)):
        written = quantity(values["voltage"][0], "voltage", "text.Vdc")
        if not same_quantity(written, quantity(vdc, "voltage", "requirement.Vdc")):
            raise InputValidationError("구조화한 전압이 원문의 값과 다릅니다.", field="Vdc")
    original_duration = values["duration"]
    if original_duration:
        entered = req.get("duration")
        if (not isinstance(entered, dict) or not same_quantity(quantity(original_duration[0], "time", "text.duration"),
                                                               quantity(entered, "time", "requirement.duration"))):
            raise InputValidationError("구조화한 유지 시간이 원문의 값과 다릅니다.", field="duration")
    if terms["scope"] == ["continuous"] and req.get("duration") != "continuous":
        raise InputValidationError("원문에 연속 운전 조건이 있습니다.", field="duration")
    if terms["scope"] == ["static"] and (req.get("duration") is not None or body.get("scope") == "duration"):
        raise InputValidationError("원문은 정적 운전점을 지정합니다.", field="scope")
    if terms["direction"] and terms["direction"][0] != _shaft_mode(
            quantity(req["target"], "torque", "requirement.target"), mechanical_rpm):
        raise InputValidationError("구조화한 운전 방향과 원문의 부호 정의가 다릅니다.", field="direction")


def _condition(cr):
    point = cr.primary.point
    return {
        "scenario": cr.scenario.describe(), "electrical": cr.primary.electrical.status.verdict,
        "policy": cr.primary.policy_claim.status.verdict, "any_control_dc": cr.primary.physical_dc.status.verdict,
        "duration": cr.duration.status.verdict if cr.duration is not None else "NOT_EVALUATED",
        "verdict": cr.requirement_claim.status.verdict,
        "mode": None if point is None else point.energy_mode,
        "shaft_torque_Nm": None if point is None else point.Tshaft_Nm,
        "shaft_power_W": None if point is None else point.Pshaft_W,
        "dc_power_W": None if point is None else point.Pdc_W,
        "id_peak_A": None if point is None else point.id_A, "iq_peak_A": None if point is None else point.iq_A,
        "margin_Nm": cr.torque_margin_Nm,
        "constraints": [] if point is None else [c.to_dict() for c in point.constraints],
        "detail": cr.requirement_claim.detail,
    }


def _next_actions(row, conditions, issues):
    actions = list(issues)
    if any(c["duration"] == "UNKNOWN" for c in conditions):
        actions.append("같은 제품·제어·초기 열 상태에서 유지시간 정격과 냉각 조건을 확인해 다시 판정하세요.")
    if row["spec_check"]["status"] == "violated":
        actions.append("축 출력의 필요조건을 위반한 전원 한계를 확인하고 같은 요구로 대안을 비교하세요.")
    if row["class"] == "outside_model":
        actions.append("요구 운전점과 온도를 포함하는 모델 자료를 추가하세요.")
    if "missing_input" in row["classes"]:
        actions.append("요구 및 DC 한계의 누락값을 확인하고 같은 조건에서 다시 계산하세요.")
    if not actions:
        actions.append("지배 제약과 여유를 검토한 뒤 같은 조건의 설계 대안을 비교하세요." if row["verdict"] == "PASS"
                       else "조건별 위반량과 계산 근거를 확인하고 원인을 바꾸는 설계 대안을 시험하세요."
                       if row["verdict"] == "FAIL" else "미확정 사유와 필요한 자료를 근거 기록에서 확인하세요.")
    return list(dict.fromkeys(actions))


def _eligible_ratings(raw_ratings, drive_spec):
    """Use the same admissible evidence when searching for a source root and when judging its torque."""
    accepted, rejected = [], []
    if raw_ratings:
        drive = drive_from_dict(drive_spec)
        product = {"drive_id": drive.drive_id, "drive_revision": drive.revision,
                   "drive_content_sha256": content_sha256(drive)}
        for raw in raw_ratings:
            env = rating_from_dict(_object(raw, "ratings[]"), Conversions())
            state, reasons = binding(env, product)
            keys = dict(env.applies_to)
            if not (keys.get("drive_id") or keys.get("drive_content_sha256")):
                reasons.append("제품 식별자 또는 모델 내용 해시가 필요합니다.")
            if env.control_policy != "minimum_current" and "control_policy" not in env.irrelevant_conditions:
                reasons.append("최소전류 제어 정책에서 적용할 수 있는 정격 근거가 필요합니다.")
            if state != "confirmed" or reasons:
                rejected.append({"id": env.envelope_id, "reasons": reasons})
            else:
                accepted.append(raw)
    return accepted, rejected


def _boundary_proposal(record, conditions):
    """Turn the demand of a checked policy point into a testable DC-boundary alternative."""
    variables = {"DC_CHARGE_POWER": "charge_power_max_W", "DC_CHARGE_CURRENT": "charge_current_max_A",
                 "DC_DISCHARGE_POWER": "discharge_power_max_W", "DC_DISCHARGE_CURRENT": "discharge_current_max_A"}
    changes, paths = {}, []
    for i, condition in enumerate(conditions):
        solution = record.conditions[i].primary
        if solution.model_issues or condition["electrical"] != "PASS" or not dict(solution.acceptance).get("passed"):
            continue
        for j, constraint in enumerate(condition["constraints"]):
            variable = variables.get(constraint["name"])
            if variable and constraint["state"] == "VIOLATED":
                changes[variable] = max(changes.get(variable, 0.0), abs(constraint["demand"]))
                paths.append(["conditions", i, "constraints", j, "demand"])
    if not changes:
        return None
    return {"status": "NOT_RUN", "evidence_paths": paths,
            "candidate": {"id": "정책 운전점의 DC 한계", "changes": changes,
                          "reason": "기준 운전점에서 계산한 전력·전류 크기를 한계로 놓고 같은 조건에서 다시 평가한다. "
                                    "표본 경계값이며 정격 여유와 실제 소스의 지원 여부는 별도 확인한다."}}


def run_requirement(body: dict, project: Project) -> dict:
    """Evaluate the typed reading on explicit project data. Malformed quantities raise InputValidationError."""
    req, issues = _validate_request(body)
    if not isinstance(project, Project):
        raise InputValidationError("select a project", field="project")
    identity = project.identity(("drive", "dc_source"))
    identity["origin"] = project.origin
    identity["provenance"] = {name: copy.deepcopy(project.sections[name].provenance) for name in identity["sections"]}
    if issues:
        return {"verdict": "INPUT_REQUIRED", "summary": "계산에 필요한 요구 정의를 확인하세요.",
                "next_actions": issues, "record": None, "conditions": [], "layers": {}, "spec_check": None,
                "source": identity, "original_text": req["text"]}
    # Do not replace an explicit empty project limit with an example. The case parser
    # accepts the same explicit 'unlimited' declaration as project files.
    limits = project.limits_dict()
    units = (("discharge_power_max_W", "discharge_power_max", "W"), ("charge_power_max_W", "charge_power_max", "W"),
             ("discharge_current_max_A", "discharge_current_max", "A"), ("charge_current_max_A", "charge_current_max", "A"))
    source_limits = {key: ("unlimited" if math.isinf(limits[k]) else {"value": limits[k], "unit": unit})
                     for k, key, unit in units if limits[k] is not None}
    source_limits["source"] = project.dc_limits().source
    drive_spec = project.data("drive")
    ratings, excluded = _eligible_ratings(body.get("ratings", []), drive_spec)
    case_data = {"requirement": req, "drive": drive_spec, "scenario": {"source_limits": source_limits},
                 "ratings": ratings, "error_budget": body.get("error_budget"),
                 "source_model": body.get("source_model")}
    resolved, coupling, extra = resolve_case_source(case_data)
    case = case_from_dict(resolved)
    parsed, drive = case.requirement, case.drive
    _check_reading(req, body, drive.motor.pole_pairs)
    if body.get("direction"):
        band = parsed.band_Nm if parsed.operator == "band" else 0
        if any(body["direction"] != _shaft_mode(t, parsed.speed_rpm)
               for t in (parsed.target_Nm - band, parsed.target_Nm + band)):
            raise InputValidationError("direction conflicts with signed torque and speed", field="direction")
    rec = evaluate_requirement(parsed, drive, scenario=case.scenario, source_limits=case.limits,
                               ratings=case.ratings, source_coupling=coupling, extra_claims=extra,
                               error_budget=case.error_budget, catalogue=catalogue_ratings(drive_spec))
    # The model-free shaft-power bound needs a declared *terminal* voltage. For an
    # OCV input the terminal value already depends on the source model.
    row = decision_row(rec, case.limits) if coupling is None else summarize(rec, case.limits)
    if coupling is not None:
        row["spec_check"]["basis"] = "전원 모델이 계산한 인버터 단자전압에서의 조건부 검사"
    verdict = row["verdict"]
    scope = body.get("scope") or ("duration" if parsed.duration_s is not None else "unspecified")
    reasons = []
    if parsed.duration_s is None and scope != "static":
        reasons.append("요구 지속시간 또는 정적 운전점만을 검토한다는 범위를 명시하세요.")
        if verdict == "PASS":
            verdict = "UNKNOWN"
            row = {**row, "model_verdict": "PASS", "model_reasons": row["reasons"], "verdict": verdict,
                   "status": "UNKNOWN", "reasons": ["REQUIREMENT_INCOMPLETE"], "class": "missing_input",
                   "classes": ["missing_input"], "class_label_ko": "요구 시간 범위 미확정",
                   "class_label_en": "time scope not declared", "next_data": reasons}
    conditions = [_condition(cr) for cr in rec.conditions]
    scope_ko = "정적 운전점" if scope == "static" else "지속시간 포함" if scope == "duration" else "지속시간 미지정"
    summary = f"{parsed.req_id} · {scope_ko} · {_VERDICT_KO[verdict]} ({verdict})"
    record = rec.to_dict()
    data = {"verdict": verdict, "summary": summary, "scope": scope, "original_text": req["text"],
            "source": identity, "record": record, "layers": rec.layers, "conditions": conditions,
            "row": row, "spec_check": row["spec_check"], "unit_conversions": case.conversions.records,
            "excluded_ratings": excluded, "next_actions": _next_actions(row, conditions, reasons)}
    proposal = _boundary_proposal(rec, conditions)
    if proposal:
        data["proposed_comparison"] = proposal
        data["next_actions"].insert(0, "계산한 DC 한계를 경계 후보로 비교해 토크·전압·전류 제약을 다시 확인하세요.")
    data["explanation"] = answer_requirement(data, body.get("question", "판정 근거"))
    return jsonable(data)


def _limiting_text(result):
    row = result["row"]
    if row["spec_check"]["status"] == "violated":
        messages = []
        for check in row["spec_check"]["checks"]:
            if check["holds"]:
                continue
            unit = "W" if check["limit"].endswith("_W") else "A"
            messages.append(f"방전 필요 하한 {check['need']:.5g} {unit}, 허용 {check['limit_value']:.5g} {unit}")
        return " · ".join(messages)
    # Choose a failing condition first, then an open one. A range can have many witnesses.
    rank = {"FAIL": 0, "UNKNOWN": 1, "PASS": 2}
    condition = min(result["conditions"], key=lambda c: rank[c["verdict"]])
    if "catalogue_ratings" in result["record"]["input_snapshot"] and condition["verdict"] != "PASS":
        inspected = next((r for r in result["record"]["conditions"] if r["scenario"] == condition["scenario"]), None)
        for entry in (inspected or {}).get("requirement_claim_at_this_condition", {}).get("evidence", []):
            if any(q["status"] != "PASS" for q in entry.get("data", {}).get("checks", []) if isinstance(q, dict)):
                return entry["summary"]
    labels = {"VOLTAGE": "명령 상전압(피크)", "CURRENT": "기본파 상전류(피크)", "DC_DISCHARGE_POWER": "DC 방전전력",
              "DC_CHARGE_POWER": "DC 충전전력", "DC_DISCHARGE_CURRENT": "DC 방전전류",
              "DC_CHARGE_CURRENT": "DC 충전전류"}
    items = [c for c in condition["constraints"] if c["name"] in labels and c["state"] in ("VIOLATED", "ACTIVE")]
    parts = [f"{condition['scenario']['speed_rpm_mechanical']:g} rpm, {condition['scenario']['Vdc_V_inverter_dc_terminal']:.5g} V"]
    if items:
        item = min(items, key=lambda c: c["state"] != "VIOLATED")
        unit = item["unit"].split()[0]
        parts.append(f"{labels[item['name']]} 여유 {item['slack']:+.4g} {unit}")
    if condition["margin_Nm"] is not None:
        parts.append(f"요구 토크 대비 능력 여유 {condition['margin_Nm']:+.4g} N·m")
    if condition["duration"] == "UNKNOWN":
        parts.append("유지시간 근거 미확정")
    elif condition["policy"] != "PASS" and not items:
        parts.append(row["class_label_ko"])
    return " · ".join(parts)


def answer_requirement(result: dict | None, question: str) -> dict:
    """A bounded engineering assistant. Return concrete evidence paths or an open question."""
    if not result or not result.get("record"):
        return {"status": "NO_EVIDENCE", "text": "요구를 구조화하고 운전점 계산을 실행하세요.", "citations": []}
    if not isinstance(question, str) or not question.strip():
        raise InputValidationError("a question is required", field="question")
    q, row = question.casefold(), result["row"]
    ref = {"record_id": result["record"]["record_id"], "input_sha256": result["record"]["input_sha256"]}
    if re.fullmatch(r"(?:실측(?: 근거| 검증)?|하드웨어(?: 검증)?|qualification|measured(?: evidence)?)\s*[?]?", q):
        message, paths = str(row["qualification"]), ["record.verdict.layers.qualification"]
    elif re.fullmatch(r"(?:다음(?: 시험| 행동| 검증)?|어떤 시험이 필요(?:한가)?|next(?: test| action)?)\s*[?]?", q):
        message, paths = " ".join(result["next_actions"]), ["next_actions", "row.spec_check", "record.next_actions"]
    elif re.fullmatch(r"(?:대안|설계 대안|개선|alternative|candidate)\s*[?]?", q):
        if result.get("proposed_comparison"):
            proposal = result["proposed_comparison"]
            return {**ref, "status": "PROPOSED", "text": proposal["candidate"]["reason"],
                    "comparison": proposal["candidate"], "citations": proposal["evidence_paths"]}
        levers = [lever["parameter"] for lever in row["levers"]]
        message = ("같은 조건에서 비교할 설계 변수는 " + ", ".join(levers) + "입니다."
                   if levers else "현재 결과에 대응하는 설계 변수는 미확정입니다.")
        paths = ["row.levers", "row.limiting_all"]
    elif re.fullmatch(r"(?:판정 근거|원인|왜|결론|why|verdict|evidence)\s*[?]?", q):
        message = result["summary"] + " · " + _limiting_text(result)
        paths = ["conditions", "row.spec_check", "record.conditions"]
    else:
        return {**ref, "status": "OUT_OF_SCOPE", "text": "지원하는 질문은 판정 근거, 설계 대안, 다음 시험, 실측 근거입니다.",
                "citations": []}
    return {**ref, "status": "ANSWERED", "text": message, "citations": paths}
