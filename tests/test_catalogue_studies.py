"""One physical assembly has the same absolute limits in the supplier RFQ, W1 and robust W2."""
import copy

import pytest

from traction_workbench.project import builtin_project
from traction_workbench.studies import inverse_design
from traction_workbench.studies.design_experiment import run_experiment
from traction_workbench.studies.workbook import Study, experiment_from_requirement


@pytest.fixture(scope="module")
def project():
    body = inverse_design.example()
    _, product = inverse_design.configuration(body, builtin_project(), "M90 / I280 / G9 / C30")
    return product


def requirement(torque, speed=2400):
    return {"scope": "static", "requirement": {
        "id": "SHAFT", "text": f"Static motor shaft {torque} Nm, mechanical {speed} rpm, inverter DC terminal 600 V.",
        "target": {"value": torque, "unit": "N*m", "torque": "shaft"},
        "conditions": {"speed": {"value": speed, "unit": "rpm", "kind": "mechanical"},
                       "Vdc": {"value": 600, "unit": "V", "port": "inverter_dc_terminal"}}}}


def experiment(torque):
    return {"points": [{"id": "T", "speed_rpm": 2400, "shaft_torque_Nm": torque, "voltage_V": 600,
                        "voltage_port": "inverter_dc_terminal"}],
            "candidates": [{"id": "reference", "changes": {}, "reason": "use issued part", "cost": 100},
                           {"id": "new inverter", "changes": {"I_peak_max_A": 300}, "reason": "upgrade", "cost": 110}],
            "cost_basis": "Synthetic EUR per assembly at 1000 units, cost schedule R1.",
            "objectives": {"cost": "min", "drive_loss_W": "min"}}


@pytest.mark.parametrize("torque,expected", [(89, "PASS"), (90, "PASS"), (96, "FAIL"), (-96, "FAIL")])
def test_signed_shaft_rating_follows_the_real_requirement_link_and_all_alternatives(project, torque, expected):
    study = Study(project)
    study.set_task("requirement", requirement(torque))
    w1 = study.run("requirement")["result"]
    assert w1["verdict"] == expected
    experiment_from_requirement(study)
    linked = study.run("experiment")["result"]["candidates"][0]
    assert linked["verdict"] == expected
    assert linked["catalogue"]["parts"]["motor"] == {"id": "M90", "revision": "A"}
    study.set_task("experiment", experiment(torque))
    w2 = study.run("experiment")["result"]
    base, new = w2["candidates"]
    rating = next(r for r in base["points"][0]["catalogue_checks"] if r["id"] == "catalog.motor.torque")
    assert (rating["status"], rating["actual"], rating["limit"]) == (expected, abs(torque), 90)
    # The replacement inverter lacks its own voltage card. It cannot inherit the rated range of the old hardware.
    assert new["verdict"] == ("UNKNOWN" if expected == "PASS" else "FAIL")
    assert w2["front"] == (["reference"] if expected == "PASS" else [])


def test_voltage_corner_and_rewound_or_unbound_parts_do_not_enter_the_front(project):
    exp = experiment(60)
    exp["uncertainty"] = [{"id": "high bus", "factors": {"Vdc_V": 1.30}}]  # 780 V, electrical solve can still succeed
    exp["candidates"].append({"id": "rewound", "reason": "different turns", "changes": {"k_turns": 0.95}, "cost": 98})
    d = project.data("drive")
    r = run_experiment(d, project.limits_dict(), exp)
    base, inv, motor = r["candidates"]
    assert base["verdict"] == "FAIL" and base["deciding_realisation"] == "high bus"
    assert inv["verdict"] == "UNKNOWN" and motor["verdict"] == "FAIL" and not r["front"]
    assert motor["catalogue"]["bound"] == {"motor": False, "inverter": True}
    bad = copy.deepcopy(d)
    bad["catalog_drive_limits"]["cards"]["motor"]["max_torque_Nm"] = 14000
    unknown = run_experiment(bad, project.limits_dict(), experiment(96))
    assert all(c["verdict"] == "UNKNOWN" for c in unknown["candidates"])
    assert unknown["front"] == []
    # A raw drive that predates named catalogue parts retains the electrical model's scope and semantics.
    raw = {k: v for k, v in d.items() if not k.startswith("catalog")}
    assert run_experiment(raw, project.limits_dict(), experiment(96))["front"] == ["reference"]


def test_absolute_bound_and_electrical_witness_apply_at_the_same_torque_in_a_band(project):
    for center, width, verdict in [(92, 5, "PASS"), (96, 5, "FAIL"), (-92, 5, "PASS")]:
        body = requirement(center)
        spec = body["requirement"]
        spec.update(operator="band", band={"value": width, "unit": "N*m"})
        study = Study(project)
        study.set_task("requirement", body)
        result = study.run("requirement")["result"]
        assert result["verdict"] == verdict
        if verdict == "PASS":
            witness = result["record"]["conditions"][0]["requirement_witness"]["torque_Nm"]
            assert abs(witness) <= 90 and center-width <= witness <= center+width


def test_joint_uncertainty_cannot_authorise_current_above_the_issued_fixed_inverter(project):
    exp = experiment(89)
    exp["candidates"] = exp["candidates"][:1]
    exp["uncertainty"] = [{"id": "weak magnet", "factors": {"psi_pm_Wb": 0.4, "I_peak_max_A": 1.4}}]
    run = run_experiment(project.data("drive"), project.limits_dict(), exp)
    nominal, weak = run["candidates"][0]["points"]
    assert nominal["verdict"] == "PASS" and weak["verdict"] == "FAIL" and not run["front"]
    assert weak["catalogue_current_cap"] == {"proposed_A_peak": 392, "applied_A_peak": 280}
    exp["uncertainty"][0]["factors"]["psi_pm_Wb"] = 0.8
    control = run_experiment(project.data("drive"), project.limits_dict(), exp)
    assert control["front"] == ["reference"]
    assert control["candidates"][0]["points"][1]["metrics"]["current_rating_A"] == 280


def test_unresolved_dc_source_preserves_a_voltage_independent_exclusion(project):
    for torque, expected in [(89, "UNKNOWN"), (96, "FAIL")]:
        body = requirement(torque)
        req = body["requirement"]
        req["text"] = req["text"].replace("inverter DC terminal", "battery OCV")
        req["conditions"]["Vdc"]["port"] = "battery_ocv"
        body["source_model"] = {"R_eq_mohm": 30, "valid_ocv_V": [400, 550], "basis": "synthetic pack range"}
        study = Study(project)
        study.set_task("requirement", body)
        result = study.run("requirement")["result"]
        assert result["record"]["source_coupling"]["status"] == "NOT_RESOLVED"
        assert result["verdict"] == expected
