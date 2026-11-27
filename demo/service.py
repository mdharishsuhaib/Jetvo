"""One demo service, three roles (set ROLE):

payment-api          remote evaluation   POST /checkout -> authorizePayment (guarded) / legacy path
                                         GET  /search   -> searchProducts (allowed)
refund-worker        local evaluation    background loop -> issueRefund (guarded)
                                         GET  /refunds  -> listRefunds (allowed)
background-processor local evaluation    background loop -> capturePayment (guarded)
                                         GET  /invoices -> listInvoices (allowed)

All three protect the same Flagsmith kill switch: payments_v2.
"""

from __future__ import annotations

import os
import threading
import time
import uuid

from fastapi import FastAPI, HTTPException

from demo.common import env_bool, make_evaluator
from jetvo.agent import JetvoAgent

ROLE = os.environ.get("ROLE", "payment-api")
FLAG = os.environ.get("FLAG", "payments_v2")
LOCAL = ROLE != "payment-api"
_poll = os.environ.get("POLL_SECONDS", "").strip()
POLL_SECONDS = float(_poll) if _poll else (2.0 if env_bool("USE_JETVO_GUARD") else float(os.environ.get("DEFAULT_POLL_SECONDS", "60")))

client, evaluator = make_evaluator(local=LOCAL, poll_seconds=POLL_SECONDS)
agent = JetvoAgent(service=ROLE, evaluator=evaluator, resync=client.resync)
probe = agent.probe

app = FastAPI(title=f"Jetvo demo: {ROLE}")
app.include_router(agent.fastapi_router())

GUARD_NAME = {"payment-api": "authorizePayment", "refund-worker": "issueRefund",
              "background-processor": "capturePayment"}[ROLE]
guard = agent.guard(GUARD_NAME, flag=FLAG)


def side_effect() -> None:
    probe.record(GUARD_NAME)  # the real side effect: money moves through payments v2


# ---- payment-api -------------------------------------------------------------
@app.post("/checkout")
def checkout() -> dict:
    if ROLE != "payment-api":
        raise HTTPException(404)
    order = uuid.uuid4().hex[:8]
    if guard.allows():
        side_effect()
        return {"order": order, "provider": "payments_v2"}
    probe.record("authorizePaymentLegacy")
    return {"order": order, "provider": "legacy"}


@app.get("/search")
def search() -> dict:
    probe.record("searchProducts")
    return {"results": ["running shoes", "trail shoes"]}


# ---- workers -----------------------------------------------------------------
def worker() -> None:
    while True:
        if guard.allows():
            side_effect()
        time.sleep(0.25)


@app.get("/refunds")
def refunds() -> dict:
    probe.record("listRefunds")
    return {"refunds": []}


@app.get("/invoices")
def invoices() -> dict:
    probe.record("listInvoices")
    return {"invoices": [{"id": "inv_1", "amount": 42}]}


@app.on_event("startup")
def startup() -> None:
    if LOCAL:
        threading.Thread(target=worker, daemon=True).start()
    agent.start()


@app.get("/health")
def health() -> dict:
    return {"ok": True, "role": ROLE, "instance": agent.instance_id, "poll_seconds": POLL_SECONDS,
            "guarded": env_bool("USE_JETVO_GUARD"), "registered": agent.registered}
