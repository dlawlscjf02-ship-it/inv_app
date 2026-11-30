"""Round trip a scoped company fault through the real Python engine and a labeled synthetic trace."""
import copy
import json
from pathlib import Path

import pytest

from traction_workbench.cli import main
from traction_workbench.errors import InputValidationError
from traction_workbench.extensions.faultsim.study import load_scenario
from traction_workbench.files import load_json_file
from traction_workbench.mathworks.fault_link import bind_fault, inspect_inventory, prepare_screen
from traction_workbench.mathworks.fault_trace import SCHEMA, compare_trace
from traction_workbench.project import builtin_project, save_project
from traction_workbench.studies.workbook import Study

DEMO = Path(__file__).resolve().parents[1] / "examples" / "fault_link"
FILE = DEMO / "synthetic.inventory.json"
SOURCE = {"model": "DemoPlant", "element": "DemoPlant/MainContactor", "name": "회생 중 접촉기 열림"}


@pytest.fixture(scope="module")
def paired(tmp_path_factory):
    root = tmp_path_factory.mktemp("company-fault")
    project = root / "project.json"
    save_project(builtin_project(), project)
    binding, result = root / "reviewed.json", root / "screen.twb-study.json"
    args = ["fault-link", "bind", str(FILE), "--project", str(project), "--scenario", str(DEMO / "regen.scenario.json"),
            "--model", SOURCE["model"], "--element", SOURCE["element"], "--name", SOURCE["name"],
            "--rationale", "Synthetic contactor, signed shaft torque, same initial clock.", "--out", str(binding)]
    assert main(args) == 0
    assert main(args) == 4  # a reviewed file is never overwritten
    assert main(["fault-link", "screen", str(FILE), "--binding", str(binding), "--project", str(project),
                 "--out", str(result)]) == 0
    doc, bound, study = load_json_file(FILE), load_json_file(binding), Study.load(result)
    assert study.latest("protection")["result"]["fault_exposure"][0]["injected"]
    assert "Simulink / Simscape: NOT_RUN" in study.tasks["protection"]["basis"]
    return doc, bound, study


def target_for(bound, study):
    tr = study.latest("protection")["result"]["trace"]
    return {"schema": SCHEMA, "origin": "SYNTHETIC_FIXTURE", "run_id": "planted-offset", "release": "fixture",
            "revision": "DEMO-A", "binding_sha256": bound["binding_sha256"], "fault": SOURCE,
            "conditions": {"speed_rpm": 12000, "torque_Nm": -80},
            "signal_path": "DC link/truth", "activity_path": "DC link/fault active",
            "quantity": "dc_link_voltage", "unit": "V", "time_s": tr["t"], "values": [v + 5 for v in tr["v_dc"]],
            "activity_time_s": [0, 0.0099, 0.01, 0.08], "fault_active": [False, False, True, True]}


def test_sampled_comparison_recovers_planted_offset_and_time_bracket(paired):
    doc, bound, study = paired
    report = compare_trace(doc, bound, study, target_for(bound, study))
    assert report["status"] == "COMPARED_AT_SAMPLES" and report["safety_verdict"] == "NOT_ASSESSED"
    assert report["target_minus_python"] == pytest.approx({"minimum": 5, "maximum": 5})
    assert report["injection_delta_bracket_ms"] == pytest.approx([-0.1, 0], abs=1e-9)
    assert report["target"]["samples"] > 1000 and report["target"]["largest_gap_s"] > 0


@pytest.mark.parametrize("key,replacement", [
    ("unit", "kV"), ("binding_sha256", "other"), ("revision", "DEMO-B"), ("origin", "unidentified"),
    ("fault", {**SOURCE, "model": "other"}), ("conditions", {"speed_rpm": 12000, "torque_Nm": 80}),
    ("time_s", [0, 2, 1]), ("values", [float("nan")]), ("fault_active", [0, 0, 0.4, 1]),
])
def test_foreign_or_invalid_logs_cannot_be_compared(paired, key, replacement):
    doc, bound, study = paired
    target = target_for(bound, study)
    target[key] = replacement
    with pytest.raises(InputValidationError):
        compare_trace(doc, bound, study, target)


@pytest.mark.parametrize("update", [
    {"fault_active": [0, 0, 0, 0]}, {"fault_active": [1, 1, 1, 1]},
    {"fault_active": [0, 1, 0, 1]}, {"activity_time_s": [0, 0.001, 0.01, 0.02]},
    {"time_s": [0, 0.08], "values": [600, 601]},
])
def test_missing_exposure_window_or_samples_stays_insufficient(paired, update):
    doc, bound, study = paired
    report = compare_trace(doc, bound, study, {**target_for(bound, study), **update})
    assert report["status"] == "INSUFFICIENT_EVIDENCE" and report["issues"] and "target_minus_python" not in report


def test_partial_inventory_has_scope_and_does_not_block_an_independent_known_fault(paired):
    raw, _, study = paired
    doc = copy.deepcopy(raw)
    doc["models"].append({"name": "Other", "status": "NOT_READ", "faults": [], "detail": "not open"})
    review = inspect_inventory(doc)
    assert review["status"] == "PARTIAL" and "Other: not open" in review["issues"]
    bound = bind_fault(doc, study.project, SOURCE, load_scenario(DEMO / "regen.scenario.json"), "reviewed equivalent")
    assert "Other: not open" in prepare_screen(doc, bound, study.project).tasks["protection"]["basis"]
    doc["models"][1]["faults"].append(doc["models"][1]["faults"][0])
    with pytest.raises(InputValidationError, match="ambiguous"):
        inspect_inventory(doc)


def test_changes_and_unmapped_trigger_require_review(paired):
    raw, binding, study = paired
    assert inspect_inventory(raw)["table_counts"]["components"] == 2
    with pytest.raises(InputValidationError, match="revision"):
        prepare_screen({**raw, "revision": "DEMO-B"}, binding, study.project)
    changed = copy.deepcopy(binding)
    changed["scenario"]["speed_rpm"] = 20
    with pytest.raises(InputValidationError, match="changed"):
        prepare_screen(raw, changed, study.project)
    scenario = load_scenario(DEMO / "regen.scenario.json")
    for changes in ({"trigger": "Conditional", "start_s": None}, {"has_behavior": False}, {"start_s": None},
                    {"start_s": 0.1}):
        doc = copy.deepcopy(raw)
        doc["models"][1]["faults"][0].update(changes)
        with pytest.raises(InputValidationError):
            bind_fault(doc, study.project, SOURCE, scenario, "reviewed equivalent")
    doc["models"][1]["faults"][0]["start_s"] = 0
    scenario["faults"][0]["t_ms"] = 0
    assert bind_fault(doc, study.project, SOURCE, scenario, "injected at start")["source"] == SOURCE
    scenario["faults"][0]["t_ms"] = 1e-12
    with pytest.raises(InputValidationError, match="time"):
        bind_fault(doc, study.project, SOURCE, scenario, "different scheduled instant")
    another = study.project.with_section("controller", {**study.project.data("controller"), "review_mark": "changed"})
    with pytest.raises(InputValidationError, match="revision"):
        prepare_screen(raw, binding, another)


def test_cli_persists_comparison_for_agent(paired, tmp_path):
    doc, bound, study = paired
    path, bpath, tracepath, out = [tmp_path / n for n in ("run.json", "binding.json", "trace.json", "compare.json")]
    study.save(path, create=True)
    bpath.write_text(json.dumps(bound), encoding="utf-8")
    tracepath.write_text(json.dumps(target_for(bound, study)), encoding="utf-8")
    assert main(["fault-link", "compare", str(FILE), "--binding", str(bpath), "--study", str(path),
                 "--trace", str(tracepath), "--out", str(out)]) == 0
    assert load_json_file(out)["source"]["origin"] == "SYNTHETIC_FIXTURE"
