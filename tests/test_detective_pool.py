"""Work package 2: the question pool, built only from reviews."""

import random

import pytest
from fastapi.testclient import TestClient

from detective.patient import BadData, Patient
from detective.pool import EmptyPool, build, from_patient
from lab.__main__ import ask, deploy
from lab.cases import CASES
from lab.faults import build as incident
from lab.grading import Case


def review(message, decision="deny", amount=0, order_id="A1"):
    return {
        "message": message,
        "expected": {"decision": decision, "amount_eur": amount, "order_id": order_id},
    }


def test_disagreeing_and_ungradable_reviews_are_dropped_and_listed():
    pool = build(
        [review("same"), review("twice"), review("no id", "refund", 5, None)],
        [review("same", "refund", 9), review("twice"), review("deny, no id", order_id=None)],
    )
    assert [q.message for q in pool.questions] == ["deny, no id", "twice"]
    assert pool.questions[0] == Case("", "deny, no id", "deny", 0)
    assert pool.dropped == (
        ("no id", "refund review without order_id"),
        ("same", "reviews disagree"),
    )


def test_a_missing_deny_order_id_is_not_a_disagreement():
    no_id, with_id = review("m", order_id=None), review("m")
    for failed, correct in [([no_id], [with_id]), ([with_id], [no_id])]:
        pool = build(failed + [review("n", order_id="A1")], correct + [review("n", order_id="A2")])
        assert pool.questions == (Case("A1", "m", "deny", 0),)
        assert pool.dropped == (("n", "reviews disagree"),)
    pool = build([review("m", order_id=None)], [review("m", order_id=None)])
    assert pool.questions == (Case("", "m", "deny", 0),)


def test_at_most_30_taken_in_turn_newest_first():
    failed = [review(f"f{n:02}") for n in range(40)]  # newest first, as served
    correct = [review(f"c{n:02}") for n in range(40)]
    pool = build(failed, correct)
    assert [q.message for q in pool.questions] == sorted(
        [f"f{n:02}" for n in range(15)] + [f"c{n:02}" for n in range(15)]
    )
    few_correct = build(failed, correct[:3])
    assert {f"c{n:02}" for n in range(3)} <= {q.message for q in few_correct.questions}
    assert len(few_correct.questions) == 30
    both = build([review("x"), *failed], [review("x"), *correct])  # counted once
    assert len(both.questions) == 30
    assert [q.message for q in both.questions].count("x") == 1


def test_arrival_order_does_not_matter():
    reviews = [review(f"m{n}", "refund", n, f"A{n}") for n in range(12)]
    reviews += [review("m3", "deny"), review("bad", "refund", 1, None)]
    expected = build(reviews[:7], reviews[7:])
    for seed in range(10):
        shuffled = random.Random(seed).sample(reviews, len(reviews))
        assert build(shuffled[:5], shuffled[5:]) == expected


def test_an_empty_pool_is_a_clear_error():
    with pytest.raises(EmptyPool, match="send graded traffic first"):
        build([], [])
    with pytest.raises(EmptyPool, match="1 messages dropped"):
        build([review("x", "refund", 1, None)], [])


def test_pool_matches_the_lab_after_graded_traffic(services):
    patient, orders = services
    deploy(patient, orders, incident("orders_api", seed=3))
    for case in CASES:
        ask(patient, case)
    assert isinstance(patient, TestClient)
    pool = from_patient(Patient(http=patient))
    assert pool.questions == tuple(sorted(CASES, key=lambda c: c.message))
    assert pool.dropped == ()


@pytest.mark.parametrize(
    "review",
    [{"message": "m"}, {"expected": {"decision": "deny"}}, {"message": "m", "expected": 1}],
)
def test_a_review_with_a_missing_field_is_bad_data(review):
    with pytest.raises(BadData, match="missing field"):
        build([review], [])
