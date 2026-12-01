"""Counterexamples for cross-product ratings and original RFQ coverage at the supplier handoff."""
import copy
import json
from dataclasses import replace
from pathlib import Path

import pytest

from traction_workbench.errors import InputValidationError
from traction_workbench.project import Project, builtin_project
from traction_workbench.studies.rfq_scope import exclusion_record, unmodelled_clauses
from traction_workbench.studies.supplier_offer import example_offer, run_offer
from traction_workbench.studies.system_design import compare


@pytest.fixture(scope='module')
def reference():
    return builtin_project()


def alternate(reference, peak):
    data = json.loads((Path(__file__).parents[1] / 'examples/drives/synthetic_ipmsm_declared_units.json').read_text())
    data['inverter'].update(inverter_id=f'INV-{peak}', current_limit={'value': peak, 'unit': 'A', 'basis': 'fundamental_peak'},
                            switching_frequency={'value': 10, 'unit': 'kHz'})
    return replace(reference.with_section('drive', data), id=f'QA-{peak}', revision='B')


def test_imported_product_cannot_use_reference_inverter_or_its_frequency_evidence(reference):
    offer = example_offer('inverter')
    weak, capable = alternate(reference, 120), alternate(reference, 250)
    declared = {'frequency_range_Hz': [20, 1200], 'basis': 'Synthetic candidate applicability record 410/A'}
    body = {'offer': offer, 'candidates': [
        {'name': 'base'}, {'name': 'insufficient', 'project': weak.to_dict()},
        {'name': 'frequency open', 'project': capable.to_dict()},
        {'name': 'supported', 'project': capable.to_dict(), 'inverter': declared}]}
    rows = compare(body, reference)['candidates']
    assert [r['nominal'] for r in rows] == ['PASS', 'FAIL', 'UNKNOWN', 'PASS']
    for r, expected in zip(rows, (600, 120, 250, 250), strict=True):
        current = next(c for c in r['lines'][0]['checks'] if c['id'] == 'current')
        assert current['actual'] == 200 and current['limit'] == expected
    assert rows[1]['inverter_rating']['inverter_id'] == 'INV-120'
    assert rows[1]['project']['sections']['drive'] == weak.identity(['drive'])['sections']['drive']
    assert rows[0]['configuration_sha256'] != rows[1]['configuration_sha256']
    assert rows[1]['inverter_rating']['electrical_sha256'] != rows[3]['inverter_rating']['electrical_sha256']
    assert offer['inverter']['electrical']['current_limit']['value'] == 600
    shared_drive = copy.deepcopy(body)
    del shared_drive['offer']['inverter']['electrical']
    assert [r['nominal'] for r in compare(shared_drive, reference)['candidates']] == ['PASS', 'FAIL', 'UNKNOWN', 'PASS']
    reference_overlay = copy.deepcopy(body)
    reference_overlay['offer']['design']['changes'] = {'inverter_current_peak_A': 510}
    changed = compare(reference_overlay, reference)['candidates']
    assert changed[0]['inverter_rating']['proposed_current_peak_A'] == 510
    assert [r['nominal'] for r in changed] == ['PASS', 'FAIL', 'UNKNOWN', 'PASS']
    assert 'proposed_current_peak_A' not in changed[1]['inverter_rating']
    body['candidates'][1]['inverter'] = offer['inverter']
    with pytest.raises(InputValidationError, match='conflicts'):
        compare(body, reference)


def test_motorless_import_needs_its_own_electrical_card(reference):
    raw = reference.to_dict()
    raw['project'].update(id='SUPPLIER-NO-MOTOR', purpose='supplier_offer')
    del raw['sections']['drive']
    partial = Project.from_dict(raw)
    offer = example_offer('inverter')
    card = copy.deepcopy(offer['inverter'])
    card['electrical'].update(inverter_id='CANDIDATE-MOTORLESS', current_limit={'value': 250, 'unit': 'A', 'basis': 'fundamental_peak'})
    rows = compare({'offer': offer, 'candidates': [
        {'name': 'no electrical model', 'project': partial.to_dict()},
        {'name': 'standalone model', 'project': partial.to_dict(), 'inverter': card}]}, reference)['candidates']
    assert [r['nominal'] for r in rows] == ['UNKNOWN', 'PASS']
    assert rows[1]['inverter_rating']['source'] == 'candidate.inverter.electrical'


@pytest.mark.parametrize('clause', [
    'Insulation resistance between the HV terminals and the chassis shall be at least 100 MΩ',
    '동일 조립체의 총 질량은 64 kg 이하여야 한다',
    'The enclosure must resist salt spray',
])
def test_unmodelled_clause_preserves_its_exact_wording_and_model_points(reference, clause):
    offer = example_offer('inverter')
    assert run_offer(offer, reference)['verdict'] == 'PASS'
    line = offer['lines'][0]
    line['text'] += ' ' + clause + '.'
    case = run_offer(offer, reference)['lines'][0]
    assert case['verdict'] == 'UNKNOWN'
    assert case['metrics']['phase_current_peak_A'] == 200
    assert any(c['id'] == 'unmodelled_scope' and c['actual'] == clause for c in case['checks'])
    line['scope_exclusions'] = [exclusion_record(clause, 'Customer signed scope notice 203/R1 §4', offer, line)]
    accepted = run_offer(offer, reference)['lines'][0]
    assert accepted['verdict'] == 'PASS'
    assert accepted['evidence']['customer_scope_exclusions'] == line['scope_exclusions']
    assert '203/R1' in ' '.join(accepted['assumptions'])
    altered = copy.deepcopy(offer)
    altered['lines'][0]['scope_exclusions'][0]['reference'] = 'replacement text'
    assert run_offer(altered, reference)['verdict'] == 'UNKNOWN'
    offer['revision'] += 'B'
    assert run_offer(offer, reference)['verdict'] == 'UNKNOWN'
    offer['revision'] = offer['revision'][:-1]
    line['junction_temp_C'] += 1
    assert run_offer(offer, reference)['verdict'] == 'UNKNOWN'


def test_mixed_clause_and_supported_operating_point_controls():
    assert unmodelled_clauses('지정한 출력축 토크를 유지한다. 30초 동안 출력축 운전점에서 총 손실 800 W 이하를 유지한다.') == []
    mixed = '공급축 토크를 유지하고 동일 조립체의 질량은 64 kg 이하여야 한다'
    assert unmodelled_clauses(mixed) == [mixed]
    mixed = '총 손실 800 W 이하 및 출력축 토크 200 N·m 이하'
    assert unmodelled_clauses(mixed) == [mixed]
    assert unmodelled_clauses('Efficiency at least 95%. Total loss at most 800 W.') == []
    assert unmodelled_clauses('Output phase current shall be less than 200 A peak.')
    assert unmodelled_clauses('전류는 200을 유지한다.')
    assert unmodelled_clauses('모터축 회생 토크 금지') == []
    assert unmodelled_clauses('모터축 회생 토크 금지 및 출력축 토크 금지')


def test_excluded_scope_cannot_hide_a_violation_or_make_empty_coverage_pass(reference):
    offer = example_offer('inverter')
    line = offer['lines'][0]
    clause = 'Dielectric withstand requires a separate certificate'
    line['text'] += ' ' + clause + '.'
    line['scope_exclusions'] = [exclusion_record(clause, 'QA paper R2.4', offer, line)]
    offer['design']['changes'] = {'inverter_current_peak_A': 120}
    assert run_offer(offer, reference)['verdict'] == 'FAIL'
    offer['design']['changes'] = {}
    line['text'] = clause
    line['scope_exclusions'] = [exclusion_record(clause, 'QA paper R2.4', offer, line)]
    result = run_offer(offer, reference)['lines'][0]
    assert result['verdict'] == 'UNKNOWN'
    assert any(c['id'] == 'no_in_scope_clause' for c in result['checks'])


@pytest.mark.parametrize(('wording', 'expected'), [
    ('Phase current shall be 200 A peak.', 'PASS'),
    ('Output phase current must be 200 A peak.', 'PASS'),
    ('Phase current shall be 150 A peak.', 'INPUT_REQUIRED'),
    ('Phase current must not be 200 A peak.', 'UNKNOWN'),
    ('Phase current shall be below 200 A peak.', 'UNKNOWN'),
    ('Phase current shall be at least 200 A peak.', 'UNKNOWN'),
    ('Phase current shall be 200 A peak and insulation resistance shall exceed 100 MΩ.', 'UNKNOWN'),
])
def test_signed_english_current_at_point_is_not_an_inequality_or_waiver(reference, wording, expected):
    offer = example_offer('inverter')
    offer['lines'][0]['text'] = wording
    assert run_offer(offer, reference)['verdict'] == expected
