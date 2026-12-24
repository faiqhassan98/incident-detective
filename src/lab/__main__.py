"""Failure lab. Try: python -m lab selftest"""

import argparse
import json
import os
import random
import sys
import time
from pathlib import Path

import httpx

from .cases import CASES, Case, passed
from .faults import BASELINE, FAULTS, Incident, build
from .replay import investigate

STATE = Path(os.environ.get("LAB_STATE", ".lab"))
TOKEN = {"x-lab-token": os.environ.get("LAB_TOKEN", "local-lab-token")}


def deploy(patient, orders, incident: Incident | None) -> None:
    release = incident.release if incident else BASELINE
    changes = incident.changes if incident else []
    condition = incident.condition if incident else "healthy"
    body = {"release": release, "changes": changes}
    patient.put("/lab/release", json=body, headers=TOKEN).raise_for_status()
    orders.put("/lab/condition", json={"condition": condition}, headers=TOKEN).raise_for_status()


def ask(patient, case: Case) -> bool | None:
    """True or False for a graded answer, None if the model API was unavailable."""
    response = patient.post("/chat", json={"message": case.message})
    if response.status_code == 503:
        return None
    response.raise_for_status()
    result = response.json()
    ok = passed(case, result)
    review = {
        "trace_id": result["trace_id"],
        "passed": ok,
        "message": case.message,
        "answer": result["answer"],
        "expected": {"decision": case.decision, "amount_eur": case.amount},
    }
    patient.post("/feedback", json=review).raise_for_status()
    return ok


def show(findings) -> None:
    print(f"{'undone change':<16}{'before':>8}{'after':>8}{'runs':>6}{'p':>10}  verdict")
    for f in findings:
        print(
            f"{f.component:<16}{f.control:>8.0%}{f.repaired:>8.0%}{f.runs:>6}"
            f"{f.p_value:>10.2g}  {f.verdict}"
        )


def selftest(patient, orders) -> bool:
    """Check the lab itself: every planted cause is found and no harmless change is blamed."""
    right = 0
    for fault in FAULTS:
        incident = build(fault)
        deploy(patient, orders, incident)
        failed = [c for c in CASES if ask(patient, c) is False]
        findings = investigate(patient, failed)
        blamed = [f.component for f in findings if f.verdict == "confirmed"]
        ok = blamed == incident.causes
        right += ok
        print(f"\n{fault}: {len(failed)}/{len(CASES)} cases failed, {'OK' if ok else 'WRONG'}")
        show(findings)
    deploy(patient, orders, None)
    print(f"\n{right}/{len(FAULTS)} planted failures traced to the right cause")
    return right == len(FAULTS)


def main() -> int:
    parser = argparse.ArgumentParser(prog="lab", description=__doc__)
    parser.add_argument("--patient", default=os.environ.get("PATIENT_URL", "http://localhost:8000"))
    parser.add_argument("--orders", default=os.environ.get("ORDERS_URL", "http://localhost:8001"))
    commands = parser.add_subparsers(dest="command", required=True)
    inject = commands.add_parser("inject", help="plant a failure")
    inject.add_argument("fault", nargs="+", choices=[*FAULTS, "random"], help="one or more")
    inject.add_argument("--seed", type=int, default=0)
    traffic = commands.add_parser("traffic", help="send graded customer requests")
    traffic.add_argument("--seconds", type=float, default=120)
    traffic.add_argument("--rate", type=float, default=3, help="requests per second")
    replay = commands.add_parser("replay", help="undo each change in turn and compare")
    replay.add_argument("--trials", type=int, default=4)
    commands.add_parser("reset", help="return to the healthy release")
    commands.add_parser("reveal", help="show the planted cause")
    commands.add_parser("selftest", help="check all planted failures")
    args = parser.parse_args()
    patient = httpx.Client(base_url=args.patient, timeout=180)
    orders = httpx.Client(base_url=args.orders, timeout=10)
    truth = STATE / "truth.json"

    if args.command == "inject":
        faults = [random.choice(FAULTS)] if "random" in args.fault else args.fault
        incident = build(*faults, seed=args.seed)
        deploy(patient, orders, incident)
        STATE.mkdir(exist_ok=True)
        truth.write_text(json.dumps({"faults": faults, "causes": incident.causes}))
        print("Failure planted. Run 'traffic' to see it in Grafana, 'reveal' to see the cause.")
    elif args.command == "traffic":
        sent = good = lost = 0
        end = time.monotonic() + args.seconds
        while time.monotonic() < end:
            started = time.monotonic()
            ok = ask(patient, random.choice(CASES))
            sent += ok is not None
            good += ok is True
            lost += ok is None
            time.sleep(max(0, 1 / args.rate - (time.monotonic() - started)))
        print(f"{sent} answers, {good / max(sent, 1):.0%} correct")
        if lost:
            print(f"{lost} requests got no answer because the model API was unavailable")
    elif args.command == "replay":
        failed = [c for c in CASES if ask(patient, c) is False]
        if not failed:
            print("No failed cases, nothing to replay.")
            return 0
        print(f"{len(failed)} of {len(CASES)} cases failed. Replaying them:")
        show(investigate(patient, failed, args.trials))
    elif args.command == "reset":
        deploy(patient, orders, None)
        truth.unlink(missing_ok=True)
        print("Back to the healthy release.")
    elif args.command == "reveal":
        print(truth.read_text() if truth.exists() else "Nothing planted.")
    elif args.command == "selftest":
        return 0 if selftest(patient, orders) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
