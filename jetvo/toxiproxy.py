"""Minimal Toxiproxy client used to inject control-plane faults between services and Flagsmith."""

from __future__ import annotations

import httpx


class Toxiproxy:
    def __init__(self, url: str = "http://localhost:8474") -> None:
        self.url = url.rstrip("/")
        self.http = httpx.Client(timeout=10)

    def _proxy(self, name: str) -> dict:
        r = self.http.get(f"{self.url}/proxies/{name}")
        r.raise_for_status()
        return r.json()

    def reset(self) -> None:
        """Re-enable every proxy and drop every toxic."""
        self.http.post(f"{self.url}/reset").raise_for_status()

    def set_enabled(self, name: str, enabled: bool) -> None:
        p = self._proxy(name)
        self.http.post(
            f"{self.url}/proxies/{name}",
            json={"enabled": enabled, "listen": p["listen"], "upstream": p["upstream"]},
        ).raise_for_status()

    def add_toxic(self, proxy: str, kind: str, attributes: dict, stream: str = "downstream", name: str | None = None) -> None:
        self.http.post(
            f"{self.url}/proxies/{proxy}/toxics",
            json={"name": name or f"jetvo_{kind}_{stream}", "type": kind, "stream": stream, "toxicity": 1.0, "attributes": attributes},
        ).raise_for_status()

    def latency(self, proxy: str, ms: int, jitter: int = 0) -> None:
        self.add_toxic(proxy, "latency", {"latency": ms, "jitter": jitter})

    def blackhole(self, proxy: str) -> None:
        """Accept connections but never answer (timeout=0 means hold forever)."""
        self.add_toxic(proxy, "timeout", {"timeout": 0}, stream="upstream")
