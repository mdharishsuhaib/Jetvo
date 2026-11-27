"""Demo checkout API. Remote evaluation: asks Flagsmith on every request.

POST /checkout  -> payments_v2 ON : authorizePayment (new risky provider)   [protected]
                -> payments_v2 OFF: authorizePaymentLegacy (old safe path)
GET  /search    -> searchProducts                                           [allowed, must keep working]
"""

from __future__ import annotations

import os
import uuid

from fastapi import FastAPI

from demo.common import make_flags
from jetvo.probe import Probe

SERVICE = os.environ.get("SERVICE_NAME", "checkout")
FLAG = "payments_v2"

app = FastAPI(title="Jetvo demo: checkout")
probe = Probe(SERVICE)
app.include_router(probe.fastapi_router())
flags = make_flags(local=os.environ.get("EVAL_MODE", "remote") == "local", poll_seconds=60)


def authorize_payment(order_id: str) -> dict:
    probe.record("authorizePayment")  # the real side effect: money moves through the v2 provider
    return {"order": order_id, "provider": "payments_v2", "status": "authorized"}


def authorize_payment_legacy(order_id: str) -> dict:
    probe.record("authorizePaymentLegacy")
    return {"order": order_id, "provider": "legacy", "status": "authorized"}


@app.post("/checkout")
def checkout() -> dict:
    order_id = uuid.uuid4().hex[:8]
    enabled, source, detail = flags.evaluate(FLAG)
    probe.report_flag(FLAG, enabled, source, detail)
    return authorize_payment(order_id) if enabled else authorize_payment_legacy(order_id)


@app.get("/search")
def search(q: str = "") -> dict:
    probe.record("searchProducts")
    return {"q": q, "results": ["running shoes", "trail shoes"]}


@app.get("/health")
def health() -> dict:
    return {"ok": True, "service": SERVICE}
