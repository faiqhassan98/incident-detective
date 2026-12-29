"""One test per problem found in review."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import lab.__main__ as cli
import patient.agent as agent_module
from lab.cases import CASES
from lab.grading import passed
from lab.replay import investigate
from patient.agent import Agent, Run
from patient.components import Release
from patient.model import FakeModel, ToolCall

DASHBOARD = Path(__file__).parents[1] / "grafana/dashboards/support-agent.json"


@pytest.fixture
def lab(services, monkeypatch, tmp_path):
    """Runs the lab command line against the in-process services."""
    patient, orders = services
    clients = {"http://patient": patient, "http://orders": orders}
    monkeypatch.setattr(cli.httpx, "Client", lambda base_url, **_: clients[base_url])
    monkeypatch.setattr(cli, "STATE", tmp_path)

    def run(*args: str) -> int:
        urls = ["--patient", "http://patient", "--orders", "http://orders"]
        monkeypatch.setattr("sys.argv", ["lab", *urls, *args])
        return cli.main()

    return run


class Recorder:
    """A patient that refunds every case correctly and remembers what was replayed."""

    def __init__(self):
        self.bodies = []

    def get(self, _):
        change = {"component": "prompt", "old": "p7", "new": "p9"}
        return httpx.Response(200, json={"changes": [change]})

    def post(self, url, json):
        self.bodies.append(json)
        answer = {"decision": "refund", "amount_eur": CASES[0].amount}
        step = {
            "tool": "issue_refund",
            "arguments": answer,
            "result": answer | {"order_id": CASES[0].id},
        }
        request = httpx.Request("POST", url)
        return httpx.Response(200, json={"answer": answer, "steps": [step]}, request=request)

    def seeds(self) -> dict[str, list[int]]:
        groups = {}
        for body in self.bodies:
            groups.setdefault(json.dumps(body["overrides"]), []).append(body["seed"])
        return {group: sorted(seeds) for group, seeds in groups.items()}


def test_harmless_changes_differ_between_injections(lab, services, tmp_path):
    patient, _ = services
    seen = set()
    for _ in range(12):
        lab("inject", "backend")
        changes = patient.get("/changes").json()["changes"]
        seen.add(frozenset(c["component"] for c in changes))
    assert len(seen) > 1


@pytest.mark.parametrize("fault", ["backend", "random"])
def test_saved_seed_repeats_the_incident(lab, services, tmp_path, fault):
    patient, _ = services

    def deployed():
        changes = patient.get("/changes").json()["changes"]
        return [(c["component"], c["new"]) for c in changes]

    lab("inject", fault)
    first, truth = deployed(), json.loads((tmp_path / "truth.json").read_text())
    for _ in range(5):
        lab("inject", fault, "--seed", str(truth["seed"]))
        assert deployed() == first
        assert json.loads((tmp_path / "truth.json").read_text()) == truth


def test_random_cannot_be_combined_with_a_fault(lab):
    with pytest.raises(SystemExit) as stop:
        lab("inject", "random", "backend")
    assert stop.value.code == 2


def test_each_investigation_uses_new_seeds():
    first, second = Recorder(), Recorder()
    for patient in (first, second):
        investigate(patient, CASES[:1], trials=10)
        groups = list(patient.seeds().values())
        assert len(groups) == 3
        assert all(group == groups[0] for group in groups)
        assert groups[0] == list(range(groups[0][0], groups[0][0] + 10))
    used = [{b["seed"] for b in p.bodies} for p in (first, second)]
    assert not used[0] & used[1]


def test_one_failed_case_still_gets_enough_runs():
    findings = investigate(Recorder(), CASES[:1])
    assert [f.runs for f in findings] == [60, 60]
    with pytest.raises(ValueError, match="no failed cases"):
        investigate(Recorder(), [])


@pytest.mark.parametrize(
    "query", ["refund policy", "return window", "can customers send products back", "damaged"]
)
def test_rebuilt_policy_index_returns_the_same_text(query):
    agent = Agent(FakeModel(), httpx.AsyncClient(), 1)
    call = ToolCall("c", "search_policy", {"query": query})
    old, new = [
        asyncio.run(agent._dispatch(call, Run(Release(policy_index=version), seed=0)))
        for version in ("k21", "k23")
    ]
    assert old == new


def test_a_repeated_refund_key_is_paid_once(services):
    _, orders = services
    body = {"order_id": "A1001", "amount_eur": 49.99}
    assert orders.post("/refunds", json=body).status_code == 422
    for key in ("one", "one", "two"):
        response = orders.post("/refunds", json=body, headers={"x-idempotency-key": key})
        assert response.json() == body
    assert orders.get("/lab/refunds", headers=cli.TOKEN).json() == {"count": 2}


def test_every_run_sends_its_own_refund_key():
    keys = []

    def server(request: httpx.Request) -> httpx.Response:
        keys.append(request.headers.get("x-idempotency-key"))
        return httpx.Response(200, json={})

    client = httpx.AsyncClient(transport=httpx.MockTransport(server), base_url="http://orders")
    agent = Agent(FakeModel(), client, 1)
    call = ToolCall("c", "issue_refund", {"order_id": "A1001", "amount_eur": 49.99})
    first, second = Run(Release(), seed=0), Run(Release(), seed=0)
    for run in (first, first, second):
        asyncio.run(agent._run_tool(call, run))
    assert keys == [f"{first.id}:A1001", f"{first.id}:A1001", f"{second.id}:A1001"]
    assert first.id != second.id


def test_a_timed_out_refund_is_reported_as_unconfirmed():
    def server(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/refunds":
            raise httpx.ReadTimeout("timeout", request=request)
        order = {"amount_eur": 49.99, "delivered_days_ago": 5, "final_sale": False}
        return httpx.Response(200, json=order)

    client = httpx.AsyncClient(transport=httpx.MockTransport(server), base_url="http://orders")
    agent = Agent(FakeModel(), client, 1)
    answer, steps = asyncio.run(agent.answer(CASES[0].message, Run(Release(), seed=0)))
    assert steps[-1]["result"] == {
        "error": "timeout",
        "note": "the refund may still have gone through",
    }
    assert answer.reason == "refund not confirmed"


def test_grader_reads_the_accepted_amount():
    step = {
        "tool": "issue_refund",
        "arguments": {"order_id": "A1001", "amount_eur": "49.99"},
        "result": {"order_id": "A1001", "amount_eur": 49.99},
    }
    answer = {"decision": "refund", "amount_eur": 49.99}
    assert passed(CASES[0], {"answer": answer, "steps": [step]})
    assert not passed(CASES[0], {"answer": answer, "steps": [step, step]})


def test_grader_rejects_a_refund_for_another_order():
    accepted = {"order_id": "A1002", "amount_eur": 49.99}
    step = {"tool": "issue_refund", "arguments": accepted, "result": accepted}
    answer = {"decision": "refund", "amount_eur": 49.99}
    assert not passed(CASES[0], {"answer": answer, "steps": [step]})


def test_chat_and_tool_spans_say_whether_they_are_replays(services, monkeypatch):
    patient, _ = services
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(agent_module, "tracer", provider.get_tracer("test"))
    for url, kind in (("/chat", "live"), ("/replay", "replay")):
        exporter.clear()
        patient.post(url, json={"message": CASES[0].message})
        spans = exporter.get_finished_spans()
        assert {s.name.split()[0] for s in spans} == {"invoke_agent", "chat", "execute_tool"}
        assert {s.attributes.get("patient.run_kind") for s in spans} == {kind}


def panels() -> dict[str, dict]:
    return {p["title"]: p for p in json.loads(DASHBOARD.read_text())["panels"]}


def test_every_dashboard_query_leaves_out_replays():
    for title, panel in panels().items():
        for target in panel["targets"]:
            query = target.get("expr") or target["query"]
            assert "run_kind" in query or "patient_eval_results" in query, title
    assert panels()["Traces with a failed tool"]["targets"][0]["query"] == (
        '{ span.gen_ai.operation.name = "execute_tool" '
        '&& span.patient.run_kind = "live" && status = error }'
    )


def test_reveal_forgets_a_failure_that_is_no_longer_active(lab, services, tmp_path, capsys):
    patient, orders = services
    lab("inject", "orders_api", "--seed", "7")
    capsys.readouterr()
    lab("reveal")
    shown = json.loads(capsys.readouterr().out)
    assert (shown["causes"], shown["seed"]) == (["orders_api"], 7)
    cli.deploy(patient, orders, None)  # what selftest does, which keeps truth.json
    lab("reveal")
    assert capsys.readouterr().out == "Nothing planted.\n"
    (tmp_path / "truth.json").unlink()
    lab("reveal")
    assert capsys.readouterr().out == "Nothing planted.\n"


def test_dashboard_colours_and_intervals():
    def colours(title):
        steps = panels()[title]["fieldConfig"]["defaults"]["thresholds"]["steps"]
        return [(s["color"], s["value"]) for s in steps]

    assert colours("Tool errors") == [("green", None), ("yellow", 0.05), ("red", 0.2)]
    for title in ("Tokens per answer", "Requests per second"):
        color = panels()[title]["fieldConfig"]["defaults"]["color"]
        assert color == {"mode": "fixed", "fixedColor": "blue"}
    for title, panel in panels().items():
        if panel["datasource"]["type"] == "prometheus":
            assert panel.get("interval") == "5s", title


def test_lab_inject_with_ten_changes(services, lab, capsys):
    patient, _ = services
    lab("inject", "step_limit", "--changes", "10", "--seed", "5")
    assert len(patient.get("/changes").json()["changes"]) == 10
    capsys.readouterr()
    lab("reveal")
    assert json.loads(capsys.readouterr().out)["causes"] == ["step_limit"]
    with pytest.raises(SystemExit) as stop:
        lab("inject", "step_limit")  # a new component needs --changes 10
    assert stop.value.code == 2
