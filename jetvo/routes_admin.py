"""Management routes: registry, credentials, workspace settings, Flagsmith connection, flag policies, alert channels,
members and invitations, audit. Every route is scoped to one workspace and checks the caller's role there."""

from __future__ import annotations

import time
from typing import Any

import httpx
from fastapi import Header, HTTPException, Request

from .auth import RANK, new_probe_key
from .config import FlagPolicy
from .flagsmith_admin import FlagsmithAdmin
from .secretbox import hint
from .server import (ChannelsRequest, CredentialRequest, FlagsmithConnect, FlagsmithTest, InviteRequest, Registration,
                     RoleRequest, RotateRequest, WorkspacePatch, now)
from .store import DEFAULT_WS
from .workspaces import flagsmith_public


def admin_routes(c: Any) -> None:
    app, store, auth, box, spaces, scope, audit = c.app, c.store, c.auth, c.box, c.spaces, c.scope, c.audit

    # ---- guard registry ---------------------------------------------------------
    @app.post("/api/registry")
    def register(reg: Registration, request: Request, x_jetvo_token: str | None = Header(None)) -> dict[str, Any]:
        p = auth.application(x_jetvo_token, reg.service)
        if p is None:
            raise HTTPException(401, "bad application credential for this service")
        ws = p.workspace or DEFAULT_WS
        if ws not in spaces:
            raise HTTPException(401, "the credential's workspace no longer exists")
        known = {i["instance_id"] for i in store.instances(ws=ws)}
        try:
            key = store.register(reg.model_dump(), now(), probe_key=new_probe_key(), credential_id=p.credential_id, ws=ws)
        except PermissionError as exc:
            raise HTTPException(409, str(exc)) from exc
        if reg.instance_id not in known:
            store.audit(now(), p.actor, "instance.registered", reg.instance_id,
                        f"{reg.url} · guards {[g.get('name') for g in reg.guards]}", c.ip(request), ws=ws)
        return {"ok": True, "probe_key": key, "heartbeat_ms": 5000, "workspace": ws}

    @app.get("/api/registry")
    def registry(request: Request) -> list[dict[str, Any]]:
        rt, _ = scope(request)
        t, stale = now(), rt.cfg.verify.heartbeat_stale_ms
        return [{**i, "heartbeat_age_ms": t - i["last_seen"], "heartbeat_stale": t - i["last_seen"] > stale}
                for i in store.instances(ws=rt.ws)]

    @app.delete("/api/registry/{instance_id}")
    def forget(instance_id: str, request: Request) -> dict[str, Any]:
        rt, _ = scope(request, "admin")
        if not store.forget(instance_id, ws=rt.ws):
            raise HTTPException(404)
        audit(request, rt, "instance.forgotten", instance_id)
        return {"ok": True}

    @app.post("/api/instances/{instance_id}/resync")
    def resync(instance_id: str, request: Request) -> dict[str, Any]:
        rt, _ = scope(request, "operator")
        inst = next((i for i in store.instances(with_keys=True, ws=rt.ws) if i["instance_id"] == instance_id), None)
        if not inst:
            raise HTTPException(404)
        audit(request, rt, "instance.resync", instance_id)
        key = inst.get("probe_key") or c.token
        try:
            r = httpx.post(f"{inst['url'].rstrip('/')}/jetvo/refresh", timeout=10,
                           headers={"X-Jetvo-Token": key} if key else {})
            r.raise_for_status()
            return r.json()
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"resync failed: {type(exc).__name__}") from exc

    # ---- application credentials --------------------------------------------------
    @app.get("/api/credentials")
    def credentials(request: Request) -> list[dict[str, Any]]:
        rt, _ = scope(request)
        t, inst = now(), store.instances(ws=rt.ws)
        return [{**x, "active": not x["revoked_at"] and not (x["expires_at"] and x["expires_at"] < t),
                 "instances": sum(1 for i in inst if i.get("credential_id") == x["id"])} for x in store.credentials(ws=rt.ws)]

    @app.post("/api/credentials")
    def create_credential(body: CredentialRequest, request: Request) -> dict[str, Any]:
        rt, _ = scope(request, "admin")
        cr = auth.create_credential(body.service, body.label, ws=rt.ws)
        audit(request, rt, "credential.created", cr["id"], f"service={body.service} label={cr['label']}")
        return cr   # the only time the secret is ever returned

    @app.post("/api/credentials/{cid}/rotate")
    def rotate_credential(cid: str, body: RotateRequest, request: Request) -> dict[str, Any]:
        rt, _ = scope(request, "admin")
        cr = auth.rotate_credential(cid, body.grace_seconds * 1000, ws=rt.ws)
        if not cr:
            raise HTTPException(404, "no active credential with that id")
        audit(request, rt, "credential.rotated", cid, f"replaced by {cr['id']}, old secret valid {body.grace_seconds}s more")
        return cr

    @app.delete("/api/credentials/{cid}")
    def revoke_credential(cid: str, request: Request) -> dict[str, Any]:
        rt, _ = scope(request, "admin")
        if not store.revoke_credential(cid, now(), ws=rt.ws):
            raise HTTPException(404, "no active credential with that id")
        audit(request, rt, "credential.revoked", cid)
        return {"ok": True}

    # ---- the workspace itself ----------------------------------------------------------
    def channels_public(rt: Any) -> list[dict[str, Any]]:
        return rt.notifier.channels() if rt.notifier else []

    @app.get("/api/workspace")
    def workspace(request: Request) -> dict[str, Any]:
        rt, _ = scope(request)
        row = store.workspace(rt.ws) or {}
        s = row.get("settings") or {}
        return {"id": rt.ws, "name": rt.name, "role": request.state.role, "default": rt.ws == DEFAULT_WS,
                "created_at": row.get("created_at"), "configured": rt.configured, "problem": rt.problem,
                "flagsmith": flagsmith_public(row.get("flagsmith")) if rt.ws != DEFAULT_WS else
                {"url": rt.cfg.flagsmith.url, "source": "jetvo.yaml / bootstrap state", "token": "set (server-side)"},
                "watch": {"every_ms": rt.cfg.watch.every_ms, "proof_every_ms": rt.cfg.watch.proof_every_ms},
                "cooldown_ms": rt.notifier.cooldown_ms if rt.notifier else None,
                "channels": channels_public(rt), "emails": rt.notifier.smtp["to"] if rt.notifier else [],
                "smtp_relay": bool(rt.notifier and rt.notifier.smtp["host"]),
                "channels_source": "workspace" if ("alert_emails" in s or "webhooks_enc" in s) else
                ("install .env" if rt.ws == DEFAULT_WS else "none"),
                "drills": bool(rt.cfg.scenarios)}

    @app.patch("/api/workspace")
    def patch_workspace(body: WorkspacePatch, request: Request) -> dict[str, Any]:
        rt, _ = scope(request, "admin")
        row = store.workspace(rt.ws)
        s = dict(row.get("settings") or {})
        for k in ("every_ms", "proof_every_ms", "cooldown_ms"):
            v = getattr(body, k)
            if v is not None:
                s[k] = v
        store.update_workspace(rt.ws, settings=s, **({"name": body.name.strip()} if body.name else {}))
        spaces.reload(rt.ws)
        audit(request, rt, "workspace.updated", rt.ws, body.model_dump_json(exclude_none=True))
        return {"ok": True}

    @app.delete("/api/workspace")
    def delete_workspace(request: Request) -> dict[str, Any]:
        rt, _ = scope(request, "owner")
        if rt.ws == DEFAULT_WS:
            raise HTTPException(409, "the default workspace is defined by jetvo.yaml and cannot be deleted")
        spaces.remove(rt.ws)
        store.delete_workspace(rt.ws)
        store.audit(now(), c.principal(request).actor, "workspace.deleted", rt.ws, rt.name, c.ip(request), ws=DEFAULT_WS)
        return {"ok": True}

    # ---- connect an existing Flagsmith ------------------------------------------------------
    def _admin(body: FlagsmithTest, ws: str) -> FlagsmithAdmin:
        tok = body.token
        if not tok:
            stored = (store.workspace(ws) or {}).get("flagsmith") or {}
            tok = box.open(stored.get("token_enc")) if stored.get("token_enc") else None
        if not tok:
            raise HTTPException(400, "a Flagsmith admin API token is required")
        return FlagsmithAdmin(body.url, token=tok, timeout=8, token_type=body.token_type)

    @app.post("/api/workspace/flagsmith/test")
    def flagsmith_test(body: FlagsmithTest, request: Request) -> dict[str, Any]:
        """Check a Flagsmith connection and list what the token can see. Nothing is stored."""
        rt, _ = scope(request, "admin")
        if rt.ws == DEFAULT_WS:
            raise HTTPException(409, "the default workspace uses the Flagsmith in jetvo.yaml")
        fa = _admin(body, rt.ws)
        t0 = time.perf_counter()
        try:
            out: dict[str, Any] = {"ok": True, "projects": fa.projects()}
            if body.project:
                out["environments"] = fa.environments(body.project)
                out["features"] = fa.features(body.project)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"Flagsmith refused or unreachable: {str(exc)[:200]}") from exc
        out["latency_ms"] = round((time.perf_counter() - t0) * 1000)
        return out

    @app.put("/api/workspace/flagsmith")
    def flagsmith_connect(body: FlagsmithConnect, request: Request) -> dict[str, Any]:
        rt, p = scope(request, "admin")
        if rt.ws == DEFAULT_WS:
            raise HTTPException(409, "the default workspace uses the Flagsmith in jetvo.yaml")
        fa = _admin(body, rt.ws)
        try:
            projects = {x["id"]: x["name"] for x in fa.projects()}
            envs = {e["api_key"]: e["name"] for e in fa.environments(body.project)}
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"Flagsmith refused or unreachable: {str(exc)[:200]}") from exc
        if body.project not in projects or body.environment_key not in envs:
            raise HTTPException(400, "that project / environment is not visible with this token")
        old = (store.workspace(rt.ws) or {}).get("flagsmith") or {}
        token_plain = body.token or box.open(old.get("token_enc"))
        fs = {"url": body.url.rstrip("/"), "token_type": body.token_type, "project": body.project,
              "project_name": projects[body.project], "environment_key": body.environment_key,
              "environment_name": envs[body.environment_key],
              "token_enc": box.seal(token_plain), "token_hint": hint(token_plain),
              "connected_at": now(), "connected_by": p.actor}
        store.update_workspace(rt.ws, flagsmith=fs)
        spaces.reload(rt.ws)
        audit(request, rt, "flagsmith.connected", body.url, f"project {projects[body.project]} · env {envs[body.environment_key]}")
        return {"ok": True, "flagsmith": flagsmith_public(fs)}

    # ---- kill-switch flags and their policies --------------------------------------------------
    @app.get("/api/workspace/flags")
    def flags(request: Request) -> dict[str, Any]:
        rt, _ = scope(request)
        row = store.workspace(rt.ws) or {}
        editable = set((row.get("flags") or {}).keys())
        return {name: {**pol.model_dump(), "editable": name in editable or rt.ws != DEFAULT_WS,
                       "source": "workspace" if name in editable else "jetvo.yaml"} for name, pol in rt.cfg.flags.items()}

    @app.put("/api/workspace/flags/{name}")
    def put_flag(name: str, body: FlagPolicy, request: Request) -> dict[str, Any]:
        rt, _ = scope(request, "admin")
        if rt.ws == DEFAULT_WS and name in rt.cfg.flags and name not in ((store.workspace(rt.ws) or {}).get("flags") or {}):
            raise HTTPException(409, f"{name} is defined in jetvo.yaml; change it there")
        if rt.ws != DEFAULT_WS:
            fs = (store.workspace(rt.ws) or {}).get("flagsmith") or {}
            if not fs.get("token_enc"):
                raise HTTPException(409, "connect Flagsmith first")
            fa = FlagsmithAdmin(fs["url"], token=box.open(fs["token_enc"]), timeout=8, token_type=fs.get("token_type", "token"))
            try:
                fa.feature_id(fs["project"], name)
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(400, f"Flagsmith project has no feature {name!r}: {str(exc)[:150]}") from exc
        row = store.workspace(rt.ws)
        fl = dict(row.get("flags") or {})
        fl[name] = body.model_dump()
        store.update_workspace(rt.ws, flags=fl)
        spaces.reload(rt.ws)
        audit(request, rt, "flag.policy", name, f"protects {body.protected_operations} · staleness {body.max_staleness_ms} ms")
        return {"ok": True}

    @app.delete("/api/workspace/flags/{name}")
    def delete_flag(name: str, request: Request) -> dict[str, Any]:
        rt, _ = scope(request, "admin")
        row = store.workspace(rt.ws)
        fl = dict(row.get("flags") or {})
        if name not in fl:
            raise HTTPException(404, "not a workspace-managed flag")
        fl.pop(name)
        store.update_workspace(rt.ws, flags=fl)
        spaces.reload(rt.ws)
        audit(request, rt, "flag.removed", name)
        return {"ok": True}

    # ---- alert channels ---------------------------------------------------------------------------
    @app.put("/api/workspace/channels")
    def put_channels(body: ChannelsRequest, request: Request) -> dict[str, Any]:
        rt, _ = scope(request, "admin")
        row = store.workspace(rt.ws)
        s = dict(row.get("settings") or {})
        if body.use_install_defaults:
            if rt.ws != DEFAULT_WS:
                raise HTTPException(409, "only the default workspace may use the install's .env channels")
            s.pop("alert_emails", None)
            s.pop("webhooks_enc", None)
        else:
            import re

            bad = [e for e in body.emails if not re.match(r"^[^@\s]+@[^@\s]+$", e)]
            if bad or any(not u.startswith("https://") and not u.startswith("http://") for u in body.webhooks_add):
                raise HTTPException(400, "invalid email address or webhook URL")
            hooks = list(s.get("webhooks_enc") or [])
            hooks = [h for i, h in enumerate(hooks) if i not in set(body.webhooks_remove)]
            hooks += [box.seal(u.strip()) for u in body.webhooks_add]
            s["alert_emails"] = [e.strip().lower() for e in body.emails]
            s["webhooks_enc"] = hooks
        store.update_workspace(rt.ws, settings=s)
        new = spaces.reload(rt.ws)
        audit(request, rt, "channels.updated", rt.ws,
              f"{len(s.get('alert_emails', []))} email(s), {len(s.get('webhooks_enc', []))} webhook(s)")
        return {"ok": True, "channels": channels_public(new)}

    @app.get("/api/notifications")
    def notifications(request: Request, limit: int = 50) -> dict[str, Any]:
        rt, _ = scope(request)
        n = rt.notifier
        return {"enabled": n is not None, "channels": channels_public(rt),
                "events": sorted(n.events - {"test"}) if n else [], "cooldown_ms": n.cooldown_ms if n else None,
                "deliveries": store.notifications(min(limit, 200), ws=rt.ws)}

    @app.post("/api/notifications/test")
    def notification_test(request: Request) -> dict[str, Any]:
        rt, p = scope(request, "operator")
        if rt.notifier is None:
            raise HTTPException(409, "notifications are disabled in jetvo.yaml")
        audit(request, rt, "notifications.test")
        return {"results": rt.notifier.test(p.actor)}

    @app.get("/api/audit")
    def audit_log(request: Request, limit: int = 100) -> list[dict[str, Any]]:
        rt, _ = scope(request)
        return store.audit_log(min(limit, 500), ws=rt.ws)

    # ---- members, roles, invitations ------------------------------------------------------------
    @app.get("/api/workspace/members")
    def members(request: Request) -> dict[str, Any]:
        rt, _ = scope(request)
        return {"members": store.members(rt.ws), "invites": store.invites(rt.ws, now()), "roles": list(RANK)}

    @app.post("/api/workspace/invites")
    def invite(body: InviteRequest, request: Request) -> dict[str, Any]:
        rt, p = scope(request, "admin")
        if body.role == "owner" and request.state.role != "owner":
            raise HTTPException(403, "only an owner can invite another owner")
        tok = auth.invite(rt.ws, body.email, body.role, p.actor)
        link = f"{c.public_url}/?invite={tok}"
        audit(request, rt, "member.invited", body.email, f"role={body.role}")
        sent = None
        if rt.notifier and rt.notifier.smtp["host"]:
            sent = rt.notifier.send_invite(body.email, rt.name, body.role, link, p.actor)
        return {"ok": True, "link": link, "emailed": sent, "expires_in_days": 7}

    def owners(ws: str) -> list[str]:
        return [m["id"] for m in store.members(ws) if m["role"] == "owner"]

    @app.patch("/api/workspace/members/{uid}")
    def set_role(uid: str, body: RoleRequest, request: Request) -> dict[str, Any]:
        rt, _ = scope(request, "admin")
        cur = store.role(uid, rt.ws)
        if cur is None:
            raise HTTPException(404)
        if (body.role == "owner" or cur == "owner") and request.state.role != "owner":
            raise HTTPException(403, "only an owner can grant or remove the owner role")
        if cur == "owner" and body.role != "owner" and owners(rt.ws) == [uid]:
            raise HTTPException(409, "a workspace must keep at least one owner")
        store.set_membership(uid, rt.ws, body.role, now())
        audit(request, rt, "member.role", uid, f"{cur} -> {body.role}")
        return {"ok": True}

    @app.delete("/api/workspace/members/{uid}")
    def remove_member(uid: str, request: Request) -> dict[str, Any]:
        rt, _ = scope(request, "admin")
        cur = store.role(uid, rt.ws)
        if cur is None:
            raise HTTPException(404)
        if cur == "owner" and (request.state.role != "owner" or owners(rt.ws) == [uid]):
            raise HTTPException(409, "cannot remove this owner")
        store.remove_membership(uid, rt.ws)
        audit(request, rt, "member.removed", uid, f"was {cur}")
        return {"ok": True}
