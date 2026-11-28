"""Workspaces, roles, invitations, encrypted secrets, migrations, PostgreSQL, metrics."""

from __future__ import annotations

import json
import os
import sqlite3

import pytest
from fastapi.testclient import TestClient

from jetvo.auth import Auth, check_password, hash_password
from jetvo.config import JetvoConfig
from jetvo.secretbox import SecretBox, hint
from jetvo.store import DEFAULT_WS, MIGRATIONS, Store
from tests.test_verify import FakeAdmin, FixedEval, agent, make_verifier

CFG = {"services": {"payment-api": {"url": "http://payment-api"}},
       "flags": {"payments_v2": {"protected_operations": ["authorizePayment"]}},
       "watch": {"enabled": False}}
AUTO = {"Authorization": "Bearer auto-token"}
CSRF = {"X-Jetvo-CSRF": "1"}


@pytest.fixture
def app(monkeypatch, tmp_path):
    monkeypatch.setenv("JETVO_DB", str(tmp_path / "j.db"))
    monkeypatch.delenv("JETVO_DATABASE_URL", raising=False)
    monkeypatch.setenv("JETVO_SECRET_KEY", "test-secret-key-material")
    monkeypatch.setenv("JETVO_AUTH", "on")
    monkeypatch.setenv("JETVO_ADMIN_PASSWORD", "correct horse")
    monkeypatch.setenv("JETVO_ADMIN_TOKEN", "auto-token")
    monkeypatch.setenv("JETVO_ALLOW_SIGNUP", "true")
    for k in ("JETVO_ALERT_WEBHOOK_URL", "JETVO_SMTP_HOST", "JETVO_ALERT_EMAIL_TO"):
        monkeypatch.delenv(k, raising=False)
    from jetvo.server import create_app

    return create_app(JetvoConfig.model_validate(CFG))


def signup(app, email, ws_name):
    c = TestClient(app)
    r = c.post("/api/auth/signup", json={"email": email, "password": "long enough pw", "workspace": ws_name})
    assert r.status_code == 200, r.text
    return c, r.json()["workspace"]


def reg(iid, service, url):
    return {"instance_id": iid, "service": service, "url": url, "guards": [{"name": "placeOrder", "flag": "orders"}]}


# ---- isolation -------------------------------------------------------------------------------------
def test_two_factor_enrol_sign_in_replay_and_disable(app):
    import time

    from jetvo import totp

    c, ws = signup(app, "carol@acme.test", "Acme 2FA")
    s = c.post("/api/auth/2fa/setup", headers=CSRF).json()
    assert s["otpauth_uri"].startswith("otpauth://totp/Jetvo:carol%40acme.test?secret=")
    assert c.post("/api/auth/2fa/enable", json={"code": "000000"}, headers=CSRF).status_code == 400
    assert c.post("/api/auth/2fa/enable", json={"code": totp.code_at(s["secret"], int(time.time() // 30))},
                  headers=CSRF).json()["two_factor"] is True
    assert c.get("/api/auth/me").json()["two_factor"] is True
    # the secret is stored encrypted
    raw = app.state.store.user_by_email("carol@acme.test")["totp_enc"]
    assert raw and s["secret"] not in raw

    d = TestClient(app)
    login = {"user": "carol@acme.test", "password": "long enough pw"}
    r = d.post("/api/auth/login", json=login)
    assert r.status_code == 401 and r.json()["otp_required"] is True and "set-cookie" not in r.headers
    assert d.post("/api/auth/login", json={**login, "otp": "123456"}).status_code == 401
    # next step's code: valid (clock drift window) and newer than the step used at enrollment
    code = totp.code_at(s["secret"], int(time.time() // 30) + 1)
    assert d.post("/api/auth/login", json={**login, "otp": code}).status_code == 200
    e = TestClient(app)
    assert e.post("/api/auth/login", json={**login, "otp": code}).status_code == 401      # replay refused

    assert d.post("/api/auth/2fa/disable", json={"code": code}, headers=CSRF).status_code == 400   # no password
    later = totp.code_at(s["secret"], int(time.time() // 30))
    assert d.post("/api/auth/2fa/disable", json={"code": later, "password": "long enough pw"},
                  headers=CSRF).json()["two_factor"] is False
    assert TestClient(app).post("/api/auth/login", json=login).status_code == 200


def test_totp_matches_rfc6238_vectors():
    import base64

    from jetvo import totp

    sec = base64.b32encode(b"12345678901234567890").decode()     # RFC 6238 appendix B, SHA-1, 8 digits -> last 6
    assert totp.code_at(sec, 59 // 30) == "287082"
    assert totp.code_at(sec, 1111111109 // 30) == "081804"
    assert totp.code_at(sec, 2000000000 // 30) == "279037"


def test_workspaces_are_isolated(app):
    a, wa = signup(app, "alice@acme.test", "Acme")
    b, wb = signup(app, "bob@globex.test", "Globex")
    ha, hb = {**CSRF, "X-Jetvo-Workspace": wa}, {**CSRF, "X-Jetvo-Workspace": wb}
    ca = a.post("/api/credentials", json={"service": "shop"}, headers=ha).json()
    cb = b.post("/api/credentials", json={"service": "shop"}, headers=hb).json()
    assert ca["workspace"] == wa and cb["workspace"] == wb
    # each application lands in its own credential's workspace
    assert a.post("/api/registry", json=reg("acme-1", "shop", "http://acme:1"),
                  headers={"X-Jetvo-Token": ca["token"]}).json()["workspace"] == wa
    assert b.post("/api/registry", json=reg("globex-1", "shop", "http://globex:1"),
                  headers={"X-Jetvo-Token": cb["token"]}).json()["workspace"] == wb
    assert [i["instance_id"] for i in a.get("/api/registry", headers=ha).json()] == ["acme-1"]
    assert [i["instance_id"] for i in b.get("/api/registry", headers=hb).json()] == ["globex-1"]
    # Alice cannot even see that Globex exists, nor its credentials, audit, alerts or default workspace
    for path in ("/api/registry", "/api/credentials", "/api/audit", "/api/notifications", "/api/sweeps", "/api/workspace"):
        assert a.get(path, headers={"X-Jetvo-Workspace": wb}).status_code == 404, path
        assert a.get(path, headers={"X-Jetvo-Workspace": DEFAULT_WS}).status_code == 404, path
    assert a.delete(f"/api/credentials/{cb['id']}", headers=ha).status_code == 404     # not in her workspace
    assert [w["workspace"] for w in a.get("/api/workspaces").json()] == [wa]
    # an instance id claimed from another workspace is refused, never merged
    r = a.post("/api/registry", json=reg("globex-1", "shop", "http://evil:1"), headers={"X-Jetvo-Token": ca["token"]})
    assert r.status_code == 409


def test_receipts_and_hash_chains_are_per_workspace():
    pay = agent("payment-api", "authorizePayment", FixedEval(False, age=0))
    v = make_verifier({"payment-api": pay}, admin=FakeAdmin(enabled=False))
    r1 = v.sweep("payments_v2")
    v.workspace = "other"
    r2 = v.sweep("payments_v2")                    # nothing registered in "other": UNKNOWN, its own chain
    assert r2["verdict"] == "UNKNOWN" and r2["previous_sha256"] is None and r2["workspace"] == "other"
    v.workspace = DEFAULT_WS
    r3 = v.sweep("payments_v2")
    assert r3["previous_sha256"] == r1["integrity"]["sha256"]
    assert [s["id"] for s in v.store.sweeps(ws="other")] == [r2["id"]]


# ---- roles -------------------------------------------------------------------------------------------
def test_roles_and_invitations(app):
    owner, ws = signup(app, "olga@acme.test", "Acme")
    h = {**CSRF, "X-Jetvo-Workspace": ws}
    inv = owner.post("/api/workspace/invites", json={"email": "vic@acme.test", "role": "viewer"}, headers=h).json()
    tok = inv["link"].split("invite=")[1]
    viewer = TestClient(app)
    info = viewer.get("/api/auth/invite", params={"token": tok}).json()
    assert info["role"] == "viewer" and info["email"] == "vic@acme.test"
    assert viewer.post("/api/auth/accept", json={"token": tok, "password": "viewer password"}).status_code == 200
    assert viewer.post("/api/auth/accept", json={"token": tok, "password": "viewer password"}).status_code == 400  # single use
    # a viewer reads, but cannot act
    assert viewer.get("/api/registry", headers=h).status_code == 200
    assert viewer.post("/api/credentials", json={"service": "x"}, headers=h).status_code == 403
    assert viewer.post("/api/verify", json={"flag": "orders"}, headers=h).status_code == 403
    assert viewer.post("/api/notifications/test", headers=h).status_code == 403
    vid = next(m["id"] for m in owner.get("/api/workspace/members", headers=h).json()["members"] if m["role"] == "viewer")
    # promote to operator: may act, still may not manage credentials
    assert owner.patch(f"/api/workspace/members/{vid}", json={"role": "operator"}, headers=h).status_code == 200
    assert viewer.post("/api/credentials", json={"service": "x"}, headers=h).status_code == 403
    assert viewer.post("/api/notifications/test", headers=h).status_code == 200
    assert viewer.delete("/api/workspace", headers=h).status_code == 403
    # the last owner cannot be demoted; an admin cannot touch owners
    oid = next(m["id"] for m in owner.get("/api/workspace/members", headers=h).json()["members"] if m["role"] == "owner")
    assert owner.patch(f"/api/workspace/members/{oid}", json={"role": "admin"}, headers=h).status_code == 409
    actions = [x["action"] for x in owner.get("/api/audit", headers=h).json()]
    assert {"member.invited", "member.joined", "member.role"} <= set(actions)


def test_signup_can_be_disabled(app, monkeypatch):
    monkeypatch.setenv("JETVO_ALLOW_SIGNUP", "false")
    from jetvo.server import create_app

    c = TestClient(create_app(JetvoConfig.model_validate(CFG)))
    assert c.post("/api/auth/signup", json={"email": "x@y.test", "password": "long enough pw",
                                            "workspace": "X"}).status_code == 403


def test_superuser_sees_every_workspace_and_metrics(app):
    _, ws = signup(app, "alice@acme.test", "Acme")
    c = TestClient(app)
    assert {w["workspace"] for w in c.get("/api/workspaces", headers=AUTO).json()} == {DEFAULT_WS, ws}
    m = c.get("/api/metrics", headers=AUTO).text
    assert "jetvo_up 1" in m and f'jetvo_watch_running{{workspace="{ws}"}}' in m and "jetvo_database_up 1" in m
    s = c.get("/api/system", headers=AUTO).json()
    assert s["database"]["dialect"] == "sqlite" and s["database"]["schema_version"] == len(MIGRATIONS)
    # a workspace owner is not an install operator
    alice = TestClient(app)
    alice.post("/api/auth/login", json={"user": "alice@acme.test", "password": "long enough pw"})
    assert alice.get("/api/metrics").status_code == 403


def test_overview_distinguishes_missing_telemetry_and_names_sources(app):
    c = TestClient(app)
    o = c.get("/api/overview", headers=AUTO).json()
    assert o["instances"]["total"] == 0 and "traffic" in o["sources"] and "never counted" in o["sources"]["verdicts"]


# ---- secrets ------------------------------------------------------------------------------------------
def test_secretbox_round_trip_and_tamper():
    b = SecretBox("k1")
    s = b.seal("flagsmith-admin-token-123")
    assert s.startswith("enc:v1:") and "flagsmith" not in s
    assert b.open(s) == "flagsmith-admin-token-123"
    with pytest.raises(ValueError):
        SecretBox("other key").open(s)
    assert hint("flagsmith-admin-token-123") == "set (…-123)"


def test_flagsmith_token_and_webhooks_never_reach_the_browser(app, monkeypatch):
    owner, ws = signup(app, "olga@acme.test", "Acme")
    h = {**CSRF, "X-Jetvo-Workspace": ws}
    import jetvo.routes_admin as ra

    class FA:
        def __init__(self, *a, **k):
            pass

        def projects(self):
            return [{"id": 5, "name": "Shop"}]

        def environments(self, p):
            return [{"name": "Production", "api_key": "env-key-abc"}]

        def features(self, p):
            return [{"id": 9, "name": "orders"}]

        def feature_id(self, p, n):
            return 9

    monkeypatch.setattr(ra, "FlagsmithAdmin", FA)
    body = {"url": "http://flagsmith.acme:8000", "token": "super-secret-admin-token", "project": 5,
            "environment_key": "env-key-abc"}
    assert owner.put("/api/workspace/flagsmith", json=body, headers=h).status_code == 200
    owner.put("/api/workspace/channels", json={"emails": ["oncall@acme.test"],
                                               "webhooks_add": ["https://hooks.slack.com/services/T/B/secretpart"]}, headers=h)
    blob = json.dumps([owner.get(p, headers=h).json() for p in ("/api/workspace", "/api/notifications", "/api/workspace/flags")])
    assert "super-secret-admin-token" not in blob and "secretpart" not in blob and "hooks.slack.com" in blob
    # stored encrypted, not in plain text
    raw = sqlite3.connect(os.environ["JETVO_DB"]).execute("select flagsmith, settings from workspaces where id=?", (ws,)).fetchone()
    assert "super-secret-admin-token" not in raw[0] and "secretpart" not in raw[1] and "enc:v1:" in raw[0]
    # a flag policy can be added once the feature exists in that Flagsmith project
    pol = {"protected_operations": ["placeOrder"], "max_staleness_ms": 10000}
    assert owner.put("/api/workspace/flags/orders", json=pol, headers=h).status_code == 200
    assert "orders" in owner.get("/api/workspace/flags", headers=h).json()


# ---- passwords + migrations ---------------------------------------------------------------------------
def test_chain_follows_sealing_order_and_reports_tampering():
    from jetvo.verify import verify_chain

    pay = agent("payment-api", "authorizePayment", FixedEval(False, age=0))
    v = make_verifier({"payment-api": pay}, admin=FakeAdmin(enabled=False))
    slow = v.sweep("payments_v2", persist=False)          # started first...
    fast = v.sweep("payments_v2", persist=False)
    v.record(fast)                                         # ...but sealed second
    v.record(slow)
    v.sweep("payments_v2")
    rep = verify_chain(v.store.chain())
    assert rep["valid"] and rep["linear"] and rep["reachable_from_head"] == 3
    chain = v.store.chain()
    chain[1]["verdict"] = "FAILED"                         # edit history
    assert verify_chain(chain)["tampered"] == [chain[1]["id"]]
    forked = v.store.chain()
    forked[2] = {**forked[2], "previous_sha256": forked[0]["previous_sha256"]}
    from jetvo.verify import seal

    seal(forked[2], forked[0]["previous_sha256"])
    assert verify_chain(forked)["forks"] and not verify_chain(forked)["linear"]


def test_password_hashing():
    h = hash_password("pw one two")
    assert h.startswith("scrypt$") and check_password("pw one two", h) and not check_password("nope", h)


def test_env_password_change_rotates_bootstrap_admin(monkeypatch):
    s = Store(":memory:")
    monkeypatch.setenv("JETVO_ADMIN_PASSWORD", "first password")
    Auth(s)
    monkeypatch.setenv("JETVO_ADMIN_PASSWORD", "second password")
    a = Auth(s)
    assert a.login("admin", "second password", "1") and not a.login("admin", "first password", "1")


def test_migrations_are_versioned_and_idempotent(tmp_path):
    p = tmp_path / "m.db"
    s = Store(p)
    assert s.schema_version() == len(MIGRATIONS)
    assert Store(p).migrate() == []                                   # nothing re-applied on restart
    s.register({"instance_id": "a", "service": "svc", "url": "http://x", "guards": []}, 1)
    assert Store(p).instances()[0]["workspace"] == DEFAULT_WS


# ---- PostgreSQL (runs when JETVO_TEST_DATABASE_URL points at a disposable database) --------------------
PG = os.environ.get("JETVO_TEST_DATABASE_URL")


@pytest.mark.skipif(not PG, reason="set JETVO_TEST_DATABASE_URL=postgresql://... to run against PostgreSQL")
def test_postgres_store_end_to_end():
    import psycopg

    with psycopg.connect(PG, autocommit=True) as c:
        c.execute("drop schema public cascade; create schema public")
    s = Store(url=PG)
    assert s.dialect == "postgres" and s.schema_version() == len(MIGRATIONS)
    assert Store(url=PG).migrate() == []
    pay = agent("payment-api", "authorizePayment", FixedEval(False, age=0))
    v = make_verifier({"payment-api": pay}, admin=FakeAdmin(enabled=False))
    v.store = s
    s.register(pay.registration(), 1, probe_key="jpk_pg")
    r1, r2 = v.sweep("payments_v2"), v.sweep("payments_v2")
    assert r1["verdict"] == "VERIFIED" and r2["previous_sha256"] == r1["integrity"]["sha256"]
    sid, prev = s.start_watch_session(1000)
    assert isinstance(sid, int) and prev is None
    s.add_notification({"at": 2, "event": "test", "channel": "none", "target": "-", "ok": False})
    assert s.notifications()[0]["ok"] is False
    big = 1_900_000_000_000                         # millisecond timestamps need 64-bit columns
    s.audit(big, "a", "x")
    assert s.audit_log()[0]["at"] == big
    # a dropped connection is reopened transparently (database restart)
    s.db.conn.close()
    assert s.instances(with_keys=True)[0]["probe_key"] == "jpk_pg"
    # high availability: the lease is exclusive on PostgreSQL too
    assert s.try_lease("watch", "a", 1000, 500) and not s.try_lease("watch", "b", 1200, 500)
    assert s.try_lease("watch", "b", 2000, 500) and s.lease("watch")["holder"] == "b"
    # TOTP step is single-use
    s.add_user("u_pg", "pg@x.test", "pg", "h", 1)
    assert s.use_totp_step("u_pg", 10) and not s.use_totp_step("u_pg", 10) and s.use_totp_step("u_pg", 11)


@pytest.mark.skipif(not PG, reason="set JETVO_TEST_DATABASE_URL=postgresql://... to run against PostgreSQL")
def test_postgres_two_processes_never_fork_the_chain():
    """Two independent connections (as two replicas) seal onto one chain in parallel: still one linear chain."""
    import threading

    from jetvo.verify import verify_chain

    with __import__("psycopg").connect(PG, autocommit=True) as c:
        c.execute("drop schema public cascade; create schema public")
    stores = [Store(url=PG), Store(url=PG)]
    pay = agent("payment-api", "authorizePayment", FixedEval(False, age=0))
    stores[0].register(pay.registration(), 1, probe_key="jpk")
    vs = []
    for st in stores:
        v = make_verifier({"payment-api": pay}, admin=FakeAdmin(enabled=False))
        v.store = st
        vs.append(v)
    import jetvo.verify as V

    V.Verifier._chain_lock = type("NoLock", (), {"__enter__": lambda s: s, "__exit__": lambda s, *a: None})()
    try:
        ts = [threading.Thread(target=lambda v=v: [v.sweep("payments_v2") for _ in range(6)]) for v in vs]
        [t.start() for t in ts]
        [t.join() for t in ts]
    finally:
        V.Verifier._chain_lock = threading.Lock()
    chain = stores[0].chain()
    assert len(chain) == 12
    rep = verify_chain(chain)
    assert rep["valid"] and rep["linear"] and not rep["forks"], rep
