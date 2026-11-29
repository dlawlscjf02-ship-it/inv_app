"""A supplier's private, time-bounded revenue scenario. All amounts use one currency.

Prior recognized revenue sets the reference. Confirmed target-period deliveries and
unawarded RFQ balances have separate ledgers. A lifetime nomination, an annual
run-rate, or a previous year's sales never become confirmed target-period revenue.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction
import re

from ..errors import InputValidationError

SCHEMA = "twb-rfq-revenue/1"
ASSUMPTIONS = [
    "기준 실적과 비교 대상은 같은 사업·매출 인식 범위, 같은 통화와 비교 가능한 길이의 기간입니다.",
    "확정 금액은 목표 기간에 납품·매출 인식할 근거가 있는 수주분입니다. 과거 기준 매출을 자동 이월하지 않습니다.",
    "미수주 시나리오는 RFQ별 잔여 수량과 목표 기간 인도 요청 가능 수량 중 작은 쪽 전량을 제시 단가에 판매하는 조건입니다.",
    "각 발주·잔여 RFQ 행의 물량은 서로 겹치지 않고 함께 납품 가능하다는 시나리오입니다. 공용 생산 여력은 별도 확인합니다.",
    "예상 주문 확률, 환율 변환, 수주 보장, 앱 도입의 인과 효과는 산정 대상에서 제외합니다.",
]


def revenue_template() -> dict:
    """A blank company input. A null ledger asks for data; [] declares zero known entries."""
    return {"schema": SCHEMA, "origin": "company", "currency": None, "amount_scale": None,
            "baseline": {"start": None, "end": None, "revenue": None, "source": None},
            "target": {"start": None, "end": None}, "confirmed": None, "open": None}


def example_revenue() -> dict:
    return {
        "schema": SCHEMA, "origin": "synthetic", "currency": "KRW", "amount_scale": 1_000_000,
        "baseline": {"start": "2025-01-01", "end": "2025-12-31", "revenue": "100",
                     "source": "합성 전동화 사업 결산표 A, 부가세 제외 순매출"},
        "target": {"start": "2026-01-01", "end": "2026-12-31"},
        "confirmed": [{"id": "EX-PO-01", "amount": "160", "source": "합성 확정 건의 2026년 인도 일정 A"}],
        "open": [{"id": "EX-RFQ-A", "open_units": 200, "calloff_units": 120, "unit_price": "1000000",
                  "source": "합성 RFQ A 미수주 잔량·해당 연도 인도 상한·제시 단가"},
                 {"id": "EX-RFQ-B", "open_units": 100, "calloff_units": 80, "unit_price": "500000",
                  "source": "합성 RFQ B 미수주 잔량·해당 연도 인도 상한·제시 단가"}]}


def _fields(doc, allowed, path):
    if not isinstance(doc, dict):
        raise InputValidationError("객체 형식이 필요합니다.", field=path)
    extra = set(doc) - set(allowed)
    if extra:
        raise InputValidationError(f"정의되지 않은 항목 {', '.join(sorted(map(str, extra)))}", field=path)


def _absent(value):
    return value is None or isinstance(value, str) and not value.strip()


def _amount(value, path, missing, integer=False):
    if _absent(value):
        missing.append(path)
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise InputValidationError("숫자·단위를 확인하세요.", field=path) from None
    if not number.is_finite() or number < 0 or integer and number != number.to_integral_value():
        raise InputValidationError("유한한 0 이상의 정수" if integer else "유한한 0 이상의 금액이 필요합니다.", field=path)
    return int(number) if integer else Fraction(number)


def _text(value, path, missing):
    if _absent(value):
        missing.append(path)
        return None
    if not isinstance(value, str):
        raise InputValidationError("문자열 형식이 필요합니다.", field=path)
    return value.strip()


def _period(doc, path, missing):
    dates = []
    for key in ("start", "end"):
        value = doc.get(key)
        if _absent(value):
            missing.append(f"{path}.{key}")
            dates.append(None)
            continue
        try:
            d = date.fromisoformat(value)
            if d.isoformat() != value:
                raise ValueError
        except (TypeError, ValueError):
            raise InputValidationError("YYYY-MM-DD 날짜를 입력하세요.", field=f"{path}.{key}") from None
        dates.append(d)
    if None in dates:
        return None
    if dates[1] < dates[0]:
        raise InputValidationError("종료일이 시작일보다 앞섭니다.", field=path)
    return tuple(dates)


def _months(period):
    """Complete calendar months; e.g. a leap-year FY and a 365-day FY are comparable."""
    a, b = period
    if b == date.max:
        return None
    end = b + timedelta(days=1)
    if a.day != end.day:
        return None
    return (end.year - a.year) * 12 + end.month - a.month


def _money(value):
    if value is None:
        return None
    # Finite input decimals and integer unit counts keep the fraction terminating.
    with localcontext() as ctx:
        ctx.prec = len(str(value.numerator)) + len(str(value.denominator)) + 1
        text = format(Decimal(value.numerator) / Decimal(value.denominator), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _period_dict(p):
    return None if p is None else {"start": p[0].isoformat(), "end": p[1].isoformat()}


def _currency(value, path, missing):
    text = _text(value, path, missing)
    if text and not re.fullmatch("[A-Z]{3}", text):
        raise InputValidationError("기본 통화 코드를 대문자 3자로 지정하세요 (예: KRW).", field=path)
    return text


def _ledger(doc, name, currency, target_period, scale, seen_ids, allocations, missing):
    records = doc.get(name)
    if records is None:
        missing.append(name)
        return [], None, None
    if not isinstance(records, list):
        raise InputValidationError("목록을 입력하세요. 확인된 0건은 빈 배열입니다.", field=name)
    confirmed = name == "confirmed"
    allowed = {"id", "allocation_id", "source", "currency", "period"} | (
        {"amount"} if confirmed else {"open_units", "calloff_units", "unit_price"})
    out, subtotal, complete = [], Fraction(0), True
    for i, item in enumerate(records):
        field = f"{name}[{i}]"
        _fields(item, allowed, field)
        first_missing = len(missing)
        line_id = _text(item.get("id"), field + ".id", missing)
        if line_id is not None:
            key = line_id.casefold()
            if key in seen_ids:
                raise InputValidationError(f"확정·미수주 원장에서 동일 행 ID {line_id!r}가 중복되었습니다.", field=field)
            seen_ids.add(key)
        allocation = _text(item["allocation_id"], field + ".allocation_id", missing) if "allocation_id" in item else line_id
        if allocation is not None:
            if allocation.casefold() in allocations:
                raise InputValidationError("같은 공급 물량의 제안·개정안을 동시에 합산할 수 없습니다.", field=field)
            allocations.add(allocation.casefold())
        source = _text(item.get("source"), field + ".source", missing)
        line = {"id": line_id, "allocation_id": allocation, "source": source}
        if "currency" in item:
            declared = _currency(item["currency"], field + ".currency", missing)
            if currency and declared and declared != currency:
                raise InputValidationError("한 시나리오에는 같은 통화만 합산할 수 있습니다.", field=field + ".currency")
        if "period" in item:
            period = item["period"]
            _fields(period, {"start", "end"}, field + ".period")
            dates = _period(period, field + ".period", missing)
            if dates and target_period and not (target_period[0] <= dates[0] <= dates[1] <= target_period[1]):
                raise InputValidationError("목표 기간 안에 납품되는 물량·금액만 나누어 입력하세요.", field=field + ".period")
            line["period"] = _period_dict(dates)
        bound = len(missing) == first_missing and currency is not None and target_period is not None
        if confirmed:
            entered = _amount(item.get("amount"), field + ".amount", missing)
            value = None if entered is None or scale is None else entered * scale
            line["amount"] = _money(value)
        else:
            opened = _amount(item.get("open_units"), field + ".open_units", missing, integer=True)
            calloff = _amount(item.get("calloff_units"), field + ".calloff_units", missing, integer=True)
            price = _amount(item.get("unit_price"), field + ".unit_price", missing)
            units = min(opened, calloff) if opened is not None and calloff is not None else None
            if opened == 0 or calloff == 0:
                units = 0
            value = units * price if units is not None and price is not None else None
            if units == 0 or price == 0:
                value = Fraction(0)
            line.update(open_units=opened, calloff_units=calloff, effective_units=units, unit_price=_money(price),
                        ceiling_revenue=_money(value), units_needed_alone=None, within_cap_alone=None,
                        units_needed_with_other_caps=None)
        line["included"] = bound and value is not None
        if line["included"]:
            subtotal += value
        else:
            complete = False
        out.append(line)
    total = subtotal if complete and currency is not None and target_period is not None else None
    known = subtotal if not records or any(line["included"] for line in out) else None
    return out, total, known


def revenue_case(body: dict | None) -> dict:
    """Compare secured and all-won delivery scenarios to three times a comparable reported baseline.

    Missing business evidence can coexist with a technical offer. Malformed values and incompatible
    units are explicit input errors. Output amounts are exact decimal strings in one unit of currency.
    """
    if body is None:
        body = revenue_template()
    _fields(body, {"schema", "origin", "currency", "amount_scale", "baseline", "target", "confirmed", "open"}, "commercial")
    missing = []
    if body.get("schema") not in (None, SCHEMA):
        raise InputValidationError("지원하지 않는 매출 시나리오 형식입니다.", field="commercial.schema")
    if not body.get("schema"):
        missing.append("schema")
    origin = _text(body.get("origin"), "origin", missing)
    if origin is not None and origin not in ("company", "synthetic"):
        raise InputValidationError("company 또는 synthetic을 지정하세요.", field="origin")
    currency = _currency(body.get("currency"), "currency", missing)
    scale = _amount(body.get("amount_scale"), "amount_scale", missing, integer=True)
    if scale == 0:
        raise InputValidationError("기준 실적과 확정 금액의 단위 배수는 양수여야 합니다.", field="amount_scale")
    base_doc, target_doc = body.get("baseline"), body.get("target")
    if base_doc is None:
        base_doc = {}
    if target_doc is None:
        target_doc = {}
    _fields(base_doc, {"start", "end", "revenue", "source"}, "baseline")
    _fields(target_doc, {"start", "end"}, "target")
    bp = _period(base_doc, "baseline", missing)
    tp = _period(target_doc, "target", missing)
    if bp and tp:
        if tp[0] <= bp[1]:
            raise InputValidationError("실적 기준 기간 뒤에 오는 독립 목표 기간을 입력하세요.", field="target")
        if (bp[1] - bp[0] != tp[1] - tp[0]) and not (_months(bp) is not None and _months(bp) == _months(tp)):
            raise InputValidationError("같은 길이의 회계 기간 또는 같은 일수의 실적과 목표를 비교하세요.", field="target")
    baseline = _amount(base_doc.get("revenue"), "baseline.revenue", missing)
    basis = _text(base_doc.get("source"), "baseline.source", missing)
    baseline = None if baseline is None or scale is None or currency is None or not basis or not bp else baseline * scale
    if baseline == 0:
        missing.append("baseline.revenue (배수 목표에는 양수 실적 필요)")
    target = 3 * baseline if baseline and bp and tp and basis and origin and body.get("schema") else None
    seen_ids, allocations = set(), set()
    orders, committed, known_order = _ledger(body, "confirmed", currency, tp, scale, seen_ids, allocations, missing)
    opportunities, ceiling, known_open = _ledger(body, "open", currency, tp, scale, seen_ids, allocations, missing)
    conditional = None if committed is None or ceiling is None else committed + ceiling
    gap = None if target is None or committed is None else max(Fraction(0), target - committed)
    remaining = None if target is None or conditional is None else max(Fraction(0), target - conditional)
    for line in opportunities:
        if gap is None or not line["included"]:
            continue
        if line["unit_price"] is None:
            continue
        price = Fraction(line["unit_price"])
        if price or gap == 0:
            quantity = 0 if gap == 0 else -(-gap // price)
            line["units_needed_alone"] = quantity
            line["within_cap_alone"] = quantity == 0 or (
                quantity <= line["effective_units"] if line["effective_units"] is not None else None)
        else:
            line["within_cap_alone"] = False
        if ceiling is not None:
            other_revenue = ceiling - Fraction(line["ceiling_revenue"])
            debt = max(Fraction(0), gap - other_revenue)
            if not debt or price:
                line["units_needed_with_other_caps"] = 0 if debt == 0 else -(-debt // price)
    if gap is None:
        status, summary = "UNKNOWN", "비교할 기준 실적 또는 목표 기간의 확정 자료가 부족합니다."
    elif gap == 0:
        status, summary = "COVERED_BY_CONFIRMED", "목표 기간의 확정 납품 예정 금액이 기준 매출의 3배 이상입니다."
    elif remaining is None and known_open is not None and known_open >= gap:
        status, summary = "CONDITIONAL_TARGET", "근거가 갖춰진 RFQ만 전량 수주·납품해도 목표를 충족합니다. 다른 RFQ의 금액은 미확정입니다."
    elif remaining is None:
        status, summary = "UNKNOWN", "확정 납품 예정액으로는 부족하며 미수주분의 수량·단가·출처를 더 확인해야 합니다."
    elif remaining == 0:
        status, summary = "CONDITIONAL_TARGET", "확정 납품 예정액에 미수주분을 전량 수주·납품하는 조건을 더하면 목표에 도달합니다."
    else:
        status, summary = "GAP_REMAINS", "입력한 미수주분까지 전량 수주·납품해도 목표까지 추가 매출이 필요합니다."
    if origin == "synthetic":
        summary = "합성 예제 · " + summary
    values = {"baseline_revenue": baseline, "target_revenue": target, "confirmed_revenue": committed,
              "gap_before_open": gap, "open_ceiling": ceiling, "conditional_revenue": conditional,
              "gap_after_open": remaining}
    names = ("기준 기간 인식 매출", "비교 기간 3배 목표", "목표 기간 확정 납품 예정액", "확정분 기준 추가 필요액",
             "미수주분 전량 수주·납품 시 추가액", "전량 수주·납품 조건의 합계", "전량 수주·납품 후 잔여 부족액")
    values = {key: _money(value) for key, value in values.items()}
    rows = [{"label": title, "value": value, "unit": currency} for title, value in zip(names, values.values())]
    if committed is None and known_order is not None:
        rows.append({"label": "근거가 갖춰진 확정 행의 소계", "value": _money(known_order), "unit": currency})
    if ceiling is None and known_open is not None:
        rows.append({"label": "근거가 갖춰진 미수주 행의 조건부 소계", "value": _money(known_open), "unit": currency})
    next_actions = []
    if not target:
        next_actions.append("같은 사업 범위의 실제 결산 매출과 출처, 통화 단위, 비교할 두 기간을 확인하세요.")
    if committed is None:
        next_actions.append("목표 기간의 확정 발주·납품 일정에서 인식할 금액을 집계하세요. 확인 결과 0건이면 빈 목록을 선택하세요.")
    if ceiling is None and gap != 0:
        next_actions.append("미수주 건별 잔량과 목표 기간 인도 가능 수량, 단가 및 근거를 입력하세요.")
    if status in ("GAP_REMAINS", "CONDITIONAL_TARGET"):
        next_actions.append("단독 필요 수량과 다른 건을 전량 수주할 때 필요한 수량을 고객 인도 일정·공용 생산 여력과 대조하세요.")
    if status == "COVERED_BY_CONFIRMED":
        next_actions.append("목표 기간의 납품 진도와 실제 매출 인식 결과를 같은 원장에 대조하세요.")
    return {"schema": SCHEMA, "status": status, "summary": summary, "origin": origin, "currency": currency,
            "amount_scale": scale, "baseline_period": _period_dict(bp), "target_period": _period_dict(tp),
            "baseline_source": basis, "missing": missing, **values, "rows": rows,
            "confirmed": orders, "opportunities": opportunities, "known_confirmed_subtotal": _money(known_order),
            "known_open_subtotal": _money(known_open), "assumptions": list(ASSUMPTIONS), "next_actions": next_actions}
