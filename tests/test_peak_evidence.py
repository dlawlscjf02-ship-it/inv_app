"""Voltage transfer acceptance. The 'measured' controls below exercise declared provenance; all are test fixtures."""
import copy
import json
from pathlib import Path

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.project import builtin_project
from traction_workbench.studies import peak_evidence as pe
from traction_workbench.studies.workbook import Study


def trace(peak, *, last=20):
    rows = [",".join(pe.COLUMNS)]
    for i in range(-10, last + 1):
        v = 600 + (peak-600) * (0 if i <= 0 else max(0, 1-abs(i/10-1)))
        rows.append(f"{i/10:.1f},{v:.2f},12000,-80")
    return "\n".join(rows) + "\n"


def measurement_ref(source):
    return {"origin": "measured", "source": source, "basis": "Acceptance fixture for an independently documented bound",
            "qualified": True}


@pytest.fixture
def case():
    body = pe.example()
    body["target"].update(configuration_id="INV-B/REV-C", point_id="RFQ-B/3", fault_id="OPEN-OVSW-2",
                          environment_id="25°C-temperature-and-source-fixture", reference_dut_id="UNIT-B",
                          reference_in_scope=True)
    body["nominal"].update(peak_V=630, coarse_peak_V=629.5, **measurement_ref("PRODUCT-MODEL-REV-B"))
    body["limit"] = {"value_V": 650, **measurement_ref("RFQ-C-3")}
    body["sensor"].update(accuracy_V=1, time_error_ms=0, max_slew_V_per_ms=40, max_sample_gap_ms=.1,
                          slew_source="INDEPENDENT-C_MIN_I_MAX_AND_RINGING",
                          **measurement_ref("SCOPE-CAL-2_AND_DV-DT-ENVELOPE-3"))
    body["bounds"] = {key: {"value_V": amt, "method": "absolute_bound", **measurement_ref("INDEPENDENT-" + key)}
                      for key, amt in (("residual", 2), ("part", 4), ("numeric", 1))}
    captures = []
    for role, peak in (("fit", 632), ("holdout", 633)):
        r = pe.capture_template(body, role)
        r.update(id="run-" + role, acquisition_id="acq-" + role, origin="measured", source="wave_" + role + ".csv",
                 event_basis="Contactor feedback on the scope timebase", conditions_basis="BOM-C, DUT-B, 25°C chamber log",
                 event_channel="contact_feedback", event_bracket_ms=[0,0],
                 samples_csv=trace(peak))
        captures.append(r)
    body["captures"] = captures
    return body


def test_synthetic_demo_is_useful_but_never_a_physical_pass(tmp_path):
    body = pe.example()
    study = Study(builtin_project())
    study.set_task("peak_evidence", body)
    run = study.run("peak_evidence")
    result = run["result"]
    assert result["nominal_status"] == "PASS" and result["status"] == "UNKNOWN"
    assert result["empirical_band_V"] == pytest.approx([802, 811.5])
    assert result["conditional_band_V"] == pytest.approx([791, 821.5])
    assert result["physical_band_V"] is None
    assert all(c["known_synthetic_trace"] for c in result["evidence"]["captures"])
    file = tmp_path / "physical.twb-study.json"
    study.save(file)
    assert Study.load(file).replay(run["id"]) == run


def test_independent_interval_arithmetic_physical_scope_and_equal_upper_limit(case):
    r = pe.evaluate(case)
    # 100 µs maximum gap / 2 * 40 V/ms + 1 V amplitude error is an upper allowance of 3 V.
    # Raw fit maximum is 632 V, so its true peak is [631,635] V. Residual relative to 630 V is [1,5] V.
    # Reference repeat enclosure adds ±2 V. Target adds ±4 V part and ±1 V solver bound.
    assert r["evidence"]["fit_bias_band_V"] == pytest.approx([1, 5])
    assert r["evidence"]["reference_repeat_band_V"] == pytest.approx([629, 637])
    assert r["empirical_band_V"] == pytest.approx([631, 636])
    assert r["physical_band_V"] == pytest.approx([624, 642])
    assert r["status"] == r["evidence"]["holdout_status"] == "PASS"
    assert r["evidence"]["step_shift_V"] == .5
    case["limit"]["value_V"] = r["physical_band_V"][1]
    assert pe.evaluate(case)["status"] == "PASS"


def test_upper_overlap_is_unknown_lower_breach_is_fail_and_above_nominal_is_separate(case):
    case["limit"]["value_V"] = 639
    r = pe.evaluate(case)
    assert r["nominal_status"] == "PASS" and r["status"] == "UNKNOWN"
    assert r["physical_band_V"] == pytest.approx([624,642])
    assert "부품·개체 편차" in r["next_action"] and "630 V" in r["observation"]
    case["limit"]["value_V"] = 623
    case["target"]["reference_in_scope"] = False
    r = pe.evaluate(case)
    assert r["physical_band_V"][0] > r["limit_V"]
    assert not r["evidence"]["direct_violation_id"] and r["status"] == "FAIL"


def test_a_derated_test_never_covers_the_unserved_rfq_torque(case):
    case["target"]["required_shaft_Nm"] = -150
    case["limit"]["value_V"] = 620
    r = pe.evaluate(case)
    assert r["conditional_band_V"] and r["physical_band_V"] is None and r["status"] == "UNKNOWN"
    assert all(x in r["scope"] for x in ("-80", "-150"))
    assert not r["evidence"]["direct_violation_id"]


def test_assured_physical_breach_at_matched_member_can_use_an_incomplete_trace_without_a_model_band(case):
    case["limit"]["value_V"] = 631.5
    case["nominal"]["coarse_peak_V"] = None
    case["bounds"]["residual"]["value_V"] = None
    r = case["captures"][1]
    r["samples_csv"] = trace(633, last=13)
    obs = pe.evaluate(case)
    assert obs["nominal_status"] == "UNKNOWN" and obs["physical_band_V"] is None
    assert obs["status"] == "FAIL" and obs["evidence"]["direct_violation_id"] == r["id"]
    assert obs["evidence"]["captures"][1]["peak_band_V"] is None
    case["sensor"]["max_slew_V_per_ms"] = None
    assert pe.evaluate(case)["status"] == "FAIL"
    case["target"]["reference_in_scope"] = False
    assert pe.evaluate(case)["status"] == "UNKNOWN"


def test_copy_adds_no_validation_but_cannot_erase_a_definite_measured_violation(case):
    case["limit"]["value_V"] = 625
    fit, held = case["captures"]
    held["samples_csv"] = fit["samples_csv"].replace("0.0,600.00","-0.0,600.00")
    r = pe.evaluate(case)
    assert r["status"] == "FAIL" and r["physical_band_V"] is None
    assert r["evidence"]["direct_violation_id"] == fit["id"]
    held["origin"] = "synthetic"
    assert pe.evaluate(case)["status"] == "UNKNOWN"


@pytest.mark.parametrize("kind", ["no_holdout", "same_id", "same_capture", "same_bytes", "same_values", "raw_bounds",
                                  "typical_bound", "synthetic_model", "synthetic_capture", "demo_relabel", "unqualified_limit",
                                  "scope_mismatch", "project_synthetic", "unobserved_horizon", "unknown_slew", "sensor_range",
                                  "speed_outside", "torque_outside", "voltage_outside", "wrong_trigger", "missing_source",
                                  "slew_from_same_acquisition", "slew_from_sampled_peak", "unobserved_model_horizon",
                                  "command_instead_of_event", "edge_outside_sync", "unmeasured_edge"])
def test_unfounded_transfer_is_blocked(case, kind):
    fit, held = case["captures"]
    proj = None
    if kind == "no_holdout": case["captures"] = [fit]
    elif kind == "same_id": held["id"] = fit["id"]
    elif kind == "same_capture": held["acquisition_id"] = fit["acquisition_id"]
    elif kind == "same_bytes": held["samples_csv"] = fit["samples_csv"]
    elif kind == "same_values": held["samples_csv"] = fit["samples_csv"].replace("12000", "1.2e4").replace("\n","\r\n")
    elif kind == "raw_bounds": case["bounds"]["residual"]["source"] = held["source"]
    elif kind == "typical_bound": case["bounds"]["part"]["method"] = "observed_range"
    elif kind == "synthetic_model": case["nominal"]["origin"] = "synthetic"
    elif kind == "synthetic_capture": held["origin"] = "synthetic"
    elif kind == "demo_relabel": held["samples_csv"] = pe.example()["captures"][1]["samples_csv"]
    elif kind == "unqualified_limit": case["limit"]["qualified"] = False
    elif kind == "scope_mismatch": held["conditions"]["configuration_id"] = "same-voltage-different-board"
    elif kind == "project_synthetic": proj = builtin_project()
    elif kind == "unobserved_horizon": held["samples_csv"] = trace(633, last=12)
    elif kind == "unknown_slew": case["sensor"]["max_slew_V_per_ms"] = None
    elif kind == "sensor_range": case["sensor"]["linear_range_V"] = [0, 633]
    elif kind == "speed_outside": held["samples_csv"] = held["samples_csv"].replace("12000","11990")  # ±1 rpm exceeds band
    elif kind == "torque_outside": held["samples_csv"] = held["samples_csv"].replace("-80", "-75")
    elif kind == "voltage_outside": held["samples_csv"] = held["samples_csv"].replace("600.00","597.1")
    elif kind == "wrong_trigger": held["conditions"]["event"] = "software_detection"
    elif kind == "missing_source": held["conditions_basis"] = ""
    elif kind == "slew_from_same_acquisition": case["sensor"]["slew_source"] = fit["source"]
    elif kind == "slew_from_sampled_peak": case["sensor"]["slew_method"] = "observed_range"
    elif kind == "unobserved_model_horizon": case["nominal"]["window_complete"] = False
    elif kind == "command_instead_of_event": held["event_channel"] = "software_command"
    elif kind == "edge_outside_sync": held["event_bracket_ms"] = [-.02,.01]
    elif kind == "unmeasured_edge": held["event_bracket_ms"] = None
    r = pe.evaluate(case, proj)
    assert r["status"] == "UNKNOWN" and r["physical_band_V"] is None
    assert r["evidence"]["issues"]


@pytest.mark.parametrize(("peak","outcome"), [(627, "UNKNOWN"), (620, "FAIL")])
def test_independent_residual_can_remain_unresolved_or_be_refuted_without_a_product_failure(case, peak, outcome):
    case["captures"][1]["samples_csv"] = trace(peak)
    r = pe.evaluate(case)
    assert r["evidence"]["holdout_status"] == outcome
    assert r["status"] == "UNKNOWN" and r["physical_band_V"] is None


def test_inconsistent_slew_at_one_interval_and_slow_multistep_drift_are_rejected(case):
    case["target"].update(horizon_ms=.8, hold_ms=.4)
    case["sensor"].update(accuracy_V=1, max_slew_V_per_ms=23, max_sample_gap_ms=.4)
    for r in case["captures"]:
        r["samples_csv"] = ",".join(pe.COLUMNS) + "\n" + "\n".join(
            f"{t},{v},12000,-80" for t,v in [(-.4,600),(-.2,600),(0,600),(.4,690),(.8,690 + (r['role']=="holdout"))])
    obs = pe.evaluate(case)
    assert obs["status"] == "UNKNOWN"
    assert all(any("변화율" in why for why in r["issues"]) for r in obs["evidence"]["captures"])
    assert not any(r["observed_lower_V"] for r in obs["evidence"]["captures"])
    # Adjacent 1 V shifts are consistent pairwise with zero slew ±1 V error; the net 3 V change is impossible.
    case["sensor"].update(max_slew_V_per_ms=0)
    r=case["captures"][0]
    prefix = ",".join(pe.COLUMNS)+"\n-0.4,600,12000,-80\n-0.2,600,12000,-80\n0,600,12000,-80\n"
    r["samples_csv"] = prefix+"0.2,601,12000,-80\n0.4,602,12000,-80\n0.6,603,12000,-80\n0.8,603,12000,-80"
    assert not pe.evaluate(case)["evidence"]["captures"][0]["peak_band_V"]
    # An exact 2 V spread is possible under the same envelope, with a constant actual value of 601 V.
    r["samples_csv"] = r["samples_csv"].replace(",603,",",602,")
    assert pe.evaluate(case)["evidence"]["captures"][0]["peak_band_V"] == [601.,603.]


def test_no_probabilistic_reduction_during_error_budget_and_mean_uses_only_fit(case):
    first = pe.evaluate(case)
    case["bounds"]["part"]["value_V"] += 1
    case["bounds"]["numeric"]["value_V"] += 2
    case["sensor"]["time_error_ms"] = .005
    case["captures"][1]["samples_csv"] = trace(634)
    r = pe.evaluate(case)
    assert r["evidence"]["fit_bias_band_V"] == pytest.approx([1,5.2])
    assert r["conditional_band_V"][0] == first["conditional_band_V"][0]-3
    assert r["conditional_band_V"][1] == pytest.approx(first["conditional_band_V"][1]+3.2)


def test_fit_spread_can_refute_transfer_even_when_the_independent_holdout_passes(case):
    fit, hold = case["captures"]
    other = {**fit, "id": "fit-B", "acquisition_id": "independent-B", "source": "B.csv"}
    case["captures"] = [fit, other, hold]
    case["sensor"].update(accuracy_V=.2, max_slew_V_per_ms=60)
    case["bounds"]["residual"]["value_V"] = 2
    fit["samples_csv"], other["samples_csv"], hold["samples_csv"] = [trace(v) for v in (620, 646, 633)]
    r = pe.evaluate(case)
    e = r["evidence"]
    assert r["status"] == "UNKNOWN" and r["physical_band_V"] is None
    assert e["fit_repeatability_status"] == "FAIL" and e["holdout_status"] == "PASS"
    # At 0.1 ms spacing and 60 V/ms slew each interval is [peak-0.2, peak+3.2].
    # For two fit runs the signed distance of B from their true mean is (B-A)/2.
    assert e["captures"][1]["deviation_from_fit_mean_V"] == pytest.approx([11.3, 14.7])
    assert "run-fit" in r["next_action"] and "2 V" in r["next_action"]
    case["limit"]["value_V"] = 645
    rejected = pe.evaluate(case)
    assert rejected["status"] == "FAIL" and rejected["evidence"]["direct_violation_id"] == "fit-B"

    # A larger external repeatability bound admits both fit runs but overlaps the product limit.
    case["limit"]["value_V"] = 650
    case["bounds"]["residual"]["value_V"] = 15
    revised = pe.evaluate(case)
    assert revised["evidence"]["fit_repeatability_status"] == "PASS"
    assert revised["physical_band_V"][1] > 650 and revised["status"] == "UNKNOWN"


def test_fit_mean_self_correlation_and_ambiguous_repeatability(case):
    case["bounds"]["residual"]["value_V"] = 2
    fit = case["captures"][0]
    one = pe.evaluate(case)
    assert one["evidence"]["captures"][0]["deviation_from_fit_mean_V"] == [0., 0.]
    assert one["evidence"]["fit_repeatability_status"] == "PASS"
    case["captures"].append({**fit, "id": "fit-2", "acquisition_id": "other-acq", "source": "other.csv",
                             "samples_csv": trace(634)})
    # With the existing ±1 V instrument and +2 V unobserved peak allowance, (B-A)/2 spans [-1, 3] V.
    dubious = pe.evaluate(case)
    assert dubious["evidence"]["captures"][-1]["deviation_from_fit_mean_V"] == pytest.approx([-1, 3])
    assert dubious["evidence"]["fit_repeatability_status"] == dubious["status"] == "UNKNOWN"
    assert dubious["physical_band_V"] is None and dubious["evidence"]["holdout_status"] == "PASS"
    case["bounds"]["residual"]["value_V"] = 3
    accepted = pe.evaluate(case)
    assert accepted["evidence"]["fit_repeatability_status"] == accepted["status"] == "PASS"


@pytest.mark.parametrize("key", ["part", "numeric"])
def test_one_reference_acquisition_cannot_bound_part_or_solver_variation(case, key):
    case["bounds"][key]["source"] = case["captures"][0]["source"]
    r = pe.evaluate(case)
    assert r["evidence"]["holdout_status"] == "PASS"
    assert r["conditional_band_V"] and r["physical_band_V"] is None and r["status"] == "UNKNOWN"


def test_noisy_jittered_sampling_encloses_the_independently_known_between_sample_peak(case):
    import random
    rng = random.Random(452)
    case["sensor"].update(time_error_ms=.008, max_slew_V_per_ms=85., max_sample_gap_ms=.101)
    case["captures"][1]["event_bracket_ms"] = [-.008,.008]
    for step in range(32):
        # Continuous cap voltage is a triangular excursion with an exact interior maximum, always off the sample grid.
        peak_time = rng.uniform(.7, 1.4)
        height = rng.uniform(12., 30.)
        def physical(t):
            return 600. + max(0., height - 80.*abs(t-peak_time))
        record = [",".join(pe.COLUMNS)]
        for i in range(-10, 21):
            t=i/10
            volts=physical(t+rng.uniform(-.008,.008)) + rng.uniform(-1,1)
            record.append(f"{t},{volts:.12f},12000,-80")
        case["captures"][1]["samples_csv"] = "\n".join(record)
        obs = pe.evaluate(case)["evidence"]["captures"][1]
        lo, hi = obs["peak_band_V"]
        assert lo <= 600.+height <= hi, (step, obs)


@pytest.mark.parametrize("bad", ["nonfinite","time_order","negative_bus","incorrect_units","negative_uncertainty"])
def test_invalid_numeric_data_raises_typed_input_error(case, bad):
    r=case["captures"][1]
    if bad == "nonfinite": r["samples_csv"] = r["samples_csv"].replace("633.00", "NaN")
    elif bad == "time_order": r["samples_csv"] += "0.0,600,12000,-80\n"
    elif bad == "negative_bus": r["samples_csv"] = r["samples_csv"].replace("633.00","-0.5")
    elif bad == "incorrect_units": r["samples_csv"] = r["samples_csv"].replace("t_ms","t_s")
    elif bad == "negative_uncertainty": case["sensor"]["accuracy_V"] = -1.
    with pytest.raises(InputValidationError):
        pe.evaluate(case)


def test_system_source_is_one_recorded_point_immutable_except_for_real_evidence(tmp_path):
    fixture = Path(__file__).resolve().parents[1] / "examples/rfq/regen_points.json"
    source = Study(builtin_project())
    source.set_task("system", json.loads(fixture.read_text(encoding="utf-8")))
    run = source.run("system")
    b = pe.from_system_run(run, "A", "LOW")
    assert b["captures"] == [] and b["system_link"]["run_id"] == run["id"]
    assert b["target"]["shaft_torque_Nm"] == -40 and b["target"]["horizon_ms"] == 70
    assert b["nominal"]["peak_V"] == run["result"]["candidates"][0]["fault"]["fine"]["peak_V"]
    assert b["nominal"]["window_complete"]
    assert b["nominal"]["origin"] == "synthetic" and pe.evaluate(b, source.project)["status"] == "UNKNOWN"
    # A witnessed crossing can refute the nominal cap before completion, but its peak is only a lower bound.
    truncated=copy.deepcopy(run)
    f=truncated["result"]["candidates"][0]["fault"]
    f.update(status="FAIL", voltage_status="FAIL", limit_V=600)
    for key in ("fine", "coarse"):
        f[key].update(status="FAIL", window_complete=False)
    truncated["id"] = pe.fingerprint({k:v for k,v in truncated.items() if k!="id"})
    b0=pe.from_system_run(truncated, "A", "LOW")
    assert not b0["nominal"]["window_complete"]
    r0=pe.evaluate(b0, source.project)
    assert r0["nominal_status"] == "FAIL" and r0["physical_band_V"] is None
    with pytest.raises(InputValidationError): pe.from_system_run(run, "A", "HIGH")
    damaged=copy.deepcopy(run)
    damaged["result"]["candidates"][0]["fault"]["fine"]["peak_V"] = 1
    with pytest.raises(InputValidationError): pe.from_system_run(damaged, "A", "LOW")
    b["target"].update(environment_id="BENCH-1", reference_dut_id="DUT-1", match_rpm=10, reference_in_scope=True)
    b["limit"].update(source="Customer-spec", basis="Cap terminal", qualified=True)
    assert pe.system_link_changes(b, run) == []
    source.set_task("peak_evidence", b, sources={"system":run["id"]})
    physical=source.run("peak_evidence")
    f=tmp_path/"linked.twb-study.json"
    source.save(f)
    assert Study.load(f).replay(physical["id"]) == physical
    b["nominal"]["peak_V"] -= 10
    assert pe.system_link_changes(b, run)
    with pytest.raises(InputValidationError): pe.evaluate(b, source.project)
