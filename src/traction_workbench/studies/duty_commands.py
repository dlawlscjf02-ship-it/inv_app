"""Command-line entry points for duty comparisons and a team's portable acquisition library."""
from __future__ import annotations

from pathlib import Path

from ..errors import InputValidationError
from ..files import load_json_file
from . import duty_workflow as flow
from .decision_flows import current

OPS = {"envelope", "duty-query", "duty-record", "duty-library", "duty-template"}


def add(command):
    p = command("envelope", "carry two selected catalogue configurations and their signed RFQ into a duty study")
    p.add_argument("baseline")
    p.add_argument("alternative")
    p.add_argument("--alternative-limit-A", dest="limit", type=float, help="alternative control's phase peak current cap")
    p = command("duty-query", "evaluate one exact customer condition and append it to the saved duty study")
    p.add_argument("name")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--profile", help="saved duty profile with its initial state, repeats and recovery")
    group.add_argument("--condition", help="JSON containing all signed setpoints, initial state, load, rest and cycles")
    p.add_argument("--load-s", type=float, help="pulse duration in seconds when using --profile")
    p.add_argument("--out", help="new study file, preserving the previous file")
    p = command("duty-template", "write acquisition metadata for a customer query or a proposed test")
    p.add_argument("design")
    p.add_argument("case", help="customer query or proposed test ID")
    p.add_argument("out")
    p = command("duty-record", "import acquisition metadata and raw sensor CSV and re-evaluate the saved conditions")
    p.add_argument("metadata")
    p.add_argument("csv")
    p.add_argument("--out", help="new study file")
    p = command("duty-library", "save acquisitions into a shared library or attach it and reassess the current RFQ")
    p.add_argument("action", choices=["save", "attach"])
    p.add_argument("library")
    p.add_argument("--out", help="new study file for attach")


def handle(study, path, args):
    from . import duty_evidence
    kind = "duty_envelope"
    op = args.operation
    if op == "envelope":
        parent = current(study, "inverse_design")
        body = flow.from_inverse(parent["task"]["input"], args.baseline, args.alternative, study.project,
                                 alternative_limit_A=args.limit)
        retained = study.tasks.get(kind, {}).get("input")
        if retained:
            body = flow.merge_evidence(body, flow.export_evidence(retained))
        study.set_task(kind, body, sources={"inverse_design": parent["id"]},
                       basis=f"{parent['result']['rfq_id']} · {args.baseline} / {args.alternative}")
        study.save(path)
        return {"prepared": kind, "source_run": parent["id"], "rfq": body["source_rfq"]}
    task = study.tasks.get(kind)
    if task is None:
        raise InputValidationError("먼저 제품별 운전 가능 영역의 설계와 조건을 준비하세요.")
    body = task["input"]
    if op == "duty-library":
        library = Path(args.library).resolve()
        if library == path.resolve() or (args.out and library == Path(args.out).resolve()):
            raise InputValidationError("시험 라이브러리와 연구 파일은 서로 다른 경로를 지정하세요.")
        if args.action == "save":
            if args.out:
                raise InputValidationError("--out은 attach 명령에 사용합니다.")
            result = flow.save_library(body, library)
            return {"library": str(library), "sha256": result["sha256"], "captures": len(result["evidence"]["captures"])}
        body = flow.merge_evidence(body, load_json_file(library))
    elif op == "duty-query":
        if args.condition:
            if args.load_s is not None:
                raise InputValidationError("--condition 파일에 load_s를 명시하세요.")
            condition = load_json_file(args.condition)
        else:
            profile = next((p for p in body["profiles"] if p["id"] == args.profile), None)
            if not profile or args.load_s is None:
                raise InputValidationError("저장한 프로파일과 --load-s 유지시간을 지정하세요.")
            condition = {k: v for k, v in profile.items() if k != "id"}
            condition["load_s"] = args.load_s
        body = flow.with_query(body, args.name, condition)
    elif op == "duty-template":
        from ..mathworks.fault_link import save_new_json
        run = current(study, kind)
        result = run["result"]
        row = next((r for r in result["designs"] if r["id"] == args.design), None)
        cases = [q for q in result["queries"] if q["id"] == args.case]
        cases.extend(t for t in result["next_tests"] if t["id"] == args.case and args.design in t["design_ids"])
        if not row or len(cases) != 1:
            raise InputValidationError("등록된 설계와 고유한 고객 질의 또는 추천 시험 ID를 선택하세요.")
        design = next(d for d in body["designs"] if d["id"] == args.design)
        identity = {"assembly_revision": design.get("revision"), "control_revision": design["control"].get("revision")}
        metadata = duty_evidence.capture_template(row["design_key"], cases[0]["condition"], identity=identity)
        save_new_json(metadata, args.out)
        return {"metadata": args.out, "design": args.design, "case": args.case}
    else:
        metadata = load_json_file(args.metadata)
        imported = duty_evidence.import_capture(body.get("evidence", {"captures": []}), metadata, Path(args.csv).read_bytes())
        body = {**body, "evidence": imported}
    study.set_task(kind, body, task["question"], task.get("sources"), task.get("basis"))
    run = study.run(kind)
    dest = Path(args.out) if args.out else path
    study.save(dest, create=dest.resolve() != path.resolve())
    result = run["result"]
    receipt = {"file": str(dest), "run_id": run["id"], "captures": len(body.get("evidence", {}).get("captures", [])),
               "summary": result["summary"]}
    if op == "duty-query":
        row = next(q for q in result["queries"] if q["id"] == args.name)
        receipt["query"] = {"id": row["id"], "condition": row["condition"], "designs": [
            {"design": p["design_id"], "model": p["status"], "observed": p["evidence"]["observed_status"],
             "physical": p["evidence"]["status"], "limiter": p["limiter"]} for p in row["results"]]}
    return receipt
