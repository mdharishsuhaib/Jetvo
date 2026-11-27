"""Fail-safe flag evaluation for kill switches.

The usual (unsafe) pattern keeps the risky path ON when Flagsmith is unreachable:

    try:
        on = flagsmith.get_environment_flags().is_feature_enabled("payments_v2")
    except Exception:
        on = True        # "don't break checkout"  -> kill switch silently ignored

`SafeFlagsmith` implements the policy Jetvo verifies:

* unknown_state="block": if the flag state cannot be confirmed, the protected path is OFF.
* max_staleness_seconds: in local-evaluation mode, an environment document older than
  this is treated as unknown (the control plane may have flipped the switch already).
"""

from __future__ import annotations

import threading
import time
from typing import Literal

from flagsmith import Flagsmith

UnknownPolicy = Literal["block", "allow"]


class TrackedFlagsmith(Flagsmith):
    """Flagsmith client that remembers when it last fetched a fresh environment document."""

    def __init__(self, *args, **kwargs) -> None:
        self.last_refresh_ok: float | None = None
        self.last_refresh_attempt: float | None = None
        self._refresh_lock = threading.Lock()
        super().__init__(*args, **kwargs)

    def update_environment(self) -> None:  # called by the SDK polling thread
        before = getattr(self, "_local_evaluation", None)
        self.last_refresh_attempt = time.time()
        super().update_environment()
        after = getattr(self, "_local_evaluation", None)
        if after is not None and after is not before:
            self.last_refresh_ok = time.time()


class SafeFlagsmith:
    def __init__(
        self,
        client: Flagsmith,
        unknown_state: UnknownPolicy = "block",
        max_staleness_seconds: float | None = None,
    ) -> None:
        self.client = client
        self.unknown_state = unknown_state
        self.max_staleness_seconds = max_staleness_seconds

    def evaluate(self, flag: str) -> tuple[bool, str, str]:
        """Returns (enabled, source, detail)."""
        fallback = self.unknown_state == "allow"
        try:
            if self.client.enable_local_evaluation:
                last_ok = getattr(self.client, "last_refresh_ok", None)
                if self.max_staleness_seconds is not None:
                    age = time.time() - last_ok if last_ok else float("inf")
                    if age > self.max_staleness_seconds:
                        return fallback, "stale", f"environment document is {age:.1f}s old"
                flags = self.client.get_environment_flags()
                return bool(flags.is_feature_enabled(flag)), "local", ""
            flags = self.client.get_environment_flags()
            return bool(flags.is_feature_enabled(flag)), "remote", ""
        except Exception as exc:  # noqa: BLE001 - any failure means "state unknown"
            return fallback, "fallback", f"{type(exc).__name__}: {exc}"[:200]

    def is_enabled(self, flag: str) -> bool:
        return self.evaluate(flag)[0]
