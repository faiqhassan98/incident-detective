"""Planted failures. Each one is hidden among harmless changes.

The investigator can read the change list, so the bad change must not stand out.
The true cause stays in the lab and is never sent to a service or into telemetry.
"""

import random
from dataclasses import dataclass

BASELINE = {"prompt": "p7", "model": "m3", "policy_index": "k21", "orders_api": "a1"}

HARMLESS = {
    "prompt": ("p9", "Adjust wording of the system prompt"),
    "model": ("m4", "Move to the next model snapshot"),
    "policy_index": ("k23", "Rebuild the policy index"),
    "orders_api": ("a2", "Move to the next orders API version"),
}
BROKEN = {
    "prompt": ("p8", "Adjust wording of the system prompt"),
    "model": ("m5", "Move to the next model snapshot"),
    "policy_index": ("k22", "Rebuild the policy index"),
    "orders_api": ("a3", "Move to the next orders API version"),
}
BACKEND = {"backend": "slow", "backend_errors": "errors"}
FAULTS = [*BROKEN, *BACKEND]


@dataclass
class Incident:
    causes: list[str]  # the components that must all be repaired
    condition: str
    release: dict
    changes: list[dict]


def build(*faults: str, seed: int = 0) -> Incident:
    """Plant one failure, or several in different components at once."""
    causes = ["backend" if f in BACKEND else f for f in faults]
    if not faults or len(set(causes)) < len(causes):
        raise ValueError("choose one or more failures in different components")
    rng = random.Random(f"{'+'.join(faults)}:{seed}")
    release, changes, condition = dict(BASELINE), [], "healthy"

    def change(component: str, version: str, note: str) -> None:
        changes.append(
            {"component": component, "old": BASELINE[component], "new": version, "note": note}
        )
        release[component] = version

    for fault in faults:
        if fault in BACKEND:
            condition = BACKEND[fault]
        elif fault in BROKEN:
            change(fault, *BROKEN[fault])
        else:
            raise ValueError(f"unknown fault: {fault}")
    others = [c for c in HARMLESS if c not in faults]
    for component in rng.sample(others, max(0, 3 - len(changes))):
        change(component, *HARMLESS[component])
    rng.shuffle(changes)
    return Incident(causes, condition, release, changes)
