"""Transfer a computed customer case into its next engineering decision and retain the source run."""
from __future__ import annotations

import copy

from ..errors import InputValidationError
from .workbook import Study


def current(study, kind):
    run = study.latest(kind)
    if not run or study.impact(run):
        raise InputValidationError("현재 조건에서 먼저 계산한 뒤 근거를 연결하세요.", field=kind)
    return run


def inverse_from_offer(study, catalog):
    source = current(study, "offer")
    offer = {k: copy.deepcopy(v) for k, v in source["task"]["input"].items() if k != "commercial"}
    if offer["boundary"] != "e_axle":
        raise InputValidationError("PE 부품 역설계에는 감속기 출력축(e_axle) RFQ가 필요합니다.", field="boundary")
    study.set_task("inverse_design", {"offer": offer, "catalog": copy.deepcopy(catalog)},
                   sources={"offer": source["id"]}, basis=offer["rfq_id"])


def fork_inverse_candidate(study, candidate):
    return build_inverse_candidate(current(study, "inverse_design"), study.project, candidate)


def build_inverse_candidate(run, source_project, candidate):
    from .inverse_design import configuration, selected_catalog
    offer, project = configuration(run["task"]["input"], source_project, candidate)
    child = Study(project)
    basis = f"{run['result']['rfq_id']} · {candidate} · {run['id']}"
    child.set_task("offer", offer, basis=basis)
    rfq_run = child.run("offer")
    child.set_task("inverse_design", {"offer": copy.deepcopy(offer), "catalog": selected_catalog(run["task"]["input"], candidate)},
                   sources={"offer": rfq_run["id"]}, basis=basis)
    return child


def peak_from_system(study, candidate, point):
    from .peak_evidence import from_system_run
    run = current(study, "system")
    body = from_system_run(run, candidate, point)
    study.set_task("peak_evidence", body, sources={"system": run["id"]}, basis=f"{candidate} · {point}")


def campaign_from_run(study, source_kind, candidates, corner=None):
    from . import decision_campaign
    run = current(study, source_kind)
    if source_kind == "bus_energy":
        body = decision_campaign.from_bus_run(run, candidates, corner)
    elif source_kind == "system":
        body = decision_campaign.from_system(run, candidates)
    else:
        raise InputValidationError("시스템 후보 또는 공통 DC 링크 시험을 먼저 선택하세요.")
    study.set_task("decision_campaign", body, sources={source_kind: run["id"]}, basis=" / ".join(candidates))


def apply_service(study, contract):
    task = study.tasks.get("protection")
    if not task or not task["input"].get("scenario"):
        raise InputValidationError("출력축 요구를 검사할 고장 시나리오를 먼저 선택하세요.")
    body = dict(task["input"], output_service=copy.deepcopy(contract))
    study.set_task("protection", body, task["question"], task.get("sources"), task.get("basis"))


def update_campaign(study, batch):
    from .decision_campaign import attach
    source = current(study, "decision_campaign")
    task = source["task"]
    body = attach(task["input"], batch, study.project)
    study.set_task("decision_campaign", body, task["question"], task.get("sources"), task.get("basis"))


def service_draft(study, *, candidate=None, point=None, mode=None):
    """Pre-fill the RFQ delivery port, torque and oil temperature. Timing limits remain explicit engineering inputs."""
    from .output_service import example
    if candidate is None:
        body = study.tasks.get("protection", {}).get("input", {})
        if "output_service" in body:
            return copy.deepcopy(body["output_service"])
        if not body.get("scenario"):
            raise InputValidationError("먼저 보호 연구의 고장 시나리오를 선택하세요.")
        contract = example(mode or ("sensor_pulse" if "pulse_monitor" in body else "opening"))
        if contract["mode"] == "sensor_pulse":
            contract["target_Nm"] = None
        return contract
    run = current(study, "system")
    offer = run["task"]["input"]["offer"]
    line = next((r for r in offer["lines"] if r["id"] == point), None)
    if line is None or offer["boundary"] not in ("e_axle", "drive_unit"):
        raise InputValidationError("모터축 또는 감속기 출력축 RFQ 운전점을 선택하세요.")
    port = line.get("output_port")
    torque = line.get("output_torque_Nm") if offer["boundary"] == "e_axle" else line.get("shaft_torque_Nm")
    if not port or torque is None:
        raise InputValidationError("RFQ에 고객 출력 포트와 부호가 있는 토크가 필요합니다.")
    return example(mode or "opening", port=port, target_Nm=torque, oil_temp_C=line.get("oil_temp_C"))
