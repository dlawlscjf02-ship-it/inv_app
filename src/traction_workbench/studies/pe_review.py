"""Evidence locators shared by the engineering desk, HTML and CSV."""
from __future__ import annotations

from ..errors import InputValidationError
from .review import at_path, display, STATUS

KINDS = {"inverse_design", "bus_energy", "peak_evidence", "decision_campaign", "duty_envelope"}
FIELDS = {
    "nominal_status": "계산 피크 판정", "nominal_peak_V": "계산한 피크 (V)", "limit_V": "고객 한계 (V)",
    "empirical_band_V": "관측 잔차를 적용한 구간 (V)", "conditional_band_V": "선언한 오차 경계에서의 구간 (V)",
    "physical_band_V": "실물 근거가 지지하는 전압 범위 (V)", "peak_V": "전압 최대 (V)", "min_V": "전압 최소 (V)",
    "limit_crossing_ms": "전압 한계 도달 (ms)", "detect_ms": "보호 검출 (ms)", "action_ms": "물리적 개입 (ms)",
    "residual_J": "전력 적분과 축적 에너지 차이 (J)", "energy_J": "버스 유입 에너지 (J)",
    "peak_current_A": "전류 크기 피크 (A)", "limited_ms": "전류 제한 시간 (ms)", "available_headroom_J": "초기 전압에서의 에너지 여유 (J)",
    "capacitor_delta_J": "커패시터 에너지 변화 (J)", "net_port_energy_J": "전체 포트 순유입 적분 (J)",
    "unserved_regen_J": "전달하지 못한 회생 에너지 (J)", "regen_retained_fraction": "회생 에너지 전달 비율",
    "basis": "판정 근거", "scope": "적용 범위", "qualification": "실물 검증 범위", "source": "출처",
    "event_time_s": "기준 사건 시각 (s)", "observed_window_ms": "관측 구간 (ms)",
    "peak_deviation_Nm": "최대 토크 편차 (N·m)", "longest_interruption_bounds_ms": "연속 토크 이탈 시간 범위 (ms)",
    "max_observed_gap_ms": "최대 관측 간격 (ms)", "entry_bounds_ms": "안전 토크 도달 시간 범위 (ms)",
    "hold_observed_ms": "관측한 유지 시간 (ms)",
    "witness_motor_torque_Nm": "모터축 토크 (N·m)", "witness_output_torque_Nm": "감속기 출력축 토크 (N·m)",
    "motor_speed_rpm": "모터 속도 (rpm)", "witness_current_peak_A": "상전류 피크 (A)",
    "witness_voltage_margin_V": "상전압 여유 (V)", "winding_peak_C": "권선 최고 온도 (°C)",
    "junction_peak_C": "접합 최고 온도 (°C)", "dc_power_W": "정적 DC 포트 전력 (W)",
    "hold_loss_interval_W": "유지 중 최대 포트 손실 범위 (W)",
    "hold_efficiency_interval": "유지 중 최소 포트 효율 범위 (1)",
    "fit_bias_band_V": "보정 시험에서 얻은 편향 범위 (V)", "reference_repeat_band_V": "기준 시료 재측정 범위 (V)",
    "fit_ids": "보정에 사용한 기록", "fit_repeatability_status": "보정 기록과 반복 편차 상계의 일치",
    "holdout_ids": "독립 검증에 사용한 기록", "holdout_status": "독립 시험 판정",
    "step_shift_V": "수치 스텝 변경 시 피크 차이 (V)", "issues": "남아 있는 근거", "direct_violation_id": "위반을 관측한 시험",
}


def build(run):
    kind, result = run["kind"], run["result"]
    if kind == "duty_envelope":
        from .duty_review import build as duty_view
        return duty_view(result)
    rows = []
    observation = ""
    matrix = {"headers": [], "rows": [], "targets": []}

    def add(label, *path):
        rows.append({"label": label, "path": list(path), "value": at_path(result, path)})

    def fields(label, path, record, keys):
        for key in keys:
            if key in record:
                add(label + FIELDS.get(key, key), *path, key)

    if kind == "inverse_design":
        matrix["headers"] = ["부품 조합", "종합", "제한 운전점", "제약", "계산값", "한계", "단위"]
        for i, candidate in enumerate(result["candidates"]):
            name = candidate["id"]
            path = ("candidates", i)
            matrix["targets"].append(name)
            checks = [(p["line_id"], c) for p in candidate["points"] for c in p["checks"]]
            active = next(((line, c) for line, c in checks if c["status"] == candidate["status"] and
                           c.get("margin") is not None and c["margin"] < 0), None)
            if active is None and candidate["status"] != "PASS":
                active = next(((line, c) for line, c in checks if c["status"] != "PASS"), None)
            if active is None and candidate.get("active_limits"):
                bound = candidate["active_limits"][0]
                active = bound["line_id"], bound
            if active:
                line, c = active
                matrix["rows"].append([name, candidate["status"], line, c["label"], c.get("actual"), c.get("limit"), c.get("unit")])
            elif candidate["status"] == "PASS":
                matrix["rows"].append([name, candidate["status"], "전체", "지정 요구 충족", "—", "—", ""])
            else:
                matrix["rows"].append([name, candidate["status"], "—", candidate["reason"], "—", "—", ""])
            add(f"{name} · 검토한 조합", *path, "components")
            add(f"{name} · 고객 요구 종합", *path, "status")
            for j, point in enumerate(candidate["points"]):
                prefix = f"{name} · {point['line_id']} · "
                add(prefix + "요구 판정", *path, "points", j, "status")
                fields(prefix, (*path, "points", j, "metrics"), point["metrics"],
                       ("motor_speed_rpm", "witness_motor_torque_Nm", "witness_output_torque_Nm", "witness_current_peak_A",
                        "witness_voltage_margin_V", "winding_peak_C", "junction_peak_C", "dc_power_W",
                        "hold_loss_interval_W", "hold_efficiency_interval"))
                for k, check in enumerate(point["checks"]):
                    if check["status"] != "PASS":
                        add(prefix + check["label"], *path, "points", j, "checks", k)
            if candidate.get("reason"):
                add(f"{name} · 제한 조건", *path, "reason")
        for key, label in (("feasible", "전체 요구를 만족한 조합"), ("nearest", "탈락 조합의 물리량별 부족분")):
            if result.get(key):
                add(label, key)
        if result["status"] == "PASS" and not result.get("feasible"):
            raise InputValidationError("전체 요구를 만족하는 카탈로그 조합의 근거가 필요합니다.")
        observation = " · ".join(result.get("feasible", [])[:3])
    elif kind == "bus_energy":
        matrix["headers"] = ["설계", "편차 조건", "판정", "피크 (V)", "한계 도달 (ms)", "수지 오차 (J)"]
        for i, candidate in enumerate(result["candidates"]):
            for j, case in enumerate(candidate["runs"]):
                prefix = f"{candidate['name']} · {case['corner']} · "
                path = ("candidates", i, "runs", j)
                matrix["targets"].append(candidate["name"])
                crossing = case.get("limit_crossing_ms")
                if crossing is None and case.get("complete"):
                    crossing = "관측창 내 없음"
                matrix["rows"].append([candidate["name"], case["corner"], case["status"], case.get("peak_V"), crossing, case.get("residual_J")])
                add(prefix + "판정", *path, "status")
                fields(prefix, path, case, ("peak_V", "min_V", "limit_crossing_ms", "detect_ms", "action_ms", "available_headroom_J",
                                            "net_port_energy_J", "capacitor_delta_J", "residual_J", "unserved_regen_J", "regen_retained_fraction"))
                if case.get("reason"):
                    add(prefix + "판정 근거", *path, "reason")
                for k, port in enumerate(case.get("ports", [])):
                    fields(prefix + port["id"] + " · ", (*path, "ports", k), port, ("energy_J", "peak_current_A", "limited_ms"))
    elif kind == "peak_evidence":
        observation = f"계산 피크 {display(result['nominal_peak_V'])} V · 허용 {display(result['limit_V'])} V"
        fields("", (), result, ("limit_V", "nominal_status", "nominal_peak_V", "empirical_band_V", "conditional_band_V", "physical_band_V"))
        evidence = result["evidence"]
        if isinstance(evidence, dict):
            for key in evidence:
                add(FIELDS.get(key, key.replace("_", " ")), "evidence", key)
        band, limit = result["physical_band_V"], result["limit_V"]
        if result["status"] == "PASS" and not (band and limit is not None and band[0] <= band[1] <= limit):
            raise InputValidationError("실물 전압 상한이 한계 이내라는 근거가 없습니다.")
        if result["status"] == "FAIL":
            measured = next((c for c in evidence["captures"] if c.get("id") == evidence.get("direct_violation_id") and c.get("measured")), {})
            witness = measured.get("observed_lower_V")
            if limit is None or not ((band and limit < band[0] <= band[1]) or (witness is not None and witness > limit)):
                raise InputValidationError("실제 한계 위반을 입증하는 구간 또는 독립 관측이 없습니다.")
    else:
        decision = result.get("selected")
        if not decision and result["status"] == "ALL_EXCLUDED":
            decision = "모든 후보에서 대조가 확인된 위반 관측"
        elif not decision and result["status"] == "SUPPORTED":
            decision = "복수 후보 지지 · " + " · ".join(result["supported"])
        observation = "선택 근거 · " + (decision or "추가 시험 필요")
        matrix["headers"] = ["시험", "후보", "예측", "관측", "허용 범위", "단위", "관측 판정", "계측 포트", "정상 대조", "편성 (분)"]
        control_labels = {"PASS": "확인", "NO_MATCHING_CONTROL": "동일 경로 대조 없음",
                          "CONTROL_NOT_RUN": "대조 미실행", "CONTROL_NOT_PASSED": "대조 미충족",
                          "RECORDED_PATH_CHANGED": "계측 경로·개정 변경"}
        cards = {(c["test_id"], c["candidate_id"]): c for c in result["cards"]}
        observations = {e["card_id"]: e for e in result["evidence"]}
        for test in result["tests"]:
            predictions = {p["candidate_id"]: p["interval"] for p in test["predictions"]}
            for candidate in result["candidates"]:
                name = candidate["id"]
                card = cards.get((test["id"], name), {})
                measured = observations.get(card.get("id"), {})
                if test["role"] == "normal":
                    control = "정상 대조 시험"
                else:
                    test_id = measured.get("control_test_id") or test.get("control_test_id") or ""
                    control = " · ".join(filter(None, (test_id, control_labels.get(measured.get("control_status"),
                                           "관측 전" if not measured else "연결 기록 없음"))))
                matrix["targets"].append(name)
                matrix["rows"].append([test["id"], name, predictions.get(name), measured.get("observed_interval", "—"),
                                       test["accept"], test["unit"], measured.get("status", "미실행"), test["port"],
                                       control, card.get("cost_min", "미편성")])
        for key, label in (("origin", "시험 자료 종류"), ("plan_sha256", "사전 등록 계획 SHA-256"),
                           ("prior_choice", "시험 전 선택"), ("selected", "시험 후 지지되는 후보"), ("excluded", "기각된 후보")):
            add(label, key)
        for key, label in (("candidates", "후보별 시험 판정"), ("cards", "선정 시험과 기각 조건"),
                           ("evidence", "예측과 관측 비교"), ("scope", "적용 범위")):
            if key in result:
                value = result[key]
                if isinstance(value, list):
                    for i, obj in enumerate(value):
                        tag = obj.get("id", obj.get("case_id", obj.get("name", i + 1))) if isinstance(obj, dict) else i + 1
                        add(f"{label} · {tag}", key, i)
                else:
                    add(label, key)
    if "scope" in result and kind != "decision_campaign":
        add("판정의 적용 범위", "scope")
    status = result["status"]
    if status not in STATUS:
        raise InputValidationError(f"지원하는 판정을 확인하세요 ({status}).")
    return {"status": status, "summary": result["summary"], "next": result["next_action"],
            "rows": rows, "matrix": matrix, "observation": observation}


def choices(run):
    r = run["result"]
    if run["kind"] == "duty_envelope":
        return [d["id"] for d in r["designs"]]
    if run["kind"] == "inverse_design":
        return [c["id"] for c in r["candidates"]]
    if run["kind"] == "bus_energy":
        return [c["name"] for c in r["candidates"]]
    if run["kind"] == "decision_campaign":
        return [c["id"] for c in r["candidates"]] if isinstance(r.get("candidates"), list) else list(r.get("candidates", {}))
    return [run["kind"]]


def protection_rows(result, add):
    contract = result["output_service"]
    for key, label in (("status", "고객 출력 토크 판정"), ("port", "고객 인수 포트"), ("summary", "관측 결과")):
        add(label, "output_service", key)
    for key in FIELDS:
        if key in contract["evidence"]:
            add(FIELDS[key], "output_service", "evidence", key)
