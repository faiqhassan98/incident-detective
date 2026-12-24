import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from patient.agent import Agent, Run
from patient.app import create_app
from patient.components import Release
from patient.model import OpenAICompatibleModel


def test_openai_adapter_runs_the_tool_loop(monkeypatch):
    monkeypatch.setenv("MODEL_LARGE", "big")
    monkeypatch.setenv("MODEL_SMALL", "tiny")
    seen = []

    def server(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        if len(seen) == 1:
            function = {"name": "search_policy", "arguments": '{"query": "refund policy"}'}
            calls = [{"id": "c1", "type": "function", "function": function}]
            message = {"role": "assistant", "content": None, "tool_calls": calls}
        else:
            text = '```json\n{"decision": "deny", "amount_eur": 0, "reason": "late"}\n```'
            message = {"role": "assistant", "content": text}
        usage = {"prompt_tokens": 10, "completion_tokens": 5}
        return httpx.Response(200, json={"choices": [{"message": message}], "usage": usage})

    client = httpx.AsyncClient(transport=httpx.MockTransport(server), base_url="http://llm/v1/")
    agent = Agent(OpenAICompatibleModel(client), httpx.AsyncClient(), 1)
    answer, steps = asyncio.run(agent.answer("Order A1007", Run(Release(), seed=0)))
    assert answer.decision == "deny"
    assert steps[0]["tool"] == "search_policy"
    assert seen[1]["messages"][-1]["tool_call_id"] == "c1"
    assert seen[0]["model"] == "big"


@pytest.fixture
def patient(monkeypatch):
    monkeypatch.setenv("MODEL_LARGE", "big")
    monkeypatch.setenv("MODEL_SMALL", "tiny")
    monkeypatch.setattr(OpenAICompatibleModel, "pause", 0)

    def build(*replies: httpx.Response) -> tuple[TestClient, list]:
        queue, calls = list(replies), []

        def server(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return queue.pop(0) if len(queue) > 1 else queue[0]

        client = httpx.AsyncClient(transport=httpx.MockTransport(server), base_url="http://llm/")
        app = create_app(OpenAICompatibleModel(client), httpx.AsyncClient(base_url="http://none"))
        return TestClient(app), calls

    return build


def message(**fields) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": None, **fields}}]})


def test_rate_limits_are_retried(patient):
    done = message(content='{"decision": "deny"}')
    client, calls = patient(httpx.Response(429), httpx.Response(500), done)
    assert client.post("/chat", json={"message": "hi"}).json()["answer"]["decision"] == "deny"
    assert len(calls) == 3


def test_model_outage_is_reported_as_an_outage(patient):
    client, calls = patient(httpx.Response(429))
    assert client.post("/chat", json={"message": "hi"}).status_code == 503
    assert len(calls) == 4
    client, calls = patient(httpx.Response(401, text="bad key"))
    assert "bad key" in client.post("/chat", json={"message": "hi"}).json()["detail"]
    assert len(calls) == 1


def test_strange_tool_arguments_do_not_crash(patient):
    call = {"id": "1", "function": {"name": "get_order", "arguments": "[1]"}}
    done = message(content='{"decision": "escalate"}')
    client, _ = patient(message(tool_calls=[call]), done)
    result = client.post("/chat", json={"message": "hi"}).json()
    assert result["steps"][0]["result"] == {"error": "KeyError"}
