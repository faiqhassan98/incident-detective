"""The orders service the support agent depends on."""

import asyncio
import os
import random
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from patient import telemetry
from patient.app import lab_only

# id: (item, amount in euros, delivered days ago, final sale)
ORDERS = {
    "A1001": ("Headphones", 49.99, 5, False),
    "A1002": ("Desk lamp", 24.50, 12, False),
    "A1003": ("Backpack", 79.00, 18, False),
    "A1004": ("Keyboard", 119.95, 22, False),
    "A1005": ("Water bottle", 15.75, 27, False),
    "A1006": ("Monitor", 229.00, 29, False),
    "A1007": ("Running shoes", 89.90, 41, False),
    "A1008": ("Coffee grinder", 64.25, 55, False),
    "A1009": ("Rain jacket", 99.00, 73, False),
    "A1010": ("Toaster", 39.40, 45, False),
    "A1011": ("Phone case", 19.99, 60, False),
    "A1012": ("Blender", 74.80, 84, False),
    "A1013": ("Winter coat", 139.00, 8, True),
    "A1014": ("Sunglasses", 34.60, 11, True),
    "A1015": ("Board game", 29.30, 3, True),
}
Condition = Literal["healthy", "slow", "errors"]


class Refund(BaseModel):
    order_id: str
    amount_eur: float = Field(gt=0)


class SetCondition(BaseModel):
    condition: Condition


def create_app() -> FastAPI:
    telemetry.setup("orders")
    app = FastAPI(title="Orders service")
    app.state.condition = "healthy"
    app.state.refunds = {}  # by idempotency key
    delay = float(os.environ.get("SLOW_SECONDS", "1.0"))

    async def suffer(override: str | None) -> None:
        condition = override or app.state.condition
        if condition == "healthy" or random.random() > 0.9:
            return
        if condition == "slow":
            await asyncio.sleep(delay)
        elif condition == "errors":
            raise HTTPException(503, "database connection pool exhausted")

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.get("/orders/{order_id}")
    async def get_order(
        order_id: str,
        x_orders_api: str = Header(default="a1"),
        x_lab_condition: Condition | None = Header(default=None),
    ) -> dict:
        await suffer(x_lab_condition)
        if order_id not in ORDERS:
            raise HTTPException(404, "order not found")
        item, amount, days, final_sale = ORDERS[order_id]
        order = {
            "order_id": order_id,
            "item": item,
            "delivered_days_ago": days,
            "final_sale": final_sale,
        }
        if x_orders_api == "a3":
            order["total_cents"] = round(amount * 100)
        else:
            order["amount_eur"] = amount
        if x_orders_api != "a1":
            order["currency"] = "EUR"
        return order

    @app.post("/refunds")
    async def refund(
        body: Refund,
        x_idempotency_key: str = Header(),
        x_dry_run: str = Header(default="false"),
        x_lab_condition: Condition | None = Header(default=None),
    ) -> dict:
        await suffer(x_lab_condition)
        if x_dry_run != "true":
            body = app.state.refunds.setdefault(x_idempotency_key, body)
        return body.model_dump()

    @app.get("/lab/refunds", dependencies=[Depends(lab_only)])
    async def refunds() -> dict:
        return {"count": len(app.state.refunds)}

    @app.put("/lab/condition", dependencies=[Depends(lab_only)])
    async def set_condition(body: SetCondition) -> dict:
        app.state.condition = body.condition
        return {"condition": app.state.condition}

    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        telemetry.instrument(app)
    return app
