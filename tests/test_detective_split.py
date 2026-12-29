"""Work package 4: split_half, on the real services with fixed seeds and on a small fake."""

import random
from collections import Counter
from itertools import combinations

import pytest
from fake_patient import FakeHttp
from test_detective_engine import SOURCES, fake_run, investigate

from detective import __main__ as cli
from detective.__main__ import show
from detective.baselines import add_one_back, split_half
from detective.engine import Report
from detective.patient import Patient
from lab.__main__ import ask, deploy
from lab.cases import CASES
from lab.faults import build


def halves_with_a_cause(incident) -> int:
    suspects = [c["component"] for c in incident.changes] + ["backend"]
    halves = suspects[: len(suspects) // 2], suspects[len(suspects) // 2 :]
    return sum(any(cause in half for cause in incident.causes) for half in halves)


def exact(services, incident) -> int:
    """split_half finds exactly the causes; returns its search replays."""
    report, client, seeds = investigate(services, split_half, incident)
    assert (report.result, report.repair, report.together) == ("found", "clean", [])
    assert report.causes == sorted(incident.causes)
    confirmed = [f.component for f in report.findings if f.verdict == "confirmed"]
    assert sorted(confirmed) == report.causes  # every cause was confirmed, nothing else
    confirmations = 2 * sum(f.runs for f in report.findings)
    assert report.replays_total - report.replays_search == 3 * 4 * 15 + confirmations
    kinds = Counter(kind for kind, _, _ in client.experiments().values())
    assert kinds["screen"] == len(report.screens)  # no group screened twice
    assert report.replays_search == kinds["screen"] * 2 * 15  # 2 seeds, 15 questions
    assert report.replays_search == 60 + 60 * halves_with_a_cause(incident)
    return report.replays_search


SETS = [faults for size in (1, 2, 3) for faults in combinations(SOURCES, size)]


@pytest.mark.parametrize("faults", SETS, ids="+".join)
def test_split_half_is_exact_on_singles_pairs_and_triples(services, faults):
    search = exact(services, build(*faults, seed=1))
    assert search in {1: [120], 2: [120, 180], 3: [180]}[len(faults)]


@pytest.mark.parametrize("apart, search", [(False, 120), (True, 180)])
def test_split_half_finds_prompt_and_policy_index_in_either_half(services, apart, search):
    incident = build("prompt", "policy_index", seed=1)
    first, second = (c for c in incident.changes if c["component"] in incident.causes)
    [other] = (c for c in incident.changes if c["component"] not in incident.causes)
    incident.changes = [first, other, second] if apart else [first, second, other]
    assert exact(services, incident) == search


def both_fail(message, seed, live) -> bool:
    return {"a", "b"} <= live  # a and b fail only together


@pytest.mark.parametrize(
    "order, together, screens",
    [("abc", "a+b", 4), ("acb", "a+c+b+backend", 2)],  # same half; different halves
)
def test_changes_that_only_fail_together(order, together, screens):
    report, _ = fake_run(FakeHttp(order, both_fail), split_half)
    assert (report.result, report.causes, report.together) == ("inconclusive", [], [together])
    assert report.reason == f"no suspect was confirmed; {together} may only fail together"
    assert (report.findings, report.replays_search) == ([], screens * 2 * 8)

    report, _ = fake_run(FakeHttp(order, both_fail), add_one_back)  # it cannot see them
    assert (report.result, report.causes, report.together) == ("inconclusive", [], [])
    assert report.reason == "no suspect was confirmed"


@pytest.mark.parametrize("late", [2, 3])  # only on the 3rd or the 4th reference seed
def test_a_failure_no_screen_sees_is_not_changes_failing_together(late):
    first = random.Random(1).getrandbits(40)  # the engine's first seed for run seed 1

    def fails(message, seed, live):
        return message == "question 0" and "a" in live and seed == first + late

    report, _ = fake_run(FakeHttp(fails=fails), split_half)
    assert report.explain == ["question 0"]  # there is something to explain,
    assert report.screens == {"a+b": [], "c+backend": []}  # but no screen breaks
    assert (report.result, report.causes, report.together) == ("inconclusive", [], [])
    assert report.reason == "no suspect was confirmed"


def test_the_command_shows_changes_that_may_only_fail_together(capsys):
    show(Report("split_half", together=["a+b"]))
    assert "\nmay only fail together, not a confirmed cause: a+b\n" in capsys.readouterr().out


def test_the_command_runs_split_half(services, monkeypatch, capsys):
    patient, orders = services
    deploy(patient, orders, build("prompt", "policy_index", seed=1))
    for case in CASES:
        ask(patient, case)
    monkeypatch.setattr(cli, "Patient", lambda url: Patient(http=patient))
    assert cli.main(["run", "--strategy", "split_half", "--seed", "1"]) == 0
    out = capsys.readouterr().out
    assert "result: found\ncauses: policy_index, prompt\n" in out
    assert "repair: clean" in out
