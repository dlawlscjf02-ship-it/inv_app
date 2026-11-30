"""A physical DC overvoltage and a spurious sensor excursion ask different design questions."""
import copy
import json

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.extensions.faultsim.labels import fault_text
from traction_workbench.project import builtin_project
from traction_workbench.studies.review import html_report, view
from traction_workbench.studies.sensor_pulse import observe, substitute_opening
from traction_workbench.studies.workbook import Study


SCENARIO = {"speed_rpm": 2000., "torque_Nm": 20., "horizon_ms": 3., "h_max_us": 5.,
            "faults": [{"kind": "battery_disconnect", "t_ms": 1.1}]}


def run_pulse(offset, width, shift, dwell=.3125):
    study = Study(builtin_project())
    scenario = substitute_opening(SCENARIO, offset, width, shift)
    scenario["overrides"] = {"mechanisms.SM-OVSW.params.debounce_ms": dwell}
    study.set_task("protection", {"scenario": scenario, "pulse_monitor": "SM-OVSW"})
    return study, study.run("protection")


@pytest.mark.parametrize("offset,width,shift,dwell,detected", [
    (0., .55, -1., .2, False), (170., .05, -1., .2, False), (170., .25, 1., .2, True),
    (170., .25, -1., .3125, False), (170., .35, -1., .3125, True), (170., .35, 1., .3125, False),
    (170., .55, 1., .425, True),
])
def test_pulse_observes_the_true_terminal_and_the_physical_bridge(offset, width, shift, dwell, detected):
    _, run = run_pulse(offset, width, shift, dwell)
    value = run["result"]["sensor_pulse"]
    assert value["status"] == "OBSERVED" and value["observed_until_ms"] == pytest.approx(3)
    assert value["detected"] is detected and value["bridge_changed"] is detected
    assert value["physical_peak_through_detection_or_end_V"] < 760
    assert not any(e["source"] == "contactor" for e in run["result"]["events"])
    assert value["pre_pulse_rpm"] == pytest.approx(2000)
    if detected:
        assert value["detection_after_start_ms"] <= value["monitor_actuation_after_start_ms"]
        assert value["actual_bridge_after_start_ms"] == pytest.approx(value["monitor_actuation_after_start_ms"])
    else:
        assert value["detection_after_start_ms"] is value["actual_bridge_after_start_ms"] is None


def test_saved_pulse_keeps_events_scope_and_run_identity(tmp_path):
    study, run = run_pulse(170, .35, -1)
    filename = tmp_path / "pulse.twb-study.json"
    study.save(filename)
    opened = Study.load(filename)
    assert opened.replay(run["id"]) == run
    assert "실제 브리지 전환" in view(run)["summary"] and "센서 펄스" in html_report(opened)
    params = {"target": "vdc_monitor", "mode": "offset", "value": 170, "duration_s": .00035}
    assert fault_text("sensor", params) == fault_text("sensor", json.loads(json.dumps(params, sort_keys=True)))
    assert "target=vdc monitor, mode=offset" in fault_text("sensor", params)


def test_incomplete_or_different_physical_experiment_is_unknown():
    _, run = run_pulse(170, .25, -1)
    r = run["result"]
    assert observe({**r, "status": "out_of_model"}, "SM-OVSW")["status"] == "UNKNOWN"
    unc = [e for e in r["events"] if e["kind"] != "fault_cleared"]
    assert observe({**r, "events": unc}, "SM-OVSW")["status"] == "UNKNOWN"
    opened = r["events"] + [{"kind": "plant", "source": "contactor", "t": .002}]
    assert observe({**r, "events": opened}, "SM-OVSW")["status"] == "UNKNOWN"
    assert observe({**r, "trace": {**r["trace"], "bridge_actual": []}}, "SM-OVSW")["status"] == "UNKNOWN"


def test_input_is_bounded_and_the_original_contactor_scenario_survives():
    old = copy.deepcopy(SCENARIO)
    for vals in [(170, 0, 0), (float("nan"), .3, 0), (170, float("inf"), 0), (True, .2, 0),
                 (170, .3, -1100), (170, 2, 0)]:
        with pytest.raises(InputValidationError):
            substitute_opening(SCENARIO, *vals)
    assert SCENARIO == old
    study = Study(builtin_project())
    study.set_task("protection", {"scenario": SCENARIO, "pulse_monitor": "another detector"})
    with pytest.raises(InputValidationError):
        study.run("protection")
