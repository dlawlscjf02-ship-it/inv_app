#!/usr/bin/env python3
"""Independent synthetic acceptance of a product's finite-duty operating envelope.

The thermal oracle uses the geometric solution at a pulse endpoint. It does
not call the workbench thermal solver, loss allocator or search algorithm.
Run this file with --help for commands and output paths.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import time
from pathlib import Path

ORIGINAL = "16135360d697865f5ffaf177198b1bf7f861644a"
BLIND_PLAN = "1fcedd217f24be16ed960a228655cebce99fa3682ee1bf2d3294d142e294ab93"
KIND = "duty_envelope"


def write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def stable_hash(data) -> str:
    serialized = json.dumps(data, allow_nan=False, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode()).hexdigest()


def source():
    from traction_workbench.studies.workbook import runtime

    return runtime()


def peak_endpoints(load_A, on_s, rest_s, count, coolant_C, initial_C) -> list[float]:
    # One Foster branch, R=.1 K/W, tau=20s, RL=Rs*1.5=.08 W/A^2. Zero heat in rest.
    a = math.exp(-on_s / 20)
    b = math.exp(-rest_s / 20)
    loss_W = 0.08 * load_A**2
    return [
        coolant_C
        + (initial_C - coolant_C) * a * (a * b) ** (j - 1)
        + 0.1 * loss_W * (1 - a) * (1 - (a * b) ** j) / (1 - a * b)
        for j in range(1, count + 1)
    ]


def load_protocol(path):
    assert hashlib.sha256(path.read_bytes()).hexdigest() == BLIND_PLAN, "independent preregistration hash mismatch"
    plan = json.loads(path.read_bytes())
    for case in plan["cases"]:
        observed = peak_endpoints(
            case["load_A"],
            case["on_s"],
            case["rest_s"],
            case["repetitions"],
            case["coolant_C"],
            case["initial_C"],
        )
        assert observed == case["pulse_end_C"]
        assert max(*observed, case["initial_C"]) == case["highest_C"]
    return plan


def shared_workload(out):
    """0.7.0 public workload that remains identical on the later release."""
    import resource

    from traction_workbench.project import builtin_project
    from traction_workbench.studies import inverse_design
    from traction_workbench.studies.workbook import Study

    study = Study(builtin_project())
    body = inverse_design.example()
    study.set_task("inverse_design", body)
    started_cpu = time.process_time()
    started = time.perf_counter()
    result = study.run("inverse_design", fresh=True)["result"]
    wall = time.perf_counter() - started
    cpu = time.process_time() - started_cpu
    rows = [(row["candidate_id"], row["line_id"], row["status"], row["metrics"]) for row in result["rows"]]
    assert len(rows) == 72 and result["combination_count"] == 24
    assert result["feasible"] == ["M140 / I280 / G9 / C30"]
    write(
        out,
        {
            "workload": "public Study.run inverse_design(fresh=True), shipped 24 x 3 example",
            "runtime": source(),
            "input_sha256": stable_hash(body),
            "observations_sha256": stable_hash(rows),
            "wall_s": wall,
            "process_cpu_s": cpu,
            "peak_RSS_MiB": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024,
            "candidate_count": 24,
            "operating_point_count": len(rows),
            "feasible": result["feasible"],
            "condition": {
                "logical_CPU": sorted(os.sched_getaffinity(0)),
                "OPENBLAS_NUM_THREADS": os.environ.get("OPENBLAS_NUM_THREADS"),
                "OMP_NUM_THREADS": os.environ.get("OMP_NUM_THREADS"),
            },
        },
    )


def test_catalog(project):
    from traction_workbench.studies import inverse_design

    base = inverse_design.example(project)
    catalog = inverse_design.selected_catalog(base, "M140 / I280 / G9 / C30")
    motor = catalog["motors"][0]
    inverter = catalog["inverters"][0]
    cooling = catalog["cooling"][0]
    motor["motor"]["Rs"]["value"] = 0.08 / 1.5
    model = cooling["model"]
    model["uncertainty_K"] = 0.0
    model["uncertainty_basis"] = "Manufactured exact first-order reference"
    model["validity"]["coolant_temp_C"] = [45.0, 70.0]
    node = next(n for n in model["nodes"] if n["id"] == "winding")
    node.update(R_K_per_W=[0.1], tau_s=[20.0], limit_C=95.0)
    cooling["bindings"] = [inverse_design.cooling_binding(motor, inverter, model)]
    return catalog


def axle_torque(load_A):
    # Electromagnetic shaft torque times the motoring ratio and gear efficiency.
    return 1.5 * 4 * 0.105 * load_A * 9 * 0.96


def output_condition(case):
    initial = {"kind": "equilibrium"}
    if case["initial_C"] != case["coolant_C"]:
        # Steady preload makes a known hot start without treating Foster terms as physical thermometers.
        preheat_A = math.sqrt((case["initial_C"] - case["coolant_C"]) / (0.1 * 0.08))
        initial = {
            "kind": "steady_state_at",
            "torque_Nm": axle_torque(preheat_A),
            "speed_rpm": 100.0,
        }
    return {
        "speed_rpm": 100.0,
        "torque_Nm": axle_torque(case["load_A"]),
        "dc_V": 600.0,
        "coolant_C": case["coolant_C"],
        "oil_C": 65.0,
        "rest_s": case["rest_s"],
        "cycles": case["repetitions"],
        "initial": initial,
        "load_s": case["on_s"],
    }


def historical_finite_cycles(plan):
    from traction_workbench.extensions.thermal_cycle import (
        Feedback,
        InitialState,
        LoadPhase,
        repeated_load,
    )
    from traction_workbench.io import drive_from_dict
    from traction_workbench.parsers import thermal_model_from_dict
    from traction_workbench.project import builtin_project
    from traction_workbench.scenario import DcSourceLimits, Scenario
    from traction_workbench.studies import inverse_design

    project = builtin_project()
    source_body = inverse_design.example(project)
    source_body["catalog"] = test_catalog(project)
    _, product = inverse_design.configuration(source_body, project, "M140 / I280 / G9 / C30")
    drive = drive_from_dict(product.data("drive"))
    # At these low speeds and currents neither finite manufactured DC bound can bind.
    dc = DcSourceLimits(160_000, 100_000, 320, 200, source="Manufactured QA source")
    rows = []
    for c in plan["cases"]:
        init = output_condition(c)["initial"]
        if init["kind"] == "steady_state_at":
            init = InitialState("steady_state_at", init["torque_Nm"] / (9 * 0.96), 900.0)
        else:
            init = InitialState()
        model = thermal_model_from_dict(product.data("thermal"), c["coolant_C"])
        scenario = Scenario(
            "Independent 100 rpm output duty",
            900.0,
            600.0,
            dc,
            coolant_temp_C=c["coolant_C"],
        )
        shaft = axle_torque(c["load_A"]) / (9 * 0.96)
        phases = [LoadPhase(shaft, 900.0, c["on_s"], "load")]
        if c["rest_s"] > 0:
            phases.append(LoadPhase(0.0, 900.0, c["rest_s"], "rest"))
        observed = repeated_load(
            drive,
            scenario,
            model,
            phases,
            c["repetitions"],
            initial=init,
            feedback=Feedback(False),
            allowed=False,
        )
        peak = max(cycle["peak_C"]["winding"] for cycle in observed["per_cycle"])
        simulated = len(observed["per_cycle"])
        direct_oracle = max(c["initial_C"], *c["pulse_end_C"][:simulated])
        assert abs(peak - direct_oracle) < 1e-7, (c["id"], peak, direct_oracle)
        periodic_C = observed["periodic"].get("peak_C", {}).get("winding")
        if simulated < c["repetitions"]:
            assert observed["periodic"]["reached"] and periodic_C >= c["highest_C"] - 1e-7
        rows.append(
            {
                "id": c["id"],
                "requested_cycles": c["repetitions"],
                "directly_simulated_cycles": simulated,
                "directly_simulated_peak_C": peak,
                "direct_simulation_oracle_C": direct_oracle,
                "requested_finite_oracle_C": c["highest_C"],
                "asymptotic_periodic_C": periodic_C,
            }
        )
    return rows


def baseline(out, protocol):
    from traction_workbench.errors import InputValidationError
    from traction_workbench.project import builtin_project
    from traction_workbench.studies.workbook import Study

    plan = load_protocol(protocol)
    env = source()
    assert env["source_revision"] == ORIGINAL and not env["dirty"]
    old = Study(builtin_project())
    try:
        old.set_task(KIND, {"schema": "twb-duty-envelope/1"})
    except InputValidationError as error:
        message = str(error)
    else:
        raise AssertionError("0.7.0 unexpectedly admitted the new product-envelope study")
    # This existing release allows evaluation of a repeated physical load independently.
    from traction_workbench import api

    repeated = api.thermal_cycle({"cycles": 3})
    assert repeated["cycles_requested"] == 3 and len(repeated["per_cycle"]) >= 1
    write(
        out,
        {
            "runtime": env,
            "body_kind": KIND,
            "study_input_rejection": message,
            "existing_thermal_cycle_example": {
                "cycles_requested": 3,
                "cycles_run": repeated["cycles_run"],
                "peak_C_per_cycle": [row["peak_C"] for row in repeated["per_cycle"]],
            },
            "underlying_thermal_solver_vs_independent_oracle": historical_finite_cycles(plan),
            "pending_study_decision_count": len(plan["cases"]),
            "preregistration_sha256": BLIND_PLAN,
        },
    )


def bench_controls(design_key, condition):
    """Manufactured records test qualification logic. None are field or lab acquisitions."""
    import copy

    from traction_workbench.studies import duty_evidence as evidence
    from traction_workbench.studies.supplier_offer import OUTPUT_PORT

    p = dict(condition, rest_s=0.0, cycles=1)
    identity = {"assembly_revision": "HW-A", "control_revision": "SW-A"}
    acceptance = {
        "origin": "customer",
        "source": "QA manufactured allowable ranges, no customer approval",
        "port": OUTPUT_PORT,
        "speed_rpm": 2.0,
        "torque_Nm": 3.0,
        "dc_V": 4.0,
        "coolant_C": 1.0,
        "oil_C": 1.0,
        "initial_C": 1.0,
        "transition_s": 0.1,
    }
    limits = {"winding_C": 95.0, "junction_C": 145.0}
    capture = evidence.capture_template(design_key, p, identity=identity, port=OUTPUT_PORT)
    capture.update(
        id="fake-bench-01",
        acquisition_id="qa-acq-01",
        unit_id="TEST-ONLY-UNIT",
        origin="measured",
        source="Manufactured CSV to exercise source contract; never a real bench",
        setup_basis="Declared synthetic HW-A and SW-A",
        initial_basis="Manufactured equilibrium at 50 C",
        load_basis="Synthetic 544.32 Nm command, external time zero",
        clock_basis="Manufactured common channel clock",
    )
    metrology = capture["metrology"]
    metrology.update(
        qualified=True,
        source="QA synthetic calibration statement",
        interpolation_source="QA manufactured piecewise linear interpolation residual",
        time_error_s=0.0,
        max_gap_s=0.201,
    )
    for chan, bounds in zip(
        evidence.CHANNELS,
        [
            (-500, 500),
            (-2000, 2000),
            (0, 900),
            (-50, 150),
            (-50, 150),
            (-50, 190),
            (-50, 190),
        ],
    ):
        sensor = metrology["channels"][chan]
        sensor.update(error=0.1, interpolation_error=0.1, linear_range=list(bounds))
        if chan in ("winding_C", "junction_C"):
            sensor.update(
                measurement_of=chan.removesuffix("_C"),
                method="direct",
                source=f"Test double for independent {chan} metrology. No physical instrument used.",
            )

    def signal(overwrite=None, times=None):
        lines = [",".join(evidence.COLUMNS)]
        steps = times if times is not None else [-0.2, *(i / 5.0 for i in range(51)), 10.2]
        for t in steps:
            tw = 50.0 + (80.0 * (1.0 - math.exp(-max(0.0, t) / 20.0)))
            if overwrite is not None and t == 6.0:
                tw = overwrite
            row = [
                t,
                100.0,
                p["torque_Nm"] if t >= 0.0 else 0.0,
                600.0,
                50.0,
                65.0,
                tw,
                50.0 + max(0, t) * 0.05,
            ]
            lines.append(",".join(format(v, ".15g") for v in row))
        return "\n".join(lines) + "\n"

    capture["samples_csv"] = signal()
    rows = []

    def check(
        label,
        expected,
        *,
        archives=None,
        q=None,
        key=None,
        ids=None,
        bands=None,
        design_origin="supplier",
        model="PASS",
        witness=False,
    ):
        result = evidence.assess(
            {"captures": [capture] if archives is None else archives},
            key or design_key,
            q or p,
            model_status=model,
            limits=limits,
            design_origin=design_origin,
            acceptance=bands or acceptance,
            identity=identity if ids is None else ids,
        )
        status = result["status"]
        rows.append(
            {
                "id": label,
                "expected": expected,
                "status": status,
                "raw_status": result["observed_status"],
                "model_conflict": result["model_conflict"],
                "matched_ids": result["matched_ids"],
                "witness_count": len(result["witnesses"]),
            }
        )
        assert status == expected and (not witness or result["witnesses"]), (
            label,
            result,
        )
        return result

    positive = check("independent_pass_control", "PASS")
    failed = {**capture, "samples_csv": signal(97.0)}
    over = check("measured_violation_vs_model_pass", "FAIL", archives=[failed], witness=True)
    assert over["model_conflict"] and not positive["model_conflict"]
    check(
        "sensor_and_interpolation_intersect_temperature_limit",
        "UNKNOWN",
        archives=[{**capture, "samples_csv": signal(95.03)}],
    )
    check(
        "explicit_synthetic_record",
        "UNKNOWN",
        archives=[{**capture, "origin": "synthetic"}],
    )
    check("explicit_synthetic_design", "UNKNOWN", design_origin="synthetic")
    check("synthetic_acceptance", "UNKNOWN", bands={**acceptance, "origin": "synthetic"})
    check(
        "missing_mechanical_acceptance_basis",
        "UNKNOWN",
        bands={**acceptance, "source": ""},
    )
    check("different_assembly_key", "UNKNOWN", key="3" * 64)
    check("changed_hardware", "UNKNOWN", ids={**identity, "assembly_revision": "HW-B"})
    check("changed_control", "UNKNOWN", ids={**identity, "control_revision": "SW-B"})
    check("strictly_shorter_matching_prefix", "PASS", q={**p, "load_s": 5.0})
    check(
        "partial_but_decisive_temperature_witness",
        "FAIL",
        archives=[failed],
        q={**p, "cycles": 2},
        witness=True,
    )
    check(
        "untested_intermediate_torque",
        "UNKNOWN",
        q={**p, "torque_Nm": p["torque_Nm"] * 0.9},
    )
    check(
        "wrong_actual_coolant_via_independent_channel",
        "UNKNOWN",
        archives=[
            {
                **capture,
                "samples_csv": capture["samples_csv"].replace(",600,50,65,", ",600,68,65,"),
            }
        ],
    )
    check("changed_sign", "UNKNOWN", q={**p, "torque_Nm": -p["torque_Nm"]})
    check("changed_loaded_dc", "UNKNOWN", q={**p, "dc_V": 610.0})
    check("hot_coolant", "UNKNOWN", q={**p, "coolant_C": 65.0})
    check(
        "hot_initial",
        "UNKNOWN",
        q={
            **p,
            "initial": {
                "kind": "node_temperatures",
                "nodes_C": {"winding": [75.0], "junction": [75.0]},
            },
        },
    )
    check("requested_repetition_doubles_duration", "UNKNOWN", q={**p, "cycles": 2})
    check("changed_rest_schedule", "UNKNOWN", q={**p, "rest_s": 1.0})
    check(
        "captured_before_final_sample",
        "UNKNOWN",
        archives=[{**capture, "samples_csv": signal(times=[i / 5 for i in range(41)])}],
    )
    check(
        "recorded_internal_gap",
        "UNKNOWN",
        archives=[
            {
                **capture,
                "samples_csv": signal(times=[i / 5 for i in range(51) if not 10 <= i < 15]),
            }
        ],
    )
    check(
        "calibration_cannot_validate_itself",
        "UNKNOWN",
        archives=[{**capture, "role": "calibration"}],
    )
    check(
        "duplicate_raw_record_cannot_be_a_holdout",
        "UNKNOWN",
        archives=[
            {**capture, "role": "calibration"},
            {**capture, "id": "label-b", "acquisition_id": "copy-of-a"},
        ],
    )
    unqualified = copy.deepcopy(capture)
    unqualified["metrology"]["qualified"] = False
    check("unqualified_metrology", "UNKNOWN", archives=[unqualified])
    return rows, capture, acceptance


def library_recovery(capture):
    """Terminate only a disposable writer when it is about to replace the team's test library."""
    import subprocess
    import sys
    import tempfile

    from traction_workbench.studies.duty_workflow import merge_evidence, save_library

    with tempfile.TemporaryDirectory(prefix="duty-library-test-") as folder:
        directory = Path(folder)
        path = directory / "qa-library.json"
        source = {"evidence": {"captures": [capture]}}
        first = save_library(source, path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        newer = {
            **capture,
            "id": "another-id",
            "acquisition_id": "another-acquisition",
            "samples_csv": capture["samples_csv"].replace("600,50,65", "599.9,50,65"),
        }
        update = {"evidence": {"captures": [newer]}}
        request = directory / "second.json"
        write(request, update)
        script = """import json, os, sys
from pathlib import Path
from traction_workbench.studies import duty_workflow as workflow
workflow.write_file = lambda *_args: os._exit(17)
workflow.save_library(json.loads(Path(sys.argv[1]).read_bytes()), Path(sys.argv[2]))
"""
        child = subprocess.run([sys.executable, "-c", script, str(request), str(path)], timeout=30)
        assert child.returncode == 17 and digest == hashlib.sha256(path.read_bytes()).hexdigest()
        recovered = save_library(update, path)
        again = save_library(update, path)
        assert recovered == again
        assert recovered["evidence"]["captures"] == [capture, newer]
        assert merge_evidence({}, first)["evidence"]["captures"] == [capture]
        return {
            "failed_process_exit_code": child.returncode,
            "original_retained": True,
            "retry_merged_acquisitions": len(recovered["evidence"]["captures"]),
            "idempotent_second_write": True,
        }


def evaluate_protocol(protocol, out):
    from copy import deepcopy

    from traction_workbench.errors import InputValidationError
    from traction_workbench.project import builtin_project
    from traction_workbench.studies import (
        duty_envelope,
        duty_physics,
        duty_review,
        inverse_design,
    )

    plan = load_protocol(protocol)
    project = builtin_project()
    design = {
        "id": "QA-AX-01",
        "revision": "HW-A",
        "catalog": test_catalog(project),
        "control": {
            "policy": "minimum_current",
            "current_limit_A_peak": None,
            "revision": "SW-A",
        },
    }
    improved = deepcopy(design)
    improved["id"] = "QA-AX-COOL"
    improved["revision"] = "HW-B"
    cooling = improved["catalog"]["cooling"][0]
    cooling["model"]["nodes"][0]["R_K_per_W"] = [0.05]
    cooling["bindings"] = [
        inverse_design.cooling_binding(
            improved["catalog"]["motors"][0],
            improved["catalog"]["inverters"][0],
            cooling["model"],
        )
    ]
    capped = deepcopy(design)
    capped["id"] = "QA-AX-80A"
    capped["control"] = {
        "policy": "minimum_current",
        "current_limit_A_peak": 80.0,
        "revision": "SW-B",
    }
    cases = deepcopy(plan["cases"])
    for name, delta in (("BELOW-REST-BOUNDARY", -0.01), ("ABOVE-REST-BOUNDARY", 0.01)):
        c = {
            **cases[1],
            "id": name,
            "rest_s": plan["boundaries"]["minimum_rest_after_first_100A_10s_for_second_s"] + delta,
        }
        vals = peak_endpoints(
            c["load_A"],
            c["on_s"],
            c["rest_s"],
            c["repetitions"],
            c["coolant_C"],
            c["initial_C"],
        )
        c.update(
            highest_C=max(c["initial_C"], *vals),
            model_thermal_decision="FAIL" if delta < 0 else "PASS",
        )
        cases.append(c)
    for name, delta in (("BELOW-TIME-BOUNDARY", -0.01), ("ABOVE-TIME-BOUNDARY", 0.01)):
        c = {
            **cases[0],
            "id": name,
            "on_s": plan["boundaries"]["single_cold_time_at_100A_s"] + delta,
        }
        vals = peak_endpoints(
            c["load_A"],
            c["on_s"],
            c["rest_s"],
            c["repetitions"],
            c["coolant_C"],
            c["initial_C"],
        )
        c.update(
            highest_C=max(c["initial_C"], *vals),
            model_thermal_decision="PASS" if delta < 0 else "FAIL",
        )
        cases.append(c)
    base_profile = output_condition(cases[0])
    base_profile.pop("load_s")
    body = {
        "schema": "twb-duty-envelope/1",
        "designs": [design, improved, capped],
        "baseline_id": design["id"],
        "profiles": [{**base_profile, "id": "single"}],
        "durations_s": [10.0, 20.0],
        "resolution_s": 2.0,
        "queries": [{**output_condition(c), "id": c["id"]} for c in cases],
        "evidence": {"captures": []},
    }
    t0 = time.perf_counter()
    result = duty_envelope.evaluate(body, project)
    analysis_elapsed_s = time.perf_counter() - t0
    queries = {row["id"]: row for row in result["queries"]}
    rows = []
    for c in cases:
        raw = queries[c["id"]]["results"][0]
        actual = raw["metrics"]["winding_peak_C"]
        assert abs(actual - c["highest_C"]) < 1.0e-8 and raw["status"] == c["model_thermal_decision"], (
            c["id"],
            raw,
        )
        assert raw["evidence"]["status"] == "UNKNOWN" and raw["evidence"]["observed_status"] == "UNKNOWN"
        rows.append(
            {
                "id": c["id"],
                "expected": c["model_thermal_decision"],
                "actual": raw["status"],
                "highest_C": actual,
                "oracle_C": c["highest_C"],
                "absolute_difference_K": abs(actual - c["highest_C"]),
                "limiter": raw["limiter"],
                "tested_hardware_status": raw["evidence"]["status"],
            }
        )
    crossing = queries["COLD-2-SHORT"]["results"][0]["first_limit"]
    initial_second = 50 + (cases[0]["highest_C"] - 50) * math.exp(-3.0 / 20.0)
    expected_crossing = 13 - 20 * math.log((130 - 95) / (130 - initial_second))
    assert (
        crossing["cycle"] == 2
        and crossing["phase"] == "load"
        and abs(crossing["time_s"] - expected_crossing) < 1.0e-8
    )
    alternatives = {}
    for name, expected in {
        "COLD-1": ("common_pass", "lost"),
        "COLD-2-SHORT": ("gained", "common_fail"),
    }.items():
        comps = queries[name]["comparisons"]
        actual = tuple(row["category"] for row in comps)
        assert actual == expected, (name, comps)
        alternatives[name] = comps
    boundary = next(e for e in result["boundaries"] if e["design_id"] == design["id"])
    analytic = plan["boundaries"]["single_cold_time_at_100A_s"]
    assert any(
        t["low_status"] == "PASS" and t["high_status"] == "FAIL" and t["low_s"] < analytic < t["high_s"]
        for t in boundary["transitions"]
    )
    old_short_cut = deepcopy(design)
    c = old_short_cut["catalog"]
    m = c["cooling"][0]["model"]
    m["nodes"][0]["limit_C"] = 90.505
    c["cooling"][0]["bindings"] = [inverse_design.cooling_binding(c["motors"][0], c["inverters"][0], m)]
    finite = duty_physics.prepare(project, old_short_cut).evaluate(output_condition(cases[4]))
    assert finite["status"] == "FAIL" and abs(finite["metrics"]["winding_peak_C"] - 90.51343091278561) < 1.0e-8
    band = deepcopy(design)
    c = band["catalog"]
    m = c["cooling"][0]["model"]
    m["uncertainty_K"] = 0.1
    c["cooling"][0]["bindings"] = [inverse_design.cooling_binding(c["motors"][0], c["inverters"][0], m)]
    ambiguous = duty_physics.prepare(project, band).evaluate(output_condition(cases[-1]))
    assert ambiguous["status"] == "UNKNOWN", ambiguous["checks"]
    point = output_condition(cases[0])
    controls, manufactured_capture, _ = bench_controls(queries[cases[0]["id"]]["results"][0]["design_key"], point)
    recovery = library_recovery(manufactured_capture)
    invalid = {}
    for field, value in (("rest_s", -1), ("cycles", 0), ("dc_V", float("nan"))):
        changed = deepcopy(body)
        changed["queries"] = [{**point, "id": "invalid", field: value}]
        try:
            candidate = duty_envelope.evaluate(changed, project)["queries"][0]["results"]
        except InputValidationError as exc:
            invalid[field] = {"outcome": "INPUT_REJECTED", "field": exc.field}
        else:
            assert all(row["status"] == "UNKNOWN" for row in candidate)
            invalid[field] = {"outcome": "UNKNOWN"}
    absent = deepcopy(body)
    absent["queries"] = [{**point, "id": "missing-torque", "torque_Nm": None}]
    partial = duty_envelope.evaluate(absent, project)
    assert all(row["status"] == "UNKNOWN" for row in partial["queries"][0]["results"])
    html = duty_review.html(partial)
    assert "missing-torque" in html and len(html) > 500

    def statuses(collection, col):
        return {status: sum(row[col] == status for row in collection) for status in ("PASS", "FAIL", "UNKNOWN")}

    write(
        out,
        {
            "runtime": source(),
            "preregistered_sha256": BLIND_PLAN,
            "origin": "manufactured test only",
            "protocol_cases": rows,
            "model_expected_counts": statuses(rows, "expected"),
            "model_observed_counts": statuses(rows, "actual"),
            "model_false_accepts": sum(r["actual"] == "PASS" and r["expected"] != "PASS" for r in rows),
            "model_false_rejects": sum(r["actual"] == "FAIL" and r["expected"] != "FAIL" for r in rows),
            "bench_contract_controls": controls,
            "bench_expected_counts": statuses(controls, "expected"),
            "bench_observed_counts": statuses(controls, "status"),
            "bench_false_accepts": sum(r["status"] == "PASS" and r["expected"] != "PASS" for r in controls),
            "bench_false_rejects": sum(r["status"] == "FAIL" and r["expected"] != "FAIL" for r in controls),
            "bench_control_scope": "Inputs deliberately set a fake calibrated-source or fake customer declaration to exercise PASS and FAIL branches. No trial used a real customer or hardware.",
            "comparison_controls": alternatives,
            "sampled_threshold": boundary,
            "workload": {
                "elapsed_s": analysis_elapsed_s,
                "designs": len(result["designs"]),
                "queries": len(result["queries"]),
                "query_design_results": len(result["queries"]) * len(result["designs"]),
                "declared_conditions": len(result["cells"]),
                "evaluation_counts": result["stats"],
            },
            "first_limit": {"observed": crossing, "independent_s": expected_crossing},
            "library_recovery": recovery,
            "distinct_finite_vs_periodic": {
                "finite_peak_C": finite["metrics"]["winding_peak_C"],
                "limit_C": 90.505,
                "status": finite["status"],
            },
            "uncertainty_intersects": {
                "model_uncertainty_K": 0.1,
                "status": ambiguous["status"],
            },
            "invalid_inputs": invalid,
            "missing_torque_html_length": len(html),
        },
    )


def desktop_flow(out):
    import subprocess
    import sys
    import threading

    from PySide6.QtCore import QEventLoop, QTimer, Qt
    from PySide6.QtWidgets import QApplication, QDialogButtonBox
    from traction_workbench.desktop import theme
    from traction_workbench.desktop.main_window import MainWindow
    from traction_workbench.i18n import set_language

    out.mkdir(parents=True, exist_ok=True)
    set_language("ko")
    app = QApplication.instance() or QApplication([])
    app.setProperty("twb_selftest", True)
    theme.apply(app, "light")

    def new_window():
        w = MainWindow()
        w.resize(1440, 900)
        w.show()
        app.processEvents()
        assert not w.runner.synchronous
        return w, w.pages["study"]

    def worker(w, key, launch):
        completed, failed, threads, ticks = [], [], [], []
        loop = QEventLoop()
        timer, timeout = QTimer(), QTimer()
        timer.setTimerType(Qt.TimerType.PreciseTimer)
        timer.setInterval(20)
        timer.timeout.connect(lambda: ticks.append(time.perf_counter()))
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)

        def started(topic, _):
            if topic == key:
                w.runner.active[key].signals.result.connect(
                    lambda _: threads.append(threading.get_ident()),
                    Qt.ConnectionType.DirectConnection,
                )

        def done(topic, state):
            if topic == key:
                completed.append(state)
                loop.quit()

        def error(label, message, _trace):
            failed.append([label, message])

        w.runner.task_started.connect(started)
        w.runner.task_finished.connect(done)
        w.runner.failed.connect(error)
        t = time.perf_counter()
        timer.start()
        timeout.start(180000)
        launch()
        click = time.perf_counter()
        if not completed:
            loop.exec()
        end = time.perf_counter()
        timer.stop()
        timeout.stop()
        w.runner.task_started.disconnect(started)
        w.runner.task_finished.disconnect(done)
        w.runner.failed.disconnect(error)
        assert completed == ["ok"] and not failed, (key, completed, failed)
        assert len(threads) == 1 and threads[0] != threading.get_ident()
        moments = [t, *ticks, end]
        return {
            "worker_outside_GUI_thread": True,
            "total_s": end - t,
            "button_or_dialog_return_s": click - t,
            "heartbeat_period_ms": 20,
            "timer_ticks": len(ticks),
            "largest_event_interval_ms": 1.0e3 * max(b - a for a, b in zip(moments, moments[1:])),
        }

    def image(win, filename):
        app.processEvents()
        assert win.grab().save(str(out / filename))

    def cli(*args, json_output=True):
        argv = [
            sys.executable,
            "-m",
            "traction_workbench.cli",
            "study",
            *map(str, args),
        ]
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=240)
        assert proc.returncode == 0, (argv, proc.stderr)
        return json.loads(proc.stdout) if json_output else proc.stdout.strip()

    win, page = new_window()
    page.select_kind(KIND)
    page.example_btn.click()
    assert page.study.tasks[KIND]["input"]["schema"] == "twb-duty-envelope/1"
    times = {"public_example": worker(win, "study", page.run_btn.click)}
    first = page.study.latest(KIND)
    model = first["result"]["queries"][0]
    assert model["condition"]["load_s"] == 35 and [
        (r["status"], r["evidence"]["status"]) for r in model["results"]
    ] == [("FAIL", "UNKNOWN"), ("PASS", "UNKNOWN"), ("FAIL", "UNKNOWN")]
    assert page.duty_view.select_point("queries", model["id"], "C30")
    image(win, "independent-matrix.png")
    page.duty_view.show_plot.click()
    page.graph_metric.setCurrentIndex(page.graph_metric.findData("duration"))
    app.processEvents()
    axis = page.chart.figure.axes[0]
    xy = {tuple(map(float, p)) for coll in axis.collections for p in coll.get_offsets()}
    n = len(first["result"]["designs"])
    assert {(35.0, float(i)) for i in range(n)} <= xy, (
        "35 s query missing from rendered comparison",
        xy,
    )
    page._inspect_plot(35.0, 1.0)
    image(win, "independent-duration.png")
    page.tabs.setCurrentIndex(0)
    errors = []
    end_query = "QA · 36.5 s × 6"

    def edit():
        dialog = QApplication.activeModalWidget()
        try:
            assert "load_s" in dialog.fields and dialog.isVisible()
            dialog.fields["id"].setText(end_query)
            dialog.fields["load_s"].setText("36.5")
            image(dialog, "independent-query.png")
            dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).click()
            assert not dialog.isVisible(), dialog.error.text()
        except Exception as exc:
            errors.append(repr(exc))
            if dialog:
                dialog.reject()

    def new_query():
        QTimer.singleShot(0, edit)
        page.secondary.click()
        assert not errors, errors

    times["edited_query"] = worker(win, "study", new_query)
    second = page.study.latest(KIND)
    last = next(q for q in second["result"]["queries"] if q["id"] == end_query)
    assert last["condition"]["load_s"] == 36.5 and last["condition"]["cycles"] == 6 and first["id"] != second["id"]
    assert page.duty_view.select_point("queries", end_query, "C30")
    page.reason.setText("36.5초 6회 조건에서 냉각 대안을 시험할 근거를 확인. 하드웨어 측정은 별도로 보완.")
    page.disposition.setCurrentIndex(page.disposition.findData("adopt"))
    page.record_btn.click()
    assert page.study.choices[-1]["target"] == "C30"
    archive = out / "independent-duty.twb-study.json"
    assert page.save_study(archive)
    assert page.export_report(out / "independent-duty.html") and page.export_report(out / "independent-duty.csv")
    fresh, new_page = new_window()
    times["reopen_saved_study"] = worker(fresh, "study_open", lambda: new_page.request_open(str(archive)))
    assert [r["id"] for r in new_page.study.runs] == [first["id"], second["id"]]
    assert new_page.study.choices[-1] == page.study.choices[-1]
    before = hashlib.sha256(archive.read_bytes()).hexdigest()
    replays = [cli("replay", archive, r["id"]) for r in (first, second)]
    assert all(r["identical_record"] and r["equal_observations"] and not r["differences"] for r in replays)
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == before
    cli_report = out / "independent-CLI-review.html"
    cli("report", archive, cli_report, json_output=False)
    assert cli_report.read_bytes() == (out / "independent-duty.html").read_bytes()
    cli_csv = out / "independent-CLI-review.csv"
    cli("report", archive, cli_csv, json_output=False)
    assert cli_csv.read_bytes() == (out / "independent-duty.csv").read_bytes()
    assert end_query in cli_report.read_text()
    result = {
        "runtime": source(),
        "public_entry": "ordinary Qt controls, CLI cold replay and report",
        "record_selection": page.study.choices[-1],
        "plots": {
            "checked_exact_query_each_design": n,
            "selected_target_load_s": 35.0,
            "rendered_duration_points": len(xy),
            "axes": [axis.get_xlabel(), axis.get_ylabel()],
        },
        "timings": times,
        "archive_sha256": before,
        "cold_replays": replays,
        "byte_identical_cli_and_desktop_html": True,
        "byte_identical_cli_and_desktop_csv": True,
    }
    write(out / "independent-desktop.json", result)
    fresh.close()
    win.close()


def compare(before, after, out):
    import statistics

    sets = {
        tag: [json.loads(p.read_bytes()) for p in sorted(folder.glob("trial-*.json"))]
        for tag, folder in (("before", before), ("after", after))
    }
    assert all(len(rev) == 3 for rev in sets.values())
    trials = sets["before"] + sets["after"]
    equal = (
        "condition",
        "input_sha256",
        "observations_sha256",
        "candidate_count",
        "operating_point_count",
        "feasible",
    )
    assert all(all(row[k] == trials[0][k] for k in equal) for row in trials)
    assert all(not row["runtime"]["dirty"] for row in trials)
    stats = {
        tag: {
            k: {
                "median": statistics.median(r[k] for r in rev),
                "range": [min(r[k] for r in rev), max(r[k] for r in rev)],
            }
            for k in ("wall_s", "process_cpu_s", "peak_RSS_MiB")
        }
        for tag, rev in sets.items()
    }
    write(
        out,
        {
            "summary": stats,
            "trials": sets,
            "qualifier": "Synthetic common workload, fresh processes, shared Linux machine. No customer qualification, time saving or population error rate is estimated.",
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(required=True, dest="action")
    old = actions.add_parser("baseline")
    old.add_argument("protocol", type=Path)
    old.add_argument("out", type=Path)
    desktop = actions.add_parser("desktop")
    desktop.add_argument("out", type=Path)
    check = actions.add_parser("check")
    check.add_argument("protocol", type=Path)
    check.add_argument("out", type=Path)
    bench = actions.add_parser("benchmark")
    bench.add_argument("out", type=Path)
    stats = actions.add_parser("compare")
    stats.add_argument("before", type=Path)
    stats.add_argument("after", type=Path)
    stats.add_argument("out", type=Path)
    args = parser.parse_args()
    if args.action == "baseline":
        baseline(args.out, args.protocol)
    elif args.action == "benchmark":
        shared_workload(args.out)
    elif args.action == "check":
        evaluate_protocol(args.protocol, args.out)
    elif args.action == "desktop":
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        desktop_flow(args.out)
    elif args.action == "compare":
        compare(args.before, args.after, args.out)


if __name__ == "__main__":
    main()
