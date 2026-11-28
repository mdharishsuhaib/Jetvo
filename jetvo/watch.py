"""24/7 enforcement watch.

A kill switch can be proven OFF at 14:02 and quietly stop being enforced at 03:00: a worker restarts
with a stale cache, a new instance comes up without a guard, someone flips the flag back on. The watch
keeps asking every registered guard, forever, using the same dry-run probes as a manual sweep.

Every few seconds it measures each flag. It seals a receipt onto the hash chain only when something
real happens (the verdict changes, or any guard's status changes), plus one periodic proof while
nothing changes, so the chain stays meaningful instead of filling with identical entries. Nothing is
ever invented: when Jetvo cannot measure (Flagsmith down, guard unreachable) that is recorded as such.

Jetvo itself can stop (host reboot, crash, deploy). Every watch process opens a session in the store and
beats it on every check, so after a restart the time nobody was watching is measured, written into the
first receipt of the new session (on the hash chain) and alerted. A gap is never presented as coverage.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

from .config import JetvoConfig
from .probe import now_ms
from .store import DEFAULT_WS, Store
from .verify import Verifier


def fingerprint(receipt: dict[str, Any]) -> tuple:
    """What counts as 'a change': overall verdict, requested state, and each guard's status."""
    return (
        receipt["verdict"],
        receipt["requested"].get("enabled"),
        tuple(sorted((g["service"], g["guard"], g["instance_id"] or "", g["status"]) for g in receipt["guards"])),
    )


def describe_change(prev: dict[str, Any] | None, cur: dict[str, Any]) -> str:
    if prev is None:
        return "watch started"
    parts = []
    if prev["verdict"] != cur["verdict"]:
        parts.append(f"verdict {prev['verdict']} -> {cur['verdict']}")
    if prev["requested"].get("enabled") != cur["requested"].get("enabled"):
        on = {True: "ON", False: "OFF", None: "unreadable"}
        parts.append(f"Flagsmith {on[prev['requested'].get('enabled')]} -> {on[cur['requested'].get('enabled')]}")
    before = {(g["service"], g["guard"]): g["status"] for g in prev["guards"]}
    for g in cur["guards"]:
        k = (g["service"], g["guard"])
        if k not in before:
            parts.append(f"{g['service']} appeared ({g['status']})")
        elif before[k] != g["status"]:
            parts.append(f"{g['service']} {before[k]} -> {g['status']}")
    for k in before.keys() - {(g["service"], g["guard"]) for g in cur["guards"]}:
        parts.append(f"{k[0]} disappeared")
    return "; ".join(parts) or "guard set changed"


def fmt_ms(ms: int) -> str:
    s = ms // 1000
    if s < 120:
        return f"{s}s"
    if s < 7200:
        return f"{s // 60}m {s % 60}s"
    return f"{s // 3600}h {(s % 3600) // 60}m"


def gaps_from_sessions(sessions: list[dict[str, Any]], min_ms: int) -> list[dict[str, Any]]:
    """Unmonitored windows between watch sessions (newest first)."""
    out = []
    for s in sessions:
        g = s.get("gap_before")
        if g is not None and g > min_ms:
            out.append({"from": s["started_at"] - g, "to": s["started_at"], "ms": g})
    return out


class Watch:
    def __init__(self, cfg: JetvoConfig, store: Store, busy: Callable[[], bool] = lambda: False,
                 notifier: Any = None, ws: str = DEFAULT_WS, own_session: bool = True) -> None:
        self.cfg, self.store, self.busy, self.notifier = cfg, store, busy, notifier
        self.ws, self.own_session = ws, own_session
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.state: dict[str, dict[str, Any]] = {}   # flag -> live status
        self._last: dict[str, dict[str, Any]] = {}   # flag -> last *recorded* receipt
        self._last_fp: dict[str, tuple] = {}
        self._started_note: dict[str, str] = {}      # flag -> note for the first receipt of this session
        self.started_at: int | None = None
        self.last_error: str | None = None
        self.last_check_at: int | None = None
        self.session_id: int | None = None
        self.gap: dict[str, Any] | None = None       # the unmonitored window before this session, if any
        self._errors = 0
        self._error_alerted = False

    # ---- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        if not self.cfg.watch.enabled or self._thread:
            return
        self.started_at = now_ms()
        if self.own_session:
            self.open_session(self.started_at)
        else:
            self._carry_state()
        self._thread = threading.Thread(target=self._run, name=f"jetvo-watch-{self.ws}", daemon=True)
        self._thread.start()

    def gap_text(self, prev: dict[str, Any], now: int) -> str:
        clean = prev.get("stopped_at") is not None
        return (f"not monitored for {fmt_ms(now - prev['last_beat'])} "
                f"({time.strftime('%H:%M:%S', time.gmtime(prev['last_beat'] / 1000))} -> "
                f"{time.strftime('%H:%M:%S', time.gmtime(now / 1000))} UTC, "
                f"{'clean shutdown' if clean else 'Jetvo stopped without a clean shutdown'})")

    def adopt_gap(self, gap: dict[str, Any] | None, text: str | None) -> None:
        """A workspace watch that does not own the process session still records and alerts the same gap."""
        if gap and text:
            self.gap = gap
            for flag in self.cfg.flags:
                self._started_note[flag] = text
            if self.notifier:
                self.notifier.emit("watch.gap", f"Jetvo was {text}. Nothing was verified during that window.", force=True)

    def open_session(self, now: int) -> None:
        """Measure the gap since the previous watch process last checked, and carry its state forward."""
        sid, prev = self.store.start_watch_session(now)
        self.session_id = sid
        last_sweep = self.store.last_sweep_at(self.ws)
        if prev is not None:
            gap_ms = now - prev["last_beat"]
            if gap_ms > self.cfg.watch.gap_alert_ms:
                clean = prev.get("stopped_at") is not None
                self.adopt_gap({"from": prev["last_beat"], "to": now, "ms": gap_ms, "clean_shutdown": clean},
                               self.gap_text(prev, now))
        elif last_sweep:
            # receipts exist but no session history (upgraded install): say so instead of implying coverage
            for flag in self.cfg.flags:
                self._started_note[flag] = "first watch session recorded; earlier coverage is not known"
        self._carry_state()

    def _carry_state(self) -> None:
        # Continue from the last sealed receipt per flag, so a restart doesn't re-report an unchanged state.
        for s in self.store.sweeps(limit=200, ws=self.ws):
            if s["flag"] in self.cfg.flags and s["flag"] not in self._last:
                rc = self.store.sweep(s["id"], ws=self.ws)
                if rc:
                    self._last[s["flag"]], self._last_fp[s["flag"]] = rc, fingerprint(rc)

    def stop(self) -> None:
        self._stop.set()
        if self.session_id is not None:
            self.store.stop_watch_session(self.session_id, now_ms())

    def status(self) -> dict[str, Any]:
        try:
            sessions = self.store.watch_sessions(limit=50)
        except Exception:  # noqa: BLE001  database unreachable: report live state, gaps unknown
            sessions = None
        return {
            "enabled": self.cfg.watch.enabled,
            "running": bool(self._thread and self._thread.is_alive()),
            "started_at": self.started_at,
            "every_ms": self.cfg.watch.every_ms,
            "proof_every_ms": self.cfg.watch.proof_every_ms,
            "last_error": self.last_error,
            "last_check_at": self.last_check_at,
            "flags": self.state,
            "gap_before_start": self.gap,
            "gaps": gaps_from_sessions(sessions, self.cfg.watch.gap_alert_ms)[:20] if sessions is not None else [],
            "sessions": len(sessions) if sessions is not None else None,
        }

    # ---- loop ------------------------------------------------------------
    def _flagsmith_failed(self, msg: str) -> None:
        self.last_error = msg
        self._errors += 1
        if self.notifier and not self._error_alerted and self._errors >= self.cfg.watch.error_after_checks:
            self._error_alerted = True
            self.notifier.emit("watch.error", f"{msg} ({self._errors} consecutive checks). Kill-switch state cannot be "
                                              "verified until Flagsmith is readable again.", force=True)

    def _flagsmith_ok(self) -> None:
        if self._error_alerted and self.notifier:
            self.notifier.emit("watch.recovered", f"Flagsmith is readable again after {self._errors} failed checks.",
                               force=True)
        self._errors, self._error_alerted, self.last_error = 0, False, None

    def _run(self) -> None:
        ctx: dict[str, Any] = {"verifier": None}
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                self._tick(ctx)
            except Exception as exc:  # noqa: BLE001  e.g. database outage: report it, keep the watch alive
                self.last_error = f"watch could not complete a check: {type(exc).__name__}: {exc}"[:300]
                ctx["verifier"] = None
            self._stop.wait(max(0.0, self.cfg.watch.every_ms / 1000 - (time.monotonic() - t0)))

    def _tick(self, ctx: dict[str, Any]) -> None:
        last, last_fp = self._last, self._last_fp
        if self.session_id is not None:
            self.store.beat_watch_session(self.session_id, now_ms())
        if self.busy():                           # an incident is sweeping every second already
            return
        if not self.cfg.flags:                    # nothing to verify yet: stay alive (session beats), no Flagsmith call
            self.last_error = None
            return
        try:
            ctx["verifier"] = verifier = ctx["verifier"] or Verifier(self.cfg, self.store, ws=self.ws)
        except Exception as exc:  # noqa: BLE001  Flagsmith not ready yet: say so, retry
            self._flagsmith_failed(f"cannot reach Flagsmith: {exc}"[:300])
            for flag in self.cfg.flags:
                self.state[flag] = {**self.state.get(flag, {}), "checked_at": now_ms(), "error": self.last_error}
            return

        readable = False
        for flag in self.cfg.flags:
            try:
                cur = verifier.sweep(flag, persist=False)
            except Exception as exc:  # noqa: BLE001
                self.state[flag] = {**self.state.get(flag, {}), "checked_at": now_ms(), "error": str(exc)[:300]}
                continue
            readable = readable or cur["requested"].get("enabled") is not None
            fp = fingerprint(cur)
            prev = last.get(flag)
            changed = fp != last_fp.get(flag)
            started = flag in self._started_note or flag not in self.state
            due = prev is None or cur["created_at"] - prev["created_at"] >= self.cfg.watch.proof_every_ms
            st = self.state.setdefault(flag, {"checks": 0, "since": cur["created_at"]})
            if changed or due or started:
                what = describe_change(prev, cur) if changed else "no change"
                if started:
                    extra = self._started_note.pop(flag, "")
                    note = "watch: watch started" + (f"; {extra}" if extra else "") + (f"; {what}" if changed and prev else "")
                else:
                    note = f"watch: {what}" if changed else "watch: periodic proof, no change"
                verifier.record(cur, note=note)
                if changed and self.notifier:
                    self.notifier.receipt_changed(prev, cur)
                last[flag], last_fp[flag] = cur, fp
                if changed:
                    st["since"] = cur["created_at"]
                    st["last_change"] = {"at": cur["created_at"], "what": note[7:], "receipt": cur["id"]}
            st.update({
                "verdict": cur["verdict"], "summary": cur["summary"], "requested": cur["requested"].get("enabled"),
                "checked_at": cur["created_at"], "check_ms": cur["completed_at"] - cur["created_at"],
                "last_receipt": last[flag]["id"], "error": cur["requested"].get("error"),
                "traffic": cur.get("traffic"),
            })
            st["checks"] = st.get("checks", 0) + 1
        self.last_check_at = now_ms()
        if readable or not self.cfg.flags:
            self._flagsmith_ok()
        else:
            self._flagsmith_failed("Flagsmith state unreadable on every flag")
