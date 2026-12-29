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
FAULTS = [*BROKEN, *BACKEND]  # what 3 changes can plant

# Six more components, changed only with changes=10. log_format never breaks.
BASELINE_10 = BASELINE | {
    "message_filter": "f1",
    "search_window": "w4",
    "amount_format": "n1",
    "history": "h6",
    "step_limit": "s2",
    "log_format": "l1",
}
HARMLESS_10 = HARMLESS | {
    "message_filter": ("f2", "Normalise customer messages"),
    "search_window": ("w6", "Shorten policy search results"),
    "amount_format": ("n2", "Format refund amounts"),
    "history": ("h8", "Trim conversation history"),
    "step_limit": ("s3", "Adjust the step limit"),
    "log_format": ("l2", "Switch log format"),
}
BROKEN_10 = BROKEN | {
    "message_filter": ("f3", "Normalise customer messages"),
    "search_window": ("w5", "Shorten policy search results"),
    "amount_format": ("n3", "Format refund amounts"),
    "history": ("h7", "Trim conversation history"),
    "step_limit": ("s4", "Adjust the step limit"),
}
FAULTS_10 = [*BROKEN_10, *BACKEND]  # what 10 changes can plant


@dataclass
class Incident:
    causes: list[str]  # the components that must all be repaired
    condition: str
    release: dict
    changes: list[dict]


def build(*faults: str, seed: int = 0, changes: int = 3) -> Incident:
    """Plant one failure, or several in different components at once. With 3 changes only
    the first four components change, exactly as before; with 10, every component does."""
    causes = ["backend" if f in BACKEND else f for f in faults]
    if not faults or len(set(causes)) < len(causes):
        raise ValueError("choose one or more failures in different components")
    if changes == 10:
        return _build_10(faults, causes, seed)
    if changes != 3:
        raise ValueError("changes must be 3 or 10")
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


def _build_10(faults: tuple[str, ...], causes: list[str], seed: int) -> Incident:
    if unknown := set(faults) - set(FAULTS_10):
        raise ValueError(f"unknown fault: {', '.join(sorted(unknown))}")
    rng = random.Random(f"{'+'.join(faults)}:{seed}:10")
    release, changes = dict(BASELINE_10), []
    for component, old in BASELINE_10.items():
        new, note = (BROKEN_10 if component in faults else HARMLESS_10)[component]
        changes.append({"component": component, "old": old, "new": new, "note": note})
        release[component] = new
    rng.shuffle(changes)
    condition = next((BACKEND[f] for f in faults if f in BACKEND), "healthy")
    return Incident(causes, condition, release, changes)
