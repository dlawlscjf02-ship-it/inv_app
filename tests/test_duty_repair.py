"""One-change rescue and customer-concession controls on the real product model."""

import copy
import json
import math

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.identity import content_sha256
from traction_workbench.project import builtin_project
from traction_workbench.studies import duty_envelope, duty_evidence, duty_physics, duty_repair


def result(body, policy=None, project=None):
    return duty_repair.evaluate(
        body, project or builtin_project(), policy if policy is not None else body["repair_policy"]
    )


def replay(body, option, policy):
    return duty_repair.materialize(body, builtin_project(), policy, option["id"])


def find_query(case, name):
    return next(r for r in case["queries"] if r["id"] == name)


def usable(q):
    return {k: v for k, v in q.items() if k != "id"}


def minimum_current(output_rpm, output_torque):
    """Independent analytic nonsalient PMSM min current, constrained by the terminal voltage ellipse."""
    iq = output_torque / (0.96 * 9 * 1.5 * 4 * 0.105)
    w = 2 * math.pi / 60 * 9 * 4 * output_rpm
    limit = 0.95 * 600 / math.sqrt(3)
    rs, wl, emf = 0.02, w * 0.00022, w * 0.105
    a, b = rs**2 + wl**2, 2 * wl * emf
    c = (wl * iq) ** 2 + (rs * iq + emf) ** 2 - limit**2
    d = min(0.0, (-b + math.sqrt(b * b - 4 * a * c)) / (2 * a))
    return math.hypot(d, iq)


def test_low_point_rescue_alone_fails_the_high_speed_requirement_and_full_replay_selects_235_a():
    b = duty_repair.example()
    original = copy.deepcopy(b)
    p = b["repair_policy"]
    low, high = b["queries"]
    r = result(b)
    (option,) = r["design_options"]
    after = option["after"]
    assert r["status"] == "MODEL_REPAIR" and r["baseline"]["status"] == "FAIL"
    assert [q["status"] for q in r["baseline"]["queries"]] == ["FAIL", "FAIL"]
    assert r["current_rating"]["value"] == 280 and r["current_rating"]["source_card"]["id"] == "I280"
    attempt = next(a for a in r["attempts"] if a["change"]["to"] == 170)
    assert [q["status"] for q in attempt["queries"]] == ["PASS", "FAIL"]
    assert attempt["queries"][1]["limiter"] == "control.current"
    assert option["change"]["to"] == 235 and option["smallest_on_declared_grid"]
    assert after["physical_status"] == "UNKNOWN" and {x["status"] for x in after["queries"]} == {"PASS"}
    for q in [low, high]:
        row = find_query(after, q["id"])
        m = row["metrics"]
        assert m["required_current_A"] == pytest.approx(minimum_current(q["speed_rpm"], q["torque_Nm"]))
        assert m["delivered_torque_Nm"] == pytest.approx(q["torque_Nm"])
    assert after["queries"][1]["metrics"]["required_current_A"] == pytest.approx(231.60079249)
    assert option["current_witness"]["setting_margin_A"] == pytest.approx(235-231.60079249)
    assert option["current_witness"]["remaining_to_rating_A"] == 45
    child = replay(b, option, p)
    assert b == original and child["queries"] == original["queries"] and child["evidence"] == original["evidence"]
    assert child["designs"][:2] == original["designs"] and child["baseline_id"] == b["baseline_id"]
    assert "repair_policy" not in child
    proposed = next(d for d in child["designs"] if d["id"] == option["target_id"])
    assert proposed["catalog"] == b["designs"][1]["catalog"] and "revision" not in proposed["control"]
    k = duty_physics.prepare(builtin_project(), proposed)
    assert k.design_key == after["design_key"] and k.design_key != r["baseline"]["design_key"]
    for q in child["queries"]:
        assert k.evaluate(usable(q))["status"] == "PASS"
    assert json.loads(json.dumps(r, allow_nan=False))["status"] == "MODEL_REPAIR"


def test_checked_235_a_option_is_not_reused_with_different_control_revision_guards_or_dc_source():
    b = duty_repair.example()
    p = b["repair_policy"]
    (opt,) = result(b)["design_options"]
    no_high = copy.deepcopy(b)
    no_high["queries"].pop()
    with pytest.raises(InputValidationError):
        replay(no_high, opt, p)
    assert result(no_high)["design_options"][0]["change"]["to"] == 170
    changed = copy.deepcopy(p)
    changed["current_A_peak"]["revision"] = "candidate-cal-3"
    with pytest.raises(InputValidationError):
        replay(b, opt, changed)
    (new,) = result(b, changed)["design_options"]
    assert replay(b, new, changed)["designs"][-1]["control"]["revision"] == "candidate-cal-3"
    project = builtin_project()
    altered_source = project.with_section(
        "dc_source", project.data("dc_source"), {"origin": "synthetic", "source": "DC fixture rev 3"}
    )
    with pytest.raises(InputValidationError):
        duty_repair.materialize(b, altered_source, p, opt["id"])


def test_hardware_rating_missing_thermal_and_multiple_limits_are_not_hidden():
    b = duty_repair.example()
    current = b["designs"][1]
    hot = b["designs"][0]
    p = {"design_id": current["id"], "current_A_peak": {"min": 281.0, "max": 300.0, "step": 19.0}}
    r = result(b, p)
    assert r["status"] == "NO_VERIFIED_REPAIR" and not r["design_options"]
    assert [a["status"] for a in r["attempts"]] == ["OUTSIDE_RATING"] * 2
    # Independently relaxing the cap exhibits the winding violation. Changing the cooler retains the 155 A limiter.
    hot["control"]["current_limit_A_peak"] = 155.0
    p = {
        "design_id": hot["id"],
        "current_A_peak": {"min": 250.0, "max": 250.0, "step": 1.0},
        "cooling_from": [current["id"]],
    }
    r = result(b, p)
    assert r["status"] == "NO_VERIFIED_REPAIR" and not r["design_options"]
    assert [a["queries"][0]["limiter"] for a in r["attempts"]] == ["temperature.winding", "control.current"]
    hot["catalog"]["cooling"][0]["bindings"] = []
    r = result(b, {k: v for k, v in p.items() if k != "cooling_from"})
    assert r["status"] == "UNRESOLVED" and not r["design_options"]
    assert any(q["limiter"] == "cooling.binding" for a in r["attempts"] for q in a["queries"])


def test_only_named_cooler_is_borrowed_source_conditions_control_and_cooling_binding_are_preserved():
    b = duty_repair.example()
    base, donor = b["designs"]
    p = {"design_id": base["id"], "cooling_from": [donor["id"]]}
    r = result(b, p)
    (opt,) = r["design_options"]
    child = replay(b, opt, p)
    assert opt["kind"] == "cooling" and opt["change"]["source_card"]["id"] == "C30"
    assert opt["change"]["source_card"]["source"] == donor["catalog"]["cooling"][0]["source"]
    assert child["designs"][-1]["control"] == base["control"] and child["queries"] == b["queries"]
    assert opt["before"]["queries"][0]["metrics"]["winding_peak_C"] == pytest.approx(174.717071326)
    assert opt["after"]["queries"][0]["metrics"]["winding_peak_C"] == pytest.approx(88.510800998)
    donor["catalog"]["cooling"][0]["bindings"] = []
    weak = result(b, p)
    assert weak["status"] == "UNRESOLVED" and not weak["design_options"]


@pytest.mark.parametrize("field,low,high,step", [("load_s", 2.0, 10.0, 1.0), ("rest_s", 5.0, 35.0, 5.0)])
def test_closest_declared_schedule_is_a_separate_customer_concession(field, low, high, step):
    b = duty_repair.example()
    base = b["designs"][0]
    q = b["queries"][0]
    q["load_s"] = 10.0
    b["queries"][1].update(torque_Nm=-300, speed_rpm=500, load_s=5.0)
    b["source_rfq"] = {
        "id": "CUSTOMER",
        "revision": "4",
        "rfq_sha256": "original-rfq",
        "lines": [{"id": q["id"], "usage": "duty_query"}, {"id": "NOISE", "usage": "external", "text": "NVH"}],
    }
    p = {
        "design_id": base["id"],
        "requirement": {
            "query_id": q["id"],
            "field": field,
            "min": low,
            "max": high,
            "step": step,
            "basis": "고객과 협의할 허용 범위",
        },
    }
    r = result(b, p)
    (opt,) = r["requirement_options"]
    assert r["status"] == "REQUIREMENT_ONLY" and not r["design_options"] and opt["requires_customer_agreement"]
    assert opt["nearest_requirement_on_declared_grid"] and not opt["smallest_on_declared_grid"]
    assert opt["after"]["queries"][1]["condition"] == opt["before"]["queries"][1]["condition"]
    assert opt["after"]["queries"][0]["condition"][field] == opt["change"]["to"]
    assert r["coverage"]["unverified_source_lines"][0]["id"] == "NOISE" and not r["coverage"]["source_rfq_revalidated"]
    child = replay(b, opt, p)
    assert (
        child["source_rfq"] == b["source_rfq"]
        and child["queries"][:2] == b["queries"]
        and child["designs"] == b["designs"]
    )
    assert child["queries"][-1]["id"] == opt["target_id"]
    k = duty_physics.prepare(builtin_project(), base)
    assert k.evaluate(usable(q))["status"] == "FAIL" and k.evaluate(usable(child["queries"][-1]))["status"] == "PASS"


def test_protect_other_customer_query_and_no_inferred_duration_or_grid():
    b = duty_repair.example()
    direct = b["queries"][0]
    base = b["designs"][0]
    # A separately named unchanged hot query still fails, even if the focal customer grants an easier hold.
    b["queries"][1] = {**direct, "id": "unchanged second customer"}
    p = {
        "design_id": base["id"],
        "requirement": {"query_id": direct["id"], "field": "load_s", "min": 1, "max": 2, "step": 1},
    }
    r = result(b, p)
    assert not r["requirement_options"] and all(a["queries"][1]["status"] == "FAIL" for a in r["attempts"])
    assert result(b, {"design_id": base["id"]})["status"] == "INPUT_REQUIRED"
    b["queries"] = []
    assert result(b, {"design_id": base["id"]})["status"] == "INPUT_REQUIRED"


def test_envelope_integration_is_opt_in_and_full_fork_keeps_original_baseline():
    b = duty_repair.example()
    b.update(profiles=b["profiles"][:1], durations_s=[10.0])
    base = b["designs"][0]
    for i in range(6):
        b["designs"].append({**copy.deepcopy(base), "id": f"alias {i}"})
    b["test_planning"] = {"specimens": {d["id"]: f"test-unit-{i}" for i, d in enumerate(b["designs"])}}
    (opt,) = result(b)["design_options"]
    child = replay(b, opt, b["repair_policy"])
    assert set(child["test_planning"]["specimens"]) == {d["id"] for d in b["designs"][:2]}
    assert b["designs"][0] in child["designs"] and b["designs"][1] in child["designs"]
    assert child["queries"] == b["queries"] and child["baseline_id"] == b["baseline_id"]
    with_policy = duty_envelope.evaluate(b, builtin_project())
    assert with_policy["repairs"]["design_options"][0]["id"] == opt["id"]
    assert "repairs" not in duty_envelope.evaluate(child, builtin_project())


def test_linked_static_rfq_disqualifies_local_fix_and_uses_joint_cap_in_a_replayable_fork():
    b = duty_repair.example()
    b["queries"].pop()
    b["source_rfq"] = {
        "id": "RFQ-4",
        "revision": "A",
        "lines": [{"id": b["queries"][0]["id"], "usage": "duty_query"}, {"id": "HIGH", "usage": "exploration"}],
    }
    p = b["repair_policy"]
    minimum = minimum_current(1600, 110)

    def source_check(design):
        cap = design["control"].get("current_limit_A_peak") or 280
        status = "PASS" if cap >= minimum else "FAIL"
        return {
            "status": status,
            "scope": "original_untransferred",
            "requirements": [{"id": "HIGH", "status": status, "reason": f"계산된 {minimum:.6g} A, 설정 {cap:g} A"}],
        }

    r = duty_repair.evaluate(b, builtin_project(), p, source_check=source_check)
    (opt,) = r["design_options"]
    local = next(a for a in r["attempts"] if a["change"]["to"] == 170)
    assert local["direct_status"] == "PASS" and local["status"] == local["joint_status"] == "FAIL"
    assert opt["after"]["joint_status"] == "PASS" and opt["coverage_status"] == "DIRECT_AND_PROTECTED_SOURCE"
    assert opt["change"]["to"] == 235 and opt["design"]["control"]["current_limit_A_peak"] == 235
    child = duty_repair.materialize(b, builtin_project(), p, opt["id"], source_check=source_check)
    assert opt["design"] in child["designs"] and child["queries"] == b["queries"]
    with pytest.raises(InputValidationError):
        duty_repair.materialize(b, builtin_project(), p, opt["id"])


def test_pending_source_is_explicit_and_a_verified_setting_supersedes_a_smaller_conditional_one():
    b = duty_repair.example()
    b["queries"].pop()
    p = b["repair_policy"]

    def pending(_):
        return {
            "status": "UNKNOWN",
            "scope": "original_untransferred",
            "requirements": [{"id": "NVH", "status": "UNKNOWN"}],
        }

    r = duty_repair.evaluate(b, builtin_project(), p, source_check=pending)
    (opt,) = r["design_options"]
    assert (
        opt["change"]["to"] == 170
        and opt["after"]["joint_status"] == "UNKNOWN"
        and opt["coverage_status"] == "DIRECT_ONLY"
    )

    def higher(d):
        cap = d["control"]["current_limit_A_peak"]
        status = "UNKNOWN" if cap < 225 else "PASS"
        return {"status": status, "scope": "original_untransferred", "requirements": [{"id": "HIGH", "status": status}]}

    r = duty_repair.evaluate(b, builtin_project(), p, source_check=higher)
    assert len(r["design_options"]) == 1 and r["design_options"][0]["change"]["to"] == 225
    assert not r["design_options"][0]["smallest_on_declared_grid"]


def test_negotiation_keeps_actual_original_disposition_and_exactly_one_counterfactual_anchor():
    b = duty_repair.example()
    name = b["queries"][0]["id"]
    b["queries"][0]["load_s"] = 10.0
    b["queries"][1].update(torque_Nm=-300.0, speed_rpm=500.0, load_s=5.0)
    b["source_rfq"] = {
        "id": "RFQ-C",
        "revision": "C",
        "lines": [
            {"id": name, "usage": "duty_query", "condition_sha256": content_sha256(usable(b["queries"][0]))},
            {"id": "HIGH", "usage": "exploration"},
        ],
    }
    p = {
        "design_id": b["designs"][0]["id"],
        "requirement": {"query_id": name, "field": "rest_s", "min": 10.0, "max": 35.0, "step": 5.0},
    }

    def linked(other):
        return lambda d: {
            "status": other,
            "scope": "original_untransferred",
            "requirements": [{"id": "HIGH", "status": other}],
        }

    r = duty_repair.evaluate(b, builtin_project(), p, source_check=linked("PASS"))
    (opt,) = r["requirement_options"]
    assert opt["before"]["joint_status"] == "FAIL" and opt["after"]["joint_status"] == "PASS"
    assert opt["before"]["queries"][0]["status"] == "FAIL" and opt["replaced_source_anchor"] == name
    assert opt["unchanged_query_ids"] == [b["queries"][1]["id"]]
    assert opt["materialization"]["authority"] == "customer_agreement_pending"
    assert not duty_repair.evaluate(b, builtin_project(), p, source_check=linked("FAIL"))["requirement_options"]

    # An untransferred obligation sharing the focal display name cannot be waived by a schedule edit.
    def blocked(d):
        return {"status": "FAIL", "scope": "original_untransferred", "requirements": [{"id": name, "status": "FAIL"}]}

    assert not duty_repair.evaluate(b, builtin_project(), p, source_check=blocked)["requirement_options"]


def test_new_calibration_does_not_clear_a_contradictory_observation_by_losing_its_old_key():
    b = duty_envelope.example()
    original = b["designs"][1]
    k = duty_physics.prepare(builtin_project(), original)
    ident = {"assembly_revision": original["revision"], "control_revision": original["control"]["revision"]}
    records = duty_evidence.example(k.design_key, usable(b["queries"][0]), identity=ident)
    capture = records["captures"][0]
    lines = capture["samples_csv"].splitlines()
    hot = [lines[0]]
    for line in lines[1:]:
        vals = line.split(",")
        if float(vals[0]) > 1:
            vals[6] = "145"
        hot.append(",".join(vals))
    capture["samples_csv"] = "\n".join(hot) + "\n"
    b["evidence"] = records
    p = {"design_id": original["id"], "current_A_peak": {"min": 200, "max": 210, "step": 10}}
    r = result(b, p)
    old = r["baseline"]["queries"][0]
    assert old["model_status"] == "PASS" and old["observed_status"] == "FAIL" and old["conflict"]
    assert not r["design_options"] and r["status"] == "UNRESOLVED"
    assert all(a["queries"][0]["limiter"] == "repair.previous_conflict" for a in r["attempts"])


def test_option_identity_survives_bench_budget_and_plot_grid_but_binds_all_operative_data():
    b = duty_repair.example()
    policy = b["repair_policy"]
    first = result(b)
    (opt,) = first["design_options"]
    b["test_planning"] = {"budget_min": 70, "setup_min": 12, "overhead_min_per_run": 4, "changeover_min": 9,
                          "overhead_basis": "합성 시험 시간표"}
    b["durations_s"] = [7.0, 17.0]
    b["resolution_s"] = 3
    b["profiles"] = [{**b["profiles"][0], "id": "different display grid"}]
    updated = result(b)
    assert updated["body_sha256"] != first["body_sha256"]
    assert updated["design_options"][0]["id"] == opt["id"]
    assert replay(b, opt, policy)["queries"] == b["queries"]
    q = b["queries"][0]
    k = duty_physics.prepare(builtin_project(), b["designs"][0])
    observed = duty_evidence.example(
        k.design_key,
        usable(q),
        identity={
            "assembly_revision": b["designs"][0]["revision"],
            "control_revision": b["designs"][0]["control"]["revision"],
        },
    )
    b["evidence"] = observed
    with pytest.raises(InputValidationError):
        replay(b, opt, policy)
    b["evidence"] = {"captures": []}
    b["acceptance"]["source"] = "different customer tolerance document"
    with pytest.raises(InputValidationError):
        replay(b, opt, policy)


def test_authorized_cooler_and_cap_replay_as_one_revision_without_conceding_the_requirement():
    b = duty_repair.example()
    hot, donor = b["designs"]
    hot["control"].update(current_limit_A_peak=155., revision="FW-155")
    policy = {"design_id": hot["id"], "cooling_from": [donor["id"]],
              "current_A_peak": {"min": 225, "max": 245, "step": 5, "revision": "PAIR-A"},
              "requirement": {"query_id": b["queries"][0]["id"], "field": "load_s", "min": 5, "max": 35, "step": 5}}
    single = result(b, policy)
    assert single["status"] == "NO_VERIFIED_REPAIR" and not single["design_options"]
    policy["combine_cooling_current"] = True
    coupled = result(b, policy)
    paired, = coupled["design_options"]
    assert not coupled["requirement_options"] and paired["kind"] == "cooling_current"
    assert paired["change"]["cooling"]["to"] == "C30" and paired["change"]["current"]["to"] == 235.
    trials = [a for a in coupled["attempts"] if a["change"]["kind"] == "cooling_current"]
    assert [(a["change"]["current"]["to"], a["status"]) for a in trials] == [(225, "FAIL"), (230, "FAIL"), (235, "PASS")]
    assert paired["current_witness"]["query_id"] == b["queries"][1]["id"]
    revised = replay(b, paired, policy)
    assert revised["queries"] == b["queries"] and revised["designs"][:-1] == b["designs"]
    product = revised["designs"][-1]
    assert product["catalog"]["cooling"] == donor["catalog"]["cooling"] and product["control"]["revision"] == "PAIR-A"
    assert product["control"]["current_limit_A_peak"] == 235
    assert all(duty_physics.prepare(builtin_project(), product).evaluate(usable(q))["status"] == "PASS" for q in b["queries"])
    def missing_source(_design):
        return {"status": "UNKNOWN", "requirements": [{"id": "unresolved source row", "status": "UNKNOWN"}]}
    incomplete = duty_repair.evaluate(b, builtin_project(), policy, source_check=missing_source)
    assert incomplete["status"] == "UNRESOLVED" and not incomplete["design_options"]
    assert any(a.get("direct_status") == "PASS" and a["status"] == "UNKNOWN" for a in incomplete["attempts"])
    with pytest.raises(InputValidationError):
        replay(b, paired, {**policy, "combine_cooling_current": False})
    with pytest.raises(InputValidationError):
        result(b, {"design_id": hot["id"], "combine_cooling_current": True, "cooling_from": [donor["id"]]})
