"""Command handlers for the portable study file. All numerical paths are shared with the desktop."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from ..errors import InputValidationError
from ..io import load_json_file, write_file
from ..project import builtin_project, load_project
from .review import csv_report, html_report, view
from .workbook import (
    DEPENDENCIES,
    Study,
    apply_correlated_source,
    changed_paths,
    example_input,
    experiment_from_requirement,
    system_from_offer,
)


def add_commands(sub):
    parser = sub.add_parser("study", help="portable engineering studies, design choices and replay")
    actions = parser.add_subparsers(dest="operation", required=True)

    def command(key, description):
        cmd = actions.add_parser(key, help=description)
        cmd.add_argument("file", help="portable .twb-study.json")
        cmd.set_defaults(fn=handle)
        return cmd

    p = command(
        "new",
        "start with the chosen project and optional, explicitly synthetic example inputs",
    )
    p.add_argument(
        "--project",
        help="product project JSON (default is the built-in synthetic project)",
    )
    p.add_argument("--example", action="append", choices=list(DEPENDENCIES), default=[])
    p = command(
        "run",
        "run the saved request or replace it with a supplied input; append the new evidence",
    )
    p.add_argument("kind", choices=list(DEPENDENCIES))
    p.add_argument("--fresh", action="store_true", help="recompute every selected case, including unchanged trajectories")
    p.add_argument("--input", help="analysis request JSON")
    p.add_argument("--question", help="engineering question for this request")
    p.add_argument("--project", help="apply a new product revision and evaluate this request")
    p.add_argument("--out", help="save to a separate study file")
    p = command(
        "show",
        "review current and historical evidence, choices, dependency and change paths",
    )
    p.add_argument("--project", help="compare against another project without changing the file")
    p = command(
        "replay",
        "rerun the archived input/product and compare against the stored observations",
    )
    p.add_argument("run_id", help="full run SHA-256 or an unambiguous prefix")
    p = command("choose", "record a human design decision against a current result")
    p.add_argument("run_id")
    p.add_argument("action", choices=["adopt", "reject", "defer", "withdraw"])
    p.add_argument("target")
    p.add_argument("reason")
    p = command("continue", "use an adopted design as the reference for a new iteration")
    p.add_argument("run_id")
    p.add_argument("target")
    p = command(
        "restore",
        "restore a historical request on the active product; keep the recorded evidence",
    )
    p.add_argument("run_id")
    p = command(
        "link",
        "carry an evaluated requirement or fitted source into a design experiment",
    )
    p.add_argument("source", choices=["requirement", "correlation", "offer"])
    p = command("refine", "add the midpoint of a sampled single-variable PASS/FAIL interval for retesting")
    p.add_argument("index", type=int, help="zero-based index in next_tests")
    command("cover", "add untested regenerative RFQ points to the current fault study")
    p = command("trajectory", "rerun a linked design candidate and save its full fault trajectory")
    p.add_argument("candidate")
    p.add_argument("out")
    p.add_argument("--line", help="customer operating point (required when multiple fault points were requested)")
    p.add_argument("--sensor-pulse", nargs=3, type=float, metavar=("OFFSET_V", "WIDTH_MS", "SHIFT_US"),
                   help="keep the contactor closed and perturb the voltage sensor at the scheduled opening plus SHIFT_US")
    p = command("ask", "answer from the latest current requirement evidence")
    p.add_argument("question")
    p = command("report", "export the records with source and scope")
    p.add_argument("out", help="output .html or .csv")
    p = command("offer", "export the current customer technical RFQ response as standalone HTML")
    p.add_argument("out", help="output .html")


def _id(study, prefix):
    ids = [r["id"] for r in study.runs if r["id"].startswith(prefix)]
    if len(ids) != 1:
        raise InputValidationError("실행 ID가 없거나 여러 기록과 일치합니다.", field="run_id")
    return ids[0]


def _show(obj):
    document = json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2)
    encoding = getattr(sys.stdout, "encoding", None)
    if encoding and encoding.lower().replace("-", "") != "utf8":
        # A redirected Windows console may use a code page that lacks a customer's text.
        try:
            document.encode(encoding)
        except UnicodeEncodeError:
            document = json.dumps(obj, ensure_ascii=True, allow_nan=False, indent=2)
    print(document)


def _replay_differences(kind, before, after):
    """Separate named evidence identities from observations. Keep every other changed field, including error codes."""
    from ..decision import sha256_of

    stamps = {"requirement": ("record.implementation",), "offer": ("implementation",),
              "experiment": ("implementation",), "protection": ("code", "comparison.code")}.get(kind, ())
    def calculated_id(record):
        digest = sha256_of({"input_sha256": record["input_sha256"], "implementation": record["implementation"]})
        return f"DR-{record['requirement']['req_id']}-{digest[:12]}"

    def linked_ids(result):
        record = result.get("record")
        if not record:
            return set()
        expected = calculated_id(record)
        return {f"{field}.record_id" for field in ("record", "row", "explanation")
                if (result.get(field) or {}).get("record_id") == expected}

    identity_fields = linked_ids(before) & linked_ids(after) if kind == "requirement" else set()
    if kind == "offer":
        for i, (old_line, new_line) in enumerate(zip(before["lines"], after["lines"])):
            records = [(line.get("evidence") or {}).get("drive_record") for line in (old_line, new_line)]
            if all(records):
                prefix = f"lines[{i}].evidence.drive_record"
                stamps += (prefix + ".implementation",)
                if all(record["record_id"] == calculated_id(record) for record in records):
                    identity_fields.add(prefix + ".record_id")
                    judgments = [(line["evidence"].get("drive_judgment") or {}).get("record_id")
                                 for line in (old_line, new_line)]
                    if all(ref == record["record_id"] for ref, record in zip(judgments, records)):
                        identity_fields.add(f"lines[{i}].evidence.drive_judgment.record_id")
    metadata, observations = [], []
    for path in changed_paths(before, after):
        is_stamp = any(path == stamp or path.startswith(stamp + ".") for stamp in stamps)
        (metadata if is_stamp or path in identity_fields else observations).append(path)
    return observations, metadata


def handle(args):
    try:
        return _handle(args)
    except OSError as exc:
        raise InputValidationError(str(exc), field="file") from exc


def _handle(args):
    path = Path(args.file)
    op = args.operation
    if op == "new":
        if path.exists():
            raise InputValidationError("같은 이름의 연구 파일이 있습니다.", field="file")
        study = Study(load_project(args.project) if args.project else builtin_project())
        for kind in args.example:
            study.set_task(kind, example_input(kind), basis="합성 예제 조건")
        study.save(path, create=True)
        _show(
            {
                "file": str(path),
                "project": study.project.label,
                "origin": study.project.origin,
                "inputs": list(study.tasks),
            }
        )
        return 0
    study = Study.load(path)
    if op in ("report", "offer") and Path(args.out).resolve() == path.resolve():
        raise InputValidationError("연구 원본과 다른 보고서 파일을 선택하세요.", field="out")
    if getattr(args, "project", None):
        study.project = load_project(args.project)
    if op == "run":
        if args.input:
            task = study.tasks.get(args.kind, {}) if args.kind == "system" else {}
            study.set_task(args.kind, load_json_file(args.input), args.question, task.get("sources"), task.get("basis"))
        elif args.question:
            if args.kind not in study.tasks:
                raise InputValidationError("분석 입력이 없습니다.")
            task = study.tasks[args.kind]
            study.set_task(
                args.kind,
                task["input"],
                args.question,
                task.get("sources"),
                task.get("basis"),
            )
        run = study.run(args.kind, fresh=args.fresh)
        output = Path(args.out) if args.out else path
        study.save(output, create=output.resolve() != path.resolve())
        output_view = {"id": run["id"], "kind": args.kind, **view(run)}
        if study.last_execution:
            output_view["execution"] = study.last_execution
        _show(output_view)
    elif op == "show":
        _show(
            {
                "project": study.project.label,
                "origin": study.project.origin,
                "inputs": list(study.tasks),
                "runs": [
                    {
                        "id": r["id"],
                        "kind": r["kind"],
                        "question": r["task"]["question"],
                        "summary": view(r)["summary"],
                        "changed_paths": study.impact(r),
                        **({"initial_fault_execution": study.fault_reuse[r["id"]]} if r["id"] in study.fault_reuse else {}),
                    }
                    for r in study.runs
                ],
                "choices": study.choices,
                "affected_by": study.impacts_by_input(),
            }
        )
    elif op == "choose":
        item = study.decide(_id(study, args.run_id), args.action, args.target, args.reason)
        study.save(path)
        _show(item)
    elif op == "replay":
        run_id = _id(study, args.run_id)
        old = next(r for r in study.runs if r["id"] == run_id)
        new = study.replay(run_id)
        differences, identity = _replay_differences(old["kind"], old["result"], new["result"])
        _show(
            {
                "run": run_id,
                "replayed": new["id"],
                "identical_record": old["id"] == new["id"],
                "equal_observations": not differences,
                "differences": differences,
                "identity_changes": identity,
                "environment_changes": changed_paths(old["environment"], new["environment"]),
            }
        )
        return int(bool(differences))
    elif op in ("continue", "restore"):
        run_id = _id(study, args.run_id)
        if op == "continue":
            study.continue_candidate(run_id, args.target)
            kind = "experiment"
        else:
            kind = study.restore_inputs(run_id)
        study.save(path)
        _show(study.tasks[kind])
    elif op == "link":
        link = {"requirement": experiment_from_requirement, "correlation": apply_correlated_source, "offer": system_from_offer}[args.source]
        link(study)
        study.save(path)
        _show(study.tasks["system" if args.source == "offer" else "experiment"])
    elif op == "refine":
        from .system_design import add_next_test
        name = add_next_test(study, args.index)
        study.save(path)
        print(name)
    elif op == "cover":
        from .system_design import add_untested_regen_points
        points = add_untested_regen_points(study)
        study.save(path)
        _show({"added_fault_points": points})
    elif op == "trajectory":
        from .system_design import candidate_trajectory
        child = candidate_trajectory(study, args.candidate, args.line, sensor_pulse=args.sensor_pulse)
        child.run("protection")
        child.save(args.out, create=True)
        print(args.out)
    elif op == "ask":
        from .requirement_study import answer_requirement

        run = study.latest("requirement")
        if run and study.impact(run):
            raise InputValidationError("요구 또는 자료가 변경되었습니다. 먼저 재실행하세요.")
        _show(answer_requirement(run["result"] if run else None, args.question))
    elif op == "offer":
        from .offer_review import standalone_customer_html
        run = study.latest("offer")
        if run is None or study.impact(run):
            raise InputValidationError("현재 조건의 RFQ를 먼저 평가하세요.")
        if Path(args.out).suffix.lower() != ".html":
            raise InputValidationError("고객 회신을 .html 파일로 저장하세요.")
        write_file(args.out, standalone_customer_html(study, run))
        print(args.out)
    elif op == "report":
        ext = Path(args.out).suffix.lower()
        if ext not in (".csv", ".html"):
            raise InputValidationError("보고서 파일은 .html 또는 .csv로 지정하세요.")
        write_file(args.out, (csv_report if ext == ".csv" else html_report)(study))
        print(args.out)
    return 0
