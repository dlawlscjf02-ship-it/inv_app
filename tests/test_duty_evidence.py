"""Independent file-based workload acceptance; all pseudo-measurement controls here are test-only."""

import copy
import hashlib
import json
import math

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.studies import duty_evidence as de
from traction_workbench.studies.workbook import fingerprint


KEY = fingerprint("PRODUCTION-BOM-5+CONTROL-C+SINK")
IDENTITY = {"assembly_revision": "B-5", "control_revision": "F-3"}
LIMITS = {"winding_C": 100.0, "junction_C": 120.0}
PORT = "single-speed gearbox output shaft (differential input)"


def condition(**update):
    return {
        "speed_rpm": 500.0,
        "torque_Nm": -300.0,
        "dc_V": 600.0,
        "coolant_C": 60.0,
        "oil_C": 65.0,
        "load_s": 35.0,
        "rest_s": 0.0,
        "cycles": 1,
        "initial": {"kind": "equilibrium"},
        **update,
    }


def tolerance(**update):
    return {**de.example_acceptance(PORT), "source": "UNIT-TEST-ACCEPTANCE", "origin": "customer", **update}


def capture(
    *,
    spec=None,
    role="validation",
    serial="01",
    thermal=0.75,
    time_end=None,
    skip=None,
    torque_fn=None,
    speed_fn=None,
    dc_fn=None,
    calibrate=True,
):
    """Literal independent synthetic bench instrument with actual known waveforms, signed output and explicit source tags."""
    spec = spec or condition()
    r = de.capture_template(KEY, spec, role, identity=IDENTITY, port=PORT)
    r.update(
        id="R-" + serial,
        acquisition_id="ACQ-" + serial,
        unit_id="REF-" + serial,
        source=serial + ".csv",
        origin="measured",
        setup_basis="BOM-5/CONTROL-C/dyno port Rev 5",
        initial_basis="Independent full soak log",
        load_basis="Synced dynamometer command revision 7",
        clock_basis="Physical duty start on recorder timebase",
    )
    meta = r["metrology"]
    meta.update(
        qualified=calibrate,
        source="CAL-TEST",
        interpolation_source="INDEPENDENT-CHANNEL-ENVELOPE",
        time_error_s=0.0,
        max_gap_s=0.5,
    )
    for key in de.CHANNELS:
        meta["channels"][key] = {"error": 0.1, "interpolation_error": 0.1, "linear_range": [-30000.0, 30000.0]}
    meta["channels"]["winding_C"].update(measurement_of="winding", method="direct", source="TEST embedded TC")
    meta["channels"]["junction_C"].update(
        measurement_of="junction", method="calibrated_indirect", source="TEST TSEP calibration + response data"
    )
    duration = (spec["load_s"] + spec["rest_s"]) * spec["cycles"] if time_end is None else time_end
    vals = [",".join(de.COLUMNS)]
    for i in range(round(duration * 2) + 1):
        t = i / 2
        if skip and skip(t):
            continue
        torque = torque_fn(t) if torque_fn else spec["torque_Nm"]
        speed = speed_fn(t) if speed_fn else spec["speed_rpm"]
        dc = dc_fn(t) if dc_fn else spec["dc_V"]
        vals.append(
            ",".join(
                str(x)
                for x in (
                    t,
                    speed,
                    torque,
                    dc,
                    spec["coolant_C"],
                    spec["oil_C"],
                    spec["coolant_C"] + thermal * t,
                    spec["coolant_C"] + 0.4 * t,
                )
            )
        )
    r["samples_csv"] = "\n".join(vals) + "\n"
    return r


def run(records, spec=None, **kw):
    args = {
        "model_status": "PASS",
        "acceptance": tolerance(),
        "identity": IDENTITY,
        "limits": LIMITS,
        "design_origin": "supplier",
        **kw,
    }
    return de.assess({"captures": records}, KEY, spec or condition(), **args)


def test_35_second_trace_qualifies_only_exact_prefix_and_signed_regen():
    r = capture()
    q = run([r], condition(load_s=30), model_status="FAIL")
    assert q["status"] == q["observed_status"] == "PASS"
    assert q["model_conflict"] and q["model_observation_conflict"]
    row = q["records"][0]
    assert row["complete"] and row["covered_s"] == 30
    assert row["extent"]["winding_C"] == pytest.approx([59.8, 82.7])
    assert row["extent"]["dc_V"] == pytest.approx([599.8, 600.2])
    expected = -300 * 500 * 2 * math.pi / 60
    assert row["sampled_output_power_W"] == pytest.approx([expected, expected])
    assert run([r])["status"] == "PASS"
    beyond = run([r], condition(load_s=35.5))
    assert beyond["status"] == "UNKNOWN" and beyond["coverage"]["matched_prefix_s"] == 35
    assert "35.5" in beyond["next_action"]


def test_add_longer_acquisition_extends_the_slice_without_rewriting_prior_evidence():
    short = capture(spec=condition(load_s=30), serial="30")
    long = capture(serial="35", thermal=0.72)
    archive = {"captures": [short]}
    assert run([short])["status"] == "UNKNOWN"
    upgraded = de.merge_evidence(archive, {"captures": [long]})
    assert archive["captures"] == [short]
    assert run(upgraded["captures"])["status"] == "PASS"
    assert run(upgraded["captures"], condition(load_s=36))["status"] == "UNKNOWN"
    assert run(upgraded["captures"], condition(coolant_C=61))["status"] == "UNKNOWN"


def test_hot_tail_is_excluded_from_shorter_query_and_can_disprove_longer_unfinished_query():
    r = capture(thermal=1.25)
    assert run([r], condition(load_s=30))["status"] == "PASS"
    q = run([r], condition(load_s=40))
    assert q["status"] == "FAIL" and q["model_conflict"]
    w = q["witnesses"][0]
    assert w["channel"] == "winding_C" and w["t_s"] == 32.5
    assert w["observed_interval"][0] > 100 and q["coverage"]["matched_prefix_s"] == 35


def test_conflicting_physical_runs_expose_actual_counterexample():
    q = run([capture(serial="A"), capture(serial="B", thermal=1.4)])
    assert q["status"] == "FAIL" and q["conflict"]
    assert q["validated_ids"] == ["R-A"] and q["failed_ids"] == ["R-B"]


def test_bench_uncertainty_straddling_limit_is_unknown_and_capture_cannot_raise_rating():
    r = capture(thermal=40 / 35)
    assert run([r])["status"] == "UNKNOWN"
    r["winding_limit_C"] = 200
    with pytest.raises(InputValidationError):
        run([r])
    del r["winding_limit_C"]
    assert run([r], limits={"winding_C": 98, "junction_C": 120})["status"] == "FAIL"
    extra = run([capture()], limits={**LIMITS, "magnet_C": 140.0})
    assert extra["status"] == "UNKNOWN" and extra["unmeasured_limits"] == ["magnet_C"]
    assert run([capture(thermal=1.4)], limits={**LIMITS, "magnet_C": 140})["status"] == "FAIL"


@pytest.mark.parametrize(
    ("field", "val"),
    [
        ("speed_rpm", -500),
        ("torque_Nm", 300),
        ("dc_V", 599),
        ("coolant_C", 59),
        ("oil_C", 66),
        ("initial", {"kind": "steady_state_at", "torque_Nm": 0, "speed_rpm": 500}),
    ],
)
def test_adjacent_conditions_or_opposite_power_direction_have_no_positive_coverage(field, val):
    q = run([capture()], condition(**{field: val}))
    assert q["status"] == "UNKNOWN" and q["matched_ids"] == []
    assert field in q["records"][0]["unmatched_fields"]


def test_no_false_validation_from_different_product_revision_control_port_or_synthetic_model():
    r = capture()
    for kw in (
        {"identity": {**IDENTITY, "control_revision": "C-reflash"}},
        {"identity": {**IDENTITY, "assembly_revision": "new"}},
        {"acceptance": tolerance(port="wheel_contact")},
        {"design_origin": "synthetic"},
        {"acceptance": tolerance(origin="synthetic")},
        {"identity": {}},
        {"design_origin": "fea"},
    ):
        assert run([r], **kw)["status"] == "UNKNOWN"
    r["design_key"] = fingerprint("other")
    assert run([r])["status"] == "UNKNOWN"


def test_matching_test_and_query_ports_do_not_convert_a_wheel_to_a_gearbox_port():
    r = capture()
    r["port"] = "wheel end"
    q = run([r], acceptance=tolerance(port="wheel end"))
    assert q["status"] == q["observed_status"] == "UNKNOWN"
    assert "model_output_port" in q["records"][0]["unmatched_fields"]


def test_broken_thermometry_below_absolute_zero_cannot_approve_a_cold_duty():
    r = capture(thermal=-40.0)
    assert run([r])["status"] == "UNKNOWN"
    assert any("절대영도" in x for x in run([r])["records"][0]["issues"])


def test_duplicate_acquisition_ids_and_numeric_copies_are_never_new_independent_validation():
    a = capture(role="calibration", serial="fit")
    assert run([a])["status"] == "UNKNOWN"
    b = copy.deepcopy(a)
    b.update(id="held", role="validation")
    with pytest.raises(InputValidationError, match="Conflicting"):
        de.merge_evidence({"captures": [a]}, {"captures": [b]})
    b["acquisition_id"] = "held-different-label"
    b["samples_csv"] = a["samples_csv"].replace("500.0", "5.00e2").replace("\n", "\r\n")
    assert run([a, b])["status"] == "UNKNOWN"
    independent = capture(serial="held", thermal=0.72)
    assert run([a, independent])["status"] == "PASS"
    bad = capture(role="calibration", thermal=1.3)
    assert run([bad])["status"] == "FAIL"


@pytest.mark.parametrize(
    "bad",
    [
        "early",
        "gap",
        "outside_dc",
        "rail",
        "no_source",
        "no_interpolation_source",
        "bad_clock",
        "unqualified",
        "old_serial",
    ],
)
def test_time_and_domain_coverage_and_acquisition_provenance(bad):
    kw = {}
    if bad == "early":
        kw["time_end"] = 29
    if bad == "gap":
        kw["skip"] = lambda t: t == 13
    if bad == "outside_dc":
        kw["dc_fn"] = lambda t: 611
    r = capture(**kw)
    if bad == "rail":
        r["metrology"]["channels"]["junction_C"]["linear_range"] = [60.0, 200.0]
    if bad == "no_source":
        r["source"] = ""
    if bad == "no_interpolation_source":
        r["metrology"]["interpolation_source"] = r["acquisition_id"]
    if bad == "bad_clock":
        r["metrology"]["time_error_s"] = 0.01  # no negative pre-roll or end guard
    if bad == "unqualified":
        r["metrology"]["qualified"] = False
    if bad == "old_serial":
        r["unit_id"] = ""
    q = run([r])
    assert q["status"] == "UNKNOWN"
    if bad == "gap":
        assert q["records"][0]["covered_s"] == 12.5
    if bad == "outside_dc":
        assert q["records"][0]["covered_s"] == 0


def test_actual_commanded_torque_and_speed_violations_have_units_and_sign():
    r = capture(torque_fn=lambda t: -300 if t < 15 else -240)
    q = run([r])
    assert q["status"] == "FAIL"
    assert q["witnesses"][0]["channel"] == "output_torque_Nm"
    assert q["witnesses"][0]["allowed_interval"] == [-308.0, -292.0]
    assert run([capture(speed_fn=lambda t: 490 if t >= 2 else 500)])["status"] == "FAIL"
    off = capture(torque_fn=lambda t: 0, dc_fn=lambda t: 650)
    assert run([off])["status"] == "UNKNOWN"


def test_repeated_profiles_respect_earlier_rest_phase_and_final_rest():
    p = condition(load_s=3, rest_s=2, cycles=2)

    def torque(t):
        phase = t % 5
        if t == 10:
            return 0
        if t >= 5 and phase < 0.5:
            return -300 * phase / 0.5
        if phase <= 3:
            return -300
        if phase < 3.5:
            return -300 * (1 - (phase - 3) / 0.5)
        return 0

    r = capture(spec=p, torque_fn=torque)
    ac = tolerance(transition_s=0.5)
    q = run([r], p, acceptance=ac)
    assert q["status"] == "PASS" and q["coverage"]["required_s"] == 10
    assert run([r], condition(load_s=3, rest_s=2, cycles=1), acceptance=ac)["status"] == "PASS"
    shorter = run([r], condition(load_s=2, rest_s=2, cycles=2), acceptance=ac)
    assert shorter["status"] == "UNKNOWN" and shorter["coverage"]["matched_prefix_s"] == 2
    assert run([r], condition(load_s=4, rest_s=2, cycles=2), acceptance=ac)["status"] == "UNKNOWN"
    truncated = capture(spec=p, torque_fn=torque, time_end=9)
    assert run([truncated], p, acceptance=ac)["status"] == "UNKNOWN"
    assert run([r], p, acceptance=tolerance(transition_s=2))["status"] == "UNKNOWN"
    assert run([capture(spec=p)], p, acceptance=ac)["status"] == "FAIL"


def test_one_sustained_load_point_cannot_substitute_for_alternating_thermal_history():
    r = capture()
    q = run([r], condition(load_s=5, rest_s=2, cycles=2))
    assert q["status"] == "UNKNOWN" and q["coverage"]["matched_prefix_s"] == 5


def test_deep_thermal_initialization_requires_physical_observations_of_internal_nodes():
    p = condition(
        initial={"kind": "node_temperatures", "nodes_C": {"winding": [60.0, 75.0], "junction": [60.0]}}
    )
    assert run([capture(spec=p)], p)["status"] == "UNKNOWN"
    p = condition(initial={"kind": "node_temperatures", "nodes_C": {"winding": [60.0], "junction": [60.0]}})
    assert run([capture(spec=p)], p)["status"] == "PASS"
    p = condition(initial={"kind": "steady_state_at", "speed_rpm": 500, "torque_Nm": 0})
    r = capture(spec=p)
    assert run([r], p)["status"] == "UNKNOWN"
    head, *data = r["samples_csv"].splitlines()
    prefix = [f"{t},500,0,600,60,65,60,60" for t in (-1.0, -0.5)]
    r["samples_csv"] = "\n".join([head, *prefix, *data]) + "\n"
    assert run([r], p)["status"] == "PASS"
    for wrong in (["500,0,0,-50,-50,-50,-50"], ["500,0,600,60,65,110,110"]):
        r["samples_csv"] = "\n".join([head, *(f"{t},{wrong[0]}" for t in (-1.0, -0.5)), *data]) + "\n"
        assert run([r], p)["status"] == "UNKNOWN"


def test_delivered_or_invalid_dc_domains_do_not_erase_a_preceding_verified_violation():
    r = capture(thermal=2, dc_fn=lambda t: 600 if t < 27 else 650)
    q = run([r])
    assert q["status"] == "FAIL" and q["witnesses"][0]["t_s"] < 27
    r = capture(thermal=2, dc_fn=lambda t: 600 if t < 5 else 650)
    assert run([r])["status"] == "UNKNOWN"


def test_true_raw_bytes_utf8_bom_and_line_endings_survive_merge_and_roundtrip(tmp_path):
    r = capture()
    blob = b"\xef\xbb\xbf" + r["samples_csv"].replace("\n", "\r\n").encode()
    archive = de.import_capture({"captures": []}, r, blob)
    cap = archive["captures"][0]
    assert cap["samples_csv"].encode() == blob
    assert cap["raw_sha256"] == hashlib.sha256(blob).hexdigest()
    assert de.merge_evidence(archive, archive) == archive
    saved = tmp_path / "trial.json"
    saved.write_text(json.dumps(archive, ensure_ascii=False))
    actual = run(json.loads(saved.read_text())["captures"])
    assert actual["records"][0]["source_sha256"] == cap["raw_sha256"] and actual["status"] == "PASS"
    cap["samples_csv"] = cap["samples_csv"].replace("500.0", "499.9")
    with pytest.raises(InputValidationError, match="SHA-256"):
        de.prepare_evidence(archive)


def test_demo_and_missing_conditions_no_fabricated_product_pass():
    e = de.example(KEY, condition(), identity=IDENTITY, port=PORT)
    q = run(e["captures"], model_status="FAIL")
    assert q["observed_status"] == "PASS" and q["status"] == "UNKNOWN"
    assert q["model_observation_conflict"] and not q["model_conflict"]
    e["captures"][0]["origin"] = "measured"
    e["captures"][0]["metrology"]["qualified"] = True
    assert run(e["captures"])["status"] == "UNKNOWN"
    for k in ("torque_Nm", "dc_V", "load_s", "cycles", "initial"):
        assert run([capture()], condition(**{k: None}))["status"] == "UNKNOWN"


@pytest.mark.parametrize(
    "bad", ["timestamp", "nan", "csv", "unit", "negative_error", "reused_id", "bad_src_ref", "utf8"]
)
def test_damaged_archives_fail_early_even_before_opening_that_operating_cell(bad):
    r = capture()
    if bad == "timestamp":
        r["samples_csv"] += "0,0,0,600,60,65,60,60\n"
    elif bad == "nan":
        r["samples_csv"] = r["samples_csv"].replace("65.0", "nan")
    elif bad == "csv":
        r["samples_csv"] = r["samples_csv"].replace("output_speed_rpm", "phase_hz")
    elif bad == "unit":
        r["metrology"]["channels"]["dc_V"]["linear_range"] = [610, 600]
    elif bad == "negative_error":
        r["metrology"]["channels"]["oil_C"]["error"] = -1
    elif bad == "reused_id":
        b = copy.deepcopy(r)
        b["source"] = "Another run.csv"
        with pytest.raises(InputValidationError, match="Conflicting"):
            de.merge_evidence({"captures": [r]}, {"captures": [b]})
        return
    elif bad == "bad_src_ref":
        r["raw_sha256"] = "0" * 64
    elif bad == "utf8":
        with pytest.raises(InputValidationError):
            de.import_capture({"captures": []}, r, b"\xff\xfe")
        return
    with pytest.raises(InputValidationError):
        run([r], condition(torque_Nm=123))


def test_indexed_map_compares_only_matching_design_and_fixed_condition(monkeypatch):
    real = capture()
    others = []
    for j in range(160):
        spec = condition(load_s=1, speed_rpm=1000 + j)
        r = capture(spec=spec, serial=f"other-{j}")
        if j % 2:
            r["design_key"] = fingerprint("OTHER-BOM-" + str(j))
        others.append(r)
    archive = de.prepare_evidence({"captures": [*others, real]})
    args = {
        "model_status": "PASS",
        "limits": LIMITS,
        "design_origin": "supplier",
        "acceptance": tolerance(),
        "identity": IDENTITY,
    }
    full = de.assess(archive, KEY, condition(), **args)
    calls = []
    original = de._trial

    def counted(*args):
        calls.append(args[0].meta["id"])
        return original(*args)

    monkeypatch.setattr(de, "_trial", counted)
    compact = de.assess(archive, KEY, condition(), compact=True, **args)
    assert calls == [real["id"]]
    assert (compact["archive_count"], compact["unrelated_count"], compact["other_design_count"]) == (
        161,
        160,
        80,
    )
    assert {k: v for k, v in compact.items() if k != "records"} == {
        k: v for k, v in full.items() if k != "records"
    }
    assert compact["records"] == [r for r in full["records"] if r["matched"]]
    assert len(json.dumps(compact)) < len(json.dumps(full)) / 10


def test_other_complete_validation_can_keep_the_point_open_while_shorter_success_can_later_be_extended():
    r1, r2 = capture(serial="cool"), capture(serial="maybe", thermal=40 / 35)
    q = run([r1, r2])
    assert q["status"] == "UNKNOWN" and q["unresolved_validation_ids"] == [r2["id"]]
    assert q["validated_ids"] == [r1["id"]]
    assert run([r1, capture(serial="short", time_end=31)])["status"] == "PASS"


def test_extra_loading_or_unmodelled_conditions_cannot_be_ignored():
    with pytest.raises(InputValidationError, match="condition"):
        run([capture()], condition(rest_torque_Nm=25))
    with pytest.raises(InputValidationError, match="initial"):
        run([capture()], condition(initial={"kind": "equilibrium", "junction_C": 110}))


@pytest.mark.parametrize(
    "replacement",
    [
        {"measurement_of": "case"},
        {"method": "ECU_model"},
        {"source": None},
        {"source": "ACQ-01"},
    ],
)
def test_raw_temperatures_require_evidence_of_the_actual_physical_target(replacement):
    r = capture()
    r["metrology"]["channels"]["junction_C"].update(replacement)
    q = run([r])
    assert q["status"] == "UNKNOWN" and q["observed_status"] == "PASS" and q["witnesses"] == []
    assert q["records"][0]["unverified_thermal_channels"] == ["junction_C"]
    assert "계측 대상" in q["next_action"]


def test_only_actual_measured_violations_can_disprove_the_same_workload():
    r = capture(thermal=2)
    meta = r["metrology"]["channels"]["winding_C"]
    del meta["method"], meta["measurement_of"], meta["source"]
    q = run([r])
    assert q["observed_status"] == "FAIL" and q["status"] == "UNKNOWN" and q["witnesses"] == []
    q = run([r, capture(serial="independent")])
    assert q["status"] == "PASS" and q["failed_ids"] == [] and q["validated_ids"] == ["R-independent"]
    r["samples_csv"] = r["samples_csv"].replace(",-300.0,", ",600.0,")
    q = run([r])
    assert q["status"] == "FAIL" and {w["channel"] for w in q["witnesses"]} == {"output_torque_Nm"}


def test_relabelled_company_model_counterexample_cannot_be_reported_as_a_physical_failure():
    digital = capture(serial="modelled", thermal=2)
    digital["origin"] = "company_model"
    copied = copy.deepcopy(digital)
    copied.update(origin="measured", id="relabelled", acquisition_id="relabelled")
    q = run([digital, copied])
    assert q["status"] == "UNKNOWN" and q["observed_status"] == "FAIL" and q["witnesses"] == []


def test_lookup_suggests_nominal_and_measured_end_time_without_qualifying_the_gap():
    handoff = condition(load_s=40)
    r = capture(spec=handoff, time_end=35)
    other = capture(spec=condition(speed_rpm=-500, load_s=45), serial="other")
    repeat = capture(spec=condition(load_s=22, rest_s=1, cycles=2), serial="cyclic")
    r["metrology"]["time_error_s"] = 0.1
    archive = de.prepare_evidence({"captures": [r, other, repeat]})
    args = {"identity": IDENTITY, "port": PORT}
    assert de.candidate_holds(archive, KEY, condition(load_s=None), **args) == {34.9, 40}
    assert de.candidate_holds(archive, KEY, condition(rest_s=1, cycles=2), **args) == {22}
    assert de.candidate_holds(archive, KEY, condition(), identity=IDENTITY, port="wheel") == set()
    assert run([r], condition(load_s=34.9))["status"] == "UNKNOWN"  # No pre-roll for the ±0.1 s clock error.


def test_bracketing_samples_cannot_fill_an_entire_empty_shaft_tracking_window():
    p = condition(load_s=0.2, rest_s=0.2)
    r = capture(spec=p, time_end=0.5, torque_fn=lambda t: -300 if t == 0 else 0)
    q = run([r], p, acceptance=tolerance(transition_s=0.1, torque_Nm=1000))
    assert q["status"] == "UNKNOWN" and any(
        "측정 샘플이 없습니다" in issue for issue in q["records"][0]["issues"]
    )
