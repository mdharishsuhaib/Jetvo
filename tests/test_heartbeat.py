"""Dead man's switch: Jetvo pings an external monitor only while it is really checking."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from jetvo.config import JetvoConfig
from jetvo.store import Store
from jetvo.workspaces import Workspaces

CFG = {"services": {}, "flags": {"payments_v2": {"protected_operations": ["authorizePayment"]}},
       "watch": {"enabled": True}}


@pytest.fixture
def monitor():
    """A real HTTP endpoint standing in for Healthchecks.io / Better Stack / Uptime Kuma."""
    hits: list[str] = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/ping/abc", hits
    srv.shutdown()


def spaces(monkeypatch, tmp_path, url):
    monkeypatch.setenv("JETVO_HEARTBEAT_URL", url)
    monkeypatch.setenv("JETVO_SECRET_KEY", "k")
    monkeypatch.delenv("JETVO_DATABASE_URL", raising=False)
    monkeypatch.setenv("JETVO_DB", str(tmp_path / "j.db"))
    store = Store()
    return Workspaces(JetvoConfig.model_validate(CFG), store), store


def test_pings_while_healthy(monkeypatch, tmp_path, monitor):
    url, hits = monitor
    ws, _ = spaces(monkeypatch, tmp_path, url)
    monkeypatch.setattr(ws, "healthy", lambda: True)
    r = ws.pulse_once()
    assert r["sent"] is True and r["status"] == 200 and hits == ["/ping/abc"]


def test_silent_when_watch_stalls_or_database_down(monkeypatch, tmp_path, monitor):
    url, hits = monitor
    ws, store = spaces(monkeypatch, tmp_path, url)
    monkeypatch.setattr(ws, "healthy", lambda: False)          # a watch stopped checking
    assert ws.pulse_once()["sent"] is False
    monkeypatch.setattr(ws, "healthy", lambda: True)
    monkeypatch.setattr(store, "ping", lambda: False)          # database unreachable
    r = ws.pulse_once()
    assert r["sent"] is False and "database" in r["reason"]
    assert hits == []                                           # the missing ping is what raises the alarm


def test_monitor_unreachable_is_recorded_not_raised(monkeypatch, tmp_path):
    ws, _ = spaces(monkeypatch, tmp_path, "http://127.0.0.1:9/never")
    monkeypatch.setattr(ws, "healthy", lambda: True)
    r = ws.pulse_once()
    assert r["sent"] is False and r["reason"]
