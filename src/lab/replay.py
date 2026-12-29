"""Controlled replays: undo one change at a time and compare with a fresh control.

The control group is rerun on purpose. Failed cases were picked because they
failed, so some would pass on a second try even if nothing was fixed. Comparing
against the original failures would credit that luck to the repair.
"""

import math
import random
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from scipy.stats import fisher_exact

from .grading import Case, passed

ALPHA = 0.01
MIN_EFFECT = 0.5
MAX_LOST = 0.2
MIN_RUNS = 60  # per group, so that a few failed cases are repeated more often


@dataclass
class Finding:
    component: str
    control: float
    repaired: float
    runs: int
    p_value: float  # corrected for testing several components
    verdict: str


def verdict(effect: float, p_value: float) -> str:
    if p_value < ALPHA and effect >= MIN_EFFECT:
        return "confirmed"
    if p_value < ALPHA and effect > 0:
        return "contributes"
    return "not supported"


def compare(
    control: list[bool], arms: dict[str, list[bool]], tests: int | None = None
) -> list[Finding]:
    """One-sided Fisher tests with Holm correction for `tests` tests (default: one per arm)."""
    raw = {}
    for name, runs in arms.items():
        table = [[sum(runs), len(runs) - sum(runs)], [sum(control), len(control) - sum(control)]]
        raw[name] = fisher_exact(table, alternative="greater").pvalue
    findings, floor = [], 0.0
    base = sum(control) / len(control)
    for rank, name in enumerate(sorted(raw, key=raw.get)):
        floor = max(floor, min(1.0, raw[name] * ((tests or len(raw)) - rank)))
        rate = sum(arms[name]) / len(arms[name])
        findings.append(
            Finding(name, base, rate, len(arms[name]), floor, verdict(rate - base, floor))
        )
    return sorted(findings, key=lambda f: f.control - f.repaired)


Results = dict[str, dict[tuple[str, int], bool | None]]  # group -> (message, seed) -> passed


class Lost(RuntimeError):
    """Too many replays got no answer for a fair comparison."""


def run_groups(
    send, groups: list[str], cases: list[Case], seeds, workers: int = 8, grade=passed
) -> Results:
    """Every case with every seed in every group. send(group, case, seed) returns the
    patient's reply, or None if the model API gave no answer (never a wrong answer)."""

    def run(job: tuple[str, Case, int]) -> tuple[str, tuple[str, int], bool | None]:
        reply = send(*job)
        return job[0], (job[1].message, job[2]), None if reply is None else grade(job[1], reply)

    jobs = [(g, c, s) for g in groups for c in cases for s in seeds]
    results: Results = {group: {} for group in groups}
    with ThreadPoolExecutor(workers) as pool:
        try:
            for group, key, ok in pool.map(run, jobs):
                results[group][key] = ok
        except BaseException:
            pool.shutdown(cancel_futures=True)  # map cancels the rest too, but not on Ctrl-C here
            raise
    return results


def answered(results: Results) -> dict[str, list[bool]]:
    """Only the (message, seed) pairs answered in every group are compared."""
    for group, runs in results.items():
        lost = sum(ok is None for ok in runs.values())
        if lost > MAX_LOST * len(runs):
            raise Lost(f"{group}: {lost} of {len(runs)} replays got no answer")
    keys = sorted(
        set.intersection(*({k for k, ok in r.items() if ok is not None} for r in results.values()))
    )
    return {group: [runs[k] for k in keys] for group, runs in results.items()}


def confirm(results: Results, control: str, tests: int | None = None) -> list[Finding]:
    """Does each other group pass more often than `control`? Lost replays raise Lost."""
    runs = answered(results)
    return compare(runs.pop(control), runs, tests)


def investigate(
    patient,
    failed: list[Case],
    trials: int | None = None,
    workers: int = 8,
    seed: int | None = None,
) -> list[Finding]:
    """Test every recent change plus the backend. No AI involved."""
    if not failed:
        raise ValueError("no failed cases to replay")
    if trials is None:
        trials = max(4, math.ceil(MIN_RUNS / len(failed)))
    first = random.getrandbits(31) if seed is None else seed
    changes = patient.get("/changes").json()["changes"]
    arms = {"control": {}, "backend": {"backend": "healthy"}}
    for c in sorted(changes, key=lambda c: c.get("at", 0)):  # changed twice: its oldest old
        arms.setdefault(c["component"], {c["component"]: c["old"]})

    def send(arm: str, case: Case, seed: int) -> dict | None:
        body = {"message": case.message, "seed": seed, "overrides": arms[arm]}
        response = patient.post("/replay", json=body)
        if response.status_code == 503:  # the model API failed, which is not a wrong answer
            return None
        response.raise_for_status()
        return response.json()

    seeds = range(first, first + trials)
    groups = run_groups(send, list(arms), failed, seeds, workers)
    results = {arm: [ok for ok in runs.values() if ok is not None] for arm, runs in groups.items()}
    expected = len(failed) * trials
    if any(len(runs) < expected * (1 - MAX_LOST) for runs in results.values()):
        raise RuntimeError("the model API failed too often for a fair comparison")
    return compare(results.pop("control"), results)
