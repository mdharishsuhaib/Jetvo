"""Operational routes: watch status, health (for an external uptime monitor), overview, Prometheus metrics, system.

Every number here comes from a real source, and says which: a guard's own counters, Jetvo's own probes,
Flagsmith's admin API, or the database. Missing telemetry is reported as missing, never as zero.
"""

from __future__ import annotations

import os
import shutil
import threading
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse

from . import __version__
from .server import T0, now
from .store import DEFAULT_WS
from .watch import gaps_from_sessions

INCIDENT_EVENTS = {"verification.failed", "verification.unknown", "guard.disconnected", "guard.stale", "watch.error",
                   "watch.gap"}


def _rss_bytes() -> int | None:
    try:   # Linux (the container): resident set size from /proc
        return int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except Exception:  # noqa: BLE001
        return None


def ops_routes(c: Any) -> None:
    app, store, spaces, scope = c.app, c.store, c.spaces, c.scope

    @app.get("/api/watch")
    def watch_status(request: Request) -> dict[str, Any]:
        rt, _ = scope(request)
        return {**rt.watch.status(), "paused": rt.busy(), "configured": rt.configured, "problem": rt.problem}

    @app.get("/api/live")
    def live() -> dict[str, Any]:
        """Liveness for the reverse proxy and Docker: the process is serving HTTP. Deliberately NOT tied to the
        database or any workspace's watch: one unhealthy workspace must never take the API (and every other
        customer's agents) offline. Use /api/health for alarms."""
        return {"ok": True}

    @app.get("/api/ready")
    def ready() -> Response:
        """For the reverse proxy in high-availability mode: 200 only on the replica that holds the watch lease
        (always 200 without JETVO_HA), so traffic goes to the leader and fails over with it. Public: status only."""
        return JSONResponse({"ready": spaces.leader}, status_code=200 if spaces.leader else 503)

    def health_details() -> tuple[bool, dict[str, Any]]:
        d = spaces.get(DEFAULT_WS)
        db_ok = store.ping()                      # first: everything below may need the database
        try:
            s = d.watch.status()
        except Exception as e:  # noqa: BLE001
            s = {"running": False, "enabled": True, "last_check_at": None, "last_error": f"{type(e).__name__}: {e}"}
        t = now()
        age = (t - s["last_check_at"]) if s["last_check_at"] else None
        try:
            ha = spaces.ha_status()
            ha = {"mode": ha["mode"], "role": ha["role"]}
        except Exception:  # noqa: BLE001
            ha = None
        try:
            unhealthy = sum(not r.healthy(t) for r in spaces.all()) if spaces.leader else (0 if spaces.healthy() else 1)
            watching = sum(bool(r.configured and r.cfg.flags and r.watch.status()["running"]) for r in spaces.all())
        except Exception:  # noqa: BLE001
            unhealthy, watching = None, None
        ok = db_ok and unhealthy == 0
        err = s["last_error"]
        return ok, {"ok": ok, "watch_running": s["running"] or not s["enabled"], "last_check_age_ms": age,
                    "flagsmith_error": err if err and "Flagsmith" in err else None,
                    "watch_error": err, "database": "ok" if db_ok else "down",
                    "workspaces_unhealthy": unhealthy, "workspaces_watching": watching, "ha": ha}

    @app.get("/api/health")
    def health() -> Response:
        """For an EXTERNAL uptime monitor: 200 {"status":"ok"}, or 503 {"status":"not_ok"} when the database is
        down or any watch has stopped checking. Public, so it says nothing else: no errors, hostnames, workspace
        names or versions. The reasons are at GET /api/health/details (Jetvo administrator / automation token)."""
        try:
            ok = health_details()[0]
        except Exception:  # noqa: BLE001  (never leak a stack trace here; failing closed is the honest answer)
            ok = False
        return JSONResponse({"status": "ok" if ok else "not_ok"}, status_code=200 if ok else 503,
                            headers={"Cache-Control": "no-store"})

    # ---- overview: the one page an on-call engineer opens first ---------------------------------
    @app.get("/api/overview")
    def overview(request: Request) -> dict[str, Any]:
        rt, _ = scope(request)
        t = now()
        w = rt.watch.status()
        inst = store.instances(ws=rt.ws)
        stale_ms = rt.cfg.verify.heartbeat_stale_ms
        flags = {}
        for name in rt.cfg.flags:
            st = w["flags"].get(name, {})
            flags[name] = {"verdict": st.get("verdict"), "requested": st.get("requested"), "checked_at": st.get("checked_at"),
                           "since": st.get("since"), "summary": st.get("summary"), "last_change": st.get("last_change"),
                           "traffic": st.get("traffic"), "error": st.get("error"), "check_ms": st.get("check_ms"),
                           "last_receipt": st.get("last_receipt")}
        deliveries = store.notifications(200, ws=rt.ws)
        incidents = [d for d in deliveries if d["event"] in INCIDENT_EVENTS]
        day = t - 86_400_000
        return {
            "workspace": {"id": rt.ws, "name": rt.name, "configured": rt.configured, "problem": rt.problem},
            "watch": {"running": w["running"], "enabled": w["enabled"], "every_ms": w["every_ms"],
                      "last_check_at": w["last_check_at"], "last_error": w["last_error"], "paused": rt.busy(),
                      "gaps": len(w["gaps"]), "gap_before_start": w["gap_before_start"], "started_at": w["started_at"]},
            "flags": flags,
            "instances": {"total": len(inst), "beating": sum(t - i["last_seen"] <= stale_ms for i in inst),
                          "services": sorted({i["service"] for i in inst}),
                          "sdks": sorted({(i.get("sdk") or {}).get("name", "unknown") for i in inst})},
            "receipts_24h": store.sweep_counts(rt.ws, day),
            "alerts_24h": {"incidents": sum(d["at"] >= day for d in incidents),
                           "delivered": sum(d["at"] >= day and d["ok"] for d in deliveries),
                           "failed": sum(d["at"] >= day and not d["ok"] for d in deliveries)},
            "recent_incidents": incidents[:8],
            "sources": {
                "verdicts": "Jetvo dry-run probes of each registered guard (control-plane checks, never counted as traffic)",
                "requested_state": "Flagsmith admin API",
                "traffic": "cumulative executed / blocked counters reported by each guard about real requests",
                "instances": "registrations + heartbeats sent by the applications",
            },
            "collected_at": t,
        }

    # ---- metrics + system (superuser: install operators, not workspace members) --------------------
    def superuser(request: Request) -> None:
        if not c.principal(request).superuser:
            raise HTTPException(403, "install-level metrics need the automation token or the Jetvo administrator")

    def esc(v: Any) -> str:
        return str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")

    @app.get("/api/health/details")
    def health_detail(request: Request) -> Response:
        """The reasons behind /api/health, for the Jetvo administrator or the automation token."""
        superuser(request)
        ok, body = health_details()
        return JSONResponse(body, status_code=200 if ok else 503, headers={"Cache-Control": "no-store"})

    @app.get("/api/metrics", response_class=PlainTextResponse)
    def metrics(request: Request) -> str:
        """Prometheus text format, for resource and health monitoring (scrape with the automation token)."""
        superuser(request)
        t = now()
        out = ["# HELP jetvo_up Jetvo API process is serving", "# TYPE jetvo_up gauge", "jetvo_up 1",
               f'jetvo_build_info{{version="{__version__}",database="{store.dialect}"}} 1',
               f"jetvo_uptime_seconds {(t - T0) / 1000:.0f}",
               f"jetvo_database_up {int(store.ping())}",
               f"jetvo_schema_version {store.schema_version()}",
               f"jetvo_watch_leader {int(spaces.leader)}",
               f"jetvo_threads {threading.active_count()}"]
        rss = _rss_bytes()
        if rss is not None:
            out.append(f"process_resident_memory_bytes {rss}")
        for rt in spaces.all():
            ws = esc(rt.ws)
            s = rt.watch.status()
            out.append(f'jetvo_watch_running{{workspace="{ws}"}} {int(s["running"])}')
            out.append(f'jetvo_workspace_configured{{workspace="{ws}"}} {int(rt.configured)}')
            if s["last_check_at"]:
                out.append(f'jetvo_watch_last_check_age_seconds{{workspace="{ws}"}} {(t - s["last_check_at"]) / 1000:.1f}')
            inst = store.instances(ws=rt.ws)
            out.append(f'jetvo_instances{{workspace="{ws}"}} {len(inst)}')
            out.append(f'jetvo_instances_stale{{workspace="{ws}"}} '
                       f'{sum(t - i["last_seen"] > rt.cfg.verify.heartbeat_stale_ms for i in inst)}')
            for flag, st in s["flags"].items():
                lab = f'workspace="{ws}",flag="{esc(flag)}"'
                for v in ("VERIFIED", "FAILED", "UNKNOWN"):
                    out.append(f'jetvo_flag_verdict{{{lab},verdict="{v}"}} {int(st.get("verdict") == v)}')
                if st.get("check_ms") is not None:
                    out.append(f"jetvo_flag_check_seconds{{{lab}}} {st['check_ms'] / 1000:.3f}")
                tr = st.get("traffic") or {}
                if tr.get("guards_reporting"):
                    out.append(f"jetvo_guard_executed_total{{{lab}}} {tr['executed_total']}")
                    out.append(f"jetvo_guard_blocked_total{{{lab}}} {tr['blocked_total']}")
                out.append(f"jetvo_guards_without_telemetry{{{lab}}} {tr.get('guards_silent', 0)}")
        return "\n".join(out) + "\n"

    @app.get("/api/system")
    def system(request: Request) -> dict[str, Any]:
        superuser(request)
        t = now()
        sessions = store.watch_sessions(50)
        disk = None
        if store.dialect == "sqlite":
            du = shutil.disk_usage(Path(store.db.sqlite_path).parent if store.db.sqlite_path != ":memory:" else ".")
            disk = {"free_bytes": du.free, "total_bytes": du.total}
        return {
            "version": __version__, "uptime_ms": t - T0, "threads": threading.active_count(), "rss_bytes": _rss_bytes(),
            "database": {"url": store.db.describe(), "dialect": store.dialect, "schema_version": store.schema_version(),
                         "up": store.ping(), "disk": disk},
            "heartbeat": {"url_set": bool(spaces.heartbeat_url), "every_s": spaces.heartbeat_every,
                          "last": spaces.last_heartbeat},
            "high_availability": spaces.ha_status(),
            "workspaces": [{"id": r.ws, "name": r.name, "configured": r.configured, "healthy": r.healthy(t),
                            "watch_running": r.watch.status()["running"], "flags": len(r.cfg.flags),
                            "instances": len(store.instances(ws=r.ws))} for r in spaces.all()],
            "watch_sessions": len(sessions), "gaps": gaps_from_sessions(sessions, 1_000)[:10],
        }
