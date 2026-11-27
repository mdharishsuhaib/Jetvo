"""Shared wiring for the demo services."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from urllib3 import Retry

from jetvo.guard import Decision, SafeFlagsmith, TrackedFlagsmith, config_age_ms


def env_bool(name: str, default: bool = False) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def load_keys() -> dict:
    path = Path(os.environ.get("STATE_FILE", "/state/flagsmith.json"))
    for _ in range(60):
        if path.exists():
            return json.loads(path.read_text())
        time.sleep(1)
    raise RuntimeError(f"state file {path} not found; did `jetvo bootstrap` run?")


def make_client(local: bool, poll_seconds: float) -> TrackedFlagsmith:
    keys = load_keys()
    api_url = os.environ.get("FLAGSMITH_API_URL", "http://localhost:8000/api/v1/")
    return TrackedFlagsmith(
        environment_key=keys["server_key"] if local else keys["environment_key"],
        api_url=api_url,
        enable_local_evaluation=local,
        environment_refresh_interval_seconds=poll_seconds,
        request_timeout_seconds=2,
        retries=Retry(total=1, backoff_factor=0.1),
    )


class BuggyFlags:
    """What a lot of real code does: 'if Flagsmith is down, keep the feature on so we don't break checkout'."""

    def __init__(self, client: TrackedFlagsmith) -> None:
        self.client = client

    def decide(self, flag: str) -> Decision:
        source = "local" if self.client.enable_local_evaluation else "remote"
        try:
            value = bool(self.client.get_environment_flags().is_feature_enabled(flag))
            return Decision(value, source, "", value, config_age_ms(self.client))
        except Exception as exc:  # noqa: BLE001
            return Decision(True, "fallback", f"{type(exc).__name__}: fail-open to ON", None, None)

    def evaluate(self, flag: str) -> tuple[bool, str, str]:
        d = self.decide(flag)
        return d.enabled, d.source, d.detail


def make_evaluator(local: bool, poll_seconds: float):
    client = make_client(local, poll_seconds)
    if env_bool("USE_JETVO_GUARD"):
        staleness = max(6.0, poll_seconds * 3)
        return client, SafeFlagsmith(client, unknown_state="block", max_staleness_seconds=staleness if local else None)
    return client, BuggyFlags(client)
