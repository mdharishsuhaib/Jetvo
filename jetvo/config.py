"""jetvo.yaml schema."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

SCENARIOS = ("normal_toggle", "network_delay", "control_plane_disconnect", "stale_configuration")
ScenarioName = Literal["normal_toggle", "network_delay", "control_plane_disconnect", "stale_configuration"]


class FlagsmithCfg(BaseModel):
    url: str = "http://localhost:8000"
    token: str | None = None
    token_type: Literal["token", "api-key"] = "token"
    environment_key: str | None = None
    project: int | None = None
    state_file: str | None = None


class ToxiproxyCfg(BaseModel):
    url: str = "http://localhost:8474"


class ServiceCfg(BaseModel):
    url: str
    proxy: str | None = Field(None, description="Toxiproxy proxy between this service and Flagsmith")


class FlagPolicy(BaseModel):
    criticality: Literal["critical", "high", "normal"] = "critical"
    unknown_state: Literal["block", "allow"] = "block"
    max_propagation_ms: int = 5000
    protected_operations: list[str]
    allowed_operations: list[str] = []
    services: list[str] | None = None
    # Verification: a guard's flag data older than this is not accepted as evidence.
    max_staleness_ms: int = 15000


class DrillCfg(BaseModel):
    observe_ms: int = 4000
    warmup_timeout_ms: int = 90000
    sample_every_ms: int = 250
    delay_ms: int = 2500


class VerifyCfg(BaseModel):
    probe_timeout_ms: int = 3000
    # An instance that hasn't heartbeated for this long is still probed (never silently dropped),
    # but its heartbeat age is recorded in the receipt.
    heartbeat_stale_ms: int = 20000
    poll_every_ms: int = 1000   # kill-and-verify: re-sweep cadence while waiting for VERIFIED
    wait_ms: int = 30000        # kill-and-verify: give up and report after this long


class WatchCfg(BaseModel):
    """24/7 enforcement watch: Jetvo keeps probing every guard for as long as it runs."""
    enabled: bool = True
    every_ms: int = 5000             # probe cadence
    proof_every_ms: int = 300000     # while nothing changes, still seal a receipt this often
    gap_alert_ms: int = 30000        # a restart that left Jetvo blind for longer than this is recorded + alerted
    error_after_checks: int = 3      # consecutive failed Flagsmith reads before "watch.error" is raised


class NotifyCfg(BaseModel):
    """Which observed events raise an alert. Channels (SMTP, webhooks) come from environment variables."""
    enabled: bool = True
    events: list[str] | None = None  # default: all incident events
    cooldown_ms: int = 60000         # the same event for the same flag/guard is not repeated within this window


class JetvoConfig(BaseModel):
    version: int = 1
    flagsmith: FlagsmithCfg = FlagsmithCfg()
    toxiproxy: ToxiproxyCfg = ToxiproxyCfg()
    services: dict[str, ServiceCfg]
    flags: dict[str, FlagPolicy]
    drill: DrillCfg = DrillCfg()
    verify: VerifyCfg = VerifyCfg()
    watch: WatchCfg = WatchCfg()
    notify: NotifyCfg = NotifyCfg()
    scenarios: list[ScenarioName] = list(SCENARIOS)


_ENV = re.compile(r"\$\{([A-Z0-9_]+)(?::-([^}]*))?\}")


def _expand(text: str) -> str:
    return _ENV.sub(lambda m: os.environ.get(m.group(1), m.group(2) or ""), text)


def load_config(path: str | os.PathLike) -> JetvoConfig:
    raw = yaml.safe_load(_expand(Path(path).read_text()))
    return JetvoConfig.model_validate(raw)
