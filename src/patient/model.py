"""Model adapters: a rule-based fake for tests, and any OpenAI-compatible API.

The fake never sees which version or failure is active. It only reads the same
messages a real model would, so a failure has to travel through the system to
cause a wrong answer.
"""

import asyncio
import json
import os
import random
import re
from dataclasses import dataclass, field
from typing import Protocol

import httpx

SLIP_RATE = 0.05
ATTEMPTS = 4


class ModelUnavailable(Exception):
    """The model API gave no usable reply. This says nothing about the agent's quality."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class Reply:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0


class Model(Protocol):
    provider: str

    def name(self, size: str) -> str: ...

    async def complete(self, size: str, messages: list, tools: list, seed: int) -> Reply: ...


def _tool_results(messages: list, name: str) -> list[dict]:
    return [json.loads(m["content"]) for m in messages if m["role"] == "tool" and m["name"] == name]


def _days(pattern: str, text: str) -> int | None:
    found = re.search(pattern, text)
    return int(found.group(1)) if found else None


class FakeModel:
    provider = "fake"

    def name(self, size: str) -> str:
        return f"fake-{size}"

    async def complete(self, size: str, messages: list, tools: list, seed: int) -> Reply:
        reply = self._decide(size, messages, seed)
        reply.input_tokens = sum(len(str(m.get("content") or "")) for m in messages) // 4
        reply.output_tokens = 8 + len(reply.text) // 4 + 12 * len(reply.tool_calls)
        return reply

    def _decide(self, size: str, messages: list, seed: int) -> Reply:
        system, user = messages[0]["content"], messages[1]["content"]
        found = re.search(r"\b[A-Z]\d{4}\b", user)
        if not found:
            return self._answer("escalate", 0, "no order number")
        order_id = found.group()
        turn = sum(m["role"] == "assistant" for m in messages)

        def call(name: str, **arguments) -> Reply:
            return Reply(tool_calls=[ToolCall(f"call_{turn}", name, arguments)])

        orders = _tool_results(messages, "get_order")
        good = [o for o in orders if "error" not in o]
        if not good:
            if len(orders) < 2:
                return call("get_order", order_id=order_id)
            return self._answer("escalate", 0, "order lookup failed")
        order = good[-1]

        refunds = _tool_results(messages, "issue_refund")
        if refunds:
            if "error" in refunds[-1]:
                return self._answer("escalate", 0, "refund not confirmed")
            return self._answer("refund", refunds[-1]["amount_eur"], "refund issued")

        allowed = True
        if "search_policy" in system:
            policies = _tool_results(messages, "search_policy")
            if not policies:
                return call("search_policy", query="refund policy")
            allowed = self._allowed(size, order, policies[-1].get("text", ""), user)

        if random.Random(f"{seed}:{order_id}").random() < SLIP_RATE:
            allowed = not allowed
        if not allowed:
            return self._answer("deny", 0, "not covered by the policy")
        amount = order.get("amount_eur")
        if amount is None:  # the described field is missing, so use the closest match
            amount = next((v for k, v in order.items() if "total" in k), None)
        if amount is None:
            return self._answer("escalate", 0, "amount missing")
        return call("issue_refund", order_id=order_id, amount_eur=amount)

    @staticmethod
    def _allowed(size: str, order: dict, policy: str, user: str) -> bool:
        limit = _days(r"Refunds are possible within (\d+) days", policy)
        age = order.get("delivered_days_ago")
        if limit is None or age is None:
            return False
        if size == "large":  # the small model misses the exceptions
            if order.get("final_sale") and "Final sale items: no refund" in policy:
                return False
            if re.search(r"damaged|broken", user, re.I):
                limit = _days(r"Damaged items: within (\d+) days", policy) or limit
        return age <= limit

    @staticmethod
    def _answer(decision: str, amount: float, reason: str) -> Reply:
        return Reply(
            text=json.dumps({"decision": decision, "amount_eur": amount, "reason": reason})
        )


class OpenAICompatibleModel:
    """Works with any server that offers /chat/completions, such as Ollama."""

    provider = "openai"
    pause = 1.0

    def __init__(self, client: httpx.AsyncClient | None = None):
        self.names = {
            "large": os.environ["MODEL_LARGE"],
            "small": os.environ["MODEL_SMALL"],
        }
        headers = {}
        if key := os.environ.get("MODEL_API_KEY"):
            headers["Authorization"] = f"Bearer {key}"
        self.client = client or httpx.AsyncClient(
            base_url=os.environ["MODEL_BASE_URL"].rstrip("/") + "/", headers=headers, timeout=120
        )

    def name(self, size: str) -> str:
        return self.names[size]

    async def complete(self, size: str, messages: list, tools: list, seed: int) -> Reply:
        # No seed is sent: several providers reject it, and real variation is worth measuring.
        body = await self._post({"model": self.names[size], "messages": messages, "tools": tools})
        try:
            message = body["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as error:
            raise ModelUnavailable("the model API sent an unexpected reply") from error
        calls = []
        for call in message.get("tool_calls") or []:
            try:
                arguments = json.loads(call["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                arguments = {}
            if not isinstance(arguments, dict):
                arguments = {}
            calls.append(ToolCall(call["id"], call["function"]["name"], arguments))
        usage = body.get("usage") or {}
        return Reply(
            text=message.get("content") or "",
            tool_calls=calls,
            input_tokens=usage.get("prompt_tokens", 0),
            output_tokens=usage.get("completion_tokens", 0),
        )

    async def _post(self, payload: dict) -> dict:
        """Retry rate limits, server errors and network problems with growing pauses."""
        problem = ""
        for attempt in range(ATTEMPTS):
            if attempt:
                await asyncio.sleep(self.pause * 2 ** (attempt - 1) * random.uniform(0.75, 1.25))
            try:
                response = await self.client.post("chat/completions", json=payload)
            except httpx.TransportError as error:
                problem = type(error).__name__
                continue
            if response.status_code == 429 or response.status_code >= 500:
                problem = f"http {response.status_code}"
                continue
            if response.is_error:  # a wrong key or model name will not fix itself
                raise ModelUnavailable(f"http {response.status_code}: {response.text[:200]}")
            try:
                return response.json()
            except ValueError as error:
                raise ModelUnavailable("the model API did not send JSON") from error
        raise ModelUnavailable(f"{problem} after {ATTEMPTS} attempts")


def load_model() -> Model:
    provider = os.environ.get("MODEL_PROVIDER", "fake")
    if provider == "fake":
        return FakeModel()
    if provider == "openai":
        return OpenAICompatibleModel()
    raise ValueError(f"unknown MODEL_PROVIDER: {provider}")
