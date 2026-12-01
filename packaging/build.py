#!/usr/bin/env python3
"""Build the distributable application folder and zip, then self-test the frozen build.

    pip install -e ".[gui,build]"
    python packaging/build.py            # -> dist/TractionWorkbench/ and dist/TractionWorkbench-<ver>-<os>-<arch>.zip

Steps: Windows version resource -> PyInstaller (one-folder, GUI + console exe) -> frozen self-test
(``twb selftest``: every page, verdicts of the built-in examples, golden acceptance, PDF report) -> zip.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def version_resource(ver: str) -> None:
    parts = [int(x) for x in ver.split(".")[:3]] + [0]
    t = tuple(parts[:4])
    (ROOT / "packaging" / "version_info.txt").write_text(f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(filevers={t}, prodvers={t}, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'Traction Workbench'),
      StringStruct('FileDescription', 'Traction Workbench - inverter/motor feasibility and decision workbench'),
      StringStruct('FileVersion', '{ver}'),
      StringStruct('InternalName', 'TractionWorkbench'),
      StringStruct('OriginalFilename', 'TractionWorkbench.exe'),
      StringStruct('ProductName', 'Traction Workbench'),
      StringStruct('ProductVersion', '{ver}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
""", encoding="utf-8")


def verify_fault_coverage(cli: Path, run, work: Path) -> dict:
    """Exercise the installed sample and check its two different waveforms with the shipped executable."""
    sample = cli.parent / "_internal" / "examples" / "rfq" / "regen_points.json"
    study = work / "points.twb-study.json"
    run("new", str(study))
    run("run", str(study), "system", "--input", str(sample))
    initial = json.loads(study.read_text(encoding="utf-8"))["runs"][-1]
    if initial["result"]["passing"] != ["A"] or initial["result"]["untested_regen_points"] != ["HIGH"]:
        raise RuntimeError("The installed example did not identify the untested high-torque point")
    run("cover", str(study))
    run("run", str(study), "system")
    doc = json.loads(study.read_text(encoding="utf-8"))
    joint = doc["runs"][-1]
    row = joint["result"]["candidates"][0]
    receipt = doc["fault_reuse"][joint["id"]]
    if (row["nominal"] != "PASS" or row["status"] != "FAIL" or row["fault"]["limiting_line_id"] != "HIGH"
            or receipt["reused_from_run"] != initial["id"] or receipt["reused_fault_cases"] != [["A", "LOW"]]
            or receipt["computed_fault_cases"] != [["A", "HIGH"]]):
        raise RuntimeError("The installed console lost the scope, verdict or source of the selected points")
    peaks = {}
    for point in ("LOW", "HIGH"):
        wave = work / (point + ".twb-study.json")
        run("trajectory", str(study), "A", str(wave), "--line", point)
        case = row["fault"]["cases"][point]
        record = json.loads(wave.read_text(encoding="utf-8"))["runs"][-1]
        peaks[point] = record["result"]["metrics"]["v_dc_max_V"]
        if (peaks[point] != case["fine"]["peak_V"] or joint["id"] not in record["task"]["basis"]
                or point not in record["task"]["basis"]):
            raise RuntimeError(f"The installed {point} waveform disagrees with the archived fault case")
    limit = joint["result"]["fault_condition"]["limit_V"]
    replay = json.loads(run("replay", str(study), joint["id"]))
    if not (peaks["LOW"] < limit < peaks["HIGH"] and replay["identical_record"] and replay["equal_observations"]):
        raise RuntimeError("A fresh replay failed to reproduce the decision at both operating points")
    spec = joint["task"]["input"]
    spec["candidates"].append({**spec["candidates"][0], "name": "B", "debounce_ms": .2})
    design = work / "changed-design.json"
    design.write_text(json.dumps(spec), encoding="utf-8")
    run("run", str(study), "system", "--input", str(design))
    run("refine", str(study), "0")
    run("run", str(study), "system")
    refined = json.loads(study.read_text(encoding="utf-8"))["runs"][-1]["result"]
    edge, = refined["resolved_debounce_intervals"]
    if (refined["next_tests"] or edge["low_consecutive_samples"] != 4 or edge["high_consecutive_samples"] != 5
            or edge["low"][1] != "PASS" or edge["high"][1] != "FAIL"):
        raise RuntimeError("The frozen optimizer missed the adjacent passing and failing debounce counts")
    pulses = {}
    service = work / "customer-output.json"
    service.write_text(json.dumps({"mode": "sensor_pulse", "port": "motor_shaft", "target_Nm": -80.,
                                   "tolerance_Nm": 5., "prehold_ms": .25, "observe_ms": 10.,
                                   "max_interruption_ms": .5, "max_sample_gap_ms": .05,
                                   "basis": "Synthetic customer continuity acceptance at the HIGH motor shaft point."}),
                       encoding="utf-8")
    for name, expected in (("B", True), (edge["low"][2], False)):
        path = work / f"pulse-{len(pulses)}.twb-study.json"
        run("trajectory", str(study), name, str(path), "--line", "HIGH", "--sensor-pulse", "170", ".25", "-1",
            "--output-service", str(service))
        record = json.loads(path.read_text(encoding="utf-8"))["runs"][-1]
        observation = record["result"]["sensor_pulse"]
        reproduced = json.loads(run("replay", str(path), record["id"]))
        service_result = record["result"]["output_service"]
        if service_result["status"] != "FAIL" or service_result["evidence"]["longest_interruption_bounds_ms"][0] <= .5:
            raise RuntimeError("The frozen study missed the measured model torque interruption")
        if (observation["status"] != "OBSERVED" or observation["detected"] != expected
                or observation["bridge_changed"] != expected or not reproduced["identical_record"]):
            raise RuntimeError("The frozen voltage-pulse study failed the detection, physical-state or replay check")
        pulses[name] = {"observation": observation, "customer_torque": service_result["evidence"], "replay": reproduced}
    return {"limit_V": limit, "peaks_V": peaks, "joint": row["status"], "limiting_point": "HIGH",
            "execution": receipt, "replay": replay, "debounce_boundary": edge, "sensor_pulses": pulses}


def verify_duty_library(study, path, sample, work):
    """Receive original traces, check two new RFQs and transfer evidence into a second study."""
    for design in ("C30", "C140"):
        study("duty-record", str(path), str(sample / f"{design}-35s.json"), str(sample / f"{design}-35s.csv"))
    library = work / "team.twb-duty-library.json"
    stored = json.loads(study("duty-library", str(path), "save", str(library)))
    second = work / "next-rfq.twb-study.json"
    study("new", str(second), "--example", "duty_envelope")
    study("duty-library", str(second), "attach", str(library))
    observed = {}
    for seconds in (30, 40):
        query = json.loads(study("duty-query", str(second), f"RFQ-{seconds}", "--condition",
                                 str(sample / f"rfq-{seconds}s.json")))
        rows = {d["design"]: d for d in query["query"]["designs"]}
        expected = "PASS" if seconds == 30 else "UNKNOWN"
        if (rows["C30"]["observed"] != expected or rows["C140"]["observed"] != "FAIL"
                or rows["C30"]["model"] != "PASS" or any(r["physical"] != "UNKNOWN" for r in rows.values())):
            raise RuntimeError(f"The acquisition library gave inconsistent evidence at {seconds} s: {rows}")
        observed[seconds] = rows
    replay = json.loads(study("replay", str(second), query["run_id"]))
    if stored["captures"] != 2 or not replay["identical_record"]:
        raise RuntimeError("The second product study could not reproduce the transferred evidence")
    return {"library": stored["sha256"], "capture_count": stored["captures"], "queries": observed, "replay": replay}


def verify_pe_decisions(cli: Path, out: Path, env: dict) -> None:
    """Make the distributed executable solve and reopen the PE catalogue, bus, evidence and test-card examples."""
    with tempfile.TemporaryDirectory(dir=out) as name:
        path = Path(name) / "pe.twb-study.json"
        kinds = ("inverse_design", "bus_energy", "peak_evidence", "decision_campaign", "duty_envelope")
        def study(*args):
            return subprocess.run([str(cli), "study", *args], cwd=name, env=env, check=True, stdout=subprocess.PIPE).stdout
        study("new", str(path), *(arg for kind in kinds for arg in ("--example", kind)))
        for kind in kinds:
            study("run", str(path), kind)
        saved = json.loads(path.read_text(encoding="utf-8"))
        runs = {r["kind"]: r for r in saved["runs"]}
        bus = runs["bus_energy"]["result"]["candidates"][0]["runs"][0]
        campaign = runs["decision_campaign"]["result"]
        if (runs["inverse_design"]["result"]["feasible"] != ["M140 / I280 / G9 / C30"]
                or abs(bus["available_headroom_J"] - 90.625) > 1e-9 or bus["status"] != "FAIL"
                or runs["peak_evidence"]["result"]["status"] != "UNKNOWN"
                or campaign["status"] != "EVIDENCE_REQUIRED" or campaign["scheduled_min"] != 20):
            raise RuntimeError("Frozen PE decisions disagree with the synthetic controls")
        for record in runs.values():
            replay = json.loads(study("replay", str(path), record["id"]))
            if not replay["identical_record"]:
                raise RuntimeError("The installed executable could not replay " + record["kind"])
        duty = verify_duty_library(study, path, cli.parent / "_internal" / "examples" / "duty", Path(name))
        (out / "duty-envelope.json").write_text(json.dumps(duty, indent=2, ensure_ascii=False), encoding="utf-8")
        verify_rfq_repair(study, Path(name), cli.parent / "_internal" / "examples" / "duty", out)
        (out / "pe-decisions.json").write_text(json.dumps({k: r["id"] for k, r in runs.items()}, indent=2), encoding="utf-8")


def verify_rfq_repair(study, work, sample, out):
    """Use only shipped commands and inputs. Lose the original RFQ or the 155 A clamp and this check fails."""
    path, fork = work / "customer.twb-study.json", work / "derived.twb-study.json"
    strong, weak = "M140 / I280 / G9 / C30", "M140 / I280 / G9 / C140"
    study("new", str(path), "--example", "inverse_design")
    study("run", str(path), "inverse_design")
    study("envelope", str(path), weak, strong, "--alternative-limit-A", "155")
    repair = json.loads(study("duty-repair", str(path), "--policy", str(sample / "current-policy.json")))["repairs"]
    option, = repair["design_options"]
    if option["change"]["to"] != 235 or option["after"]["joint_status"] != "PASS":
        raise RuntimeError("Minimum passing grid setting did not honor the original high-speed RFQ line")
    plan = json.loads(study("duty-plan", str(path), "--settings", str(sample / "bench-time.json")))["test_plan"]
    card = plan["cards"][0]
    meta, headers = work / "bench.json", work / "wave.csv"
    study("duty-template", str(path), card["design_id"], card["id"], str(meta), "--csv-header", str(headers))
    record = json.loads(meta.read_text(encoding="utf-8"))
    if record["unit_id"] != card["specimen_id"] or headers.read_text(encoding="utf-8") != record["samples_csv"]:
        raise RuntimeError("Measurement handover changed the specimen or the requested channels")
    before = path.read_bytes()
    applied = json.loads(study("duty-apply", str(path), option["id"], "--out", str(fork)))
    decision = json.loads(study("duty-decision", str(fork)))["decision"]
    replay = json.loads(study("replay", str(fork), applied["run_id"]))
    if (not replay["identical_record"] or path.read_bytes() != before or decision["physical_fit_ids"]
            or decision["model_fit_ids"] != [option["target_id"]]):
        raise RuntimeError("Reopened control variant does not reproduce its model-only customer decision")
    receipt = {"control_A_peak": option["change"]["to"], "target": option["target_id"], "run": applied["run_id"],
               "decision": decision, "budget": plan["budget"], "specimen": record["unit_id"], "replay": replay}
    (out / "customer-decision.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")


def verify_system_selection(cli: Path, out: Path, env: dict) -> None:
    """Use the distributed console, including its file and replay entry points."""
    with tempfile.TemporaryDirectory(dir=out) as name:
        work = Path(name)
        study = work / "system.twb-study.json"
        wave = work / "selected.twb-study.json"

        def run(*args):
            return subprocess.run([str(cli), "study", *args], cwd=work, env=env,
                                  stdout=subprocess.PIPE, check=True).stdout

        run("new", str(study), "--example", "system")
        run("run", str(study), "system")
        record = json.loads(study.read_text(encoding="utf-8"))["runs"][-1]
        rows = record["result"]["candidates"]
        statuses = [row["status"] for row in rows]
        if statuses != ["FAIL", "PASS", "FAIL", "FAIL"]:
            raise RuntimeError(f"Unexpected synthetic system selection: {statuses}")
        replay = json.loads(run("replay", str(study), record["id"]))
        if not (replay["equal_observations"] and replay["identical_record"]):
            raise RuntimeError(f"Frozen study did not reproduce its saved record: {replay}")
        selected = rows[1]
        response = out / "selected-customer-response.html"
        run("offer", str(study), str(response), "--candidate", selected["name"], "--language", "en")
        report = response.read_text(encoding="utf-8")
        if any(value not in report for value in (
                '<html lang="en">', "Selected candidate system result", escape(selected["name"]),
                selected["project"]["project_digest"], record["result"]["customer_requirements_sha256"],
                record["id"], "RFQ requirements result", "Customer-approved exclusions</b> · 0")):
            raise RuntimeError("The customer response could not be traced to the selected product and original RFQ")
        run("trajectory", str(study), selected["name"], str(wave))
        trajectory = json.loads(wave.read_text(encoding="utf-8"))["runs"][-1]["result"]
        peak = trajectory["metrics"]["v_dc_max_V"]
        if peak != selected["fault"]["fine"]["peak_V"]:
            raise RuntimeError(f"Selected trajectory disagrees with the system comparison: {peak} V")
        run("refine", str(study), "0")
        run("run", str(study), "system")
        doc = json.loads(study.read_text(encoding="utf-8"))
        refined = doc["runs"][-1]
        receipt = doc["fault_reuse"][refined["id"]]
        point = record["result"]["fault_condition"]["line_id"]
        if (receipt["reused_from_run"] != record["id"] or receipt["reused_fault_cases"] != [[r["name"], point] for r in rows]
                or receipt["computed_fault_cases"] != [[refined["result"]["candidates"][-1]["name"], point]]):
            raise RuntimeError("Adding a design did not retain the four original physical cases")
        operating_points = verify_fault_coverage(cli, run, work)
        evidence = {"system_run": record["id"], "replay": replay, "selected": selected["name"],
                    "customer_response": {"file": response.name, "language": "en", "status": selected["status"],
                                          "project_sha256": selected["project"]["project_digest"],
                                          "requirements_sha256": record["result"]["customer_requirements_sha256"]},
                    "refinement": receipt, "operating_points": operating_points,
                    "selected_trajectory_peak_V": peak,
                    "candidates": [{"name": row["name"], "nominal": row["nominal"], "joint": row["status"],
                                    "peak_V": row["fault"]["fine"]["peak_V"]} for row in rows]}
        (out / "system-selection.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Frozen system selection: {len(rows)} candidates, identical replay, selected trajectory {peak:.3f} V")
        print(f"Frozen fault coverage: {operating_points['peaks_V']}, one additional solve, joint FAIL, identical replay")


def main() -> int:
    from traction_workbench import __version__ as ver
    win = sys.platform.startswith("win")
    if win:
        version_resource(ver)
    dist = ROOT / "dist"
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--distpath", str(dist),
                    "--workpath", str(ROOT / "build" / "pyinstaller"), str(ROOT / "packaging" / "traction_workbench.spec")],
                   check=True, cwd=ROOT)
    app_dir = dist / "TractionWorkbench"
    cli = app_dir / ("twb.exe" if win else "twb")
    out = ROOT / "build" / "selftest"
    shutil.rmtree(out, ignore_errors=True)
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    r = subprocess.run([str(cli), "acceptance"], env=env, cwd=ROOT / "build")
    if r.returncode != 0:
        print("frozen acceptance failed", file=sys.stderr)
        return r.returncode
    r = subprocess.run([str(cli), "selftest", str(out)], env=env, cwd=ROOT / "build")
    if r.returncode != 0:
        print(f"frozen self-test failed (see {out / 'selftest.json'})", file=sys.stderr)
        return r.returncode
    verify_system_selection(cli, out, env)
    verify_pe_decisions(cli, out, env)
    arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(platform.machine().lower(), platform.machine())
    osname = "windows" if win else ("macos" if sys.platform == "darwin" else "linux")
    zpath = dist / f"TractionWorkbench-{ver}-{osname}-{arch}.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p in sorted(app_dir.rglob("*")):
            z.write(p, Path("TractionWorkbench") / p.relative_to(app_dir))
    print(f"built {app_dir} and {zpath} ({zpath.stat().st_size / 2**20:.1f} MB); frozen self-test passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
