"""Source correlation contracts. Expected values are from the signed voltage-drop law, not the fitter."""

import json
import math
from pathlib import Path

import pytest

from traction_workbench import api
from traction_workbench.analysis.correlation import COLUMNS, example_correlation, run_correlation
from traction_workbench.analysis.source import source_from_dict
from traction_workbench.errors import InputValidationError


def request_with(rows=None, **overrides):
    req = example_correlation()
    if rows is not None:
        req["csv_text"] = ",".join(COLUMNS) + "\n" + "\n".join(rows) + "\n"
    return {**req, **overrides}


def test_known_slope_bias_and_holdout_error_from_separate_run():
    req = example_correlation()
    r = run_correlation(req)
    p = r["parameter"]
    assert p["fit_runs"] == ["A"]
    assert r["holdout"]["runs"] == ["B"]
    # Endpoint drops differ by 6.4 V across 160 A. Unknown common instrument offset cancels.
    assert p["R_eq_ohm"] == pytest.approx(6.4 / 160)
    assert p["channel_offset_V"] == pytest.approx(.2)
    # The two extreme currents bind the measured-slope interval. Total drop uncertainty ± 2 uV,
    # total current separation uncertainty ± 2 uI.
    assert p["R_interval_ohm"] == pytest.approx([(6.4 - .05) / (160 + .1), (6.4 + .05) / (160 - .1)])
    assert r["holdout"]["calibrated"]["rmse_V"] == pytest.approx(math.sqrt(2 * .01**2 / 3))
    assert r["holdout"]["baseline"]["rmse_V"] == pytest.approx(math.sqrt((2.59**2 + .19**2 + 2.2**2) / 3))
    assert r["holdout"]["regions"]["charge"]["n"] == 1
    assert r["holdout"]["regions"]["idle"]["max_abs_V"] is None
    assert r["holdout"]["worst_upper_error_V"] == pytest.approx(.01 + .025 + .04 * .05)
    assert r["status"] == "PASS" and r["origin"] == "synthetic"
    assert json.loads(json.dumps(r, ensure_ascii=False, allow_nan=False)) == r
    # Sensor channel bias is separate from physical pack resistance at both signs of current.
    assert r["rows"][0]["physical_terminal_V"] == pytest.approx(403.2)
    assert r["rows"][-1]["physical_terminal_V"] == pytest.approx(397.6)
    assert r["rows"][-1]["calibrated_terminal_V"] == pytest.approx(397.4)
    assert source_from_dict(r["source_model"]).valid_current_A == (-60, 60)


def test_adaptor_enters_same_requirement_api_and_stays_inside_qualified_current_range():
    source = run_correlation(example_correlation())["source_model"]
    req = {"id": "BENCH", "text": "synthetic source at 400 V", "torque_Nm": 20, "speed_rpm": 1000,
           "Vdc_V": 400, "Vdc_port": "battery_ocv"}
    checked = api.evaluate({"requirement": req, "source_model": source})
    p = checked["source_coupling"]["points"][0]
    assert p["status"] == "RESOLVED" and 0 < p["I_dc_A"] < 60
    assert p["V_terminal_V"] == pytest.approx(400 - .04 * p["I_dc_A"], abs=1e-6)
    limited = api.evaluate({"requirement": {**req, "speed_rpm": 3000, "torque_Nm": 120}, "source_model": source})
    assert limited["source_coupling"]["points"][0]["status"] == "OUTSIDE_SOURCE_MODEL"
    assert "OUTSIDE_MODEL_DOMAIN" in limited["verdict"]["reasons"]
    assert limited["verdict"]["verdict"] == "UNKNOWN"


def test_data_request_is_closed_only_by_independent_voltage_contrasts():
    req = example_correlation()
    fit = {**req, "csv_text": "\n".join(line for line in req["csv_text"].splitlines() if ",holdout," not in line)}
    before = run_correlation(fit)
    assert before["status"] == "UNKNOWN" and before["source_model"] is None
    card = before["next_test"]
    assert card["decision_state"] == "OPEN" and card["status"] == "DISCRIMINATING"
    assert card["levels_A"] == [-60, 60]
    assert [x["delta_drop_V"] for x in card["predictions"]] == pytest.approx([.04 * 120, .08 * 120])
    # Each contrast has 2uV + 2 R(uI + slew*skew) uncertainty.
    assert card["predictions"][0]["band_V"] == pytest.approx([4.8 - .05408, 4.8 + .05408])
    after = run_correlation(req)
    assert after["parameter"] == before["parameter"]
    assert after["next_test"]["decision_state"] == "DISTINGUISHED_ON_HOLDOUT"
    assert after["next_test"]["remaining_R_ohm"] == [.04]
    assert [x["status"] for x in after["candidate_checks"]] == ["COMPATIBLE_WITH_SAMPLES", "REFUTED"]
    assert after["candidate_checks"][1]["limiting_csv_lines"] == [6, 8]


def test_low_current_correlation_cannot_reject_a_high_power_rfq_that_an_admissible_source_can_meet():
    request = request_with(["A,fit,0,0,-20,400,410", "A,fit,1,1,0,400,400", "A,fit,2,2,20,400,390",
                            "B,holdout,0,0,-18,400,409", "B,holdout,1,1,18,400,391"])
    correlation = run_correlation(request)
    model = correlation["source_model"]
    assert correlation["status"] == "PASS" and model["R_eq_ohm"] == pytest.approx(.5)
    assert model["valid_current_A"] == [-18, 18]
    req = {"id": "launch", "text": "synthetic launch", "torque_Nm": 150, "speed_rpm": 6000,
           "Vdc_V": 400, "Vdc_port": "battery_ocv"}
    out = api.evaluate({"requirement": req, "source_model": model})
    p = out["source_coupling"]["points"][0]
    assert out["verdict"]["verdict"] == "UNKNOWN" and p["status"] == "OUTSIDE_SOURCE_MODEL"
    assert p["max_transfer_W"] == pytest.approx(18 * (400 - .5 * 18))
    assert "OUTSIDE_MODEL_DOMAIN" in out["verdict"]["reasons"]

    # A continuous passive source agrees at every observation. Above 20 A its incremental
    # resistance is 20 mΩ and its terminal law is 390.4 - .02 I. Check that this branch is reached.
    alternate = api.evaluate({"requirement": {**req, "Vdc_V": 390.4},
                              "source_model": {"R_eq_ohm": .02, "valid_current_A": [20, 1000],
                                               "basis": "exact high-current affine branch of the 400 V counterexample"}})
    witness = alternate["source_coupling"]["points"][0]
    assert alternate["verdict"]["verdict"] == "PASS" and witness["I_dc_A"] > 20
    assert witness["V_terminal_V"] == pytest.approx(400 - .5 * 20 - .02 * (witness["I_dc_A"] - 20), abs=1e-6)


def test_bias_on_an_independent_acquisition_refutes_holdout_without_retraining_and_beats_other_gaps():
    req = example_correlation()
    req["csv_text"] = req["csv_text"].replace("-60,400,402.21", "-60,400,403.21") + "C,holdout,0,0,90,400,397\n"
    r = run_correlation(req)
    assert r["parameter"]["R_eq_ohm"] == pytest.approx(.04)
    assert r["status"] == "FAIL" and r["source_model"] is None
    assert r["holdout"]["violation_csv_line"] == 6 and r["rows"][-1]["excluded"] == "OUTSIDE_FIT_DOMAIN"


def test_uncertain_or_unobservable_is_not_a_pass():
    assert run_correlation(request_with(acceptance_V=.02))["status"] == "UNKNOWN"
    r = run_correlation(request_with(["A,fit,0,0,10,400,399.6", "A,fit,1,1,10,400,399.6",
                                      "B,holdout,0,0,10,400,399.61"]))
    assert r["status"] == "UNKNOWN" and r["parameter"] is None
    assert run_correlation(request_with([]))["parameter"] is None
    passive = request_with(["A,fit,0,0,0,400,400", "A,fit,1,1,100,400,410", "B,holdout,1,1,50,400,405"])
    assert run_correlation(passive)["parameter"] is None


def test_corrected_clock_offset_and_skew_accounting():
    data = ["A,fit,0,0.125,-10,400,401", "A,fit,1,1.125,10,400,399", "B,holdout,0,0.125,6,400,399.4",
            "B,holdout,1,1.125,8,400,399.2"]
    unmatched = run_correlation(request_with(data))
    assert unmatched["status"] == "UNKNOWN" and all(s["excluded"] == "CLOCK_SKEW" for s in unmatched["rows"])
    ok = run_correlation(request_with(data, current_clock_offset_s=.125, max_skew_s=0))
    assert ok["status"] == "PASS" and ok["rows"][0]["skew_s"] == 0
    # Corrected time skew at the declared boundary is observed; slew widens the current-error interval.
    bound = run_correlation(request_with(data, max_skew_s=.125, slew_A_per_s=2))
    assert bound["rows"][0]["effective_current_error_A"] == pytest.approx(.05 + .25)
    assert bound["rows"][0]["excluded"] is None


def test_fit_domain_is_a_hull_not_two_independent_axis_ranges():
    # All train drops = I/10, conditioned on the same source and sensors.
    rows = ["A,fit,0,0,0,400,400", "A,fit,1,1,0,410,410", "A,fit,2,2,100,400,390",
            "B,holdout,0,0,50,405,400", "B,holdout,1,1,90,409,400"]
    out = run_correlation(request_with(rows))
    assert out["rows"][3]["excluded"] is None  # midpoint of sloping boundary
    assert out["rows"][4]["excluded"] == "OUTSIDE_FIT_DOMAIN"  # in the box but outside triangle
    assert out["status"] == "UNKNOWN"
    line = ["A,fit,0,0,0,400,400", "A,fit,1,1,100,410,400",
            "B,holdout,0,0,50,405,400", "B,holdout,1,1,25,402.5,400"]
    two_ocv = run_correlation(request_with(line))
    assert two_ocv["status"] == "PASS" and two_ocv["source_model"] is None  # no rectangular extrapolation


def test_run_leakage_and_identical_copies():
    rows = ["A,fit,0,0,0,400,400", "A,fit,1,1,10,400,399"]
    with pytest.raises(InputValidationError, match="run"):
        run_correlation(request_with(rows + ["A,holdout,2,2,5,400,399.5"]))
    clone = ["B,holdout,4,4,0,400,400", "B,holdout,5,5,10,400,399"]
    r = run_correlation(request_with(rows + clone))
    assert r["status"] == "UNKNOWN" and r["holdout"]["n"] == 0
    assert r["rows"][-1]["excluded"] == "DUPLICATE_ACQUISITION"


@pytest.mark.parametrize("override", [
    {"schema": "twb-source-correlation/9"}, {"source": ""}, {"origin": "unspecified"},
    {"csv_text": "run,split,time_ms,v_bus\nA,fit,0,400"}, {"csv_text": ",".join(COLUMNS) + "\na,fit,0,0,nan,400,390"},
    {"csv_text": ",".join(COLUMNS) + "\na,fit,0,0,10,400,390,extra"},
    {"csv_text": ",".join(COLUMNS) + "\na,fit,1,1,10,400,390\na,fit,0,2,2,400,395"},
    {"voltage_error_V": float("inf")}, {"slew_A_per_s": -1}, {"current_error_A": True},
    {"voltage_boundary": "pack_terminal"}, {"current_convention": "positive_regen"},
    {"candidate_R_ohm": [-.1, .2]}, {"resources": {"minutes_per_level": float("nan")}},
    {"acceptence_V": 30}, {"model": "nonlinear"},
])
def test_input_errors_are_distinct_from_correlation_failures(override):
    with pytest.raises(InputValidationError):
        run_correlation(request_with(**override))


def test_planning_honours_equipment_resolution_and_explicit_resources():
    limits = run_correlation(request_with(resources={"minutes_per_level": 10, "available_minutes": 15,
                                                    "equipment": "declared bench"}))["next_test"]
    assert limits["status"] == "RESOURCE_LIMIT" and limits["resource_gaps"]
    assert limits["resources"]["equipment"] == "declared bench"
    overlap = run_correlation(request_with(voltage_error_V=2))["next_test"]
    assert overlap["status"] == "OVERLAP" and overlap["voltage_error_per_sample_must_be_below_V"] < 2
    empty = run_correlation(request_with(test_levels_A=[]))
    assert empty["next_test"]["status"] == "NEEDS_INPUT"


def test_external_csv_template_and_request_replay_match_the_built_in_example():
    directory = Path(__file__).resolve().parents[1] / "examples" / "correlation"
    req = json.loads((directory / "source.json").read_text(encoding="utf-8"))
    assert req == example_correlation()
    assert (directory / "source.csv").read_text(encoding="utf-8") == req["csv_text"]
    assert run_correlation(req) == run_correlation(example_correlation())


def test_holdout_can_refute_two_declared_candidates_before_a_parameter_fit_is_identifiable():
    data = ["B,holdout,0,0,-60,400,402.21", "B,holdout,1,1,60,400,397.4"]
    r = run_correlation(request_with(data))
    assert r["parameter"] is None and r["status"] == "UNKNOWN"
    assert r["next_test"]["decision_state"] == "DISTINGUISHED_ON_HOLDOUT"
    assert r["next_test"]["remaining_R_ohm"] == [.04]
    outside = run_correlation(request_with(data, test_levels_A=[-10, 10]))
    assert outside["next_test"]["decision_state"] == "OPEN"


def test_decimal_representation_does_not_refute_an_exact_voltage_slope():
    data = ["T,fit,0,0,0,400,399.8", "T,fit,1,1,50,400,397.8", "T,fit,2,2,90,400,396.2",
            "V,holdout,0,0,5,400,399.6", "V,holdout,1,1,30,400,398.6"]
    r = run_correlation(request_with(data, voltage_error_V=0., current_error_A=0.))
    assert r["candidate_checks"][0]["status"] == "COMPATIBLE_WITH_SAMPLES"
    assert r["rows"][3]["numerical_roundoff_V"] < 1e-11


def test_csv_import_honours_cooperative_cancellation():
    from traction_workbench import progress
    def stop(fraction, step):
        if step.levels()[-1].step == 2:
            raise progress.Cancelled()
    with progress.listening(stop), pytest.raises(progress.Cancelled):
        run_correlation(example_correlation())
