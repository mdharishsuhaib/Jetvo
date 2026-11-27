"""Jetvo API + dashboard server."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .config import JetvoConfig
from .engine import SCENARIO_INFO, Drill
from .report import list_runs, load_run, render_html, save_run

STATIC = Path(__file__).parent / "static"


class DrillRequest(BaseModel):
    flag: str
    scenarios: list[str] | None = None


class ToggleRequest(BaseModel):
    enabled: bool


def create_app(cfg: JetvoConfig) -> FastAPI:
    app = FastAPI(title="Jetvo")
    lock = threading.Lock()
    live: dict[str, Any] = {"run": None}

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
