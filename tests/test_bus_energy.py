"""Independent energy, time, port availability and service controls at a common HV capacitor."""
import copy
import json
import math

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.project import builtin_project
from traction_workbench.studies import bus_energy as bus


def case(mode="driving"):
    b = bus.example(mode)
    b["candidates"] = [{"name": "base"}]
    b["corners"] = [{"name": "nominal"}]
    return b


def only(body):
    result = bus.evaluate(body)
    json.dumps(result, allow_nan=False)
    return result["candidates"][0]["runs"][0]


def single(port_kind, watts, amps, **port_values):
    b = case()
    b.update(initial_V=500., min_V=300., max_V=900., valid_voltage_V=[100., 1500.],
             capacitance_uF=1000., horizon_ms=2.)
    b["ports"] = [{"id": "terminal", "kind": port_kind, "current_limit_A": amps, "basis": "isolated lab circuit A",
                   "valid_until_ms": 2., "schedule": [{"at_ms": 0., "power_W": watts, "state": "connected"}],
                   **port_values}]
    return b


def audit(r):
    assert r["net_port_energy_J"] == pytest.approx(math.fsum(p["energy_J"] for p in r["ports"]), abs=1e-10)
    capacitor = .5*r["capacitance_uF"]*1e-6*(r["end_V"]**2 - r["initial_V"]**2)
    assert r["capacitor_delta_J"] == pytest.approx(capacitor, abs=1e-8)
    assert abs(capacitor - r["net_port_energy_J"]) <= r["audit_tolerance_J"]
    assert r["quadrature_difference_J"] <= r["audit_tolerance_J"]


def test_isolation_closed_form_headroom_and_all_candidate_service():
    b = bus.example()
    old = copy.deepcopy(b)
    result = bus.evaluate(b)
    assert b == old
    assert result["status"] == "PASS" and result["scope"]["continuous_region"] == "NOT_ESTABLISHED"
    assert [c["status"] for c in result["candidates"]] == ["FAIL", "FAIL", "PASS", "PASS"]
    base, larger, cut, dump = [c["runs"][0] for c in result["candidates"]]
    headroom = .5 * 500e-6 * (850**2 - 600**2)
    assert headroom == 90.625
    assert base["available_headroom_J"] == pytest.approx(headroom)
    assert base["limit_crossing_ms"] == pytest.approx(1 + 1000*headroom/50000, abs=1e-7)
    for run, C, pin in [(base, .0005, 50000), (larger, .002, 50000),
                        (result["candidates"][1]["runs"][1], .0018, 52500)]:
        # The adverse traction factor also acts before the contactor opens.
        expected = math.sqrt(600**2 + 2*(pin*.008 - 50000*.001)/C)
        assert run["peak_V"] == pytest.approx(expected, abs=2e-5)
    delta_t = .0005*(720**2-600**2)/(2*50000)
    v_at_command = math.sqrt(720**2 + 2*50000*.0003/.0005)
    assert cut["detect_ms"] == pytest.approx(1 + 1000*delta_t, abs=2e-7)
    assert cut["action_ms"] == pytest.approx(1.3 + 1000*delta_t, abs=2e-7)
    assert cut["peak_V"] == pytest.approx(v_at_command, abs=1e-5)
    assert cut["unserved_regen_J"] == pytest.approx(50000*(.008 - cut["action_ms"]*.001))
    assert dump["unserved_regen_J"] == pytest.approx(0)
    assert dump["peak_V"] == pytest.approx(v_at_command, abs=1e-5)
    for candidate in result["candidates"]:
        for run in candidate["runs"]:
            assert run["complete"] and run["observed_until_ms"] == 8.
            audit(run)
    assert len({row["runs"][0]["condition_sha256"] for row in result["candidates"]}) == 1
    assert base["condition_sha256"] != result["candidates"][0]["runs"][1]["condition_sha256"]
    signatures = {row["runs"][0]["ports"][0]["energy_J"] for row in result["candidates"]}
    assert len(signatures) > 1


def test_normal_control_and_right_continuous_physical_open():
    b = case()
    fault = only(b)
    at_open = [row for row in fault["trace"] if row["t_ms"] == 1.]
    assert [row["port_W"]["BAT"] for row in at_open] == [-50_000., 0.]
    assert all(row["V"] == 600 for row in at_open)
    b["ports"][1]["schedule"].pop()
    run = only(b)
    assert run["status"] == "PASS"
    assert (run["min_V"], run["peak_V"], run["end_V"]) == (600., 600., 600.)
    assert run["ports"][0]["energy_J"] == pytest.approx(400.)
    assert run["ports"][1]["energy_J"] == pytest.approx(-400.)
    assert run["condition_sha256"] != fault["condition_sha256"]


def test_parked_charge_obc_and_lv_use_common_hv_port_balance():
    b = bus.example("parked_charging")
    r = bus.evaluate(b)
    base, _, curtail, sink = [c["runs"][0] for c in r["candidates"]]
    assert base["status"] == "FAIL"
    assert base["peak_V"] == pytest.approx(math.sqrt(401**2 + 2*4010*.007/.0005), abs=2e-5)
    assert base["limit_crossing_ms"] == pytest.approx(1 + 1000*.5*.0005*(455**2 - 401**2)/4010, abs=2e-7)
    for a in (curtail, sink):
        assert a["status"] == "PASS"
        audit(a)
    assert [p["energy_J"] for p in base["ports"]] == pytest.approx([5610*.008, -4010*.001, -1600*.008, 0.])
    assert curtail["regen_retained_fraction"] is None
    # A rotating traction branch cannot provide an additional source in this parked configuration.
    b["ports"].append(bus.example()["ports"][0])
    assert all(c["status"] == "UNKNOWN" for c in bus.evaluate(b)["candidates"])
    b = case()
    b["ports"].append(bus.example("parked_charging")["ports"][0])
    assert only(b)["status"] == "UNKNOWN"
    b["ports"][-1]["schedule"][0]["state"] = "disabled"
    assert only(b)["status"] == "FAIL"


def test_current_limit_is_voltage_dependent_and_switches_to_constant_power():
    r = only(single("traction", 60000., 100., must_deliver=True))
    t_sat_s = .001 * (600 - 500) / 100
    end = math.sqrt(600**2 + (2*60000/.001)*(.002 - t_sat_s))
    assert r["end_V"] == pytest.approx(end, abs=2e-5)
    assert r["net_port_energy_J"] == pytest.approx(115., abs=3e-6)
    assert r["ports"][0]["limited_ms"] == pytest.approx(1., abs=5e-7)
    assert r["ports"][0]["peak_current_A"] == pytest.approx(100.)
    assert r["ports"][0]["unserved_J"] == pytest.approx(5., abs=2e-6)
    assert r["status"] == "FAIL" and r["limit_crossing_ms"] is None
    audit(r)
    # Voltage still respects the envelope if the controlled source's curtailed output is allowed.
    assert only(single("traction", 60000., 100.))["status"] == "PASS"


def test_resistive_chopper_and_negative_voltage_crossing():
    b = single("dump", -1e6, 1000., resistance_ohm=10.)
    b["min_V"] = 450.
    r = only(b)
    t = .002
    assert r["end_V"] == pytest.approx(500*math.exp(-t/(.001*10)), abs=1e-5)
    assert r["limit_crossing_ms"] == pytest.approx(-1000*.001*10*math.log(450/500), abs=1e-7)
    assert r["status"] == "FAIL" and r["ports"][0]["peak_current_A"] == pytest.approx(50.)
    assert r["ports"][0]["energy_J"] < 0
    audit(r)


@pytest.mark.parametrize("state", ["open", "disabled"])
def test_commanded_sink_cannot_reclose_off_or_uncontrollable_path(state):
    b = bus.example()
    b["candidates"] = [b["candidates"][-1]]
    b["corners"] = [{"name": "nominal"}]
    dump = b["ports"][-1]
    dump["schedule"][0]["state"] = state
    r = only(b)
    assert r["status"] == "FAIL" and r["action_ms"] is not None
    assert any(e["event"] == "action_blocked" for e in r["events"])
    assert r["ports"][-1]["energy_J"] == 0
    dump["schedule"][0]["state"] = "connected"
    dump["controllable"] = False
    assert only(b)["status"] == "FAIL"
    del dump["controllable"]
    r = only(b)
    assert r["status"] == "UNKNOWN" and 0 < r["observed_until_ms"] < 8


def test_torque_limit_has_real_braking_service_tradeoff_and_residual_injection():
    b = case()
    b["candidates"] = [{"name": "reduce", "trip_V": 600., "delay_ms": 0., "regen_torque_limit_Nm": 10.}]
    del b["ports"][1]["schedule"][1]
    b["ports"][1]["schedule"][0]["power_W"] = 0
    shaft = b["ports"][0]
    shaft["shaft_speed_rpm"] = -6000.
    r = only(b)
    w = 10 * 6000*math.pi/30 * .95
    assert r["action_ms"] == 0 and r["ports"][0]["energy_J"] == pytest.approx(w*.008)
    assert r["regen_retained_fraction"] == pytest.approx(w/50000)
    assert r["status"] == "PASS"
    b["min_regen_fraction"] = .15
    assert only(b)["status"] == "FAIL"
    shaft["passive_regen_W"] = 16000.
    assert only(b)["status"] == "FAIL"  # residual rectification alone exceeds voltage headroom
    del shaft["passive_regen_W"]
    assert only(b)["status"] == "UNKNOWN"
    shaft["passive_regen_W"] = 0.
    del shaft["regen_efficiency"]
    assert only(b)["status"] == "UNKNOWN"


@pytest.mark.parametrize("change", ["blank_basis", "missing_until", "late_start", "unknown_state", "missing_limit",
                                    "unwitnessed_window", "missing_C", "empty_ports"])
def test_missing_evidence_cannot_pass_and_no_unobserved_joules(change):
    b = case()
    p = b["ports"][0]
    if change == "blank_basis":
        p["basis"] = " "
    elif change == "missing_until":
        del p["valid_until_ms"]
    elif change == "late_start":
        p["schedule"][0]["at_ms"] = .5
    elif change == "unknown_state":
        p["schedule"][0]["state"] = "unknown"
    elif change == "missing_limit":
        del p["current_limit_A"]
    elif change == "unwitnessed_window":
        p["valid_until_ms"] = 0.
    elif change == "missing_C":
        del b["capacitance_uF"]
    else:
        b["ports"] = []
    r = only(b)
    assert r["status"] == "UNKNOWN" and not r["complete"] and r["observed_until_ms"] == 0.
    assert r["capacitor_delta_J"] is None and r["residual_J"] is None
    assert all(p["energy_J"] is None for p in r["ports"])


def test_valid_prefix_violation_survives_expiry_but_incomplete_pass_does_not():
    b = case()
    b["ports"][0]["valid_until_ms"] = 2.
    r = only(b)
    assert r["status"] == "UNKNOWN" and not r["complete"] and r["observed_until_ms"] == 2.
    b["ports"][0]["valid_until_ms"] = 4.
    r = only(b)
    assert r["status"] == "FAIL" and not r["complete"] and r["limit_crossing_ms"] < 4.
    b["ports"][0]["valid_until_ms"] = 8.
    b["valid_voltage_V"] = [400, 800]
    r = only(b)
    assert r["status"] == "UNKNOWN" and not r["complete"] and r["peak_V"] == pytest.approx(800.)
    b["valid_voltage_V"] = [400, 900]
    r = only(b)
    assert r["status"] == "FAIL" and not r["complete"] and r["peak_V"] == pytest.approx(900.)
    assert r["trace"][-1]["t_ms"] == r["observed_until_ms"]


def test_project_capacitance_keeps_source_and_candidate_overrides_do_not_depend_on_project():
    p = builtin_project()
    b = case()
    del b["capacitance_uF"]
    assert bus.sections(b) == ("dc_link",)
    r = bus.evaluate(b, p)
    assert r["scope"]["project"]["sections"] == p.identity(["dc_link"])["sections"]
    assert r["candidates"][0]["runs"][0]["capacitance_uF"] == p.data("dc_link")["C_uF"]
    b["candidates"][0]["capacitance_uF"] = 1000.
    assert bus.sections(b) == ()
    assert bus.evaluate(b, p)["scope"]["project"] is None


@pytest.mark.parametrize(("location", "bad"), [("max_V", float("nan")), ("horizon_ms", 0), ("initial_V", True),
                                               ("valid_voltage_V", "12"), ("min_regen_fraction", 1.1)])
def test_invalid_numeric_contract(location, bad):
    b = case()
    b[location] = bad
    with pytest.raises(InputValidationError):
        bus.evaluate(b)


def test_named_ports_schedules_and_conditions_are_reproducible():
    b = case()
    a = bus.evaluate(b)
    assert json.dumps(a, sort_keys=True, allow_nan=False) == json.dumps(bus.evaluate(b), sort_keys=True, allow_nan=False)
    b["ports"][0]["schedule"].append(dict(b["ports"][0]["schedule"][0]))
    with pytest.raises(InputValidationError, match="strictly increasing"):
        bus.evaluate(b)
    b = case()
    b["ports"].append(copy.deepcopy(b["ports"][0]))
    with pytest.raises(InputValidationError, match="distinct"):
        bus.evaluate(b)


def test_gate_disable_is_distinct_from_open_terminals_and_cannot_regulate_rectification():
    b = single("traction", 0., 1., passive_regen_W=10_000.)
    b["ports"][0]["schedule"][0]["state"] = "disabled"
    r = only(b)
    assert r["status"] == "FAIL" and r["peak_V"] < b["max_V"]
    assert r["ports"][0]["energy_J"] == pytest.approx(20.)
    assert r["ports"][0]["peak_current_A"] == pytest.approx(20.)
    assert "단자 전류 한계 초과" in r["reason"]
    del b["ports"][0]["passive_regen_W"]
    assert only(b)["status"] == "UNKNOWN"
    b["ports"][0]["schedule"][0]["state"] = "open"
    r = only(b)
    assert r["status"] == "PASS" and r["ports"][0]["energy_J"] == 0.


def test_engine_audit_rejects_a_faulty_numerical_trajectory(monkeypatch):
    original = bus.solve_ivp

    def half_derivative(derivative, *args, **kwargs):
        def wrong(t, y):
            return [derivative(t, y)[0] * .5]
        return original(wrong, *args, **kwargs)

    monkeypatch.setattr(bus, "solve_ivp", half_derivative)
    r = only(single("traction", 10000., 100.))
    assert r["status"] == "UNKNOWN" and not r["complete"]
    assert "독립 적분" in r["reason"]


def test_study_saved_candidate_and_corner_can_replay(tmp_path):
    from traction_workbench.studies.workbook import Study

    study = Study(builtin_project())
    b = bus.example()
    b["min_regen_fraction"] = .8
    study.set_task("bus_energy", b)
    first = study.run("bus_energy")
    assert [row["status"] for row in first["result"]["candidates"]] == ["FAIL", "FAIL", "FAIL", "PASS"]
    path = tmp_path / "energy.twb-study.json"
    study.save(path)
    reopened = Study.load(path)
    replay = reopened.replay(first["id"])
    assert replay["id"] == first["id"] and replay["result"] == first["result"]
    b["ports"][1]["schedule"][-1]["at_ms"] = 1.2
    reopened.set_task("bus_energy", b)
    assert reopened.impact(first)
    second = reopened.run("bus_energy")
    assert second["id"] != first["id"]
    earlier = first["result"]["candidates"][0]["runs"][0]["limit_crossing_ms"]
    later = second["result"]["candidates"][0]["runs"][0]["limit_crossing_ms"]
    assert later == pytest.approx(earlier + .2, abs=1e-7)


def test_hv_lv_converter_needs_an_available_secondary_load_and_cannot_absorb_50_kw_by_command():
    b = case()
    b["candidates"] = [{"name": "existing HV–LV", "trip_V": 720., "delay_ms": .3, "sink_port": "LV",
                        "sink_power_W": 50_000.}]
    r = only(b)
    load = next(port for port in r["ports"] if port["id"] == "LV")
    assert r["status"] == "FAIL" and r["complete"]
    assert load["energy_J"] == pytest.approx(-2500*(8-r["action_ms"])*.001, abs=1e-6)
    assert r["unserved_regen_J"] == pytest.approx(0)
    del b["ports"][2]["available_absorb_W"]
    r = only(b)
    assert r["status"] == "UNKNOWN" and r["observed_until_ms"] == pytest.approx(r["action_ms"])
    # An isolated grid interface in driving mode is not a spare bidirectional sink.
    b["ports"].append(bus.example("parked_charging")["ports"][0])
    b["candidates"][0]["sink_port"] = "OBC"
    with pytest.raises(InputValidationError, match="HV-LV"):
        bus.evaluate(b)


def test_missing_trigger_latency_cannot_receive_zero_delay_credit():
    b = bus.example()
    b["corners"] = [{"name": "nominal"}]
    b["candidates"] = [b["candidates"][2]]
    del b["candidates"][0]["delay_ms"]
    r = only(b)
    assert r["status"] == "UNKNOWN" and r["action_ms"] is None
    assert r["observed_until_ms"] == pytest.approx(1.792, abs=1e-7)
    b["candidates"][0]["delay_ms"] = 0.
    r = only(b)
    assert r["status"] == "PASS" and r["action_ms"] == r["detect_ms"]
    assert r["peak_V"] == pytest.approx(720., abs=1e-7)


def test_overflow_of_derived_energy_is_unresolved_and_strict_json_safe():
    b = case()
    b["initial_V"] = 1e200
    b["max_V"] = 1e201
    b["valid_voltage_V"] = [200., 1e201]
    r = only(b)
    assert r["status"] == "UNKNOWN" and r["residual_J"] is None
