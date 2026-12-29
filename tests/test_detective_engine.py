"""Work package 3: the engine and the baselines on the real services, with fixed seeds.

One worker, and random.seed() before each run: the orders service draws its backend failures
from the global random, so every run here repeats exactly.
"""

import os
import random
from collections import Counter
from itertools import combinations

import httpx
import pytest
from fake_patient import QUESTIONS, FakeHttp, change
from fastapi.testclient import TestClient
from scipy.stats import fisher_exact

from detective import __main__ as cli
from detective.baselines import add_one_back, split_half, undo_one
from detective.engine import Engine, Limits, Report, run, threshold
from detective.patient import Patient
from lab.__main__ import ask, deploy
from lab.cases import CASES
from lab.faults import build
from lab.replay import Lost, answered

SOURCES = ["prompt", "model", "policy_index", "orders_api", "backend_errors"]
UNDO_ONE_ON_PAIRS = {  # what undo_one really confirms: one undo cannot repair two causes,
    ("prompt", "policy_index"): ["prompt"],  # so its repair check fails and every pair is
    ("prompt", "orders_api"): ["orders_api"],  # inconclusive; these three list one cause,
    ("prompt", "backend_errors"): ["backend"],  # the other seven none
}


class Server:
    """The test client, recording every replay's seed; a hook may answer instead."""

    def __init__(self, http: TestClient, hook=None):
        self.http, self.hook, self.seeds = http, hook, []

    def get(self, *args, **kwargs):
        return self.http.get(*args, **kwargs)

    def post(self, path, json, **kwargs):
        self.seeds.append(json["seed"])
        return (self.hook and self.hook(len(self.seeds), json)) or self.http.post(
            path, json=json, **kwargs
        )


def healthy(seed: int):
    incident = build("backend", seed=seed)  # three harmless changes
    incident.condition, incident.causes = "healthy", []
    return incident


def investigate(services, strategy, incident, seed=1, hook=None, limits=None):
    patient, orders = services
    deploy(patient, orders, incident)
    random.seed(seed)
    server = Server(patient, hook)
    client = Patient(http=server)
    report = run(client, CASES, strategy, seed, limits, workers=1)
    counts = client.counts()
    assert counts["unclassified"] == 0
    assert counts["total"] == len(server.seeds) == report.replays_total
    assert report.replays_search == counts["search"]
    return report, client, server.seeds


def exact(report, seeds, incident) -> None:
    """add_one_back's result, and the fixed and search replays the plan expects for 15."""
    assert (report.result, report.repair) == ("found", "clean")
    assert report.causes == sorted(incident.causes)
    assert report.replays_search == 4 * 2 * 15  # a screen per suspect, 2 seeds each
    confirmations = 2 * sum(f.runs for f in report.findings)
    assert report.replays_total - report.replays_search == 3 * 4 * 15 + confirmations
    reference = set(seeds[:60])
    assert len(reference) == 4
    assert sum(s in reference for s in seeds) == report.replays_total - confirmations


@pytest.mark.parametrize("fault", SOURCES)
def test_add_one_back_finds_each_single_cause(services, fault):
    incident = build(fault, seed=1)
    report, _, seeds = investigate(services, add_one_back, incident)
    exact(report, seeds, incident)
    undone = investigate(services, undo_one, incident)[0]
    assert (undone.result, undone.causes, undone.repair) == ("found", report.causes, "clean")


@pytest.mark.parametrize("pair", list(combinations(SOURCES, 2)))
def test_both_baselines_on_every_pair(services, pair):
    incident = build(*pair, seed=1)
    report, _, seeds = investigate(services, add_one_back, incident)
    exact(report, seeds, incident)
    undone, client, undo_seeds = investigate(services, undo_one, incident)
    found = UNDO_ONE_ON_PAIRS.get(pair, [])
    assert (undone.result, undone.causes) == ("inconclusive", found)
    assert undone.repair.endswith("still broken") if found else undone.repair == "not checked"
    assert set(undo_seeds[:60]) == set(seeds[:60])  # same reference seeds for every method
    repair = 60 if found else 0  # undo groups: fresh seeds
    assert sum(s in set(seeds[:60]) for s in undo_seeds) == 120 + repair
    for experiment, (kind, _, label) in client.experiments().items():
        group = experiment.split(":")[-1]
        expected = kind != "confirm" or group == "(control)" or group in found
        assert label == ("fixed" if expected else "search"), experiment


def test_a_healthy_system_is_no_fault(services):
    """All 300 seeds: HEALTHY_SEEDS=300 pytest -n 0 -s -k healthy. CI runs the first 30."""
    seeds = range(int(os.environ.get("HEALTHY_SEEDS", "30")))
    results = Counter()
    for seed in seeds:
        strategy = (add_one_back, undo_one, split_half)[seed % 3]
        report = investigate(services, strategy, healthy(seed), seed)[0]
        assert report.causes == []
        assert report.replays_search == 0
        results[report.result] += 1
    print(dict(results))
    assert results["no_fault"] >= len(seeds) * 290 / 300


def test_a_cause_outside_the_suspects_is_inconclusive(services):
    incident = build("orders_api", seed=1)
    incident.changes = [c for c in incident.changes if c["component"] != "orders_api"]
    report = investigate(services, add_one_back, incident)[0]
    assert (report.result, report.causes, report.replays_total) == ("inconclusive", [], 60)
    assert "outside the suspects" in report.reason
    assert threshold(60, 0.05) == 8


def status(code: int) -> httpx.Response:
    return httpx.Response(code, request=httpx.Request("POST", "http://patient/replay"))


def lose(after: int, every: int):
    """After replay `after`, every `every`-th replay gets no answer (503)."""
    return lambda n, _: status(503) if n > after and n % every == 0 else None


@pytest.mark.parametrize(
    "hook, limits, reason",
    [
        (None, Limits(replays=300), "replay limit 300: 240 sent, confirm needs 126"),
        (None, Limits(seconds=0), "time limit of 0 s reached"),
        (lose(130, 10), None, ""),  # a few lost replays: still found
        (lose(130, 2), None, "screen: 10 of 30 replays got no answer"),
        (lambda n, _: n > 130 and status(500), None, "HTTPStatusError: Server error"),
        (lambda n, _: n == 400 and status(502), None, "502 Bad Gateway"),
    ],
)
def test_limits_lost_replays_and_errors(services, hook, limits, reason):
    incident = build("orders_api", seed=1)
    report, _, seeds = investigate(services, add_one_back, incident, hook=hook, limits=limits)
    assert (report.result == "found") == (reason == "")
    assert reason in report.reason
    assert report.replays_total <= (limits or Limits()).replays
    if len(seeds) > 120:  # the evidence so far is kept
        assert len(report.explain) == 9


def test_a_timeout_and_a_changed_change_list_are_inconclusive(services):
    patient, orders = services
    incident = build("orders_api", seed=1)

    def timeout(n, _):
        if n == 200:
            raise httpx.ReadTimeout("timed out")

    def redeploy(n, _):  # the same release again: only the change times differ
        if n == 200:
            deploy(patient, orders, incident)

    for hook, reason in [(timeout, "ReadTimeout"), (redeploy, "changed during the run")]:
        report = investigate(services, add_one_back, incident, hook=hook)[0]
        assert report.result == "inconclusive"
        assert reason in report.reason


def test_add_one_back_without_a_clean_repair_is_inconclusive(services, monkeypatch):
    whole = Engine.whole

    def dirty(self, kind, *args, **kwargs):  # the repair check sees every question fail
        runs = whole(self, kind, *args, **kwargs)
        return dict.fromkeys(runs, False) if kind == "repair_check" else runs

    monkeypatch.setattr(Engine, "whole", dirty)
    report = investigate(services, add_one_back, build("orders_api", seed=1))[0]
    assert (report.result, report.causes) == ("inconclusive", ["orders_api"])
    assert report.reason.startswith("repair check:")
    assert report.repair.endswith("questions still broken")


def test_only_pairs_answered_in_both_groups_are_compared():
    both = {("n", seed): True for seed in range(4)}
    a = {("m", 1): True, ("m", 2): None, **both}
    b = {("m", 1): False, ("m", 2): True, **both}
    assert answered({"a": a, "b": b}) == {"a": [True] * 5, "b": [False] + [True] * 4}
    with pytest.raises(Lost, match="a: 2 of 6 replays got no answer"):
        answered({"a": a | {("m", 1): None}, "b": b})


def test_the_command_prints_the_result(services, monkeypatch, capsys):
    patient, orders = services
    deploy(patient, orders, build("orders_api", seed=1))
    for case in CASES:
        ask(patient, case)
    monkeypatch.setattr(cli, "Patient", lambda url: Patient(http=patient))
    assert cli.main(["run", "--strategy", "undo_one", "--seed", "1"]) == 0
    out = capsys.readouterr().out
    assert "result: found\ncauses: orders_api\nreplays: 189 search, 495 total\n" in out
    assert "repair: clean" in out
    lines = ["- amount_eur: number, in euros", "+ total_cents: integer, in cents"]
    assert "changed lines of the confirmed component orders_api:\n" in out
    assert all(f"\n  {line}\n" in out for line in lines)
    assert "order_id" not in out  # unchanged fields are not listed


def fake_run(http: FakeHttp, strategy=add_one_back, limits=None, seed=1):
    client = Patient(http=http)
    report = run(client, QUESTIONS, strategy, seed, limits, workers=1)
    assert client.counts()["unclassified"] == 0
    return report, client


def bug_in_strategy(engine):
    raise ValueError("our bug")


@pytest.mark.parametrize(
    "spoil, reason",
    [
        (lambda h: h.changes[0].update(component="../x"), "BadData: unsafe name from the server"),
        (lambda h: h.changes[1].pop("old"), "BadData: missing field 'old'"),
        (lambda h: h.changes[2].update(at="now"), "BadData: change time is not a number"),
        (lambda h: setattr(h, "hook", lambda n: h.respond(content=b"<html>")), "invalid JSON"),
        (lambda h: setattr(h, "hook", lambda n: h.respond({"answer": {}})), "cannot read"),
    ],
)
def test_only_bad_data_from_the_server_is_inconclusive(spoil, reason):
    http = FakeHttp()
    spoil(http)
    report = fake_run(http)[0]
    assert report.result == "inconclusive"
    assert report.reason.startswith("BadData: ") and reason in report.reason


@pytest.mark.parametrize(
    "strategy, error",
    [(bug_in_strategy, "our bug"), (lambda engine: engine.whole("guess", [], [1]), "kind")],
)
def test_our_own_bugs_raise(strategy, error):
    with pytest.raises(ValueError, match=error):
        fake_run(FakeHttp(), strategy)


def test_the_change_list_is_compared_at_the_end_of_every_run():
    http = FakeHttp()
    http.hook = lambda n: n == 10 and http.changes[0].update(at=99)  # changed, then a limit
    report = fake_run(http, limits=Limits(replays=100))[0]
    assert report.reason == (
        "the change list changed during the run (it had stopped: "
        "replay limit 100: 96 sent, screen needs 16)"
    )

    def down(n):
        if n == 40:
            http.down = "down at replay 40"
            raise httpx.ConnectError(http.down)

    http = FakeHttp(hook=down)  # the server is gone: the first error stays the reason
    assert fake_run(http)[0].reason == "ConnectError: down at replay 40"

    def changes_gone_at_the_end(engine):
        add_one_back(engine)
        read = http.get
        http.get = lambda path, **kw: http.respond(status=500) if path == "/changes" else read(path)

    http = FakeHttp()
    report = fake_run(http, changes_gone_at_the_end)[0]
    assert (report.result, report.causes, report.repair) == ("inconclusive", ["a"], "clean")
    assert report.reason.startswith("cannot read the change list again: HTTPStatusError")


@pytest.mark.parametrize("order", [1, -1])
def test_a_component_changed_twice_uses_its_oldest_and_newest_versions(order):
    twice = [change("a", 2, "a1", "a2"), change("b", 0), change("a", 1, "a0", "a1")][::order]
    patient = Patient(http=FakeHttp(changes=twice))
    engine = Engine(patient, QUESTIONS, 1, Limits(), 1, 0.05, Report("test"))
    assert (engine.old, engine.new) == ({"a": "a0", "b": "b0"}, {"a": "a2", "b": "b1"})
    assert engine.suspects == ["a", "b", "backend"]
    assert engine.changed_lines("a") == ["-a0", "+a2"]


def test_add_one_back_corrects_for_every_suspect():
    """Borderline: raw p = 0.0065 contributes; p x 4 suspects = 0.026 does not."""
    first = random.Random(1).getrandbits(40)  # the engine's first seed for run seed 1

    def fails(message, seed, live):  # reference seeds, then 7 of 60 confirmation seeds
        return message == "question 0" and "a" in live and seed - first < 4 + 7

    report = fake_run(FakeHttp(fails=fails))[0]
    raw = fisher_exact([[60, 0], [53, 7]], alternative="greater").pvalue
    [finding] = report.findings
    assert (finding.control, finding.runs) == (53 / 60, 60)
    assert (finding.p_value, finding.verdict) == (pytest.approx(4 * raw), "not supported")


def test_a_repair_check_beyond_one_per_cause_is_search():
    def twice(engine):
        add_one_back(engine)
        engine.finish(engine.report.causes)

    report, client = fake_run(FakeHttp(), twice)
    assert (report.result, report.causes) == ("found", ["a"])
    repairs = [label for kind, _, label in client.experiments().values() if kind == "repair_check"]
    assert repairs == ["fixed", "search"]
