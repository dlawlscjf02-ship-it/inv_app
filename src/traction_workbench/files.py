"""Strict JSON input and atomic UTF-8 artifact writes used at calculation and service boundaries."""
from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path

from .errors import InputValidationError


def _reject_constant(token: str):
    raise InputValidationError(f"non-finite JSON token {token!r} is not a valid number", field="json")


def _finite_float(token: str):
    value = float(token)
    if not math.isfinite(value):
        return _reject_constant(token)
    return value


def _unique_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise InputValidationError(f"duplicate JSON key {key!r}; provide one value", field="json")
        obj[key] = value
    return obj


def parse_json(text: str, *, checkpoint=None) -> dict:
    number_hooks = {"parse_float": _finite_float}
    if checkpoint is not None:
        count = 0
        def number(convert):
            def read(token):
                nonlocal count
                count += 1
                if count % 4096 == 0:
                    checkpoint()
                return convert(token)
            return read
        number_hooks = {"parse_float": number(_finite_float), "parse_int": number(int)}
    try:
        return json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_unique_keys, **number_hooks)
    except json.JSONDecodeError as exc:
        raise InputValidationError(f"invalid JSON: {exc}", field="json") from None


def load_json_file(path) -> dict:
    return parse_json(Path(path).read_text(encoding="utf-8"))


def write_file(path, text: str) -> Path:
    """Replace a UTF-8 document only after the complete new contents reach the filesystem."""
    dest = Path(path)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=dest.parent,
                                         prefix=f".{dest.name}.", delete=False) as f:
            temp = Path(f.name)
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, dest)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return dest
