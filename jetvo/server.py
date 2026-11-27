"""Jetvo API + dashboard server."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException, Response
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .config import JetvoConfig
from .engine import SCENARIO_INFO, Drill
from .report import list_runs, load_run, render_html, save_run
from .store import Store
from .verify import Verifier, check_receipt

STATIC = Path(__file__).parent / "static"


class DrillRequest(BaseModel):
    flag: str
    scenarios: list[str] | None = None


class ToggleRequest(BaseModel):
    enabled: bool


class VerifyRequest(BaseModel):
    flag: str
    kill: bool = False            # activate the kill switch in Flagsmith first
    wait_ms: int | None = None    # with kill: keep sweeping until VERIFIED or this elapses (default: propagation budget)
    sync: bool = False            # with kill: block until the incident finishes (CLI)


class Registration(BaseModel):
    instance_id: str
    service: str
    url: str
    guards: list[dict[str, str]] = []
    started_at: int | None = None


def create_app(cfg: JetvoConfig) -> FastAPI:
    app = FastAPI(title="Jetvo")
    lock = threading.Lock()
    live: dict[str, Any] = {"run": None, "incident": None}
    store = Store()
    token = os.environ.get("JETVO_TOKEN", "")
    vlock = threading.Lock()

    def verifier() -> Verifier:
        try:
            return Verifier(cfg, store)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(503, f"Flagsmith not ready: {exc}") from exc

    def check_token(x: str | None) -> None:
        if token and x != token:
            raise HTTPException(401, "bad Jetvo token")

    # ---- guard registry ---------------------------------------------------
    @app.post("/api/registry")
    def register(reg: Registration, x_jetvo_token: str | None = Header(None)) -> dict[str, Any]:
        check_token(x_jetvo_token)
        store.register(reg.model_dump(), int(time.time() * 1000))
        return {"ok": True}

    @app.get("/api/registry")
    def registry() -> list[dict[str, Any]]:
        now = int(time.time() * 1000)
        stale = cfg.verify.heartbeat_stale_ms
        return [{**i, "heartbeat_age_ms": now - i["last_seen"], "heartbeat_stale": now - i["last_seen"] > stale}
                for i in store.instances()]

    @app.delete("/api/registry/{instance_id}")
    def forget(instance_id: str) -> dict[str, Any]:
        if not store.forget(instance_id):
            raise HTTPException(404)
        return {"ok": True}

    @app.post("/api/instances/{instance_id}/resync")
    def resync(instance_id: str) -> dict[str, Any]:
        inst = next((i for i in store.instances() if i["instance_id"] == instance_id), None)
        if not inst:
            raise HTTPException(404)
        try:
            r = httpx.post(f"{inst['url'].rstrip('/')}/jetvo/refresh", timeout=10,
                           headers={"X-Jetvo-Token": token} if token else {})
            r.raise_for_status()
            return r.json()
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"resync failed: {type(exc).__name__}") from exc

    # ---- verification -----------------------------------------------------
    def incident_worker(req: VerifyRequest) -> dict[str, Any]:
        def on(ev: dict[str, Any]) -> None:
            if ev["type"] == "kill":
                live["incident"].update({"incident_id": ev["incident_id"], "kill_at": ev["at"]})
            elif ev["type"] == "sweep":
                live["incident"]["sweeps"].append({"id": ev["receipt"]["id"], "verdict": ev["receipt"]["verdict"]})
        try:
            v = Verifier(cfg, store, emit=on)
            result = v.kill_and_verify(req.flag, req.wait_ms, kill=req.kill)
            live["incident"].update(result, status="done")
            return result
        except Exception as exc:  # noqa: BLE001
            live["incident"].update(status="error", error=str(exc)[:300])
            raise

    @app.post("/api/verify")
    def verify(req: VerifyRequest) -> dict[str, Any]:
        if req.flag not in cfg.flags:
            raise HTTPException(404, f"unknown flag {req.flag}")
        if not req.kill and req.wait_ms is None:
            with vlock:
                return {"receipt": verifier().sweep(req.flag)}
        with lock:
            inc = live["incident"]
            if inc and inc.get("status") == "running":
                raise HTTPException(409, "a kill-and-verify incident is already running")
            verifier()  # fail fast if Flagsmith is not reachable
            live["incident"] = {"status": "running", "flag": req.flag, "kill": req.kill, "sweeps": [],
                                "started_at": int(time.time() * 1000)}
        if req.sync:
            return incident_worker(req)
        threading.Thread(target=incident_worker, args=(req,), daemon=True).start()
        return {"status": "running"}

    @app.get("/api/verify/current")
    def verify_current() -> dict[str, Any] | None:
        return live["incident"]

    @app.get("/api/sweeps")
    def sweeps(limit: int = 30) -> list[dict[str, Any]]:
        return store.sweeps(limit)

    @app.get("/api/sweeps/{sweep_id}")
    def sweep(sweep_id: str) -> dict[str, Any]:
        r = store.sweep(sweep_id)
        if not r:
            raise HTTPException(404)
        return r

    @app.get("/api/sweeps/{sweep_id}/receipt.json")
    def receipt(sweep_id: str) -> Response:
        r = store.sweep(sweep_id)
        if not r:
            raise HTTPException(404)
        return Response(json.dumps(r, indent=2), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="jetvo-receipt-{sweep_id}.json"'})

    @app.get("/api/sweeps/{sweep_id}/check")
    def check(sweep_id: str) -> dict[str, Any]:
        r = store.sweep(sweep_id)
        if not r:
            raise HTTPException(404)
        return check_receipt(r, os.environ.get("JETVO_RECEIPT_KEY") or None)

    def on_event(ev: dict[str, Any]) -> None:
        run = live["run"]
        if run is None:
            return
        ev["at"] = int(time.time() * 1000)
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

    def worker(req: DrillRequest, run_id: str) -> None:
        try:
            drill = Drill(cfg, emit=on_event, run_id=run_id)
            result = drill.run(req.flag, req.scenarios)
            save_run(result)
            live["run"]["status"] = result["status"]
        except Exception as exc:  # noqa: BLE001
            live["run"]["status"] = "error"
            live["run"]["log"].append({"type": "error", "message": str(exc), "at": int(time.time() * 1000)})
        finally:
            live["run"]["finished_at"] = int(time.time() * 1000)

    @app.get("/api/config")
    def config() -> dict[str, Any]:
        return {
            "flags": {k: v.model_dump() for k, v in cfg.flags.items()},
            "services": {k: {"url": v.url, "proxy": v.proxy} for k, v in cfg.services.items()},
            "scenarios": [{"name": s, "title": SCENARIO_INFO[s][0], "description": SCENARIO_INFO[s][1]} for s in cfg.scenarios],
            "flagsmith_url": cfg.flagsmith.url,
        }

    @app.get("/api/status")
    def status() -> dict[str, Any]:
        out: dict[str, Any] = {"services": {}, "flags": {}}
        try:
            d = Drill(cfg)
        except Exception as exc:  # noqa: BLE001
            return {"error": f"Flagsmith not ready: {exc}", "services": {}, "flags": {}}
        for name in cfg.services:
            snap = d.probe(name, since_local=int(time.time() * 1000) - 3000)
            if not snap:
                out["services"][name] = {"reachable": False}
                continue
            out["services"][name] = {
                "reachable": True,
                "flags": snap["flags"],
                "rates": {op: len(v["events"]) / 3 for op, v in snap["operations"].items()},
            }
        for flag in cfg.flags:
            try:
                out["flags"][flag] = d.admin.get_flag(d.env_key, d.admin.feature_id(d.project, flag))
            except Exception as exc:  # noqa: BLE001
                out["flags"][flag] = None
                out["error"] = str(exc)
        return out

    @app.post("/api/flags/{flag}")
    def toggle(flag: str, body: ToggleRequest) -> dict[str, Any]:
        d = Drill(cfg)
        d.admin.set_flag(d.env_key, d.admin.feature_id(d.project, flag), body.enabled)
        return {"flag": flag, "enabled": body.enabled}

    @app.post("/api/drills")
    def start(req: DrillRequest) -> dict[str, Any]:
        if req.flag not in cfg.flags:
            raise HTTPException(404, f"unknown flag {req.flag}")
        with lock:
            run = live["run"]
            if run and run["status"] == "running":
                raise HTTPException(409, "a drill is already running")
            run_id = time.strftime("%Y%m%d-%H%M%S")
            live["run"] = {"id": run_id, "flag": req.flag, "status": "running", "current": None,
                           "scenarios": req.scenarios or list(cfg.scenarios), "live": {}, "log": [],
                           "started_at": int(time.time() * 1000), "finished_at": None}
            threading.Thread(target=worker, args=(req, run_id), daemon=True).start()
        return {"id": run_id}

    @app.get("/api/drills/current")
    def current() -> dict[str, Any] | None:
        return live["run"]

    @app.get("/api/runs")
    def runs() -> list[dict[str, Any]]:
        return list_runs()

    @app.get("/api/runs/{run_id}")
    def run(run_id: str) -> dict[str, Any]:
        r = load_run(run_id)
        if not r:
            raise HTTPException(404)
        return r

    @app.get("/api/runs/{run_id}/report.html", response_class=HTMLResponse)
    def report(run_id: str) -> str:
        r = load_run(run_id)
        if not r:
            raise HTTPException(404)
        return render_html(r)

    if STATIC.exists() and (STATIC / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")

        @app.get("/{path:path}")
        def spa(path: str) -> FileResponse:
            f = (STATIC / path).resolve()
            inside = STATIC.resolve() in f.parents
            return FileResponse(f if path and inside and f.is_file() else STATIC / "index.html")

    return app
