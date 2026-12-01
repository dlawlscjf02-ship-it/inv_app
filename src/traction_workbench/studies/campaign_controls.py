"""Pair a protection challenge with a control of the same registered measurement path."""
from __future__ import annotations


def path(test):
    s = test["signal"]
    mapping = test.get("mapping") or {}
    return (s["quantity"], s["port"], s["unit"], mapping.get("harness_id"),
            mapping.get("revision"), mapping.get("signal_path"))


def objective(test):
    # Evidence of an acceptable minimum cannot validate a maximum of the same signal.
    return (*path(test), test["signal"]["statistic"])


def describe(test):
    s = test["signal"]
    return f'{s["quantity"]} / {s["port"]} [{s["unit"]}]'


def bindings(tests, operating_point):
    normals = [t for t in tests if t["role"] == "normal" and not t["conditions"].get("faults") and
               t["conditions"].get("battery_isolated") is not True]
    stimuli = {t["id"]: operating_point(t["conditions"]) for t in tests}
    control, gaps = {}, []
    for test in tests:
        if test["role"] == "normal":
            continue
        choices = [n for n in normals if path(n) == path(test) and stimuli[n["id"]] != stimuli[test["id"]]]
        if test.get("control_id") is not None:
            choices = [n for n in choices if n["id"] == test["control_id"]]
        if len(choices) != 1:
            detail = ("같은 물리량·포트·단위·계측 경로에서 외란을 제거한 별도 정상 대조를 등록하세요." if not choices else
                      "동일 경로의 정상 대조가 여러 개입니다. control_id로 사용할 대조 시험을 고르세요.")
            gaps.append(f'{test["id"]} · {describe(test)} · {detail}')
        else:
            control[test["id"]] = choices[0]["id"]
    return control, gaps


def schedule(tests, n, budget, control, rank):
    """Keep the cost of each whole comparative block, including its own control, inside the budget.

    First fund one challenge and independent validation per observable as far as affordable.
    Rank remaining challenges by predicted limit splits and measurable differences per minute.
    """
    by_id = {t["id"]: t for t in tests}
    ranks = {t["id"]: rank(t) for t in tests}
    selected, ids, covered = [], set(), set()
    left = budget
    challenges = [t for t in tests if t["role"] == "challenge" and t["id"] in control]
    held = [t for t in tests if t["role"] == "held_out" and t["id"] in control]

    def package(trials):
        plan = []
        present = set(ids)
        for trial in trials:
            for key in (control[trial["id"]], trial["id"]):
                if key not in present:
                    plan.append(by_id[key])
                    present.add(key)
        cost = n * sum(t["cost_min"] for t in plan)
        if not plan or cost > left:
            return None
        split, apart = (sum(ranks[t["id"]][i] for t in trials) for i in (0, 1))
        return (-split/cost, -apart/cost, cost, tuple(t["id"] for t in trials)), plan

    def take(best):
        nonlocal left
        if best is None:
            return False
        _, plan = best
        selected.extend(plan)
        ids.update(t["id"] for t in plan)
        left -= n * sum(t["cost_min"] for t in plan)
        return True

    while True:
        options = (package((c, h)) for c in challenges if objective(c) not in covered
                   for h in held if objective(c) == objective(h))
        best = min((o for o in options if o), key=lambda x: x[0], default=None)
        if not take(best):
            break
        covered.update(objective(t) for t in best[1] if t["role"] == "challenge")

    for role in ("challenge", "held_out"):
        while True:
            tested = {objective(t) for t in selected if t["role"] == "challenge"}
            options = (package((t,)) for t in (challenges if role == "challenge" else held)
                       if t["id"] not in ids and (role == "challenge" or objective(t) in tested))
            if not take(min((o for o in options if o), key=lambda x: x[0], default=None)):
                break
    if not selected:
        # A small budget can start a registered path by establishing its normal control first.
        affordable = [by_id[control[c["id"]]] for c in challenges
                      if n * by_id[control[c["id"]]]["cost_min"] <= left]
        if affordable:
            selected.append(min(affordable, key=lambda t: (t["cost_min"], t["id"])))
    return selected


def assess(candidates, tests, cards, evidence, control):
    by_id = {t["id"]: t for t in tests}
    by_card = {r["card_id"]: r for r in evidence}
    required = {objective(t) for t in tests if t["role"] == "challenge"}
    results = []
    for candidate in candidates:
        mine = [c for c in cards if c["candidate_id"] == candidate["id"]]
        observations = {c["test_id"]: by_card[c["id"]] for c in mine if c["id"] in by_card}
        failures, pending = [], []
        passed = {"challenge": set(), "held_out": set()}
        for row in observations.values():
            if row["role"] == "normal":
                continue
            test = by_id[row["test_id"]]
            normal_id = control.get(row["test_id"])
            normal = observations.get(normal_id)
            reason = None
            if not normal_id:
                reason = "NO_MATCHING_CONTROL"
            elif normal is None:
                reason = "CONTROL_NOT_RUN"
            elif normal["status"] != "PASS":
                reason = "CONTROL_NOT_PASSED"
            elif (normal["signal_path"], normal["source_revision"]) != (row["signal_path"], row["source_revision"]):
                reason = "RECORDED_PATH_CHANGED"
            row.update(control_test_id=normal_id, control_card_id=normal["card_id"] if normal else None,
                       control_status=reason or "PASS")
            if reason:
                pending.append({"test_id": test["id"], "control_id": normal_id, "reason": reason,
                                "quantity": test["signal"]["quantity"], "port": test["signal"]["port"],
                                "unit": test["signal"]["unit"]})
            elif row["status"] == "PASS":
                passed[row["role"]].add(objective(test))
            elif row["status"] == "FAIL":
                failures.append(row["card_id"])
        required_controls = {control.get(t["id"]) for t in tests if t["role"] in passed}
        normal_ok = bool(required_controls) and not pending and all(
            observations.get(ident, {}).get("status") == "PASS" for ident in required_controls)
        support = (required and required <= (passed["challenge"] & passed["held_out"]) and
                   len(observations) == len(mine) and all(r["status"] == "PASS" for r in observations.values()))
        missing_hold = [t["id"] for t in tests if t["role"] == "challenge" and objective(t) not in passed["held_out"]]
        results.append({"id": candidate["id"], "specimen_id": candidate["specimen_id"],
                        "status": ("EXCLUDED_AT_TESTED_POINT" if failures else
                                   "SUPPORTED_AT_TESTED_POINTS" if normal_ok and support else "EVIDENCE_REQUIRED"),
                        "normal_control_passed": normal_ok, "excluding_cards": failures,
                        "unverified_controls": pending, "pending_validation_for": [] if failures else missing_hold,
                        "outstanding_cards": [c["id"] for c in mine if c["id"] not in by_card]})
    return results
