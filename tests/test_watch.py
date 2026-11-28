"""24/7 watch: records on real change, never fills the chain with identical receipts."""

import time

from jetvo.verify import FAILED, UNKNOWN, VERIFIED
from jetvo.watch import Watch, describe_change, fingerprint
from tests.test_verify import FakeAdmin, FixedEval, agent, make_verifier


def run_ticks(w: Watch, v, n: int) -> None:
    """Drive the watch loop synchronously for n checks (no threads, no sleeping)."""
    import jetvo.watch as wm

    real = wm.Verifier
    wm.Verifier = lambda cfg, store, **kw: v  # reuse the in-memory verifier
    calls = {"n": 0}

    def wait(_s):
        calls["n"] += 1
        if calls["n"] >= n:
            w._stop.set()
        return False

    w._stop.wait = wait  # type: ignore[method-assign]
    try:
        w._run()
    finally:
        wm.Verifier = real


def setup(enabled=False):
    pay = agent("payment-api", "authorizePayment", FixedEval(False, age=0))
    admin = FakeAdmin(enabled=enabled)
    v = make_verifier({"payment-api": pay}, admin=admin)
    w = Watch(v.cfg, v.store)
    return pay, admin, v, w


def test_records_once_while_nothing_changes():
    _, _, v, w = setup()
    run_ticks(w, v, 5)
    sweeps = v.store.sweeps(10)
    assert len(sweeps) == 1 and sweeps[0]["verdict"] == VERIFIED
    assert sweeps[0]["note"] == "watch: watch started"
    assert w.state["payments_v2"]["checks"] == 5


def test_detects_flag_flipped_in_flagsmith_and_guard_going_silent():
    pay, admin, v, w = setup()
    run_ticks(w, v, 1)
    admin.enabled = True                  # someone re-enabled payments_v2 in the Flagsmith UI
    pay.evaluator = FixedEval(True, age=0)
    w._stop.clear()
    run_ticks(w, v, 1)
    pay._down = True                      # the service goes offline
    w._stop.clear()
    run_ticks(w, v, 1)
    notes = [s["note"] for s in reversed(v.store.sweeps(10))]
    verdicts = [s["verdict"] for s in reversed(v.store.sweeps(10))]
    assert verdicts == [VERIFIED, FAILED, FAILED]
    assert "Flagsmith OFF -> ON" in notes[1]
    assert "payment-api FAILED -> UNKNOWN" in notes[2]


def test_periodic_proof_when_due():
    _, _, v, w = setup()
    w.cfg.watch.proof_every_ms = 0
    run_ticks(w, v, 3)
    notes = [s["note"] for s in v.store.sweeps(10)]
    assert notes.count("watch: periodic proof, no change") == 2


def test_chain_stays_intact_across_watch_and_manual_sweeps():
    _, _, v, w = setup()
    run_ticks(w, v, 1)
    manual = v.sweep("payments_v2")
    w.cfg.watch.proof_every_ms = 0
    w._stop.clear()
    run_ticks(w, v, 1)
    latest = v.store.sweeps(1)[0]
    assert latest["previous_sha256"] == manual["integrity"]["sha256"]


def test_describe_change_wording():
    a = {"verdict": VERIFIED, "requested": {"enabled": False},
         "guards": [{"service": "s", "guard": "g", "instance_id": "i", "status": VERIFIED}]}
    b = {"verdict": UNKNOWN, "requested": {"enabled": False},
         "guards": [{"service": "s", "guard": "g", "instance_id": "i", "status": UNKNOWN}]}
    assert describe_change(a, b) == "verdict VERIFIED -> UNKNOWN; s VERIFIED -> UNKNOWN"
    assert fingerprint(a) != fingerprint(b)
    assert describe_change(None, a) == "watch started"


def test_shipped_configs_load():
    from pathlib import Path

    from jetvo.config import load_config

    root = Path(__file__).resolve().parents[1]
    for name in ("jetvo.yaml", "jetvo.docker.yaml"):
        cfg = load_config(root / name)
        assert cfg.watch.enabled
        assert set(cfg.services) == {"payment-api", "refund-worker", "background-processor"}


def test_jetvo_never_generates_requests():
    """No traffic generator exists, and the shipped configs can't define one."""
    from pathlib import Path

    import jetvo
    from jetvo.config import ServiceCfg

    pkg = Path(jetvo.__file__).parent
    assert not (pkg / "traffic.py").exists()
    assert "traffic" not in ServiceCfg.model_fields
    src = (pkg / "engine.py").read_text(encoding="utf-8")
    assert "TrafficGenerator" not in src and ".post(" not in src


def _snap(events: dict[str, list[int]], now: int) -> dict:
    return {"now": now, "flags": {}, "operations": {op: {"count": len(ts), "events": ts} for op, ts in events.items()}}


def test_drill_never_passes_on_silence():
    """Zero executions after a kill with zero real requests is UNKNOWN; blocked real requests are PASS."""
    from jetvo.config import FlagPolicy
    from jetvo.engine import Drill

    policy = FlagPolicy(protected_operations=["capturePayment"], max_propagation_ms=1000)
    d = Drill.__new__(Drill)
    d.clocks = {}
    t_kill = 1_000_000

    d.probe = lambda svc, since_local=None: _snap({}, t_kill + 5000)                            # nobody asked
    assert d._judge("bp", "f", policy, t_kill, 300, {"local"}, "normal_toggle")["verdict"] == "unknown"

    d.probe = lambda svc, since_local=None: _snap({"capturePayment.blocked": [t_kill + 2000]}, t_kill + 5000)
    r = d._judge("bp", "f", policy, t_kill, 300, {"local"}, "normal_toggle")                     # real job, held
    assert (r["verdict"], r["blocked_after_budget"]) == ("pass", 1)

    d.probe = lambda svc, since_local=None: _snap({"capturePayment": [t_kill + 3000]}, t_kill + 5000)
    assert d._judge("bp", "f", policy, t_kill, None, {"local"}, "normal_toggle")["verdict"] == "fail"   # ran late
