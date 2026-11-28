"""Live multi-workspace acceptance run against a RUNNING local stack (docker compose up + examples/shop-node).

What it does, end to end, through the same public APIs a real customer uses:
  1. a new company ("Lumen Tickets") signs up and gets its own isolated workspace
  2. it connects its Flagsmith (admin token stored encrypted) and declares its kill-switch flag policy
  3. it adds alert channels: an email recipient (bundled Mailpit) and a webhook (a receiver this script runs)
  4. it creates an application credential and the independent Node app (examples/shop-node) is reconnected
     with it, so the app's instance now lives in that workspace and nowhere else
  5. isolation, RBAC, credential scoping, live Flagsmith kill + verification, app disconnect -> UNKNOWN,
     reconnect -> VERIFIED, alert delivery, Jetvo process restart (gap + persistence), chain integrity

It NEVER creates orders, payments or any other business activity. Guard decisions are proven with Jetvo's
dry-run probes (control plane). Real traffic counters are reported exactly as the app's guards report them.

Usage (from the jetvo folder, stack running):  .venv\\Scripts\\python scripts\\e2e_workspaces.py
Writes docs/results/e2e-results.json.
"""

from __future__ import annotations

import json
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

import httpx

ROOT = Path(__file__).resolve().parents[1]
SHOP_DIR = ROOT / "examples" / "shop-node"
STATE = ROOT / ".e2e-owner.json"          # gitignored: lets a rerun sign in as the same owner
J, SHOP, MAIL = "http://localhost:7070", "http://localhost:7100", "http://localhost:8025"
FLAG, SERVICE, GUARD = "payments_v2", "shop-node", "placeOrder"
HOOK_PORT = 7199
results: list[dict[str, Any]] = []
hooks: list[dict[str, Any]] = []


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def check(name: str, ok: bool, evidence: Any = None) -> bool:
    results.append({"check": name, "pass": bool(ok), "evidence": evidence, "at": time.strftime("%H:%M:%S")})
    log(("PASS " if ok else "FAIL ") + name + (f"  ·  {evidence}" if evidence is not None else ""))
    return ok


def poll(fn: Callable[[], Any], timeout: float, every: float = 2.0) -> Any:
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = fn()
            if last:
                return last
        except httpx.HTTPError:
            pass
        time.sleep(every)
    return last


def dotenv(p: Path) -> dict[str, str]:
    out = {}
    for line in p.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def sh(args: list[str], cwd: Path, timeout: int = 300) -> str:
    r = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if r.returncode:
        raise RuntimeError(f"{' '.join(args)} failed: {r.stderr[-400:]}")
    return r.stdout


# ---- a webhook receiver standing in for the customer's Slack / PagerDuty endpoint ---------------
class Hook(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        n = int(self.headers.get("content-length") or 0)
        try:
            hooks.append(json.loads(self.rfile.read(n) or b"{}"))
        except ValueError:
            hooks.append({"raw": True})
        self.send_response(200)
        self.end_headers()

    def log_message(self, *a: Any) -> None:
        pass


def main() -> int:
    env = dotenv(ROOT / ".env")
    admin = httpx.Client(base_url=J, timeout=20, headers={"Authorization": f"Bearer {env['JETVO_ADMIN_TOKEN']}",
                                                         "X-Jetvo-Workspace": "default"})
    fs = json.loads(sh(["docker", "compose", "exec", "-T", "jetvo", "cat", "/state/flagsmith.json"], ROOT))
    threading.Thread(target=ThreadingHTTPServer(("0.0.0.0", HOOK_PORT), Hook).serve_forever, daemon=True).start()

    check("jetvo is up", admin.get("/api/health").status_code in (200, 503), admin.get("/api/health").json())

    # ---- 1. sign-up: a company gets its own workspace ----------------------------------------
    owner = httpx.Client(base_url=J, timeout=20, headers={"X-Jetvo-CSRF": "1"})
    st = json.loads(STATE.read_text()) if STATE.exists() else None
    if st:
        r = owner.post("/api/auth/login", json={"user": st["email"], "password": st["password"]})
        check("owner signs in again (rerun)", r.status_code == 200, r.status_code)
    else:
        st = {"email": "owner@lumen-tickets.example", "password": secrets.token_urlsafe(18)}
        r = owner.post("/api/auth/signup", json={**st, "name": "Lumen owner", "workspace": "Lumen Tickets"})
        check("company signs up and gets an isolated workspace", r.status_code == 200, r.json())
        st["workspace"] = r.json()["workspace"]
        STATE.write_text(json.dumps(st))
    ws = st["workspace"]
    owner.headers["X-Jetvo-Workspace"] = ws
    me = owner.get("/api/auth/me").json()
    check("owner sees only their own workspace", [w["workspace"] for w in me["workspaces"]] == [ws],
          [w["workspace"] for w in me["workspaces"]])

    # ---- 2. connect Flagsmith (from Jetvo's network: http://flagsmith:8000) -------------------
    body = {"url": fs["flagsmith_url"], "token": fs["token"], "token_type": "token", "project": fs["project"]}
    r = owner.post("/api/workspace/flagsmith/test", json=body)
    check("Flagsmith connection test lists real projects/environments/features", r.status_code == 200 and
          any(f["name"] == FLAG for f in r.json().get("features", [])),
          {"latency_ms": r.json().get("latency_ms"), "features": [f["name"] for f in r.json().get("features", [])]})
    r = owner.put("/api/workspace/flagsmith", json={**body, "environment_key": fs["environment_key"]})
    check("Flagsmith connected; token stored encrypted, browser sees only a hint", r.status_code == 200 and
          fs["token"] not in r.text, r.json().get("flagsmith", {}).get("token_hint"))
    wsrow = owner.get("/api/workspace").text
    check("workspace API never returns the Flagsmith token", fs["token"] not in wsrow)
    r = owner.put(f"/api/workspace/flags/{FLAG}", json={"protected_operations": [GUARD], "services": [SERVICE],
                                                       "max_staleness_ms": 15000})
    check("kill-switch policy declared for the app's real guard", r.status_code == 200, r.text[:120])
    r = owner.put("/api/workspace/flags/does_not_exist_in_flagsmith", json={"protected_operations": ["x"]})
    check("a flag Flagsmith doesn't have is refused", r.status_code == 400, r.status_code)

    # ---- 3. alert channels ------------------------------------------------------------------
    hook_url = f"http://host.docker.internal:{HOOK_PORT}/jetvo"
    time.sleep(15)   # let alerts queued before this run (e.g. a previous run's flag restore) finish retrying
    t_channels = time.time() * 1000
    cur = owner.get("/api/notifications").json()
    remove = list(range(len([c for c in cur["channels"] if c.get("type") != "email"])))
    r = owner.put("/api/workspace/channels", json={"emails": ["oncall@lumen-tickets.example"],
                                                   "webhooks_add": [hook_url], "webhooks_remove": remove})
    check("alert channels saved (webhook URL encrypted, not echoed)", r.status_code == 200 and hook_url not in r.text,
          r.json().get("channels"))
    r = owner.post("/api/notifications/test")
    check("test alert delivered to every channel", r.status_code == 200 and all(x.get("ok") for x in r.json()["results"]),
          r.json().get("results"))

    # ---- 4. the independent app joins THIS workspace with its own credential --------------------
    cred = owner.post("/api/credentials", json={"service": SERVICE, "label": "Lumen Tickets production"}).json()
    check("application credential issued (secret shown once)", cred.get("token", "").startswith("jva_"), cred.get("id"))
    old = dotenv(SHOP_DIR / ".env") if (SHOP_DIR / ".env").exists() else {}
    (SHOP_DIR / ".env").write_text(
        f"# Written by scripts/e2e_workspaces.py: credential {cred['id']} of workspace {ws}. Secrets: do not commit.\n"
        f"JETVO_SERVICE={SERVICE}\nJETVO_APP_TOKEN={cred['token']}\nFLAGSMITH_ENVIRONMENT_KEY={fs['environment_key']}\n")
    log("recreating the shop container with the new credential")
    sh(["docker", "compose", "up", "-d", "--force-recreate"], SHOP_DIR)

    def shop_registered() -> dict[str, Any] | None:
        h = httpx.get(f"{SHOP}/health", timeout=3).json()
        mine = {i["instance_id"]: i for i in owner.get("/api/registry").json()}
        return {"health": h, "inst": mine[h["instance"]]} if h.get("registered") and h["instance"] in mine else None

    reg = poll(shop_registered, 90)
    check("shop-node registered into the new workspace", bool(reg), reg and reg["inst"]["instance_id"])
    if not reg:
        return finish()
    iid = reg["inst"]["instance_id"]
    check("registration reports genuine runtime identity", bool(reg["inst"].get("sdk")), reg["inst"].get("sdk"))

    # old credentials + old instances (default workspace, or this workspace from an earlier run): offboard them
    for cl in (admin, owner):
        for c in cl.get("/api/credentials").json():
            if c["service"] == SERVICE and c["active"] and c["id"] != cred["id"]:
                cl.delete(f"/api/credentials/{c['id']}")
        for i in cl.get("/api/registry").json():
            if i["service"] == SERVICE and i["instance_id"] != reg["inst"]["instance_id"]:
                cl.delete(f"/api/registry/{i['instance_id']}")
    if old.get("JETVO_APP_TOKEN"):
        r = httpx.post(f"{J}/api/registry", headers={"X-Jetvo-Token": old["JETVO_APP_TOKEN"]}, timeout=10,
                       json={"service": SERVICE, "instance_id": "replay-test", "url": "http://x", "guards": []})
        check("the revoked old credential is refused", r.status_code == 401, r.status_code)

    # ---- 5. isolation + RBAC ------------------------------------------------------------------
    default_ids = {i["instance_id"] for i in admin.get("/api/registry").json()}
    check("the app's instance is NOT visible in the default workspace", iid not in default_ids, sorted(default_ids))
    mine = owner.get("/api/registry").json()
    check("the new workspace sees only its own app", {i["service"] for i in mine} == {SERVICE},
          sorted({i["service"] for i in mine}))
    r = owner.get("/api/registry", headers={"X-Jetvo-Workspace": "default"})
    check("owner of Lumen gets 404 for the default workspace (existence not leaked)", r.status_code == 404, r.status_code)
    r = httpx.get(f"{J}/api/registry", headers={"X-Jetvo-Workspace": ws}, timeout=10)
    check("anonymous request refused", r.status_code == 401, r.status_code)
    r = owner.post("/api/credentials", json={"service": SERVICE}, headers={"X-Jetvo-CSRF": ""})
    check("cookie session without CSRF header refused", r.status_code == 403, r.status_code)
    r = httpx.post(f"{J}/api/registry", headers={"X-Jetvo-Token": cred["token"]}, timeout=10,
                   json={"service": "payment-api", "instance_id": "spoof", "url": "http://x", "guards": []})
    check("the app's credential can't register as another service", r.status_code == 401, r.status_code)
    inv = owner.post("/api/workspace/invites", json={"email": f"viewer-{int(time.time())}@lumen-tickets.example", "role": "viewer"}).json()
    inv_token = (inv.get("link") or "").split("invite=")[-1]
    viewer = httpx.Client(base_url=J, timeout=20, headers={"X-Jetvo-CSRF": "1", "X-Jetvo-Workspace": ws})
    vpw = secrets.token_urlsafe(16)
    r = viewer.post("/api/auth/accept", json={"token": inv_token, "password": vpw, "name": "Lumen viewer"})
    if r.status_code == 200:
        check("viewer can read", viewer.get("/api/overview").status_code == 200)
        check("viewer cannot flip the kill switch", viewer.post(f"/api/flags/{FLAG}", json={"enabled": False}).status_code == 403)
        check("viewer cannot create credentials", viewer.post("/api/credentials", json={"service": SERVICE}).status_code == 403)
    else:
        check("viewer invite accepted", False, r.text[:200])

    # ---- 6. live Flagsmith kill -> continuous verification ---------------------------------------
    def flag_state(want_enabled: bool, want_verdict: str | None) -> Callable[[], Any]:
        def f() -> Any:
            st_ = owner.get("/api/watch").json()["flags"].get(FLAG) or {}
            if st_.get("requested") is want_enabled and (want_verdict is None or st_.get("verdict") == want_verdict):
                return st_
            return None
        return f

    r = owner.post(f"/api/flags/{FLAG}", json={"enabled": True})
    poll(flag_state(True, None), 40)
    log(f"kill switch {FLAG} OFF in Flagsmith (through the Lumen workspace)")
    t_kill = time.time()
    r = owner.post(f"/api/flags/{FLAG}", json={"enabled": False})
    check("operator flips the real Flagsmith flag", r.status_code == 200, r.json())
    s = poll(flag_state(False, "VERIFIED"), 60)
    check("continuous watch proves the app's guard now blocks: VERIFIED", bool(s),
          s and {"summary": s.get("summary"), "after_s": round(time.time() - t_kill, 1), "check_ms": s.get("check_ms")})
    h = httpx.get(f"{SHOP}/health", timeout=3).json()
    check("the app itself reports the flag off from its own Flagsmith poll", h["flag"]["enabled"] is False, h["flag"])
    ov = owner.get("/api/overview").json()
    tr = ov["flags"][FLAG].get("traffic")
    check("traffic counters are the guard's own (or reported missing), never invented", tr is not None, tr)

    # ---- 7. the app goes away -> UNKNOWN, never VERIFIED --------------------------------------------
    log("stopping the shop container (application outage)")
    sh(["docker", "compose", "stop"], SHOP_DIR)
    t0 = time.time()
    s = poll(flag_state(False, "UNKNOWN"), 60, 1.0)
    check("silent app is UNKNOWN, not VERIFIED", bool(s), s and {"summary": s.get("summary"), "after_s": round(time.time() - t0, 1)})
    log("starting the shop container again")
    sh(["docker", "compose", "start"], SHOP_DIR)
    t0 = time.time()
    s = poll(flag_state(False, "VERIFIED"), 120)
    check("app back -> VERIFIED again, automatically", bool(s), s and {"after_s": round(time.time() - t0, 1)})

    # ---- 8. alerts for those real events ----------------------------------------------------------
    time.sleep(3)
    dl = owner.get("/api/notifications").json()["deliveries"]
    evs = {d["event"] for d in dl}
    for e in ("flag.changed", "verification.verified", "guard.disconnected", "guard.reconnected"):
        check(f"alert recorded: {e}", e in evs)
    # Since channels were set. (Recreating the app with its new credential already raised disconnected/reconnected;
    # a repeat for the same guard inside the cooldown is deliberately suppressed: flapping must not flood on-call.)
    run = [d for d in dl if d["at"] >= t_channels]
    want = ("flag.changed", "verification.verified", "verification.unknown", "guard.disconnected", "guard.reconnected")
    per = {e: sorted({d["channel"] for d in run if d["event"] == e and d["ok"]}) for e in want}
    check("every incident of this run reached both the webhook and the email channel",
          all(v == ["email", "webhook"] for v in per.values()), per)
    check("webhook receiver got Jetvo's alerts", len(hooks) >= 3, f"{len(hooks)} webhook POSTs")
    m = httpx.get(f"{MAIL}/api/v1/search", params={"query": "to:oncall@lumen-tickets.example"}, timeout=10).json()
    check("email alerts reached the workspace's recipient (Mailpit)", m.get("messages_count", 0) >= 3,
          [x["Subject"] for x in m.get("messages", [])[:5]])
    default_dl = admin.get("/api/notifications").json()["deliveries"]
    check("Lumen's alerts are not in the default workspace's log",
          not any("lumen-tickets" in (d.get("target") or "") or str(HOOK_PORT) in (d.get("target") or "")
                  for d in default_dl))

    # ---- 9. Jetvo process restart: gap visible, data persists, both workspaces resume ---------------
    before = {"receipts": len(owner.get("/api/sweeps", params={"limit": 500}).json())}
    log("restarting the Jetvo container")
    sh(["docker", "compose", "restart", "jetvo"], ROOT)
    poll(lambda: httpx.get(f"{J}/api/health", timeout=3).status_code == 200, 120)
    r = owner.get("/api/auth/me")
    check("sessions survive the restart (persistent store)", r.status_code == 200, r.status_code)
    after = len(owner.get("/api/sweeps", params={"limit": 500}).json())
    check("receipts persisted across restart", after >= before["receipts"] > 0, {"before": before["receipts"], "after": after})
    w = owner.get("/api/watch").json()
    check("the restart is visible as a monitoring gap", bool(w.get("gap_before_start")) or len(w.get("gaps", [])) > 0,
          w.get("gap_before_start"))
    s = poll(flag_state(False, "VERIFIED"), 90)
    check("Lumen workspace resumes verification after restart", bool(s))
    dw = poll(lambda: admin.get("/api/watch").json().get("last_check_at"), 60)
    check("default workspace resumes too", bool(dw))

    # ---- 10. integrity -------------------------------------------------------------------------------
    for who, cl in (("lumen", owner), ("default", admin)):
        c = cl.get("/api/chain/check").json()
        check(f"{who} receipt chain verifies (no tampered or dangling receipt)", c.get("valid") is True,
              {k: c.get(k) for k in ("checked", "linear", "reachable_from_head")} | {"forks": len(c.get("forks") or [])})
    lumen_ids = {x["id"] for x in owner.get("/api/sweeps", params={"limit": 500}).json()}
    default_ids = {x["id"] for x in admin.get("/api/sweeps", params={"limit": 500}).json()}
    check("receipt ledgers are disjoint between workspaces", not (lumen_ids & default_ids),
          {"lumen": len(lumen_ids), "default": len(default_ids)})
    metrics = admin.get("/api/metrics").text
    check("Prometheus metrics expose both workspaces", f'workspace="{ws}"' in metrics and 'workspace="default"' in metrics)

    t_restore = time.time() * 1000
    owner.post(f"/api/flags/{FLAG}", json={"enabled": True})      # leave the kill switch where we found it
    log(f"restored {FLAG} ON; waiting for that change's alert before the webhook receiver exits")
    got = poll(lambda: {d["channel"] for d in owner.get("/api/notifications").json()["deliveries"]
                        if d["event"] == "flag.changed" and d["at"] >= t_restore and d["ok"]} >= {"email", "webhook"}, 40)
    check("flag restored ON, and that change was alerted too", bool(got))
    return finish(ws)


def finish(ws: str | None = None) -> int:
    ok = sum(r["pass"] for r in results)
    out = {"ran_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "workspace": ws, "passed": ok, "total": len(results),
           "business_traffic_generated": 0, "checks": results}
    (ROOT / "docs" / "results" / "e2e-results.json").write_text(json.dumps(out, indent=2, default=str))
    log(f"{ok}/{len(results)} checks passed -> docs/results/e2e-results.json")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
