"""Independently exercise supplier RFQ claims using public Study and offer entry points.

The reference equations below use three-phase AC definitions, shaft energy balance,
and DC node power balance. They do not import the gearbox, converter or solver helpers.
"""

import argparse
import json
import math
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from traction_workbench.errors import InputValidationError
from traction_workbench.project import Project, builtin_project
from traction_workbench.studies.workbook import Study, runtime

if __package__:
    from .independent_fixture_check import DEFAULT_SPEC_DIR, angle_min_current, drive_params
else:
    from independent_fixture_check import DEFAULT_SPEC_DIR, angle_min_current, drive_params


def close(actual, expected, absolute):
    if not math.isclose(actual, expected, rel_tol=1e-12, abs_tol=absolute):
        raise AssertionError(f"{actual} differs from {expected} by {actual - expected} (allowed {absolute})")


def single(body, **point):
    """Preserve the interfaces; a new test point refers to the structured condition in this verifier."""
    result = deepcopy(body)
    result["lines"] = [{**result["lines"][0], "text": "독립 인수시험에 지정한 포트와 운전점",
                        "evidence_ref": "verification/supplier_acceptance.py", **point}]
    return result


def verdict_for(run_offer, body, project):
    """An invalid or physically incomplete request must not acquire a passing engineering claim."""
    try:
        return run_offer(body, project)["lines"][0]["verdict"]
    except InputValidationError:
        return "INPUT_ERROR"


def ac_checks(project):
    from traction_workbench.studies.supplier_offer import example_offer, run_offer

    body = example_offer("inverter")
    rows = []
    for pf in (0.8, -0.8, 0.0):
        data = single(body, dc_terminal_V=600, line_line_voltage_rms_V=240,
                      phase_current_peak_A=200, signed_power_factor=pf)
        result = run_offer(data, project)
        line = result["lines"][0]
        assert line["verdict"] == "PASS", line
        m = line["metrics"]
        # One phase is V_LL/sqrt(3) RMS, I_phase_peak/sqrt(2) RMS.
        expected_ac = 3 * (240 / math.sqrt(3)) * (200 / math.sqrt(2)) * pf
        close(m["ac_power_W"], expected_ac, 1e-8)
        assert m["inverter_loss_W"] > 0
        close(m["dc_power_W"], expected_ac + m["inverter_loss_W"], 1e-8)
        close(m["dc_current_A"], m["dc_power_W"] / 600, 1e-9)
        assert result["evidence_level"] == "model_calculation"
        rows.append({"signed_power_factor": pf, "reference_ac_W": expected_ac,
                     "computed_ac_W": m["ac_power_W"], "dc_power_W": m["dc_power_W"], "verdict": line["verdict"]})

    # 470 V RMS is above even the ideal 600/sqrt(2) linear SVPWM ceiling.
    too_much_voltage = single(body, dc_terminal_V=600, line_line_voltage_rms_V=470)
    assert verdict_for(run_offer, too_much_voltage, project) == "FAIL"
    missing_peak = single(body, phase_current_rms_A=200)
    del missing_peak["lines"][0]["phase_current_peak_A"]
    ambiguous_units = verdict_for(run_offer, missing_peak, project)
    assert ambiguous_units in ("INPUT_REQUIRED", "UNKNOWN", "INPUT_ERROR")
    missing_module = project.to_dict()
    del missing_module["sections"]["module"]
    no_module = verdict_for(run_offer, body, Project.from_dict(missing_module))
    assert no_module == "UNKNOWN"
    motor_claim = single(body, text="고객 모터축에서 100 N·m 토크까지 보증")
    beyond_port = verdict_for(run_offer, motor_claim, project)
    assert beyond_port in ("INPUT_REQUIRED", "UNKNOWN", "INPUT_ERROR")
    wrong_rms = single(body, text="선간 기본파 240 V RMS, 상전류 550 A RMS 정격, 역률 0.9")
    wrong_dc = single(body, text="DC 단자 300 V, 기본파 300 Hz, 선간 240 V RMS, 상전류 200 A 피크, 역률 0.9")
    rms_verdict, dc_verdict = (verdict_for(run_offer, demand, project) for demand in (wrong_rms, wrong_dc))
    assert rms_verdict in ("INPUT_REQUIRED", "UNKNOWN", "INPUT_ERROR")
    assert dc_verdict in ("INPUT_REQUIRED", "UNKNOWN", "INPUT_ERROR")
    correct_rms = deepcopy(wrong_rms)
    correct_rms["lines"][0]["phase_current_peak_A"] = 550 * math.sqrt(2)
    assert verdict_for(run_offer, correct_rms, project) == "FAIL"
    correct_dc = deepcopy(wrong_dc)
    correct_dc["lines"][0]["dc_terminal_V"] = 300
    assert verdict_for(run_offer, correct_dc, project) == "FAIL"
    return {"points": rows, "requested_ll_rms_V": 470, "ideal_ll_rms_ceiling_V": 600 / math.sqrt(2),
            "voltage_verdict": "FAIL", "ambiguous_current_units": ambiguous_units, "no_module_curves": no_module,
            "motor_torque_demand_at_inverter_only_boundary": beyond_port,
            "customer_550_Arms_in_peak_A": 550 * math.sqrt(2), "inconsistent_rms": rms_verdict,
            "inconsistent_dc_terminal": dc_verdict, "confirmed_550_Arms": "FAIL", "confirmed_300_Vdc": "FAIL"}


def independent_shaft(reducer, speed, torque):
    ratio = reducer["ratio"]
    w_out = speed * 2 * math.pi / 60
    w_motor = ratio * w_out
    out = torque * w_out
    transferred = out / reducer["eta_forward"] if out >= 0 else out * reducer["eta_reverse"]
    c0, c1, c2 = reducer["drag_coeffs"]
    drag_W = (c0 + c1 * abs(w_motor) + c2 * w_motor**2) * abs(w_motor)
    motor = transferred + drag_W
    return {"output_power_W": out, "motor_power_W": motor, "motor_speed_rpm": speed * ratio,
            "motor_torque_Nm": motor / w_motor, "dissipated_W": motor - out}


def axle_checks(project):
    from traction_workbench.studies.supplier_offer import example_offer, run_offer

    base = example_offer("e_axle")
    rows = []
    for speed, torque in ((300, 180), (300, -180), (-300, -180), (-300, 180)):
        body = single(base, dc_terminal_V=600, output_speed_rpm=speed, output_torque_Nm=torque, oil_temp_C=65)
        result = run_offer(body, project)["lines"][0]
        assert result["verdict"] == "PASS", result
        reference = independent_shaft(project.reducer(), speed, torque)
        m = result["metrics"]
        assert reference["dissipated_W"] > 0
        for key in ("motor_speed_rpm", "motor_torque_Nm", "motor_power_W", "output_power_W"):
            # Watt residual on the solved policy torque is bounded to 0.01 W.
            close(m[key], reference[key], .01 if key.endswith("_W") else 1e-6)
        rows.append({"output_speed_rpm": speed, "output_torque_Nm": torque, "verdict": result["verdict"],
                     "calculated_motor_torque_Nm": m["motor_torque_Nm"], "reference": reference})

    overload = single(base, output_speed_rpm=0, output_torque_Nm=100_000)
    zero_speed = verdict_for(run_offer, overload, project)
    assert zero_speed in ("FAIL", "INPUT_REQUIRED", "UNKNOWN", "INPUT_ERROR")
    gearbox_outside_map = single(base, oil_temp_C=200)
    outside = verdict_for(run_offer, gearbox_outside_map, project)
    assert outside in ("UNKNOWN", "INPUT_ERROR")
    wheel = verdict_for(run_offer, single(base, output_port="wheel_ground"), project)
    assert wheel in ("INPUT_REQUIRED", "UNKNOWN", "INPUT_ERROR")
    return {"points": rows, "standstill_100000_Nm": zero_speed, "reducer_outside_oil_map": outside,
            "wheel_ground_claim_without_vehicle": wheel}


def integrated_checks(project):
    from traction_workbench.studies.supplier_offer import example_offer, run_offer

    body = example_offer("integrated")
    known = ["traction_inverter", "motor", "reducer", "hv_lv_dcdc"]
    body["components"] = known
    body["lv_converter"].update(input_range_V=[400, 800], output_range_V=[12, 15],
                                max_output_W=8000, max_output_A=650, efficiency=.9)
    point = {**body["lines"][0]["traction"], "dc_terminal_V": 600, "output_speed_rpm": 300,
             "output_torque_Nm": -180, "oil_temp_C": 65}
    scenario = single(body, mode="traction_and_lv", traction=point, lv_output_V=14, lv_output_W=7000)
    result = run_offer(scenario, project)
    line = result["lines"][0]
    assert line["verdict"] == "PASS", line
    m = line["metrics"]
    from_lv = 7000 / .9
    assert m["traction_dc_power_W"] < 0
    assert m["dc_power_W"] > 0
    # Reuse the independent angle-domain torque solver on the original immutable reference dataset.
    reference_drive = json.loads((DEFAULT_SPEC_DIR / "synthetic_drive.json").read_text(encoding="utf-8"))
    gear = independent_shaft(project.reducer(), 300, -180)
    reference, _feasible_intervals = angle_min_current(
        drive_params(reference_drive), gear["motor_speed_rpm"], gear["motor_torque_Nm"], 600, samples=4097)
    assert reference is not None
    close(m["traction_dc_power_W"], reference["Pdc_W"], .01)
    close(m["lv_input_power_W"], from_lv, 1e-9)
    close(m["dc_power_W"], m["traction_dc_power_W"] + from_lv, .01)
    close(m["dc_current_A"], m["dc_power_W"] / 600, 1e-6)
    # In this quadrant both the axle and the battery supply energy and the LV branch is the useful sink.
    entered = m["dc_power_W"] - gear["output_power_W"]
    close(m["efficiency"], 7000 / entered, 1e-9)
    close(m["loss_W"], entered - 7000, .01)
    # The branch draws energy while the machine returns it. Only their sum reaches the battery.
    doc = project.to_dict()
    doc["sections"]["dc_source"]["data"]["limits"].update(charge_power_max_W=1000, charge_current_max_A=2)
    limited = Project.from_dict(doc)
    with_lv = verdict_for(run_offer, scenario, limited)
    without_lv = verdict_for(run_offer, single(scenario, lv_output_W=0), limited)
    assert (with_lv, without_lv) == ("PASS", "FAIL"), (with_lv, without_lv)
    # Separate legal consumers can still overload the same source in propulsion.
    doc = project.to_dict()
    doc["sections"]["dc_source"]["data"]["limits"]["discharge_power_max_W"] = 10_000
    limited = Project.from_dict(doc)
    together = single(scenario, traction={**point, "output_torque_Nm": 180})
    motoring = run_offer(together, limited)["lines"][0]
    alone = verdict_for(run_offer, single(together, lv_output_W=0), limited)
    assert (alone, motoring["verdict"]) == ("PASS", "FAIL"), (alone, motoring)
    assert 0 < motoring["metrics"]["traction_dc_power_W"] < 10_000
    assert from_lv < 10_000 < motoring["metrics"]["dc_power_W"]
    all_six = deepcopy(scenario)
    all_six["components"] = [*known, "obc", "pdu"]
    extras = run_offer(all_six, project)
    assert extras["verdict"] == "UNKNOWN", extras
    unknown_conversion = deepcopy(scenario)
    del unknown_conversion["lv_converter"]["efficiency"]
    missing = verdict_for(run_offer, unknown_conversion, project)
    assert missing in ("INPUT_REQUIRED", "UNKNOWN", "INPUT_ERROR")
    return {"traction_dc_power_W": m["traction_dc_power_W"], "reference_traction_dc_W": reference["Pdc_W"],
            "lv_output_power_W": 7000,
            "reference_lv_input_W": from_lv, "net_dc_power_W": m["dc_power_W"],
            "useful_output_W": 7000, "all_entering_power_W": entered, "net_efficiency": m["efficiency"],
            "shared_charge_limit_W": 1000, "with_lv": with_lv, "without_lv": without_lv,
            "shared_discharge_limit_W": 10_000, "motoring_traction_W": motoring["metrics"]["traction_dc_power_W"],
            "motoring_combined_W": motoring["metrics"]["dc_power_W"], "motoring_combined_verdict": motoring["verdict"],
            "unqualified_components": all_six["components"][4:], "six_part_verdict": extras["verdict"],
            "missing_converter_efficiency": missing}


def drive_unit_checks(project):
    from traction_workbench.studies.supplier_offer import example_offer, run_offer

    body = single(example_offer("drive_unit"), shaft_speed_rpm=3000, shaft_torque_Nm=50,
                  dc_terminal_V=600, output_port="motor_shaft")
    # An inverter + motor at its shaft can be evaluated without inventing a gearbox.
    doc = project.to_dict()
    del doc["sections"]["driveline"]
    direct = run_offer(body, Project.from_dict(doc))
    line = direct["lines"][0]
    assert line["verdict"] == "PASS", line
    m = line["metrics"]
    close(m["motor_power_W"], 3000 * 2 * math.pi / 60 * 50, .01)
    assert direct["evidence_level"] == "model_calculation" and direct["qualification"]
    axle = run_offer(example_offer("e_axle"), Project.from_dict(doc))
    assert axle["verdict"] == "UNKNOWN"
    del doc["sections"]["thermal"]
    continuous = verdict_for(run_offer, single(body, scope="duration", duration_s="continuous"),
                             Project.from_dict(doc))
    assert continuous in ("INPUT_REQUIRED", "UNKNOWN", "INPUT_ERROR")
    safety_scope = single(body, text="모터축 운전점과 함께 ASIL D, FTTI 4 ms를 보증해야 한다.")
    safety_result = run_offer(safety_scope, project)["lines"][0]
    assert safety_result["verdict"] in ("UNKNOWN", "INPUT_REQUIRED")
    assert any(check["status"] in ("UNKNOWN", "INPUT_REQUIRED") for check in safety_result["checks"])
    return {"motor_shaft_W": m["motor_power_W"], "drive_unit_without_reducer": line["verdict"],
            "e_axle_without_reducer": axle["verdict"], "continuous_claim": continuous,
            "unverified_safety_clause": safety_result["verdict"]}


def charger_checks(project):
    from traction_workbench.studies.charging_offer import parked_example
    from traction_workbench.studies.supplier_offer import run_offer

    body = parked_example()
    # Signs at each boundary: wall to OBC, OBC to common HV bus, bus to battery and LV output.
    battery_V, charge_A, resistance = 400, 10, .1
    lv_out, lv_eta, obc_eta, true_pf = 1400, .875, .935, .95
    bus_V = battery_V + charge_A * resistance
    battery_W = battery_V * charge_A
    contact_W = charge_A**2 * resistance
    lv_in = lv_out / lv_eta
    hv_out = battery_W + contact_W + lv_in
    grid_in = hv_out / obc_eta
    expected = {"battery_charge_power_W": battery_W, "pdu_voltage_drop_V": charge_A * resistance,
                "pdu_loss_W": contact_W, "hv_bus_V": bus_V, "lv_input_power_W": lv_in, "lv_output_power_W": lv_out,
                "lv_converter_loss_W": lv_in - lv_out, "obc_output_power_W": hv_out,
                "obc_output_current_A": hv_out / bus_V, "obc_loss_W": grid_in - hv_out,
                "grid_input_power_W": grid_in, "loss_W": grid_in - battery_W - lv_out,
                "efficiency": (battery_W + lv_out) / grid_in, "power_balance_residual_W": 0.}
    claim = run_offer(body, project)
    assert claim["verdict"] == "PASS" and claim["evidence_level"] == "model_calculation", claim["lines"]
    line = claim["lines"][0]
    m = line["metrics"]
    for key, value in expected.items():
        close(m[key], value, 1e-8)
    current = grid_in / (math.sqrt(3) * 400 * true_pf)
    close(m["grid_line_current_rms_A"], current, 1e-9)

    # The same real power at a single-phase socket draws a different line current.
    one = deepcopy(body)
    point = one["lines"][0]
    point.update(text="정차 단상 충전 포트 독립 인수", evidence_ref="verification/supplier_acceptance.py")
    point["charge"].update(grid_phases=1, grid_voltage_basis="across_input", grid_voltage_rms_V=230,
                           grid_max_line_current_rms_A=32)
    single_line = run_offer(one, project)["lines"][0]
    assert single_line["verdict"] == "PASS", single_line
    close(single_line["metrics"]["grid_line_current_rms_A"], grid_in / (230 * true_pf), 1e-9)
    one["lines"][0]["charge"]["grid_max_line_current_rms_A"] = 16
    facility = verdict_for(run_offer, one, project)
    assert facility == "FAIL"
    overload = deepcopy(body)
    for capability in overload["obc"]["ac_inputs"]:
        capability["max_line_current_rms_A"] = current - 1.
    grid_failure = verdict_for(run_offer, overload, project)
    assert grid_failure == "FAIL", grid_failure
    pdu_open = deepcopy(body)
    pdu_open["pdu"]["charge_allowed"] = False
    path = verdict_for(run_offer, pdu_open, project)
    assert path == "FAIL", path
    unverified = deepcopy(body)
    del unverified["obc"]
    absent = verdict_for(run_offer, unverified, project)
    assert absent in ("UNKNOWN", "INPUT_REQUIRED")
    wrong_boundary = deepcopy(body)
    wrong_boundary["lines"][0]["charge"]["grid_voltage_basis"] = "across_input"
    wrong = verdict_for(run_offer, wrong_boundary, project)
    assert wrong in ("UNKNOWN", "INPUT_REQUIRED", "INPUT_ERROR")
    driving = deepcopy(body)
    driving["lines"][0]["traction"] = {"output_speed_rpm": 1000, "output_torque_Nm": 100}
    simultaneous = verdict_for(run_offer, driving, project)
    assert simultaneous in ("UNKNOWN", "INPUT_REQUIRED")
    # A supplier studying the isolated charging path can preserve that narrower data boundary on disk.
    doc = project.to_dict()
    doc["project"]["purpose"] = "supplier_offer"
    doc["sections"] = {"dc_source": doc["sections"]["dc_source"]}
    scoped_study = Study(Project.from_dict(doc))
    scoped_study.set_task("offer", body)
    charge_only = scoped_study.run("offer")
    with TemporaryDirectory() as tmp:
        study_file = Path(tmp) / "charging-only.twb-study.json"
        scoped_study.save(study_file)
        reopened = Study.load(study_file)
        assert not reopened.project.has("drive") and reopened.run("offer")["id"] == charge_only["id"]
    charge_result = charge_only["result"]
    assert charge_result["verdict"] == "PASS" and set(charge_result["source"]["sections"]) == {"dc_source"}
    return {"mode": "parked_charge", "components": body["components"], "three_phase": line["verdict"],
            "expected": expected, "model": {key: m[key] for key in expected},
            "line_current_3phase_A": m["grid_line_current_rms_A"], "line_current_1phase_A": single_line["metrics"]["grid_line_current_rms_A"],
            "ac_limit_exceeded": grid_failure, "pdu_path_open": path, "no_obc_data": absent,
            "single_phase_16_A_facility": facility, "three_phase_inconsistent_voltage_base": wrong,
            "simultaneous_traction": simultaneous, "charge_only_project_reopened": True}


def revenue_checks():
    from traction_workbench.studies.business_case import example_revenue, revenue_case

    data = example_revenue()
    result = revenue_case(data)
    million = Decimal(1_000_000)
    # Baseline, firm delivery and opportunity ledgers, all in KRW for the same length of period.
    target = Decimal(100) * million * 3
    confirmed = Decimal(160) * million
    pending = Decimal(min(200, 120)) * 1_000_000 + Decimal(min(100, 80)) * 500_000
    expected = {"target_revenue": target, "confirmed_revenue": confirmed, "open_ceiling": pending,
                "conditional_revenue": confirmed + pending, "gap_before_open": target - confirmed,
                "gap_after_open": max(0, target - confirmed - pending)}
    for key, value in expected.items():
        assert Decimal(result[key]) == value, key
    assert result["status"] == "CONDITIONAL_TARGET"
    assert result["opportunities"][0]["units_needed_alone"] == 140
    assert result["opportunities"][0]["within_cap_alone"] is False
    empty = revenue_case({**data, "confirmed": [], "open": []})
    unknown = revenue_case({**data, "confirmed": None})
    assert (empty["status"], Decimal(empty["confirmed_revenue"])) == ("GAP_REMAINS", 0)
    assert unknown["status"] == "UNKNOWN" and unknown["confirmed_revenue"] is None
    return {"status": result["status"], "currency": result["currency"],
            "checked": {key: result[key] for key in expected}, "unknown_ledger": unknown["status"],
            "distinct_open_A_units_required": 140, "open_A_delivery_cap": 120}


def customer_handoff(project):
    from traction_workbench.studies.business_case import example_revenue
    from traction_workbench.studies.offer_review import standalone_customer_html
    from traction_workbench.studies.supplier_offer import example_offer

    private = ("INTERNAL-RFQ-LEDGER-ONLY", "INTERNAL-ENGINEERING-QUESTION-ONLY",
               "INTERNAL-PROJECT-COMMENT-ONLY", "INTERNAL-PO-SOURCE-ONLY")
    body = example_offer("e_axle")
    sales = example_revenue()
    sales["open"][0]["id"] = private[0]
    sales["confirmed"][0]["source"] = private[3]
    body["commercial"] = sales
    doc = project.to_dict()
    doc["project"]["note"] = private[2]
    study = Study(Project.from_dict(doc))
    study.set_task("offer", body, question=private[1])
    run = study.run("offer")
    result = run["result"]
    assert result["commercial"]["status"] == "CONDITIONAL_TARGET"
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "quotation.twb-study.json"
        study.save(path)
        reopened = Study.load(path)
        prev = reopened.latest("offer")
        assert prev["id"] == run["id"] and not reopened.impact(prev)
        reply = standalone_customer_html(reopened, prev)
        assert all(value not in reply for value in private)
        assert body["rfq_id"] in reply and all(line["id"] in reply for line in body["lines"])
        assert result["qualification"] in reply
        assert reopened.run("offer")["id"] == run["id"]
        # Commercial input remains editable in the internal study. Changing the requirement invalidates the issued response.
        modified = deepcopy(body)
        modified["lines"][0]["output_torque_Nm"] += 90
        reopened.set_task("offer", modified)
        assert reopened.impact(prev)
        try:
            standalone_customer_html(reopened, prev)
        except InputValidationError:
            pass
        else:
            raise AssertionError("stale RFQ response was issued")
    return {"run_id": run["id"], "rfq": body["rfq_id"], "checked_lines": [line["id"] for line in body["lines"]],
            "customer_html_bytes": len(reply.encode()), "forbidden_internal_markers_absent": len(private),
            "qualification": result["qualification"], "reopened_same_result": True, "stale_issue_blocked": True}


def verify():
    project = builtin_project()
    return {"environment": runtime(), "scope": "synthetic supplier RFQ acceptance on model calculations",
            "inverter": ac_checks(project), "drive_unit": drive_unit_checks(project),
            "e_axle": axle_checks(project), "integrated": integrated_checks(project),
            "parked_charge": charger_checks(project),
            "private_revenue": revenue_checks(), "customer_handoff": customer_handoff(project)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="write the verified numerical evidence as JSON")
    args = parser.parse_args()
    report = json.dumps(verify(), ensure_ascii=False, indent=2, allow_nan=False)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(report + "\n", encoding="utf-8")
    print(report)
