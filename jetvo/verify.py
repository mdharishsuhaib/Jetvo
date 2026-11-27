"""Active kill-switch verification.

Jetvo never infers safety from silence. For every registered guard it sends a dry-run probe that runs
the guard's real decision function (without invoking the protected handler), and classifies the answer:

  VERIFIED  reachable, fresh flag data showing OFF, and the guard DENIES the operation
  FAILED    the guard would still ALLOW the protected operation
  UNKNOWN   unreachable, timed out, wrong instance, guard missing, stale data, or state unreadable

Sweep verdict: any FAILED -> FAILED; else any UNKNOWN (or nothing to verify) -> UNKNOWN; else VERIFIED.

Scope: only registered, instrumented Jetvo guards. Jetvo does not claim that uninstrumented code paths
cannot run.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

import httpx

from .config import JetvoConfig
from .flagsmith_admin import FlagsmithAdmin, load_state
from .probe import now_ms
from .store import Store

VERIFIED, FAILED, UNKNOWN = "VERIFIED", "FAILED", "UNKNOWN"
SCHEMA = "jetvo.receipt/v1"
SCOPE = ("Registered, instrumented Jetvo guards only. Each guard was asked, via a dry-run probe that executes its "
         "real decision path without invoking the protected handler, whether the protected operation would run now. "
         "Code paths that are not protected by a registered guard are outside the scope of this receipt.")
Emit = Callable[[dict[str, Any]], None]


# ---- pure classification (unit-tested) ------------------------------------
def classify_guard(answer: dict[str, Any] | None, max_staleness_ms: int, instance_error: str | None = None) -> tuple[str, str]:
    if instance_error:
        return UNKNOWN, instance_error
    if answer is None:
        return UNKNOWN, "registered guard missing from the dry-run response"
    decision = answer.get("decision")
    observed, source, age = answer.get("observed_flag"), answer.get("source"), answer.get("config_age_ms")
    age_txt = "unknown age" if age is None else f"{age / 1000:.1f}s old"
    if decision == "allow":
        flag_txt = {True: "ON", False: "OFF", None: "unreadable"}[observed]
        return FAILED, f"guard would ALLOW the protected operation (observed flag {flag_txt}, {source} evaluation, data {age_txt})"
    if decision != "deny":
        return UNKNOWN, f"unrecognised decision {decision!r}"
    if observed is None:
        return UNKNOWN, (f"guard denies, but only by fail-closed fallback ({source}: {answer.get('detail') or 'no detail'}); "
                         "the flag state itself could not be confirmed")
    if age is None or age > max_staleness_ms:
        return UNKNOWN, f"guard denies, but its flag data is {age_txt} (limit {max_staleness_ms / 1000:.0f}s)"
    if observed is True:
        return UNKNOWN, f"guard denies, but it still reads the flag as ON (data {age_txt}); its state disagrees with Flagsmith"
    return VERIFIED, f"guard denies; fresh flag data shows OFF ({source} evaluation, data {age_txt})"


def overall(statuses: list[str], requested_enabled: bool | None) -> tuple[str, str]:
    failed, unknown = statuses.count(FAILED), statuses.count(UNKNOWN)
    if requested_enabled is True:
        return FAILED, "Kill switch is not engaged: the flag is still ON in Flagsmith."
    if failed:
        return FAILED, f"Kill switch not fully enforced: {failed} guard(s) would still allow execution."
    if not statuses:
        return UNKNOWN, "No registered guards to verify. Silence is not evidence."
    if unknown:
        return UNKNOWN, f"Insufficient evidence: {unknown} guard(s) could not be verified."
    if requested_enabled is None:
        return UNKNOWN, "Guards deny, but the requested state in Flagsmith could not be read."
    return VERIFIED, f"All {len(statuses)} registered guard(s) deny execution with fresh state."


# ---- receipt integrity ----------------------------------------------------
def canonical(receipt: dict[str, Any]) -> bytes:
    body = {k: v for k, v in receipt.items() if k != "integrity"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def seal(receipt: dict[str, Any], previous_sha256: str | None, key: str | None = None) -> dict[str, Any]:
    receipt["previous_sha256"] = previous_sha256
    digest = hashlib.sha256(canonical(receipt)).hexdigest()
    integrity: dict[str, Any] = {
        "algorithm": "sha256",
        "canonicalization": "JSON, sorted keys, separators (',',':'), UTF-8, 'integrity' field excluded",
        "sha256": digest,
    }
    if key:
        integrity["hmac_sha256"] = hmac.new(key.encode(), canonical(receipt), hashlib.sha256).hexdigest()
    receipt["integrity"] = integrity
    return receipt


def check_receipt(receipt: dict[str, Any], key: str | None = None) -> dict[str, Any]:
    integ = receipt.get("integrity", {})
    ok_hash = hashlib.sha256(canonical(receipt)).hexdigest() == integ.get("sha256")
    out: dict[str, Any] = {"sha256_valid": ok_hash}
    if "hmac_sha256" in integ:
        out["hmac_valid"] = bool(key) and hmac.compare_digest(
            hmac.new(key.encode(), canonical(receipt), hashlib.sha256).hexdigest(), integ["hmac_sha256"])
    out["valid"] = ok_hash and out.get("hmac_valid", True)
    return out


# ---- the verifier ---------------------------------------------------------
class Verifier:
    def __init__(self, cfg: JetvoConfig, store: Store, emit: Emit = lambda e: None) -> None:
        self.cfg, self.store, self.emit = cfg, store, emit
        fc = cfg.flagsmith
        state: dict[str, Any] = {}
        if not (fc.token and fc.environment_key and fc.project):
            state = load_state(fc.state_file)
        self.env_key = fc.environment_key or state["environment_key"]
        self.project = fc.project or state["project"]
        self.admin = FlagsmithAdmin(fc.url, token=fc.token or state["token"], timeout=5)
        self.token = os.environ.get("JETVO_TOKEN", "")
        self.receipt_key = os.environ.get("JETVO_RECEIPT_KEY") or None
        self.http = httpx.Client(timeout=cfg.verify.probe_timeout_ms / 1000)

    def _headers(self) -> dict[str, str]:
        return {"X-Jetvo-Token": self.token} if self.token else {}

    # targets = registered instances guarding this flag + expected services with no registration
    def targets(self, flag: str) -> list[dict[str, Any]]:
        policy = self.cfg.flags[flag]
        expected = policy.services or list(self.cfg.services)
        regs = [i for i in self.store.instances() if any(g["flag"] == flag for g in i["guards"])]
        out = [{**i, "registered": True} for i in regs]
        for svc in expected:
            if not any(i["service"] == svc for i in regs):
                out.append({"instance_id": None, "service": svc, "url": self.cfg.services[svc].url,
                            "guards": None, "registered": False, "last_seen": None})
        return out

    def _probe(self, t: dict[str, Any], flag: str) -> dict[str, Any]:
        nonce = uuid.uuid4().hex
        t0 = time.perf_counter()
        err, data = None, None
        try:
            r = self.http.post(f"{t['url'].rstrip('/')}/jetvo/guards/dry-run", json={"flag": flag, "nonce": nonce},
                               headers=self._headers())
            if r.status_code != 200:
                err = f"dry-run returned HTTP {r.status_code}"
            else:
                data = r.json()
        except httpx.TimeoutException:
            err = f"no response within {self.cfg.verify.probe_timeout_ms} ms (timeout)"
        except httpx.HTTPError as exc:
            err = f"unreachable: {type(exc).__name__}"
        except ValueError:
            err = "dry-run response was not JSON"
        rtt = round((time.perf_counter() - t0) * 1000, 1)
        if data is not None and not err:
            if data.get("nonce") != nonce:
                err = "nonce mismatch: response is not an answer to this probe"
            elif t["instance_id"] and data.get("instance_id") != t["instance_id"]:
                err = f"a different instance answered ({data.get('instance_id')})"
        return {"nonce": nonce, "rtt_ms": rtt, "error": err, "data": data}

    def _rows(self, t: dict[str, Any], flag: str, res: dict[str, Any], max_stale: int, now: int) -> list[dict[str, Any]]:
        data = res["data"] or {}
        answers = {g["guard"]: g for g in data.get("guards", [])}
        if t["registered"]:
            names = [g["name"] for g in t["guards"] if g["flag"] == flag]
            err = res["error"]
        else:  # expected by config but never registered: there is no guard we can hold to account
            names = ["(no guard registered)"]
            err = "expected service has not registered a Jetvo guard for this flag"
            if res["error"]:
                err += f"; configured URL is {res['error']}"
        rows = []
        for name in names:
            ans = None if err else answers.get(name)
            status, reason = classify_guard(ans, max_stale, err)
            rows.append({
                "service": t["service"], "instance_id": t["instance_id"] or data.get("instance_id"),
                "url": t["url"], "registered": t["registered"], "guard": name, "flag": flag,
                "status": status, "reason": reason,
                "decision": (ans or {}).get("decision"), "observed_flag": (ans or {}).get("observed_flag"),
                "source": (ans or {}).get("source"), "detail": (ans or {}).get("detail"),
                "config_age_ms": (ans or {}).get("config_age_ms"), "eval_ms": (ans or {}).get("eval_ms"),
                "probe_rtt_ms": res["rtt_ms"], "nonce": res["nonce"], "evaluated_at": data.get("evaluated_at"),
                "heartbeat_age_ms": (now - t["last_seen"]) if t.get("last_seen") else None,
            })
        return rows

    def sweep(self, flag: str, incident_id: str | None = None, note: str | None = None) -> dict[str, Any]:
        if flag not in self.cfg.flags:
            raise KeyError(flag)
        policy = self.cfg.flags[flag]
        created = now_ms()
        try:
            fid = self.admin.feature_id(self.project, flag)
            requested = {"source": "flagsmith-admin-api", "flagsmith_url": self.cfg.flagsmith.url,
                         "feature_id": fid, **self.admin.flag_state(self.env_key, fid), "error": None}
        except Exception as exc:  # noqa: BLE001
            requested = {"source": "flagsmith-admin-api", "flagsmith_url": self.cfg.flagsmith.url,
                         "enabled": None, "error": str(exc)[:200]}
        targets = self.targets(flag)
        with ThreadPoolExecutor(max_workers=max(1, min(16, len(targets)))) as pool:
            results = list(pool.map(lambda t: self._probe(t, flag), targets))
        now = now_ms()
        rows = [r for t, res in zip(targets, results) for r in self._rows(t, flag, res, policy.max_staleness_ms, now)]
        verdict, headline = overall([r["status"] for r in rows], requested.get("enabled"))
        prev = self.store.sweeps(limit=1)
        receipt = {
            "schema": SCHEMA,
            "id": "vrf_" + time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6],
            "incident_id": incident_id, "note": note, "flag": flag,
            "created_at": created, "completed_at": now_ms(),
            "verdict": verdict, "headline": headline, "scope": SCOPE,
            "requested": requested,
            "policy": {"max_staleness_ms": policy.max_staleness_ms, "probe_timeout_ms": self.cfg.verify.probe_timeout_ms,
                       "criticality": policy.criticality, "unknown_state": policy.unknown_state},
            "summary": {"guards": len(rows), "instances": len(targets),
                        "verified": sum(r["status"] == VERIFIED for r in rows),
                        "failed": sum(r["status"] == FAILED for r in rows),
                        "unknown": sum(r["status"] == UNKNOWN for r in rows)},
            "guards": rows,
            "risks": [f"{r['service']} / {r['guard']}: {r['status']} - {r['reason']}" for r in rows if r["status"] != VERIFIED],
        }
        seal(receipt, prev[0]["sha256"] if prev else None, self.receipt_key)
        self.store.save_sweep(receipt)
        self.emit({"type": "sweep", "receipt": receipt})
        return receipt

    def kill_and_verify(self, flag: str, wait_ms: int | None = None, kill: bool = True) -> dict[str, Any]:
        """Activate the kill switch through Flagsmith, then sweep until VERIFIED or the wait expires."""
        policy = self.cfg.flags[flag]
        wait_ms = policy.max_propagation_ms if wait_ms is None else wait_ms
        incident = "inc_" + time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        t_kill = now_ms()
        if kill:
            self.admin.set_flag(self.env_key, self.admin.feature_id(self.project, flag), False)
        self.emit({"type": "kill", "incident_id": incident, "flag": flag, "at": t_kill, "kill": kill})
        sweeps: list[dict[str, Any]] = []
        while True:
            r = self.sweep(flag, incident_id=incident, note="kill switch activated" if kill and not sweeps else None)
            sweeps.append({"id": r["id"], "verdict": r["verdict"], "t_ms": r["created_at"] - t_kill, "summary": r["summary"]})
            if r["verdict"] == VERIFIED or now_ms() - t_kill >= wait_ms:
                break
            time.sleep(self.cfg.verify.poll_every_ms / 1000)
        final = sweeps[-1]
        return {"incident_id": incident, "flag": flag, "kill_at": t_kill, "wait_ms": wait_ms,
                "verdict": final["verdict"], "final_sweep": final["id"],
                "time_to_verified_ms": final["t_ms"] if final["verdict"] == VERIFIED else None, "sweeps": sweeps}
