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
    environment_key: str | None = None
    project: int | None = None
    state_file: str | None = None


class ToxiproxyCfg(BaseModel):
    url: str = "http://localhost:8474"


class Traffic(BaseModel):
    method: str = "GET"
    path: str
    every_ms: int = 150


class ServiceCfg(BaseModel):
    url: str
    proxy: str | None = Field(None, description="Toxiproxy proxy between this service and Flagsmith")
    traffic: list[Traffic] = []


class FlagPolicy(BaseModel):
    criticality: Literal["critical", "high", "normal"] = "critical"
    unknown_state: Literal["block", "allow"] = "block"
    max_propagation_ms: int = 5000
    protected_operations: list[str]
    allowed_operations: list[str] = []
    services: list[str] | None = None


class DrillCfg(BaseModel):
    observe_ms: int = 4000
    warmup_timeout_ms: int = 90000
    sample_every_ms: int = 250
    delay_ms: int = 2500


class JetvoConfig(BaseModel):
    version: int = 1
    flagsmith: FlagsmithCfg = FlagsmithCfg()
    toxiproxy: ToxiproxyCfg = ToxiproxyCfg()
    services: dict[str, ServiceCfg]
    flags: dict[str, FlagPolicy]
    drill: DrillCfg = DrillCfg()
    scenarios: list[ScenarioName] = list(SCENARIOS)


_ENV = re.compile(r"\$\{([A-Z0-9_]+)(?::-([^}]*))?\}")


def _expand(text: str) -> str:
    return _ENV.sub(lambda m: os.environ.get(m.group(1), m.group(2) or ""), text)


def load_config(path: str | os.PathLike) -> JetvoConfig:
    raw = yaml.safe_load(_expand(Path(path).read_text()))
    return JetvoConfig.model_validate(raw)
