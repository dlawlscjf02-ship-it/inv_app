import copy
import csv
import io
import json
import subprocess
import sys

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.project import builtin_project
from traction_workbench.studies import duty_evidence, duty_workflow, inverse_design
from traction_workbench.studies.review import at_path, csv_report, html_report
from traction_workbench.studies.workbook import Study, example_input


WEAK = "M140 / I280 / G9 / C140"
STRONG = "M140 / I280 / G9 / C30"


def test_all_static_source_and_current_only_repair_do_not_require_inventing_a_hold_time():
    s = Study(builtin_project())
    catalog = inverse_design.example()
    catalog["offer"]["lines"] = [q for q in catalog["offer"]["lines"] if q["scope"] == "static"]
    s.set_task("inverse_design", catalog)
    parent = s.run("inverse_design")
    other = "M140 / I280 / G11 / C30"
    body = duty_workflow.from_inverse(catalog, other, STRONG, alternative_limit_A=155)
    assert not body["queries"]
    body["repair_policy"] = {"design_id": body["designs"][1]["id"], "current_A_peak": {"min": 230, "max": 240, "step": 5}}
    s.set_task("duty_envelope", body, sources={"inverse_design": parent["id"]})
    out = s.run("duty_envelope")["result"]
    assert out["decision"]["status"] == "NO_FEASIBLE_MODEL"
    opt, = out["repairs"]["design_options"]
    assert opt["change"]["to"] == 235 and opt["after"]["joint_status"] == "PASS"
    derived = duty_workflow.fork_repair(s, opt["id"]).run("duty_envelope")["result"]["decision"]
    assert derived["model_fit_ids"] == [opt["target_id"]] and not derived["query_model_fit_ids"]
    assert not derived["physical_fit_ids"] and derived["query_count"] == 0


def test_rehandoff_keeps_independent_duties_and_never_substitutes_them_for_revised_customer_lines():
    study = Study(builtin_project())
    offer = inverse_design.example()
    def handoff(source):
        study.set_task("inverse_design", source)
        p = study.run("inverse_design")
        return duty_workflow.from_inverse(source, WEAK, STRONG), p["id"]
    initial, first_id = handoff(offer)
    original = initial["queries"][0]
    initial["queries"] = [{**original, "load_s": 3}, {**original, "id": "REPEAT", "cycles": 6, "rest_s": 5}]
    study.set_task("duty_envelope", initial, sources={"inverse_design": first_id})
    revised = copy.deepcopy(offer)
    revised["offer"]["revision"] = "B"
    low = revised["offer"]["lines"][0]
    low.update(duration_s=40, text=low["text"].replace("30 s", "40 s"))
    body, _ = handoff(revised)
    carried = duty_workflow.carry_forward(study, body)
    assert [(q["id"], q["load_s"]) for q in carried["queries"]] == [
        ("LOW", 40), ("LOW · 이전 연구 추가 조건", 3), ("REPEAT", 30)]
    assert [r["from"] for r in carried["source_rfq"]["carried_queries"]] == ["LOW", "REPEAT"]
    assert initial["queries"][0]["load_s"] == 3
    unrelated = copy.deepcopy(revised)
    unrelated["offer"]["customer"] += " II"
    another, _ = handoff(unrelated)
    assert [q["id"] for q in duty_workflow.carry_forward(study, another)["queries"]] == ["LOW"]


def test_rfq_transfer_preserves_port_duration_and_parent_but_separates_exploration():
    study = Study(builtin_project())
    original = inverse_design.example()
    study.set_task("inverse_design", original)
    parent = study.run("inverse_design")
    b = duty_workflow.from_inverse(original, WEAK, STRONG)
    assert [(q["id"], q["load_s"]) for q in b["queries"]] == [("LOW", 30)]
    assert [q["usage"] for q in b["source_rfq"]["lines"]] == ["duty_query", "exploration", "exploration"]
    study.set_task("duty_envelope", b, sources={"inverse_design": parent["id"]})
    record = study.run("duty_envelope")
    assert [d["status"] for d in record["result"]["queries"][0]["results"]] == ["FAIL", "PASS"]
    rendered = html_report(study)
    assert "원본 RFQ 요구의 적용 범위" in rendered and original["offer"]["lines"][0]["text"] in rendered
    q = dict(b["profiles"][0], load_s=35)
    q.pop("id")
    updated = duty_workflow.with_query(b, "RFQ-35", q)
    study.set_task("duty_envelope", updated, sources={"inverse_design": parent["id"]})
    assert study.impact(record) and not study.impact(parent)
    updated["source_rfq"]["catalog_sha256"] = "fabricated"
    study.set_task("duty_envelope", updated, sources={"inverse_design": parent["id"]})
    with pytest.raises(InputValidationError, match="catalog_sha256"):
        study.arguments("duty_envelope")


@pytest.mark.parametrize("change", [
    {"text": "감속기 출력축 250 rpm에서 400 N·m를 30 s 유지."},
    {"max_loss_W": 10}, {"open_clauses": ["EMC"]}, {"initial_state": "hot"},
    {"winding_temp_C": 115}, {"initial_state": "cold"}, {"initial_state": "ambient"}, {"text": ""},
])
def test_open_customer_clause_does_not_turn_into_a_duty_acceptance(change):
    original = inverse_design.example()
    original["offer"]["lines"][0].update(change)
    b = duty_workflow.from_inverse(original, WEAK, STRONG)
    assert not b["queries"] and b["source_rfq"]["lines"][0]["usage"] == "exploration"


def test_control_change_is_a_distinct_study_and_0_A_means_disabled():
    original = inverse_design.example()
    with pytest.raises(InputValidationError):
        duty_workflow.from_inverse(original, STRONG, STRONG)
    b = duty_workflow.from_inverse(original, STRONG, STRONG, alternative_limit_A=0)
    assert b["designs"][1]["control"]["current_limit_A_peak"] == 0
    assert b["designs"][0]["catalog"] == b["designs"][1]["catalog"]


def test_library_accumulates_atomically_and_preserves_source_files(tmp_path):
    raw = duty_evidence.example()
    b = {"evidence": raw}
    path = tmp_path / "bench.twb-duty-library.json"
    lib = duty_workflow.save_library(b, path)
    original = path.read_bytes()
    assert duty_workflow.save_library(b, path) == lib
    assert path.read_bytes() == original
    corrupted = copy.deepcopy(lib)
    corrupted["evidence"]["captures"][0]["unit_id"] = "another-unit"
    with pytest.raises(InputValidationError):
        duty_workflow.merge_evidence({}, corrupted)
    conflict = copy.deepcopy(raw)
    conflict["captures"][0]["source"] = "contradicts the existing acquisition"
    with pytest.raises(InputValidationError):
        duty_workflow.save_library({"evidence": conflict}, path)
    assert path.read_bytes() == original
    second = copy.deepcopy(raw)
    second["captures"][0].update(id="T2", acquisition_id="A2")
    merged = duty_workflow.save_library({"evidence": second}, path)
    assert [c["id"] for c in duty_workflow.merge_evidence({}, merged)["evidence"]["captures"]] == [
        raw["captures"][0]["id"], "T2"]
    with duty_workflow._library_writer(path):
        with pytest.raises(InputValidationError):
            duty_workflow.save_library(b, path)
    assert json.loads(path.read_text()) == merged
    crash = subprocess.run([sys.executable, "-c", (
        "import os,sys\nfrom pathlib import Path\n"
        "from traction_workbench.studies.duty_workflow import _library_writer\n"
        "with _library_writer(Path(sys.argv[1])): os._exit(17)"), str(path)])
    assert crash.returncode == 17 and duty_workflow.save_library(b, path) == merged
    path.write_text('{"schema":"twb-engineering-study/1"}')
    with pytest.raises(InputValidationError):
        duty_workflow.save_library(b, path)
    assert path.read_text() == '{"schema":"twb-engineering-study/1"}'


def test_offline_report_and_csv_can_explain_an_incomplete_customer_query():
    study = Study(builtin_project())
    b = example_input("duty_envelope")
    b["queries"][0]["torque_Nm"] = None
    b["profiles"][0]["speed_rpm"] = None
    study.set_task("duty_envelope", b)
    record = study.run("duty_envelope")
    r = record["result"]
    assert all(p["status"] == "UNKNOWN" for p in r["queries"][0]["results"])
    report = html_report(study)
    assert "미확정" in report and "실측 근거" in report
    rows = list(csv.DictReader(io.StringIO(csv_report(study))))
    paths = [json.loads(row["result_path_json"]) for row in rows]
    assert ["queries", 0, "results", 0, "evidence", "status"] in paths
    assert ["cells", 0, "results", 0, "status"] in paths
    assert all(at_path(r, path) == json.loads(row["value_json"]) for path, row in zip(paths, rows))
