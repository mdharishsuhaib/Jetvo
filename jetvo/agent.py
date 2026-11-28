"""Jetvo Guard SDK: protect execution points and let Jetvo verify them with dry-run probes.

    from jetvo.agent import JetvoAgent

    agent = JetvoAgent(service="payment-api", evaluator=SafeFlagsmith(client))
    authorize = agent.guard("authorizePayment", flag="payments_v2")

    if authorize.allows():          # the real decision, used by real traffic
        do_authorize()              # (call agent.probe.record("authorizePayment") at the side effect)

    app.include_router(agent.fastapi_router())   # /jetvo/probe, /jetvo/guards/dry-run, /jetvo/refresh
    agent.start()                                # registers with Jetvo + heartbeats

A dry-run probe calls exactly the same `Guard.decide()` that real traffic uses, but never invokes the
protected handler. That is what lets Jetvo actively ask "would you run this right now?" instead of
inferring safety from the absence of events.
"""

from __future__ import annotations

import hmac
import os
import socket
import threading
import time
import uuid
from typing import Any, Callable, Protocol

import httpx
from pydantic import BaseModel

from . import __version__
from .guard import Decision
from .probe import Probe, now_ms


class DryRunRequest(BaseModel):
    flag: str | None = None
    nonce: str


class Evaluator(Protocol):
    def decide(self, flag: str) -> Decision: ...


class Guard:
    def __init__(self, agent: "JetvoAgent", name: str, flag: str) -> None:
        self.agent, self.name, self.flag = agent, name, flag

    def decide(self) -> Decision:
        return self.agent.evaluator.decide(self.flag)

    def allows(self) -> bool:
        """Real decision for real traffic; also reported to the probe for observability."""
        d = self.decide()
        self.agent.probe.report_flag(self.flag, d.enabled, d.source, d.detail)
        return d.enabled

    def protect(self, fn: Callable[..., Any], otherwise: Callable[..., Any] | None = None) -> Callable[..., Any]:
        """Wrap a handler: runs (and is recorded) only if the guard allows it."""
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            if self.allows():
                self.agent.probe.record(self.name)
                return fn(*args, **kwargs)
            self.agent.probe.record(f"{self.name}.blocked")   # a real call reached the guard and was turned away
            if otherwise:
                return otherwise(*args, **kwargs)
            raise GuardBlocked(self.name)
        wrapper.__name__ = getattr(fn, "__name__", self.name)
        return wrapper


class GuardBlocked(RuntimeError):
    pass


class JetvoAgent:
    def __init__(
        self,
        service: str,
        evaluator: Evaluator,
        jetvo_url: str | None = None,
        self_url: str | None = None,
        token: str | None = None,
        resync: Callable[[], bool] | None = None,
        heartbeat_seconds: float = 5,
    ) -> None:
        self.service = service
        self.evaluator = evaluator
        self.instance_id = f"{service}-{socket.gethostname()}-{uuid.uuid4().hex[:6]}"
        self.jetvo_url = (jetvo_url or os.environ.get("JETVO_URL", "")).rstrip("/")
        self.self_url = self_url or os.environ.get("JETVO_SELF_URL", "")
        self.token = token if token is not None else os.environ.get("JETVO_TOKEN", "")
        self.resync_fn = resync
        self.heartbeat_seconds = heartbeat_seconds
        self.guards: dict[str, Guard] = {}
        self.probe = Probe(service)
        self.started_at = now_ms()
        self.registered = False
        self.probe_key: str | None = None

    def guard(self, name: str, flag: str) -> Guard:
        g = self.guards[name] = Guard(self, name, flag)
        return g

    # ---- dry-run ---------------------------------------------------------
    def dry_run(self, flag: str | None, nonce: str) -> dict[str, Any]:
        results = []
        for g in self.guards.values():
            if flag and g.flag != flag:
                continue
            t0 = time.perf_counter()
            d = g.decide()  # same code path as real traffic, handler NOT invoked
            results.append({
                "guard": g.name, "flag": g.flag,
                "decision": "allow" if d.enabled else "deny",
                "eval_ms": round((time.perf_counter() - t0) * 1000, 2),
                **d.as_dict(),
                # Cumulative counters of REAL requests since this process started. A probe never changes them.
                "traffic": {"executed": self.probe.count(g.name), "blocked": self.probe.count(f"{g.name}.blocked"),
                            "since": self.probe.started_at},
            })
        return {"instance_id": self.instance_id, "service": self.service, "nonce": nonce,
                "evaluated_at": now_ms(), "started_at": self.started_at, "guards": results}

    # ---- registration ----------------------------------------------------
    def registration(self) -> dict[str, Any]:
        return {"instance_id": self.instance_id, "service": self.service, "url": self.self_url,
                "guards": [{"name": g.name, "flag": g.flag} for g in self.guards.values()],
                "started_at": self.started_at, "sdk": {"name": "jetvo-python", "version": __version__}}

    def _headers(self) -> dict[str, str]:
        return {"X-Jetvo-Token": self.token} if self.token else {}

    def _heartbeat_loop(self) -> None:
        client = httpx.Client(timeout=3)
        while True:
            try:
                r = client.post(f"{self.jetvo_url}/api/registry", json=self.registration(), headers=self._headers())
                self.registered = r.status_code < 300
                if self.registered:
                    body = r.json()
                    self.probe_key = body.get("probe_key") or self.probe_key
                    self.heartbeat_seconds = max(1.0, body.get("heartbeat_ms", self.heartbeat_seconds * 1000) / 1000)
            except (httpx.HTTPError, ValueError):
                self.registered = False
            time.sleep(self.heartbeat_seconds)

    def start(self) -> None:
        if self.jetvo_url and self.self_url:
            threading.Thread(target=self._heartbeat_loop, daemon=True).start()

    # ---- HTTP surface ----------------------------------------------------
    def _authorised(self, token: str | None) -> bool:
        """Who may probe this instance: Jetvo, presenting the probe key it issued at registration, or (for the
        bundled demo) the shared JETVO_TOKEN. An application credential (jva_...) only authenticates the app to
        Jetvo, never Jetvo to the app. With no secret configured at all the surface is open (local dev only)."""
        accepted = [k for k in (self.probe_key, self.token if not self.token.startswith("jva_") else "") if k]
        if not accepted:
            return not self.token
        return bool(token) and any(hmac.compare_digest(token, k) for k in accepted)

    def fastapi_router(self):
        from fastapi import APIRouter, Header, HTTPException

        router = APIRouter()
        router.include_router(self.probe.fastapi_router(authorise=self._authorised))

        @router.post("/jetvo/guards/dry-run")
        def dry_run(body: DryRunRequest, x_jetvo_token: str | None = Header(None)) -> dict[str, Any]:
            if not self._authorised(x_jetvo_token):
                raise HTTPException(401, "bad Jetvo token")
            return self.dry_run(body.flag, body.nonce)

        @router.post("/jetvo/refresh")
        def refresh(x_jetvo_token: str | None = Header(None)) -> dict[str, Any]:
            if not self._authorised(x_jetvo_token):
                raise HTTPException(401, "bad Jetvo token")
            ok = self.resync_fn() if self.resync_fn else False
            return {"instance_id": self.instance_id, "resynced": ok, "at": now_ms()}

        return router
