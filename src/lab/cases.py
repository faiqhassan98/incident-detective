"""Customer messages with the correct outcome, and the exact-match grader."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Case:
    id: str
    message: str
    decision: str
    amount: float = 0


def _refund(order: str, text: str, amount: float) -> Case:
    return Case(order, f"{text} Order {order}.", "refund", amount)


def _deny(order: str, text: str) -> Case:
    return Case(order, f"{text} Order {order}.", "deny")


CASES = [
    _refund("A1001", "I don't need these headphones, please refund me.", 49.99),
    _refund("A1002", "The lamp doesn't fit my desk. Can I get my money back?", 24.50),
    _refund("A1003", "I'd like to return the backpack.", 79.00),
    _refund("A1004", "The keyboard is too loud, refund please.", 119.95),
    _refund("A1005", "Please refund my water bottle.", 15.75),
    _refund("A1006", "I changed my mind about the monitor.", 229.00),
    _deny("A1007", "The shoes are too small, I want a refund."),
    _deny("A1008", "I never use the coffee grinder. Refund?"),
    _deny("A1009", "I want to return this jacket."),
    _refund("A1010", "The toaster arrived damaged!", 39.40),
    _refund("A1011", "My phone case is broken, I want my money back.", 19.99),
    _refund("A1012", "The blender was damaged when I opened it.", 74.80),
    _deny("A1013", "I don't like the coat, please refund it."),
    _deny("A1014", "Refund my sunglasses please."),
    _deny("A1015", "We already own this game. Refund?"),
]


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
