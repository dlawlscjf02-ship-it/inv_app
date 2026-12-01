"""A regenerative shaft, the inverter branch and the common DC terminal can have three different constraints."""
import math

import pytest

from traction_workbench.project import builtin_project
from traction_workbench.studies.rfq_direction import check_direction, parse_clause
from traction_workbench.studies.supplier_offer import _Line, example_offer, run_offer
from traction_workbench.studies.workbook import Study


def evaluated(body):
    line = run_offer(body, builtin_project())["lines"][0]
    checks = {c["id"]: c for c in line["checks"] if c["id"].startswith("no_regen.")}
    return line, checks


@pytest.mark.parametrize("speed,torque,expected", [
    (1500, -70, "FAIL"), (1500, 70, "PASS"), (-1500, 70, "FAIL"), (-1500, -70, "PASS"),
])
def test_no_regenerative_torque_depends_on_speed_and_torque(speed, torque, expected):
    body = example_offer("drive_unit")
    body["lines"][0].update(text="No regenerative torque at the motor shaft.",
                            shaft_speed_rpm=speed, shaft_torque_Nm=torque)
    line, checks = evaluated(body)
    clause = checks["no_regen.motor_shaft"]
    assert clause["status"] == line["verdict"] == expected
    assert clause["actual"] == pytest.approx([speed * torque * math.tau / 60] * 2)


def test_integrated_dc_port_retains_the_auxiliary_load_and_the_original_request(tmp_path):
    body = example_offer("integrated")
    raw = body["lines"][0]
    raw["traction"].update(output_speed_rpm=250, output_torque_Nm=-50)
    raw["text"] = "공유 DC 단자 회생 금지."
    study = Study(builtin_project())
    study.set_task("offer", body)
    shared = study.run("offer")
    raw["text"] += " 인버터 DC 단자 회생 금지. 감속기 출력축 회생 토크 금지."
    study.set_task("offer", body)
    all_ports = study.run("offer")
    file = tmp_path / "supplier.twb-study.json"
    study.save(file)
    again = Study.load(file)
    assert shared["result"]["verdict"] == "PASS"
    assert all_ports["result"]["verdict"] == "FAIL"
    line = all_ports["result"]["lines"][0]
    checks = {c["id"]: c for c in line["checks"] if c["id"].startswith("no_regen.")}
    inverter = checks["no_regen.dc_terminal"]
    common = checks["no_regen.shared_dc"]
    assert inverter["status"] == "FAIL" and inverter["actual"][1] < 0
    assert common["status"] == "PASS" and common["actual"][0] > 0
    assert common["actual"][0] - inverter["actual"][0] == pytest.approx(1400 / .92)
    assert checks["no_regen.output_shaft"]["actual"] == pytest.approx([250 * -50 * math.tau / 60] * 2)
    assert again.impact(shared) and not again.impact(all_ports)
    assert again.replay(all_ports["id"])["id"] == all_ports["id"]


def test_other_ports_and_qualified_prohibitions_require_their_own_evidence():
    body = example_offer("drive_unit")
    body["lines"][0].update(text="공유 DC 단자 회생 금지.", shaft_speed_rpm=1500, shaft_torque_Nm=-70)
    line, checks = evaluated(body)
    assert line["verdict"] == checks["no_regen.shared_dc"]["status"] == "UNKNOWN"
    assert checks["no_regen.shared_dc"]["actual"] is None
    assert parse_clause("인버터 DC 단자 회생 금지, 단 고장 시 제외") is None
    assert parse_clause("No regenerative torque at the motor shaft above 1500 rpm") is None


@pytest.mark.parametrize("bounds,ac,scope,status", [
    ((-1., 1.), -3., "static", "UNKNOWN"), ((0., 0.), 0., "static", "PASS"),
    ((3., 4.), -2., "duration", "UNKNOWN"), ((3., 4.), 1., "duration", "PASS"),
    ((-5., -3.), -6., "duration", "FAIL"),
])
def test_zero_crossing_and_hold_do_not_extend_a_single_dc_observation(bounds, ac, scope, status):
    row = _Line({"text": "인버터 DC 단자 회생 금지.", "scope": scope},
                metrics={"dc_power_min_W": bounds[0], "dc_power_max_W": bounds[1], "ac_power_W": ac})
    check_direction(row, "inverter")
    assert row.checks[0]["status"] == status
