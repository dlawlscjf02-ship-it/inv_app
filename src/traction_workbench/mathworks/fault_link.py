"""Read a company fault inventory and bind a reviewed timed injection to a native protection study."""
from __future__ import annotations

import copy
import json
import math
import re
from pathlib import Path

from ..errors import InputValidationError
from ..files import write_file
from ..studies.workbook import Study, fingerprint

INVENTORY_SCHEMA = "twb-company-fault-inventory/1"
BINDING_SCHEMA = "twb-company-fault-binding/1"
KEY_FIELDS = ("model", "element", "name")


def project_basis(project):
    origins = [f"{k}={project.sections[k].provenance.get('origin', 'undeclared')}"
               for k in ("drive", "controller", "fault_sim") if project.has(k)]
    return f"{project.label} ({project.origin}, {', '.join(origins)})"


def _text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise InputValidationError("expected non-empty text", field=field)
    return value


def _rows(value, field):
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise InputValidationError("expected an array of objects", field=field)
    return value


def _time(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise InputValidationError("expected a finite, nonnegative time", field=field)
    return value


def inspect_inventory(doc):
    if not isinstance(doc, dict) or doc.get("schema") != INVENTORY_SCHEMA:
        raise InputValidationError(f"expected {INVENTORY_SCHEMA}", field="schema")
    if doc.get("origin") not in ("MATLAB_INVENTORY", "SYNTHETIC_FIXTURE"):
        raise InputValidationError("declare the inventory origin", field="origin")
    arch = _text(doc.get("architecture_model"), "architecture_model")
    _text(doc.get("revision"), "revision")
    _text(doc.get("release"), "release")
    issues = doc.get("issues")
    if not isinstance(issues, list) or not all(isinstance(s, str) for s in issues):
        raise InputValidationError("expected an array of export diagnostics", field="issues")
    issues = list(issues)
    tables = doc.get("tables")
    if not isinstance(tables, dict):
        raise InputValidationError("expected the System Composer tables", field="tables")
    counts = {k: len(_rows(rows, f"tables.{k}")) for k, rows in tables.items()}
    for key in ("components", "ports", "connections"):
        if key not in tables:
            issues.append(f"System Composer table not exported: {key}")
    models, faults, seen = {}, [], set()
    for model in _rows(doc.get("models"), "models"):
        owner = _text(model.get("name"), "models.name")
        status = model.get("status")
        if owner in models or status not in ("READ", "NOT_READ"):
            raise InputValidationError("duplicate model or invalid inspection status", field=owner)
        models[owner] = status
        entries = _rows(model.get("faults"), f"{owner}.faults")
        if status == "NOT_READ":
            if entries:
                raise InputValidationError("an uninspected model cannot supply faults", field=owner)
            issues.append(f"{owner}: {_text(model.get('detail'), 'detail')}")
            continue
        if not re.fullmatch(r"[0-9a-f]{64}", str(model.get("file_sha256", ""))):
            raise InputValidationError("saved model SHA-256 required", field=owner)
        for f in entries:
            key = (owner, _text(f.get("element"), "element"), _text(f.get("name"), "name"))
            if key in seen:
                raise InputValidationError("ambiguous model/element/fault identity", field=str(key))
            seen.add(key)
            trigger = _text(f.get("trigger"), "trigger")
            if type(f.get("has_behavior")) is not bool:
                raise InputValidationError("expected a boolean", field="has_behavior")
            if trigger == "Timed" and f.get("start_s") is not None:
                _time(f.get("start_s"), "start_s")
            elif f.get("start_s") is not None:
                raise InputValidationError("only a Timed trigger has a scheduled start", field="start_s")
            faults.append({"model": owner, **{k: f[k] for k in ("element", "name", "trigger", "has_behavior")},
                           "domain": _text(f.get("domain", "Undeclared"), "domain"), "start_s": f.get("start_s")})
    if arch not in models:
        issues.append(f"Architecture model outside fault inventory: {arch}")
    return {"status": "PARTIAL" if issues else "READ_WITHIN_SCOPE", "origin": doc["origin"], "architecture_model": arch,
            "revision": doc["revision"], "release": doc["release"], "inventory_sha256": fingerprint(doc),
            "table_counts": counts, "models": models, "faults": faults, "issues": issues}


def bind_fault(doc, project, key, scenario, rationale):
    return _bind_reviewed_fault(inspect_inventory(doc), project, key, scenario, rationale)


def _bind_reviewed_fault(review, project, key, scenario, rationale):
    if review["architecture_model"] not in review["models"] or "components" not in review["table_counts"]:
        raise InputValidationError("architecture inventory unavailable", field="architecture_model")
    if not isinstance(key, dict) or set(key) != set(KEY_FIELDS):
        raise InputValidationError("identify the model, element and named fault", field="source")
    fault = next((f for f in review["faults"] if all(f[k] == key[k] for k in KEY_FIELDS)), None)
    if fault is None:
        raise InputValidationError("fault not found at this model element", field="source")
    if fault["trigger"] != "Timed" or not fault["has_behavior"]:
        raise InputValidationError("this screening path requires a Timed fault with assigned behavior", field="source")
    _text(rationale, "mapping rationale")
    required = ("drive", "dc_source", "dc_link", "controller", "fault_sim")
    missing = [section for section in required if not project.has(section)]
    if missing:
        raise InputValidationError("missing project sections: " + ", ".join(missing), field="project")
    if not isinstance(scenario, dict) or "example" in scenario:
        raise InputValidationError("provide the resolved scenario", field="scenario")
    speed = scenario.get("speed_rpm")
    if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not math.isfinite(speed):
        raise InputValidationError("declare the initial mechanical speed [rpm]", field="speed_rpm")
    torque, request = scenario.get("torque_Nm"), scenario.get("request")
    if request is None:
        if isinstance(torque, bool) or not isinstance(torque, (int, float)) or not math.isfinite(torque):
            raise InputValidationError("declare signed shaft torque [N*m] or a request profile", field="request")
    elif torque is not None or not isinstance(request, dict) or not request:
        raise InputValidationError("choose a shaft torque or a resolved request profile", field="request")
    injections = _rows(scenario.get("faults"), "scenario.faults")
    if len(injections) != 1:
        raise InputValidationError("select one reviewed injection for this binding", field="scenario.faults")
    _text(injections[0].get("kind"), "fault kind")
    t_ms = _time(injections[0].get("t_ms"), "scenario.faults.t_ms")
    scheduled_ms = 1000.0 * _time(fault["start_s"], "start_s")
    if (not math.isfinite(scheduled_ms) or (t_ms == 0) != (scheduled_ms == 0)
            or abs(t_ms - scheduled_ms) > math.ulp(max(t_ms, scheduled_ms))):
        raise InputValidationError("MATLAB time [s] differs from the scenario injection time [ms]", field="start_s")
    if _time(scenario.get("horizon_ms"), "horizon_ms") <= t_ms:
        raise InputValidationError("the observation horizon must extend beyond injection", field="horizon_ms")
    body = {"schema": BINDING_SCHEMA, "inventory_sha256": review["inventory_sha256"],
            "project_sha256": project.digest(), "source": dict(key), "scenario": copy.deepcopy(scenario),
            "rationale": rationale}
    return {**body, "binding_sha256": fingerprint(body)}


def save_new_json(document, path):
    path = Path(path)
    lock = path.with_name("." + path.name + ".saving")
    try:
        with lock.open("x"):
            pass
    except FileExistsError:
        raise InputValidationError("another process is writing this file", field="file") from None
    try:
        if path.exists():
            raise InputValidationError("choose a new JSON file", field="file")
        write_file(path, json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    finally:
        lock.unlink(missing_ok=True)


def prepare_screen(doc, binding, project):
    if not isinstance(binding, dict) or binding.get("schema") != BINDING_SCHEMA:
        raise InputValidationError(f"expected {BINDING_SCHEMA}", field="binding")
    original = {k: v for k, v in binding.items() if k != "binding_sha256"}
    if fingerprint(original) != binding.get("binding_sha256"):
        raise InputValidationError("binding content changed; review the mapping again", field="binding")
    review = inspect_inventory(doc)
    if binding.get("inventory_sha256") != review["inventory_sha256"] or binding.get("project_sha256") != project.digest():
        raise InputValidationError("inventory or Python project changed; review the mapping again", field="revision")
    expected = _bind_reviewed_fault(review, project, binding.get("source"), binding.get("scenario"), binding.get("rationale"))
    if expected != binding:
        raise InputValidationError("binding does not match its reviewed fields", field="binding")
    source = binding["source"]
    scope = " · ".join([review["status"], *review["issues"]])
    basis = (f"Python screening | {doc['origin']} · {doc['architecture_model']} @ {doc['revision']} ({doc['release']}) | "
             f"{source['model']} · {source['element']} · {source['name']} | "
             f"inventory SHA-256 {binding['inventory_sha256']} | binding SHA-256 {binding['binding_sha256']} | "
             f"inventory: {scope} | "
             f"Python project: {project_basis(project)} | mapping: {binding['rationale']} | "
             "Simulink / Simscape: NOT_RUN | hardware: NOT_RUN")
    study = Study(project)
    study.set_task("protection", {"scenario": binding["scenario"]}, basis=basis)
    return study


def screen_to_file(doc, binding, project, destination):
    if Path(destination).exists():
        raise InputValidationError("choose a new study file", field="file")
    study = prepare_screen(doc, binding, project)
    run = study.run("protection")
    study.save(destination, create=True)
    return run["id"]
