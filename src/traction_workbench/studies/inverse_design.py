"""Enumerate component bills of material against one signed set of output-shaft RFQ points."""
from __future__ import annotations

import copy
import itertools
import json
import math

from .. import progress
from ..catalogue import CATALOG_CAPS, catalogue_model_hashes
from ..errors import InputValidationError
from ..analysis.efficiency import boundary_eta
from ..extensions.thermal import feedback_relevant, thermal_duration
from ..identity import content_sha256
from ..io import drive_from_dict
from ..parsers import thermal_model_from_dict
from ..project import Project
from ..scenario import Scenario
from ..settings import DEFAULT_SETTINGS
from ..solvers.policy import PolicyEvaluator
from ..status import Status
from ..validation import finite, integer, interval
from .supplier_offer import OUTPUT_PORT, run_offer

GROUPS = (("motor", "motors"), ("inverter", "inverters"), ("gear", "gears"), ("cooling", "cooling"))
SCOPE = ("명시한 카탈로그 조합과 RFQ의 개별 운전점에 대한 모델 판정. 동시 구동 사이클, "
         "조립 치수·원가·내구 수명과 실물 보증은 각각의 근거가 필요합니다.")
CARD_FIELDS = {
    "motor": {"motor", "domain", "max_speed_rpm", "max_torque_Nm"},
    "inverter": {"electrical", "dc_range_V"},
    "gear": {"reducer", "rated_input_speed_rpm", "rated_output_torque_Nm", "rated_duration_s", "rated_oil_C"},
    "cooling": {"model", "bindings", "gear_heat_path", "coolant_boundary"},
}


def _fields(data, allowed, path):
    if not isinstance(data, dict) or set(data) - set(allowed):
        raise InputValidationError("지원 필드와 객체 형식을 확인하세요.", field=path)


def cooling_binding(motor, inverter, model):
    """Rebind only when the referenced hardware and thermal assembly have supporting evidence."""
    return {"motor_sha256": content_sha256(motor), "inverter_sha256": content_sha256(inverter),
            "thermal_sha256": content_sha256(model)}


def example(project=None):
    """Self-contained, manufactured catalogue. The active project supplies the DC-source constraints."""
    source = "합성 정격 ID-PE-01 rev A · 해석 검산용, 하드웨어 미검증"
    def card(name, **values):
        return {"id": name, "revision": "A", "source": source, **values}

    def point(name, speed, torque, description):
        return {"id": name, "text": description, "scope": "static", "output_port": OUTPUT_PORT,
                "dc_terminal_V": 600, "output_speed_rpm": speed, "output_torque_Nm": torque,
                "oil_temp_C": 65, "coolant_temp_C": 65, "evidence_ref": "DEMO-INVERSE / A"}
    launch = point("LOW", 250, 900, "감속기 출력축 250 rpm에서 900 N·m를 30 s 유지.")
    launch.update(scope="duration", duration_s=30, initial_state="equilibrium_at_coolant")
    offer = {"customer": "합성 구동계 고객", "rfq_id": "DEMO-INVERSE", "revision": "A", "boundary": "e_axle",
             "design": {"name": "카탈로그 조합", "changes": {}},
             "lines": [launch, point("HIGH", 1600, 110, "감속기 출력축 1600 rpm에서 110 N·m."),
                       point("REGEN", 500, -300, "감속기 출력축 500 rpm에서 -300 N·m 회생.")]}

    domain = {"id": {"value": [-500, 0], "unit": "A", "basis": "fundamental_peak"},
              "iq": {"value": [-500, 500], "unit": "A", "basis": "fundamental_peak"},
              "speed": {"value": [-21000, 21000], "unit": "rpm", "kind": "mechanical"},
              "kind": "allowed_operating_limit", "interpretation": "합성 전기 운전 범위. 회전자 기계 정격은 카드에 별도 명시."}
    motors = []
    for name, torque, rpm in (("M140", 140, 15000), ("M90", 90, 12000)):
        motor = {"motor_id": name, "model": "constant_dq", "pole_pairs": 4, "connection": "wye",
                 "psi_pm": {"value": .105, "unit": "Wb", "basis": "phase_peak"},
                 "Rs": {"value": .02, "unit": "ohm", "reference": "per_phase"},
                 "Ld": {"value": .00022, "unit": "H"}, "Lq": {"value": .00022, "unit": "H"},
                 "rotational_loss": {"viscous": {"value": 0, "unit": "Nm/(rad/s)"}, "includes_iron_loss": True,
                                     "basis": "합성 SPMSM 무회전손실 해석 대조"}}
        motors.append(card(name, motor=motor, domain=copy.deepcopy(domain), max_speed_rpm=rpm, max_torque_Nm=torque))
    inverters = []
    for amps in (280, 120):
        inv = {"inverter_id": f"I{amps}", "topology": "single_vsi",
               "current_limit": {"value": amps, "unit": "A", "basis": "fundamental_peak"},
               "voltage_reserve_fraction": .05, "voltage_error": "ideal",
               "loss": {"offset": {"value": 150, "unit": "W"}, "coeff": {"value": .008, "unit": "W/A^2"},
                        "current_basis": "fundamental_peak", "symmetric_motoring_regen": True},
               "switching_frequency": {"value": 10000, "unit": "Hz"}}
        inverters.append(card(f"I{amps}", electrical=inv, dc_range_V=[450, 750]))
    gears = []
    for ratio in (5, 9, 11):
        reducer = {"ratio": ratio, "output_boundary": OUTPUT_PORT, "speed_rpm": [0, 21000], "torque_Nm": [0, 400],
                   "oil_temp_C": [50, 85], "eta_forward": .96, "eta_reverse": .94, "drag_coeffs": [0, 0, 0],
                   "basis": source}
        gears.append(card(f"G{ratio}", reducer=reducer, rated_input_speed_rpm=20000, rated_output_torque_Nm=1500,
                          rated_duration_s="continuous", rated_oil_C=[55, 80]))
    cooling = []
    for name, resistance in (("C30", .03), ("C140", .14)):
        model = {"model_id": name, "revision": "A", "source": source, "origin": "synthetic", "validated": True,
                 "validation_evidence": "합성 1차 RC 해석해 검산 ID-PE-THERM/A. 실측 검증 없음.",
                 "validity": {"coolant_temp_C": [60, 70], "speed_rpm": [-21000, 21000], "torque_Nm": [-210, 210],
                              "Vdc_V": [450, 750]}, "uncertainty_K": 1, "uncertainty_basis": "합성 판정 경계 ±1 K",
                 "nodes": [{"id": "winding", "temperature_of": "winding", "network": "foster", "R_K_per_W": [resistance],
                            "tau_s": [20], "limit_C": 125, "loss_share": {"copper": 1, "rotational": 1}},
                           {"id": "junction", "temperature_of": "junction", "network": "foster", "R_K_per_W": [.04],
                            "tau_s": [4], "limit_C": 145, "loss_share": {"inverter": 1}}]}
        cooling.append(card(name, model=model, gear_heat_path="independent_regulated_oil", coolant_boundary="regulated_at_nodes",
                            bindings=[cooling_binding(m, iv, model) for m in motors for iv in inverters]))
    return {"offer": offer, "catalog": {"origin": "synthetic", "motors": motors, "inverters": inverters,
                                        "gears": gears, "cooling": cooling}}


def _parse(body):
    _fields(body, {"offer", "catalog", "max_combinations"}, "inverse")
    try:
        json.dumps(body, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise InputValidationError("유한한 수치와 JSON 부품 데이터를 사용하세요.", field="inverse") from exc
    offer, catalog = body.get("offer"), body.get("catalog")
    if not isinstance(offer, dict) or offer.get("boundary") != "e_axle":
        raise InputValidationError("역설계에는 감속기 출력축(e_axle) 기준 RFQ가 필요합니다.", field="offer.boundary")
    if not isinstance(offer.get("lines"), list) or not offer["lines"]:
        raise InputValidationError("평가할 출력축 요구 행을 한 개 이상 지정하세요.", field="offer.lines")
    if any(not isinstance(offer.get(k), str) or not offer[k].strip() for k in ("customer", "rfq_id", "revision")):
        raise InputValidationError("고객, RFQ 번호와 개정을 명시하세요.", field="offer")
    ids = set()
    for row in offer["lines"]:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"].strip() or row["id"] in ids:
            raise InputValidationError("각 RFQ 행의 고유 ID를 확인하세요.", field="offer.lines")
        ids.add(row["id"])
    if not isinstance(offer.get("design", {}), dict) or (offer.get("design") or {}).get("changes"):
        raise InputValidationError("카탈로그 부품을 직접 평가합니다. 변경할 정격은 부품 카드에 넣으세요.", field="offer.design")
    _fields(catalog, {"origin", *(plural for _, plural in GROUPS)}, "catalog")
    if catalog.get("origin") not in ("synthetic", "measured", "supplier", "estimated", "fea"):
        raise InputValidationError("카탈로그 자료의 종류를 명시하세요.", field="catalog.origin")
    groups = []
    for singular, plural in GROUPS:
        cards = catalog.get(plural)
        if not isinstance(cards, list) or not cards:
            raise InputValidationError("각 부품 종류에 후보가 한 개 이상 필요합니다.", field=f"catalog.{plural}")
        ids = set()
        for c in cards:
            _fields(c, {"id", "revision", "source", "origin", "qualified", "evidence"} | CARD_FIELDS[singular], f"catalog.{plural}")
            if "qualified" in c and type(c["qualified"]) is not bool:
                raise InputValidationError("부품 검증 여부는 true 또는 false여야 합니다.", field=f"catalog.{plural}.qualified")
            if "origin" in c and c["origin"] not in ("synthetic", "measured", "supplier", "estimated", "fea"):
                raise InputValidationError("부품 자료의 종류를 확인하세요.", field=f"catalog.{plural}.origin")
            key = c.get("id")
            if not isinstance(key, str) or not key.strip() or key in ids:
                raise InputValidationError("부품마다 비어 있지 않은 고유 ID를 지정하세요.", field=f"catalog.{plural}")
            ids.add(key)
        groups.append(cards)
    count = math.prod(map(len, groups))
    limit = integer("max_combinations", body.get("max_combinations", 256), 1)
    if count > limit:
        raise InputValidationError(f"카탈로그에는 {count}개 조합이 있습니다. 모두 계산하려면 평가 예산을 늘리세요.",
                                   field="max_combinations")
    return offer, groups, count


def _id(parts):
    # Escape the slash separator inside user identifiers.
    return " / ".join(p["id"].replace("%", "%25").replace("/", "%2F") for p in parts)


def _recorded(c):
    return all(isinstance(c.get(k), str) and c[k].strip() for k in ("source", "revision"))


def _assemble(offer, project, parts, origin):
    if not isinstance(project, Project):
        raise InputValidationError("공통 DC 전원 한계를 제공하는 프로젝트를 지정하세요.", field="project")
    m, i, g, c = parts
    candidate_id = _id(parts)
    if not (m.get("motor") and m.get("domain") and i.get("electrical") and g.get("reducer")):
        return None
    motor, inv = m["motor"], i["electrical"]
    if not all(isinstance(part, dict) for part in (motor, inv, m["domain"], g["reducer"])):
        raise InputValidationError("선택한 부품 전기 모델 형식을 확인하세요.", field="catalog")
    if motor.get("motor_id") != m["id"] or inv.get("inverter_id") != i["id"]:
        raise InputValidationError("전기 모델의 motor_id/inverter_id와 해당 카탈로그 품번을 일치시키세요.", field="catalog")
    def provenance(card):
        return {"origin": origin, "source": card.get("source") or "미지정", "revision": card.get("revision") or "미지정"}
    prov = provenance(m)
    drive = {"drive_id": f"{m['id']} / {i['id']}", "revision": content_sha256([m, i]),
             "motor": motor, "domain": m["domain"], "inverter": inv,
             "provenance": {**prov, "source": f"{prov['source']} · {i.get('source') or '미지정'}",
                            "validation_status": "카탈로그 조합의 계산 모델"}}
    model_hashes = catalogue_model_hashes(drive, g["reducer"])
    cards = {}
    for role, card in (("motor", m), ("inverter", i), ("gear", g)):
        fields = [field for _, part, field, *_ in CATALOG_CAPS if role == part]
        cards[role] = {k: card.get(k) for k in ("id", "revision", "source", *fields)}
        cards[role]["model_sha256"] = model_hashes[role]
    limits = {"schema": "twb-catalog-limits/1", "cards": cards}
    drive["catalog_limits_sha256"] = content_sha256(limits)
    # A motor-shaft RFQ consumes the drive alone. Retain these two cards at that supply boundary.
    drive["catalog_drive_limits"] = {"schema": limits["schema"], "cards": {role: cards[role] for role in ("motor", "inverter")}}
    drive["catalog_drive_limits_sha256"] = content_sha256(drive["catalog_drive_limits"])
    secs = {"drive": {"data": drive, "provenance": prov},
            "driveline": {"data": {"reducer": g["reducer"], "catalog_limits": limits}, "provenance": provenance(g)},
            "dc_source": {"data": project.data("dc_source"), "provenance": project.sections["dc_source"].provenance}}
    if c.get("model") and not isinstance(c["model"], dict):
        raise InputValidationError("냉각 모델의 노드·근거 객체를 입력하세요.", field="cooling.model")
    if c.get("model") and c["model"].get("nodes"):
        nodes = c["model"]["nodes"]
        if (not isinstance(nodes, list) or any(not isinstance(n, dict) or not isinstance(n.get("id"), str)
                or not n["id"].strip() for n in nodes) or len({n["id"] for n in nodes}) != len(nodes)):
            raise InputValidationError("고유한 이름을 가진 냉각 노드 배열이 필요합니다.", field="cooling.model.nodes")
        for n in nodes:
            flags = n.get("flow_dependent", [])
            if not isinstance(flags, list) or any(type(flag) is not bool for flag in flags):
                raise InputValidationError("유량 의존 여부는 단계별 true/false 배열입니다.", field="flow_dependent")
        if type(c["model"].get("validated", False)) is not bool:
            raise InputValidationError("열 모델 검증 여부는 true 또는 false여야 합니다.", field="cooling.model.validated")
        if c["model"].get("uncertainty_K") is not None:
            finite("cooling.model.uncertainty_K", c["model"]["uncertainty_K"])
        domains = c["model"].get("validity", {})
        if not isinstance(domains, dict):
            raise InputValidationError("열 모델의 물리량별 적용 범위를 입력하세요.", field="cooling.model.validity")
        for key, bounds in domains.items():
            if not isinstance(bounds, list) or any(type(v) not in (float, int) for v in bounds):
                raise InputValidationError("열 모델 적용 구간은 두 유한 수치의 배열입니다.", field=key)
            interval(key, bounds)
        secs["thermal"] = {"data": c["model"], "provenance": provenance(c)}
    # The original controller, module switching curves and torsional ROM have no established applicability here.
    project_origin = origin if origin == project.origin and origin != "fea" else "mixed"
    meta = {"id": candidate_id, "purpose": "supplier_offer", "revision": content_sha256(parts)[:16],
            "title": candidate_id, "origin": project_origin}
    try:
        product = Project.from_dict({"schema": "twb-project/1", "project": meta, "sections": secs})
    except (AttributeError, IndexError) as exc:
        raise InputValidationError(f"{candidate_id}의 부품 모델 내부 객체·배열 형식을 확인하세요.", field="catalog") from exc
    configured = copy.deepcopy(offer)
    configured["design"] = {"name": candidate_id, "changes": {}}
    return configured, product


def _selection(body, candidate_id):
    offer, groups, _ = _parse(body)
    parts = next((p for p in itertools.product(*groups) if _id(p) == candidate_id), None)
    if parts is None:
        raise InputValidationError("이 카탈로그에서 후보를 찾을 수 없습니다.", field="candidate_id")
    return offer, parts


def selected_catalog(body, candidate_id):
    """Keep the selected revision of each part, including thermal bindings and mechanical ratings."""
    _, parts = _selection(body, candidate_id)
    return {"origin": body["catalog"]["origin"],
            **{key: [copy.deepcopy(part)] for (_, key), part in zip(GROUPS, parts)}}


def configuration(body, project, candidate_id):
    offer, parts = _selection(body, candidate_id)
    assembly = _assemble(offer, project, parts, body["catalog"]["origin"])
    if assembly is None or not assembly[1].has("thermal"):
        raise InputValidationError("부품 모델을 보완한 뒤 조합을 인계하세요.", field="candidate_id")
    return assembly


def _state(checks):
    states = {c["status"] for c in checks}
    return "FAIL" if "FAIL" in states else "PASS" if states == {"PASS"} else "UNKNOWN"


def _check(key, label, status, detail, *, actual=None, limit=None, unit="", margin=None):
    return {"id": key, "label": label, "status": status, "actual": actual, "limit": limit,
            "unit": unit, "margin": margin, "detail": detail}


def _rated(key, label, actual, limit, unit, card, *, domain=False, numerical_tolerance=0.):
    if actual is not None:
        actual = finite(key, actual)
    if limit is not None:
        if isinstance(limit, list):
            limit = list(interval(key, limit))
        else:
            limit = finite(key, limit)
            if limit < 0:
                raise InputValidationError("정격은 음수가 될 수 없습니다.", field=key)
    if actual is None or limit is None or not _recorded(card):
        return _check(key, label, "UNKNOWN", "정격과 적용값, 품번의 개정·출처를 확인하세요.",
                      actual=actual, limit=limit, unit=unit)
    if isinstance(limit, list):
        margin = min(actual-limit[0], limit[1]-actual)
        scale = max(abs(actual), *map(abs, limit))
    else:
        margin, scale = limit-actual, max(abs(actual), abs(limit))
    if abs(margin) <= max(numerical_tolerance, 8 * math.ulp(scale)):
        margin = 0.
    status = "PASS" if margin >= 0 else "UNKNOWN" if domain else "FAIL"
    detail = "제시한 자료의 검증 범위 밖입니다. 해당 운전조건의 정격을 확인하세요." if status == "UNKNOWN" else card["source"]
    return _check(key, label, status, detail,
                  actual=actual, limit=limit, unit=unit, margin=margin)


def _offer_check(c):
    value, limit, sense = c["actual"], c["limit"], c["sense"]
    margin = None
    if type(value) in (float, int):
        if type(limit) in (float, int) and sense in ("upper", "lower"):
            margin = limit-value if sense == "upper" else value-limit
        elif isinstance(limit, list) and len(limit) == 2 and sense == "interval":
            margin = min(value-limit[0], limit[1]-value)
    key = c["id"].removeprefix("catalog.") if c["id"].startswith("catalog.") else "rfq." + c["id"]
    return _check(key, c["label"], c["status"], c["detail"], actual=value, limit=limit,
                  unit=c["unit"], margin=margin)


def _static_offer(offer):
    # Only the duration subquestion changes. Original wording, open clauses and any rating rejections
    # are assessed separately on the untouched RFQ before admitting thermal replacement evidence.
    static = copy.deepcopy(offer)
    for p in static["lines"]:
        if p.get("scope") == "duration":
            p.update(scope="static", text="같은 구조화 운전점의 정적 전기 성능 검산")
            p.pop("duration_s", None)
    return static


def thermal_assembly_checks(parts, duration, oil_C):
    """Catalogue assembly, hold, oil and regulated coolant evidence shared with repeated-duty studies."""
    motor, inverter, gear, cooling = parts
    seconds = math.inf if duration == "continuous" else None if duration is None else finite("duration_s", duration)
    checks = []
    gear_duration = gear.get("rated_duration_s")
    if gear_duration == "continuous":
        gear_state = "PASS" if _recorded(gear) else "UNKNOWN"
    elif gear_duration is None:
        gear_state = "UNKNOWN"
    else:
        rated = finite("rated_duration_s", gear_duration)
        if rated <= 0:
            raise InputValidationError("유지 정격은 양의 시간이어야 합니다.", field="rated_duration_s")
        # A shorter demonstrated hold is not proof of failure at the requested duration.
        gear_state = "PASS" if seconds is not None and rated >= seconds and _recorded(gear) else "UNKNOWN"
    checks.append(_check("gear.hold", "감속기 출력축 유지 정격", gear_state if seconds is not None else "UNKNOWN",
                         "선택한 감속기의 명시 출력 토크·입력 속도·유온 범위에 적용하는 유지 정격",
                         actual=duration, limit=gear_duration, unit="s"))
    checks.append(_rated("gear.oil_rating", "지속 정격의 유온 적용 범위", oil_C, gear.get("rated_oil_C"),
                         "°C", gear, domain=True))
    gear_oil = cooling.get("gear_heat_path") == "independent_regulated_oil" and _recorded(cooling)
    checks.append(_check("cooling.gear_heat", "감속기 발열 경계", "PASS" if gear_oil else "UNKNOWN",
                         "지정한 유온을 유지하는 별도 유로로 감속기 손실을 방열합니다." if gear_oil else
                         "독립 유로 또는 감속기 발열을 포함한 공용 냉각 회로의 검증이 필요합니다."))
    model = cooling.get("model")
    if (not model or not model.get("nodes") or not all(_recorded(c) for c in parts)
            or cooling_binding(motor, inverter, model) not in (cooling.get("bindings") or [])):
        checks.append(_check("cooling.binding", "냉각 모델의 부품 조합 적용", "UNKNOWN",
                             "해당 모터·인버터·냉각 모델 개정 조합의 열시험 또는 모델 검증 근거가 필요합니다."))
        return checks, None
    if (not all(isinstance(model.get(k), str) and model[k].strip()
                for k in ("model_id", "revision", "source", "origin", "validation_evidence", "uncertainty_basis"))
            or model.get("uncertainty_K") is None):
        checks.append(_check("cooling.qualification", "열 모델 검증과 온도 오차", "UNKNOWN",
                             "열 모델의 식별·개정·출처, 검증 근거와 온도 불확실성(K)을 명시하세요."))
        return checks, None
    boundary = cooling.get("coolant_boundary")
    loop = model.get("coolant")
    valid_boundary = (boundary == "regulated_at_nodes" and not loop or
                      boundary == "modelled_flow_loop" and loop and all(n.get("station") for n in model["nodes"]))
    flow_supported = all(not any(n.get("flow_dependent") or ()) or loop and n.get("flow_ref_L_per_min")
                         for n in model["nodes"])
    if not valid_boundary or not flow_supported:
        checks.append(_check("cooling.reference", "냉각수 온도·유량 경계", "UNKNOWN",
                             "각 노드의 냉각수 온도 유지 근거 또는 유량과 부품 위치를 연결한 냉각 회로가 필요합니다."))
        return checks, None
    checks.append(_check("cooling.reference", "냉각수 온도·유량 경계", "PASS",
                         "각 노드의 냉각수 온도를 입력값으로 유지합니다." if not loop else
                         "유량·앞단 부품 발열에 따른 각 냉각 회로 위치의 유체 온도를 계산합니다."))
    return checks, model


def _peak_hold_power(drive, scenario, model, answer, metrics, temperatures, continuous):
    """Interval containing the worst DC input power over a hold, including peak-temperature uncertainty."""
    if answer["claim"]["status"] == "UNKNOWN" or answer.get("qualification_problems"):
        return None
    cold = metrics.get("dc_power_W")
    if cold is None:
        return None
    if not feedback_relevant(drive, model):
        return [cold, cold]
    motor = drive.motor
    flux = motor.flux
    peak = temperatures.get("winding_peak_C")
    if (drive.inverter.loss is None or motor.rs_temperature is None or motor.psi_temperature is not None
            or getattr(flux, "kind", None) != "constant_dq" or flux.Ld_H != flux.Lq_H or peak is None):
        return None
    if continuous and motor.rs_temperature.coeff_per_K != 0.:
        winding = next((n for n in model.nodes if n.represents == "winding"), None)
        # A continuous result supplies the steady temperature. For an isolated single RC the
        # scalar constant-command winding trajectory approaches that value monotonically.
        if model.coolant is not None or winding is None or len(winding.network.tau_s) != 1:
            return None
    # Under a fixed magnet flux and pure-q minimum-current policy the nonsalient motor needs the
    # same iq for the whole hold. Rs(T) and DC power are affine, and the command-voltage norm is
    # convex in Rs. Feasible endpoints therefore cover the intervening winding temperatures.
    resolution = (answer.get("coupled", {}).get("resolution_check") or {})
    if resolution.get("stable") is not True:
        return None
    error = model.uncertainty_K + (resolution.get("cycle_peak_change_K") or 0.)
    start = scenario.coolant_temp_C
    ends = (max(start, peak - error), max(start, peak + error))
    powers = []
    for temp in (start, *ends):
        if not motor.rs_temperature.valid_C[0] <= temp <= motor.rs_temperature.valid_C[1]:
            return None
        solution = PolicyEvaluator(drive, scenario.with_(winding_temp_C=temp)).solve(metrics["motor_torque_Nm"])
        p = solution.point
        if (p is None or solution.policy_claim.status is not Status.FEASIBLE or p.Pdc_W is None
                or abs(p.id_A) > DEFAULT_SETTINGS.current_abs_tol_A):
            return None
        powers.append(p.Pdc_W)
    return [max(powers[0], min(powers[1:])), max(powers)]


def _hold_port_checks(rfq, drive, scenario, model, answer, static, thermal_metrics):
    criteria = (("max_loss_W", "loss", "유지 중 포트 간 최대 손실", "W"),
                ("min_efficiency", "efficiency", "유지 중 포트 간 최소 효율", "1"))
    required = [item for item in criteria if rfq.get(item[0]) is not None]
    if not required:
        return []
    bounds = _peak_hold_power(drive, scenario, model, answer, static, thermal_metrics,
                              rfq.get("duration_s") == "continuous")
    if bounds is not None:
        thermal_metrics["hold_peak_dc_power_interval_W"] = bounds
    shaft = static.get("output_power_W")
    checks = []
    for field, key, label, unit in required:
        limit, margin, actual, state = rfq[field], None, None, "UNKNOWN"
        reason = "유지시간 전체에서 손실과 효율의 극값을 결정할 온도별 운전점 근거가 필요합니다."
        if bounds and shaft is not None:
            values = ([p - shaft for p in bounds] if key == "loss" else
                      [boundary_eta(p, shaft, DEFAULT_SETTINGS.power_zero_tol_W)["eta"] for p in bounds])
            if None not in values:
                low, high = sorted(values)
                thermal_metrics["hold_" + key + "_interval" + ("_W" if key == "loss" else "")] = [low, high]
                if key == "loss":
                    state = "PASS" if high <= limit else "FAIL" if low > limit else "UNKNOWN"
                    actual = low if state == "FAIL" else high
                    margin = limit - actual
                else:
                    state = "PASS" if low >= limit else "FAIL" if high < limit else "UNKNOWN"
                    actual = high if state == "FAIL" else low
                    margin = actual - limit
                reason = f"유지시간 극값의 범위 [{low:.8g}, {high:.8g}] {unit}. 열모델·시간 분해능 오차를 반영했습니다."
        checks.append(_check("hold." + key, label, state, reason, actual=actual, limit=limit, unit=unit, margin=margin))
    return checks


def _thermal(point, line, product, parts):
    duration = point.get("duration_s")
    checks, model = thermal_assembly_checks(parts, duration, point.get("oil_temp_C"))
    metrics = {}
    if model is None:
        return checks, metrics
    seconds = math.inf if duration == "continuous" else None if duration is None else finite("duration_s", duration)
    if (seconds is None or not point.get("initial_state") or point.get("coolant_temp_C") is None
            or line["metrics"].get("witness_motor_torque_Nm") is None):
        checks.append(_check("cooling.hold", "구동계 유지시간", "UNKNOWN",
                             "지속시간·냉각수·초기 열상태와 정적 전기 운전점이 필요합니다."))
        return checks, metrics
    if point["initial_state"] in ("cold", "ambient", "equilibrium_at_coolant", "coolant_equilibrium") and any(
            point.get(k) is not None and float(point[k]) != float(point["coolant_temp_C"])
            for k in ("winding_temp_C", "magnet_temp_C")):
        checks.append(_check("cooling.start", "초기 열상태 일치", "UNKNOWN",
                             "냉각수 평형 시작과 지정한 권선·자석 온도가 일치하는지 확인하세요."))
        return checks, metrics
    drive = drive_from_dict(product.data("drive"))
    model = thermal_model_from_dict(model, point["coolant_temp_C"])
    conditions = set(dict(model.validity))
    roles = {n.represents for n in model.nodes}
    magnet_planes = {p.magnet_temp_C for p in getattr(drive.motor.flux, "planes", ()) if p.magnet_temp_C is not None}
    magnet_feedback = drive.motor.psi_temperature is not None or len(magnet_planes) > 1
    if (not {"coolant_temp_C", "speed_rpm", "torque_Nm", "Vdc_V"} <= conditions or not {"winding", "junction"} <= roles
            or magnet_feedback and "magnet" not in roles):
        checks.append(_check("cooling.domain", "열 모델 적용 조건", "UNKNOWN",
                             "권선·접합부 온도와 냉각수·속도·토크·DC 전압의 적용 영역을 명시하세요."))
        return checks, metrics
    sc = Scenario(point["id"], line["metrics"]["motor_speed_rpm"], point["dc_terminal_V"], product.dc_limits(),
                  winding_temp_C=point.get("winding_temp_C"), magnet_temp_C=point.get("magnet_temp_C"),
                  coolant_temp_C=point["coolant_temp_C"], initial_state=point["initial_state"],
                  switching_frequency_Hz=drive.inverter.switching_frequency_context_Hz)
    answer = thermal_duration(drive, sc, model, line["metrics"]["motor_torque_Nm"], seconds)
    claim = answer["claim"]
    status = {"FEASIBLE": "PASS", "INFEASIBLE": "FAIL"}.get(claim["status"], "UNKNOWN")
    checks.append(_check("cooling.hold", "구동계 유지시간", status, claim["detail"], actual=duration, unit="s"))
    uncertainty = model.uncertainty_K
    roles = {node.node_id: node.represents for node in model.nodes}
    for node in answer["nodes"]:
        t, limit = node["temperature_at_duration_C"], node["limit_C"]
        margin = None if t is None else limit - t
        resolved = status != "UNKNOWN" and not answer.get("qualification_problems") and margin is not None
        st = ("PASS" if margin >= uncertainty and margin >= 0 else
              "FAIL" if margin < 0 and -margin >= uncertainty else "UNKNOWN") if resolved else "UNKNOWN"
        role = roles[node["node"]]
        label = {"winding": "권선", "junction": "반도체 접합부", "magnet": "자석"}.get(role, node["node"])
        checks.append(_check("temperature." + node["node"], label + " 최고온도", st,
                             f"{model.model_id} rev {model.revision} · 온도 불확실성 ±{uncertainty:g} K",
                             actual=t, limit=limit, unit="°C", margin=margin))
        if role:
            metrics[role + "_peak_C"] = t
    checks.extend(_hold_port_checks(point, drive, sc, model, answer, line["metrics"], metrics))
    return checks, metrics


def _line(point, original, static, product, parts):
    motor, inverter, gear, cooling = parts
    identifiers = {"line_id": point["id"], "duration_s": point.get("duration_s"),
                   "source": point.get("evidence_ref"), "text": point.get("text")}
    if any(c["id"].startswith("wording_") and c["status"] == "INPUT_REQUIRED" for c in original["checks"]):
        checks = [_offer_check(c) for c in original["checks"]]
        return {**identifiers, "status": _state(checks), "metrics": original["metrics"], "checks": checks,
                "static_record_sha256": None}
    metrics = dict(static["metrics"])
    checks = [_offer_check(c) for c in static["checks"]]
    held = point.get("scope") == "duration"
    if held:
        for check in checks:
            if check["id"] in ("rfq.loss", "rfq.efficiency"):
                check["label"] = "초기 정적 운전점 · " + check["label"]
        for c in original["checks"]:
            # The auxiliary static question uses derived text. Keep the actual buyer wording and every
            # explicit rejection found in the original hold. Only duration-specific unknowns get new evidence.
            if c["id"].startswith("catalog."):
                continue  # Same independently projected part limits as in the static solve.
            if c["status"] == "FAIL" or (c["status"] not in ("PASS",) and c["id"] not in
                                         ("drive", "drive_duration", "axle_duration")):
                checks.append({**_offer_check(c), "id": "original." + c["id"]})
    if not all(_recorded(card) for card in parts[:3]):
        for c in checks:
            if c["id"].startswith(("rfq.", "original.")) and c["status"] in ("PASS", "FAIL"):
                c.update(status="UNKNOWN", detail="계산에 사용한 부품 모델의 출처 또는 개정이 누락됐습니다.")
    for (typ, _), card in zip(GROUPS, parts):
        if not _recorded(card):
            checks.append(_check("source." + typ, typ + " 부품의 개정·출처", "UNKNOWN", "부품 출처를 보완하세요."))
    if not held and not product.has("thermal"):
        checks.append(_check("cooling.model", "냉각계 부품 구성", "UNKNOWN", "선택한 조립체의 냉각 모델을 입력하세요."))
    drive = drive_from_dict(product.data("drive"))
    peak = metrics.get("witness_current_peak_A") if all(_recorded(card) for card in parts[:3]) else None
    imax = drive.inverter.current_limit_A_peak
    current_tol = max(DEFAULT_SETTINGS.current_abs_tol_A, DEFAULT_SETTINGS.constraint_rel_tol * imax)
    if peak is not None:
        checks.append(_rated("inverter.current", "인버터 기본파 상 피크 전류", peak, imax, "A peak", inverter,
                             numerical_tolerance=current_tol))
    record = (static.get("evidence", {}).get("drive_record") or {})
    conditions = record.get("conditions", [])
    if len(conditions) == 1:
        solved = conditions[0].get("policy_solution") or {}
        if all(_recorded(card) for card in parts[:3]):
            for screen in solved.get("necessary_condition_screens", []):
                values = screen.get("values") or {}
                if screen["name"] == "d_axis_voltage_exceeds_budget" and screen["applicable"]:
                    bound = values["iq_min_A"]
                    metrics["iq_lower_bound_A"] = bound
                    if bound > imax + current_tol and peak is None:
                        checks.append(_rated("inverter.current_lower_bound", "필요 상 피크 전류의 해석 하한",
                                             bound, drive.inverter.current_limit_A_peak, "A peak", inverter))
                    if screen["violated"]:
                        checks.append(_rated("inverter.voltage_lower_bound", "필요 명령전압의 d축 하한",
                                             values["abs_vd_lower_bound_V"], values["voltage_budget_V"], "V", inverter))
        p = solved.get("point") or solved.get("operating_point") or {}
        if p and metrics.get("witness_output_torque_Nm") is not None:
            for key in ("id_A_peak", "iq_A_peak", "Pcu_W", "Prot_W", "Pinv_W", "v_command_peak_V", "v_phase_peak_V"):
                if p.get(key) is not None:
                    metrics[key] = p[key]
            budget = p.get("voltage", {}).get("command_budget_V_peak")
            if budget is not None and peak is not None:
                tol = max(DEFAULT_SETTINGS.voltage_abs_tol_V, DEFAULT_SETTINGS.constraint_rel_tol * budget)
                checks.append(_rated("inverter.command_voltage", "예비를 반영한 명령 상전압 피크", p.get("v_command_peak_V"),
                                     budget, "V peak", inverter, numerical_tolerance=tol))
    if held:
        thermal_checks, temperatures = _thermal(point, static, product, parts)
        checks.extend(thermal_checks)
        metrics.update(temperatures)
    return {**identifiers, "status": _state(checks), "metrics": metrics, "checks": checks,
            "static_record_sha256": record.get("input_sha256")}


def _nearest(rows):
    best = {}
    for row in rows:
        for c in row["checks"]:
            if c["status"] != "FAIL" or c["margin"] is None or c["margin"] >= 0:
                continue
            unit = "K" if c["unit"] == "°C" else c["unit"]
            key = (row["line_id"], c["id"], unit)
            entry = {"candidate_id": row["candidate_id"], "line_id": row["line_id"], "check_id": c["id"],
                     "shortfall": -c["margin"], "unit": unit, "actual": c["actual"], "limit": c["limit"]}
            group = best.setdefault(key, [])
            if not group or entry["shortfall"] < group[0]["shortfall"]:
                best[key] = [entry]
            elif entry["shortfall"] == group[0]["shortfall"]:
                group.append(entry)
    return [entry for key in sorted(best) for entry in best[key]]


def _prove_static_version(record, proof):
    from ..decision import sha256_of
    if record:
        # Reconstruct the archived W1 fingerprint from all inputs. Only the version tag may differ.
        snapshot, digest = record["input_snapshot"], record["input_sha256"]
        if digest not in proof["digests"] and digest == sha256_of(snapshot):
            proof["digests"][digest] = sha256_of({**snapshot, "software_version": proof["archived_version"]})


def evaluate(body, project, *, version_proof=None):
    """Test every catalogue combination on every RFQ point. No weighted sum of unlike engineering quantities."""
    offer, groups, count = _parse(body)
    candidates, rows = [], []
    with progress.span(count, "카탈로그 조합 평가") as job:
        for parts in itertools.product(*groups):
            candidate_id = _id(parts)
            job.step(candidate_id)
            assembly = _assemble(offer, project, parts, body["catalog"]["origin"])
            points = []
            if assembly is None:
                for p in offer["lines"]:
                    check = _check("assembly", "부품 모델", "UNKNOWN", "모터/dq 영역, 인버터 전기 모델, 감속기 자료가 필요합니다.")
                    points.append({"line_id": p["id"], "text": p.get("text"), "duration_s": p.get("duration_s"),
                                   "source": p.get("evidence_ref"), "status": "UNKNOWN", "metrics": {}, "checks": [check],
                                   "static_record_sha256": None})
            else:
                configured, product = assembly
                complete = run_offer(configured, product)
                projected = (run_offer(_static_offer(configured), product)
                             if any(p.get("scope") == "duration" for p in offer["lines"]) else complete)
                for p, a, b in zip(offer["lines"], complete["lines"], projected["lines"]):
                    points.append(_line(p, a, b, product, parts))
                    if version_proof is not None:
                        _prove_static_version(b.get("evidence", {}).get("drive_record"), version_proof)
            for point in points:
                point["candidate_id"] = candidate_id
            rows.extend(points)
            status = _state(points)
            issues = [(p["line_id"], c) for p in points for c in p["checks"]
                      if c["status"] == status or status == "UNKNOWN" and c["status"] == "INPUT_REQUIRED"]
            reason = "모든 요구 운전점의 명시한 제약을 충족합니다."
            if issues and status != "PASS":
                line_id, issue = next(((name, c) for name, c in issues if c["margin"] is not None), issues[0])
                detail = issue["detail"] or issue["status"]
                if issue["margin"] is not None:
                    detail = f"{issue['actual']:.6g} {issue['unit']} · 정격 {issue['limit']} {issue['unit']}"
                reason = f"{line_id} · {issue['label']} · {detail}"
            active = [{"line_id": p["line_id"], **{k: c[k] for k in ("id", "label", "actual", "limit", "unit")}}
                      for p in points for c in p["checks"] if c.get("margin") == 0. and c["status"] == "PASS"]
            candidates.append({"id": candidate_id, "components": {k: c["id"] for (k, _), c in zip(GROUPS, parts)},
                               "component_sha256": {k: content_sha256(c) for (k, _), c in zip(GROUPS, parts)},
                               "status": status, "reason": reason, "points": points, "active_limits": active})
    feasible = [c["id"] for c in candidates if c["status"] == "PASS"]
    unknown = sum(c["status"] == "UNKNOWN" for c in candidates)
    status = "PASS" if feasible else "UNKNOWN" if unknown else "FAIL"
    summary = f"카탈로그 {count}개 조합 · 모든 요구 충족 {len(feasible)}개 · 위반 {count-len(feasible)-unknown}개 · 미확정 {unknown}개"
    action = ("충족 조합의 공급축 토크와 냉각 여유를 확인하고 벤치 인수시험 대상을 정하세요." if feasible else
              "미확정 부품의 정격 출처와 열시험 적용 조건을 보완하세요." if unknown else
              "같은 요구·같은 제약에서 가장 작은 부족량을 확인하고 해당 부품을 변경해 재평가하세요.")
    return {"status": status, "summary": summary, "next_action": action, "scope": SCOPE, "rfq_id": offer["rfq_id"],
            "revision": offer["revision"], "rfq_sha256": content_sha256(offer), "catalog_sha256": content_sha256(body["catalog"]),
            "catalog_origin": body["catalog"]["origin"], "candidates": candidates,
            "feasible": feasible, "nearest": _nearest(rows), "rows": rows, "combination_count": count,
            "nearest_scope": "각 RFQ 행·제약·단위 안에서 가장 작은 개별 부족량. 다른 제약 또는 미확정 항목도 함께 검토해야 합니다."}
