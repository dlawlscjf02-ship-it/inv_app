"""Cross-study decision and display contracts shared by the packaged GUI, CLI and offline report."""
import copy

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.project import builtin_project
from traction_workbench.studies.decision_flows import fork_inverse_candidate
from traction_workbench.studies.review import html_report, view
from traction_workbench.studies.workbook import Study, example_input


def test_saved_product_rechecks_its_exact_parts_against_edited_rfq(tmp_path):
    study = Study(builtin_project())
    study.set_task("inverse_design", example_input("inverse_design"))
    search = study.run("inverse_design")
    selected, = search["result"]["feasible"]
    child = fork_inverse_candidate(study, selected)
    new_run = child.run("inverse_design")
    assert new_run["result"]["feasible"] == [selected]
    assert new_run["task"]["sources"] == {"offer": child.latest("offer")["id"]}
    assert len(new_run["result"]["candidates"]) == 1
    path = tmp_path / "chosen.twb-study.json"
    child.save(path)
    child = Study.load(path)
    changed = copy.deepcopy(child.tasks["offer"]["input"])
    changed["revision"] += ".1"
    child.set_task("offer", changed)
    assert any("revision" in reason for reason in child.impact(new_run))
    with pytest.raises(InputValidationError):
        child.run("inverse_design")


def test_time_on_candidate_card_and_report_is_the_reserved_time():
    study = Study(builtin_project())
    study.set_task("decision_campaign", example_input("decision_campaign"))
    registered = study.run("decision_campaign")
    rows = view(registered)["matrix"]["rows"]
    times = [r[-1] for r in rows if type(r[-1]) is int]
    assert sum(times) == registered["result"]["scheduled_min"] == 20
    html = html_report(study)
    assert "전체 계산 근거" in html and "실행 SHA-256" in html
    assert "C500" in html and "C1000" in html
    request = copy.deepcopy(registered["task"]["input"])
    request["observations"] = [{"card_id": "untested"}]
    new_study = Study(builtin_project())
    new_study.set_task("decision_campaign", request)
    with pytest.raises(InputValidationError, match="기록"):
        new_study.run("decision_campaign")


def test_physical_pass_requires_qualified_band_even_if_an_evidence_dictionary_is_present():
    study = Study(builtin_project())
    study.set_task("peak_evidence", example_input("peak_evidence"))
    run = study.run("peak_evidence")
    assert run["result"]["physical_band_V"] is None
    run["result"]["status"] = "PASS"
    with pytest.raises(InputValidationError, match="전압 상한"):
        view(run)


def test_bus_inspection_and_csv_are_the_selected_corner():
    pytest.importorskip("PySide6")
    from traction_workbench.desktop.pages import study_plot
    study = Study(builtin_project())
    study.set_task("bus_energy", example_input("bus_energy"))
    run = study.run("bus_energy")
    v = view(run)
    model = run["result"]["candidates"][2]
    case = model["runs"][1]
    columns = study_plot.columns(run, "voltage/2/1")
    assert set(columns["candidate"]) == {model["name"]}
    assert columns["DC link [V]"] == [row["V"] for row in case["trace"]]
    assert columns["t_ms"] == [row["t_ms"] for row in case["trace"]]
    assert v["matrix"]["rows"][5][4] == "관측창 내 없음"
