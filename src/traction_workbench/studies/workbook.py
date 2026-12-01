"""An engineering study stores the actual question, project inputs, observations and signed-off design choice.

Runs are immutable snapshots. A changed input invalidates only its consumers. Historical data stays available
for replay. Human dispositions refer to a particular run and do not change an engine verdict.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import platform
from datetime import datetime, timezone
from functools import lru_cache
from importlib.metadata import version
from itertools import chain, islice
from pathlib import Path

from .. import api
from ..decision import jsonable
from ..errors import InputValidationError
from ..identity import implementation
from ..io import parse_json, write_file
from ..project import Project

SCHEMA = "twb-engineering-study/1"
SUFFIX = ".twb-study.json"
DEPENDENCIES = {
    "system": (),  # selected customer boundary and linked transient determine the sections
    "requirement": ("drive", "dc_source"),
    "experiment": ("drive", "dc_source"),
    "protection": ("drive", "dc_source", "dc_link", "controller", "driveline", "fault_sim"),
    "correlation": (),  # the observation file declares its source, boundaries and independent runs
    "offer": ("drive", "dc_source", "driveline", "module", "controller"),
    "inverse_design": ("dc_source",),
    "duty_envelope": ("dc_source",),
    "bus_energy": (),
    "peak_evidence": (),
    "decision_campaign": (),
}
PARENTS = {"experiment": {"requirement", "correlation"}, "system": {"offer"},
           "inverse_design": {"offer"}, "duty_envelope": {"inverse_design"},
           "peak_evidence": {"system"}, "decision_campaign": {"system", "bus_energy"}}
QUESTIONS = {
    "system": "같은 고객 운전점과 고장 조건을 함께 만족하는 설계는 무엇인가?",
    "requirement": "이 운전점에서 고객의 축 토크 요구를 충족하는가?",
    "experiment": "고정한 운전 조건에서 어떤 설계가 제약을 만족하고 무엇을 희생하는가?",
    "protection": "고장 검출 이후 실제 전압·전류·토크가 안전 요구를 충족하는가?",
    "correlation": "다른 시험에서도 단자 전압 강하를 설명할 수 있는가?",
    "offer": "고객이 구매할 부품의 입출력에서 어느 요구를 충족하며 무엇을 시험해야 하는가?",
    "inverse_design": "고객 요구를 동시에 충족하는 모터·인버터·감속기·냉각 조합은 무엇인가?",
    "duty_envelope": "이 출력축 요구를 몇 초씩 몇 번 만족하며, 설계를 바꾸면 어느 운전 조건을 얻거나 잃는가?",
    "bus_energy": "공통 DC 링크에서 어디로 에너지가 흐르며 어느 설계가 전압 한계를 지키는가?",
    "peak_evidence": "계산한 피크 전압의 여유를 이 운전 조건의 실물에도 적용할 수 있는가?",
    "decision_campaign": "남은 시험 시간 안에 어떤 관측으로 두 설계의 채택 여부를 결정할 수 있는가?",
}


def decision_module(kind):
    if kind == "duty_envelope":
        from . import duty_envelope
        return duty_envelope
    if kind == "inverse_design":
        from . import inverse_design
        return inverse_design
    if kind == "bus_energy":
        from . import bus_energy
        return bus_energy
    if kind == "peak_evidence":
        from . import peak_evidence
        return peak_evidence
    if kind == "decision_campaign":
        from . import decision_campaign
        return decision_campaign
    return None


def sections_for(kind, body):
    if kind == "bus_energy":
        from .bus_energy import sections
        return sections(body)
    if kind == "system":
        from .system_design import sections
        return sections(body)
    if kind == "offer":
        from .supplier_offer import offer_sections
        return offer_sections(body)
    return DEPENDENCIES[kind]


def checked_json(value) -> str:
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise InputValidationError(f"값을 유한한 JSON 자료로 표현할 수 없습니다 ({exc})") from exc


def fingerprint(value) -> str:
    return hashlib.sha256(checked_json(value).encode()).hexdigest()


def _file_fingerprint(value, checkpoint):
    if checkpoint is None:
        return fingerprint(value)
    # Canonical JSON of a waveform can occupy the interpreter throughout a single
    # C encoder call. Stream the identical encoding with interruptible batches.
    encoder = json.JSONEncoder(sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    parts = encoder.iterencode(value)
    result = hashlib.sha256()
    for block in iter(lambda: list(islice(parts, 4096)), []):
        result.update("".join(block).encode())
        checkpoint()
    return result.hexdigest()


@lru_cache(maxsize=1)
def runtime() -> dict:
    stamp = implementation()
    return {"software": stamp["software_version"], "source_sha256": stamp["source_sha256"],
            "source_revision": stamp["source_revision"], "dirty": stamp["dirty"],
            "python": platform.python_version(), "numpy": version("numpy"), "scipy": version("scipy"),
            "platform": platform.platform()}


def example_input(kind: str) -> dict:
    module = decision_module(kind)
    if module:
        return module.example()
    if kind == "system":
        from .system_design import example
        return example()
    if kind == "offer":
        from .supplier_offer import example_offer
        return example_offer()
    if kind == "requirement":
        from .requirement_study import example_requirement
        return example_requirement()
    if kind == "experiment":
        from .design_experiment import example_experiment
        return example_experiment()
    if kind == "protection":
        from ..extensions.faultsim.study import scenario
        return {"scenario": scenario("ov_regen"), "candidates": ["policy", "six_switch_off"]}
    if kind == "correlation":
        from ..analysis.correlation import example_correlation
        return example_correlation()
    raise InputValidationError(f"알 수 없는 분석 {kind!r}")


def task_input(kind: str, body: dict, question: str | None = None) -> dict:
    if kind not in DEPENDENCIES or not isinstance(body, dict):
        raise InputValidationError("분석 종류와 입력 객체를 확인하세요.")
    checked_json(body)
    title = QUESTIONS[kind] if question is None else question
    if not isinstance(title, str):
        raise InputValidationError("결정할 질문을 입력하세요.", field="question")
    return {"question": title, "input": copy.deepcopy(body)}


def _protection(project, body):
    from ..extensions.faultsim.study import CANDIDATES
    required = ("drive", "dc_source", "dc_link", "controller", "fault_sim")
    missing = [key for key in required if not project.has(key)]
    if missing:
        raise InputValidationError(f"고장 검증에 필요한 프로젝트 자료가 없습니다: {', '.join(missing)}")
    scenario, candidates = body.get("scenario"), body.get("candidates", [])
    if not isinstance(scenario, dict) or not scenario or "example" in scenario:
        raise InputValidationError("초기 상태와 고장 조건이 담긴 scenario 객체가 필요합니다.")
    if set(body) - {"scenario", "candidates", "pulse_monitor", "output_service"}:
        raise InputValidationError("고장 입력 필드를 확인하세요.")
    section = api.fault_section(project, scenario.get("overrides"))
    if "pulse_monitor" in body and not any(m.get("id") == body["pulse_monitor"] and m.get("kind") == "overvoltage_sw"
                                           for m in section.get("mechanisms", [])):
        raise InputValidationError("전압 센서 펄스를 관측할 소프트웨어 과전압 감시기가 필요합니다.", field="pulse_monitor")
    supported = set(CANDIDATES) | {s["id"] for s in section.get("strategies", [])}
    if (not isinstance(candidates, list) or any(not isinstance(x, str) or x not in supported for x in candidates)
            or len(set(candidates)) != len(candidates)):
        raise InputValidationError(f"서로 다른 보호 후보를 선택하세요: {sorted(supported)}")
    if "output_service" in body:
        from .output_service import evaluate, validate
        validate(body["output_service"])
    result = api.fault_sim(scenario, project)
    if "pulse_monitor" in body:
        from .sensor_pulse import observe
        result["sensor_pulse"] = observe(result, body["pulse_monitor"])
    if "output_service" in body:
        result["output_service"] = evaluate(result, body["output_service"], project, monitor=body.get("pulse_monitor"))
    if candidates:
        result["comparison"] = api.fault_compare({**scenario, "candidates": candidates}, project)
    return result


def compute(kind: str, body: dict, project: Project, *, previous_system=None, execution=None, duty_parent=None) -> dict:
    module = decision_module(kind)
    if kind == "duty_envelope":
        proof = execution if execution and "archived_version" in execution else None
        return module.evaluate(body, project, parent=duty_parent, version_proof=proof)
    if kind == "inverse_design" and execution and "archived_version" in execution:
        return module.evaluate(body, project, version_proof=execution)
    if module:
        return module.evaluate(body, project)
    if kind == "system":
        from .system_design import compare
        return compare(body, project, previous=previous_system, execution=execution)
    if kind == "offer":
        from .supplier_offer import run_offer
        from .business_case import revenue_case
        engineering = {k: v for k, v in body.items() if k != "commercial"}
        result = run_offer(engineering, project)
        if "commercial" in body:
            result["commercial"] = revenue_case(body["commercial"])
        return result
    if kind == "requirement":
        from .requirement_study import run_requirement
        return run_requirement(body, project)
    if kind == "experiment":
        from .design_experiment import run_experiment
        return run_experiment(project.data("drive"), project.limits_dict(), body)
    if kind == "protection":
        return _protection(project, body)
    if kind == "correlation":
        from ..analysis.correlation import run_correlation
        return run_correlation(body)
    raise InputValidationError(f"알 수 없는 분석 {kind!r}")


def _binding(kind: str, task: dict, project_doc: dict, environment: dict) -> dict:
    sections = project_doc["sections"]
    consumed = sections_for(kind, task["input"])
    b = {"kind": kind, "request": fingerprint(task),
         "sections": {n: fingerprint(sections.get(n)) for n in consumed},
         "environment": {k: environment[k] for k in ("source_sha256", "software", "python", "numpy", "scipy")}}
    if not b["environment"]["source_sha256"]:
        b["environment"]["source_revision"] = environment["source_revision"]
    if consumed or kind == "peak_evidence":
        b["project"] = {k: project_doc["project"][k] for k in ("id", "origin")}
    return b


def changed_paths(old, new, prefix="") -> list[str]:
    """List changed leaves, including additions and removals; never truncate the machine-readable impact."""
    if isinstance(old, dict) and isinstance(new, dict):
        paths = []
        for key in sorted(old.keys() | new.keys()):
            p = f"{prefix}.{key}" if prefix else str(key)
            if key not in old or key not in new:
                paths.append(p)
            else:
                paths.extend(changed_paths(old[key], new[key], p))
        return paths
    if isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        return [p for i, (a, b) in enumerate(zip(old, new)) for p in changed_paths(a, b, f"{prefix}[{i}]")]
    return [] if old == new else [prefix]


def execute(kind: str, task: dict, project_doc: dict, previous_system=None, *, execution=None) -> dict:
    """The worker takes only detached, JSON-compatible arguments. Both front ends call this function."""
    project = Project.from_dict(project_doc, capture_references=False,
                                allow_unavailable_drive="drive" not in sections_for(kind, task["input"]))
    project_doc = project.to_dict()
    env = runtime()
    task = dict(task)
    duty_parent = task.pop("_duty_parent", None)
    result = jsonable(compute(kind, copy.deepcopy(task["input"]), project, previous_system=previous_system,
                              execution=execution, duty_parent=duty_parent), arrays=True)
    binding = _binding(kind, task, project_doc, env)
    run = {"kind": kind, "task": copy.deepcopy(task), "binding": binding, "environment": dict(env),
           "project_ref": fingerprint(project_doc), "result": result}
    run["id"] = fingerprint(run)
    return run


def _single_run(runs, run_id):
    for run in reversed(runs):
        if run["id"] == run_id:
            return run
    raise InputValidationError(f"실행 기록을 찾을 수 없습니다 ({str(run_id)[:12]}).")


def _legacy_drive_change(run, archived, current):
    """Verify older selectors against the physical drive recorded by the original engine, if available."""
    if "drive" not in run["binding"]["sections"]:
        return None
    original = archived["sections"].get("drive", {}).get("data", {})
    active = current["sections"].get("drive", {}).get("data", {})
    name = original.get("builtin")
    if not name or "reference_files" in original or name != active.get("builtin"):
        return None
    from ..io import drive_from_dict
    from ..identity import content_sha256
    from ..spec_fixtures import DRIVE_FILES
    # The historical linear selector has just one input. A recorded pin still proves its source.
    pinned = original.get("reference_sha256")
    full = None
    if len(DRIVE_FILES[name]) > 1 or not pinned:
        result = run["result"]
        record = result.get("record") or {}
        full = ((record.get("input_snapshot") or {}).get("content_sha256") or {}).get("drive")
        if not full and run["kind"] == "experiment":
            pinned = (result["drive"].get("provenance") or {}).get("sha256")
            if not result.get("reference_changes"):
                nominal = result["candidates"][0]
                if not nominal["changes"]:
                    full = next((p.get("drive_sha256") for p in nominal["points"] if p["realisation"] == "nominal"), None)
        if not full and run["kind"] == "offer":
            record = next((r["evidence"]["drive_record"] for r in result["lines"]
                           if (r.get("evidence") or {}).get("drive_record")), {})
            pinned = ((record.get("model") or {}).get("provenance") or {}).get("sha256") or pinned
            if "inverter_current_peak_A" not in result.get("design_changes", {}):
                full = ((record.get("input_snapshot") or {}).get("content_sha256") or {}).get("drive")
        if not full and (not pinned or len(DRIVE_FILES[name]) > 1):
            return "sections.drive.data.reference_unverified"
    if not full and active.get("reference_sha256") == pinned and "reference_files" in active:
        return None
    try:
        model = drive_from_dict(active)
    except (InputValidationError, OSError):
        return "sections.drive.data.reference_unavailable"
    if (full and content_sha256(model) != full) or (not full and model.provenance.sha256 != pinned):
        return "sections.drive.data.reference_changed"
    return None


def _legacy_candidates(run):
    if run["kind"] != "system" or "drive" not in run["binding"]["sections"]:
        return []
    from ..spec_fixtures import DRIVE_FILES
    changes = []
    for i, candidate in enumerate(run["task"]["input"].get("candidates", [])):
        spec = candidate.get("project", {}).get("sections", {}).get("drive", {}).get("data", {})
        if ("builtin" in spec and "reference_files" not in spec
                and (not spec.get("reference_sha256") or len(DRIVE_FILES[spec["builtin"]]) > 1)):
            changes.append(f"request.input.candidates[{i}].project.sections.drive.data.reference_unverified")
    return changes


class Study:
    def __init__(self, project: Project):
        self.project = project
        self.tasks = {}
        self.runs = []
        self.projects = {}
        self.choices = []
        self._saved_files = {}
        self.last_execution = {}
        self.fault_reuse = {}

    def set_task(self, kind, body, question=None, sources=None, basis=None):
        task = task_input(kind, body, question)
        if basis:
            if not isinstance(basis, str):
                raise InputValidationError("입력 출처를 텍스트로 지정하세요.")
            task["basis"] = basis
        if sources:
            if set(sources) - PARENTS.get(kind, set()):
                raise InputValidationError("지원하지 않는 분석 간 연결입니다.")
            task["sources"] = dict(sources)
        self.tasks[kind] = task

    def source_changes(self, task, project_doc=None, kind=None):
        changes = []
        for parent, ref in task.get("sources", {}).items():
            run = _single_run(self.runs, ref)
            if run["kind"] != parent:
                raise InputValidationError("참조가 선언한 분석과 일치하지 않습니다.")
            changes.extend(f"{parent}.{p}" for p in self.impact(run, project_doc))
            if parent == "offer":
                fixed = {k:v for k,v in run["task"]["input"].items() if k != "commercial"}
                changes.extend("offer." + p for p in changed_paths(fixed, task["input"].get("offer"), "contract"))
            if parent == "system" and kind == "peak_evidence":
                from .peak_evidence import system_link_changes
                changes.extend("system." + p for p in system_link_changes(task["input"], run))
            if parent == "inverse_design" and kind == "duty_envelope":
                from .duty_workflow import source_changes
                changes.extend("inverse_design." + p for p in source_changes(task["input"], run))
            if kind == "decision_campaign":
                from .decision_campaign import source_changes
                changes.extend(parent + "." + p for p in source_changes(task["input"], run))
        return changes

    def _worker_task(self, kind, task):
        detached = copy.deepcopy(task)
        ref = task.get("sources", {}).get("inverse_design")
        if kind == "duty_envelope" and ref:
            from .duty_workflow import parent_context
            parent = _single_run(self.runs, ref)
            original_project = Project.from_dict(self.projects[parent["project_ref"]], capture_references=False,
                                                 allow_unavailable_drive=True)
            detached["_duty_parent"] = parent_context(parent, task["input"], original_project)
        return detached

    def arguments(self, kind):
        if kind not in self.tasks:
            raise InputValidationError("분석 입력을 먼저 준비하세요.", field=kind)
        if not self.tasks[kind]["question"].strip():
            raise InputValidationError("결정할 질문을 입력하세요.")
        changes = self.source_changes(self.tasks[kind], kind=kind)
        if changes:
            raise InputValidationError("연결한 분석의 입력이 변경되었습니다. 근거를 다시 연결하세요: " + ", ".join(changes))
        if "drive" in sections_for(kind, self.tasks[kind]["input"]):
            self.project = self.project.capture_drive()
            if kind == "system":
                for candidate in self.tasks[kind]["input"].get("candidates", []):
                    if isinstance(candidate, dict) and isinstance(candidate.get("project"), dict):
                        project = candidate["project"]
                        spec = (project.get("sections", {}).get("drive") or {}).get("data", {})
                        if "builtin" in spec and "reference_files" not in spec:
                            candidate["project"] = Project.from_dict(project).to_dict()
        if kind == "decision_campaign" and self.tasks[kind]["input"].get("observations"):
            from .decision_campaign import seal
            plan_id = seal(self.tasks[kind]["input"])["plan_sha256"]
            if not any(r["kind"] == kind and r["result"]["plan_sha256"] == plan_id and
                       not r["task"]["input"].get("observations") for r in self.runs):
                raise InputValidationError("관측을 반입하기 전에 같은 조건과 예측으로 시험 계획을 계산해 기록하세요.")
        return kind, self._worker_task(kind, self.tasks[kind]), self.project.to_dict()

    def add_run(self, run, project_doc, execution=None):
        if fingerprint(project_doc) != run["project_ref"]:
            raise InputValidationError("실행과 프로젝트 스냅샷이 다릅니다.")
        self.projects[run["project_ref"]] = project_doc
        # Repeated execution can give a previously seen result. Keep the latest selection in chronological order.
        previous_count = len(self.runs)
        self.runs = [r for r in self.runs if r["id"] != run["id"]] + [run]
        self.last_execution = {**execution, "run": run["id"]} if execution else {}
        if len(self.runs) > previous_count and execution and execution["reused_from_run"]:
            self.fault_reuse[run["id"]] = copy.deepcopy(self.last_execution)

    def run(self, kind, *, fresh=False):
        args = self.arguments(kind)
        receipt = {}
        previous = self.latest("system") if kind == "system" and not fresh else None
        run = execute(*args, previous, execution=receipt)
        self.add_run(run, args[2], receipt)
        return run

    def latest(self, kind):
        return next((r for r in reversed(self.runs) if r["kind"] == kind), None)

    def impact(self, run, project_doc=None) -> list[str]:
        kind = run["kind"]
        task = self.tasks.get(kind)
        if task is None:
            return ["request"]
        current = self.project.to_dict() if project_doc is None else project_doc
        binding = _binding(kind, task, current, runtime())
        changes = changed_paths(run["binding"], binding)
        if "request" in changes:
            changes.remove("request")
            changes.extend(changed_paths(run["task"], task, "request"))
        previous = self.projects.get(run["project_ref"])
        if previous:
            reference_change = _legacy_drive_change(run, previous, current)
            if reference_change:
                changes.append(reference_change)
            for name in binding["sections"]:
                path = "sections." + name
                if path in changes:
                    changes.remove(path)
                    paths = changed_paths(previous["sections"].get(name), current["sections"].get(name), path)
                    prior = (previous["sections"].get(name) or {}).get("data", {})
                    if (name == "drive" and prior.get("builtin") and "reference_files" not in prior
                            and not reference_change and prior["builtin"] == (current["sections"].get(name) or {}).get("data", {}).get("builtin")):
                        # Making a verified legacy selector portable preserves the physical input.
                        paths = [p for p in paths if p not in (path + ".data.reference_sha256", path + ".data.reference_files")]
                    changes.extend(paths)
        return changes + _legacy_candidates(run) + self.source_changes(task, current, kind)

    def impacts_by_run(self):
        """Compare the entire history against one consistent snapshot of the editable project."""
        if not self.runs:
            return {}
        current = self.project.to_dict()
        return {r["id"]: self.impact(r, current) for r in self.runs}

    def impacts_by_input(self, by_run=None):
        affected = {}
        for run_id, paths in (self.impacts_by_run() if by_run is None else by_run).items():
            for path in paths:
                affected.setdefault(path, []).append(run_id)
        return affected

    def compare_inputs(self, earlier, later):
        if earlier["kind"] != later["kind"]:
            raise InputValidationError("같은 종류의 실행을 선택하세요.")
        paths = changed_paths(earlier["task"], later["task"], "request")
        old = self.projects[earlier["project_ref"]]
        new = self.projects[later["project_ref"]]
        prior_sections, current_sections = earlier["binding"]["sections"], later["binding"]["sections"]
        for section in sorted(prior_sections.keys() | current_sections.keys()):
            if prior_sections.get(section) != current_sections.get(section):
                paths.extend(changed_paths(old["sections"].get(section), new["sections"].get(section), "sections."+section))
        paths.extend(changed_paths(earlier["binding"]["environment"], later["binding"]["environment"], "environment"))
        return paths

    def replay(self, run_id, *, execution=None):
        original = _single_run(self.runs, run_id)
        archived = self.projects[original["project_ref"]]
        issues = _legacy_candidates(original)
        issue = _legacy_drive_change(original, archived, archived)
        if issue or issues:
            raise InputValidationError("과거 실행과 같은 내장 드라이브 자료가 필요합니다. 원본 참조 파일을 연결하거나 현재 모델로 새로 계산하세요.",
                                       field=issue or issues[0])
        return execute(original["kind"], self._worker_task(original["kind"], original["task"]),
                       archived,
                       execution=execution)

    def current_choices(self, run_id):
        selected = {}
        for choice in self.choices:
            if choice["run_id"] == run_id:
                if choice["action"] == "withdraw":
                    selected.pop(choice["target"], None)
                else:
                    selected[choice["target"]] = choice
        return selected

    def restore_inputs(self, run_id):
        """Restore the archived question and settings on the active product, without replacing other studies."""
        run = _single_run(self.runs, run_id)
        self.tasks[run["kind"]] = copy.deepcopy(run["task"])
        return run["kind"]

    def continue_candidate(self, run_id, target):
        run = _single_run(self.runs, run_id)
        choice = self.current_choices(run_id).get(target)
        if run["kind"] != "experiment" or self.impact(run) or not choice or choice["action"] != "adopt":
            raise InputValidationError("현재 조건으로 재평가하고 채택을 기록한 설계 후보를 선택하세요.")
        candidate = next(c for c in run["result"]["candidates"] if c["id"] == target)
        task = run["task"]
        body = copy.deepcopy(task["input"])
        body["reference_changes"] = {**body.get("reference_changes", {}), **candidate["changes"]}
        reference = {"id": target, "changes": {}, "reason": choice["reason"]}
        if "cost" in candidate:
            reference["cost"] = candidate["cost"]
        body["candidates"] = [reference]
        body.pop("grid", None)
        body.pop("refinement_rounds", None)
        self.set_task("experiment", body, task["question"], task.get("sources"), basis=f"채택한 기준안 {target} · {run_id}")

    def decide(self, run_id, action: str, target: str, reason: str):
        from .review import choices_for
        run = _single_run(self.runs, run_id)
        if self.impact(run):
            raise InputValidationError("입력이 변경되었습니다. 해당 조건으로 재실행한 뒤 선택하세요.")
        if action not in ("adopt", "reject", "defer", "withdraw") or not isinstance(reason, str) or not reason.strip():
            raise InputValidationError("선택 종류와 판단 이유를 입력하세요.")
        if target not in choices_for(run):
            raise InputValidationError("이 실행에 없는 후보입니다.", field="target")
        choice = {"run_id": run_id, "action": action, "target": target, "reason": reason.strip(),
                  "time": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        if action == "withdraw" and target not in self.current_choices(run_id):
            raise InputValidationError("되돌릴 결정 이력이 없습니다.")
        self.choices.append(choice)
        return choice

    def to_dict(self):
        doc = {"schema": SCHEMA, "project": self.project.to_dict(), "tasks": self.tasks,
               "projects": self.projects, "runs": self.runs, "choices": self.choices}
        if self.fault_reuse:
            doc["fault_reuse"] = self.fault_reuse
        return doc

    @classmethod
    def from_dict(cls, doc, *, checkpoint=None):
        from .review import choices_for, view
        if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
            raise InputValidationError(f"지원하는 설계 연구 형식은 {SCHEMA}입니다.", field="schema")
        try:
            study = cls(Project.from_dict(doc["project"], capture_references=False, allow_unavailable_drive=True))
            for k, v in doc["tasks"].items():
                study.set_task(k, v["input"], v["question"], v.get("sources"), v.get("basis"))
            for key, value in doc["projects"].items():
                if _file_fingerprint(value, checkpoint) != key:
                    raise InputValidationError("과거 프로젝트 내용이 저장된 식별값과 다릅니다.")
                Project.from_dict(value, capture_references=False, allow_unavailable_drive=True)
                study.projects[key] = copy.deepcopy(value)
            seen = set()
            for run in doc["runs"]:
                ref = run["project_ref"]
                expected = _binding(run["kind"], run["task"], study.projects[ref], run["environment"])
                if (run["binding"] != expected or
                        run["id"] != _file_fingerprint({k: v for k, v in run.items() if k != "id"}, checkpoint)):
                    raise InputValidationError("실행 기록의 입력 또는 근거가 변경되었습니다.")
                if run["id"] in seen:
                    raise InputValidationError("같은 실행 기록이 여러 번 저장되어 있습니다.")
                seen.add(run["id"])
                view(run)
                study.runs.append(copy.deepcopy(run))
            if "fault_reuse" in doc:
                from .system_design import validate_reuse_receipt
                for key, receipt in doc["fault_reuse"].items():
                    run = _single_run(study.runs, key)
                    source = _single_run(study.runs, receipt["reused_from_run"])
                    validate_reuse_receipt(receipt, run, source)
                    study.fault_reuse[key] = copy.deepcopy(receipt)
                checked = set()
                for key in study.fault_reuse:
                    chain_ids = set()
                    while key in study.fault_reuse and key not in checked:
                        if key in chain_ids:
                            raise InputValidationError("고장 계산의 출처가 순환 참조합니다.")
                        chain_ids.add(key)
                        key = study.fault_reuse[key]["reused_from_run"]
                    checked.update(chain_ids)
            archived_tasks = ((run["kind"], run["task"]) for run in study.runs)
            for kind, task in chain(study.tasks.items(), archived_tasks):
                for parent, ref in task.get("sources", {}).items():
                    if (parent not in PARENTS.get(kind, set())
                            or _single_run(study.runs, ref)["kind"] != parent):
                        raise InputValidationError("저장된 분석 참조가 올바르지 않습니다.")
            for c in doc["choices"]:
                run = _single_run(study.runs, c["run_id"])
                if (c["action"] not in ("adopt", "reject", "defer", "withdraw") or
                        c["target"] not in choices_for(run) or not c["reason"].strip() or
                        not isinstance(c["time"], str) or
                        (c["action"] == "withdraw" and c["target"] not in study.current_choices(run["id"]))):
                    raise InputValidationError("결정 이력이 실행 기록과 일치하지 않습니다.")
                study.choices.append(copy.deepcopy(c))
        except (KeyError, TypeError, AttributeError, IndexError) as exc:
            raise InputValidationError(f"설계 연구 자료의 필드 또는 형식 오류 ({exc})") from exc
        return study

    @classmethod
    def from_file_document(cls, path, document, raw, *, checkpoint=None):
        """Validate parsed file contents and remember the precise bytes for the save conflict check."""
        study = cls.from_dict(document, checkpoint=checkpoint)
        study._saved_files[Path(path).resolve()] = hashlib.sha256(raw).hexdigest()
        return study

    @classmethod
    def load(cls, path):
        raw = Path(path).read_bytes()
        return cls.from_file_document(path, parse_json(raw.decode("utf-8-sig")), raw)

    def save(self, path, *, create=False):
        path = Path(path).resolve()
        data = checked_json(self.to_dict()) + "\n"
        # Hold a short adjacent lock over compare-and-replace, including on Windows.
        lock = path.with_name("." + path.name + ".saving")
        try:
            handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise InputValidationError(f"다른 저장 작업이 진행 중입니다 ({lock.name}).") from None
        try:
            os.close(handle)
            if create and path.exists():
                raise InputValidationError("같은 이름의 연구 파일이 있습니다.", field="file")
            if path in self._saved_files:
                now = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
                if now != self._saved_files[path]:
                    raise InputValidationError("파일이 다른 세션에서 변경되었습니다. 다른 이름으로 저장하거나 다시 여세요.")
            write_file(path, data)
            self._saved_files[path] = hashlib.sha256(data.encode()).hexdigest()
            return path
        finally:
            lock.unlink(missing_ok=True)


def experiment_from_requirement(study):
    """Carry a point requirement to the experiment using the units and ports that the engine evaluated."""
    run = study.latest("requirement")
    if run is None or study.impact(run) or not run["result"].get("record"):
        raise InputValidationError("현재 요구를 먼저 평가하세요.")
    body = run["task"]["input"]
    req = body["requirement"]
    record = run["result"]["record"]
    interpreted = record["requirement"]
    raw_conditions = req["conditions"]
    normalized = interpreted["conditions"]
    unsupported = []
    if run["result"]["scope"] != "static" or req.get("duration") is not None:
        unsupported.append("지속시간 또는 미지정 시간 범위")
    if req.get("operator", "achieve") != "achieve" or req.get("band") is not None:
        unsupported.append("토크 허용대")
    if normalized["Vdc_quantifier"] != "at_point":
        unsupported.append("연속 전압 범위")
    if len(record["conditions"]) != 1 or any(
            normalized[k] is None and record["conditions"][0]["scenario"].get(k) is not None
            for k in ("magnet_temp_C", "winding_temp_C")):
        unsupported.append("여러 온도 또는 운전 조건에 대한 보장")
    if raw_conditions.get("initial_state") is not None or raw_conditions.get("switching_frequency") is not None:
        unsupported.append("지정 초기 상태 또는 스위칭 주파수")
    if body.get("ratings") or body.get("error_budget") or req.get("exclusions"):
        unsupported.append("정격·오차 예산·제외 조건")
    if unsupported:
        raise InputValidationError("단일 정적 비교로 옮길 수 없는 조건이 있습니다. " + ", ".join(unsupported))
    port = raw_conditions["Vdc"]["port"]
    voltage = (record["source_coupling"]["V_oc_V"][0] if port == "battery_ocv" else
               normalized["Vdc_V_inverter_dc_terminal"])
    point = {"id": interpreted["req_id"], "speed_rpm": normalized["speed_rpm_mechanical"],
             "shaft_torque_Nm": interpreted["target_Nm"], "voltage_V": voltage, "voltage_port": port}
    for key in ("winding_temp_C", "magnet_temp_C", "coolant_temp_C"):
        if normalized[key] is not None:
            point[key] = normalized[key]
    experiment = {"points": [point], "candidates": [{"id": "기준안", "changes": {}, "reason": "현재 제품과 요구의 기준점"}],
                  "objectives": {"system_loss_W": "min", "current_margin_A": "max"}}
    proposal = run["result"].get("proposed_comparison")
    if proposal:
        experiment["candidates"].append(copy.deepcopy(proposal["candidate"]))
    if port == "battery_ocv":
        experiment["source_model"] = copy.deepcopy(body["source_model"])
    previous = study.tasks.get("experiment", {})
    sources = previous.get("sources", {})
    prior = _single_run(study.runs, sources["requirement"]) if "requirement" in sources else None
    if prior and prior["task"]["input"]["requirement"]["id"] == req["id"]:
        old = previous["input"]
        if len(old.get("points", ())) != 1 or old["points"][0].get("id") != point["id"]:
            raise InputValidationError("기존 실험의 운전점 구성이 바뀌었습니다. 연결할 운전점을 명시하세요.")
        old_point = old["points"][0]
        if old_point.get("voltage_port") != port:
            raise InputValidationError("전압 측정 단자가 바뀌었습니다. 설계 실험의 단자와 전원 모델을 함께 확인하세요.")
        prior_temperatures = prior["result"]["record"]["requirement"]["conditions"]
        for key in ("winding_temp_C", "magnet_temp_C", "coolant_temp_C"):
            additional = old_point.get(key)
            if additional is not None and additional != prior_temperatures[key]:
                if key in point and point[key] != additional:
                    raise InputValidationError("요구와 실험에서 지정한 온도가 다릅니다. 비교할 고정 조건을 선택하세요.",
                                               field=key)
                point[key] = additional
        if old.get("winding_thermal") and "winding_temp_C" in point:
            raise InputValidationError("권선 온도를 고정한 요구입니다. 기존 열 평형 모델과의 비교 조건을 명시하세요.")
        experiment = {**copy.deepcopy(old), "points": [point]}
        if port == "battery_ocv":
            old_source = prior["task"]["input"].get("source_model")
            if old.get("source_model") == old_source:
                experiment["source_model"] = copy.deepcopy(body["source_model"])
            elif old_source != body["source_model"] and old.get("source_model") != body["source_model"]:
                raise InputValidationError("요구와 실험의 전원 모델이 각각 변경됐습니다. 비교할 모델을 선택하세요.")
        study.set_task("experiment", experiment, previous["question"], {**sources, "requirement": run["id"]})
    else:
        study.set_task("experiment", experiment, sources={"requirement": run["id"]})


def apply_correlated_source(study):
    run = study.latest("correlation")
    task = study.tasks.get("experiment")
    if run is None or study.impact(run) or not run["result"].get("source_model"):
        raise InputValidationError("유효 범위와 독립 검증이 확인된 단일 OCV 전원 모델이 필요합니다.")
    if not task or not any(p.get("voltage_port") == "battery_ocv" for p in task["input"].get("points", [])):
        raise InputValidationError("OCV 운전점이 있는 설계 실험을 먼저 준비하세요.")
    body = {**task["input"], "source_model": copy.deepcopy(run["result"]["source_model"])}
    study.set_task("experiment", body, task["question"], {**task.get("sources", {}), "correlation": run["id"]})

def system_from_offer(study, *, default_question=None):
    """Carry the entire evaluated RFQ forward. Any later customer edit invalidates the linked comparison."""
    run = study.latest("offer")
    if not run or study.impact(run):
        raise InputValidationError("현재 고객 RFQ를 먼저 계산하세요.")
    previous = study.tasks.get("system", {})
    body = copy.deepcopy(previous.get("input", {}))
    body["offer"] = {k: copy.deepcopy(v) for k,v in run["task"]["input"].items() if k != "commercial"}
    body.setdefault("candidates", [{"name": body["offer"]["design"]["name"]}])
    study.set_task("system", body, previous.get("question", default_question), sources={"offer":run["id"]}, basis=run["result"]["rfq_id"])
