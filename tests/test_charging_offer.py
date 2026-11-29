"""Independent port ledger, named limits and counterexamples for the optional parked six-in-one offer."""
import json
import math
from pathlib import Path

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.project import builtin_project
from traction_workbench.studies.charging_offer import parked_example
from traction_workbench.studies.supplier_offer import example_offer, run_offer
from traction_workbench.studies.workbook import Study


@pytest.fixture
def body():
    data = parked_example()
    data["lines"][0]["text"] = "정차 충전 및 LV 동시 공급."
    return data


def evaluate(data, project=None):
    return run_offer(data, project or builtin_project())["lines"][0]


def check(line, key):
    return next(item for item in line["checks"] if item["id"] == key)


def test_six_in_one_case_closes_independent_three_port_ledger_and_serializes():
    fixture = Path(__file__).resolve().parents[1] / "examples/rfq/six_in_one.json"
    request = json.loads(fixture.read_text(encoding="utf-8"))
    assert request == parked_example()
    line = evaluate(request)
    assert line["verdict"] == "PASS"
    # At 400 V and 10 A into the battery, the 0.1 Ω PDU branch dissipates 10 W.
    # LV draws 1400/(7/8)=1600 W. OBC DC request is (400+1)*10+1600=5610 W.
    # 5610/(187/200)=6000 W active from the grid. OBC, PDU, DC/DC dissipate 390+10+200 W.
    expected = {"battery_charge_power_W": 4000, "dc_power_W": -4000, "dc_current_A": -10, "hv_bus_V": 401,
                "pdu_voltage_drop_V": 1, "pdu_loss_W": 10, "lv_output_current_A": 100, "lv_input_power_W": 1600,
                "lv_converter_loss_W": 200, "obc_output_power_W": 5610, "obc_output_current_A": 5610 / 401,
                "obc_loss_W": 390, "grid_input_power_W": 6000, "grid_apparent_power_VA": 6000 / .95,
                "grid_line_current_rms_A": 6000 / (math.sqrt(3) * 400 * .95), "loss_W": 600,
                "efficiency": .9, "power_balance_residual_W": 0}
    for key, value in expected.items():
        assert line["metrics"][key] == pytest.approx(value)
    assert check(line, "power_balance")["status"] == "PASS"
    assert set(line["evidence"]["unassessed"].values()) == {"UNKNOWN"}
    assert all(line["evidence"][key] for key in ("obc_basis", "pdu_basis", "lv_converter_basis"))


def test_single_phase_two_wire_and_true_power_factor(body):
    condition = body["lines"][0]["charge"]
    condition.update(grid_phases=1, grid_voltage_basis="across_input", grid_voltage_rms_V=230,
                     grid_max_line_current_rms_A=32)
    line = evaluate(body)
    assert line["verdict"] == "PASS"
    assert line["metrics"]["grid_line_current_rms_A"] == pytest.approx(6000 / (230 * .95))
    condition["grid_power_factor"] = .75
    line = evaluate(body)
    assert line["metrics"]["grid_input_power_W"] == 6000
    assert line["metrics"]["grid_line_current_rms_A"] == pytest.approx(6000 / (230 * .75))
    assert check(line, "grid_line_current")["status"] == check(line, "obc_line_current")["status"] == "FAIL"


@pytest.mark.parametrize(("target", "key", "value", "witness"), [
    ("charge", "grid_max_line_current_rms_A", 8, "grid_line_current"),
    ("obc_three", "max_line_current_rms_A", 8, "obc_line_current"),
    ("obc_three", "voltage_range_V", [350, 390], "obc_ac_voltage"),
    ("obc", "frequency_range_Hz", [56, 61], "obc_frequency"),
    ("obc", "hv_output_range_V", [300, 400], "obc_dc_voltage"),
    ("obc", "max_dc_output_W", 5600, "obc_dc_power"),
    ("obc", "max_dc_output_A", 13, "obc_dc_current"),
    ("pdu", "charge_allowed", False, "pdu_charge_direction"),
    ("pdu", "max_current_A", 9, "pdu_current"),
    ("pdu", "voltage_range_V", [300, 400], "pdu_bus_voltage"),
    ("pdu", "voltage_range_V", [400.5, 500], "pdu_battery_voltage"),
    ("lv_converter", "max_output_A", 99, "lv_max_output_A"),
    ("line", "max_loss_W", 599, "loss"),
    ("line", "min_efficiency", .91, "efficiency"),
])
def test_incompatible_observed_cap_has_a_named_physical_failure(body, target, key, value, witness):
    objects = {"charge": body["lines"][0]["charge"], "obc_three": body["obc"]["ac_inputs"][1],
               "line": body["lines"][0], **body}
    objects[target][key] = value
    line = evaluate(body)
    assert line["verdict"] == "FAIL"
    assert check(line, witness)["status"] == "FAIL"


@pytest.mark.parametrize(("where", "key"), [("obc", "basis"), ("obc", "ac_inputs"), ("obc", "efficiency"),
                                           ("pdu", "charge_allowed"), ("pdu", "path_resistance_ohm"),
                                           ("pdu", "basis"), ("lv_converter", "basis"), ("charge", "grid_max_line_current_rms_A")])
def test_missing_evidence_remains_unknown(body, where, key):
    spec = body["lines"][0]["charge"] if where == "charge" else body[where]
    del spec[key]
    line = evaluate(body)
    assert line["verdict"] == "UNKNOWN"
    assert line["metrics"]["battery_charge_power_W"] == 4000
    if key in ("basis", "ac_inputs", "efficiency", "path_resistance_ohm"):
        assert "grid_input_power_W" not in line["metrics"]


def test_duration_measurements_and_unsupported_modes_do_not_acquire_static_approval(body):
    row = body["lines"][0]
    row.update(scope="duration", duration_s="continuous")
    line = evaluate(body)
    assert check(line, "charging_duration")["status"] == line["verdict"] == "UNKNOWN"
    assert line["metrics"]["grid_input_power_W"] == 6000
    row.update(scope="static", text="정차 충전시 절연 내전압, EMC 인수 및 V2G 역송.")
    del row["duration_s"]
    line = evaluate(body)
    assert check(line, "charge_qualification")["status"] == line["verdict"] == "UNKNOWN"
    row.update(text="충전·동시 견인", traction={"output_speed_rpm": 500, "output_torque_Nm": 75})
    line = evaluate(body)
    assert check(line, "parked_traction")["status"] == "UNKNOWN"
    assert "grid_input_power_W" not in line["metrics"]
    del row["traction"]
    assert check(evaluate(body), "parked_traction")["status"] == "UNKNOWN"
    row["text"] = "정차 충전, 동시 견인 금지."
    assert evaluate(body)["verdict"] == "PASS"
    row["text"] = "배터리 개방전압 400 V에서 정차 충전."
    assert check(evaluate(body), "battery_voltage_basis")["status"] == "UNKNOWN"


def test_phases_basis_topology_components_must_be_explicit(body):
    row = body["lines"][0]
    row["charge"]["grid_phases"] = 2
    assert check(evaluate(body), "grid_phases")["status"] == "UNKNOWN"
    row["charge"]["grid_phases"] = 3
    row["charge"]["grid_voltage_basis"] = "phase_neutral"
    assert check(evaluate(body), "grid_voltage_basis")["status"] == "INPUT_REQUIRED"
    row["charge"]["grid_voltage_basis"] = "line_line"
    body["pdu"]["topology"] = "shared_feeder"
    assert check(evaluate(body), "pdu_path")["status"] == "UNKNOWN"
    del body["pdu"]
    assert evaluate(body)["verdict"] == "UNKNOWN"
    body["components"].remove("obc")
    assert evaluate(body)["verdict"] == "INPUT_REQUIRED"
    traction = example_offer("integrated")
    traction["components"] += ["obc", "pdu"]
    assert evaluate(traction)["verdict"] == "UNKNOWN"


def test_electrical_branches_have_distinct_losses_currents_and_no_double_count(body):
    req = body["lines"][0]
    req["charge"]["battery_charge_A"] = 0
    body["pdu"]["charge_allowed"] = False
    line = evaluate(body)
    assert line["verdict"] == "PASS"
    m = line["metrics"]
    assert (m["pdu_current_A"], m["pdu_loss_W"], m["battery_charge_power_W"]) == (0, 0, 0)
    assert m["obc_output_power_W"] == 1600
    assert m["grid_input_power_W"] == pytest.approx(1600 / .935)
    req["lv_output_W"] = 0
    req["min_efficiency"] = .80
    line = evaluate(body)
    assert line["metrics"]["efficiency"] is None
    assert check(line, "efficiency")["status"] == check(line, "standby")["status"] == "UNKNOWN"


def test_voltage_source_limit_independent_of_missing_obc_and_site_data(body):
    req = body["lines"][0]
    del req["charge"]["grid_frequency_Hz"]
    del body["obc"]
    assert evaluate(body)["verdict"] == "INPUT_REQUIRED"
    body["design"]["changes"] = {"charge_power_max_W": 3999}
    line = evaluate(body)
    assert line["verdict"] == "FAIL"
    assert check(line, "charge_power_max_W")["actual"] == 4000
    assert "grid_input_power_W" not in line["metrics"]


def test_lossless_lower_bound_can_disprove_site_even_without_part_measurements(body):
    del body["obc"]
    del body["pdu"]
    body["lines"][0]["charge"]["grid_max_line_current_rms_A"] = 8
    line = evaluate(body)
    assert line["verdict"] == "FAIL"
    assert check(line, "grid_current_lower_bound")["actual"] == pytest.approx(5400 / (.95 * 400 * math.sqrt(3)))
    assert "grid_input_power_W" not in line["metrics"]
    body["lines"][0]["charge"]["grid_max_line_current_rms_A"] = 9
    assert evaluate(body)["verdict"] == "UNKNOWN"


@pytest.mark.parametrize(("field", "value"), [("battery_charge_A", -1), ("grid_power_factor", 0),
                                           ("grid_power_factor", 1.01), ("grid_voltage_rms_V", math.nan),
                                           ("grid_frequency_Hz", math.inf), ("battery_terminal_V", False)])
def test_malformed_conditions_have_precise_input_errors(body, field, value):
    body["lines"][0]["charge"][field] = value
    with pytest.raises(InputValidationError) as error:
        evaluate(body)
    assert error.value.field == field


@pytest.mark.parametrize("condition", ["AC 선간 415 V RMS", "배터리 단자 390 V", "LV 48 V", "단상 AC 선간 400 V RMS",
                                       "AC 계통 역률 0.90", "충전 전류 40 A", "계통 선전류 한도 8 A RMS",
                                       "LV 부하 2 kW", "AC 상전압 400 V RMS", "AC 입력 16 A 피크"])
def test_original_rfq_conflict_cannot_bless_typed_conditions(body, condition):
    body["lines"][0]["text"] = "정차 충전. " + condition
    line = evaluate(body)
    assert line["verdict"] == "INPUT_REQUIRED"
    assert not line["metrics"]
    assert any(c["id"].startswith("wording_") for c in line["checks"])


def test_percent_power_factor_and_rfq_storage_and_recheck(body, tmp_path):
    body["lines"][0]["text"] = "정차 충전. AC 0.4 kV RMS, 역률 95%. 배터리 400 V, 충전 전류 10 A."
    study = Study(builtin_project())
    study.set_task("offer", body)
    run = study.run("offer")
    assert run["result"]["verdict"] == "PASS"
    assert set(run["result"]["source"]["sections"]) == {"dc_source"}
    path = tmp_path / "six-in-one.twb-study.json"
    study.save(path)
    reopened = Study.load(path)
    assert reopened.replay(run["id"])["result"] == run["result"]
    body["pdu"]["path_resistance_ohm"] = .5
    reopened.set_task("offer", body)
    assert reopened.impact(run)
    revised = reopened.run("offer")["result"]
    assert revised["configuration_sha256"] != run["result"]["configuration_sha256"]
    assert revised["lines"][0]["metrics"]["pdu_loss_W"] == 50
