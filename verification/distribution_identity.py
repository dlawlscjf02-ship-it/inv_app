"""Check the delivered PyInstaller bundle against Git objects, independently of working-tree conversions."""

import argparse
import hashlib
import io
import json
import subprocess
from pathlib import Path
from zipfile import ZipFile


def check(bundle, repo):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args])

    revision = git("rev-parse", "HEAD").decode("ascii").strip()
    package = "src/traction_workbench/"
    inputs = "TractionWorkbench/_internal/"
    archive = git("archive", "--format=zip", revision, package, "examples/", "reference/")
    code = hashlib.sha256()
    counts = {"python_sources": 0, "customer_examples": 0, "matlab_templates": 0, "reference_files": 0}
    mismatches = []
    with ZipFile(io.BytesIO(archive)) as tree, ZipFile(bundle) as frozen:
        stamp = json.loads(frozen.read(inputs + "traction_workbench/_build_info.json"))
        for name in sorted(tree.namelist()):
            if name.endswith("/"):
                continue
            if name.startswith(package) and name.endswith(".py"):
                code.update(name[len(package):].encode("utf-8") + b"\0")
                code.update(hashlib.sha256(tree.read(name)).digest())
                counts["python_sources"] += 1
                continue
            if name.startswith("examples/"):
                member, group = name, "customer_examples"
            elif name.startswith("reference/"):
                member, group = name, "reference_files"
            elif name.startswith(package + "mathworks/matlab/"):
                member, group = name[len("src/"):], "matlab_templates"
            else:
                continue
            counts[group] += 1
            try:
                delivered = frozen.read(inputs + member)
            except KeyError:
                mismatches.append({"path": name, "reason": "missing"})
            else:
                if delivered != tree.read(name):
                    mismatches.append({"path": name, "reason": "different bytes"})
    if stamp["source_sha256"] != code.hexdigest():
        mismatches.append({"path": "traction_workbench/_build_info.json", "reason": "Python source digest"})
    if stamp["source_revision"] != revision or stamp["dirty"] is not False:
        mismatches.append({"path": "traction_workbench/_build_info.json", "reason": "revision or dirty checkout"})
    return {"revision": revision, "bundle": bundle.name, "build_stamp": stamp,
            "git_source_sha256": code.hexdigest(), "files_checked": counts, "mismatches": mismatches}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    args = parser.parse_args()
    result = check(args.bundle, args.repo)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"{result['revision'][:12]}: {result['files_checked']}, {len(result['mismatches'])} mismatches")
    return int(bool(result["mismatches"]))


if __name__ == "__main__":
    raise SystemExit(main())
