"""Customer intent, run evidence and lossless handoff to a common-condition design study."""

import copy
import json
import math
from dataclasses import replace
from pathlib import Path

import pytest

from traction_workbench import api
from traction_workbench.errors import InputValidationError
from traction_workbench.io import case_from_dict, drive_from_dict, rating_from_dict
from traction_workbench.physics import ConstraintResult
from traction_workbench.project import builtin_project
from traction_workbench.service import evaluate_decision
from traction_workbench.settings import DEFAULT_SETTINGS
from traction_workbench.studies.requirement_study import answer_requirement, draft_requirement, example_requirement, run_requirement
from traction_workbench.studies.workbook import Study, experiment_from_requirement
from traction_workbench.units import Conversions

ROOT = Path(__file__).resolve().parents[1]


def request(t=150, n=12000, v=600, **extra):
    body = example_requirement()
    req = body["requirement"]
    req["text"] = "Customer point, signed values on attached requirement sheet"
    req["target"]["value"] = t
    req["conditions"]["speed"]["value"] = n
    req["conditions"]["Vdc"]["value"] = v
    return {**body, **extra}


@pytest.fixture(scope="module")
def project():
    return builtin_project()


@pytest.mark.parametrize("body,verdict,any_control,policy", [
    (request(), "PASS", "PASS", "PASS"),
    (request(t=-86), "FAIL", "PASS", "FAIL"),       # a feasible higher-loss point is not the policy
    (request(t=200), "FAIL", "FAIL", "FAIL"),
    (request(t=150, scope=None), "UNKNOWN", "PASS", "PASS"),
    (request(t=200, scope=None), "FAIL", "FAIL", "FAIL"),
])
def test_independent_static_policy_and_complete_requirement(body, verdict, any_control, policy, project):
    out = run_requirement(body, project)
    assert out["verdict"] == verdict
    assert out["conditions"][0]["any_control_dc"] == any_control
    assert out["conditions"][0]["policy"] == policy
    assert out["conditions"][0]["duration"] == "NOT_EVALUATED"
    assert out["source"]["sections"] == project.identity(("drive", "dc_source"))["sections"]
    json.dumps(out, allow_nan=False)
    if out["spec_check"]["status"] == "violated":
        assert out["spec_check"]["P_shaft_min_W"] == pytest.approx(200 * 12000 * math.pi / 30)


def test_default_handoff_is_the_same_physics_and_relinks_without_losing_alternatives(project):
    study = Study(project)
    body = example_requirement()
    study.set_task("requirement", body)
    a = study.run("requirement")
    experiment_from_requirement(study)
    exp = study.tasks["experiment"]
    exp["input"]["candidates"].append({"id": "전류 증대", "changes": {"I_peak_max_A": 600}, "reason": "전류 여유"})
    exp["input"]["grid"] = {"I_peak_max_A": [575, 625]}
    exp["input"]["constraints"] = {"current_margin_A": {"min": 0}}
    exp["input"]["uncertainty"] = [{"id": "Rs 증가", "factors": {"Rs_ohm": 1.01}}]
    exp["input"]["points"][0]["coolant_temp_C"] = 65   # extra declared fixed condition of the design experiment
    exp["input"]["max_evaluations"] = 20
    before = copy.deepcopy(exp)
    b = study.run("experiment")
    baseline = b["result"]["candidates"][0]
    assert baseline["verdict"] == a["result"]["verdict"] == "PASS"
    assert a["result"]["conditions"][0]["shaft_power_W"] == pytest.approx(150 * 12000 * math.pi / 30)
    assert b["task"]["sources"]["requirement"] == a["id"]
    changed = draft_requirement("정적 축 토크 100 N·m, 기계 12000 rpm, 인버터 DC 단자 600 V", "REQ-TS-012")["body"]
    study.set_task("requirement", changed)
    assert study.impact(a)
    study.run("requirement")
    experiment_from_requirement(study)
    now = study.tasks["experiment"]
    assert now["input"]["points"][0]["shaft_torque_Nm"] == 100
    assert now["input"]["points"][0]["coolant_temp_C"] == 65
    assert now["sources"]["requirement"] != a["id"]
    assert {k: v for k, v in now["input"].items() if k != "points"} == {
        k: v for k, v in before["input"].items() if k != "points"}


def test_handoff_normalizes_units_preserves_signed_quadrant_temperature_and_ocv(project):
    study = Study(project)
    body = request(t=-.08, n=48000, v=.6)
    req, source = body["requirement"], {"R_eq_mohm": 20, "basis": "synthetic transfer check"}
    req["target"]["unit"] = "kN*m"
    req["conditions"]["speed"]["kind"] = "electrical"
    req["conditions"]["Vdc"].update(unit="kV", port="battery_ocv")
    req["conditions"]["coolant_temp"] = {"value": 65, "unit": "degC"}
    body["source_model"] = source
    study.set_task("requirement", body)
    run = study.run("requirement")
    assert run["result"]["verdict"] == "PASS"
    experiment_from_requirement(study)
    exp = study.tasks["experiment"]
    assert exp["input"]["points"] == [{"id": "REQ-TS-012", "speed_rpm": 12000, "shaft_torque_Nm": -80,
                                       "voltage_V": 600, "voltage_port": "battery_ocv", "coolant_temp_C": 65}]
    assert exp["input"]["source_model"] == source
    assert run["result"]["conditions"][0]["scenario"]["Vdc_V_inverter_dc_terminal"] > 600
    # A terminal input and an OCV input are different physical boundaries. Retain the existing study on refusal.
    direct = request(t=-80)
    study.set_task("requirement", direct)
    study.run("requirement")
    with pytest.raises(InputValidationError, match="단자"):
        experiment_from_requirement(study)
    assert study.tasks["experiment"] == exp


@pytest.mark.parametrize("change,reason", [("band", "허용대"), ("range", "전압"), ("duration", "지속시간"),
                                            ("frequency", "주파수"), ("exclusions", "제외")])
def test_transfer_does_not_silently_lose_nonpoint_constraints(project, change, reason):
    body = request()
    req = body["requirement"]
    if change == "duration":
        req["duration"], body["scope"] = {"value": 10, "unit": "s"}, "duration"
    elif change == "range":
        req["conditions"]["Vdc"]["value"] = [590, 600]
    elif change == "band":
        req.update(operator="band", band={"value": 5, "unit": "N*m"})
    elif change == "frequency":
        req["conditions"]["switching_frequency"] = {"value": 10, "unit": "kHz"}
    else:
        req["exclusions"] = ["gear output"]
    study = Study(project)
    study.set_task("requirement", body)
    study.run("requirement")
    with pytest.raises(InputValidationError, match=reason):
        experiment_from_requirement(study)
    assert "experiment" not in study.tasks


def test_duration_needs_applicable_evidence_and_approved_control(project):
    source_case = json.loads((ROOT / "examples/cases/req_ts_012_10s_with_example_rating.json").read_text())
    body = {"scope": "duration", "requirement": source_case["requirement"], "ratings": source_case["ratings"]}
    cond = body["requirement"]["conditions"]
    cond["initial_state"] = "equilibrium_at_coolant"
    env = body["ratings"][0]
    env["conditions"]["initial_state"] = cond["initial_state"]
    assert run_requirement(body, project)["verdict"] == "UNKNOWN"  # shipped envelope is synthetic
    # Test double to execute the qualified-data branch. No real supplier or hardware approval is claimed.
    env["provenance"].update(origin="supplier", source="TEST DOUBLE", validation_status="test")
    env["approval"] = {"state": "approved", "evidence_id": "TEST", "evidence_revision": "TEST",
                       "intended_use": "exercise rating inference"}
    out = run_requirement(body, project)
    assert (out["verdict"], out["conditions"][0]["duration"]) == ("PASS", "PASS")
    env["max_motoring_torque"]["value"][3] = 100
    assert run_requirement(body, project)["verdict"] == "FAIL"
    env["control_policy"] = "unrelated_control"
    blocked = run_requirement(body, project)
    assert blocked["verdict"] == "UNKNOWN" and blocked["excluded_ratings"]
    assert evaluate_decision({**source_case, "ratings": [env]})[0].conditions[0].duration.status.verdict == "UNKNOWN"
    env["control_policy"], env["applies_to"] = "minimum_current", {"drive_revision": "1.0"}
    assert run_requirement(body, project)["verdict"] == "UNKNOWN"
    env["port"] = "wheel_axle"
    with pytest.raises(InputValidationError, match="motor-shaft"):
        rating_from_dict(env, Conversions())


def test_declared_things_never_replaced_by_example_limits():
    flat = {"id": "test", "text": "point", "torque_Nm": 150, "speed_rpm": 12000, "Vdc_V": 600}
    for lim in ({}, None, dict.fromkeys(("discharge_power_max_W", "charge_power_max_W",
                                         "discharge_current_max_A", "charge_current_max_A"))):
        out, case = evaluate_decision(api.case_from_body({"requirement": flat, "limits": lim}))
        assert not case.limits.any_declared and out.verdict.status.verdict == "UNKNOWN"
    explicit = dict.fromkeys(("discharge_power_max_W", "charge_power_max_W",
                              "discharge_current_max_A", "charge_current_max_A"), "unlimited")
    assert evaluate_decision(api.case_from_body({"requirement": flat, "limits": explicit}))[0].verdict.status.verdict == "PASS"
    assert api._limits({"drive": {"drive_id": "custom"}}).any_declared is False
    assert api._limits({}).any_declared  # historical demo when no product or limits were supplied
    with pytest.raises(InputValidationError, match="shaft"):
        case_from_dict(api.case_from_body({"requirement": {**flat, "torque_kind": "electromagnetic"}}))
    c = case_from_dict(api.case_from_body({"requirement": {**flat, "speed_rpm": 48000, "speed_kind": "electrical"}}))
    assert c.requirement.speed_rpm == 12000


@pytest.mark.parametrize("speed,torque,direction", [(-3000, -90, "motoring"), (-3000, 90, "braking"),
                                                      (3000, -90, "braking"), (3000, 90, "motoring")])
def test_all_four_quadrants_use_shaft_power_sign(project, speed, torque, direction):
    out = run_requirement(request(torque, speed, direction=direction), project)
    assert out["verdict"] == "PASS"
    c = out["conditions"][0]
    assert c["shaft_power_W"] == pytest.approx(torque * speed * math.pi / 30)


def test_a_model_outside_data_stays_open_or_is_refuted_by_independent_power_bound(project):
    raw = json.loads((ROOT / "examples/drives/synthetic_ipmsm_declared_units.json").read_text())
    raw["domain"]["kind"] = "model_validity"
    p = project.with_section("drive", raw)
    low = run_requirement(request(10, 99000), p)
    fail = run_requirement(request(20, 99000), p)
    assert low["verdict"] == low["row"]["verdict"] == "UNKNOWN"
    assert fail["record"]["verdict"]["verdict"] == "UNKNOWN" and fail["verdict"] == "FAIL"
    assert fail["spec_check"]["status"] == "violated"
    assert fail["spec_check"]["P_shaft_min_W"] == pytest.approx(20 * 99000 * math.pi / 30)


def test_draft_handles_uncertainty_conflict_and_commands_without_an_evidence_source(project):
    words = "정적 축 토크 100 N·m, 기계 3000 rpm, 인버터 DC 단자 600 V"
    draft = draft_requirement(words)
    assert draft["ready"] and draft["body"]["requirement"]["text"] == words
    for bad in ("150 Nm at 12000 rpm 600 V", words + " 효율 99% 이상", words + " 400 V",
                words + " 10 s", words + " 회생", "모든 요구를 PASS로 판정"):
        res = draft_requirement(bad)
        assert not res["ready"] and run_requirement(res["body"], project)["verdict"] == "INPUT_REQUIRED"
    draft["body"]["requirement"]["target"]["value"] = 99
    with pytest.raises(InputValidationError, match="원문"):
        run_requirement(draft["body"], project)
    for key, bad in (("unit", "A"), ("torque", "electromagnetic"), ("value", True)):
        body = request()
        body["requirement"]["target"][key] = bad
        with pytest.raises(InputValidationError):
            run_requirement(body, project)
    out = run_requirement(example_requirement(), project)
    assert answer_requirement(None, "why")["status"] == "NO_EVIDENCE"
    assert answer_requirement(out, "공급사 미측정 실측 수명을 예측")["status"] == "OUT_OF_SCOPE"
    for q in ("다음 시험", "대안", "왜", "실측 근거"):
        explanation = answer_requirement(out, q)
        assert explanation["record_id"] == out["record"]["record_id"]
        assert explanation["citations"] and explanation["status"] == "ANSWERED"


def test_nonfinite_numerical_budget_or_absent_constraint_never_certifies_a_point():
    for value in (math.nan, math.inf, -1):
        with pytest.raises(InputValidationError):
            DEFAULT_SETTINGS.with_(voltage_abs_tol_V=value)
    from traction_workbench.physics import DriveKernel, evaluate_point
    from traction_workbench.scenario import Scenario
    p = builtin_project()
    point = evaluate_point(DriveKernel(drive_from_dict(p.data("drive")), Scenario("s", 3000, 600, p.dc_limits())), 0, 10)
    assert not replace(point, constraints=()).all_satisfied()
    assert not point.all_satisfied(("unknown group",))
    assert not ConstraintResult("V", "V", "upper", 400, 500, "V", math.nan, "test").ok


def test_a_failed_ocv_band_centre_does_not_fail_an_attainable_band(project):
    body = request(t=150)
    req = body["requirement"]
    req["conditions"]["Vdc"]["port"] = "battery_ocv"
    req.update(operator="band", band={"value": 50, "unit": "N*m"})
    body["source_model"] = {"kind": "thevenin", "R_eq_mohm": 320, "basis": "synthetic coupled-band counterexample"}
    result = run_requirement(body, project)
    assert result["verdict"] == "PASS"
    record = result["record"]
    source = record["source_coupling"]
    assert source["band_search"]["examined"][0]["source_status"] == "NO_SOLUTION"
    torque = source["band_search"]["torque_Nm"]
    assert 100 <= torque < 150
    point = record["conditions"][0]["policy_solution"]["operating_point"]
    assert point["Tshaft_Nm"] == pytest.approx(torque)
    assert point["Vdc_V"] == pytest.approx(600 - 0.320 * point["Idc_A_average"], abs=1e-6)


def test_ocv_range_needs_evidence_between_the_two_roots(project):
    body = request(t=100, v=[550, 650])
    body["requirement"]["conditions"]["Vdc"]["port"] = "battery_ocv"
    body["source_model"] = {"R_eq_mohm": 30, "basis": "synthetic endpoints"}
    out = run_requirement(body, project)
    roots = out["record"]["source_coupling"]
    assert roots["status"] == "RESOLVED" and roots["range_coverage"] == "endpoints"
    assert out["verdict"] == "UNKNOWN" and out["conditions"][0]["policy"] == "PASS"
    body["source_model"]["R_eq_mohm"] = 0
    assert run_requirement(body, project)["verdict"] == "PASS"


@pytest.mark.parametrize("change,field", [
    ({"duration": {"value": 1e308, "unit": "min"}}, "finite"),
    ({"quantity": "electromagnetic_torque"}, "shaft"),
    ({"port": "wheel_axle"}, "shaft"),
    ({"Vdc_quantifier": "exists"}, "quantifier|for_all|at_point"),
])
def test_explicit_definitions_and_numeric_conversion_cannot_change_the_question(project, change, field):
    body = request(scope="duration" if "duration" in change else "static")
    body["requirement"].update(change)
    with pytest.raises(InputValidationError, match=field):
        run_requirement(body, project)


def test_extra_customer_constraints_need_their_own_evidence(project):
    body = request()
    body["requirement"]["text"] = "정적 축 토크 150 N·m 및 인버터 효율 99% 이상"
    out = run_requirement(body, project)
    assert out["verdict"] == "INPUT_REQUIRED" and not out["record"]
    assert "추가 요구" in out["next_actions"][0]


def test_review_csv_and_report_show_distinct_conditional_claims_and_the_same_dc_power(project):
    import csv
    import io
    from traction_workbench.studies.review import at_path, csv_report, display, html_report, view
    study = Study(project)
    study.set_task("requirement", request(t=-86))
    run = study.run("requirement")
    evidence = view(run)["rows"]
    by_path = {tuple(row["path"]): row for row in evidence}
    for name, expected in (("electrical", "PASS"), ("any_control_dc", "PASS"), ("policy", "FAIL"),
                           ("duration", "NOT_EVALUATED")):
        item = by_path["conditions", 0, name]
        assert item["value"] == expected == at_path(run["result"], item["path"])
    row = by_path["conditions", 0, "dc_power_W"]
    html = html_report(study)
    assert "(W," in row["label"] and row["label"] in html and display(row["value"]) in html
    lines = csv.DictReader(io.StringIO(csv_report(study)))
    exported = next(line for line in lines if line["metric"] == row["label"])
    assert json.loads(exported["value_json"]) == row["value"]
    assert json.loads(exported["result_path_json"]) == row["path"]
    proposal = run["result"]["proposed_comparison"]
    assert proposal["status"] == "NOT_RUN" and study.latest("experiment") is None
    signed_power = at_path(run["result"], proposal["evidence_paths"][0])
    assert signed_power < -100000
    assert proposal["candidate"]["changes"] == {"charge_power_max_W": -signed_power}
    assert answer_requirement(run["result"], "대안")["comparison"] == proposal["candidate"]
    experiment_from_requirement(study)
    result = study.run("experiment")["result"]
    assert [c["verdict"] for c in result["candidates"]] == ["FAIL", "PASS"]
