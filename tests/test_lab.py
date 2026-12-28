import json

import httpx
import pytest

from lab.__main__ import TOKEN, ask, deploy
from lab.cases import CASES
from lab.faults import BASELINE, BROKEN, FAULTS, HARMLESS, build
from lab.grading import passed
from lab.replay import compare, investigate
from patient.components import ORDERS_APIS


def failing(patient):
    return [c for c in CASES if ask(patient, c) is False]


def test_healthy_agent_is_mostly_right(services):
    patient, orders = services
    deploy(patient, orders, None)
    results = [ask(patient, c) for c in CASES for _ in range(10)]
    assert sum(results) / len(results) > 0.85


def test_harmless_changes_are_harmless(services):
    patient, _ = services
    swaps = {component: version for component, (version, _) in HARMLESS.items()}
    for case in CASES:
        for seed in range(3):
            body = {"message": case.message, "seed": seed}
            before = patient.post("/replay", json=body).json()
            after = patient.post("/replay", json=body | {"overrides": swaps}).json()
            assert passed(case, before) == passed(case, after)


@pytest.mark.parametrize("fault", FAULTS)
def test_replay_blames_only_the_planted_cause(services, fault):
    patient, orders = services
    incident = build(fault)
    deploy(patient, orders, incident)
    failed = failing(patient)
    assert len(failed) >= 3
    findings = investigate(patient, failed, workers=4)
    assert [f.component for f in findings if f.verdict == "confirmed"] == incident.causes


def test_healthy_system_blames_nothing(services):
    """Harmless changes only. The replayed cases did not fail for any planted reason."""
    patient, orders = services
    incident = build("backend")
    incident.condition = "healthy"
    deploy(patient, orders, incident)
    findings = investigate(patient, CASES[:6], workers=4)
    assert all(f.verdict != "confirmed" for f in findings)


def test_two_causes_at_once_are_not_forced_into_one(services):
    """Known limit: undoing one change cannot fix a case that two changes break."""
    patient, orders = services
    incident = build("orders_api", "backend_errors")
    assert incident.causes == ["orders_api", "backend"]
    deploy(patient, orders, incident)
    findings = investigate(patient, CASES[:6], workers=4)
    assert all(f.verdict != "confirmed" for f in findings)


def test_change_list_does_not_reveal_the_cause(services):
    patient, orders = services
    for component, (_, note) in BROKEN.items():
        assert note == HARMLESS[component][1]
    for fault in FAULTS:
        incident = build(fault)
        deploy(patient, orders, incident)
        assert len(incident.changes) == 3
        visible = json.dumps(patient.get("/changes").json()).lower()
        for word in ("fault", "cause", "broken", "harmless", "condition"):
            assert word not in visible


def test_replays_never_create_refunds(services):
    patient, orders = services
    deploy(patient, orders, None)
    result = patient.post("/replay", json={"message": CASES[0].message, "seed": 1}).json()
    assert result["answer"]["decision"] == "refund"
    assert orders.get("/lab/refunds", headers=TOKEN).json() == {"count": 0}
    while not ask(patient, CASES[0]):
        pass
    assert orders.get("/lab/refunds", headers=TOKEN).json() == {"count": 1}


def test_replay_accepts_only_known_versions(services):
    patient, _ = services
    for overrides in ({"prompt": "say yes"}, {"shell": "ls"}, {"backend": "slow"}):
        body = {"message": "Order A1001", "overrides": overrides}
        assert patient.post("/replay", json=body).status_code == 422


def test_lab_endpoints_need_the_token(services):
    patient, orders = services
    assert patient.put("/lab/release", json={"release": BASELINE}).status_code == 403
    assert orders.put("/lab/condition", json={"condition": "slow"}).status_code == 403


def test_small_samples_are_not_enough():
    """3 of 3 against 0 of 3 looks perfect but does not pass."""
    small = compare([False] * 3, {"prompt": [True] * 3, "model": [False] * 3})
    assert small[0].verdict == "not supported"
    larger = compare([False] * 8, {"prompt": [True] * 8, "model": [False] * 8})
    assert larger[0].component == "prompt"
    assert larger[0].verdict == "confirmed"


def test_investigator_can_read_what_it_needs(services):
    patient, orders = services
    deploy(patient, orders, build("orders_api"))
    for _ in range(20):  # the fake model slips now and then, so one answer is not enough
        ask(patient, CASES[0])
    failures = patient.get("/failures").json()
    assert all(f["message"] == CASES[0].message for f in failures)
    expected = {"decision": "refund", "amount_eur": 49.99, "order_id": "A1001"}
    assert all(f["expected"] == expected for f in failures)
    assert 4999 in [f["answer"]["amount_eur"] for f in failures]
    for change in patient.get("/changes").json()["changes"]:
        for version in (change["old"], change["new"]):
            url = f"/versions/{change['component']}/{version}"
            assert patient.get(url).json()["content"]
    assert patient.get("/versions/prompt/nope").status_code == 404


def test_api_documentation_matches_the_service(services):
    _, orders = services
    for version, fields in ORDERS_APIS.items():
        order = orders.get("/orders/A1001", headers={"x-orders-api": version}).json()
        assert set(order) == set(fields)


def test_lost_model_calls_are_not_counted_as_failures():
    class Patient:
        def __init__(self, lost: int):
            self.lost = lost

        def get(self, _):
            return httpx.Response(200, json={"changes": []})

        def post(self, url, json):
            request = httpx.Request("POST", url)
            if json["seed"] < self.lost:
                return httpx.Response(503, request=request)
            answer = {"decision": "refund", "amount_eur": CASES[0].amount}
            step = {
                "tool": "issue_refund",
                "arguments": answer,
                "result": answer | {"order_id": CASES[0].id},
            }
            return httpx.Response(200, json={"answer": answer, "steps": [step]}, request=request)

    finding = investigate(Patient(lost=1), CASES[:1], trials=10, seed=0)[0]
    assert (finding.runs, finding.control) == (9, 1.0)
    with pytest.raises(RuntimeError, match="too often"):
        investigate(Patient(lost=5), CASES[:1], trials=10, seed=0)
