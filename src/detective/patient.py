"""The detective's only HTTP client.

It reads /changes, /versions, /failures and /passes and sends POST /replay, nothing else.
Names from the server are untrusted and are checked before they become part of a URL.
Every replay that is sent is counted per experiment, so it can be classified later.
"""

import re
import threading
from collections import Counter

import httpx

NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
KINDS = ("reference", "current_check", "screen", "confirm", "repair_check")
CLASSES = ("fixed", "search")


class BadData(ValueError):
    """The server sent something unusable: an unsafe name, invalid JSON or a missing field.
    Only this ends a run as inconclusive; any other ValueError is our own bug."""


def checked(name: object) -> str:
    """A component or version name that is safe inside a URL path."""
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise BadData(f"unsafe name from the server: {name!r}")
    return name


def field(data, key: str):
    try:
        return data[key]
    except (KeyError, IndexError, TypeError):
        raise BadData(f"missing field {key!r} in data from the server") from None


def _json(response: httpx.Response):
    try:
        return response.json()
    except ValueError:
        raise BadData(f"invalid JSON from the server: {response.text[:80]!r}") from None


class Patient:
    def __init__(self, base_url: str = "", *, http: httpx.Client | None = None, timeout=180):
        self._http = http or httpx.Client(base_url=base_url, timeout=timeout)
        self._lock = threading.Lock()
        self._sent: Counter[str] = Counter()  # experiment id -> replays sent
        self._kinds: dict[str, str] = {}  # experiment id -> kind
        self._classes: dict[str, str] = {}  # experiment id -> fixed or search

    def _get(self, path: str):
        response = self._http.get(path, follow_redirects=False)
        response.raise_for_status()  # also for redirects, which are never followed
        return _json(response)

    def changes(self) -> dict:
        """The change list; every change has safe names and a time."""
        data = self._get("/changes")
        if not isinstance(field(data, "changes"), list):
            raise BadData("the change list is not a list")
        for change in data["changes"]:
            for key in ("component", "old", "new"):
                checked(field(change, key))
            if not isinstance(field(change, "at"), int | float):
                raise BadData(f"change time is not a number: {change['at']!r}")
        return data

    def version(self, component: str, version: str):
        return field(self._get(f"/versions/{checked(component)}/{checked(version)}"), "content")

    def failures(self) -> list[dict]:
        return self._get("/failures")

    def passes(self) -> list[dict]:
        return self._get("/passes")

    def replay(
        self, experiment: str, kind: str, message: str, seed: int, overrides: dict[str, str]
    ) -> dict | None:
        """One replay. None means the model API gave no answer, never a wrong answer."""
        if kind not in KINDS:
            raise ValueError(f"unknown kind: {kind}")
        swaps = {checked(name): checked(version) for name, version in overrides.items()}
        with self._lock:
            if experiment in self._classes:
                raise ValueError(f"{experiment} is already classified; its class is final")
            if self._kinds.setdefault(experiment, kind) != kind:
                raise ValueError(f"{experiment} is a {self._kinds[experiment]} experiment")
            self._sent[experiment] += 1  # counted before sending: errors count too
        body = {"message": message, "seed": seed, "overrides": swaps}
        response = self._http.post("/replay", json=body, follow_redirects=False)
        if response.status_code == 503:
            return None
        response.raise_for_status()
        return _json(response)

    def classify(self, experiment: str, label: str) -> None:
        """Mark an experiment's replays as fixed or search, once its result is known."""
        if label not in CLASSES:
            raise ValueError(f"unknown class: {label}")
        with self._lock:
            if experiment not in self._kinds:
                raise KeyError(f"no replays were sent for {experiment}")
            if self._classes.setdefault(experiment, label) != label:
                raise ValueError(f"{experiment} is already {self._classes[experiment]}")

    def counts(self) -> dict[str, int]:
        """Replays sent so far. Fixed, search and unclassified always add up to the total."""
        with self._lock:
            counts = {"fixed": 0, "search": 0, "unclassified": 0}
            for experiment, sent in self._sent.items():
                counts[self._classes.get(experiment, "unclassified")] += sent
            counts["total"] = sum(self._sent.values())
        return counts

    def experiments(self) -> dict[str, tuple[str, int, str]]:
        """Per experiment id: its kind, the replays sent, and its class."""
        with self._lock:
            return {
                experiment: (kind, self._sent[experiment], self._classes.get(experiment, ""))
                for experiment, kind in self._kinds.items()
            }
