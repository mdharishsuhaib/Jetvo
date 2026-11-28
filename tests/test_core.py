import time

from jetvo.config import FlagPolicy
from jetvo.engine import Drill
from jetvo.guard import SafeFlagsmith
from jetvo.probe import Probe


class FakeFlags:
    def __init__(self, enabled=True, boom=False):
        self.enabled, self.boom = enabled, boom

    def is_feature_enabled(self, name):
        return self.enabled


class FakeClient:
    def __init__(self, local=False, boom=False, last_ok=None):
        self.enable_local_evaluation = local
        self.boom = boom
        self.last_refresh_ok = last_ok

    def get_environment_flags(self):
        if self.boom:
            raise ConnectionError("flagsmith down")
        return FakeFlags(True)


def test_guard_blocks_when_unreachable():
    enabled, source, _ = SafeFlagsmith(FakeClient(boom=True)).evaluate("payments_v2")
    assert (enabled, source) == (False, "fallback")


def test_guard_allow_policy_keeps_running():
    enabled, _, _ = SafeFlagsmith(FakeClient(boom=True), unknown_state="allow").evaluate("x")
    assert enabled is True


def test_guard_blocks_stale_local_document():
    c = FakeClient(local=True, last_ok=time.time() - 30)
    enabled, source, detail = SafeFlagsmith(c, max_staleness_seconds=5).evaluate("x")
    assert (enabled, source) == (False, "stale")
    assert "old" in detail


def test_guard_fresh_local_document_is_trusted():
    c = FakeClient(local=True, last_ok=time.time())
    assert SafeFlagsmith(c, max_staleness_seconds=5).evaluate("x")[:2] == (True, "local")


def test_probe_records_and_filters():
    p = Probe("svc")
    p.record("op")
    cut = int(time.time() * 1000) + 5
    time.sleep(0.02)
    p.record("op")
    p.report_flag("f", True, "remote")
    snap = p.snapshot(since_ms=cut)
    assert snap["operations"]["op"]["count"] == 2
    assert len(snap["operations"]["op"]["events"]) == 1
    assert snap["flags"]["f"]["enabled"] is True


def test_diagnosis_fail_open():
    pol = FlagPolicy(protected_operations=["a"])
    finding, fix = Drill._diagnose({"fallback"}, "control_plane_disconnect", pol, True)
    assert "Fail-open" in finding and "unknown_state" in fix


def test_diagnosis_stale_local():
    pol = FlagPolicy(protected_operations=["a"])
    finding, _ = Drill._diagnose({"local"}, "stale_configuration", pol, False)
    assert "Stale local-evaluation" in finding


def test_diagnosis_slow_polling():
    pol = FlagPolicy(protected_operations=["a"], max_propagation_ms=2000)
    finding, fix = Drill._diagnose({"local"}, "normal_toggle", pol, False)
    assert "2000 ms" in finding and "refresh_interval" in fix


def test_drill_traffic_source_distinguishes_none_application_and_fixtures():
    from jetvo.engine import traffic_source

    assert traffic_source(0, 0) == "none"            # silence is not application traffic
    assert traffic_source(5, 0) == "application"
    assert traffic_source(0, 3) == "ci-fixture"
    assert traffic_source(5, 3) == "ci-fixture"      # any labelled fixture makes the run a test, never customer evidence
