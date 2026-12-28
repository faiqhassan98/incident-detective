"""A question with its correct outcome, and the exact-match grader."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Case:
    id: str
    message: str
    decision: str
    amount: float = 0


def passed(case: Case, result: dict) -> bool:
    """The answer and the refund that was actually requested must both be right."""
    answer = result["answer"]
    refunds = [
        s["result"]  # what the orders service accepted
        for s in result["steps"]
        if s["tool"] == "issue_refund" and "error" not in s["result"]
    ]
    if answer["decision"] != case.decision:
        return False
    if case.decision != "refund":
        return not refunds
    if len(refunds) != 1 or refunds[0]["order_id"] != case.id:
        return False
    amounts = [refunds[0]["amount_eur"], answer["amount_eur"]]
    return all(abs(a - case.amount) < 0.005 for a in amounts)
