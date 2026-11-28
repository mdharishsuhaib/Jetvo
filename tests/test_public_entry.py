"""Public-entry hardening: trusted-proxy client addresses, sign-in throttling, required two-factor behind the proxy,
the sanitised public health endpoint, and session-cookie attributes."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from jetvo import totp
from jetvo.auth import Backoff, client_key
from jetvo.config import JetvoConfig

CFG = {"services": {"payment-api": {"url": "http://payment-api"}},
       "flags": {"payments_v2": {"protected_operations": ["authorizePayment"]}},
       "watch": {"enabled": False}}
PROXY = "10.77.70.10"            # what JETVO_TRUSTED_PROXIES names in the laptop profile
GOOD = {"user": "admin", "password": "correct horse"}
BAD = {"user": "admin", "password": "wrong"}


def make(monkeypatch, tmp_path, peer: str, **env: str) -> TestClient:
    monkeypatch.setenv("JETVO_DB", str(tmp_path / "j.db"))
    monkeypatch.setenv("JETVO_AUTH", "on")
    monkeypatch.setenv("JETVO_ADMIN_PASSWORD", "correct horse")
    monkeypatch.setenv("JETVO_ADMIN_TOKEN", "auto-token")
    monkeypatch.setenv("JETVO_SECRET_KEY", "k" * 32)
    monkeypatch.setenv("JETVO_TRUSTED_PROXIES", PROXY)
    for k in ("JETVO_ALERT_WEBHOOK_URL", "JETVO_SMTP_HOST", "JETVO_PUBLIC_URL", "JETVO_COOKIE_SECURE", "JETVO_REQUIRE_2FA"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    from jetvo.server import create_app

    return TestClient(create_app(JetvoConfig.model_validate(CFG)), client=(peer, 50000))


def via_proxy(client_ip: str, spoof: str | None = None) -> dict[str, str]:
    """Headers exactly as HAProxy sends them: it deletes the client's own and writes the PROXY-protocol source.
    `spoof` models a proxy that APPENDED instead (the client's value first): Jetvo must still use the last hop."""
    xff = f"{spoof}, {client_ip}" if spoof else client_ip
    return {"x-forwarded-for": xff, "x-real-ip": client_ip, "x-forwarded-proto": "https"}


def last_login_ip(c: TestClient) -> str:
    rows = c.get("/api/audit", headers={"Authorization": "Bearer auto-token"}).json()
    return next(r["ip"] for r in rows if r["action"].startswith("login"))


# ---- client address --------------------------------------------------------------------------------
def test_forwarded_headers_from_an_untrusted_peer_are_ignored(monkeypatch, tmp_path):
    c = make(monkeypatch, tmp_path, peer="192.168.1.50")
    c.post("/api/auth/login", json=BAD, headers={"x-forwarded-for": "1.2.3.4", "x-real-ip": "1.2.3.4"})
    assert last_login_ip(c) == "192.168.1.50"


def test_trusted_proxy_supplies_the_client_address_and_spoofed_hops_are_ignored(monkeypatch, tmp_path):
    c = make(monkeypatch, tmp_path, peer=PROXY)
    c.post("/api/auth/login", json=BAD, headers=via_proxy("203.0.113.7"))
    assert last_login_ip(c) == "203.0.113.7"
    c.post("/api/auth/login", json=BAD, headers=via_proxy("203.0.113.8", spoof="9.9.9.9"))
    assert last_login_ip(c) == "203.0.113.8"
    c.post("/api/auth/login", json=BAD, headers={"x-forwarded-for": "not-an-ip"})
    assert last_login_ip(c) == PROXY                       # garbage never becomes an identity


# ---- throttling ------------------------------------------------------------------------------------
def test_one_client_failing_does_not_slow_another_client(monkeypatch, tmp_path):
    c = make(monkeypatch, tmp_path, peer=PROXY)
    for _ in range(5):
        assert c.post("/api/auth/login", json=BAD, headers=via_proxy("198.51.100.1")).status_code == 401
    r = c.post("/api/auth/login", json=GOOD, headers=via_proxy("198.51.100.1"))
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1          # the attacker waits
    r = c.post("/api/auth/login", json=GOOD, headers=via_proxy("198.51.100.2"))
    assert r.status_code in (200, 403), r.text                                   # someone else is not affected


def test_a_distributed_attack_on_one_account_slows_but_never_locks_it(monkeypatch, tmp_path):
    c = make(monkeypatch, tmp_path, peer=PROXY)
    for i in range(10):                                    # ten different addresses, two tries each
        for _ in range(2):
            c.post("/api/auth/login", json=BAD, headers=via_proxy(f"198.51.100.{10 + i}"))
    r = c.post("/api/auth/login", json=GOOD, headers=via_proxy("198.51.100.99"))
    assert r.status_code == 429 and int(r.headers["retry-after"]) <= 2          # short, capped delay
    time.sleep(2.1)
    r = c.post("/api/auth/login", json=GOOD, headers=via_proxy("198.51.100.99"))
    assert r.status_code in (200, 403), r.text                                   # owner gets in after <= 2 s


def test_backoff_is_progressive_capped_and_forgets():
    b = Backoff(free=2, base=1.0, cap=4.0, window=60.0)
    t = 1000.0
    assert [b.wait("k", t) for _ in range(1)] == [0.0]
    b.fail("k", t); b.fail("k", t)
    assert b.wait("k", t) == 1.0
    b.fail("k", t)
    assert b.wait("k", t) == 2.0
    for _ in range(10):
        b.fail("k", t)
    assert b.wait("k", t) == 4.0                           # capped
    assert b.wait("k", t + 61) == 0.0                      # forgotten after the window
    assert b.wait("other", t) == 0.0


def test_ipv6_clients_are_grouped_by_64():
    assert client_key("2001:db8:1:2::1") == client_key("2001:db8:1:2:ffff::9")
    assert client_key("2001:db8:1:2::1") != client_key("2001:db8:1:3::1")
    assert client_key("::ffff:203.0.113.7") == "203.0.113.7"


# ---- two-factor ------------------------------------------------------------------------------------
def test_proxied_sign_in_requires_two_factor_and_local_sign_in_can_enrol(monkeypatch, tmp_path):
    c = make(monkeypatch, tmp_path, peer=PROXY, JETVO_REQUIRE_2FA="proxied")
    r = c.post("/api/auth/login", json=GOOD, headers=via_proxy("203.0.113.5"))
    assert r.status_code == 403 and "two-factor" in r.json()["detail"] and "set-cookie" not in r.headers
    c.cookies.clear()
    # same app, local peer (127.0.0.1:7070 on the laptop): password alone is enough, then enrol
    local = TestClient(c.app, client=("172.21.0.1", 50001))
    assert local.post("/api/auth/login", json=GOOD).status_code == 200
    sec = local.post("/api/auth/2fa/setup", headers={"X-Jetvo-CSRF": "1"}).json()["secret"]
    now_step = int(time.time() // totp.STEP)
    assert local.post("/api/auth/2fa/enable", json={"code": totp.code_at(sec, now_step)},
                      headers={"X-Jetvo-CSRF": "1"}).status_code == 200
    # the enrolment code itself is spent: replaying it at sign-in fails
    r = c.post("/api/auth/login", json={**GOOD, "otp": totp.code_at(sec, now_step)}, headers=via_proxy("203.0.113.5"))
    assert r.status_code == 401
    # through the proxy now: password -> otp_required -> password + code -> session
    r = c.post("/api/auth/login", json=GOOD, headers=via_proxy("203.0.113.5"))
    assert r.status_code == 401 and r.json()["otp_required"]
    wrong = next(x for x in ("000000", "111111") if x not in {totp.code_at(sec, now_step + d) for d in (-1, 0, 1, 2)})
    r = c.post("/api/auth/login", json={**GOOD, "otp": wrong}, headers=via_proxy("203.0.113.5"))
    assert r.status_code == 401
    step_code = totp.code_at(sec, now_step + 1)            # within the +/-1 drift window
    r = c.post("/api/auth/login", json={**GOOD, "otp": step_code}, headers=via_proxy("203.0.113.5"))
    assert r.status_code == 200, r.text
    ck = r.headers["set-cookie"].lower()
    assert "secure" in ck and "httponly" in ck and "samesite=strict" in ck      # https via the proxy -> Secure
    sid = r.cookies.get("jetvo_session")
    c.cookies.clear()                        # the test client is plain http and would not send a Secure cookie
    assert c.get("/api/auth/me", cookies={"jetvo_session": sid}).json()["two_factor"] is True
    # replaying the same code is refused
    c.post("/api/auth/logout", cookies={"jetvo_session": sid}, headers={"X-Jetvo-CSRF": "1"})
    r = c.post("/api/auth/login", json={**GOOD, "otp": step_code}, headers=via_proxy("203.0.113.6"))
    assert r.status_code == 401


# ---- health ----------------------------------------------------------------------------------------
def test_public_health_is_status_only(monkeypatch, tmp_path):
    c = make(monkeypatch, tmp_path, peer=PROXY)
    r = c.get("/api/health", headers=via_proxy("203.0.113.9"))
    assert r.json() in ({"status": "ok"}, {"status": "not_ok"}) and r.status_code in (200, 503)
    assert r.headers["cache-control"] == "no-store"
    assert c.get("/api/ready").json().keys() == {"ready"}
    assert c.get("/api/health/details").status_code == 401
    d = c.get("/api/health/details", headers={"Authorization": "Bearer auto-token"}).json()
    assert {"database", "watch_error", "ha"} <= d.keys()


def test_health_fails_closed_without_leaking_an_exception(monkeypatch, tmp_path):
    c = make(monkeypatch, tmp_path, peer="127.0.0.1")
    store = c.app.state.store

    def boom():
        raise RuntimeError("connection to jetvo-db:5432 refused, password=hunter2")

    monkeypatch.setattr(store, "ping", boom)
    r = c.get("/api/health")
    assert r.status_code == 503 and r.text == '{"status":"not_ok"}'


# ---- cookies and origin ----------------------------------------------------------------------------
def test_cookie_secure_follows_https_public_url_and_session_ends_on_logout(monkeypatch, tmp_path):
    c = make(monkeypatch, tmp_path, peer="127.0.0.1", JETVO_PUBLIC_URL="https://jetvo-host.example.ts.net")
    r = c.post("/api/auth/login", json=GOOD)
    ck = r.headers["set-cookie"].lower()
    assert "secure" in ck and "httponly" in ck and "samesite=strict" in ck and "max-age=43200" in ck
    sid = r.cookies.get("jetvo_session")
    c.cookies.clear()                        # Secure cookie: the http test client would not send it by itself
    assert c.get("/api/workspaces", cookies={"jetvo_session": sid}).status_code == 200
    c.post("/api/auth/logout", cookies={"jetvo_session": sid}, headers={"X-Jetvo-CSRF": "1"})
    c.cookies.clear()
    assert c.get("/api/workspaces", cookies={"jetvo_session": sid}).status_code == 401   # killed server-side


def test_plain_http_local_cookie_is_not_marked_secure(monkeypatch, tmp_path):
    c = make(monkeypatch, tmp_path, peer="127.0.0.1")
    assert "secure" not in c.post("/api/auth/login", json=GOOD).headers["set-cookie"].lower()


def test_expired_session_is_rejected(monkeypatch, tmp_path):
    c = make(monkeypatch, tmp_path, peer="127.0.0.1")
    sid = c.post("/api/auth/login", json=GOOD).cookies.get("jetvo_session")
    store = c.app.state.store
    store.db.execute("update sessions set expires_at = 1")
    c.cookies.clear()
    assert c.get("/api/workspaces", cookies={"jetvo_session": sid}).status_code == 401


def test_invalid_2fa_policy_refuses_to_start(monkeypatch, tmp_path):
    with pytest.raises(ValueError):
        make(monkeypatch, tmp_path, peer="127.0.0.1", JETVO_REQUIRE_2FA="sometimes")
