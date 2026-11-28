"""Production features: authentication, application credentials, alerts, monitoring gaps, real-traffic telemetry."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient

from jetvo.agent import JetvoAgent
from jetvo.auth import Auth
from jetvo.config import JetvoConfig
from jetvo.notify import Notifier, events_for
from jetvo.store import Store
from jetvo.watch import Watch, gaps_from_sessions
from tests.test_verify import FakeAdmin, FixedEval, agent, make_verifier
from tests.test_watch import run_ticks


# ---- server auth ------------------------------------------------------------------
CFG = {"services": {"payment-api": {"url": "http://payment-api"}},
       "flags": {"payments_v2": {"protected_operations": ["authorizePayment"]}},
       "watch": {"enabled": False}}


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("JETVO_DB", str(tmp_path / "j.db"))
    monkeypatch.setenv("JETVO_AUTH", "on")
    monkeypatch.setenv("JETVO_ADMIN_PASSWORD", "correct horse")
    monkeypatch.setenv("JETVO_ADMIN_TOKEN", "auto-token")
    monkeypatch.setenv("JETVO_TOKEN", "shared-demo")
    for k in ("JETVO_ALERT_WEBHOOK_URL", "JETVO_SMTP_HOST"):
        monkeypatch.delenv(k, raising=False)
    from jetvo.server import create_app

    return TestClient(create_app(JetvoConfig.model_validate(CFG)))


REG = {"instance_id": "shop-1", "service": "shop", "url": "http://shop:7100",
       "guards": [{"name": "placeOrder", "flag": "payments_v2"}]}


def test_every_admin_route_requires_auth(client):
    for method, path in [("GET", "/api/registry"), ("GET", "/api/sweeps"), ("GET", "/api/config"),
                         ("POST", "/api/flags/payments_v2"), ("POST", "/api/drills"), ("POST", "/api/verify"),
                         ("DELETE", "/api/registry/x"), ("POST", "/api/instances/x/resync"), ("GET", "/api/credentials"),
                         ("GET", "/api/audit"), ("GET", "/api/notifications"), ("GET", "/api/watch")]:
        assert client.request(method, path, json={}).status_code == 401, (method, path)
    assert client.get("/api/health").status_code in (200, 503)
    assert client.get("/api/live").json() == {"ok": True}       # liveness: public, reveals nothing


def test_health_reports_database_down_but_liveness_stays_up(client, monkeypatch):
    store = client.app.state.store
    monkeypatch.setattr(store, "ping", lambda: False)

    def down(*a, **k):
        raise RuntimeError("cannot connect to PostgreSQL: failed to resolve host")

    monkeypatch.setattr(store, "watch_sessions", down)      # what a real outage looks like to every query
    r = client.get("/api/health")
    assert r.status_code == 503 and r.json() == {"status": "not_ok"}       # public: status only
    assert "PostgreSQL" not in r.text and "resolve" not in r.text
    d = client.get("/api/health/details", headers={"Authorization": "Bearer auto-token"})
    assert d.status_code == 503 and d.json()["database"] == "down"          # the reason: administrators only
    assert client.get("/api/health/details").status_code == 401
    assert client.get("/api/live").status_code == 200


def test_login_session_csrf_and_logout(client):
    assert client.post("/api/auth/login", json={"user": "admin", "password": "nope"}).status_code == 401
    r = client.post("/api/auth/login", json={"user": "admin", "password": "correct horse"})
    assert r.status_code == 200 and "httponly" in r.headers["set-cookie"].lower()
    assert "samesite=strict" in r.headers["set-cookie"].lower()
    assert client.get("/api/registry").status_code == 200
    # unsafe method without the CSRF header is refused even with a valid session
    assert client.post("/api/credentials", json={"service": "shop"}).status_code == 403
    assert client.post("/api/credentials", json={"service": "shop"}, headers={"X-Jetvo-CSRF": "1"}).status_code == 200
    client.post("/api/auth/logout")
    assert client.get("/api/registry").status_code == 401


def test_login_is_throttled(client):
    for _ in range(5):
        client.post("/api/auth/login", json={"user": "admin", "password": "x"})
    r = client.post("/api/auth/login", json={"user": "admin", "password": "correct horse"})
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1


def test_automation_token(client):
    h = {"Authorization": "Bearer auto-token"}
    assert client.get("/api/registry", headers=h).status_code == 200
    assert client.get("/api/registry", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_application_credential_lifecycle(client):
    h = {"Authorization": "Bearer auto-token"}
    assert client.post("/api/registry", json=REG).status_code == 401                 # no credential
    c = client.post("/api/credentials", json={"service": "shop", "label": "shop prod"}, headers=h).json()
    tok = c["token"]
    assert tok.startswith("jva_") and "token" not in json.dumps(client.get("/api/credentials", headers=h).json())
    r = client.post("/api/registry", json=REG, headers={"X-Jetvo-Token": tok})
    assert r.status_code == 200 and r.json()["probe_key"].startswith("jpk_")
    key1 = r.json()["probe_key"]
    # the probe key is stable across heartbeats and never shown in the registry
    assert client.post("/api/registry", json=REG, headers={"X-Jetvo-Token": tok}).json()["probe_key"] == key1
    assert "probe_key" not in json.dumps(client.get("/api/registry", headers=h).json())
    # a credential only works for its own service
    other = {**REG, "service": "billing", "url": "http://billing:1", "instance_id": "b-1"}
    assert client.post("/api/registry", json=other, headers={"X-Jetvo-Token": tok}).status_code == 401
    # rotate with no grace: old secret dies immediately, new one works
    new = client.post(f"/api/credentials/{c['id']}/rotate", json={"grace_seconds": 0}, headers=h).json()
    assert client.post("/api/registry", json=REG, headers={"X-Jetvo-Token": tok}).status_code == 401
    assert client.post("/api/registry", json=REG, headers={"X-Jetvo-Token": new["token"]}).status_code == 200
    # revoke
    assert client.delete(f"/api/credentials/{new['id']}", headers=h).status_code == 200
    assert client.post("/api/registry", json=REG, headers={"X-Jetvo-Token": new["token"]}).status_code == 401
    actions = [a["action"] for a in client.get("/api/audit", headers=h).json()]
    for a in ("credential.created", "credential.rotated", "credential.revoked", "instance.registered"):
        assert a in actions


def test_legacy_shared_token_still_registers_demo_services(client):
    r = client.post("/api/registry", json={**REG, "service": "payment-api"}, headers={"X-Jetvo-Token": "shared-demo"})
    assert r.status_code == 200


def test_rotation_grace_period():
    s = Store(":memory:")
    a = Auth(s)
    a.enabled = True
    c = a.create_credential("shop", "x")
    a.rotate_credential(c["id"], grace_ms=60_000)
    assert a.application(c["token"], "shop") is not None          # still inside the grace window
    s.expire_credential(c["id"], int(time.time() * 1000) - 1)
    assert a.application(c["token"], "shop") is None


# ---- agent side: Jetvo must present the probe key it issued ----------------------------
def test_agent_accepts_issued_probe_key_and_rejects_app_credential():
    from fastapi import FastAPI

    a = JetvoAgent("shop", FixedEval(False), jetvo_url="", self_url="", token="jva_x_secret")
    a.guard("placeOrder", "payments_v2")
    app = FastAPI()
    app.include_router(a.fastapi_router())
    c = TestClient(app)
    body = {"flag": "payments_v2", "nonce": "n"}
    # before registration nobody may probe (the app credential is NOT a probe credential)
    assert c.post("/jetvo/guards/dry-run", json=body, headers={"X-Jetvo-Token": "jva_x_secret"}).status_code == 401
    a.probe_key = "jpk_issued"
    assert c.post("/jetvo/guards/dry-run", json=body, headers={"X-Jetvo-Token": "jpk_issued"}).status_code == 200
    assert c.get("/jetvo/probe").status_code == 401
    assert c.get("/jetvo/probe", headers={"X-Jetvo-Token": "jpk_issued"}).status_code == 200


# ---- real-traffic telemetry ------------------------------------------------------------------
def test_receipts_carry_real_traffic_counters_and_never_invent_them():
    pay = agent("payment-api", "authorizePayment", FixedEval(False, age=0))
    v = make_verifier({"payment-api": pay})
    r1 = v.sweep("payments_v2")
    t1 = r1["guards"][0]["traffic"]
    assert t1["reported"] and t1["executed_total"] == 0 and t1["executed_delta"] is None   # no baseline yet
    for _ in range(3):
        pay.probe.record("authorizePayment.blocked")      # three real requests turned away
    r2 = v.sweep("payments_v2")
    t2 = r2["guards"][0]["traffic"]
    assert (t2["blocked_delta"], t2["executed_delta"]) == (3, 0)
    assert r2["traffic"]["blocked_since_last"] == 3 and r2["traffic"]["guards_reporting"] == 1
    # a dry-run probe is not traffic: probing again changes nothing
    r3 = v.sweep("payments_v2")
    assert r3["guards"][0]["traffic"]["blocked_delta"] == 0


def test_missing_telemetry_is_not_zero_traffic():
    from jetvo.verify import Verifier

    rows = [{"traffic": {"reported": False}}]
    s = Verifier.traffic_summary(rows)
    assert s["guards_reporting"] == 0 and s["executed_since_last"] is None and "missing telemetry" in s["note"]


def test_protect_records_blocked_calls():
    a = JetvoAgent("svc", FixedEval(False), jetvo_url="", self_url="")
    g = a.guard("op", "payments_v2")
    f = g.protect(lambda: "ran", otherwise=lambda: "held")
    assert f() == "held" and a.probe.count("op.blocked") == 1 and a.probe.count("op") == 0


# ---- alerts -------------------------------------------------------------------------------------
def rc(verdict, enabled, guards):
    return {"id": "vrf_x", "flag": "payments_v2", "verdict": verdict, "headline": "h", "requested": {"enabled": enabled},
            "summary": {"guards": len(guards), "failed": sum(g["status"] == "FAILED" for g in guards),
                        "unknown": sum(g["status"] == "UNKNOWN" for g in guards), "verified": 0},
            "guards": guards}


def g(status, decision="deny", protection="proven-off", source="local", reason="r"):
    return {"service": "bp", "guard": "capturePayment", "status": status, "decision": decision,
            "protection": protection, "source": source, "reason": reason}


def test_alert_events_follow_real_transitions_only():
    on_ok = rc("FAILED", True, [g("FAILED", "allow", "still-runs")])
    assert [e["event"] for e in events_for(None, on_ok)] == []          # flag ON: feature running, not an incident
    killed_failed = rc("FAILED", False, [g("FAILED", "allow", "still-runs")])
    assert [e["event"] for e in events_for(on_ok, killed_failed)] == ["flag.changed", "verification.failed"]
    assert events_for(killed_failed, killed_failed) == []                # unchanged: nothing to say
    fixed = rc("VERIFIED", False, [g("VERIFIED")])
    assert [e["event"] for e in events_for(killed_failed, fixed)] == ["verification.verified"]
    gone = rc("UNKNOWN", False, [g("UNKNOWN", None, "no-answer", None, "unreachable: ConnectError")])
    assert [e["event"] for e in events_for(fixed, gone)] == ["verification.unknown", "guard.disconnected"]
    assert [e["event"] for e in events_for(gone, fixed)] == ["verification.verified", "guard.reconnected"]
    stale = rc("UNKNOWN", False, [g("UNKNOWN", "deny", "blocked-unproven", "stale", "environment document 40s old")])
    assert "guard.stale" in [e["event"] for e in events_for(fixed, stale)]


class _Hook(BaseHTTPRequestHandler):
    got: list = []

    def do_POST(self):  # noqa: N802
        n = int(self.headers["content-length"])
        _Hook.got.append(json.loads(self.rfile.read(n)))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *a):
        pass


@pytest.fixture
def hook():
    _Hook.got = []
    srv = HTTPServer(("127.0.0.1", 0), _Hook)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/hook", _Hook.got
    srv.shutdown()


def test_webhook_delivery_is_logged_and_deduplicated(hook, monkeypatch):
    url, got = hook
    monkeypatch.setenv("JETVO_ALERT_WEBHOOK_URL", url)
    monkeypatch.delenv("JETVO_SMTP_HOST", raising=False)
    s = Store(":memory:")
    n = Notifier(s, cooldown_ms=60_000, sync=True)
    prev = rc("VERIFIED", False, [g("VERIFIED")])
    cur = rc("FAILED", False, [g("FAILED", "allow", "still-runs")])
    assert n.receipt_changed(prev, cur) == ["verification.failed"]
    assert n.receipt_changed(prev, cur) == []                           # cooldown: not repeated
    assert got[0]["event"] == "verification.failed" and got[0]["verdict"] == "FAILED"
    d = s.notifications()
    assert len(d) == 1 and d[0]["ok"] and d[0]["channel"] == "webhook"


def test_failed_delivery_and_no_channel_are_recorded(monkeypatch):
    monkeypatch.setenv("JETVO_ALERT_WEBHOOK_URL", "http://127.0.0.1:9/nothing-listens-here")
    monkeypatch.delenv("JETVO_SMTP_HOST", raising=False)
    s = Store(":memory:")
    Notifier(s, sync=True).emit("watch.error", "Flagsmith down")
    assert s.notifications()[0]["ok"] is False and s.notifications()[0]["error"]
    monkeypatch.delenv("JETVO_ALERT_WEBHOOK_URL")
    s2 = Store(":memory:")
    Notifier(s2, sync=True).emit("watch.error", "Flagsmith down")
    assert s2.notifications()[0]["channel"] == "none"


def test_email_delivery_via_smtp(monkeypatch):
    sent = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            self.host = host

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, context=None):
            sent.append("tls")

        def login(self, u, p):
            sent.append(("login", u))

        def send_message(self, m):
            sent.append(m)

    import jetvo.notify as nm

    monkeypatch.setattr(nm.smtplib, "SMTP", FakeSMTP)
    monkeypatch.delenv("JETVO_ALERT_WEBHOOK_URL", raising=False)
    monkeypatch.setenv("JETVO_SMTP_HOST", "smtp-relay.brevo.com")
    monkeypatch.setenv("JETVO_SMTP_PORT", "587")
    monkeypatch.setenv("JETVO_SMTP_USER", "me@example.com")
    monkeypatch.setenv("JETVO_SMTP_PASSWORD", "pw")
    monkeypatch.setenv("JETVO_ALERT_EMAIL_TO", "oncall@example.com")
    s = Store(":memory:")
    Notifier(s, sync=True).emit("verification.failed", "1 of 3 guard(s) would still run", flag="payments_v2")
    msg = sent[-1]
    assert "tls" in sent and ("login", "me@example.com") in sent
    assert msg["To"] == "oncall@example.com" and msg["Subject"].startswith("[Jetvo] CRITICAL")
    assert "1 of 3 guard(s) would still run" in msg.get_content()
    assert s.notifications()[0]["ok"] and s.notifications()[0]["channel"] == "email"


# ---- monitoring gaps --------------------------------------------------------------------------
class Spy:
    def __init__(self):
        self.events = []

    def emit(self, event, detail, **kw):
        self.events.append((event, detail))
        return True

    def receipt_changed(self, prev, cur):
        self.events.append(("changed", cur["verdict"]))
        return []


def test_restart_gap_is_measured_sealed_and_alerted():
    pay = agent("payment-api", "authorizePayment", FixedEval(False, age=0))
    v = make_verifier({"payment-api": pay}, admin=FakeAdmin(enabled=False))
    v.cfg.watch.gap_alert_ms = 1000
    w1 = Watch(v.cfg, v.store)
    w1.open_session(int(time.time() * 1000))
    run_ticks(w1, v, 2)                                             # first session records its state
    # Jetvo then went dark: its last beat was two minutes ago
    v.store.beat_watch_session(w1.session_id, int(time.time() * 1000) - 120_000)

    spy = Spy()
    w2 = Watch(v.cfg, v.store, notifier=spy)
    w2.open_session(int(time.time() * 1000))                         # restart
    assert w2.gap and w2.gap["ms"] >= 120_000 and w2.gap["clean_shutdown"] is False
    assert spy.events and spy.events[0][0] == "watch.gap"
    run_ticks(w2, v, 1)
    note = v.store.sweeps(1)[0]["note"]
    assert "not monitored for" in note                              # the gap is on the hash chain
    assert gaps_from_sessions(v.store.watch_sessions(), 1000)


def test_restart_carries_state_and_does_not_realert_unchanged():
    pay = agent("payment-api", "authorizePayment", FixedEval(False, age=0))
    v = make_verifier({"payment-api": pay}, admin=FakeAdmin(enabled=False))
    w1 = Watch(v.cfg, v.store)
    run_ticks(w1, v, 2)
    spy = Spy()
    w2 = Watch(v.cfg, v.store, notifier=spy)
    w2.open_session(int(time.time() * 1000))
    run_ticks(w2, v, 2)
    assert ("changed", "VERIFIED") not in spy.events               # same state as before the restart


def test_watch_raises_error_after_consecutive_flagsmith_failures():
    class Down(FakeAdmin):
        def flag_state(self, env, fid):
            raise RuntimeError("connection refused")

    pay = agent("payment-api", "authorizePayment", FixedEval(False, age=0))
    v = make_verifier({"payment-api": pay}, admin=Down())
    spy = Spy()
    w = Watch(v.cfg, v.store, notifier=spy)
    run_ticks(w, v, 4)
    assert [e for e, _ in spy.events].count("watch.error") == 1
    v.admin = FakeAdmin(enabled=False)
    w._stop.clear()
    run_ticks(w, v, 1)
    assert "watch.recovered" in [e for e, _ in spy.events]


def test_store_migrates_old_database(tmp_path):
    import sqlite3

    p = tmp_path / "old.db"
    db = sqlite3.connect(p)
    db.executescript("create table instances (instance_id text primary key, service text not null, url text not null,"
                     " guards text not null, started_at integer, registered_at integer not null, last_seen integer not null);")
    db.execute("insert into instances values('a','svc','http://x','[]',1,1,1)")
    db.commit()
    db.close()
    s = Store(p)
    assert s.instances()[0]["instance_id"] == "a"
    s.register({"instance_id": "a", "service": "svc", "url": "http://x", "guards": []}, 2, probe_key="jpk_1")
    assert s.instances(with_keys=True)[0]["probe_key"] == "jpk_1"
