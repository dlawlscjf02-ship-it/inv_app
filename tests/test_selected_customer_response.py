"""A public candidate response must reproduce the chosen system product and the current customer contract."""
import copy
import json
from dataclasses import replace
from pathlib import Path

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.project import builtin_project
from traction_workbench.studies.customer_response import candidate_customer_html
from traction_workbench.studies.offer_review import standalone_customer_html
from traction_workbench.studies.rfq_scope import exclusion_record
from traction_workbench.studies.supplier_offer import example_offer
from traction_workbench.studies.system_design import candidate_scope_approval
from traction_workbench.studies.workbook import Study, fingerprint, system_from_offer

CLAUSE = "Insulation resistance between the HV terminals and chassis shall exceed 100 MΩ"


def comparison(open_clause=False):
    project = builtin_project()
    offer = example_offer("inverter")
    offer.update(customer="Synthetic buyer", supplier="Reference supplier", rfq_id="Q-400", revision="C")
    offer["design"]["name"] = "BASE600"
    offer["lines"][0]["text"] = "Phase current shall be 200 A peak."
    if open_clause:
        offer["lines"][0]["text"] += " " + CLAUSE + "."
    study = Study(project)
    study.set_task("offer", offer)
    study.run("offer")
    system_from_offer(study)
    task = study.tasks["system"]
    for peak in (120, 250):
        drive = json.loads((Path(__file__).parents[1] / "examples/drives/synthetic_ipmsm_declared_units.json").read_text())
        drive["inverter"].update(inverter_id=f"INV-{peak}", current_limit={"value": peak, "unit": "A", "basis": "fundamental_peak"})
        revised = replace(project.with_section("drive", drive), id=f"Hardware-{peak}", revision="3")
        candidate = {"name": f"ALT{peak}", "supplier": f"Supplier {peak}", "project": revised.to_dict(),
                     "inverter": {"frequency_range_Hz": [20, 1200], "basis": f"Frequency certificate {peak}/3"}}
        task["input"]["candidates"].append(candidate)
    return study


def test_exact_supplier_and_current_rating_survive_reopen_in_both_languages(tmp_path):
    s = comparison()
    system = s.run("system")
    s.decide(system["id"], "adopt", "ALT250", "PRIVATE engineering rationale")
    source = tmp_path / "current.twb-study.json"
    s.save(source)
    original = source.read_bytes()
    s = Study.load(source)
    for name, actual, limit, expected in (("BASE600", 200, 600, "PASS"), ("ALT120", 200, 120, "FAIL"), ("ALT250", 200, 250, "PASS")):
        r = next(c for c in system["result"]["candidates"] if c["name"] == name)
        for lang in ("en", "ko"):
            h = candidate_customer_html(s, s.latest("system"), name, lang)
            assert h.startswith(f'<!doctype html><html lang="{lang}">')
            assert name in h and expected in h and r["configuration_sha256"] in h
            assert f'data-path="result.lines[0].checks[0].actual">{actual}.' in h
            assert f'data-path="result.lines[0].checks[0].limit">{limit}.' in h
            assert "PRIVATE" not in h and "Phase current shall be 200 A peak." in h
            if lang == "en":
                assert "leading and lagging" in h and "typical device curves" in h
                assert "Motor torque and axle output" in h and "outside the supplied HV DC terminals" in h
            if name != "BASE600":
                assert f"Supplier {limit}" in h and f"INV-{limit}" in h and f"Frequency certificate {limit}/3" in h
                assert "Reference supplier" not in h and "BASE600" not in h
    reference = standalone_customer_html(s, s.latest("offer"), "en")
    assert "BASE600" in reference and "Reference supplier" in reference and "ALT250" not in reference
    assert source.read_bytes() == original


def test_scope_evidence_is_bound_to_one_product_and_one_verbatim_requirement():
    s = comparison(open_clause=True)
    spec = s.tasks["system"]["input"]
    requirements, candidates = spec["offer"], spec["candidates"]
    capable = candidates[-1]
    document = "Customer agreement SC-12 rev C §3"
    receipt = candidate_scope_approval(requirements, capable, s.project, "OP-1", CLAUSE, document)
    capable["scope_exclusions"] = [receipt]
    candidates[1]["scope_exclusions"] = [copy.deepcopy(receipt)]
    run = s.run("system")
    for name, state in (("BASE600", "UNKNOWN"), ("ALT120", "FAIL"), ("ALT250", "PASS")):
        h = candidate_customer_html(s, run, name, "en")
        assert f'Selected candidate system result · <strong class="verdict {state.lower()}">{state}' in h
        assert CLAUSE in h and (("Customer-approved scope exclusion" in h) == (name == "ALT250"))
        if name == "ALT250":
            assert document in h
        else:
            assert "Unassessed original customer clause" in h and document not in h
    capable["offer_changes"] = {"inverter_current_peak_A": 201}
    with pytest.raises(InputValidationError, match="Inputs changed"):
        candidate_customer_html(s, run, "ALT250", "en")
    revised = s.run("system")
    h = candidate_customer_html(s, revised, "ALT250", "en")
    assert "Unassessed original customer clause" in h and "Customer-approved scope exclusion" not in h
    assert "inverter_current_peak_A" in h


def test_stale_parent_foreign_selection_and_resealed_wrong_rating_cannot_export():
    s = comparison()
    recorded = s.run("system")
    with pytest.raises(InputValidationError, match="exact name"):
        candidate_customer_html(s, recorded, "ALT", "en")
    s.tasks["offer"]["input"]["revision"] = "D"
    with pytest.raises(InputValidationError, match="Inputs changed"):
        candidate_customer_html(s, recorded, "ALT250", "en")
    s.tasks["offer"]["input"]["revision"] = "C"
    product = s.project
    s.project = replace(product, revision="after-technical-review")
    with pytest.raises(InputValidationError, match="revision changed"):
        candidate_customer_html(s, recorded, "ALT250", "en")
    s.project = product
    tampered = copy.deepcopy(recorded)
    tampered["result"]["candidates"][-1]["lines"][0]["checks"][0]["limit"] = 600
    s.runs[-1] = tampered
    with pytest.raises(InputValidationError, match="digest"):
        candidate_customer_html(s, tampered, "ALT250", "en")
    tampered["id"] = fingerprint({k:v for k,v in tampered.items() if k != "id"})
    with pytest.raises(InputValidationError, match="differs from the replay"):
        candidate_customer_html(s, tampered, "ALT250", "en")


def test_system_regen_cap_cannot_disappear_behind_a_passing_shaft_rfq():
    s = Study(builtin_project())
    offer = example_offer("drive_unit")
    offer["lines"][0].update(shaft_speed_rpm=1500, shaft_torque_Nm=-70, text="Motor shaft 1500 rpm, -70 N·m.")
    s.set_task("offer", offer)
    assert s.run("offer")["result"]["verdict"] == "PASS"
    system_from_offer(s)
    s.tasks["system"]["input"]["candidates"] = [{"name": "Controlled product", "regen_limit_Nm": 65}]
    run = s.run("system")
    response = candidate_customer_html(s, run, "Controlled product", "en")
    assert 'Selected candidate system result · <strong class="verdict fail">FAIL' in response
    assert 'RFQ requirements result</b> · <strong class="verdict pass">PASS' in response
    assert "Regen torque magnitude limit (N·m)" in response and "65" in response



@pytest.mark.parametrize(("lang", "label", "count_one", "count_zero"), [
    ("en", "Customer-approved exclusions", "1", "0"), ("ko", "고객 합의 제외", "1건", "0건"),
])
def test_verdict_discloses_applied_scope_once_with_rows_and_customer_document(lang, label, count_one, count_zero):
    s = comparison(open_clause=True)
    base = s.tasks["offer"]["input"]
    long_clause = CLAUSE + " under the full sequence of individually witnessed environmental, thermal and mechanical acceptance tests"
    template = base["lines"][0]
    template["text"] = "Phase current shall be 200 A peak. " + long_clause + "."
    base["lines"].append({**template, "id": "OP-2"})
    doc = "Buyer scope act §18"
    for line in base["lines"]:
        signed = exclusion_record(long_clause, doc, base, line)
        line["scope_exclusions"] = [signed, copy.deepcopy(signed)]
    run = s.run("offer")
    assert run["result"]["verdict"] == "PASS"
    original = standalone_customer_html(s, run, lang)
    system_from_offer(s)
    comparison_run = s.run("system")
    candidate = candidate_customer_html(s, comparison_run, "ALT250", lang)
    for report in (original, candidate):
        start = report.index('<div id="scope-disposition">')
        end = report.index("</div>", start)
        summary = report[start:end]
        assert f"{label}</b> · {count_one}<" in summary and summary.count(doc) == 1
        assert "OP-1, OP-2" in summary and long_clause[:80] in summary and "…" in summary
        assert '<section id="line-0">' in report[end:] and long_clause in report[end:]
        assert report.rfind("PASS", 0, start) > 0
    base["revision"] = "C2"
    stale = standalone_customer_html(s, s.run("offer"), lang)
    start = stale.index('<div id="scope-disposition">')
    summary = stale[start:stale.index("</div>",start)]
    assert f"{label}</b> · {count_zero}<" in summary and doc not in summary
    assert s.latest("offer")["result"]["verdict"] == "UNKNOWN"
