"""Customer-port service is judged from the measured model trajectory and observed event, with time bracketing."""
import copy
import math

import numpy as np
import pytest

from traction_workbench import api
from traction_workbench.errors import InputValidationError
from traction_workbench.extensions.faultsim.study import scenario_digest
from traction_workbench.project import builtin_project
from traction_workbench.studies.output_service import evaluate, example
from traction_workbench.studies.sensor_pulse import substitute_opening
from traction_workbench.studies.workbook import Study

SC = {"speed_rpm": 2000., "torque_Nm": 20., "horizon_ms": 4., "h_max_us": 5.,
      "faults": [{"kind": "battery_disconnect", "t_ms": 1.1}]}


@pytest.fixture(scope="module")
def project():
    return builtin_project()


@pytest.fixture(scope="module")
def opening(project):
    return api.fault_sim(SC, project)


def pulse_request(offset):
    return {"scenario": substitute_opening(SC, offset, .35, -1.), "pulse_monitor": "SM-OVSW",
            "output_service": {**example("sensor_pulse", target_Nm=20.), "observe_ms": 2.,
                               "tolerance_Nm": 8., "max_interruption_ms": .5}}


def opening_contract(**opts):
    return {**example(), "deadline_ms": .4, "hold_ms": .3, "max_sample_gap_ms": .1001,
            "safe_band_Nm": [-1., 1.], **opts}


def samples(native, values, *, step=.1):
    """Analytic timing test double retaining an independent real event, with exactly one known slot per sample."""
    t0 = SC["faults"][0]["t_ms"] * .001
    clock = np.r_[t0-step*.001, t0 + np.arange(len(values))*step*.001]
    trace = {"t": clock.tolist(), "T_shaft": [7.,*values], "T_cmd": [0.]*len(clock),
             "T_em": [0.]*len(clock), "T_request": [0.]*len(clock)}
    return {**native, "trace": trace}


@pytest.mark.parametrize(("c", "torque", "expect"), [
    (opening_contract(), [8, 8, 8, 0, 0, 0, 0, 0, 0], "PASS"),
    (opening_contract(), [8, 8, 8, 8, 8, 8, 8, 8, 8], "FAIL"),
    # Entry is only known to lie between .3 and .4 ms; the contract asks for .35 ms.
    (opening_contract(deadline_ms=.35), [8, 8, 8, 8, 0, 0, 0, 0, 0], "UNKNOWN"),
    # Zero is an inclusive deadline with a required positive hold.
    (opening_contract(deadline_ms=0), [0, 0, 0, 0, 0, 0], "PASS"),
    (opening_contract(deadline_ms=0), [8, 0, 0, 0, 0, 0], "FAIL"),
    (opening_contract(deadline_ms=0,hold_ms=0), [0, 9, 9], "PASS"),
    (opening_contract(deadline_ms=0,hold_ms=0), [9, 0, 0], "FAIL"),
    (opening_contract(deadline_ms=.15,hold_ms=.01), [8, 8, 8, 8], "UNKNOWN"),
])
def test_interval_inference_and_zero_deadline(project, opening, c, torque, expect):
    r = evaluate(samples(opening,torque), c, project)
    assert r["status"] == expect, r
    assert r["trace"]["delivered_torque_Nm"][0] == torque[0]
    assert r["evidence"]["torque_channel"] == "T_shaft (N·m)"


def test_real_command_state_and_observability_do_not_substitute_for_delivered_torque(project, opening):
    c = opening_contract(safe_band_Nm=[0,100],deadline_ms=0.,hold_ms=.2)
    assert evaluate(opening,c,project)["status"] == "PASS"
    assert evaluate(opening,{**c,"safe_band_Nm":[-1.,1.]},project)["status"] == "FAIL"
    missing_input = dict(opening["trace"])
    del missing_input["T_shaft"]
    rejected = [
        {**opening, "trace":missing_input},
        {**opening, "trace_units":{"t":"ms","T_shaft":"N·m"}},
        {**opening, "trace_units":{"T_shaft":"kN·m"}},
        {**opening, "scenario":{"faults":SC["faults"]}, "events":[]},
        {**opening, "events":[{**e,"text":"contactor commanded open but it is welded"} if e["kind"] == "plant"
                              else e for e in opening["events"]]},
        {**opening, "events":[{**e,"contactor_closed":True} if e["kind"] == "plant" and e["source"] == "contactor"
                              else e for e in opening["events"]]},
        {**opening, "trace":{**opening["trace"], "T_shaft":[True]*len(opening["trace"]["t"])}},
        {**opening, "trace":{**opening["trace"], "t":list(reversed(opening["trace"]["t"]))}},
        {**opening, "status":"stopped_out_of_model", "events":[*opening["events"],
                    {"t": .0013, "kind":"out_of_model", "source":"plant"}]},
    ]
    assert all(evaluate(r,c,project)["status"]=="UNKNOWN" for r in rejected)
    # An unrelated out-of-domain event after the customer's full observation window preserves the earlier evidence.
    later = {**opening, "status":"stopped_out_of_model", "events":[*opening["events"],
             {"t":.003, "kind":"out_of_model", "source":"plant"}]}
    assert evaluate(later,c,project)["status"] == "PASS"
    for c2 in ({**c,"hold_ms":10.}, {**c,"max_sample_gap_ms":.001}):
        assert evaluate(opening,c2,project)["status"] == "UNKNOWN"


@pytest.mark.parametrize(("rpm","shaft"),[(3000.,50.),(3000.,-50.),(-3000.,-50.),(-3000.,50.)])
def test_conditional_gearbox_projection_uses_signed_power_and_both_directions(project, opening, rpm, shaft):
    data = project.reducer()
    w = rpm*math.pi/30
    c0,c1,c2 = data["drag_coeffs"]
    drag = (c0+c1*abs(w)+c2*w*w)*abs(w)
    through = w*shaft-drag
    out_W = data["eta_forward"]*through if through>=0 else through/data["eta_reverse"]
    reference = out_W/(w/data["ratio"])
    r = samples(opening,[shaft]*9)
    r["trace"]["speed_rpm"] = [rpm]*len(r["trace"]["t"])
    c = opening_contract(port=data["output_boundary"],oil_temp_C=65.,
                         safe_band_Nm=[reference-.1,reference+.1],deadline_ms=0.)
    v = evaluate(r,c,project)
    assert v["status"] == "PASS"
    assert v["trace"]["delivered_torque_Nm"] == pytest.approx([reference]*len(v["trace"]["delivered_torque_Nm"]))
    assert "준정적" in v["evidence"]["qualification"]
    for change in ({"port":"wheel_ground"},{"oil_temp_C":500.}):
        assert evaluate(r,{**c,**change},project)["status"]=="UNKNOWN"
    r["trace"]["speed_rpm"] = [0.]*len(r["trace"]["t"])
    assert evaluate(r,c,project)["status"] == "UNKNOWN"


def test_nuisance_controls_use_sensor_target_actual_bus_and_saved_physical_output(project,tmp_path):
    study=Study(project)
    control=pulse_request(0.)
    study.set_task("protection", control)
    a=study.run("protection")
    first=a["result"]["output_service"]
    assert first["status"] == "PASS" and first["evidence"]["longest_interruption_bounds_ms"][1]<.006
    body=pulse_request(170.)
    study.set_task("protection",body)
    run=study.run("protection")
    observed=run["result"]["output_service"]
    assert observed["status"]=="FAIL" and observed["evidence"]["physical_bridge_changed"]
    assert observed["evidence"]["physical_dc_peak_before_detection_V"] < observed["evidence"]["monitor_threshold_V"]
    lo,hi=observed["evidence"]["longest_interruption_bounds_ms"]
    assert 1.8 < lo < hi < 1.9
    path=tmp_path/"output.twb-study.json"
    study.save(path)
    reopened=Study.load(path)
    history=reopened.latest("protection")
    assert evaluate(history,body["output_service"],project) == observed
    assert reopened.replay(history["id"])==history
    threshold=(lo+hi)/2
    assert evaluate(history,{**body["output_service"],"max_interruption_ms":threshold},project)["status"]=="UNKNOWN"
    assert evaluate(history,{**body["output_service"],"observe_ms":.2},project)["status"]=="UNKNOWN"
    assert evaluate(history,{**body["output_service"],"target_Nm":1000},project)["status"]=="UNKNOWN"
    defective=copy.deepcopy(history["result"])
    defective["trace"]["v_dc"]=[850.]*len(defective["trace"]["t"])
    assert evaluate(defective,body["output_service"],project)["status"]=="UNKNOWN"
    native=history["result"]
    for edit in ({"scenario":None},{"scenario":{**native["scenario"],"overrides":{"mechanisms.SM-OVSW.params.threshold_V":999}}},
                 {"events":[{**e,"fault":"missing"} if e["kind"]=="fault" and e["source"]=="sensor" else e for e in native["events"]]}):
        assert evaluate({**native,**edit},body["output_service"],project)["status"]=="UNKNOWN"
    defective["trace"]["v_dc"]=history["result"]["trace"]["v_dc"]
    defective["events"]=[e for e in defective["events"] if e["kind"]!="fault_cleared"]
    assert evaluate(defective,body["output_service"],project)["status"]=="UNKNOWN"


def test_torque_claims_must_use_typed_limits_and_exact_source(project,opening):
    for c in (opening_contract(deadline_ms=True), opening_contract(safe_band_Nm=[0,float("nan")]),
              opening_contract(deadline_s=.2), opening_contract(hold_ms=-1), opening_contract(max_sample_gap_ms=0)):
        with pytest.raises(InputValidationError):
            evaluate(opening,c,project)
    # A different physical source cannot silently be used to turn a saved motor trace into a new gearbox product.
    p=project.with_section("driveline",project.data("driveline"),{"source":"another evidence revision"})
    assert evaluate(opening,opening_contract(),p)["status"]=="UNKNOWN"


def test_reversing_through_unmodelled_standstill_and_changing_driver_demand_are_not_nuisance_evidence(project,opening):
    r=samples(opening,[5.]*8)
    r["trace"]["speed_rpm"]=[1000.]*3+[-1000.]*(len(r["trace"]["t"])-3)
    c=opening_contract(port=project.reducer()["output_boundary"],oil_temp_C=65.,safe_band_Nm=[-10000.,10000.])
    assert evaluate(r,c,project)["status"]=="UNKNOWN"
    body=pulse_request(170.)
    r=api.fault_sim(body["scenario"],project)
    r["trace"]["T_request"]=np.where(np.asarray(r["trace"]["t"])<.0015,20.,0.)
    assert evaluate(r,body["output_service"],project)["status"]=="UNKNOWN"
    with pytest.raises(InputValidationError):
        evaluate(opening, opening_contract(safe_band_Nm="12"),project)


def test_actual_opening_torque_settles_later_than_protection_commands(project):
    scenario={"speed_rpm":12000.,"torque_Nm":-80.,"horizon_ms":22.,"h_max_us":10.,
              "faults":[{"kind":"battery_disconnect","t_ms":10.}]}
    raw=api.fault_sim(scenario,project)
    c=opening_contract(safe_band_Nm=[-200.,100.],hold_ms=1.,deadline_ms=1.)
    tight=evaluate(raw,c,project)
    sufficient=evaluate(raw,{**c,"deadline_ms":10.},project)
    act=next(e["t"] for e in raw["events"] if e["kind"]=="actuation")
    assert act-.010<.001 and tight["status"]=="FAIL"
    lo,hi=sufficient["evidence"]["entry_bounds_ms"]
    assert sufficient["status"]=="PASS" and 7.5<lo<=hi<8.5
    assert sufficient["evidence"]["hold_observed_ms"]>=1.


def test_unknown_lumped_inertia_during_acceleration_does_not_certify_external_delivered_torque(project,opening):
    r=samples(opening,[20.]*8)
    r["scenario"]={**r["scenario"],"J_kgm2":.08}
    r["scenario_digest"]=scenario_digest(r["scenario"])
    r["trace"]["speed_rpm"]=np.linspace(2000.,2001.,len(r["trace"]["t"]))
    assert evaluate(r,opening_contract(safe_band_Nm=[-1000.,1000.]),project)["status"]=="UNKNOWN"
