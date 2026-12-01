"""Acceptance for signed finite-duty comparisons, coupled service limits and independently reusable observations."""
import copy
import json
from pathlib import Path

import pytest

from traction_workbench import progress
from traction_workbench.errors import InputValidationError
from traction_workbench.identity import content_sha256
from traction_workbench.project import builtin_project
from traction_workbench.studies import duty_envelope as env


@pytest.fixture(scope="module")
def example():
    p = builtin_project()
    b = env.example(p)
    return b, p, env.evaluate(b, p)


def test_real_customer_hold_exposes_hardware_and_control_limits(example):
    b, p, out = example
    assert out["status"] == "COMPARED"
    assert 35 not in b["durations_s"]
    q = out["queries"][0]
    assert q["condition"]["load_s"] == 35 and q["condition"]["cycles"] == 6
    old, cool, limited = q["results"]
    assert [r["status"] for r in q["results"]] == ["FAIL", "PASS", "FAIL"]
    assert old["limiter"] == "temperature.winding" and limited["limiter"] == "control.current"
    # Independent two-stage (load/rest) winding RC, constant cold Rs. Gear shaft and fundamental peak definitions.
    current = (900/(9*.96))/(1.5*4*.105)
    copper = 1.5*.02*current**2
    from math import exp
    hot, warm = 65., 65.
    for _ in range(6):
        hot = 65. + (warm-65.)*exp(-35/20) + copper*.14*(1-exp(-35/20))
        warm = 65. + (hot-65.)*exp(-5/20)
    assert old["metrics"]["winding_peak_C"] == pytest.approx(hot, abs=1e-8)
    assert cool["metrics"]["current_peak_A"] == pytest.approx(current, abs=1e-8)
    c = next(c for c in limited["checks"] if c["id"]=="control.current")
    assert c["actual"] == pytest.approx(current) and c["limit"] == 155.
    assert all(r["evidence"]["status"] == "UNKNOWN" for r in q["results"])
    counts = {c["design_id"]:c["counts"] for c in out["comparisons"]}
    assert counts["C30"]["gained"] and counts["C30 · 155 A"]["lost"]
    for v in counts.values():
        assert sum(v.values()) == out["stats"]["unique_grid_conditions"]
    assert out["next_tests"][0]["condition"] == q["condition"]
    required = next(p for p in out["next_tests"][0]["predictions"] if p["design_id"] == "C30 · 155 A")
    assert required["limiting_check"]["actual"] == pytest.approx(current)
    assert out["next_tests"][0]["required_duration_s"] == 240.
    assert len({t["id"] for t in out["next_tests"]}) == len(out["next_tests"])
    assert out["stats"]["electrical_cache_hits"] > out["stats"]["electrical_cache_misses"] > 0


def test_finite_boundaries_and_signed_idle(example):
    b, p, out = example
    rows = {(r["profile_id"],r["design_id"]):r for r in out["boundaries"]}
    one = rows["단회","C140"]
    six = rows["6회 반복","C140"]
    assert one["status"] == six["status"] == "BRACKETED"
    assert one["transitions"][0]["low_s"] > six["transitions"][0]["high_s"]
    for r in (one,six):
        span = r["transitions"][0]
        assert (span["low_status"], span["high_status"]) == ("PASS","FAIL")
        assert span["high_s"] - span["low_s"] <= r["resolution_s"]
    opened = rows["회생 3회","C30"]
    assert opened["status"] == "OPEN_ABOVE" and opened["longest_sampled_pass_s"] == 45
    assert opened["first_sampled_fail_s"] is None and not opened["transitions"]
    assert q_values(out, "회생 3회")[0]["condition"]["torque_Nm"] < 0


def q_values(result, label):
    return [c for c in result["cells"] if c["profile_id"] == label]


def test_nonmonotone_interior_and_unknown_windows_cannot_be_smoothed_over(monkeypatch):
    from traction_workbench.studies import duty_physics
    project = builtin_project()
    b = env.example(project)
    b.update(profiles=b["profiles"][:1], designs=b["designs"][:2], durations_s=[1.,5.], resolution_s=1.)
    b["queries"] = [{**b["profiles"][0], "id":"off lattice", "load_s":2.125},
                    {**b["profiles"][0], "id":"outside explored range", "load_s":6.}]
    calls = []
    class Physical:
        origin = "synthetic"

        def __init__(self, d):
            self.design_key = content_sha256(d["id"])

        def evaluate(self,c):
            calls.append((self.design_key,c["load_s"]))
            state = {1.:"PASS",2.:"FAIL",3.:"PASS",4.:"UNKNOWN",5.:"FAIL",2.125:"UNKNOWN",6.:"PASS"}[c["load_s"]]
            return {"status":state,"limiter":"planted","detail":"test fixture","metrics":{},"peaks":{},"checks":[]}

        def evidence_condition(self,_):
            return {"winding_limit_C":125., "junction_limit_C":145.}

        def electrical_cache_info(self):
            return {"hits": 0, "misses": len(calls)}

    monkeypatch.setattr(duty_physics,"prepare",lambda p,d:Physical(d))
    out = env.evaluate(b,project)
    edge = out["boundaries"][0]
    assert edge["status"]=="UNRESOLVED" and edge["unknown_s"]==[2.125,4.]
    assert [(r["low_s"],r["high_s"]) for r in edge["transitions"]]==[(1.,2.)]
    assert len(calls) == 14 and (out["designs"][0]["design_key"],2.125) in calls
    assert out["queries"][0]["results"][0]["status"]=="UNKNOWN"
    assert edge["max_s"] == 5 and out["queries"][1]["results"][0]["status"] == "PASS"
    # A later exact customer query, inside a coarse mesh with two PASS endpoints, reveals the FAIL island.
    b["durations_s"], b["resolution_s"] = [1.,3.], 2.
    b["queries"] = [{**b["profiles"][0], "id":"new customer hold", "load_s":2.}]
    edge = env.evaluate(b, project)["boundaries"][0]
    assert edge["status"] == "BRACKETED"
    assert [(t["low_status"], t["high_status"]) for t in edge["transitions"]] == [("PASS","FAIL"),("FAIL","PASS")]


def test_same_physical_identity_across_labels_and_rfq_does_not_create_more_evidence(example):
    b,p,base = example
    body=copy.deepcopy(b)
    body.update(durations_s=[2.],profiles=body["profiles"][:1],queries=[])
    body["profiles"].append({**body["profiles"][0],"id":"second requirement at same point"})
    body["queries"].append({**body["profiles"][0],"id":"requested explicitly","load_s":2.})
    body["designs"].append({**body["designs"][0],"id":"same assembly under another label"})
    body["source_rfq"]={"id":"NEW-RFQ","revision":"C"}
    other = env.evaluate(body,p)
    assert other["designs"][0]["design_key"] == other["designs"][-1]["design_key"] == base["designs"][0]["design_key"]
    assert other["stats"]["physics_evaluations"]==3 and other["stats"]["physics_cache_hits"]==9
    assert other["stats"]["unique_grid_conditions"]==1
    assert all(sum(c["counts"].values()) == 1 for c in other["comparisons"])
    src=p.data("dc_source")
    src["limits"]["discharge_power_max_W"] = 41000.
    rebased=env.evaluate(body,p.with_section("dc_source",src))
    assert rebased["designs"][0]["design_key"] != other["designs"][0]["design_key"]
    assert len({r["design_key"] for r in other["designs"]})==3


def test_portable_capture_matches_same_product_under_a_new_rfq_and_alias(example):
    from traction_workbench.studies import duty_evidence, duty_workflow, inverse_design

    source, project, original = example
    old = original["designs"][1]
    condition = original["queries"][0]["condition"]
    record = duty_evidence.example(old["design_key"], condition, identity=old["identity"])
    library = duty_workflow.export_evidence({**source, "evidence": record})

    rfq = inverse_design.example(project)
    rfq["offer"].update(rfq_id="RFQ-B", revision="02")
    other = duty_workflow.from_inverse(rfq, "M140 / I280 / G9 / C140", "M140 / I280 / G9 / C30", project)
    other["queries"] = [{"id": "new signed 35 s hold", **condition}]
    other.update(profiles=other["profiles"][:1], durations_s=[2.], acceptance=source["acceptance"])
    out = env.evaluate(duty_workflow.merge_evidence(other, library), project)
    reassessed = out["queries"][0]["results"][1]
    assert out["source_rfq"]["revision"] == "02" and reassessed["design_id"] != old["id"]
    assert reassessed["design_key"] == old["design_key"] and out["designs"][1]["identity"] == old["identity"]
    assert reassessed["evidence"]["matched_ids"] == [record["captures"][0]["id"]]
    assert reassessed["evidence"]["observed_status"] == "PASS" and reassessed["evidence"]["status"] == "UNKNOWN"
    # A raw archive with a baseline or controller change retains full metadata in the library, not every grid cell.
    irrelevant = out["queries"][0]["results"][0]["evidence"]
    assert irrelevant["archive_count"] == irrelevant["unrelated_count"] == 1
    assert irrelevant["records"] == []


def test_registered_35_second_files_extend_only_observed_matching_history(example):
    from traction_workbench.studies import duty_evidence as de

    initial, project, _ = example
    body = copy.deepcopy(initial)
    single, repeated = body["profiles"][:2]
    hot = {**single, "id": "운전 후 재시작", "initial": {"kind": "steady_state_at", "speed_rpm": 250., "torque_Nm": 350.}}
    body.update(designs=body["designs"][:2], profiles=[single, repeated, hot], durations_s=[10., 30., 40.],
                resolution_s=10., queries=[{**single, "id": "마지막 5초 추가", "load_s": 40.}])
    for name in ("C140", "C30"):
        stem = Path(__file__).resolve().parents[1] / "examples" / "duty" / (name + "-35s")
        meta = json.loads(stem.with_suffix(".json").read_text(encoding="utf-8"))
        body["evidence"] = de.import_capture(body["evidence"], meta, stem.with_suffix(".csv").read_text(encoding="utf-8"))
    out = env.evaluate(body, project)
    edges = {(e["profile_id"], e["design_id"]): e for e in out["boundaries"]}
    cool, weak = edges["단회", "C30"], edges["단회", "C140"]
    cool_times = {s["load_s"]: s for s in cool["samples"]}
    assert cool["observed"]["longest_sampled_pass_s"] == 35 and cool["observed"]["unknown_s"] == [40.]
    assert cool_times[30]["observed_status"] == "PASS" and cool_times[35]["sources"] == ["capture_duration"]
    assert cool_times[35]["observed_witness_ids"] == ["C30-35s"] and cool_times[40]["observed_witness_ids"] == []
    assert weak["observed"]["first_sampled_fail_s"] < 30 and weak["samples"][-1]["observed_status"] == "FAIL"
    assert weak["observed"]["transitions"][0]["high_ids"] == ["C140-35s"]
    assert all(e["physical"]["longest_sampled_pass_s"] is None and e["physical"]["first_sampled_fail_s"] is None for e in edges.values())
    assert edges["6회 반복", "C30"]["observed"]["longest_sampled_pass_s"] is None
    assert 35. not in [s["load_s"] for s in edges["6회 반복", "C30"]["samples"]]
    assert all(s["observed_status"] == "UNKNOWN" and not s["matched_ids"] for s in edges[hot["id"], "C30"]["samples"])
    card = next(t for t in out["next_tests"] if t["query_ids"] == ["마지막 5초 추가"])
    assert card["design_ids"] == ["C30"]
    assert "35 s" in " ".join(card["acquisitions"][0]["required_changes"])
    assert {t["design_id"]: t["observed_status"] for t in card["predictions"]} == {"C140": "FAIL", "C30": "UNKNOWN"}
    assert out["stats"]["unique_grid_conditions"] == 9


def test_qualified_boundary_tracks_both_vendor_model_counterexamples_and_original_ids(example):
    """Test-only sensors with prescribed slopes exercise independent measured PASS/FAIL branches end to end."""
    from traction_workbench.studies import duty_evidence as de, duty_physics, inverse_design

    initial, catalogue_project, _ = example
    body = copy.deepcopy(initial)
    project = catalogue_project.with_section("dc_source", catalogue_project.data("dc_source"),
                {"origin": "measured", "qualified": True, "source": "source test table", "revision": "T1", "evidence": "test receipt"})
    single = body["profiles"][0]
    body.update(designs=body["designs"][:2], profiles=[single], durations_s=[10., 30., 40.], resolution_s=10.,
                acceptance={**body["acceptance"], "origin": "customer", "source": "UNIT-TEST-RFQ"}, queries=[])
    c = {k: v for k, v in single.items() if k != "id"}
    c["load_s"] = 35.
    for d, slope in zip(body["designs"], (0.57, 2.7)):
        cat = d["catalog"]
        cat["origin"] = "supplier"
        d["revision"], d["control"]["revision"] = "UNIT-PARTS-"+d["id"], "UNIT-CTRL-A"
        for group in ("motors", "inverters", "gears", "cooling"):
            cat[group][0].update(source="unit-test vendor record", qualified=True, evidence="unit-test inspection")
        cooling = cat["cooling"][0]
        cooling["model"].update(origin="measured", source="unit-test thermal model", validation_evidence="unit-test calibration")
        cooling["bindings"] = [inverse_design.cooling_binding(cat["motors"][0], cat["inverters"][0], cooling["model"])]
        kernel = duty_physics.prepare(project, d)
        assert kernel.origin == "mixed"
        ident = {"assembly_revision": d["revision"], "control_revision": d["control"]["revision"]}
        r = de.capture_template(kernel.design_key, c, identity=ident, port=env.OUTPUT_PORT)
        r.update(id="TEST-"+d["id"], acquisition_id="ACQ-"+d["id"], unit_id="UNIT-"+d["id"], origin="measured",
                 source="unit-test-acquisition", setup_basis="unit-test assembly inspection", initial_basis="unit-test soak",
                 load_basis="unit-test torque command", clock_basis="unit-test shared edge")
        r["metrology"].update(qualified=True, source="unit-test sensor calibration", interpolation_source="unit-test bounded slope",
                              time_error_s=0., max_gap_s=0.5)
        for col in de.CHANNELS:
            r["metrology"]["channels"][col] = {"error": .1, "interpolation_error": .1, "linear_range": [-30000, 30000]}
        for col in ("winding_C", "junction_C"):
            r["metrology"]["channels"][col].update(measurement_of=col.removesuffix("_C"), method="direct",
                                                   source="unit-test direct node thermometer " + col)
        lines = [",".join(de.COLUMNS)]
        for j in range(71):
            t = j / 2
            lines.append(f"{t},250,900,600,65,65,{65+slope*t},{65+0.3*t}")
        r["samples_csv"] = "\n".join(lines) + "\n"
        body["evidence"]["captures"].append(r)
    out = env.evaluate(body, project)
    weak, cool = out["boundaries"]
    assert weak["physical"]["longest_sampled_pass_s"] == 35 and weak["physical"]["unknown_s"] == [40.]
    assert 30. in weak["physical"]["model_conflict_s"] and weak["samples"][-2]["physical_witness_ids"] == ["TEST-C140"]
    assert cool["physical"]["longest_sampled_pass_s"] == 20 and cool["physical"]["first_sampled_fail_s"] == 30
    assert cool["physical"]["transitions"][0]["high_ids"] == ["TEST-C30"]
    assert cool["samples"][-1]["physical_status"] == "FAIL" and cool["samples"][-1]["model_conflict"]
    assert "실측" in out["next_action"] and "원시 파형" in out["next_action"]
    assert all(t["condition"]["load_s"] > 35 and t["design_ids"] == ["C140"] for t in out["next_tests"])


def test_registered_durations_are_subject_to_same_numerical_budget(example, monkeypatch):
    from traction_workbench.studies import duty_evidence

    initial, p, _ = example
    b = {**initial, "designs": initial["designs"][:2], "profiles": initial["profiles"][:1], "durations_s": [30., 40.],
         "resolution_s": 10., "queries": []}
    monkeypatch.setattr(env, "MAX_EVALUATIONS", 8)
    monkeypatch.setattr(duty_evidence, "candidate_holds", lambda *args, **keys: {31., 32., 33.})
    with pytest.raises(InputValidationError, match="시험 기록"):
        env.evaluate(b, p)


def test_partial_conditions_and_progress_cancellation(example):
    b,p,_=example
    body=copy.deepcopy(b)
    body.update(profiles=b["profiles"][:1], durations_s=[4.], resolution_s=1.,
                queries=[{**b["queries"][0],"coolant_C":None}])
    out=env.evaluate(body,p)
    assert all(q["status"]=="UNKNOWN" for q in out["queries"][0]["results"])
    assert all(q["category"]=="undetermined" for q in out["queries"][0]["comparisons"])
    assert out["cells"][0]["results"][0]["status"]=="PASS"
    def stop(_, span):
        if any(level.label=="반복 부하 운전영역" for level in span.levels()):
            raise progress.Cancelled()
    with pytest.raises(progress.Cancelled),progress.listening(stop):
        env.evaluate(body,p)


@pytest.mark.parametrize("edit",[
    {"durations_s":[0.,3.]}, {"durations_s":[float("nan")]}, {"durations_s":[3.,3.]},
    {"resolution_s":0.}, {"resolution_s":1e-308},{"budget_pass":True},
    {"queries":[{"id":"undefined hold","load_s":False}]},
])
def test_invalid_or_unbounded_search_is_refused_before_computation(example,edit):
    b,p,_=example
    with pytest.raises(InputValidationError):
        env.evaluate({**b,**edit},p)


def test_completed_synthetic_work_does_not_hide_a_required_independent_bench_trial():
    model={"id":"existing","matched":True,"complete":True,"status":"PASS","origin":"synthetic","role":"validation",
           "issues":[],"qualified_acquisition":False}
    common={"design_key":"abc","design_id":"A","evidence":{"status":"UNKNOWN","records":[model]}}
    assert env._new_acquisition({**common,"catalog_origin":"synthetic"}) is None
    real=env._new_acquisition({**common,"catalog_origin":"supplier"})
    assert real["target"]=="independent_bench_validation" and real["previous_capture_ids"]==["existing"]
    assert real["required_changes"] and "독립" in real["required_changes"][0]
    model.update(origin="measured", role="validation", status="UNKNOWN", complete=False,
                 issues=["missing temperature channel"])
    updated=env._new_acquisition({**common,"catalog_origin":"supplier"})
    assert "missing temperature channel" in updated["required_changes"][0]
    common["evidence"]["status"]="FAIL"
    assert env._new_acquisition({**common,"catalog_origin":"supplier"}) is None
