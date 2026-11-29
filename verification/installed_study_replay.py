"""Check a delivered study with the installed CLI, outside the source checkout.

Accepts a .twb-study.json or a handover ZIP containing exactly one such file.
Writes one entry per archived run and exits unsuccessfully on a numerical or
decision mismatch. Distinct implementation identities remain visible.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
import zipfile
from pathlib import Path


def read_study(path: Path) -> bytes:
    if not zipfile.is_zipfile(path):
        return path.read_bytes()
    with zipfile.ZipFile(path) as archive:
        names = [name for name in archive.namelist() if name.endswith(".twb-study.json")]
        if len(names) != 1:
            raise ValueError(f"expected one study in {path}, found {len(names)}")
        return archive.read(names[0])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path, help="installed twb console executable")
    parser.add_argument("study", type=Path, help="saved study or handover ZIP")
    parser.add_argument("output", type=Path, help="JSON verification report")
    args = parser.parse_args()
    cli = str(args.cli.resolve())
    source = read_study(args.study)
    runs = json.loads(source)["runs"]
    if not runs:
        raise ValueError("the study has no runs to compare")

    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop("TWB_SPEC_DIR", None)
    results = []
    with tempfile.TemporaryDirectory(prefix="twb-installed-review-") as work:
        study = Path(work) / "delivered.twb-study.json"
        study.write_bytes(source)
        for record in runs:
            completed = subprocess.run([cli, "study", "replay", str(study), record["id"]], cwd=work,
                                       env=env, capture_output=True, text=True, timeout=300)
            try:
                result = json.loads(completed.stdout)
            except (ValueError, TypeError):
                result = {"equal_observations": False, "error": completed.stderr or completed.stdout}
            results.append({"kind": record["kind"], "input_run": record["id"],
                            "exit": completed.returncode, **result})
        if study.read_bytes() != source:
            raise RuntimeError("replay modified the delivered study")
    passed = all(r["exit"] == 0 and r.get("equal_observations") is True for r in results)
    report = {"passed": passed, "archived_runs": len(runs), "runs": results}
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{sum(r.get('equal_observations') is True for r in results)}/{len(runs)} archived results reproduced")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
