"""Background traffic generator: keeps real requests flowing through the services during a drill."""

from __future__ import annotations

import threading

import httpx

from .config import ServiceCfg


class TrafficGenerator:
    def __init__(self, services: dict[str, ServiceCfg]) -> None:
        self.services = services
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.sent = 0
        self.errors = 0
        self._lock = threading.Lock()

    def _loop(self, base: str, method: str, path: str, every_ms: int) -> None:
        client = httpx.Client(timeout=5)
        while not self._stop.is_set():
            try:
                client.request(method, f"{base.rstrip('/')}{path}")
                with self._lock:
                    self.sent += 1
            except httpx.HTTPError:
                with self._lock:
                    self.errors += 1
            self._stop.wait(every_ms / 1000)
        client.close()

    def start(self) -> None:
        for svc in self.services.values():
            for t in svc.traffic:
                th = threading.Thread(target=self._loop, args=(svc.url, t.method, t.path, t.every_ms), daemon=True)
                th.start()
                self._threads.append(th)

    def stop(self) -> None:
        self._stop.set()
        for th in self._threads:
            th.join(timeout=6)
