"""Demo billing worker. Local evaluation: keeps the environment document in memory and polls.

A background worker captures payments every 250 ms:
    payments_v2 ON : capturePayment (v2 capture)      [protected]
    payments_v2 OFF: capture is paused
GET /invoices -> listInvoices                          [allowed, must keep working]
"""

from __future__ import annotations

import os
import threading
import time

from fastapi import FastAPI

from demo.common import env_bool, make_flags
from jetvo.probe import Probe

SERVICE = os.environ.get("SERVICE_NAME", "billing")
FLAG = "payments_v2"
_poll = os.environ.get("POLL_SECONDS", "").strip()
POLL_SECONDS = float(_poll) if _poll else (2.0 if env_bool("USE_JETVO_GUARD") else 60.0)

app = FastAPI(title="Jetvo demo: billing")
probe = Probe(SERVICE)
app.include_router(probe.fastapi_router())
flags = make_flags(local=os.environ.get("EVAL_MODE", "local") == "local", poll_seconds=POLL_SECONDS)


def capture_payment() -> None:
    probe.record("capturePayment")  # the real side effect


def worker() -> None:
    while True:
        enabled, source, detail = flags.evaluate(FLAG)
        probe.report_flag(FLAG, enabled, source, detail)
        if enabled:
            capture_payment()
        time.sleep(0.25)


@app.on_event("startup")
def start_worker() -> None:
    threading.Thread(target=worker, daemon=True).start()


@app.get("/invoices")
def invoices() -> dict:
    probe.record("listInvoices")
    return {"invoices": [{"id": "inv_1", "amount": 42}]}


@app.get("/health")
def health() -> dict:
    return {"ok": True, "service": SERVICE, "poll_seconds": POLL_SECONDS}
