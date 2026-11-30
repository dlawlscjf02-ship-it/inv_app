"""Cross-check the static fault timing budget against events on the plant's actual ADC and monitor clocks."""

import copy
from fractions import Fraction
from itertools import product

import pytest

from traction_workbench import api
from traction_workbench.extensions.faultsim.configure import FAULT_SIM_EXAMPLE
from traction_workbench.extensions.faultsim.review import _adc_to_monitor, review_section
from traction_workbench.insight.fault import safety_case_insight
from traction_workbench.project import Project, builtin_project


def budget(review, mechanism="SM-OVSW"):
    row = next(r for r in review["latency"] if r["mechanism"] == mechanism)
    finding = next(f for f in review["findings"] if f["element"] == row["fsr"] + "/" + mechanism
                   and f["check"] == "detection latency vs FDTI budget")
    return row, finding["status"]


def measured_delay_ms(at_ms, overrides):
    transient = api.fault_sim({"speed_rpm": 2000, "torque_Nm": 20, "horizon_ms": 3, "h_max_us": 5,
                               "faults": [{"kind": "sensor", "t_ms": at_ms,
                                           "params": {"target": "vdc_monitor", "mode": "offset", "value": 300}}],
                               "overrides": overrides})
    event = next(e for e in transient["events"] if e["kind"] == "detection" and e["source"] == "SM-OVSW")
    return event["t"] * 1000 - at_ms


def test_monitor_phase_can_decide_if_the_same_detection_budget_is_met():
    ov = {"mechanisms.SM-OVSW.params.debounce_ms": .425, "requirements.fsr.FSR-02.fdti_budget_ms": .415}
    timing, decision = budget(api.fault_review({"overrides": ov}))
    assert decision == "WARNING"
    assert (timing["detection_min_s"], timing["detection_s"]) == pytest.approx((.0004, .0005))
    # One microsecond before the ADC clock vs one microsecond after. Five consecutive high samples trip the task.
    assert measured_delay_ms(1.099, ov) == pytest.approx(.401)
    assert measured_delay_ms(1.101, ov) == pytest.approx(.499)
    for deadline, status in ((.399, "INCONSISTENT"), (.499, "WARNING"), (.500, "OK")):
        ov["requirements.fsr.FSR-02.fdti_budget_ms"] = deadline
        assert budget(api.fault_review({"overrides": ov}))[1] == status
    report = api.fault_report({"overrides": ov})
    assert "5 consecutive monitor activations" in report and "0.4 ms" in report and "0.5 ms" in report


def test_conversion_and_monitor_clocks_are_both_used_at_nonzero_phase():
    ov = {"mechanisms.SM-OVSW.period_ms": .15, "mechanisms.SM-OVSW.phase": .25,
          "mechanisms.SM-OVSW.params.debounce_ms": .2}
    row, _ = budget(api.fault_review({"overrides": ov}))
    assert (row["detection_min_s"], row["detection_s"]) == pytest.approx((.0001875, .0003875))
    delays = [measured_delay_ms(at + delta, ov) for at, delta in product((1., 1.1, 1.2), (-.001, .001))]
    assert min(delays) == pytest.approx(.1885) and max(delays) == pytest.approx(.3865)


@pytest.mark.parametrize(("adc_us", "task_us", "phase"), [(50,100,0),(170,70,.5),(100,80,.75),(100,100,.25)])
def test_clock_bounds_against_independent_enumeration(adc_us, task_us, phase):
    # Inspect all offsets in multiple complete cycles, with offset immediately before/after each ADC edge.
    delays = []
    first_monitor = phase * task_us
    edges = [first_monitor + n * task_us for n in range(800)]
    for n in range(1, 70):
        for side in (-1, 1):
            step = n * adc_us + side * .001
            available = (n + (side == 1)) * adc_us
            delays.append(next(e for e in edges if e >= available) - step)
    lo, hi = _adc_to_monitor(float(Fraction(adc_us, 1000000)), float(Fraction(task_us, 1000000)), phase)
    assert (min(delays) - .001, max(delays) + .001) == pytest.approx((lo * 1e6, hi * 1e6))


def test_standalone_architecture_needs_the_adc_period_to_prove_a_digital_deadline():
    data = copy.deepcopy(FAULT_SIM_EXAMPLE)
    item = next(m for m in data["mechanisms"] if m["id"] == "SM-OVSW")
    item["params"]["debounce_ms"] = 0.
    standalone = review_section(data)
    row, status = budget(standalone)
    assert row["detection_s"] is None and row["detection_min_s"] == 0 and status == "MISSING"
    assert "≥" in safety_case_insight(standalone).html()
    product_doc = builtin_project().to_dict()
    del product_doc["sections"]["controller"]
    row, status = budget(api.fault_review(project=Project.from_dict(product_doc)))
    assert row["detection_s"] is None and status == "MISSING"
    row, status = budget(review_section(data, adc_period_s=.0001))
    assert (row["detection_min_s"],row["detection_s"]) == pytest.approx((0,.0001)) and status == "OK"
    assert "1 consecutive monitor activation" in row["detection_basis"]


def test_analog_comparator_and_converter_los_flag_bypass_digital_transport_delay():
    overrides = {"sensors.VDC_HW.delay_us": 500, "sensors.RES.delay_us": 1000}
    review = api.fault_review({"overrides": overrides})
    hardware, _ = budget(review, "SM-OV")
    assert hardware["detection_s"] == hardware["detection_min_s"] == pytest.approx(.000005)
    flag, _ = budget(review, "SM-LOS")
    assert (flag["detection_min_s"], flag["detection_s"]) == pytest.approx((.001,.0011))


def test_disabled_monitor_supplies_no_detection_claim():
    row, status = budget(api.fault_review({"overrides": {"mechanisms.SM-OVSW.enabled": False}}))
    assert row["detection_min_s"] is None and row["detection_s"] is None and status == "MISSING"
