"""Present the same evidence fields to desktop, CSV and an offline review report."""
from __future__ import annotations

import csv
import io
import json
from html import escape
from itertools import chain

from ..errors import InputValidationError
from ..i18n import constraint_label

LABELS = {"requirement": "요구 적합성", "experiment": "설계 대안 비교",
          "protection": "고장과 보호 반응", "correlation": "측정 상관·다음 시험", "offer": "공급 범위·고객 RFQ", "system": "시스템 설계 선택",
          "inverse_design": "고객 요구로 PE 부품 역설계", "bus_energy": "공통 DC 링크 에너지 경로",
          "peak_evidence": "전압 여유와 실물 근거", "decision_campaign": "후보 선택을 위한 시험 계획",
          "duty_envelope": "제품별 운전 가능 영역"}
STATUS = {"PASS": "충족", "FAIL": "위반", "UNKNOWN": "미확정", "NOT_APPLICABLE": "적용 제외",
          "INPUT_REQUIRED": "입력 보완", "NOT_RUN": "미실행", "COMPARED": "비교 완료"}
STATUS.update(REVERSAL="선택 변경", SUPPORTED="시험 조건에서 선택 지지", ALL_EXCLUDED="모든 후보 기각",
              EVIDENCE_REQUIRED="시험 근거 필요")
ACTIONS = {"adopt": "채택", "reject": "기각", "defer": "판단 보류", "withdraw": "이전 선택 철회"}
EVIDENCE_TERMS = {
    **STATUS, "COMPATIBLE_WITH_SAMPLES": "관측과 양립", "REFUTED": "독립 관측으로 반증", "UNTESTED": "미시험",
    "DISCRIMINATING": "두 후보의 예상 범위가 분리됨", "OVERLAP": "예상 범위가 겹침",
    "RESOURCE_LIMIT": "시험 자원 제약", "NEEDS_INPUT": "시험 조건 보완 필요",
    "NOT_ASSESSED": "미평가", "NOT_EVALUATED": "미평가", "NOT_REQUIRED": "요구 범위 밖",
    "OPEN_ITEMS": "확인할 요구가 남아 있음", "CERTIFIED": "수치 검산 완료",
    "improved": "개선", "worse": "악화", "equal": "같음", "overlap": "우열 미확정",
    "synthetic": "합성 자료", "measured": "실측 자료", "external_model": "외부 모델",
}
METRICS = {"i_phase_peak_A": "상전류 피크 (A)", "v_dc_max_V": "DC 링크 최대 전압 (V)",
           "T_brake_peak_Nm": "최대 제동 토크 (N·m)", "FDTI_ms": "고장 검출 시간 (ms)",
           "FRTI_ms": "검출 후 안전 조건 도달 시간 (ms)", "FHTI_ms": "고장 후 안전 조건 도달 시간 (ms)",
           "current_margin_A": "상전류 여유 (A)", "current_rating_A": "상전류 정격 (A)",
           "voltage_margin_V": "전압 여유 (V)", "system_loss_W": "전원·구동계 총 손실 (W)",
           "drive_loss_W": "구동계 손실 (W)", "source_loss_W": "전원 손실 (W)", "cost": "제시한 기준의 비용",
           "terminal_voltage_V": "인버터 단자 전압 (V)", "dc_current_A": "DC 전류 (A)",
           "inverter_loss_W": "인버터 손실 (W)", "copper_loss_W": "동손 (W)",
           "winding_temp_C": "권선 온도 (°C)", "winding_margin_K": "권선 온도 여유 (K)"}
LAYERS = {"mathematical": "수치 해", "model": "모델 판정", "requirement": "전체 요구",
          "qualification": "실기 검증 수준", "robustness": "불확실성에 대한 여유"}
DETAIL_FIELDS = {
    "system": (("검토 범위", ("scope",)), ("공통 고장 조건", ("fault_condition",)), ("고정 고객 요구 SHA-256", ("customer_requirements_sha256",))),
    "offer": (("공급 경계", ("boundary",)), ("계산에 사용한 자료", ("source",)), ("실물 검증 수준", ("qualification",))),
    "requirement": (("적용 범위", ("scope",)), ("모델·데이터 출처", ("source",)),
                    ("계산 가정", ("record", "assumptions")), ("미평가 항목", ("record", "not_evaluated")),
                    ("미결 요구", ("row", "open_items")), ("제외된 정격", ("excluded_ratings",)),
                    ("수치 설정", ("record", "numerical_settings")), ("단위 변환", ("unit_conversions",))),
    "experiment": (("적용 범위", ("scope",)), ("샘플링 범위", ("coverage",)), ("탐색 방법", ("method",)),
                   ("미탐색 영역", ("refinement",)), ("손실의 모델 경계", ("loss_ownership",)),
                   ("모델 출처", ("drive",)), ("수치 설정", ("settings",))),
    "protection": (("적용 범위", ("evaluation", "scope")), ("모델 조건", ("info",)),
                   ("수치 해상도·모델 한계", ("precision",)), ("사건의 시간 기준", ("evaluation", "event_definitions")),
                   ("고장별 관측 근거", ("fault_exposure",)), ("중단 사유", ("stop_reason",))),
    "correlation": (("검증 범위", ("qualification",)), ("운전·측정 조건", ("conditions",)),
                    ("보정 도메인", ("domain",)), ("독립 검증 계측 오차", ("holdout",)),
                    ("제안한 시험 조건", ("next_test",)), ("CSV SHA-256", ("csv_sha256",))),
}


def display(value, language="ko"):
    if value is None:
        return "Undetermined" if language == "en" else "미확정"
    if isinstance(value, (list, tuple)) and value and all(type(x) in (float, int) for x in value):
        return "[" + ", ".join(display(x) for x in value) + "]"
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True)
    if isinstance(value, float):
        return f"{value:.7g}"
    return str(value)


def evidence_text(row, language="ko"):
    """User-facing rendering; CSV and the evidence locator retain the exact raw value."""
    if "display" in row:
        return row["display"]
    value, path = row["value"], row["path"]
    if language == "en":
        return "Declared unbounded" if value == "명시적 무제한" and path and path[-1] == "limit" else display(value, "en")
    if isinstance(value, str) and path and (path[-1] in ("status", "verdict", "overall", "origin", "electrical",
                                                        "any_control_dc", "policy", "duration")
                                             or "effects" in path):
        return EVIDENCE_TERMS.get(value, value)
    return display(value)


def at_path(obj, path):
    for part in path:
        obj = obj[part]
    return obj


def choices_for(run):
    kind, result = run["kind"], run["result"]
    from . import pe_review
    if kind in pe_review.KINDS:
        return pe_review.choices(run)
    if kind == "offer":
        from .offer_review import offer_choices
        return offer_choices(run)
    if kind == "system":
        return [c["name"] for c in result["candidates"]]
    if kind == "experiment":
        return [c["id"] for c in result["candidates"]]
    if kind == "protection":
        candidates = [c["candidate"] for c in result.get("comparison", {}).get("rows", [])]
        return candidates or ["scenario"]
    return [kind]


def view(run, *, system_language="ko") -> dict:
    try:
        return _view(run, system_language)
    except (TypeError, KeyError, IndexError, AttributeError) as exc:
        raise InputValidationError(f"결과에 필요한 근거 필드의 형식 또는 경로를 확인하세요 ({exc}).", field="run.result") from exc


def _view(run, system_language) -> dict:
    from . import pe_review
    if run["kind"] in pe_review.KINDS:
        return pe_review.build(run)
    if run["kind"] == "offer":
        from .offer_review import build
        return build(run)
    r = run["result"]
    rows = []

    def add(label, *path, value_key=None):
        if value_key is not None:
            path += (value_key,)
        value = at_path(r, path)
        rows.append({"label": label, "value": value, "path": list(path)})

    kind = run["kind"]
    if kind == "system":
        from .system_design import fault_cases, fault_line_ids, untested_regen_lines
        from . import system_terms
        en = system_language == "en"
        def term(ko):
            return system_terms.term(ko, system_language)
        candidates = r["candidates"]
        status = "COMPARED"
        summary = (f"Designs meeting the common RFQ conditions · {len(r['passing'])} of {len(candidates)}" if en else
                   f"같은 고객 요구 · 설계 {len(candidates)}개 중 검토 조건 충족 {len(r['passing'])}개")
        next_action = ("Review the margins and outstanding safety requirements before selecting a design or its next test." if en else
                       "충족 후보의 제약 여유와 다른 안전 요구를 확인한 뒤 설계 또는 다음 시험을 선택하세요.")
        condition = r["fault_condition"]
        offer = run.get("task", {}).get("input", {}).get("offer", {})
        untested = r.get("untested_regen_points") or untested_regen_lines(offer, condition)
        if condition:
            summary += (" · Fault tests at " if en else " · 고장 시험 지정 ") + ", ".join(fault_line_ids(condition))
        if not r["passing"] and candidates:
            candidate = candidates[0]
            check = candidate.get("limiting_check") or {}
            cases = fault_cases(candidate, condition)
            if candidate["nominal"] != "PASS" and check:
                next_action = f"{candidate['name']} · {check['line_id']} · {system_terms.check_title(check, system_language)} ({check['status']}). "
                next_action += system_terms.next_for_check(check, system_language)
            elif cases:
                line_id = candidate["fault"].get("limiting_line_id", next(iter(cases)))
                next_action = f"{candidate['name']} · {line_id} · {cases[line_id]['reason']}"
        if r["next_tests"]:
            t = r["next_tests"][0]
            field, unit = system_terms.FIELDS.get(t["field"], (t["field"], ""))
            suffix = " " + unit if unit else ""
            next_action = (f"Retest {field.lower()} at {t['test_value']:g}{suffix} between {t['low'][0]:g} and {t['high'][0]:g}{suffix}."
                           if en else f"{t['field']} · {t['low'][0]:g}와 {t['high'][0]:g} 사이의 {t['test_value']:g}에서 같은 요구를 다시 시험하세요.")
        intervals = r.get("resolved_debounce_intervals", [])
        if intervals:
            for i, interval in enumerate(intervals):
                for key, title in (("low", "낮은 설정"), ("high", "높은 설정"), ("period_ms", "감시 주기 (ms)"),
                                   ("low_consecutive_samples", "낮은 설정의 연속 표본 수"),
                                   ("high_consecutive_samples", "높은 설정의 연속 표본 수")):
                    add(f"{term('디바운스 경계')} {i+1} · {term(title)}", "resolved_debounce_intervals", i, key)
            if not r["next_tests"]:
                it = intervals[0]
                next_action = (f"{condition['backup']} · {it['period_ms']:g} ms 주기에서 연속 "
                               f"{it['low_consecutive_samples']}회 {it['low'][1]}, {it['high_consecutive_samples']}회 {it['high'][1]}. "
                               "ADC 변환 전후로 고장 시각을 바꿔 검출과 브리지 전환을 확인하세요. 센서 펄스 시험으로 단시간 신호 편차에 대한 반응도 비교할 수 있습니다.")
                if en:
                    next_action = (f"{condition['backup']} samples every {it['period_ms']:g} ms. At {it['low_consecutive_samples']} "
                                   f"consecutive samples the result is {it['low'][1]}, at {it['high_consecutive_samples']} it is {it['high'][1]}. "
                                   "Vary the fault timing around the ADC conversion and check detection and bridge transition. "
                                   "Use a sensor pulse to compare responses to brief excursions.")
                if it["low_consecutive_samples"] == it["high_consecutive_samples"]:
                    next_action = ("The same sample count produced different verdicts. Compare both waveforms and initial conditions." if en else
                                   "같은 연속 표본 수에서 서로 다른 판정이 나왔습니다. 두 후보의 실제 파형과 초기조건을 대조하세요.")
        if untested:
            summary += (" · Untested regenerative points: " if en else " · 미시험 회생점 ") + ", ".join(untested)
            if r["passing"]:
                next_action = ("Select additional regenerative points for fault testing. Untested: " if en else
                               "고장 반응이 필요한 추가 회생점을 시험 조건에서 선택하세요. 미시험 운전점 ") + ", ".join(untested)
            if "untested_regen_points" in r:
                add(term("고장 미시험 회생 운전점"), "untested_regen_points")
        for i, candidate in enumerate(candidates):
            key = ("candidates", i)
            title = candidate["name"] + " · "
            add(title + term("검토 범위 종합"), *key, "status")
            add(title + term("고객 운전점 전체"), *key, "nominal")
            if candidate.get("inverter_rating"):
                for name, label in (("inverter_id", "적용 인버터"), ("source", "정격을 읽은 위치"),
                                    ("electrical_sha256", "인버터 전기사양 지문"), ("frequency_basis", "주파수 적용 근거")):
                    add(title + term(label), *key, "inverter_rating", name)
                if "proposed_current_peak_A" in candidate["inverter_rating"]:
                    add(title + term("제안 설계 변경 전류 상한 (A peak)"), *key, "inverter_rating", "proposed_current_peak_A")
            if candidate["limiting_check"]:
                check = candidate["limiting_check"]
                for field, label in (("actual","계산값"), ("limit","제약값"), ("relative_margin","상대 여유")):
                    add(title + check["line_id"] + " · " + system_terms.check_title(check, system_language) + " · " + term(label), *key, "limiting_check", field)
            for j, line in enumerate(candidate["lines"]):
                add(title + line["id"] + " " + term("요구"), *key, "lines", j, "status")
                for k,ch in enumerate(line["checks"]):
                    if candidate.get("inverter_rating") and ch["id"] == "current":
                        add(title + line["id"] + " · " + term("요구 상 피크 전류 (A)"), *key, "lines", j, "checks", k, "actual")
                        add(title + line["id"] + " · " + term("적용 설계 한계 (A peak)"), *key, "lines", j, "checks", k, "limit")
                    if ch["status"] in ("FAIL", "UNKNOWN", "INPUT_REQUIRED"):
                        add(title + line["id"] + " · " + system_terms.check_title(ch, system_language), *key, "lines", j, "checks", k, "status")
                if line["regen_cap_status"] != "NOT_APPLICABLE":
                    add(title + line["id"] + " " + term("회생 토크 보존"), *key, "lines", j, "regen_cap_status")
            fault = candidate["fault"]
            if fault and "cases" in fault:
                add(title + term("전체 지정 고장 운전점"), *key, "fault", "status")
                add(title + term("종합 판정을 제한한 고장 운전점"), *key, "fault", "limiting_line_id")
            for point, case in fault_cases(candidate, condition).items():
                prefix = (*key, "fault", "cases", point) if "cases" in fault else (*key, "fault")
                label_prefix = title + point + " · "
                add(label_prefix + term("선택한 고장 요구 종합"), *prefix, "status")
                if "voltage_status" in case:
                    add(label_prefix + term("DC 링크 전압 판정"), *prefix, "voltage_status")
                for req in case.get("required_fault_verdicts", {}):
                    add(label_prefix + req, *prefix, "required_fault_verdicts", req)
                if "peak_V" in case.get("fine", {}):
                    for metric, label in (("peak_V", "DC 링크 피크 (V)"), ("headroom_J", "개방 시 에너지 여유 (J)"),
                                          ("energy_to_peak_J", "피크까지 축적된 에너지 (J)"),
                                          ("integrated_net_input_J", "독립 순전력 적분 (J)"),
                                          ("actual_bridge_change_ms", "실제 브리지 변경 (ms)"),
                                          ("other_failed", "모델에서 관측한 전체 요구 위반")):
                        add(label_prefix + term(label), *prefix, "fine", metric)
                add(label_prefix + term("판정 근거"), *prefix, "reason")
    elif kind == "requirement":
        status, summary = r["verdict"], r["summary"]
        add("요구 판정", "verdict")
        rec = r.get("record") or {}
        if status in ("PASS", "FAIL") and not rec:
            raise InputValidationError("요구 판정을 뒷받침하는 분석 기록이 없습니다.", field="record")
        row = r.get("row", {})
        if row.get("class_label_ko"):
            add("판정 분류", "row", "class_label_ko")
        if r.get("spec_check"):
            for i, check in enumerate(r["spec_check"].get("checks", [])):
                if not check["holds"]:
                    unit = "W" if check["limit"].endswith("_W") else "A"
                    if check["limit"].startswith("charge_"):
                        name = "무손실 회생 시 DC 전력 상한" if unit == "W" else "무손실 회생 시 DC 전류 크기 상한"
                    else:
                        name = "축 출력으로 계산한 최소 DC 전력" if unit == "W" else "축 출력으로 계산한 최소 DC 전류"
                    add(f"{name} ({unit})", "spec_check", "checks", i, "need")
                    add(f"프로젝트가 허용한 DC 한계 ({unit})", "spec_check", "checks", i, "limit_value")
        for i, condition in enumerate(r["conditions"]):
            label = f"조건 {i + 1}"
            for name, field in (("전기적 운전점 존재", "electrical"), ("DC 제약까지 만족하는 제어의 존재", "any_control_dc"),
                                ("지정한 최소전류 정책", "policy"), ("지속시간 근거", "duration")):
                add(f"{label} · {name}", "conditions", i, field)
            for name, field in (("기계 속도 (rpm)", "speed_rpm_mechanical"),
                                ("인버터 DC 단자 전압 (V)", "Vdc_V_inverter_dc_terminal")):
                add(f"{label} · {name}", "conditions", i, "scenario", field)
            for name, field in (("계산한 축 토크 (N·m)", "shaft_torque_Nm"), ("축 기계출력 (W)", "shaft_power_W"),
                                ("인버터 단자 DC 전력 (W, 양수는 방전)", "dc_power_W")):
                add(f"{label} · {name}", "conditions", i, field)
            for j, constraint in enumerate(condition.get("constraints", [])):
                if constraint["state"] in ("ACTIVE", "VIOLATED"):
                    name = constraint_label(constraint["name"])
                    add(f"조건 {i + 1} · {name} 여유 ({constraint['unit']})", "conditions", i, "constraints", j, "slack")
        if row.get("limiting"):
            add("지배 제약의 근거", "row", "limiting")
        for i, entry in enumerate(rec.get("conditions", [])):
            prefix = ("record", "conditions", i)
            n = f"조건 {i + 1}"
            add(n + " · 축 토크 능력 여유 (N·m)", *prefix, "torque_capability_margin_Nm")
            w = entry.get("requirement_witness")
            if w:
                for key, name in (("torque_Nm", "축 토크 (N·m)"), ("id_A", "d축 전류 (A)"), ("iq_A", "q축 전류 (A)")):
                    add(n + " · " + name, *prefix, "requirement_witness", key)
        for key, layer in (r.get("layers") or {}).items():
            add(LAYERS.get(key, key), "layers", key, value_key="status" if isinstance(layer, dict) and "status" in layer else None)
        next_action = " · ".join(map(display, r.get("next_actions", [])))
        if not next_action:
            next_action = "판정 범위와 증거를 검토하고 설계 선택을 기록하세요."
    elif kind == "experiment":
        if not r["candidates"]:
            raise InputValidationError("계산된 설계 후보가 없습니다.", field="candidates")
        status = "COMPARED"
        summary = "같은 조건에서 비교한 후보 %d개 · 비지배 후보 %s" % (
            len(r["candidates"]), ", ".join(r["front"]) or "없음")
        missing = [c for c in r["candidates"] if c["verdict"] == "PASS" and not c.get("rankable", True)]
        if missing:
            summary += f" · 목적값 미확정으로 순위 보류 {len(missing)}개"
        if "cost_basis" in r:
            add("후보 비용의 공통 통화·수량·출처", "cost_basis")
        for i, c in enumerate(r["candidates"]):
            add(c["id"] + " · 필수 제약", "candidates", i, "verdict")
            if "catalogue" in c:
                add(c["id"] + " · 모터와 인버터 정격 개정·연결", "candidates", i, "catalogue")
            if c["verdict"] != "PASS":
                add(c["id"] + " · 판정 운전점", "candidates", i, "deciding_point")
                add(c["id"] + " · 판정 조건", "candidates", i, "deciding_realisation")
                add(c["id"] + " · 미충족 또는 미결 사유", "candidates", i, "detail")
            for key in c["intervals"]:
                add(c["id"] + " · " + METRICS.get(key, key), "candidates", i, "intervals", key)
        for i, pair in enumerate(r.get("comparisons", [])):
            for metric in pair["effects"]:
                add(f"{pair['candidate']} · 기준안 대비 {METRICS.get(metric, metric)}", "comparisons", i, "effects", metric)
        next_action = "목적별 여유와 겹치는 구간을 확인한 뒤 후보와 판단 이유를 기록하세요."
        if missing:
            unresolved = ", ".join(c["id"] + " (" + ", ".join(METRICS.get(k, k) for k, v in c["intervals"].items()
                                                               if v is None) + ")" for c in missing)
            next_action = "다음 후보의 목적값을 확인한 뒤 우열을 다시 비교하세요. " + unresolved
    elif kind == "correlation":
        status, summary = r["status"], r["summary"]
        if status != r["holdout"]["status"] or (status == "PASS" and (not r["parameter"] or r["holdout"]["n"] < 1)):
            raise InputValidationError("상관 판정과 독립 검증 기록이 일치하지 않습니다.", field="holdout")
        if r["parameter"]:
            add("식별된 전원 저항 (Ω)", "parameter", "R_eq_ohm")
            add("보정 관측과 양립하는 저항 범위 (Ω)", "parameter", "R_interval_ohm")
            add("측정 채널 편차 (V)", "parameter", "channel_offset_V")
        for key, label in (("baseline", "보정 전"), ("offset_only", "편차만 보정"), ("calibrated", "저항·편차 보정 후")):
            if key in r["holdout"]:
                add(label + " 독립 검증 RMSE (V)", "holdout", key, "rmse_V")
        add("독립 검증 표본 수", "holdout", "n")
        if "worst_upper_error_V" in r["holdout"]:
            add("검증점 최대 오차 상한 (V)", "holdout", "worst_upper_error_V")
        if r.get("source_model"):
            add("독립 검증 전류 범위 (A)", "source_model", "valid_current_A")
            add("독립 검증 OCV 범위 (V)", "source_model", "valid_ocv_V")
        for i, c in enumerate(r["candidate_checks"]):
            prefix = f"{display(c['R_ohm'])} Ω 후보"
            add(prefix + " · 관측과 양립 여부", "candidate_checks", i, "status")
            if "limiting_csv_lines" in c:
                add(prefix + " · 판별 근거 CSV 행", "candidate_checks", i, "limiting_csv_lines")
        card = r["next_test"]
        if "levels_A" in card:
            add("두 시험 전류 (A)", "next_test", "levels_A")
            for i, pred in enumerate(card["predictions"]):
                add(f"{display(pred['R_ohm'])} Ω 후보 · 전압 강하 차 예상 범위 (V)", "next_test", "predictions", i, "band_V")
            add("필요한 전압 측정 오차 상한 미만 (V)", "next_test", "voltage_error_per_sample_must_be_below_V")
        add("자료의 종류", "origin")
        add("데이터 출처", "source")
        add("시험 판별 가능성", "next_test", "status")
        next_action = card["action"]
    elif kind == "protection":
        verdicts = set(r["verdicts"].values())
        if verdicts - {"FAIL", "UNKNOWN", "PASS", "NOT_APPLICABLE"}:
            raise InputValidationError("보호 요구에 정의되지 않은 판정값이 있습니다.", field="verdicts")
        vs = verdicts - {"NOT_APPLICABLE"}
        status = next((x for x in ("FAIL", "UNKNOWN", "PASS") if x in vs), "NOT_APPLICABLE")
        if not verdicts:
            status = "UNKNOWN"
        if status == "PASS" and not any(t["verdict"] == "PASS" and t.get("evidence")
                                        for t in r["evaluation"]["tsr"]):
            raise InputValidationError("충족 판정에 대응하는 보호 요구의 관측 근거가 없습니다.", field="evaluation")
        if r["status"] != "completed" and status == "PASS":
            status = "UNKNOWN"
        summary = f"인버터 요구 {STATUS.get(status, status)} · DC 링크 최대 {display(r['metrics']['v_dc_max_V'])} V"
        if pulse := r.get("sensor_pulse"):
            add("센서 펄스의 관측 범위", "sensor_pulse", "status")
            if pulse["status"] == "OBSERVED":
                detected = "검출" if pulse["detected"] else "검출 없음"
                switched = "실제 브리지 전환" if pulse["bridge_changed"] else "실제 브리지 전환 없음"
                summary = f"센서 펄스 {pulse['duration_ms']:g} ms · {detected} · {switched} · {summary}"
                for key, title in (("monitor", "관측 감시기"), ("offset_V", "센서 편차 (V)"),
                                   ("start_ms", "펄스 시작 (ms)"), ("observed_until_ms", "관측 종료 (ms)"),
                                   ("pre_pulse_voltage_V", "주입 직전 실제 단자전압 (V)"),
                                   ("pre_pulse_shaft_Nm", "주입 직전 모터축 토크 (N·m)"), ("pre_pulse_rpm", "주입 직전 속도 (rpm)"),
                                   ("detection_after_start_ms", "펄스부터 검출까지 (ms)"),
                                   ("monitor_actuation_after_start_ms", "펄스부터 해당 감시기의 보호 작동까지 (ms)"),
                                   ("actual_bridge_after_start_ms", "펄스부터 실제 브리지 전환까지 (ms)"),
                                   ("physical_peak_through_detection_or_end_V", "검출 또는 관측 종료까지 실제 DC 링크 최대 (V)")):
                    add(title, "sensor_pulse", key)
            else:
                summary = "센서 펄스 관측 미확정 · " + summary
                add("미확정 원인", "sensor_pulse", "reason")
        for key, title in METRICS.items():
            if key in r["metrics"]:
                add(title, "metrics", key)
        for i, t in sorted(enumerate(r["evaluation"]["tsr"]), key=lambda item: item[1]["verdict"] == "PASS"):
            add(t["id"] + " · " + t["text"], "evaluation", "tsr", i, value_key="verdict")
            if t["verdict"] in ("UNKNOWN", "FAIL"):
                add(t["id"] + " · 관측 근거", "evaluation", "tsr", i, "detail")
        for i, c in enumerate(r.get("comparison", {}).get("rows", [])):
            add(c["candidate"] + " · 요구 종합", "comparison", "rows", i, "overall")
            add(c["candidate"] + " · DC 링크 최대 전압 (V)", "comparison", "rows", i, "metrics", "v_dc_max_V")
        next_action = "요구별 위반 시점과 실제 작동을 확인하고 보호 전략을 비교하세요."
        if "output_service" in r:
            service = r["output_service"]
            other_rows = rows[:]
            rows.clear()
            pe_review.protection_rows(r, add)
            rows.extend(other_rows)
            summary = (f"고객 출력 토크 {service['status']} · {service['summary']} · "
                       f"인버터 보호 요구 {STATUS.get(status, status)} · DC 링크 최대 {display(r['metrics']['v_dc_max_V'])} V")
            next_action = service["next_action"]
            applicable = {s for s in (status, service["status"]) if s != "NOT_APPLICABLE"}
            status = next((s for s in ("FAIL", "UNKNOWN", "PASS") if s in applicable), "NOT_APPLICABLE")
    else:
        raise InputValidationError("지원하지 않는 분석 종류입니다.", field="run.kind")
    if status not in STATUS:
        raise InputValidationError(f"알 수 없는 판정 {status!r}", field="run.result")
    return {"status": status, "summary": summary, "rows": rows, "next": next_action}


def csv_report(study):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["run", "question", "analysis", "verdict", "currency", "metric", "value_json", "result_path_json"])
    for run in study.runs:
        v = view(run)
        currency = "stale" if study.impact(run) else "current"
        rows = v["rows"]
        if run["kind"] == "duty_envelope":
            from .duty_review import cell_evidence
            rows = chain(rows, cell_evidence(run["result"]))
        for row in rows:
            writer.writerow([run["id"], run["task"]["question"], run["kind"], v["status"],
                             currency, row["label"],
                             json.dumps(row["value"], ensure_ascii=False, sort_keys=True), json.dumps(row["path"], ensure_ascii=False)])
    return output.getvalue()


def _e(obj):
    return escape(display(obj), quote=True)


def _table(headers, rows):
    return ("<table><thead><tr>" + "".join("<th>" + _e(x) + "</th>" for x in headers) + "</tr></thead><tbody>"
            + "".join("<tr>" + "".join("<td>" + _e(x) + "</td>" for x in row) + "</tr>" for row in rows)
            + "</tbody></table>")


def html_report(study):
    sections = []
    for run in reversed(study.runs):
        kind = run["kind"]
        v = view(run)
        project = study.projects[run["project_ref"]]
        meta = project["project"]
        changes = study.impact(run)
        rows = [[x["label"], evidence_text(x)] for x in v["rows"]]
        sources = {n: project["sections"].get(n) for n in run["binding"]["sections"]}
        fields = []
        for name, path in DETAIL_FIELDS.get(kind, ()):
            try:
                value = at_path(run["result"], path)
            except (KeyError, TypeError):
                continue  # input clarification can precede calculation
            if value is not None and value != "" and value != []:
                fields.append([name, value])
        actions = [[ACTIONS[c["action"]], c["target"], c["reason"], c["time"]]
                   for c in study.choices if c["run_id"] == run["id"]]
        outcome = f"{STATUS.get(v['status'], v['status'])} ({v['status']})"
        summary = v["summary"].removeprefix(v["status"] + " · ").removesuffix(" · " + outcome)
        origin = run["result"].get("origin", meta["origin"])
        reuse = study.fault_reuse.get(run["id"])
        lineage = ""
        if reuse:
            source_id = _e(reuse["reused_from_run"])
            items = [[candidate, point, label] for key, label in (("computed_fault_cases", "신규 계산"),
                                                                  ("reused_fault_cases", "원본 결과 재사용"))
                     for candidate, point in reuse[key]]
            lineage = ('<h3>최초 저장 시 고장 계산</h3>' + _table(["후보", "고객 운전점", "근거"], items)
                       + f'<p>재사용한 원본 실행 <a href="#run-{source_id}">{source_id}</a></p>')
        matrix = v.get("matrix", {})
        comparison = _table(matrix["headers"], matrix["rows"]) if matrix.get("rows") else ""
        if kind == "duty_envelope":
            from .duty_review import html as duty_html
            comparison = duty_html(run["result"]) + comparison
        evidence_table = _table(["근거", "값"], rows)
        if "matrix" in v or "output_service" in run["result"]:
            # Keep every traceable field available online; a design review prints the decision and the physical witnesses.
            prefix = ("output_service",) if kind == "protection" else (
                "nominal_peak_V", "limit_V", "empirical_band_V", "conditional_band_V", "physical_band_V",
                "prior_choice", "selected", "excluded", "scope")
            witnesses = [[x["label"], evidence_text(x)] for x in v["rows"] if x["path"][0] in prefix]
            if kind == "inverse_design":
                key_fields = ("witness_output_torque_Nm", "witness_current_peak_A", "witness_voltage_margin_V", "winding_peak_C")
                operating = [[c["id"], p["line_id"], *(p["metrics"].get(k, "—") for k in key_fields)]
                             for c in run["result"]["candidates"] if c["status"] == "PASS" for p in c["points"]]
                if operating:
                    comparison += "<h3>충족 조합의 운전점</h3>" + _table(
                        ["설계", "요구", "출력축 (N·m)", "상 피크 (A)", "전압 여유 (V)", "권선 피크 (°C)"], operating)
            if kind == "bus_energy":
                energy = [[c["name"], p["corner"], p.get("net_port_energy_J"), p.get("capacitor_delta_J"), p.get("unserved_regen_J")]
                          for c in run["result"]["candidates"] for p in c["runs"]]
                if energy:
                    comparison += "<h3>전압 보호와 회생 성능</h3>" + _table(
                        ["설계", "편차 조건", "포트 순유입 (J)", "축적량 변화 (J)", "회생 미전달 (J)"], energy)
            evidence_table = ((_table(["판정 근거", "값"], witnesses) if witnesses else "") +
                              f"<details><summary>전체 계산 근거 ({len(rows)})</summary>{evidence_table}</details>")
        sections.append(f"""<article id="run-{_e(run['id'])}"><p class="kicker">{_e(LABELS[kind])} · {_e(meta['id'])} ·
{_e(meta['revision'])} · {_e(EVIDENCE_TERMS.get(origin, origin))}</p><h2>{_e(run['task']['question'])}</h2>
<p><strong>{_e(outcome)}</strong> · {_e(summary)}</p>
<p>{_e('재계산 필요 · ' + ', '.join(changes) if changes else '현재 입력과 일치')}</p>
{comparison}{evidence_table}<p>{_e(v['next'])}</p>{lineage}
<h3>설계 선택</h3>{_table(['선택', '대상', '이유', '기록 시각'], actions) if actions else '<p>미기록</p>'}
<details><summary>적용 범위·가정·미평가 항목</summary>{_table(['항목', '모델 근거'], fields)}</details>
<details><summary>실행 입력·수치 설정·출처</summary><pre>{_e(json.dumps(run['task']['input'], ensure_ascii=False, indent=2, sort_keys=True))}</pre>
<h3>계산에 사용한 프로젝트 자료와 출처</h3><pre>{_e(json.dumps(sources, ensure_ascii=False, indent=2, sort_keys=True))}</pre>
<h3>구현·실행 환경</h3><pre>{_e(run['environment'])}</pre>
</details><p class="stamp">실행 SHA-256 <code>{_e(run['id'])}</code></p></article>""")
    if not sections:
        sections.append("<p>저장된 계산이 없습니다.</p>")
    return """<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>설계 판단 기록 · Traction Workbench</title><style>
*{box-sizing:border-box}body{margin:24px auto;padding:0 20px;max-width:980px;color:#202b33;font:16px/1.55 system-ui,sans-serif}
h1{border-bottom:3px solid #126066}h2{font-size:1.4em;margin:.3em 0}h3{font-size:1em}.kicker{color:#24656c}
article{margin:24px 0 40px}table{border-collapse:collapse;width:100%;font-size:90%}th,td{text-align:left;vertical-align:top;
padding:5px 9px;border-bottom:1px solid #c9d4d8;overflow-wrap:anywhere}th{background:#eef4f4}pre,code{white-space:pre-wrap;
overflow-wrap:anywhere}details{margin:12px 0}summary{cursor:pointer}.stamp{color:#39545b;font-size:82%}
table:has(th:nth-child(2):last-child){table-layout:fixed}table:has(th:nth-child(2):last-child) th:first-child{width:35%}
.duty-query-results td:nth-child(6){white-space:nowrap;text-align:right;font-variant-numeric:tabular-nums}
@media print{details{display:none!important}h2,h3,th{break-after:avoid}tr{break-inside:avoid}article{margin:10px 0 16px}th,td{padding:3px 5px}}
</style><h1>설계 판단 기록</h1>""" + "".join(sections) + "</html>"
