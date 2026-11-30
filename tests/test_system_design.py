import copy
import io
import json
import math
import sys

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.project import builtin_project
from traction_workbench.studies.review import at_path, choices_for, view
from traction_workbench.studies.supplier_offer import example_offer, run_offer
from traction_workbench.studies.system_design import add_next_test, candidate_trajectory, compare, example
from traction_workbench.studies.workbook import Study, system_from_offer


@pytest.fixture(scope="module")
def full():
    project = builtin_project()
    study = Study(project)
    spec = example()
    study.set_task("offer", spec["offer"])
    study.run("offer")
    system_from_offer(study)
    study.set_task("system", spec, sources=study.tasks["system"]["sources"])
    run = study.run("system")
    return study, run


def test_same_customer_requirement_can_reject_a_protected_but_derated_design(full):
    study, run = full
    rows = run["result"]["candidates"]
    slow, fast, larger, derated = rows
    assert [c["nominal"] for c in rows] == ["PASS", "PASS", "PASS", "FAIL"]
    assert slow["fault"]["status"] == "FAIL"
    assert fast["status"] == fast["fault"]["status"] == "PASS"
    assert larger["fault"]["fine"]["peak_V"] < slow["fault"]["fine"]["peak_V"]
    assert derated["fault"]["status"] == "PASS" and derated["status"] == "FAIL"
    assert derated["lines"][1]["required_motor_torque_Nm"] == -80
    assert derated["lines"][1]["regen_cap_status"] == "FAIL"
    assert derated["fault"]["tested_shaft_target_Nm"] == -10
    assert study.project.data("dc_link")["C_uF"] == 500
    assert all(at_path(run["result"], row["path"]) == row["value"] for row in view(run)["rows"])
    assert len(choices_for(run)) == 4


def test_stored_system_replays_via_cli_and_keeps_numeric_and_status_differences(tmp_path, capsys):
    from traction_workbench.cli import main
    from traction_workbench.studies.commands import _replay_differences

    study = Study(builtin_project())
    study.set_task("system", {"offer": example_offer("inverter"), "candidates": [{"name": "기준안"}]})
    run = study.run("system")
    path = tmp_path / "system.twb-study.json"
    study.save(path, create=True)
    assert main(["study", "replay", str(path), run["id"]]) == 0
    proof = json.loads(capsys.readouterr().out)
    assert proof["equal_observations"] and proof["identical_record"] and not proof["differences"]
    edited = copy.deepcopy(run["result"])
    edited["candidates"][0]["status"] = "FAIL"
    edited["candidates"][0]["lines"][0]["checks"][0]["actual"] = 12345.0
    observations, metadata = _replay_differences("system", run["result"], edited)
    assert set(observations) == {"candidates[0].status", "candidates[0].lines[0].checks[0].actual"}
    assert metadata == []


def test_study_cli_json_roundtrips_on_a_legacy_windows_pipe(monkeypatch):
    from traction_workbench.studies.commands import _show

    raw = io.BytesIO()
    output = io.TextIOWrapper(raw, encoding="cp1252", write_through=True)
    monkeypatch.setattr(sys, "stdout", output)
    record = {"selected": "설계 µF · \U0001f50b"}
    _show(record)
    assert json.loads(raw.getvalue().decode("cp1252")) == record


def test_energy_and_time_derive_from_the_physical_run_and_replay(full, tmp_path):
    study, run = full
    path = tmp_path / "stored.twb-study.json"
    study.save(path, create=True)
    opened = Study.load(path)
    row = opened.latest("system")["result"]["candidates"][1]
    f = row["fault"]
    assert f["peak_shift_V"] < f["margin_V"]
    selected = candidate_trajectory(opened, row["name"])
    trajectory = selected.run("protection")["result"]
    actual = f["fine"]
    assert actual["peak_V"] == pytest.approx(trajectory["metrics"]["v_dc_max_V"])
    c = selected.project.data("dc_link")["C_uF"] / 1e6
    assert actual["headroom_J"] == pytest.approx(c * (850**2 - actual["open_V"] ** 2) / 2)
    assert actual["energy_to_peak_J"] == pytest.approx(c * (actual["peak_V"] ** 2 - actual["open_V"] ** 2) / 2)
    assert 0 < actual["backup_detect_ms"] <= actual["backup_command_ms"]
    assert actual["actual_bridge_change_ms"] >= actual["backup_detect_ms"]
    assert -82 <= actual["pre_torque_range_Nm"][0] <= actual["pre_torque_range_Nm"][1] <= -78
    assert abs(actual["energy_residual_J"]) < 0.01
    inferred = math.sqrt(actual["open_V"] ** 2 + 2 * actual["integrated_net_input_J"] / c)
    assert abs(inferred - actual["peak_V"]) < 0.01
    assert row["name"] in selected.tasks["protection"]["basis"]
    assert run["result"]["next_tests"]
    test = next(t for t in run["result"]["next_tests"] if t["field"] == "debounce_ms")
    idx = run["result"]["next_tests"].index(test)
    name = add_next_test(opened, idx)
    candidate = opened.tasks["system"]["input"]["candidates"][-1]
    assert candidate["name"] == name and candidate["debounce_ms"] == pytest.approx(1.1)
    assert opened.impact(opened.latest("system"))
    with pytest.raises(InputValidationError):
        candidate_trajectory(opened, row["name"])


@pytest.mark.parametrize("boundary", ["inverter", "drive_unit", "e_axle", "integrated"])
def test_all_supply_boundaries_use_original_rfq_engine(boundary):
    p = builtin_project()
    rfq = example_offer(boundary)
    fixed = copy.deepcopy(rfq)
    result = compare(
        {
            "offer": rfq,
            "candidates": [{"name": "A"}, {"name": "B", "offer_changes": {"inverter_current_peak_A": 10.0}}],
        },
        p,
    )
    for candidate, raw in zip(result["candidates"], ({}, {"inverter_current_peak_A": 10.0})):
        inp = copy.deepcopy(rfq)
        inp["design"]["changes"].update(raw)
        reference = run_offer(inp, p)
        assert candidate["nominal"] == reference["verdict"] and candidate["fault"] is None
        assert candidate["lines"][0]["metrics"] == reference["lines"][0]["metrics"]
    assert rfq == fixed


def test_candidate_charger_and_distribution_changes_balance_at_the_same_ports():
    from traction_workbench.studies.charging_offer import parked_example

    rfq = parked_example()
    original = copy.deepcopy(rfq)
    options = [
        {"name": "reference"},
        {"name": "5.5 kW OBC", "offer_changes": {"obc_max_output_W": 5500}},
        {"name": "95% OBC", "offer_changes": {"obc_efficiency": 0.95}},
        {"name": "0.04 ohm PDU", "offer_changes": {"pdu_resistance_ohm": 0.04}},
        {"name": "9 A PDU", "offer_changes": {"pdu_max_current_A": 9}},
        {"name": "13 A OBC", "offer_changes": {"obc_max_output_A": 13}},
    ]
    result = compare({"offer": rfq, "candidates": options}, builtin_project())
    assert rfq == original
    assert [r["status"] for r in result["candidates"]] == ["PASS", "FAIL", "PASS", "PASS", "FAIL", "FAIL"]
    metrics = [r["lines"][0]["metrics"] for r in result["candidates"]]
    assert metrics[2]["grid_input_power_W"] == pytest.approx(5610 / 0.95)
    assert metrics[3]["pdu_loss_W"] == pytest.approx(10**2 * 0.04)
    assert metrics[3]["obc_output_power_W"] == pytest.approx(4000 + 1400 / 0.875 + 4)
    for index in (0, 2, 3, 4):
        m = metrics[index]
        assert m["grid_input_power_W"] == pytest.approx(4000 + 1400 + m["loss_W"])
    for index in (1, 5):
        # Beyond the OBC rating its efficiency model cannot establish grid input power.
        assert "grid_input_power_W" not in metrics[index]
    raw = {**rfq, "design": {"name": "alternative", "changes": {"obc_efficiency": .95}}}
    assert "obc_efficiency" in run_offer(raw, builtin_project())["lines"][0]["evidence"]["obc_basis"]
    raw["obc"] = {k: v for k, v in rfq["obc"].items() if k != "basis"}
    assert run_offer(raw, builtin_project())["verdict"] == "UNKNOWN"
    for field, value in (("obc_efficiency", 1.01), ("pdu_resistance_ohm", -0.01)):
        raw["design"]["changes"] = {field: value}
        with pytest.raises(InputValidationError):
            run_offer(raw, builtin_project())


def test_explicit_switching_preserves_real_ripple_as_unmatched_precondition():
    spec = example()
    spec["candidates"] = [spec["candidates"][1]]
    spec["fault"].update(pwm_model="switched", theta0_deg=60.0, step_us=5.0)
    result = compare(spec, builtin_project())
    row = result["candidates"][0]
    f = row["fault"]
    assert f["scenario"]["pwm_model"] == "switched" and f["scenario"]["theta0_deg"] == 60
    assert "explicit carrier switching" in result["scope"]
    assert row["status"] == f["status"] == "UNKNOWN"
    assert f["fine"]["peak_V"] < spec["fault"]["limit_V"]
    low, high = f["fine"]["pre_torque_range_Nm"]
    assert high - low > 2 * spec["fault"]["match_torque_Nm"]
    for key, value in (("pwm_model", "ideal"), ("theta0_deg", float("nan"))):
        invalid = copy.deepcopy(spec)
        invalid["fault"][key] = value
        with pytest.raises(InputValidationError):
            compare(invalid, builtin_project())


def test_unknown_and_staleness_prevent_cross_port_or_changed_customer_claims(full):
    study, _ = full
    local = Study.from_dict(study.to_dict())
    body = local.tasks["system"]["input"]
    body["offer"]["lines"][1]["shaft_torque_Nm"] = -20
    with pytest.raises(InputValidationError, match="contract"):
        local.arguments("system")
    x = example()
    x["offer"] = example_offer("inverter")
    x["fault"]["line_id"] = x["offer"]["lines"][0]["id"]
    x["candidates"] = [{"name": "AC inverter"}]
    c = compare(x, builtin_project())["candidates"][0]
    assert c["status"] == c["fault"]["status"] == "UNKNOWN"
    assert "shaft" in c["fault"]["reason"]
    for field in ("limit_V", "open_ms", "step_us", "match_torque_Nm"):
        faulty = copy.deepcopy(x)
        faulty["fault"][field] = math.nan
        with pytest.raises(InputValidationError):
            compare(faulty, builtin_project())


def test_fixed_time_mismatch_preserves_evidence_without_promoting_it():
    x = example()
    x["fault"]["conditioning_ms"] = 0
    x["candidates"] = [x["candidates"][1]]
    c = compare(x, builtin_project())["candidates"][0]
    assert c["nominal"] == "PASS" and c["status"] == c["fault"]["status"] == "UNKNOWN"
    assert c["fault"]["fine"]["peak_V"] < 850
    assert c["fault"]["fine"]["pre_torque_range_Nm"][1] > -78


def test_six_in_one_simultaneous_power_and_charge_without_traction_plant():
    from traction_workbench.studies.charging_offer import parked_example

    p = builtin_project()
    req = parked_example()
    candidates = [
        {"name": "Rated LV branch", "offer_changes": {"lv_max_output_A": 140.0}},
        {"name": "60 A LV branch", "offer_changes": {"lv_max_output_A": 60.0}},
    ]
    result = compare({"offer": req, "candidates": candidates}, p)
    accepted, limited = result["candidates"]
    assert accepted["status"] == "PASS" and limited["status"] == "FAIL"
    m = accepted["lines"][0]["metrics"]
    assert m["grid_input_power_W"] == pytest.approx(
        m["battery_charge_power_W"] + m["lv_output_power_W"] + m["loss_W"]
    )
    assert limited["limiting_check"]["unit"] == "A"
    assert result["next_tests"][0]["field"] == "lv_max_output_A"


def test_gear_ratio_reaches_same_candidate_shaft_and_vehicle_model():
    from traction_workbench.studies.system_design import _candidate

    p = builtin_project()
    offer = example_offer("e_axle")
    alt = {"name": "Reduction 8", "offer_changes": {"gear_ratio": 8.0}}
    product = _candidate(alt, p, offer)
    data = product.data("driveline")
    assert data["reducer"]["ratio"] == 8.0 and data["rom"]["ratio"] == 8.0
    candidate = compare({"offer": offer, "candidates": [alt]}, p)["candidates"][0]
    assert candidate["lines"][0]["metrics"]["motor_speed_rpm"] == 8 * offer["lines"][0]["output_speed_rpm"]
    assert p.data("driveline")["rom"]["ratio"] == 9.0
