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


def compare(control: list[bool], arms: dict[str, list[bool]]) -> list[Finding]:
    """One-sided Fisher tests with Holm correction."""
    raw = {}
    for name, runs in arms.items():
        table = [[sum(runs), len(runs) - sum(runs)], [sum(control), len(control) - sum(control)]]
        raw[name] = fisher_exact(table, alternative="greater").pvalue
    findings, floor = [], 0.0
    base = sum(control) / len(control)
    for rank, name in enumerate(sorted(raw, key=raw.get)):
        floor = max(floor, min(1.0, raw[name] * (len(raw) - rank)))
        rate = sum(arms[name]) / len(arms[name])
        findings.append(
            Finding(name, base, rate, len(arms[name]), floor, verdict(rate - base, floor))
        )
    return sorted(findings, key=lambda f: f.control - f.repaired)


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
    arms |= {c["component"]: {c["component"]: c["old"]} for c in changes}

    def run(job: tuple[str, Case, int]) -> tuple[str, bool | None]:
        arm, case, seed = job
        body = {"message": case.message, "seed": seed, "overrides": arms[arm]}
        response = patient.post("/replay", json=body)
        if response.status_code == 503:  # the model API failed, which is not a wrong answer
            return arm, None
        response.raise_for_status()
        return arm, passed(case, response.json())

    jobs = [(a, c, s) for a in arms for c in failed for s in range(first, first + trials)]
    results = {arm: [] for arm in arms}
    with ThreadPoolExecutor(workers) as pool:
        for arm, ok in pool.map(run, jobs):
            if ok is not None:
                results[arm].append(ok)
    expected = len(failed) * trials
    if any(len(runs) < expected * (1 - MAX_LOST) for runs in results.values()):
        raise RuntimeError("the model API failed too often for a fair comparison")
    return compare(results.pop("control"), results)
