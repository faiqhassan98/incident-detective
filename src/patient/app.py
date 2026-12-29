"""HTTP API of the support agent.

/chat and /feedback are live traffic. /replay runs an experiment with one or more
components swapped. The investigator may read /changes, /versions, /failures and /passes.
/lab/* is for the failure lab only and needs a token the investigator never gets.
"""

import hmac
import os
import random
import time
from collections import deque
from contextlib import asynccontextmanager
from typing import Literal

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from opentelemetry import metrics
from pydantic import BaseModel, ConfigDict, Field, create_model

from . import telemetry
from .agent import Agent, Answer, Run
from .components import VERSIONS, Release
from .model import Model, ModelUnavailable, load_model

meter = metrics.get_meter("patient")
requests = meter.create_counter("patient.requests")
evals = meter.create_counter("patient.eval.results")


class Chat(BaseModel):
    message: str = Field(max_length=2000)


# The only things an experiment may change: a version of each component, or a healthy backend.
Overrides = create_model(
    "Overrides",
    __config__=ConfigDict(extra="forbid"),
    backend=(Literal["healthy"] | None, None),
    **{component: (str | None, None) for component in VERSIONS},
)


class Replay(Chat):
    seed: int = 0
    overrides: Overrides = Overrides()


class Result(BaseModel):
    answer: Answer
    steps: list[dict]
    trace_id: str


class Expected(BaseModel):
    decision: str
    amount_eur: float = 0
    order_id: str | None = Field(default=None, max_length=64)


class Feedback(BaseModel):
    """A reviewed answer. Reviewers say what was right, never why it went wrong."""

    trace_id: str = Field(max_length=64)
    passed: bool
    message: str = Field(default="", max_length=2000)
    answer: Answer | None = None
    expected: Expected | None = None


class Change(BaseModel):
    component: str
    old: str
    new: str
    note: str
    at: float = Field(default_factory=time.time)


class Deployment(BaseModel):
    release: Release
    changes: list[Change] = []


def lab_only(x_lab_token: str = Header(default="")) -> None:
    expected = os.environ.get("LAB_TOKEN", "")
    if not expected or not hmac.compare_digest(x_lab_token, expected):
        raise HTTPException(403, "lab token required")


def create_app(model: Model | None = None, orders: httpx.AsyncClient | None = None) -> FastAPI:
    telemetry.setup("support-agent")
    client = orders or httpx.AsyncClient(
        base_url=os.environ.get("ORDERS_URL", "http://localhost:8001")
    )
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

        HTTPXClientInstrumentor.instrument_client(client)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        await client.aclose()

    app = FastAPI(title="Support agent (the patient)", lifespan=lifespan)
    llm = model or load_model()
    agent = Agent(llm, client, float(os.environ.get("TOOL_TIMEOUT", "0.5")))
    app.state.release = Release()
    app.state.changes = []
    app.state.failures = deque(maxlen=200)
    app.state.passes = deque(maxlen=200)

    @app.exception_handler(ModelUnavailable)
    async def model_unavailable(_, error: ModelUnavailable) -> JSONResponse:
        telemetry.log("error", "model unavailable", app.state.release, error=error)
        return JSONResponse({"detail": f"model unavailable: {error}"}, status_code=503)

    async def execute(message: str, run: Run) -> Result:
        answer, steps = await agent.answer(message, run)
        requests.add(1, {"decision": answer.decision, "run_kind": run.kind})
        return Result(answer=answer, steps=steps, trace_id=telemetry.trace_id())

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.post("/chat")
    async def chat(body: Chat) -> Result:
        run = Run(app.state.release, seed=random.getrandbits(32))
        return await execute(body.message, run)

    @app.post("/feedback", status_code=204)
    async def feedback(body: Feedback) -> None:
        evals.add(1, {"passed": str(body.passed).lower()})
        if not body.passed:
            telemetry.log(
                "warning",
                "answer failed evaluation",
                app.state.release,
                failed_trace_id=body.trace_id,
            )
            if body.message and body.expected:
                app.state.failures.append(body)
        elif body.message and body.expected:
            app.state.passes.append(body)

    @app.get("/failures")
    async def failures() -> list[Feedback]:
        """Recent wrong answers, newest first."""
        return list(reversed(app.state.failures))

    @app.get("/passes")
    async def passes() -> list[Feedback]:
        """Recent correct answers, newest first."""
        return list(reversed(app.state.passes))

    @app.get("/versions/{component}/{version}")
    async def version(component: str, version: str) -> dict:
        """What a version contains, so two versions can be compared line by line."""
        if version not in VERSIONS.get(component, {}):
            raise HTTPException(404, "unknown component or version")
        content = VERSIONS[component][version]
        return {"content": llm.name(content) if component == "model" else content}

    @app.get("/changes")
    async def changes() -> dict:
        return {"release": app.state.release, "changes": app.state.changes}

    @app.post("/replay")
    async def replay(body: Replay) -> Result:
        swaps = body.overrides.model_dump(exclude_none=True)
        backend = swaps.pop("backend", None)
        try:
            release = app.state.release.model_copy(update=swaps).check()
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        return await execute(body.message, Run(release, body.seed, replay=True, backend=backend))

    @app.put("/lab/release", dependencies=[Depends(lab_only)])
    async def deploy(body: Deployment) -> dict:
        try:
            app.state.release = body.release.check()
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        app.state.changes = body.changes
        app.state.failures.clear()
        app.state.passes.clear()
        for change in body.changes:
            telemetry.log(
                "info",
                "release changed",
                app.state.release,
                component=change.component,
                old=change.old,
                new=change.new,
                note=change.note,
            )
        return {"release": app.state.release}

    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        telemetry.instrument(app)
    return app
