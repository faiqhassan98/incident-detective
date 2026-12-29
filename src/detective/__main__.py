"""Find why the support agent started failing. Try: python -m detective run --strategy split_half"""

import argparse
import os
import random
import sys

import httpx

from .baselines import STRATEGIES
from .engine import Report, run
from .patient import BadData, Patient
from .pool import EmptyPool, from_patient


def show(report: Report) -> None:
    print(f"result: {report.result}" + (f" ({report.reason})" if report.reason else ""))
    print(f"causes: {', '.join(report.causes) or 'none'}")
    for group in report.together:
        print(f"may only fail together, not a confirmed cause: {group}")
    print(f"replays: {report.replays_search} search, {report.replays_total} total")
    print(f"time: {report.seconds:.1f} s")
    print(f"repair: {report.repair}")
    for component, lines in report.changed_lines.items():
        print(f"changed lines of the confirmed component {component}:")
        print("\n".join(f"  {line[0]} {line[1:]}" for line in lines) or "  (none)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="detective", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("run", help="investigate the patient's current incident")
    command.add_argument("--strategy", required=True, choices=list(STRATEGIES))
    command.add_argument(
        "--patient", default=os.environ.get("PATIENT_URL", "http://localhost:8000")
    )
    command.add_argument("--seed", type=int, help="run seed; every replay seed comes from it")
    args = parser.parse_args(argv)
    seed = random.getrandbits(32) if args.seed is None else args.seed
    patient = Patient(args.patient)
    try:
        pool = from_patient(patient)
    except (EmptyPool, BadData, httpx.HTTPError) as error:
        print(f"cannot start: {error}", file=sys.stderr)
        return 2
    print(f"{args.strategy}, run seed {seed}, {len(pool.questions)} questions", end="")
    print(f", {len(pool.dropped)} messages dropped" if pool.dropped else "")
    report = run(patient, list(pool.questions), STRATEGIES[args.strategy], seed)
    show(report)
    return 1 if report.result == "inconclusive" else 0


if __name__ == "__main__":
    sys.exit(main())
