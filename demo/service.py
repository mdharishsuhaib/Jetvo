"""One demo service, three roles (set ROLE). Every record is created by a real HTTP request and stored
in SQLite; nothing is generated on a timer and nothing is hard-coded.

payment-api          remote evaluation   POST /checkout  -> authorizePayment (guarded) or legacy path
                                         GET  /orders    -> listOrders (allowed)
refund-worker        local evaluation    POST /refunds   -> queues a refund
                                         worker          -> issueRefund (guarded), one per queued refund
                                         GET  /refunds   -> listRefunds (allowed)
background-processor local evaluation    POST /captures  -> queues a capture
                                         worker          -> capturePayment (guarded), one per queued capture
                                         GET  /captures  -> listCaptures (allowed)

All three protect the same Flagsmith kill switch: payments_v2. While it is OFF, queued work is held
(not dropped): it stays `queued` and is processed when the switch is turned back ON.

Requests sent by a Jetvo chaos drill carry an `X-Jetvo-Drill` header and are stored with
origin="drill", so test records are never mistaken for real ones. Requests sent by an automated
test job (CI) must carry `X-Jetvo-Origin: ci-fixture`; they are stored with origin="ci-fixture"
and counted separately, so a report can never present them as customer traffic.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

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


# ---- storage -----------------------------------------------------------------
DB_PATH = Path(os.environ.get("DATA_DIR", "data")) / f"{ROLE}.db"
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
_db = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
_db.row_factory = sqlite3.Row
_db.execute("PRAGMA journal_mode=WAL")
_lock = threading.Lock()
TABLE = {"payment-api": "orders", "refund-worker": "refunds", "background-processor": "captures"}[ROLE]
_db.execute(f"""CREATE TABLE IF NOT EXISTS {TABLE} (
    id TEXT PRIMARY KEY, order_id TEXT, amount_cents INTEGER NOT NULL, currency TEXT NOT NULL,
    status TEXT NOT NULL, provider TEXT, origin TEXT NOT NULL,
    created_at INTEGER NOT NULL, processed_at INTEGER, held_count INTEGER NOT NULL DEFAULT 0)""")


def now_ms() -> int:
    return int(time.time() * 1000)


def rows(limit: int) -> dict:
    with _lock:
        cur = _db.execute(f"SELECT * FROM {TABLE} ORDER BY created_at DESC LIMIT ?", (max(1, min(limit, 500)),))
        out = [dict(r) for r in cur.fetchall()]
        counts = dict(_db.execute(f"SELECT status, COUNT(*) FROM {TABLE} GROUP BY status").fetchall())
    return {"items": out, "counts": counts}


class Money(BaseModel):
    amount_cents: int = Field(gt=0, le=100_000_000)
    currency: str = Field(min_length=3, max_length=3, pattern="^[A-Z]{3}$")


class Linked(Money):
    order_id: str = Field(min_length=1, max_length=64)


def origin(drill: str | None, label: str | None = None) -> str:
    """Where a record came from. Automated test jobs MUST label their requests (X-Jetvo-Origin: ci-fixture)."""
    if label == "ci-fixture":
        probe.record("origin.ci-fixture")   # counted separately so reports never present it as customer traffic
        return "ci-fixture"
    return "drill" if drill else "api"


# ---- payment-api -------------------------------------------------------------
@app.post("/checkout")
def checkout(body: Money, x_jetvo_drill: str | None = Header(None), x_jetvo_origin: str | None = Header(None)) -> dict:
    if ROLE != "payment-api":
        raise HTTPException(404)
    oid = "ord_" + uuid.uuid4().hex[:12]
    allowed = guard.allows()
    provider = "payments_v2" if allowed else "legacy"
    with _lock:
        _db.execute(f"INSERT INTO {TABLE} (id, amount_cents, currency, status, provider, origin, created_at, processed_at) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (oid, body.amount_cents, body.currency, "authorized", provider, origin(x_jetvo_drill, x_jetvo_origin),
                     now_ms(), now_ms()))
    probe.record(GUARD_NAME if allowed else "authorizePaymentLegacy")
    if not allowed:
        probe.record(f"{GUARD_NAME}.blocked")   # a real request reached the guard and was turned away
    return {"id": oid, "provider": provider, "status": "authorized"}


@app.get("/orders")
def orders(limit: int = 50) -> dict:
    if ROLE != "payment-api":
        raise HTTPException(404)
    probe.record("listOrders")
    return rows(limit)


# ---- workers: queue endpoints ------------------------------------------------
def enqueue(body: Linked, drill: str | None, label: str | None = None) -> dict:
    jid = ("ref_" if ROLE == "refund-worker" else "cap_") + uuid.uuid4().hex[:12]
    with _lock:
        _db.execute(f"INSERT INTO {TABLE} (id, order_id, amount_cents, currency, status, origin, created_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (jid, body.order_id, body.amount_cents, body.currency, "queued", origin(drill, label), now_ms()))
    _wake.set()
    return {"id": jid, "status": "queued"}


@app.post("/refunds")
def request_refund(body: Linked, x_jetvo_drill: str | None = Header(None), x_jetvo_origin: str | None = Header(None)) -> dict:
    if ROLE != "refund-worker":
        raise HTTPException(404)
    return enqueue(body, x_jetvo_drill, x_jetvo_origin)


@app.get("/refunds")
def list_refunds(limit: int = 50) -> dict:
    if ROLE != "refund-worker":
        raise HTTPException(404)
    probe.record("listRefunds")
    return rows(limit)


@app.post("/captures")
def request_capture(body: Linked, x_jetvo_drill: str | None = Header(None), x_jetvo_origin: str | None = Header(None)) -> dict:
    if ROLE != "background-processor":
        raise HTTPException(404)
    return enqueue(body, x_jetvo_drill, x_jetvo_origin)


@app.get("/captures")
def list_captures(limit: int = 50) -> dict:
    if ROLE != "background-processor":
        raise HTTPException(404)
    probe.record("listCaptures")
    return rows(limit)


# ---- workers: processing loop ------------------------------------------------
_wake = threading.Event()
DONE = {"refund-worker": "issued", "background-processor": "captured"}.get(ROLE)


def worker() -> None:
    """Process real queued jobs, oldest first. Each job asks the guard; a denied job is held."""
    while True:
        with _lock:
            job = _db.execute(f"SELECT id FROM {TABLE} WHERE status='queued' ORDER BY created_at LIMIT 1").fetchone()
        if job is None:
            _wake.wait(1.0)
            _wake.clear()
            continue
        if guard.allows():
            with _lock:
                _db.execute(f"UPDATE {TABLE} SET status=?, provider='payments_v2', processed_at=? WHERE id=?",
                            (DONE, now_ms(), job["id"]))
            probe.record(GUARD_NAME)   # the real side effect happened
        else:
            with _lock:
                _db.execute(f"UPDATE {TABLE} SET held_count = held_count + 1 WHERE id=?", (job["id"],))
            probe.record(f"{GUARD_NAME}.blocked")   # a real queued job was held by the guard
            time.sleep(0.25)           # kill switch engaged: hold the queue, check again shortly


@app.on_event("startup")
def startup() -> None:
    if LOCAL:
        threading.Thread(target=worker, daemon=True).start()
    agent.start()


@app.get("/health")
def health() -> dict:
    with _lock:
        n = _db.execute(f"SELECT COUNT(*) FROM {TABLE}").fetchone()[0]
    return {"ok": True, "role": ROLE, "instance": agent.instance_id, "poll_seconds": POLL_SECONDS,
            "guarded": env_bool("USE_JETVO_GUARD"), "registered": agent.registered, "records": n, "db": str(DB_PATH)}
