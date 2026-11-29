"""RFQ deliverables must trace exact port quantities without disclosing the sales ledger."""
import copy
from html.parser import HTMLParser
from math import sqrt

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.project import Project, builtin_project
from traction_workbench.studies.business_case import example_revenue, revenue_template
from traction_workbench.studies.charging_offer import parked_example
from traction_workbench.studies.offer_review import METRICS, build, offer_choices, standalone_customer_html
from traction_workbench.studies.review import at_path, html_report
from traction_workbench.studies.supplier_offer import example_offer
from traction_workbench.studies.workbook import Study


class Ledger(HTMLParser):
    def __init__(self, document):
        super().__init__()
        self.values = {}
        self.tags = []
        self.path = None
        self.feed(document)

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        if tag == "span":
            self.path = dict(attrs).get("data-path")

    def handle_endtag(self, tag):
        if tag == "span":
            self.path = None

    def handle_data(self, text):
        if self.path:
            self.values[self.path] = self.values.get(self.path, "") + text


def saved(body, project=None):
    s = Study(project or builtin_project())
    s.set_task("offer", body, question="PRIVATE-study-question")
    return s, s.run("offer")


@pytest.mark.parametrize("boundary,metric", [
    ("inverter", "ac_power_W"), ("drive_unit", "motor_torque_Nm"),
    ("e_axle", "output_power_W"), ("integrated", "lv_input_power_W"),
])
def test_customer_paths_keep_all_technical_quantities_and_same_replay(boundary, metric, tmp_path):
    body = example_offer(boundary)
    body["lines"][0]["next_test"] = "시료 2대로 이 운전점에서 전력계를 대조한다."
    s, run = saved(body)
    internal = build(run)
    assert internal["status"] == "PASS" and offer_choices(run) == [run["result"]["offered_design"]]
    assert all(at_path(run["result"], x["path"]) == x["value"] for x in internal["rows"])
    s.save(tmp_path / "stored.twb-study.json")
    opened = Study.load(tmp_path / "stored.twb-study.json")
    result = standalone_customer_html(opened, opened.latest("offer"))
    assert result == standalone_customer_html(s, run)
    assert run["id"] in result and body["rfq_id"] in result and "RFQ 개정 A" in result
    assert body["lines"][0]["next_test"] in result and body["lines"][0]["evidence_ref"] in result
    line = run["result"]["lines"][0]
    ledger = Ledger(result)
    assert metric in line["metrics"]
    for key, value in line["metrics"].items():
        assert key in METRICS, f"public label and units required for {key}"
        assert ledger.values[f"result.lines[0].metrics.{key}"] == ("미확정" if value is None else str(value))
    for i, check in enumerate(line["checks"]):
        assert check["label"] in result
        assert f"result.lines[0].checks[{i}].actual" in ledger.values
        assert f"result.lines[0].checks[{i}].limit" in ledger.values
    assert run["result"]["qualification"] in result and "합성 예시 자료" in result


def test_customer_fields_are_allowlisted_and_escaped_while_internal_ledger_remains_actionable():
    body = example_offer("inverter")
    body["customer"] = "구매 <script>견적</script>"
    body["commercial"] = example_revenue()
    body["commercial"]["open"][0]["id"] = "PRIVATE-RFQ-deal"
    body["commercial"]["confirmed"][0]["source"] = "PRIVATE-PO-evidence"
    doc = builtin_project().to_dict()
    doc["project"]["note"] = "PRIVATE-engineering-notes"
    doc["sections"]["module"]["provenance"]["source"] = "PRIVATE-source-path"
    doc["sections"]["module"]["provenance"]["origin"] = "measured"
    s, run = saved(body, Project.from_dict(doc))
    s.decide(run["id"], "defer", offer_choices(run)[0], "PRIVATE-discount-approval")
    reply = standalone_customer_html(s, run)
    assert "PRIVATE-" not in reply and "KRW" not in reply and "commercial" not in reply
    assert "script" not in Ledger(reply).tags and "&lt;script&gt;" in reply
    assert "실측 기반 입력 자료" in reply and "정격 보증에는" in reply
    assert run["result"]["qualification"] in reply
    rows = build(run)["rows"]
    assert any(r["value"] == "PRIVATE-PO-evidence" for r in rows)
    assert any("다른 RFQ 전량" in r["label"] and r["value"] == 40 for r in rows)
    assert any("인도 상한 수량" in r["label"] and r["value"] == 120 for r in rows)
    assert "PRIVATE-discount-approval" in html_report(s)
    assert all(at_path(run["result"], r["path"]) == r["value"] for r in rows)


def test_missing_revenue_does_not_downgrade_technical_pass_and_missing_price_stays_unknown():
    body = {**example_offer("inverter"), "commercial": revenue_template()}
    s, run = saved(body)
    rows = build(run)["rows"]
    assert run["result"]["commercial"]["status"] == "UNKNOWN" and build(run)["status"] == "PASS"
    assert any(r["value"] is None for r in rows if r["path"][:2] == ["commercial", "rows"])
    assert "commercial" not in standalone_customer_html(s, run)


def test_parked_charge_public_ports_priority_and_internal_scope_without_free_text():
    body = parked_example()
    body["customer"], body["design"]["name"] = "고객사", "시료 A"
    s = Study(builtin_project())
    s.set_task("offer", body, basis="합성 자료 · PRIVATE-annotation")
    run = s.run("offer")
    view = build(run)
    assert "AC 입력 6 kW" in view["observation"] and "배터리 충전 4 kW" in view["observation"]
    assert "LV 출력 1.4 kW" in view["observation"] and "변환·도통 손실 0.6 kW" in view["observation"]
    assert "감속기 출력축" not in view["observation"] and "PASS" not in view["summary"]
    assert view["next"] == body["lines"][0]["next_test"]
    assert [row["path"][-1] for row in view["rows"][:4]] == ["verdict", "grid_input_power_W", "battery_charge_power_W", "lv_output_power_W"]
    reply = standalone_customer_html(s, run)
    assert "RFQ 조건 · 합성 예제" in reply and "PRIVATE-" not in reply
    assert "전력 분배 장치 (PDU)" in reply and "정차 AC 충전" in reply
    ledger = Ledger(reply)
    line = run["result"]["lines"][0]
    for key, value in line["metrics"].items():
        assert ledger.values[f"result.lines[0].metrics.{key}"] == str(value)
    assert line["metrics"]["dc_power_W"] == -4000 and line["metrics"]["battery_charge_power_W"] == 4000
    # Site current limit and OBC rating are distinct inputs. The site limit alone becomes binding.
    body["lines"][0]["charge"]["grid_max_line_current_rms_A"] = 8.
    body["lines"][0]["text"] = body["lines"][0]["text"].replace("16 A", "8 A")
    s.set_task("offer", body)
    failed = build(s.run("offer"))
    assert failed["status"] == "FAIL" and "계통의 선전류" in failed["observation"]
    assert failed["rows"][0]["value"] == "FAIL" and failed["rows"][2]["value"] == 8.
    assert failed["rows"][1]["value"] == pytest.approx(6000 / (sqrt(3) * 400 * .95))
    del body["obc"]
    s.set_task("offer", body)
    partial = build(s.run("offer"))
    assert partial["status"] == "FAIL" and "무손실" in partial["observation"]
    assert partial["rows"][1]["value"] == pytest.approx((4000 + 1400) / (sqrt(3) * 400 * .95))


def test_empty_rfq_and_request_classification():
    body = example_offer("drive_unit")
    body.update(lines=[], customer="고객사", design={"name": "시료", "changes": {}})
    s, run = saved(body)
    assert build(run)["status"] == "INPUT_REQUIRED"
    reply = standalone_customer_html(s, run)
    assert "평가할 고객 요구와 운전점이 필요합니다" in reply
    assert "RFQ 조건 · 입력된 RFQ" in reply and "합성 예시 자료" in reply


def test_customer_export_requires_a_current_saved_revision_and_compatible_verdict():
    s, run = saved(example_offer("inverter"))
    bad = copy.deepcopy(run)
    bad["result"]["lines"][0]["checks"] = []
    with pytest.raises(InputValidationError, match="근거"):
        build(bad)
    changed = copy.deepcopy(s.tasks["offer"]["input"])
    changed["revision"] = "B"
    changed["lines"][0]["phase_current_peak_A"] = 900.
    changed["lines"][0]["text"] = changed["lines"][0]["text"].replace("200 A", "900 A")
    s.set_task("offer", changed)
    with pytest.raises(InputValidationError, match="재계산"):
        standalone_customer_html(s, run)
    revised = s.run("offer")
    with pytest.raises(InputValidationError, match="현재 RFQ"):
        standalone_customer_html(s, run)
    assert build(revised)["status"] == "FAIL"
    html = standalone_customer_html(s, revised)
    assert "RFQ 개정 B" in html and "요구 위반 (FAIL)" in html
    assert any("900" in v for k, v in Ledger(html).values.items() if k.endswith(".actual"))
    del changed["lines"][0]["dc_terminal_V"]
    s.set_task("offer", changed)
    missing = s.run("offer")
    assert build(missing)["status"] in ("UNKNOWN", "INPUT_REQUIRED")
    assert not any(".metrics.dc_power_W" in k for k in Ledger(standalone_customer_html(s, missing)).values)


def test_rendered_report_traces_combined_ports_and_prints(tmp_path, monkeypatch):
    # Qt ships with the desktop app. The separate browser capture also exercises print CSS and narrow viewports.
    qt = pytest.importorskip("PySide6.QtGui")
    widgets = pytest.importorskip("PySide6.QtWidgets")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = widgets.QApplication.instance() or widgets.QApplication([])
    s, run = saved(example_offer("integrated"))
    html = standalone_customer_html(s, run)
    doc = qt.QTextDocument()
    doc.setHtml(html)
    rendered = doc.toPlainText()
    assert "고객 RFQ 기술 검토서" in rendered and "순 DC" in rendered
    assert str(run["result"]["lines"][0]["metrics"]["lv_input_power_W"]) in rendered
    assert "PRIVATE-" not in rendered
    filename = tmp_path / "customer.pdf"
    writer = qt.QPdfWriter(str(filename))
    doc.print_(writer)
    app.processEvents()
    assert filename.read_bytes().startswith(b"%PDF-") and filename.stat().st_size > 8000
