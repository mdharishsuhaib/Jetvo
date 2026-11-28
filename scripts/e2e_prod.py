"""Acceptance run for the PRODUCTION profile (deploy/compose.prod.yml) running on this machine with
JETVO_DOMAIN=localhost (Caddy's local CA instead of Let's Encrypt; everything else is the real profile).

Checks: HTTPS + redirect + security headers, PostgreSQL + migrations, secure cookies, superuser-only metrics,
a workspace connected to a Flagsmith on ANOTHER network (the demo stack's, via the host), honest verdicts with
no guards registered, database outage -> 503 -> automatic reconnect, Jetvo restart -> gap + persistence,
backup -> destroy -> restore -> encrypted Flagsmith token still opens, receipt chain still valid.

It changes no Flagsmith flag and sends no application traffic.
Usage:  $env:JETVO_DOMAIN="localhost"; docker compose -f deploy/compose.prod.yml --env-file .env up -d --build
        .venv\\Scripts\\python scripts\\e2e_prod.py
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from jetvo.store import MIGRATIONS  # noqa: E402
BASE = "https://localhost"
DC = ["docker", "compose", "-f", str(ROOT / "deploy" / "compose.prod.yml"), "--env-file", str(ROOT / ".env")]
results: list[dict[str, Any]] = []


def log(m: str) -> None:
    print(time.strftime("%H:%M:%S"), m, flush=True)


def check(name: str, ok: bool, evidence: Any = None) -> bool:
    results.append({"check": name, "pass": bool(ok), "evidence": evidence, "at": time.strftime("%H:%M:%S")})
    log(("PASS " if ok else "FAIL ") + name + (f"  ·  {evidence}" if evidence is not None else ""))
    return ok


def poll(fn: Callable[[], Any], timeout: float, every: float = 2.0) -> Any:
    end, last = time.time() + timeout, None
    while time.time() < end:
        try:
            last = fn()
            if last:
                return last
        except (httpx.HTTPError, subprocess.TimeoutExpired, RuntimeError):
            pass
        time.sleep(every)
    return last


def dotenv(p: Path) -> dict[str, str]:
    return {k.strip(): v.strip() for k, v in (ln.split("=", 1) for ln in p.read_text().splitlines()
                                              if "=" in ln and not ln.lstrip().startswith("#"))}


def dc(*args: str, timeout: int = 300) -> str:
    r = subprocess.run([*DC, *args], cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    if r.returncode:
        raise RuntimeError(f"{args} failed: {r.stderr[-400:]}")
    return r.stdout


def main() -> int:
    env = dotenv(ROOT / ".env")
    # Caddy's local CA is not in this machine's trust store; on a real domain this is a Let's Encrypt cert.
    tok = {"Authorization": f"Bearer {env['JETVO_ADMIN_TOKEN']}"}
    bot = httpx.Client(base_url=BASE, verify=False, timeout=20, headers=tok)

    r = httpx.get(f"{BASE}/api/health", verify=False, timeout=10)
    check("HTTPS: /api/health through Caddy", r.status_code == 200, r.json())
    h = r.headers
    check("security headers set by the proxy", all(k in h for k in ("strict-transport-security", "content-security-policy",
                                                                     "x-frame-options", "x-content-type-options")),
          {k: h.get(k) for k in ("strict-transport-security", "x-frame-options")})
    r = httpx.get("http://localhost/", timeout=10)
    check("plain HTTP is redirected to HTTPS", r.status_code in (301, 308) and r.headers.get("location", "").startswith("https://"),
          f"{r.status_code} -> {r.headers.get('location')}")
    r = httpx.get(f"{BASE}/api/metrics", verify=False, timeout=10)
    check("metrics are not public", r.status_code == 401, r.status_code)
    m = bot.get("/api/metrics").text
    check("Jetvo runs on PostgreSQL, schema migrated", 'database="postgres"' in m and
          f"jetvo_schema_version {len(MIGRATIONS)}" in m,
          [ln for ln in m.splitlines() if ln.startswith(("jetvo_build_info", "jetvo_schema_version", "jetvo_database_up"))])
    sysinfo = bot.get("/api/system").json()
    check("system view: database url is redacted", "@" not in json.dumps(sysinfo["database"]["url"]) or
          env["JETVO_DB_PASSWORD"] not in json.dumps(sysinfo), sysinfo["database"]["url"])

    # ---- secure session cookie --------------------------------------------------------------
    s = httpx.Client(base_url=BASE, verify=False, timeout=20, headers={"X-Jetvo-CSRF": "1"})
    r = s.post("/api/auth/login", json={"user": "admin", "password": env["JETVO_ADMIN_PASSWORD"]})
    ck = r.headers.get("set-cookie", "")
    check("admin sign-in sets a Secure, HttpOnly, SameSite cookie", r.status_code == 200 and "Secure" in ck and
          "HttpOnly" in ck and "samesite=strict" in ck.lower(), ck.split(";", 1)[1].strip() if ";" in ck else ck)
    r = s.post("/api/auth/signup", json={"email": "x@y.example", "password": "0123456789ab", "workspace": "nope"})
    check("self-service sign-up is off by default in production", r.status_code == 403, r.status_code)

    # ---- a customer workspace connected to a Flagsmith on another network ----------------------
    fs = json.loads(subprocess.run(["docker", "compose", "exec", "-T", "jetvo", "cat", "/state/flagsmith.json"], cwd=ROOT,
                                   capture_output=True, text=True, check=True).stdout)
    ws = s.post("/api/workspaces", json={"name": "Acme Payments"}).json()["id"]
    s.headers["X-Jetvo-Workspace"] = ws
    body = {"url": "http://host.docker.internal:8000", "token": fs["token"], "token_type": "token", "project": fs["project"],
            "environment_key": fs["environment_key"]}
    r = s.put("/api/workspace/flagsmith", json=body)
    check("workspace connects to a Flagsmith on another network", r.status_code == 200, r.json().get("flagsmith"))
    r = s.put("/api/workspace/flags/payments_v2", json={"protected_operations": ["placeOrder"]})
    check("kill-switch policy saved", r.status_code == 200, r.text[:80])
    w = poll(lambda: (s.get("/api/watch").json()["flags"].get("payments_v2") or {}).get("checked_at") and
             s.get("/api/watch").json()["flags"]["payments_v2"], 40)
    check("watch reads the live flag from that Flagsmith", bool(w) and w.get("requested") is not None,
          w and {"requested": w.get("requested"), "verdict": w.get("verdict"), "summary": w.get("summary")})
    check("no guards registered is never VERIFIED", w is not None and w.get("verdict") != "VERIFIED",
          w and {"verdict": w.get("verdict"), "requested_on": w.get("requested")})

    # ---- database outage -> 503 -> reconnect -------------------------------------------------------
    log("stopping PostgreSQL")
    dc("stop", "jetvo-db")
    # from inside the network (what Caddy and an internal monitor see) and through Caddy (what the outside sees)
    def inner_health() -> str | None:
        o = dc("exec", "-T", "jetvo", "python", "-c",
               "import urllib.request as u,urllib.error as e\n"
               "try: print(u.urlopen('http://localhost:7070/api/health', timeout=15).status)\n"
               "except e.HTTPError as x: print(x.code, x.read().decode())", timeout=30)
        return o.strip() if o.startswith("503") else None

    inner = poll(inner_health, 45)
    check("database down -> Jetvo /api/health 503 (public body is status only)", bool(inner), inner and inner[:160])
    outer = poll(lambda: (x := httpx.get(f"{BASE}/api/health", verify=False, timeout=10)).status_code == 503 and x, 45)
    check("... and the public HTTPS URL returns that 503 (the external uptime monitor alarms)", bool(outer),
          outer and outer.json())
    r = httpx.get(f"{BASE}/api/live", verify=False, timeout=10)
    check("the API itself stays up during the outage (agents of healthy workspaces are not cut off)",
          r.status_code == 200, r.status_code)
    dc("start", "jetvo-db")
    r = poll(lambda: httpx.get(f"{BASE}/api/health", verify=False, timeout=10).status_code == 200, 120)
    check("database back -> Jetvo reconnects by itself, public URL healthy again", bool(r))
    raw = dc("exec", "-T", "jetvo-db", "psql", "-U", "jetvo", "-d", "jetvo", "-Atc",
             f"select flagsmith from workspaces where id='{ws}'")
    check("Flagsmith token is encrypted in PostgreSQL", fs["token"] not in raw and "token_enc" in raw, raw[:90] + "…")

    # ---- Jetvo restart -------------------------------------------------------------------------------
    log("killing the Jetvo process (docker kill: no clean shutdown)")
    dc("kill", "jetvo")
    time.sleep(35)                         # longer than gap_alert_ms (30 s)
    dc("start", "jetvo")
    poll(lambda: httpx.get(f"{BASE}/api/health", verify=False, timeout=5).status_code == 200, 120)
    r = s.get("/api/watch")
    check("session survives the crash (PostgreSQL)", r.status_code == 200, r.status_code)
    gap = r.json().get("gap_before_start")
    check("the unmonitored window is recorded", bool(gap) and gap["ms"] >= 30_000, gap)
    dl = s.get("/api/notifications").json()["deliveries"]
    check("watch.gap alert raised for the customer workspace", any(d["event"] == "watch.gap" for d in dl),
          [d["event"] for d in dl[:5]])

    # ---- backup -> destroy -> restore ------------------------------------------------------------
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    name = f"jetvo-{stamp}-e2e.sql.gz"
    dc("exec", "-T", "backup", "sh", "-c", f"pg_dump -h jetvo-db -U jetvo -d jetvo --no-owner | gzip > /backups/{name}")
    size = (ROOT / "deploy" / "backups" / name).stat().st_size
    check("backup written by the backup service", size > 1000, f"{name} {size} bytes")
    receipts_before = len(s.get("/api/sweeps", params={"limit": 500}).json())
    r = s.delete("/api/workspace")
    check("workspace deleted (simulated disaster)", r.status_code == 200 and
          ws not in [x["workspace"] for x in bot.get("/api/workspaces").json()])
    out = subprocess.run(["powershell", "-NoProfile", "-File", str(ROOT / "deploy" / "restore.ps1"),
                          str(ROOT / "deploy" / "backups" / name)], cwd=ROOT, capture_output=True, text=True, timeout=300)
    check("restore.ps1 completed", out.returncode == 0, (out.stdout or out.stderr).strip().splitlines()[-1:])
    poll(lambda: httpx.get(f"{BASE}/api/health", verify=False, timeout=5).status_code == 200, 120)
    s.post("/api/auth/login", json={"user": "admin", "password": env["JETVO_ADMIN_PASSWORD"]})
    back = [x["workspace"] for x in bot.get("/api/workspaces").json()]
    check("workspace is back after restore", ws in back, back)
    wsrow = s.get("/api/workspace").json()
    check("restored Flagsmith token still decrypts (same JETVO_SECRET_KEY)", wsrow.get("configured") is True,
          {"configured": wsrow.get("configured"), "problem": wsrow.get("problem"),
           "token_hint": (wsrow.get("flagsmith") or {}).get("token_hint")})
    after = len(s.get("/api/sweeps", params={"limit": 500}).json())
    check("receipts restored", after >= receipts_before, {"before": receipts_before, "after": after})
    c = s.get("/api/chain/check").json()
    check("restored receipt chain verifies", c.get("valid") is True, {k: c.get(k) for k in ("checked", "linear")})

    s.delete("/api/workspace")              # leave the install as we found it
    ok = sum(x["pass"] for x in results)
    (ROOT / "docs" / "results" / "e2e-prod-results.json").write_text(json.dumps(
        {"ran_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "profile": "deploy/compose.prod.yml, JETVO_DOMAIN=localhost",
         "passed": ok, "total": len(results), "business_traffic_generated": 0, "checks": results}, indent=2, default=str))
    log(f"{ok}/{len(results)} checks passed -> docs/results/e2e-prod-results.json")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    import warnings

    warnings.filterwarnings("ignore")
    sys.exit(main())
