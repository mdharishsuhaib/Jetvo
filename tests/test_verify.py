import json
import time

import httpx

from jetvo.agent import JetvoAgent
from jetvo.config import JetvoConfig
from jetvo.guard import Decision
from jetvo.store import Store
from jetvo.verify import (BLOCKED_UNPROVEN, FAILED, NO_ANSWER, PROVEN_OFF, STILL_RUNS, UNKNOWN, VERIFIED, Verifier,
                          check_receipt, classify_guard, overall, protection, seal)

FRESH = 1000
LIMIT = 15000


def ans(decision="deny", observed=False, age=FRESH, source="local", detail=""):
    return {"decision": decision, "observed_flag": observed, "config_age_ms": age, "source": source, "detail": detail}


# ---- per-guard classification -------------------------------------------
def test_fresh_deny_with_flag_off_is_verified():
    assert classify_guard(ans(), LIMIT)[0] == VERIFIED


def test_allow_is_failed_even_if_fresh():
    status, reason = classify_guard(ans("allow", True), LIMIT)
    assert status == FAILED and "ALLOW" in reason


def test_allow_is_failed_even_if_stale():
    assert classify_guard(ans("allow", True, age=60000), LIMIT)[0] == FAILED


def test_unreachable_is_unknown_never_verified():
    assert classify_guard(None, LIMIT, "unreachable: ConnectError")[0] == UNKNOWN


def test_missing_guard_is_unknown():
    status, reason = classify_guard(None, LIMIT)
    assert status == UNKNOWN and "missing" in reason


def test_stale_deny_is_unknown():
    status, reason = classify_guard(ans(age=40000), LIMIT)
    assert status == UNKNOWN and "40.0s" in reason


def test_fail_closed_deny_is_unknown_not_verified():
    status, reason = classify_guard(ans(observed=None, age=None, source="fallback", detail="ConnectError"), LIMIT)
    assert status == UNKNOWN and "fail-closed" in reason


def test_deny_while_reading_on_is_unknown():
    assert classify_guard(ans(observed=True), LIMIT)[0] == UNKNOWN


# ---- sweep verdict --------------------------------------------------------
def test_protection_is_never_confused_with_proof():
    """Fail-closed protection and proof of receipt are separate answers (the five-row table in the README)."""
    cases = [
        (ans(), VERIFIED, PROVEN_OFF),                                                   # fresh OFF, denies
        (ans("allow", observed=True), FAILED, STILL_RUNS),                               # still allows
        (ans(observed=None, source="fallback", detail="ConnectError"), UNKNOWN, BLOCKED_UNPROVEN),  # Flagsmith down
        (ans(age=60_000, source="stale", observed=None), UNKNOWN, BLOCKED_UNPROVEN),    # cache too old
    ]
    for answer, status, prot in cases:
        s, _ = classify_guard(answer, LIMIT)
        assert s == status
        assert protection(s, answer["decision"]) == prot
    s, _ = classify_guard(None, LIMIT, "unreachable: ConnectError")                       # service down
    assert (s, protection(s, None)) == (UNKNOWN, NO_ANSWER)


def test_overall_rules():
    assert overall([VERIFIED, VERIFIED], False)[0] == VERIFIED
    assert overall([VERIFIED, FAILED, UNKNOWN], False)[0] == FAILED
    assert overall([VERIFIED, UNKNOWN], False)[0] == UNKNOWN
    assert overall([], False)[0] == UNKNOWN, "no guards must never be VERIFIED"
    assert overall([VERIFIED], True)[0] == FAILED, "flag still ON in Flagsmith"
    assert overall([VERIFIED], None)[0] == UNKNOWN, "requested state unreadable"


# ---- receipt integrity ------------------------------------------------------
def test_receipt_hash_detects_tampering():
    rc = seal({"id": "vrf_1", "verdict": "FAILED", "guards": [{"status": "FAILED"}]}, None, key="k")
    assert check_receipt(rc, "k")["valid"]
    forged = json.loads(json.dumps(rc))
    forged["verdict"] = "VERIFIED"
    assert not check_receipt(forged, "k")["valid"]
    assert not check_receipt(rc, "wrong-key")["valid"]


# ---- agent dry-run never runs the handler ------------------------------------
class FixedEval:
    def __init__(self, enabled, observed=None, age=0, source="remote"):
        self.d = Decision(enabled, source, "", enabled if observed is None else observed, age)

    def decide(self, flag):
        return self.d


def test_dry_run_uses_guard_decision_without_invoking_handler():
    agent = JetvoAgent("payment-api", FixedEval(True), jetvo_url="", self_url="")
    g = agent.guard("authorizePayment", flag="payments_v2")
    calls = []
    g.protect(lambda: calls.append(1))  # wrapped but never called by the probe
    out = agent.dry_run("payments_v2", "n1")
    assert out["nonce"] == "n1" and out["guards"][0]["decision"] == "allow"
    assert calls == [] and agent.probe.snapshot()["operations"] == {}


# ---- store ---------------------------------------------------------------------
def test_dry_run_http_route_and_token():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    a = JetvoAgent("svc", FixedEval(False), jetvo_url="", self_url="", token="t")
    a.guard("op", "payments_v2")
    app = FastAPI()
    app.include_router(a.fastapi_router())
    c = TestClient(app)
    assert c.post("/jetvo/guards/dry-run", json={"flag": "payments_v2", "nonce": "x"}).status_code == 401
    r = c.post("/jetvo/guards/dry-run", json={"flag": "payments_v2", "nonce": "x"}, headers={"X-Jetvo-Token": "t"})
    assert r.status_code == 200 and r.json()["guards"][0]["decision"] == "deny"


def test_restarted_instance_replaces_registration_at_same_url():
    s = Store(":memory:")
    s.register({"instance_id": "a", "service": "svc", "url": "http://x", "guards": []}, 1)
    s.register({"instance_id": "b", "service": "svc", "url": "http://x", "guards": []}, 2)
    assert [i["instance_id"] for i in s.instances()] == ["b"]


# ---- full sweep against fake guards ---------------------------------------------
class FakeAdmin:
    def __init__(self, enabled=False):
        self.enabled = enabled

    def feature_id(self, project, name):
        return 7

    def flag_state(self, env, fid):
        return {"enabled": self.enabled, "feature_state_id": 1, "updated_at": "now"}

    def set_flag(self, env, fid, enabled):
        self.enabled = enabled


def make_verifier(agents: dict[str, JetvoAgent | None], admin=None) -> Verifier:
    cfg = JetvoConfig.model_validate({
        "services": {name: {"url": f"http://{name}"} for name in agents},
        "flags": {"payments_v2": {"protected_operations": ["x"], "max_staleness_ms": LIMIT}},
    })
    store = Store(":memory:")
    for name, a in agents.items():
        if a is not None:
            a.self_url = f"http://{name}"
            store.register(a.registration(), int(time.time() * 1000))

    def handler(req: httpx.Request) -> httpx.Response:
        a = agents.get(req.url.host)
        if a is None or getattr(a, "_down", False):
            raise httpx.ConnectError("down", request=req)
        body = json.loads(req.content)
        return httpx.Response(200, json=a.dry_run(body["flag"], body["nonce"]))

    v = Verifier.__new__(Verifier)
    v.cfg, v.store, v.emit = cfg, store, (lambda e: None)
    v.env_key, v.project, v.admin = "env", 1, admin or FakeAdmin()
    v.token, v.receipt_key = "", None
    v.http = httpx.Client(transport=httpx.MockTransport(handler))
    return v


def agent(service, guard, ev):
    a = JetvoAgent(service, ev, jetvo_url="", self_url="")
    a.guard(guard, "payments_v2")
    return a


def test_end_to_end_failed_then_verified_then_unknown():
    pay = agent("payment-api", "authorizePayment", FixedEval(False, age=0))
    ref = agent("refund-worker", "issueRefund", FixedEval(False, age=2000, source="local"))
    proc = agent("background-processor", "capturePayment", FixedEval(True, age=30000, source="local"))
    v = make_verifier({"payment-api": pay, "refund-worker": ref, "background-processor": proc})

    r1 = v.sweep("payments_v2")
    assert r1["verdict"] == FAILED
    assert [g["service"] for g in r1["guards"] if g["status"] == FAILED] == ["background-processor"]

    proc.evaluator = FixedEval(False, age=100, source="local")  # worker resynced
    r2 = v.sweep("payments_v2")
    assert r2["verdict"] == VERIFIED and r2["previous_sha256"] == r1["integrity"]["sha256"]

    proc._down = True  # worker goes offline: silence is not evidence
    r3 = v.sweep("payments_v2")
    assert r3["verdict"] == UNKNOWN
    assert check_receipt(r3)["valid"]


def test_expected_service_without_registration_is_unknown():
    pay = agent("payment-api", "authorizePayment", FixedEval(False))
    v = make_verifier({"payment-api": pay, "refund-worker": None})
    r = v.sweep("payments_v2")
    assert r["verdict"] == UNKNOWN
    assert any("not registered" in g["reason"] for g in r["guards"])


def test_kill_and_verify_flips_flag_then_sweeps():
    admin = FakeAdmin(enabled=True)
    pay = agent("payment-api", "authorizePayment", FixedEval(False))
    v = make_verifier({"payment-api": pay}, admin)
    res = v.kill_and_verify("payments_v2", wait_ms=0)
    assert admin.enabled is False and res["verdict"] == VERIFIED and res["time_to_verified_ms"] is not None
