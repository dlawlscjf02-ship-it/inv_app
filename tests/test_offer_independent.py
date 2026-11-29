"""The external supplier acceptance program must operate through the package's public entry points."""
import json
from pathlib import Path
import subprocess
import sys


def test_independent_supplier_acceptance(tmp_path):
    verifier = Path(__file__).resolve().parents[1] / "verification" / "supplier_acceptance.py"
    output = tmp_path / "acceptance.json"
    subprocess.run([sys.executable, str(verifier), "--output", str(output)], check=True)
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["customer_handoff"]["stale_issue_blocked"]
    assert report["integrated"]["motoring_combined_verdict"] == "FAIL"
    assert report["private_revenue"]["status"] == "CONDITIONAL_TARGET"
