"""Interpret explicit no-regeneration clauses at the port named in the original RFQ."""
from __future__ import annotations

import math
import re


_SEPARATOR = re.compile(r"[;；。!?\n]+|(?<!\d)\.|\.(?!\d)")
_PORTS = {
    "dc_terminal": ("인버터 DC 단자", r"인버터\s*DC\s*단자", r"inverter DC terminals?"),
    "shared_dc": ("공유 DC 단자", r"(?:공유|공통)\s*DC\s*단자", r"(?:shared|common) DC (?:bus|terminals?)"),
    "motor_shaft": ("모터축", r"모터\s*축", r"motor shaft"),
    "output_shaft": ("감속기 출력축", r"감속기\s*출력\s*축", r"(?:reducer|gearbox) output shaft"),
}


def split_clauses(text):
    return [part.strip() for part in _SEPARATOR.split(text) if part.strip()]


def parse_clause(text):
    """Recognise an entire unconditional statement. Qualifiers and unspecified ports need separate review."""
    clause = " ".join(text.strip().rstrip(".。").split())
    for port, (_, korean, english) in _PORTS.items():
        mechanical = port in ("motor_shaft", "output_shaft")
        ko_quantity = r"회생\s*토크" if mechanical else r"회생(?:\s*전력)?"
        en_quantity = "regenerative torque" if mechanical else "(?:regenerative power|reverse power flow)"
        if re.fullmatch(korean + r"(?:에서의|에서|의)?\s*" + ko_quantity + r"(?:를|을)?\s*금지(?:한다)?",
                        clause, re.IGNORECASE):
            return port
        if re.fullmatch(r"no " + en_quantity + r" at (?:the )?" + english, clause, re.IGNORECASE):
            return port
    return None


def _power_interval(row, boundary, port):
    m = row.metrics
    if row.raw.get("mode") == "parked_charge":
        return None
    if port == "shared_dc" and boundary != "integrated":
        return None
    if port in ("dc_terminal", "shared_dc"):
        prefix = "traction_dc_power" if port == "dc_terminal" and boundary == "integrated" else "dc_power"
        low, high = m.get(prefix + "_min_W"), m.get(prefix + "_max_W")
        if low is None or high is None:
            return None
        # At fixed nonnegative output power a passive drive needs nonnegative DC input
        # throughout a hold. At negative output power a change in losses can reverse that sign.
        output = m.get("ac_power_W" if boundary == "inverter" else "output_power_W")
        if port == "shared_dc" and output is not None:
            output += m.get("lv_output_power_W", 0.)
        across_hold = output is not None and output >= 0
        return low, high, across_hold
    if port == "output_shaft" and boundary not in ("e_axle", "integrated"):
        return None
    if not any(c["id"] == "port" and c["status"] == "PASS" for c in row.checks):
        return None
    shaft = "motor" if port == "motor_shaft" else "output"
    speed, torque = m.get(shaft + "_speed_rpm"), m.get(shaft + "_torque_Nm")
    if speed is None or torque is None or (speed == 0 and torque != 0):
        return None
    power = speed * torque * (math.pi / 30)
    return power, power, True


def check_direction(row, boundary):
    text = row.in_scope_text if row.in_scope_text is not None else row.raw.get("text", "")
    requirements = {}
    for clause in dict.fromkeys(split_clauses(text)):
        port = parse_clause(clause)
        if port is not None:
            requirements.setdefault(port, []).append(clause)
    for port, clauses in requirements.items():
        interval = _power_interval(row, boundary, port)
        status = "UNKNOWN"
        actual = None
        reason = "해당 포트에서 부호가 있는 전력의 범위를 확인하세요."
        if interval is not None:
            low, high, across_hold = interval
            actual = [low, high]
            if high < 0:
                status, reason = "FAIL", "이 운전점에서 전력 범위 전체가 회생 방향입니다."
            elif low >= 0 and (row.raw.get("scope") == "static" or across_hold):
                status, reason = "PASS", "요구한 운전 조건에서 전력이 회생 방향으로 흐르지 않습니다."
            elif low >= 0:
                reason = "초기 정적 상태 이후에도 이 포트가 회생하지 않는지 유지시간 전체를 확인하세요."
            else:
                reason = "계산한 전력 범위가 회생과 구동 양쪽에 걸칩니다."
        row.check("no_regen." + port, _PORTS[port][0] + " 회생 금지", status, actual=actual, limit=0., unit="W",
                  sense="lower", detail=" · ".join([*clauses, reason]))
