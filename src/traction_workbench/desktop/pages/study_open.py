"""Open a validated engineering document without replacing the user's working copy during the read."""
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QSignalBlocker

from ... import progress as task_progress
from ...files import parse_json
from ...i18n import tr
from ...project import Project, SCHEMA as PROJECT_SCHEMA
from ...studies.workbook import SCHEMA, Study, fingerprint
from .. import workspace

KEY = "study_open"


@dataclass
class Prepared:
    kind: str
    document: object
    signature: str | None = None
    previous_signature: str | None = None


def signature(study):
    return fingerprint([study.project.to_dict(), study.tasks, study.choices, [r["id"] for r in study.runs]])


def prepare(progress, path, generic, previous):
    path = Path(path)
    progress(.02, tr("파일 읽는 중", "Reading file"))
    raw = path.read_bytes()
    progress(.12, tr("JSON과 수치 검증 중", "Parsing JSON and checking numeric fields"))
    with task_progress.span(1, "") as checks:
        doc = parse_json(raw.decode("utf-8-sig"), checkpoint=checks.step)
    schema = doc.get("schema") if isinstance(doc, dict) else None
    if schema == SCHEMA or not generic:
        progress(.45, tr("프로젝트·실행 식별값·결정 이력 검증 중", "Verifying project, run identities and decision history"))
        with task_progress.span(1, "") as checks:
            study = Study.from_file_document(path, doc, raw, checkpoint=checks.step)
        progress(.95, tr("연구 입력 확인 중", "Checking study inputs"))
        project, tasks, choices, runs = previous
        prepared = Prepared("study", study, signature(study), fingerprint([project.to_dict(), tasks, choices, runs]))
    elif schema == PROJECT_SCHEMA:
        progress(.55, tr("제품 자료 검증 중", "Validating product data"))
        prepared = Prepared("project", Project.from_dict(doc))
    elif schema == workspace.SCHEMA:
        prepared = Prepared("workspace", workspace.check(doc))
    elif isinstance(doc, dict) and schema in (None, "traction-workbench/case@1"):
        prepared = Prepared("case", doc)
    else:
        raise ValueError(tr(f"일반 열기로 읽을 수 없는 파일 형식입니다 ({schema}). 연구·프로젝트·작업 공간·요구 케이스 JSON을 선택하세요.",
                            f"Unsupported document type ({schema}). Select a study, project, workspace or requirement case JSON."))
    progress(1., tr("읽기 완료", "File read complete"))
    return prepared


def stamp(page):
    # Runs/decisions are immutable and edited task/project inputs increment the generation.
    # Draft decision notes live on the page and must survive even if no study input changed.
    return (page.study, page._generation, page.file_path, tuple(r["id"] for r in page.study.runs),
            len(page.study.choices), dict(page._unsaved_notes))


def matches(page, initial):
    if stamp(page) == initial:
        return True
    page.next_action.setText(tr("읽는 동안 연구가 변경되어 현재 입력과 메모를 유지했습니다. 파일을 다시 열 수 있습니다.",
                                "The study changed while reading. Current inputs and notes were kept. Reopen the file to continue."))
    return False


def can_replace(page, confirm, previous_signature=None):
    if previous_signature is None:
        previous_signature = signature(page.study)
    pending = any(page._unsaved_notes.values()) or previous_signature != page._saved_study
    return not pending or confirm(
        page, tr("연구 열기", "Open study"),
        tr("저장하지 않은 입력 또는 선택 이유가 있습니다. 변경을 버리고 선택한 연구를 열까요?",
           "Discard unsaved study inputs or decision notes and open the selected study?"),
    )


def install(page, path, prepared):
    new = prepared.document
    kind = new.runs[-1]["kind"] if new.runs else next(iter(new.tasks), "offer")
    # Change selection before the single refresh emitted by set_project.
    with QSignalBlocker(page.kind_box):
        page.select_kind(kind)
    page.kind = kind
    page.study = new
    page.file_path = str(path)
    page._unsaved_notes.clear()
    page._saved_study = prepared.signature
    page.win.state.set_project(new.project)
    return True


def request(page, path, *, generic=False, confirm):
    """One last-request-wins key for the study button, File/Open and command-line startup."""
    probe = stamp(page)
    win = page.win
    # Edits replace task inputs and decisions append immutable records. Isolate the
    # editable question dictionaries without copying recorded waveforms on the UI.
    document = page.study
    previous = (document.project, {k: dict(v) for k, v in document.tasks.items()},
                list(document.choices), [r["id"] for r in document.runs])

    def accept_result(ready):
        if ready.kind == "workspace":
            return matches(page, probe) and win._confirm_discard() and matches(page, probe)
        if ready.kind == "project":
            return matches(page, probe)
        if ready.kind != "study":
            return True
        return matches(page, probe) and can_replace(page, confirm, ready.previous_signature) and matches(page, probe)

    def accept(ready):
        if ready.kind == "study":
            install(page, path, ready)
            if generic:
                win.show_page("study")
        elif ready.kind == "project":
            win.state.set_project(ready.document, reload_inputs=True)
            win.show_page("project")
        elif ready.kind == "workspace":
            win._install_workspace(path, ready.document)
        else:
            win.show_page("decision")
            if not win.page_unavailable("decision"):
                view = win.pages["decision"]
                name = Path(path).name
                view.banner.set("NONE", tr(f"{name} 평가 중…", f"evaluating {name}…"))
                view.start(name, ready.document, [])

    def failed(msg, _traceback):
        if generic:
            from ..widgets import error_box
            error_box(win, tr("파일 열기 오류", "File open error"), msg)
        else:
            page.show_error(msg)

    return win.runner.run(KEY, tr("파일 열기", "Open file") + f" · {Path(path).name}", prepare, accept,
                          str(path), generic, previous, on_error=failed, accept_result=accept_result)
