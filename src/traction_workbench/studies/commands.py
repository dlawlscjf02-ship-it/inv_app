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
    runtime,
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
    p.add_argument("--energy-mode", choices=["driving", "parked_charging"], help="operating mode for the bus_energy example")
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
    p.add_argument("--output-service", metavar="CONTRACT.json", help="customer torque, port and timing acceptance criteria")
    p = command("inverse", "search a parts catalogue against the current evaluated e-axle RFQ")
    p.add_argument("catalog", help="parts catalogue JSON (motors, inverters, gears, cooling)")
    p = command("materialize", "save a selected catalogue combination as a separate product and RFQ study")
    p.add_argument("candidate")
    p.add_argument("out")
    p = command("peak", "carry a candidate's physical capacitor voltage into an evidence study")
    p.add_argument("candidate")
    p.add_argument("point", help="RFQ line ID")
    p = command("campaign", "plan discriminating trials for two previously simulated candidates")
    p.add_argument("source", choices=["system", "bus_energy"])
    p.add_argument("candidates", nargs=2, metavar="CANDIDATE")
    p.add_argument("--corner", help="shared DC link corner to compare")
    p = command("plan", "export the current preregistered trial cards for a mapped test harness")
    p.add_argument("out")
    p = command("observe", "attach observed traces to their previously registered campaign")
    p.add_argument("observations", help="observation or batch JSON returned by the harness or bench")
    p = command("run-cards", "run a local mapped MATLAB harness and evaluate the returned observations")
    p.add_argument("factory", help="installed .m factory function receiving the registered plan file")
    p.add_argument("directory", help="existing directory for a new run folder, log and original observations")
    p.add_argument("--runtime", choices=["matlab", "octave"], default="matlab", help="Octave supports synthetic replay only")
    p = command("ask", "answer from the latest current requirement evidence")
    p.add_argument("question")
    p = command("report", "export the records with source and scope")
    p.add_argument("out", help="output .html or .csv")
    p = command("offer", "export the current customer technical RFQ response as standalone HTML")
    p.add_argument("out", help="output .html")
    p.add_argument("--candidate", help="exact name in the current system comparison (default: original RFQ offer)")
    p.add_argument("--language", "--lang", choices=("ko", "en"), default="ko", help="language of the customer response")
    from . import duty_commands
    duty_commands.add(command)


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


def _static_references(result):
    for i, row in enumerate(result.get("rows", [])):
        yield f"rows[{i}].static_record_sha256", row.get("static_record_sha256")
    for i, candidate in enumerate(result.get("candidates", [])):
        for j, row in enumerate(candidate["points"]):
            yield f"candidates[{i}].points[{j}].static_record_sha256", row.get("static_record_sha256")
    for key in ("cells", "queries"):
        for i, point in enumerate(result.get(key, [])):
            for j, design in enumerate(point["results"]):
                for k, phase in enumerate(design.get("phases", [])):
                    yield f"{key}[{i}].results[{j}].phases[{k}].static_record_sha256", phase.get("static_record_sha256")


def _replay(study, old):
    old_version = old["environment"].get("software")
    if old["kind"] not in ("inverse_design", "duty_envelope") or not old_version or old_version == runtime()["software"]:
        return study.replay(old["id"]), {}
    proof = {"archived_version": old_version, "digests": {}}
    run = study.replay(old["id"], execution=proof)
    return run, proof["digests"]


def _added_review_fields(old, new):
    """Identify supplementary reports absent in the archived format. Never exempt an existing result or verdict."""
    kind = old["kind"]
    before, after = old["result"], new["result"]
    version = old["environment"]["software"]
    if kind == "duty_envelope" and version == "0.8.0":
        top = ("decision", "test_plan", "model_comparison_runs")
        groups = (("source_rfq.lines", "id", ("condition_sha256",)),)
    elif kind == "decision_campaign" and version in ("0.7.0", "0.8.0"):
        top = ("supported",)
        groups = (("candidates", "id", ("pending_validation_for", "unverified_controls")),
                  ("tests", "id", ("control_test_id", "quantity", "statistic")),
                  ("evidence", "card_id", ("acquisition_ref", "coverage_complete", "coverage_issues", "port", "quantity",
                                           "signal_path", "source_revision", "control_card_id", "control_status",
                                           "control_test_id")))
    else:
        return set()
    fields = {key for key in top if key not in before and key in after}
    for path, label, optional in groups:
        prior, current = before, after
        for key in path.split("."):
            prior, current = prior.get(key, {}), current.get(key, {})
        for i, (a, b) in enumerate(zip(prior, current)):
            if label in a and a[label] == b.get(label):
                fields.update(f"{path}[{i}].{field}" for field in optional if field not in a and field in b)
    return fields


def _replay_differences(kind, before, after, archived_static_digests=None):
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
    if kind in ("inverse_design", "duty_envelope") and archived_static_digests:
        previous = dict(_static_references(before))
        for path, digest in _static_references(after):
            if digest in archived_static_digests and previous.get(path) == archived_static_digests[digest]:
                identity_fields.add(path)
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
        if args.energy_mode and "bus_energy" not in args.example:
            raise InputValidationError("--energy-mode requires --example bus_energy")
        for kind in args.example:
            if kind == "bus_energy" and args.energy_mode:
                from .bus_energy import example
                body = example(args.energy_mode)
            else:
                body = example_input(kind)
            study.set_task(kind, body, basis="합성 예제 조건")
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
    from . import duty_commands
    if op in duty_commands.OPS:
        _show(duty_commands.handle(study, path, args))
        return 0
    if op in ("report", "offer", "plan", "materialize") and Path(args.out).resolve() == path.resolve():
        raise InputValidationError("연구 원본과 다른 보고서 파일을 선택하세요.", field="out")
    if getattr(args, "project", None):
        study.project = load_project(args.project)
    if op == "run":
        if args.input:
            task = study.tasks.get(args.kind, {}) if args.kind in ("system", "inverse_design", "peak_evidence", "decision_campaign", "duty_envelope") else {}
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
        new, static_digests = _replay(study, old)
        differences, identity = _replay_differences(old["kind"], old["result"], new["result"], static_digests)
        introduced = _added_review_fields(old, new)
        added = [d for d in differences if d in introduced]
        differences = [d for d in differences if d not in introduced]
        _show(
            {
                "run": run_id,
                "replayed": new["id"],
                "identical_record": old["id"] == new["id"],
                "equal_observations": not differences,
                "differences": differences,
                "additional_analyses": added,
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
        if args.output_service:
            from .decision_flows import apply_service
            apply_service(child, load_json_file(args.output_service))
        child.run("protection")
        child.save(args.out, create=True)
        print(args.out)
    elif op in ("inverse", "peak", "campaign", "observe", "plan", "materialize", "run-cards"):
        from . import decision_flows as flows
        if op == "plan":
            from ..mathworks.fault_link import save_new_json
            plan = flows.current(study, "decision_campaign")["result"]["plan"]
            save_new_json(plan, args.out)
            print(args.out)
            return 0
        if op == "materialize":
            child = flows.fork_inverse_candidate(study, args.candidate)
            child.run("inverse_design")
            child.save(args.out, create=True)
            print(args.out)
            return 0
        if op == "run-cards":
            from ..mathworks.campaign_runner import run_registered
            plan = flows.current(study, "decision_campaign")["result"]["plan"]
            batch_file, batch = run_registered(plan, args.factory, args.directory, runtime=args.runtime)
            if not batch.get("observations"):
                _show({"observations_file": str(batch_file), "attempts": batch.get("attempts", []), "status": "NOT_RUN"})
                return 2
            flows.update_campaign(study, batch)
            updated = study.run("decision_campaign")
            study.save(path)
            _show({"run": updated["id"], "observations_file": str(batch_file), "status": updated["result"]["status"],
                   "selected": updated["result"]["selected"], "attempts": batch.get("attempts", [])})
            return 0
        if op == "inverse":
            flows.inverse_from_offer(study, load_json_file(args.catalog))
            kind = "inverse_design"
        elif op == "peak":
            flows.peak_from_system(study, args.candidate, args.point)
            kind = "peak_evidence"
        elif op == "campaign":
            flows.campaign_from_run(study, args.source, args.candidates, args.corner)
            kind = "decision_campaign"
        else:
            flows.update_campaign(study, load_json_file(args.observations))
            kind = "decision_campaign"
        study.save(path)
        _show({"prepared": kind, "sources": study.tasks[kind].get("sources", {}), "next": f"study run FILE {kind}"})
    elif op == "ask":
        from .requirement_study import answer_requirement

        run = study.latest("requirement")
        if run and study.impact(run):
            raise InputValidationError("요구 또는 자료가 변경되었습니다. 먼저 재실행하세요.")
        _show(answer_requirement(run["result"] if run else None, args.question))
    elif op == "offer":
        from .offer_review import standalone_customer_html
        from .customer_response import candidate_customer_html
        if Path(args.out).suffix.lower() != ".html":
            raise InputValidationError("고객 회신을 .html 파일로 저장하세요.")
        if args.candidate is None:
            report = standalone_customer_html(study, study.latest("offer"), args.language)
        else:
            report = candidate_customer_html(study, study.latest("system"), args.candidate, args.language)
        write_file(args.out, report)
        print(args.out)
    elif op == "report":
        ext = Path(args.out).suffix.lower()
        if ext not in (".csv", ".html"):
            raise InputValidationError("보고서 파일은 .html 또는 .csv로 지정하세요.")
        write_file(args.out, (csv_report if ext == ".csv" else html_report)(study))
        print(args.out)
    return 0
