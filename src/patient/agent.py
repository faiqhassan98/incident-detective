"""The support agent: a plain tool loop with OpenTelemetry GenAI spans."""

import json
import re
import time
import uuid
from dataclasses import dataclass, field

import httpx
from opentelemetry import metrics, trace
from opentelemetry.trace import SpanKind, Status, StatusCode
from pydantic import BaseModel, ValidationError

from .components import (
    AMOUNT_FORMATS,
    HISTORIES,
    MESSAGE_FILTERS,
    MODELS,
    POLICIES,
    PROMPTS,
    SEARCH_WINDOWS,
    STEP_LIMITS,
    TOOLS,
    Release,
)
from .model import Model, ToolCall
from .telemetry import log

tracer = trace.get_tracer("patient")
meter = metrics.get_meter("patient")
tokens = meter.create_histogram("gen_ai.client.token.usage", unit="{token}")
# The default buckets are meant for milliseconds and would hide everything below 5 seconds.
SECONDS = [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 10, 30, 60]
model_seconds = meter.create_histogram(
    "gen_ai.client.operation.duration", unit="s", explicit_bucket_boundaries_advisory=SECONDS
)
tool_seconds = meter.create_histogram(
    "patient.tool.duration", unit="s", explicit_bucket_boundaries_advisory=SECONDS
)


class Answer(BaseModel):
    decision: str
    amount_eur: float = 0
    reason: str = ""


@dataclass
class Run:
    """How one request is executed. Replays never create real refunds."""

    release: Release
    seed: int
    replay: bool = False
    backend: str | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex)

    @property
    def kind(self) -> str:
        return "replay" if self.replay else "live"


def filtered(message: str, release: Release) -> str:
    """The customer's message as the model sees it; reviews keep the original."""
    for step in MESSAGE_FILTERS[release.message_filter]["steps"]:
        message = {
            "trim": str.strip,
            "join spaces": lambda text: " ".join(text.split()),
            "lower-case": str.lower,
        }[step](message)
    return message


def trimmed(messages: list[dict], keep: int) -> list[dict]:
    """System prompt and customer message, then at most `keep` later messages. A tool result
    is never sent without the assistant message that called it: an API would reject it."""
    later = messages[2:][-keep:] if keep else []
    while later and later[0]["role"] == "tool":
        later.pop(0)
    return messages[:2] + later


def amount(arguments: dict, release: Release):
    """The refund amount as it is sent to the orders service."""
    value = arguments.get("amount_eur")
    style = AMOUNT_FORMATS[release.amount_format]["amount"]
    if style == "number" or not isinstance(value, int | float):
        return value
    return round(value, 2) if style == "number, 2 decimals" else f"{value:.2f}".replace(".", ",")


class Agent:
    def __init__(self, model: Model, orders: httpx.AsyncClient, tool_timeout: float):
        self.model = model
        self.orders = orders
        self.tool_timeout = tool_timeout

    async def answer(self, message: str, run: Run) -> tuple[Answer, list[dict]]:
        with tracer.start_as_current_span("invoke_agent refund-assistant") as span:
            span.set_attributes(
                {
                    "gen_ai.operation.name": "invoke_agent",
                    "gen_ai.agent.name": "refund-assistant",
                    "patient.run_kind": run.kind,
                    **{f"patient.release.{k}": v for k, v in run.release.model_dump().items()},
                }
            )
            answer, steps = await self._loop(message, run)
            span.set_attribute("patient.decision", answer.decision)
            span.set_attribute("patient.amount_eur", answer.amount_eur)
            if answer.decision == "escalate":
                log(
                    "warning",
                    "request escalated",
                    run.release,
                    reason=answer.reason,
                    run_kind=run.kind,
                )
            return answer, steps

    async def _loop(self, message: str, run: Run) -> tuple[Answer, list[dict]]:
        messages: list[dict] = [
            {"role": "system", "content": PROMPTS[run.release.prompt]},
            {"role": "user", "content": filtered(message, run.release)},
        ]
        steps: list[dict] = []
        for _ in range(STEP_LIMITS[run.release.step_limit]["max_turns"]):
            keep = HISTORIES[run.release.history]["keep_messages"]
            reply = await self._ask(trimmed(messages, keep), run)
            if not reply.tool_calls:
                return self._parse(reply.text), steps
            messages.append(
                {
                    "role": "assistant",
                    "content": reply.text or None,
                    "tool_calls": [
                        {
                            "id": c.id,
                            "type": "function",
                            "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                        }
                        for c in reply.tool_calls
                    ],
                }
            )
            for call in reply.tool_calls:
                result = await self._run_tool(call, run)
                steps.append({"tool": call.name, "arguments": call.arguments, "result": result})
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "name": call.name,
                        "content": json.dumps(result),
                    }
                )
        return Answer(decision="escalate", reason="too many steps"), steps

    async def _ask(self, messages: list, run: Run):
        size = MODELS[run.release.model]
        name = self.model.name(size)
        labels = {
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": self.model.provider,
            "gen_ai.request.model": name,
        }
        started = time.perf_counter()
        with tracer.start_as_current_span(f"chat {name}", kind=SpanKind.CLIENT) as span:
            span.set_attributes({**labels, "patient.run_kind": run.kind})
            reply = await self.model.complete(size, messages, TOOLS, run.seed)
            span.set_attribute("gen_ai.usage.input_tokens", reply.input_tokens)
            span.set_attribute("gen_ai.usage.output_tokens", reply.output_tokens)
        labels["run_kind"] = run.kind
        model_seconds.record(time.perf_counter() - started, labels)
        tokens.record(reply.input_tokens, {**labels, "gen_ai.token.type": "input"})
        tokens.record(reply.output_tokens, {**labels, "gen_ai.token.type": "output"})
        return reply

    async def _run_tool(self, call: ToolCall, run: Run) -> dict:
        started = time.perf_counter()
        with tracer.start_as_current_span(f"execute_tool {call.name}") as span:
            span.set_attributes(
                {
                    "gen_ai.operation.name": "execute_tool",
                    "gen_ai.tool.name": call.name,
                    "gen_ai.tool.call.id": call.id,
                    "gen_ai.tool.call.arguments": json.dumps(call.arguments),
                    "patient.run_kind": run.kind,
                }
            )
            try:
                result = await self._dispatch(call, run)
            except httpx.TimeoutException:
                result = {"error": "timeout"}
                if call.name == "issue_refund":
                    result["note"] = "the refund may still have gone through"
            except httpx.HTTPStatusError as error:
                result = {"error": f"http {error.response.status_code}"}
            except (httpx.HTTPError, ValueError, KeyError) as error:
                result = {"error": type(error).__name__}
            span.set_attribute("gen_ai.tool.call.result", json.dumps(result))
            if "error" in result:
                span.set_status(Status(StatusCode.ERROR, result["error"]))
                log(
                    "error",
                    "tool failed",
                    run.release,
                    tool=call.name,
                    error=result["error"],
                    run_kind=run.kind,
                )
        tool_seconds.record(
            time.perf_counter() - started,
            {
                "tool": call.name,
                "outcome": "error" if "error" in result else "ok",
                "run_kind": run.kind,
            },
        )
        return result

    async def _dispatch(self, call: ToolCall, run: Run) -> dict:
        headers = {"x-orders-api": run.release.orders_api}
        if run.replay:
            headers["x-dry-run"] = "true"
        if run.backend:
            headers["x-lab-condition"] = run.backend
        if call.name == "get_order":
            order_id = str(call.arguments["order_id"])
            if not re.fullmatch(r"[A-Z]\d{4}", order_id):
                return {"error": "invalid order id"}
            response = await self.orders.get(
                f"/orders/{order_id}", headers=headers, timeout=self.tool_timeout
            )
        elif call.name == "issue_refund":
            headers["x-idempotency-key"] = f"{run.id}:{call.arguments.get('order_id', '')}"
            body = {**call.arguments, "amount_eur": amount(call.arguments, run.release)}
            response = await self.orders.post(
                "/refunds", json=body, headers=headers, timeout=self.tool_timeout
            )
        elif call.name == "search_policy":
            words = set(re.findall(r"\w+", str(call.arguments["query"]).lower()))
            documents = POLICIES[run.release.policy_index]
            best = max(documents, key=lambda d: len(words & set(re.findall(r"\w+", d.lower()))))
            return {"text": best[: SEARCH_WINDOWS[run.release.search_window]["max_characters"]]}
        else:
            return {"error": f"unknown tool {call.name}"}
        response.raise_for_status()
        return response.json()

    @staticmethod
    def _parse(text: str) -> Answer:
        found = re.search(r"\{.*\}", text, re.S)
        try:
            return Answer.model_validate_json(found.group() if found else text)
        except ValidationError:
            return Answer(decision="escalate", reason="unreadable answer")
