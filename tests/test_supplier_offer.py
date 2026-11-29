"""Physical delivery, customer wording, qualification and actual configuration of one supplier offer."""
import copy
import json
import math
from pathlib import Path

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.io import drive_from_dict
from traction_workbench.project import Project, builtin_project
from traction_workbench.studies.supplier_offer import BOUNDARIES, example_offer, offer_sections, run_offer

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def project():
    return builtin_project()


def request(boundary, **changes):
    body = example_offer(boundary)
    body["lines"][0].update(text="첨부 요구서의 명시한 동시 운전점을 확인한다.", **changes)
    return body


def checks(result):
    return {c["id"]: c for c in result["lines"][0]["checks"]}


@pytest.mark.parametrize("boundary", BOUNDARIES)
def test_examples_preserve_port_evidence_and_are_deterministic(project, boundary):
    body = example_offer(boundary)
    snapshot = copy.deepcopy(body)
    result = run_offer(body, project)
    row = result["lines"][0]
    assert result["verdict"] == row["verdict"] == "PASS"
    assert row["text"] == body["lines"][0]["text"] and row["interfaces"]
    assert result["evidence_level"] == "model_calculation" and "실측" in row["qualification"]
    assert result["source"]["sections"] == project.identity(offer_sections(body))["sections"]
    assert body == snapshot and result == run_offer(body, project)
    json.dumps(result, allow_nan=False)
    if boundary != "inverter":
        record = row["evidence"]["drive_record"]
        assert record["requirement"]["target_Nm"] == row["metrics"]["motor_torque_Nm"]
        assert record["record_id"] == row["evidence"]["drive_judgment"]["record_id"]
        assert record["input_sha256"] and record["implementation"]
    else:
        assert not any("torque_Nm" in key for key in row["metrics"])
        assert row["metrics"]["external_driver_power_W"] == project.data("module")["driver_aux_W"]


@pytest.mark.parametrize(("text", "status", "key"), [
    ("단품 인버터가 모터축 100 N·m를 보장한다.", "UNKNOWN", "supply_port"),
    ("선간 기본파 240 V RMS, 상전류 550 Arms, 역률 0.9", "INPUT_REQUIRED", "wording_phase_current_peak_A"),
    ("DC 단자 300 V, 선간 240 V RMS, 상전류 200 A 피크", "INPUT_REQUIRED", "wording_dc_terminal_V"),
    ("선간 240 V RMS, 기본파 200 Hz", "INPUT_REQUIRED", "wording_electrical_frequency_Hz"),
    ("역률 -0.90", "INPUT_REQUIRED", "wording_signed_power_factor"),
    ("계산 점과 함께 ASIL D 및 FTTI 4 ms, EMC를 보장한다.", "UNKNOWN", "open_clauses"),
    ("권선 또는 모터 온도와 무관하게 연속 출력에 사용한다.", "UNKNOWN", "open_clauses"),
    ("배터리 개방전압에 따라 선간 출력을 공급한다.", "UNKNOWN", "supply_dc"),
    ("불평형 상전류로 구동한다.", "UNKNOWN", "open_clauses"),
])
def test_raw_promises_cannot_be_discharged_by_a_different_structured_point(project, text, status, key):
    body = example_offer("inverter")
    body["lines"][0]["text"] = text
    result = run_offer(body, project)
    assert result["verdict"] == status and checks(result)[key]["status"] == status
    if key == "open_clauses" and "FTTI" in text:
        assert all(token in checks(result)[key]["detail"] for token in ("ASIL", "FTTI", "EMC"))


@pytest.mark.parametrize(("text", "key"), [
    ("LV 14 V, 2.0 kW 동시 공급", "wording_lv_output_W"),
    ("유온 180 °C에서 운전", "wording_oil_temp_C"),
    ("1,200 rpm에서 지정한 출력", "wording_output_speed_rpm"),
    ("출력축 -900 N·m", "wording_output_torque_Nm"),
])
def test_common_and_converter_inputs_are_cross_checked_at_their_own_ports(project, text, key):
    body = example_offer("integrated")
    body["lines"][0]["text"] = text
    r = run_offer(body, project)
    assert checks(r)[key]["status"] == r["verdict"] == "INPUT_REQUIRED"


def test_hard_bounds_survive_missing_data_but_losses_cannot_extrapolate(project):
    high = request("inverter", phase_current_peak_A=620)
    del high["lines"][0]["junction_temp_C"]
    assert run_offer(high, project)["verdict"] == "FAIL"
    low = request("inverter", phase_current_peak_A=100)
    del low["lines"][0]["junction_temp_C"]
    assert run_offer(low, project)["verdict"] == "INPUT_REQUIRED"
    # Curve applicability is epistemic. A tight loss target cannot be refuted by an out-of-domain extrapolation.
    outside = request("inverter", electrical_frequency_Hz=2000, max_loss_W=0)
    r = run_offer(outside, project)
    assert r["verdict"] == "UNKNOWN" and checks(r)["loss"]["status"] == "UNKNOWN"
    assert "dc_power_W" not in r["lines"][0]["metrics"]
    # The requested positive AC output alone exceeds the source cap even with zero losses.
    outside["design"]["changes"] = {"discharge_power_max_W": 20000}
    r = run_offer(outside, project)
    assert r["verdict"] == checks(r)["necessary_discharge_power_max_W"]["status"] == "FAIL"


def test_fixed_candidate_improves_every_affected_line_and_hashes_the_inputs(project):
    base = request("integrated")
    base["lv_converter"]["max_output_W"] = 1200.
    base["lines"].append({**copy.deepcopy(base["lines"][0]), "id": "SECOND", "lv_output_W": 1000.})
    first = run_offer(base, project)
    better = copy.deepcopy(base)
    better["design"] = {"name": "1.8 kW LV 후보", "changes": {"lv_max_output_W": 1800., "lv_efficiency": .96}}
    second = run_offer(better, project)
    assert [r["verdict"] for r in first["lines"]] == ["FAIL", "PASS"]
    assert second["verdict"] == "PASS" and second["configuration_sha256"] != first["configuration_sha256"]
    for old, new in zip(first["lines"], second["lines"]):
        m = new["metrics"]
        delta = m["lv_output_power_W"] * (1 / .92 - 1 / .96)
        assert old["metrics"]["dc_power_W"] - m["dc_power_W"] == pytest.approx(delta)
    assert second["input_sha256"] != first["input_sha256"] and base["design"]["changes"] == {}
    edited = copy.deepcopy(better)
    edited["lines"][0]["text"] = "동일한 운전점, 수정한 고객 원문"
    r = run_offer(edited, project)
    assert r["input_sha256"] != second["input_sha256"] and r["configuration_sha256"] == second["configuration_sha256"]


def test_nonpositive_motor_power_does_not_define_multiport_efficiency_by_a_signed_ratio(project):
    body = request("integrated", lv_output_W=7000)
    body["lv_converter"].update(max_output_W=8000, max_output_A=600, efficiency=.9)
    body["lines"][0]["traction"].update(output_speed_rpm=300., output_torque_Nm=-180.)
    m = run_offer(body, project)["lines"][0]["metrics"]
    axle = 300 * -180 * math.pi / 30
    assert m["traction_dc_power_W"] < 0 < m["dc_power_W"]
    assert m["dc_power_W"] == pytest.approx(m["traction_dc_power_W"] + 7000/.9)
    assert m["efficiency"] == pytest.approx(7000 / (m["dc_power_W"] - axle))
    assert m["loss_W"] == pytest.approx(m["dc_power_W"] - axle - 7000)


def test_missing_evidence_and_invalid_shapes_never_get_a_default(project):
    raw = project.to_dict()
    del raw["sections"]["driveline"]
    subset = Project.from_dict(raw)
    assert run_offer(example_offer("e_axle"), subset)["verdict"] == "UNKNOWN"
    assert run_offer(example_offer("drive_unit"), subset)["verdict"] == "PASS"
    blank = {**example_offer("drive_unit"), "lines":[]}
    assert run_offer(blank, project)["verdict"] == "INPUT_REQUIRED"
    bad = request("integrated")
    bad["lines"][0]["open_clauses"] = ["IP 차폐 성적서 미입수"]
    assert run_offer(bad, project)["verdict"] == "UNKNOWN"
    for changed in ({"inverter_current_peak_A": True}, {"gear_ratio": float("nan")}, {"overrides": 0}):
        bad["design"]["changes"] = changed
        with pytest.raises(InputValidationError):
            run_offer(bad, project)
    bad = request("e_axle", output_port="wheel")
    assert run_offer(bad, project)["verdict"] == "INPUT_REQUIRED"
    bad = request("e_axle", output_speed_rpm=0.)
    assert run_offer(bad, project)["verdict"] == "UNKNOWN"


def test_bound_qualified_duration_and_changed_hardware_invalidate_previous_evidence(project):
    # Explicitly fabricated approval exercises the inference branches and has no production approval meaning.
    raw = json.loads((ROOT / "examples/cases/req_ts_012_10s_with_example_rating.json").read_text())
    body = request("drive_unit", scope="duration", duration_s=10, shaft_speed_rpm=12000.,
                   shaft_torque_Nm=150., coolant_temp_C=65., initial_state="equilibrium_at_coolant")
    body["ratings"] = raw["ratings"]
    env = body["ratings"][0]
    env["conditions"]["initial_state"] = "equilibrium_at_coolant"
    assert run_offer(body, project)["verdict"] == "UNKNOWN"
    env["provenance"].update(origin="supplier", source="TEST DOUBLE", validation_status="test")
    env["approval"] = {"state":"approved", "evidence_id":"TEST", "evidence_revision":"TEST",
                       "intended_use":"unit test only"}
    assert run_offer(body, project)["verdict"] == "PASS"
    nominal = drive_from_dict(project.data("drive")).inverter.current_limit_A_peak
    body["design"]["changes"]["inverter_current_peak_A"] = nominal
    assert run_offer(body, project)["verdict"] == "PASS"
    body["design"]["changes"]["inverter_current_peak_A"] = nominal + 10
    changed = run_offer(body, project)
    assert changed["verdict"] == "UNKNOWN" and changed["lines"][0]["evidence"]["rejected_ratings"]
    body["design"]["changes"] = {}
    env["max_motoring_torque"]["value"][3] = 100
    assert run_offer(body, project)["verdict"] == "FAIL"


def test_dependency_selection_includes_only_active_project_interfaces():
    assert offer_sections(None) == offer_sections({"boundary":[]}) == ()
    body = {"boundary":"integrated", "lines":[{"mode":"parked_charge"}]}
    assert offer_sections(body) == ("dc_source",)
    body["lines"].append({"mode":"traction_and_lv"})
    assert set(offer_sections(body)) == {"dc_source", "drive", "driveline"}


def test_parked_charge_only_projects_hash_the_charging_hardware_and_use_no_drive(project):
    from traction_workbench.studies.charging_offer import parked_example

    raw = project.to_dict()
    raw["project"]["purpose"] = "supplier_offer"
    raw["sections"] = {"dc_source": raw["sections"]["dc_source"]}
    source_only = Project.from_dict(raw)
    body = parked_example()
    normal = run_offer(body, source_only)
    assert normal["verdict"] == "PASS"
    assert normal["lines"][0]["mode"] == "parked_charge"
    assert set(normal["source"]["sections"]) == {"dc_source"}
    assert not normal["lines"][0]["evidence"].get("drive_record")
    assert "기본파" not in normal["lines"][0]["assumptions"][0]
    assert normal["components"] == body["components"]
    body["pdu"]["max_current_A"] = 2
    limited = run_offer(body, source_only)
    assert limited["verdict"] == "FAIL" and limited["configuration_sha256"] != normal["configuration_sha256"]


def test_supplier_inverter_needs_no_motor_matches_legacy_module_and_propagates_candidate(project):
    body = example_offer("inverter")
    raw = project.to_dict()
    raw["project"]["purpose"] = "supplier_offer"
    raw["sections"] = {k: raw["sections"][k] for k in ("dc_source", "module", "controller")}
    supplier = Project.from_dict(raw)
    a = run_offer(body, supplier)
    assert a["verdict"] == "PASS"
    assert a["lines"][0]["evidence"]["inverter_id"] == body["inverter"]["electrical"]["inverter_id"]
    assert set(a["source"]["sections"]) == set(raw["sections"])
    legacy = copy.deepcopy(body)
    del legacy["inverter"]["electrical"]
    b = run_offer(legacy, project)
    assert b["verdict"] == "PASS" and a["lines"][0]["metrics"] == b["lines"][0]["metrics"]
    assert run_offer(legacy, supplier)["verdict"] == "UNKNOWN"
    body["inverter"]["electrical"]["current_limit"] = {"value":120., "unit":"A", "basis":"fundamental_rms"}
    too_small = run_offer(body, supplier)
    assert too_small["verdict"] == "FAIL"
    assert checks(too_small)["current"]["limit"] == pytest.approx(120 * math.sqrt(2))
    body["design"]["changes"] = {"inverter_current_peak_A": 200.}
    better = run_offer(body, supplier)
    assert better["verdict"] == "PASS" and checks(better)["current"]["limit"] == 200.
    assert better["configuration_sha256"] != too_small["configuration_sha256"]
    # The motor's combined drive loss surrogate does not get summed into the module electrical port model.
    declared = json.loads((ROOT / "examples/drives/synthetic_ipmsm_declared_units.json").read_text())["inverter"]
    body["inverter"]["electrical"]["loss"] = declared["loss"]
    with_reference = run_offer(body, supplier)["lines"][0]
    assert with_reference["metrics"]["inverter_loss_W"] == a["lines"][0]["metrics"]["inverter_loss_W"]
    assert with_reference["evidence"]["declared_surrogate_reference"]["coeff_W_per_A2"] == pytest.approx(.008)
    body["lines"][0]["max_loss_W"] = 0.
    body["inverter"]["electrical"]["switching_frequency"] = {"value":20, "unit":"kHz"}
    mismatched = run_offer(body, supplier)
    assert mismatched["verdict"] == checks(mismatched)["switching_context"]["status"] == "UNKNOWN"
    del raw["sections"]["module"]
    assert run_offer(body, Project.from_dict(raw))["verdict"] == "UNKNOWN"
