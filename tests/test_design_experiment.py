"""Fixed-hardware comparisons with analytic, adversarial and replay controls."""

import copy
import json
import math
from pathlib import Path

import pytest

from traction_workbench.analysis.source import TheveninSource, resolve_terminal_voltage
from traction_workbench.errors import InputValidationError
from traction_workbench.project import builtin_project
from traction_workbench.scenario import Scenario
from traction_workbench.spec_fixtures import synthetic_drive, synthetic_limits
from traction_workbench.studies.design_experiment import example_experiment, run_experiment

DRIVE = {"builtin": "SYNTH_IPMSM_200KW_REF_V1"}
LIMITS = {"discharge_current_max_A": 400, "charge_current_max_A": 200,
          "discharge_power_max_W": 200000, "charge_power_max_W": 100000}


def spmsm():
    raw = json.loads((Path(__file__).resolve().parents[1] /
                      "examples/drives/synthetic_ipmsm_declared_units.json").read_text(encoding="utf-8"))
    m = raw["motor"]
    m.pop("Ke")
    m.update(pole_pairs=2, psi_pm={"value": 0.2, "unit": "Wb", "basis": "phase_peak"},
             Rs={"value": 0.2, "unit": "ohm", "reference": "per_phase"},
             Ld={"value": 1.0, "unit": "mH"}, Lq={"value": 1.0, "unit": "mH"},
             reference_temperatures={"winding_C": 20.0},
             rs_temperature={"coeff_per_K": 0.004, "valid_C": [0, 150], "basis": "analytic fixture"})
    m["rotational_loss"]["viscous"]["value"] = 0
    inv = raw["inverter"]
    inv["loss"]["offset"]["value"] = 0
    inv["loss"]["coeff"]["value"] = 0
    return raw


def steady():
    return {
        "points": [{"id": "load", "speed_rpm": 1000, "shaft_torque_Nm": 60,
                    "voltage_V": 500.0, "voltage_port": "battery_ocv", "coolant_temp_C": 20}],
        "source_model": {"R_eq_ohm": 0.05, "basis": "analytic fixture"},
        "winding_thermal": {"R_K_per_W": 0.01, "basis": "synthetic one winding to fixed coolant", "limit_C": 60},
        "objectives": {"system_loss_W": "min", "winding_margin_K": "max"},
        "candidates": [{"id": "A", "reason": "test fixture reference", "changes": {}}],
    }


def point(exp):
    return run_experiment(spmsm(), LIMITS, exp)["candidates"][0]["points"][0]


def test_closed_form_coupled_winding_source_and_ideal_limits():
    # Unsaturated surface-PM machine away from voltage limit. id=0,
    # iq=T/(1.5*p*psi); deltaT=Rth*Pcu20/(1-alpha*Rth*Pcu20).
    exp = steady()
    row = point(exp)
    i = 60 / (1.5 * 2 * 0.2)
    copper_at_ref = 1.5 * i**2 * 0.2
    rise = 0.01 * copper_at_ref / (1 - 0.004 * 0.01 * copper_at_ref)
    hot_copper = copper_at_ref * (1 + 0.004 * rise)
    pdc = 60 * 1000 * math.tau / 60 + hot_copper
    vt = (500 + math.sqrt(500**2 - 4 * 0.05 * pdc)) / 2
    m = row["metrics"]
    assert row["verdict"] == "PASS" and row["thermal_iterations"] > 1
    assert m["current_peak_A"] == pytest.approx(i)
    assert m["winding_temp_C"] == pytest.approx(20 + rise, abs=1e-6)
    assert m["copper_loss_W"] == pytest.approx(hot_copper, abs=0.0001)
    assert m["terminal_voltage_V"] == pytest.approx(vt, abs=1e-6)
    assert row["conditions"]["V_oc_V"] == 500
    assert row["conditions"]["Vdc_V_inverter_dc_terminal"] == m["terminal_voltage_V"] < 500
    assert m["system_loss_W"] == pytest.approx(hot_copper + 0.05 * (pdc / vt)**2, abs=0.0001)
    assert abs(row["source_balance"]["pack_minus_shaft_and_losses_W"]) < 1e-5
    exp["winding_thermal"]["R_K_per_W"] = 0
    exp["source_model"]["R_eq_ohm"] = 0
    ideal = point(exp)
    assert ideal["thermal_iterations"] == 1
    assert ideal["metrics"]["winding_temp_C"] == 20
    assert ideal["metrics"]["system_loss_W"] == pytest.approx(copper_at_ref)
    assert ideal["metrics"]["terminal_voltage_V"] == 500


def test_regeneration_into_a_finite_source_uses_signed_power_and_positive_losses():
    exp = steady()
    exp["points"][0]["shaft_torque_Nm"] = -60
    row = point(exp)
    m = row["metrics"]
    assert row["verdict"] == "PASS"
    assert m["dc_current_A"] < 0 and m["terminal_voltage_V"] > 500 and m["source_loss_W"] > 0
    assert abs(row["source_balance"]["pack_minus_shaft_and_losses_W"]) < 1e-5


def test_small_temperature_residual_alone_is_not_an_equilibrium_certificate():
    # Numerical conditioning probe. With I fixed at 100 A, the first rise is
    # 0.5 microkelvin, but the linear thermal loop gain is 0.999999. The
    # algebraic equilibrium rise would be 0.5 K, above the declared limit.
    model, exp = spmsm(), steady()
    model["motor"]["reference_temperatures"]["winding_C"] = 45
    model["motor"]["rs_temperature"].update(coeff_per_K=.04, valid_C=[20.0000001, 80])
    exp["points"][0]["coolant_temp_C"] = 20.0000005
    exp["winding_thermal"].update(R_K_per_W=.999999 / (.04 * 3000.), limit_C=20.001)
    exp["max_iterations"] = 2
    row = run_experiment(model, LIMITS, exp)["candidates"][0]["points"][0]
    assert row["verdict"] == "UNKNOWN" and "bracket_C" not in row["thermal"]


def test_inconclusive_thermal_iteration_and_domain_are_not_physical_failure_or_success():
    exp = steady()
    exp["max_iterations"] = 1
    stalled = point(exp)
    assert stalled["verdict"] == "UNKNOWN" and "converge" in stalled["reason"]
    assert set(stalled["metrics"]) == {"current_rating_A"}  # declared design value only
    del exp["max_iterations"]
    exp["source_model"]["valid_current_A"] = [-1, 1]
    assert point(exp)["verdict"] == "UNKNOWN"
    del exp["source_model"]["valid_current_A"]
    exp["winding_thermal"]["limit_C"] = 50
    violation = point(exp)
    assert violation["verdict"] == "FAIL" and "WINDING_TEMPERATURE" in violation["violations"]
    exp["winding_thermal"]["R_K_per_W"] = 0
    assert point(exp)["verdict"] == "PASS"  # different design, identical torque/speed/cooling boundary
    exp["source_model"]["R_eq_ohm"] = 30   # 500²/(4*30) < required mechanical watts
    assert point(exp)["verdict"] == "FAIL"
    exp["source_model"]["R_eq_ohm"] = 0.05
    exp["points"][0]["coolant_temp_C"] = 160  # Rs(T) domain ends at 150 C
    assert point(exp)["verdict"] == "FAIL"    # coolant alone already exceeds the 50 C limit
    exp["winding_thermal"]["limit_C"] = 180   # remove that independent bound to isolate the missing Rs data
    assert point(exp)["verdict"] == "UNKNOWN"
    assert set(point(exp)["metrics"]) == {"current_rating_A"}


@pytest.mark.parametrize("r", [0, 0.04])
def test_source_current_domain_applies_at_nonzero_and_zero_resistance(r):
    model = TheveninSource(r, "analytic bounded source", valid_current_A=(-1, 1))
    out = resolve_terminal_voltage(synthetic_drive(), Scenario("s", 3000, 600, synthetic_limits()), model, 100)
    assert out["status"] == "OUTSIDE_SOURCE_MODEL"
    with pytest.raises(InputValidationError, match="max_iter"):
        resolve_terminal_voltage(synthetic_drive(), Scenario("s", 3000, 600, synthetic_limits()), model, 100,
                                 max_iter=0)


def test_fixed_hardware_robust_trade_and_replay_without_mutating_project_inputs():
    project = builtin_project()
    exp = example_experiment()
    snapshot = copy.deepcopy(exp)
    r = run_experiment(project.data("drive"), project.limits_dict(), exp)
    assert r["point_evaluations"] == 12 and exp == snapshot
    base, larger_rating, low_impedance = r["candidates"]
    assert all(c["verdict"] == "PASS" for c in r["candidates"])
    assert base["dominated_by"] == [low_impedance["id"]]
    assert set(r["front"]) == {larger_rating["id"], low_impedance["id"]}
    assert r["comparisons"][0]["effects"] == {"current_margin_A": "improved", "current_rating_A": "worse",
                                              "system_loss_W": "equal"}
    for c in r["candidates"]:
        assert len(c["points"]) == 4
        assert {p["metrics"]["current_rating_A"] for p in c["points"]} == {
            c["changes"].get("I_peak_max_A", 600)}
        assert c["intervals"]["system_loss_W"][1] == max(p["metrics"]["system_loss_W"] for p in c["points"])
    assert r == run_experiment(project.data("drive"), project.limits_dict(), json.loads(json.dumps(exp)))
    json.dumps(r, allow_nan=False)


def test_nonmonotonic_turns_and_paired_uncertainty_reversal():
    exp = example_experiment()
    exp.update(points=[exp["points"][1]], objectives={"current_peak_A": "min"},
               candidates=[exp["candidates"][0]], grid={"k_turns": [0.55, 0.70, 0.90]}, uncertainty=[])
    r = run_experiment(DRIVE, LIMITS, exp)
    mid = next(c for c in r["candidates"] if c["changes"].get("k_turns") == 0.7)
    assert r["front"] == [mid["id"]]   # interior candidate beats BOTH sampled endpoints
    exp["grid"] = {"k_turns": [0.70]}
    exp["uncertainty"] = [{"id": "higher OCV", "factors": {"Vdc_V": 1.2}}]
    uncertain = run_experiment(DRIVE, LIMITS, exp)
    comparison, = uncertain["comparisons"]
    paired = comparison["candidate_minus_baseline"]["current_peak_A"]
    assert paired["nominal"] < 0 < paired["higher OCV"]
    assert comparison["effects"]["current_peak_A"] == "overlap"
    assert len(uncertain["front"]) == 2


def test_hand_sized_discrete_minimum_and_conflicting_constraints():
    exp = steady()
    exp["objectives"] = {"current_rating_A": "min"}
    exp["grid"] = {"I_peak_max_A": {"min": 75, "max": 125, "count": 3}}
    r = run_experiment(spmsm(), LIMITS, exp)
    best, = (c for c in r["candidates"] if c["id"] in r["front"])
    # Exactly 100 A at id=0 is necessary and sufficient for this torque.
    assert best["changes"] == {"I_peak_max_A": 100}
    exp["constraints"] = {"current_rating_A": {"max": 90}, "current_margin_A": {"min": 0}}
    conflicted = run_experiment(spmsm(), LIMITS, exp)
    assert not conflicted["front"]
    assert all(c["verdict"] == "FAIL" for c in conflicted["candidates"])
    for c in conflicted["candidates"]:
        assert c["deciding_point"] == "load" and c["points"]


def test_absent_inputs_do_not_substitute_demo_or_qualify_uncomputed_objectives():
    exp = example_experiment()
    for limits in (None, {}):
        r = run_experiment(DRIVE, limits, exp)
        assert all(c["verdict"] == "UNKNOWN" for c in r["candidates"])
        assert not r["front"]
    exp["objectives"] = {"winding_temp_C": "min"}
    unsolved = run_experiment(DRIVE, LIMITS, exp)
    assert all(c["verdict"] == "PASS" and c["intervals"]["winding_temp_C"] is None for c in unsolved["candidates"])
    assert not unsolved["front"]
    with pytest.raises(InputValidationError, match="select a drive"):
        run_experiment(None, LIMITS, exp)
    with pytest.raises(InputValidationError):
        run_experiment(DRIVE, LIMITS, {**exp, "points": []})
    with pytest.raises(InputValidationError, match="unknown fields"):
        run_experiment(DRIVE, LIMITS, {**exp, "points": [{**exp["points"][0], "electrical_rpm": 60}]})
    with pytest.raises(InputValidationError, match="non-finite"):
        run_experiment(DRIVE, LIMITS, {**exp, "constraints": {"drive_loss_W": {"max": math.nan}}})
    with pytest.raises(InputValidationError, match="cost"):
        run_experiment(DRIVE, LIMITS, {**exp, "objectives": {"cost": "min"}})


def test_adopted_candidate_becomes_identical_baseline_with_absolute_changes():
    exp = example_experiment()
    exp["candidates"][2]["cost"] = 120
    prior = run_experiment(DRIVE, LIMITS, exp)["candidates"][2]
    follow = {**exp, "reference_changes": prior["effective_changes"],
              "candidates": [{"id": "accepted", "reason": "selected low-resistance source", "changes": {}, "cost": 120},
                             {"id": "stronger", "reason": "same adopted source plus higher current limit",
                              "changes": {"I_peak_max_A": 650}}]}
    a, b = run_experiment(DRIVE, LIMITS, follow)["candidates"]
    assert a["intervals"] == prior["intervals"] and a["points"] == prior["points"]
    assert a["changes"] == {} and a["effective_changes"] == {"R_eq_ohm": 0.03}
    assert b["effective_changes"] == {"R_eq_ohm": 0.03, "I_peak_max_A": 650}
    assert "cost" not in b  # a different design needs its own cost evidence


def test_refinement_keeps_both_sampled_edges_and_stops_at_declared_budget():
    exp = steady()
    exp.pop("winding_thermal")
    exp["points"][0]["winding_temp_C"] = 20
    exp.update(grid={"I_peak_max_A": [50, 125, 200]}, constraints={"current_rating_A": {"max": 160}},
               refinement_rounds=2)
    r = run_experiment(spmsm(), LIMITS, exp)
    brackets = r["refinement"]["sampled_status_transition_brackets"]
    assert len(brackets) == 2
    assert brackets[0][0] < 100 <= brackets[0][1] and brackets[1][0] <= 160 < brackets[1][1]
    assert max(b-a for a, b in brackets) == 75 / 4
    exp["max_evaluations"] = 4
    limited = run_experiment(spmsm(), LIMITS, exp)
    assert limited["point_evaluations"] == 4 and limited["refinement"]["rounds_completed"] == 0
    with pytest.raises(InputValidationError, match="budget"):
        run_experiment(spmsm(), LIMITS, {**exp, "grid": {"I_peak_max_A": {"min": 1, "max": 300, "count": 10**9}}})


def test_sampled_minimum_reports_current_bracket_and_does_not_certify_an_unbounded_objective():
    exp = {"points": [{"id": "load", "speed_rpm": 2000, "voltage_V": 600, "voltage_port": "inverter_dc_terminal",
                       "shaft_torque_Nm": 40}], "objectives": {"current_peak_A": "min", "voltage_margin_V": "max"},
           "candidates": [{"id": "base", "reason": "manufactured map policy", "changes": {}}]}
    r = run_experiment({"builtin": "MANUFACTURED_FLUX_MAP_TEST_DRIVE"}, LIMITS, exp)
    c = r["candidates"][0]
    assert c["verdict"] == "PASS"  # DC claim proved over the entire minimum-current bracket
    lo, hi = c["intervals"]["current_peak_A"]
    assert 0 < lo < hi and [lo, hi] == c["points"][0]["minimum_current_bracket_A"]
    assert c["intervals"]["voltage_margin_V"] is None and not c["rankable"]
    exp["constraints"] = {"current_peak_A": {"max": (lo + hi) / 2}}
    assert run_experiment({"builtin": "MANUFACTURED_FLUX_MAP_TEST_DRIVE"}, LIMITS, exp)["candidates"][0]["verdict"] == "UNKNOWN"
