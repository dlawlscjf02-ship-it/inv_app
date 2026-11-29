"""Workspace: the inputs of every page, the page data behind them and the project, in one file (``twb-workspace/1``).

What is kept
    * every input widget under a page's registered input areas (the widgets whose change marks a shown result as
      computed from earlier inputs), addressed by its attribute path on the page (``torque``, ``ab.A.rth``,
      ``lim.fsw_max.1``): a code name, the same in every language, never a position in the layout;
    * widgets that hold more than they show (the thermal network editor's nodes, a curve grid showing one curve of
      several, a table of rules with choice cells) through their own ``workspace_state`` / ``restore_workspace``;
    * data a page keeps next to its widgets that reaches a calculation (a loaded temperature trace, datasheet modules
      of the A/B candidates, a measured EMI trace and its calibration binding, a winding hand-over), named by the
      page in ``workspace_data``;
    * the active project (product data), so a workspace reproduces its calculations on another PC.

What is not kept: results.  They are recomputed from the restored inputs (the records hold their own inputs).

Restoring puts the project first (pages reload their product inputs from it), then every page's fields in the order
they were saved (a preset chooser before the fields it fills), then the page data.  A saved value the current app
cannot take - a field that no longer exists, a choice no longer offered, a number outside the field's range, a table
with other columns - is reported, never guessed.
"""

from __future__ import annotations

import copy
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractSpinBox, QCheckBox, QComboBox, QDoubleSpinBox, QLineEdit, QListWidget, QMainWindow,
                               QPlainTextEdit, QRadioButton, QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget,
                               QTextEdit, QWidget)

from .. import __version__
from ..i18n import language, tr
from ..io import load_json_file, write_file
from .inputs import input_widgets

SCHEMA = "twb-workspace/1"
SUFFIX = ".twb-workspace.json"
_DEPTH = 4
_NO = object()


# ---------------------------------------------------------------------------------------------- values of widgets
def _jsonable(x):
    """``x`` as JSON data (tuples become lists), or ``_NO`` when it has no JSON form."""
    def conv(v):
        if isinstance(v, (tuple, list)):
            return [conv(i) for i in v]
        if isinstance(v, dict):
            return {str(k): conv(i) for k, i in v.items()}
        if v is None or isinstance(v, (bool, int, str)):
            return v
        if isinstance(v, float):
            if not math.isfinite(v):
                raise TypeError
            return v
        tolist = getattr(v, "tolist", None)            # numpy arrays and scalars
        if tolist is not None:
            return conv(tolist())
        raise TypeError
    try:
        return conv(x)
    except (TypeError, ValueError):
        return _NO


def _is_input(w) -> bool:
    """A widget that carries an input (the same kinds as ``inputs.input_widgets``, which marks results stale)."""
    if isinstance(w, QLineEdit):
        return not (isinstance(w.parent(), (QAbstractSpinBox, QComboBox)) or w.isReadOnly())
    if isinstance(w, (QAbstractSpinBox, QComboBox, QCheckBox, QRadioButton, QTableWidget)):
        return True
    if isinstance(w, (QPlainTextEdit, QTextEdit)):
        return not w.isReadOnly()
    if isinstance(w, QListWidget):
        return bool(w.property("twb_checked_input"))
    return False


def _entry(w) -> dict | None:
    if hasattr(type(w), "workspace_state"):
        return {"t": "state", "v": w.workspace_state()}
    if isinstance(w, QDoubleSpinBox):
        return {"t": "num", "v": float(w.value())}
    if isinstance(w, QSpinBox):
        return {"t": "int", "v": int(w.value())}
    if isinstance(w, QAbstractSpinBox):
        return {"t": "spintext", "v": w.text()}
    if isinstance(w, QComboBox):
        e = {"t": "combo", "i": w.currentIndex(), "n": w.count(), "text": w.currentText()}
        d = _jsonable(w.currentData())
        if d is not _NO and d is not None:
            e["data"] = d
        if w.isEditable():
            e["edit"] = w.currentText()
        return e
    if isinstance(w, (QCheckBox, QRadioButton)):
        return {"t": "check", "v": bool(w.isChecked())}
    if isinstance(w, (QPlainTextEdit, QTextEdit)):
        return {"t": "ptext", "v": w.toPlainText()}
    if isinstance(w, QTableWidget):
        return _table_entry(w)
    if isinstance(w, QListWidget) and w.property("twb_checked_input"):
        return {"t": "selected_ids", "v": [w.item(i).data(Qt.UserRole) for i in range(w.count())
                                           if w.item(i).checkState() == Qt.Checked]}
    if isinstance(w, QLineEdit):
        return {"t": "text", "v": w.text()}
    return None


def _table_entry(t: QTableWidget) -> dict:
    rows = []
    for i in range(t.rowCount()):
        row = []
        for j in range(t.columnCount()):
            cw = t.cellWidget(i, j)
            if cw is not None:
                row.append({"w": _entry(cw)})
                continue
            it = t.item(i, j)
            if it is None:
                row.append(None)
            elif it.data(Qt.CheckStateRole) is not None:
                row.append({"s": it.text(), "c": it.checkState() == Qt.Checked, "checkbox": True})
            else:
                row.append(it.text())
        rows.append(row)
    e = {"t": "table", "cols": t.columnCount(), "rows": rows,
         "heads": [(t.horizontalHeaderItem(j).text() if t.horizontalHeaderItem(j) else "") for j in range(t.columnCount())]}
    vh = [(t.verticalHeaderItem(i).text() if t.verticalHeaderItem(i) else "") for i in range(t.rowCount())]
    if any(vh):
        e["vheads"] = vh
    return e


def _apply(w, e: dict, path: str) -> list[str]:
    """Put saved entry ``e`` into widget ``w``; the problems (never a silent substitute)."""
    kind = e.get("t")
    try:
        if kind == "state" and hasattr(w, "restore_workspace"):
            return [f"{path}: {p}" for p in (w.restore_workspace(e.get("v")) or [])]
        if kind == "num" and isinstance(w, QDoubleSpinBox):
            v = float(e["v"])
            tol = 0.51 * 10.0 ** (-w.decimals())
            if not math.isfinite(v) or not w.minimum()-tol <= v <= w.maximum()+tol:
                return [tr(f"{path}: 저장된 값 {v:g}이 입력 범위 [{w.minimum():g}, {w.maximum():g}] 밖",
                           f"{path}: saved value {v:g} is outside the field range [{w.minimum():g}, {w.maximum():g}]")]
            w.setValue(v)
            return []
        if kind == "int" and isinstance(w, QSpinBox):
            v = e["v"]
            if type(v) is not int or not w.minimum() <= v <= w.maximum():
                return [tr(f"{path}: 저장된 값 {v!r}이 정수 입력 범위 밖", f"{path}: saved value {v!r} outside integer range")]
            w.setValue(v)
            return []
        if kind == "spintext" and isinstance(w, QAbstractSpinBox):
            w.lineEdit().setText(str(e["v"]))
            return []
        if kind == "combo" and isinstance(w, QComboBox):
            if "edit" in e and w.isEditable():
                i = w.findText(e["edit"])
                if i >= 0:
                    w.setCurrentIndex(i)
                else:
                    w.setEditText(e["edit"])
                return []
            i = _combo_index(w, e)
            if i is None:
                return [tr(f"{path}: 저장된 선택 '{e.get('text', '')}'이 현재 선택지에 없음 — 바꾸지 않음",
                           f"{path}: the saved choice '{e.get('text', '')}' is not offered now - left unchanged")]
            w.setCurrentIndex(i)
            return []
        if kind == "check" and isinstance(w, (QCheckBox, QRadioButton)):
            if not isinstance(e["v"], bool):
                raise ValueError("boolean expected")
            if bool(e["v"]) or isinstance(w, QCheckBox):
                w.setChecked(bool(e["v"]))
            return []
        if kind == "selected_ids" and isinstance(w, QListWidget) and w.property("twb_checked_input"):
            items = {w.item(i).data(Qt.UserRole): w.item(i) for i in range(w.count())}
            if not isinstance(e["v"], list) or any(key not in items for key in e["v"]):
                raise ValueError(tr("선택한 항목을 찾을 수 없습니다", "a selected item is unavailable"))
            for key, item in items.items():
                item.setCheckState(Qt.Checked if key in e["v"] else Qt.Unchecked)
            return []
        if kind == "ptext" and isinstance(w, (QPlainTextEdit, QTextEdit)):
            w.setPlainText(str(e["v"]))
            return []
        if kind == "table" and isinstance(w, QTableWidget):
            return _apply_table(w, e, path)
        if kind == "text" and isinstance(w, QLineEdit):
            w.setText(str(e["v"]))
            return []
    except (KeyError, TypeError, ValueError) as exc:
        return [tr(f"{path}: 저장된 값을 읽지 못함 ({exc})", f"{path}: the saved value could not be read ({exc})")]
    return [tr(f"{path}: 저장된 종류({kind})와 현재 입력 칸의 종류가 다름 — 바꾸지 않음",
               f"{path}: the saved kind ({kind}) does not match the current field - left unchanged")]


def _combo_index(w: QComboBox, e: dict):
    if "data" in e:
        for k in range(w.count()):
            d = _jsonable(w.itemData(k))
            if d is not _NO and d == e["data"]:
                return k
        return None                        # the stable choice ID was removed; guessing by position changes the case
    if e.get("text"):
        k = w.findText(e["text"])
        if k >= 0:
            return k
    if e.get("n") == w.count() and 0 <= int(e.get("i", -1)) < w.count():   # same list (text in another language)
        return int(e["i"])
    return None


def _apply_table(t: QTableWidget, e: dict, path: str) -> list[str]:
    cols = int(e["cols"])
    check_columns = {j for j in range(t.columnCount()) if any(
        t.item(i, j) is not None and t.item(i, j).data(Qt.CheckStateRole) is not None for i in range(t.rowCount()))}
    if cols != t.columnCount():
        if not t.property("twb_dynamic_columns"):
            return [tr(f"{path}: 저장된 표의 열 수 {cols}가 현재 {t.columnCount()}와 다름 — 표를 바꾸지 않음",
                       f"{path}: the saved table has {cols} columns, the current one {t.columnCount()} - left "
                       f"unchanged")]
        t.setColumnCount(cols)
    if t.property("twb_dynamic_columns") and e.get("heads"):
        t.setHorizontalHeaderLabels(e["heads"])
    problems = []
    t.setRowCount(0)
    t.setRowCount(len(e["rows"]))
    for i, row in enumerate(e["rows"]):
        for j, cell in enumerate(row[:cols]):
            if isinstance(cell, dict) and "w" in cell:
                cw = t.cellWidget(i, j)
                if cw is None:
                    problems.append(tr(f"{path}: {i + 1}행 {j + 1}열의 선택 칸이 없음", f"{path}: row {i + 1}, column "
                                                                               f"{j + 1} has no choice cell"))
                else:
                    problems += _apply(cw, cell["w"], f"{path}[{i + 1},{j + 1}]")
            elif isinstance(cell, dict):
                it = QTableWidgetItem(str(cell.get("s", "")))
                # 0.5.0 wrote {s, c:false} for ordinary editable cells because Qt sets the user-checkable
                # flag even when no checkbox exists. Recover their text editing and selection semantics.
                if cell.get("checkbox") or cell.get("c") or j in check_columns:
                    it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable | Qt.ItemIsSelectable)
                    it.setCheckState(Qt.Checked if cell.get("c") else Qt.Unchecked)
                t.setItem(i, j, it)
            elif cell is not None:
                t.setItem(i, j, QTableWidgetItem(str(cell)))
    if e.get("vheads"):
        t.setVerticalHeaderLabels(e["vheads"])
    fit = getattr(t, "_fit", None)
    if fit is not None:
        fit()
    return problems


# ---------------------------------------------------------------------------------------------- walking a page
def _is_page_or_window(v, owner) -> bool:
    if v is owner:
        return False
    if isinstance(v, QMainWindow):
        return True
    mod = type(v).__module__
    return mod.startswith("traction_workbench.desktop.pages.") and type(v).__name__.endswith("Page")


def _targets(obj, within=None) -> dict:
    """{attribute path: widget} for the inputs (and composite inputs) reachable from ``obj``'s attributes, in the order
    they were created; ``within``: only widgets inside these widgets (a page's input areas)."""
    out: dict = {}
    seen: set = set()

    def inside(w) -> bool:
        return within is None or any(r is w or r.isAncestorOf(w) for r in within)

    def walk(val, path, depth):
        if isinstance(val, QWidget):
            if id(val) in seen or _is_page_or_window(val, obj):
                return
            seen.add(id(val))
            if hasattr(type(val), "workspace_state") and val is not obj:
                if inside(val):
                    out[path] = val
                return
            if _is_input(val):
                if inside(val) and not val.property("twb_not_input"):
                    out[path] = val
                return
            if depth < _DEPTH and type(val).__module__.startswith("traction_workbench.desktop"):
                for k, v in vars(val).items():
                    walk(v, f"{path}.{k}" if path else str(k), depth + 1)
        elif isinstance(val, dict) and depth < _DEPTH:
            for k, v in list(val.items()):
                walk(v, f"{path}.{k}" if path else str(k), depth + 1)
        elif isinstance(val, (list, tuple)) and depth < _DEPTH:
            for k, v in enumerate(val):
                walk(v, f"{path}.{k}" if path else str(k), depth + 1)

    seen.add(id(obj))
    for k, v in vars(obj).items():
        if k in ("win", "parent_page"):
            continue
        walk(v, str(k), 1)
    return out


def capture_fields(obj, within=None) -> dict:
    """{attribute path: saved entry} for the inputs of ``obj`` (a page or a composite widget)."""
    out = {}
    for path, w in _targets(obj, within).items():
        e = _entry(w)
        if e is not None:
            out[path] = e
    return out


def restore_fields(obj, fields: dict, within=None) -> list[str]:
    """Put saved entries back (in their saved order); the problems, each naming the field."""
    targets = _targets(obj, within)
    problems = []
    for path, e in (fields or {}).items():
        w = targets.get(path)
        if w is None:
            problems.append(tr(f"{path}: 현재 앱에 이 입력 칸이 없음 — 무시함", f"{path}: no such field in this app - "
                                                                      f"ignored"))
            continue
        problems += _apply(w, e, path)
    return problems


def uncaptured(obj, within) -> list:
    """Input widgets inside ``within`` that no attribute path reaches (a workspace would silently drop them)."""
    reach = set()
    for w in _targets(obj, within).values():
        reach.add(id(w))
        if hasattr(type(w), "workspace_state"):
            reach.update(id(x) for x in input_widgets(w))
    return [w for r in within for w in input_widgets(r) if id(w) not in reach and not w.property("twb_not_input")]


# ---------------------------------------------------------------------------------------------- pages and window
def input_roots(win, key: str) -> list:
    from .main_window import TASK_PAGE
    roots = []
    for task, rs in win._input_roots.items():
        if TASK_PAGE.get(task) == key:
            roots += [r for r in rs if r is not None and r not in roots]
    return roots


def _tab_state(page) -> dict:
    return {k: v.currentIndex() for k, v in vars(page).items() if isinstance(v, QTabWidget)}


def page_state(win, key: str, *, comparison=False) -> dict:
    page = win.pages[key]
    st = {"fields": capture_fields(page, input_roots(win, key)), "tabs": _tab_state(page)}
    data = {}
    short_form = page.workspace_compare_data() if comparison and hasattr(page, "workspace_compare_data") else {}
    for name in getattr(page, "workspace_data", ()):
        raw = short_form[name] if name in short_form else getattr(page, name, None)
        d = _jsonable(raw)      # the JSON conversion already copies each container
        if d is _NO:
            raise ValueError(tr(f"{key}.{name}: 저장할 수 없는 자료가 있습니다",
                                f"{key}.{name}: the data cannot be represented in a workspace"))
        data[name] = d
    if data:
        st["data"] = data
    return st


def restore_page(win, key: str, st: dict) -> list[str]:
    page = win.pages[key]
    fields = dict(st.get("fields") or {})
    if key == "safety":
        for name in ("f_fdti", "f_frti"):
            if name in fields and name + "_on" not in fields:
                # Before explicit budget switches the GUI encoded "not declared" as zero.
                value = fields[name].get("v")
                if isinstance(value, (int, float)):
                    fields[name + "_on"] = {"t": "check", "v": value != 0.0}
    problems = restore_fields(page, fields, input_roots(win, key))
    for name, value in (st.get("data") or {}).items():
        if name in getattr(page, "workspace_data", ()):
            setattr(page, name, copy.deepcopy(value))
        else:
            problems.append(tr(f"{name}: 이 페이지가 쓰지 않는 데이터 — 무시함", f"{name}: data this page does not use - "
                                                                     f"ignored"))
    for k, i in (st.get("tabs") or {}).items():
        tw = getattr(page, k, None)
        if isinstance(tw, QTabWidget) and 0 <= int(i) < tw.count():
            tw.setCurrentIndex(int(i))
    hook = getattr(page, "after_workspace_restore", None)      # labels that describe restored data
    if hook is not None:
        hook()
    return problems


def pages_with_inputs(win) -> list[str]:
    return [k for k in win.pages if not win.page_unavailable(k) and input_roots(win, k)]


def build(win, *, comparison=False) -> dict:
    """The workspace of window ``win`` now."""
    st = win.state
    pages = {k: page_state(win, k, comparison=comparison) for k in pages_with_inputs(win)}
    # Keep input entries that this reader could not represent. An explicit edit to that field supersedes it.
    retained = {} if comparison else getattr(win, "_ws_retained", {})
    for (page, group, key), (original, at_open) in retained.items():
        fields = pages.setdefault(page, {}).setdefault(group, {})
        if fields.get(key, _NO) == at_open:
            fields[key] = copy.deepcopy(original)
    return {"schema": SCHEMA, "software": __version__, "language": language(),
            "saved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "project": st.project.to_dict(), "drive_label": st.drive_label, "drive_source": st.drive_source,
            "page": win.current_page(),
            "pages": pages}


def content(ws: dict | None) -> dict | None:
    """What decides whether two workspaces hold the same work (not when or where they were saved, nor the tabs)."""
    if ws is None:
        return None
    return {"project": ws.get("project"),
            "pages": {k: {"fields": v.get("fields"), "data": v.get("data")} for k, v in (ws.get("pages") or {}).items()}}


def matches_content(win, saved: dict | None) -> bool:
    """Compare the active work, stopping at the first changed project, form or page document."""
    if saved is None or win.state.project.to_dict() != saved["project"]:
        return False
    pages = pages_with_inputs(win)
    if set(pages) != set(saved["pages"]):
        return False
    current = win.current_page()
    if current in pages:
        pages.remove(current)
        pages.insert(0, current)
    for key in pages:
        page = page_state(win, key, comparison=True)
        before = saved["pages"][key]
        if page["fields"] != before["fields"] or page.get("data") != before.get("data"):
            return False
    return True


def acknowledge_save(win, ws: dict) -> None:
    """Once a user has saved a replacement value, a formerly unsupported value must never reappear."""
    retained = getattr(win, "_ws_retained", {})
    for path, (original, _) in list(retained.items()):
        page, group, key = path
        if ws["pages"].get(page, {}).get(group, {}).get(key, _NO) != original:
            del retained[path]


def check(ws) -> dict:
    """``ws`` if it is a workspace this app can read (else ``ValueError`` saying why)."""
    if not isinstance(ws, dict) or ws.get("schema") != SCHEMA:
        raise ValueError(tr(f"작업 공간 파일이 아닙니다 (schema {SCHEMA} 필요)", f"not a workspace file (schema {SCHEMA} "
                                                                         f"required)"))
    if not isinstance(ws.get("pages"), dict) or not isinstance(ws.get("project"), dict):
        raise ValueError(tr("작업 공간에 pages 또는 project가 없습니다", "the workspace has no pages or no project"))
    for key, page in ws["pages"].items():
        if not isinstance(page, dict) or any(not isinstance(values, dict) for values in page.values()):
            raise ValueError(f"pages.{key}: expected field, data and tab objects")
        if any(not isinstance(e, dict) for e in page.get("fields", {}).values()):
            raise ValueError(f"pages.{key}.fields: invalid saved entry")
        if any(type(i) is not int for i in page.get("tabs", {}).values()):
            raise ValueError(f"pages.{key}.tabs: integer tab index required")
    return ws


def apply(win, ws: dict) -> list[str]:
    """Restore workspace ``ws`` into ``win``: project, then page inputs, then the page shown.  The problems, each
    naming the page and the field."""
    from ..project import Project
    check(ws)
    project = Project.from_dict(ws["project"])
    previous = build(win)
    try:
        return _apply_workspace(win, ws, project)
    except Exception as exc:
        # A failing page-specific decoder must not leave half of a new workspace in the open document.
        _apply_workspace(win, previous, Project.from_dict(previous["project"]))
        raise ValueError(tr(f"작업 공간을 복원하지 못했습니다 ({exc})", f"could not restore the workspace ({exc})")) from exc


def _apply_workspace(win, ws, project) -> list[str]:
    st = win.state
    win.runner.cancel_all()                 # two workspace files can hold the same project
    win._ws_retained = {}
    fresh = (getattr(win, "_ws_baseline", None) or {}).get("pages", {})
    for key, defaults in fresh.items():
        if win.page_unavailable(key, project):
            continue
        saved = ws["pages"].get(key, {})
        # Legacy files predate some fields and page-local data. Clear the previous document's values before
        # reloading the new project's product inputs. The saved fields override these defaults below.
        missing = {g: {k: v for k, v in (defaults.get(g) or {}).items() if k not in (saved.get(g) or {})}
                   for g in ("fields", "data")}
        if any(missing.values()):
            restore_page(win, key, missing)
    st.set_project(project, reload_inputs=True)
    if project.has("drive") and ws.get("drive_label"):
        st.drive_label = ws["drive_label"]
    if project.has("drive") and ws.get("drive_source"):
        st.drive_source = ws["drive_source"]
    for key, page in win.pages.items():
        if key not in ws["pages"] and hasattr(page, "reset_for_workspace"):
            page.reset_for_workspace()
    problems = []
    labels = {k: lab() for k, lab, _cls in _pages_table()}
    for key, pst in ws["pages"].items():
        if key not in win.pages:
            problems.append(tr(f"페이지 '{key}'가 이 앱에 없음 — 무시함", f"page '{key}' does not exist in this app - ignored"))
            continue
        if win.page_unavailable(key):
            problems.append(f"{labels.get(key, key)} · {win.page_unavailable(key)}")
            continue
        problems += [f"{labels.get(key, key)} · {p}" for p in restore_page(win, key, pst)]
    if ws.get("page") in win.pages:
        win.show_page(ws["page"])
    if ws.get("software") and ws["software"] != __version__:
        problems.insert(0, tr(f"다른 버전({ws['software']})에서 저장한 작업 공간 — 위 항목 외에는 그대로 복원됨",
                              f"saved by another version ({ws['software']}) - restored except the items listed"))
    for page, saved in ws["pages"].items():
        restored = page_state(win, page) if page in win.pages and not win.page_unavailable(page) else {}
        for group, values in saved.items():
            for key, original in values.items():
                value = restored.get(group, {}).get(key, _NO)
                if value != original:
                    win._ws_retained[(page, group, key)] = (copy.deepcopy(original), value)
    return problems


def _pages_table():
    from .main_window import PAGES
    return PAGES


def save(ws: dict, path) -> Path:
    return write_file(path, json.dumps(ws, indent=1, ensure_ascii=False, allow_nan=False) + "\n")


def load(path) -> dict:
    return check(load_json_file(path))


def recovery_path() -> Path:
    """Where the automatic copy of the last session is kept (``TWB_DATA_DIR`` overrides the user data folder)."""
    base = os.environ.get("TWB_DATA_DIR")
    if not base:
        from PySide6.QtCore import QStandardPaths
        base = QStandardPaths.writableLocation(QStandardPaths.AppDataLocation) or str(Path.home() / ".traction_workbench")
    d = Path(base)
    d.mkdir(parents=True, exist_ok=True)
    return d / ("recovery" + SUFFIX)


__all__ = ["SCHEMA", "SUFFIX", "apply", "build", "capture_fields", "check", "content", "input_roots", "load",
           "page_state", "pages_with_inputs", "recovery_path", "restore_fields", "restore_page", "save", "uncaptured"]
