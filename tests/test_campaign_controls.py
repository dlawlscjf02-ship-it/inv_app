"""Decision evidence for protection trials with distinct HV and shaft measurement paths."""
import json
import math
import os
import shutil
from pathlib import Path

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.studies import decision_campaign as dc

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "fault_campaign"


def axle():
    return json.loads((EXAMPLE / "voltage-and-shaft.json").read_text(encoding="utf-8"))


def manifest(body):
    plan = dc.seal(body)
    return plan, json.loads(plan["manifest_json"])["cards"]


def record(plan, card, value):
    s = card["signal"]
    mapping = card["mapping"] or {}
    measurement = {"statistic": s["statistic"], "window_s": s["window_s"]}
    if s["statistic"] == "range":
        measurement.update(method="bounded_range", minimum=value, maximum=value)
    else:
        measurement.update(method="bounded_extremum", value=value)
    return {"schema": dc.OBSERVATION, "plan_sha256": plan["plan_sha256"], "card_id": card["id"],
            "test_id": card["test_id"], "candidate_id": card["candidate_id"], "specimen_id": card["specimen_id"],
            "origin": json.loads(plan["manifest_json"])["origin"], "run_id": "run-" + card["id"],
            "quantity": s["quantity"], "port": s["port"], "unit": s["unit"], "time_unit": "s",
            "time_origin": s["time_origin"], "measurement": measurement, "used_to_fit": False,
            "conditions": card["conditions"], "conditions_basis": "Test fixture setup record",
            "source_ref": "record/" + card["id"], "source_revision": mapping.get("revision", "R1"),
            "signal_path": mapping.get("signal_path", "observed/" + s["port"]),
            "uncertainty_abs": .1, "basis": "Synthetic independent peak-hold fixture."}


def opening(times=(-.0001, 0., .011), states=(False, True, True)):
    return {"quantity": "main_contactor_open", "unit": "1", "signal_path": "independent_resolver/position",
            "time_s": list(times), "active": list(states), "complete_transitions": True,
            "basis": "Synthetic actual-position event logger records each state change and end of recording."}


def external_case(body):
    plan, cards = manifest(body)
    records = []
    for card in cards:
        shaft = card["signal"]["quantity"] == "output_shaft_torque"
        value = (0. if shaft else 600.) if card["role"] == "normal" else (
            (-80. if shaft else 720.) if card["candidate_id"] in ("C500", "A") else (-40. if shaft else 670.))
        obs = record(plan, card, value)
        if card["signal"]["time_origin"] == "observed_contactor_opening":
            obs.update(reference_event=opening(), time_error_s=.0001, clock_error_model="common_offset")
        records.append(obs)
    return records


def test_archived_rpm_control_cannot_qualify_voltage_instrument_or_reject_specimen():
    # These two hashes were built by release 194a7f1 with its original scheduling algorithm.
    b = dc.example()
    assert dc.seal(b)["plan_sha256"] == "22c1895e41de4a60f2302afcb2992b6cad84ad254ed5343aaf8ef167d13b1c46"
    positive = dc.evaluate(dc.attach(b, external_case(b)))
    assert positive["selected"] == "C1000" and positive["excluded"] == ["C500"]
    n = b["tests"][0]
    n["signal"].update(quantity="shaft_speed", port="motor_shaft", unit="rpm", basis="Resolver at nominal 600 rpm")
    n["mapping"]["signal_path"] = "Bench/Resolver/rpm"
    unsealed = dc.evaluate(b)
    assert unsealed["cards"] == [] and "capacitor_dc_terminal" in unsealed["next_action"]
    b["plan_sha256"] = "48baafc959d0ba82cd71b7c0bbe2a210a40508b8bddf6381f7c39d5cb13cc809"
    archived = dc.evaluate(dc.attach(b, external_case(b)))
    assert len(archived["evidence"]) == 6
    assert (archived["status"], archived["selected"], archived["excluded"]) == ("EVIDENCE_REQUIRED", None, [])
    assert {r["control_status"] for r in archived["evidence"] if r["role"] != "normal"} == {"NO_MATCHING_CONTROL"}
    assert not any(c["normal_control_passed"] for c in archived["candidates"])
    b["tests"][2]["accept"][1] += 1.
    with pytest.raises(InputValidationError, match="plan"):
        dc.seal(b)


def test_registered_normal_paths_and_controls_are_separate_under_budget():
    b = axle()
    b["budget_min"] = 20
    plan = dc.evaluate(b)
    assert {c["test_id"] for c in plan["cards"]} == {"T-NORMAL", "T-OPEN", "T-HOLD"}
    assert plan["scheduled_min"] == 16
    result = dc.evaluate(dc.attach(b, external_case(b)))
    assert result["excluded"] == ["A"] and result["selected"] is None
    assert result["candidates"][1]["pending_validation_for"] == ["V-OPEN"] and "V-OPEN" in result["next_action"]
    # The held-out shaft observation cannot validate the capacitor criterion.
    b["budget_min"] = 36
    b["tests"] = [t for t in b["tests"] if t["id"] != "V-HOLD"]
    partial = dc.evaluate(dc.attach(b, external_case(b)))
    assert not partial["supported"] and "V-OPEN" in partial["next_action"]
    b["tests"][0]["conditions"]["battery_isolated"] = True
    partial = dc.evaluate(b)
    assert not any(c["test_id"].startswith("V-") for c in partial["cards"])
    assert any("capacitor_dc_terminal" in gap for gap in partial["gaps"])


@pytest.mark.parametrize("wrong", ["quantity", "port", "unit", "signal_path", "revision", "harness_id"])
def test_each_normal_channel_identity_is_material(wrong):
    b = axle()
    n = next(t for t in b["tests"] if t["id"] == "T-NORMAL")
    target = n["signal"] if wrong in ("quantity", "port", "unit") else n["mapping"]
    target[wrong] += "-different"
    assert {c["test_id"] for c in dc.evaluate(b)["cards"]} == {"V-NORMAL", "V-OPEN", "V-HOLD"}


def test_observed_normal_and_fault_use_same_acquired_path_and_revision():
    b = dc.example()
    for t in b["tests"]:
        t["mapping"] = None
    records = external_case(b)
    for o in records:
        if o["test_id"] == "NORMAL":
            o["signal_path"] = "spare-probe"
    result = dc.evaluate(dc.attach(b, records))
    assert result["excluded"] == [] and result["selected"] is None
    assert {row["control_status"] for row in result["evidence"] if row["role"] != "normal"} == {"RECORDED_PATH_CHANGED"}
    for o in records:
        o["signal_path"] = "probe-1"
        if o["test_id"] == "NORMAL":
            o["source_revision"] = "replaced amplifier"
    result = dc.evaluate(dc.attach(b, records))
    assert result["excluded"] == [] and result["selected"] is None


def test_full_normal_band_requires_both_extrema_across_whole_window():
    b = axle()
    plan, cards = manifest(b)
    card = next(c for c in cards if c["test_id"] == "V-NORMAL")
    o = record(plan, card, 600.)
    o["measurement"]["minimum"] = 580.
    row, = dc.evaluate(dc.attach(b, o))["evidence"]
    assert row["status"] == "FAIL" and row["minimum_interval"] == [579.9, 580.1]
    o["measurement"]["minimum"] = 600.
    assert dc.evaluate(dc.attach(b, o))["evidence"][0]["status"] == "PASS"
    o["measurement"] = {"value": 600., "method": "bounded_extremum", "statistic": "max", "window_s": [0, .01]}
    with pytest.raises(InputValidationError):
        dc.attach(b, o)


def test_different_bench_revision_cannot_become_evidence_by_changing_both_records():
    # Synthetic test doubles exercise the bench import contract without claiming any physical acquisition.
    b = dc.example()
    b.update(origin="bench", budget_basis="Unit-test fixture of an approved configuration.")
    for c in b["candidates"]:
        c["specimen_id"] = "fixture-" + c["id"]
    records = external_case(b)
    assert dc.evaluate(dc.attach(b, records))["status"] == "REVERSAL"
    for o in records:
        o["source_revision"] = "different-gain-table"
    changed = dc.evaluate(dc.attach(b, records))
    assert changed["selected"] is None and changed["excluded"] == []
    assert all(r["status"] == "UNKNOWN" and any("revision" in i for i in r["issues"])
               for r in changed["evidence"])


def test_fault_setpoint_requires_complete_physical_disconnect_or_timestamped_breach_in_witnessed_prefix():
    b = dc.example()
    t = b["tests"][2]
    t["conditions"]["faults"] = [{"kind": "battery_disconnect", "t_ms": 0}]
    t["signal"].update(time_origin="observed_contactor_opening", slew_bound_per_s=None)
    plan, cards = manifest(b)
    c = next(c for c in cards if c["test_id"] == "REGEN")
    o = record(plan, c, 680.)
    o.update(time_error_s=.0001, clock_error_model="common_offset", reference_event=opening())

    def check():
        row, = dc.evaluate(dc.attach(b, o))["evidence"]
        return row["status"]

    assert check() == "PASS"
    del o["reference_event"]["complete_transitions"]
    assert check() == "UNKNOWN"
    o["reference_event"] = opening((-.0001, 0., .0002))
    assert check() == "UNKNOWN"
    o["reference_event"] = opening((-.0001, 0., .003, .004, .012), (0, 1, 1, 0, 0))
    assert check() == "UNKNOWN"
    o["reference_event"] = opening((-.0001, 0., .0103, .012), (0, 1, 0, 0))
    assert check() == "PASS"
    o["reference_event"] = opening((-.0001, 0., .003, .004, .012), (0, 1, 1, 0, 0))
    del o["measurement"]
    o["trace"] = {"time_s": [-.0002, .001, .005, .0102], "values": [600., 720., 600., 600.]}
    assert check() == "FAIL"
    o["trace"]["values"] = [600., 600., 720., 600.]
    assert check() == "UNKNOWN"  # the breach followed reclosure
    t["signal"]["time_origin"] = "fault_command"
    plan, cards = manifest(b)
    c = next(c for c in cards if c["test_id"] == "REGEN")
    o = record(plan, c, 680.)
    assert check() == "UNKNOWN"


def test_missing_response_tail_preserves_a_direct_violation_without_claiming_compliance():
    b = dc.example()
    b["tests"][2]["signal"]["slew_bound_per_s"] = None
    plan, cards = manifest(b)
    card = next(c for c in cards if c["test_id"] == "REGEN")
    normal = next(c for c in cards if c["role"] == "normal" and c["candidate_id"] == card["candidate_id"])
    control = record(plan, normal, 600.)
    o = record(plan, card, 0.)
    del o["measurement"]
    o["trace"] = {"time_s": [.004], "values": [720.]}
    out = dc.evaluate(dc.attach(b, [control, o]))
    row = out["evidence"][-1]
    assert row["status"] == "FAIL" and row["observed_interval"] == [719.9, None] and row["coverage_issues"]
    assert out["excluded"] == [card["candidate_id"]]
    assert card["candidate_id"] not in out["next_action"]
    o["trace"]["values"] = [698.]
    row = dc.evaluate(dc.attach(b, o))["evidence"][0]
    assert row["status"] == "UNKNOWN" and row["observed_interval"] == [697.9, None]


def test_duplicate_channel_acquisition_cannot_support_independent_cases():
    b = axle()
    records = external_case(b)
    same = [o for o in records if o["test_id"] in ("V-OPEN", "V-HOLD") and o["candidate_id"] == "B"]
    for o in same:
        o["acquisition_ref"] = "SYN-capture.h5:trigger-17"
    result = dc.evaluate(dc.attach(b, records))
    assert result["selected"] is None
    assert all(e["status"] == "UNKNOWN" and any("acquisition" in i for i in e["issues"])
               for e in result["evidence"] if e["card_id"] in {o["card_id"] for o in same})
    same[-1]["acquisition_ref"] = "SYN-capture.h5:trigger-18"
    assert dc.evaluate(dc.attach(b, records))["selected"] == "B"


def test_live_octave_shaft_and_voltage_instrument_replay_and_render(tmp_path, monkeypatch):
    from traction_workbench.cli import main
    from traction_workbench.project import builtin_project
    from traction_workbench.studies.review import html_report, view
    from traction_workbench.studies.workbook import Study
    exe = os.environ.get("TWB_OCTAVE") or shutil.which("octave-cli")
    if not exe:
        pytest.skip("Set TWB_OCTAVE or install GNU Octave for the independent .m fixture.")
    monkeypatch.setenv("PATH", str(Path(exe).resolve().parent) + os.pathsep + os.environ.get("PATH", ""))
    b = axle()
    study = Study(builtin_project())
    study.set_task("decision_campaign", b)
    study.run("decision_campaign")
    path = tmp_path / "both.twb-study.json"
    study.save(path)
    assert main(["study", "run-cards", str(path), str(EXAMPLE / "syntheticAxleBrake.m"),
                 str(tmp_path), "--runtime", "octave"]) == 0
    reopened = Study.load(path)
    run = reopened.latest("decision_campaign")
    r = run["result"]
    assert (r["origin"], r["status"], r["selected"], r["excluded"]) == ("synthetic_replay", "REVERSAL", "B", ["A"])
    assert len(r["evidence"]) == 12 and reopened.replay(run["id"])["id"] == run["id"]
    for row in r["evidence"]:
        if row["role"] == "normal":
            assert row["status"] == "PASS"
            continue
        rpm = 700 if row["test_id"].endswith("HOLD") else 600
        small = row["candidate_id"] == "A"
        target = (32 if small else 16) * rpm/600
        current = target * (1 - math.exp(-.01/.002))
        shaft = -2.5 * current
        joules = .9 * 2.5 * target * (rpm*math.pi/30) * (.01 - .002*(1-math.exp(-.01/.002)))
        voltage = math.sqrt(600**2 + 2*joules / (.0005 if small else .001))
        expected = voltage if row["unit"] == "V" else shaft
        lo, hi = row["observed_interval"]
        assert row["control_status"] == "PASS" and lo <= expected <= hi
        assert row["status"] == ("FAIL" if small else "PASS")
    matrix = view(run)["matrix"]
    assert "정상 대조" in matrix["headers"]
    assert any("T-NORMAL · 확인" in row for row in matrix["rows"])
    assert "reducer_output_shaft" in html_report(reopened)


def test_replay_lists_new_control_provenance_but_keeps_changed_verdicts():
    from traction_workbench.studies.commands import _added_review_fields
    before = {"environment": {"software": "0.7.0"}, "kind": "decision_campaign",
              "result": {"evidence": [{"card_id": "HV", "status": "PASS"}], "selected": "B"}}
    now = {"result": {"evidence": [{"card_id": "HV", "status": "UNKNOWN", "control_status": "UNKNOWN"}],
                      "selected": None, "supported": []}}
    assert _added_review_fields(before, now) == {"evidence[0].control_status", "supported"}


def test_desktop_choice_starts_on_supported_article_and_keeps_an_intentional_disposition(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from traction_workbench.desktop.main_window import MainWindow
    from traction_workbench.project import builtin_project
    from traction_workbench.studies.workbook import Study

    app = QApplication.instance() or QApplication([])
    prev = app.property("twb_selftest")
    app.setProperty("twb_selftest", True)
    win = MainWindow()
    try:
        win.show()
        win.show_page("study")
        page = win.pages["study"]
        b = axle()
        study = Study(builtin_project())
        study.set_task("decision_campaign", b)
        study.run("decision_campaign")
        untested = tmp_path / "not-tested.twb-study.json"
        study.save(untested)
        study.set_task("decision_campaign", dc.attach(b, external_case(b)))
        run = study.run("decision_campaign")
        path = tmp_path / "completed.twb-study.json"
        study.save(path)
        assert page.open_study(untested)
        assert page.target.currentData() == "A" and page.disposition.currentData() == "defer"
        assert page.open_study(path)
        assert page.target.currentData() == "B" and page.disposition.currentData() == "adopt"
        a_row = page._decision_targets.index("A")
        page.decision_table.selectRow(a_row)
        assert page.target.currentData() == "A" and page.disposition.currentData() == "reject"
        # A human may choose to defer a witnessed failure with a recorded reason; a refresh keeps the draft.
        page.disposition.setCurrentIndex(page.disposition.findData("defer"))
        page.reason.setText("Investigate signed torque calibration before making the disposition.")
        page.refresh()
        assert page.target.currentData() == "A" and page.disposition.currentData() == "defer"
        page.record_choice()
        assert page.study.current_choices(run["id"])["A"]["action"] == "defer"
        saved = tmp_path / "human-choice.twb-study.json"
        assert page.save_study(saved) and page.open_study(saved)
        assert page.target.currentData() == "A" and page.disposition.currentData() == "defer"
    finally:
        win.close()
        app.processEvents()
        app.setProperty("twb_selftest", prev)
