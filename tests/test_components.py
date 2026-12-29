"""Work package 5: six new components, each read in one place, and incidents with 10 changes."""

import asyncio
import json
import logging
from dataclasses import asdict
from pathlib import Path

import pytest

import patient.telemetry as telemetry
from lab.__main__ import ask, deploy
from lab.cases import CASES
from lab.faults import BASELINE, BASELINE_10, BROKEN_10, FAULTS, FAULTS_10, HARMLESS_10, build
from lab.grading import passed
from patient.agent import Agent, Run, trimmed
from patient.app import Overrides
from patient.components import VERSIONS, Release
from patient.model import Reply, ToolCall

BEFORE = Path(__file__).parent / "data/incidents_before_package5.json"


def outcomes(patient, overrides: dict, seed: int) -> dict[str, bool]:
    body = {"seed": seed, "overrides": overrides}
    replies = {c: patient.post("/replay", json=body | {"message": c.message}) for c in CASES}
    return {c.message: passed(c, reply.json()) for c, reply in replies.items()}


def test_each_broken_version_fails_3_questions_and_each_harmless_one_none(services):
    patient, orders = services
    deploy(patient, orders, None)
    for seed in range(3):
        before = outcomes(patient, {}, seed)
        for component, (version, _) in BROKEN_10.items():
            after = outcomes(patient, {component: version}, seed)
            assert sum(before[m] and not after[m] for m in after) >= 3, (component, seed)
        for component, (version, _) in HARMLESS_10.items():
            assert outcomes(patient, {component: version}, seed) == before, (component, seed)


def test_overrides_come_from_versions(services):
    patient, _ = services
    assert (
        set(Overrides.model_fields) == {*VERSIONS, "backend"} == {*Release.model_fields, "backend"}
    )
    for component, versions in VERSIONS.items():
        for version in versions:
            body = {"message": "Order A1001", "overrides": {component: version}}
            assert patient.post("/replay", json=body).status_code == 200
        body = {"message": "Order A1001", "overrides": {component: "x1"}}
        assert patient.post("/replay", json=body).status_code == 422
    for overrides in ({"shell": "ls"}, {"backend": "slow"}, {"backend": "errors"}):
        body = {"message": "Order A1001", "overrides": overrides}
        assert patient.post("/replay", json=body).status_code == 422
    body = {"message": "Order A1001", "overrides": {"backend": "healthy"}}
    assert patient.post("/replay", json=body).status_code == 200


def test_names_notes_and_contents_do_not_reveal_the_broken_version(services):
    patient, _ = services
    for component, (broken, note) in BROKEN_10.items():
        harmless = HARMLESS_10[component][0]
        assert note == HARMLESS_10[component][1]
        old = VERSIONS[component][BASELINE_10[component]]
        if component not in BASELINE:  # a new component: one value changes, in both versions
            for version in (harmless, broken):
                content = patient.get(f"/versions/{component}/{version}").json()["content"]
                assert content.keys() == old.keys()
                assert sum(content[k] != old[k] for k in old) == 1
    higher = {c: BROKEN_10[c][0] > HARMLESS_10[c][0] for c in BROKEN_10}  # seen in /changes
    for components in (BASELINE, BROKEN_10.keys() - BASELINE.keys()):  # old ones, new ones
        assert {higher[c] for c in components} == {True, False}  # neither name always broken
    visible = json.dumps(asdict(build("history", "backend", changes=10))["changes"]).lower()
    for word in ("fault", "cause", "broken", "harmless", "condition", "bad"):
        assert word not in visible


def complete(calls: int):
    """A model that asks for `calls` policy searches in every turn and records each request."""
    requests = []

    class Model:
        provider = "scripted"

        def name(self, size):
            return size

        async def complete(self, size, messages, tools, seed):
            requests.append([dict(m) for m in messages])
            turn = len(requests)
            return Reply(
                tool_calls=[
                    ToolCall(f"call_{turn}_{i}", "search_policy", {"query": "refund"})
                    for i in range(calls)
                ]
            )

    return Model(), requests


def paired(messages: list[dict]) -> bool:
    """Every tool result comes after the assistant message that called it, and every call
    has its result."""
    called, answered = set(), set()
    for message in messages[2:]:
        if message["role"] == "assistant":
            called |= {c["id"] for c in message["tool_calls"]}
        elif message["tool_call_id"] not in called:
            return False
        else:
            answered.add(message["tool_call_id"])
    return called == answered


@pytest.mark.parametrize("history, longest", [("h6", 18), ("h7", 2), ("h8", 14)])
def test_history_never_sends_a_tool_result_without_its_call(history, longest):
    """Three tool calls per turn: 4 messages a turn, so keeping 2 keeps no tool result."""
    model, requests = complete(calls=3)
    run = Run(Release(history=history), seed=0)
    asyncio.run(Agent(model, None, 0.5).answer("Refund order A1001.", run))
    assert len(requests) == 8  # the step limit
    assert max(len(messages) for messages in requests) == longest
    for messages in requests:
        assert messages[:2] == requests[0][:2]  # the system prompt and the customer
        assert paired(messages)
    model, requests = complete(calls=3)
    asyncio.run(Agent(model, None, 0.5).answer("Refund order A1001.", Run(Release(), seed=0)))
    for keep in range(30):
        assert all(paired(trimmed(messages, keep)) for messages in requests)


def test_log_format_changes_the_line_but_not_what_grafana_filters_on(services, monkeypatch, caplog):
    patient, _ = services
    emitted = []

    class Logger:
        def emit(self, **record):
            emitted.append(record)

    monkeypatch.setattr(telemetry, "get_logger", lambda name: Logger())
    caplog.set_level(logging.WARNING, logger="incident")
    for version in ("l1", "l2"):
        body = {"message": "Hello?", "overrides": {"log_format": version}}  # no order number
        assert patient.post("/replay", json=body).json()["answer"]["decision"] == "escalate"
    text, structured = (r.getMessage() for r in caplog.records)
    assert text == "request escalated {'reason': 'no order number', 'run_kind': 'replay'}"
    assert json.loads(structured) == {
        "level": "warning",
        "message": "request escalated",
        "reason": "no order number",
        "run_kind": "replay",
    }
    assert emitted[0]["body"] == "request escalated"
    assert json.loads(emitted[1]["body"])["message"] == "request escalated"
    assert (
        emitted[0]["attributes"]
        == emitted[1]["attributes"]
        == {
            "reason": "no order number",
            "run_kind": "replay",
        }
    )
    assert emitted[0]["severity_text"] == emitted[1]["severity_text"] == "WARNING"


def test_reviews_keep_the_customers_original_message(services):
    patient, orders = services
    deploy(patient, orders, build("message_filter", changes=10))
    assert [ask(patient, case) for case in CASES].count(False) >= 13
    reviews = patient.get("/failures").json() + patient.get("/passes").json()
    assert {r["message"] for r in reviews} == {c.message for c in CASES}


def test_three_changes_build_exactly_the_incidents_from_before():
    for record in json.loads(BEFORE.read_text()):
        assert asdict(build(*record["faults"], seed=record["seed"])) == record["incident"]
    for fault in FAULTS_10:
        if fault not in FAULTS:
            with pytest.raises(ValueError, match="unknown fault"):
                build(fault)


@pytest.mark.parametrize("faults", [("history",), ("prompt", "amount_format", "backend_errors")])
def test_ten_changes_change_every_component(faults):
    incident = build(*faults, seed=3, changes=10)
    assert incident == build(*faults, seed=3, changes=10)
    assert incident.release.keys() == BASELINE_10.keys() == VERSIONS.keys()
    for change in incident.changes:
        component = change["component"]
        table = BROKEN_10 if component in faults else HARMLESS_10
        assert (change["old"], change["new"]) == (BASELINE_10[component], table[component][0])
    assert len(incident.changes) == 10
    assert incident.changes != build(*faults, seed=4, changes=10).changes  # order varies
