"""Correct and wrong reviews are kept in /passes and /failures; the grader stands alone."""

import os
import subprocess
import sys
from pathlib import Path

from lab.__main__ import ask, deploy
from lab.cases import CASES
from lab.faults import build

SRC = Path(__file__).parents[1] / "src"


def review(passed: bool, message: str) -> dict:
    expected = {"decision": "deny", "amount_eur": 0, "order_id": "A1007"}
    answer = {"decision": "deny", "amount_eur": 0, "reason": ""}
    return {
        "trace_id": "t",
        "passed": passed,
        "message": message,
        "answer": answer,
        "expected": expected,
    }


def messages(patient, route: str) -> list[str]:
    return [r["message"] for r in patient.get(route).json()]


def test_each_review_goes_to_its_own_list(services):
    patient, _ = services
    patient.post("/feedback", json=review(True, "right")).raise_for_status()
    patient.post("/feedback", json=review(False, "wrong")).raise_for_status()
    assert messages(patient, "/passes") == ["right"]
    assert messages(patient, "/failures") == ["wrong"]


def test_passes_are_newest_first_and_limited_like_failures(services):
    patient, _ = services
    for number in range(201):
        patient.post("/feedback", json=review(True, f"m{number}")).raise_for_status()
        patient.post("/feedback", json=review(False, f"m{number}")).raise_for_status()
    passes, failures = messages(patient, "/passes"), messages(patient, "/failures")
    assert len(passes) == len(failures) == 200
    assert passes[:2] == ["m200", "m199"]
    assert passes == failures


def test_the_lab_sends_the_order_id_and_a_deployment_empties_both_lists(services):
    patient, orders = services
    deploy(patient, orders, None)
    for _ in range(20):  # the fake model slips now and then, so one answer is not enough
        ask(patient, CASES[0])
    passes = patient.get("/passes").json()
    assert passes
    for listed in (passes, patient.get("/failures").json()):
        assert all(r["expected"]["order_id"] == "A1001" for r in listed)

    # One review of each kind, so both lists are surely full before the deployment.
    patient.post("/feedback", json=review(True, "before")).raise_for_status()
    patient.post("/feedback", json=review(False, "before")).raise_for_status()
    assert "before" in messages(patient, "/passes")
    assert "before" in messages(patient, "/failures")

    deploy(patient, orders, build("orders_api"))
    assert patient.get("/passes").json() == patient.get("/failures").json() == []
    assert ask(patient, CASES[0]) is False  # a refund 100 times too high, or a slip to deny
    assert patient.get("/passes").json() == []
    [failure] = patient.get("/failures").json()
    assert failure["expected"]["order_id"] == "A1001"


def test_replay_does_not_load_the_answers():
    code = "import sys, lab.replay, lab.grading; print('lab.cases' in sys.modules)"
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(SRC), os.environ.get("PYTHONPATH", "")]),
    }
    result = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "False"
