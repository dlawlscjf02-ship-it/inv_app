"""Conditional RFQ responses at the actual electrical or mechanical delivery port.

A row describes one signed, simultaneous customer operating condition. A project and
one fixed offered design supply every row. Limits, observation domains, and missing
evidence produce distinct checks. The results have no commercial approval authority.
"""

from __future__ import annotations

import copy
import math
import re
from dataclasses import dataclass, field, replace

from ..analysis.efficiency import boundary_eta
from ..analysis.rating import binding
from ..decision import evaluate_requirement
from ..errors import InputValidationError
from ..identity import content_sha256, implementation
from ..io import drive_from_dict, inverter_from_dict, rating_from_dict
from ..models.module_loss import inverter_losses
from ..parsers import module_model_from_dict, reducer_from_dict
from ..project import LIMIT_KEYS, Project
from ..requirement import Requirement
from ..requirement_set import decision_row
from ..scenario import DcSourceLimits
from ..settings import DEFAULT_SETTINGS
from ..units import Conversions
from ..validation import finite, interval
from .charging_offer import OBC_CHANGES, PDU_CHANGES

BOUNDARIES = {
    "inverter": ("단품 인버터", ("drive", "dc_source", "module", "controller")),
    "drive_unit": ("인버터·모터 시스템", ("drive", "dc_source")),
    "e_axle": ("감속기를 포함한 e-Axle", ("drive", "dc_source", "driveline")),
    "integrated": ("명시한 기능의 통합 장치", ("drive", "dc_source", "driveline")),
}
COMPONENTS = ("traction_inverter", "motor", "reducer", "hv_lv_dcdc")
QUALIFICATION = "구조화한 운전 조건의 모델 계산 · 원문 해석, 실측 상관 및 공급 보증에는 담당자 확인 필요"
SHAFT_FIELDS = {"shaft_speed_rpm", "shaft_torque_Nm", "dc_terminal_V", "output_port"}
AXLE_FIELDS = {"output_speed_rpm", "output_torque_Nm", "dc_terminal_V", "output_port", "oil_temp_C"}
TEMPERATURES = ("winding_temp_C", "magnet_temp_C", "coolant_temp_C")
AC_FIELDS = {"dc_terminal_V", "phase_current_peak_A", "line_line_voltage_rms_V", "signed_power_factor",
             "electrical_frequency_Hz", "junction_temp_C"}
META_FIELDS = {"id", "text", "scope", "duration_s", "evidence_ref", "next_test", "max_loss_W", "min_efficiency", "open_clauses"}
GEAR_CHANGES = {"gear_ratio": "ratio", "gear_eta_forward": "eta_forward", "gear_eta_reverse": "eta_reverse"}
LV_CHANGES = {"lv_efficiency": "efficiency", "lv_max_output_W": "max_output_W", "lv_max_output_A": "max_output_A"}
OUTPUT_PORT = "single-speed gearbox output shaft (differential input)"


def offer_sections(body) -> tuple[str, ...]:
    """Project inputs used by the declared supply boundary and simultaneous modes."""
    if not isinstance(body, dict) or not isinstance(body.get("boundary"), str):
        return ()
    boundary = body["boundary"]
    if boundary not in BOUNDARIES:
        return ()
    if boundary == "inverter" and isinstance(body.get("inverter"), dict) and "electrical" in body["inverter"]:
        return ("dc_source", "module", "controller")
    if boundary == "integrated":
        lines = body.get("lines")
        if isinstance(lines, list) and lines and all(isinstance(line, dict) and
                                                      line.get("mode") == "parked_charge" for line in lines):
            return ("dc_source",)
    return BOUNDARIES[boundary][1]


def example_offer(boundary: str = "e_axle") -> dict:
    """Synthetic enquiry with explicit supply and test boundaries. Replace values with a buyer's RFQ."""
    if boundary not in BOUNDARIES:
        raise InputValidationError("알 수 없는 공급 경계", field="boundary")
    body = {"boundary": boundary, "customer": "합성 RFQ 고객", "rfq_id": "DEMO-RFQ-01", "revision": "A",
            "design": {"name": "합성 기준안", "changes": {}}}
    row = {"id": "OP-1", "scope": "static", "evidence_ref": "DEMO-RFQ-01 / A"}
    axle = {"dc_terminal_V": 600., "output_speed_rpm": 1000., "output_torque_Nm": 900.,
            "oil_temp_C": 65., "output_port": OUTPUT_PORT}
    if boundary == "inverter":
        body["inverter"] = {"frequency_range_Hz": [20., 1200.], "basis": "합성 기본파 모델의 비교 주파수 영역",
                            "electrical": {"inverter_id": "SYNTH_2L_VSI_REF_V1", "topology": "single_vsi",
                                           "current_limit": {"value": 600., "unit": "A", "basis": "fundamental_peak"},
                                           "voltage_reserve_fraction": .05, "voltage_error": "ideal"}}
        row.update(text="600 V DC 단자에서 300 Hz, 선간 기본파 240 V RMS, 상전류 200 A 피크, 역률 0.90.",
                   dc_terminal_V=600., phase_current_peak_A=200., line_line_voltage_rms_V=240.,
                   signed_power_factor=.9, electrical_frequency_Hz=300., junction_temp_C=100.)
    elif boundary == "drive_unit":
        row.update(text="인버터 600 V 단자에서 모터축 9,000 rpm, 100 N·m.", dc_terminal_V=600.,
                   shaft_speed_rpm=9000., shaft_torque_Nm=100., output_port="motor_shaft")
    elif boundary == "e_axle":
        row.update(text="감속기 출력축 1,000 rpm에서 900 N·m, 인버터 단자 600 V, 오일 65 °C.", **axle)
    else:
        body.update(components=list(COMPONENTS), lv_converter={"input_range_V": [450., 720.],
                    "output_range_V": [12., 16.], "max_output_W": 2500., "max_output_A": 180.,
                    "efficiency": .92, "basis": "합성 HV→LV 정상상태 정효율 모델"})
        row.update(text="공유 600 V 단자에서 감속기 출력축 900 N·m 및 1,000 rpm과 LV 14 V, 1,400 W 동시 공급.",
                   mode="traction_and_lv", traction=axle, lv_output_V=14., lv_output_W=1400.)
    body["lines"] = [row]
    return body


def _object(obj, allowed, name):
    if not isinstance(obj, dict):
        raise InputValidationError("객체가 필요합니다.", field=name)
    extra = set(obj) - set(allowed)
    if extra:
        raise InputValidationError(f"지원하지 않는 입력 {sorted(extra)}", field=name)
    return obj


def _number(data, key, *, low=None, high=None, positive=False):
    if data.get(key) is None:
        return None
    value = finite(key, data[key])
    if positive and value <= 0 or low is not None and value < low or high is not None and value > high:
        raise InputValidationError("물리량의 허용 범위를 확인하세요.", field=key)
    return value


# Both the catalogue study and an RFQ reopened on the selected assembly use these limits.
# The plant's dq observation domain may extend beyond a rotor's mechanical rating.
CATALOG_CAPS = (
    ("motor.speed", "motor", "max_speed_rpm", "motor_speed_rpm", "회전자 기계 속도 정격", "rpm"),
    ("motor.torque", "motor", "max_torque_Nm", "motor_torque_Nm", "모터축 토크 절대 정격", "N·m"),
    ("gear.speed", "gear", "rated_input_speed_rpm", "motor_speed_rpm", "감속기 입력축 속도 정격", "rpm"),
    ("gear.torque", "gear", "rated_output_torque_Nm", "output_torque_Nm", "감속기 출력축 토크 절대 정격", "N·m"),
    ("inverter.dc", "inverter", "dc_range_V", "dc_terminal_V", "인버터 DC 단자 정격", "V"),
)


def catalogue_model_hashes(drive, reducer=None):
    hashes = {"motor": content_sha256([drive.get("motor"), drive.get("domain")]),
              "inverter": content_sha256(drive.get("inverter"))}
    if reducer is not None:
        hashes["gear"] = content_sha256(reducer)
    return hashes


def _catalogue_ratings(project, changed, changed_inverter, *, shaft_only):
    drive = project.sections["drive"].data if project.has("drive") else {}
    if shaft_only:
        anchor, stored = drive.get("catalog_drive_limits_sha256"), drive.get("catalog_drive_limits")
    else:
        driveline = project.sections["driveline"].data if project.has("driveline") else {}
        anchor, stored = drive.get("catalog_limits_sha256"), driveline.get("catalog_limits")
    if (anchor is None and stored is None and drive.get("catalog_limits_sha256") is None
            and drive.get("catalog_drive_limits_sha256") is None):
        return None  # Existing product projects have their original RFQ contract.
    if not isinstance(stored, dict) or stored.get("schema") != "twb-catalog-limits/1" or content_sha256(stored) != anchor:
        return {"issue": "선택한 부품의 정격 자료가 누락되거나 개정되었습니다. 해당 부품 자료로 제품을 다시 구성하세요."}
    reducer = None
    if not shaft_only:
        reducer = dict(driveline.get("reducer") or {})
        reducer.update({attr: changed[k] for k, attr in GEAR_CHANGES.items() if k in changed})
    hashes = catalogue_model_hashes(drive, reducer)
    cards = stored.get("cards")
    if not isinstance(cards, dict) or any(not isinstance(cards.get(role), dict) for role in hashes):
        return {"issue": "모터·인버터·감속기의 개정과 정격 카드를 다시 연결하세요."}
    bound = {}
    for role, model_hash in hashes.items():
        card = cards[role]
        bound[role] = (card.get("model_sha256") == model_hash and
                       all(isinstance(card.get(k), str) and card[k].strip() for k in ("id", "revision", "source")))
    bound["inverter"] &= not changed_inverter
    return {"cards": cards, "bound": bound, "sha256": anchor}


def _check_catalogue_ratings(row, ratings, point):
    if "issue" in ratings:
        row.check("catalog.binding", "선택한 조립체의 정격 연결", "UNKNOWN", detail=ratings["issue"])
        return
    cards, bound = ratings["cards"], ratings["bound"]
    row.evidence["catalog_ratings"] = {"sha256": ratings["sha256"], "bound": dict(bound),
                                      "parts": {role: {k: cards[role].get(k) for k in ("id", "revision")} for role in bound}}
    output = any(c["id"] == "port" and c["status"] == "PASS" for c in row.checks)
    for key, role, field, metric, label, unit in CATALOG_CAPS:
        if role not in bound:
            continue  # A motor-shaft delivery has no gearbox.
        is_interval = field == "dc_range_V"
        value = point.get(metric) if is_interval else row.metrics.get(metric) if output else None
        if metric in ("motor_speed_rpm", "motor_torque_Nm") and bound.get("gear") is False:
            value = None
        value = None if value is None else finite(metric, value)
        if value is not None and not is_interval:
            value = abs(value)
        card = cards[role]
        limit = card.get(field)
        if limit is not None:
            limit = list(interval(field, limit)) if is_interval else _number(card, field, low=0)
        status, detail = "UNKNOWN", "해당 부품·운전점의 개정, 모델과 정격의 일치 여부를 확인하세요."
        if value is not None and limit is not None and bound[role]:
            limits = limit if is_interval else [limit]
            slack = min(value-limit[0], limit[1]-value) if is_interval else limit-value
            resolution = 8 * math.ulp(max(abs(value), *map(abs, limits)))
            status = "PASS" if slack >= -resolution else "FAIL"
            detail = "선택한 조립체의 명시 절대 정격과 비교했습니다."
        row.check("catalog." + key, label, status, actual=value, limit=limit, unit=unit,
                  sense="interval" if is_interval else "upper", detail=detail)


def _status(statuses):
    values = set(statuses)
    for status in ("FAIL", "INPUT_REQUIRED", "UNKNOWN"):
        if status in values:
            return status
    return "PASS" if values == {"PASS"} else "UNKNOWN"


@dataclass
class _Line:
    raw: dict
    checks: list = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    evidence: dict = field(default_factory=dict)
    assumptions: list = field(default_factory=list)
    interfaces: list = field(default_factory=list)
    actions: list = field(default_factory=list)

    def check(self, key, label, status, *, actual=None, limit=None, unit="", sense="evidence", detail=""):
        self.checks.append({"id": key, "label": label, "status": status, "actual": actual, "limit": limit,
                            "unit": unit, "sense": sense, "detail": detail})
        if status in ("UNKNOWN", "INPUT_REQUIRED") and detail:
            self.actions.append(detail)

    def cap(self, key, label, value, bound, unit, *, sense="upper", domain=False):
        if value is None or bound is None:
            self.check(key, label, "UNKNOWN", actual=value, limit=bound, unit=unit, sense=sense,
                       detail=f"{label}의 적용값과 근거 범위를 확인하세요.")
            return
        if sense == "interval":
            inside = bound[0] <= value <= bound[1]
        elif sense == "upper":
            inside = value <= bound
        else:
            inside = value >= bound
        shown = "명시적 무제한" if isinstance(bound, float) and math.isinf(bound) else bound
        self.check(key, label, "PASS" if inside else "UNKNOWN" if domain else "FAIL",
                   actual=value, limit=shown, unit=unit, sense=sense,
                   detail=f"{label}의 모델 영역을 확장할 자료가 필요합니다." if not inside and domain else "")

    def prepare(self, data, keys):
        missing = [k for k in keys if data.get(k) is None]
        if missing:
            self.check("definition", "측정 경계와 운전 조건", "INPUT_REQUIRED",
                       detail=f"필수 조건을 지정하세요. {', '.join(missing)}")
        return not missing

    def result(self):
        for key, check_id, label, unit, sense in (("max_loss_W", "loss", "제공 포트 간 총 손실", "W", "upper"),
                                                 ("min_efficiency", "efficiency", "제공 포트 간 효율", "1", "lower")):
            bound = _number(self.raw, key, low=0, high=1 if sense == "lower" else None)
            if bound is not None and not any(c["id"] == check_id for c in self.checks):
                self.cap(check_id, label, None, bound, unit, sense=sense)
        status = _status(c["status"] for c in self.checks)
        if status == "FAIL":
            self.actions.insert(0, "위반한 한계 또는 부품 구성을 바꾸고 같은 고객 조건에서 다시 평가하세요.")
        if self.raw.get("next_test"):
            self.actions.append(self.raw["next_test"])
        if not self.actions:
            self.actions.append("시험 시료, 계측 경계, 운전 조건과 인수 기준을 고객과 합의하세요.")
        return {"id": self.raw["id"], "text": self.raw.get("text", ""), "mode": self.raw.get("mode"), "scope": self.raw.get("scope"),
                "duration_s": self.raw.get("duration_s"), "verdict": status, "metrics": self.metrics, "checks": self.checks,
                "evidence": self.evidence, "evidence_ref": self.raw.get("evidence_ref", ""),
                "assumptions": self.assumptions, "interfaces": self.interfaces,
                "next_actions": list(dict.fromkeys(self.actions)), "qualification": QUALIFICATION}


def _duration(row):
    scope, raw = row.raw.get("scope"), row.raw.get("duration_s")
    if scope is None:
        row.check("time", "요구 시간 범위", "INPUT_REQUIRED", detail="정적 운전점 또는 요구 지속시간을 지정하세요.")
        return None
    if scope not in ("static", "duration"):
        raise InputValidationError("시간 범위는 static 또는 duration입니다.", field="scope")
    if scope == "static":
        if raw is not None:
            raise InputValidationError("정적 범위와 지속시간이 충돌합니다.", field="duration_s")
        row.assumptions.append("지정한 AC·DC 포트의 정적 충전 운전점" if row.raw.get("mode") == "parked_charge"
                               else "지정한 조건의 정상상태 기본파 운전점")
        return None
    if raw == "continuous":
        return math.inf
    dur = _number(row.raw, "duration_s", positive=True)
    if dur is None:
        row.check("time", "유지시간", "INPUT_REQUIRED", detail="유지할 초 단위 시간 또는 continuous를 지정하세요.")
    return dur


def _bus(row, limits, vdc, pmin, pmax):
    """Both directions of a common DC port. An unknown cap matters only in the direction carrying power."""
    if pmin is None or pmax is None:
        row.check("dc_budget", "공통 DC 단자 한계", "UNKNOWN", detail="동일 운전점에서 모든 동시 부하의 DC 전력을 계산하세요.")
        return
    current = finite("dc_current_A", pmax / vdc)
    row.metrics.update(dc_power_W=finite("dc_power_W", pmax), dc_current_A=current,
                       dc_power_min_W=finite("dc_power_min_W", pmin), dc_power_max_W=pmax)
    for prefix, label, demand in (("discharge", "방전", max(0., pmax)), ("charge", "충전", max(0., -pmin))):
        if demand == 0:
            continue
        for kind, value, unit in (("power", demand, "W"), ("current", demand / vdc, "A")):
            key = f"{prefix}_{kind}_max_{unit}"
            row.cap(key, f"DC {label} {'전력' if unit == 'W' else '전류'}", value, getattr(limits, key), unit)


def _minimum_discharge(row, limits, dc, output):
    """A passive product cannot supply positive net output with less input power, even with incomplete loss data."""
    if output is None or output <= 0:
        return
    for key, need, unit in (("discharge_power_max_W", output, "W"),
                            ("discharge_current_max_A", output / dc if dc else None, "A")):
        bound = getattr(limits, key)
        if need is not None and bound is not None and finite("DC 필요조건", need) > bound and not math.isclose(
                need, bound, rel_tol=DEFAULT_SETTINGS.constraint_rel_tol,
                abs_tol=DEFAULT_SETTINGS.power_abs_tol_W if unit == "W" else DEFAULT_SETTINGS.current_abs_tol_A):
            row.check("necessary_" + key, "출력으로부터 증명한 공통 DC 방전 필요조건", "FAIL",
                      actual=need, limit=bound, unit=unit, sense="upper",
                      detail="수동 부품의 손실이 0이어도 요구한 동시 출력을 공급할 수 없습니다.")


def _offer_limits(row, loss, eta):
    row.metrics.update(loss_W=loss, efficiency=eta)
    max_loss = _number(row.raw, "max_loss_W", low=0)
    min_eta = _number(row.raw, "min_efficiency", low=0, high=1)
    if max_loss is not None:
        row.cap("loss", "제공 포트 간 총 손실", loss, max_loss, "W")
    if min_eta is not None:
        row.cap("efficiency", "제공 포트 간 효율", eta, min_eta, "1", sense="lower")


def _inverter(row, body, inv, project, limits, duration):
    data = row.raw
    row.interfaces += ["인버터 HV DC 단자 평균 전력", "균형 3상 AC 단자 기본파 · 선간 RMS 전압과 상 피크 전류"]
    row.assumptions.append("모터 토크·차축 출력은 이 공급 포트의 인수 항목에 포함되지 않는다.")
    if duration is not None:
        row.check("duration", "인버터 유지시간", "UNKNOWN",
                  detail="초기 열 상태와 냉각 조건에서 모듈·버스·커넥터의 지속 정격 또는 실측을 연결하세요.")
    complete = row.prepare(data, sorted(AC_FIELDS))
    dc = _number(data, "dc_terminal_V", positive=True)
    ip = _number(data, "phase_current_peak_A", low=0)
    ll = _number(data, "line_line_voltage_rms_V", low=0)
    pf = _number(data, "signed_power_factor", low=-1, high=1)
    hz = _number(data, "electrical_frequency_Hz", low=0)
    tj = _number(data, "junction_temp_C")
    row.metrics.update(dc_terminal_V=dc, phase_current_peak_A=ip, line_line_voltage_rms_V=ll, signed_power_factor=pf,
                       electrical_frequency_Hz=hz, junction_temp_C=tj)
    if ip is not None:
        row.metrics["phase_current_rms_A"] = ip / math.sqrt(2)
        row.cap("current", "기본파 상 피크 전류", ip, inv.current_limit_A_peak, "A")
    spec = _object(body.get("inverter", {}), {"frequency_range_Hz", "basis", "electrical"}, "inverter")
    declared = "electrical" in spec
    row.evidence.update(inverter_id=inv.inverter_id, inverter_electrical_sha256=content_sha256(inv),
                        rating_source="inverter.electrical" if declared else "project.drive.inverter",
                        loss_model="project.module + project.controller")
    row.assumptions.append(f"인버터 {inv.inverter_id}, 기본파 상 피크 전류 정격 {inv.current_limit_A_peak:g} A, "
                           f"전압 여유 {inv.voltage.reserve_fraction:g}. 손실은 선택한 모듈의 소자 곡선과 PWM 조건에서 계산합니다.")
    if declared and inv.loss is not None:
        row.evidence["declared_surrogate_reference"] = inv.loss.describe()
        row.assumptions.append("제원에 함께 기록한 전류 제곱 손실 근사식은 참고 자료입니다. 이 응답은 소자 곡선 손실값을 씁니다.")
    qualified_range = spec.get("frequency_range_Hz")
    if qualified_range is not None:
        qualified_range = list(interval("frequency_range_Hz", qualified_range))
        if qualified_range[0] < 0:
            raise InputValidationError("주파수 범위는 음수가 될 수 없습니다.", field="frequency_range_Hz")
    basis = spec.get("basis")
    if basis is not None and not isinstance(basis, str):
        raise InputValidationError("모델 근거 문자열이 필요합니다.", field="inverter.basis")
    if hz is not None:
        row.cap("frequency", "기본파 모델 주파수", hz, qualified_range if (basis or "").strip() else None,
                "Hz", sense="interval", domain=True)
    if hz == 0:
        row.check("standstill", "정지 상전류 분포", "UNKNOWN", detail="전기각과 고정 상전류·전압 파형을 지정하세요.")
    vp = None if ll is None else ll * math.sqrt(2 / 3)
    pac = None
    if vp is not None and ip is not None and pf is not None:
        pac = finite("ac_power_W", 1.5 * vp * ip * pf)
        row.metrics.update(phase_voltage_peak_V=vp, ac_power_W=pac)
        _minimum_discharge(row, limits, dc, pac)
    module = (module_model_from_dict(project.module_spec()) if project.has("module") and project.has("controller") else None)
    if module is not None and declared and inv.switching_frequency_context_Hz is not None:
        matched = math.isclose(module.fsw_Hz, inv.switching_frequency_context_Hz, rel_tol=1e-12)
        row.check("switching_context", "제원과 모듈 계산의 PWM 주파수", "PASS" if matched else "UNKNOWN",
                  actual=module.fsw_Hz, limit=inv.switching_frequency_context_Hz, unit="Hz", sense="match",
                  detail="" if matched else "인버터 제원의 스위칭 주파수에 해당하는 제어기·소자 손실 근거를 연결하세요.")
    else:
        matched = True
    if module is None:
        row.check("module", "소자·제어 데이터", "UNKNOWN", detail="선택 프로젝트의 모듈 곡선과 PWM 조건을 제공하세요.")
    if dc is not None and vp is not None and (inv.voltage.resistive_drop_ohm == 0 or ip is not None and pf is not None):
        drop = inv.voltage.resistive_drop_ohm
        parallel = drop * ip * pf if drop else 0.
        perp = drop * ip * math.sqrt(max(0., 1 - pf * pf)) if drop else 0.
        vcmd = math.hypot(vp + parallel, perp)
        ceiling = dc / (2 if module and module.modulation == "spwm" else math.sqrt(3))
        budget = min(inv.voltage.command_budget_V(dc), ceiling * (1 - inv.voltage.reserve_fraction))
        row.cap("voltage", "변조 여유를 뺀 상 피크 명령 전압", vcmd, budget, "V")
        row.metrics.update(command_peak_V=vcmd, voltage_budget_peak_V=budget)
    if not complete or module is None or not matched or hz == 0:
        return
    if not qualified_range or not (basis or "").strip() or not qualified_range[0] <= hz <= qualified_range[1]:
        return  # A loss estimate outside its declared domain cannot refute a customer's DC or loss requirement.
    vperp = ip * math.sqrt(max(0., 1 - pf * pf))
    row.metrics["switching_frequency_Hz"] = module.fsw_Hz
    row.assumptions += [f"{module.modulation}, 스위칭 {module.fsw_Hz:g} Hz, 고정 Tj {tj:g} °C, 기본파 {hz:g} Hz",
                        f"부호 있는 역률 {pf:g}에서 진상과 지상을 모두 계산. DC 양수는 방전. 곡선 종류 {module.device.value_kind}."]
    row.evidence.update(module_source=module.device.source, current_basis=inv.current_limit_basis,
                        frequency_basis=basis, modulation=module.modulation)
    losses = []
    problems = []
    for iq in dict.fromkeys((vperp, -vperp)):
        res = inverter_losses(module, ip * pf, iq, vp, 0., dc, tj)
        if res["established"]:
            losses.append(res["dc_side_W"])
        else:
            problems.extend(res["problems"])
    row.evidence["loss_directions_W"] = losses
    if problems:
        row.check("loss_model", "소자 손실 곡선 적용성", "UNKNOWN", detail=" · ".join(dict.fromkeys(problems)))
        return
    low, high = min(losses), max(losses)
    pmin, pmax = pac + low, pac + high
    row.check("loss_model", "소자 손실 곡선 적용성", "PASS", detail="입력 전압·전류·온도에서 진상과 지상 전류의 손실을 계산했습니다.")
    external_aux = 0. if module.aux_from_hv_dc else module.driver_aux_W
    row.metrics.update(inverter_loss_W=high, inverter_loss_min_W=low, external_driver_power_W=external_aux)
    row.assumptions.append(f"HV DC 단자 외부의 드라이버 전원 {external_aux:g} W. 공급 포트 효율과 손실은 HV DC↔AC 기준.")
    _bus(row, limits, dc, pmin, pmax)
    etas = [boundary_eta(p, pac, DEFAULT_SETTINGS.power_zero_tol_W)["eta"] for p in (pmin, pmax)]
    _offer_limits(row, high, min(etas) if None not in etas else None)


def _ratings(body, drive, changed_drive):
    accepted, rejected = [], []
    raw = body.get("ratings", [])
    if not isinstance(raw, list):
        raise InputValidationError("정격 자료에는 배열이 필요합니다.", field="ratings")
    product = {"drive_id": drive.drive_id, "drive_revision": drive.revision,
               "drive_content_sha256": content_sha256(drive)}
    for item in raw:
        if not isinstance(item, dict):
            raise InputValidationError("정격 객체가 필요합니다.", field="ratings")
        env = rating_from_dict(item, Conversions())
        state, reasons = binding(env, product)
        keys = dict(env.applies_to)
        if not (keys.get("drive_id") or keys.get("drive_content_sha256")):
            reasons.append("제품 식별자 또는 모델 내용 해시가 필요합니다.")
        if changed_drive and not keys.get("drive_content_sha256"):
            reasons.append("인버터 전류 정격이 변경된 설계에 적용할 수 있는 내용 해시가 필요합니다.")
        if env.control_policy != "minimum_current" and "control_policy" not in env.irrelevant_conditions:
            reasons.append("최소전류 제어 정책에서 적용 가능해야 합니다.")
        if state == "confirmed" and not reasons:
            accepted.append(env)
        else:
            rejected.append({"id": env.envelope_id, "reasons": reasons})
    return tuple(accepted), rejected


def _mechanical(row, point, drive, limits, reducer, axle, ratings, rejected, duration, revision):
    """Return signed terminal power bounds only from evaluated, accepted electrical operating points."""
    row.interfaces += ["인버터 HV DC 단자 평균 전력", "감속기 출력축" if axle else "모터 기계축"]
    if not row.prepare(point, sorted(AXLE_FIELDS if axle else SHAFT_FIELDS)):
        return None
    dc = _number(point, "dc_terminal_V", positive=True)
    speed_key, torque_key = ("output_speed_rpm", "output_torque_Nm") if axle else ("shaft_speed_rpm", "shaft_torque_Nm")
    speed, torque = _number(point, speed_key), _number(point, torque_key)
    output_W = finite("output_power_W", torque * speed * (math.pi / 30))
    row.metrics.update(dc_terminal_V=dc, output_speed_rpm=speed, output_torque_Nm=torque, output_power_W=output_W)
    motor_speed, motor_torque = speed, torque
    if axle and reducer is None:
        row.check("reducer", "감속기 자료", "UNKNOWN", detail="출력축, 기어비, 양방향 효율·손실, 유온 영역을 연결하세요.")
        return None
    port = reducer.output_boundary if axle else "motor_shaft"
    if point["output_port"] != port:
        row.check("port", "요구 측정 포트", "INPUT_REQUIRED", actual=point["output_port"], limit=port, sense="match",
                  detail="요구 포트와 모델 측정 포트를 일치시키거나 두 포트 사이의 모델을 제공하세요.")
        return None
    row.check("port", "요구 측정 포트", "PASS", actual=port, limit=port, sense="match")
    if axle:
        oil = _number(point, "oil_temp_C")
        motor_speed = finite("motor_speed_rpm", speed * reducer.ratio)
        row.metrics.update(oil_temp_C=oil, gear_ratio=reducer.ratio, motor_speed_rpm=motor_speed)
        row.evidence["reducer"] = reducer.describe()
        row.assumptions.append(f"기어비 {reducer.ratio:g} (모터/출력축), 오일 {oil:g} °C, 출력 포트 {port}.")
        if reducer.eta_forward is not None:
            row.assumptions.append(f"정방향 치합 효율 {reducer.eta_forward:g}, 역방향 {reducer.eta_reverse:g}. "
                                   "속도·토크의 곱으로 동력 방향을 정하고 모터측 회전 손실을 더합니다.")
        if not reducer.speed_rpm[0] <= abs(motor_speed) <= reducer.speed_rpm[1]:
            row.cap("reducer", "감속기 적용 모터 속도 크기", abs(motor_speed), list(reducer.speed_rpm), "rpm",
                    sense="interval", domain=True)
            return None
        inverse = reducer.motor_torque_for_output(motor_speed, torque, oil)
        if inverse["status"] != "DEFINED":
            row.check("reducer", "감속기 역계산 적용성", "UNKNOWN", detail=inverse["reason"])
            return None
        motor_torque = inverse["T_m_Nm"]
        forward = reducer.output_from_motor(motor_speed, motor_torque, oil)
        row.evidence["reducer_point"] = forward
        row.metrics.update(reducer_loss_W=forward["loss_W"], gear_drag_W=forward.get("P_drag_W"))
        closed = math.isclose(forward["T_o_Nm"], torque, rel_tol=DEFAULT_SETTINGS.constraint_rel_tol,
                              abs_tol=DEFAULT_SETTINGS.torque_abs_tol_Nm)
        row.check("reducer", "같은 감속기 모델의 정방향 출력 검산", "PASS" if closed else "UNKNOWN",
                  actual=forward["T_o_Nm"], limit=torque, unit="N·m", sense="match",
                  detail="" if closed else "정·역변환 결과의 수치 잔차를 확인하세요.")
        if not closed:
            return None
        if duration is not None:
            row.check("axle_duration", "감속기 포함 출력축 유지 정격", "UNKNOWN",
                      detail="동일 기어·윤활·초기 열상태의 유지시간 정격 또는 출력축 시험 성적을 연결하세요.")
    temps = {key: _number(point, key) for key in TEMPERATURES}
    initial = point.get("initial_state")
    if initial is not None and (not isinstance(initial, str) or not initial.strip()):
        raise InputValidationError("초기 열 상태를 문자열로 지정하세요.", field="initial_state")
    for name, val in temps.items():
        if val is not None:
            row.metrics[name] = val
    row.metrics.update(motor_speed_rpm=motor_speed, motor_torque_Nm=motor_torque,
                       motor_power_W=motor_torque * motor_speed * 2 * math.pi / 60)
    req = Requirement(row.raw["id"], row.raw.get("text") or "", motor_torque, motor_speed, dc,
                      duration_s=duration, initial_state=initial, revision=revision,
                      source=row.raw.get("evidence_ref") or "", **temps)
    record = evaluate_requirement(req, drive, source_limits=limits, ratings=ratings, with_capability=False)
    judged = decision_row(record, limits)
    row.evidence.update(drive_record=record.to_dict(), drive_judgment=judged, rejected_ratings=rejected)
    row.assumptions.append("최소전류 제어, 기본파 모터축 토크. 지정한 인버터 단자 전압에서 판정합니다.")
    if initial:
        row.assumptions.append(f"정격 초기 상태 {initial}")
    for condition in record.conditions:
        sc = condition.scenario
        temp_text = ", ".join(f"{name} {val:g} °C" for name, val in
                              (("권선", sc.winding_temp_C), ("자석", sc.magnet_temp_C), ("냉각수", sc.coolant_temp_C))
                              if val is not None)
        if temp_text:
            row.assumptions.append(temp_text)
    row.check("drive", "W1 모터축 운전점·최소전류 제어·요구 정격", judged["verdict"],
              detail="모터 모델 범위, 전원 한계 및 같은 제품의 유지 정격을 확인하세요." if judged["verdict"] == "UNKNOWN"
                     else "해당 조건에서 모터축에 필요한 토크와 전원의 계산 근거를 기록했습니다.")
    if duration is not None:
        row.check("drive_duration", "인버터·모터축 유지 정격",
                  _status(c.duration.status.verdict if c.duration is not None else "UNKNOWN" for c in record.conditions),
                  actual=row.raw.get("duration_s"), unit="s", detail="같은 제품·제어·냉각·초기 상태의 적용 정격을 확인하세요.")
    powers, output_witnesses, motor_points = [], [], []
    for cr in record.conditions:
        sol = cr.primary
        p = sol.point
        if (p is None or sol.electrical.status.verdict != "PASS" or sol.model_issues
                or not dict(sol.acceptance).get("passed") or p.Pdc_W is None):
            return None
        if axle:
            actual = reducer.output_from_motor(p.speed_rpm, p.Tshaft_Nm, oil)
            if actual["status"] != "DEFINED" or actual["T_o_Nm"] is None:
                row.check("output_witness", "계산된 구동점의 감속기 출력", "UNKNOWN",
                          detail="실제 구동점에서 감속기 적용 범위 및 출력 토크를 확인하세요.")
                return None
            output_witnesses.append(actual["T_o_Nm"])
        else:
            output_witnesses.append(p.Tshaft_Nm)
        powers.append(p.Pdc_W)
        motor_points.append(p)
    if not powers:
        return None
    # Report the accepted electrical solution with the largest output torque error, not just the torque fed to W1.
    i = max(range(len(output_witnesses)), key=lambda j: abs(output_witnesses[j] - torque))
    witness = motor_points[i]
    row.metrics.update(witness_output_torque_Nm=output_witnesses[i], witness_motor_torque_Nm=witness.Tshaft_Nm,
                       witness_current_peak_A=witness.i_peak_A, witness_voltage_margin_V=witness.voltage_margin_V,
                       traction_dc_power_min_W=min(powers), traction_dc_power_max_W=max(powers), traction_dc_power_W=max(powers))
    row.check("output_witness", "W1 전류·전압 해에서 다시 계산한 공급축 출력 토크", "PASS", actual=output_witnesses[i],
              limit=torque, unit="N·m", sense="match", detail="수치 수렴 기준을 통과한 운전점 중 가장 큰 출력축 잔차를 표시했습니다.")
    # A continuum of temperature values cannot be bounded by taking only sampled endpoint extrema.
    if any(cert.get("axis") in ("magnet_temp_C", "winding_temp_C") and
           cert.get("status") not in ("certified", "CERTIFIED") for cert in record.range_certificates) or len(set(powers)) > 1:
        row.check("power_envelope", "온도 전 구간의 DC 전력 경계", "UNKNOWN",
                  detail="열 조건을 고정하거나 DC 전력의 전체 온도 구간 경계를 검증하세요.")
    return min(powers), max(powers)


def _converter(row, spec, dc):
    row.interfaces.append("HV→LV DC/DC가 공급하는 LV 단자")
    output_v = _number(row.raw, "lv_output_V", positive=True)
    output_w = _number(row.raw, "lv_output_W", low=0)
    if not row.prepare(row.raw, ["lv_output_V", "lv_output_W"]):
        return None
    row.metrics.update(lv_output_V=output_v, lv_output_power_W=output_w, lv_output_current_A=output_w / output_v)
    if not spec:
        row.check("converter", "LV 컨버터 자료", "UNKNOWN", detail="동시 모드의 HV·LV 전압 범위, 출력 정격·효율과 근거를 제공하세요.")
        return None
    for key, value, label in (("input_range_V", dc, "컨버터 HV 입력 적용 전압"), ("output_range_V", output_v, "LV 출력 전압 범위")):
        bounds = spec.get(key)
        if bounds is not None:
            bounds = list(interval(key, bounds))
            if bounds[0] <= 0:
                raise InputValidationError("컨버터 전압 범위는 양수입니다.", field=key)
        row.cap(key, label, value, bounds, "V", sense="interval", domain=key == "input_range_V")
    row.cap("lv_max_output_W", "LV 컨버터 출력 전력", output_w, _number(spec, "max_output_W", low=0), "W")
    row.cap("lv_max_output_A", "LV 컨버터 출력 전류", output_w / output_v, _number(spec, "max_output_A", low=0), "A")
    eta = _number(spec, "efficiency", high=1, positive=True)
    valid_input = next(c for c in row.checks if c["id"] == "input_range_V")["status"] == "PASS"
    if eta is None or not spec.get("basis") or not valid_input:
        row.check("lv_efficiency", "LV 변환 손실 모델 적용성", "UNKNOWN", detail="해당 HV·LV 운전점의 효율 근거를 연결하세요.")
        return None
    power = output_w / eta
    row.metrics.update(lv_efficiency=eta, lv_input_power_W=power, lv_converter_loss_W=power - output_w)
    row.check("lv_efficiency", "단방향 HV→LV 정효율 모델", "PASS", actual=eta, unit="1")
    row.assumptions.append(f"동시 LV 부하 {output_w:g} W / {output_v:g} V, HV→LV 효율 {eta:g}.")
    return power


def _mechanical_line(row, boundary, body, drive, limits, reducer, converter, ratings, rejected, duration):
    integrated = boundary == "integrated"
    axle = boundary != "drive_unit"
    point = row.raw
    if integrated:
        parts = body.get("components", [])
        row.interfaces.append("구동 분기와 LV 컨버터가 공유하는 HV DC 단자")
        missing = [x for x in COMPONENTS if x not in parts]
        if missing:
            row.check("components", "구동·LV 모드의 명시 구성", "INPUT_REQUIRED",
                      detail=f"동시 모드의 공급 구성에 포함되는 기능을 지정하세요. {', '.join(missing)}")
        extra = [x for x in parts if x not in COMPONENTS]
        for i, part in enumerate(extra):
            row.check(f"extra_component_{i}", "추가 기능의 인수 근거", "UNKNOWN",
                      detail=f"{part}의 모드·부하·단자·동작 제한과 검증 방법을 합의하세요.")
        if row.raw.get("mode") != "traction_and_lv":
            row.check("mode", "동시 부하 모드", "INPUT_REQUIRED" if not row.raw.get("mode") else "UNKNOWN",
                      detail="동시 구동·LV 공급 이외 모드는 자체 포트·효율·한계 자료와 검증이 필요합니다.")
            return
        point = _object(row.raw.get("traction", {}), AXLE_FIELDS | set(TEMPERATURES) | {"initial_state"}, "traction")
        if duration is not None:
            row.check("lv_duration", "LV 컨버터 유지 정격", "UNKNOWN",
                      detail="동시 부하의 초기 열상태·방열과 유지시간 인수 시험을 연결하세요.")
        if missing:
            return
    branch_limits = (DcSourceLimits(*(math.inf for _ in LIMIT_KEYS), source="구동 분기. 외부 DC 한계는 LV 합산 후 적용.")
                     if integrated else limits)
    dc = _number(point, "dc_terminal_V", positive=True)
    n = _number(point, "output_speed_rpm" if axle else "shaft_speed_rpm")
    torque = _number(point, "output_torque_Nm" if axle else "shaft_torque_Nm")
    lv_out = _number(row.raw, "lv_output_W", low=0) if integrated else 0.
    expected_port = reducer.output_boundary if axle and reducer is not None else None if axle else "motor_shaft"
    if lv_out is not None and n is not None and torque is not None and expected_port and point.get("output_port") == expected_port:
        _minimum_discharge(row, limits, dc, n * torque * math.pi / 30 + lv_out)
    powers = _mechanical(row, point, drive, branch_limits, reducer, axle, ratings, rejected, duration, body["revision"])
    lv_input = _converter(row, converter, dc) if integrated else 0.
    if powers is None or lv_input is None or dc is None:
        _bus(row, limits, dc, None, None)
        _offer_limits(row, None, None)
        return
    pmin, pmax = [p + lv_input for p in powers]
    _bus(row, limits, dc, pmin, pmax)
    output = row.metrics["output_power_W"]
    lv_output = row.metrics.get("lv_output_power_W", 0.)

    def port_eta(pdc):
        if not integrated:
            return boundary_eta(pdc, output, DEFAULT_SETTINGS.power_zero_tol_W)["eta"]
        supply = max(pdc, 0.) + max(-output, 0.)
        useful = max(-pdc, 0.) + max(output, 0.) + lv_output
        return useful / supply if supply > DEFAULT_SETTINGS.power_zero_tol_W else None

    etas = [port_eta(p) for p in (pmin, pmax)]
    _offer_limits(row, pmax - output - lv_output, min(etas) if None not in etas else None)


def wording_checks(spec, boundary):
    """Use the original RFQ wording checks before transferring a structured point to another study."""
    row = _Line(spec)
    _text_input(row, boundary)
    return row.checks


def _text_input(row, boundary):
    """Surface common unsupported promises and unambiguous contradictions; preserve the original RFQ wording."""
    text = row.raw.get("text", "")
    if not isinstance(text, str):
        raise InputValidationError("원문은 문자열이어야 합니다.", field="text")
    if not text.strip():
        row.check("text", "고객 요구 원문", "INPUT_REQUIRED", detail="고객 원문과 적용 요구 식별자를 기록하세요.")
    clauses = row.raw.get("open_clauses", [])
    if not isinstance(clauses, list) or any(not isinstance(c, str) or not c.strip() for c in clauses):
        raise InputValidationError("미합의 조건 문자열 배열이 필요합니다.", field="open_clauses")
    unsupported = re.findall(r"(?<![a-z0-9])(?:ASIL|FTTI|THD|EMC|EMI|IP6[789]|NVH|ISO\s*26262|ripple|overshoot|fault)(?![a-z0-9])"
                            r"|안전\s*(?:상태|무결성|요구)|리플|고조파|방수|내구|고장|응답\s*시간|대역폭|과도\s*응답|전자파|단락|절연|누설|단상|불평형|비정현|unbalanced|single.phase", text, re.I)
    if row.raw.get("mode") == "parked_charge":
        unsupported = [clause for clause in unsupported if clause.lower() not in ("단상", "single-phase", "single phase")]
    if unsupported:
        clauses = [*clauses, *unsupported]
    if row.raw.get("scope") == "static" and re.search(
            r"연속|유지시간|지속시간|피크\s*정격|continuous|\d\s*(?:ms|s|sec|min|hours?|초|분|시간)(?![a-zA-Z])", text, re.I):
        clauses = [*clauses, "유지시간·연속/피크 정격"]
    if re.search(r"\d\s*(?:k?V|A|k?W|rpm|N[·*]?m|°C|Hz)?\s*(?:[~∼–…]|부터|\bto\b)\s*[-+]?\d", text, re.I):
        clauses = [*clauses, "연속 범위의 모든 운전 조건"]
    if clauses:
        row.check("open_clauses", "원문 중 별도 인수 근거가 필요한 조항", "UNKNOWN",
                  detail="다음 조항의 조건과 인수 증거를 합의하세요. " + ", ".join(dict.fromkeys(clauses)))
    if row.raw.get("mode") == "parked_charge":
        return  # The charge-mode handler validates its distinct grid and battery boundaries.
    point = row.raw.get("traction", {}) if boundary == "integrated" else row.raw
    if not isinstance(point, dict):
        return
    number = r"([-+−]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?)"
    def compare(key, value, unit, source=point, *, ambiguous=False):
        typed = _number(source, key)
        if ambiguous or typed is None or not math.isclose(value, typed, rel_tol=1e-12, abs_tol=1e-12):
            row.check("wording_" + key, "원문·구조화한 조건 일치", "INPUT_REQUIRED",
                      actual=typed, limit=value, unit=unit, sense="match",
                      detail="같은 포트·부호·단위의 원문과 구조화한 값을 맞추거나 별도 요구 행으로 나누세요.")

    if boundary == "inverter" and re.search(r"모터\s*축|차축|차륜|휠|감속기|motor\s*shaft|wheel|axle|rpm|N\s*[·*⋅]?\s*m(?![A-Za-z])", text, re.I):
        row.check("supply_port", "인버터 공급 경계 밖의 기계 출력", "UNKNOWN",
                  detail="모터·감속기 구성과 측정할 축을 합의하고 그 공급 경계에서 출력 토크·속도를 평가하세요.")
    elif boundary == "drive_unit" and re.search(r"차축|차륜|휠|감속기\s*출력|wheel|axle|gearbox\s*output", text, re.I):
        row.check("supply_port", "모터축 공급 경계 밖의 출력", "UNKNOWN",
                  detail="감속기 또는 차량 출력으로 환산할 전달 모델과 포트를 합의하세요.")
    elif boundary in ("e_axle", "integrated") and re.search(r"차륜|휠|접지력|휠반경|wheel|tire|tractive force", text, re.I):
        row.check("supply_port", "감속기 공급 경계 밖의 차량·휠 출력", "UNKNOWN",
                  detail="차동기어·휠·타이어 반경과 실제 요구 포트를 합의하세요.")
    if re.search(r"\bOCV\b|개방\s*전압|무부하\s*전압|open.circuit", text, re.I):
        row.check("supply_dc", "배터리 개방전압에서 DC 단자까지의 강하", "UNKNOWN",
                  detail="전원 모델과 배선 손실을 연결해 요구 운전점에서 실제 단자 전압을 결정하세요.")

    text = re.sub(r"([AV])(?=(?:rms|peak|pk)(?![a-z]))", r"\1 ", text, flags=re.I)
    quantities = re.compile(r"(?<![A-Za-z0-9.])" + number + r"\s*"
                            r"(rpm|N\s*[·*⋅]?\s*m|kHz|Hz|kW|W|[kK]?V|A|°\s*C|℃|%|ms|sec|s|초)(?![A-Za-z])", re.I)
    tokens = list(quantities.finditer(text))
    for i, match in enumerate(tokens):
        value = float(match.group(1).replace(",", "").replace("−", "-"))
        unit = match.group(2).lower()
        left = text[max(tokens[i-1].end() if i else 0, match.start()-30):match.start()].lower()
        right = text[match.end():min(tokens[i+1].start() if i+1 < len(tokens) else len(text), match.end()+20)].lower()
        if unit == "rpm" and boundary != "inverter":
            compare("shaft_speed_rpm" if boundary == "drive_unit" else "output_speed_rpm", value, "rpm")
        elif unit.startswith("n") and boundary != "inverter":
            compare("shaft_torque_Nm" if boundary == "drive_unit" else "output_torque_Nm", value, "N·m")
        elif unit in ("v", "kv"):
            value *= 1000 if unit == "kv" else 1
            if re.search(r"(?:선간|line[ -]to[ -]line|line.line|상전압|phase voltage|기본파)[^,.;]*$",left) or re.match(r"\s*(?:rms|피크|peak)", right):
                scalar = value / math.sqrt(2) if re.match(r"\s*(?:피크|peak|pk)", right) else value
                if re.search(r"(?:상전압|phase voltage)[^,.;]*$", left):
                    scalar *= math.sqrt(3)
                compare("line_line_voltage_rms_V", scalar, "V RMS", row.raw,
                        ambiguous=boundary != "inverter" or not (re.match(r"\s*(?:rms|실효|피크|peak|pk)", right)
                                                                 or re.search(r"rms|실효|peak|피크",left)))
            elif re.search(r"(?:\blv\b|저전압)[^,.;]*$", left) or re.match(r"\s*(?:lv|저전압)", right):
                compare("lv_output_V", value, "V", row.raw)
            elif re.search(r"dc|단자|버스|bus|인버터|공유|hv", left) or re.match(r"\s*(?:dc|단자|버스|hv)", right):
                compare("dc_terminal_V", value, "V")
            else:
                compare("dc_terminal_V", value, "V", ambiguous=True)
        elif unit == "a":
            rms = bool(re.match(r"\s*(?:rms|실효)", right) or re.search(r"(?:rms|실효(?:값)?)[^,.;]*$", left))
            peak = bool(re.match(r"\s*(?:피크|peak|pk)", right) or re.search(r"(?:peak|피크)[^,.;]*$", left))
            compare("phase_current_peak_A", value * (math.sqrt(2) if rms else 1.), "A peak", row.raw,
                    ambiguous=boundary != "inverter" or not (rms or peak) or bool(re.search(r"dc|직류",left)))
        elif unit in ("hz", "khz"):
            compare("electrical_frequency_Hz", value * (1000 if unit == "khz" else 1), "Hz", row.raw,
                    ambiguous=boundary != "inverter" or bool(re.search(r"스위칭|switching|PWM", left, re.I)))
        elif unit in ("w", "kw"):
            value *= 1000 if unit == "kw" else 1
            if re.search(r"손실|loss", left) or re.match(r"\s*(?:이하의?\s*)?(?:손실|loss)",right):
                compare("max_loss_W", value, "W", row.raw)
            elif boundary == "integrated" and ("lv" in left or i > 0 and tokens[i-1].group(2).lower() == "v" and
                                                re.search(r"lv|저전압", text[max(tokens[i-1].start()-15,0):tokens[i-1].start()], re.I)
                                                and re.fullmatch(r"[ ,·]*(?:(?:에서|및|부하|출력|공급)\s*)*", left.strip())):
                compare("lv_output_W", value, "W", row.raw)
            else:
                compare("max_loss_W", value, "W", row.raw, ambiguous=True)
        elif unit in ("°c", "° c", "℃"):
            for key, pat in (("oil_temp_C","오일|유온|oil"), ("junction_temp_C","접합|소자|junction|tj"),
                             ("winding_temp_C","권선|winding"), ("magnet_temp_C","자석|magnet"), ("coolant_temp_C","냉각|coolant")):
                if re.search(pat, left):
                    compare(key, value, "°C")
                    break
            else:
                compare("온도 포트", value, "°C", ambiguous=True)
        elif unit == "%":
            compare("min_efficiency", value/100, "1", row.raw, ambiguous=not bool(re.search(r"효율|efficiency",left)))
        elif unit in ("s", "ms", "sec", "초") and row.raw.get("scope") == "duration":
            if row.raw.get("duration_s") == "continuous":
                row.check("wording_duration", "원문·유지시간 일치", "INPUT_REQUIRED", detail="유한 유지시간과 연속 정격을 구분하세요.")
            else:
                compare("duration_s", value * (.001 if unit == "ms" else 1), "s", row.raw)
    if re.search(r"효율|efficiency", text, re.I) and "%" not in text:
        claims = re.findall(r"(?:효율|efficiency)\s*[≥>=:]*\s*" + number, text, re.I)
        if claims:
            for value in claims:
                compare("min_efficiency", float(value.replace("−", "-")), "1", row.raw)
        elif row.raw.get("min_efficiency") is None:
            row.check("wording_min_efficiency", "효율 인수 조건", "INPUT_REQUIRED",
                      detail="효율의 입력·출력 포트, 최소 값과 동작 조건을 지정하세요.")
    for match in re.finditer(r"(?:역률|power factor|\bPF)\s*[=:]?\s*" + number, text, re.I):
        compare("signed_power_factor", float(match.group(1).replace("−", "-")), "1", row.raw)


def _design(body, boundary, project):
    design = _object(body.get("design", {}), {"name", "changes"}, "design")
    name = design.get("name")
    if not isinstance(name, str) or not name.strip():
        raise InputValidationError("제안하는 설계 이름이 필요합니다.", field="design.name")
    changed = design.get("changes", {})
    used = set(offer_sections(body))
    allowed = set(LIMIT_KEYS)
    if "drive" in used or boundary == "inverter":
        allowed.add("inverter_current_peak_A")
    if "driveline" in used:
        allowed.update(GEAR_CHANGES)
    if boundary == "integrated":
        allowed.update(LV_CHANGES)
        if any(isinstance(line, dict) and line.get("mode") == "parked_charge" for line in body["lines"]):
            allowed.update(OBC_CHANGES)
            allowed.update(PDU_CHANGES)
    _object(changed, allowed, "design.changes")
    for key in changed:
        positive = key in {"inverter_current_peak_A", "gear_ratio", "gear_eta_forward", "gear_eta_reverse",
                           "lv_efficiency", "obc_efficiency"}
        if _number(changed, key, low=0, positive=positive,
                   high=1 if key in ("gear_eta_forward", "gear_eta_reverse", "lv_efficiency", "obc_efficiency") else None) is None:
            raise InputValidationError("변경할 수치가 필요합니다.", field=key)
    drive = drive_from_dict(project.data("drive")) if "drive" in used and project.has("drive") else None
    inv = drive.inverter if drive is not None else None
    if boundary == "inverter":
        spec = _object(body.get("inverter", {}), {"frequency_range_Hz", "basis", "electrical"}, "inverter")
        if "electrical" in spec:
            raw = _object(spec["electrical"], {"inverter_id", "topology", "current_limit", "voltage_reserve_fraction",
                          "voltage_error", "resistive_drop_ohm", "voltage_mapping_note", "loss", "switching_frequency"},
                          "inverter.electrical")
            if not isinstance(raw.get("inverter_id"), str) or not raw["inverter_id"].strip():
                raise InputValidationError("공급 인버터 제원의 제품 식별자가 필요합니다.", field="inverter.electrical.inverter_id")
            inv = inverter_from_dict(raw)
    if inv is not None and "inverter_current_peak_A" in changed:
        inv = replace(inv, current_limit_A_peak=float(changed["inverter_current_peak_A"]))
        if drive is not None:
            drive = replace(drive, inverter=inv)
    limits = project.dc_limits() if project.has("dc_source") else DcSourceLimits(source="선택한 프로젝트에 DC 전원 자료 없음")
    changes = {k: float(changed[k]) for k in LIMIT_KEYS if k in changed}
    if changes:
        limits = replace(limits, **changes)
    reducer = None
    if "driveline" in used and project.has("driveline"):
        reducer = reducer_from_dict(project.reducer())
        gears = {v: float(changed[k]) for k, v in GEAR_CHANGES.items() if k in changed}
        if gears:
            reducer = replace(reducer, **gears)
    converter = {}
    if boundary == "integrated":
        spec = _object(body.get("lv_converter", {}), {"input_range_V", "output_range_V", "max_output_W",
                                                     "max_output_A", "efficiency", "basis"}, "lv_converter")
        converter = {**spec, **{v: float(changed[k]) for k, v in LV_CHANGES.items() if k in changed}}
        if "basis" in converter and (not isinstance(converter["basis"], str) or not converter["basis"].strip()):
            raise InputValidationError("효율·전압 영역의 근거 문자열을 지정하세요.", field="lv_converter.basis")
        parts = body.get("components", [])
        if not isinstance(parts, list) or any(not isinstance(p, str) or not p.strip() for p in parts) or len(parts) != len(set(parts)):
            raise InputValidationError("구성은 중복 없는 기능 이름의 배열입니다.", field="components")
    return name, changed, drive, inv, limits, reducer, converter


def run_offer(body: dict, project: Project) -> dict:
    """Evaluate one candidate against every stated RFQ line at the selected delivery boundary, with no fallbacks."""
    if not isinstance(project, Project):
        raise InputValidationError("계산할 프로젝트가 필요합니다.", field="project")
    if not isinstance(body, dict) or not isinstance(body.get("boundary"), str) or body["boundary"] not in BOUNDARIES:
        raise InputValidationError("공급 경계를 지정하세요.", field="boundary")
    boundary = body["boundary"]
    product = BOUNDARIES[boundary][0]
    sections = offer_sections(body)
    extra_keys = {"inverter"} if boundary == "inverter" else {"ratings"}
    if boundary == "integrated":
        extra_keys.update(("components", "lv_converter", "obc", "pdu"))
        if "drive" not in sections:
            extra_keys.discard("ratings")
    _object(body, {"customer", "rfq_id", "revision", "boundary", "design", "lines"} | extra_keys, "offer")
    for key in ("customer", "rfq_id", "revision"):
        if not isinstance(body.get(key), str) or not body[key].strip():
            raise InputValidationError("고객·RFQ·개정을 식별할 수 있어야 합니다.", field=key)
    lines = body.get("lines")
    if not isinstance(lines, list):
        raise InputValidationError("요구 행의 배열이 필요합니다.", field="lines")
    name, changed, drive, inv, limits, reducer, converter = _design(body, boundary, project)
    changed_drive = ("inverter_current_peak_A" in changed and drive is not None and drive.inverter.current_limit_A_peak !=
                     drive_from_dict(project.data("drive")).inverter.current_limit_A_peak)
    catalog_ratings = (_catalogue_ratings(project, changed, changed_drive, shaft_only=boundary == "drive_unit")
                      if boundary in ("e_axle", "integrated", "drive_unit") and "drive" in sections else None)
    ratings, rejected = _ratings(body, drive, changed_drive) if drive and boundary != "inverter" else ((), [])
    if boundary == "inverter":
        inputs = AC_FIELDS
    elif boundary == "integrated":
        inputs = {"mode", "traction", "lv_output_V", "lv_output_W"}
    else:
        inputs = (AXLE_FIELDS if boundary == "e_axle" else SHAFT_FIELDS) | set(TEMPERATURES) | {"initial_state"}
    results, ids = [], set()
    for spec in lines:
        parked = boundary == "integrated" and isinstance(spec, dict) and spec.get("mode") == "parked_charge"
        if parked:
            from .charging_offer import PARKED_FIELDS, evaluate_parked
            _object(spec, META_FIELDS | set(PARKED_FIELDS), "lines[]")
        else:
            _object(spec, META_FIELDS | inputs, "lines[]")
        rid = spec.get("id")
        if not isinstance(rid, str) or not rid.strip() or rid in ids:
            raise InputValidationError("각 요구에 고유한 식별자를 지정하세요.", field="lines[].id")
        ids.add(rid)
        for key in ("evidence_ref", "next_test"):
            if key in spec and not isinstance(spec[key], str):
                raise InputValidationError("문서 번호 또는 시험 지시 문자열이 필요합니다.", field=key)
        row = _Line(spec)
        _text_input(row, boundary)
        duration = _duration(row)
        if any(ch["id"].startswith("wording_") for ch in row.checks):
            results.append(row.result())
            continue
        if parked:
            evaluate_parked(row, body, limits, duration,
                            evaluate_lv=lambda v: _converter(row, converter, v), dc_bus=_bus, offer_limits=_offer_limits)
        elif boundary == "inverter" and inv is not None:
            _inverter(row, body, inv, project, limits, duration)
        elif drive is None:
            row.check("drive_data", "프로젝트 구동계 자료", "UNKNOWN", detail="공급 부품에 적용할 모델과 정격을 연결하세요.")
        else:
            _mechanical_line(row, boundary, body, drive, limits, reducer, converter, ratings, rejected, duration)
        if catalog_ratings is not None and (boundary != "integrated" or spec.get("mode") == "traction_and_lv"):
            _check_catalogue_ratings(row, catalog_ratings, spec.get("traction", {}) if boundary == "integrated" else spec)
        results.append(row.result())
    source = project.identity(sections)
    source.update(origin=project.origin, provenance={n: copy.deepcopy(project.sections[n].provenance)
                                                    for n in sections if project.has(n)})
    verdict = _status(r["verdict"] for r in results) if results else "INPUT_REQUIRED"
    conf = {k: body.get(k) for k in ("boundary", "design", "inverter", "ratings", "lv_converter", "components", "obc", "pdu")}
    conf.update(section_data=source["sections"], section_sources=source["section_sources"], origin=project.origin)
    counts = {k: sum(r["verdict"] == k for r in results) for k in ("PASS", "FAIL", "UNKNOWN", "INPUT_REQUIRED")}
    return {"customer": body["customer"], "rfq_id": body["rfq_id"], "revision": body["revision"],
            "boundary": boundary, "components": list(body.get("components", [])), "offered_design": name, "design_changes": copy.deepcopy(changed), "verdict": verdict,
            "summary": f"{product} · {len(results)}개 요구 · " + ", ".join(f"{k} {n}" for k, n in counts.items() if n),
            "evidence_level": "model_calculation", "qualification": QUALIFICATION, "source": source,
            "configuration_sha256": content_sha256(conf), "input_sha256": content_sha256(body),
            "implementation": implementation(), "lines": results,
            "commercial_scope": "엔지니어링 RFQ 응답 초안. 견적 가격·거래 조건·실측 합격 및 양산 공급 승인은 별도 합의 대상.",
            "next_actions": list(dict.fromkeys(a for r in results for a in r["next_actions"])) or ["평가할 RFQ 요구 행을 추가하세요."]}
