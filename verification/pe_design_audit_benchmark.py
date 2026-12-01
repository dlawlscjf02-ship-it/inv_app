"""Three alternating pairs of fresh processes on one Linux CPU for a fixed 24-by-3 inverse RFQ workload."""

import argparse
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("baseline", type=Path)
    p.add_argument("release", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--cpu", type=int, default=max(os.sched_getaffinity(0)))
    a = p.parse_args()
    os.sched_setaffinity(0, {a.cpu})
    script = Path(__file__).with_name("pe_design_audit.py").resolve()
    all_rows = []
    with tempfile.TemporaryDirectory() as tmp:
        for pair, order in enumerate(((0, 1), (1, 0), (0, 1)), 1):
            for idx in order:
                root = (a.baseline, a.release)[idx].resolve()
                file = Path(tmp) / "one.json"
                env = {
                    **os.environ,
                    "PYTHONPATH": str(root / "src"),
                    "OPENBLAS_NUM_THREADS": "1",
                    "OMP_NUM_THREADS": "1",
                    "MKL_NUM_THREADS": "1",
                }
                subprocess.run(
                    [sys.executable, str(script), "benchmark", "--out", str(file)],
                    check=True,
                    env=env,
                    cwd=root,
                    capture_output=True,
                )
                raw = json.loads(file.read_text())
                all_rows.append(
                    {"pair": pair, "code": ("baseline", "release")[idx], **raw}
                )
    assert (
        len({r["engineering_semantics"] for r in all_rows})
        == len({r["input_digest"] for r in all_rows})
        == 1
    )
    assert all(
        r["n_point_decisions"] == 72
        and r["n_components"] == 24
        and not r["environment"]["worktree_status"]
        for r in all_rows
    )
    summary = {}
    for label in ("baseline", "release"):
        data = [r for r in all_rows if r["code"] == label]
        times = [r["wall_s"] for r in data]
        summary[label] = {
            "sha": data[0]["environment"]["revision"],
            "wall_median_s": statistics.median(times),
            "wall_range_s": [min(times), max(times)],
            "maximum_peak_process_RSS_KiB": max(
                r["process_peak_RSS_KiB"] for r in data
            ),
        }
    receipt = {
        "scope": "Identical 72-point supplier inverse study. Time encloses inverse_design.evaluate only. Peak process RSS includes interpreter and imports. No UI, repair, test plan, real dataset or shift utilization in this timing.",
        "summary": summary,
        "host": platform.platform(),
        "affinity": [a.cpu],
        "order": "old/new, new/old, old/new; each fresh interpreter",
        "workload_hash": all_rows[0]["input_digest"],
        "equal_engineering_semantic_digest": all_rows[0]["engineering_semantics"],
        "observations": all_rows,
    }
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
