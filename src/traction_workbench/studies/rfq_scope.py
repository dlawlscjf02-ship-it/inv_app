"""Coverage of original customer wording by the supplier offer's structured port checks."""
from __future__ import annotations

import re

from ..errors import InputValidationError
from ..identity import content_sha256
from .rfq_direction import parse_clause, split_clauses

# Only ordinary wording of the supported port, electrical, shaft and charge quantities
# is auto-reviewed. New nouns and units are open until their contractual scope is known.
_ENGLISH = set('''a an the of at from in to for and with shall supply deliver provide generate required
model specified declared simultaneous rated static operating point points on per limit minimum maximum
up low high max min output input inverter terminal terminals dc ac hv lv bus common grid mains single
three phase phases balanced line fundamental voltage current peak rms frequency electrical mechanical
power factor pf torque speed shaft motor reducer gearbox oil coolant winding magnet junction temperature
loss losses efficiency battery charge charging parked load drive driving traction regen regenerative
motoring maintain hold second seconds v kv a w kw hz khz rpm n m nm s ms sec c pk'''.split())
_KOREAN = set('''인버터 고전압 저전압 공유 공용 단자 전압 선간 기본파 상전류 상전압 피크 실효값 역률
전류 전기 기계 주파수 속도 토크 축 모터축 모터 출력축 감속기 오일 유온 냉각수 권선 자석 접합 온도
충전 정차 정차시 충전시 계통 배터리 평형 상 단상 선전류 한도 상한 하한 출력 입력 부하 공급 구동 견인
금지 회생 손실 총 효율 동시 연속 정격 유지 유지한다 지속 동안 시간 초 분 정적 성능 전기적 운전 운전점 구조화 구조화된 구조화한
첨부 요구서 요구 조건 고객 원문 합성 포트 확인 명시한 독립 인수시험 인수 지정한 동일한 같은 비교
해석 규정 검산 충족한다 확인한다 수정한 및 또는 함께 이하 이상'''.split())
_PARTICLE = re.compile(r'(?:에서의|에서는|에서|으로|까지|에게|마다|부터|에서만|으로의|와|과|의|은|는|이|가|을|를|에|로)$')
_WORD = re.compile(r'[a-zA-Z]+|[가-힣]+|[^\W\d_a-zA-Z가-힣]+', re.UNICODE)
_VALUE = r'[-+−]?(?:\d[\d,]*(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?'
_RELATION = re.compile(r'(?<![a-z])(?:no|not|never|without|below|above|under|over|less|more|at least|at most|'
                       r'min(?:imum)?|max(?:imum)?|limit(?:ed)?)(?![a-z])|[<>≤≥!=]|금지|않|불가|이하|이상|미만|초과|'
                       r'최대|최소|상한|하한|한도|제한', re.I)
# Remove only an inequality attached to a quantity the RFQ actually checks in that direction.
# An unrelated cap in the same sentence survives this substitution and stays open.
_UPPER = r'(?:[<]?[=]|≤|이하|최대|상한|한도|제한|at most|max(?:imum)?|limit(?:ed)?(?: to)?)'
_LOWER = r'(?:[>]?[=]|≥|이상|최소|하한|at least|min(?:imum)?)'
_LOSS = r'(?:총\s*손실|손실|(?:total\s+)?loss)'
_EFFICIENCY = r'(?:효율|efficiency)'
_GRID_CURRENT = r'(?:계통\s*선전류|(?:grid\s+)?line\s+current)'


def _inequality(quantity, unit, operator):
    space = r'\s*(?:은|는|이|가|을|를|shall be|must be|of)?\s*'
    value = _VALUE + r'\s*' + unit
    return re.compile(r'(?:' + quantity + space + operator + space + value + '|' +
                      operator + space + quantity + space + value + '|' +
                      quantity + space + value + space + operator + ')', re.I)


_CHECKED_LIMITS = (_inequality(_LOSS, r'k?W', _UPPER), _inequality(_EFFICIENCY, r'%?', _LOWER))
_SITE_LIMIT = _inequality(_GRID_CURRENT, r'A(?:\s*RMS)?', _UPPER)
_DIMENSIONED = re.compile(_VALUE + r'\s*(?:N\s*[·⋅*]?\s*m|rpm|°\s*C|℃|k?Hz|k?W|k?V|A|%|ms|sec|s|초|상)'
                          r'(?![a-zA-Z])', re.I)
_FACTOR = re.compile(r'(?:역률|power\s*factor|\bpf|효율|efficiency)\s*(?:=|:)?\s*' + _VALUE + r'\s*%?', re.I)
_PHASE_CURRENT_AT_POINT = re.compile(r'\b(phase\s+current)\s+(?:shall|must)\s+be\s+(?=' +
                                     _VALUE + r'\s*A\s*(?:rms|peak|pk)\b)', re.I)


def _known(word):
    return (word.casefold() in _ENGLISH or word in _KOREAN or
            _PARTICLE.sub('', word) in _KOREAN or
            word in {'에서', '를', '과', '와', '에', '상', '이하', '이상', '℃'})


def unmodelled_clauses(text, mode=None):
    """Return the exact original clauses needing a disposition, in source order."""
    if not isinstance(text, str):
        raise InputValidationError('고객 원문 문자열을 입력하세요.', field='text')
    open_clauses = []
    for clause in dict.fromkeys(split_clauses(text)):
        if parse_clause(clause):
            continue
        # A declared parked event explicitly excludes simultaneous traction.
        if mode == 'parked_charge' and re.fullmatch(r'정차\s*충전\s*,?\s*동시\s*견인\s*금지', clause):
            continue
        # This form asserts a point value that _text_input compares to the signed
        # phase-current field. Negators, inequalities and additional obligations survive.
        remaining = _PHASE_CURRENT_AT_POINT.sub(r'\1 ', clause)
        for expression in _CHECKED_LIMITS:
            remaining = expression.sub(' ', remaining)
        if mode == 'parked_charge':
            remaining = _SITE_LIMIT.sub(' ', remaining)
        # A ratio or dimensioned point can be compared to the typed condition. A bare
        # extra number (including the first end of an unexamined interval) cannot.
        remaining = _DIMENSIONED.sub(' ', _FACTOR.sub(' ', remaining))
        if (_RELATION.search(remaining) or re.search(r'\d', remaining) or
                any(not _known(word) for word in _WORD.findall(remaining))):
            open_clauses.append(clause)
    return open_clauses


def exclusion_record(clause, reference, rfq, line):
    """Bind a named customer scope exception to one RFQ revision and its actual conditions."""
    if not isinstance(reference, str) or not reference.strip():
        raise InputValidationError('고객 합의 문서 번호, 개정 및 해당 조항을 입력하세요.', field='scope_exclusions.reference')
    if clause not in unmodelled_clauses(line.get('text', ''), line.get('mode')):
        raise InputValidationError('현재 원문에서 제외할 조항을 선택하세요.', field='scope_exclusions.clause')
    context = {k: rfq.get(k) for k in ('customer', 'rfq_id', 'revision', 'boundary')}
    if any(not isinstance(v, str) or not v.strip() for v in context.values()):
        raise InputValidationError('고객, RFQ 번호, 개정과 공급 범위를 먼저 입력하세요.', field='scope_exclusions')
    # Edits to test planning do not change the scope of the customer's signed wording.
    conditions = {k: v for k, v in line.items() if k not in ('scope_exclusions', 'next_test', 'open_clauses')}
    ref = reference.strip()
    signature = content_sha256({'rfq': context, 'line': conditions, 'clause': clause, 'reference': ref})
    return {'clause': clause, 'reference': ref, 'sha256': signature}


def check_scope(row, rfq):
    line = row.raw
    text = line.get('text', '')
    clauses = unmodelled_clauses(text, line.get('mode'))
    raw = line.get('scope_exclusions', [])
    if (not isinstance(raw, list) or any(not isinstance(entry, dict) or
            set(entry) != {'clause', 'reference', 'sha256'} or
            any(not isinstance(value, str) or not value.strip() for value in entry.values()) for entry in raw)):
        raise InputValidationError('범위 제외 조항·고객 합의 문서·확인 지문이 필요합니다.', field='scope_exclusions')
    exclusions = set()
    for clause in clauses:
        matching = [entry for entry in raw if entry['clause'] == clause]
        has_identity = all(rfq.get(k) for k in ('customer', 'rfq_id', 'revision', 'boundary'))
        approved = next((entry for entry in matching if has_identity and
                         entry == exclusion_record(clause, entry['reference'], rfq, line)), None)
        if approved:
            row.assumptions.append(f"고객 문서 {approved['reference']}에 따라 공급 인수에서 제외한 조항 · {clause}")
            row.evidence.setdefault('customer_scope_exclusions', []).append(dict(approved))
            exclusions.add(clause)
        else:
            renewal = ' 고객 합의가 원문·조건 또는 RFQ 개정과 달라 재확인이 필요합니다.' if matching else ''
            row.check('unmodelled_scope', '원문 중 검토되지 않은 조항', 'UNKNOWN', actual=clause,
                      detail=f'별도 근거나 고객의 범위 합의가 필요한 원문 · {clause}.{renewal}')
    if not exclusions:
        return text
    remaining = [s for s in split_clauses(text) if s not in exclusions]
    if not remaining:
        row.check('no_in_scope_clause', '판정할 고객 인수 요구', 'UNKNOWN',
                  detail='기록된 원문 조항을 모두 합의 제외했습니다. 평가할 고객 인수 조건을 별도 행으로 지정하세요.')
    return '. '.join(remaining)
