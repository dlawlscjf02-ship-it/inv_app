"""Independent shaft, current and first-order thermal oracles for catalogue synthesis."""
import copy
import json
import math

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.project import Project, builtin_project
from traction_workbench.studies.inverse_design import configuration, cooling_binding, evaluate, example, selected_catalog
from traction_workbench.studies.supplier_offer import OUTPUT_PORT, run_offer, example_offer


def single(gear=1, cooling=0):
    body = example()
    for key, i in (("motors", 0), ("inverters", 0), ("gears", gear), ("cooling", cooling)):
        body["catalog"][key] = [body["catalog"][key][i]]
    return body


def rerate_cooling(body):
    cat = body["catalog"]
    card = cat["cooling"][0]
    card["bindings"] = [cooling_binding(cat["motors"][0], cat["inverters"][0], card["model"])]


def check(row, key):
    return next(c for c in row["checks"] if c["id"] == key)


@pytest.fixture(scope="module")
def search():
    return evaluate(example(), builtin_project())


def test_replaying_prior_release_recovers_only_versioned_input_fingerprints(monkeypatch):
    from traction_workbench import decision
    from traction_workbench.studies import commands, workbook

    study = workbook.Study(builtin_project())
    study.set_task("inverse_design", single())
    old_version = "historical-release"
    environment = dict(workbook.runtime(), software=old_version)
    with monkeypatch.context() as previous:
        previous.setattr(decision, "__version__", old_version)
        previous.setattr(workbook, "runtime", lambda: environment)
        old = study.run("inverse_design")
    new, proven = commands._replay(study, old)
    delta, identities = commands._replay_differences("inverse_design", old["result"], new["result"], proven)
    assert not delta and len(identities) == 2 * len(old["result"]["rows"])

    bad = copy.deepcopy(old["result"])
    bad["rows"][0]["static_record_sha256"] = "0" * 64
    bad["candidates"][0]["points"][0]["checks"][0]["status"] = "changed"
    delta, _ = commands._replay_differences("inverse_design", bad, new["result"], proven)
    assert set(delta) == {"rows[0].static_record_sha256", "candidates[0].points[0].checks[0].status"}


def test_same_rfq_everywhere_one_catalog_witness_and_real_voltage_limited_high_speed(search):
    assert search["status"] == "PASS" and search["feasible"] == ["M140 / I280 / G9 / C30"]
    assert search["combination_count"] == 24
    assert len(search["rows"]) == 24 * 3
    assert {tuple(p["line_id"] for p in c["points"]) for c in search["candidates"]} == {("LOW", "HIGH", "REGEN")}
    chosen = next(c for c in search["candidates"] if c["status"] == "PASS")
    rows = chosen["points"]
    low, high, regen = (r["metrics"] for r in rows)
    needed = 900 / (9 * .96)
    iq = needed / (1.5 * 4 * .105)
    assert low["motor_speed_rpm"] == 2250
    assert low["motor_torque_Nm"] == pytest.approx(needed, abs=1e-8)
    assert low["iq_A_peak"] == pytest.approx(iq, abs=1e-7) and low["id_A_peak"] == pytest.approx(0., abs=1e-7)
    assert low["witness_output_torque_Nm"] == pytest.approx(900, abs=1e-6)
    assert low["Pcu_W"] == pytest.approx(1.5 * .02 * iq**2, abs=1e-7)
    assert low["winding_peak_C"] == pytest.approx(65 + 1.5 * .02 * iq**2 * .03 * (1-math.exp(-30/20)))
    assert low["junction_peak_C"] == pytest.approx(65 + (150 + .008 * iq**2) * .04 * (1-math.exp(-30/4)))
    # Independent back-substitution at the high-speed field-weakening point.
    d, q = high["id_A_peak"], high["iq_A_peak"]
    omega_e = 4 * 14400 * math.pi / 30
    assert d < -220 and math.hypot(d, q) < 280
    assert math.hypot(.02*d-omega_e*.00022*q, .02*q+omega_e*(.105+.00022*d)) == pytest.approx(600*.95/math.sqrt(3), abs=1e-5)
    voltage = next(c for c in chosen["active_limits"] if c["id"] == "inverter.command_voltage")
    assert voltage["line_id"] == "HIGH" and voltage["limit"] == pytest.approx(600*.95/math.sqrt(3))
    assert regen["motor_torque_Nm"] == pytest.approx(-300 * .94 / 9) and regen["dc_power_W"] < 0
    for m in (low, high, regen):
        assert m["dc_power_W"] == pytest.approx(m["output_power_W"] + m["reducer_loss_W"] +
                                                m["Pcu_W"] + m["Prot_W"] + m["Pinv_W"], abs=1e-6)
    assert json.loads(json.dumps(search, allow_nan=False))["feasible"] == search["feasible"]


def test_physical_rejections_and_shortfalls_keep_dimensions_and_other_constraints(search):
    def row(candidate, line_id):
        return next(r for r in search["rows"] if r["candidate_id"] == candidate and r["line_id"] == line_id)
    short = check(row("M140 / I280 / G5 / C30", "LOW"), "motor.torque")
    assert short["status"] == "FAIL" and -short["margin"] == pytest.approx(900/(5*.96)-140)
    speed = check(row("M140 / I280 / G11 / C30", "HIGH"), "motor.speed")
    assert speed["actual"] == 11*1600 and -speed["margin"] == 2600 and speed["unit"] == "rpm"
    amps = check(row("M140 / I120 / G9 / C30", "LOW"), "inverter.current_lower_bound")
    assert amps["status"] == "FAIL" and amps["margin"] == pytest.approx(120 - (900/9/.96)/(.105*6))
    hot = check(row("M140 / I280 / G9 / C140", "LOW"), "temperature.winding")
    assert hot["status"] == "FAIL" and hot["actual"] == pytest.approx(65+1.5*.02*(900/9/.96/.63)**2*.14*(1-math.exp(-1.5)))
    assert all(n["shortfall"] > 0 for n in search["nearest"])
    assert {n["unit"] for n in search["nearest"]} >= {"A peak", "K", "N·m", "rpm"}
    for n in search["nearest"]:
        c = check(row(n["candidate_id"], n["line_id"]), n["check_id"])
        assert c["status"] == "FAIL" and -c["margin"] == n["shortfall"]


def test_heat_does_not_leak_between_independent_holds_and_links_actual_cooling():
    body = single(cooling=1)
    line = body["offer"]["lines"][0]
    line.update(duration_s=1, text="감속기 출력축에서 900 N·m를 1 s 유지.")
    r = evaluate(body, builtin_project())
    assert r["status"] == "PASS"
    expected = 65+1.5*.02*(900/9/.96/.63)**2*.14*(1-math.exp(-1/20))
    assert r["rows"][0]["metrics"]["winding_peak_C"] == pytest.approx(expected)
    line.update(initial_state="hot")
    assert evaluate(body, builtin_project())["status"] == "UNKNOWN"


@pytest.mark.parametrize("change", ("missing_source", "unbound", "missing_hold", "missing_cooling", "missing_gear_oil",
                                     "unrated_oil", "thermal_domain", "validation", "temperature_band", "error_band",
                                     "coolant_boundary", "unknown_flow", "conflicting_start"))
def test_missing_or_unqualified_evidence_never_becomes_a_duration_pass(change):
    body = single()
    catalog = body["catalog"]
    cooling = catalog["cooling"][0]
    if change == "missing_source":
        catalog["motors"][0]["source"] = ""
    elif change == "unbound":
        cooling["model"]["nodes"][0]["R_K_per_W"] = [.001]
    elif change == "missing_hold":
        catalog["gears"][0]["rated_duration_s"] = 3
    elif change == "missing_cooling":
        del cooling["model"]
    elif change == "missing_gear_oil":
        cooling["gear_heat_path"] = "shared_unmodelled"
    elif change == "unrated_oil":
        catalog["gears"][0]["rated_oil_C"] = [70, 80]
    elif change == "coolant_boundary":
        del cooling["coolant_boundary"]
    elif change == "unknown_flow":
        cooling["model"]["nodes"][0]["flow_dependent"] = [True]
        rerate_cooling(body)
    elif change == "error_band":
        del cooling["model"]["uncertainty_K"]
        rerate_cooling(body)
    elif change == "conflicting_start":
        body["offer"]["lines"][0]["winding_temp_C"] = 140
    elif change == "thermal_domain":
        cooling["model"]["validity"]["coolant_temp_C"] = [20, 40]
        rerate_cooling(body)
    elif change == "validation":
        cooling["model"]["validation_evidence"] = ""
        rerate_cooling(body)
    else:
        cooling["model"]["nodes"][0]["limit_C"] = 84.2
        rerate_cooling(body)
    r = evaluate(body, builtin_project())
    assert r["status"] == "UNKNOWN" and not r["feasible"]
    assert r["rows"][0]["status"] == "UNKNOWN" and "충족합니다" not in r["candidates"][0]["reason"]


def test_shared_project_source_and_saved_configuration_no_transplant_of_unbound_components():
    body = single()
    original = copy.deepcopy(body)
    p = builtin_project()
    r = evaluate(body, p)
    offer, product = configuration(body, p, r["feasible"][0])
    assert set(product.sections) == {"drive", "dc_source", "driveline", "thermal"}
    assert offer["lines"] == body["offer"]["lines"] and product.dc_limits().discharge_power_max_W == p.dc_limits().discharge_power_max_W
    assert run_offer(offer, Project.from_dict(product.to_dict()))["lines"][1]["metrics"]["motor_speed_rpm"] == 14400
    assert p.has("fault_sim") and body == original
    dc = p.data("dc_source")
    dc["limits"]["discharge_power_max_W"] = 15000
    limited = evaluate(body, p.with_section("dc_source", dc))
    assert limited["status"] == "FAIL" and not limited["feasible"]
    d = p.to_dict()
    d["project"]["purpose"] = "supplier_offer"
    d["sections"]["dc_source"]["data"]["limits"] = {}
    missing = evaluate(body, Project.from_dict(d))
    assert missing["status"] == "UNKNOWN" and not missing["feasible"]


def test_catalog_schema_coverage_and_revision_bounded():
    body = single()
    body["catalog"]["motors"].append(copy.deepcopy(body["catalog"]["motors"][0]))
    with pytest.raises(InputValidationError, match="ID"):
        evaluate(body, builtin_project())
    body = example()
    body["max_combinations"] = 23
    with pytest.raises(InputValidationError, match="24"):
        evaluate(body, builtin_project())
    body = single()
    body["offer"]["lines"][1]["open_clauses"] = ["전동기 내구 시험 결과"]
    assert evaluate(body, builtin_project())["status"] == "UNKNOWN"
    body["catalog"]["gears"][0]["rated_output_torque_Nm"] = float("nan")
    with pytest.raises(InputValidationError, match="유한"):
        evaluate(body, builtin_project())


def test_wrong_port_discharge_direction_and_materialized_study(tmp_path):
    from traction_workbench.studies.decision_flows import inverse_from_offer, fork_inverse_candidate
    from traction_workbench.studies.workbook import Study

    body = single()
    source = Study(builtin_project())
    source.set_task("offer", body["offer"])
    before = source.run("offer")
    inverse_from_offer(source, body["catalog"])
    found = source.run("inverse_design")
    candidate = found["result"]["feasible"][0]
    source.decide(found["id"], "adopt", candidate, "선택한 감속기·냉각 조합 검산")
    source.save(tmp_path / "source.twb-study.json")
    loaded = Study.load(tmp_path / "source.twb-study.json")
    assert loaded.latest("inverse_design")["id"] == found["id"]
    fork = fork_inverse_candidate(loaded, candidate)
    assert found["id"] in fork.tasks["offer"]["basis"]
    fork.save(tmp_path / "assembly.twb-study.json")
    reopened = Study.load(tmp_path / "assembly.twb-study.json")
    response = reopened.run("offer")["result"]
    assert reopened.project.to_dict() == configuration(body, source.project, candidate)[1].to_dict()
    assert reopened.tasks["offer"]["input"]["lines"] == before["task"]["input"]["lines"]
    assert [r["verdict"] for r in response["lines"]] == ["UNKNOWN", "PASS", "PASS"]
    assert check(found["result"]["rows"][0], "cooling.hold")["status"] == "PASS"
    assert response["lines"][0]["metrics"]["witness_output_torque_Nm"] == pytest.approx(900)
    catalogue = reopened.tasks["inverse_design"]["input"]["catalog"]
    assert catalogue == selected_catalog(body, candidate)
    assert found["id"] in reopened.tasks["inverse_design"]["basis"]
    assert reopened.tasks["inverse_design"]["sources"] == {"offer": reopened.latest("offer")["id"]}
    selected = reopened.run("inverse_design")
    assert selected["result"]["rows"] == found["result"]["rows"]
    updated = copy.deepcopy(reopened.tasks["offer"]["input"])
    updated["revision"] = "B"
    reopened.set_task("offer", updated)
    assert any(path.startswith("offer.request") for path in reopened.impact(selected))
    with pytest.raises(InputValidationError, match="연결"):
        reopened.run("inverse_design")
    # Same regen demand. Only the charge limit is changed, leaving the discharge budget ample.
    dc = source.project.data("dc_source")
    dc["limits"]["charge_power_max_W"] = 10000
    tighter = evaluate(body, source.project.with_section("dc_source", dc))
    regen = tighter["rows"][2]
    assert regen["metrics"]["dc_power_W"] < -10000
    assert check(regen, "rfq.charge_power_max_W")["status"] == "FAIL"
    assert tighter["rows"][0]["status"] == "PASS"
    body["offer"]["lines"][0]["output_port"] = "motor_shaft"
    wrong = evaluate(body, source.project)
    assert wrong["status"] == "UNKNOWN" and not wrong["feasible"]
    assert check(wrong["rows"][0], "rfq.port")["status"] == "INPUT_REQUIRED"


def test_signed_port_and_original_rfq_conflict_cannot_reject_hardware():
    body = single()
    body["offer"]["lines"] = [body["offer"]["lines"][0]]
    line = body["offer"]["lines"][0]
    line.update(text="모터 또는 감속기 축 기준은 합의 필요", output_port="motor_shaft", output_torque_Nm=1501)
    r = evaluate(body, builtin_project())
    assert r["status"] == "UNKNOWN" and check(r["rows"][0], "gear.torque")["actual"] is None
    line.update(text="출력축 1600 N·m를 30 s 유지.", output_port=OUTPUT_PORT, output_torque_Nm=1601)
    r = evaluate(body, builtin_project())
    assert r["status"] == "UNKNOWN" and not any(c["status"] == "FAIL" for c in r["rows"][0]["checks"])
    assert any(c["id"].startswith("rfq.wording_") for c in r["rows"][0]["checks"])


def test_inverter_current_peak_and_rms_are_different_physical_catalogue_values():
    body = single()
    body["offer"]["lines"] = body["offer"]["lines"][:1]
    rating = body["catalog"]["inverters"][0]["electrical"]["current_limit"]
    rating["value"] = 120
    rerate_cooling(body)
    r = evaluate(body, builtin_project())
    assert r["status"] == "FAIL" and check(r["rows"][0], "inverter.current_lower_bound")["limit"] == 120
    rating["basis"] = "fundamental_rms"
    rerate_cooling(body)
    r = evaluate(body, builtin_project())
    assert r["status"] == "PASS" and check(r["rows"][0], "inverter.current")["limit"] == pytest.approx(120*math.sqrt(2))
    del rating["basis"]
    with pytest.raises(InputValidationError, match="current definition"):
        evaluate(body, builtin_project())


def test_copper_resistance_feedback_matches_analytic_winding_ode():
    body = single()
    body["offer"]["lines"] = body["offer"]["lines"][:1]
    body["offer"]["lines"][0]["winding_temp_C"] = 65
    motor = body["catalog"]["motors"][0]["motor"]
    motor["rs_temperature"] = {"coeff_per_K": .004, "valid_C": [0, 220], "basis": "합성 구리 저항식"}
    motor["reference_temperatures"] = {"winding_C": 65}
    rerate_cooling(body)
    r = evaluate(body, builtin_project())
    cold_loss = 1.5 * .02 * (900 / 9 / .96 / .63)**2
    feedback = 1 - cold_loss * .03 * .004
    exact = 65 + .03 * cold_loss / feedback * -math.expm1(-feedback*30/20)
    assert r["status"] == "PASS"
    # The 0.01 K solver comparison is below 1% of the card's separately declared 1 K uncertainty.
    assert r["rows"][0]["metrics"]["winding_peak_C"] == pytest.approx(exact, abs=.01)


def test_materialized_overspeed_reaches_customer_response_and_stale_models_do_not_pass(tmp_path):
    from traction_workbench.studies.decision_flows import fork_inverse_candidate, inverse_from_offer
    from traction_workbench.studies.offer_review import standalone_customer_html
    from traction_workbench.studies.workbook import Study

    body = single(gear=2)
    source = Study(builtin_project())
    source.set_task("offer", body["offer"])
    source.run("offer")
    inverse_from_offer(source, body["catalog"])
    refused = source.run("inverse_design")["result"]["candidates"][0]
    assert refused["status"] == "FAIL"
    child = fork_inverse_candidate(source, refused["id"])
    receipt = child.run("inverse_design")
    path = tmp_path / "rejected.twb-study.json"
    child.save(path)
    reopened = Study.load(path)
    rfq = reopened.latest("offer")
    high = rfq["result"]["lines"][1]
    assert high["verdict"] == "FAIL"
    over = check(high, "catalog.motor.speed")
    assert (over["status"], over["actual"], over["limit"], over["unit"]) == ("FAIL", 17600, 15000, "rpm")
    assert check(receipt["result"]["rows"][1], "motor.speed")["actual"] == over["actual"]
    html = standalone_customer_html(reopened, rfq)
    assert all(s in html for s in ("catalog.motor.speed", "회전자 기계 속도 정격", "17600", "15000", "rpm"))

    offer, product = reopened.tasks["offer"]["input"], reopened.project
    driveline = product.data("driveline")
    driveline["catalog_limits"]["cards"]["motor"]["max_speed_rpm"] = 20000
    reopened.project = product.with_section("driveline", driveline)
    assert any("max_speed_rpm" in p for p in reopened.impact(rfq))
    assert reopened.impact(receipt)
    with pytest.raises(InputValidationError):
        standalone_customer_html(reopened, rfq)
    new = reopened.run("offer")["result"]["lines"][1]
    assert new["verdict"] == "UNKNOWN" and check(new, "catalog.binding")["status"] == "UNKNOWN"
    del driveline["catalog_limits"]
    missing = run_offer(offer, product.with_section("driveline", driveline))
    assert missing["lines"][1]["verdict"] == "UNKNOWN"
    drive = product.data("drive")
    drive["motor"]["motor_id"] = "replacement"
    other = run_offer(offer, product.with_section("drive", drive))["lines"][1]
    assert other["verdict"] == "UNKNOWN" and check(other, "catalog.motor.speed")["status"] == "UNKNOWN"


@pytest.mark.parametrize(("part", "field", "bound", "limit"), (
    ("motors", "max_torque_Nm", 100, "catalog.motor.torque"),
    ("gears", "rated_output_torque_Nm", 800, "catalog.gear.torque"),
    ("gears", "rated_input_speed_rpm", 2000, "catalog.gear.speed"),
    ("inverters", "dc_range_V", [620, 700], "catalog.inverter.dc"),
))
def test_declared_project_limits_also_apply_to_an_ordinary_rfq(part, field, bound, limit):
    body = single()
    body["catalog"][part][0][field] = bound
    rerate_cooling(body)
    offer, product = configuration(body, builtin_project(), "M140 / I280 / G9 / C30")
    low = run_offer(offer, product)["lines"][0]
    assert low["verdict"] == "FAIL" and check(low, limit)["status"] == "FAIL"


def test_converting_supply_boundary_preserves_the_limits_of_the_delivered_components():
    from traction_workbench.studies.charging_offer import parked_example
    from traction_workbench.studies.workbook import Study

    original, product = configuration(single(gear=2), builtin_project(), "M140 / I280 / G11 / C30")
    high = original["lines"][1]
    integrated = example_offer("integrated")
    row = integrated["lines"][0]
    row["text"] = high["text"]
    row["traction"] = {k: high[k] for k in ("output_speed_rpm", "output_torque_Nm", "dc_terminal_V", "output_port", "oil_temp_C")}
    r = run_offer(integrated, product)["lines"][0]
    assert r["verdict"] == "FAIL" and check(r, "catalog.motor.speed")["actual"] == 17600
    assert check(r, "catalog.gear.torque")["actual"] == 110 and check(r, "catalog.inverter.dc")["actual"] == 600
    charge = run_offer(parked_example(), product)
    assert set(charge["source"]["sections"]) == {"dc_source"}
    assert all(not q["id"].startswith("catalog.") for p in charge["lines"] for q in p["checks"])

    shaft = example_offer("drive_unit")
    point = shaft["lines"][0]
    point.update(shaft_speed_rpm=17600, shaft_torque_Nm=10, text="모터축 속도 17600 rpm, 축 토크 10 N·m.")
    s = Study(product)
    s.set_task("offer", shaft)
    rfq = s.run("offer")
    assert set(rfq["binding"]["sections"]) == {"drive", "dc_source"}
    r = rfq["result"]["lines"][0]
    assert r["verdict"] == "FAIL" and check(r, "catalog.motor.speed")["actual"] == 17600
    assert not any(c["id"].startswith("catalog.gear") for c in r["checks"])
    driveline = product.data("driveline")
    driveline["reducer"]["ratio"] = 7
    s.project = product.with_section("driveline", driveline)
    assert not s.impact(rfq)
    point.update(shaft_speed_rpm=8000, text="모터축 속도 8000 rpm, 축 토크 10 N·m.")
    assert run_offer(shaft, s.project)["lines"][0]["verdict"] == "PASS"
    drive = product.data("drive")
    del drive["catalog_drive_limits"]
    assert run_offer(shaft, product.with_section("drive", drive))["lines"][0]["verdict"] == "UNKNOWN"


@pytest.mark.parametrize("coefficient, limit, expected", [(None, 120., "UNKNOWN"), (0., 120., "PASS"),
                                                          (.00393, 120., "FAIL")])
def test_single_temperature_resistance_cannot_qualify_a_heating_hold(coefficient, limit, expected):
    body = single()
    body["offer"]["lines"] = [body["offer"]["lines"][0]]
    body["offer"]["lines"][0]["winding_temp_C"] = 65.
    motor = body["catalog"]["motors"][0]["motor"]
    motor["reference_temperatures"] = {"winding_C": 65.}
    if coefficient is not None:
        motor["rs_temperature"] = {"coeff_per_K": coefficient, "valid_C": [0., 200.], "basis": "synthetic R(T)"}
    node = body["catalog"]["cooling"][0]["model"]["nodes"][0]
    node.update(R_K_per_W=[.08], limit_C=limit)
    rerate_cooling(body)
    row = evaluate(body, builtin_project())["rows"][0]
    assert row["status"] == expected
    assert check(row, "cooling.hold")["status"] == expected


@pytest.mark.parametrize("field,limit,status", [("max_loss_W", 2250., "FAIL"), ("max_loss_W", 2400., "PASS"),
                                                ("max_loss_W", 2362., "UNKNOWN"), ("min_efficiency", .91, "FAIL")])
def test_duration_limits_use_the_power_ports_over_the_hold(field, limit, status):
    body = single()
    line = body["offer"]["lines"][0]
    body["offer"]["lines"] = [line]
    line[field], line["winding_temp_C"] = limit, 65.
    motor = body["catalog"]["motors"][0]["motor"]
    motor.update(reference_temperatures={"winding_C": 65.},
                 rs_temperature={"coeff_per_K": .00393, "valid_C": [0., 200.], "basis": "synthetic R(T)"})
    body["catalog"]["cooling"][0]["model"]["nodes"][0].update(R_K_per_W=[.08], limit_C=160.)
    rerate_cooling(body)
    row = evaluate(body, builtin_project())["rows"][0]
    assert row["status"] == status
    key = "loss" if field == "max_loss_W" else "efficiency"
    assert check(row, "rfq." + key)["status"] == "PASS"
    assert check(row, "hold." + key)["status"] == status
    cold_copper = 1.5 * .02 * (900. / (9 * .96 * .63))**2
    gain = 1. - .08 * cold_copper * .00393
    rise = .08 * cold_copper / gain * -math.expm1(-gain * 30. / 20.)
    hot_loss = row["metrics"]["loss_W"] + cold_copper * .00393 * rise
    lo, hi = row["metrics"]["hold_peak_dc_power_interval_W"]
    assert lo < row["metrics"]["output_power_W"] + hot_loss < hi
