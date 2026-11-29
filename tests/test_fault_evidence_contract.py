"""Safety evidence regression: the three supplied synthetic traces, their controls, and adjacent paths."""

from copy import deepcopy
from types import SimpleNamespace

import numpy as np
import pytest

from traction_workbench import api
from traction_workbench.errors import InputValidationError
from traction_workbench.extensions.faultsim import campaign
from traction_workbench.extensions.faultsim.engine import RequestProfile
from traction_workbench.extensions.faultsim.report import criterion_text
from traction_workbench.extensions.faultsim.safety import Evaluator, requirements_from_dict


BOUND = {"type": "bound", "quantity": "v_dc", "max": 400.0}
SAFE = {"type": "safe_state", "origin": "fault", "hold_ms": 0,
        "conditions": [{"quantity": "bridge_in", "values": ["six_switch_off"]}]}
FAULT = {"kind": "control_task_stop", "t_s": 0.0, "params": {}}


def fixture(criterion, *, voltage=500.0, trace=None, faults=None, events=(), status="completed", allocation=()):
    reqs = requirements_from_dict({
        "safety_goals": [{"id": "SG-1"}],
        "fsr": [{"id": "FSR-1", "sg": ["SG-1"], "mechanisms": allocation}],
        "tsr": [{"id": "TSR-1", "fsr": "FSR-1", "criterion": deepcopy(criterion)}]})
    t = {"t": [0, .001, .002], "v_dc": [voltage] * 3, "bridge": [0, 3, 3], "T_shaft": [0, 0, 0]}
    t.update(trace or {})
    result = SimpleNamespace(trace=t, status=status, stop_reason="", events=events,
                             setup_echo={"faults": [FAULT] if faults is None else faults})
    setup = SimpleNamespace(speed_rpm=1000.0, horizon_s=.002, h_max_s=.001, theta0=0, pwm_model="averaged",
                            request=RequestProfile("constant", 0.0), dc=SimpleNamespace(V_oc=500.0))
    return Evaluator(result, reqs, setup), reqs.tsrs[0]


def judge(criterion, **kw):
    ev, tsr = fixture(criterion, **kw)
    return ev.eval_tsr(tsr)


@pytest.mark.parametrize("voltage,expected", [(300, "PASS"), (400, "PASS"), (500, "FAIL")])
def test_supplied_voltage_controls(voltage, expected):
    out = judge(BOUND, voltage=voltage)
    assert out["verdict"] == expected
    assert out["evidence"]["extremes"][0]["value"] == voltage


@pytest.mark.parametrize("criterion", [BOUND, {"type": "torque_window", "abs_Nm": 5}])
def test_unsampled_interval_has_no_positive_evidence(criterion):
    out = judge({**criterion, "start_ms": .2, "end_ms": .3})
    assert (out["verdict"], out["reason"]) == ("UNKNOWN", "WINDOW_NOT_OBSERVED")


@pytest.mark.parametrize("criterion", [
    {**BOUND, "max": np.nan}, {**BOUND, "min": -np.inf}, {**BOUND, "min": 401},
    {**BOUND, "min": True}, {**BOUND, "start_ms": 2, "end_ms": 1},
    {**SAFE, "within_ms": np.nan}, {**SAFE, "hold_ms": True}, {**SAFE, "conditions": []},
    {**SAFE, "conditions": [{"quantity": "torque_abs"}]},
    {**SAFE, "conditions": [{"quantity": "v_dc", "max": np.nan}]},
    {**SAFE, "conditions": [{"quantity": "bridge_in", "values": []}]},
    {**SAFE, "conditions": [{"quantity": "bridge_in", "values": ["typo"]}]}])
def test_invalid_requirement_refused_before_looking_at_trajectory(criterion):
    with pytest.raises(InputValidationError):
        fixture(criterion)


@pytest.mark.parametrize("deadline,expected", [(2.0, "PASS"), (1.000001, "PASS"), (1, "PASS"),
                                               (.999999, "FAIL"), (.5, "FAIL"), (0, "FAIL")])
def test_safe_state_reached_at_one_ms(deadline, expected):
    out = judge({**SAFE, "within_ms": deadline})
    assert out["verdict"] == expected
    assert out["evidence"]["within_s"] == deadline * .001
    assert out["evidence"]["t_safe_s"] == .001


def test_immediate_success_no_deadline_and_incomplete_hold_are_distinct():
    instant = judge({**SAFE, "within_ms": 0}, trace={"bridge": [3, 3, 3]})
    assert instant["verdict"] == "PASS" and instant["evidence"]["t_safe_s"] == 0
    out = judge(SAFE)
    assert out["verdict"] == "PASS" and out["evidence"]["within_s"] is None
    assert "no deadline" in criterion_text(out["criterion"])
    assert judge({**SAFE, "within_ms": 1, "hold_ms": 1})["verdict"] == "PASS"
    out = judge({**SAFE, "within_ms": 1, "hold_ms": 2})
    assert (out["verdict"], out["reason"]) == ("UNKNOWN", "HOLD_NOT_OBSERVED")


def test_realized_bridge_and_shaft_conditions_separate_from_command():
    out = judge({**SAFE, "within_ms": 1}, trace={"bridge": [3]*3, "bridge_actual": [-1]*3})
    assert out["verdict"] == "FAIL"
    out = judge({**SAFE, "within_ms": 1}, trace={"bridge": [3]*3, "leg_cmds": [["off"]*3]*3})
    assert out["verdict"] == "UNKNOWN"  # old simulation trace records the command only
    phys = {"quantity": "torque_abs", "max": 10}
    out = judge({**SAFE, "within_ms": 1, "conditions": [*SAFE["conditions"], phys]},
                trace={"T_shaft": [60]*3})
    assert out["verdict"] == "FAIL"


def test_missing_origin_and_other_mechanisms_do_not_activate_the_window():
    assert judge({**BOUND, "origin": "fault"}, faults=[])["verdict"] == "NOT_APPLICABLE"
    det = {"kind": "detection", "source": "unrelated", "t": .001}
    assert judge({**BOUND, "origin": "detection"}, events=[det], allocation=["other"])["verdict"] == "NOT_APPLICABLE"
    implicit = dict(SAFE)
    del implicit["origin"]
    assert judge(implicit)["verdict"] == "NOT_APPLICABLE"


@pytest.mark.parametrize("trace", [{"t": []}, {"t": [0,.001,.001]}, {"t":[0,.001,np.nan]},
                                   {"v_dc":[np.nan]*3}, {"v_dc":[300,np.nan,300]}, {"v_dc":[]},
                                   {"t":[0,.002], "v_dc":[300,300]}])
def test_invalid_samples_are_not_proof(trace):
    assert judge(BOUND, trace=trace)["verdict"] == "UNKNOWN"


def test_proven_violation_on_valid_prefix_and_signal_failure_do_not_disappear():
    out = judge(BOUND, trace={"t": [0,.001], "v_dc": [500,500]}, status="stopped_out_of_model")
    assert out["verdict"] == "FAIL"
    out = judge(BOUND, trace={"t": [0,.001], "v_dc": [300,300]}, status="stopped_out_of_model")
    assert out["verdict"] == "UNKNOWN"
    assert judge(BOUND, status="numerical_failure")["verdict"] == "UNKNOWN"
    assert judge({**SAFE, "within_ms": 2}, trace={"bridge": [0,np.nan,0]})["verdict"] == "UNKNOWN"


def test_partial_window_boundary_uses_neighboring_physical_sample():
    # The interpolated voltage at 0.5 ms is 450 V. Looking only at the enclosed samples (300 V) loses the violation.
    out = judge({**BOUND, "start_ms": .5}, trace={"v_dc": [600,300,300]})
    assert out["verdict"] == "FAIL" and out["counter"]["peak"]["value"] == 450


def test_nonphysical_input_and_missing_project_architecture_never_start_a_demo():
    from traction_workbench.project import Project, builtin_project
    p = builtin_project()
    with pytest.raises(InputValidationError):
        api.fault_sim({"Voc_V": 0}, p)
    raw = p.to_dict()
    del raw["sections"]["fault_sim"]
    project = Project.from_dict(raw)
    for compute in (api.fault_sim, api.fault_review, api.fault_independence):
        with pytest.raises(InputValidationError, match="fault_sim"):
            compute({}, project)
    assert api.fault_design({}, project)["from"] == "built-in synthetic example"


def test_grid_and_random_must_have_runs_and_exercised_requirements():
    product = api.fault_product()
    ax = {"path": "speed_rpm", "values": [1000]}
    for n in (0, -1):
        with pytest.raises(InputValidationError):
            campaign.run_campaign(product, {"axes": [ax], "mode": "random", "n_random": n})
    with pytest.raises(InputValidationError):
        campaign.run_campaign(product, {"axes": [{"path":"x", "range":[0,1], "n":1000000000}]})
    base = {"horizon_ms": 1, "overrides": {"requirements.tsr": [], "requirements.fsr": [],
                                             "requirements.safety_goals": []}}
    result = campaign.run_campaign(product, {"axes":[ax], "base": base})
    assert result["scope"]["explored_set"] == "NOT_APPLICABLE"


def test_decisive_observations_survive_an_unrelated_unknown():
    assert judge(BOUND, trace={"v_dc": [np.nan, 500, 300]})["verdict"] == "FAIL"
    assert judge({**SAFE, "within_ms": 1}, trace={"bridge": [np.nan, 3, 3]})["verdict"] == "PASS"
    condition = {"quantity": "torque_abs", "max": 10}
    out = judge({**SAFE, "within_ms": 1, "conditions": [*SAFE["conditions"], condition]},
                trace={"bridge": [0, 0, 0], "T_shaft": [np.nan]*3})
    assert out["verdict"] == "FAIL"


def test_left_limit_sample_at_model_exit_cannot_prove_a_closed_endpoint():
    stop = {"kind": "out_of_model", "source": "plant", "t": .002}
    assert judge(BOUND, voltage=300, events=[stop], status="stopped_out_of_model")["verdict"] == "UNKNOWN"
    assert judge({**BOUND, "end_ms": 1}, voltage=300, events=[stop], status="stopped_out_of_model")["verdict"] == "PASS"
    assert judge(BOUND, voltage=500, events=[stop], status="stopped_out_of_model")["verdict"] == "FAIL"


def test_implemented_requirement_and_unverified_parent_are_separate():
    ev, _ = fixture(BOUND, voltage=300)
    ev.q = requirements_from_dict({"safety_goals": [{"id": "SG"}, {"id": "unallocated"}],
                                   "fsr": [{"id": "F", "sg": ["SG"]}, {"id": "unspecified", "sg": ["SG"]}],
                                   "tsr": [{"id": "T", "fsr": "F", "criterion": BOUND}]})
    result = ev.evaluate()
    assert result["tsr"][0]["verdict"] == "PASS"
    assert {r["id"]: r["verdict"] for r in result["fsr"]} == {"F": "PASS", "unspecified": "UNKNOWN"}
    assert all(g["inverter_evidence"] == "UNKNOWN" for g in result["sg"])


def test_real_short_circuit_defeats_the_commanded_six_switch_off_state():
    result = api.fault_sim({"example": "sw_short", "horizon_ms": 16, "reaction_override": "six_switch_off",
                            "overrides": {"requirements.tsr.TSR-03.criterion": {**SAFE, "within_ms": 4}}})
    cmd, effective = (np.asarray(result["trace"][k]) for k in ("bridge", "bridge_actual"))
    assert np.any((cmd == 3) & (effective == -1))
    assert result["verdicts"]["TSR-03"] == "FAIL"
    judged = next(t for t in result["evaluation"]["tsr"] if t["id"] == "TSR-03")
    event = next(e for e in result["events"] if e["kind"] == "fault" and e["source"] == "switch_short")
    assert judged["evidence"]["origin_s"] == event["t"]


def test_protection_candidates_override_both_protection_fields_of_a_loaded_scenario():
    result = api.fault_compare({"example": "ov_regen", "protection": False, "reaction_override": "six_switch_off",
                                "candidates": ["policy", "six_switch_off"]})
    policy, forced = result["rows"]
    assert result["passing_candidates"] == ["policy"]
    assert policy["metrics"]["v_dc_max_V"] < 850 < forced["metrics"]["v_dc_max_V"]
    assert "TSR-06" in forced["failing"]


def test_targeted_transition_can_be_masked_by_another_failed_requirement(monkeypatch):
    def simulate(product, sc):
        verdicts = {"T": "PASS" if sc["speed_rpm"] < 1 else "FAIL", "other": "FAIL"}
        return {"verdicts": verdicts, "metrics": {}, "status": "completed", "stop_reason": None}
    monkeypatch.setattr(campaign, "run_one", simulate)
    result = campaign.run_campaign(api.fault_product(), {
        "axes": [{"path": "speed_rpm", "values": [0, 2]}], "requirements": ["T"],
        "boundary_refinements": 3, "max_runs": 3})
    assert result["scope"]["runs_executed"] == 3
    assert [r["overall"] for r in result["runs"]] == ["FAIL", "FAIL"]
    [boundary] = result["boundaries"]
    assert (boundary["requirement"], boundary["between"]) == ("T", [0, 1])
    assert (result["coverage"]["T"]["pass"], result["coverage"]["T"]["fail"]) == (1, 2)


@pytest.mark.parametrize("outcome", [None, "UNKNOWN", "FAIL", "PASS", "NOT_APPLICABLE"])
def test_deletion_proof_distinguishes_budget_exhaustion_and_unresolved_trials(outcome):
    start = {"index": 0, "scenario": {"faults": [FAULT]}, "verdicts": {"T": "FAIL"}}
    def trial(sc, point, stage):
        return None if outcome is None else {"index": 1, "scenario": sc, "verdicts": {"T": outcome}}
    witness, proof = campaign._reduce_faults(start, "T", trial)
    assert proof["single_deletion_minimal"] is (outcome in ("PASS", "NOT_APPLICABLE", "FAIL"))
    assert proof["finished"] is (outcome is not None)
    assert witness["index"] == (1 if outcome == "FAIL" else 0)


def test_legacy_dirty_code_is_not_reported_identical_from_its_short_sha():
    now = {"version": "v", "dirty": True, "commit": "abcdef0123456", "source_sha256": "edited"}
    old = {"version": "v", "dirty": True, "commit": "abcdef0"}
    assert campaign.code_comparison(old, now) is None
    assert campaign.code_comparison({**old, "source_sha256": "older edits"}, now) is True
    assert campaign.code_comparison({**old, "source_sha256": "edited"}, now) is False
