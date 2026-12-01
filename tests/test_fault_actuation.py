"""Physical gate occupancy and independent lifetimes of faults on the same protection architecture."""
import numpy as np
import pytest

from traction_workbench import api
from traction_workbench.errors import InputValidationError
from traction_workbench.extensions.faultsim.configure import build_setup
from traction_workbench.extensions.faultsim.engine import FaultSpec, _Sim


def fault(kind, at, duration=None, **params):
    if duration is not None:
        params["duration_ms"] = duration
    return {"kind": kind, "t_ms": at, "params": params}


def scenario(faults, **options):
    return {"speed_rpm": 3000, "torque_Nm": 70, "horizon_ms": 1.9, "h_max_us": 5,
            "faults": faults, **options}


def architecture(faults, model="switched", delay_us=5, **opts):
    requirement = {"type": "safe_state", "origin": "fault", "within_ms": .025, "hold_ms": .1,
                   "conditions": [{"quantity": "bridge_in", "values": ["asc_high"]}]}
    reqs = {"safety_goals": [{"id": "G"}], "fsr": [{"id": "F", "sg": ["G"], "mechanisms": ["SM-UVLO"],
                                                    "safe_state": "R"}],
            "tsr": [{"id": "R", "fsr": "F", "criterion": requirement}]}
    return scenario(faults, pwm_model=model, overrides={"requirements": reqs, "paths.HW.delay_us": delay_us}, **opts)


def at(trace, ms, channel):
    return trace[channel][np.argmin(np.abs(trace["t"] - ms * .001))]


@pytest.mark.parametrize("model", ["averaged", "switched"])
@pytest.mark.parametrize("delay_us,enabled,expected,onset_us", [
    (5, True, "PASS", 7), (300, True, "FAIL", 302), (5, False, "FAIL", None)])
def test_physical_asc_needs_three_continuously_conducting_upper_devices(model, delay_us, enabled, expected, onset_us):
    sc = architecture([fault("gate_supply_loss", 1, side="lower")], model, delay_us, protection=enabled)
    run = api.fault_sim(sc)
    assert run["status"] == "completed"
    assert set(run["verdicts"].values()) == {expected}
    ts = run["evaluation"]["fsr"][0]["timeline"]
    assert ts["t_D"] == pytest.approx(.001002)
    if onset_us is None:
        assert ts["t_S"] is None and ts["t_R"] is None
    else:
        assert (ts["t_S"] - ts["t_F"]) * 1e6 == pytest.approx(onset_us)
        assert ts["t_R"] == pytest.approx(ts["t_S"])
    if model == "averaged":
        tr = run["trace"]
        assert all(0 < at(tr, 1, "d_" + ph) < 1 for ph in "abc")
        assert at(tr, 1, "bridge_actual") == -1


def test_delayed_command_cannot_make_an_unexecuted_candidate_pass():
    sc = architecture([fault("gate_supply_loss", 1, side="lower")], "averaged", 300)
    run = api.fault_compare({**sc, "candidates": ["policy", "none", "asc_high", "six_switch_off"]})
    assert run["passing_candidates"] == []
    assert {r["overall"] for r in run["rows"]} == {"FAIL"}


@pytest.mark.parametrize("kind,target", [("path_lost", {"path": "HW"}),
                                          ("mechanism_disabled", {"mechanism": "SM-UVLO"})])
def test_overlapping_architecture_outages_keep_the_demand_blocked(kind, target):
    demand = fault("gate_supply_loss", 1.2, side="lower")
    a, b = fault(kind, .1, 1, **target), fault(kind, .6, 1.2, **target)
    whole = fault(kind, .1, 1.7, **target)
    for prefix, expected in (([], "PASS"), ([a], "PASS"), ([b], "FAIL"), ([a, b], "FAIL"), ([whole], "FAIL")):
        run = api.fault_sim(architecture([*prefix, demand]))
        assert set(run["verdicts"].values()) == {expected}
        act = [e for e in run["events"] if e["kind"] == "actuation"]
        assert bool(act) == (expected == "PASS")
        if prefix == [a, b]:
            active_b = run["fault_exposure"][1]
            assert active_b["cleared_s"] == pytest.approx(.0018)
            if kind == "path_lost":
                blocked, = [e for e in active_b["observations"] if e["kind"] == "reaction_blocked"]
                assert blocked["active_fault_indices"] == [1, 2]


def test_gate_supply_alias_and_distinct_losses_preserve_the_last_active_source():
    failures = [fault("gate_supply_loss", .1, 1, side="both"),
                fault("resource_loss", .6, 1, resource="GATE_LOWER")]
    run = api.fault_sim(scenario(failures, protection=False))
    tr = run["trace"]
    assert at(tr, .05, "bridge_actual") == 0
    assert at(tr, .8, "bridge_actual") == 3
    assert at(tr, 1.2, "bridge_actual") == -1
    assert at(tr, 1.7, "bridge_actual") == 0


def test_resource_restoration_preserves_sensor_transfer_faults_and_later_readings():
    cases = [fault("sensor", .1, .8, target="CS_A", mode="offset", value=30),
             fault("resource_loss", .3, .25, resource="SENS_5V"),
             fault("sensor", .4, .3, target="current_a", mode="offset", value=100)]
    run = api.fault_sim(scenario(cases, protection=False))
    tr = run["trace"]
    assert at(tr, .45, "i_a_meas") == 0
    for when, offset in ((.2, 30), (.6, 100), (.8, 30), (1, 0)):
        assert at(tr, when, "i_a_meas") - at(tr, when, "i_a") == pytest.approx(offset)


def test_message_faults_restore_original_paths_and_payloads():
    faults = [fault("torque_command", .1, .8, paths="both", mode="value", value=10),
              fault("torque_command", .3, .2, paths="control", mode="value", value=35)]
    sc = scenario(faults, overrides={"control.command_period_ms": .1, "control.command_latency_ms": 0},
                  protection=False)
    tr = api.fault_sim(sc)["trace"]
    for when, value in ((.2, 10), (.4, 35), (.6, 10), (1.1, 70)):
        assert at(tr, when, "T_cmd") == pytest.approx(value)


def test_earlier_reset_or_power_return_cannot_boot_an_unavailable_mcu():
    faults = [fault("mcu_reset", .1, 1), fault("mcu_reset", .6, .9),
              fault("resource_loss", 1.4, .5, resource="MCU")]
    run = api.fault_sim(scenario(faults, horizon_ms=2.2, overrides={"control.boot_ms": .1}, protection=False))
    tr = run["trace"]
    assert all(at(tr, t, "mcu") == 1 for t in (1.15, 1.6, 1.95))
    assert at(tr, 2.05, "mcu") == 0
    boots = [e for e in run["events"] if e["kind"] == "controller" and "MCU booted" in e["text"]]
    assert [e["t"] for e in boots] == pytest.approx([.002])
    assert [row["cleared_s"] for row in run["fault_exposure"]] == pytest.approx([.0011, .0015, .0019])


@pytest.mark.parametrize("duty", [0, .25, .49, .50, .51, .75, 1])
def test_stuck_compare_uses_the_free_running_carrier_with_dead_time(duty):
    # A frozen task stops compare writes. The independently clocked 10 kHz PWM continues.
    faults = [fault("control_task_stop", .65), fault("pwm_output", .975, leg="a", mode="stuck_duty", value=duty)]
    run = api.fault_sim(scenario(faults, pwm_model="switched", protection=False))
    tr = run["trace"]
    t = tr["t"]
    # Integrate the outgoing gate levels on four complete 100 us carrier periods.
    start = np.argmin(abs(t - .0011))
    end = np.argmin(abs(t - .0015))
    assert t[[start, end]] == pytest.approx([.0011, .0015], abs=1e-12)
    upper = tr["d_a"][start:end] == 1
    on_fraction = np.dot(np.diff(t[start:end + 1]), upper) / (t[end] - t[start])
    expected = duty if duty in (0, 1) else duty - .015   # t_dead / T = 1.5 us / 100 us
    assert on_fraction == pytest.approx(expected, abs=1e-8)
    assert np.isnan(at(tr, 1.3, "T_used"))
    assert set(tr["d_b"][start:end][np.isfinite(tr["d_b"][start:end])]) == {0., 1.}


def test_invalid_fixed_compare_and_gate_target_are_rejected():
    for params in ({"mode": "stuck_duty", "value": 1.01}, {"mode": "stuck_duty", "value": True}, {"mode": "other"}):
        with pytest.raises(InputValidationError):
            FaultSpec("pwm_output", 0, params)
    with pytest.raises(InputValidationError):
        FaultSpec("gate_supply_loss", 0, {"side": "unwired"})


def test_gate_recovery_does_not_remove_a_desaturation_latch():
    setup, _, _ = build_setup(api.fault_product(), scenario([]))
    sim = _Sim(setup)
    x, _ = sim.initial_state()
    desat = next(m for m in sim.mechs if m.spec.kind == "desat")
    sim._handle(.001, x, "desat_off", (0, "lower", desat))
    outage = FaultSpec("resource_loss", .0012, {"resource": "GATE_LOWER", "duration_s": .0001})
    sim.apply_fault(.0012, x, outage)
    sim.clear_fault(.0013, x, outage)
    assert [h.lower_gate for h in sim.plant.health] == [False, True, True]


def test_charge_acceptance_reverts_to_the_tightest_live_limit():
    setup, _, _ = build_setup(api.fault_product(), scenario([]))
    sim = _Sim(setup)
    x, _ = sim.initial_state()
    a = FaultSpec("charge_acceptance_loss", .0001, {"limit_A": 10, "duration_s": .001})
    b = FaultSpec("charge_acceptance_loss", .0006, {"limit_A": 30, "duration_s": .001})
    baseline = sim.bms_limit
    sim.apply_fault(.0001, x, a)
    sim.apply_fault(.0006, x, b)
    assert sim.bms_limit == 10
    sim.clear_fault(.0011, x, a)
    assert sim.bms_limit == 30
    sim.clear_fault(.0016, x, b)
    assert sim.bms_limit == baseline


def test_repeated_message_loss_cannot_admit_a_message_sent_inside_the_first_outage():
    drops = [fault("torque_command", .1, .7, mode="loss"), fault("torque_command", .4, .7, mode="loss")]
    sc = scenario(drops, overrides={"control.command_period_ms": .1, "control.command_latency_ms": 0},
                  protection=False, request={"kind": "step", "T0_Nm": 10, "T1_Nm": 70, "t0_ms": .25})
    del sc["torque_Nm"]
    tr = api.fault_sim(sc)["trace"]
    assert [at(tr, t, "T_cmd") for t in (.5, .9, 1.2)] == pytest.approx([10, 10, 70])


def test_resolver_los_timer_tracks_continuous_loss_across_two_physical_causes():
    failures = [fault("resource_loss", .1, .4, resource="RDC"),
                fault("sensor", .4, .7, target="RES", mode="lost")]
    sc = scenario(failures, protection=False, overrides={"sensors.RES.los_detect_ms": .5})
    run = api.fault_sim(sc)
    detection, = [e for e in run["events"] if e["kind"] == "detection" and e["source"] == "SM-LOS"]
    assert detection["t"] == pytest.approx(.0006)
