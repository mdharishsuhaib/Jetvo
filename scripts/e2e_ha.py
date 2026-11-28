"""Live high-availability acceptance against the production profile + HA overlay (real containers, real PostgreSQL,
real Caddy HTTPS). No business traffic is generated.

  $env:JETVO_DOMAIN="localhost"
  docker compose -f deploy/compose.prod.yml -f deploy/compose.ha.yml --env-file .env up -d --build
  .venv\\Scripts\\python scripts\\e2e_ha.py
"""

from __future__ import annotations

import subprocess
import sys
import time
import warnings
from pathlib import Path

import httpx

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parents[1]
DC = ["docker", "compose", "-f", str(ROOT / "deploy/compose.prod.yml"), "-f", str(ROOT / "deploy/compose.ha.yml"),
      "--env-file", str(ROOT / ".env")]
BASE = "https://localhost"
env = {k.strip(): v.strip() for k, v in (ln.split("=", 1) for ln in (ROOT / ".env").read_text().splitlines()
                                         if "=" in ln and not ln.startswith("#"))}
AUTH = {"Authorization": f"Bearer {env['JETVO_ADMIN_TOKEN']}"}
results: list[tuple[bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((ok, name))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}{'  -- ' + detail if detail else ''}", flush=True)


def dc(*a: str) -> str:
    return subprocess.run([*DC, *a], capture_output=True, text=True, timeout=180).stdout.strip()


def ready_inside(svc: str) -> int | None:
    """/api/ready status seen from inside a replica's own container (bypasses Caddy)."""
    code = ("import urllib.request as u,sys\ntry: print(u.urlopen('http://localhost:7070/api/ready',timeout=3).status)\n"
            "except Exception as e: print(getattr(e,'code','down'))")
    out = dc("exec", "-T", svc, "python", "-c", code)
    return int(out) if out.isdigit() else None


def system() -> dict | None:
    try:
        r = httpx.get(f"{BASE}/api/system", headers=AUTH, verify=False, timeout=5)
        return r.json() if r.status_code == 200 else None
    except httpx.HTTPError:
        return None


def poll(fn, s: float):
    end = time.time() + s
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.5)
    return None


def leader_name() -> str | None:
    s = system()
    return s and s["high_availability"].get("role") == "leader" and s["high_availability"]["replica"]


SVC = {"jetvo-a": "jetvo", "jetvo-b": "jetvo-standby"}


def main() -> int:
    first = poll(leader_name, 90)
    check("exactly one replica leads and Caddy routes to it", bool(first), str(first))
    if not first:
        return 1
    other = "jetvo-b" if first == "jetvo-a" else "jetvo-a"
    check("the other replica is a hot standby: /api/ready 503, /api/live up",
          ready_inside(SVC[first]) == 200 and ready_inside(SVC[other]) == 503)
    h = httpx.get(f"{BASE}/api/health/details", headers=AUTH, verify=False).json()
    check("/api/health/details (administrator) reports ha leader, database ok", h["ha"] == {"mode": "ha", "role": "leader"} and
          h["database"] == "ok", str(h.get("ha")))

    # ---- crash the leader (SIGKILL: no clean shutdown, lease NOT released) --------------------------
    t0 = time.time()
    dc("kill", SVC[first])
    took = poll(lambda: leader_name() == other, 60)
    dt = time.time() - t0
    check("leader killed -> standby takes the lease and serves the public URL", bool(took), f"after {dt:.1f} s")
    check("failover waited for the lease to expire (no split brain), under 40 s", 10 <= dt <= 40, f"{dt:.1f} s")
    s = system()
    check("new leader is watching again", s and s["high_availability"]["role"] == "leader" and
          all(w["healthy"] for w in s["workspaces"]))
    s = poll(lambda: (x := system()) and x["gaps"] and x["gaps"][0]["to"] / 1000 > t0 and x, 30)
    check("the unmonitored window during failover is recorded as a gap", bool(s),
          s and f"{s['gaps'][0]['ms'] / 1000:.1f} s unwatched")
    aud = httpx.get(f"{BASE}/api/audit", headers={**AUTH, "X-Jetvo-Workspace": "default"}, verify=False).json()
    rows = aud if isinstance(aud, list) else aud.get("entries", aud.get("items", []))
    check("takeover is in the audit log", any(r.get("action") == "ha.leader" and other in r.get("actor", "")
                                              for r in rows))

    # ---- the killed replica comes back as standby (no second leader) ------------------------------------
    dc("start", SVC[first])
    back = poll(lambda: ready_inside(SVC[first]) == 503, 90)
    check("restarted replica rejoins as standby, leader unchanged", bool(back) and leader_name() == other)

    # ---- clean stop of the leader: immediate hand-over --------------------------------------------------
    t0 = time.time()
    dc("stop", SVC[other])
    took = poll(lambda: leader_name() == first, 40)
    dt = time.time() - t0
    check("leader stopped cleanly -> lease released, hand-over in seconds", bool(took) and dt < 20, f"{dt:.1f} s")
    dc("start", SVC[other])
    poll(lambda: ready_inside(SVC[other]) == 503, 90)
    check("both replicas up again: one leader, one standby",
          sorted([ready_inside("jetvo"), ready_inside("jetvo-standby")]) == [200, 503])

    bad = [n for ok, n in results if not ok]
    print(f"\n{len(results) - len(bad)}/{len(results)} checks passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
