"""Jetvo command line."""

from __future__ import annotations

import json
import os
import sys
import time
from typing import Any, Optional

import typer
from rich.console import Console
from rich.table import Table

app = typer.Typer(add_completion=False, help="Jetvo - prove your Flagsmith kill switches actually kill.")
console = Console()
COLOR = {"pass": "green", "fail": "red", "unknown": "yellow", "error": "yellow"}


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
        worst = max(worst, {"pass": 0, "fail": 1, "unknown": 2, "error": 2}[run["status"]])
    raise typer.Exit(code=worst)


def _print_run(run: dict) -> None:
    t = Table(title=f"Jetvo - {run['flag']} - {run['status'].upper()}", show_lines=True)
    for col in ("Scenario", "Service", "Verdict", "Flag seen OFF", "Runs past budget", "Finding"):
        t.add_column(col, overflow="fold")
    for sc in run["scenarios"]:
        if not sc["services"]:
            t.add_row(sc["title"], "-", f"[{COLOR[sc['status']]}]{sc['status'].upper()}[/]", "-", "-", sc.get("error", ""))
        for name, r in sc["services"].items():
            prop = "never" if r["propagation_ms"] is None else f"{r['propagation_ms']} ms"
            t.add_row(sc["title"], name, f"[{COLOR[r['verdict']]}]{r['verdict'].upper()}[/]", prop,
                      str(r["leaked_executions"]), r["finding"])
    console.print(t)
    if run.get("evidence"):
        style = "yellow" if run.get("traffic_source") == "ci-fixture" else "dim"
        console.print(f"[{style}]evidence source: {run['evidence']}[/]")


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
    admin_token: Optional[str] = typer.Option(None, envvar="JETVO_ADMIN_TOKEN", help="Jetvo automation token"),
    workspace: str = typer.Option("default", "--workspace", "-w", envvar="JETVO_WORKSPACE", help="Workspace id"),
) -> None:
    """Actively verify a kill switch. Exit code: 0 VERIFIED, 1 FAILED, 2 UNKNOWN (or Jetvo unreachable)."""
    import httpx

    base = server.rstrip("/")
    body = {"flag": flag, "kill": kill, "sync": True, "wait_ms": int(wait * 1000) if wait is not None else None}
    try:
        with httpx.Client(timeout=(wait or 30) + 60, headers=_auth(admin_token, workspace)) as h:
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


def _auth(admin_token: Optional[str], workspace: Optional[str] = None) -> dict:
    h = {"Authorization": f"Bearer {admin_token}"} if admin_token else {}
    if workspace:
        h["X-Jetvo-Workspace"] = workspace
    return h


def _api(server: str, admin_token: Optional[str], method: str, path: str, workspace: Optional[str] = None, **kw) -> Any:
    import httpx

    r = httpx.request(method, f"{server.rstrip('/')}{path}", headers=_auth(admin_token, workspace), timeout=15, **kw)
    if r.status_code == 401:
        console.print("[red]401[/] Jetvo refused the request: set JETVO_ADMIN_TOKEN (see .env) or pass --admin-token")
        raise typer.Exit(code=2)
    if r.status_code >= 400:
        console.print(f"[red]{r.status_code}[/] {r.text}")
        raise typer.Exit(code=1)
    return r.json()


ADMIN = typer.Option(None, "--admin-token", envvar="JETVO_ADMIN_TOKEN", help="Jetvo automation token")
SERVER = typer.Option("http://localhost:7070", "--server", help="Jetvo server")
WS = typer.Option("default", "--workspace", "-w", envvar="JETVO_WORKSPACE", help="Workspace id")


@app.command()
def guards(server: str = SERVER, admin_token: Optional[str] = ADMIN, workspace: str = WS) -> None:
    """List registered guard instances."""
    rows = _api(server, admin_token, "GET", "/api/registry", workspace)
    t = Table(title="Jetvo guard registry")
    for col in ("Service", "Instance", "URL", "SDK", "Guards", "Heartbeat"):
        t.add_column(col)
    for i in rows:
        hb = f"{i['heartbeat_age_ms'] / 1000:.0f}s ago" + (" [yellow](stale)[/]" if i["heartbeat_stale"] else "")
        sdk = (i.get("sdk") or {}).get("name", "-")
        t.add_row(i["service"], i["instance_id"], i["url"], sdk, ", ".join(f"{g['name']}->{g['flag']}" for g in i["guards"]), hb)
    console.print(t)


cred = typer.Typer(help="Application credentials: one per connected application, rotatable and revocable.")
app.add_typer(cred, name="credentials")


@cred.command("create")
def cred_create(service: str = typer.Option(..., help="Service name the application registers as"),
                label: str = typer.Option("", help="Human label, e.g. 'shop-node production'"),
                server: str = SERVER, admin_token: Optional[str] = ADMIN, workspace: str = WS) -> None:
    """Create a credential. The secret is printed once and never stored by Jetvo."""
    c = _api(server, admin_token, "POST", "/api/credentials", workspace, json={"service": service, "label": label})
    console.print(f"credential [bold]{c['id']}[/] for service [bold]{c['service']}[/] in workspace [bold]{c.get('workspace', workspace)}[/]")
    console.print("JETVO_APP_TOKEN (shown once, store it in the application's secret store):")
    print(c["token"])


@cred.command("list")
def cred_list(server: str = SERVER, admin_token: Optional[str] = ADMIN, workspace: str = WS) -> None:
    rows = _api(server, admin_token, "GET", "/api/credentials", workspace)
    t = Table(title="Jetvo application credentials")
    for col in ("Id", "Service", "Label", "State", "Instances", "Last used"):
        t.add_column(col)
    for c in rows:
        state = "active" if c["active"] else "revoked" if c["revoked_at"] else "expired"
        used = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(c["last_used_at"] / 1000)) if c["last_used_at"] else "never"
        t.add_row(c["id"], c["service"], c["label"], state, str(c["instances"]), used)
    console.print(t)


@cred.command("rotate")
def cred_rotate(cid: str, grace: int = typer.Option(300, help="Seconds the old secret keeps working"),
                server: str = SERVER, admin_token: Optional[str] = ADMIN, workspace: str = WS) -> None:
    c = _api(server, admin_token, "POST", f"/api/credentials/{cid}/rotate", workspace, json={"grace_seconds": grace})
    console.print(f"new credential [bold]{c['id']}[/] replaces {cid}; old secret valid for {grace}s more")
    print(c["token"])


@cred.command("revoke")
def cred_revoke(cid: str, server: str = SERVER, admin_token: Optional[str] = ADMIN, workspace: str = WS) -> None:
    _api(server, admin_token, "DELETE", f"/api/credentials/{cid}", workspace)
    console.print(f"revoked {cid}: instances using it can no longer register or heartbeat")


@app.command("reset-2fa")
def reset_2fa(user: str = typer.Argument(..., help="Email or user name, e.g. admin"),
              yes: bool = typer.Option(False, "--yes", help="Don't ask for confirmation")) -> None:
    """Turn off two-factor for an account that lost its authenticator, and end all its sessions.

    Works only with direct access to Jetvo's database (run it on the server, e.g.
    `docker exec -it jetvo-laptop-jetvo-1 jetvo reset-2fa admin`). There is deliberately no HTTP route for this."""
    from .store import Store

    store = Store()
    u = store.user_by_email(user.strip())
    if not u:
        console.print(f"[red]no such account: {user}[/]")
        raise typer.Exit(1)
    if not u.get("totp_enc"):
        console.print(f"{u['email']}: two-factor is already off; nothing changed")
        return
    if not yes and not typer.confirm(f"Turn off two-factor for {u['email']} and sign it out everywhere?"):
        raise typer.Exit(1)
    store.set_totp(u["id"], None)
    store.drop_user_sessions(u["id"])
    store.audit(int(time.time() * 1000), "server console", "2fa.reset", u["id"], u["email"], "local")
    console.print(f"two-factor is OFF for {u['email']}; all its sessions ended. Sign in at the local address and "
                  "enrol again before using the public URL.")


@app.command()
def workspaces(server: str = SERVER, admin_token: Optional[str] = ADMIN) -> None:
    """List workspaces you can access."""
    rows = _api(server, admin_token, "GET", "/api/workspaces")
    t = Table(title="Jetvo workspaces")
    for col in ("Id", "Name", "Role"):
        t.add_column(col)
    for w in rows:
        t.add_row(w["workspace"], w["name"], w["role"])
    console.print(t)


@app.command()
def migrate() -> None:
    """Apply pending database migrations (JETVO_DATABASE_URL or JETVO_DB) and print the schema version."""
    from .store import Store

    s = Store()
    console.print(f"{s.db.describe()} schema version {s.schema_version()} (up to date)")


@app.command("db-copy")
def db_copy(source: str = typer.Option(..., help="SQLite file to copy from, e.g. reports/jetvo.db"),
            target: str = typer.Option(..., envvar="JETVO_DATABASE_URL", help="postgresql://... to copy into")) -> None:
    """Move an existing SQLite install to PostgreSQL: every row, every table, hash chains unchanged."""
    from .store import SCOPED, Store

    src, dst = Store(source), Store(url=target)
    tables = list(SCOPED) + ["workspaces", "users", "memberships", "invites", "sessions", "watch_sessions"]
    if any(dst.db.one(f"select count(*) n from {t}")["n"] for t in ("sweeps", "instances", "watch_sessions")):
        console.print("[red]target already has data[/]: db-copy only fills an empty PostgreSQL database")
        raise typer.Exit(code=1)
    for t in tables:
        rows = src.db.all(f"select * from {t}")
        if not rows:
            continue
        cols = list(rows[0].keys())
        ph = ",".join("?" * len(cols))
        with dst.db as db:
            for r in rows:
                db.execute(f"insert into {t}({','.join(cols)}) values({ph}) on conflict do nothing", [r[c] for c in cols])
        if t in ("audit_log", "notifications", "watch_sessions"):   # keep new ids after the copied ones
            dst.db.execute(f"select setval(pg_get_serial_sequence('{t}','id'), (select max(id) from {t}))")
        console.print(f"  {t}: {len(rows)} rows")
    console.print(f"[green]copied[/] {source} -> {dst.db.describe()}")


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

    # proxy_headers=False: uvicorn must not rewrite the client address from X-Forwarded-For on its own. Jetvo
    # believes forwarding headers only from JETVO_TRUSTED_PROXIES (server.peer_info).
    uvicorn.run(create_app(load_config(config)), host=host, port=port, log_level="warning", proxy_headers=False)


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
