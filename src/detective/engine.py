"""Reference, current check, screens, confirmations and repair checks, within limits.

Code decides every verdict, with the statistics of lab.replay. Every replay goes through
detective.patient and is classified fixed or search by the end of the run (docs/plan-part2.md).
"""

import difflib
import math
import random
import time
from dataclasses import dataclass, field

import httpx
from scipy.stats import binom

from lab.grading import Case, passed
from lab.replay import ALPHA, MIN_RUNS, Finding, Lost, answered, confirm, run_groups

from .patient import BadData, Patient

HEALTHY_RATE = 0.05  # how often the healthy agent slips; a setting, not read from the lab
REFERENCE_SEEDS = 4
SCREEN_SEEDS = 2


class Stop(Exception):
    """The run ends inconclusive, with the evidence gathered so far."""


ENDS = (Stop, Lost, httpx.HTTPError, BadData)  # anything else is our bug: a stack trace


def why(error: Exception) -> str:
    return str(error) if isinstance(error, Stop) else f"{type(error).__name__}: {error}"


def graded(case: Case, reply: dict) -> bool:
    """lab.grading.passed; a reply it cannot read is bad data from the server."""
    try:
        return passed(case, reply)
    except (KeyError, IndexError, TypeError) as error:
        raise BadData(f"a replay answer the grader cannot read ({error!r})") from None


@dataclass
class Limits:
    replays: int = 1500
    seconds: float = 1200


@dataclass
class Report:
    strategy: str
    result: str = "inconclusive"  # found | no_fault | inconclusive
    reason: str = ""
    causes: list[str] = field(default_factory=list)
    repair: str = "not checked"
    explain: list[str] = field(default_factory=list)  # pass in the reference, fail now
    screens: dict[str, list[str]] = field(default_factory=dict)  # group -> broken questions
    together: list[str] = field(default_factory=list)  # groups that break, but no part does
    findings: list[Finding] = field(default_factory=list)
    changed_lines: dict[str, list[str]] = field(default_factory=dict)
    replays_search: int = 0
    replays_total: int = 0
    seconds: float = 0


def threshold(runs: int, rate: float) -> int:
    """The smallest c with P(Binomial(runs, rate) >= c) < ALPHA."""
    return next(c for c in range(runs + 2) if binom.sf(c - 1, runs, rate) < ALPHA)


def _lines(content) -> list[str]:
    """One line per field or document, so only real changes show up in a diff."""
    if isinstance(content, dict):
        return [f"{key}: {value}" for key, value in content.items()]
    return (
        [str(item) for item in content] if isinstance(content, list) else str(content).split("\n")
    )


class Engine:
    def __init__(self, patient: Patient, questions, run_seed, limits, workers, rate, report):
        self.patient, self.questions, self.report = patient, questions, report
        self.limits, self.workers, self.healthy_rate = limits, workers, rate
        self.started = time.monotonic()
        first = random.Random(run_seed).getrandbits(40)  # every seed comes from the run seed
        self.reference_seeds = list(range(first, first + REFERENCE_SEEDS))
        self.next_seed = first + REFERENCE_SEEDS  # confirmations: never a reference seed
        self.changes = patient.changes()  # names checked
        listed = self.changes["changes"]
        self.old, self.new = {}, {}  # a component changed twice: its oldest old, newest new
        for change in sorted(listed, key=lambda c: c["at"]):
            self.old.setdefault(change["component"], change["old"])
            self.new[change["component"]] = change["new"]
        self.suspects = list(dict.fromkeys([*(c["component"] for c in listed), "backend"]))
        self.classes: dict[str, str] = {}  # experiment id -> fixed or search
        self.repairs = 0
        self.reference: dict = {}
        self.screened: dict[frozenset, set[str]] = {}  # group -> broken: never screened twice

    def overrides(self, reverted) -> dict[str, str]:
        swaps = {c: self.old[c] for c in reverted if c in self.old}
        return swaps | ({"backend": "healthy"} if "backend" in reverted else {})

    def experiment(self, kind, groups: dict[str, list], cases, seeds, label="search"):
        """One experiment, one experiment id per group; `groups` gives what each reverts."""
        planned, sent = len(groups) * len(cases) * len(seeds), self.patient.counts()["total"]
        if sent + planned > self.limits.replays:
            raise Stop(f"replay limit {self.limits.replays}: {sent} sent, {kind} needs {planned}")
        if time.monotonic() - self.started > self.limits.seconds:
            raise Stop(f"time limit of {self.limits.seconds:g} s reached")
        ids = {g: f"{len(self.classes)}:{kind}:{g}" for g in groups}
        self.classes |= dict.fromkeys(ids.values(), label)
        swaps = {g: self.overrides(reverted) for g, reverted in groups.items()}

        def send(group: str, case: Case, seed: int) -> dict | None:
            return self.patient.replay(ids[group], kind, case.message, seed, swaps[group])

        results = run_groups(send, list(groups), cases, seeds, self.workers, graded)
        answered(results)  # raises Lost if a group lost too many replays
        return results, ids

    def whole(self, kind: str, reverted: list, seeds, label="search") -> dict:
        """One group over the whole pool."""
        return self.experiment(kind, {kind: reverted}, self.questions, seeds, label)[0][kind]

    def broken(self, runs: dict) -> set[str]:
        """Questions that fail here and pass in the reference with the same seed."""
        return {m for (m, s), ok in runs.items() if ok is False and self.reference.get((m, s))}

    def start(self) -> bool:
        """Reference and current check. True if there are questions to explain."""
        seeds = self.reference_seeds
        self.reference = self.whole("reference", self.suspects, seeds, "fixed")
        runs = [ok for ok in self.reference.values() if ok is not None]
        c = threshold(len(runs), self.healthy_rate)
        if runs.count(False) >= c:
            raise Stop(
                f"the reference fails {runs.count(False)} of {len(runs)} runs (c = {c}): "
                "the cause is outside the suspects"
            )
        current = self.whole("current_check", [], seeds, "fixed")
        self.report.explain = sorted(self.broken(current))
        screen_seeds = set(seeds[:SCREEN_SEEDS])  # the current check screens every suspect
        on_screen_seeds = {key: ok for key, ok in current.items() if key[1] in screen_seeds}
        self.screened[frozenset(self.suspects)] = self.broken(on_screen_seeds)
        if not self.report.explain:
            self.report.result = "no_fault"
        return bool(self.report.explain)

    def screen(self, group: list[str]) -> set[str]:
        """The reference with every change in the group put back; never twice for one group."""
        if frozenset(group) not in self.screened:
            rest = [s for s in self.suspects if s not in group]
            seeds = self.reference_seeds[:SCREEN_SEEDS]
            self.screened[frozenset(group)] = self.broken(self.whole("screen", rest, seeds))
            self.report.screens["+".join(group)] = sorted(self.screened[frozenset(group)])
        return self.screened[frozenset(group)]

    def compare(self, groups: dict[str, list], control: str, messages, tests=None):
        """Fresh seeds, at least MIN_RUNS per group; does each group beat the control?"""
        cases = [q for q in self.questions if q.message in messages]
        trials = max(4, math.ceil(MIN_RUNS / len(cases)))
        first, self.next_seed = self.next_seed, self.next_seed + trials
        results, ids = self.experiment("confirm", groups, cases, range(first, self.next_seed))
        findings = confirm(results, control, tests)
        self.report.findings += findings
        return findings, ids

    def fixed(self, *ids: str) -> None:
        self.classes |= dict.fromkeys(ids, "fixed")

    def finish(self, causes: list[str]) -> None:
        """Found, for every method, only with confirmed causes and a clean repair check."""
        self.report.causes = sorted(causes)
        if not causes:
            note = "".join(f"; {group} may only fail together" for group in self.report.together)
            raise Stop(f"no suspect was confirmed{note}")
        label = "fixed" if self.repairs < len(causes) else "search"
        self.repairs += 1
        still = self.broken(self.whole("repair_check", causes, self.reference_seeds, label))
        self.report.repair = f"{len(still)} questions still broken" if still else "clean"
        if still:
            raise Stop(f"repair check: {len(still)} questions still broken")
        self.report.result = "found"

    def changed_lines(self, component: str) -> list[str]:
        old, new = (
            _lines(self.patient.version(component, v[component])) for v in (self.old, self.new)
        )
        diff = difflib.unified_diff(old, new, lineterm="", n=0)
        return [line for line in diff if line[:1] in "+-" and line[:3] not in ("+++", "---")]


def run(
    patient: Patient,
    questions: list[Case],
    strategy,
    run_seed: int,
    limits: Limits | None = None,
    workers: int = 8,
    healthy_rate: float = HEALTHY_RATE,
) -> Report:
    """One investigation. A bad server ends it as a Report; our own bugs raise."""
    report, engine, started = Report(strategy.__name__), None, time.monotonic()
    try:
        try:
            engine = Engine(
                patient, questions, run_seed, limits or Limits(), workers, healthy_rate, report
            )
            if engine.start():
                strategy(engine)
            for cause in report.causes:
                if cause in engine.old:
                    report.changed_lines[cause] = engine.changed_lines(cause)
        except ENDS as error:
            report.result, report.reason = "inconclusive", why(error)
        if engine:  # every run, also one that stopped
            try:
                changed = patient.changes() != engine.changes
            except ENDS as error:  # the first error, if any, stays the reason
                changed = False
                if not report.reason:
                    report.result = "inconclusive"
                    report.reason = f"cannot read the change list again: {why(error)}"
            if changed:
                before = f" (it had stopped: {report.reason})" if report.reason else ""
                report.result = "inconclusive"
                report.reason = f"the change list changed during the run{before}"
    finally:
        for experiment, (_, _, label) in patient.experiments().items():
            if not label:  # every replay is classified by the end of the run
                patient.classify(experiment, engine.classes[experiment])
        counts = patient.counts()
        report.replays_search, report.replays_total = counts["search"], counts["total"]
        report.seconds = time.monotonic() - started
    return report
