"""Jetvo API + dashboard server.

Every management route is authenticated (session cookie + CSRF header, or the automation bearer token) and
scoped to one workspace: the X-Jetvo-Workspace header (or ?ws=) selects it, and the caller's role in that
workspace decides what they may do (see auth.py). Applications authenticate with their own credential; the
credential decides which workspace their instances belong to.
"""

from __future__ import annotations

import mimetypes
import os
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import __version__
from .auth import CSRF_HEADER, SESSION_COOKIE, SESSION_TTL_MS, Auth, Busy, NeedEnrol, NeedOTP, Principal, at_least
from .config import JetvoConfig
from .secretbox import SecretBox
from .store import DEFAULT_WS, Store
from .workspaces import Runtime, Workspaces, slug

mimetypes.add_type("image/webp", ".webp")  # slim base images lack /etc/mime.types, so .webp would be octet-stream

STATIC = Path(__file__).parent / "static"
NAME = r"^[A-Za-z0-9._-]+$"
EMAIL = r"^[^@\s]+@[^@\s]+$"


class DrillRequest(BaseModel):
    flag: str
    scenarios: list[str] | None = None


class ToggleRequest(BaseModel):
    enabled: bool


class VerifyRequest(BaseModel):
    flag: str
    kill: bool = False            # activate the kill switch in Flagsmith first
    wait_ms: int | None = None    # with kill: keep sweeping until VERIFIED or this elapses (default: propagation budget)
    sync: bool = False            # with kill: block until the incident finishes (CLI)


class Registration(BaseModel):
    instance_id: str = Field(min_length=1, max_length=200)
    service: str = Field(min_length=1, max_length=100, pattern=NAME)
    url: str = Field(min_length=1, max_length=500, pattern=r"^https?://")
    guards: list[dict[str, str]] = []
    started_at: int | None = None
    sdk: dict[str, str] | None = None


class LoginRequest(BaseModel):
    user: str = "admin"
    password: str
    otp: str | None = Field(None, max_length=10)


class OTPRequest(BaseModel):
    code: str = Field(min_length=6, max_length=10)
    password: str | None = None        # required to disable


class SignupRequest(BaseModel):
    email: str = Field(pattern=EMAIL, max_length=200)
    password: str = Field(min_length=10, max_length=200)
    name: str = Field("", max_length=100)
    workspace: str = Field(min_length=1, max_length=80)


class AcceptRequest(BaseModel):
    token: str
    password: str = Field(min_length=10, max_length=200)
    name: str = Field("", max_length=100)


class PasswordRequest(BaseModel):
    current: str
    new: str = Field(min_length=10, max_length=200)


class CredentialRequest(BaseModel):
    service: str = Field(min_length=1, max_length=100, pattern=NAME)
    label: str = Field("", max_length=100)


class RotateRequest(BaseModel):
    grace_seconds: int = Field(300, ge=0, le=7 * 24 * 3600)


class WorkspaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class WorkspacePatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=80)
    every_ms: int | None = Field(None, ge=1000, le=3_600_000)
    proof_every_ms: int | None = Field(None, ge=10_000, le=86_400_000)
    cooldown_ms: int | None = Field(None, ge=0, le=86_400_000)


class FlagsmithTest(BaseModel):
    url: str = Field(pattern=r"^https?://", max_length=300)
    token: str | None = Field(None, max_length=300)    # omitted: reuse the stored (encrypted) token
    token_type: str = Field("token", pattern=r"^(token|api-key)$")
    project: int | None = None


class FlagsmithConnect(FlagsmithTest):
    project: int
    environment_key: str = Field(min_length=1, max_length=100)


class ChannelsRequest(BaseModel):
    emails: list[str] = Field(default_factory=list, max_length=20)
    webhooks_add: list[str] = Field(default_factory=list, max_length=10)
    webhooks_remove: list[int] = Field(default_factory=list)
    use_install_defaults: bool = False   # default workspace only: fall back to the .env channels


class InviteRequest(BaseModel):
    email: str = Field(pattern=EMAIL, max_length=200)
    role: str = Field("viewer", pattern=r"^(viewer|operator|admin|owner)$")


class RoleRequest(BaseModel):
    role: str = Field(pattern=r"^(viewer|operator|admin|owner)$")


PUBLIC = {("GET", "/api/health"), ("GET", "/api/live"), ("GET", "/api/ready"), ("POST", "/api/auth/login"), ("POST", "/api/auth/logout"), ("GET", "/api/auth/me"),
          ("POST", "/api/registry"), ("POST", "/api/auth/signup"), ("POST", "/api/auth/accept"),
          ("GET", "/api/auth/invite"), ("GET", "/api/auth/options")}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
T0 = int(time.time() * 1000)


def now() -> int:
    return int(time.time() * 1000)


def create_app(cfg: JetvoConfig) -> FastAPI:
    app = FastAPI(title="Jetvo", version=__version__)
    store = Store()
    auth = Auth(store)
    box = SecretBox()
    spaces = Workspaces(cfg, store, box)
    app.state.store, app.state.spaces = store, spaces     # for tests and operational tooling
    token = os.environ.get("JETVO_TOKEN", "")
    allow_signup = os.environ.get("JETVO_ALLOW_SIGNUP", "").lower() in ("1", "true", "yes")
    public_url = os.environ.get("JETVO_PUBLIC_URL", "http://localhost:7070").rstrip("/")
    # Reverse proxies whose X-Forwarded-For / X-Forwarded-Proto are believed. Exact addresses only; a request from
    # anywhere else keeps its TCP peer address and its forwarding headers are ignored.
    trusted_proxies = {a.strip() for a in os.environ.get("JETVO_TRUSTED_PROXIES", "").split(",") if a.strip()}
    # Two-factor policy: "proxied" = required for sign-in through a trusted proxy (the public entry point),
    # "all" = required everywhere, "off" (default) = per account.
    require_2fa = os.environ.get("JETVO_REQUIRE_2FA", "off").strip().lower()
    if require_2fa not in ("off", "proxied", "all"):
        raise ValueError("JETVO_REQUIRE_2FA must be off, proxied or all")
    if public_url.startswith("https://") and os.environ.get("JETVO_COOKIE_SECURE", "").strip().lower() not in ("0", "false", "no"):
        auth.cookie_secure = True                 # an https public origin implies Secure cookies unless explicitly off

    def peer_info(request: Request) -> tuple[str, bool, str]:
        """(client ip, came through a trusted proxy, scheme). The proxy appends the address it saw as the LAST
        X-Forwarded-For entry; anything before it was written by the client and is never used."""
        peer = request.client.host if request.client else "?"
        if peer not in trusted_proxies:
            return peer, False, request.url.scheme
        import ipaddress

        hops = [h.strip() for h in request.headers.get("x-forwarded-for", "").split(",") if h.strip()]
        try:
            client = str(ipaddress.ip_address(hops[-1])) if hops else peer
        except ValueError:
            client = peer
        proto = request.headers.get("x-forwarded-proto", request.url.scheme).strip().lower()
        return client, True, proto if proto in ("http", "https") else request.url.scheme

    # ---- authentication (who) -------------------------------------------------
    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        path, method = request.url.path, request.method
        if not path.startswith("/api/") or (method, path) in PUBLIC:
            return await call_next(request)
        p = auth.operator(request.cookies.get(SESSION_COOKIE), request.headers.get("authorization"))
        if p is None:
            return JSONResponse({"detail": "sign in to Jetvo"}, status_code=401)
        if p.kind == "user" and method not in SAFE_METHODS and request.headers.get(CSRF_HEADER) != "1":
            return JSONResponse({"detail": "missing X-Jetvo-CSRF header"}, status_code=403)
        request.state.principal = p
        return await call_next(request)

    def ip(request: Request) -> str:
        return peer_info(request)[0]

    def proxied(request: Request) -> bool:
        return peer_info(request)[1]

    def is_https(request: Request) -> bool:
        return peer_info(request)[2] == "https"

    def principal(request: Request) -> Principal:
        return request.state.principal

    # ---- authorization (where, and what) ----------------------------------------
    def scope(request: Request, need: str = "viewer") -> tuple[Runtime, Principal]:
        """Resolve the workspace this request is about and check the caller's role in it.
        An unknown workspace and one the caller has no access to look the same (404), so ids don't leak."""
        p = principal(request)
        ws = request.headers.get("x-jetvo-workspace") or request.query_params.get("ws") or DEFAULT_WS
        role = auth.role(p, ws) if ws in spaces else None
        if role is None:
            raise HTTPException(404, "no such workspace")
        if not at_least(role, need):
            raise HTTPException(403, f"needs the {need} role in this workspace (you are {role})")
        request.state.role = role
        return spaces.get(ws), p

    def audit(request: Request, rt: Runtime | str, action: str, target: str | None = None, detail: str | None = None) -> None:
        p = getattr(request.state, "principal", None)
        ws = rt if isinstance(rt, str) else rt.ws
        store.audit(now(), p.actor if p else "anonymous", action, target, detail, ip(request), ws=ws)

    # ---- sign-in, sign-up, invitations ---------------------------------------------
    def session_response(body: dict[str, Any], sid: str, request: Request) -> JSONResponse:
        resp = JSONResponse(body)
        resp.set_cookie(SESSION_COOKIE, sid, max_age=SESSION_TTL_MS // 1000, httponly=True, samesite="strict",
                        secure=auth.cookie_secure or is_https(request), path="/")
        return resp

    def slow_down(wait: float) -> HTTPException:
        s = max(1, int(wait + 0.999))
        return HTTPException(429, f"too many failed attempts; try again in {s} s", headers={"Retry-After": str(s)})

    @app.get("/api/auth/options")
    def auth_options() -> dict[str, Any]:
        return {"signup": allow_signup, "auth": auth.enabled}

    @app.post("/api/auth/login")
    def login(body: LoginRequest, request: Request) -> Response:
        if not auth.enabled:
            return JSONResponse({"ok": True, "auth": "off"})
        wait = auth.retry_after(ip(request), body.user)
        if wait > 0:
            store.audit(now(), body.user[:60], "login.throttled", None, f"retry in {wait:.1f}s", ip(request))
            raise slow_down(wait)
        if not auth.admin_password and not store.user_by_email(body.user.strip()):
            raise HTTPException(503, "JETVO_ADMIN_PASSWORD is not set on the server")
        need = require_2fa == "all" or (require_2fa == "proxied" and proxied(request))
        sid = None
        try:
            sid = auth.login(body.user, body.password, ip(request), otp=body.otp, box=box, require_2fa=need)
        except NeedOTP:
            return JSONResponse({"ok": False, "otp_required": True}, status_code=401)
        except NeedEnrol:
            store.audit(now(), body.user[:60], "login.2fa_required", None, "account has no two-factor", ip(request))
            return JSONResponse({"ok": False, "detail": "two-factor sign-in is required here. Turn it on first in "
                                 "Settings, signed in on the server itself (http://127.0.0.1:7070)."}, status_code=403)
        except Busy:
            raise HTTPException(503, "busy; try again in a moment", headers={"Retry-After": "1"})
        store.audit(now(), body.user[:60], "login.ok" if sid else "login.failed", None,
                    "via proxy" if proxied(request) else None, ip(request))
        if not sid:
            raise HTTPException(401, "wrong user, password or two-factor code")
        return session_response({"ok": True, "user": body.user}, sid, request)

    # ---- two-factor (TOTP) -------------------------------------------------------------
    def _me_user(request: Request) -> dict[str, Any]:
        p = principal(request)
        u = store.user(p.user_id) if p.user_id else None
        if not u:
            raise HTTPException(403, "two-factor sign-in is for user accounts")
        return u

    @app.post("/api/auth/2fa/setup")
    def otp_setup(request: Request) -> dict[str, Any]:
        """Start enrolling: a new secret, held encrypted in the session's pending slot until confirmed."""
        from . import totp

        u = _me_user(request)
        if u.get("totp_enc"):
            raise HTTPException(409, "two-factor is already on; disable it first to re-enroll")
        sec = totp.new_secret()
        store.set_totp_pending(u["id"], box.seal(sec), now() + 600_000)
        return {"secret": sec, "otpauth_uri": totp.uri(sec, u["email"]), "expires_in_s": 600}

    @app.post("/api/auth/2fa/enable")
    def otp_enable(body: OTPRequest, request: Request) -> dict[str, Any]:
        from . import totp

        u = _me_user(request)
        sealed, exp = u.get("totp_pending_enc"), u.get("totp_pending_exp") or 0
        if not sealed or exp < now():
            raise HTTPException(400, "start setup again; the pending secret expired")
        if (step := totp.match(box.open(sealed), body.code)) is None:
            raise HTTPException(400, "that code doesn't match; check the device clock")
        store.set_totp(u["id"], sealed)
        store.use_totp_step(u["id"], step)        # the enrolment code is spent too: it can't be replayed to sign in
        store.audit(now(), u["email"], "2fa.enabled", u["id"], None, ip(request))
        return {"ok": True, "two_factor": True}

    @app.post("/api/auth/2fa/disable")
    def otp_disable(body: OTPRequest, request: Request) -> dict[str, Any]:
        from . import totp
        from .auth import check_password

        u = _me_user(request)
        if not u.get("totp_enc"):
            return {"ok": True, "two_factor": False}
        if not body.password or not check_password(body.password, u["password_hash"]) or \
                totp.match(box.open(u["totp_enc"]), body.code) is None:
            raise HTTPException(400, "password and a current code are both required")
        store.set_totp(u["id"], None)
        store.audit(now(), u["email"], "2fa.disabled", u["id"], None, ip(request))
        return {"ok": True, "two_factor": False}

    @app.post("/api/auth/logout")
    def logout(request: Request) -> Response:
        auth.logout(request.cookies.get(SESSION_COOKIE))
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(SESSION_COOKIE, path="/")
        return resp

    @app.get("/api/auth/me")
    def me(request: Request) -> dict[str, Any]:
        p = auth.operator(request.cookies.get(SESSION_COOKIE), request.headers.get("authorization"))
        if p is None:
            raise HTTPException(401, "not signed in")
        return {"user": p.actor, "kind": p.kind, "auth": auth.enabled, "superuser": p.superuser,
                "two_factor": bool((store.user(p.user_id) or {}).get("totp_enc")) if p.user_id else False,
                "workspaces": auth.workspaces_for(p)}

    @app.post("/api/auth/signup")
    def signup(body: SignupRequest, request: Request) -> Response:
        """Self-service: a company creates its account and its own isolated workspace (JETVO_ALLOW_SIGNUP=true)."""
        if not allow_signup:
            raise HTTPException(403, "sign-up is disabled on this Jetvo; ask an administrator for an invite")
        if (wait := auth.retry_after(ip(request))) > 0:
            raise slow_down(wait)
        if store.user_by_email(body.email):
            auth._failed(ip(request))
            raise HTTPException(409, "an account with this email exists; sign in instead")
        from .auth import hash_password

        uid = "u_" + os.urandom(6).hex()
        store.add_user(uid, body.email, body.name or body.email.split("@")[0], hash_password(body.password), now())
        wid = create_workspace(body.workspace, uid, body.email)
        store.audit(now(), body.email, "account.created", uid, "self-service sign-up", ip(request), ws=wid)
        u = store.user(uid)
        return session_response({"ok": True, "workspace": wid}, auth.new_session(u), request)

    @app.get("/api/auth/invite")
    def invite_info(token: str) -> dict[str, Any]:
        from .auth import sha256

        inv = store.invite(sha256(token), now())
        if not inv:
            raise HTTPException(404, "this invite is invalid, used or expired")
        w = store.workspace(inv["workspace"])
        return {"email": inv["email"], "role": inv["role"], "workspace": w["name"] if w else inv["workspace"],
                "existing_account": store.user_by_email(inv["email"]) is not None}

    @app.post("/api/auth/accept")
    def accept(body: AcceptRequest, request: Request) -> Response:
        if (wait := auth.retry_after(ip(request))) > 0:
            raise slow_down(wait)
        from .auth import sha256

        inv = store.invite(sha256(body.token), now())
        u = auth.accept(body.token, body.password, body.name)
        if not u or not inv:
            auth._failed(ip(request))
            raise HTTPException(400, "invite invalid or expired, or wrong password for the existing account")
        store.audit(now(), u["email"], "member.joined", u["id"], f"role={inv['role']}", ip(request), ws=inv["workspace"])
        return session_response({"ok": True, "workspace": inv["workspace"]}, auth.new_session(u), request)

    @app.post("/api/auth/password")
    def change_password(body: PasswordRequest, request: Request) -> dict[str, Any]:
        from .auth import check_password, hash_password

        p = principal(request)
        u = store.user(p.user_id) if p.user_id else None
        if not u or not check_password(body.current, u["password_hash"]):
            raise HTTPException(400, "current password is wrong")
        if u["email"] == auth.admin_user and auth.admin_password:
            raise HTTPException(409, "the bootstrap administrator's password is JETVO_ADMIN_PASSWORD in .env")
        store.set_password(u["id"], hash_password(body.new))
        store.drop_user_sessions(u["id"])
        return {"ok": True, "signed_out_everywhere": True}

    # ---- workspaces ------------------------------------------------------------------
    def create_workspace(name: str, owner_uid: str | None, actor: str) -> str:
        wid = slug(name)
        store.add_workspace(wid, name.strip(), now(), actor)
        if owner_uid:
            store.set_membership(owner_uid, wid, "owner", now())
        spaces.rt[wid] = spaces._build(store.workspace(wid))
        return wid

    @app.get("/api/workspaces")
    def list_workspaces(request: Request) -> list[dict[str, Any]]:
        return auth.workspaces_for(principal(request))

    @app.post("/api/workspaces")
    def new_workspace(body: WorkspaceCreate, request: Request) -> dict[str, Any]:
        p = principal(request)
        if not p.user_id and not p.superuser:
            raise HTTPException(403, "only signed-in users can create workspaces")
        if not p.superuser and not allow_signup:
            raise HTTPException(403, "only a Jetvo administrator can create workspaces on this install")
        wid = create_workspace(body.name, p.user_id, p.actor)
        audit(request, wid, "workspace.created", wid, body.name)
        return {"id": wid, "name": body.name}

    from types import SimpleNamespace

    from .routes_admin import admin_routes
    from .routes_runtime import runtime_routes

    ctx = SimpleNamespace(app=app, cfg=cfg, store=store, auth=auth, box=box, spaces=spaces, token=token,
                          public_url=public_url, scope=scope, audit=audit, principal=principal, ip=ip,
                          create_workspace=create_workspace)
    admin_routes(ctx)
    runtime_routes(ctx)
    return app
