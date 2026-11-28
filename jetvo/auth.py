"""Authentication and authorization for Jetvo.

Callers and their credentials:

  user (browser)       POST /api/auth/login {user: email, password} -> HttpOnly, SameSite=Strict session cookie.
                       Unsafe methods also need the X-Jetvo-CSRF header (a cross-site form cannot set it).
                       Passwords are stored as scrypt hashes. The bootstrap operator comes from
                       JETVO_ADMIN_USER / JETVO_ADMIN_PASSWORD and is a superuser (owner of every workspace).
  automation (CLI, CI) Authorization: Bearer <JETVO_ADMIN_TOKEN>   (superuser)
  application          X-Jetvo-Token: <application credential "jva_<id>_<secret>">, created inside one workspace,
                       stored only as a SHA-256, bound to one service, rotatable with a grace period and revocable.
                       (The legacy shared JETVO_TOKEN still registers the bundled demo services, default workspace.)

Authorization is per workspace, with four roles:

  viewer    read everything in the workspace
  operator  + run sweeps, kill-and-verify, flip flags, drills, resync instances, send a test alert
  admin     + application credentials, flag policies, alert channels, Flagsmith connection, members
  owner     + delete the workspace

Jetvo -> application calls (dry-run probes, resync) carry a per-instance probe key that Jetvo hands to the
instance in its authenticated registration response. Secrets never reach the browser.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any

from .store import DEFAULT_WS, Store

SESSION_COOKIE = "jetvo_session"
SESSION_TTL_MS = 12 * 3600 * 1000
INVITE_TTL_MS = 7 * 24 * 3600 * 1000
CSRF_HEADER = "x-jetvo-csrf"
ROLES = ("viewer", "operator", "admin", "owner")
RANK = {r: i for i, r in enumerate(ROLES)}


def now_ms() -> int:
    return int(time.time() * 1000)


def sha256(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


# ---- password hashing (scrypt, stdlib) --------------------------------------------------
def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return "scrypt$16384$8$1$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def check_password(pw: str, stored: str | None) -> bool:
    if not stored or not stored.startswith("scrypt$"):
        return False
    _, n, r, p, salt, dk = stored.split("$")
    got = hashlib.scrypt(pw.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=32)
    return hmac.compare_digest(got, base64.b64decode(dk))


def at_least(role: str | None, need: str) -> bool:
    return role is not None and RANK.get(role, -1) >= RANK[need]


DUMMY_HASH = hash_password(secrets.token_urlsafe(16))     # compared against when the account does not exist


@dataclass
class Principal:
    kind: str                     # "user" | "automation" | "application" | "anonymous-dev"
    actor: str                    # what goes into the audit log
    service: str | None = None
    credential_id: str | None = None
    user_id: str | None = None
    superuser: bool = False
    workspace: str | None = None  # applications: the workspace their credential belongs to


class NeedOTP(Exception):
    """Password accepted; this account also needs its two-factor code."""


class Busy(Exception):
    """Too many password checks are already running; the client should retry shortly."""


class NeedEnrol(Exception):
    """Password accepted, but this sign-in requires two-factor and the account has not enabled it."""


class Backoff:
    """Progressive delay per key: `free` failures cost nothing, then each further failure doubles the wait
    (base, 2*base, 4*base ... capped). Failures older than `window` seconds are forgotten. Nothing is ever locked:
    the wait is bounded by `cap`, and a success resets the key (when the caller chooses to)."""

    def __init__(self, free: int, base: float, cap: float, window: float, max_keys: int = 20000) -> None:
        self.free, self.base, self.cap, self.window, self.max_keys = free, base, cap, window, max_keys
        self._s: dict[str, tuple[int, float]] = {}          # key -> (failures, time of the last failure)

    def _get(self, key: str, t: float) -> tuple[int, float]:
        n, last = self._s.get(key, (0, 0.0))
        return (0, 0.0) if t - last > self.window else (n, last)

    def wait(self, key: str, t: float) -> float:
        n, last = self._get(key, t)
        if n < self.free:
            return 0.0
        return max(0.0, last + min(self.cap, self.base * 2 ** (n - self.free)) - t)

    def fail(self, key: str, t: float) -> int:
        n, _ = self._get(key, t)
        if len(self._s) >= self.max_keys:                    # bounded memory under a flood of new keys
            self._s = {k: v for k, v in self._s.items() if t - v[1] <= self.window}
            if len(self._s) >= self.max_keys:
                self._s.pop(next(iter(self._s)))
        self._s[key] = (n + 1, t)
        return n + 1

    def reset(self, key: str) -> None:
        self._s.pop(key, None)


def client_key(ip: str) -> str:
    """Throttling key for a client address. IPv6 is grouped by /64: one host usually owns a whole /64, so
    rotating addresses inside it must not reset the delay."""
    import ipaddress

    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if a.version == 4:
        return str(a)
    if a.ipv4_mapped is not None:
        return str(a.ipv4_mapped)
    return str(ipaddress.ip_network(f"{a}/64", strict=False))


# Sign-in protection (all in-process; see docs/SECURITY.md):
#  per client   5 free failures, then 1 s, 2 s, 4 s ... up to 5 min between attempts (forgotten after 15 min)
#  per account  10 free failures (from anywhere), then at most one attempt every 0.5-2 s: slows a distributed
#               guesser to ~30 tries/min while the real owner waits 2 s at most. Never a lockout.
#  CPU/memory   at most 4 password hashes computed at once (scrypt uses 16 MB each).
CLIENT_BACKOFF = dict(free=5, base=1.0, cap=300.0, window=900.0)
ACCOUNT_BACKOFF = dict(free=10, base=0.5, cap=2.0, window=900.0)
HASH_SLOTS = 4


class Auth:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.enabled = os.environ.get("JETVO_AUTH", "on").strip().lower() not in ("off", "0", "false", "no")
        self.admin_user = os.environ.get("JETVO_ADMIN_USER", "admin").strip().lower()
        self.admin_password = os.environ.get("JETVO_ADMIN_PASSWORD", "")
        self.admin_token = os.environ.get("JETVO_ADMIN_TOKEN", "")
        self.shared_app_token = os.environ.get("JETVO_TOKEN", "")
        cs = os.environ.get("JETVO_COOKIE_SECURE", "").strip().lower()
        self.cookie_secure = cs in ("1", "true", "yes")       # otherwise: Secure whenever the request is HTTPS
        self.clients = Backoff(**CLIENT_BACKOFF)
        self.accounts = Backoff(**ACCOUNT_BACKOFF)
        self._hash_slots = threading.BoundedSemaphore(HASH_SLOTS)
        self._lock = threading.Lock()
        self.bootstrap_admin()

    def bootstrap_admin(self) -> None:
        """The operator named in the environment always exists, is a superuser, and uses the env password."""
        if not self.admin_password:
            return
        u = self.store.user_by_email(self.admin_user)
        if u is None:
            self.store.add_user("u_admin", self.admin_user, "Administrator", hash_password(self.admin_password),
                                now_ms(), superuser=True)
        elif not check_password(self.admin_password, u["password_hash"]):
            self.store.set_password(u["id"], hash_password(self.admin_password))
            self.store.drop_user_sessions(u["id"])   # password changed in .env: old sessions end

    # ---- sign-in ----------------------------------------------------------------
    def retry_after(self, ip: str, user: str | None = None) -> float:
        """Seconds this client (and, if given, this account) must wait before the next attempt; 0 = go ahead."""
        t = time.time()
        with self._lock:
            w = self.clients.wait(client_key(ip), t)
            if user is not None:
                w = max(w, self.accounts.wait(user.strip().lower()[:200], t))
        return w

    def throttled(self, ip: str, user: str | None = None) -> bool:
        return self.retry_after(ip, user) > 0

    def _failed(self, ip: str, user: str | None = None) -> None:
        t = time.time()
        with self._lock:
            self.clients.fail(client_key(ip), t)
            if user is not None:
                self.accounts.fail(user.strip().lower()[:200], t)

    def _check(self, pw: str, stored: str | None) -> bool:
        """check_password, but never more than HASH_SLOTS at once (each scrypt needs 16 MB and ~50 ms CPU)."""
        if not self._hash_slots.acquire(timeout=2.0):
            raise Busy()
        try:
            return check_password(pw, stored)
        finally:
            self._hash_slots.release()

    def login(self, user: str, password: str, ip: str, otp: str | None = None, box: Any = None,
              require_2fa: bool = False) -> str | None:
        """Password, then (if the account has two-factor enabled) a TOTP code. Raises NeedOTP when the password
        is right but the code is missing, so the client can ask for it without revealing anything else.
        With require_2fa (sign-in through the public proxy), an account without two-factor cannot sign in:
        NeedEnrol is raised after a correct password."""
        u = self.store.user_by_email(user.strip())
        if not u or u["disabled_at"]:
            self._check(password, DUMMY_HASH)               # same cost as a real check: no user enumeration by timing
            self._failed(ip, user)
            return None
        if not self._check(password, u["password_hash"]):
            self._failed(ip, user)
            return None
        if u.get("totp_enc"):
            if not otp:
                raise NeedOTP()
            from . import totp

            step = totp.match(box.open(u["totp_enc"]), otp) if box else None
            if step is None or not self.store.use_totp_step(u["id"], step):
                self._failed(ip, user)
                return None
        elif require_2fa:
            raise NeedEnrol()
        with self._lock:
            self.clients.reset(client_key(ip))
        return self.new_session(u)

    def new_session(self, u: dict[str, Any]) -> str:
        sid = secrets.token_urlsafe(32)
        now = now_ms()
        self.store.add_session(sha256(sid), u["email"], now, now + SESSION_TTL_MS, user_id=u["id"])
        return sid

    def logout(self, sid: str | None) -> None:
        if sid:
            self.store.drop_session(sha256(sid))

    # ---- request authentication ----------------------------------------------------
    def operator(self, cookie: str | None, authorization: str | None) -> Principal | None:
        """Who is calling the management API (browser session or automation token)."""
        if not self.enabled:
            return Principal("anonymous-dev", "dev (JETVO_AUTH=off)", superuser=True)
        if authorization and authorization.lower().startswith("bearer ") and self.admin_token:
            if same(authorization[7:].strip(), self.admin_token):
                return Principal("automation", "automation-token", superuser=True)
        if cookie:
            s = self.store.session(sha256(cookie), now_ms())
            if s:
                u = self.store.user(s["user_id"]) if s.get("user_id") else None
                if u is None and s.get("user_id") is None:   # session from before user accounts: the env admin
                    u = self.store.user_by_email(self.admin_user)
                if u and not u["disabled_at"]:
                    return Principal("user", u["email"], user_id=u["id"], superuser=bool(u["superuser"]))
        return None

    def role(self, p: Principal, ws: str) -> str | None:
        """The caller's role in a workspace (None: no access at all)."""
        if p.superuser:
            return "owner" if self.store.workspace(ws) or ws == DEFAULT_WS else None
        return self.store.role(p.user_id, ws) if p.user_id else None

    def workspaces_for(self, p: Principal) -> list[dict[str, Any]]:
        if p.superuser:
            return [{"workspace": w["id"], "name": w["name"], "role": "owner"} for w in self.store.workspaces()]
        return self.store.memberships(p.user_id) if p.user_id else []

    def application(self, token: str | None, service: str) -> Principal | None:
        """Authenticate an application registering `service`. A credential only works for its own service,
        and only inside the workspace it was created in."""
        if not self.enabled:
            return Principal("anonymous-dev", f"app:{service}", service, workspace=DEFAULT_WS)
        if not token:
            return None
        if token.startswith("jva_"):
            c = self.store.credential_by_hash(sha256(token))
            now = now_ms()
            if not c or c["revoked_at"] or (c["expires_at"] and c["expires_at"] < now) or c["service"] != service:
                return None
            self.store.touch_credential(c["id"], now)
            return Principal("application", f"app:{service}", service, c["id"], workspace=c.get("workspace") or DEFAULT_WS)
        if self.shared_app_token and same(token, self.shared_app_token):
            return Principal("application", f"app:{service} (shared token)", service, workspace=DEFAULT_WS)
        return None

    # ---- application credentials ------------------------------------------------------
    def create_credential(self, service: str, label: str, ws: str = DEFAULT_WS) -> dict[str, Any]:
        cid = secrets.token_hex(4)
        token = f"jva_{cid}_{secrets.token_urlsafe(32)}"
        now = now_ms()
        self.store.add_credential(cid, service, label or service, sha256(token), now, ws=ws)
        return {"id": cid, "service": service, "label": label or service, "created_at": now, "token": token,
                "workspace": ws}

    def rotate_credential(self, cid: str, grace_ms: int, ws: str | None = None) -> dict[str, Any] | None:
        """Issue a replacement secret; the old one keeps working for `grace_ms` so instances can roll over."""
        old = self.store.credential(cid, ws)
        if not old or old["revoked_at"]:
            return None
        new = self.create_credential(old["service"], old["label"], old.get("workspace") or DEFAULT_WS)
        if grace_ms <= 0:
            self.store.revoke_credential(cid, now_ms())
        else:
            self.store.expire_credential(cid, now_ms() + grace_ms)
        return {**new, "replaces": cid, "old_expires_in_ms": max(0, grace_ms)}

    # ---- invitations ---------------------------------------------------------------------
    def invite(self, ws: str, email: str, role: str, by: str) -> str:
        token = "jvi_" + secrets.token_urlsafe(24)
        now = now_ms()
        self.store.add_invite(sha256(token), ws, email, role, now, now + INVITE_TTL_MS, by)
        return token

    def accept(self, token: str, password: str, name: str = "") -> dict[str, Any] | None:
        """Accept an invite: create the account (or reuse it) and add the membership. Returns the user."""
        now = now_ms()
        inv = self.store.invite(sha256(token), now)
        if not inv:
            return None
        u = self.store.user_by_email(inv["email"])
        if u is None:
            uid = "u_" + secrets.token_hex(6)
            self.store.add_user(uid, inv["email"], name or inv["email"].split("@")[0], hash_password(password), now)
            u = self.store.user(uid)
        elif not check_password(password, u["password_hash"]):
            return None                       # existing account: must prove it owns it
        self.store.set_membership(u["id"], inv["workspace"], inv["role"], now)
        self.store.accept_invite(sha256(token), now)
        return u


def new_probe_key() -> str:
    return "jpk_" + secrets.token_urlsafe(24)
