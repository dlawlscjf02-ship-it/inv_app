"""Command-line entry points for duty comparisons and a team's portable acquisition library."""
from __future__ import annotations

from pathlib import Path

from ..errors import InputValidationError
from ..files import load_json_file
from . import duty_workflow as flow
from .decision_flows import current

OPS = {"envelope", "duty-query", "duty-record", "duty-library", "duty-template", "duty-decision",
       "duty-repair", "duty-plan", "duty-apply", "duty-revalidate", "duty-brief"}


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
    p.add_argument("--csv-header", metavar="CSV", help="also create a blank acquisition CSV with channel names and units")
    command("duty-decision", "show the joint customer decision, source requirements and qualifying specimens")
    p = command("duty-brief", "write a printable offline engineering decision sheet for the latest saved duty result")
    p.add_argument("out")
    p = command("duty-repair", "search authorized design changes across the customer requirements")
    p.add_argument("--policy", required=True, help="JSON with the target design and authorized engineering changes")
    p.add_argument("--combine-cooling-current", action="store_true",
                   help="also test the allowed cooling cards with the current grid on the original RFQ")
    p.add_argument("--out", help="save as a new study")
    p = command("duty-plan", "calculate physical acquisitions and test time under the supplied bench budget")
    p.add_argument("--settings", required=True, help="JSON specifying the budget, setup and overhead, specimens and basis")
    p.add_argument("--out", help="save as a new study")
    p = command("duty-apply", "calculate a derived study from a verified repair, retaining the original RFQ and decisions")
    p.add_argument("option_id")
    p.add_argument("--out", required=True, help="path for a new study")
    p = command("duty-revalidate", "recompute the linked source analyses and customer decision in a new study")
    p.add_argument("--out", required=True, help="new study path, protecting the source and its recorded choices")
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
        body = flow.carry_forward(study, body)
        study.set_task(kind, body, sources={"inverse_design": parent["id"]},
                       basis=f"{parent['result']['rfq_id']} · {args.baseline} / {args.alternative}")
        study.save(path)
        return {"prepared": kind, "source_run": parent["id"], "rfq": body["source_rfq"]}
    task = study.tasks.get(kind)
    if task is None:
        raise InputValidationError("먼저 제품별 운전 가능 영역의 설계와 조건을 준비하세요.")
    body = task["input"]
    if op == "duty-brief":
        from .duty_review import brief_html
        page = brief_html(study)
        with Path(args.out).open("x", encoding="utf-8") as output:
            output.write(page)
        return {"file": args.out, "run_id": study.latest(kind)["id"]}
    if op == "duty-decision":
        # A legacy study is still readable. New decisions are issued by an explicit current-version run.
        run = study.latest(kind)
        if not run:
            raise InputValidationError("고객 요구 전체 판정을 확인하려면 운전 영역을 먼저 계산하세요.")
        return {"file": str(path), "run_id": run["id"], "changed_inputs": study.impact(run),
                "decision": run["result"].get("decision"), "next_action": (run["result"].get("decision") or {}).get(
                    "next_action", "저장한 이전 결과를 확인했습니다. 전체 판정은 현재 버전에서 다시 계산하세요.")}
    if op in ("duty-apply", "duty-revalidate"):
        dest = Path(args.out)
        if path.resolve() == dest.resolve() or dest.exists():
            raise InputValidationError("원본을 보존할 새 연구 파일 경로를 지정하세요.", field="out")
        if op == "duty-revalidate":
            derived = flow.revalidate(study)
            run = derived.latest(kind)
        else:
            derived = flow.fork_repair(study, args.option_id)
            run = derived.run(kind)
        derived.save(dest, create=True)
        return {"file": str(dest), "run_id": run["id"], "parent_run": (study.latest(kind) or {}).get("id"),
                "option_id": getattr(args, "option_id", None), "decision": run["result"]["decision"]}
    if op in ("duty-repair", "duty-plan"):
        key, file = ("repair_policy", args.policy) if op == "duty-repair" else ("test_planning", args.settings)
        body = {**body, key: load_json_file(file)}
        if op == "duty-repair" and args.combine_cooling_current:
            if not isinstance(body[key], dict):
                raise InputValidationError("변경할 설계와 허용 범위가 있는 정책 객체가 필요합니다.", field=key)
            body[key] = {**body[key], "combine_cooling_current": True}
    elif op == "duty-library":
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
        cases.extend(t for t in result.get("test_plan", {}).get("cards", []) if t["id"] == args.case
                     and args.design in t["design_ids"])
        if not row or len(cases) != 1:
            raise InputValidationError("등록된 설계와 고유한 고객 질의 또는 추천 시험 ID를 선택하세요.")
        design = next(d for d in body["designs"] if d["id"] == args.design)
        identity = {"assembly_revision": design.get("revision"), "control_revision": design["control"].get("revision")}
        case = cases[0]
        metadata = duty_evidence.capture_template(row["design_key"], case["condition"], identity=identity, port=case.get("port"))
        if case.get("specimen_id"):
            metadata["unit_id"] = case["specimen_id"]
        csv_path = Path(args.csv_header) if args.csv_header else None
        if csv_path and (csv_path.resolve() == Path(args.out).resolve() or csv_path.exists()):
            raise InputValidationError("CSV 머리글을 저장할 새 경로를 지정하세요.", field="csv_header")
        save_new_json(metadata, args.out)
        if csv_path:
            try:
                with csv_path.open("x", encoding="utf-8", newline="") as handle:
                    handle.write(metadata["samples_csv"])
            except OSError:
                # save_new_json has just created this placeholder. All original user files remain intact.
                Path(args.out).unlink()
                raise
        return {"metadata": args.out, "design": args.design, "case": args.case, "csv_header": args.csv_header}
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
    if op == "duty-repair":
        receipt["repairs"] = result["repairs"]
    if op == "duty-plan":
        receipt["test_plan"] = result["test_plan"]
    return receipt
