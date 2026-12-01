"""Steady AC charging of an explicitly configured six-component supplier offer.

The OBC feeds a common HV node. The LV converter is connected at the node. Only
battery charge current traverses the PDU branch resistance. Power is positive
from the AC connector towards the battery and LV ports throughout this model.
"""

from __future__ import annotations

import math
import re

from ..errors import InputValidationError
from ..settings import DEFAULT_SETTINGS
from ..validation import finite, integer, interval


PARKED_FIELDS = {"mode", "charge", "lv_output_V", "lv_output_W", "traction"}
COMPONENTS = ("traction_inverter", "motor", "reducer", "hv_lv_dcdc", "obc", "pdu")
CHARGE_FIELDS = ("grid_phases", "grid_voltage_basis", "grid_voltage_rms_V", "grid_frequency_Hz",
                 "grid_power_factor", "battery_terminal_V", "battery_charge_A")
OBC_FIELDS = ("ac_inputs", "frequency_range_Hz", "hv_output_range_V", "max_dc_output_W",
              "max_dc_output_A", "efficiency", "basis")
PDU_FIELDS = ("topology", "charge_allowed", "voltage_range_V", "max_current_A", "path_resistance_ohm", "basis")
OBC_CHANGES = {"obc_max_output_W": "max_dc_output_W", "obc_max_output_A": "max_dc_output_A",
               "obc_efficiency": "efficiency"}
PDU_CHANGES = {"pdu_max_current_A": "max_current_A", "pdu_resistance_ohm": "path_resistance_ohm"}


def _candidate_spec(body, component, fields, parameters):
    spec = _object(body.get(component, {}), fields, component)
    changes = body.get("design", {}).get("changes", {})
    applied = {key: changes[key] for key in parameters if key in changes}
    if not applied:
        return spec
    updated = {**spec, **{parameters[k]: value for k, value in applied.items()}}
    if isinstance(spec.get("basis"), str) and spec["basis"].strip():
        updated["basis"] = spec["basis"] + " · 설계안 입력 / candidate assumptions (" + ", ".join(sorted(applied)) + ")"
    return updated


def parked_example() -> dict:
    """One synthetic RFQ, including the customer AC supply rating at the operating point."""
    return {
        "boundary": "integrated", "customer": "합성 RFQ 고객", "rfq_id": "DEMO-6IN1-CHARGE", "revision": "A",
        "design": {"name": "합성 6-in-1 정차 충전 기준안", "changes": {}},
        "components": list(COMPONENTS),
        "obc": {
            "ac_inputs": [{"phases": 1, "voltage_range_V": [200, 250], "max_line_current_rms_A": 32},
                          {"phases": 3, "voltage_range_V": [360, 440], "max_line_current_rms_A": 16}],
            "frequency_range_Hz": [47, 63], "hv_output_range_V": [300, 500],
            "max_dc_output_W": 6600, "max_dc_output_A": 20, "efficiency": .935,
            "basis": "합성 OBC 입력·출력 정격과 AC 유효전력→HV 출력 정효율 가정, DEMO-OBC/A",
        },
        "pdu": {"topology": "battery_branch", "charge_allowed": True, "voltage_range_V": [300, 500],
                "max_current_A": 30, "path_resistance_ohm": .1,
                "basis": "합성 충전 도통 방향, 배터리 가지의 왕복 총 도통저항과 단자 정격, DEMO-PDU/A"},
        "lv_converter": {"input_range_V": [300, 500], "output_range_V": [12, 16], "max_output_W": 2000,
                         "max_output_A": 150, "efficiency": .875,
                         "basis": "합성 HV→LV 정효율·정격, DEMO-DCDC/A"},
        "lines": [{
            "id": "CHG-3P", "scope": "static", "mode": "parked_charge", "evidence_ref": "DEMO-6IN1-CHARGE/A §1",
            "text": ("정차 충전. 평형 3상 AC 선간 400 V RMS, 50 Hz, 역률 0.95, 계통 선전류 한도 16 A RMS. "
                     "배터리 단자 400 V에 충전 전류 10 A, LV 14 V에서 부하 1,400 W 동시 공급."),
            "charge": {"grid_phases": 3, "grid_voltage_basis": "line_line", "grid_voltage_rms_V": 400,
                       "grid_frequency_Hz": 50, "grid_power_factor": .95, "grid_max_line_current_rms_A": 16,
                       "battery_terminal_V": 400, "battery_charge_A": 10},
            "lv_output_V": 14, "lv_output_W": 1400,
            "next_test": "같은 AC·HV·LV 운전점에서 전력계와 배터리 가지 전압 강하로 정효율과 도통저항을 확인하세요.",
        }],
    }


def _object(data, fields, name):
    if not isinstance(data, dict):
        raise InputValidationError("객체가 필요합니다.", field=name)
    extra = set(data).difference(fields)
    if extra:
        raise InputValidationError(f"지원되지 않은 필드 {sorted(extra)}", field=name)
    return data


def _quantity(data, key, *, positive=False, upper=None):
    if data.get(key) is None:
        return None
    value = finite(key, data[key])
    if value < 0 or positive and value == 0 or upper is not None and value > upper:
        raise InputValidationError("포트의 부호와 물리량 범위를 확인하세요.", field=key)
    return value


def _range(data, key):
    if data.get(key) is None:
        return None
    if not isinstance(data[key], (list, tuple)):
        raise InputValidationError("최소·최대 두 값이 필요합니다.", field=key)
    lo, hi = interval(key, data[key])
    if lo <= 0:
        raise InputValidationError("양의 최소·최대 값이 필요합니다.", field=key)
    return [lo, hi]


def _source(spec, name):
    ref = spec.get("basis")
    if ref is not None and not isinstance(ref, str):
        raise InputValidationError("출처와 적용 조건을 기록하세요.", field=f"{name}.basis")
    return ref.strip() if ref else ""


def _ac_ratings(obc):
    profiles = obc.get("ac_inputs", [])
    if not isinstance(profiles, list):
        raise InputValidationError("단상/3상별 입력 정격 배열이 필요합니다.", field="obc.ac_inputs")
    ratings = {}
    for raw in profiles:
        profile = _object(raw, ("phases", "voltage_range_V", "max_line_current_rms_A"), "obc.ac_inputs[]")
        n = integer("obc.ac_inputs[].phases", profile.get("phases"), 1)
        if n not in (1, 3) or n in ratings:
            raise InputValidationError("각 단상/평형 3상 구성은 하나의 입력 정격을 가집니다.", field="obc.ac_inputs")
        ratings[n] = (_range(profile, "voltage_range_V"), _quantity(profile, "max_line_current_rms_A"))
    return ratings


def _pdu(row, spec, battery_v, amps):
    basis = _source(spec, "pdu")
    resistance = _quantity(spec, "path_resistance_ohm")
    voltage_range = _range(spec, "voltage_range_V")
    current_rating = _quantity(spec, "max_current_A")
    direction = spec.get("charge_allowed")
    if direction is not None and not isinstance(direction, bool):
        raise InputValidationError("충전 도통 가능 여부는 true 또는 false입니다.", field="pdu.charge_allowed")
    row.evidence["pdu_basis"] = basis
    if not basis or spec.get("topology") != "battery_branch":
        row.check("pdu_path", "PDU 배터리 분기 토폴로지와 정격 근거", "UNKNOWN",
                  detail="공유 HV 노드와 배터리 사이의 PDU 분기 도면, 도통 방향과 부품 정격 출처를 연결하세요.")
        return None
    row.metrics["pdu_current_A"] = amps
    row.cap("pdu_current", "PDU 배터리 가지 전류", amps, current_rating, "A")
    row.cap("pdu_battery_voltage", "PDU 배터리측 단자 허용 전압", battery_v, voltage_range, "V", sense="interval")
    if amps > 0:
        status = "UNKNOWN" if direction is None else "PASS" if direction else "FAIL"
        row.check("pdu_charge_direction", "PDU 배터리 방향 도통", status, actual=direction, limit=True,
                  sense="match", detail="배터리로 향하는 충전 도통 방향을 부품 회로와 대조하세요.")
    if resistance is None:
        row.check("pdu_resistance", "PDU 경로 도통손실", "UNKNOWN", detail="배터리 가지의 왕복 도통저항 근거를 연결하세요.")
        return None
    drop = finite("pdu_voltage_drop_V", amps * resistance)
    bus_v = finite("hv_bus_V", battery_v + drop)
    heat = finite("pdu_loss_W", drop * amps)
    row.metrics.update(pdu_voltage_drop_V=drop, hv_bus_V=bus_v, pdu_loss_W=heat)
    row.evidence["pdu_path_resistance_ohm"] = resistance
    row.cap("pdu_bus_voltage", "PDU 공용 HV측 단자 허용 전압", bus_v, voltage_range, "V", sense="interval")
    return bus_v


def _unsupported(row, body, duration):
    row.evidence["operating_mode"] = "parked_charge"
    row.evidence["unassessed"] = {"thermal_endurance": "UNKNOWN", "insulation_safety": "UNKNOWN",
                                  "measured_port_correlation": "UNKNOWN", "production_release": "UNKNOWN"}
    row.interfaces += ["계통 AC 입력 커넥터의 유효전력과 선전류 RMS", "OBC와 DC/DC가 공유하는 HV 노드",
                       "PDU 배터리 가지와 배터리 단자"]
    row.assumptions += ["정차 중 견인 분기 비활성. 명시한 LV 부하가 동시에 작동한다.",
                        "역률은 커넥터의 유효전력/피상전력이다. 3상은 평형 선간 RMS, 단상은 입력 양단 RMS 전압을 적용한다.",
                        "계통 입력·배터리 충전·LV 출력은 각 부하로 향하는 방향이 양수. 프로젝트 공통 DC 포트는 방전이 양수.",
                        "고정 효율·도통저항을 적용한 정적 계산. 무부하 고정 소모·온도 응답·절연·안전 인증은 미검증."]
    if duration is not None:
        row.check("charging_duration", "충전 경로 유지 정격", "UNKNOWN",
                  detail="OBC·PDU·DC/DC의 초기 온도, 냉각 및 운전 시간에 따른 열·전류 정격이나 실측을 연결하세요.")
    parts = set(body.get("components", []))
    missing = [part for part in COMPONENTS if part not in parts]
    extra = sorted(parts.difference(COMPONENTS))
    if missing:
        row.check("components", "정차 충전 6개 구성품 선언", "INPUT_REQUIRED",
                  detail="제품 구성에서 다음 부품의 공급 여부를 확인하세요. " + ", ".join(missing))
    if extra:
        row.check("extra_components", "추가 부품의 전력과 모드", "UNKNOWN",
                  detail="추가 부품의 동시 부하와 연결 상태를 명시하세요. " + ", ".join(extra))
    text = row.in_scope_text if row.in_scope_text is not None else str(row.raw.get("text", ""))
    # A statement disabling traction documents the parked state. Positive simultaneous requests require another mode.
    drive_text = re.sub(r"(?:동시\s*)?(?:견인|구동|주행)(?:은|는|이|을)?\s*(?:금지|불가|없음|제외|비활성|하지\s*않)"
                        r"|(?:no|without)\s+(?:simultaneous\s+)?(?:traction|driving)", "", text, flags=re.I)
    if (row.raw.get("traction") is not None
            or re.search(r"(?:동시|병행).{0,8}(?:견인|구동|주행)|(?:견인|구동|주행).{0,5}(?:요구|출력|토크|동시|병행|중)"
                         r"|while\s+driving|simultaneous\s+(?:drive|traction)|(?:rpm|N\s*[·⋅*]?\s*m)\b", drive_text, re.I)):
        row.check("parked_traction", "정차와 동시 구동 조건", "UNKNOWN",
                  detail="견인 요구와 정차 충전 요구를 구분하고 실제 허용되는 동시 모드의 인터페이스를 확인하세요.")
        return True
    if re.search(r"\b(?:V2G|V2L|V2H|bidirectional|unbalanced)\b|역송|역급전|(?:계통|배터리)\s*방전"
                 r"|battery\s+discharg|불평형", text, re.I):
        row.check("charge_qualification", "계통으로의 역송 또는 불평형 충전", "UNKNOWN",
                  detail="요청한 전력 방향·상별 계통 조건과 그 모드의 전력변환 자료를 연결하세요.")
        return True
    if re.search(r"\b(?:insulation|isolation|hipot|standby|surge|inrush)\b|절연|내전압|대기\s*(?:전력|소비)|돌입", text, re.I):
        row.check("charge_qualification", "추가 충전 모드·실측 인수 조건", "UNKNOWN",
                  detail="요청한 모드·계통 조건과 해당 전력변환 또는 절연·과도 시험 자료를 연결하세요.")
    if re.search(r"\bOCV\b|open[ -]circuit\s+voltage|개방\s*전압|무부하\s*전압", text, re.I):
        row.check("battery_voltage_basis", "배터리 개방전압과 실제 충전 단자 전압", "UNKNOWN",
                  detail="요구한 충전 전류에서의 배터리 단자 전압을 측정하거나 전원 임피던스와 연결하세요.")
        return True
    return bool(missing)


# Numerals in free RFQ prose carry meaning only if a port and a quantity can be identified.
_NUMBER = r"([-+−]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
_QUANTITY = re.compile(_NUMBER + r"\s*(kHz|Hz|kV|V|kW|W|A|%)(?![a-zA-Z])", re.I)


def _wording(row, charge):
    text = row.in_scope_text if row.in_scope_text is not None else row.raw.get("text", "")
    values = {**charge, **{k: row.raw.get(k) for k in ("lv_output_V", "lv_output_W", "max_loss_W", "min_efficiency")}}
    def compare(key, value, unit):
        typed = values.get(key)
        if typed is None or not math.isclose(finite(key, typed), value, rel_tol=1e-12, abs_tol=1e-12):
            row.check("wording_" + key, "충전 요구 원문과 수치·포트", "INPUT_REQUIRED", actual=typed, limit=value,
                      sense="match", unit=unit, detail="원문의 AC 계통·배터리·LV 포트와 구조화한 조건을 대조하세요.")
    for match in re.finditer(r"(?:역률|power\s*factor|\bpf)\s*[=:]?\s*" + _NUMBER + r"(\s*%)?", text, re.I):
        compare("grid_power_factor", float(match.group(1).replace("−", "-")) / (100 if match.group(2) else 1), "1")
    for match in re.finditer(_NUMBER + r"\s*(?:상|[- ]?phase\b)", text, re.I):
        compare("grid_phases", float(match.group(1)), "1")
    if re.search(r"단상|single[- ]phase", text, re.I):
        compare("grid_phases", 1., "1")
    if re.search(r"three[- ]phase", text, re.I):
        compare("grid_phases", 3., "1")
    port = None
    end = 0
    names = re.compile(r"(?P<lv>\bLV\b|저전압)|(?P<battery>배터리|battery|충전\s*전류)|(?P<grid>계통|그리드|선간|선전류|\bAC\b|\bgrid\b|\bmains\b)", re.I)
    for token in _QUANTITY.finditer(text):
        prefix, end = text[end:token.start()], token.end()
        name = list(names.finditer(prefix))
        if name:
            port = name[-1].lastgroup
        elif re.search(r"[.!?;\n]", prefix):
            port = None
        unit = token.group(2).lower()
        value = float(token.group(1).replace(",", "").replace("−", "-"))
        value *= 1000 if unit in ("kw", "kv", "khz") else .01 if unit == "%" else 1
        if unit in ("v", "kv"):
            key = {"grid": "grid_voltage_rms_V", "battery": "battery_terminal_V", "lv": "lv_output_V"}.get(port)
            if port == "grid" and re.search(r"(?:상전압|phase[- ]neutral|line[- ]neutral|peak|피크)", prefix + text[end:end+6], re.I):
                key = None
        elif unit in ("hz", "khz"):
            key = "grid_frequency_Hz"
        elif unit == "a":
            key = {"grid": "grid_max_line_current_rms_A", "battery": "battery_charge_A"}.get(port)
            if port == "grid" and (re.search(r"peak|피크", prefix + text[end:end+7], re.I)
                                   or not re.search(r"한도|상한|최대|정격|제한|이하|≤|limit|maximum|rated"
                                                    r"|up\s+to", prefix + text[end:end+9], re.I)):
                key = None
        elif unit in ("w", "kw"):
            key = "max_loss_W" if re.search(r"손실|loss", prefix, re.I) else "lv_output_W" if port == "lv" else None
        else:
            key = ("grid_power_factor" if re.search(r"역률|power\s*factor|\bpf", prefix, re.I) else
                   "min_efficiency" if re.search("효율|efficiency", prefix, re.I) else None)
        if key:
            compare(key, value, unit.lstrip("k") if unit != "%" else "1")
        else:
            row.check("wording_port", "원문의 수치 포트·단위", "INPUT_REQUIRED", actual=token.group(),
                      detail="AC 커넥터, 배터리 또는 LV 포트와 RMS·충전 전류·허용 한계를 명확히 지정하세요.")


def evaluate_parked(row, body, limits, duration, *, evaluate_lv, dc_bus, offer_limits):
    """Add checks to the shared offer line. Project charge limits apply at the battery terminals."""
    if _unsupported(row, body, duration):
        return
    charge = _object(row.raw.get("charge", {}), (*CHARGE_FIELDS, "grid_max_line_current_rms_A"), "charge")
    obc = _candidate_spec(body, "obc", OBC_FIELDS, OBC_CHANGES)
    pdu = _candidate_spec(body, "pdu", PDU_FIELDS, PDU_CHANGES)
    defined = row.prepare(charge, CHARGE_FIELDS)
    phases = None if charge.get("grid_phases") is None else integer("grid_phases", charge["grid_phases"], 1)
    ac_v = _quantity(charge, "grid_voltage_rms_V", positive=True)
    frequency = _quantity(charge, "grid_frequency_Hz", positive=True)
    pf = _quantity(charge, "grid_power_factor", positive=True, upper=1)
    site_cap = _quantity(charge, "grid_max_line_current_rms_A")
    battery_v = _quantity(charge, "battery_terminal_V", positive=True)
    charge_a = _quantity(charge, "battery_charge_A")
    _wording(row, charge)
    if any(c["id"].startswith("wording_") for c in row.checks):
        return
    battery_w = None
    if battery_v is not None and charge_a is not None:
        battery_w = finite("battery_charge_power_W", battery_v * charge_a)
        row.metrics.update(battery_terminal_V=battery_v, battery_charge_A=charge_a, battery_charge_power_W=battery_w)
        row.evidence["battery_limits_basis"] = limits.source
        dc_bus(row, limits, battery_v, -battery_w, -battery_w)
    if not defined:
        return
    if phases not in (1, 3):
        row.check("grid_phases", "AC 입력 상 구성", "UNKNOWN", actual=phases, detail="단상 또는 평형 3상 계통의 공급 조건을 지정하세요.")
        return
    basis = "line_line" if phases == 3 else "across_input"
    if charge["grid_voltage_basis"] != basis:
        row.check("grid_voltage_basis", "AC RMS 전압 기준", "INPUT_REQUIRED", actual=charge["grid_voltage_basis"],
                  limit=basis, detail="단상은 입력 두 선 사이, 평형 3상은 선간 RMS 전압을 지정하세요.")
        return
    row.metrics.update(grid_phases=phases, grid_voltage_rms_V=ac_v, grid_frequency_Hz=frequency, grid_power_factor=pf)
    row.evidence["grid_voltage_basis"] = basis
    lv_output_w = _quantity(row.raw, "lv_output_W")
    phase_factor = math.sqrt(3) if phases == 3 else 1.
    if lv_output_w is not None:
        # Even an ideal, lossless charger must supply both external ports. This is a one-sided impossibility test.
        lower_w = finite("grid_input_power_lower_bound_W", battery_w + lv_output_w)
        lower_a = finite("grid_line_current_lower_bound_rms_A", lower_w / pf / ac_v / phase_factor)
        row.metrics.update(grid_input_power_lower_bound_W=lower_w, grid_line_current_lower_bound_rms_A=lower_a)
        if site_cap is not None and lower_a > site_cap:
            row.check("grid_current_lower_bound", "무손실 가정에서도 필요한 계통 선전류", "FAIL",
                      actual=lower_a, limit=site_cap, unit="A RMS", sense="upper",
                      detail="배터리와 LV에 전달할 전력만으로도 계통 선전류 한도를 넘습니다.")

    bus_v = _pdu(row, pdu, battery_v, charge_a)
    lv_w = evaluate_lv(bus_v)
    row.evidence["lv_converter_basis"] = body.get("lv_converter", {}).get("basis")
    obc_basis = _source(obc, "obc")
    ratings = _ac_ratings(obc)
    hz_range = _range(obc, "frequency_range_Hz")
    hv_range = _range(obc, "hv_output_range_V")
    max_dc_w = _quantity(obc, "max_dc_output_W")
    max_dc_a = _quantity(obc, "max_dc_output_A")
    eta = _quantity(obc, "efficiency", positive=True, upper=1)
    row.evidence["obc_basis"] = obc_basis
    if not obc_basis:
        row.check("obc_basis", "OBC 정격과 효율의 출처", "UNKNOWN", detail="OBC의 계통 및 HV 포트 정격과 효율 근거를 연결하세요.")
    profile = ratings.get(phases) if obc_basis else None
    voltage_range, obc_ac_cap = profile if profile else (None, None)
    row.cap("obc_ac_voltage", "OBC 계통측 허용 RMS 전압", ac_v, voltage_range, "V RMS", sense="interval")
    row.cap("obc_frequency", "OBC 허용 계통 주파수", frequency, hz_range if obc_basis else None, "Hz", sense="interval")
    row.cap("obc_dc_voltage", "OBC 허용 HV 출력 전압", bus_v, hv_range if obc_basis else None, "V", sense="interval")
    if lv_w is None:
        offer_limits(row, None, None)
        return
    output_w = finite("obc_output_power_W", bus_v * charge_a + lv_w)
    output_a = finite("obc_output_current_A", output_w / bus_v)
    row.metrics.update(obc_output_power_W=output_w, obc_output_current_A=output_a)
    row.cap("obc_dc_power", "OBC HV 출력 정격전력", output_w, max_dc_w if obc_basis else None, "W")
    row.cap("obc_dc_current", "OBC HV 출력 정격전류", output_a, max_dc_a if obc_basis else None, "A")

    required = {"obc_ac_voltage", "obc_frequency", "obc_dc_voltage", "obc_dc_power", "obc_dc_current"}
    rated = required.issubset(c["id"] for c in row.checks if c["status"] == "PASS")
    if eta is None or not rated:
        row.check("obc_efficiency", "OBC 효율의 운전점 적용성", "UNKNOWN",
                  detail="해당 계통 입력과 HV 출력 범위에서 유효한 OBC 효율을 제공하세요.")
        offer_limits(row, None, None)
        return
    # eta is referred to AC active power. The phase count and true PF only determine apparent power and line current.
    grid_w = finite("grid_input_power_W", output_w / eta)
    apparent_va = finite("grid_apparent_power_VA", grid_w / pf)
    line_a = finite("grid_line_current_rms_A", apparent_va / ac_v / phase_factor)
    heat = grid_w - output_w
    lv_out = row.metrics["lv_output_power_W"]
    total_heat = finite("loss_W", math.fsum((heat, row.metrics["lv_converter_loss_W"], row.metrics["pdu_loss_W"])))
    residual = math.fsum((grid_w, -battery_w, -lv_out, -total_heat))
    row.metrics.update(grid_input_power_W=grid_w, grid_apparent_power_VA=apparent_va, grid_line_current_rms_A=line_a,
                       obc_efficiency=eta, obc_loss_W=heat, power_balance_residual_W=residual)
    row.cap("grid_line_current", "요구 계통의 선전류 상한", line_a, site_cap, "A RMS")
    row.cap("obc_line_current", "OBC AC 입력 선전류 정격", line_a, obc_ac_cap, "A RMS")
    row.check("obc_efficiency", "OBC AC→HV 정효율 모델", "PASS", actual=eta, unit="1")
    # Eight rounded arithmetic operations accumulate on the largest power scale; test the signed ledger there.
    bound = 8 * math.ulp(grid_w)
    row.check("power_balance", "AC와 배터리·LV·3개 손실 전력수지", "PASS" if abs(residual) <= bound else "UNKNOWN",
              actual=abs(residual), limit=bound, unit="W", sense="upper")
    if not grid_w:
        row.check("standby", "무부하 대기 소비전력", "UNKNOWN",
                  detail="양쪽 출력이 0 W인 조건의 정적 소모전력과 실제 충전 대기 모드를 확인하세요.")
    row.evidence["loss_balance"] = "P_AC = V_batt I_charge + P_LV,out + I_charge² R_PDU + P_loss,OBC + P_loss,DC/DC"
    offer_limits(row, total_heat, (battery_w + lv_out) / grid_w if grid_w > DEFAULT_SETTINGS.power_zero_tol_W else None)
