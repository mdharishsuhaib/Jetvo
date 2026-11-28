"""High availability: two Jetvo replicas on one database, exactly one watch leader, automatic failover."""

from __future__ import annotations

import time

import pytest

from jetvo import workspaces as W
from jetvo.config import JetvoConfig
from jetvo.store import Store

CFG = {"services": {}, "flags": {}, "watch": {"enabled": False}}


@pytest.fixture
def pair(monkeypatch, tmp_path):
    monkeypatch.setenv("JETVO_DB", str(tmp_path / "ha.db"))
    monkeypatch.delenv("JETVO_DATABASE_URL", raising=False)
    monkeypatch.delenv("JETVO_HEARTBEAT_URL", raising=False)
    monkeypatch.setenv("JETVO_SECRET_KEY", "k")
    monkeypatch.setenv("JETVO_HA", "on")
    monkeypatch.setattr(W, "LEASE_TTL_MS", 1200)
    monkeypatch.setattr(W, "LEASE_EVERY_MS", 300)
    made = []

    def make(name):
        monkeypatch.setenv("JETVO_REPLICA", name)
        ws = W.Workspaces(JetvoConfig.model_validate(CFG), Store())
        made.append(ws)
        return ws

    yield make
    for ws in made:
        ws._stop.set()


def until(fn, s=6.0):
    end = time.time() + s
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.1)
    return False


def test_one_leader_and_failover_after_crash(pair):
    a = pair("a")
    a.start()
    assert until(lambda: a.leader)
    b = pair("b")
    b.start()
    time.sleep(1.0)
    assert a.leader and not b.leader                       # never two leaders
    assert b.ha_status()["lease_holder"] == "a" and b.healthy()
    a._stop.set()                                          # crash: stops renewing, does not release
    t0 = time.time()
    assert until(lambda: b.leader)
    assert time.time() - t0 >= 0.4                         # waited for the lease to expire, not instant
    assert b.ha_status()["lease_holder"] == "b"


def test_clean_stop_hands_over_immediately(pair):
    a = pair("a")
    a.start()
    assert until(lambda: a.leader)
    b = pair("b")
    b.start()
    a.stop()                                               # releases the lease
    assert until(lambda: b.leader, 1.5)


def test_standby_picks_up_workspace_created_elsewhere(pair):
    a = pair("a")
    a.start()
    assert until(lambda: a.leader)
    b = pair("b")
    b.start()
    a.store.ensure_workspace("acme-1234", "Acme", 1)
    assert until(lambda: "acme-1234" in b and "acme-1234" in a)
    a.store.delete_workspace("acme-1234")
    assert until(lambda: "acme-1234" not in b)


def test_lease_is_exclusive(tmp_path, monkeypatch):
    monkeypatch.setenv("JETVO_DB", str(tmp_path / "l.db"))
    monkeypatch.delenv("JETVO_DATABASE_URL", raising=False)
    s = Store()
    assert s.try_lease("watch", "a", 1000, 500)
    assert not s.try_lease("watch", "b", 1200, 500)        # held by a
    assert s.try_lease("watch", "a", 1400, 500)            # a renews
    assert s.try_lease("watch", "b", 2000, 500)            # expired at 1900 -> b
    s.release_lease("watch", "a")                          # a no longer holds it: no effect
    assert s.lease("watch")["holder"] == "b"
