"""Integration contracts for immutable evidence, selective re-evaluation and safe handover."""

import copy
import json

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.project import builtin_project
from traction_workbench.studies.review import html_report
from traction_workbench.studies.workbook import (
    Study,
    apply_correlated_source,
    example_input,
    experiment_from_requirement,
    fingerprint,
)


@pytest.fixture
def workbook():
    study = Study(builtin_project())
    study.set_task("requirement", example_input("requirement"))
    return study


def test_same_conditions_and_witness_survive_reopen_and_projection(workbook, tmp_path):
    r = workbook.run("requirement")
    assert r["result"]["verdict"] == "PASS"
    assert r["result"]["conditions"][0]["shaft_torque_Nm"] == pytest.approx(150, abs=0.001)
    experiment_from_requirement(workbook)
    exp = workbook.run("experiment")
    assert exp["result"]["candidates"][0]["verdict"] == "PASS"
    workbook.decide(exp["id"], "defer", "기준안", "실측 정격 필요")
    file = tmp_path / "team.twb-study.json"
    workbook.save(file)
    reopened = Study.load(file)
    assert reopened.choices == workbook.choices
    assert not reopened.impact(reopened.latest("experiment"))
    assert reopened.replay(r["id"])["result"] == r["result"]
    html = html_report(reopened)
    assert "실측 정격 필요" in html and "REQ-TS-012" in html


def test_consumers_only_go_stale_and_historical_results_can_be_replayed(workbook):
    req = workbook.run("requirement")
    workbook.set_task("correlation", example_input("correlation"))
    corr = workbook.run("correlation")
    experiment_from_requirement(workbook)
    exp = workbook.run("experiment")
    p = workbook.project
    controller = p.data("controller")
    controller["fsw_kHz"] += 1
    workbook.project = p.with_section("controller", controller)
    assert not any(workbook.impact(x) for x in (req, corr, exp))
    data = p.data("dc_source")
    data["limits"]["discharge_power_max_W"] = 50_000
    workbook.project = workbook.project.with_section("dc_source", data)
    assert "sections.dc_source.data.limits.discharge_power_max_W" in workbook.impact(req)
    assert not workbook.impact(corr)
    assert workbook.impact(exp)
    with pytest.raises(InputValidationError):
        workbook.decide(exp["id"], "adopt", "기준안", "이전 입력에서 계산")
    with pytest.raises(InputValidationError):
        workbook.run("experiment")
    assert workbook.run("requirement")["result"]["verdict"] == "FAIL"
    assert workbook.replay(req["id"])["result"]["verdict"] == "PASS"
    experiment_from_requirement(workbook)
    assert workbook.run("experiment")["result"]["candidates"][0]["verdict"] == "FAIL"


def test_even_provenance_only_changes_require_rechecking(workbook):
    req = workbook.run("requirement")
    p = workbook.project
    workbook.project = p.with_section("drive", p.data("drive"), {"source": "independent source, unverified"})
    assert any(x.startswith("sections.drive.provenance") for x in workbook.impact(req))


def test_linked_observations_keep_the_independent_validation_domain(workbook):
    workbook.set_task("correlation", example_input("correlation"))
    corr = workbook.run("correlation")
    workbook.set_task(
        "experiment",
        {
            "candidates": [{"id": "base", "reason": "검증된 전압강하 모델", "changes": {}}],
            "points": [
                {
                    "id": "bench",
                    "speed_rpm": 1000,
                    "shaft_torque_Nm": 20,
                    "voltage_V": 400,
                    "voltage_port": "battery_ocv",
                }
            ],
            "objectives": {"system_loss_W": "min"},
        },
    )
    apply_correlated_source(workbook)
    assert workbook.tasks["experiment"]["sources"] == {"correlation": corr["id"]}
    assert workbook.run("experiment")["result"]["candidates"][0]["verdict"] == "PASS"
    bound = workbook.tasks["experiment"]["input"]["source_model"]
    assert bound["valid_current_A"] == [-60, 60]
    task = workbook.tasks["experiment"]
    task["input"]["points"][0]["voltage_V"] = 401
    assert workbook.run("experiment")["result"]["candidates"][0]["verdict"] == "UNKNOWN"
    workbook.tasks["correlation"]["input"]["acceptance_V"] = 0.0001
    assert any(x.startswith("correlation.") for x in workbook.impact(workbook.latest("experiment")))
    with pytest.raises(InputValidationError):
        workbook.run("experiment")


def test_damaged_records_and_blocked_writes_do_not_replace_saved_evidence(workbook, tmp_path):
    run = workbook.run("requirement")
    workbook.decide(run["id"], "adopt", "requirement", "기준점 확인")
    path = tmp_path / "case.json"
    workbook.save(path)
    original = path.read_bytes()
    damaged = copy.deepcopy(workbook.to_dict())
    damaged["runs"][0]["result"]["verdict"] = "FAIL"
    with pytest.raises(InputValidationError):
        Study.from_dict(damaged)
    removed = copy.deepcopy(workbook.to_dict())
    stored_run = removed["runs"][0]
    stored_run["result"].pop("conditions")
    stored_run["id"] = fingerprint({k: v for k, v in stored_run.items() if k != "id"})
    removed["choices"] = []
    with pytest.raises(InputValidationError, match="run.result"):
        Study.from_dict(removed)
    with pytest.raises(InputValidationError):
        Study(workbook.project).save(path, create=True)
    assert path.read_bytes() == original
    other = Study.load(path)
    workbook.decide(run["id"], "withdraw", "requirement", "계측 뒤 재선택")
    workbook.save(path)
    with pytest.raises(InputValidationError):
        other.save(path)
    assert Study.load(path).choices[-1]["action"] == "withdraw"
    with pytest.raises(InputValidationError):
        workbook.set_task("requirement", {"max": float("nan")})
    assert json.loads(path.read_bytes())["runs"][0]["result"]["verdict"] == "PASS"


def test_chosen_candidate_becomes_a_reproducible_reference_and_can_be_restored(
    workbook,
):
    workbook.set_task("experiment", example_input("experiment"))
    first = workbook.run("experiment")
    candidate = first["result"]["candidates"][-1]
    with pytest.raises(InputValidationError):
        workbook.continue_candidate(first["id"], candidate["id"])
    workbook.decide(first["id"], "adopt", candidate["id"], "동일 조건에서 손실 상한이 가장 작음")
    workbook.continue_candidate(first["id"], candidate["id"])
    next_run = workbook.run("experiment")
    assert next_run["result"]["candidates"][0]["intervals"] == candidate["intervals"]
    assert len(next_run["result"]["candidates"]) == 1
    workbook.restore_inputs(first["id"])
    workbook.decide(first["id"], "withdraw", candidate["id"], "비용 자료 수신 대기")
    assert not workbook.current_choices(first["id"])
    assert not workbook.impact(first)
    assert workbook.impacts_by_input()
    with pytest.raises(InputValidationError):
        workbook.decide(first["id"], "withdraw", candidate["id"], "중복 철회")


def test_json_overflow_and_conflicting_duplicate_input_rejected_before_calculation():
    from traction_workbench.files import parse_json

    for text in ('{"max":1e999}', '{"max":400,"max":500}', '{"deadline_s":1e999}'):
        with pytest.raises(InputValidationError):
            parse_json(text)
    assert parse_json('{"deadline_s":0}') == {"deadline_s": 0}


def test_replay_across_installations_preserves_engineering_differences(workbook, monkeypatch):
    from traction_workbench import decision
    from traction_workbench.studies.commands import _replay_differences

    first = workbook.run("requirement")
    stamp = {**first["result"]["record"]["implementation"], "source_revision": None,
             "basis": "installed Python sources", "dirty": None}
    monkeypatch.setattr(decision, "implementation", lambda: stamp)
    second = workbook.replay(first["id"])
    differences, metadata = _replay_differences("requirement", first["result"], second["result"])
    assert not differences and {"record.record_id", "row.record_id", "explanation.record_id"} <= set(metadata)
    second["result"]["conditions"][0]["dc_power_W"] += 1
    second["result"]["row"]["record_id"] = "broken-link"
    delta, _ = _replay_differences("requirement", first["result"], second["result"])
    assert set(delta) == {"conditions[0].dc_power_W", "row.record_id"}
    delta, _ = _replay_differences("correlation", {"error": {"code": "A"}}, {"error": {"code": "B"}})
    assert delta == ["error.code"]


def test_supplier_study_tracks_sections_for_the_purchased_ports(workbook, tmp_path):
    from traction_workbench.studies.supplier_offer import example_offer
    from traction_workbench.studies.offer_review import standalone_customer_html

    for boundary in ("inverter", "e_axle"):
        workbook.set_task("offer", example_offer(boundary))
        result = workbook.run("offer")
        assert result["result"]["boundary"] == boundary
        assert set(result["binding"]["sections"]) == set(result["result"]["source"]["sections"])
    path = tmp_path / "rfq.twb-study.json"
    workbook.save(path)
    restored = Study.load(path)
    assert restored.latest("offer")["id"] == result["id"]
    current_project = restored.project
    gear = current_project.data("driveline")
    revised = current_project.with_section("driveline", gear, {"source": "reissued reducer document"})
    restored.project = revised
    assert any(p.startswith("sections.driveline.provenance") for p in restored.impact(restored.runs[-1]))
    with pytest.raises(InputValidationError):
        standalone_customer_html(restored, restored.runs[-1])
    restored.restore_inputs(restored.runs[0]["id"])
    assert not restored.impact(restored.runs[0])
