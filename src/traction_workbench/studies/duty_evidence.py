"""Portable, product-specific bench evidence for exact prefixes of a signed output-shaft duty.

The archive contains original synchronised CSV bytes. A capture cannot grant itself
a wider RFQ tolerance or a higher part temperature ceiling. A shorter test can disprove
a longer run at an observed violation but cannot establish successful completion.
"""

from __future__ import annotations

import copy
import csv
import hashlib
import io
import math
import re
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache

import numpy as np

from ..errors import InputValidationError
from ..identity import content_sha256
from ..validation import finite, integer, interval
from .supplier_offer import OUTPUT_PORT
from .workbook import fingerprint


CHANNELS = ("output_speed_rpm", "output_torque_Nm", "dc_V", "coolant_C", "oil_C", "winding_C", "junction_C")
COLUMNS = ("t_s", *CHANNELS)
THERMAL_ROLES = {"winding_C": "winding", "junction_C": "junction"}
SIGNED = {"speed_rpm", "torque_Nm", "coolant_C", "oil_C"}
FIXED = ("speed_rpm", "torque_Nm", "dc_V", "coolant_C", "oil_C", "initial")
TOLS = ("speed_rpm", "torque_Nm", "dc_V", "coolant_C", "oil_C", "initial_C", "transition_s")
REVISIONS = ("assembly_revision", "control_revision")
DESIGN_ORIGINS = {"measured", "supplier", "mixed", "product", "customer", "approved"}
LIMIT_ORIGINS = DESIGN_ORIGINS | {"engineering"}
SIGN = "positive_output_power_to_load"


def _text(v):
    return isinstance(v, str) and bool(v.strip())


def _fields(d, allowed, name):
    if not isinstance(d, dict) or set(d) - set(allowed):
        raise InputValidationError("Check input names and units.", field=name)


def _num(d, k, *, signed=False, positive=False):
    if d.get(k) is None:
        return None
    v = finite(k, d[k])
    if not signed and v < 0 or positive and not v > 0:
        raise InputValidationError("Check sign and physical range.", field=k)
    return v


def _key(key):
    if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key):
        raise InputValidationError("Use the current assembly/control SHA-256 identity.", field="design_key")
    return key


def _condition(c):
    _fields(c, (*FIXED, "load_s", "rest_s", "cycles", "id"), "condition")
    # Display names / RFQ identifiers never identify the physical workload.
    p = {
        k: _num(c, k, signed=k in SIGNED, positive=k in ("dc_V", "load_s"))
        for k in (*FIXED[:-1], "load_s", "rest_s")
    }
    p["cycles"] = integer("cycles", c["cycles"], 1) if c.get("cycles") is not None else None
    if p["cycles"] is not None and p["cycles"] > 500:
        raise InputValidationError("Specify at most 500 load/rest cycles.", field="cycles")
    p["initial"] = copy.deepcopy(c.get("initial"))
    if p["initial"] is not None and not isinstance(p["initial"], dict):
        raise InputValidationError("Specify an initial thermal state object.", field="initial")
    state = p["initial"]
    if state and state.get("kind") in ("equilibrium", "steady_state_at", "node_temperatures"):
        allowed = {
            "equilibrium": ("kind",),
            "steady_state_at": ("kind", "speed_rpm", "torque_Nm"),
            "node_temperatures": ("kind", "nodes_C"),
        }[state["kind"]]
        _fields(state, allowed, "initial")
        if state["kind"] == "steady_state_at":
            for key in ("speed_rpm", "torque_Nm"):
                if state.get(key) is not None:
                    state[key] = finite(key, state[key])
        if state["kind"] == "node_temperatures" and state.get("nodes_C") is not None:
            if not isinstance(state["nodes_C"], dict) or any(
                not isinstance(layer, list) for layer in state["nodes_C"].values()
            ):
                raise InputValidationError(
                    "Specify ordered physical temperatures per thermal node.", field="initial.nodes_C"
                )
            for key, layer in state["nodes_C"].items():
                if any(finite(key, v) < -273.15 for v in layer):
                    raise InputValidationError(
                        "Initial temperature is below absolute zero.", field="initial.nodes_C"
                    )
    for k in ("coolant_C", "oil_C"):
        if p[k] is not None and p[k] < -273.15:
            raise InputValidationError("Temperature is below absolute zero.", field=k)
    return p


def example_acceptance(port=None):
    """Demo RFQ bands. Real RFQs must supply their own acceptance basis."""
    return {
        "origin": "synthetic",
        "source": "DEMO-DUTY/acceptance A",
        "port": port or OUTPUT_PORT,
        "speed_rpm": 5.0,
        "torque_Nm": 8.0,
        "dc_V": 5.0,
        "coolant_C": 2.0,
        "oil_C": 2.0,
        "initial_C": 2.0,
        "transition_s": 0.25,
    }


def capture_template(design_key, condition, role="validation", *, identity=None, port=None):
    if role not in ("calibration", "validation"):
        raise InputValidationError("Choose calibration or validation.", field="role")
    channels = {k: {"error": None, "interpolation_error": None, "linear_range": None} for k in CHANNELS}
    for key, physical_role in THERMAL_ROLES.items():
        channels[key].update(measurement_of=physical_role, method=None, source="")
    return {
        "id": "",
        "acquisition_id": "",
        "unit_id": "",
        "origin": None,
        "role": role,
        "source": "",
        "design_key": _key(design_key),
        "identity": {k: (identity or {}).get(k) for k in REVISIONS},
        "port": port or OUTPUT_PORT,
        "sign_convention": SIGN,
        "condition": _condition(condition),
        "setup_basis": "",
        "initial_basis": "",
        "load_basis": "",
        "clock_basis": "",
        "metrology": {
            "qualified": False,
            "source": "",
            "interpolation_source": "",
            "time_error_s": None,
            "max_gap_s": None,
            "channels": channels,
        },
        "raw_sha256": None,
        "samples_csv": ",".join(COLUMNS) + "\n",
    }


def _schedule(p):
    if any(p[k] is None for k in ("load_s", "rest_s", "cycles")):
        return []
    t, segments = Decimal(0), []
    on, off = Decimal(str(p["load_s"])), Decimal(str(p["rest_s"]))
    if not math.isfinite(float((on + off) * p["cycles"])):
        raise InputValidationError("Duty duration exceeds finite numeric range.", field="cycles")
    if not off:
        return [(t, on * p["cycles"], "load")]
    for _ in range(p["cycles"]):
        if not (float(t) < float(t + on) < float(t + on + off)):
            raise InputValidationError(
                "Load and rest transitions need distinct representable times.", field="rest_s"
            )
        segments.extend(((t, t + on, "load"), (t + on, t + on + off, "rest")))
        t += on + off
    return segments


def _prefix(request, capture):
    """Shared load/rest history from t=0. A rest inserted at 30 s cannot stand in for another 5 s of load."""
    i = j = 0
    stop = Decimal(0)
    while i < len(request) and j < len(capture):
        _, a, phase_a = request[i]
        _, b, phase_b = capture[j]
        if phase_a != phase_b:
            break
        stop = min(a, b)
        i += a == stop
        j += b == stop
    return float(stop)


def example(design_key=None, condition=None, *, identity=None, port=None):
    p = _condition(
        condition
        or {
            "speed_rpm": 250,
            "torque_Nm": 900,
            "dc_V": 600,
            "coolant_C": 65,
            "oil_C": 65,
            "load_s": 35,
            "rest_s": 0,
            "cycles": 1,
            "initial": {"kind": "equilibrium"},
        }
    )
    r = capture_template(design_key or fingerprint("DEMO-DUTY-A"), p, identity=identity, port=port)
    r.update(
        id="DEMO-DUTY-35",
        acquisition_id="DEMO-ACQ-01",
        unit_id="DEMO-UNIT-1",
        origin="synthetic",
        identity=identity or {"assembly_revision": "DEMO-A", "control_revision": "DEMO-FW-A"},
        source="합성 시계열 DEMO-DUTY/1",
        setup_basis="합성 조립·제어·출력축",
        initial_basis="합성 초기 냉각평형",
        load_basis="합성 동력계 부하 명령 기록",
        clock_basis="합성 부하 시작 동기",
        synthetic_fixture=True,
    )
    r["metrology"].update(
        qualified=False,
        source="합성 계측 오차",
        interpolation_source="합성 보간 편차",
        time_error_s=0.0,
        max_gap_s=0.26,
    )
    for key, error, bounds in zip(
        CHANNELS,
        (0.25, 0.5, 0.25, 0.1, 0.1, 0.2, 0.2),
        ((-30000, 30000), (-10000, 10000), (0, 1500), (-150, 350), (-150, 350), (-150, 350), (-150, 350)),
    ):
        channel = r["metrology"]["channels"][key]
        channel.update(error=error, interpolation_error=error, linear_range=list(bounds))
        if key in THERMAL_ROLES:
            channel.update(method="synthetic", source="합성 온도 파형 DEMO-DUTY/1")
    segments = _schedule(p)
    spacing = max(0.25, float(segments[-1][1]) / 2000) if segments else 0.25
    if not math.isfinite(spacing):
        raise InputValidationError("Finite capture duration required.", field="condition")
    r["metrology"]["max_gap_s"] = spacing * 1.04
    rows = [",".join(COLUMNS)]
    for j, (left, right, phase) in enumerate(segments):
        a, b = float(left), float(right)
        n = max(1, math.ceil((b - a) / spacing))
        times = np.linspace(a, b, n + 1)
        if j:
            times = times[1:]
        for t in times:
            torque = p["torque_Nm"] if phase == "load" else 0.0
            if j:
                previous = 0.0 if phase == "load" else p["torque_Nm"]
                torque = previous + (torque - previous) * min(1.0, (t - a) / min(0.25, b - a))
            temp = p["coolant_C"]
            vals = (
                t,
                p["speed_rpm"],
                torque,
                p["dc_V"],
                temp,
                p["oil_C"],
                temp + 0.4 * min(t, 100.0),
                temp + 0.5 * min(t, 100.0),
            )
            rows.append(",".join(f"{x:.12g}" for x in vals))
    r["samples_csv"] = "\n".join(rows) + "\n"
    return {"captures": [r]}


@dataclass(frozen=True)
class _Record:
    meta: dict
    data: np.ndarray
    numeric_digest: str
    source_digest: str
    signature: str
    metrology: tuple | None
    schedule: tuple


@dataclass(frozen=True)
class _Archive:
    records: tuple
    copied: frozenset
    nonphysical: frozenset
    cells: dict
    design_counts: dict


def _cell(key, p, port, sign, identity):
    # The index locates candidates. _trial also verifies exact equality of their individual fields.
    return (
        key,
        port,
        sign,
        *(identity.get(k) for k in REVISIONS),
        *(p[k] for k in FIXED[:-1]),
        content_sha256(p["initial"]),
    )


def _read_capture(raw):
    _fields(
        raw,
        {
            "id",
            "acquisition_id",
            "unit_id",
            "role",
            "origin",
            "source",
            "design_key",
            "identity",
            "port",
            "sign_convention",
            "condition",
            "setup_basis",
            "initial_basis",
            "load_basis",
            "clock_basis",
            "metrology",
            "samples_csv",
            "raw_sha256",
            "synthetic_fixture",
        },
        "captures",
    )
    _key(raw.get("design_key"))
    if not all(_text(raw.get(k)) for k in ("id", "acquisition_id")):
        raise InputValidationError(
            "Each acquisition needs stable capture and acquisition IDs.", field="acquisition_id"
        )
    if raw.get("role") not in ("calibration", "validation") or raw.get("origin") not in (
        "synthetic",
        "measured",
        "company_model",
        "estimated",
    ):
        raise InputValidationError("Declare the acquisition role and origin.", field="captures")
    _fields(raw.get("identity", {}), REVISIONS, "capture.identity")
    if any(v is not None and not isinstance(v, str) for v in raw.get("identity", {}).values()):
        raise InputValidationError("Use text for physical build and control revisions.", field="identity")
    for name in (
        "unit_id",
        "source",
        "port",
        "sign_convention",
        "setup_basis",
        "initial_basis",
        "load_basis",
        "clock_basis",
    ):
        if raw.get(name) is not None and not isinstance(raw[name], str):
            raise InputValidationError("Use an evidence reference or physical identifier.", field=name)
    metrology = _metrology(raw)
    text = raw.get("samples_csv")
    if not isinstance(text, str):
        raise InputValidationError("Supply embedded CSV text.", field="samples_csv")
    source_digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if raw.get("raw_sha256") is not None and raw["raw_sha256"] != source_digest:
        raise InputValidationError(
            "Embedded source bytes differ from the recorded SHA-256.", field="raw_sha256"
        )
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff")))
    if next(reader, None) != list(COLUMNS):
        raise InputValidationError("Expected " + ",".join(COLUMNS), field="samples_csv")
    values = []
    for line, fields in enumerate(reader, 2):
        if not fields:
            continue
        if len(fields) != len(COLUMNS):
            raise InputValidationError("Wrong number of measurement channels.", field=f"samples_csv[{line}]")
        try:
            row = tuple(map(float, fields))
        except ValueError:
            raise InputValidationError("Non-numeric acquisition.", field=f"samples_csv[{line}]") from None
        if not all(math.isfinite(v) for v in row) or row[3] < 0 or values and row[0] <= values[-1][0]:
            raise InputValidationError(
                "Require finite channels, nonnegative loaded DC and increasing time.",
                field=f"samples_csv[{line}]",
            )
        values.append(row)
    a = np.asarray(values, dtype="<f8").reshape(-1, len(COLUMNS))
    a[a == 0] = 0.0  # Normalise signed zero when detecting the same physical recording saved again.
    digest = hashlib.sha256(a.tobytes()).hexdigest()
    a = np.asfortranarray(a)  # Physical channel slices are contiguous for interpolation and integration.
    a.setflags(write=False)
    meta = {k: copy.deepcopy(v) for k, v in raw.items() if k != "samples_csv"}
    meta["condition"] = _condition(meta.get("condition"))
    return _Record(
        meta,
        a,
        digest,
        source_digest,
        fingerprint([{k: v for k, v in meta.items() if k != "raw_sha256"}, digest]),
        metrology,
        tuple(_schedule(meta["condition"])),
    )


def prepare_evidence(evidence):
    """Parse and index the shared trial archive once before evaluating many RFQ/map cells."""
    if isinstance(evidence, _Archive):
        return evidence
    _fields(evidence, ("captures",), "evidence")
    if not isinstance(evidence.get("captures"), list):
        raise InputValidationError("Expected an acquisition list.", field="captures")
    records = []
    ids = {}
    acquisitions = {}
    digest_counts = {}
    cells = {}
    designs = {}
    nonphysical = set()
    for raw in evidence["captures"]:
        record = _read_capture(raw)
        m = record.meta
        old = acquisitions.get(m["acquisition_id"])
        if old == record.signature:
            continue
        if old is not None or m["id"] in ids:
            raise InputValidationError(
                "Conflicting content under the same capture or acquisition ID.", field="acquisition_id"
            )
        ids[m["id"]] = record.signature
        acquisitions[m["acquisition_id"]] = record.signature
        digest_counts[record.numeric_digest] = digest_counts.get(record.numeric_digest, 0) + 1
        records.append(record)
        k = _cell(
            m["design_key"], m["condition"], m.get("port"), m.get("sign_convention"), m.get("identity", {})
        )
        cells.setdefault(k, []).append(record)
        designs[m["design_key"]] = designs.get(m["design_key"], 0) + 1
        if m["origin"] != "measured" or m.get("synthetic_fixture") is True:
            nonphysical.add(record.numeric_digest)
    if records:
        nonphysical.add(_demo_digest())
    return _Archive(
        tuple(records),
        frozenset(k for k, n in digest_counts.items() if n > 1),
        frozenset(nonphysical),
        cells,
        designs,
    )


def candidate_holds(evidence, design_key, condition, *, identity, port):
    """Return recorded candidate load durations for the map. Each still requires a complete assessment."""
    archive = prepare_evidence(evidence)
    key = _key(design_key)
    p = _condition(condition)
    _fields(identity or {}, REVISIONS, "identity")
    if port != OUTPUT_PORT or any(p.get(k) is None for k in (*FIXED, "rest_s", "cycles")):
        return set()
    ident = {k: (identity or {}).get(k) for k in REVISIONS}
    if any(not _text(v) for v in ident.values()):
        return set()
    durations = set()
    for rec in archive.cells.get(_cell(key, p, port, SIGN, ident), ()):
        recorded = rec.meta["condition"]
        load = recorded["load_s"]
        if load is None or (recorded["rest_s"], recorded["cycles"]) != (p["rest_s"], p["cycles"]):
            continue
        if len(rec.data) < 2 or rec.data[-1, 0] <= 0:
            continue
        durations.add(load)
        clock = (rec.meta.get("metrology") or {}).get("time_error_s")
        if p["rest_s"] == 0 and p["cycles"] == 1 and clock is not None:
            end = min(load, float(rec.data[-1, 0]) - float(clock))
            if end > 0:
                durations.add(end)
    return durations


@lru_cache(maxsize=1)
def _demo_digest():
    return _read_capture(example()["captures"][0]).numeric_digest


def merge_evidence(existing, incoming):
    """Idempotent portable merge. Conflicting identity never replaces earlier trial evidence."""
    _fields(existing, ("captures",), "evidence")
    _fields(incoming, ("captures",), "evidence")
    if not all(isinstance(obj.get("captures"), list) for obj in (existing, incoming)):
        raise InputValidationError("Expected an acquisition list.", field="captures")
    all_rows = [*existing["captures"], *incoming["captures"]]
    prepare_evidence({"captures": all_rows})
    seen = set()
    merged = []
    for r in all_rows:
        if r["acquisition_id"] not in seen:
            merged.append(copy.deepcopy(r))
            seen.add(r["acquisition_id"])
    return {"captures": merged}


def import_capture(evidence, metadata, csv_text):
    if isinstance(csv_text, bytes):
        try:
            csv_text = csv_text.decode("utf-8")  # Keep the original BOM and line endings in the portable file.
        except UnicodeDecodeError:
            raise InputValidationError("Use UTF-8 for the bench CSV.", field="samples_csv") from None
    if not isinstance(csv_text, str):
        raise InputValidationError("Supply UTF-8 bytes or CSV text.", field="samples_csv")
    digest = hashlib.sha256(csv_text.encode("utf-8")).hexdigest()
    if not isinstance(metadata, dict) or metadata.get("raw_sha256") not in (None, digest):
        raise InputValidationError(
            "The metadata does not refer to these exact input bytes.", field="raw_sha256"
        )
    return merge_evidence(evidence, {"captures": [{**metadata, "samples_csv": csv_text, "raw_sha256": digest}]})


def _metrology(m):
    meta = m.get("metrology", {})
    _fields(
        meta,
        ("qualified", "source", "interpolation_source", "time_error_s", "max_gap_s", "channels"),
        "metrology",
    )
    if meta.get("qualified") is not None and not isinstance(meta["qualified"], bool):
        raise InputValidationError("Use a boolean for metrology qualification.", field="metrology.qualified")
    for ref in ("source", "interpolation_source"):
        if meta.get(ref) is not None and not isinstance(meta[ref], str):
            raise InputValidationError(
                "Supply the independent calibration evidence reference.", field="metrology." + ref
            )
    _fields(meta.get("channels", {}), CHANNELS, "metrology.channels")
    if not meta.get("channels"):
        return None
    clock = _num(meta, "time_error_s")
    gap = _num(meta, "max_gap_s", positive=True)
    errors = []
    padding = []
    limits = []
    for key in CHANNELS:
        spec = meta["channels"].get(key, {})
        provenance = ("measurement_of", "method", "source") if key in THERMAL_ROLES else ()
        _fields(spec, ("error", "interpolation_error", "linear_range", *provenance), key)
        if any(spec.get(k) is not None and not isinstance(spec[k], str) for k in provenance):
            raise InputValidationError(
                "Declare the actual physical sensor target, method and source.", field=key
            )
        err = _num(spec, "error")
        hold = _num(spec, "interpolation_error")
        bounds = spec.get("linear_range")
        lo = hi = None
        if bounds is not None:
            if not isinstance(bounds, (list, tuple)):
                raise InputValidationError("Supply two endpoints.", field=key + ".linear_range")
            lo, hi = interval(key + ".linear_range", bounds)
            if lo >= hi:
                raise InputValidationError(
                    "Invalid calibrated voltage/temperature/shaft channel range.", field=key
                )
        errors.append(err)
        padding.append(None if err is None or hold is None else finite(key + ".total_error", err + hold))
        limits.append((lo, hi))
    if clock is None or gap is None or None in padding or any(pair[0] is None for pair in limits):
        return None
    return clock, gap, np.array(errors), np.array(padding), np.array(limits)


def _gaps(times, cap):
    slack = 2 * (np.spacing(abs(times[:-1])) + np.spacing(abs(times[1:])) + math.ulp(cap))
    return np.diff(times) > cap + slack


def _window(data, start, stop, clk, gap, col):
    """Measured piecewise-linear extrema and certain interior samples, with a bounded timing displacement."""
    t, y = data[:, 0], data[:, col + 1]
    low, high = start - clk, stop + clk
    left, right = max(low, t[0]), min(high, t[-1])
    if right < left:
        return None
    # Include both window boundaries by interpolation from recorded brackets. The post-prefix tail is never averaged in.
    first, last = np.searchsorted(t, [left, right])
    ys = y[first:last]
    lower, upper = sorted((float(np.interp(left, t, y)), float(np.interp(right, t, y))))
    if len(ys):
        lower = min(lower, float(ys.min()))
        upper = max(upper, float(ys.max()))
    first = max(0, int(np.searchsorted(t, left, side="right")) - 1)
    last = min(len(t) - 1, int(np.searchsorted(t, right)))
    complete = low >= t[0] and high <= t[-1] and not np.any(_gaps(t[first : last + 1], gap))
    # At clock uncertainty clk, only these individual samples certainly belong to this physical phase.
    a, b = int(np.searchsorted(t, start + clk)), int(np.searchsorted(t, stop - clk, side="right"))
    return lower, upper, complete, data[a:b]


def _initial(data, p, m, ac, met):
    clk, gap, err, pad, rails = met
    state = p["initial"]
    if not isinstance(state, dict) or not _text(m.get("initial_basis")) or ac.get("initial_C") is None:
        return False
    kind = state.get("kind")
    if kind == "equilibrium":
        tw = tj = p["coolant_C"]
    elif kind == "node_temperatures":
        values = state.get("nodes_C", {})
        if not isinstance(values, dict) or set(values) != {"winding", "junction"}:
            return False
        # The CSV observes the winding and junction. A multi-layer internal initial state needs other thermometry.
        if not all(isinstance(layer, list) and len(layer) == 1 for layer in values.values()):
            return False
        tw, tj = (finite(k, values[k][0]) for k in ("winding", "junction"))
    elif kind == "steady_state_at":
        pre = data[data[:, 0] < -clk]
        if (
            len(pre) < 2
            or pre[-1, 0] < -gap - clk
            or np.any(_gaps(pre[:, 0], gap))
            or np.any(pre[:, 1:] - err <= rails[:, 0])
            or np.any(pre[:, 1:] + err >= rails[:, 1])
            or np.any(pre[:, 4:] < -273.15)
        ):
            return False
        # The declared preconditioning record documents attainment of equilibrium; independently check its measured tail.
        for j, key, source in (
            (1, "speed_rpm", state),
            (2, "torque_Nm", state),
            (3, "dc_V", p),
            (4, "coolant_C", p),
            (5, "oil_C", p),
        ):
            if (
                source.get(key) is None
                or ac.get(key) is None
                or np.max(abs(pre[:, j] - finite(key, source[key]))) + pad[j - 1] > ac[key]
            ):
                return False
        for col in (5, 6):
            initial = _window(data, 0.0, 0.0, clk, gap, col)
            if not initial or not initial[2]:
                return False
            low = min(float(pre[:, col + 1].min()), initial[0]) - pad[col]
            high = max(float(pre[:, col + 1].max()), initial[1]) + pad[col]
            if high - low > ac["initial_C"]:
                return False
        return True
    else:
        return False
    for col, val in ((5, tw), (6, tj)):
        w = _window(data, 0.0, 0.0, clk, gap, col)
        if (
            not w
            or not w[2]
            or w[0] - pad[col] < val - ac["initial_C"]
            or w[1] + pad[col] > val + ac["initial_C"]
        ):
            return False
    return True


def _trial(rec, key, p, ac, limits, identity, requested):
    m, data = rec.meta, rec.data
    row = {
        "id": m["id"],
        "acquisition_id": m["acquisition_id"],
        "unit_id": m.get("unit_id"),
        "role": m["role"],
        "origin": m["origin"],
        "source": m.get("source"),
        "source_sha256": rec.source_digest,
        "samples_sha256": rec.numeric_digest,
        "n_samples": len(data),
        "matched": False,
        "complete": False,
        "covered_s": 0.0,
        "status": "UNKNOWN",
        "witnesses": [],
        "issues": [],
        "extent": {},
    }
    issues = row["issues"]
    captured = m["condition"]
    mismatched = [k for k in FIXED if p.get(k) != captured.get(k)]
    for k, observed, required in (
        ("design_key", m["design_key"], key),
        ("port", m.get("port"), ac.get("port")),
        ("sign_convention", m.get("sign_convention"), SIGN),
        ("identity", m.get("identity"), identity),
    ):
        if observed != required:
            mismatched.append(k)
    if ac.get("port") != OUTPUT_PORT:
        mismatched.append("model_output_port")
    if mismatched:
        row["unmatched_fields"] = mismatched
        issues.append("다른 구성·제어 개정·포트·부하·전압·냉각·유온 또는 초기 상태입니다.")
        return row
    common = _prefix(requested, rec.schedule)
    row["shared_profile_s"] = common
    if common <= 0 or len(data) < 2 or any(p.get(k) is None for k in FIXED):
        issues.append("공유하는 실제 부하 이력 또는 유효 파형이 없습니다.")
        return row
    row["matched"] = True
    met = rec.metrology
    if not met or any(ac.get(k) is None for k in TOLS):
        issues.append("현재 RFQ 허용대와 시간·채널별 교정·샘플 사이 오차 상계를 입력하세요.")
        return row
    if any(not _text(m.get(k)) for k in ("unit_id", "source", "setup_basis", "load_basis", "clock_basis")):
        issues.append("시험품·조립 및 펌웨어·부하 명령·취득 원점과 원자료 출처를 연결하세요.")
        return row
    clk, gap, err, pad, rails = met
    horizon = float(requested[-1][1])
    end = min(common, horizon, float(data[-1, 0]) - clk)
    if end <= 0 or data[0, 0] > -clk or not _initial(data, p, m, ac, met):
        issues.append("측정한 초기 열 상태와 부하 시작의 동기 구간이 요구 조건에 맞지 않습니다.")
        return row
    # Coverage of the requested initial prefix stops at the first real data gap or instrument saturation.
    lo = int(np.searchsorted(data[:, 0], -clk, side="right")) - 1
    hi = min(len(data) - 1, int(np.searchsorted(data[:, 0], end + clk)))
    recent = data[lo : hi + 1]
    outside = np.any((recent[:, 1:] - err <= rails[:, 0]) | (recent[:, 1:] + err >= rails[:, 1]), axis=1)
    impossible_temperature = np.any(recent[:, 4:] < -273.15, axis=1)
    bad = outside | impossible_temperature
    bad[1:] |= _gaps(recent[:, 0], gap)
    bad_indices = np.flatnonzero(bad)
    if bad_indices.size:
        i = bad_indices[0]
        end = min(end, float(recent[max(i - 1, 0), 0]) - clk)
        issues.append(
            "절대영도 아래의 온도가 기록됐습니다. 단위와 채널을 확인하세요."
            if impossible_temperature[i]
            else "시간 채널에 공백 또는 계측기의 선형 범위를 벗어난 값이 있습니다."
        )
    if end <= 0:
        return row

    def environment(stop):
        for col, k in ((2, "dc_V"), (3, "coolant_C"), (4, "oil_C")):
            w = _window(data, 0.0, stop, clk, gap, col)
            if not w or not w[2] or w[0] - pad[col] < p[k] - ac[k] or w[1] + pad[col] > p[k] + ac[k]:
                return False
        return True

    env_ok = environment(end)
    for col, k in ((2, "dc_V"), (3, "coolant_C"), (4, "oil_C")):
        window = _window(data, 0.0, end, clk, gap, col)
        if window:
            row["extent"][k] = [float(window[0] - pad[col]), float(window[1] + pad[col])]
    row.update(covered_s=end if env_ok else 0.0, observed_s=end, complete=end >= horizon and env_ok)
    if not env_ok:
        issues.append("측정한 DC 단자·냉각·유온의 범위가 요청점과 맞지 않습니다.")
    if end < horizon:
        issues.append("필요한 다음 부하·휴지 또는 관측 시간 전체를 아직 덮지 못합니다.")
    unresolved = not row["complete"]
    seen = set()

    def assess_channel(col, start, stop, allowed_lo, allowed_hi, phase):
        nonlocal unresolved
        key = CHANNELS[col]
        if allowed_hi is None or start >= stop:
            unresolved = True
            return
        w = _window(data, start, stop, clk, gap, col)
        if not w:
            unresolved = True
            return
        lower, upper, full, interior = w
        lower -= pad[col]
        upper += pad[col]
        old = row["extent"].get(key)
        row["extent"][key] = [min(old[0], lower), max(old[1], upper)] if old else [lower, upper]
        if not len(interior):
            unresolved = True
            if "평가창 안에 동기 오차를 포함해 확실히 속하는 측정 샘플이 없습니다." not in issues:
                issues.append("평가창 안에 동기 오차를 포함해 확실히 속하는 측정 샘플이 없습니다.")
            return
        if full and (allowed_lo is None or lower >= allowed_lo) and upper <= allowed_hi:
            return
        unresolved = True
        if key in seen:
            return
        y = interior[:, col + 1]
        bad = y - err[col] > allowed_hi
        if allowed_lo is not None:
            bad |= y + err[col] < allowed_lo
        indices = np.flatnonzero(bad)
        if len(indices):
            i = indices[0]
            t = float(interior[i, 0])
            if env_ok or environment(min(end, t + clk)):
                row["witnesses"].append(
                    {
                        "capture_id": m["id"],
                        "channel": key,
                        "phase": phase,
                        "t_s": t,
                        "value": float(y[i]),
                        "observed_interval": [float(y[i] - err[col]), float(y[i] + err[col])],
                        "allowed_interval": [allowed_lo, allowed_hi],
                    }
                )
                seen.add(key)

    for col, key in ((5, "winding_C"), (6, "junction_C")):
        assess_channel(col, 0.0, end, None, limits.get(key), "all")
    assess_channel(0, 0.0, end, p["speed_rpm"] - ac["speed_rpm"], p["speed_rpm"] + ac["speed_rpm"], "all")
    for a, b, phase in requested:
        start, stop = float(a), min(float(b), end)
        if start >= end:
            break
        target = p["torque_Nm"] if phase == "load" else 0.0
        # The RFQ may allow a finite transition when switching load/rest. All temperature and speed checks remain live.
        settle = ac["transition_s"] if start > 0 else 0.0
        assess_channel(1, start + settle, stop, target - ac["torque_Nm"], target + ac["torque_Nm"], phase)
    active = data[(data[:, 0] >= 0) & (data[:, 0] <= end)]
    if len(active):
        pm = active[:, 1] * active[:, 2] * (2 * math.pi / 60)
        row["sampled_output_power_W"] = [float(pm.min()), float(pm.max())]
    row["status"] = "FAIL" if row["witnesses"] else "UNKNOWN" if unresolved else "PASS"
    if row["status"] == "UNKNOWN" and not issues:
        issues.append("계측 및 샘플 사이 오차대를 포함하면 허용 한계와 분리되지 않습니다.")
    return row


def assess(
    evidence,
    design_key,
    condition,
    *,
    model_status=None,
    limits=None,
    design_origin=None,
    acceptance=None,
    identity=None,
    compact=False,
):
    """Independent evidence at a single signed workload. Reuse a prepared archive for a map."""
    archive = prepare_evidence(evidence)
    key = _key(design_key)
    p = _condition(condition)
    if acceptance is not None and not isinstance(acceptance, dict):
        raise InputValidationError("Supply the current RFQ acceptance bands.", field="acceptance")
    ac = dict(acceptance or {})
    _fields(ac, (*TOLS, "origin", "source", "port"), "acceptance")
    for k in ("origin", "source", "port"):
        if ac.get(k) is not None and not isinstance(ac[k], str):
            raise InputValidationError("RFQ source, origin and port must be text.", field="acceptance." + k)
    for k in TOLS:
        ac[k] = _num(ac, k)
    _fields(identity or {}, REVISIONS, "identity")
    ident = {k: (identity or {}).get(k) for k in REVISIONS}
    if any(v is not None and not isinstance(v, str) for v in ident.values()):
        raise InputValidationError("Use explicit hardware and control revision IDs.", field="identity")
    if limits is not None and not isinstance(limits, dict):
        raise InputValidationError("Supply temperature limits by node.", field="limits")
    if any(not _text(k) for k in (limits or {})):
        raise InputValidationError("Name each managed temperature node.", field="limits")
    limit = {
        k: _num(limits or {}, k, signed=True)
        for k in dict.fromkeys(("winding_C", "junction_C", *(limits or {})))
    }
    unmeasured = [k for k in limit if k not in ("winding_C", "junction_C")]
    if any(v is not None and v < -273.15 for v in limit.values()):
        raise InputValidationError("Temperature limit is below absolute zero.", field="limits")
    if model_status not in (None, "PASS", "FAIL", "UNKNOWN", "INPUT_REQUIRED"):
        raise InputValidationError("Use a declared model verdict.", field="model_status")
    if design_origin is not None and not isinstance(design_origin, str):
        raise InputValidationError("Supply the physical design origin.", field="design_origin")
    timeline = _schedule(p)
    selected = archive.records
    if compact:
        selected = (
            archive.cells.get(_cell(key, p, ac.get("port"), SIGN, ident), ())
            if ac.get("port") == OUTPUT_PORT
            else ()
        )
    records = [_trial(r, key, p, ac, limit, ident, timeline) for r in selected]
    physical = []
    acceptable = (
        design_origin in DESIGN_ORIGINS
        and ac.get("origin") in LIMIT_ORIGINS
        and _text(ac.get("source"))
        and _text(ac.get("port"))
        and all(_text(v) for v in ident.values())
    )
    for rec, r in zip(selected, records):
        m = rec.meta
        met = m.get("metrology", {})
        reliable = (
            acceptable
            and r["matched"]
            and m["origin"] == "measured"
            and rec.numeric_digest not in archive.nonphysical
            and all(
                _text(m.get(k))
                for k in ("source", "unit_id", "setup_basis", "initial_basis", "load_basis", "clock_basis")
            )
            and met.get("qualified") is True
            and all(_text(met.get(k)) for k in ("source", "interpolation_source"))
            and met["source"] not in (m["source"], m["acquisition_id"])
            and met["interpolation_source"] not in (m["source"], m["acquisition_id"])
        )
        independent = m["role"] == "validation" and rec.numeric_digest not in archive.copied
        missing = []
        for channel, target in THERMAL_ROLES.items():
            spec = met.get("channels", {}).get(channel, {})
            if (
                spec.get("measurement_of") != target
                or spec.get("method") not in ("direct", "calibrated_indirect")
                or not _text(spec.get("source"))
                or spec["source"] in (m.get("source"), m["acquisition_id"])
            ):
                missing.append(channel)
        witnesses = [w for w in r["witnesses"] if w["channel"] not in missing]
        # Under a node-defined or preloaded initial state, temperature is part of the applicability proof.
        if missing and (p.get("initial") or {}).get("kind") != "equilibrium":
            witnesses = []
        qualified = "FAIL" if witnesses else "UNKNOWN" if missing else r["status"]
        admitted = bool(reliable and (qualified == "FAIL" or independent))
        r.update(
            qualified_acquisition=bool(reliable and not missing),
            independent_validation=independent,
            unverified_thermal_channels=missing,
            physical_status=qualified if admitted else "UNKNOWN",
        )
        # One definite, comparable measurement can disprove service even if subsequently used for calibration.
        if admitted and (not missing or qualified == "FAIL"):
            physical.append({**r, "status": qualified, "witnesses": witnesses})
    applicable = [r for r in records if r["matched"]]

    def verdict(items):
        if any(r["status"] == "FAIL" for r in items):
            return "FAIL"
        if any(r["status"] == "PASS" for r in items):
            return "PASS"
        return "UNKNOWN"

    status = verdict(physical)
    unresolved_validation = [r["id"] for r in physical if r["complete"] and r["status"] == "UNKNOWN"]
    if (unmeasured or unresolved_validation) and status == "PASS":
        status = "UNKNOWN"
    observed = verdict(applicable)
    passed = [r["id"] for r in physical if r["status"] == "PASS"]
    failed = [r["id"] for r in physical if r["status"] == "FAIL"]
    required_s = float(timeline[-1][1]) if timeline else None
    covered = max((r["covered_s"] for r in applicable), default=0.0)
    conflict = bool(passed and failed)
    if status == "FAIL":
        action = "같은 구성·이력의 위반 시각과 채널을 확인하고 설계 또는 제어를 바꾼 뒤 이 시험을 반복하세요."
    elif status == "PASS":
        action = "관측한 시험품·포트·조건과 시간 범위를 다음 RFQ에서 동일하게 참조할 수 있습니다."
    elif unmeasured:
        action = "추가 관리 노드의 온도 계측과 정격 근거를 연결하세요. " + ", ".join(unmeasured)
    elif applicable and covered and required_s and covered < required_s:
        action = f"같은 초기 상태에서 요구 부하·휴지 이력을 {required_s:g} s까지 취득하세요. 공통 기록은 {covered:g} s입니다."
    elif any(r["origin"] == "measured" and r["unverified_thermal_channels"] for r in applicable):
        action = "권선·접합의 실제 계측 대상, 직접 또는 교정한 간접 계측 방법과 독립 센서 근거를 연결하세요."
    else:
        action = "현재 조립·제어 개정과 RFQ 허용대, 교정 근거를 연결하고 해당 운전점의 독립 시험 원파일을 추가하세요."
    return {
        "status": status,
        "archive_count": len(archive.records),
        "unrelated_count": len(archive.records) - len(applicable),
        "other_design_count": len(archive.records) - archive.design_counts.get(key, 0),
        "observed_status": observed,
        "model_status": model_status,
        "model_conflict": status in ("PASS", "FAIL")
        and model_status in ("PASS", "FAIL")
        and status != model_status,
        "model_observation_conflict": observed in ("PASS", "FAIL")
        and model_status in ("PASS", "FAIL")
        and observed != model_status,
        "unmeasured_limits": unmeasured,
        "unresolved_validation_ids": unresolved_validation,
        "conflict": conflict,
        "design_key": key,
        "matched_ids": [r["id"] for r in applicable],
        "validated_ids": passed,
        "failed_ids": failed,
        "witnesses": [x for r in physical for x in r["witnesses"]],
        "records": records,
        "coverage": {
            "required_s": required_s,
            "matched_prefix_s": covered,
            "validated_s": required_s if status == "PASS" else None,
        },
        "scope": "측정 시험품의 부하 이력이 겹치는 구간에서 공급축 토크·속도와 권선·접합 온도를 판정합니다. DC 단자·냉각·유온은 적용 조건입니다. 추가 부품 한계, 양산 편차·내구수명은 별도 검증합니다.",
        "limits": limit,
        "acceptance": ac,
        "next_action": action,
    }
