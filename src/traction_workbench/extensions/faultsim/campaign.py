"""Campaigns: many causal runs from one base scenario, and what they establish - and what they do not.

A campaign varies declared axes of the scenario (operating point, request, fault size and time, initial electrical
angle, tolerance corners, design variants through ``overrides``) on a grid or a seeded random sample.  Every run is a
complete causal simulation judged against the project's requirements.  The campaign reports

* per run: the verdict of every requirement, the peaks (|i_phase|, v_dc, charging current, torque), the first
  detection and FDTI / FRTI / FHTI of the FSRs - each from ONE trajectory;
* worst cases per quantity WITH the run that produced it (a worst FHTI is one run's FHTI; the sum of the worst FDTI
  and the worst FRTI from different runs is reported only as a bound, labelled as such, never as a trajectory);
* failure boundaries: between two neighbouring grid points with different verdicts the boundary is bracketed by
  bisection along that axis (optional, extra runs), reported as an interval, not a point;
* sensitivity: per axis, how much each quantity moves along that axis (grid: the mean over the other axes of the
  range along it; random: Spearman rank correlation);
* counterexamples: every failing run as a record that can be saved, reloaded and re-run: the full scenario, the
  project identity (section digests), the code version, the verdicts and the metrics.  A re-run on a project whose
  relevant sections changed is marked stale before its verdict is compared.

Scope.  A PASS over the explored set is a statement about those runs only; the continuous region between the
samples is not established by sampling (the behaviour is discontinuous at reaction thresholds, as the boundary
search shows).  A FAIL in any run is a valid counterexample for the scenario it names.
"""

from __future__ import annotations

import copy
import datetime as _dt
import hashlib
import itertools
import json
import math
import subprocess
from pathlib import Path

import numpy as np

from ...errors import InputValidationError
from ...files import load_json_file, write_file
from ... import progress
from .safety import FAIL, NA, PASS, UNKNOWN, evaluate

SCHEMA = "twb-fault-counterexamples/1"
RELEVANT_SECTIONS = ("drive", "dc_source", "dc_link", "controller", "driveline", "fault_sim")
METRICS = ("i_phase_peak_A", "v_dc_max_V", "v_dc_min_V", "i_bat_charge_max_A", "T_shaft_max_Nm", "T_shaft_min_Nm",
           "i_d_min_A", "T_brake_peak_Nm", "first_detection_ms", "FDTI_ms", "FRTI_ms", "FHTI_ms")


# ------------------------------------------------------------------------------------------ scenario paths

def set_path(sc: dict, path: str, value) -> dict:
    """A copy of the scenario with one value set: ``speed_rpm``, ``request.T1_Nm``, ``faults.0.t_ms``,
    ``faults.0.params.value``, ``tolerances.CS_A.gain_err`` (the key after tolerances / overrides is taken whole)."""
    sc = copy.deepcopy(sc)
    keys = str(path).split(".")
    if keys[0] in ("tolerances", "overrides"):
        sc.setdefault(keys[0], {})[".".join(keys[1:])] = value
        return sc
    node = sc
    for i, k in enumerate(keys):
        last = i == len(keys) - 1
        if isinstance(node, list):
            if not k.isdigit() or int(k) >= len(node):
                raise InputValidationError(f"campaign axis {path}: no list item {k}", field=f"axes.{path}")
            if last:
                node[int(k)] = value
            else:
                node = node[int(k)]
        else:
            if last:
                node[k] = value
            else:
                node = node.setdefault(k, {})
    return sc


def get_path(sc: dict, path: str):
    keys = str(path).split(".")
    if keys[0] in ("tolerances", "overrides"):
        return (sc.get(keys[0]) or {}).get(".".join(keys[1:]))
    node = sc
    for k in keys:
        if isinstance(node, list):
            node = node[int(k)]
        else:
            node = (node or {}).get(k)
    return node


def _count(value, field, minimum=1):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise InputValidationError(f"expected an integer >= {minimum}", field=field)
    return value


def axis_values(ax: dict, limit: int = 400) -> list:
    if ax.get("values") is not None:
        vals = list(ax["values"])
    elif ax.get("range") is not None:
        lo, hi = (float(v) for v in ax["range"])
        n = _count(ax.get("n", 5), "axes.n")
        if not math.isfinite(lo) or not math.isfinite(hi) or lo > hi or n > limit:
            raise InputValidationError("invalid range or number of points exceeds the campaign limit", field="axes")
        vals = [lo + (hi - lo) * i / max(1, n - 1) for i in range(n)]
    else:
        raise InputValidationError(f"axis {ax.get('path')} needs values or range", field="axes")
    if not vals:
        raise InputValidationError(f"axis {ax.get('path')} has no values", field="axes")
    if any(isinstance(v, float) and not math.isfinite(v) for v in vals):
        raise InputValidationError("axis values must be finite", field="axes")
    return vals


# ------------------------------------------------------------------------------------------ identity

def code_identity() -> dict:
    """The software a result came from: version, git commit and whether the package source differed from that commit
    (``dirty``: modified or new files under the package; None without git)."""
    from ... import __version__
    commit = dirty = None
    try:
        root = Path(__file__).resolve().parents[4]
        r = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True,
                           timeout=5)
        if r.returncode == 0:
            commit = r.stdout.strip() or None
            s = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--",
                                str(Path(__file__).resolve().parents[2])], capture_output=True, text=True, timeout=5)
            if s.returncode == 0:
                dirty = bool(s.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        commit = dirty = None
    package = Path(__file__).resolve().parents[2]
    fingerprint = hashlib.sha256()
    files = sorted(package.rglob("*.py"))
    for path in files:
        fingerprint.update(path.relative_to(package).as_posix().encode() + b"\x00")
        fingerprint.update(hashlib.sha256(path.read_bytes()).digest())
    return {"version": __version__, "commit": commit, "dirty": dirty,
            "source_sha256": fingerprint.hexdigest() if files else None}


def code_comparison(then, now):
    """True = changed, False = identical, None = older/packaged evidence cannot identify the code."""
    then = then or {}
    if then.get("version") != now.get("version"):
        return True
    if then.get("source_sha256") and now.get("source_sha256"):
        return then["source_sha256"] != now["source_sha256"]
    a, b = then.get("commit"), now.get("commit")
    if not a or not b:
        return None
    if not a.startswith(b) and not b.startswith(a):
        return True
    if then.get("dirty") is False and now.get("dirty") is False:
        return False
    if (then.get("dirty"), now.get("dirty")) in ((True, False), (False, True)):
        return True
    return None


def project_identity(project) -> dict:
    return project.identity([n for n in RELEVANT_SECTIONS if project.has(n)] + (
        ["fault_sim"] if not project.has("fault_sim") else []))


def stale_against(record: dict, project) -> list:
    """Sections (and the project itself) whose content changed since the record was made."""
    used = (record.get("project") or {})
    if not used:
        return ["<no identity>"]
    return project.stale_sections(used)


# ------------------------------------------------------------------------------------------ one run

def run_one(product, scenario: dict, keep_trace: bool = False) -> dict:
    """Build, simulate and judge one scenario on a product (``configure.ProductData``); a compact result (the full
    result on request)."""
    from .configure import build_setup
    from .engine import simulate
    setup, reqs, info = build_setup(product, scenario)
    res = simulate(setup)
    ev = evaluate(res, reqs, setup)
    s = res.summary
    fsr_t = next((f["timeline"] for f in ev["fsr"] if f["timeline"].get("FHTI") is not None),
                 next((f["timeline"] for f in ev["fsr"] if f["timeline"].get("t_D") is not None), None))
    ms = lambda v: None if v is None else 1e3 * float(v)          # noqa: E731
    first = s.get("first_detection")
    metrics = {"i_phase_peak_A": s["i_phase_peak_A"], "v_dc_max_V": s["v_dc_max_V"], "v_dc_min_V": s["v_dc_min_V"],
               "i_bat_charge_max_A": s["i_bat_charge_max_A"], "T_shaft_max_Nm": s["T_shaft_max_Nm"],
               "T_shaft_min_Nm": s["T_shaft_min_Nm"], "i_d_min_A": s["i_d_min_A"],
               "T_brake_peak_Nm": s["T_brake_max_Nm"], "first_detection_ms": ms(first["t"]) if first else None,
               "FDTI_ms": ms(fsr_t.get("FDTI")) if fsr_t else None, "FRTI_ms": ms(fsr_t.get("FRTI")) if fsr_t else None,
               "FHTI_ms": ms(fsr_t.get("FHTI")) if fsr_t else None}
    verdicts = {r["id"]: r["verdict"] for r in ev["tsr"]}
    verdicts.update({f["id"]: f["verdict"] for f in ev["fsr"]})
    verdicts.update({g["id"]: g["inverter_evidence"] for g in ev["sg"]})
    details = {r["id"]: r.get("detail", "") for r in ev["tsr"]}
    out = {"status": res.status, "stop_reason": res.stop_reason, "verdicts": verdicts, "details": details,
           "metrics": metrics, "first_detection": first, "zeno": s.get("zeno"),
           "energy_relative_residual": s["energy"]["relative_residual"]}
    if keep_trace:
        out.update(result=res, evaluation=ev, setup=setup, info=info)
    return out


def _overall(verdicts: dict) -> str:
    vs = [v for v in verdicts.values() if v != NA]
    if FAIL in vs:
        return FAIL
    if UNKNOWN in vs:
        return UNKNOWN
    return PASS if vs else NA


def counterexample_record(product, scenario: dict, run: dict, note: str = "", *, code=None) -> dict:
    code = code or code_identity()
    project = project_identity(product.project)
    body = {"scenario": scenario, "verdicts": run["verdicts"], "metrics": run["metrics"], "code": code, "project": project}
    rid = hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:12]
    return {"id": rid, "created": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
            "scenario": copy.deepcopy(scenario), "project": project, "code": code,
            "verdicts": dict(run["verdicts"]), "failing": sorted(k for k, v in run["verdicts"].items() if v == FAIL),
            "metrics": dict(run["metrics"]), "status": run["status"], "stop_reason": run["stop_reason"],
            "note": note or "failing run of a fault-simulation campaign / study"}


def rerun_record(product, record: dict) -> dict:
    """Re-run a saved counterexample on the current project and code: stale inputs are reported first, then the
    verdicts and metrics are compared (a reproduction is the same verdicts and metrics within 1e-6 relative)."""
    stale = stale_against(record, product.project)
    code_now = code_identity()
    run = run_one(product, record["scenario"])
    same_v = run["verdicts"] == record.get("verdicts")
    diffs = {}
    for k, v in (record.get("metrics") or {}).items():
        w = run["metrics"].get(k)
        if v is None or w is None:
            if v != w:
                diffs[k] = (v, w)
        elif not math.isfinite(v) or not math.isfinite(w) or abs(w - v) > 1e-6 * max(1.0, abs(v)):
            diffs[k] = (v, w)
    same_outputs = same_v and not diffs
    changed = code_comparison(record.get("code"), code_now)
    return {"record": record["id"], "stale_sections": stale, "code_then": record.get("code"), "code_now": code_now,
            "code_changed": changed, "same_outputs": same_outputs,
            "reproduced": same_outputs and not stale, "verdicts_now": run["verdicts"], "metric_changes": diffs,
            "still_failing": sorted(k for k, v in run["verdicts"].items() if v == FAIL),
            "statement": ("inputs changed since the record (" + ", ".join(stale) + ")" if stale else
                          "matching verdicts and metrics on the same inputs" if same_outputs else
                          "different verdicts or metrics on the same project inputs") +
                         ("; implementation changed" if changed else "; implementation matches" if changed is False
                          else "; original implementation identity cannot be confirmed")}


def save_records(path, records: list) -> None:
    write_file(path, json.dumps({"schema": SCHEMA, "records": records}, indent=1, allow_nan=False))


def load_records(path) -> list:
    d = load_json_file(path)
    if not isinstance(d, dict) or d.get("schema") != SCHEMA:
        raise InputValidationError(f"not a counterexample file ({SCHEMA})", field="file")
    records = d.get("records")
    if not isinstance(records, list) or not all(isinstance(r, dict) and isinstance(r.get("id"), str)
                                               and isinstance(r.get("scenario"), dict) for r in records):
        raise InputValidationError("invalid counterexample records", field="records")
    return records


# ------------------------------------------------------------------------------------------ the campaign

def run_campaign(product, spec: dict) -> dict:
    """Run a campaign: ``{"base": scenario, "axes": [{"path", "values" | "range" + "n"}], "mode": "grid" |
    "random", "n_random", "seed", "boundary_refinements", "requirements": [ids to track, default all]}``."""
    base = copy.deepcopy(spec.get("base") or {})
    axes = list(spec.get("axes") or [])
    if not axes:
        raise InputValidationError("a campaign needs at least one axis", field="axes")
    paths = [a.get("path") for a in axes]
    if any(not isinstance(p, str) or not p.strip() for p in paths) or len(set(paths)) != len(paths):
        raise InputValidationError("campaign axes need distinct, nonempty paths", field="axes")
    mode = spec.get("mode", "grid")
    limit = _count(spec.get("max_runs", 400), "max_runs")
    refinements = _count(spec.get("boundary_refinements", 0), "boundary_refinements", minimum=0)
    vals = [axis_values(a, limit) for a in axes]
    count = (math.prod(len(v) for v in vals) if mode == "grid"
             else _count(spec.get("n_random", 20), "n_random"))
    if count > limit:
        raise InputValidationError(f"{count} runs exceed the campaign limit {limit}", field="axes")
    if mode == "grid":
        points = [dict(zip([a["path"] for a in axes], combo)) for combo in itertools.product(*vals)]
    elif mode == "random":
        rng = np.random.default_rng(int(spec.get("seed", 1)))
        points = []
        for _ in range(count):
            p = {}
            for a, v in zip(axes, vals):
                if a.get("range") is not None and a.get("values") is None:
                    lo, hi = (float(x) for x in a["range"])
                    p[a["path"]] = float(lo + (hi - lo) * rng.random())
                else:
                    p[a["path"]] = v[int(rng.integers(len(v)))]
            points.append(p)
    else:
        raise InputValidationError("campaign mode must be grid or random", field="mode")
    tracked = spec.get("requirements") or []
    if not isinstance(tracked, (tuple, list)) or not all(isinstance(q, str) and q for q in tracked):
        raise InputValidationError("requirements must be a list of requirement identifiers", field="requirements")
    minimize = spec.get("minimize_counterexamples", False)
    if not isinstance(minimize, bool):
        raise InputValidationError("expected true or false", field="minimize_counterexamples")
    runs, extra = [], []
    cache = {}

    def execute(sc, point, stage, index):
        try:
            row = run_one(product, sc)
            row["overall"] = _overall(row["verdicts"])
        except InputValidationError as exc:
            row = {"status": "invalid", "stop_reason": str(exc), "verdicts": {}, "details": {}, "metrics": {},
                   "overall": UNKNOWN}
        row.update(index=index, point=point, scenario=sc, stage=stage)
        cache[json.dumps(sc, sort_keys=True)] = row
        return row

    def trial(sc, point, stage):
        key = json.dumps(sc, sort_keys=True)
        if key in cache:
            return cache[key]
        if len(runs) + len(extra) >= limit:
            return None
        with progress.span(1, stage) as sp:
            sp.step()
            row = execute(sc, point, stage, len(runs) + len(extra))
        extra.append(row)
        return row

    with progress.span(len(points), "fault campaign") as sp:
        for i, point in enumerate(points):
            sc = base
            for path, v in point.items():
                sc = set_path(sc, path, v)
            runs.append(execute(sc, point, mode, i))
            sp.step(f"{i + 1}/{len(points)}")
    ids = list(dict.fromkeys(q for row in runs for q in row["verdicts"]))
    missing = [q for q in tracked if q not in ids]
    if ids and missing:
        raise InputValidationError("unknown requirement " + ", ".join(missing), field="requirements")
    out = {"runs": runs, "axes": [{"path": a["path"], "values": v} for a, v in zip(axes, vals)], "mode": mode,
           "base": base, "spec": copy.deepcopy(spec), "project": project_identity(product.project),
           "code": code_identity()}
    out["summary"] = summarize(runs)
    out["sensitivity"] = sensitivity(runs, axes, vals, mode)
    # Explore an expectation per requirement, including transitions masked by a different failing requirement.
    out["boundaries"] = boundaries(runs, axes, vals, mode, refinements, tracked, trial)
    explored = [*runs, *extra]
    out["worst"] = worst_cases(explored)
    selected = tracked or ids
    out["coverage"] = {}
    for q in selected:
        values = [r["verdicts"].get(q) for r in explored]
        out["coverage"][q] = {"pass": values.count(PASS), "fail": values.count(FAIL),
                              "unknown": values.count(UNKNOWN), "not_applicable": values.count(NA),
                              "not_evaluated": values.count(None),
                              "failing_runs": [r["index"] for r in explored if r["verdicts"].get(q) == FAIL]}
    records = {}
    out["reductions"] = []
    for row in explored:
        if row["overall"] != FAIL:
            continue
        record = counterexample_record(product, row["scenario"], row, code=out["code"])
        records[record["id"]] = record
        if not minimize or not row["scenario"].get("faults"):
            continue
        # When no target was chosen, preserve the first failing TSR, never just an aggregate failure.
        targets = [q for q in selected if row["verdicts"].get(q) == FAIL]
        if targets:
            reduced, proof = _reduce_faults(row, targets[0], trial)
            proof["from"] = record["id"]
            witness = counterexample_record(product, reduced["scenario"], reduced, code=out["code"])
            proof["witness"] = witness["id"]
            witness["reduction"] = proof
            records[witness["id"]] = witness
            out["reductions"].append(proof)
    out["counterexamples"] = list(records.values())
    out["extra_runs"] = extra
    n = len(explored)
    nf = sum(r["overall"] == FAIL for r in explored)
    nu = sum(r["overall"] == UNKNOWN for r in explored)
    na = sum(r["overall"] == NA for r in explored)
    out["scope"] = {
        "explored_set": FAIL if nf else UNKNOWN if nu else NA if na == n else PASS,
        "explored_runs": n, "run_budget": limit, "runs_executed": len(runs) + len(extra),
        "explored_text": (f"{nf} of {n} grid/sample and boundary runs fail" if nf else
                          f"{nu} of {n} runs undecided (see their reasons)" if nu else
                          f"{n - na} explored runs pass, {na} have no applicable requirements"),
        "region": "NOT_ESTABLISHED",
        "region_text": "sampling does not bound behaviour between samples. A bracket locates one observed "
                       "transition. Further transitions inside the cell or elsewhere can remain untested."}
    return out


def _reduce_faults(row, requirement, trial):
    """A deletion is accepted only after the same requirement fails on the same project with that fault absent."""
    current = row
    checks = []
    complete = True
    while current["scenario"].get("faults"):
        count = len(current["scenario"]["faults"])
        for idx in range(count):
            sc = copy.deepcopy(current["scenario"])
            removed = sc["faults"].pop(idx)
            candidate = trial(sc, {}, "fault_deletion")
            if candidate is None:
                complete = False
                break
            outcome = candidate["verdicts"].get(requirement, UNKNOWN)
            checks.append({"from_run": current["index"], "run": candidate["index"], "deleted": removed,
                           "verdict": outcome})
            if outcome == FAIL:
                current = candidate
                break
        else:
            break
        if not complete:
            break
    # UNKNOWN or invalid deletion trials cannot prove necessity of a fault.
    final_checks = [x for x in checks if x["from_run"] == current["index"]]
    proven = complete and all(x["verdict"] in (PASS, NA) for x in final_checks)
    return current, {"requirement": requirement, "single_deletion_minimal": proven,
                     "finished": complete, "checks": checks, "remaining_faults": len(current["scenario"].get("faults", []))}


def summarize(runs: list) -> dict:
    req = {}
    for r in runs:
        for k, v in r["verdicts"].items():
            d = req.setdefault(k, {PASS: 0, FAIL: 0, UNKNOWN: 0, NA: 0})
            d[v] = d.get(v, 0) + 1
    return {"n": len(runs), "overall": {v: sum(1 for r in runs if r.get("overall") == v)
                                        for v in (PASS, FAIL, UNKNOWN, NA)},
            "per_requirement": req}


def worst_cases(runs: list) -> dict:
    """Per metric the worst value and the ONE run that produced it (never a combination of runs)."""
    out = {}
    hi = ("i_phase_peak_A", "v_dc_max_V", "i_bat_charge_max_A", "T_shaft_max_Nm", "first_detection_ms", "FDTI_ms",
          "FRTI_ms", "FHTI_ms")
    lo = ("v_dc_min_V", "T_shaft_min_Nm")
    for k in hi + lo:
        cand = [(r["metrics"].get(k), r) for r in runs if r.get("metrics") and r["metrics"].get(k) is not None]
        if not cand:
            continue
        v, r = (max if k in hi else min)(cand, key=lambda c: c[0])
        out[k] = {"value": v, "run": r["index"], "point": r["point"]}
    if "FDTI_ms" in out and "FRTI_ms" in out:
        out["FDTI_plus_FRTI_bound_ms"] = {
            "value": out["FDTI_ms"]["value"] + out["FRTI_ms"]["value"], "run": None, "point": None,
            "note": "sum of worst values from possibly different runs: a bound, not a trajectory; compare with the "
                    "worst FHTI of one run"}
    return out


def _spearman(x, y):
    x, y = np.asarray(x, float), np.asarray(y, float)
    if len(x) < 3 or np.all(x == x[0]) or np.all(y == y[0]):
        return None
    rx, ry = np.argsort(np.argsort(x)), np.argsort(np.argsort(y))
    return float(np.corrcoef(rx, ry)[0, 1])


def sensitivity(runs: list, axes: list, vals: list, mode: str) -> list:
    out = []
    for j, a in enumerate(axes):
        path = a["path"]
        num = all(isinstance(r["point"].get(path), (int, float)) for r in runs)
        for mk in METRICS:
            pts = [(r["point"][path], r["metrics"].get(mk), r) for r in runs
                   if r.get("metrics") and r["metrics"].get(mk) is not None]
            if len(pts) < 2:
                continue
            if mode == "grid":
                groups = {}
                for p, v, r in pts:
                    key = tuple((k, str(r["point"][k])) for k in r["point"] if k != path)
                    groups.setdefault(key, []).append(v)
                ranges = [max(g) - min(g) for g in groups.values() if len(g) > 1]
                if not ranges:
                    continue
                out.append({"axis": path, "metric": mk, "mean_range": float(np.mean(ranges)),
                            "max_range": float(np.max(ranges)), "kind": "range along the axis (others fixed)"})
            elif num:
                rho = _spearman([p for p, _, _ in pts], [v for _, v, _ in pts])
                if rho is not None:
                    out.append({"axis": path, "metric": mk, "spearman": rho, "kind": "rank correlation"})
    return out


def boundaries(runs, axes, vals, mode, refinements, tracked, trial) -> list:
    """Bracket observed transitions for the complete verdict and for each changing requirement."""
    if mode != "grid":
        return []
    out = []
    by_point = {tuple(str(r["point"][a["path"]]) for a in axes): r for r in runs}

    def verdict(row, q):
        return row["overall"] if q is None else row["verdicts"].get(q, UNKNOWN)

    for j, a in enumerate(axes):
        path = a["path"]
        if not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in vals[j]):
            continue
        values = sorted(set(vals[j]))
        for row in runs:
            i = values.index(row["point"][path])
            if i + 1 == len(values):
                continue
            key = [str(row["point"][ax["path"]]) for ax in axes]
            key[j] = str(values[i + 1])
            neighbor = by_point[tuple(key)]
            requirements = tracked or list(dict.fromkeys([*row["verdicts"], *neighbor["verdicts"]]))
            for q in [None, *requirements]:
                low, high = row, neighbor
                if verdict(low, q) == verdict(high, q):
                    continue
                steps = []
                for _ in range(refinements):
                    x = (low["point"][path] + high["point"][path]) / 2.0
                    if x == low["point"][path] or x == high["point"][path]:
                        break
                    candidate = trial(set_path(row["scenario"], path, x), {**row["point"], path: x}, "boundary")
                    if candidate is None:
                        break
                    steps.append(candidate["index"])
                    if verdict(candidate, q) == verdict(low, q):
                        low = candidate
                    else:
                        high = candidate
                lo, hi = low["point"][path], high["point"][path]
                out.append({"axis": path, "requirement": q, "others": {k: v for k, v in row["point"].items()
                                                                       if k != path},
                            "between": [lo, hi], "verdicts": [verdict(low, q), verdict(high, q)],
                            "endpoint_runs": [low["index"], high["index"]], "trials": steps, "extra_runs": len(steps),
                            "statement": f"{q or 'overall'} changes on {path} in [{lo:.6g}, {hi:.6g}]"})
    return out
