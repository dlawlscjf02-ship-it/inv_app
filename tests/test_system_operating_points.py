"""One customer contract can pass at one regenerative point and fail at another."""

import copy
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.project import Project, builtin_project
from traction_workbench.studies import system_design as sd
from traction_workbench.studies import workbook
from traction_workbench.studies.review import at_path, html_report, view
from traction_workbench.studies.workbook import Study

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/rfq/regen_points.json"


def design():
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def test_both_physical_points_replay_and_identify_their_own_waveform(tmp_path):
    study = Study(builtin_project())
    study.set_task("system", design())
    with patch.object(sd, "_fault_case", wraps=sd._fault_case) as solve:
        first = study.run("system")
        assert solve.call_count == 1
        assert first["result"]["passing"] == ["A"]
        assert first["result"]["untested_regen_points"] == ["HIGH"]
        assert "미시험 회생점 HIGH" in view(first)["summary"]
        en = view(first, system_language="en")
        assert "Fault tests at LOW" in en["summary"] and "Untested regenerative points: HIGH" in en["summary"]
        assert "additional regenerative points" in en["next"]
        path = tmp_path / "regeneration.twb-study.json"
        study.save(path)
        study = Study.load(path)
        assert sd.add_untested_regen_points(study) == ["HIGH"]
        assert study.impact(first)
        run = study.run("system")
        assert [call.args[0]["line_id"] for call in solve.call_args_list] == ["LOW", "HIGH"]
        assert study.last_execution == {"run": run["id"], "computed_fault_cases": [["A", "HIGH"]],
                                        "reused_fault_cases": [["A", "LOW"]], "reused_from_run": first["id"]}
        study.save(path)
        study = Study.load(path)
        assert study.fault_reuse[run["id"]]["reused_from_run"] == first["id"]
        assert study.replay(run["id"]) == run
        assert [call.args[0]["line_id"] for call in solve.call_args_list[2:]] == ["LOW", "HIGH"]
    result = run["result"]
    row = result["candidates"][0]
    assert row["nominal"] == "PASS" and row["status"] == row["fault"]["status"] == "FAIL"
    assert not result["passing"] and "untested_regen_points" not in result
    assert row["fault"]["limiting_line_id"] == "HIGH" and "HIGH" in view(run)["next"]
    assert all(at_path(result, r["path"]) == r["value"] for r in view(run)["rows"])
    en = view(run, system_language="en")
    assert "HIGH" in en["next"] and any("Peak DC-link voltage (V)" in row["label"] for row in en["rows"])
    assert [(row["value"],row["path"]) for row in en["rows"]] == [(row["value"],row["path"]) for row in view(run)["rows"]]
    cases = sd.fault_cases(row, result["fault_condition"])
    assert list(cases) == ["LOW", "HIGH"] and cases["LOW"] == first["result"]["candidates"][0]["fault"]
    assert cases["LOW"]["voltage_status"] == "PASS" and cases["HIGH"]["voltage_status"] == "FAIL"
    assert cases["LOW"]["fine"]["peak_V"] < 850 < cases["HIGH"]["fine"]["peak_V"]
    with pytest.raises(InputValidationError, match="RFQ point"):
        sd.candidate_trajectory(study, "A")
    with pytest.raises(InputValidationError):
        sd.candidate_trajectory(study, "A", "OTHER")
    for point, target in (("LOW", -40), ("HIGH", -80)):
        case = cases[point]
        assert case["fine"]["status"] == case["coarse"]["status"]
        assert target - 2 <= min(case["fine"]["pre_torque_range_Nm"]) <= max(case["fine"]["pre_torque_range_Nm"]) <= target + 2
        child = sd.candidate_trajectory(study, "A", point)
        assert point in child.tasks["protection"]["basis"] and run["id"] in child.tasks["protection"]["basis"]
        assert child.run("protection")["result"]["metrics"]["v_dc_max_V"] == case["fine"]["peak_V"]


@pytest.mark.parametrize("points", [[], ["LOW", "LOW"], ["OTHER"], ["LOW", None], "LOW"])
def test_invalid_point_selections_rejected(points):
    spec = design()
    del spec["fault"]["line_id"]
    spec["fault"]["line_ids"] = points
    with pytest.raises(InputValidationError):
        sd.compare(spec, builtin_project())


def test_refinement_stops_between_adjacent_real_monitor_counts_and_names_the_phase_test(tmp_path):
    spec = design()
    spec["fault"].pop("line_id")
    spec["fault"]["line_ids"] = ["LOW", "HIGH"]
    spec["candidates"].append({**spec["candidates"][0], "name": "B", "debounce_ms": .2})
    study = Study(builtin_project())
    study.set_task("system", spec)
    first = study.run("system")
    assert first["result"]["next_tests"][0]["test_value"] == pytest.approx(.3125)
    middle = sd.add_next_test(study, 0)
    updated = study.run("system")
    assert study.last_execution["computed_fault_cases"] == [[middle,"LOW"],[middle,"HIGH"]]
    result = updated["result"]
    assert not result["next_tests"]
    edge, = result["resolved_debounce_intervals"]
    assert edge["period_ms"] == pytest.approx(.1)
    assert edge["low"] == [.3125, "PASS", middle] and edge["high"] == [.425, "FAIL", "A"]
    assert (edge["low_consecutive_samples"], edge["high_consecutive_samples"]) == (4, 5)
    assert "ADC" in view(updated)["next"] and "4회 PASS, 5회 FAIL" in view(updated)["next"]
    assert "4 consecutive samples" in view(updated, system_language="en")["next"]
    assert "5 it is FAIL" in view(updated, system_language="en")["next"]
    path = tmp_path / "resolved.twb-study.json"
    study.save(path)
    opened = Study.load(path)
    assert opened.latest("system") == updated and "4회 PASS, 5회 FAIL" in html_report(opened)
    with pytest.raises(InputValidationError):
        sd.add_next_test(opened, 0)


def test_ambiguous_selection_rejected_and_regen_detection_uses_signed_physical_ports():
    spec = design()
    spec["fault"]["line_ids"] = ["HIGH"]
    with pytest.raises(InputValidationError):
        sd.validate_fault_condition(spec["fault"], spec["offer"])
    offer = {"boundary": "e_axle", "lines": [
        {"id": "FORWARD", "output_speed_rpm": 1200, "output_torque_Nm": -400},
        {"id": "REVERSE", "output_speed_rpm": -1200, "output_torque_Nm": 400},
        {"id": "DRIVE", "output_speed_rpm": -1200, "output_torque_Nm": -400},
        {"id": "UNSPECIFIED", "output_speed_rpm": 1200},
        {"id": "STOP", "output_speed_rpm": 0, "output_torque_Nm": -400},
    ]}
    assert sd.untested_regen_lines(offer, {"line_id": "FORWARD"}) == ["REVERSE"]
    assert sd.untested_regen_lines(offer, None) == []


def fake_cases(monkeypatch, verdicts):
    """Instrument the expensive solver only; the RFQ, identity, report and file paths remain real."""
    calls = []

    def solver(fault, candidate, project, offer, line):
        point = line["id"]
        calls.append(point)
        voltage, extra = verdicts[point]
        return {"status": sd._combine([voltage, *extra.values()]), "reason": point,
                "voltage_status": voltage, "required_fault_verdicts": extra,
                "scenario": {"point": point}}

    monkeypatch.setattr(sd, "_fault_case", solver)
    return calls


def test_independent_tsr_failure_survives_step_ambiguity_only_at_the_qualified_point():
    spec = design()
    spec["fault"].update(line_id="HIGH", additional_requirements=["TSR-06"])
    product = builtin_project()
    reference = sd.compare(spec, product)["candidates"][0]["fault"]
    # Challenge the customer limit at the actual numerical boundary. The product TSR remains fixed at 850 V.
    spec["fault"]["limit_V"] = (reference["coarse"]["peak_V"] + reference["fine"]["peak_V"]) / 2
    case = sd.compare(spec, product)["candidates"][0]["fault"]
    assert {case["coarse"]["status"], case["fine"]["status"]} == {"PASS", "FAIL"}
    assert case["voltage_status"] == "UNKNOWN" and case["required_fault_verdicts"]["TSR-06"] == "FAIL"
    assert case["status"] == "FAIL"
    spec["fault"]["match_voltage_V"] = 0
    unmatched = sd.compare(spec, product)["candidates"][0]["fault"]
    assert "matching band" in unmatched["reason"]
    assert unmatched["required_fault_verdicts"]["TSR-06"] == unmatched["status"] == "UNKNOWN"


@pytest.mark.parametrize(("voltage", "extra", "combined"), [
    ("PASS", "PASS", "PASS"), ("PASS", "UNKNOWN", "UNKNOWN"), ("FAIL", "UNKNOWN", "FAIL"),
    ("PASS", "FAIL", "FAIL"),
])
def test_named_safety_gate_is_separate_from_voltage_and_open_gates_are_retried(monkeypatch, voltage, extra, combined):
    spec = design()
    del spec["fault"]["line_id"]
    spec["fault"].update(line_ids=["LOW", "HIGH"], additional_requirements=["TSR-X"])
    calls = fake_cases(monkeypatch, {"LOW": ("PASS", {"TSR-X": "PASS"}),
                                    "HIGH": (voltage, {"TSR-X": extra})})
    study = Study(builtin_project())
    study.set_task("system", spec)
    run = study.run("system")
    assert run["result"]["candidates"][0]["status"] == combined
    evidence = {r["label"]: r["value"] for r in view(run)["rows"]}
    assert evidence["A · HIGH · DC 링크 전압 판정"] == voltage
    assert evidence["A · HIGH · TSR-X"] == extra
    assert study.run("system") == run
    assert calls == (["LOW", "HIGH", "HIGH"] if extra == "UNKNOWN" else ["LOW", "HIGH"])


@pytest.mark.parametrize("change", ["rfq", "step", "limit", "candidate", "project", "environment", "source_hash"])
def test_changed_conditions_force_fresh_physics(monkeypatch, change):
    spec = design()
    calls = fake_cases(monkeypatch, {"LOW": ("PASS", {})})
    study = Study(builtin_project())
    study.set_task("system", spec)
    study.run("system")
    assert not study.last_execution["reused_fault_cases"]
    if change == "rfq":
        spec["offer"]["lines"][1]["text"] += " Rev B"
    elif change == "step":
        spec["fault"]["step_us"] /= 2
    elif change == "limit":
        spec["fault"]["limit_V"] += 1
    elif change == "candidate":
        spec["candidates"][0]["capacitance_uF"] += 1
    elif change == "project":
        product = study.project.to_dict()
        product["project"]["revision"] = "B"
        study.project = Project.from_dict(product)
    else:
        env = {**workbook.runtime(), ("platform" if change == "environment" else "source_sha256"):
               ("test platform" if change == "environment" else "")}
        monkeypatch.setattr(workbook, "runtime", lambda: env)
    study.set_task("system", spec)
    study.run("system")
    assert calls == ["LOW", "LOW"] and not study.last_execution["reused_fault_cases"]


def test_immutable_runs_and_validated_source_chain_through_restore(monkeypatch):
    calls = fake_cases(monkeypatch, {"LOW": ("PASS", {}), "HIGH": ("FAIL", {})})
    study = Study(builtin_project())
    study.set_task("system", design())
    first = study.run("system")
    sd.add_untested_regen_points(study)
    second = study.run("system")
    assert study.run("system", fresh=True) == second
    assert calls == ["LOW", "HIGH", "LOW", "HIGH"] and not study.last_execution["reused_fault_cases"]
    assert study.restore_inputs(first["id"]) == "system"
    assert study.run("system") == first and calls == ["LOW", "HIGH", "LOW", "HIGH"]
    doc = study.to_dict()
    assert list(doc["fault_reuse"]) == [second["id"]]
    assert Study.from_dict(doc).fault_reuse == study.fault_reuse
    report = html_report(study)
    assert "최초 저장 시 고장 계산" in report
    assert f'href="#run-{first["id"]}"' in report and f'id="run-{first["id"]}"' in report
    for invalid in ("no_source", "repeated_pair", "wrong_case", "cycle"):
        damaged = copy.deepcopy(doc)
        receipt = damaged["fault_reuse"][second["id"]]
        if invalid == "no_source":
            receipt["reused_from_run"] = "absent"
        elif invalid == "repeated_pair":
            receipt["computed_fault_cases"] = receipt["reused_fault_cases"]
        elif invalid == "wrong_case":
            receipt["computed_fault_cases"], receipt["reused_fault_cases"] = receipt["reused_fault_cases"], receipt["computed_fault_cases"]
        else:
            damaged["fault_reuse"][first["id"]] = copy.deepcopy(study.last_execution)
        with pytest.raises(InputValidationError):
            Study.from_dict(damaged)
