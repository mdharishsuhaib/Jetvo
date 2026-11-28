"""Incident alerts: email (SMTP) and webhooks (Slack, Discord or generic JSON).

Alerts are raised only from real observations made by the watch: a sealed receipt that differs from the
previous one, a guard that stopped (or started) answering, Flagsmith becoming unreadable, or an unmonitored
gap found at startup. Nothing here invents an event. The only message Jetvo sends on request is a delivery
test, and it says so in its subject.

Every delivery attempt is written to the `notifications` table, including "no channel configured", so the
dashboard can show that an incident happened even if nobody was told.

Channels are configured with environment variables (secrets never live in jetvo.yaml):

  JETVO_ALERT_WEBHOOK_URL   one or more URLs, comma separated (Slack/Discord URLs get their native format)
  JETVO_SMTP_HOST / _PORT / _USER / _PASSWORD / _SECURITY (starttls | ssl | none)
  JETVO_ALERT_EMAIL_FROM, JETVO_ALERT_EMAIL_TO (comma separated)
  JETVO_PUBLIC_URL          base URL used for receipt links in alerts
"""

from __future__ import annotations

import os
import queue
import smtplib
import ssl
import threading
import time
from email.message import EmailMessage
from typing import Any
from urllib.parse import urlparse

import httpx

from .probe import now_ms
from .store import DEFAULT_WS, Store

EVENTS = {
    "verification.failed":   ("critical", "Kill switch OFF, but guards would still run"),
    "verification.unknown":  ("warning",  "Kill switch OFF, enforcement could not be proven"),
    "verification.verified": ("resolved", "Kill switch proven OFF on every registered guard"),
    "flag.changed":          ("info",     "Kill-switch flag changed in Flagsmith"),
    "guard.disconnected":    ("warning",  "A registered guard stopped answering"),
    "guard.reconnected":     ("resolved", "A guard is answering again"),
    "guard.stale":           ("warning",  "A guard is deciding on stale flag data"),
    "watch.error":           ("critical", "Jetvo cannot read Flagsmith"),
    "watch.recovered":       ("resolved", "Jetvo can read Flagsmith again"),
    "watch.gap":             ("warning",  "Jetvo was not monitoring for a period"),
    "test":                  ("info",     "Test alert (not an incident)"),
}
ALL_EVENTS = [e for e in EVENTS if e != "test"]


def _guard_key(g: dict[str, Any]) -> tuple[str, str]:
    return g["service"], g["guard"]


def _no_answer(g: dict[str, Any]) -> bool:
    return g.get("protection") == "no-answer" or (g["status"] == "UNKNOWN" and g.get("decision") is None)


def _stale(g: dict[str, Any]) -> bool:
    return g.get("source") == "stale" or ("flag data is" in (g.get("reason") or "") and g.get("decision") is not None)


def events_for(prev: dict[str, Any] | None, cur: dict[str, Any]) -> list[dict[str, Any]]:
    """Pure: which alert events does the step prev -> cur represent? (unit-tested)

    While the flag is ON the feature is simply running, so a FAILED verdict ("not engaged") is not an incident.
    Verification alerts fire only while the kill switch is requested OFF.
    """
    out: list[dict[str, Any]] = []
    flag = cur["flag"]
    on = cur["requested"].get("enabled")
    was_on = prev["requested"].get("enabled") if prev else None
    if prev is not None and on != was_on and on is not None:
        out.append({"event": "flag.changed", "detail": f"{flag} is now {'ON' if on else 'OFF (kill switch engaged)'} in Flagsmith"})

    if on is False:
        v, pv = cur["verdict"], (prev["verdict"] if prev and was_on is False else None)
        if v != pv:
            s = cur["summary"]
            if v == "FAILED":
                out.append({"event": "verification.failed", "detail": f"{s['failed']} of {s['guards']} guard(s) would still run"})
            elif v == "UNKNOWN":
                out.append({"event": "verification.unknown", "detail": f"{s['unknown']} of {s['guards']} guard(s) could not be verified"})
            elif v == "VERIFIED" and pv is not None:
                out.append({"event": "verification.verified", "detail": f"all {s['guards']} guard(s) deny with fresh state"})

    before = {_guard_key(g): g for g in (prev or {}).get("guards", [])}
    for g in cur["guards"]:
        k, p = _guard_key(g), before.get(_guard_key(g))
        who = f"{g['service']} / {g['guard']}"
        if _no_answer(g) and (p is None or not _no_answer(p)):
            out.append({"event": "guard.disconnected", "detail": f"{who}: {g['reason']}", "guard": k})
        elif p is not None and _no_answer(p) and not _no_answer(g):
            out.append({"event": "guard.reconnected", "detail": f"{who} answers again ({g['status']})", "guard": k})
        if _stale(g) and (p is None or not _stale(p)):
            out.append({"event": "guard.stale", "detail": f"{who}: {g['reason']}", "guard": k})
    return out


class Notifier:
    def __init__(self, store: Store, cooldown_ms: int = 60000, events: list[str] | None = None,
                 sync: bool = False, ws: str = DEFAULT_WS, webhooks: list[str] | None = None,
                 emails: list[str] | None = None, inherit_env: bool = True, workspace_name: str | None = None) -> None:
        """Channels: the SMTP relay is the server's (env). Recipients and webhooks belong to the workspace:
        given explicitly they win; only the default workspace falls back to the env values, so one customer's
        incidents can never be delivered to another customer's channel."""
        self.store, self.ws, self.workspace_name = store, ws, workspace_name
        self.cooldown_ms = cooldown_ms
        self.events = set(events or ALL_EVENTS) | {"test"}
        self.sync = sync
        self.public_url = os.environ.get("JETVO_PUBLIC_URL", "http://localhost:7070").rstrip("/")
        env_hooks = [u.strip() for u in os.environ.get("JETVO_ALERT_WEBHOOK_URL", "").split(",") if u.strip()]
        env_to = [a.strip() for a in os.environ.get("JETVO_ALERT_EMAIL_TO", "").split(",") if a.strip()]
        self.webhooks = list(webhooks) if webhooks is not None else (env_hooks if inherit_env else [])
        self.smtp = {
            "host": os.environ.get("JETVO_SMTP_HOST", "").strip(),
            "port": int(os.environ.get("JETVO_SMTP_PORT", "587") or 587),
            "user": os.environ.get("JETVO_SMTP_USER", ""),
            "password": os.environ.get("JETVO_SMTP_PASSWORD", ""),
            "security": os.environ.get("JETVO_SMTP_SECURITY", "").strip().lower(),
            "from": os.environ.get("JETVO_ALERT_EMAIL_FROM", "") or os.environ.get("JETVO_SMTP_USER", "") or "jetvo@localhost",
            "to": list(emails) if emails is not None else (env_to if inherit_env else []),
        }
        if not os.environ.get("JETVO_SMTP_PORT", "").strip():
            self.smtp["port"] = 1025 if self.smtp["host"] == "mailpit" else 587
        if not self.smtp["security"]:
            self.smtp["security"] = {465: "ssl", 587: "starttls"}.get(self.smtp["port"], "none")
        self._last: dict[tuple, int] = {}
        self._q: queue.Queue = queue.Queue()
        self._worker: threading.Thread | None = None

    # ---- what the dashboard may see (no secrets) ---------------------------------
    def channels(self) -> list[dict[str, Any]]:
        out = [{"type": "webhook", "target": self._webhook_label(u)} for u in self.webhooks]
        if self.smtp["host"] and self.smtp["to"]:
            out.append({"type": "email", "target": ", ".join(self.smtp["to"]),
                        "via": f"{self.smtp['host']}:{self.smtp['port']} ({self.smtp['security']})"})
        return out

    @staticmethod
    def _webhook_label(url: str) -> str:
        u = urlparse(url)
        kind = "discord" if "discord" in u.netloc else "slack" if "slack" in u.netloc else "webhook"
        return f"{kind} · {u.netloc}"

    # ---- raising events ----------------------------------------------------------------
    def test(self, by: str) -> list[dict[str, Any]]:
        """Delivery test requested by a person. Labelled as a test in its subject; never an incident."""
        msg = self._message("test", f"Requested by {by} from the Jetvo dashboard to check that alerts reach you.",
                            None, None, now_ms())
        return self._deliver(msg)

    def receipt_changed(self, prev: dict[str, Any] | None, cur: dict[str, Any]) -> list[str]:
        raised = []
        for ev in events_for(prev, cur):
            if self.emit(ev["event"], ev["detail"], flag=cur["flag"], receipt=cur, key=ev.get("guard")):
                raised.append(ev["event"])
        return raised

    def emit(self, event: str, detail: str, flag: str | None = None, receipt: dict[str, Any] | None = None,
             key: Any = None, force: bool = False) -> bool:
        if event not in self.events:
            return False
        now = now_ms()
        k = (event, flag, key)
        if not force and now - self._last.get(k, -10**15) < self.cooldown_ms:
            return False
        self._last[k] = now
        msg = self._message(event, detail, flag, receipt, now)
        if self.sync:
            self._deliver(msg)
        else:
            self._ensure_worker()
            self._q.put(msg)
        return True

    # ---- formatting -----------------------------------------------------------------------
    def _message(self, event: str, detail: str, flag: str | None, receipt: dict[str, Any] | None, at: int) -> dict[str, Any]:
        severity, title = EVENTS[event]
        link = (f"{self.public_url}/api/sweeps/{receipt['id']}/receipt.json?ws={self.ws}" if receipt and receipt.get("id")
                else self.public_url)
        subject = f"[Jetvo] {severity.upper()} · {title}" + (f" · {flag}" if flag else "")
        if self.ws != DEFAULT_WS:
            subject += f" · {self.workspace_name or self.ws}"
        lines = [title + ".", "", detail, ""]
        if self.ws != DEFAULT_WS:
            lines.insert(0, f"Workspace:   {self.workspace_name or self.ws} ({self.ws})")
        if receipt:
            lines += [f"Flag:        {receipt['flag']} (Flagsmith says {({True: 'ON', False: 'OFF', None: 'unreadable'})[receipt['requested'].get('enabled')]})",
                      f"Verdict:     {receipt['verdict']} - {receipt['headline']}",
                      f"Receipt:     {receipt.get('id', '(not sealed)')}"]
            if receipt.get("integrity"):
                lines.append(f"sha-256:     {receipt['integrity']['sha256']}")
            lines.append("")
            for g in receipt.get("guards", []):
                lines.append(f"  {g['status']:<8} {g['service']} / {g['guard']}: {g['reason']}")
            lines.append("")
        lines += [f"Observed at: {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(at / 1000))}",
                  f"Open:        {link}", "",
                  "Sent by Jetvo from a real observation of your registered guards."
                  if event != "test" else "This is a delivery test requested from the Jetvo dashboard. It is not an incident."]
        return {"event": event, "severity": severity, "title": title, "detail": detail, "flag": flag, "at": at,
                "workspace": self.ws,
                "receipt": receipt.get("id") if receipt else None, "verdict": receipt.get("verdict") if receipt else None,
                "subject": subject, "text": "\n".join(lines), "url": link}

    # ---- delivery -------------------------------------------------------------------------------
    def _ensure_worker(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._drain, name="jetvo-notify", daemon=True)
            self._worker.start()

    def _drain(self) -> None:
        while True:
            msg = self._q.get()
            try:
                self._deliver(msg)
            except Exception:  # noqa: BLE001 - a broken channel must never kill the worker
                pass

    def _deliver(self, msg: dict[str, Any]) -> list[dict[str, Any]]:
        results = []
        for url in self.webhooks:
            results.append(self._attempt("webhook", self._webhook_label(url), msg, lambda u=url: self._post(u, msg)))
        if self.smtp["host"] and self.smtp["to"]:
            results.append(self._attempt("email", ", ".join(self.smtp["to"]), msg, lambda: self._mail(msg)))
        if not results:
            row = {"at": now_ms(), "event": msg["event"], "flag": msg["flag"], "channel": "none", "target": "-",
                   "ok": False, "error": "no alert channel configured", "receipt": msg["receipt"], "subject": msg["subject"]}
            self.store.add_notification(row, ws=self.ws)
            results.append(row)
        return results

    def _attempt(self, channel: str, target: str, msg: dict[str, Any], send) -> dict[str, Any]:
        err = None
        for i in range(3):
            try:
                send()
                err = None
                break
            except Exception as exc:  # noqa: BLE001
                err = f"{type(exc).__name__}: {exc}"[:300]
                if not self.sync and i < 2:
                    time.sleep(1 + 3 * i)
        row = {"at": now_ms(), "event": msg["event"], "flag": msg["flag"], "channel": channel, "target": target,
               "ok": err is None, "error": err, "receipt": msg["receipt"], "subject": msg["subject"]}
        self.store.add_notification(row, ws=self.ws)
        return row

    def _post(self, url: str, msg: dict[str, Any]) -> None:
        host = urlparse(url).netloc
        if "discord" in host:
            body: dict[str, Any] = {"content": f"**{msg['subject']}**\n```\n{msg['text'][:1700]}\n```"}
        elif "slack" in host:
            body = {"text": f"*{msg['subject']}*\n```{msg['text'][:2800]}```"}
        else:
            body = {k: msg[k] for k in ("event", "severity", "title", "detail", "flag", "verdict", "receipt", "url", "at",
                                         "subject", "text", "workspace")}
        r = httpx.post(url, json=body, timeout=10)
        r.raise_for_status()

    def _mail(self, msg: dict[str, Any]) -> None:
        self._smtp_send(msg["subject"], msg["text"], self.smtp["to"], msg["event"])

    def send_invite(self, to: str, workspace: str, role: str, link: str, by: str) -> bool:
        """Email a workspace invitation to the invited person (not an incident; the link is never logged)."""
        text = (f"{by} invited you to the Jetvo workspace \"{workspace}\" as {role}.\n\n"
                f"Accept (valid 7 days, single use):\n{link}\n\n"
                "Jetvo verifies that emergency kill switches in Flagsmith are actually enforced by your services.")
        ok, err = True, None
        try:
            self._smtp_send(f"[Jetvo] You're invited to {workspace}", text, [to], "invite")
        except Exception as exc:  # noqa: BLE001
            ok, err = False, f"{type(exc).__name__}: {exc}"[:300]
        self.store.add_notification({"at": now_ms(), "event": "member.invite", "flag": None, "channel": "email",
                                     "target": to, "ok": ok, "error": err, "receipt": None,
                                     "subject": f"invitation as {role}"}, ws=self.ws)
        return ok

    def _smtp_send(self, subject: str, text: str, to: list[str], event: str) -> None:
        s = self.smtp
        em = EmailMessage()
        em["Subject"], em["From"], em["To"] = subject, s["from"], ", ".join(to)
        em["X-Jetvo-Event"] = event
        em.set_content(text)
        ctx = ssl.create_default_context()
        if s["security"] == "ssl":
            client = smtplib.SMTP_SSL(s["host"], s["port"], timeout=15, context=ctx)
        else:
            client = smtplib.SMTP(s["host"], s["port"], timeout=15)
        with client:
            if s["security"] == "starttls":
                client.starttls(context=ctx)
            if s["user"]:
                client.login(s["user"], s["password"])
            client.send_message(em)
