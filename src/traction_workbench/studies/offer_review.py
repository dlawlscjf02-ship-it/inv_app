"""Read engineering evidence from a saved RFQ run for internal or customer review."""
from __future__ import annotations

from html import escape

from ..errors import InputValidationError
from .workbook import fingerprint


BOUNDARIES = {"e_axle": "감속기 포함 e-axle", "drive_unit": "인버터·모터 시스템",
              "inverter": "인버터 단품", "integrated": "컨버터 통합 시스템"}
STATUS = {"PASS": "모델 조건 충족", "FAIL": "요구 위반", "UNKNOWN": "근거 부족",
          "INPUT_REQUIRED": "입력 보완", "NOT_APPLICABLE": "적용 제외"}
ORIGINS = {"synthetic": "합성 예시 자료", "measured": "실측 기반 입력 자료",
           "external_model": "외부 모델", "manufacturer": "제조사 자료", "datasheet": "데이터시트"}
SECTIONS = {"drive": "모터·인버터", "driveline": "감속기·구동계", "dc_source": "DC 전원",
            "module": "전력 모듈", "controller": "인버터 제어"}
SENSE = {"upper": "상한 ≤", "lower": "하한 ≥", "interval": "허용 구간",
         "match": "요구 정의", "evidence": "필요 근거"}
SCOPES = {"static": "지정 온도의 정적 운전점", "duration": "지속 정격 검토"}
MODES = {"traction_and_lv": "구동·저전압 동시 공급", "parked_charge": "정차 AC 충전·저전압 동시 공급"}
COMPONENTS = {"traction_inverter": "구동 인버터", "motor": "구동 모터", "reducer": "감속기",
              "hv_lv_dcdc": "HV→LV 컨버터", "obc": "탑재 충전기 (OBC)", "pdu": "전력 분배 장치 (PDU)"}
PRIORITY = {"FAIL": 0, "INPUT_REQUIRED": 1, "UNKNOWN": 2, "PASS": 3}
PORTS = {
    "inverter": (("ac_power_W", "AC 기본파", "kW", 1000), ("phase_current_peak_A", "상전류", "A peak", 1)),
    "drive_unit": (("motor_torque_Nm", "모터축", "N·m", 1), ("motor_speed_rpm", "모터축", "rpm", 1)),
    "e_axle": (("output_torque_Nm", "감속기 출력축", "N·m", 1), ("output_speed_rpm", "출력축", "rpm", 1)),
    "integrated": (("lv_output_power_W", "LV 출력", "kW", 1000), ("output_power_W", "감속기 출력축", "kW", 1000)),
    "parked_charge": (("grid_input_power_W", "AC 입력", "kW", 1000), ("battery_charge_power_W", "배터리 충전", "kW", 1000),
                      ("lv_output_power_W", "LV 출력", "kW", 1000), ("loss_W", "변환·도통 손실", "kW", 1000)),
}
# These are public technical quantities, signed at the port named in the RFQ.
# Unrecognised extensions remain inspectable in the internal evidence ledger.
METRICS = {
    "motor_speed_rpm": "모터축 속도 (rpm)", "motor_torque_Nm": "모터축 토크 (N·m)",
    "motor_power_W": "모터축 기계출력 (W)", "output_speed_rpm": "출력 포트 요구 속도 (rpm)",
    "output_torque_Nm": "출력 포트 요구 토크 (N·m)", "output_power_W": "요구 출력축 기계출력 (W)",
    "traction_dc_power_W": "구동 인버터의 DC 단자 전력 (W)", "dc_power_W": "순 DC 전력 상한 (W, 양수 방전)",
    "traction_dc_power_min_W": "구동 분기 DC 전력 하한 (W)", "traction_dc_power_max_W": "구동 분기 DC 전력 상한 (W)",
    "dc_power_min_W": "순 DC 전력 하한 (W)", "dc_power_max_W": "순 DC 전력 상한 (W)",
    "dc_current_A": "DC 전력 상한에서의 전류 (A, 양수 방전)", "dc_terminal_V": "인버터 DC 단자 전압 (V)",
    "phase_current_rms_A": "상전류 실효값 (A rms)", "phase_current_peak_A": "상전류 피크 (A peak)",
    "line_line_voltage_rms_V": "기본파 선간 전압 (V rms)", "phase_voltage_peak_V": "기본파 상전압 피크 (V)",
    "signed_power_factor": "부호 있는 역률 (1)", "electrical_frequency_Hz": "전기 기본파 주파수 (Hz)",
    "switching_frequency_Hz": "스위칭 주파수 (Hz)", "junction_temp_C": "소자 접합 온도 (°C)",
    "command_peak_V": "상 피크 명령 전압 (V)", "voltage_budget_peak_V": "허용 상 피크 전압 (V)",
    "ac_power_W": "AC 유효전력 (W)", "loss_W": "제공 포트 간 총 손실 (W)", "inverter_loss_W": "인버터 손실 상한 (W)",
    "inverter_loss_min_W": "인버터 손실 하한 (W)", "external_driver_power_W": "외부 드라이버 보조 전력 (W)",
    "oil_temp_C": "감속기 오일 온도 (°C)", "gear_ratio": "기어비 (모터/출력축)",
    "reducer_loss_W": "감속기 손실 (W)", "gear_drag_W": "감속기 회전 손실 (W)",
    "winding_temp_C": "권선 온도 (°C)", "magnet_temp_C": "자석 온도 (°C)", "coolant_temp_C": "냉각수 온도 (°C)",
    "lv_input_power_W": "LV 컨버터 HV측 입력 전력 (W)", "lv_output_power_W": "LV 출력 전력 (W)",
    "lv_output_V": "LV 출력 단자 전압 (V)", "lv_output_current_A": "LV 출력 단자 전류 (A)",
    "lv_converter_loss_W": "LV 컨버터 손실 (W)", "lv_efficiency": "LV 컨버터 효율 (0–1)",
    "efficiency": "공급 경계의 효율 (0–1)",
    "grid_phases": "계통 상수", "grid_voltage_rms_V": "계통 AC 전압 (V rms)", "grid_frequency_Hz": "계통 주파수 (Hz)",
    "grid_power_factor": "계통 역률 (1)", "grid_line_current_rms_A": "계통 선전류 (A rms)",
    "grid_input_power_W": "AC 입력 유효전력 (W, 계통→차량 양수)", "grid_apparent_power_VA": "AC 입력 피상전력 (VA)",
    "grid_input_power_lower_bound_W": "무손실 AC 입력 전력 하한 (W)",
    "grid_line_current_lower_bound_rms_A": "무손실 계통 선전류 하한 (A rms)",
    "battery_terminal_V": "배터리 단자 전압 (V)", "battery_charge_A": "배터리 충전 전류 (A, 충전 양수)",
    "battery_charge_power_W": "배터리 충전 전력 (W, 충전 양수)", "hv_bus_V": "공용 HV 버스 전압 (V)",
    "obc_output_power_W": "OBC의 HV측 출력 전력 (W)", "obc_output_current_A": "OBC의 HV측 출력 전류 (A)",
    "obc_loss_W": "OBC 변환 손실 (W)", "obc_efficiency": "OBC AC→HV 변환 효율 (0–1)", "pdu_current_A": "PDU 배터리 가지 전류 (A)",
    "pdu_voltage_drop_V": "PDU 경로의 전압 강하 (V)", "pdu_loss_W": "PDU 경로 손실 (W)",
    "power_balance_residual_W": "포트 전력수지 잔차 (W)",
    "witness_output_torque_Nm": "계산한 제어점의 공급축 토크 (N·m)", "witness_motor_torque_Nm": "계산한 제어점의 모터축 토크 (N·m)",
    "witness_current_peak_A": "계산한 제어점의 상 피크 전류 (A)", "witness_voltage_margin_V": "계산한 제어점의 전압 여유 (V)",
}


def _combined(states):
    states = set(states)
    for status in ("FAIL", "INPUT_REQUIRED", "UNKNOWN"):
        if status in states:
            return status
    return "PASS" if states == {"PASS"} else "UNKNOWN"


def _result(run):
    if run.get("kind") != "offer" or not isinstance(run.get("result"), dict):
        raise InputValidationError("공급 범위 RFQ 실행을 선택하세요.", field="run.kind")
    r = run["result"]
    if r.get("boundary") not in BOUNDARIES or r.get("verdict") not in STATUS:
        raise InputValidationError("공급 경계 또는 기술 판정값을 확인하세요.", field="run.result")
    lines = r.get("lines")
    if not isinstance(lines, list):
        raise InputValidationError("판정을 뒷받침할 요구 행이 필요합니다.", field="run.result.lines")
    for line in lines:
        if not isinstance(line, dict) or not isinstance(line.get("checks"), list):
            raise InputValidationError("항목별 계산 근거가 필요합니다.", field="run.result.lines")
        if any(not isinstance(c, dict) or c.get("status") not in STATUS for c in line["checks"]):
            raise InputValidationError("정의되지 않은 요구 또는 항목 판정입니다.", field="run.result.lines")
        if line.get("verdict") != _combined(c["status"] for c in line["checks"]):
            raise InputValidationError("요구 판정과 항목별 계산 근거가 일치하지 않습니다.", field="run.result.lines")
    if r["verdict"] != (_combined(line["verdict"] for line in lines) if lines else "INPUT_REQUIRED"):
        raise InputValidationError("종합 판정과 행별 판정이 일치하지 않습니다.", field="run.result.verdict")
    return r


def offer_choices(run):
    return [_result(run)["offered_design"]]


def build(run):
    """Common internal desktop / study report / CSV view with exact result paths."""
    r = _result(run)
    rows = []
    seen = set()

    def add(label, *path, display=None):
        if path in seen:
            return
        seen.add(path)
        value = r
        for part in path:
            value = value[part]
        row = {"label": label, "value": value, "path": list(path)}
        if display is not None:
            row["display"] = display
        rows.append(row)

    boundary = r["boundary"]
    ordered = sorted(enumerate(r["lines"]), key=lambda x: PRIORITY[x[1]["verdict"]])
    next_action = r["next_actions"][0] if r["next_actions"] else "요구별 조건과 시험 계획을 고객과 확인하세요."
    observation = ""
    for i, line in ordered:
        prefix = ("lines", i)
        name = line["id"] + " · "
        if line["verdict"] != "PASS" and line["checks"]:
            # If both reject the same operating point, show its modelled current first.
            # A lossless lower bound remains decisive when a loss model is missing.
            j, check = min(enumerate(line["checks"]), key=lambda x: (PRIORITY.get(x[1]["status"], 4),
                                                                    x[1]["id"].endswith("_lower_bound")))
            add(name + check["label"], *prefix, "checks", j, "status", display=STATUS[check["status"]])
            unit = " (" + check["unit"] + ")" if check.get("unit") else ""
            for key, label in (("actual", "계산·확인값"), ("limit", SENSE.get(check.get("sense"), "요구 기준"))):
                if check[key] is not None:
                    add(name + check["label"] + " · " + label + unit, *prefix, "checks", j, key)
            if not observation:
                observation = name + _observation(check)
                if check["status"] in ("UNKNOWN", "INPUT_REQUIRED") and check["detail"]:
                    next_action = check["detail"]
                elif line["next_actions"]:
                    next_action = line["next_actions"][0]
        add(name + "요구 판정", *prefix, "verdict", display=STATUS[line["verdict"]])
        for key in [k for k, _, _, _ in _ports(boundary, line)] + ["dc_power_W", "witness_output_torque_Nm", "loss_W"]:
            if key in line["metrics"]:
                add(name + _metric_name(key, line), *prefix, "metrics", key)
        if not observation:
            observation = name + " · ".join(_port_values(boundary, line))

    for i, line in enumerate(r["lines"]):
        prefix = ("lines", i)
        label = line["id"] + " · "
        for key, title in (("text", "고객 요구"), ("mode", "운전 모드"), ("scope", "시간 범위"),
                           ("duration_s", "요구 지속시간 (s)"), ("verdict", "기술 판정"),
                           ("interfaces", "포트"), ("evidence_ref", "고객 근거 참조"),
                           ("assumptions", "적용 가정"), ("qualification", "검증 수준"), ("next_actions", "다음 조치")):
            if key in line:
                translation = {"scope": SCOPES, "mode": MODES}.get(key, {})
                display = translation.get(line[key]) if isinstance(line[key], str) else None
                add(label + title, *prefix, key, display=display)
        for key in sorted(line["metrics"]):
            add(label + _metric_name(key, line), *prefix, "metrics", key)
        for j, check in enumerate(line["checks"]):
            name = label + check["label"] + " · "
            unit = " (" + check["unit"] + ")" if check.get("unit") else ""
            for k, title in (("status", "판정"), ("actual", "계산·관측" + unit), ("limit", "요구 기준" + unit),
                             ("detail", "근거")):
                add(name + title, *prefix, "checks", j, k)
    for key, label in (("rfq_id", "RFQ 번호"), ("revision", "고객 요구 개정"), ("customer", "고객"),
                       ("offered_design", "제안 설계"), ("boundary", "공급 경계"), ("verdict", "기술 종합"),
                       ("qualification", "제품 검증 수준")):
        add(label, key, display=BOUNDARIES[boundary] if key == "boundary" else None)
    if r.get("components"):
        add("명시한 공급 부품", "components", display=" · ".join(COMPONENTS.get(k, k) for k in r["components"]))
    if "origin" in r["source"]:
        add("프로젝트 자료 분류", "source", "origin", display=ORIGINS.get(r["source"]["origin"]))
    commercial = r.get("commercial")
    if commercial:
        currency = commercial.get("currency") or "통화 미지정"
        for key, label in (("status", "매출 목표 상태"), ("origin", "사업 자료 분류"), ("summary", "목표 충족 조건"),
                           ("baseline_period", "기준 기간"), ("target_period", "목표 기간"),
                           ("baseline_source", "기준 매출 원장 출처"),
                           ("missing", "필요한 사업 자료"), ("assumptions", "사업 가정"), ("next_actions", "다음 영업 확인")):
            if key in commercial:
                add("내부 사업 검토 · " + label, "commercial", key)
        for i, item in enumerate(commercial["rows"]):
            unit = f" ({item['unit']})" if item.get("unit") else ""
            add("내부 사업 검토 · " + item["label"] + unit, "commercial", "rows", i, "value")
        for i, order in enumerate(commercial.get("confirmed", [])):
            add(f"내부 사업 검토 · {order['id']} · 확정 납품 예정액 ({currency})", "commercial", "confirmed", i, "amount")
            add(f"내부 사업 검토 · {order['id']} · 원장 출처", "commercial", "confirmed", i, "source")
        for i, opp in enumerate(commercial.get("opportunities", [])):
            for key, label in (("open_units", "미수주 잔량"), ("calloff_units", "목표 기간 인도 상한 수량"),
                               ("unit_price", f"가정 단가 ({currency}/개)"), ("effective_units", "기간 내 조건부 공급량"),
                               ("ceiling_revenue", f"매출 상한 ({currency})"), ("units_needed_alone", "단독 목표 달성 필요 수량"),
                               ("within_cap_alone", "단독 목표 달성 가능 여부"), ("source", "수량·단가 출처"),
                               ("units_needed_with_other_caps", "다른 RFQ 전량 수주 시 필요한 수량")):
                if key in opp:
                    add(f"내부 사업 검토 · {opp['id']} · {label}", "commercial", "opportunities", i, key)
    counts = [(label, sum(line["verdict"] == k for line in r["lines"])) for k, label in STATUS.items()]
    summary = f"{BOUNDARIES[boundary]} · 요구 {len(ordered)}건"
    if ordered:
        summary += " · " + ", ".join(f"{label} {n}건" for label, n in counts if n)
    return {"status": r["verdict"], "summary": summary, "rows": rows, "observation": observation, "next": next_action}


def _text(value):
    if value is None:
        return "미확정"
    if isinstance(value, bool):
        return "예" if value else "아니오"
    if isinstance(value, (tuple, list)):
        return "[" + ", ".join(_text(item) for item in value) + "]"
    if not isinstance(value, (str, float, int)):
        raise InputValidationError("기술 원장에는 단위가 있는 스칼라 또는 구간이 필요합니다.")
    return escape(str(value), quote=True)


def _list(values):
    return "<ul>" + "".join(f"<li>{_text(v)}</li>" for v in values) + "</ul>"


def _table(headers, rows):
    return ('<div class="scroll"><table><thead><tr>' + "".join(f"<th>{h}</th>" for h in headers)
            + "</tr></thead><tbody>" + "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>"
                                                for row in rows) + "</tbody></table></div>")


def _status(key):
    return f'<strong class="verdict {key.lower()}">{STATUS[key]} ({key})</strong>'


def _ports(boundary, line):
    if boundary in ("drive_unit", "e_axle") and line["metrics"].get("witness_output_torque_Nm") is not None:
        return (("witness_output_torque_Nm", "계산 공급축 토크", "N·m", 1), PORTS[boundary][1])
    return PORTS["parked_charge" if line.get("mode") == "parked_charge" else boundary]


def _metric_name(key, line):
    if line.get("mode") == "parked_charge":
        charge = {"dc_power_W": "배터리 단자 전력 (W, 방전 양수)", "dc_current_A": "배터리 단자 전류 (A, 방전 양수)",
                  "efficiency": "AC 입력 대비 배터리·LV 출력 효율 (0–1)"}
        if key == "grid_voltage_rms_V":
            return "계통 선간 전압 (V rms)" if line["metrics"].get("grid_phases") == 3 else "단상 계통 입력 전압 (V rms)"
        if key in charge:
            return charge[key]
    return METRICS.get(key, key)


def _port_values(boundary, line):
    metrics = line["metrics"]
    parts = [f"{label} {metrics[key] / scale:.6g} {unit}" for key, label, unit, scale in _ports(boundary, line)
             if metrics.get(key) is not None]
    lo, hi = metrics.get("dc_power_min_W"), metrics.get("dc_power_max_W")
    if lo is not None and hi is not None and line.get("mode") != "parked_charge":
        span = f"{hi / 1000:.6g}" if lo == hi else f"[{lo / 1000:.6g}, {hi / 1000:.6g}]"
        label = "공용 HV 순 DC" if boundary == "integrated" else "순 DC"
        parts.append(f"{label} {span} kW (양수 방전)")
    return parts or ["단자 운전점 미확정"]


def _observation(check):
    unit = " " + check["unit"] if check.get("unit") else ""
    if check["actual"] is not None and check["limit"] is not None:
        actual, limit = (f"{v:.6g}" if isinstance(v, float) else str(v) for v in (check["actual"], check["limit"]))
        return f"{check['label']} {actual}{unit} · {SENSE.get(check.get('sense'), '기준')} {limit}{unit}"
    return f"{check['label']} · {STATUS[check['status']]}"


def _line(line, index, qualification):
    prefix = f"result.lines[{index}]"
    checks = []
    for j, check in enumerate(line["checks"]):
        base = f"{prefix}.checks[{j}]"
        name = f'{_text(check["label"])}<small>{_text(check["id"])}</small>'
        unit = " " + _text(check["unit"]) if check.get("unit") else ""
        actual = f'<span data-path="{base}.actual">{_text(check["actual"])}{unit}</span>'
        sense = SENSE.get(check.get("sense"), "요구 기준")
        limit = f'{sense} <span data-path="{base}.limit">{_text(check["limit"])}{unit}</span>'
        checks.append((name, actual, limit, _status(check["status"]) + "<small>" + _text(check["detail"]) + "</small>"))
    metrics = []
    for key in METRICS:
        if key in line["metrics"]:
            value = line["metrics"][key]
            path = f"{prefix}.metrics.{key}"
            metrics.append((_text(_metric_name(key, line)), f'<span data-path="{path}">{_text(value)}</span>', f"<code>{path}</code>"))
    scope = SCOPES.get(line["scope"], "기간 미지정")
    if line.get("duration_s") is not None:
        duration = line["duration_s"]
        scope += " · 연속" if duration == "continuous" else f" · {_text(duration)} s"
    body = [f'<section id="line-{index}"><h2>{_text(line["id"])} · {_text(line["text"])}</h2>',
            f'<p>{_status(line["verdict"])} · {scope}</p>']
    if line.get("mode") in MODES:
        body.append("<p><b>검토한 운전 모드</b> " + MODES[line["mode"]] + "</p>")
    if line.get("mode") == "parked_charge" and "grid_input_power_W" in line["metrics"]:
        body.append("<p>계통 AC 유효전력은 배터리 충전 전력, LV 부하 전력, OBC·PDU·컨버터 손실의 합입니다. "
                    "정차 상태에서 구동축 출력은 평가 범위 밖입니다.</p>")
    if line["qualification"] != qualification:
        body.append('<p><b>제품 검증 수준</b> ' + _text(line["qualification"]) + '</p>')
    if line.get("evidence_ref"):
        body.append("<p><b>요구 근거 문서</b> " + _text(line["evidence_ref"]) + "</p>")
    if line["next_actions"]:
        body.extend(("<h3>요청 시험·고객 합의 사항</h3>", _list(line["next_actions"])))
    for key, label in (("interfaces", "측정·공급 포트"), ("assumptions", "정격 적용 조건과 모델 가정")):
        if line.get(key):
            body.extend((f"<h3>{label}</h3>", _list(line[key])))
    body.append("<h3>정격·요구별 검토</h3>")
    body.append(_table(["요구 항목", "계산값·확인값", "판정 기준", "판정 및 근거"], checks) if checks else
                "<p>계산에 필요한 요구·입력 보완 후 평가할 수 있습니다.</p>")
    if metrics:
        body.extend(("<h3>숫자 원장</h3>", _table(["물리량·단위", "실행값", "실행 기록의 위치"], metrics)))
    body.append("</section>")
    return "".join(body)


def _sources(source):
    rows = []
    for name, label in SECTIONS.items():
        if name not in source.get("sections", {}):
            continue
        digest = source["sections"][name]
        origin = source.get("provenance", {}).get(name, {}).get("origin")
        rows.append((label, ORIGINS.get(origin, "자료 분류 미지정"),
                     "<code>" + _text(digest) + "</code>" if digest else "입력 자료 없음"))
    return _table(["계산 자료", "자료 구분", "입력 내용 SHA-256"], rows) if rows else "<p>사용 가능한 자료 식별자가 없습니다.</p>"


_STYLE = """
*{box-sizing:border-box}body{margin:0 auto;padding:36px 30px 52px;max-width:1020px;color:#1d3036;background:white;
font:16px/1.55 system-ui,sans-serif}h1,h2,h3,p{margin:0 0 .55em}header{border-top:5px solid #18615c;padding-top:16px}
h1{font-size:2rem}h2{font-size:1.35rem}h3{font-size:1rem;margin-top:1.15em}p,li,td{overflow-wrap:anywhere}
.meta{margin:0;color:#38555a;font-size:.95rem}.summary{background:#eef5f4;padding:14px 18px;margin:16px 0}
section{border-top:1px solid #abbebd;margin:28px 0 10px;padding-top:15px}b,th,h1,h2,h3{color:#173c40}
ul{margin:0 0 8px;padding-left:21px}li+li{margin-top:3px}table{border-collapse:collapse;width:100%;font-size:90%}
th,td{text-align:left;vertical-align:top;padding:6px 8px;border-bottom:1px solid #d7e2e1}th{background:#eef4f4}
.scroll{overflow-x:auto}small{display:block;color:#455b60}code{font: .79em/1.5 monospace;overflow-wrap:anywhere}
.responses table{table-layout:fixed}.responses th:first-child{width:11%}.responses th:nth-child(2){width:45%}
.responses th:nth-child(3){width:28%}.responses td{word-break:keep-all}
.pass{color:#126051}.fail{color:#a12e22}.unknown,.input_required{color:#765611}footer{margin-top:22px;color:#41575c}
@media(max-width:650px){body{padding:18px 12px}th,td{padding:5px 4px}}
@page{size:A4;margin:15mm}@media print{body{padding:0;font-size:10.5pt}section{margin-top:16px}.scroll{overflow:visible}
h1,h2,h3,thead{break-after:avoid}tr,li{break-inside:avoid}thead{display:table-header-group}}
"""


def verify_current(study, run, kind):
    """Validate the recorded result and editable dependencies before a public handoff."""
    if not run or run.get("kind") != kind or study.latest(kind) != run:
        raise InputValidationError("Select the current recorded evaluation. 현재 RFQ 또는 후보 비교 실행을 선택하세요.", field="run.id")
    if fingerprint({k: v for k, v in run.items() if k != "id"}) != run["id"]:
        raise InputValidationError("The evaluation digest differs. 실행 근거가 달라 다시 계산하세요.", field="run.id")
    changes = study.impact(run)
    if changes:
        raise InputValidationError("Inputs changed. 변경된 입력으로 재계산하세요. " + ", ".join(changes), field="run")


def standalone_customer_html(study, run, language="ko"):
    """Return a self-contained technical response for the current, recorded RFQ revision."""
    verify_current(study, run, "offer")
    _result(run)
    return render_customer(run["result"], run["task"]["input"], run["id"], run["task"].get("basis", ""), language)


def render_customer(r, offer, run_id, basis, language, selection=None):
    from .customer_response import english_html, exclusion_summary, selection_html, structured_lines
    if language not in ("en", "ko"):
        raise InputValidationError("Select ko or en.", field="language")
    if language == "en":
        return english_html(r, offer, run_id, selection)
    verdict_label = "RFQ 요구 판정" if selection else "기술 판정"
    verdict = f'<p><b>{verdict_label}</b> {_status(r["verdict"])}</p>' + exclusion_summary(r["lines"], "ko")
    selection_note = selection_html(selection, "ko", verdict) if selection else ""
    if selection:
        verdict = ""
    supplier = f"<p><b>공급사</b> {_text(r['supplier'])}</p>" if r.get("supplier") else ""
    ordered = sorted(enumerate(r["lines"]), key=lambda item: PRIORITY[item[1]["verdict"]])
    rows = [(f'<a href="#line-{i}">{_text(line["id"])}</a>', _text(line["text"]),
             "<br>".join(_port_values(r["boundary"], line)), _status(line["verdict"])) for i, line in ordered]
    parts = ""
    if r.get("components"):
        names = [_text(COMPONENTS.get(k, k)) for k in r["components"]]
        parts = "<p><b>명시한 공급 구성</b> " + " · ".join(names) + "</p>"
    declared = str(basis).lstrip()
    example = declared.startswith("합성") or any(r[k].startswith("합성 ") for k in ("customer", "offered_design"))
    input_class = "합성 예제" if example else "입력된 RFQ"
    return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_text(r['rfq_id'])} · 고객 RFQ 기술 검토서</title><style>{_STYLE}</style></head><body>
<header><p class="meta">{_text(r['customer'])} · {_text(r['rfq_id'])} · RFQ 개정 {_text(r['revision'])} · RFQ 조건 · {input_class}</p>
<h1>고객 RFQ 기술 검토서</h1><p><b>{BOUNDARIES[r['boundary']]}</b> · 제안 설계 {_text(r['offered_design'])}</p>{supplier}{parts}</header>{selection_note}
<div class="summary">{verdict}
<p><b>보증 승인 상태</b> {_text(r['qualification'])}</p>
<p>계산 판정은 아래에 적은 포트·운전 조건에서의 모델 결과입니다. 정격 보증에는 해당 조건의 실측 성적서와 고객 합의가 필요합니다.</p></div>
<h2>요구별 응답</h2><div class="responses">{_table(['요구 번호','고객 요구','운전점·단자 계산','모델 판정'], rows) if rows else '<p>평가할 고객 요구와 운전점이 필요합니다.</p>'}</div>
{''.join(_line(line, i, r['qualification']) for i, line in enumerate(r['lines']))}{structured_lines(offer, 'ko')}
<section><h2>계산 자료와 개정 추적</h2><p>프로젝트 자료 구분 · {ORIGINS.get(r['source'].get('origin'), '자료 분류 미지정')}</p>
{_sources(r['source'])}<p>RFQ 개정 {_text(r['revision'])} · 기술 요구 SHA-256 <code>{_text(r['input_sha256'])}</code></p>
<p>제안 구성 SHA-256 <code>{_text(r['configuration_sha256'])}</code></p>
<p>실행 기록 SHA-256 <code>{_text(run_id)}</code></p></section>
</body></html>"""
