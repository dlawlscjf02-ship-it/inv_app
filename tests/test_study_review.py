"""Evidence presented by the offline report, CSV and UI must lead back to the same computed values."""
import copy
import csv
import io
import json

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.project import builtin_project
from traction_workbench.studies.review import at_path, csv_report, html_report, view
from traction_workbench.studies.workbook import Study, example_input


@pytest.fixture(scope="module")
def study():
    s = Study(builtin_project())
    for kind in ("requirement", "experiment", "protection", "correlation"):
        s.set_task(kind, example_input(kind))
        s.run(kind)
    return s


def test_every_displayed_cell_resolves_to_the_actual_evidence(study):
    for run in study.runs:
        v = view(run)
        assert v["rows"]
        for row in v["rows"]:
            assert row["path"] and at_path(run["result"], row["path"]) == row["value"]
    req = view(study.latest("requirement"))
    assert any(x["path"][-1] == "slack" and x["value"] == pytest.approx(0.) for x in req["rows"])
    assert any(x["path"] == ["layers", "model", "status"] for x in req["rows"])
    assert all(x["label"] != "mathematical" for x in req["rows"])
    test = view(study.latest("correlation"))
    assert test["next"] == study.latest("correlation")["result"]["next_test"]["action"]
    assert any(x["path"][-1] == "R_interval_ohm" for x in test["rows"])
    assert any(x["path"][-1] == "band_V" for x in test["rows"])


def test_csv_checks_impact_once_per_run_and_keeps_exact_numeric_values(study, monkeypatch):
    calls = []
    real = study.impact
    def counted(run):
        calls.append(run["id"])
        return real(run)
    monkeypatch.setattr(study, "impact", counted)
    reports = list(csv.DictReader(io.StringIO(csv_report(study))))
    results = {r["id"]: r["result"] for r in study.runs}
    assert calls == list(results)
    assert {row["run"] for row in reports} == set(results)
    for row in reports:
        assert json.loads(row["value_json"]) == at_path(results[row["run"]], json.loads(row["result_path_json"]))


def test_open_questions_render_without_fabricated_numbers(tmp_path):
    s = Study(builtin_project())
    req = example_input("requirement")
    req["requirement"]["conditions"]["speed"].pop("kind")
    s.set_task("requirement", req)
    s.run("requirement")
    c = example_input("correlation")
    c["csv_text"] = c["csv_text"].splitlines()[0] + "\n"
    s.set_task("correlation", c, "<표기 그대로> 필요한 측정")
    s.run("correlation")
    s.decide(s.latest("correlation")["id"], "defer", "correlation", "독립 run과 계측 조건 필요")
    s.save(tmp_path / "review.twb-study.json")
    restored = Study.load(tmp_path / "review.twb-study.json")
    assert view(restored.latest("requirement"))["status"] == "INPUT_REQUIRED"
    raw = csv_report(restored)
    assert not any(r["metric"] == "식별된 전원 저항 (Ω)" for r in csv.DictReader(io.StringIO(raw)))
    html = html_report(restored)
    assert "독립 run과 계측 조건 필요" in html and "&lt;표기 그대로&gt;" in html
    assert "UNKNOWN" in html and "INPUT_REQUIRED" in html


def test_report_keeps_snapshot_settings_scope_choices_and_stale_label(study):
    # Serializing and reopening keeps the original source and decision, even after the active request changes.
    s = Study.from_dict(copy.deepcopy(study.to_dict()))
    run = s.latest("experiment")
    candidate = run["result"]["candidates"][0]["id"]
    s.decide(run["id"], "adopt", candidate, "시험 조건과 비교한 기준안 채택")
    source = s.tasks["experiment"]["input"]
    s.set_task("experiment", {**source, "max_iterations": 60})
    html = html_report(s)
    for text in ("시험 조건과 비교한 기준안 채택", "재계산 필요", "max_iterations", "source_tol_V", "voltage_abs_tol_V",
                 "미탐색 영역", "고장별 관측 근거", "CSV SHA-256", "구현·실행 환경"):
        assert text in html
    assert s.latest("correlation")["result"]["csv_sha256"] in html


def test_incomplete_or_corrupted_result_is_an_explicit_data_error(study):
    with pytest.raises(InputValidationError, match="근거 필드"):
        view({"kind":"requirement", "result":{"verdict":"PASS"}})
    damaged = copy.deepcopy(study.latest("protection"))
    damaged["result"]["verdicts"]["TSR-01"] = "undefined"
    with pytest.raises(InputValidationError, match="판정값"):
        view(damaged)
    changed = copy.deepcopy(study.to_dict())
    changed["runs"][-1]["result"]["parameter"]["R_eq_ohm"] = 99.
    with pytest.raises(InputValidationError, match="근거"):
        Study.from_dict(changed)



def test_english_system_terms_preserve_unknown_evidence_and_empty_paths():
    from traction_workbench.studies.review import evidence_text
    from traction_workbench.studies.system_terms import check_title, term
    assert evidence_text({"value": "명시적 무제한", "path": []}, "en") == "명시적 무제한"
    assert check_title(None, "en") == check_title({}, "en") == ""
    assert check_title({"label": "Customer-defined acceptance"}, "en") == "Customer-defined acceptance"
    assert check_title({"id": "independent_sensor_band", "label": "추가 판정"}, "en") == "Independent sensor band"
    assert term("Future field", "en") == "Future field"
