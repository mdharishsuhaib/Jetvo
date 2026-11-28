"""Side-effect probe that application services embed.

The probe answers one question for Jetvo: *did the protected operation actually run?*
It does not decide anything; your code still checks the flag. Jetvo only observes.

    from jetvo.probe import Probe
    probe = Probe("payment-api")

    def authorize_payment(...):
        probe.record("authorizePayment")   # call at the real side effect
        ...

    probe.report_flag("payments_v2", enabled=True, source="remote")
    app.include_router(probe.fastapi_router())   # exposes GET /jetvo/probe
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any


def now_ms() -> int:
    return int(time.time() * 1000)


class Probe:
    def __init__(self, service: str, max_events: int = 20000) -> None:
        self.service = service
        self._lock = threading.Lock()
        self._ops: dict[str, deque[int]] = {}
        self._counts: dict[str, int] = {}
        self._errors: dict[str, int] = {}
        self._flags: dict[str, dict[str, Any]] = {}
        self._max_events = max_events
        self.started_at = now_ms()

    # ---- recording -------------------------------------------------------
    def record(self, operation: str) -> None:
        """Call exactly where the side effect happens (payment authorised, email sent...)."""
        ts = now_ms()
        with self._lock:
            self._ops.setdefault(operation, deque(maxlen=self._max_events)).append(ts)
            self._counts[operation] = self._counts.get(operation, 0) + 1

    def record_error(self, operation: str) -> None:
        with self._lock:
            self._errors[operation] = self._errors.get(operation, 0) + 1

    def report_flag(self, flag: str, enabled: bool | None, source: str, detail: str = "") -> None:
        """What this service *believes* the flag is right now, and where that belief came from.

        source: "remote" | "local" | "fallback" | "stale" | "unknown"
        """
        with self._lock:
            prev = self._flags.get(flag)
            changed_at = now_ms() if not prev or prev["enabled"] != enabled else prev["changed_at"]
            self._flags[flag] = {
                "enabled": enabled,
                "source": source,
                "detail": detail,
                "observed_at": now_ms(),
                "changed_at": changed_at,
            }

    # ---- reading ---------------------------------------------------------
    def snapshot(self, since_ms: int | None = None) -> dict[str, Any]:
        with self._lock:
            ops = {}
            for name, events in self._ops.items():
                recent = [t for t in events if since_ms is None or t >= since_ms]
                ops[name] = {
                    "count": self._counts.get(name, 0),
                    "errors": self._errors.get(name, 0),
                    "last_at": events[-1] if events else None,
                    "events": recent[-2000:],
                }
            return {
                "service": self.service,
                "now": now_ms(),
                "started_at": self.started_at,
                "flags": dict(self._flags),
                "operations": ops,
            }

    def count(self, operation: str) -> int:
        """Cumulative number of times `operation` was recorded since this process started."""
        with self._lock:
            return self._counts.get(operation, 0)

    def fastapi_router(self, authorise=None):
        from fastapi import APIRouter, Header, HTTPException

        router = APIRouter()

        @router.get("/jetvo/probe")
        def probe(since: int | None = None, x_jetvo_token: str | None = Header(None)) -> dict[str, Any]:
            if authorise is not None and not authorise(x_jetvo_token):
                raise HTTPException(401, "bad Jetvo token")
            return self.snapshot(since)

        return router
