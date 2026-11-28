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
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

import httpx

from .config import JetvoConfig
from .flagsmith_admin import FlagsmithAdmin, load_state
from .probe import now_ms
from .store import DEFAULT_WS, Store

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


# Two different questions, never merged:
#   protection - is the operation blocked right now?           (fail-closed behaviour answers this)
#   proof      - did the guard demonstrably receive the OFF?    (only VERIFIED answers this)
PROVEN_OFF, BLOCKED_UNPROVEN, STILL_RUNS, NO_ANSWER = "proven-off", "blocked-unproven", "still-runs", "no-answer"


def protection(status: str, decision: str | None) -> str:
    if status == VERIFIED:
        return PROVEN_OFF
    if decision == "allow":
        return STILL_RUNS
    if decision == "deny":
        return BLOCKED_UNPROVEN  # denied, but by fail-closed fallback or on data Jetvo can't accept as proof
    return NO_ANSWER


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


def verify_chain(receipts: list[dict[str, Any]], key: str | None = None) -> dict[str, Any]:
    """Check a workspace's receipt chain (receipts in sealing order).

    tampered  a receipt whose content no longer matches its own sha256 (or HMAC)
    dangling  a receipt pointing at a predecessor that does not exist (something was deleted)
    forks     two receipts sealed on the same predecessor: each is intact, but the chain branched (two sweeps
              sealed concurrently; prevented since schema v4, reported here rather than hidden)
    Nothing is repaired: history is reported as it is.
    """
    by_sha = {r["integrity"]["sha256"]: r for r in receipts if r.get("integrity")}
    tampered = [r["id"] for r in receipts if not check_receipt(r, key)["valid"]]
    dangling = [r["id"] for r in receipts if r.get("previous_sha256") and r["previous_sha256"] not in by_sha]
    children: dict[str | None, list[str]] = {}
    for r in receipts:
        children.setdefault(r.get("previous_sha256"), []).append(r["id"])
    forks = [{"after": p, "receipts": ids} for p, ids in children.items() if len(ids) > 1]
    head = receipts[-1]["integrity"]["sha256"] if receipts else None
    reached, cur = 0, head
    while cur and cur in by_sha and reached <= len(receipts):
        reached += 1
        cur = by_sha[cur].get("previous_sha256")
    return {"checked": len(receipts), "tampered": tampered, "dangling": dangling, "forks": forks,
            "reachable_from_head": reached, "head": head, "valid": not tampered and not dangling,
            "linear": not forks and reached == len(receipts)}


# ---- the verifier ---------------------------------------------------------
class Verifier:
    workspace: str = DEFAULT_WS   # whose registry and whose hash chain this verifier works on

    def __init__(self, cfg: JetvoConfig, store: Store, emit: Emit = lambda e: None, ws: str = DEFAULT_WS) -> None:
        self.cfg, self.store, self.emit, self.workspace = cfg, store, emit, ws
        fc = cfg.flagsmith
        state: dict[str, Any] = {}
        if not (fc.token and fc.environment_key and fc.project):
            state = load_state(fc.state_file)
        self.env_key = fc.environment_key or state["environment_key"]
        self.project = fc.project or state["project"]
        self.admin = FlagsmithAdmin(fc.url, token=fc.token or state["token"], timeout=5, token_type=fc.token_type)
        self.token = os.environ.get("JETVO_TOKEN", "")
        self.receipt_key = os.environ.get("JETVO_RECEIPT_KEY") or None
        self.http = httpx.Client(timeout=cfg.verify.probe_timeout_ms / 1000)

    def _headers(self, t: dict[str, Any] | None = None) -> dict[str, str]:
        key = (t or {}).get("probe_key") or self.token
        return {"X-Jetvo-Token": key} if key else {}

    # targets = registered instances guarding this flag + expected services with no registration
    def targets(self, flag: str) -> list[dict[str, Any]]:
        policy = self.cfg.flags[flag]
        expected = policy.services or list(self.cfg.services)
        regs = [i for i in self.store.instances(with_keys=True, ws=self.workspace) if any(g["flag"] == flag for g in i["guards"])]
        out = [{**i, "registered": True} for i in regs]
        for svc in expected:
            if not any(i["service"] == svc for i in regs):
                url = self.cfg.services[svc].url if svc in self.cfg.services else None
                out.append({"instance_id": None, "service": svc, "url": url,
                            "guards": None, "registered": False, "last_seen": None})
        return out

    def _probe(self, t: dict[str, Any], flag: str) -> dict[str, Any]:
        nonce = uuid.uuid4().hex
        if not t["url"]:   # expected by the workspace's policy, but it never told Jetvo where it runs
            return {"nonce": nonce, "rtt_ms": 0.0, "error": None, "data": None}
        t0 = time.perf_counter()
        err, data = None, None
        try:
            r = self.http.post(f"{t['url'].rstrip('/')}/jetvo/guards/dry-run", json={"flag": flag, "nonce": nonce},
                               headers=self._headers(t))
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
            iid = t["instance_id"] or data.get("instance_id")
            rows.append({
                "service": t["service"], "instance_id": iid,
                "url": t["url"], "registered": t["registered"], "guard": name, "flag": flag,
                "status": status, "reason": reason,
                "protection": protection(status, (ans or {}).get("decision")),
                "decision": (ans or {}).get("decision"), "observed_flag": (ans or {}).get("observed_flag"),
                "source": (ans or {}).get("source"), "detail": (ans or {}).get("detail"),
                "config_age_ms": (ans or {}).get("config_age_ms"), "eval_ms": (ans or {}).get("eval_ms"),
                "probe_rtt_ms": res["rtt_ms"], "nonce": res["nonce"], "evaluated_at": data.get("evaluated_at"),
                "heartbeat_age_ms": (now - t["last_seen"]) if t.get("last_seen") else None,
                "sdk": t.get("sdk"),
                "traffic": self._traffic(iid, name, (ans or {}).get("traffic"), now),
            })
        return rows

    # Real-traffic telemetry: cumulative counters reported by the guard, turned into "since the previous check".
    # Shared across Verifier instances so manual sweeps and the watch see the same baseline.
    _traffic_seen: dict[tuple[str, str], dict[str, int]] = {}
    _traffic_lock = threading.Lock()

    @classmethod
    def _traffic(cls, iid: str | None, guard: str, rep: dict[str, Any] | None, now: int) -> dict[str, Any]:
        if not isinstance(rep, dict) or "executed" not in rep:
            return {"reported": False}
        ex, bl, since = int(rep.get("executed", 0)), int(rep.get("blocked", 0)), rep.get("since")
        out: dict[str, Any] = {"reported": True, "executed_total": ex, "blocked_total": bl, "counting_since": since,
                               "collected_at": now, "executed_delta": None, "blocked_delta": None, "window_ms": None}
        k = (iid or "?", guard)
        with cls._traffic_lock:
            prev = cls._traffic_seen.get(k)
            if prev and prev["since"] == since and ex >= prev["executed"] and bl >= prev["blocked"]:
                out.update(executed_delta=ex - prev["executed"], blocked_delta=bl - prev["blocked"],
                           window_ms=now - prev["at"])
            cls._traffic_seen[k] = {"executed": ex, "blocked": bl, "since": since, "at": now}
        return out

    @staticmethod
    def traffic_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
        rep = [r["traffic"] for r in rows if (r.get("traffic") or {}).get("reported")]
        windowed = [t for t in rep if t["executed_delta"] is not None]
        return {
            "guards_reporting": len(rep), "guards_silent": len(rows) - len(rep),
            "executed_since_last": sum(t["executed_delta"] for t in windowed) if windowed else None,
            "blocked_since_last": sum(t["blocked_delta"] for t in windowed) if windowed else None,
            "executed_total": sum(t["executed_total"] for t in rep), "blocked_total": sum(t["blocked_total"] for t in rep),
            "note": ("counters of real requests reported by the guards themselves; Jetvo generates none"
                     if rep else "no guard reported traffic counters: missing telemetry, not zero traffic"),
        }

    def sweep(self, flag: str, incident_id: str | None = None, note: str | None = None,
              persist: bool = True) -> dict[str, Any]:
        """Probe every target for `flag` right now. With persist=False the result is measured but not
        sealed or stored (the 24/7 watch uses this, then records only changes and periodic proofs)."""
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
        unproven = sum(r["protection"] == BLOCKED_UNPROVEN for r in rows)
        if verdict == UNKNOWN and unproven:
            headline += (f" {unproven} of them deny only by fail-closed fallback or on data too old to count: "
                         "protected right now, but not proven to have received the kill switch.")
        receipt = {
            "schema": SCHEMA,
            "id": "vrf_" + time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6],
            "workspace": self.workspace,
            "incident_id": incident_id, "note": note, "flag": flag,
            "created_at": created, "completed_at": now_ms(),
            "verdict": verdict, "headline": headline, "scope": SCOPE,
            "requested": requested,
            "policy": {"max_staleness_ms": policy.max_staleness_ms, "probe_timeout_ms": self.cfg.verify.probe_timeout_ms,
                       "criticality": policy.criticality, "unknown_state": policy.unknown_state},
            "summary": {"guards": len(rows), "instances": len(targets),
                        "verified": sum(r["status"] == VERIFIED for r in rows),
                        "failed": sum(r["status"] == FAILED for r in rows),
                        "unknown": sum(r["status"] == UNKNOWN for r in rows),
                        "blocked_unproven": unproven},
            "traffic": self.traffic_summary(rows),
            "guards": rows,
            "risks": [f"{r['service']} / {r['guard']}: {r['status']} - {r['reason']}" for r in rows if r["status"] != VERIFIED],
        }
        return self.record(receipt) if persist else receipt

    # One chain for the whole process: the watch, manual sweeps and incidents all append to it.
    _chain_lock = threading.Lock()

    def record(self, receipt: dict[str, Any], note: str | None = None) -> dict[str, Any]:
        """Seal a measured receipt onto the hash chain and store it."""
        if note is not None:
            receipt["note"] = note
        with Verifier._chain_lock, self.store.sealing(self.workspace):
            seal(receipt, self.store.chain_head(self.workspace), self.receipt_key)
            self.store.save_sweep(receipt, ws=self.workspace)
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
