"""Agent and batch entry points for the same company fault links used by the desktop."""
import json

from ..errors import InputValidationError
from ..extensions.faultsim.study import load_scenario
from ..files import load_json_file
from ..project import load_project
from .fault_link import bind_fault, inspect_inventory, save_new_json, screen_to_file


def add_commands(sub):
    parser = sub.add_parser("fault-link", help="inspect System Composer faults and run a reviewed Python screen")
    actions = parser.add_subparsers(dest="operation", required=True)
    for action, help_text in (("inspect", "inspect the named models and configured faults"),
                              ("bind", "review one timed fault against a saved Python scenario"),
                              ("screen", "run a reviewed binding and save a native engineering study"),
                              ("compare", "compare an observed detailed-model trace with its Python screen")):
        p = actions.add_parser(action, help=help_text)
        p.add_argument("inventory", help="UTF-8 JSON exported by twb.exportFaultInventory")
        if action in ("bind", "screen"):
            p.add_argument("--project", required=True, help="explicit Workbench project JSON")
        if action != "inspect":
            p.add_argument("--out", required=True, help="new output JSON file")
        if action == "bind":
            for name in ("model", "element", "name", "scenario", "rationale"):
                p.add_argument("--" + name, required=True)
        if action in ("screen", "compare"):
            p.add_argument("--binding", required=True)
        if action == "compare":
            p.add_argument("--study", required=True)
            p.add_argument("--trace", required=True)
        p.set_defaults(fn=handle)


def handle(args):
    try:
        doc = load_json_file(args.inventory)
        if args.operation == "inspect":
            review = inspect_inventory(doc)
            print(json.dumps(review, ensure_ascii=False, indent=2))
            return 0 if review["status"] == "READ_WITHIN_SCOPE" else 2
        if args.operation == "compare":
            from ..studies.workbook import Study
            from .fault_trace import compare_trace
            comparison = compare_trace(doc, load_json_file(args.binding), Study.load(args.study), load_json_file(args.trace))
            save_new_json(comparison, args.out)
            print(json.dumps(comparison, ensure_ascii=False, indent=2))
            return 0 if comparison["status"] == "COMPARED_AT_SAMPLES" else 2
        project = load_project(args.project)
        if args.operation == "bind":
            source = {"model": args.model, "element": args.element, "name": args.name}
            binding = bind_fault(doc, project, source, load_scenario(args.scenario), args.rationale)
            save_new_json(binding, args.out)
            print(json.dumps({"binding": args.out, "sha256": binding["binding_sha256"]}, ensure_ascii=False))
        else:
            run = screen_to_file(doc, load_json_file(args.binding), project, args.out)
            print(json.dumps({"study": args.out, "run": run, "evidence": "PYTHON_SCREENING",
                              "simulink": "NOT_RUN", "hardware": "NOT_RUN"}, ensure_ascii=False))
        return 0
    except (OSError, UnicodeError) as exc:
        raise InputValidationError(str(exc), field="file") from exc
