"""Conjunction, specimen identity and original RFQ boundaries of the PL's finite-duty decision."""

from copy import deepcopy
import json

from traction_workbench.identity import content_sha256
from traction_workbench.project import builtin_project
from traction_workbench.studies import duty_decision as d, duty_envelope, duty_workflow, inverse_design


def trial(unit, tag, status="PASS", *, physical=True, complete=True):
    """Test-only result records, with the admission fields produced by the independent measurement evaluator."""
    return {
        "id": tag,
        "unit_id": unit,
        "acquisition_id": "acq-" + tag,
        "source_sha256": content_sha256(tag),
        "matched": True,
        "complete": complete,
        "status": status,
        "physical_status": status if physical else "UNKNOWN",
        "origin": "measured" if physical else "synthetic",
        "role": "validation",
        "qualified_acquisition": physical,
        "independent_validation": True,
    }


def point(name, status, records=()):
    def verdict(key):
        states = {r[key] for r in records}
        return "FAIL" if "FAIL" in states else "PASS" if "PASS" in states else "UNKNOWN"

    return {
        "design_key": content_sha256(name),
        "design_id": name,
        "status": status,
        "limiter": "limit",
        "detail": "test-rated limit",
        "checks": [{"id": "limit", "actual": 105, "unit": "A", "limit": 100, "label": "전류"}],
        "evidence": {
            "observed_status": verdict("status"),
            "status": verdict("physical_status"),
            "records": list(records),
            "validated_ids": [r["id"] for r in records if r["physical_status"] == "PASS"],
            "failed_ids": [r["id"] for r in records if r["physical_status"] == "FAIL"],
        },
    }


def result(*queries, names=("A", "B")):
    return {
        "queries": [
            {"id": q[0], "condition": {"load_s": 10.0 + i}, "results": list(q[1:])}
            for i, q in enumerate(queries)
        ],
        "designs": [{"id": name, "design_key": content_sha256(name), "origin": "supplier"} for name in names],
    }


def source(r, *, external=True):
    """Known external lineage; human-readable RFQ text is never used as a condition digest."""
    direct = r["queries"][0]
    lines = [
        {
            "id": direct["id"],
            "usage": "duty_query",
            "condition_sha256": content_sha256(direct["condition"]),
            "reason": "명시된 유지시간",
        }
    ]
    if external:
        lines.append({"id": "HIGH", "usage": "external", "reason": "별도 포트 요구"})
    r["source_rfq"] = {
        "id": "RFQ-1",
        "revision": "02",
        "rfq_sha256": content_sha256("rfq"),
        "catalog_sha256": content_sha256("BOM"),
        "selected": ["catalog-A", "catalog-B"],
        "lines": lines,
    }
    return r


def parent(a_high="PASS", b_high="PASS", low_a="PASS", low_b="PASS"):
    def mapped(name, lo, hi):
        def row(s):
            return {
                "status": s,
                "candidate_id": "catalog-" + name,
                "reason": "verified upstream port " + s,
                "run_id": "immutable-parent-18",
            }

        return {"LOW": row(lo), "HIGH": row(hi)}

    return {content_sha256("A"): mapped("A", low_a, a_high), content_sha256("B"): mapped("B", low_b, b_high)}


def test_no_product_can_borrow_another_designs_passing_requirement_or_optimize_by_count():
    r = result(
        ("torque", point("A", "PASS"), point("B", "FAIL")), ("regen", point("A", "FAIL"), point("B", "PASS"))
    )
    dec = d.build(r)
    assert dec["status"] == "NO_FEASIBLE_MODEL" and not dec["model_fit_ids"]
    assert [c["model_status"] for c in dec["candidates"]] == ["FAIL", "FAIL"]
    ce = dec["recommendation"]["counterexamples"]
    assert [(p["design_id"], p["query_id"]) for p in ce] == [("A", "regen"), ("B", "torque")]
    for c in dec["candidates"]:
        for req in c["requirements"]:
            node = r
            for segment in req["proof_path"]:
                node = node[segment]
            assert node["status"] == req["model_status"]


def test_same_unit_needed_for_whole_duty_and_copied_alias_is_not_a_tie():
    r = result(
        ("pull", point("A", "PASS", [trial("unit-17", "a")]), point("B", "FAIL")),
        ("brake", point("A", "PASS", [trial("unit-18", "b")]), point("B", "FAIL")),
    )
    r["designs"].append({**r["designs"][0], "id": "A-sales-name"})
    for q in r["queries"]:
        q["results"].append({**q["results"][0], "design_id": "A-sales-name"})
    dec = d.build(r)
    a = dec["candidates"][0]
    assert a["aliases"] == ["A-sales-name"] and len(dec["candidates"]) == 2
    assert a["observed_by_query_status"] == a["physical_by_query_status"] == "PASS"
    assert a["observed_status"] == a["physical_status"] == "UNKNOWN" and a["physical_unit_ids"] == []
    assert dec["status"] == "MODEL_SHORTLIST" and "서로 다른 시험품" in dec["next_action"]
    r["queries"][1]["results"][0] = point("A", "PASS", [trial("unit-18", "b"), trial("unit-17", "c")])
    better = d.build(r)
    assert better["status"] == "QUALIFIED_OPTION" and better["physical_fit_ids"] == ["A"]
    assert better["candidates"][0]["physical_unit_ids"] == ["unit-17"]
    assert json.loads(json.dumps(better, allow_nan=False)) == better


def test_observation_only_and_measured_conflicts_do_not_turn_into_a_release_decision():
    r = result(
        (
            "power",
            point("A", "PASS", [trial("unit-1", "a", "FAIL", complete=False)]),
            point("B", "FAIL", [trial("unit-2", "b", "PASS")]),
        )
    )
    out = d.build(r)
    assert out["status"] == "REVIEW_CONFLICT" and out["recommendation"]["design_ids"] == []
    assert out["model_fit_ids"] == ["A"] and out["physical_fit_ids"] == ["B"]
    assert out["recommendation"]["review_ids"] == ["A", "B"]
    assert all("MODEL_PHYSICAL" in c["conflicts"][0]["kinds"] for c in out["candidates"])
    r = result(
        ("point", point("A", "UNKNOWN", [trial("sim-a", "model", physical=False)]), point("B", "FAIL"))
    )
    out = d.build(r)
    assert (
        out["status"] == "OBSERVATION_ONLY"
        and out["observed_fit_ids"] == ["A"]
        and not out["physical_fit_ids"]
    )
    # Tampering with just a result headline or marker cannot manufacture a full physical witness.
    evidence = r["queries"][0]["results"][0]["evidence"]
    evidence.update(status="PASS", validated_ids=["model"])
    evidence["records"][0]["physical_status"] = "PASS"
    assert d.build(r)["candidates"][0]["physical_status"] == "UNKNOWN"


def test_pass_on_one_specimen_does_not_erase_verified_failure_on_another_specimen():
    r = result(
        ("pull", point("A", "PASS", [trial("U1", "one"), trial("U2", "two", "FAIL")]), point("B", "UNKNOWN")),
        ("regen", point("A", "PASS", [trial("U1", "three")]), point("B", "FAIL")),
    )
    out = d.build(r)
    a = out["candidates"][0]
    assert (
        a["physical_status"] == "FAIL"
        and a["physical_unit_ids"] == ["U1"]
        and a["physical_failed_unit_ids"] == ["U2"]
    )
    assert "PHYSICAL_RECORDS" in a["conflicts"][0]["kinds"] and out["status"] == "REVIEW_CONFLICT"


def test_conflicting_prototype_does_not_invalidate_a_different_demonstrated_design():
    r = result(
        (
            "pull",
            point("A", "PASS", [trial("A-1", "negative", "FAIL")]),
            point("B", "PASS", [trial("B-21", "positive")]),
        )
    )
    out = d.build(r)
    assert out["status"] == "QUALIFIED_OPTION"
    assert out["recommendation"]["design_ids"] == ["B"] and out["recommendation"]["review_ids"] == ["A"]
    assert out["candidates"][1]["physical_unit_ids"] == ["B-21"]


def test_empty_missing_and_ties_have_different_dispositions():
    empty = d.build(result())
    assert empty["status"] == "NO_QUERIES" and not empty["model_fit_ids"] and empty["query_count"] == 0
    assert empty["candidates"][0]["model_status"] == "NOT_EVALUATED"
    missing = d.build(result(("point", point("A", "UNKNOWN"))))
    assert missing["status"] == "INPUT_REQUIRED" and missing["candidates"][1]["model_status"] == "UNKNOWN"
    tied = d.build(result(("x", point("A", "PASS"), point("B", "PASS"))))
    assert tied["status"] == "MODEL_TIE" and tied["recommendation"]["design_ids"] == ["A", "B"]
    qualified = d.build(
        result(("x", point("A", "PASS", [trial("s1", "one")]), point("B", "PASS", [trial("s2", "two")])))
    )
    assert qualified["status"] == "QUALIFIED_TIE"
    weakened = trial("q", "unproven", complete=False)
    partial = d.build(result(("x", point("A", "PASS", [weakened]), point("B", "FAIL"))))
    assert not partial["observed_fit_ids"] and not partial["physical_fit_ids"]


def test_unbound_source_external_veto_control_edit_and_missing_original_duty():
    same = source(result(("LOW", point("A", "PASS", [trial("U", "cap")]), point("B", "PASS"))))
    unbound = d.build(same)
    assert unbound["scope"]["status"] == "PARTIAL" and not unbound["scope"]["parent_verified"]
    assert (
        unbound["query_model_fit_ids"] == ["A", "B"]
        and unbound["model_fit_ids"] == []
        and unbound["status"] == "SOURCE_REQUIRED"
    )
    assert unbound["candidates"][0]["source_physical_status"] == "UNKNOWN"
    assert (
        d.build(source(deepcopy(same), external=False))["candidates"][0]["source_physical_status"]
        == "UNKNOWN"
    )
    verified = d.build(same, source_model=parent(a_high="FAIL"))
    a, b = verified["candidates"]
    assert a["source_model_status"] == "FAIL" and b["source_model_status"] == "PASS"
    assert a["physical_status"] == "PASS" and a["source_physical_status"] == "UNKNOWN"
    assert verified["status"] == "MODEL_SHORTLIST" and verified["model_fit_ids"] == ["B"]
    assert a["source_requirements"][1]["parent"]["run_id"] == "immutable-parent-18"
    # Notebook change of control produces a different key. The former baseline's source can no longer qualify it.
    changed = deepcopy(same)
    changed["designs"][1]["design_key"] = changed["queries"][0]["results"][1]["design_key"] = content_sha256(
        "changed control"
    )
    assert d.build(changed, source_model=parent())["candidates"][1]["source_model_status"] == "UNKNOWN"
    extra = deepcopy(same)
    extra["queries"].append(
        {"id": "extra", "condition": {"load_s": 40}, "results": [point("A", "FAIL"), point("B", "FAIL")]}
    )
    assert d.build(extra, source_model=parent())["status"] == "NO_FEASIBLE_MODEL"
    for replacement, expect in (("load", "CHANGED"), ("label", "REMOVED"), ("legacy", "UNVERIFIED")):
        edited = deepcopy(same)
        if replacement == "load":
            edited["queries"][0]["condition"]["load_s"] = 5
        elif replacement == "label":
            edited["queries"][0]["id"] = "another query"
        else:
            del edited["source_rfq"]["lines"][0]["condition_sha256"]
        dec = d.build(edited, source_model=parent())
        assert dec["scope"]["source_lines"][0]["status"] == expect
        assert all(c["source_model_status"] == "UNKNOWN" for c in dec["candidates"])


def test_cannot_splice_parent_runs_or_unselected_parent_candidate_into_whole_rfq():
    r = source(result(("LOW", point("A", "PASS"), point("B", "PASS"))))
    mixed = parent()
    mixed[content_sha256("B")]["HIGH"]["run_id"] = "other saved analysis"
    assert not d.build(r, source_model=mixed)["model_fit_ids"]
    foreign = parent()
    foreign[content_sha256("A")]["HIGH"]["candidate_id"] = "catalog-X"
    assert d.build(r, source_model=foreign)["model_fit_ids"] == ["B"]
    no_scope = deepcopy(r)
    no_scope["source_rfq"]["lines"] += [no_scope["source_rfq"]["lines"][0]]
    assert d.build(no_scope, source_model=parent())["scope"]["status"] == "UNVERIFIED"
    assert not d.build(no_scope, source_model=parent())["model_fit_ids"]


def test_direct_mapping_needs_the_same_unit_in_each_current_query_and_external_obligations():
    r = source(
        result(
            ("LOW", point("A", "PASS", [trial("u1", "low")]), point("B", "FAIL")),
            ("CUSTOM", point("A", "PASS", [trial("u2", "different prototype")]), point("B", "FAIL")),
        ),
        external=False,
    )
    out = d.build(r, source_model=parent(low_b="FAIL"))
    a = out["candidates"][0]
    assert a["source_physical_status"] == "PASS" and a["physical_by_query_status"] == "PASS"
    assert a["combined_physical_status"] == "UNKNOWN" and out["status"] == "MODEL_SHORTLIST"
    # A missing parent physics gate cannot silently become a positive on the strength of the new model.
    assert (
        d.build(r, source_model=parent(low_a="UNKNOWN"))["candidates"][0]["source_model_status"] == "UNKNOWN"
    )


def test_real_example_reports_numeric_witnesses_and_keeps_original_rfq_outside_independent_queries():
    p = builtin_project()
    generated = duty_envelope.evaluate(duty_envelope.example(p), p)
    out = d.build(generated)
    assert out["model_fit_ids"] == ["C30"] and out["status"] == "MODEL_SHORTLIST"
    assert out["physical_fit_ids"] == [] and out["scope"]["status"] == "UNLINKED"
    assert "174.72" in out["summary"] and "155" in out["summary"]
    assert out["recommendation"]["test_ref"]["query_ids"] == ["고객 요구 · 35초 반복"]
    inverse = inverse_design.example(p)
    weak, cool = "M140 / I280 / G9 / C140", "M140 / I280 / G9 / C30"
    linked = duty_workflow.from_inverse(inverse, weak, cool, p)
    lr = duty_envelope.evaluate(linked, p)
    dec = d.build(lr)
    assert dec["status"] == "SOURCE_REQUIRED" and dec["query_model_fit_ids"] == [cool]
    assert set(["HIGH", "REGEN"]) <= set(dec["scope"]["open_ids"])


def test_new_current_cap_replays_the_archived_finite_condition_but_cannot_replace_a_different_condition():
    from traction_workbench.studies.workbook import Study

    p = builtin_project()
    study = Study(p)
    inv = inverse_design.example(p)
    study.set_task("inverse_design", inv)
    upstream = study.run("inverse_design")
    weak, cool = "M140 / I280 / G9 / C140", "M140 / I280 / G9 / C30"
    body = duty_workflow.from_inverse(inv, weak, cool, p, alternative_limit_A=200)
    study.set_task("duty_envelope", body, sources={"inverse_design": upstream["id"]})
    decision = study.run("duty_envelope")["result"]["decision"]
    alt = decision["candidates"][1]
    assert alt["model_status"] == "PASS" and alt["source_model_status"] == "FAIL"
    high = next(row for row in alt["source_requirements"] if row["line_id"] == "HIGH")
    assert high["model_status"] == "FAIL" and "231.601" in high["parent"]["reason"]
    assert decision["query_model_fit_ids"] == [alt["design_id"]] and not decision["model_fit_ids"]

    body = duty_workflow.from_inverse(inv, weak, cool, p, alternative_limit_A=250)
    study.set_task("duty_envelope", body, sources={"inverse_design": upstream["id"]})
    decision = study.run("duty_envelope")["result"]["decision"]
    alt = decision["candidates"][1]
    assert alt["source_model_status"] == alt["model_status"] == "PASS"
    assert alt["source_requirements"][0]["parent"]["basis"] == "direct_replay"
    assert alt["source_requirements"][0]["parent"]["run_id"] == upstream["id"]
    assert decision["model_fit_ids"] == [alt["design_id"]] and not decision["physical_fit_ids"]
    body["queries"][0]["load_s"] = 1.0
    study.set_task("duty_envelope", body, sources={"inverse_design": upstream["id"]})
    changed = study.run("duty_envelope")["result"]["decision"]
    alt = changed["candidates"][1]
    assert alt["model_status"] == "PASS" and alt["source_model_status"] == "UNKNOWN"
    assert alt["source_requirements"][0]["status"] == "CHANGED"
