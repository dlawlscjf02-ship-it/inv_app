from traction_workbench import resources
from traction_workbench.examples import examples_dir
from traction_workbench.spec_fixtures import spec_dir


def test_relocated_wheel_finds_its_own_cases_and_reference(tmp_path, monkeypatch):
    target = tmp_path / "team-plugins"
    data = target / "share" / "traction-workbench"
    reference = data / "reference" / "traction_workbench_spec_v1"
    reference.mkdir(parents=True)
    (reference / "manifest.json").write_text("{}", encoding="utf-8")
    (data / "examples").mkdir()
    (tmp_path / "examples").mkdir()
    monkeypatch.delenv("TWB_SPEC_DIR", raising=False)
    monkeypatch.setattr(resources, "__file__", str(target / "traction_workbench" / "resources.py"))
    assert spec_dir() == reference
    assert examples_dir() == data / "examples"
