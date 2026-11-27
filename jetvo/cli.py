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
