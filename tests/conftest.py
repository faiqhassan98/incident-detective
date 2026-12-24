import httpx
import pytest
from fastapi.testclient import TestClient

from lab.__main__ import TOKEN
from orders.app import create_app as create_orders
from patient.app import create_app as create_patient
from patient.model import FakeModel


class Orders(httpx.ASGITransport):
    """Applies the client timeout, which the in-process transport ignores."""

    async def handle_async_request(self, request):
        import asyncio

        try:
            async with asyncio.timeout(request.extensions["timeout"]["read"]):
                return await super().handle_async_request(request)
        except TimeoutError as error:
            raise httpx.ReadTimeout("timeout", request=request) from error


@pytest.fixture
def services(monkeypatch):
    monkeypatch.setenv("LAB_TOKEN", TOKEN["x-lab-token"])
    monkeypatch.setenv("TOOL_TIMEOUT", "0.15")
    monkeypatch.setenv("SLOW_SECONDS", "5")
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    orders_app = create_orders()
    client = httpx.AsyncClient(transport=Orders(app=orders_app), base_url="http://orders")
    with (
        TestClient(create_patient(FakeModel(), client)) as patient,
        TestClient(orders_app) as orders,
    ):
        yield patient, orders
