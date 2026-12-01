"""Blind supplier decision audit. See the immutable SHA-256 of the adjacent preregistration.

Use the same interpreter with PYTHONPATH pointing at the release under review. No lab
connection is made. Every engineering and commercial input is manufactured.
"""

import argparse
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import resource
import subprocess
import sys
import time


PROTOCOL = Path(__file__).with_name("pe_design_audit_protocol.json")
PROTOCOL_SHA = "7a769948fa4227e83d545d336b4877edb2e64210eba67cd9080dfda8061876b5"
ASSEMBLY = "M140 / I280 / G9 / C30"
HOT = "M140 / I280 / G9 / C140"


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


def protocol():
    raw = PROTOCOL.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == PROTOCOL_SHA, "preregistration changed"
    return json.loads(raw)


def source():
    import traction_workbench

    root = Path(traction_workbench.__file__).resolve().parents[2]

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(root), *args], text=True
        ).strip()

    return {
        "revision": git("rev-parse", "HEAD"),
        "worktree_status": git("status", "--short"),
        "python": platform.python_version(),
        "system": platform.platform(),
        "cpu_affinity": sorted(os.sched_getaffinity(0)),
        "protocol_sha256": PROTOCOL_SHA,
    }


def inputs(pr, project, *, open_clause=False, revision="A"):
    from traction_workbench.studies import inverse_design

    body = inverse_design.example(project)
    rfq = pr["rfq"]
    body["offer"].update(
        customer="독립 합성 공급 고객", rfq_id=rfq["id"], revision=revision
    )
    for raw, line in zip(rfq["operating_rows"], body["offer"]["lines"], strict=True):
        line.update(
            id=raw["id"],
            text="구조화된 감속기 출력축 요구를 충족한다.",
            evidence_ref=f"{rfq['id']} / {revision} / {raw['id']}",
            output_speed_rpm=raw["speed_rpm"],
            output_torque_Nm=raw["torque_Nm"],
        )
    if revision == "B":
        body["offer"]["lines"][0]["output_torque_Nm"] = rfq["change"]["new_launch_Nm"]
    if open_clause:
        # NVH is attached to HIGH, an unambiguously required static source row,
        # alongside its original numerical requirement. Never erase that row.
        body["offer"]["lines"][1]["open_clauses"] = [rfq["open_clause"]]
    return body


def duty_input(inv, pr, project):
    from traction_workbench.studies import duty_workflow

    body = duty_workflow.from_inverse(inv, HOT, ASSEMBLY, project)
    body["designs"].append(
        duty_workflow.catalog_design(
            inv, ASSEMBLY, label="C30 / 150A", current_limit_A=150.0
        )
    )
    c = pr["rfq"]["repeated"]
    body["queries"].append(
        {
            "id": "REPEAT",
            "load_s": c["load_s"],
            "rest_s": c["rest_s"],
            "cycles": c["count"],
            "speed_rpm": c["speed_rpm"],
            "torque_Nm": c["torque_Nm"],
            "dc_V": 600.0,
            "coolant_C": 65.0,
            "oil_C": 65.0,
            "initial": {"kind": "equilibrium"},
        }
    )
    return body


def bus_input(pr):
    from traction_workbench.studies import bus_energy

    f = pr["fault"]
    b = bus_energy.example("driving")
    t = f["sink_disconnect_ms"]
    b.update(
        initial_V=f["initial_V"],
        max_V=f["limit_V"],
        capacitance_uF=f["C_uF"],
        horizon_ms=t + f["horizon_after_open_ms"],
        basis="QA-EAX-58 synthetic loss of HV sink",
        corners=b["corners"][:1],
    )
    ports = {p["id"]: p for p in b["ports"]}
    ports["INV"]["schedule"][0]["power_W"] = f["regen_W"]
    ports["BAT"]["schedule"][0]["power_W"] = -f["regen_W"]
    ports["BAT"]["schedule"][1]["at_ms"] = t
    # Both mitigations actuate 1.5 ms after contact opening. The voltage trigger
    # occurs 1 ms after opening. The explicit delay is another 0.5 ms.
    trip = math.sqrt(
        f["initial_V"] ** 2 + 2 * 0.001 * f["regen_W"] / (f["C_uF"] * 1e-6)
    )
    b["candidates"] = [
        {"name": "BASE"},
        {"name": "DOUBLE-C", "capacitance_uF": 2 * f["C_uF"]},
        {
            "name": "CUT-TORQUE",
            "trip_V": trip,
            "delay_ms": 0.5,
            "regen_fraction": 0.0,
            "regen_torque_limit_Nm": 0.0,
        },
        {
            "name": "ABSORB-20kW",
            "trip_V": trip,
            "delay_ms": 0.5,
            "sink_port": "DUMP",
            "sink_power_W": 20000.0,
        },
    ]
    return b


def money_input(pr, units):
    from traction_workbench.studies import business_case

    c = pr["commercial"]
    b = business_case.example_revenue()
    b.update(currency=c["currency"], amount_scale=1)
    b["baseline"].update(
        revenue=str(c["last_year_closed_revenue"]),
        source="QA synthetic prior-period close",
    )
    b["confirmed"] = [
        {
            "id": "PO-KNOWN",
            "amount": str(c["confirmed_current_period"]),
            "source": "QA synthetic signed order for target period",
        }
    ]
    b["open"] = [
        {
            "id": "QA-EAX-58/A",
            "open_units": c["unawarded_opportunity_units"],
            "calloff_units": units,
            "unit_price": str(c["unit_price"]),
            "source": "QA synthetic opportunity and current-year call-off limit",
        }
    ]
    return b


def inverse_benchmark(pr, project):
    from traction_workbench.studies import inverse_design

    b = inputs(pr, project)
    wall = time.perf_counter()
    cpu = time.process_time()
    result = inverse_design.evaluate(b, project)
    elapsed = time.perf_counter() - wall
    used_cpu = time.process_time() - cpu
    return {
        "wall_s": elapsed,
        "cpu_s": used_cpu,
        "process_peak_RSS_KiB": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "input_digest": digest(b),
        "n_components": len(result["candidates"]),
        "n_point_decisions": len(result["rows"]),
        "winning_ids": result["feasible"],
        "engineering_semantics": digest(
            [
                (
                    c["id"],
                    c["status"],
                    [(p["line_id"], p["status"], p["metrics"]) for p in c["points"]],
                )
                for c in result["candidates"]
            ]
        ),
    }


class Findings:
    def __init__(self):
        self.rows = []

    def equal(self, name, actual, expected, *, tol=None):
        if tol is None:
            ok = actual == expected
        else:
            ok = (
                isinstance(actual, (int, float))
                and math.isfinite(actual)
                and abs(actual - expected) <= tol
            )
        self.rows.append(
            {
                "property": name,
                "expected": expected,
                "actual": actual,
                "absolute_tolerance": tol,
                "ok": ok,
            }
        )


def baseline(pr, project):
    from traction_workbench.studies import (
        inverse_design,
        duty_envelope,
        bus_energy,
        business_case,
    )

    check = Findings()
    results = {}
    for label, kwargs in [
        ("numeric-A", {}),
        ("all-A", {"open_clause": True}),
        ("numeric-B", {"revision": "B"}),
    ]:
        body = inputs(pr, project, **kwargs)
        inv = inverse_design.evaluate(body, project)
        candidates = {r["id"]: r for r in inv["candidates"]}
        results[label] = {
            "status": inv["status"],
            "feasible": inv["feasible"],
            "count": len(candidates),
            "states": {k: row["status"] for k, row in candidates.items()},
        }
        check.equal(
            label + " unique viable catalog",
            inv["feasible"],
            [ASSEMBLY] if label == "numeric-A" else [],
        )
        check.equal(
            label + " decision",
            inv["status"],
            {"numeric-A": "PASS", "all-A": "UNKNOWN", "numeric-B": "FAIL"}[label],
        )
        if label != "numeric-A":
            continue
        for actual, ref in zip(
            candidates[ASSEMBLY]["points"], pr["rfq"]["operating_rows"], strict=True
        ):
            m = actual["metrics"]
            for metric, independent, tolerance in [
                ("witness_current_peak_A", "peak_A", 0.0001),
                ("dc_power_W", "dc_W", 0.03),
                ("Pcu_W", "copper_W", 0.03),
                ("Pinv_W", "inverter_loss_W", 0.03),
                ("id_A_peak", "id_A", 0.0001),
                ("iq_A_peak", "iq_A", 0.0001),
                ("witness_motor_torque_Nm", "motor_shaft_Nm", 1e-6),
                ("motor_speed_rpm", "motor_rpm", 1e-6),
            ]:
                check.equal(
                    "numeric-A " + ref["id"] + " " + metric,
                    m.get(metric),
                    ref[independent],
                    tol=tolerance,
                )
        for name, metric, ref in [
            (ASSEMBLY, "winding_peak_C", "winding_C30_C"),
            (HOT, "winding_peak_C", "winding_C140_C"),
            (ASSEMBLY, "junction_peak_C", "junction_C"),
        ]:
            check.equal(
                "single " + name + " " + metric,
                candidates[name]["points"][0]["metrics"].get(metric),
                pr["rfq"]["operating_rows"][0][ref],
                tol=1e-6,
            )
        results["numeric-metric-keys"] = sorted(
            candidates[ASSEMBLY]["points"][0]["metrics"]
        )
    dut = duty_envelope.evaluate(
        duty_input(inputs(pr, project, open_clause=True), pr, project), project
    )
    repeated = next(r for r in dut["queries"] if r["id"] == "REPEAT")["results"]
    results["thermal"] = {
        r["design_id"]: {
            "status": r["status"],
            "winding_C": r["metrics"].get("winding_peak_C"),
            "limiter": r["limiter"],
        }
        for r in repeated
    }
    for r in repeated:
        name = r["design_id"]
        check.equal(
            "repeat " + name + " verdict",
            r["status"],
            "PASS" if name == ASSEMBLY else "FAIL",
        )
        if name in (HOT, ASSEMBLY):
            check.equal(
                "repeat " + name + " winding",
                r["metrics"].get("winding_peak_C"),
                pr["rfq"]["repeated"]["expected_winding_C"][
                    "C140" if name == HOT else "C30"
                ],
                tol=1e-6,
            )
    results["scope"] = {
        "decision_supported": "decision" in dut,
        "repairs_supported": "repairs" in dut,
        "test_plan_supported": "test_plan" in dut,
        "source": dut.get("source_rfq", {}),
    }
    b = bus_input(pr)
    f = pr["fault"]
    for fraction in (None, 1.0):
        b["min_regen_fraction"] = fraction
        bus = bus_energy.evaluate(b)
        key = "voltage" if fraction is None else "require-braking"
        results[key] = {}
        for row, reference in zip(
            bus["candidates"],
            (
                "no_mitigation_peak_V",
                "double_cap_peak_V",
                "injection_cut_after_1p5ms_peak_V",
                "20kW_absorption_after_1p5ms_peak_V",
            ),
            strict=True,
        ):
            run = row["runs"][0]
            results[key][row["name"]] = {
                k: run.get(k)
                for k in (
                    "status",
                    "peak_V",
                    "action_ms",
                    "limit_crossing_ms",
                    "checks",
                )
            }
            check.equal(
                key + " " + row["name"] + " peak V",
                run["peak_V"],
                f[reference],
                tol=1e-6,
            )
            comparison = {
                "BASE": "FAIL",
                "DOUBLE-C": "PASS",
                "CUT-TORQUE": "PASS" if fraction is None else "FAIL",
                "ABSORB-20kW": "FAIL",
            }
            check.equal(
                key + " " + row["name"] + " comprehensive result",
                row["status"],
                comparison[row["name"]],
            )
            if row["name"] == "BASE":
                check.equal(
                    key + " first voltage crossing",
                    run["limit_crossing_ms"],
                    f["crossing_absolute_ms"],
                    tol=1e-8,
                )
    cases = [(8000, "CONDITIONAL_TARGET", 0), (7999, "GAP_REMAINS", 1050)]
    for units, state, gap in cases:
        r = business_case.revenue_case(money_input(pr, units))
        check.equal("money " + str(units) + " status", r["status"], state)
        check.equal("money " + str(units) + " gap EUR", float(r["gap_after_open"]), gap)
        check.equal(
            "money " + str(units) + " secured EUR",
            float(r["confirmed_revenue"]),
            pr["commercial"]["secured_EUR"],
        )
        results["money-" + str(units)] = {
            k: r[k]
            for k in (
                "origin",
                "currency",
                "status",
                "conditional_revenue",
                "confirmed_revenue",
                "gap_after_open",
            )
        }
    return {"evidence_origin": "synthetic", "cases": results, "checks": check.rows}


def decision_study(pr, project, *, open_clause, include_repair=True):
    from traction_workbench.studies import duty_evidence
    from traction_workbench.studies.workbook import Study

    s = Study(project)
    inv = inputs(pr, project, open_clause=open_clause)
    s.set_task("inverse_design", inv)
    parent = s.run("inverse_design")
    d = duty_input(inv, pr, project)
    d["acceptance"] = duty_evidence.example_acceptance()
    if include_repair:
        d["repair_policy"] = {"design_id": HOT, "cooling_from": [ASSEMBLY]}
    s.set_task("duty_envelope", d, sources={"inverse_design": parent["id"]})
    return s


def plan_fixture(pr, project, minutes, *, logger=True):
    from traction_workbench.studies import duty_envelope

    b = duty_envelope.example(project)
    b["designs"] = b["designs"][:2]
    b["profiles"] = []
    for raw, name in zip(
        pr["rfq"]["operating_rows"], pr["bench"]["exposures_per_candidate"], strict=True
    ):
        # Distinct speeds, signs and thermal histories make these six genuinely independent acquisitions.
        b["profiles"].append(
            {
                "id": name,
                "speed_rpm": raw["speed_rpm"],
                "torque_Nm": raw["torque_Nm"],
                "dc_V": 600.0,
                "coolant_C": 65.0,
                "oil_C": 65.0,
                "initial": {"kind": "equilibrium"},
                "rest_s": 0.0,
                "cycles": 1,
            }
        )
    b["durations_s"] = [300.0]
    b["resolution_s"] = 10.0
    b["queries"] = [{**r, "load_s": 300.0} for r in b["profiles"]]

    def resource(available, basis):
        return {"available": available, "source": "QA dry-run inventory " + basis}

    b["test_planning"] = {
        "budget_min": minutes,
        "setup_min": 12.0,
        "overhead_min_per_run": 4.0,
        "changeover_min": 9.0,
        "overhead_basis": "QA signed time study fixture (including cooldown after last exposure)",
        "specimens": {"C30": "QA-P02", "C140": "QA-P01"},
        "card_limit": 6,
        "resources": {
            "bench": resource(True, "one rig"),
            "operator": resource(True, "qualified operator"),
            "instruments": resource(logger, "isolated HV logger with calibration"),
        },
    }
    return b


def qualification_controls(pr, project, checks):
    """In-memory test doubles exercise the positive material-qualification branch. Zero lab measurements."""
    from traction_workbench.project import Project
    from traction_workbench.studies import (
        duty_envelope,
        duty_evidence,
        duty_physics,
        inverse_design,
    )

    doc = project.to_dict()
    assertion = "TEST DOUBLE: source, calibration and article invented to verify the software contract"
    provenance = {
        "origin": "supplier",
        "qualified": True,
        "source": assertion,
        "revision": "TEST-A",
        "evidence": assertion,
    }
    doc["sections"]["dc_source"]["provenance"].update(provenance)
    project = Project.from_dict(doc)
    body = plan_fixture(pr, project, 80.0)
    body["designs"] = body["designs"][1:2]
    d = body["designs"][0]
    body["baseline_id"] = d["id"]
    d["revision"] = "TEST-HW-A"
    d["control"]["revision"] = "TEST-SW-A"
    cat = d["catalog"]
    cat["origin"] = "supplier"
    for group in ("motors", "inverters", "gears", "cooling"):
        cat[group][0].update(provenance)
    cooling = cat["cooling"][0]
    model = cooling["model"]
    model.update(
        origin="supplier",
        validated=True,
        source=assertion,
        validation_evidence=assertion,
    )
    cooling["bindings"] = [
        inverse_design.cooling_binding(cat["motors"][0], cat["inverters"][0], model)
    ]
    body["acceptance"].update(origin="customer", source=assertion)
    alias = copy.deepcopy(d)
    alias["id"] = "same test article under review label"
    body["designs"].append(alias)
    body["test_planning"]["specimens"] = {d["id"]: "QA-S1", alias["id"]: "QA-S1"}
    body["queries"] = body["queries"][:2]
    body["profiles"] = body["profiles"][:2]
    for q in body["queries"]:
        q["load_s"] = 5.0
    body["durations_s"] = [5.0]
    prepared = duty_physics.prepare(project, d)
    checks.equal(
        "qualification test double accepted as eligible source",
        prepared.origin,
        "supplier",
    )
    empty = duty_envelope.evaluate(body, project)
    checks.equal(
        "conditional eligible resource packet proposes acquisition",
        empty["test_plan"]["status"],
        "PROPOSED",
    )
    checks.equal(
        "conditional eligible scheduling does not record results",
        empty["decision"]["physical_fit_ids"],
        [],
    )

    def trace(q, serial, *, failure=False, qualified=True, firmware="TEST-SW-A"):
        cid = q["id"]
        condition = {k: v for k, v in q.items() if k != "id"}
        capture = duty_evidence.capture_template(
            prepared.design_key,
            condition,
            identity={"assembly_revision": d["revision"], "control_revision": firmware},
        )
        capture.update(
            id=cid + "-" + serial,
            acquisition_id="TEST-ACQ-" + cid + "-" + serial,
            unit_id=serial,
            origin="measured",
            source=assertion,
            setup_basis=assertion,
            load_basis=assertion,
            clock_basis=assertion,
            initial_basis=assertion,
        )
        met = capture["metrology"]
        met.update(
            qualified=qualified,
            source=assertion + " | independent test-only calibration certificate",
            interpolation_source=assertion + " | independent interpolator calibration",
            time_error_s=0.0,
            max_gap_s=0.101,
        )
        for chan in duty_evidence.CHANNELS:
            sensor = met["channels"][chan]
            sensor.update(
                error=0.05, interpolation_error=0.05, linear_range=[-2500.0, 2500.0]
            )
            if chan in ("winding_C", "junction_C"):
                sensor.update(
                    measurement_of=chan.removesuffix("_C"),
                    method="direct",
                    source=assertion + " | independent " + chan,
                )
        rows = [",".join(duty_evidence.COLUMNS)]
        for index in range(-1, 52):
            t = index / 10.0
            # Independent synthetic recorder: below both limits except the deliberately overheated HOLDOUT.
            lines = [
                t,
                q["speed_rpm"],
                q["torque_Nm"] if t >= 0 else 0.0,
                600.0,
                65.0,
                65.0,
                160.0 if failure and index == 30 else 65.0 + max(t, 0.0),
                65.0 + 0.5 * max(t, 0.0),
            ]
            rows.append(",".join(map(str, lines)))
        capture["samples_csv"] = "\n".join(rows) + "\n"
        return capture

    first, second = body["queries"]
    results = {}
    for name, one, two, expect in [
        ("same named article", trace(first, "QA-S1"), trace(second, "QA-S1"), "PASS"),
        (
            "two disjoint articles",
            trace(first, "QA-S1"),
            trace(second, "QA-S2"),
            "UNKNOWN",
        ),
        (
            "positive plus measured overtemperature",
            trace(first, "QA-S1"),
            trace(second, "QA-S1", failure=True),
            "FAIL",
        ),
        (
            "second curve missing calibration",
            trace(first, "QA-S1"),
            trace(second, "QA-S1", qualified=False),
            "UNKNOWN",
        ),
        (
            "second curve other firmware",
            trace(first, "QA-S1"),
            trace(second, "QA-S1", firmware="TEST-SW-B"),
            "UNKNOWN",
        ),
    ]:
        body["evidence"] = {"captures": [one, two]}
        out = duty_envelope.evaluate(body, project)
        r = out["decision"]["candidates"][0]
        checks.equal(
            "qualification test double: " + name, r["combined_physical_status"], expect
        )
        results[name] = {
            "physical": r["combined_physical_status"],
            "physical_by_query": r["physical_by_query_status"],
            "qualified_articles": r["physical_unit_ids"],
            "model": r["combined_model_status"],
            "decision": out["decision"]["status"],
        }
    body["test_planning"]["specimens"] = {}
    body["evidence"] = {"captures": [trace(first, "QA-S1"), trace(second, "QA-S2")]}
    split = duty_envelope.evaluate(body, project)
    plan = split["test_plan"]
    checks.equal(
        "do not add two different prototypes to claim a full design",
        split["decision"]["physical_fit_ids"],
        [],
    )
    checks.equal(
        "one independent acquisition still required on a single prototype",
        len(plan["cards"]),
        1,
    )
    checks.equal(
        "proposed prototype has one qualifying capture already",
        plan["cards"][0]["specimen_id"] in ("QA-S1", "QA-S2"),
        True,
    )
    results["consolidate split specimens"] = {
        "plan_status": plan["status"],
        "remaining_runs": len(plan["cards"]),
        "proposed_article": plan["cards"][0]["specimen_id"],
        "open_queries": plan["cards"][0]["query_ids"],
    }
    return {
        "warning": "All specimen identities, provenance, observations, qualifications and supplier declarations are synthetic test doubles. No hardware acceptance.",
        "conditional_empty_packet_state": empty["test_plan"]["status"],
        "fixtures": results,
    }


def critical(pr, project, dest):
    from traction_workbench.studies import duty_envelope, duty_workflow
    from traction_workbench.studies.workbook import Study
    from traction_workbench.errors import InputValidationError

    c = Findings()
    report = {}
    for scope, unknown in [("numeric", False), ("mixed", True)]:
        s = decision_study(pr, project, open_clause=unknown)
        run = s.run("duty_envelope")
        out = run["result"]
        dec = out["decision"]
        saved = dest / (scope + ".twb-study.json")
        s.save(saved)
        clone = Study.load(saved)
        c.equal(
            scope + " reopened run id", clone.latest("duty_envelope")["id"], run["id"]
        )
        by_name = {r["design_id"]: r for r in dec["candidates"]}
        c.equal(
            scope + " viable direct-model designs",
            dec["query_model_fit_ids"],
            [ASSEMBLY],
        )
        c.equal(
            scope + " viable full-model designs",
            dec["model_fit_ids"],
            [] if unknown else [ASSEMBLY],
        )
        c.equal(scope + " viable physical designs", dec["physical_fit_ids"], [])
        for name, expected in [
            (ASSEMBLY, "UNKNOWN" if unknown else "PASS"),
            (HOT, "FAIL"),
            ("C30 / 150A", "FAIL"),
        ]:
            c.equal(
                scope + " " + name + " combined verdict",
                by_name[name]["combined_model_status"],
                expected,
            )
            c.equal(
                scope + " " + name + " measured",
                by_name[name]["combined_physical_status"],
                "UNKNOWN",
            )
        parent = clone.latest("inverse_design")
        original_id = run["id"]
        repairs = out["repairs"]
        opts = repairs["design_options"]
        c.equal(
            scope + " valid cooler substitution",
            [(o["change"]["from"], o["change"]["to"]) for o in opts],
            [("C140", "C30")],
        )
        option = opts[0]
        c.equal(
            scope + " proposal includes unchanged full RFQ",
            option["after"]["joint_status"],
            "UNKNOWN" if unknown else "PASS",
        )
        c.equal(
            scope + " proposal only model-qualified",
            option["after"]["physical_status"],
            "UNKNOWN",
        )
        child = duty_workflow.fork_repair(clone, option["id"])
        child_run = child.run("duty_envelope")
        c.equal(
            scope + " parent archive immutable after fork",
            clone.latest("duty_envelope")["id"],
            original_id,
        )
        c.equal(
            scope + " fork fair full-RFQ outcome",
            child_run["result"]["decision"]["model_fit_ids"],
            [] if unknown else [ASSEMBLY],
        )
        amended = inputs(pr, project, revision="B", open_clause=unknown)
        clone.set_task("inverse_design", amended)
        c.equal(
            scope + " previous duty shown stale after amendment",
            bool(clone.impact(clone.latest("duty_envelope"))),
            True,
        )
        try:
            clone.run("duty_envelope")
        except InputValidationError:
            blocked = True
        else:
            blocked = False
        c.equal(scope + " stale parent cannot be signed", blocked, True)
        new_parent = clone.run("inverse_design")
        amended_duty = duty_input(amended, pr, project)
        clone.set_task(
            "duty_envelope", amended_duty, sources={"inverse_design": new_parent["id"]}
        )
        minus = clone.run("duty_envelope")
        c.equal(
            scope + " no single catalog after new torque",
            minus["result"]["decision"]["model_fit_ids"],
            [],
        )
        c.equal(
            scope + " no false full PASS in revised inverse",
            new_parent["result"]["status"],
            "FAIL",
        )
        report[scope] = {
            "parent": parent["id"],
            "duty_run": run["id"],
            "duty_sha256": digest(out),
            "status": dec["status"],
            "query_model_fit_ids": dec["query_model_fit_ids"],
            "model_fit_ids": dec["model_fit_ids"],
            "measured_fit_ids": dec["physical_fit_ids"],
            "candidates": [
                {
                    k: r[k]
                    for k in (
                        "design_id",
                        "model_status",
                        "source_model_status",
                        "combined_model_status",
                        "combined_physical_status",
                        "source_requirements",
                    )
                }
                for r in dec["candidates"]
            ],
            "repairs": {
                k: repairs[k] for k in ("status", "summary", "scope", "coverage")
            },
            "repair_option": {
                k: option[k]
                for k in ("id", "title", "target_id", "requires_customer_agreement")
            },
            "child_run": child_run["id"],
            "revised_parent": new_parent["id"],
            "revised_duty": minus["id"],
        }
    # The torque hold alone needs 167.181 A, but field weakening at the customer's
    # independent HIGH point needs 228.8411037 A. Reusing the cheaper 168 A
    # setting would silently discard a mandatory static point of the same RFQ.
    s = decision_study(pr, project, open_clause=False, include_repair=False)
    task = s.tasks["duty_envelope"]
    body = copy.deepcopy(task["input"])

    def repair(policy):
        candidate = copy.deepcopy(body)
        candidate["repair_policy"] = policy
        s.set_task("duty_envelope", candidate, sources=task["sources"])
        return s.run("duty_envelope")["result"]["repairs"]

    policy = {
        "design_id": "C30 / 150A",
        "current_A_peak": {
            "min": 166.0,
            "max": 232.0,
            "step": 2.0,
            "basis": "QA permitted 2 A software grid; control revision rev-cal-Q",
            "revision": "rev-cal-Q",
        },
    }
    proposed = repair(policy)
    selected = proposed["design_options"]
    c.equal(
        "minimum protected control current on supplier grid",
        [o["change"]["to"] for o in selected],
        [230.0],
    )
    cc = next(a for a in proposed["attempts"] if a["change"]["to"] == 168.0)
    c.equal(
        "168 A respects both finite torque service queries", cc["direct_status"], "PASS"
    )
    c.equal("168 A loses high-speed parent row", cc["joint_status"], "FAIL")
    c.equal(
        "230 A study resolves catalog model not hardware qualification",
        selected[0]["after"]["physical_status"],
        "UNKNOWN",
    )
    forbidden = copy.deepcopy(policy)
    forbidden["current_A_peak"].update(min=282.0, max=284.0)
    unreachable = repair(forbidden)
    c.equal(
        "software cannot increase inverter component absolute rating",
        unreachable["design_options"],
        [],
    )
    shorter = repair(
        {
            "design_id": HOT,
            "requirement": {
                "query_id": "LAUNCH",
                "field": "load_s",
                "min": 1.0,
                "max": 5.0,
                "step": 2.0,
                "basis": "customer negotiation subject to agreement",
            },
        }
    )
    c.equal(
        "negotiate one duty cannot repair second repeated overtemperature",
        shorter["requirement_options"],
        [],
    )
    report["controls"] = {
        "selected_A": selected[0]["change"]["to"],
        "limiting_row_168A": cc["source_check"],
        "direct_at_168A": cc["direct_status"],
        "joint_at_168A": cc["joint_status"],
        "hardware_rating_violation": unreachable["status"],
        "one_duty_amendment": shorter["status"],
    }
    for budget, count in ((65, 4), (74.99, 5), (75, 6), (80, 6)):
        plan = duty_envelope.evaluate(plan_fixture(pr, project, budget), project)[
            "test_plan"
        ]
        entry = plan["budget"]
        # 65 minutes permits four exposures or five if one configuration could take five.
        # Only three independent exposures per configuration exist. Fifth includes switch: 12+9+5*9=66.
        c.equal(f"{budget:g}min serial exposures", entry["planned_runs"], count)
        c.equal(
            f"{budget:g}min accounted time",
            entry["estimated_min"],
            12 + count * 9 + 9,
            tol=1e-8,
        )
        c.equal(f"{budget:g}min one specimen changeover", entry["changeovers"], 1)
        c.equal(
            f"{budget:g}min planning proves no physical claim",
            all(q["physical_status"] == "UNKNOWN" for q in plan["questions"]),
            True,
        )
        report["bench-" + str(budget)] = {
            "budget": entry,
            "status": plan["status"],
            "resource_gaps": plan["resource_gaps"],
            "counts": plan["counts"],
            "specimens": [card.get("specimen_id") for card in plan["cards"]],
        }
    missing = duty_envelope.evaluate(
        plan_fixture(pr, project, 80, logger=False), project
    )["test_plan"]
    c.equal(
        "unavailable HV acquisition blocks readiness",
        missing["status"],
        "PREREQUISITES",
    )
    c.equal(
        "unavailable HV acquisition in prerequisites",
        bool(missing["resource_gaps"]),
        True,
    )
    report["qualification-algorithm-only"] = qualification_controls(pr, project, c)
    report["bench-missing-instrument"] = {
        k: missing[k] for k in ("status", "resource_gaps", "budget")
    }
    return {"evidence_origin": "synthetic", "cases": report, "checks": c.rows}


def main():
    from traction_workbench.project import builtin_project

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("engineering", "benchmark", "decisions"))
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    pr, proj = protocol(), builtin_project()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    if args.action == "decisions":
        data = critical(pr, proj, args.out.parent)
    else:
        data = (inverse_benchmark if args.action == "benchmark" else baseline)(pr, proj)
    out = {"environment": source(), **data}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(out, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    )
    bad = [r["property"] for r in out.get("checks", []) if not r["ok"]]
    print(
        json.dumps(
            {
                "file": str(args.out),
                "properties": len(out.get("checks", [])),
                "mismatches": bad,
            },
            ensure_ascii=False,
        )
    )
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
