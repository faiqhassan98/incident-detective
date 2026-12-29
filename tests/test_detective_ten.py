"""Work package 5: the baselines with 10 changed components, so 11 suspects."""

import random
from collections import Counter
from itertools import combinations

import pytest
from test_detective_engine import investigate

from detective.baselines import add_one_back, split_half, undo_one
from lab.faults import build

SOURCES = [
    *("prompt", "model", "policy_index", "orders_api", "message_filter"),
    *("search_window", "amount_format", "history", "step_limit", "backend_errors"),
]
PICK = random.Random(5)  # a fixed set of pairs and triples
PAIRS = PICK.sample(list(combinations(SOURCES, 2)), 6)
TRIPLES = PICK.sample(list(combinations(SOURCES, 3)), 4)
SETS = [(s,) for s in SOURCES] + PAIRS + TRIPLES


def screens(group: list[str], causes: set[str]) -> int:
    """split_half's screens below a broken group, if a group breaks when it holds a cause."""
    if len(group) == 1:
        return 0
    halves = group[: len(group) // 2], group[len(group) // 2 :]
    return 2 + sum(screens(list(half), causes) for half in halves if causes & set(half))


@pytest.mark.parametrize("faults", SETS, ids="+".join)
@pytest.mark.parametrize("strategy", [add_one_back, split_half], ids=lambda s: s.__name__)
def test_both_methods_are_exact_with_ten_changes(services, strategy, faults):
    incident = build(*faults, seed=1, changes=10)
    report, client, _ = investigate(services, strategy, incident)
    assert (report.result, report.repair, report.together) == ("found", "clean", [])
    assert report.causes == sorted(incident.causes)
    confirmed = [f.component for f in report.findings if f.verdict == "confirmed"]
    assert sorted(confirmed) == report.causes
    kinds = Counter(kind for kind, _, _ in client.experiments().values())
    assert kinds["screen"] == len(report.screens)
    suspects = [c["component"] for c in incident.changes] + ["backend"]
    expected = 11 if strategy is add_one_back else screens(suspects, set(incident.causes))
    assert report.replays_search == expected * 2 * 15


def test_a_healthy_system_with_ten_changes_is_no_fault(services):
    results = Counter()
    for seed in range(15):
        incident = build("backend", seed=seed, changes=10)  # ten harmless changes
        incident.condition, incident.causes = "healthy", []
        strategy = (add_one_back, undo_one, split_half)[seed % 3]
        report = investigate(services, strategy, incident, seed)[0]
        assert (report.causes, report.replays_search) == ([], 0)
        results[report.result] += 1
    assert results["no_fault"] == 15
