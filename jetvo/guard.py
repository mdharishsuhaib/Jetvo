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
from dataclasses import asdict, dataclass
from typing import Literal

from flagsmith import Flagsmith

UnknownPolicy = Literal["block", "allow"]


@dataclass
class Decision:
    """One guard evaluation: what the guard would do, and how trustworthy its input was."""

    enabled: bool                 # True = the protected operation would be ALLOWED
    source: str                   # remote | local | fallback | stale
    detail: str = ""
    observed_flag: bool | None = None   # the flag value the guard actually read (None = could not read)
    config_age_ms: int | None = None    # age of the flag data used (None = unknown)

    def as_dict(self) -> dict:
        return asdict(self)


def config_age_ms(client: Flagsmith) -> int | None:
    """Age of the flag data a client would use right now."""
    if not client.enable_local_evaluation:
        return 0  # remote evaluation fetches on every call
    last_ok = getattr(client, "last_refresh_ok", None)
    return int((time.time() - last_ok) * 1000) if last_ok else None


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

    def resync(self) -> bool:
        """Force an immediate environment refresh (operator-triggered). Returns True on success."""
        if not self.enable_local_evaluation:
            return True
        with self._refresh_lock:
            before = self.last_refresh_ok
            self.update_environment()
            return self.last_refresh_ok is not None and self.last_refresh_ok != before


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

    def decide(self, flag: str) -> Decision:
        fallback = self.unknown_state == "allow"
        age = config_age_ms(self.client)
        try:
            if self.client.enable_local_evaluation:
                if self.max_staleness_seconds is not None:
                    if age is None or age > self.max_staleness_seconds * 1000:
                        shown = "never refreshed" if age is None else f"{age / 1000:.1f}s old"
                        return Decision(fallback, "stale", f"environment document {shown}", None, age)
                value = bool(self.client.get_environment_flags().is_feature_enabled(flag))
                return Decision(value, "local", "", value, age)
            value = bool(self.client.get_environment_flags().is_feature_enabled(flag))
            return Decision(value, "remote", "", value, 0)
        except Exception as exc:  # noqa: BLE001 - any failure means "state unknown"
            return Decision(fallback, "fallback", f"{type(exc).__name__}: {exc}"[:200], None, None)

    def evaluate(self, flag: str) -> tuple[bool, str, str]:
        """Returns (enabled, source, detail)."""
        d = self.decide(flag)
        return d.enabled, d.source, d.detail

    def is_enabled(self, flag: str) -> bool:
        return self.decide(flag).enabled
