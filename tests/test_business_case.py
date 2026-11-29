"""Customer-independent supplier arithmetic. Expected values use contract quantities and exact prices."""
import copy
import json
from pathlib import Path

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.studies.business_case import example_revenue, revenue_case, revenue_template


def test_conditional_threefold_goal_does_not_carry_over_baseline_or_count_lifetime_demand():
    case = example_revenue()
    r = revenue_case(case)
    assert r["origin"] == "synthetic" and "합성 예제" in r["summary"]
    assert r["status"] == "CONDITIONAL_TARGET"
    assert r["target_revenue"] == "300000000"
    assert r["confirmed_revenue"] == "160000000" and r["gap_before_open"] == "140000000"
    a, b = r["opportunities"]
    # A's open balance is 200, annual call-off 120. B's 80 units at half a million add 40 million.
    assert (a["effective_units"], a["ceiling_revenue"], b["ceiling_revenue"]) == (120, "120000000", "40000000")
    assert (r["open_ceiling"], r["conditional_revenue"], r["gap_after_open"]) == ("160000000", "320000000", "0")
    assert a["units_needed_alone"] == 140 and a["within_cap_alone"] is False
    assert b["units_needed_with_other_caps"] == 40 and a["units_needed_with_other_caps"] == 100
    assert not r["missing"] and json.loads(json.dumps(r, allow_nan=False)) == r
    assert r["baseline_period"]["start"] == "2025-01-01" and r["target_period"]["end"] == "2026-12-31"
    assert all(row["unit"] == "KRW" for row in r["rows"])


def test_company_template_does_not_invent_zero_revenue_or_wins():
    for r in (revenue_case(None), revenue_case(revenue_template())):
        assert r["status"] == "UNKNOWN" and r["origin"] == "company"
        assert r["confirmed_revenue"] is None and r["open_ceiling"] is None
        assert r["known_open_subtotal"] is None and r["known_confirmed_subtotal"] is None
        assert "baseline.revenue" in r["missing"] and "target.end" in r["missing"]
        assert all(row["value"] is None for row in r["rows"])
    e = example_revenue()
    e["origin"], e["open"] = "company", []
    e["confirmed"][0]["amount"] = "300"
    done = revenue_case(e)
    assert done["status"] == "COVERED_BY_CONFIRMED" and done["open_ceiling"] == "0"
    e["open"] = None
    assert revenue_case(e)["status"] == "COVERED_BY_CONFIRMED"  # no hypothetical wins needed


def test_known_gap_and_partial_opportunities_do_not_turn_into_guaranteed_orders():
    e = example_revenue()
    e["open"] = e["open"][:1]  # only A's 120 million available
    r = revenue_case(e)
    assert r["status"] == "GAP_REMAINS" and r["gap_after_open"] == "20000000"
    e["open"][0]["unit_price"] = None
    r = revenue_case(e)
    assert r["status"] == "UNKNOWN"
    assert r["confirmed_revenue"] == "160000000" and r["conditional_revenue"] is None
    e["open"][0]["open_units"] = 0  # no remaining goods can produce revenue even without a price
    assert revenue_case(e)["open_ceiling"] == "0"
    e = example_revenue()
    e["open"].append({"id": "PENDING", "source": "named enquiry", "unit_price": None})
    partial = revenue_case(e)
    assert partial["status"] == "CONDITIONAL_TARGET"
    assert partial["known_open_subtotal"] == "160000000" and partial["conditional_revenue"] is None


def test_calculation_keeps_fractional_unit_price_and_rounds_up_only_the_required_piece_count():
    e = example_revenue()
    e.update(currency="USD", amount_scale=1, confirmed=[])
    e["baseline"]["revenue"] = "1.01"
    e["open"] = [{"id": "L1", "open_units": 100, "calloff_units": 100, "unit_price": ".10", "source":"synthetic"}]
    r = revenue_case(e)
    assert r["target_revenue"] == "3.03" and r["open_ceiling"] == "10"
    assert r["opportunities"][0]["units_needed_alone"] == 31
    e["open"][0]["unit_price"] = "0"
    r = revenue_case(e)
    assert r["status"] == "GAP_REMAINS" and r["opportunities"][0]["units_needed_alone"] is None
    assert r["opportunities"][0]["within_cap_alone"] is False


def test_unsupported_evidence_is_missing_and_input_is_preserved():
    e = example_revenue()
    e["baseline"]["source"] = ""
    e["confirmed"][0]["source"] = None
    original = copy.deepcopy(e)
    r = revenue_case(e)
    assert e == original and r["baseline_revenue"] is None and r["confirmed_revenue"] is None
    assert r["status"] == "UNKNOWN" and "confirmed[0].source" in r["missing"]
    e = example_revenue()
    e["baseline"]["revenue"] = 0
    r = revenue_case(e)
    assert r["baseline_revenue"] == "0" and r["target_revenue"] is None and r["status"] == "UNKNOWN"


def test_same_award_or_revenue_slice_cannot_be_added_twice():
    e = example_revenue()
    e["open"][0]["id"] = e["confirmed"][0]["id"].lower()
    with pytest.raises(InputValidationError, match="중복"):
        revenue_case(e)
    e = example_revenue()
    for item in e["open"]:
        item["allocation_id"] = "OEM-platform-A-line-17"
    with pytest.raises(InputValidationError, match="같은 공급 물량"):
        revenue_case(e)


def test_period_and_currency_cannot_mix_without_explicit_conversion():
    e = example_revenue()
    e["open"][0]["currency"] = "USD"
    with pytest.raises(InputValidationError, match="같은 통화"):
        revenue_case(e)
    e = example_revenue()
    e["confirmed"][0]["period"] = {"start": "2025-12-25", "end": "2026-06-30"}
    with pytest.raises(InputValidationError, match="목표 기간 안"):
        revenue_case(e)
    e = example_revenue()
    e["target"]["end"] = "2026-03-31"
    with pytest.raises(InputValidationError, match="같은 길이"):
        revenue_case(e)
    e = example_revenue()
    e["target"] = copy.deepcopy(e["baseline"])
    del e["target"]["source"], e["target"]["revenue"]
    with pytest.raises(InputValidationError, match="실적 기준 기간 뒤"):
        revenue_case(e)
    e = example_revenue()
    e["baseline"].update(start="2024-01-01", end="2024-12-31")
    assert revenue_case(e)["target_revenue"] == "300000000"  # 366 vs 365, same accounting duration


@pytest.mark.parametrize("field,value", [
    ("open_units", -1), ("open_units", 1.5), ("calloff_units", True), ("unit_price", float("nan")),
    ("unit_price", float("inf")), ("unit_price", "-0.001"), ("win_probability", 0.9), ("unit_price_currency", "USD"),
])
def test_invalid_price_volume_and_unmodelled_inputs_are_explicit_errors(field, value):
    e = example_revenue()
    e["open"][0][field] = value
    with pytest.raises(InputValidationError):
        revenue_case(e)


def test_examples_match_the_callable_request_and_blank_template():
    examples = Path(__file__).resolve().parents[1] / "examples/rfq"
    for name, expected in (("revenue_synthetic", example_revenue()), ("revenue_template", revenue_template())):
        doc = json.loads((examples / (name + ".json")).read_text(encoding="utf-8"))
        assert doc == expected
        assert revenue_case(doc) == revenue_case(expected)


def test_partial_award_moved_to_confirmed_net_of_the_open_balance():
    before = example_revenue()
    after = copy.deepcopy(before)
    after["confirmed"].append({"id": "A-PO-001-040", "amount": "40", "source": "합성 확정 인도 40대"})
    after["open"][0].update(id="A-REMAINING", open_units=160, calloff_units=80)
    a, b = revenue_case(before), revenue_case(after)
    assert a["conditional_revenue"] == b["conditional_revenue"] == "320000000"
    assert b["confirmed_revenue"] == "200000000" and b["open_ceiling"] == "120000000"
    assert b["gap_before_open"] == "100000000" and b["gap_after_open"] == "0"
