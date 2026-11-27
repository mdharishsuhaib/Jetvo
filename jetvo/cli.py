"""Jetvo command line."""

from __future__ import annotations

import json
import os
import sys
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

app = typer.Typer(add_completion=False, help="Jetvo - prove your Flagsmith kill switches actually kill.")
console = Console()
COLOR = {"pass": "green", "fail": "red", "error": "yellow"}


@app.command()
def bootstrap(
    flagsmith_url: str = typer.Option("http://localhost:8000", help="Self-hosted Flagsmith base URL"),
    out: str = typer.Option(".jetvo/flagsmith.json", help="Where to write keys for services and Jetvo"),
    flag: list[str] = typer.Option(["payments_v2"], help="Flags to create (ON)"),
) -> None:
    """Create admin user, org, project, environment, server key and flags on a fresh Flagsmith."""
    from .flagsmith_admin import bootstrap as run_bootstrap

    state = run_bootstrap(flagsmith_url, out, flags=tuple(flag))
    console.print(f"[green]Flagsmith bootstrapped[/] project={state['project']} env={state['environment_key']} -> {out}")


@app.command()
def drill(
    config: str = typer.Option("jetvo.yaml", "--config", "-c"),
    flag: Optional[str] = typer.Option(None, help="Flag to drill (default: every flag in config)"),
    scenario: list[str] = typer.Option([], "--scenario", "-s", help="Scenario(s); default all from config"),
    report_dir: str = typer.Option("reports", help="Where to write JSON + HTML reports"),
    json_out: bool = typer.Option(False, "--json", help="Print the full run as JSON"),
) -> None:
    """Run emergency drills. Exit code 1 if any kill switch is not proven."""
    from pathlib import Path

    from .config import load_config
    from .engine import Drill
    from .report import save_run

    cfg = load_config(config)
    flags = [flag] if flag else list(cfg.flags)
    worst = 0

    def emit(ev: dict) -> None:
        t = ev["type"]
        if json_out:
            return
        if t == "scenario_start":
            console.rule(f"[bold]{ev['title']}")
        elif t == "armed":
            console.print("  armed: flag ON, protected operations running")
        elif t == "fault":
            console.print(f"  fault: {ev['fault']}")
        elif t == "kill":
            console.print(f"  [bold red]KILL[/] {ev['flag']} switched OFF in Flagsmith ({ev['api_ms']} ms API call)")

    for f in flags:
        run = Drill(cfg, emit=emit).run(f, scenario or None)
        jp, hp = save_run(run, Path(report_dir))
        if json_out:
            print(json.dumps(run, indent=2))
        else:
            _print_run(run)
            console.print(f"report: {hp}")
        worst = max(worst, {"pass": 0, "fail": 1, "error": 2}[run["status"]])
    raise typer.Exit(code=worst)


def _print_run(run: dict) -> None:
    t = Table(title=f"Jetvo - {run['flag']} - {run['status'].upper()}", show_lines=True)
    for col in ("Scenario", "Service", "Verdict", "Flag seen OFF", "Runs past budget", "Finding"):
        t.add_column(col, overflow="fold")
    for sc in run["scenarios"]:
        if not sc["services"]:
            t.add_row(sc["title"], "-", f"[{COLOR['error']}]ERROR[/]", "-", "-", sc.get("error", ""))
        for name, r in sc["services"].items():
            prop = "never" if r["propagation_ms"] is None else f"{r['propagation_ms']} ms"
            t.add_row(sc["title"], name, f"[{COLOR[r['verdict']]}]{r['verdict'].upper()}[/]", prop,
                      str(r["leaked_executions"]), r["finding"])
    console.print(t)


VCOLOR = {"VERIFIED": "green", "FAILED": "red", "UNKNOWN": "yellow"}
VEXIT = {"VERIFIED": 0, "FAILED": 1, "UNKNOWN": 2}


@app.command()
def verify(
    flag: str = typer.Option("payments_v2", help="Kill-switch flag to verify"),
    server: str = typer.Option("http://localhost:7070", help="Jetvo server (holds the guard registry)"),
    kill: bool = typer.Option(False, "--kill", help="Switch the flag OFF in Flagsmith first, then verify"),
    wait: Optional[float] = typer.Option(None, help="Keep re-sweeping up to N seconds until VERIFIED"),
    out: Optional[str] = typer.Option(None, help="Write the final JSON evidence receipt here"),
    json_out: bool = typer.Option(False, "--json", help="Print the receipt as JSON"),
) -> None:
    """Actively verify a kill switch. Exit code: 0 VERIFIED, 1 FAILED, 2 UNKNOWN (or Jetvo unreachable)."""
    import httpx

    base = server.rstrip("/")
    body = {"flag": flag, "kill": kill, "sync": True, "wait_ms": int(wait * 1000) if wait is not None else None}
    try:
        with httpx.Client(timeout=(wait or 30) + 60) as h:
            r = h.post(f"{base}/api/verify", json=body)
            r.raise_for_status()
            data = r.json()
            rid = data["receipt"]["id"] if "receipt" in data else data["final_sweep"]
            receipt = data.get("receipt") or h.get(f"{base}/api/sweeps/{rid}").json()
    except httpx.HTTPError as exc:
        console.print(f"[yellow]UNKNOWN[/] cannot reach Jetvo at {base}: {exc}")
        raise typer.Exit(code=2)
    if out:
        from pathlib import Path

        Path(out).write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    if json_out:
        print(json.dumps(receipt, indent=2))
    else:
        if "sweeps" in data:
            for s in data["sweeps"]:
                console.print(f"  sweep +{s['t_ms']:>6} ms  [{VCOLOR[s['verdict']]}]{s['verdict']}[/]  {s['summary']}")
        _print_receipt(receipt)
        if out:
            console.print(f"receipt: {out}")
    raise typer.Exit(code=VEXIT[receipt["verdict"]])


def _print_receipt(rc: dict) -> None:
    req = rc["requested"]
    state = {True: "ON", False: "OFF", None: "UNREADABLE"}[req.get("enabled")]
    t = Table(title=f"Jetvo verification - {rc['flag']} (Flagsmith: {state})", show_lines=True)
    for col in ("Service", "Guard", "Observed", "Probe", "Data age", "Status", "Reason"):
        t.add_column(col, overflow="fold")
    for g in rc["guards"]:
        obs = {True: "ON", False: "OFF", None: "-"}[g["observed_flag"]]
        age = "-" if g["config_age_ms"] is None else f"{g['config_age_ms'] / 1000:.1f}s"
        t.add_row(g["service"], g["guard"], obs, (g["decision"] or "no answer").upper(), age,
                  f"[{VCOLOR[g['status']]}]{g['status']}[/]", g["reason"])
    console.print(t)
    console.print(f"[bold {VCOLOR[rc['verdict']]}]{rc['verdict']}[/]  {rc['headline']}")
    console.print(f"[dim]scope: registered, instrumented Jetvo guards only | sha256 {rc['integrity']['sha256'][:16]}...[/]")


@app.command()
def guards(server: str = typer.Option("http://localhost:7070")) -> None:
    """List registered guard instances."""
    import httpx

    rows = httpx.get(f"{server.rstrip('/')}/api/registry", timeout=10).json()
    t = Table(title="Jetvo guard registry")
    for col in ("Service", "Instance", "URL", "Guards", "Heartbeat"):
        t.add_column(col)
    for i in rows:
        hb = f"{i['heartbeat_age_ms'] / 1000:.0f}s ago" + (" [yellow](stale)[/]" if i["heartbeat_stale"] else "")
        t.add_row(i["service"], i["instance_id"], i["url"], ", ".join(f"{g['name']}->{g['flag']}" for g in i["guards"]), hb)
    console.print(t)


@app.command()
def receipt(path: str, key: Optional[str] = typer.Option(None, envvar="JETVO_RECEIPT_KEY")) -> None:
    """Check a saved evidence receipt's integrity (sha256, and HMAC if a key is given)."""
    from pathlib import Path

    from .verify import check_receipt

    rc = json.loads(Path(path).read_text(encoding="utf-8"))
    res = check_receipt(rc, key)
    color = "green" if res["valid"] else "red"
    console.print(f"[{color}]{'VALID' if res['valid'] else 'TAMPERED'}[/] {res}  verdict={rc.get('verdict')} id={rc.get('id')}")
    raise typer.Exit(code=0 if res["valid"] else 1)


@app.command()
def serve(
    config: str = typer.Option("jetvo.yaml", "--config", "-c"),
    host: str = "127.0.0.1",
    port: int = 7070,
) -> None:
    """Start the Jetvo API and dashboard."""
    import uvicorn

    from .config import load_config
    from .server import create_app

    uvicorn.run(create_app(load_config(config)), host=host, port=port, log_level="warning")


@app.command()
def report(run_file: str) -> None:
    """Re-render the HTML report for a saved JSON run."""
    from pathlib import Path

    from .report import render_html

    p = Path(run_file)
    out = p.with_suffix(".html")
    out.write_text(render_html(json.loads(p.read_text())), encoding="utf-8")
    console.print(f"wrote {out}")


if __name__ == "__main__":
    sys.exit(app())
