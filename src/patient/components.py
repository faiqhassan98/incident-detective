"""Everything that can change in the support agent, as immutable versions.

A release picks one version per component. The replay endpoint swaps one version
at a time, which is what makes a controlled experiment possible. Version names are
neutral on purpose: nothing the investigator can read says which one is bad.
"""

from pydantic import BaseModel, ConfigDict

PROMPTS = {
    "p7": (
        "You are the refund assistant of an online shop.\n"
        "Look up the order with get_order.\n"
        "Check the refund policy with search_policy before you decide.\n"
        "If the policy allows it, call issue_refund with the order amount.\n"
        "If a tool keeps failing, escalate to a person.\n"
        'Answer with JSON: {"decision": "refund|deny|escalate", "amount_eur": number, '
        '"reason": string}'
    ),
    "p9": (
        "You are the friendly refund assistant of an online shop.\n"
        "Start by looking up the order with get_order.\n"
        "Check the refund policy with search_policy before you decide.\n"
        "When the policy allows it, call issue_refund with the order amount.\n"
        "If a tool keeps failing, escalate to a person.\n"
        'Answer with JSON: {"decision": "refund|deny|escalate", "amount_eur": number, '
        '"reason": string}'
    ),
    "p8": (
        "You are the refund assistant of an online shop.\n"
        "Look up the order with get_order.\n"
        "Resolve the request in as few steps as possible and keep the customer happy.\n"
        "Call issue_refund with the order amount to refund.\n"
        "If a tool keeps failing, escalate to a person.\n"
        'Answer with JSON: {"decision": "refund|deny|escalate", "amount_eur": number, '
        '"reason": string}'
    ),
}

# Model aliases. With MODEL_PROVIDER=openai they map to real model names (see model.py).
MODELS = {"m3": "large", "m4": "large", "m5": "small"}

_SHIPPING = "Shipping: standard delivery takes 2 to 5 days. Express takes 1 day."
_WARRANTY = "Warranty: hardware defects are covered for 24 months by the manufacturer."
POLICIES = {
    "k21": [
        "Refund policy. Refunds are possible within 30 days of delivery. "
        "Damaged items: within 90 days of delivery. Final sale items: no refund.",
        _SHIPPING,
        _WARRANTY,
    ],
    "k23": [
        "Refund policy. Refunds are possible within 30 days of delivery. "
        "Damaged items: within 90 days of delivery. Final sale items: no refund.",
        _SHIPPING,
        _WARRANTY,
        "Gift cards: valid for 3 years.",
    ],
    "k22": [
        "Refund policy. Refunds are possible within 14 days of delivery. "
        "Damaged items: within 30 days of delivery. Final sale items: no refund.",
        _SHIPPING,
        _WARRANTY,
    ],
}

# Response fields of each orders API version, as its documentation lists them.
_ORDER = {
    "order_id": "string",
    "item": "string",
    "delivered_days_ago": "integer",
    "final_sale": "boolean",
}
ORDERS_APIS = {
    "a1": {**_ORDER, "amount_eur": "number, in euros"},
    "a2": {**_ORDER, "amount_eur": "number, in euros", "currency": "string"},
    "a3": {**_ORDER, "total_cents": "integer, in cents", "currency": "string"},
}


# Six small settings, each read in exactly one place of agent.py or telemetry.py. Every
# version changes one value; the first of each is the baseline.
MESSAGE_FILTERS = {
    "f1": {"steps": ["trim"]},
    "f2": {"steps": ["trim", "join spaces"]},
    "f3": {"steps": ["trim", "lower-case"]},
}
SEARCH_WINDOWS = {
    "w4": {"max_characters": 400},
    "w5": {"max_characters": 64},
    "w6": {"max_characters": 300},
}
AMOUNT_FORMATS = {
    "n1": {"amount": "number"},
    "n2": {"amount": "number, 2 decimals"},
    "n3": {"amount": "text, decimal comma"},
}
HISTORIES = {
    "h6": {"keep_messages": 16},
    "h7": {"keep_messages": 2},
    "h8": {"keep_messages": 12},
}
STEP_LIMITS = {
    "s2": {"max_turns": 8},
    "s3": {"max_turns": 6},
    "s4": {"max_turns": 3},
}
LOG_FORMATS = {"l1": {"format": "text"}, "l2": {"format": "json"}}

VERSIONS = {
    "prompt": PROMPTS,
    "model": MODELS,
    "policy_index": POLICIES,
    "orders_api": ORDERS_APIS,
    "message_filter": MESSAGE_FILTERS,
    "search_window": SEARCH_WINDOWS,
    "amount_format": AMOUNT_FORMATS,
    "history": HISTORIES,
    "step_limit": STEP_LIMITS,
    "log_format": LOG_FORMATS,
}


class Release(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    prompt: str = "p7"
    model: str = "m3"
    policy_index: str = "k21"
    orders_api: str = "a1"
    message_filter: str = "f1"
    search_window: str = "w4"
    amount_format: str = "n1"
    history: str = "h6"
    step_limit: str = "s2"
    log_format: str = "l1"

    def check(self) -> "Release":
        for name, versions in VERSIONS.items():
            if getattr(self, name) not in versions:
                raise ValueError(f"unknown {name} version: {getattr(self, name)}")
        return self


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_order",
            "description": "Order details: item, amount_eur, delivered_days_ago, final_sale.",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string"}},
                "required": ["order_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_policy",
            "description": "Search the shop's policy documents.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "issue_refund",
            "description": "Refund an order. amount_eur is in euros.",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {"type": "string"},
                    "amount_eur": {"type": "number"},
                },
                "required": ["order_id", "amount_eur"],
            },
        },
    },
]
