"""Command handlers for the portable study file. All numerical paths are shared with the desktop."""

from __future__ import annotations

import json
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
    p.add_argument("source", choices=["requirement", "correlation"])
    p = command("ask", "answer from the latest current requirement evidence")
    p.add_argument("question")
    p = command("report", "export the records with source and scope")
    p.add_argument("out", help="output .html or .csv")


def _id(study, prefix):
    ids = [r["id"] for r in study.runs if r["id"].startswith(prefix)]
    if len(ids) != 1:
        raise InputValidationError("실행 ID가 없거나 여러 기록과 일치합니다.", field="run_id")
    return ids[0]


def _show(obj):
    print(json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2))


def _physical_payload(result):
    """Provenance stamps are compared separately. Keep all actual model, setting, scoped verdict and trace values."""
    if isinstance(result, list):
        return [_physical_payload(x) for x in result]
    if isinstance(result, dict):
        return {k: _physical_payload(v) for k, v in result.items() if k not in {"implementation", "code"}}
    return result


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
    if getattr(args, "project", None):
        study.project = load_project(args.project)
    if op == "run":
        if args.input:
            study.set_task(args.kind, load_json_file(args.input), args.question)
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
        run = study.run(args.kind)
        output = Path(args.out) if args.out else path
        study.save(output, create=output.resolve() != path.resolve())
        _show({"id": run["id"], "kind": args.kind, **view(run)})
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
        differences = changed_paths(_physical_payload(old["result"]), _physical_payload(new["result"]))
        _show(
            {
                "run": run_id,
                "replayed": new["id"],
                "identical_record": old["id"] == new["id"],
                "equal_observations": not differences,
                "differences": differences,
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
        link = experiment_from_requirement if args.source == "requirement" else apply_correlated_source
        link(study)
        study.save(path)
        _show(study.tasks["experiment"])
    elif op == "ask":
        from .requirement_study import answer_requirement

        run = study.latest("requirement")
        if run and study.impact(run):
            raise InputValidationError("요구 또는 자료가 변경되었습니다. 먼저 재실행하세요.")
        _show(answer_requirement(run["result"] if run else None, args.question))
    elif op == "report":
        ext = Path(args.out).suffix.lower()
        if ext not in (".csv", ".html"):
            raise InputValidationError("보고서 파일은 .html 또는 .csv로 지정하세요.")
        write_file(args.out, (csv_report if ext == ".csv" else html_report)(study))
        print(args.out)
    return 0
