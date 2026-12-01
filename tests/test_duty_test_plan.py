"""A planned acquisition is never used as evidence. Every instrument and article below is a test double."""

import json
from pathlib import Path

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.identity import content_sha256
from traction_workbench.project import builtin_project
from traction_workbench.studies import duty_envelope, duty_evidence, duty_test_plan


PORT = duty_envelope.OUTPUT_PORT
AC = {**duty_evidence.example_acceptance(PORT), "origin": "customer", "source": "test-only acceptance source"}
RES = {
    key: {"available": True, "source": "test-only availability + qualification"}
    for key in ("bench", "operator", "instruments")
}


def c(t=30, **change):
    return {
        "speed_rpm": 500,
        "torque_Nm": -300,
        "dc_V": 600,
        "coolant_C": 60,
        "oil_C": 65,
        "initial": {"kind": "equilibrium"},
        "load_s": t,
        "rest_s": 0,
        "cycles": 1,
        **change,
    }


def design(label="A", *, build=None, control="v1"):
    return {
        "id": label,
        "design_key": content_sha256([build or label, control]),
        "port": PORT,
        "catalog_origin": "supplier",
        "origin": "mixed",
        "identity": {"assembly_revision": "HW-1", "control_revision": control},
    }


def evidence(
    *, physical="UNKNOWN", observed="UNKNOWN", records=(), validated=(), failed=(), unresolved=(), extras=()
):
    return {
        "status": physical,
        "observed_status": observed,
        "records": list(records),
        "validated_ids": list(validated),
        "failed_ids": list(failed),
        "unresolved_validation_ids": list(unresolved),
        "unmeasured_limits": list(extras),
    }


def physical_record(state, serial, identifier):
    return {
        "id": identifier,
        "unit_id": serial,
        "matched": True,
        "origin": "measured",
        "role": "validation",
        "complete": True,
        "qualified_acquisition": True,
        "independent_validation": True,
        "physical_status": state,
        "status": state,
    }


def rows(spec, design_list, names, observations=None):
    return (
        spec,
        [
            {
                "design_id": d["id"],
                "design_key": d["design_key"],
                "status": "PASS",
                "limits": {"winding_C": 110, "junction_C": 150},
                "metrics": {"min_thermal_margin_K": 7},
                "evidence": e,
            }
            for d, e in zip(design_list, observations or [evidence() for _ in design_list])
        ],
        names,
    )


def plan(targets, designs, **settings):
    opts = {"specimens": {d["id"]: "ARTICLE-" + d["id"] for d in designs}, "resources": RES, **settings}
    return duty_test_plan.build_plan(targets, AC, designs=designs, options=opts)


def test_actual_default_asks_for_one_run_per_build_and_keeps_the_uncalculated_budget_open():
    p = builtin_project()
    out = duty_envelope.evaluate(duty_envelope.example(p), p)
    given = out["test_plan"]
    assert [card["required_duration_s"] for card in given["cards"]] == [240, 240, 240]
    assert len({card["design_key"] for card in given["cards"]}) == 3
    assert given["budget"]["run_time_s"] == 720 and given["budget"]["estimated_min"] is None
    assert given["status"] == "PREREQUISITES" and all(card["prerequisites"] for card in given["cards"])
    assert all(q["physical_status"] == "UNKNOWN" for q in given["questions"])
    assert given["counts"]["DEFERRED"] > 0
    old, shared = out["next_tests"], out["model_comparison_runs"]
    assert len(old) == 5 and len(shared) == 3
    assert {p["id"] for run in shared for p in run["comparison_points"]} == {p["id"] for p in old}
    assert sum(p["required_duration_s"] * len(p["design_ids"]) for p in old) == 1422


def test_shipped_35s_observations_cannot_close_hardware_and_40s_reopens_both_builds():
    p = builtin_project()
    b = duty_envelope.example(p)
    base = Path(__file__).resolve().parents[1] / "examples" / "duty"
    b.update(
        profiles=b["profiles"][:1],
        designs=b["designs"][:2],
        durations_s=[30, 40],
        resolution_s=10,
        queries=[{"id": str(t), **json.loads((base / f"rfq-{t}s.json").read_bytes())} for t in (30, 40)],
    )
    for name in ("C30", "C140"):
        path = base / (name + "-35s")
        b["evidence"] = duty_evidence.import_capture(
            b["evidence"],
            json.loads(path.with_suffix(".json").read_bytes()),
            path.with_suffix(".csv").read_bytes(),
        )
    out = duty_envelope.evaluate(b, p)
    result = out["test_plan"]
    exact = [q for q in result["questions"] if q["query_ids"]]
    assert len(exact) == 4 and {q["physical_status"] for q in exact} == {"UNKNOWN"}
    assert {q["observed_status"] for q in exact} == {"FAIL", "PASS", "UNKNOWN"}
    assert {x["design_id"] for x in result["cards"]} == {"C140", "C30"}
    assert all(
        x["condition"]["load_s"] == 40 and x["query_ids"] == ["30", "40"] and x["status"] == "PREREQUISITES"
        for x in result["cards"]
    )
    assert result["budget"]["run_time_s"] == 80 and len({q["card_id"] for q in exact}) == 2


def test_distinct_serials_and_firmware_cannot_merge_while_display_aliases_can():
    a, b, d = design("A", build="same"), design("B", build="same"), design("C", build="same", control="v2")
    matches = evidence(
        physical="PASS",
        observed="PASS",
        records=[physical_record("PASS", "ARTICLE-A", "LOG")],
        validated=["LOG"],
    )
    targets = [rows(c(), [a, b, d], ["Q"], [matches, matches, evidence()])]
    result = plan(targets, [a, b, d])
    assert {x["design_id"] for x in result["cards"]} == {"B", "C"}
    assert next(q for q in result["questions"] if q["design_id"] == "A")["qualified_capture_ids"] == ["LOG"]
    shared = plan(targets, [a, b, d], specimens={"A": "ONE", "B": "ONE", "C": "ONE"})
    assert len(shared["cards"]) == 2 and any(card["design_ids"] == ["A", "B"] for card in shared["cards"])


def test_genuine_short_pass_and_late_fail_have_no_reverse_inference():
    d = [design()]
    good = evidence(
        physical="PASS",
        observed="PASS",
        records=[physical_record("PASS", "ARTICLE-A", "actual-35")],
        validated=["actual-35"],
    )
    bad = evidence(
        physical="FAIL",
        observed="FAIL",
        records=[physical_record("FAIL", "ARTICLE-A", "actual-hot-at-38")],
        failed=["actual-hot-at-38"],
    )
    target = [rows(c(30), d, ["thirty"], [good]), rows(c(40), d, ["forty"])]
    out = plan(target, d)
    assert [card["condition"]["load_s"] for card in out["cards"]] == [40]
    assert out["questions"][0]["state"] == "VERIFIED" and out["questions"][0]["card_id"] is None
    target = [rows(c(30), d, ["uncertain-short"]), rows(c(40), d, ["long"], [bad])]
    out = plan(target, d)
    assert [card["condition"]["load_s"] for card in out["cards"]] == [30]
    assert out["questions"][1]["state"] == "REFUTED" and out["questions"][1]["tested_specimens"] == [
        "ARTICLE-A"
    ]
    assert plan([rows(c(40), d, ["long"], [bad])], d)["cards"] == []


def test_only_exact_prefixes_of_repeated_history_can_share_one_acquisition():
    ds = [design()]
    profiles = [
        ("first", c(30)),
        ("three", c(35, rest_s=5, cycles=3)),
        ("two", c(35, rest_s=5, cycles=2)),
        ("different-on", c(30, rest_s=5, cycles=3)),
        ("different-rest", c(35, rest_s=4, cycles=3)),
        ("first-rest", c(35, rest_s=3)),
        ("opposite", c(30, torque_Nm=300)),
    ]
    result = plan([rows(spec, ds, [name]) for name, spec in profiles], ds)
    cards = result["cards"]
    assert len(cards) == 4
    by_label = {name: card["id"] for card in cards for name in card["query_ids"]}
    assert (
        by_label["three"] == by_label["two"]
        and by_label["different-on"] != by_label["three"] != by_label["different-rest"]
    )
    assert by_label["opposite"] not in (by_label["first"], by_label["three"])
    assert len({qid for card in cards for qid in card["covers_question_ids"]}) == 7


def test_six_runs_two_articles_cost_75_minutes_including_preparation_and_one_changeover():
    ds = [design("A"), design("B")]
    targets = [rows(c(300, speed_rpm=rpm), ds, [f"Q{rpm}"]) for rpm in (100, 200, 300)]
    costs = {
        "card_limit": 6,
        "setup_min": 12,
        "overhead_min_per_run": 4,
        "changeover_min": 9,
        "overhead_basis": "QA test timetable",
    }
    exact = plan(targets, ds, budget_min=75, **costs)
    assert (
        exact["budget"]["run_time_s"] == 1800
        and exact["budget"]["estimated_min"] == 75
        and exact["budget"]["remaining_min"] == 0
    )
    assert len(exact["cards"]) == 6 and exact["budget"]["changeovers"] == 1
    serials = [x["specimen_id"] for x in exact["cards"]]
    assert serials[:3] == [serials[0]] * 3 and serials[3:] == [serials[-1]] * 3
    short = plan(targets, ds, budget_min=74.99, **costs)
    assert (
        len(short["cards"]) == 5 and short["counts"]["DEFERRED"] == 1 and short["budget"]["estimated_min"] == 66
    )
    none = plan(targets, ds, budget_min=0, **costs)
    assert none["cards"] == [] and none["status"] == "BUDGET_LIMITED" and none["budget"]["estimated_min"] == 0


def test_unknown_cost_or_resources_stay_pending_and_budget_can_prefer_a_feasible_shorter_observation():
    ds = [design()]
    targets = [rows(c(t), ds, [str(t)]) for t in (30, 40)]
    result = plan(
        targets,
        ds,
        budget_min=0.5,
        resources={"operator": {"available": False, "source": "unit test calendar"}},
    )
    assert result["cards"][0]["condition"]["load_s"] == 30 and result["cards"][0]["status"] == "PREREQUISITES"
    assert (
        result["questions"][1]["state"] == "DEFERRED" and result["questions"][1]["physical_status"] == "UNKNOWN"
    )
    assert result["budget"]["estimated_min"] is None and result["budget"]["remaining_min"] is None
    assert "작업자" in " ".join(result["resource_gaps"]) and "계측기" in " ".join(result["resource_gaps"])


def test_missing_applicability_or_sensor_provenance_shows_cheaper_first_action():
    ds = [design()]
    pending = physical_record("UNKNOWN", "ARTICLE-A", "recoverable")
    pending["qualified_acquisition"] = False
    result = plan(
        [rows(c(), ds, ["metadata"], [evidence(records=[pending])]), rows(c(dc_V=None), ds, ["missing point"])],
        ds,
    )
    assert "기존 원시 기록" in result["cards"][0]["next_action"]
    blocked = result["questions"][1]
    assert (
        blocked["card_id"] is None and blocked["state"] == "PREREQUISITES" and "dc_V" in blocked["next_action"]
    )


@pytest.mark.parametrize(
    "opt",
    [
        {"budget_min": float("nan")},
        {"budget_min": -1},
        {"setup_min": 0},
        {"card_limit": True},
        {"specimens": {"nonexistent": "serial"}},
        {"resources": {"operator": {"available": "true"}}},
    ],
)
def test_invalid_planning_inputs_do_not_look_like_zero_minutes_or_available_resources(opt):
    with pytest.raises(InputValidationError):
        plan([rows(c(), [design()], ["RFQ"])], [design()], **opt)


def test_relabelled_conflicting_source_rows_and_partial_original_rfq_never_close_measured_scope():
    ds = [design()]
    original = physical_record("PASS", "ARTICLE-A", "SYNTH")
    original["origin"] = "synthetic"
    q = rows(
        c(),
        ds,
        ["scope"],
        [evidence(physical="PASS", observed="PASS", records=[original], validated=["SYNTH"])],
    )
    assert plan([q], ds)["questions"][0]["physical_status"] == "UNKNOWN"
    original["origin"] = "measured"
    result = plan([q], ds)
    assert result["status"] == "RESOLVED_SCOPE"
    duty_test_plan.link_source_scope(
        result,
        {
            "open_ids": ["EMC"],
            "source_lines": [{"line_id": "EMC", "status": "EXTERNAL", "reason": "External lab"}],
        },
    )
    assert (
        result["status"] == "OPEN_SOURCE_SCOPE" and result["outside_duty_requirements"][0]["line_id"] == "EMC"
    )
    original["independent_validation"] = False
    assert plan([q], ds, specimens={})["questions"][0]["physical_status"] == "UNKNOWN"


def test_exact_prefix_planner_agrees_with_adjudicator_on_every_short_hold_rest_and_repeat():
    from decimal import Decimal
    from itertools import product

    def wave(on, off, n):
        return duty_test_plan._Wave(Decimal(str(on)), Decimal(str(off)), n)

    cases = list(product((0.1, 0.2, 0.3, 1, 2), (0.0, 0.1, 1, 2), (1, 2, 3)))
    schedules = [(wave(*v), duty_evidence._schedule(c(v[0], rest_s=v[1], cycles=v[2]))) for v in cases]
    for include, long in schedules:
        for desired, short in schedules:
            expected = duty_evidence._prefix(short, long) == float(short[-1][1])
            assert include.includes(desired) == expected
        assert duty_test_plan._PrefixCounts(w for w, _ in schedules).count(include) == sum(
            include.includes(w) for w, _ in schedules
        )


def test_two_passing_specimens_are_not_one_article_qualified_for_both_rfqs():
    ds = [design()]

    def witnessed(unit, label, status="PASS"):
        return evidence(
            physical=status,
            observed=status,
            records=[physical_record(status, unit, label)],
            validated=[label] if status == "PASS" else [],
            failed=[label] if status == "FAIL" else [],
        )

    shared = rows(c(30), ds, ["cold"], [witnessed("S1", "cold-1")])
    other = rows(c(30, coolant_C=80), ds, ["hot"], [witnessed("S2", "hot-2")])
    out = plan([shared, other], ds, specimens={})
    assert out["suggested_specimens"] == {ds[0]["design_key"]: "S1"}
    assert out["questions"][0]["state"] == "VERIFIED" and out["questions"][0]["tested_specimens"] == ["S1"]
    assert (
        out["questions"][1]["all_specimens_status"] == "PASS"
        and out["questions"][1]["physical_status"] == "UNKNOWN"
    )
    assert out["cards"][0]["specimen_id"] == "S1" and out["cards"][0]["query_ids"] == ["hot"]
    assert out["questions"][1]["other_specimen_capture_ids"] == ["hot-2"]
    same = rows(c(30, coolant_C=80), ds, ["hot"], [witnessed("S1", "hot-1")])
    assert not plan([shared, same], ds, specimens={})["cards"]
    failed = rows(c(30, coolant_C=80), ds, ["hot"], [witnessed("S2", "hot-2", "FAIL")])
    rejected = plan([shared, failed], ds, specimens={})
    assert rejected["suggested_specimens"] == {} and rejected["questions"][1]["state"] == "REFUTED"
