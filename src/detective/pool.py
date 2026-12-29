"""The question pool, built from reviews: the detective never sees the lab's answer key.

Each question is a lab.grading.Case made from what a reviewer said the right outcome was.
"""

from dataclasses import dataclass, replace
from itertools import zip_longest

from lab.grading import Case

from .patient import field

MAX_QUESTIONS = 30


class EmptyPool(ValueError):
    """No question can be graded, so there is nothing to replay."""


@dataclass(frozen=True)
class Pool:
    questions: tuple[Case, ...]  # sorted by message
    dropped: tuple[tuple[str, str], ...]  # (message, reason), sorted


def _case(review: dict) -> Case | str:
    """The question a review describes, or the reason it cannot be graded."""
    expected, message = field(review, "expected"), field(review, "message")
    decision = field(expected, "decision")
    order_id = expected.get("order_id")
    if decision == "refund" and not order_id:
        return "refund review without order_id"
    amount = expected.get("amount_eur", 0)
    return Case(order_id or "", message, decision, amount)


def build(failures: list[dict], passes: list[dict], limit: int = MAX_QUESTIONS) -> Pool:
    """Both lists newest first, as the patient serves them."""
    cases: dict[str, set[Case]] = {}
    reasons: dict[str, set[str]] = {}
    for review in [*failures, *passes]:
        case = _case(review)
        if isinstance(case, str):
            reasons.setdefault(review["message"], set()).add(case)
        else:
            cases.setdefault(case.message, set()).add(case)
    for message, found in cases.items():
        found -= {replace(c, id="") for c in found if c.id and c.decision == "deny"}  # id known
        if len(found) > 1:
            reasons.setdefault(message, set()).add("reviews disagree")

    def usable(reviews: list[dict]) -> list[str]:
        return list(dict.fromkeys(r["message"] for r in reviews if r["message"] not in reasons))

    chosen: dict[str, None] = {}  # failed and correct in turn, so neither is pushed out
    for pair in zip_longest(usable(failures), usable(passes)):
        for message in pair:
            if message is not None and len(chosen) < limit:
                chosen.setdefault(message)
    if not chosen:
        raise EmptyPool(
            f"no gradable question in {len(failures)} failed and {len(passes)} correct "
            f"reviews ({len(reasons)} messages dropped); send graded traffic first"
        )
    dropped = tuple(sorted((m, "; ".join(sorted(r))) for m, r in reasons.items()))
    questions = tuple(sorted((next(iter(cases[m])) for m in chosen), key=lambda c: c.message))
    return Pool(questions, dropped)


def from_patient(patient) -> Pool:
    return build(patient.failures(), patient.passes())
