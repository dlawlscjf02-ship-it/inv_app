"""The same RFQ and business evidence survive real Qt form edits, cancellation and boundary changes."""

import copy
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialogButtonBox

from traction_workbench.desktop.pages.offer_editor import OfferEditor, edit_offer, offer_summary
from traction_workbench.i18n import language, set_language
from traction_workbench.studies import supplier_offer
from traction_workbench.studies.business_case import example_revenue, revenue_case


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    lang = language()
    set_language("ko")
    yield instance
    set_language(lang)


@pytest.mark.parametrize("kind", ("inverter", "drive_unit", "e_axle", "integrated"))
def test_each_delivery_boundary_round_trips_via_actual_apply_button(app, kind):
    from traction_workbench.project import builtin_project

    current = supplier_offer.example_offer(kind)
    initial = copy.deepcopy(current)
    QTimer.singleShot(
        0, lambda: app.activeModalWidget().findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
    )
    updated = edit_offer(None, current)
    assert current == initial == updated
    assert supplier_offer.run_offer(updated, builtin_project())["verdict"] == "PASS"
    assert "600" in offer_summary(updated) and current["lines"][0]["id"] in offer_summary(updated)
    # Each form makes the actual customer port explicit.
    name = {
        "inverter": "AC 출력",
        "drive_unit": "모터 출력축",
        "e_axle": "감속기 출력축",
        "integrated": "저전압 DC 출력",
    }[kind]
    assert name in offer_summary(updated)


def test_pending_tests_and_partial_inputs_stay_open_in_the_actual_calculation(app):
    from traction_workbench.project import builtin_project

    doc = supplier_offer.example_offer("inverter")
    dlg = OfferEditor(None, doc)
    form = dlg.forms["inverter"]
    row = form.rows[0]
    row.next_test.setText("600 V 시료에서 동시 전력 측정")
    row.operating["phase_current_peak_A"].clear()
    row.operating["signed_power_factor"].setText("0")
    row.scope.setCurrentIndex(row.scope.findData("continuous"))
    new = dlg.values()
    assert "phase_current_peak_A" not in new["lines"][0]
    assert new["lines"][0]["duration_s"] == "continuous"
    assert new["lines"][0]["signed_power_factor"] == 0
    result = supplier_offer.run_offer(new, builtin_project())["lines"][0]
    assert result["verdict"] == "INPUT_REQUIRED"
    assert row.next_test.text() in result["next_actions"]
    assert "200" not in dlg.forms["inverter"].rows[0].operating["phase_current_peak_A"].text()
    assert doc == supplier_offer.example_offer("inverter")


def test_boundary_drafts_errors_and_cancel_preserve_the_original(app):
    current = supplier_offer.example_offer("e_axle")
    dlg = OfferEditor(None, current)
    axle = dlg.forms["e_axle"]
    axle.rows[0].operating["output_speed_rpm"].setText("1234")
    dlg.boundary.setCurrentIndex(dlg.boundary.findData("integrated"))
    integrated = dlg.forms["integrated"]
    row = integrated.rows[0]
    row.mode.setCurrentIndex(row.mode.findData("traction_and_lv"))
    row.question.setPlainText("동시 LV 출력 300 W")
    row.lv["lv_output_W"].setText("300")
    dlg.boundary.setCurrentIndex(dlg.boundary.findData("e_axle"))
    assert dlg.values()["lines"][0]["output_speed_rpm"] == 1234
    dlg.boundary.setCurrentIndex(dlg.boundary.findData("integrated"))
    assert dlg.values()["lines"][0]["lv_output_W"] == 300
    assert "output_speed_rpm" not in dlg.values()["lines"][0]["traction"]
    row.lv["lv_output_V"].setText("NaN")
    dlg.accept()
    assert dlg.output is None and "유한" in dlg.error.text()
    assert current == supplier_offer.example_offer("e_axle")
    QTimer.singleShot(0, lambda: app.activeModalWidget().reject())
    assert edit_offer(None, current) is None
    assert current == supplier_offer.example_offer("e_axle")


def test_multiple_requirements_and_distinct_evidence_survive_switching(app):
    current = supplier_offer.example_offer("drive_unit")
    dlg = OfferEditor(None, current)
    form = dlg.forms["drive_unit"]
    form.add_line()
    second = form.rows[1]
    second.code.setText("HOT")
    second.question.setPlainText("고온에서 요구하는 모터축 토크")
    second.operating["shaft_torque_Nm"].setText("-80")
    second.reference.setText("OEM Annex C §2")
    second.scope.setCurrentIndex(second.scope.findData("duration"))
    second.duration.setText("30")
    second.next_test.setText("고온 다이나모 회생 시험")
    second.open_clauses.setPlainText("허용 오일 온도 합의\n회생 전원 수용 한계 확인")
    edited = dlg.values()
    assert len(edited["lines"]) == 2 and edited["lines"][0] == current["lines"][0]
    assert edited["lines"][1]["shaft_torque_Nm"] == -80
    assert edited["lines"][1]["open_clauses"] == ["허용 오일 온도 합의", "회생 전원 수용 한계 확인"]
    restored = OfferEditor(None, edited).values()
    assert restored == edited
    assert "고온 다이나모 회생 시험" in offer_summary(restored)
    second.code.setText(current["lines"][0]["id"])
    dlg.accept()
    assert dlg.output is None and dlg.error.text()


def test_new_synthetic_offer_uses_its_own_customer_and_has_no_private_sales(app):
    current = supplier_offer.example_offer("inverter")
    current.update(customer="고객 B", commercial=example_revenue())
    dlg = OfferEditor(None, current)
    dlg.boundary.setCurrentIndex(dlg.boundary.findData("integrated"))
    QTimer.singleShot(0, lambda: app.activeModalWidget().reject())
    dlg.open_example.click()
    assert dlg.output is None and dlg.metadata["customer"].text() == "고객 B"
    QTimer.singleShot(0, lambda: app.activeModalWidget().accept())
    dlg.open_example.click()
    assert dlg.output == supplier_offer.example_offer("integrated")
    assert "commercial" not in dlg.output and current["commercial"] == example_revenue()


def test_commercial_inputs_keep_sources_dates_currency_and_known_zero_separate(app):
    current = supplier_offer.example_offer("e_axle")
    business = example_revenue()
    business["confirmed"][0].update(
        allocation_id="BATCH-65", currency="KRW", period={"start": "2026-02-01", "end": "2026-02-28"}
    )
    dlg = OfferEditor(None, {**current, "commercial": business})
    assert dlg.values()["commercial"] == business
    assert revenue_case(dlg.values()["commercial"])["status"] == "CONDITIONAL_TARGET"
    commercial = dlg.commercial
    commercial.open_rows.checked.setChecked(False)
    assert dlg.values()["commercial"]["open"] is None
    assert revenue_case(dlg.values()["commercial"])["status"] == "UNKNOWN"
    commercial.open_rows.checked.setChecked(True)
    commercial.open_rows.table.setRowCount(0)
    assert dlg.values()["commercial"]["open"] == []
    assert revenue_case(dlg.values()["commercial"])["status"] == "GAP_REMAINS"
    commercial.currency.setText("JPY")
    dlg.accept()
    assert dlg.output is None and dlg.section.currentWidget() is dlg.private_page
    commercial.enabled.setChecked(False)
    assert dlg.values() == current


def test_parked_charging_template_ports_product_data_and_limit_violation(app):
    from traction_workbench.project import builtin_project
    from traction_workbench.studies.charging_offer import parked_example

    dlg = OfferEditor(None, supplier_offer.example_offer("integrated"))
    QTimer.singleShot(0, lambda: app.activeModalWidget().accept())
    dlg.open_parked.click()
    body = dlg.output
    assert body == parked_example()
    project = builtin_project()
    assert supplier_offer.run_offer(body, project)["verdict"] == "PASS"
    reopened = OfferEditor(None, body)
    form = reopened.forms["integrated"]
    line = form.rows[0]
    assert len([control for control in form.components.values() if control.isChecked()]) == 6
    assert line.mode.currentData() == "parked_charge"
    assert line.phases.currentData() == body["lines"][0]["charge"]["grid_phases"]
    assert "배터리 유입 충전 전류" in offer_summary(body)
    line.charging["battery_charge_A"].setText("32")
    changed = reopened.values()
    assert "traction" not in changed["lines"][0] and changed["lines"][0]["charge"]["battery_charge_A"] == 32
    assert changed["obc"] == body["obc"] and changed["pdu"] == body["pdu"]
    # The new structured request initially disagrees with the customer's original 10 A.
    assert supplier_offer.run_offer(changed, project)["verdict"] == "INPUT_REQUIRED"
    line.question.setPlainText(line.question.toPlainText().replace("전류 10 A", "전류 32 A"))
    updated = supplier_offer.run_offer(reopened.values(), project)
    assert updated["verdict"] == "FAIL" and any(
        check["status"] == "FAIL" and check["limit"] == 30 for check in updated["lines"][0]["checks"]
    )


def test_future_mode_and_extended_hardware_are_preserved_when_editing_evidence(app):
    original = supplier_offer.example_offer("integrated")
    original["pdu"] = {"future_branch": {"range": [0, 800], "basis": "PDU-7B"}}
    original["obc"] = {"new_input": {"limits": {"max": None}}}
    original["lines"][0] = {
        "id": "X",
        "text": "future",
        "scope": "static",
        "mode": "customer_new_mode",
        "future_port": {"terminal": "P8", "voltage_V": 17},
    }
    dlg = OfferEditor(None, original)
    row = dlg.forms["integrated"].rows[0]
    assert row.mode.currentData() == "customer_new_mode" and dlg.values() == original
    row.reference.setText("F-17")
    result = dlg.values()
    assert result == {**original, "lines": [{**original["lines"][0], "evidence_ref": "F-17"}]}
