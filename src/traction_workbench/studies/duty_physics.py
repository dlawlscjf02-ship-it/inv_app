"""Finite output-shaft duties on an identified catalogue assembly and one minimum-current controller."""
from __future__ import annotations

import copy
from dataclasses import replace
from functools import lru_cache

from ..errors import InputValidationError
from ..extensions.thermal import feedback_relevant
from ..extensions.thermal_cycle import Feedback, InitialState, LoadPhase, magnet_temperature_dependent, repeated_load
from ..identity import content_sha256
from ..io import drive_from_dict
from ..parsers import reducer_from_dict, thermal_model_from_dict
from ..physics import TEMP_MATCH_TOL_C
from ..scenario import Scenario
from ..settings import DEFAULT_SETTINGS
from ..validation import finite, integer
from .inverse_design import _assemble, _check, _fields, _line, _parse, cooling_binding, thermal_assembly_checks
from .supplier_offer import OUTPUT_PORT, run_offer

SCOPE = ("감속기 출력축의 지정 부하와 동일 속도·0 N·m 통전 휴지를 마지막 회까지 계산합니다. "
         "속도 변화·스위칭 리플·토크 명령 전환 과도는 별도 시험 대상입니다.")
FIELDS = ('speed_rpm', 'torque_Nm', 'dc_V', 'coolant_C', 'oil_C', 'load_s', 'rest_s', 'cycles', 'initial')
BASE_OFFER = {'customer': '운전영역 연구', 'rfq_id': 'DUTY', 'revision': '1', 'boundary': 'e_axle',
              'design': {'name': '부품 조합', 'changes': {}}, 'lines': [{'id': 'phase'}]}


def _tolerance(torque):
    return max(DEFAULT_SETTINGS.torque_residual_abs_Nm, abs(torque)*DEFAULT_SETTINGS.torque_residual_rel)


def current_cap_check(peak, limit):
    """The reported witness is the minimum-current operating policy at this output request."""
    diff = limit - peak
    tol = max(DEFAULT_SETTINGS.current_abs_tol_A, DEFAULT_SETTINGS.constraint_rel_tol * limit)
    return _check('control.current', '최소전류 지령과 제어 상한', 'PASS' if diff >= -tol else 'FAIL',
                  '지령이 제어 상한을 넘으면 요구 출력 토크를 보장할 수 없습니다.',
                  actual=peak, limit=limit, unit='A peak', margin=diff)


def _origin(catalog, parts, dc):
    cooling = parts[3].get('model') or {}
    declared = {catalog['origin'], dc.get('origin'), cooling.get('origin'),
                *(part.get('origin', catalog['origin']) for part in parts)}
    if 'synthetic' in declared:
        return 'synthetic'
    if 'fea' in declared:
        return 'fea'
    if not declared <= {'supplier', 'measured'}:
        return 'estimated'
    # A physical-domain label is also used to admit bench evidence. A mixed label therefore requires
    # identified and qualified input sources at every port, including the actual cooling assembly.
    def documented(record, key):
        return isinstance(record.get(key), str) and bool(record[key].strip())
    if not all(s.get('qualified') is True and all(documented(s, key) for key in ('revision','source','evidence'))
               for s in (dc, *parts)):
        return 'estimated'
    if (cooling.get('validated') is not True or not documented(cooling, 'validation_evidence') or
            not all(documented(cooling,k) for k in ('model_id','source','revision','uncertainty_basis')) or
            cooling.get('uncertainty_K') is None or
            cooling_binding(parts[0], parts[1], cooling) not in (parts[3].get('bindings') or [])):
        return 'estimated'
    return 'mixed' if len(declared) > 1 else declared.pop()


def _input(condition):
    _fields(condition, FIELDS, 'condition')
    missing = [field for field in FIELDS if condition.get(field) is None]
    if missing:
        return None, '다음 운전 조건을 지정하세요. ' + ', '.join(missing)
    c = {key: finite(key, condition[key]) for key in FIELDS if key not in ('initial', 'cycles')}
    if min(c['coolant_C'], c['oil_C']) < -273.15:
        raise InputValidationError('냉각수·유온은 절대영도 이상이어야 합니다.', field='condition')
    c['cycles'] = integer('cycles', condition['cycles'], 1)
    if c['cycles'] > 500 or c['load_s'] <= 0 or c['rest_s'] < 0 or c['dc_V'] <= 0:
        raise InputValidationError('양의 단자전압·부하시간, 0 이상 휴지, 1~500회의 유한 반복을 지정하세요.', field='condition')
    initial = condition['initial']
    if not isinstance(initial, dict):
        raise InputValidationError('초기 온도 또는 평형 조건을 객체로 지정하세요.', field='initial')
    c['initial'] = initial
    return c, ''


def _result(key, checks, phases, metrics, peaks=None, first=None):
    states = {q['status'] for q in checks}
    status = 'FAIL' if 'FAIL' in states else 'UNKNOWN' if not checks or states != {'PASS'} else 'PASS'
    issues = [q for q in checks if q['status'] != 'PASS' and (status != 'FAIL' or q['status'] == 'FAIL')]
    if issues:
        # The first physical cause takes priority. A quantitative witness explains a generic solver failure at that instant.
        winner = min(issues, key=lambda q: (q.get('time_s', 0.), q.get('actual') is None or q.get('limit') is None))
        if first and status == 'FAIL':
            winner = next((q for q in issues if q['id'] == 'temperature.' + str(first['node']) and
                           first['time_s'] <= winner.get('time_s', float('inf'))), winner)
        limiter = winner['id']
        if status == 'FAIL' and first is None and winner.get('phase'):
            first = {'node': None, 'id': limiter, 'cycle': winner.get('cycle', 1),
                     'phase': winner['phase'], 'time_s': winner.get('time_s', 0.)}
        if isinstance(winner.get('actual'), (float, int)) and winner.get('limit') is not None:
            detail = f"{winner['label']} {winner['actual']:.6g} {winner['unit']} · 기준 {winner['limit']} {winner['unit']}"
        else:
            detail = winner['label'] + ' · ' + (winner.get('detail') or status)
    elif status == 'PASS':
        active = [q for q in checks if q.get('margin') == 0 and q['id'] in ('inverter.command_voltage', 'inverter.current', 'control.current')]
        limiter = active[0]['id'] if active else metrics.get('thermal_limiter') or 'within_declared_limits'
        detail = '지정된 전 운전시간에서 출력축 토크를 공급하며 열·전기·기계 한계를 충족합니다.'
    else:
        limiter, detail = 'evidence', '판정에 필요한 물리적 관측과 제약이 없습니다.'
    return {'status': status, 'limiter': limiter, 'detail': detail, 'metrics': metrics, 'phases': phases,
            'checks': checks, 'peaks': peaks or {}, 'first_limit': first, 'scope': SCOPE, 'design_key': key}


def prepare(project, design):
    """Prepare an immutable model and cache electrical operating points across the duty search."""
    _fields(design, {'id', 'revision', 'catalog', 'control'}, 'design')
    if not isinstance(design.get('id'), str) or not design['id'].strip():
        raise InputValidationError('설계 식별자를 지정하세요.', field='design.id')
    catalog = copy.deepcopy(design.get('catalog'))
    _, groups, count = _parse({'offer': BASE_OFFER, 'catalog': catalog})
    if count != 1:
        raise InputValidationError('운전영역 한 설계에는 선택된 부품 조합이 한 개 필요합니다.', field='design.catalog')
    parts = tuple(group[0] for group in groups)
    control = design.get('control', {})
    _fields(control, {'current_limit_A_peak', 'revision', 'policy'}, 'design.control')
    if control.get('policy', 'minimum_current') != 'minimum_current':
        raise InputValidationError('지원하는 제어는 최소전류 기준과 상 피크 전류 제한입니다.', field='control.policy')
    for obj in (design, control):
        if obj.get('revision') is not None and (not isinstance(obj['revision'], str) or not obj['revision'].strip()):
            raise InputValidationError('개정 식별자가 필요합니다.', field='revision')
    limit = control.get('current_limit_A_peak')
    if limit is not None:
        limit = finite('current_limit_A_peak', limit)
        if limit < 0:
            raise InputValidationError('제어 전류 상한은 0 이상입니다.', field='current_limit_A_peak')
    source = {'data': project.data('dc_source'), 'provenance': project.sections['dc_source'].provenance}
    key = content_sha256({'catalog': catalog, 'assembly_revision': design.get('revision'), 'dc_source': content_sha256(source),
                          'control': {'policy': 'minimum_current', 'current_limit_A_peak': limit, 'revision': control.get('revision')}})
    assembly = _assemble(BASE_OFFER, project, parts, catalog['origin'])
    origin = _origin(catalog, parts, source.get('provenance', {}))
    return DutyEvaluator(parts, assembly, key, limit, origin)


class DutyEvaluator:
    def __init__(self, parts, assembly, design_key, limit, origin):
        self.parts, self.design_key, self.limit, self.origin = parts, design_key, limit, origin
        self.version_proof = None
        self.product = assembly[1] if assembly else None
        self.drive = drive_from_dict(self.product.data('drive')) if self.product else None
        self.reducer = reducer_from_dict(self.product.reducer()) if self.product else None
        self.thermal_drive = self.drive
        nodes = (parts[3].get('model') or {}).get('nodes') or []
        self.limits = {(n.get('temperature_of') or 'node.' + n['id']) + '_C': n.get('limit_C') for n in nodes}
        if self.drive and limit is not None and 0 < limit < self.drive.inverter.current_limit_A_peak:
            self.thermal_drive = replace(self.drive, inverter=replace(self.drive.inverter, current_limit_A_peak=limit))
        self._cached_phase = lru_cache(maxsize=1024)(self._static)

    def electrical_cache_info(self):
        info = self._cached_phase.cache_info()
        return {'hits': info.hits, 'misses': info.misses}

    def evidence_condition(self, condition):
        return {**copy.deepcopy(condition), 'port': OUTPUT_PORT, 'rest_torque_Nm': 0.,
                'torque_tolerance_Nm': (None if condition.get('torque_Nm') is None else
                                        _tolerance(finite('torque_Nm', condition['torque_Nm']))),
                'winding_limit_C': self.limits.get('winding_C'), 'junction_limit_C': self.limits.get('junction_C'),
                'temperature_limits_C': dict(self.limits)}

    def _static(self, speed, torque, dc, oil, coolant, winding, magnet):
        point = {'id': 'phase', 'text': '규정 출력축 운전점', 'scope': 'static', 'output_port': OUTPUT_PORT,
                 'output_speed_rpm': speed, 'output_torque_Nm': torque, 'dc_terminal_V': dc, 'oil_temp_C': oil,
                 'coolant_temp_C': coolant}
        if winding is not None:
            point['winding_temp_C'] = winding
        if magnet is not None:
            point['magnet_temp_C'] = magnet
        row = run_offer({**BASE_OFFER, 'lines': [point]}, self.product)['lines'][0]
        if self.version_proof is not None:
            from .inverse_design import _prove_static_version
            _prove_static_version(row.get('evidence', {}).get('drive_record'), self.version_proof)
        return _line(point, row, row, self.product, self.parts)

    def _temperature_inputs(self, c):
        nodes = (self.parts[3].get('model') or {}).get('nodes') or []
        given = c['initial'].get('nodes_C', {}) if c['initial'].get('kind') == 'node_temperatures' else {}
        temps = {n.get('temperature_of'): given[n['id']][0] for n in nodes if isinstance(given, dict)
                 and isinstance(given.get(n['id']), list) and given[n['id']]}
        m = self.drive.motor
        winding = temps.get('winding', c['coolant_C']) if m.reference_winding_temp_C is not None else None
        magnet = temps.get('magnet', c['coolant_C']) if m.reference_magnet_temp_C is not None or magnet_temperature_dependent(m) else None
        return winding, magnet

    def _phase(self, c, name, torque, speed, winding, magnet, dynamic):
        record = self._cached_phase(speed, torque, c['dc_V'], c['oil_C'], c['coolant_C'], winding, magnet)
        m = record['metrics']
        checks = [dict(q, phase=name) for q in record['checks']]
        peak = m.get('witness_current_peak_A')
        if self.limit is not None and peak is not None:
            checks.append({**current_cap_check(peak, self.limit), 'phase': name})
        if dynamic:
            # At an as-yet unknown temperature, retain hardware/port facts; the coupled integration verifies DC,
            # current, control and delivered torque at each phase from its actual thermal state.
            checks = [q for q in checks if q['id'].startswith(('motor.', 'gear.', 'inverter.dc', 'source.')) or
                      q['id'] in ('rfq.port', 'rfq.reducer', 'rfq.definition')]
        pos = c['load_s'] if name == 'rest' else 0.
        for q in checks:
            q.update(time_s=pos, cycle=1)
        return {'name': name, 'speed_rpm': speed, 'request_torque_Nm': torque, 'metrics': m,
                'witness_scope': '제어 상한 적용 전 하드웨어의 정적 운전점',
                'static_record_sha256': record.get('static_record_sha256')}, checks

    def _initial(self, c, preload):
        initial = c['initial']; kind = initial.get('kind')
        if kind == 'equilibrium':
            _fields(initial, {'kind'}, 'initial')
            return InitialState(), ''
        if kind == 'steady_state_at':
            _fields(initial, {'kind','torque_Nm','speed_rpm'}, 'initial')
            if preload is not None and preload['metrics'].get('motor_torque_Nm') is not None:
                return InitialState(kind, preload['metrics']['motor_torque_Nm'], preload['metrics']['motor_speed_rpm']), ''
            return None, '사전부하 출력축 토크·속도와 해당 감속기 운전점이 필요합니다.'
        if kind == 'node_temperatures':
            _fields(initial, {'kind','nodes_C'}, 'initial')
            nodes = (self.parts[3].get('model') or {}).get('nodes', [])
            given = initial.get('nodes_C')
            if not isinstance(given, dict) or set(given) != {n['id'] for n in nodes}:
                return None, '모든 열 모델 노드의 물리적 초기 온도가 필요합니다.'
            records = []
            for n in nodes:
                values = given[n['id']]; size = len(n['R_K_per_W'])
                if (not isinstance(values, list) or len(values) != size or
                        n.get('network', 'foster') != 'cauer' and (size != 1 or not n['R_K_per_W'][0])):
                    return None, '초기 열 상태에는 Cauer 층별 온도 또는 1단 Foster의 유일한 노드 온도가 필요합니다.'
                temperatures = tuple(finite('nodes_C', t) for t in values)
                if min(temperatures) < -273.15:
                    raise InputValidationError('초기 온도는 절대영도 이상이어야 합니다.', field='nodes_C')
                records.append((n['id'], temperatures))
            return InitialState(kind, node_temperatures_C=tuple(records)), ''
        return None, '초기 열평형, 사전부하 또는 층별 온도 중 하나를 지정하세요.'

    def evaluate(self, condition):
        c, missing = _input(condition)
        checks, phases, peaks = [], [], {}
        metrics = dict.fromkeys(('winding_peak_C', 'junction_peak_C', 'magnet_peak_C', 'min_thermal_margin_K',
                                 'current_peak_A', 'voltage_margin_V', 'delivered_torque_Nm', 'motor_speed_rpm',
                                 'dc_power_W', 'control_limit_A_peak', 'peak_cycle', 'peak_phase', 'peak_time_s'))
        def finish(first=None):
            return _result(self.design_key, checks, phases, metrics, peaks, first)
        if c is None or self.product is None:
            checks.append(_check('input' if missing else 'assembly', '조건 또는 부품 모델', 'UNKNOWN',
                                 missing or '선택한 모터·인버터·감속기 모델 자료가 필요합니다.'))
            return finish()
        horizon = finite('total_time_s', (c['load_s'] + c['rest_s'])*c['cycles'])
        hardware = self.drive.inverter.current_limit_A_peak
        metrics.update(total_time_s=horizon, control_limit_A_peak=hardware if self.limit is None else min(hardware, self.limit),
                       hardware_current_limit_A_peak=hardware, requested_control_limit_A_peak=self.limit)
        initial_spec = c['initial']; initial_kind = initial_spec.get('kind')
        thermal_checks, raw = thermal_assembly_checks(self.parts, 'continuous' if initial_kind == 'steady_state_at' else horizon, c['oil_C'])
        checks.extend(thermal_checks)
        model = thermal_model_from_dict(raw, c['coolant_C']) if raw is not None else None
        active = model is not None and feedback_relevant(self.drive, model)
        winding, magnet = self._temperature_inputs(c)
        preload = None
        if initial_kind == 'steady_state_at' and all(initial_spec.get(k) is not None for k in ('speed_rpm', 'torque_Nm')):
            preload, extra = self._phase(c, 'preload', finite('initial.torque_Nm', initial_spec['torque_Nm']),
                                         finite('initial.speed_rpm', initial_spec['speed_rpm']), winding, magnet, active)
            phases.append(preload); checks.extend(extra)
        initial, problem = self._initial(c, preload)
        if problem:
            checks.append(_check('initial', '초기 열상태', 'UNKNOWN', problem))
        schedule = [('load', c['torque_Nm'], c['load_s'])]
        if c['rest_s']:
            schedule.append(('rest', 0., c['rest_s']))
        thermal_phases = []
        for name, torque, duration in schedule:
            unknown_temperature = active and (name == 'rest' or initial_kind == 'steady_state_at')
            phase, extra = self._phase(c, name, torque, c['speed_rpm'], winding, magnet, unknown_temperature)
            phase['duration_s'] = duration
            phases.append(phase); checks.extend(extra)
            m = phase['metrics']
            if name == 'load':
                metrics.update(motor_speed_rpm=m.get('motor_speed_rpm'), required_current_A=m.get('witness_current_peak_A', m.get('iq_lower_bound_A')),
                               required_dc_power_W=m.get('dc_power_W'))
            if m.get('motor_torque_Nm') is not None:
                thermal_phases.append(LoadPhase(m['motor_torque_Nm'], m['motor_speed_rpm'], duration, name))
        if model:
            roles = {n.represents for n in model.nodes}
            required = {'speed_rpm', 'torque_Nm', 'coolant_temp_C', 'Vdc_V'}
            if (not required <= dict(model.validity).keys() or not {'winding', 'junction'} <= roles or
                    magnet_temperature_dependent(self.drive.motor) and 'magnet' not in roles):
                checks.append(_check('thermal.domain', '열 모델의 적용 범위', 'UNKNOWN', '권선·접합부와 온도 의존 자속의 감시 노드, 적용 범위가 필요합니다.'))
            for ph in phases:
                m = ph['metrics']
                stated = {'speed_rpm': m.get('motor_speed_rpm'), 'torque_Nm': m.get('motor_torque_Nm'),
                          'Vdc_V': c['dc_V'], 'coolant_temp_C': c['coolant_C'],
                          'switching_frequency_Hz': self.drive.inverter.switching_frequency_context_Hz, **model.stated_conditions()}
                problems = model.qualification(stated, 'equilibrium_at_coolant')
                if problems:
                    checks.append({**_check('thermal.domain', '열 모델의 검증·운전 범위', 'UNKNOWN', ' / '.join(problems)), 'phase': ph['name']})
            if active and self.limit == 0:
                checks.append(_check('control.zero', '영전류 제어 시 온도 변화', 'UNKNOWN', '온도 변화 중 영전류 서비스 유지가 확인되지 않았습니다.'))
        if (model is None or initial is None or len(thermal_phases) != len(schedule) or
                any(q['status'] not in ('PASS',) for q in checks)):
            return finish()
        sc = Scenario('duty', thermal_phases[0].speed_rpm, c['dc_V'], self.product.dc_limits(),
                      winding_temp_C=winding, magnet_temp_C=magnet, coolant_temp_C=c['coolant_C'],
                      switching_frequency_Hz=self.drive.inverter.switching_frequency_context_Hz)
        try:
            run = repeated_load(self.thermal_drive, sc, model, thermal_phases, c['cycles'], initial, Feedback(True),
                                steps_per_phase=24 if active else 1, allowed=False, resolution_check=active, finite_horizon=True)
        except InputValidationError as exc:
            checks.append(_check('thermal.initial_or_solve', '초기 상태·연성 계산', 'UNKNOWN', str(exc)))
            return finish()
        claim = run['claim']; verdict = {'FEASIBLE': 'PASS', 'INFEASIBLE': 'FAIL'}.get(claim['status'], 'UNKNOWN')
        resolution = run['resolution_check'] or {}
        movement = resolution.get('cycle_peak_change_K') or 0.
        metrics.update(cycles_completed=run['cycles_run'], temperature_uncertainty_K=model.uncertainty_K,
                       resolution_change_K=movement, temperature_feedback=bool(active), initial_temperatures_C=run['initial']['temperatures_C'])
        uncertain = bool(run['qualification_problems']) or resolution.get('stable') is False
        motor = self.drive.motor
        role_nodes = {n.represents: n.node_id for n in model.nodes if n.represents}
        for role, reference, varying in (('winding', motor.reference_winding_temp_C, motor.rs_temperature is not None),
                                         ('magnet', motor.reference_magnet_temp_C, magnet_temperature_dependent(motor))):
            if reference is not None and not varying:
                temperatures = run['peak_events'].get(role_nodes.get(role))
                if (not temperatures or temperatures['minimum_C'] < reference-TEMP_MATCH_TOL_C or
                        temperatures['temperature_C'] > reference+TEMP_MATCH_TOL_C):
                    uncertain = True
                    checks.append(_check('temperature.domain.' + role, '온도별 전기 모델 적용 범위', 'UNKNOWN',
                                         '참조 온도에서만 정의된 저항·자속을 전체 운전온도에 적용할 수 없습니다.'))
        stop = run['stopped']
        first = None
        timing = []
        for node in model.nodes:
            event = run['peak_events'][node.node_id]
            t = event['temperature_C']; margin = node.limit_C - t
            phase = 'initial' if event['phase'] is None else schedule[event['phase']][0]
            pk = {'role': node.represents, 'temperature_C': t, 'minimum_C': event['minimum_C'], 'limit_C': node.limit_C, 'margin_K': margin,
                  'time_s': event['t_s'], 'cycle': event['cycle'], 'phase': phase}
            peaks[node.node_id] = pk
            if node.represents:
                metrics[node.represents + '_peak_C'] = t
            band = model.uncertainty_K + movement
            st = ('UNKNOWN' if uncertain else 'FAIL' if margin < 0 and margin <= -band else
                  'PASS' if margin >= band and stop is None else 'UNKNOWN')
            crossing = run['node_crossings'].get(node.node_id)
            if crossing is not None:
                pk['predicted_crossing_s'] = crossing['t_s']
            hit = None
            if st == 'FAIL' and crossing is not None:
                hit = {'node': node.node_id, 'cycle': crossing['cycle'], 'time_s': crossing['t_s'],
                       'phase': 'initial' if crossing['t_s'] == 0 else schedule[crossing['phase']][0],
                       'basis': 'nominal_model_crossing'}
                if first is None or hit['time_s'] < first['time_s']:
                    first = hit
            timing.append({**_check('temperature.' + node.node_id, {'winding':'권선', 'junction':'접합부', 'magnet':'자석'}.get(node.represents, node.node_id) + ' 최고온도',
                                    st, '모델 오차와 시간 분해능의 변화를 반영한 온도 판정', actual=t, limit=node.limit_C,
                                    unit='°C', margin=margin), 'time_s': hit['time_s'] if hit else event['t_s'],
                           'cycle': hit['cycle'] if hit else event['cycle'], 'phase': hit['phase'] if hit else phase})
        checks.extend(timing)
        governing = min(peaks, key=lambda n: peaks[n]['margin_K']); pk = peaks[governing]
        metrics.update(min_thermal_margin_K=pk['margin_K'], thermal_limiter='temperature.' + governing,
                       peak_cycle=pk['cycle'], peak_phase=pk['phase'], peak_time_s=pk['time_s'])
        if stop or verdict == 'UNKNOWN':
            # A temperature estimated by the model at a failed electrical step is sensitive to integration resolution.
            st = verdict if not uncertain and not (stop and active and stop['t_s'] > 0) else 'UNKNOWN'
            checks.append({**_check('duty.electrical' if stop else 'duty.qualification', '운전 중 전기점' if stop else '열 궤적 판정',
                                    st, claim['detail']), 'time_s': stop['t_s'] if stop else horizon,
                           'cycle': stop['cycle'] if stop else c['cycles'], 'phase': schedule[stop['phase']][0] if stop else None})
        ranges = run['port_ranges']
        nonempty = [r for r in ranges if r]
        if nonempty:
            metrics.update(current_peak_A=max(r['current_A'][1] for r in nonempty),
                           voltage_margin_V=min(r['voltage_margin_V'][0] for r in nonempty),
                           dc_power_min_W=min(r['dc_power_W'][0] for r in nonempty), dc_power_max_W=max(r['dc_power_W'][1] for r in nonempty))
        for ph, rng in zip([p for p in phases if p['name'] != 'preload'], ranges):
            if not rng:
                continue
            ph['port_ranges'] = {key: list(pair) for key, pair in rng.items()}
            torques = [self.reducer.output_from_motor(ph['metrics']['motor_speed_rpm'], tq, c['oil_C']).get('T_o_Nm') for tq in rng['shaft_torque_Nm']]
            if None in torques:
                checks.append(_check('service.torque', '출력축 토크 추종', 'UNKNOWN', '열 궤적에서 출력축 토크를 다시 계산할 수 없습니다.'))
                continue
            requested = ph['request_torque_Nm']; worst = max(torques, key=lambda tq: abs(tq-requested)); error = abs(worst-requested)
            tolerance = _tolerance(requested)
            checks.append(_check('service.torque', '열 궤적의 출력축 토크 잔차', 'PASS' if error <= tolerance else 'UNKNOWN',
                                 '모터 계산 토크를 감속기 출력으로 역검산했습니다.', actual=error, limit=tolerance, unit='N·m', margin=tolerance-error))
            if ph['name'] == 'load' and stop is None and not uncertain and error <= tolerance:
                metrics['delivered_torque_Nm'] = worst
                metrics['dc_power_W'] = max(rng['dc_power_W'], key=abs)
        return finish(first)
