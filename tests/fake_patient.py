"""A small stand-in for the patient, for exact numbers: a rule decides which replays fail."""

import threading

import httpx

from lab.grading import Case

QUESTIONS = [Case("", f"question {i}", "deny") for i in range(8)]


def change(component: str, at: float, old: str = "", new: str = "") -> dict:
    old, new = old or f"{component}0", new or f"{component}1"
    return {"component": component, "old": old, "new": new, "note": "", "at": at}


class FakeHttp:
    """fails(message, seed, live) -> bool, where live holds the changes not reverted,
    and "backend" unless it was made healthy. hook(n) may answer replay n instead."""

    def __init__(self, components="abc", fails=None, changes=None, hook=None):
        self.changes = changes or [change(c, i) for i, c in enumerate(components)]
        self.fails = fails or (lambda message, seed, live: "a" in live)
        self.hook, self.down, self.replays = hook, "", []
        self.lock = threading.Lock()

    @staticmethod
    def respond(data=None, status=200, content=None) -> httpx.Response:
        request = httpx.Request("GET", "http://fake")
        return httpx.Response(status, json=data, content=content, request=request)

    def get(self, path: str, **_):
        if self.down:
            raise httpx.ConnectError(f"{self.down}, then {path}")
        if path == "/changes":
            return self.respond({"release": {}, "changes": self.changes})
        return self.respond({"content": path.rsplit("/", 1)[-1]})  # /versions/<c>/<version>

    def post(self, path: str, json: dict, **_):
        with self.lock:
            self.replays.append(json)
            n = len(self.replays)
        if self.down:
            raise httpx.ConnectError(self.down)
        answer = self.hook and self.hook(n)
        if answer:
            return answer
        live = {c["component"] for c in self.changes} | {"backend"}
        ok = not self.fails(json["message"], json["seed"], live - set(json["overrides"]))
        reply = {"answer": {"decision": "deny" if ok else "refund", "amount_eur": 0}, "steps": []}
        return self.respond(reply)
