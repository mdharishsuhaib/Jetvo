"""The drill engine: flip a kill switch under injected faults and verify real side effects stop."""

from __future__ import annotations

import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

from .config import FlagPolicy, JetvoConfig
from .flagsmith_admin import FlagsmithAdmin, load_state
from .probe import now_ms
from .toxiproxy import Toxiproxy

Emit = Callable[[dict[str, Any]], None]

SCENARIO_INFO = {
    "normal_toggle": ("Normal toggle", "No fault. Baseline propagation of the kill switch."),
    "network_delay": ("Network delay", "Latency injected between every service and Flagsmith."),
    "control_plane_disconnect": ("Control-plane disconnect", "Flagsmith refuses connections. Flag state is unknown to services."),
    "stale_configuration": ("Stale configuration", "Connections to Flagsmith hang forever. Services keep whatever config they last saw."),
}


def traffic_source(application: int, fixtures: int) -> str:
    """What a drill measured. Labelled test fixtures win (a run that contains any is a test, never evidence about
    customers); otherwise real application requests; otherwise 'none' - silence is not application traffic."""
    if fixtures:
        return "ci-fixture"
    if application:
        return "application"
    return "none"


@dataclass
class ServiceClock:
    """Offset between Jetvo's clock and a service's clock (NTP-style midpoint estimate)."""
    offset_ms: int = 0


@dataclass
class Drill:
    cfg: JetvoConfig
    emit: Emit = lambda e: None
    run_id: str = field(default_factory=lambda: time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4])

    def __post_init__(self) -> None:
        fc = self.cfg.flagsmith
        state: dict[str, Any] = {}
        if not (fc.token and fc.environment_key and fc.project):
            state = load_state(fc.state_file)
        self.env_key = fc.environment_key or state["environment_key"]
        self.project = fc.project or state["project"]
        self.admin = FlagsmithAdmin(fc.url, token=fc.token or state["token"])
        self.tox = Toxiproxy(self.cfg.toxiproxy.url)
        self.http = httpx.Client(timeout=4)
        self.clocks: dict[str, ServiceClock] = {}
        self.shared_token = os.environ.get("JETVO_TOKEN", "")
        self._store = None

    def _headers(self, base: str) -> dict[str, str]:
        """Present the probe key Jetvo issued to the instance at this URL, else the shared demo token."""
        key = None
        try:
            if self._store is None and os.environ.get("JETVO_DB"):
                from .store import Store
                self._store = Store()
            if self._store is not None:
                key = next((i["probe_key"] for i in self._store.instances(with_keys=True)
                            if i["url"].rstrip("/") == base and i.get("probe_key")), None)
        except Exception:  # noqa: BLE001 - fall back to the shared token
            key = None
        key = key or self.shared_token
        return {"X-Jetvo-Token": key} if key else {}

    # ---- probes ----------------------------------------------------------
    def probe(self, svc: str, since_local: int | None = None) -> dict[str, Any] | None:
        base = self.cfg.services[svc].url.rstrip("/")
        clock = self.clocks.setdefault(svc, ServiceClock())
        params = {"since": since_local + clock.offset_ms} if since_local is not None else {}
        t1 = now_ms()
        try:
            r = self.http.get(f"{base}/jetvo/probe", params=params, headers=self._headers(base))
            r.raise_for_status()
            data = r.json()
        except (httpx.HTTPError, ValueError):
            return None
        t2 = now_ms()
        clock.offset_ms = int(data["now"] - (t1 + t2) / 2)
        return data

    def _to_local(self, svc: str, ts: int) -> int:
        return ts - self.clocks.get(svc, ServiceClock()).offset_ms

    # ---- faults ----------------------------------------------------------
    def apply_fault(self, scenario: str, services: list[str]) -> str:
        self.tox.reset()
        proxies = [self.cfg.services[s].proxy for s in services if self.cfg.services[s].proxy]
        d = self.cfg.drill.delay_ms
        for p in proxies:
            if scenario == "network_delay":
                self.tox.latency(p, d, jitter=d // 5)
            elif scenario == "control_plane_disconnect":
                self.tox.set_enabled(p, False)
            elif scenario == "stale_configuration":
                self.tox.blackhole(p)
        return {
            "normal_toggle": "none",
            "network_delay": f"+{d}ms latency on {len(proxies)} proxies",
            "control_plane_disconnect": f"{len(proxies)} proxies disabled (connection refused)",
            "stale_configuration": f"{len(proxies)} proxies blackholed (connections hang)",
        }[scenario]

    # ---- arming ----------------------------------------------------------
    def wait_armed(self, flag: str, policy: FlagPolicy, services: list[str], since: int) -> dict[str, bool]:
        """Wait until every service sees the flag ON and has executed a protected operation for a REAL request
        since `since`. Jetvo generates no traffic: if nothing real arrives, the service never arms."""
        deadline = time.time() + self.cfg.drill.warmup_timeout_ms / 1000
        armed = {s: False for s in services}
        while time.time() < deadline and not all(armed.values()):
            for s in services:
                if armed[s]:
                    continue
                snap = self.probe(s, since_local=since)
                if not snap:
                    continue
                view = snap["flags"].get(flag, {})
                ran = any(len(snap["operations"].get(op, {}).get("events", [])) for op in policy.protected_operations)
                armed[s] = bool(view.get("enabled")) and ran
            time.sleep(0.5)
        return armed

    # ---- one scenario ----------------------------------------------------
    def run_scenario(self, flag: str, policy: FlagPolicy, feature_id: int, scenario: str, services: list[str]) -> dict[str, Any]:
        title, desc = SCENARIO_INFO[scenario]
        self.emit({"type": "scenario_start", "scenario": scenario, "title": title})
        self.tox.reset()
        started = now_ms()
        self.admin.set_flag(self.env_key, feature_id, True)
        armed = self.wait_armed(flag, policy, services, since=started)
        if not all(armed.values()):
            missing = [s for s, ok in armed.items() if not ok]
            res = {"name": scenario, "title": title, "description": desc, "status": "unknown",
                   "error": (f"No real protected requests reached {', '.join(missing)} within "
                             f"{self.cfg.drill.warmup_timeout_ms // 1000}s. Jetvo generates no traffic, so there is "
                             "nothing to measure. Send real requests and run the drill again."),
                   "services": {}, "samples": []}
            self.emit({"type": "scenario_result", "scenario": scenario, "result": res})
            return res
        self.emit({"type": "armed", "scenario": scenario})

        fault = self.apply_fault(scenario, services)
        self.emit({"type": "fault", "scenario": scenario, "fault": fault})
        time.sleep(1.0)  # let the fault take hold before the emergency

        t_kill = now_ms()
        self.admin.set_flag(self.env_key, feature_id, False)
        api_ms = now_ms() - t_kill
        self.emit({"type": "kill", "scenario": scenario, "flag": flag, "api_ms": api_ms})

        deadline = t_kill + policy.max_propagation_ms
        end = deadline + self.cfg.drill.observe_ms
        samples: list[dict[str, Any]] = []
        last_counts: dict[str, dict[str, int]] = {}
        first_off: dict[str, int | None] = {s: None for s in services}
        sources: dict[str, set[str]] = {s: set() for s in services}
        while now_ms() < end:
            row: dict[str, Any] = {"t": now_ms() - t_kill, "services": {}}
            for s in services:
                snap = self.probe(s, since_local=t_kill)
                if not snap:
                    row["services"][s] = {"reachable": False}
                    continue
                view = snap["flags"].get(flag, {})
                sources[s].add(view.get("source", "unknown"))
                if first_off[s] is None and view.get("enabled") is False:
                    first_off[s] = now_ms() - t_kill
                counts = {op: v["count"] for op, v in snap["operations"].items()}
                prev = last_counts.get(s, counts)
                last_counts[s] = counts
                row["services"][s] = {
                    "reachable": True,
                    "enabled": view.get("enabled"),
                    "source": view.get("source"),
                    "protected": sum(counts.get(op, 0) - prev.get(op, 0) for op in policy.protected_operations),
                    "blocked": sum(counts.get(f"{op}.blocked", 0) - prev.get(f"{op}.blocked", 0) for op in policy.protected_operations),
                    "allowed": sum(counts.get(op, 0) - prev.get(op, 0) for op in policy.allowed_operations),
                }
            samples.append(row)
            self.emit({"type": "sample", "scenario": scenario, "sample": row})
            time.sleep(self.cfg.drill.sample_every_ms / 1000)

        results = {s: self._judge(s, flag, policy, t_kill, first_off[s], sources[s], scenario) for s in services}
        self.tox.reset()
        verdicts = {r["verdict"] for r in results.values()}
        status = "fail" if "fail" in verdicts else "unknown" if "unknown" in verdicts else "pass"
        res = {"name": scenario, "title": title, "description": desc, "fault": fault, "status": status,
               "t_kill": t_kill, "api_ms": api_ms, "services": results, "samples": samples}
        self.emit({"type": "scenario_result", "scenario": scenario, "result": res})
        return res

    def _judge(self, svc: str, flag: str, policy: FlagPolicy, t_kill: int, first_off: int | None,
               sources: set[str], scenario: str) -> dict[str, Any]:
        snap = self.probe(svc, since_local=t_kill) or {"operations": {}, "flags": {}}
        deadline = t_kill + policy.max_propagation_ms
        protected = {
            op: [self._to_local(svc, t) for t in snap["operations"].get(op, {}).get("events", [])]
            for op in policy.protected_operations if op in snap["operations"]
        }
        after_kill = sorted(t for ts in protected.values() for t in ts if t > t_kill)
        leaked = [t for t in after_kill if t > deadline]
        last = after_kill[-1] if after_kill else None
        # Real requests the guard turned away after the budget: the only evidence that "nothing ran" means
        # "it was blocked" rather than "nobody asked".
        blocked_after = sum(
            1 for op in policy.protected_operations
            for t in snap["operations"].get(f"{op}.blocked", {}).get("events", []) if self._to_local(svc, t) > deadline
        )
        allowed = {
            op: len(snap["operations"][op]["events"])
            for op in policy.allowed_operations if op in snap["operations"]
        }
        # Requests explicitly labelled as automated test fixtures (X-Jetvo-Origin: ci-fixture) are counted
        # separately so a report can never present CI test traffic as customer traffic.
        fixtures = sum(1 for t in snap["operations"].get("origin.ci-fixture", {}).get("events", [])
                       if self._to_local(svc, t) > t_kill)
        stop_ms = (last - t_kill) if last else 0
        still_running = bool(leaked) and (now_ms() - leaked[-1]) < 1500

        verdict, finding, fix = "pass", (f"Protected operations stopped within the propagation budget: {blocked_after} real "
                                         "request(s) after the budget were blocked by the guard."), ""
        if leaked:
            verdict = "fail"
            finding, fix = self._diagnose(sources, scenario, policy, still_running)
        elif blocked_after == 0:
            verdict = "unknown"
            finding = ("No real request reached this service after the propagation budget, so zero executions proves "
                       "nothing. Silence is not evidence.")
            fix = "Run the drill while real traffic is flowing (Jetvo never generates requests)."
        return {
            "verdict": verdict,
            "propagation_ms": first_off,
            "stop_ms": stop_ms,
            "leaked_executions": len(leaked),
            "executions_after_kill": len(after_kill),
            "blocked_after_budget": blocked_after,
            "per_operation_after_kill": {op: len([t for t in ts if t > t_kill]) for op, ts in protected.items()},
            "allowed_after_kill": allowed,
            "still_running": still_running,
            "sources_seen": sorted(sources),
            "fixture_requests_after_kill": fixtures,
            "application_requests_after_kill": max(0, len(after_kill) + blocked_after - fixtures),
            "traffic_source": traffic_source(max(0, len(after_kill) + blocked_after - fixtures), fixtures),
            "finding": finding,
            "recommendation": fix,
        }

    @staticmethod
    def _diagnose(sources: set[str], scenario: str, policy: FlagPolicy, still_running: bool) -> tuple[str, str]:
        tail = " It was still executing when the drill ended." if still_running else ""
        if "fallback" in sources:
            return (
                "Fail-open fallback: when the flag could not be fetched, the service defaulted to ON and kept "
                f"running the protected operation.{tail}",
                "Treat unknown flag state as OFF for kill switches (policy unknown_state: block). In Python wrap the client "
                "with jetvo.guard.SafeFlagsmith, or make default_flag_handler return enabled=False.",
            )
        if "local" in sources and scenario in ("control_plane_disconnect", "stale_configuration"):
            return (
                "Stale local-evaluation document: the service could not refresh its environment document and kept "
                f"evaluating the old ON state.{tail}",
                "Add a staleness limit for kill switches (jetvo.guard.SafeFlagsmith(max_staleness_seconds=...)) so an "
                "unrefreshable document blocks protected operations.",
            )
        if "local" in sources:
            return (
                f"Propagation exceeded the {policy.max_propagation_ms} ms budget: local evaluation only picks up "
                f"changes on its polling interval.{tail}",
                "Lower environment_refresh_interval_seconds below the propagation budget, or enable real-time updates.",
            )
        return (
            f"Protected operations kept executing more than {policy.max_propagation_ms} ms after the kill.{tail}",
            "Check every code path that performs the side effect reads the flag (including caches and background workers).",
        )

    # ---- whole run -------------------------------------------------------
    def run(self, flag: str, scenarios: list[str] | None = None) -> dict[str, Any]:
        policy = self.cfg.flags[flag]
        services = policy.services or list(self.cfg.services)
        scenarios = scenarios or list(self.cfg.scenarios)
        feature_id = self.admin.feature_id(self.project, flag)
        original = self.admin.get_flag(self.env_key, feature_id)
        run: dict[str, Any] = {
            "id": self.run_id, "flag": flag, "started_at": now_ms(), "status": "running",
            "policy": policy.model_dump(), "services": services, "scenarios": [],
            "flagsmith": {"url": self.cfg.flagsmith.url, "environment": self.env_key, "feature_id": feature_id},
        }
        self.emit({"type": "run_start", "run": {k: v for k, v in run.items() if k != "scenarios"}})
        try:
            for sc in scenarios:
                res = self.run_scenario(flag, policy, feature_id, sc, services)
                run["scenarios"].append(res)
                if res["status"] == "unknown" and not res["services"]:
                    # No real traffic at all: don't hold the kill switch ON for every remaining scenario.
                    for rest in scenarios[len(run["scenarios"]):]:
                        t, d = SCENARIO_INFO[rest]
                        skipped = {"name": rest, "title": t, "description": d, "status": "unknown",
                                   "error": "Skipped: no real traffic to measure (see the first scenario).",
                                   "services": {}, "samples": []}
                        run["scenarios"].append(skipped)
                        self.emit({"type": "scenario_result", "scenario": rest, "result": skipped})
                    break
        finally:
            self.tox.reset()
            self.admin.set_flag(self.env_key, feature_id, original)
        statuses = {s["status"] for s in run["scenarios"]}
        run["status"] = ("error" if "error" in statuses else "fail" if "fail" in statuses
                         else "unknown" if "unknown" in statuses else "pass")
        run["finished_at"] = now_ms()
        fixtures = sum(r.get("fixture_requests_after_kill", 0) for s in run["scenarios"] for r in s["services"].values())
        app = sum(r.get("application_requests_after_kill", 0) for s in run["scenarios"] for r in s["services"].values())
        run["traffic_source"] = traffic_source(app, fixtures)
        run["evidence"] = {
            "ci-fixture": (f"CI TEST FIXTURES: {fixtures} measured request(s) were synthetic requests sent by an automated "
                           "test job (labelled X-Jetvo-Origin: ci-fixture). This run is a test of the guards, not evidence "
                           "about customer traffic. Jetvo itself generated no requests."),
            "application": f"real application traffic: {app} request(s) observed after the kill (Jetvo generated none)",
            "none": "no business traffic observed, so nothing could be measured (Jetvo generated no requests)",
        }[run["traffic_source"]]
        self.emit({"type": "run_done", "status": run["status"]})
        return run
