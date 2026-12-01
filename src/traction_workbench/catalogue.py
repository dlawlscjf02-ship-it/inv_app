"""Absolute supplier part ratings bound to the electrical or mechanical model they describe."""
from __future__ import annotations

import math

from .errors import InputValidationError
from .identity import content_sha256
from .status import Claim, Evidence, EvidenceKind, Reason, Status
from .validation import finite, interval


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


def catalogue_ratings(drive, *, driveline=None, reducer=None):
    """Only catalogue projects carry anchors. Older raw drives retain their declared model scope."""
    if driveline is None:
        anchor, stored = drive.get("catalog_drive_limits_sha256"), drive.get("catalog_drive_limits")
    else:
        anchor, stored = drive.get("catalog_limits_sha256"), driveline.get("catalog_limits")
    if (anchor is None and stored is None and drive.get("catalog_limits_sha256") is None
            and drive.get("catalog_drive_limits_sha256") is None):
        return None
    if not isinstance(stored, dict) or stored.get("schema") != "twb-catalog-limits/1" or content_sha256(stored) != anchor:
        return {"issue": "선택한 부품의 정격 자료가 누락되거나 개정되었습니다. 해당 부품 자료로 제품을 다시 구성하세요."}
    hashes = catalogue_model_hashes(drive, reducer)
    cards = stored.get("cards")
    if not isinstance(cards, dict) or any(not isinstance(cards.get(role), dict) for role in hashes):
        return {"issue": "모터·인버터·감속기의 개정과 정격 카드를 다시 연결하세요."}
    return {"cards": cards, "bound": {
        role: cards[role].get("model_sha256") == model_hash and
        all(isinstance(cards[role].get(k), str) and cards[role][k].strip() for k in ("id", "revision", "source"))
        for role, model_hash in hashes.items()}, "sha256": anchor}


def candidate_ratings(ratings, drive, changes):
    """A changed winding or hardware rating needs a matching new card; source or control tuning keeps the BOM."""
    if not ratings or "issue" in ratings:
        return ratings
    bound = dict(ratings["bound"])
    if ("I_peak_max_A" in changes and changes["I_peak_max_A"] != drive.inverter.current_limit_A_peak):
        bound["inverter"] = False
    if (changes.get("k_turns", 1.) != 1. or changes.get("id_min_A", drive.domain.id_A[0]) < drive.domain.id_A[0]):
        bound["motor"] = False
    return {**ratings, "bound": bound}


def rating_evidence(ratings):
    if "issue" in ratings:
        return ratings
    return {"sha256": ratings["sha256"], "bound": dict(ratings["bound"]),
            "parts": {role: {k: ratings["cards"][role].get(k) for k in ("id", "revision")}
                      for role in ratings["bound"]}}


def rating_checks(ratings, point, *, voltage_tolerance=0.):
    if "issue" in ratings:
        return [dict(id="catalog.binding", label="선택한 조립체의 정격 연결", status="UNKNOWN", actual=None, limit=None,
                     unit="", sense="evidence", detail=ratings["issue"])]
    checks = []
    for key, role, field, metric, label, unit in CATALOG_CAPS:
        bound = ratings["bound"]
        if role not in bound:
            continue
        band = field == "dc_range_V"
        value = point.get(metric)
        if metric in ("motor_speed_rpm", "motor_torque_Nm") and bound.get("gear") is False:
            value = None
        value = None if value is None else finite(metric, value)
        if value is not None and not band:
            value = abs(value)
        limit = ratings["cards"][role].get(field)
        if limit is not None:
            limit = list(interval(field, limit)) if band else finite(field, limit)
            if not band and limit < 0:
                raise InputValidationError("물리량의 허용 범위를 확인하세요.", field=field)
        status, detail = "UNKNOWN", "해당 부품·운전점의 개정, 모델과 정격의 일치 여부를 확인하세요."
        if value is not None and limit is not None and bound[role]:
            slack = min(value-limit[0], limit[1]-value) if band else limit-value
            epsilon = 8 * math.ulp(max(abs(value), *(map(abs, limit) if band else [limit])))
            tol = voltage_tolerance if band else 0.
            if slack >= tol - epsilon:
                status = "PASS"
            elif slack < -tol - epsilon:
                status = "FAIL"
            detail = ("선택한 조립체의 명시 절대 정격과 비교했습니다." if status != "UNKNOWN" else
                      "계산한 단자전압의 수치 허용폭이 정격 경계와 겹칩니다.")
        checks.append(dict(id="catalog."+key, label=label, status=status, actual=value, limit=limit, unit=unit,
                           sense="interval" if band else "upper", detail=detail))
    return checks


def rating_detail(check):
    if check["actual"] is None or check["limit"] is None:
        return check["label"] + " · " + check["detail"]
    return (f"{check['label']} · {check['actual']:.6g} {check['unit']} / {check['limit']} {check['unit']} "
            f"({check['status']}) · {check['detail']}")


def shaft_rating_claim(ratings, speed, torque, terminal, tolerance=0.):
    checks = rating_checks(ratings, {"motor_speed_rpm": speed, "motor_torque_Nm": torque, "dc_terminal_V": terminal},
                           voltage_tolerance=tolerance)
    issue = next((q for status in ("FAIL", "UNKNOWN") for q in checks if q["status"] == status), None)
    detail = rating_detail(issue) if issue else "선택한 모터와 인버터의 명시 정격을 충족합니다."
    status, reasons = (Status.FEASIBLE, ()) if not issue else (
        (Status.INFEASIBLE, (Reason.RATING_NOT_MET,)) if issue["status"] == "FAIL" else
        (Status.UNKNOWN, (Reason.APPLICABILITY_UNCONFIRMED,)))
    return Claim("catalogue_ratings", status, "motor shaft and inverter DC terminal", "selected catalogue parts",
                 reasons=reasons, detail=detail, evidence=(Evidence.make(EvidenceKind.DIRECT_EVALUATION, detail,
                 catalogue=rating_evidence(ratings), checks=checks),))
