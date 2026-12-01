"""A selector, an archived drive and a newly issued pack are different evidence inputs."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from traction_workbench import api, spec_fixtures
from traction_workbench.errors import InputValidationError
from traction_workbench.identity import content_sha256
from traction_workbench.io import drive_from_dict
from traction_workbench.project import Project, builtin_project
from traction_workbench.studies.requirement_study import draft_requirement
from traction_workbench.studies.workbook import Study, execute


NAME = 'SYNTH_IPMSM_200KW_REF_V1'
MAP = 'MANUFACTURED_FLUX_MAP_TEST_DRIVE'
REQUEST = '정적 축 토크 80 N·m, 기계 2500 rpm, 인버터 DC 단자 600 V'


def new_study(project):
    study = Study(project)
    study.set_task('requirement', draft_requirement(REQUEST, 'TRANSFER-80')['body'])
    return study


def reissue(tmp_path, monkeypatch, *, resistance=None):
    changed = tmp_path / 'ref'
    shutil.copytree(spec_fixtures.spec_dir(), changed)
    file = changed / 'synthetic_drive.json'
    model = json.loads(file.read_bytes())
    if resistance is None:
        model['declared_operating_domain']['I_peak_max_A'] = 30
    else:
        model['parameters']['Rs_phase_ohm'] = resistance
    file.write_text(json.dumps(model), encoding='utf-8')
    monkeypatch.setenv('TWB_SPEC_DIR', str(changed))


def test_reference_selection_embeds_replayable_physics_and_reselection_marks_real_change(tmp_path, monkeypatch):
    study = new_study(builtin_project().with_section('drive', {'builtin': NAME}))
    run = study.run('requirement')
    assert run['result']['verdict'] == 'PASS'
    path = tmp_path / 'run.twb-study.json'
    study.save(path)
    reissue(tmp_path, monkeypatch)
    reopened = Study.load(path)
    assert not reopened.impact(run)
    assert reopened.replay(run['id'])['id'] == run['id']
    reopened.project = reopened.project.with_section('drive', {'builtin': NAME})
    assert 'sections.drive.data.reference_sha256' in reopened.impact(run)
    with pytest.raises(InputValidationError):
        reopened.decide(run['id'], 'adopt', 'requirement', 'review')
    assert reopened.run('requirement')['result']['verdict'] == 'FAIL'
    assert reopened.replay(run['id'])['result']['verdict'] == 'PASS'


def test_unpinned_legacy_evidence_compares_the_old_engine_snapshot_before_acceptance(tmp_path, monkeypatch):
    # Construct the pre-0.9.1 layout without binding today's reference files into its historical digests.
    doc = builtin_project().to_dict()
    doc['sections']['drive']['data'] = {'builtin': NAME}
    project = Project.from_dict(doc, capture_references=False)
    study = new_study(project)
    old = execute('requirement', study.tasks['requirement'], doc)
    study.add_run(old, doc)
    path = study.save(tmp_path / 'old.twb-study.json')
    assert Study.load(path).replay(old['id'])['id'] == old['id']
    reissue(tmp_path, monkeypatch)
    reopened = Study.load(path)
    assert reopened.latest('requirement')['result']['verdict'] == 'PASS'
    assert 'sections.drive.data.reference_changed' in reopened.impact(old)
    with pytest.raises(InputValidationError, match='reference_changed'):
        reopened.replay(old['id'])
    with pytest.raises(InputValidationError):
        reopened.decide(old['id'], 'adopt', 'requirement', 'review')
    assert reopened.run('requirement')['result']['verdict'] == 'FAIL'


def test_map_captures_borrowed_electrical_data_and_fault_product_refreshes_legacy_alias(tmp_path, monkeypatch):
    base = builtin_project().to_dict()
    base['sections']['drive']['data'] = {'builtin': MAP}
    legacy = Project.from_dict(base, capture_references=False)
    frozen = legacy.capture_drive()
    spec = frozen.data('drive')
    assert set(spec['reference_files']) == {'manufactured_flux_map.json', 'synthetic_drive.json'}
    original = api.fault_product(legacy).drive
    expected = content_sha256(original)
    reissue(tmp_path, monkeypatch, resistance=.041)
    frozen_motor = drive_from_dict(spec)
    renewed = api.fault_product(legacy).drive
    assert content_sha256(frozen_motor) == expected
    assert original.provenance.sha256 == renewed.provenance.sha256  # the magnetic table is unchanged
    assert renewed.motor.Rs_ohm == .041 and content_sha256(renewed) != expected


def test_self_contained_supplier_study_opens_without_any_demonstration_reference(tmp_path):
    # Keep a nonempty project, requirement and verified record, then start a clean interpreter.
    repo = Path(__file__).resolve().parents[1]
    drive = json.loads((repo / 'examples/drives/synthetic_ipmsm_declared_units.json').read_bytes())
    study = new_study(builtin_project().with_section('drive', drive.get('drive', drive)))
    study.run('requirement')
    path = study.save(tmp_path / 'inline.json')
    script = '''
import sys
from traction_workbench import spec_fixtures as fixtures
fixtures.data_roots = lambda: ()
from traction_workbench.studies.workbook import Study
study = Study.load(sys.argv[1])
old = study.latest('requirement')
assert old['result']['verdict'] == 'PASS' and study.replay(old['id'])['result'] == old['result']
'''
    env = {**os.environ, 'PYTHONPATH': str(repo / 'src'), 'TWB_SPEC_DIR': str(tmp_path / 'missing')}
    subprocess.run([sys.executable, '-c', script, str(path)], cwd=tmp_path, env=env, check=True)


def test_missing_legacy_reference_keeps_history_and_unrelated_calculations_accessible(tmp_path, monkeypatch):
    from traction_workbench.studies.workbook import example_input
    doc = builtin_project().to_dict()
    doc['sections']['drive']['data'] = {'builtin': NAME}
    study = new_study(Project.from_dict(doc, capture_references=False))
    historical = execute('requirement', study.tasks['requirement'], doc)
    study.add_run(historical, doc)
    path = study.save(tmp_path / 'history.json')
    monkeypatch.setenv('TWB_SPEC_DIR', str(tmp_path / 'removed'))
    restored = Study.load(path)
    assert restored.project.drive_reference_error
    assert restored.latest('requirement')['result']['verdict'] == 'PASS'
    assert 'sections.drive.data.reference_unavailable' in restored.impact(historical)
    with pytest.raises(InputValidationError, match='reference_unavailable'):
        restored.replay(historical['id'])
    restored.set_task('correlation', example_input('correlation'))
    assert restored.run('correlation')['result']['status'] == 'PASS'


def test_historic_single_file_pin_is_equivalent_only_with_all_referenced_bytes(tmp_path, monkeypatch):
    from traction_workbench.project import digest
    selected = builtin_project().with_section('drive', {'builtin': NAME})
    portable = selected.data('drive')
    pinned = {k:v for k,v in portable.items() if k != 'reference_files'}
    old = {'sections': {'drive': digest(pinned)}, 'project_id': selected.id}
    assert selected.stale_sections(old) == []
    bare = {'sections': {'drive': digest({'builtin': NAME})}, 'project_id': selected.id}
    assert selected.stale_sections(bare) == ['drive']
    reissue(tmp_path, monkeypatch)
    assert selected.with_section('drive', {'builtin': NAME}).stale_sections(old) == ['drive']
    map_project = selected.with_section('drive', {'builtin': MAP})
    map_pin = {k:v for k,v in map_project.data('drive').items() if k != 'reference_files'}
    assert map_project.stale_sections({'sections': {'drive': digest(map_pin)}, 'project_id': selected.id}) == ['drive']


def test_verification_cache_tracks_reissued_expected_values_and_manifest(tmp_path, monkeypatch):
    import hashlib
    from traction_workbench.service import acceptance_summary
    folder = tmp_path / 'reference'
    shutil.copytree(spec_fixtures.spec_dir(), folder)
    monkeypatch.setenv('TWB_SPEC_DIR', str(folder))
    old = acceptance_summary()
    assert old['manifest_ok'] and old['all_pass']
    golden = folder / 'golden_forward.json'
    data = json.loads(golden.read_bytes())
    data['cases'][0]['expected']['Pdc_W'] += 10000
    golden.write_text(json.dumps(data), encoding='utf-8')
    observed = acceptance_summary()
    assert not observed['manifest_ok'] and not observed['all_pass'] and not observed['rows'][0]['pass']
    manifest = folder / 'manifest.json'
    reissued = json.loads(manifest.read_bytes())
    entry = next(r for r in reissued['files'] if r['name'] == golden.name)
    entry.update(sha256=hashlib.sha256(golden.read_bytes()).hexdigest(), size_bytes=golden.stat().st_size)
    manifest.write_text(json.dumps(reissued), encoding='utf-8')
    after = acceptance_summary()
    assert after['manifest_ok'] and not after['all_pass']
