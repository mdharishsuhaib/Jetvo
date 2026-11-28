"""Workspaces at runtime: one live verification runtime per workspace.

The default workspace is the one described by jetvo.yaml (the bundled stack keeps working unchanged).
Every other workspace is created from the dashboard/API and stored in the database: its own Flagsmith
connection (admin token encrypted at rest), its own kill-switch flags and policies, its own watch cadence,
alert recipients and webhooks. Each runtime has its own Verifier/Watch/Notifier bound to its workspace id,
so registries, receipts (and their hash chain), alerts and audit entries never mix.

One Jetvo process watches every workspace. The process-wide watch session (used to measure the time
nobody was watching) is owned by the default workspace's watch; after a restart the same gap is recorded
on every workspace's chain and alerted to every workspace's channels.

Dead man's switch: with JETVO_HEARTBEAT_URL set (healthchecks.io, Better Stack, Uptime Kuma "push"
monitors...), Jetvo pings it every JETVO_HEARTBEAT_EVERY_S seconds *only while the watches are actually
checking*. When Jetvo or its host dies the pings stop and that external service raises the alarm - the one
failure Jetvo cannot report about itself.

High availability (JETVO_HA=on, PostgreSQL): run two Jetvo processes on the same database. They contend for
one `watch` lease (renewed every LEASE_EVERY_MS, expires after LEASE_TTL_MS). The holder is the leader: it
watches, alerts, sends the heartbeat and answers /api/ready with 200, so the reverse proxy routes to it. The
other is a hot standby (503 on /api/ready). If the leader dies, the standby takes the lease when it expires,
reloads every workspace from the database and starts watching; the gap between the two is recorded on every
chain like any other unmonitored window. A cleanly stopped leader releases the lease at once. Sealing takes a
PostgreSQL advisory lock per workspace, so receipts from two processes can never fork a chain.
"""

from __future__ import annotations

import os
import re
import secrets
import socket
import threading
import time
from typing import Any

import httpx

from .config import FlagPolicy, FlagsmithCfg, JetvoConfig, NotifyCfg, WatchCfg
from .notify import Notifier
from .probe import now_ms
from .secretbox import SecretBox
from .store import DEFAULT_WS, Store
from .watch import Watch

SLUG = re.compile(r"[^a-z0-9]+")
LEASE = "watch"
LEASE_TTL_MS = int(os.environ.get("JETVO_LEASE_TTL_MS", "15000"))
LEASE_EVERY_MS = max(500, LEASE_TTL_MS // 3)


def slug(name: str) -> str:
    s = SLUG.sub("-", name.lower()).strip("-")[:32] or "ws"
    return f"{s}-{secrets.token_hex(2)}"


def _fingerprint(row: dict[str, Any]) -> str:
    import hashlib
    import json

    return hashlib.sha256(json.dumps(row, sort_keys=True, default=str).encode()).hexdigest()


class Runtime:
    """Everything live for one workspace."""

    def __init__(self, ws: str, name: str, cfg: JetvoConfig, store: Store, notifier: Notifier | None,
                 own_session: bool, configured: bool, problem: str | None = None) -> None:
        self.ws, self.name, self.cfg, self.store, self.notifier = ws, name, cfg, store, notifier
        self.configured, self.problem = configured, problem
        self.live: dict[str, Any] = {"run": None, "incident": None}
        self.lock = threading.Lock()     # starting incidents/drills
        self.vlock = threading.Lock()    # manual sweeps
        self.watch = Watch(cfg, store, busy=self.busy, notifier=notifier, ws=ws, own_session=own_session)

    def busy(self) -> bool:
        inc, run = self.live["incident"], self.live["run"]
        return bool((inc and inc.get("status") == "running") or (run and run.get("status") == "running"))

    def healthy(self, now: int) -> bool:
        s = self.watch.status()
        if not s["enabled"] or not self.configured:
            return True
        if not self.cfg.flags:                        # no kill switch to verify: healthy while the loop is alive
            return s["running"]
        grace = max(60_000, self.cfg.watch.every_ms * 6)
        if s["started_at"] and now - s["started_at"] < grace:
            return True
        return s["running"] and (self.busy() or (s["last_check_at"] is not None and now - s["last_check_at"] <= grace))


class Workspaces:
    def __init__(self, base: JetvoConfig, store: Store, box: SecretBox | None = None) -> None:
        self.base, self.store = base, store
        self.box = box or SecretBox()
        self.rt: dict[str, Runtime] = {}
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._pulse: threading.Thread | None = None
        self.heartbeat_url = os.environ.get("JETVO_HEARTBEAT_URL", "").strip()
        self.heartbeat_every = max(10, int(os.environ.get("JETVO_HEARTBEAT_EVERY_S", "60") or 60))
        self.last_heartbeat: dict[str, Any] | None = None
        self.ha = os.environ.get("JETVO_HA", "").strip().lower() in ("1", "on", "true", "yes")
        self.holder = os.environ.get("JETVO_REPLICA") or f"{socket.gethostname()}-{secrets.token_hex(3)}"
        self.leader = not self.ha        # a single process is always the leader
        self.leader_since: int | None = None
        self.lease_error: str | None = None
        self._lease_thread: threading.Thread | None = None
        self._seen: dict[str, str] = {}
        store.ensure_workspace(DEFAULT_WS, "Default (jetvo.yaml)", now_ms())
        for row in store.workspaces():
            self.rt[row["id"]] = self._build(row)

    # ---- building a runtime from its row -------------------------------------------
    def _settings_watch(self, s: dict[str, Any], base: WatchCfg) -> WatchCfg:
        w = base.model_copy()
        if s.get("every_ms"):
            w.every_ms = int(s["every_ms"])
        if s.get("proof_every_ms"):
            w.proof_every_ms = int(s["proof_every_ms"])
        return w

    def _notifier(self, row: dict[str, Any], cfg: JetvoConfig) -> Notifier | None:
        s = row.get("settings") or {}
        if not cfg.notify.enabled:
            return None
        hooks = [self.box.open(h) for h in s["webhooks_enc"]] if "webhooks_enc" in s else None
        emails = s.get("alert_emails")
        return Notifier(self.store, cooldown_ms=int(s.get("cooldown_ms") or cfg.notify.cooldown_ms),
                        events=s.get("events") or cfg.notify.events, ws=row["id"], webhooks=hooks, emails=emails,
                        inherit_env=row["id"] == DEFAULT_WS, workspace_name=row["name"])

    def config_for(self, row: dict[str, Any]) -> tuple[JetvoConfig, bool, str | None]:
        s = row.get("settings") or {}
        if row["id"] == DEFAULT_WS:
            cfg = self.base.model_copy(deep=True)
            for name, pol in (row.get("flags") or {}).items():      # flags added from the UI
                cfg.flags.setdefault(name, FlagPolicy.model_validate(pol))
            cfg.watch = self._settings_watch(s, cfg.watch)
            return cfg, True, None
        fs = row.get("flagsmith") or {}
        problem = None
        token = None
        try:
            token = self.box.open(fs.get("token_enc"))
        except ValueError as exc:
            problem = str(exc)
        configured = bool(fs.get("url") and token and fs.get("environment_key") and fs.get("project"))
        if not configured and not problem:
            problem = "Flagsmith is not connected yet"
        cfg = JetvoConfig(
            flagsmith=FlagsmithCfg(url=fs.get("url") or "http://unset", token=token or "unset",
                                   token_type=fs.get("token_type") or "token",
                                   environment_key=fs.get("environment_key") or "unset", project=fs.get("project") or 0),
            services={},
            flags={k: FlagPolicy.model_validate(v) for k, v in (row.get("flags") or {}).items()},
            verify=self.base.verify.model_copy(),
            watch=self._settings_watch(s, WatchCfg(enabled=self.base.watch.enabled and configured)),
            notify=NotifyCfg(enabled=self.base.notify.enabled, cooldown_ms=self.base.notify.cooldown_ms),
            scenarios=[],               # chaos drills need the bundled fault proxy: default workspace only
        )
        return cfg, configured, problem

    def _build(self, row: dict[str, Any]) -> Runtime:
        cfg, configured, problem = self.config_for(row)
        return Runtime(row["id"], row["name"], cfg, self.store, self._notifier(row, cfg),
                       own_session=row["id"] == DEFAULT_WS, configured=configured, problem=problem)

    # ---- access ---------------------------------------------------------------------
    def get(self, ws: str) -> Runtime:
        with self._lock:
            return self.rt[ws]

    def __contains__(self, ws: str) -> bool:
        return ws in self.rt

    def all(self) -> list[Runtime]:
        with self._lock:
            return list(self.rt.values())

    # ---- lifecycle --------------------------------------------------------------------
    def start(self) -> None:
        """Single process: start watching now. High availability (JETVO_HA=on, PostgreSQL): only the holder of the
        `watch` lease watches, alerts and sends the heartbeat; a standby takes over when the lease expires."""
        if self.ha:
            self._lease_thread = threading.Thread(target=self._lease_loop, name="jetvo-lease", daemon=True)
            self._lease_thread.start()
        else:
            self.leader = True
            self._start_watches()
        if self.heartbeat_url and not self._pulse:
            self._pulse = threading.Thread(target=self._heartbeat, name="jetvo-heartbeat", daemon=True)
            self._pulse.start()

    def _start_watches(self) -> None:
        d = self.rt.get(DEFAULT_WS)
        if d:
            d.watch.start()              # owns the process session: measures the gap since the last process
        gap = d.watch.gap if d else None
        for r in self.all():
            if r.ws == DEFAULT_WS:
                continue
            if gap and d:
                prev = {"last_beat": gap["from"], "stopped_at": 1 if gap.get("clean_shutdown") else None}
                r.watch.adopt_gap(gap, d.watch.gap_text(prev, gap["to"]))
            if r.configured:
                r.watch.start()

    # ---- high availability: one watch leader ------------------------------------------------
    def _lease_loop(self) -> None:
        renewed = 0
        while not self._stop.is_set():
            t = now_ms()
            try:
                held = self.store.try_lease(LEASE, self.holder, t, LEASE_TTL_MS)
                if held:
                    renewed = t
            except Exception as exc:  # noqa: BLE001  database unreachable: cannot renew
                held = False
                self.lease_error = f"{type(exc).__name__}: {exc}"[:200]
            else:
                self.lease_error = None
            if held and not self.leader:
                self._lead()
            elif self.leader and not held and t - renewed > LEASE_TTL_MS:
                self._step_down()        # someone else may hold it now: stop watching before they start
            else:
                self.sync()
            self._stop.wait(LEASE_EVERY_MS / 1000)

    def sync(self) -> None:
        """Converge on the database: pick up workspaces created, changed or deleted by another replica."""
        try:
            rows = {r["id"]: r for r in self.store.workspaces()}
        except Exception:  # noqa: BLE001
            return
        for wid, row in rows.items():
            fp = _fingerprint(row)
            if wid not in self.rt:
                with self._lock:
                    self.rt[wid] = self._build(row)
                self._seen[wid] = fp
                if self.leader and self.rt[wid].configured:
                    self.rt[wid].watch.start()
            elif self._seen.get(wid) not in (None, fp):
                self.reload(wid)
            else:
                self._seen[wid] = fp
        for wid in [w for w in list(self.rt) if w not in rows and w != DEFAULT_WS]:
            self.remove(wid)
            self._seen.pop(wid, None)

    def _lead(self) -> None:
        with self._lock:                 # pick up every change the previous leader made
            for r in self.rt.values():
                r.watch.stop()
            self.rt = {row["id"]: self._build(row) for row in self.store.workspaces()}
            self.leader = True
            self.leader_since = now_ms()
        self.store.audit(now_ms(), f"replica:{self.holder}", "ha.leader", LEASE, "took over the watch lease")
        self._start_watches()

    def _step_down(self) -> None:
        with self._lock:
            self.leader = False
            self.leader_since = None
            for r in self.rt.values():
                r.watch.stop()

    def ha_status(self) -> dict[str, Any]:
        if not self.ha:
            return {"mode": "single", "role": "leader"}
        try:
            cur = self.store.lease(LEASE)
        except Exception:  # noqa: BLE001
            cur = None
        return {"mode": "ha", "role": "leader" if self.leader else "standby", "replica": self.holder,
                "leader_since": self.leader_since, "lease_holder": cur and cur["holder"],
                "lease_expires_at": cur and cur["expires_at"], "error": self.lease_error}

    def stop(self) -> None:
        self._stop.set()
        for r in self.all():
            r.watch.stop()
        if self.ha and self.leader:
            try:                         # clean shutdown: hand over now instead of after the lease expires
                self.store.release_lease(LEASE, self.holder)
            except Exception:  # noqa: BLE001
                pass

    def reload(self, ws: str) -> Runtime:
        """Rebuild a workspace after its settings changed (new flags, new Flagsmith, new channels)."""
        row = self.store.workspace(ws)
        if row is None:
            raise KeyError(ws)
        self._seen[ws] = _fingerprint(row)
        with self._lock:
            old = self.rt.get(ws)
            if old:
                old.watch.stop()
                if old.watch._thread:
                    old.watch._thread.join(timeout=10)
            new = self._build(row)
            if old:
                new.live = old.live
                if old.watch.session_id is not None:          # keep beating the same process session
                    new.watch.session_id = old.watch.session_id
            self.rt[ws] = new
        if not self.leader:              # a standby keeps its runtimes current but does not watch
            return new
        if new.configured and (ws != DEFAULT_WS or new.watch.cfg.watch.enabled):
            if ws == DEFAULT_WS:
                new.watch.started_at = now_ms()
                new.watch._carry_state()
                new.watch._thread = threading.Thread(target=new.watch._run, name="jetvo-watch-default", daemon=True)
                new.watch._thread.start()
            else:
                new.watch.start()
        return new

    def remove(self, ws: str) -> None:
        with self._lock:
            r = self.rt.pop(ws, None)
        if r:
            r.watch.stop()

    # ---- dead man's switch --------------------------------------------------------------
    def healthy(self) -> bool:
        if not self.leader:              # standby: healthy while it can see the database and contend for the lease
            return bool(self._lease_thread and self._lease_thread.is_alive() and not self.lease_error)
        now = now_ms()
        return all(r.healthy(now) for r in self.all())

    def pulse_once(self, http: httpx.Client | None = None) -> dict[str, Any]:
        """One dead-man's-switch beat. Pings only when every watch is checking and the database answers:
        when Jetvo is unhealthy it says nothing, and the missing ping IS the alarm at the external monitor."""
        if not self.heartbeat_url:
            return {"at": now_ms(), "sent": False, "reason": "JETVO_HEARTBEAT_URL not set"}
        if not self.leader:
            return {"at": now_ms(), "sent": False, "reason": "standby replica (the leader sends the heartbeat)"}
        ok = self.store.ping() and self.healthy()
        if not ok:
            self.last_heartbeat = {"at": now_ms(), "sent": False, "reason": "watch not checking or database down"}
            return self.last_heartbeat
        try:
            r = (http or httpx).get(self.heartbeat_url, timeout=10)
            self.last_heartbeat = {"at": now_ms(), "sent": r.status_code < 400, "status": r.status_code}
        except httpx.HTTPError as exc:
            self.last_heartbeat = {"at": now_ms(), "sent": False, "reason": type(exc).__name__}
        return self.last_heartbeat

    def _heartbeat(self) -> None:
        http = httpx.Client(timeout=10)
        while not self._stop.wait(self.heartbeat_every):
            try:
                self.pulse_once(http)
            except Exception as exc:  # noqa: BLE001  never let the switch thread die
                self.last_heartbeat = {"at": now_ms(), "sent": False, "reason": type(exc).__name__}


def flagsmith_public(fs: dict[str, Any] | None) -> dict[str, Any] | None:
    """The Flagsmith connection as the browser may see it: never the token."""
    if not fs:
        return None
    return {"url": fs.get("url"), "project": fs.get("project"), "project_name": fs.get("project_name"),
            "environment_key": fs.get("environment_key"), "environment_name": fs.get("environment_name"),
            "token_type": fs.get("token_type") or "token", "token": fs.get("token_hint"),
            "connected_at": fs.get("connected_at"), "connected_by": fs.get("connected_by")}
