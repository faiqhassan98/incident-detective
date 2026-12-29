"""Work package 2: the detective's HTTP client and its boundary."""

import os
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path

import httpx
import pytest

from detective.patient import Patient

SRC = Path(__file__).parents[1] / "src"


def recorded(respond=None):
    """A patient over a fake server that records every request it receives."""
    seen = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if respond:
            return respond(request)
        return httpx.Response(200, json={"content": "x", "changes": []})

    http = httpx.Client(transport=httpx.MockTransport(server), base_url="http://patient")
    return Patient(http=http), seen


def test_the_detective_never_loads_the_truth():
    code = (
        "import importlib, pkgutil, sys, detective\n"
        "for m in pkgutil.walk_packages(detective.__path__, 'detective.'):\n"
        "    importlib.import_module(m.name)\n"
        "print(sorted({'lab.cases', 'lab.faults', 'lab.__main__'} & set(sys.modules)))"
    )
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(SRC), os.environ.get("PYTHONPATH", "")]),
    }
    result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert result.stdout.strip() == "[]", result.stderr
    for path in (SRC / "detective").rglob("*.py"):
        text = path.read_text()
        for word in ("LAB_TOKEN", "truth.json", "/lab/"):
            assert word not in text, f"{word} in {path.name}"


def test_only_five_routes_are_used():
    patient, seen = recorded()
    patient.changes(), patient.failures(), patient.passes(), patient.version("prompt", "p7")
    patient.replay("e1", "reference", "hi", 0, {"prompt": "p7", "backend": "healthy"})
    assert seen == [
        ("GET", "/changes"),
        ("GET", "/failures"),
        ("GET", "/passes"),
        ("GET", "/versions/prompt/p7"),
        ("POST", "/replay"),
    ]


@pytest.mark.parametrize("name", ["../lab/release", "p7/../../lab", "%2e%2e", "", "a b", 7])
def test_unsafe_names_are_rejected_before_any_request(name):
    patient, seen = recorded()
    with pytest.raises(ValueError, match="unsafe name"):
        patient.version(name, "p7")
    with pytest.raises(ValueError, match="unsafe name"):
        patient.version("prompt", name)
    with pytest.raises(ValueError, match="unsafe name"):
        patient.replay("e1", "screen", "hi", 0, {"prompt": name})
    assert seen == []
    assert patient.counts()["total"] == 0


def test_redirects_are_not_followed():
    def redirect(_):
        return httpx.Response(307, headers={"location": "/lab/release"})

    patient, seen = recorded(redirect)
    with pytest.raises(httpx.HTTPStatusError):
        patient.changes()
    with pytest.raises(httpx.HTTPStatusError):
        patient.replay("e1", "screen", "hi", 0, {})
    assert seen == [("GET", "/changes"), ("POST", "/replay")]
    assert patient.counts()["total"] == 1


def test_every_replay_sent_is_counted_with_8_threads():
    received, lock = [0], threading.Lock()

    def server(request):
        with lock:
            received[0] += 1
        seed = int(request.content.split(b'"seed":')[1].split(b",")[0])
        if seed % 5 == 0:
            return httpx.Response(503)
        if seed % 7 == 0:
            return httpx.Response(500)
        return httpx.Response(200, json={"answer": {}})

    patient, _ = recorded(server)
    outcomes = []

    def work():  # all threads share the same four experiments, as the engine's will
        for seed in range(100):
            try:
                outcomes.append(patient.replay(f"e{seed % 4}", "screen", "hi", seed, {}))
            except httpx.HTTPStatusError:
                outcomes.append("error")

    class SlowCounter(Counter):
        def __getitem__(self, key):  # widen the gap between read and write of a count
            value = super().__getitem__(key)
            time.sleep(0.0005)
            return value

    patient._sent = SlowCounter()  # so a missing lock loses counts instead of rarely
    threads = [threading.Thread(target=work) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert patient.counts()["total"] == received[0] == 800
    assert outcomes.count(None) == 8 * 20  # 503 is no answer, not a wrong one
    assert outcomes.count("error") == 8 * 12  # multiples of 7 that are not of 5
    assert {e: sent for e, (_, sent, _) in patient.experiments().items()} == {
        f"e{n}": 200 for n in range(4)
    }


def test_replays_are_classified_later_and_never_lost():
    patient, _ = recorded()
    for experiment, kind, times in [
        ("ref", "reference", 3),
        ("c1", "confirm", 2),
        ("s1", "screen", 4),
    ]:
        for seed in range(times):
            patient.replay(experiment, kind, "hi", seed, {})
    assert patient.counts() == {"fixed": 0, "search": 0, "unclassified": 9, "total": 9}
    patient.classify("ref", "fixed")
    patient.classify("c1", "search")
    assert patient.counts() == {"fixed": 3, "search": 2, "unclassified": 4, "total": 9}
    assert patient.experiments()["s1"] == ("screen", 4, "")
    with pytest.raises(KeyError):
        patient.classify("never-sent", "fixed")
    with pytest.raises(ValueError):
        patient.replay("ref", "screen", "hi", 0, {})  # one experiment, one kind


def test_a_class_is_final():
    patient, seen = recorded()
    patient.replay("c1", "confirm", "hi", 0, {})
    patient.classify("c1", "search")
    patient.classify("c1", "search")  # the same class again changes nothing
    with pytest.raises(ValueError, match="already search"):
        patient.classify("c1", "fixed")
    with pytest.raises(ValueError, match="final"):
        patient.replay("c1", "confirm", "hi", 1, {})
    assert len(seen) == 1
    assert patient.counts() == {"fixed": 0, "search": 1, "unclassified": 0, "total": 1}
