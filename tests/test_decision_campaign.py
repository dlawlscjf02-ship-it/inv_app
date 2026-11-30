"""Discriminate real hardware alternatives with independent, preregistered observations."""
import copy
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.studies import decision_campaign as dc


def measured(c, plan, value, *, err=.5):
    return {"schema": dc.OBSERVATION, "plan_sha256": plan["plan_sha256"], "card_id": c["id"],
            "test_id": c["test_id"], "candidate_id": c["candidate_id"], "specimen_id": c["specimen_id"],
            "run_id": "independent-" + c["id"], "origin": "synthetic_replay", "source_ref": "instrument-log:local",
            "source_revision": "MODEL-A", "signal_path": c["mapping"]["signal_path"], "conditions": c["conditions"],
            "port": c["signal"]["port"], "unit": "V", "quantity": "dc_link_voltage", "time_unit": "s",
            "time_origin": c["signal"]["time_origin"], "used_to_fit": False, "uncertainty_abs": err,
            "basis": "Synthetic peak-hold instrument control; accuracy applies over the entire stated interval.",
            "measurement": {"value": value, "method": "bounded_extremum", "statistic": "max",
                            "window_s": c["signal"]["window_s"]}}


def independent_cards(body):
    out = dc.evaluate(body)
    # Planted independent results: the small-capacitor article violates the requirement, the other passes.
    values = {("REGEN", "C500"): 720., ("REGEN", "C1000"): 664., ("HOLD", "C500"): 707.,
              ("HOLD", "C1000"): 658., ("NORMAL", "C500"): 600., ("NORMAL", "C1000"): 600.}
    return [measured(c, out["plan"], values[c["test_id"], c["candidate_id"]]) for c in out["cards"]]


def test_budget_discrimination_source_hash_and_decision_reversal():
    b = dc.example()
    initial = dc.evaluate(b)
    assert initial["selected"] is None and initial["summary"] and initial["next_action"]
    assert initial["scheduled_min"] == 20 and initial["evidence"] == []
    ranked = {t["id"]: t for t in initial["tests"]}
    assert ranked["REGEN"]["opposite_limit_pairs"] == 1 and ranked["MILD"]["opposite_limit_pairs"] == 0
    assert ranked["REGEN"]["scheduled"] and not ranked["MILD"]["scheduled"]
    assert set(t["role"] for t in initial["cards"]) == {"normal", "challenge", "held_out"}
    records = independent_cards(b)
    partial = dc.attach(b, [r for r in records if r["candidate_id"] == "C500"])
    first = dc.evaluate(partial)
    assert first["excluded"] == ["C500"] and first["selected"] is None
    assert first["candidates"][1]["status"] == "EVIDENCE_REQUIRED"
    full = dc.attach(partial, records)
    verdict = dc.evaluate(full)
    assert (verdict["status"], verdict["selected"], verdict["excluded"]) == ("REVERSAL", "C1000", ["C500"])
    assert verdict["origin"] == "synthetic_replay" and len(verdict["evidence"]) == 6
    assert dc.attach(full, records) == full and b["observations"] == []
    assert dc.evaluate(json.loads(json.dumps(full))) == verdict
    with pytest.raises(InputValidationError, match="previously registered"):
        dc.evaluate({**b, "observations": records})
    full["tests"][2]["accept"] = [None, 740.]
    with pytest.raises(InputValidationError, match="plan"):
        dc.evaluate(full)
    poor = dc.evaluate({**b, "budget_min": 3})
    assert poor["cards"] == [] and poor["selected"] is None and poor["gaps"]
    assert dc.seal({**b, "revision":"B"}) != initial["plan"]


def test_controls_heldout_role_and_insufficient_evidence():
    b = dc.example()
    records = independent_cards(b)
    records[0]["measurement"]["value"] = 580.
    records[-1]["used_to_fit"] = True
    out = dc.evaluate(dc.attach(b, records))
    assert out["selected"] is None and out["excluded"] == []
    assert out["evidence"][-1]["status"] == "UNKNOWN"
    del records[0]
    assert dc.evaluate(dc.attach(b, records))["excluded"] == []
    b["tests"][-1]["conditions"] = b["tests"][2]["conditions"]
    with pytest.raises(InputValidationError, match="held_out"):
        dc.seal(b)
    b["tests"][-1]["conditions"] = {**b["tests"][2]["conditions"], "point_id": "RELABELLED"}
    with pytest.raises(InputValidationError, match="held_out"):
        dc.seal(b)


def test_forecast_error_and_hardware_elimination_are_separate():
    b = dc.example()
    observations = independent_cards(b)
    for o in observations:
        if o["candidate_id"] == "C500" and o["test_id"] != "NORMAL":
            o["measurement"]["value"] = 680.
    result = dc.evaluate(dc.attach(b, observations))
    assert result["excluded"] == [] and result["selected"] == "C500"
    e = next(e for e in result["evidence"] if e["test_id"] == "REGEN" and e["candidate_id"] == "C500")
    assert e["prediction_check"] == "OUTSIDE_PREDICTED_INTERVAL" and e["status"] == "PASS"


@pytest.mark.parametrize("key,value", [
    ("unit","kV"), ("port","battery_positive"), ("time_unit","ms"), ("time_origin","fault_command"),
    ("specimen_id","wrong HW"), ("candidate_id","C1000"), ("source_revision","B"), ("plan_sha256","bogus"),
    ("signal_path","another sensor"), ("conditions",{"initial_voltage_V":True}), ("origin","bench"),
])
def test_foreign_evidence_or_mismatched_reference_is_rejected(key, value):
    b = dc.example()
    one = independent_cards(b)[0]
    one[key] = value
    with pytest.raises(InputValidationError):
        dc.attach(b, one)


def trace_record(dt, samples, *, error=1., slew=23000., limit=700., time_error=0., jitter=None):
    b = dc.example()
    t = b["tests"][2]
    times = [i*dt for i in range(len(samples))]
    t["signal"].update(window_s=[0., times[-1]], slew_bound_per_s=slew, max_gap_s=dt * 1.02)
    t["accept"] = [None, limit]
    out = dc.evaluate(b)
    card = next(c for c in out["cards"] if c["test_id"] == "REGEN")
    obs = measured(card, out["plan"], 0., err=error)
    obs.pop("measurement")
    obs["trace"] = {"time_s": times, "values": samples}
    obs["time_error_s"] = time_error
    if jitter:
        obs["clock_error_model"] = jitter
    return b, obs


@pytest.mark.parametrize("dt,samples,slew,expected", [
    (.0004, [600.,690.], 23000., "UNKNOWN"),
    (.001, [600.,602.5,605.,607.5], 1000., "UNKNOWN"),  # adjacent pairs individually fit ±1 V
    (.001, [600.,603.], 1000., "PASS"),                 # exactly S*dt + 2*accuracy
    (.001, [600.,603.01], 1000., "UNKNOWN"),
    (.001, [600.,601.,602.], 1000., "PASS"),
    (.001, [701.1,702.], None, "FAIL"),                 # an observed violation needs no upper slope bound
    (.001, [600.,601.], None, "UNKNOWN"),               # a clean sample alone cannot certify a peak
])
def test_slew_consistency_is_global_and_controls_inter_sample_claims(dt, samples, slew, expected):
    b, o = trace_record(dt, samples, slew=slew)
    row = dc.evaluate(dc.attach(b, o))["evidence"][0]
    assert row["status"] == expected
    if expected == "UNKNOWN" and slew:
        assert any("slew" in reason for reason in row["issues"])


def test_jitter_gap_instrument_uncertainty_and_empty_windows():
    b, o = trace_record(.001, [600.,600.,600.])
    o["trace"]["values"], o["trace"]["time_s"] = [], []
    assert dc.evaluate(dc.attach(b, o))["evidence"][0]["status"] == "UNKNOWN"
    b, o = trace_record(.001, [600.,600.,600.], time_error=.0004, jitter="common_offset")
    assert dc.evaluate(dc.attach(b,o))["evidence"][0]["status"] == "UNKNOWN"  # clock can move endpoints off capture
    b, o = trace_record(.001, [600.,600.,600.])
    o["uncertainty_abs"] = 2.
    assert dc.evaluate(dc.attach(b,o))["evidence"][0]["status"] == "UNKNOWN"


def test_physical_event_origin_requires_the_observed_transition_and_clock_bracket():
    b = dc.example()
    b["tests"][2]["signal"]["time_origin"] = "observed_contactor_opening"
    out = dc.evaluate(b)
    card = next(c for c in out["cards"] if c["test_id"] == "REGEN")
    row = measured(card, out["plan"], 690.)
    assert dc.evaluate(dc.attach(b, row))["evidence"][0]["status"] == "UNKNOWN"
    row.update(time_error_s=.0001, reference_event={"quantity":"main_contactor_open","unit":"1",
               "signal_path":"Demo/contactor/actual","basis":"independent position trace",
               "time_s":[-.0001,0,.001],"active":[False,True,True]})
    assert dc.evaluate(dc.attach(b, row))["evidence"][0]["status"] == "PASS"
    row["reference_event"]["active"] = [False,False,False]
    assert dc.evaluate(dc.attach(b, row))["evidence"][0]["status"] == "UNKNOWN"
    row["reference_event"]["active"] = [False,True,True]
    row["time_error_s"] = 0
    assert dc.evaluate(dc.attach(b, row))["evidence"][0]["status"] == "UNKNOWN"
    b, o = trace_record(.001, [600.,600.,600.])
    o["trace"]["time_s"] = [0.,.0001,.002]
    assert dc.evaluate(dc.attach(b,o))["evidence"][0]["status"] == "UNKNOWN"


def test_bus_link_separates_partial_and_common_cases_from_real_source_data():
    from traction_workbench.project import builtin_project
    from traction_workbench.studies import bus_energy
    from traction_workbench.studies.workbook import Study
    study = Study(builtin_project())
    spec = bus_energy.example()
    names = [c["name"] for c in spec["candidates"][:2]]
    study.set_task("bus_energy", spec)
    run = study.run("bus_energy")
    b = dc.from_bus_run(run, names)
    out = dc.evaluate(b)
    t = next(t for t in out["tests"] if t["role"] == "challenge")
    rows = run["result"]["candidates"]
    assert [p["interval"][0] for p in t["predictions"]] == [r["runs"][0]["peak_V"] for r in rows[:2]]
    assert t["accept"][1] == spec["max_V"] and t["port"] == "capacitor_dc_terminal"
    assert b["tests"][0]["predictions"] == [] and b["tests"][0]["accept"] is None
    assert out["cards"] == [] and out["budget_min"] is None and out["scheduled_min"] == 0
    assert any("예산" in gap for gap in out["gaps"])
    funded = copy.deepcopy(b)
    funded.update(budget_min=70, budget_basis="Test facility reservation LAB-19 · 7 min/per article")
    for case in funded["tests"]:
        case["cost_min"] = 7
        case["signal"]["uncertainty_abs"] = .5
        case["signal"]["basis"] = "LAB TEST-19, peak hold readout ±0.5 V"
    assert dc.evaluate(funded)["cards"] == []  # normal acceptance is still unresolved
    funded["tests"][0]["accept"] = [595.,605.]
    assert dc.evaluate(funded)["scheduled_min"] == 42
    assert dc.source_changes(b, run) == []
    b["tests"][1]["predictions"][0]["interval"][0] += 50.
    assert dc.source_changes(b, run)
    with pytest.raises(InputValidationError, match="Source-linked"):
        dc.seal(b)
    with pytest.raises(InputValidationError):
        dc.from_bus_run(run, names, "unknown corner")
    del spec["corners"]
    study.set_task("bus_energy", spec)
    single = dc.from_bus_run(study.run("bus_energy"), names)
    assert single["source"]["test_ids"] == ["명목"]
    assert single["tests"][1]["conditions"]["corner"]["capacitance_factor"] == 1


def test_matlab_campaign_driver_executes_only_the_allowlist_and_imports_actual_recordings(tmp_path, monkeypatch):
    exe = os.environ.get("TWB_OCTAVE") or shutil.which("octave-cli")
    if not exe:
        pytest.skip("GNU Octave is not installed; set TWB_OCTAVE for the MATLAB-language fixture")
    root = Path(__file__).resolve().parents[1]
    b = dc.example()
    plan = dc.seal(b)
    (tmp_path/"plan.json").write_text(json.dumps(plan,ensure_ascii=False),encoding="utf-8")
    fixtures = root/"tests"/"fixtures"/"campaign"
    matlab = root/"src"/"traction_workbench"/"mathworks"/"matlab"
    quote = lambda s: "'" + str(s).replace("'", "''") + "'"
    cmd = f"addpath({quote(matlab)});addpath({quote(fixtures)});runFixture({quote(tmp_path)});"
    result = subprocess.run([exe,"--quiet","--no-gui","--eval",cmd],capture_output=True,text=True,timeout=35)
    assert result.returncode == 0, result.stdout + result.stderr
    batch = json.loads((tmp_path/"captured.json").read_text())
    assert all(a["status"] == "CAPTURED" for a in batch["attempts"]) and len(batch["observations"]) == 6
    actual = dc.evaluate(dc.attach(b, batch))
    assert (actual["status"],actual["selected"],actual["excluded"]) == ("REVERSAL","C1000",["C500"])
    assert actual["evidence"][2]["value"] == pytest.approx(721.11,abs=.13)
    blocked = json.loads((tmp_path/"unmapped.json").read_text())
    assert not blocked["observations"] and all(r["status"] == "NOT_MAPPED" for r in blocked["attempts"])
    target = json.loads((tmp_path/"simulink-not-run.json").read_text())
    assert not target["observations"] and all(r["status"] == "NOT_RUN" for r in target["attempts"])
    from traction_workbench.cli import main
    from traction_workbench.project import builtin_project
    from traction_workbench.studies.workbook import Study
    record = tmp_path / "campaign.twb-study.json"
    study = Study(builtin_project())
    study.set_task("decision_campaign", b)
    study.run("decision_campaign")
    study.save(record)
    monkeypatch.setenv("PATH", str(Path(exe).resolve().parent) + os.pathsep + os.environ.get("PATH", ""))
    assert main(["study","run-cards",str(record),str(fixtures/"syntheticEnergyAdapter.m"),str(tmp_path),
                 "--runtime","octave"]) == 0
    reopened = Study.load(record)
    last = reopened.latest("decision_campaign")
    assert last["result"]["selected"] == "C1000" and reopened.replay(last["id"])["id"] == last["id"]


def test_system_transfer_uses_actual_voltage_at_common_shaft_point_only():
    from traction_workbench.project import builtin_project
    from traction_workbench.studies import system_design
    from traction_workbench.studies.workbook import Study
    spec = system_design.example()
    spec["candidates"] = [spec["candidates"][0], spec["candidates"][2], spec["candidates"][3]]
    study = Study(builtin_project())
    study.set_task("system", spec)
    run = study.run("system")
    names = [c["name"] for c in spec["candidates"]]
    b = dc.from_system(run, names[:2])
    out = dc.evaluate(b)
    test = next(t for t in out["tests"] if t["role"] == "challenge")
    assert test["port"] == "capacitor_dc_terminal" and test["accept"] == [None, spec["fault"]["limit_V"]]
    for p, row in zip(test["predictions"], run["result"]["candidates"]):
        f = row["fault"]
        assert p["interval"][0] == min(f["coarse"]["peak_V"], f["fine"]["peak_V"])
        assert p["source_ref"] == run["id"]
    assert dc.source_changes(b, run) == [] and out["selected"] is None
    assert not b["tests"][0]["predictions"] and any("held-out" in q for q in b["source"]["gaps"])
    with pytest.raises(InputValidationError, match="comparable"):
        dc.from_system(run, [names[0], names[-1]])  # requested -80 and capped -10 N·m cannot be the same test
    # A witnessed violation before a stopped run is not an upper bound for the whole planned window.
    from traction_workbench.studies.workbook import fingerprint
    stopped = copy.deepcopy(run)
    stopped["result"]["candidates"][0]["fault"]["fine"]["window_complete"] = False
    stopped["id"] = fingerprint({k: v for k, v in stopped.items() if k != "id"})
    with pytest.raises(InputValidationError, match="comparable"):
        dc.from_system(stopped, names[:2])
