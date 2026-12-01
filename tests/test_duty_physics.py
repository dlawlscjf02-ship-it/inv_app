"""Independent shaft/port and finite-time temperature controls for duty envelope decisions."""
import copy
import json
import math

import numpy as np
import pytest
from scipy.linalg import expm
from scipy.optimize import minimize_scalar

from traction_workbench.errors import InputValidationError
from traction_workbench.project import builtin_project
from traction_workbench.studies import duty_physics as physics
from traction_workbench.studies.inverse_design import cooling_binding, example, selected_catalog


def design(cool='C30', current=None):
    name = 'M140 / I280 / G9 / ' + cool
    return {'id': name, 'revision': 'A', 'catalog': selected_catalog(example(), name),
            'control': {'revision': 'C1', 'current_limit_A_peak': current}}


def condition(**change):
    return {'speed_rpm': 250, 'torque_Nm': 900., 'dc_V': 600., 'coolant_C': 65., 'oil_C': 65.,
            'load_s': 10., 'rest_s': 15., 'cycles': 6, 'initial': {'kind': 'equilibrium'}, **change}


def bind(d):
    cat = d['catalog']; c = cat['cooling'][0]
    c['bindings'] = [cooling_binding(cat['motors'][0], cat['inverters'][0], c['model'])]


def result(d, **c):
    return physics.prepare(builtin_project(), d).evaluate(condition(**c))


@pytest.mark.parametrize(('cool', 'resistance', 'status'), [('C30', .03, 'PASS'), ('C140', .14, 'FAIL')])
def test_finite_repetition_on_signed_output_with_powered_idle(cool, resistance, status):
    r = result(design(cool)); m = r['metrics']; ph, rest = r['phases']
    iq = (900 / (9*.96)) / (1.5*4*.105)
    cu = 1.5*.02*iq**2
    pulse = -math.expm1(-10/20)*cu*resistance
    ratio = math.exp(-25/20)
    expected = 65 + pulse*(1-ratio**6)/(1-ratio)
    peak = r['peaks']['winding']
    assert r['status'] == status and r['limiter'] == 'temperature.winding'
    assert peak['temperature_C'] == pytest.approx(expected) and peak['time_s'] == 135 and peak['cycle'] == 6
    assert m['total_time_s'] == 150 and m['cycles_completed'] == 6 and m['delivered_torque_Nm'] == pytest.approx(900)
    assert ph['port_ranges']['current_A'] == pytest.approx([iq, iq])
    assert rest['port_ranges']['dc_power_W'] == pytest.approx([150, 150])
    if status == 'FAIL':
        first = r['first_limit']; n = first['cycle']; t0 = 25*(n-1)
        before = (1-ratio**(n-1))/(1-ratio)*pulse*math.exp(-15/20)
        crossing = 20 * math.log((cu*resistance-before)/(cu*resistance-60))
        assert first['time_s'] == pytest.approx(t0+crossing)
    assert json.loads(json.dumps(r, allow_nan=False))['status'] == status


def test_last_requested_cycle_not_periodic_shortcut():
    d = design(); network = d['catalog']['cooling'][0]['model']; w=network['nodes'][0]
    network['validity']['coolant_temp_C'] = [45, 80]; network['uncertainty_K'] = 0
    w.update(R_K_per_W=[.1], limit_C=90.505); bind(d)
    torque = math.sqrt(800/(1.5*.02)) * .63*9*.96
    r = result(d, coolant_C=50, torque_Nm=torque, rest_s=20)
    expected = 50 + 80*(-math.expm1(-.5))*(-math.expm1(-1.5*6))/(-math.expm1(-1.5))
    assert r['status'] == 'FAIL' and r['first_limit']['cycle'] == 6
    assert r['peaks']['winding']['temperature_C'] == pytest.approx(expected)
    assert result(d, coolant_C=50, torque_Nm=torque, rest_s=20, cycles=5)['status'] == 'PASS'


def test_command_cap_never_takes_credit_for_clipping_delivered_torque():
    for limit in [0, 120, 155]:
        r = result(design(current=limit))
        assert r['status'] == 'FAIL' and r['limiter'] == 'control.current'
        assert r['metrics']['delivered_torque_Nm'] is None and r['metrics']['required_current_A'] > 165
        assert r['first_limit']['phase'] == 'load' and r['first_limit']['time_s'] == 0
    assert result(design(current=0), torque_Nm=0)['status'] == 'PASS'
    r = result(design(current=170))
    assert r['status'] == 'PASS' and r['metrics']['control_limit_A_peak'] == 170
    fw = result(design(), speed_rpm=1600, torque_Nm=110, cycles=2)
    assert fw['status'] == 'PASS' and fw['phases'][1]['port_ranges']['current_A'][0] > 200
    assert fw['phases'][1]['port_ranges']['dc_power_W'][0] > 1000
    regen = result(design(), speed_rpm=500, torque_Nm=-300)
    assert regen['status'] == 'PASS' and regen['phases'][0]['port_ranges']['dc_power_W'][1] < 0


def test_single_state_hot_start_and_cauer_peak_between_phase_endpoints():
    hot = {'kind':'node_temperatures', 'nodes_C':{'winding':[135.], 'junction':[104.]}}
    r = result(design(), initial=hot)
    assert r['status'] == 'FAIL' and r['first_limit']['time_s'] == 0 and r['first_limit']['phase'] == 'initial'
    d = design(); w = d['catalog']['cooling'][0]['model']['nodes'][0]
    w.update(network='cauer', R_K_per_W=[.02,.04], C_J_per_K=[20.,200.], limit_C=104.)
    w.pop('tau_s'); bind(d)
    initial = {'kind':'node_temperatures','nodes_C':{'winding':[75.,125.], 'junction':[65.]}}
    r = result(d, initial=initial, torque_Nm=0, load_s=10, rest_s=0, cycles=1)
    # Integrate the physical two-layer circuit in matrix form independently of the Foster transformation.
    matrix = np.array([[-50/20,50/20],[50/200,-75/200]])
    def winding(t):
        return float((expm(matrix*t) @ [10,60])[0]) + 65
    peak = minimize_scalar(lambda t:-winding(t), bounds=(0,10), method='bounded')
    got = r['peaks']['winding']
    assert r['status'] == 'FAIL' and 0 < got['time_s'] < 10
    assert got['temperature_C'] == pytest.approx(-peak.fun,abs=1e-5)
    assert got['time_s'] == pytest.approx(peak.x,abs=1e-5)
    assert winding(0)<104 and winding(10)<104


def test_temperature_dependent_losses_match_analytic_ode_and_resolve_time_grid():
    d = design(); motor = d['catalog']['motors'][0]['motor']
    motor['rs_temperature'] = {'coeff_per_K':.004,'valid_C':[0,180], 'basis':'independent manufactured law'}
    motor['reference_temperatures'] = {'winding_C':65}; bind(d)
    r = result(d, cycles=1, rest_s=0, load_s=30); m = r['metrics']
    cu = 1.5*.02*(900/9/.96/.63)**2; k=1-.004*.03*cu
    exact=65+.03*cu*(-math.expm1(-k*30/20))/k
    assert r['status'] == 'PASS' and m['temperature_feedback'] is True
    assert m['winding_peak_C'] == pytest.approx(exact,abs=.01)
    assert m['dc_power_max_W'] > m['dc_power_min_W'] and 0 < m['resolution_change_K'] < .01
    del motor['rs_temperature']; bind(d)
    reference_only = result(d, cycles=1, rest_s=0, load_s=30)
    assert reference_only['status'] == 'UNKNOWN' and reference_only['limiter'] == 'temperature.domain.winding'
    assert reference_only['metrics']['delivered_torque_Nm'] is None
    assert reference_only['metrics']['dc_power_W'] is None
    assert result(d, torque_Nm=0)['status'] == 'PASS'


def test_first_limit_reports_the_node_with_an_established_violation():
    d = design()
    winding, junction = d['catalog']['cooling'][0]['model']['nodes']
    winding['limit_C'], junction['limit_C'] = 95., 70.
    bind(d)
    initial = {'kind': 'node_temperatures', 'nodes_C': {'winding': [95.2], 'junction': [65.]}}
    r = result(d, initial=initial)
    assert r['status'] == 'FAIL' and r['limiter'] == 'temperature.junction'
    assert r['peaks']['winding']['predicted_crossing_s'] == 0
    assert r['first_limit']['node'] == 'junction' and 0 < r['first_limit']['time_s'] < 10
    junction['limit_C'] = 145.
    bind(d)
    r = result(d, initial=initial)
    assert r['status'] == 'UNKNOWN' and r['first_limit'] is None


def test_unqualified_heat_missing_gear_and_missing_source_are_unresolved():
    d = design(); initial = {'kind':'steady_state_at','torque_Nm':700,'speed_rpm':250}
    warm = result(d, initial=initial)
    assert warm['status'] == 'PASS' and warm['metrics']['initial_temperatures_C']['winding'] > 65
    assert result(d, coolant_C=71)['status'] == 'UNKNOWN'
    assert result(d, speed_rpm=0)['status'] == 'UNKNOWN'
    assert result(d, initial={'kind':'node_temperatures', 'nodes_C':{'junction':[85]}})['status'] == 'UNKNOWN'
    d['catalog']['gears'][0]['rated_duration_s'] = 30
    assert result(d)['status'] == 'UNKNOWN'
    d = design(); d['catalog']['cooling'][0]['bindings'] = []
    assert result(d)['status'] == 'UNKNOWN'
    d = design(); d['catalog']['cooling'][0]['model']['nodes'][0]['limit_C']=78.56; bind(d)
    assert result(d)['status'] == 'UNKNOWN'
    p = builtin_project(); src = p.data('dc_source'); src['limits'] = {}
    assert physics.prepare(p.with_section('dc_source', src), design()).evaluate(condition())['status'] == 'UNKNOWN'
    e = physics.prepare(p,design()); c=condition(); del c['oil_C']; assert e.evaluate(c)['status']=='UNKNOWN'
    for bad in ({'load_s':0},{'rest_s':-1},{'cycles':0},{'cycles':1.1},{'dc_V':float('nan')}):
        with pytest.raises(InputValidationError): e.evaluate(condition(**bad))


def test_evidence_binding_rejects_partially_synthetic_or_undocumented_assemblies():
    p = builtin_project(); d = design(); src=p.data('dc_source')
    measured = p.with_section('dc_source',src,{'origin':'measured','qualified':True,'source':'test source map', 'revision':'B','evidence':'test receipt'})
    assert physics.prepare(measured,d).origin == 'synthetic'
    d['catalog']['origin']='supplier'
    for group in ('motors','inverters','gears','cooling'):
        d['catalog'][group][0].update(source='supplier part card', qualified=True, evidence='supplier validation report')
    model=d['catalog']['cooling'][0]['model']; model.update(origin='measured', source='thermal report B', validation_evidence='correlation data V3')
    bind(d); e = physics.prepare(measured,d)
    assert e.origin == 'mixed' and e.evidence_condition(condition())['temperature_limits_C']=={'junction_C':145,'winding_C':125}
    name=copy.deepcopy(d); name['id']='display only'; assert physics.prepare(measured,name).design_key == e.design_key
    name['control']['revision']='C2'; assert physics.prepare(measured,name).design_key != e.design_key
    assert physics.prepare(p,d).design_key != e.design_key
    for origin, expected in [('fea','fea'),('estimated','estimated'),('synthetic','synthetic')]:
        model['origin']=origin; bind(d); assert physics.prepare(measured,d).origin==expected
    model['origin']='measured'; bind(d)
    d['catalog']['gears'][0]['qualified']=False
    assert physics.prepare(measured,d).origin=='estimated'
