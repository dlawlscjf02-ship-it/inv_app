"""Read and verify stored studies on the shipping Qt worker without losing a newer document."""
import hashlib
import json
import os
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QFileDialog

from traction_workbench.desktop.main_window import MainWindow
from traction_workbench.desktop.pages import study as study_page, study_open
from traction_workbench.desktop import widgets
from traction_workbench.errors import InputValidationError
from traction_workbench.project import builtin_project
from traction_workbench.studies.workbook import Study, _file_fingerprint, fingerprint


def drain(until):
    deadline = time.monotonic() + 30
    while not until():
        QApplication.processEvents()
        assert time.monotonic() < deadline, "desktop worker did not settle"
        time.sleep(.002)
    QApplication.processEvents()


@pytest.fixture
def window():
    import matplotlib
    matplotlib.use("QtAgg")
    app = QApplication.instance() or QApplication([])
    old = app.property("twb_selftest")
    app.setProperty("twb_selftest", True)
    win = MainWindow()
    win.runner.synchronous = False
    win.show()
    win.show_page("study")
    QApplication.processEvents()
    yield win
    win.runner.cancel_all()
    drain(lambda: not win.runner.active)
    win.close()
    app.processEvents()
    app.setProperty("twb_selftest", old)


def stored(tmp_path, name, *, with_run=False):
    doc = Study(builtin_project())
    if with_run:
        from traction_workbench.studies.bus_energy import example
        body = example()
        body["candidates"] = body["candidates"][:1]
        body["corners"] = body["corners"][:1]
        doc.set_task("bus_energy", body, name)
        doc.run("bus_energy")
    else:
        doc.set_task("requirement", {}, name)
    path = tmp_path / (name + ".json")  # schema dispatch must not depend on .twb-study.json
    doc.save(path)
    return path, doc


def hold(monkeypatch, path):
    entered, released = threading.Event(), threading.Event()
    threads = []
    original = study_open.prepare
    def gate(progress, p, *args):
        if str(p) == str(path):
            threads.append(threading.get_ident())
            entered.set()
            assert released.wait(25)
        return original(progress, p, *args)
    monkeypatch.setattr(study_open, "prepare", gate)
    return entered, released, threads


def test_dialog_reads_once_off_thread_and_keeps_verified_save_identity(window, tmp_path, monkeypatch):
    path, archived = stored(tmp_path, "파형 기록", with_run=True)
    raw = path.read_bytes()
    path.write_bytes(b"\xef\xbb\xbf" + raw)
    p = window.pages["study"]
    before = p.study
    ui = threading.get_ident()
    parsed, checked = [], []
    original = study_open.parse_json
    monkeypatch.setattr(study_open, "parse_json", lambda *a, **kw: parsed.append(threading.get_ident()) or original(*a, **kw))
    from_file = Study.from_file_document.__func__
    monkeypatch.setattr(Study, "from_file_document", classmethod(
        lambda cls,*a,**kw: checked.append(threading.get_ident()) or from_file(cls,*a,**kw)))
    entered, released, worker_threads = hold(monkeypatch, path)
    ticks, outcomes = [], []
    window.runner.task_finished.connect(lambda key, s: outcomes.append(s) if key == study_open.KEY else None)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(path), "JSON"))
    try:
        assert p.open_study()
        drain(entered.is_set)
        assert p.study is before and window.runner.busy()
        QTimer.singleShot(0, lambda: ticks.append(threading.get_ident()))
        drain(lambda: ticks)
        assert ticks == [ui]
    finally:
        released.set()
    drain(lambda: outcomes)
    assert outcomes == ["ok"] and parsed == checked == worker_threads and checked[0] != ui
    assert p.study.to_dict() == archived.to_dict() and p.file_path == str(path)
    assert p.study._saved_files[path.resolve()] == hashlib.sha256(path.read_bytes()).hexdigest()
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(InputValidationError):
        p.study.save(path)
    assert path.read_text(encoding="utf-8") == "{}"


@pytest.mark.parametrize("change", ["question", "reason", "cancel"])
def test_changes_or_escape_before_delivery_keep_whole_working_study(window, tmp_path, monkeypatch, change):
    path, _ = stored(tmp_path, "old")
    page = window.pages["study"]
    previous, prior_project = page.study, window.state.project
    done = []
    window.runner.task_finished.connect(lambda key,outcome: done.append(outcome) if key == study_open.KEY else None)
    entered, released, _ = hold(monkeypatch, path)
    try:
        page.request_open(path)
        drain(entered.is_set)
        if change == "question":
            page.question.setPlainText("a new requirement on the live study")
        elif change == "reason":
            page.reason.setText("retain my unrecorded physical explanation")
        else:
            window.cancel_current()
    finally:
        released.set()
    drain(lambda: done)
    assert done == ["cancelled"] and page.study is previous and window.state.project is prior_project and page.file_path is None
    if change == "question":
        assert previous.tasks[page.kind]["question"] == "a new requirement on the live study"
    elif change == "reason":
        assert page._unsaved_notes[page.kind] == page.reason.text() == "retain my unrecorded physical explanation"


def test_newer_file_wins_even_if_older_worker_finishes_later(window, tmp_path, monkeypatch):
    a, _ = stored(tmp_path, "first")
    b, _ = stored(tmp_path, "second")
    entered, released, _ = hold(monkeypatch, a)
    done = []
    window.runner.done.connect(lambda label,_,outcome: done.append((label,outcome)))
    try:
        window.open_case(str(a))
        drain(entered.is_set)
        window.open_case(str(b))
    finally:
        released.set()
    drain(lambda: len(done) == 2)
    assert sorted(x[1] for x in done) in (["ok", "replaced"], ["cancelled", "ok"])
    p = window.pages["study"]
    assert p.study.tasks["requirement"]["question"] == "second"
    assert p.file_path == str(b) and window.current_page() == "study"


def test_menu_rejection_or_corrupt_hash_does_not_discard_current_project_or_notes(window, tmp_path, monkeypatch):
    path, _ = stored(tmp_path, "verified", with_run=True)
    p = window.pages["study"]
    previous = p.study
    p.reason.setText("existing draft")
    done, errors = [], []
    window.runner.task_finished.connect(lambda key,s: done.append(s) if key == study_open.KEY else None)
    monkeypatch.setattr(study_page, "confirm", lambda *args: False)
    window.open_case(str(path))
    drain(lambda: done)
    assert done == ["cancelled"] and p.study is previous
    value = json.loads(path.read_bytes())
    value["runs"][0]["result"]["summary"] = "changed archived waveform evidence"
    path.write_text(json.dumps(value),encoding="utf-8")
    monkeypatch.setattr(widgets,"error_box",lambda _owner,_title,msg: errors.append(msg))
    window.open_case(str(path))
    drain(lambda: len(done)==2)
    assert done[-1] == "error" and errors and p.study is previous and p.file_path is None
    assert p.reason.text() == "existing draft"


def test_direct_api_is_synchronous_and_generic_case_still_runs(window, tmp_path, monkeypatch):
    path, src = stored(tmp_path, "stored API")
    p = window.pages["study"]
    assert p.open_study(path) is True and p.study.tasks == src.tasks
    called = []
    case = tmp_path / "engineering-case.json"
    case.write_text('{"name":"drive test"}', encoding="utf-8")
    decision = window.pages["decision"]
    monkeypatch.setattr(decision, "start", lambda name, data, _overrides: called.append((name,data)))
    window.open_case(str(case))
    drain(lambda: called and not window.runner.active)
    assert called == [(case.name, {"name":"drive test"})]
    assert window.current_page() == "decision" and p.study.tasks == src.tasks


def test_streamed_identity_matches_existing_canonical_hash_across_chunks():
    doc = {"한계": [1, -0.0, 1e-22, "a\\b\nc", False, None, {"x": 3.}] * 2800, "α": "µF"}
    calls = []
    assert _file_fingerprint(doc, lambda: calls.append(True)) == fingerprint(doc)
    assert len(calls) > 2


def test_file_menu_escape_before_navigation_and_project_schema_dispatch(window, tmp_path, monkeypatch):
    p = window.pages["study"]
    path, _ = stored(tmp_path, "pending file")
    doc = p.study
    window.show_page("project")
    entered, released, _ = hold(monkeypatch, path)
    try:
        window.open_case(str(path))
        drain(entered.is_set)
        window.cancel_current()
    finally:
        released.set()
    drain(lambda: not window.runner.active)
    assert window.current_page()=="project" and p.study is doc
    project = builtin_project().to_dict()
    project["project"]["id"] = "REQUESTED-PROJECT"
    product = tmp_path / "product.json"
    product.write_text(json.dumps(project),encoding="utf-8")
    window.open_case(str(product))
    drain(lambda: window.state.project.id=="REQUESTED-PROJECT" and not window.runner.active)
    assert window.current_page()=="project"


def test_replacement_queued_in_discard_confirmation_cannot_apply_an_older_file(window, tmp_path, monkeypatch):
    a,_=stored(tmp_path,"old confirmation")
    b,_=stored(tmp_path,"new confirmation")
    p=window.pages["study"]
    p.reason.setText("unsaved before requesting a new file")
    prompts=[]
    def replace_during_dialog(*_):
        prompts.append(True)
        if len(prompts)==1:
            p.request_open(b)
        return True
    monkeypatch.setattr(study_page,"confirm",replace_during_dialog)
    p.request_open(a)
    drain(lambda: p.file_path==str(b) and not window.runner.active)
    assert len(prompts)==2 and p.study.tasks["requirement"]["question"]=="new confirmation"


def test_ctrl_o_recognises_renamed_workspace_and_rejects_unknown_document(window, tmp_path, monkeypatch):
    """The same shortcut opens the four supported engineering documents by their contents."""
    from PySide6.QtGui import QAction, QKeySequence
    from traction_workbench.desktop import workspace
    from pathlib import Path

    action = next(a for a in window.findChildren(QAction) if a.shortcut() == QKeySequence.Open)
    assert action.text() in ("파일 열기…", "Open file…")
    opened, documents, errors = [], [], []
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda _w, title, *_: (opened.append(title) or documents.pop(0), 'JSON'))
    monkeypatch.setattr(widgets, 'error_box', lambda _w, _label, msg: errors.append(msg))
    page = window.pages['study']
    project = builtin_project().to_dict()
    project['project']['id'] = 'OPEN-PROJECT'
    project_file = tmp_path / '01.json'
    project_file.write_text(json.dumps(project))
    doc, _ = stored(tmp_path, '02')
    ws = workspace.build(window)
    ws['project']['project']['id'] = 'OPEN-WORKSPACE'
    workspace_path = tmp_path / '03.json'
    workspace.save(ws, workspace_path)
    case_path = tmp_path / '04.json'
    example = Path(__file__).resolve().parents[1] / 'examples' / 'cases' / 'req_ts_012_600V.json'
    case_path.write_bytes(example.read_bytes())
    verdict = window.pages['decision'].banner
    bad = tmp_path / '05.json'
    bad.write_text('{"schema":"unsupported/77"}')
    documents.extend(str(p) for p in (project_file, doc, workspace_path, case_path, bad))
    for path in (project_file, doc, workspace_path, case_path, bad):
        action.trigger()
        drain(lambda: not window.runner.active)
        if path == project_file:
            assert window.current_page() == 'project' and window.state.project.id == 'OPEN-PROJECT'
        elif path == doc:
            assert window.current_page() == 'study' and page.file_path == str(doc)
        elif path == workspace_path:
            assert window._ws_path == str(workspace_path) and window.state.project.id == 'OPEN-WORKSPACE'
        elif path == case_path:
            assert window.current_page() == 'decision' and verdict.big.text() in ('PASS','FAIL','UNKNOWN')
        else:
            assert window.state.project.id == 'OPEN-WORKSPACE' and window.current_page()=='decision' and errors
    assert len(opened) == 5 and len(set(opened)) == 1 and ('작업 공간' in opened[0] or 'workspace' in opened[0])
