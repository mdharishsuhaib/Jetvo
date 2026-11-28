"""Verification routes: kill-and-verify, sweeps and receipts, flag toggles, live status, chaos drills, the SPA."""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any

from fastapi import HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from .engine import SCENARIO_INFO, Drill
from .report import list_runs, load_run, render_html, save_run
from .server import STATIC, DrillRequest, ToggleRequest, VerifyRequest, now
from .store import DEFAULT_WS
from .verify import Verifier, check_receipt, verify_chain


def runtime_routes(c: Any) -> None:
    app, store, spaces, scope, audit = c.app, c.store, c.spaces, c.scope, c.audit

    @app.on_event("startup")
    def _start() -> None:
        spaces.start()

    @app.on_event("shutdown")
    def _stop() -> None:
        spaces.stop()

    def verifier(rt: Any) -> Verifier:
        if not rt.configured:
            raise HTTPException(409, rt.problem or "Flagsmith is not connected for this workspace")
        try:
            return Verifier(rt.cfg, store, ws=rt.ws)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(503, f"Flagsmith not ready: {exc}") from exc

    def need_flag(rt: Any, flag: str) -> None:
        if flag not in rt.cfg.flags:
            raise HTTPException(404, f"unknown flag {flag} in this workspace")

    # ---- verification -----------------------------------------------------
    def incident_worker(rt: Any, req: VerifyRequest) -> dict[str, Any]:
        def on(ev: dict[str, Any]) -> None:
            if ev["type"] == "kill":
                rt.live["incident"].update({"incident_id": ev["incident_id"], "kill_at": ev["at"]})
            elif ev["type"] == "sweep":
                rt.live["incident"]["sweeps"].append({"id": ev["receipt"]["id"], "verdict": ev["receipt"]["verdict"]})
        try:
            v = Verifier(rt.cfg, store, emit=on, ws=rt.ws)
            result = v.kill_and_verify(req.flag, req.wait_ms, kill=req.kill)
            rt.live["incident"].update(result, status="done")
            return result
        except Exception as exc:  # noqa: BLE001
            rt.live["incident"].update(status="error", error=str(exc)[:300])
            raise

    @app.post("/api/verify")
    def verify(req: VerifyRequest, request: Request) -> dict[str, Any]:
        rt, _ = scope(request, "operator")
        need_flag(rt, req.flag)
        audit(request, rt, "verify.kill" if req.kill else "verify.sweep", req.flag)
        if not req.kill and req.wait_ms is None:
            with rt.vlock:
                return {"receipt": verifier(rt).sweep(req.flag)}
        with rt.lock:
            inc = rt.live["incident"]
            if inc and inc.get("status") == "running":
                raise HTTPException(409, "a kill-and-verify incident is already running")
            verifier(rt)  # fail fast if Flagsmith is not reachable
            rt.live["incident"] = {"status": "running", "flag": req.flag, "kill": req.kill, "sweeps": [], "started_at": now()}
        if req.sync:
            return incident_worker(rt, req)
        threading.Thread(target=incident_worker, args=(rt, req), daemon=True).start()
        return {"status": "running"}

    @app.get("/api/verify/current")
    def verify_current(request: Request) -> dict[str, Any] | None:
        rt, _ = scope(request)
        return rt.live["incident"]

    @app.get("/api/sweeps")
    def sweeps(request: Request, limit: int = 30, flag: str | None = None, verdict: str | None = None,
               before: int | None = None) -> list[dict[str, Any]]:
        rt, _ = scope(request)
        return store.sweeps(min(limit, 500), ws=rt.ws, flag=flag, verdict=verdict, before=before)

    def _sweep(request: Request, sweep_id: str) -> dict[str, Any]:
        rt, _ = scope(request)
        r = store.sweep(sweep_id, ws=rt.ws)
        if not r:
            raise HTTPException(404)
        return r

    @app.get("/api/sweeps/{sweep_id}")
    def sweep(sweep_id: str, request: Request) -> dict[str, Any]:
        return _sweep(request, sweep_id)

    @app.get("/api/sweeps/{sweep_id}/receipt.json")
    def receipt(sweep_id: str, request: Request) -> Response:
        r = _sweep(request, sweep_id)
        return Response(json.dumps(r, indent=2), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="jetvo-receipt-{sweep_id}.json"'})

    @app.get("/api/sweeps/{sweep_id}/check")
    def check(sweep_id: str, request: Request) -> dict[str, Any]:
        return check_receipt(_sweep(request, sweep_id), os.environ.get("JETVO_RECEIPT_KEY") or None)

    @app.get("/api/chain/check")
    def chain_check(request: Request) -> dict[str, Any]:
        """Verify this workspace's whole hash chain, in sealing order."""
        rt, _ = scope(request)
        return verify_chain(store.chain(rt.ws), os.environ.get("JETVO_RECEIPT_KEY") or None)

    # ---- configuration + live state ---------------------------------------------
    @app.get("/api/config")
    def config(request: Request) -> dict[str, Any]:
        rt, _ = scope(request)
        cfg = rt.cfg
        return {
            "workspace": rt.ws,
            "flags": {k: v.model_dump() for k, v in cfg.flags.items()},
            "services": {k: {"url": v.url, "proxy": v.proxy} for k, v in cfg.services.items()},
            "scenarios": [{"name": s, "title": SCENARIO_INFO[s][0], "description": SCENARIO_INFO[s][1]} for s in cfg.scenarios],
            "flagsmith_url": cfg.flagsmith.url if rt.configured else "",
        }

    @app.get("/api/status")
    def status(request: Request) -> dict[str, Any]:
        rt, _ = scope(request)
        out: dict[str, Any] = {"services": {}, "flags": {}}
        if not rt.configured:
            return {**out, "error": rt.problem}
        if rt.ws == DEFAULT_WS and rt.cfg.services:
            try:
                d = Drill(rt.cfg)
            except Exception as exc:  # noqa: BLE001
                return {"error": f"Flagsmith not ready: {exc}", "services": {}, "flags": {}}
            for name in rt.cfg.services:
                snap = d.probe(name, since_local=now() - 3000)
                out["services"][name] = {"reachable": False} if not snap else {
                    "reachable": True, "flags": snap["flags"],
                    "rates": {op: len(v["events"]) / 3 for op, v in snap["operations"].items()}}
            admin, env, project = d.admin, d.env_key, d.project
        else:
            v = verifier(rt)
            admin, env, project = v.admin, v.env_key, v.project
        for flag in rt.cfg.flags:
            try:
                out["flags"][flag] = admin.get_flag(env, admin.feature_id(project, flag))
            except Exception as exc:  # noqa: BLE001
                out["flags"][flag] = None
                out["error"] = str(exc)[:300]
        return out

    @app.post("/api/flags/{flag}")
    def toggle(flag: str, body: ToggleRequest, request: Request) -> dict[str, Any]:
        rt, _ = scope(request, "operator")
        need_flag(rt, flag)
        v = verifier(rt)
        v.admin.set_flag(v.env_key, v.admin.feature_id(v.project, flag), body.enabled)
        audit(request, rt, "flag.set", flag, "ON" if body.enabled else "OFF")
        return {"flag": flag, "enabled": body.enabled}

    # ---- chaos drills (default workspace: needs the bundled fault-injection proxy) -------------------
    def on_event(rt: Any, ev: dict[str, Any]) -> None:
        run = rt.live["run"]
        if run is None:
            return
        ev["at"] = now()
        t = ev["type"]
        if t == "scenario_start":
            run["current"] = ev["scenario"]
            run["live"][ev["scenario"]] = {"samples": [], "phase": "arming", "result": None}
        elif t in ("armed", "fault", "kill"):
            run["live"][ev["scenario"]]["phase"] = t
            if t == "fault":
                run["live"][ev["scenario"]]["fault"] = ev["fault"]
        elif t == "sample":
            run["live"][ev["scenario"]]["samples"].append(ev["sample"])
        elif t == "scenario_result":
            run["live"][ev["scenario"]]["phase"] = "done"
            run["live"][ev["scenario"]]["result"] = {k: v for k, v in ev["result"].items() if k != "samples"}
        if t != "sample":
            run["log"].append(ev)

    def worker(rt: Any, req: DrillRequest, run_id: str) -> None:
        try:
            drill = Drill(rt.cfg, emit=lambda ev: on_event(rt, ev), run_id=run_id)
            result = drill.run(req.flag, req.scenarios)
            save_run(result)
            rt.live["run"]["status"] = result["status"]
        except Exception as exc:  # noqa: BLE001
            rt.live["run"]["status"] = "error"
            rt.live["run"]["log"].append({"type": "error", "message": str(exc), "at": now()})
        finally:
            rt.live["run"]["finished_at"] = now()

    def drills_rt(request: Request, need: str = "viewer") -> Any:
        rt, _ = scope(request, need)
        if not rt.cfg.scenarios:
            raise HTTPException(409, "chaos drills need the bundled fault-injection proxy (default workspace only)")
        return rt

    @app.post("/api/drills")
    def start(req: DrillRequest, request: Request) -> dict[str, Any]:
        rt = drills_rt(request, "operator")
        need_flag(rt, req.flag)
        audit(request, rt, "drill.start", req.flag, ",".join(req.scenarios or rt.cfg.scenarios))
        with rt.lock:
            run = rt.live["run"]
            if run and run["status"] == "running":
                raise HTTPException(409, "a drill is already running")
            run_id = time.strftime("%Y%m%d-%H%M%S")
            rt.live["run"] = {"id": run_id, "flag": req.flag, "status": "running", "current": None,
                              "scenarios": req.scenarios or list(rt.cfg.scenarios), "live": {}, "log": [],
                              "started_at": now(), "finished_at": None}
            threading.Thread(target=worker, args=(rt, req, run_id), daemon=True).start()
        return {"id": run_id}

    @app.get("/api/drills/current")
    def current(request: Request) -> dict[str, Any] | None:
        rt, _ = scope(request)
        return rt.live["run"]

    @app.get("/api/runs")
    def runs(request: Request) -> list[dict[str, Any]]:
        rt, _ = scope(request)
        return list_runs() if rt.ws == DEFAULT_WS else []

    @app.get("/api/runs/{run_id}")
    def run(run_id: str, request: Request) -> dict[str, Any]:
        drills_rt(request)
        r = load_run(run_id)
        if not r:
            raise HTTPException(404)
        return r

    @app.get("/api/runs/{run_id}/report.html", response_class=HTMLResponse)
    def report(run_id: str, request: Request) -> str:
        drills_rt(request)
        r = load_run(run_id)
        if not r:
            raise HTTPException(404)
        return render_html(r)

    from .routes_ops import ops_routes

    ops_routes(c)

    # ---- the dashboard (registered last: catch-all) ------------------------------------------------
    if STATIC.exists() and (STATIC / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")

        @app.get("/{path:path}")
        def spa(path: str) -> FileResponse:
            if path.startswith("api/"):
                raise HTTPException(404)
            f = (STATIC / path).resolve()
            inside = STATIC.resolve() in f.parents
            if path and inside and f.is_file():
                # Brand images are static: let reloads reuse the cached copy instead of re-fetching.
                headers = {"Cache-Control": "public, max-age=86400"} if f.suffix == ".webp" else None
                return FileResponse(f, headers=headers)
            return FileResponse(STATIC / "index.html")
