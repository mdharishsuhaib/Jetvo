"""Persistence: guard registry, verification audit trail, credentials, users, workspaces, sessions, admin audit
log, alert deliveries and watch sessions (so unmonitored gaps are visible, never silently skipped).

Runs on SQLite (default) or PostgreSQL (JETVO_DATABASE_URL); see db.py. Schema changes are versioned
migrations, applied once each and recorded in `schema_migrations`.

Every customer-owned row carries a `workspace`. Every read and write takes the workspace explicitly, so one
workspace can never see another's instances, receipts, credentials, alerts or audit entries.
"""

from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from typing import Any, Callable

from .db import DB

DEFAULT_WS = "default"

# ---- versioned migrations ----------------------------------------------------------------
V1 = """
create table if not exists instances (
  instance_id text primary key, service text not null, url text not null, guards text not null,
  started_at {INT}, registered_at {INT} not null, last_seen {INT} not null
);
create table if not exists sweeps (
  id text primary key, flag text not null, verdict text not null, created_at {INT} not null,
  incident text, sha256 text not null, receipt text not null
);
create index if not exists sweeps_by_time on sweeps(created_at desc);
create table if not exists credentials (
  id text primary key, service text not null, label text not null, token_hash text not null unique,
  created_at {INT} not null, expires_at {INT}, revoked_at {INT}, last_used_at {INT}
);
create table if not exists sessions (
  id_hash text primary key, actor text not null, created_at {INT} not null, expires_at {INT} not null
);
create table if not exists audit_log (
  id {ID}, at {INT} not null, actor text not null, action text not null, target text, detail text, ip text
);
create index if not exists audit_by_time on audit_log(at desc);
create table if not exists notifications (
  id {ID}, at {INT} not null, event text not null, flag text, channel text not null, target text not null,
  ok integer not null, error text, receipt text, subject text
);
create index if not exists notifications_by_time on notifications(at desc);
create table if not exists watch_sessions (
  id {ID}, started_at {INT} not null, last_beat {INT} not null, stopped_at {INT}, gap_before {INT}
)
"""

V3 = """
create table if not exists workspaces (
  id text primary key, name text not null, created_at {INT} not null, created_by text,
  flagsmith text, flags text, settings text
);
create table if not exists users (
  id text primary key, email text not null unique, name text, password_hash text,
  created_at {INT} not null, superuser integer not null default 0, disabled_at {INT}
);
create table if not exists memberships (
  user_id text not null, workspace text not null, role text not null, created_at {INT} not null,
  primary key (user_id, workspace)
);
create table if not exists invites (
  token_hash text primary key, workspace text not null, email text not null, role text not null,
  created_at {INT} not null, expires_at {INT} not null, accepted_at {INT}, created_by text
)
"""

SCOPED = ("instances", "sweeps", "credentials", "audit_log", "notifications")
# workspaces.flagsmith  json {url, project, environment_key, token_enc}   (token encrypted, see secretbox.py)
# workspaces.flags      json {flag: FlagPolicy}
# workspaces.settings   json {every_ms, proof_every_ms, cooldown_ms, alert_emails, webhooks_enc}


def _m1(db: DB) -> None:
    db.script(V1)


def _m2(db: DB) -> None:            # first-release additive columns (kept for databases created before them)
    for col, typ in {"probe_key": "text", "credential_id": "text", "sdk": "text"}.items():
        db.add_column("instances", col, typ)


def _m3(db: DB) -> None:            # workspaces, users, roles; every customer-owned row gets a workspace
    db.script(V3)
    for t in SCOPED:
        db.add_column(t, "workspace", f"text not null default '{DEFAULT_WS}'")
        db.execute(f"create index if not exists {t}_by_ws on {t}(workspace)")
    db.add_column("sessions", "user_id", "text")


def _m4(db: DB) -> None:            # chain order = sealing order (two overlapping sweeps can finish out of start order)
    db.add_column("sweeps", "seq", "{INT}")
    if db.dialect == "postgres":
        db.execute("update sweeps s set seq=o.n from (select id, row_number() over (order by created_at, id) n "
                   "from sweeps) o where s.id=o.id and s.seq is null")
    else:
        db.execute("update sweeps set seq=rowid where seq is null")
    db.execute("create index if not exists sweeps_by_seq on sweeps(workspace, seq desc)")


def _m5(db: DB) -> None:            # two-factor sign-in: TOTP secret (encrypted with JETVO_SECRET_KEY)
    db.add_column("users", "totp_enc", "text")
    db.add_column("users", "totp_last_step", "{INT}")


def _m6(db: DB) -> None:            # high availability: watch-leader lease; 2FA enrolment shared by every replica
    db.execute("create table if not exists leases (name text primary key, holder text not null, "
               f"expires_at {db.ddl('{INT}')} not null)")
    db.add_column("users", "totp_pending_enc", "text")
    db.add_column("users", "totp_pending_exp", "{INT}")


MIGRATIONS: list[tuple[int, str, Callable[[DB], None]]] = [
    (1, "base schema", _m1),
    (2, "instance probe keys, credential ids, sdk", _m2),
    (3, "workspaces, users, memberships, invites, workspace scoping", _m3),
    (4, "receipt sealing sequence", _m4),
    (5, "two-factor sign-in (TOTP)", _m5),
    (6, "watch-leader lease, shared 2FA enrolment", _m6),
]


def _j(v: Any) -> str | None:
    return json.dumps(v) if v is not None else None


class Store:
    def __init__(self, path: str | os.PathLike | None = None, url: str | None = None) -> None:
        # Explicit path (tests, ":memory:") always means SQLite; otherwise JETVO_DATABASE_URL decides.
        self.db = DB(url="" if path is not None and url is None else url, sqlite_path=path)
        self.lock = threading.RLock()
        with self.lock:
            self.migrate()

    @property
    def dialect(self) -> str:
        return self.db.dialect

    def migrate(self) -> list[int]:
        db = self.db
        db.execute(db.ddl("create table if not exists schema_migrations (version integer primary key, "
                          "name text not null, applied_at {INT} not null)"))
        done = {r["version"] for r in db.all("select version from schema_migrations")}
        applied = []
        import time as _t
        for version, name, fn in MIGRATIONS:
            if version in done:
                continue
            with db:
                fn(db)
                db.execute("insert into schema_migrations(version, name, applied_at) values(?,?,?)",
                           (version, name, int(_t.time() * 1000)))
            applied.append(version)
        return applied

    def schema_version(self) -> int:
        with self.lock:
            r = self.db.one("select max(version) v from schema_migrations")
        return int(r["v"] or 0) if r else 0

    def ping(self) -> bool:
        try:
            with self.lock:
                self.db.one("select 1 as ok")
            return True
        except Exception:  # noqa: BLE001
            return False

    # ---- registry --------------------------------------------------------
    def register(self, reg: dict[str, Any], now: int, probe_key: str | None = None,
                 credential_id: str | None = None, ws: str = DEFAULT_WS) -> str | None:
        """Upsert an instance. Returns the probe key Jetvo will present when it probes this instance."""
        with self.lock, self.db as db:
            # One instance per URL within a workspace: a restarted container replaces its predecessor.
            db.execute("delete from instances where url=? and instance_id<>? and workspace=?",
                       (reg["url"], reg["instance_id"], ws))
            row = db.one("select probe_key, workspace from instances where instance_id=?", (reg["instance_id"],))
            if row and row["workspace"] != ws:   # same id claimed from another workspace: never merge them
                raise PermissionError("instance id belongs to another workspace")
            key = (row["probe_key"] if row and row["probe_key"] else None) or probe_key
            db.execute(
                """insert into instances(instance_id, service, url, guards, started_at, registered_at, last_seen,
                                         probe_key, credential_id, sdk, workspace)
                   values(?,?,?,?,?,?,?,?,?,?,?)
                   on conflict(instance_id) do update set
                     service=excluded.service, url=excluded.url, guards=excluded.guards, last_seen=excluded.last_seen,
                     credential_id=excluded.credential_id, sdk=excluded.sdk,
                     probe_key=coalesce(instances.probe_key, excluded.probe_key)""",
                (reg["instance_id"], reg["service"], reg["url"], json.dumps(reg.get("guards", [])),
                 reg.get("started_at"), now, now, key, credential_id, _j(reg.get("sdk")) if reg.get("sdk") else None, ws),
            )
        return key

    def instances(self, with_keys: bool = False, ws: str = DEFAULT_WS) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.all("select * from instances where workspace=? order by service, registered_at", (ws,))
        out = []
        for r in rows:
            d = {**r, "guards": json.loads(r["guards"]), "sdk": json.loads(r["sdk"]) if r["sdk"] else None}
            if not with_keys:
                d.pop("probe_key", None)
            out.append(d)
        return out

    def forget(self, instance_id: str, ws: str = DEFAULT_WS) -> bool:
        with self.lock:
            return self.db.execute("delete from instances where instance_id=? and workspace=?",
                                   (instance_id, ws)).rowcount > 0

    # ---- verification receipts -----------------------------------------------
    def save_sweep(self, receipt: dict[str, Any], ws: str = DEFAULT_WS) -> None:
        with self.lock:
            nxt = self.db.one("select coalesce(max(seq), 0) + 1 n from sweeps")["n"]
            self.db.execute(
                "insert into sweeps(id, flag, verdict, created_at, incident, sha256, receipt, workspace, seq) "
                "values(?,?,?,?,?,?,?,?,?)",
                (receipt["id"], receipt["flag"], receipt["verdict"], receipt["created_at"],
                 receipt.get("incident_id"), receipt["integrity"]["sha256"], json.dumps(receipt), ws, nxt),
            )

    def sweeps(self, limit: int = 50, ws: str = DEFAULT_WS, flag: str | None = None,
               verdict: str | None = None, before: int | None = None) -> list[dict[str, Any]]:
        q, p = "select id, flag, verdict, created_at, incident, sha256, receipt from sweeps where workspace=?", [ws]
        if flag:
            q, p = q + " and flag=?", p + [flag]
        if verdict:
            q, p = q + " and verdict=?", p + [verdict]
        if before:
            q, p = q + " and created_at<?", p + [before]
        with self.lock:
            rows = self.db.all(q + " order by seq desc limit ?", p + [limit])   # chain order, never a ms tie
        out = []
        for r in rows:
            rec = json.loads(r["receipt"])
            out.append({"id": r["id"], "flag": r["flag"], "verdict": r["verdict"], "created_at": r["created_at"],
                        "incident_id": r["incident"], "sha256": r["sha256"], "summary": rec.get("summary"),
                        "requested": rec.get("requested"), "note": rec.get("note"), "traffic": rec.get("traffic"),
                        "previous_sha256": rec.get("previous_sha256")})
        return out

    def chain_head(self, ws: str = DEFAULT_WS) -> str | None:
        """The last receipt *sealed* in this workspace (not the last one started)."""
        with self.lock:
            r = self.db.one("select sha256 from sweeps where workspace=? order by seq desc limit 1", (ws,))
        return r["sha256"] if r else None

    def chain(self, ws: str = DEFAULT_WS) -> list[dict[str, Any]]:
        """Every receipt of a workspace in sealing order (for chain verification)."""
        with self.lock:
            rows = self.db.all("select receipt from sweeps where workspace=? order by seq", (ws,))
        return [json.loads(r["receipt"]) for r in rows]

    def sweep(self, sweep_id: str, ws: str = DEFAULT_WS) -> dict[str, Any] | None:
        with self.lock:
            r = self.db.one("select receipt from sweeps where id=? and workspace=?", (sweep_id, ws))
        return json.loads(r["receipt"]) if r else None

    def last_sweep_at(self, ws: str | None = None) -> int | None:
        with self.lock:
            r = (self.db.one("select max(created_at) m from sweeps where workspace=?", (ws,)) if ws
                 else self.db.one("select max(created_at) m from sweeps"))
        return r["m"] if r else None

    def sweep_counts(self, ws: str = DEFAULT_WS, since: int = 0) -> dict[str, int]:
        with self.lock:
            rows = self.db.all("select verdict, count(*) n from sweeps where workspace=? and created_at>=? group by verdict",
                               (ws, since))
        return {r["verdict"]: int(r["n"]) for r in rows}

    # ---- application credentials ----------------------------------------------
    def add_credential(self, cid: str, service: str, label: str, token_hash: str, now: int, ws: str = DEFAULT_WS) -> None:
        with self.lock:
            self.db.execute("insert into credentials(id, service, label, token_hash, created_at, workspace) "
                            "values(?,?,?,?,?,?)", (cid, service, label, token_hash, now, ws))

    def credential_by_hash(self, token_hash: str) -> dict[str, Any] | None:
        with self.lock:
            return self.db.one("select * from credentials where token_hash=?", (token_hash,))

    def credential(self, cid: str, ws: str | None = None) -> dict[str, Any] | None:
        with self.lock:
            if ws is None:
                return self.db.one("select * from credentials where id=?", (cid,))
            return self.db.one("select * from credentials where id=? and workspace=?", (cid, ws))

    def credentials(self, ws: str = DEFAULT_WS) -> list[dict[str, Any]]:
        with self.lock:
            return self.db.all("select id, service, label, created_at, expires_at, revoked_at, last_used_at, workspace "
                               "from credentials where workspace=? order by created_at desc", (ws,))

    def touch_credential(self, cid: str, now: int) -> None:
        with self.lock:
            self.db.execute("update credentials set last_used_at=? where id=?", (now, cid))

    def revoke_credential(self, cid: str, now: int, ws: str | None = None) -> bool:
        q, p = "update credentials set revoked_at=? where id=? and revoked_at is null", [now, cid]
        if ws is not None:
            q, p = q + " and workspace=?", p + [ws]
        with self.lock:
            return self.db.execute(q, p).rowcount > 0

    def expire_credential(self, cid: str, at: int) -> None:
        with self.lock:
            self.db.execute("update credentials set expires_at=? where id=?", (at, cid))

    # ---- workspaces --------------------------------------------------------------
    @staticmethod
    def _ws_row(r: dict[str, Any]) -> dict[str, Any]:
        return {**r, "flagsmith": json.loads(r["flagsmith"]) if r.get("flagsmith") else None,
                "flags": json.loads(r["flags"]) if r.get("flags") else {},
                "settings": json.loads(r["settings"]) if r.get("settings") else {}}

    def add_workspace(self, wid: str, name: str, now: int, created_by: str | None = None) -> None:
        with self.lock:
            self.db.execute("insert into workspaces(id, name, created_at, created_by, flags, settings) values(?,?,?,?,?,?)",
                            (wid, name, now, created_by, "{}", "{}"))

    def ensure_workspace(self, wid: str, name: str, now: int) -> None:
        with self.lock:
            if not self.db.one("select id from workspaces where id=?", (wid,)):
                self.add_workspace(wid, name, now, "system")

    def workspace(self, wid: str) -> dict[str, Any] | None:
        with self.lock:
            r = self.db.one("select * from workspaces where id=?", (wid,))
        return self._ws_row(r) if r else None

    def workspaces(self) -> list[dict[str, Any]]:
        with self.lock:
            return [self._ws_row(r) for r in self.db.all("select * from workspaces order by created_at")]

    def update_workspace(self, wid: str, **fields: Any) -> None:
        allowed = {"name", "flagsmith", "flags", "settings"}
        sets = [(k, json.dumps(v) if k != "name" else v) for k, v in fields.items() if k in allowed]
        if not sets:
            return
        with self.lock:
            self.db.execute(f"update workspaces set {', '.join(k + '=?' for k, _ in sets)} where id=?",
                            [v for _, v in sets] + [wid])

    def delete_workspace(self, wid: str) -> None:
        with self.lock, self.db as db:
            for t in SCOPED:
                db.execute(f"delete from {t} where workspace=?", (wid,))
            db.execute("delete from memberships where workspace=?", (wid,))
            db.execute("delete from invites where workspace=?", (wid,))
            db.execute("delete from workspaces where id=?", (wid,))

    # ---- users + memberships -------------------------------------------------------
    def add_user(self, uid: str, email: str, name: str, password_hash: str | None, now: int, superuser: bool = False) -> None:
        with self.lock:
            self.db.execute("insert into users(id, email, name, password_hash, created_at, superuser) values(?,?,?,?,?,?)",
                            (uid, email.lower(), name, password_hash, now, int(superuser)))

    def user(self, uid: str) -> dict[str, Any] | None:
        with self.lock:
            return self.db.one("select * from users where id=?", (uid,))

    def user_by_email(self, email: str) -> dict[str, Any] | None:
        with self.lock:
            return self.db.one("select * from users where email=?", (email.lower(),))

    def set_password(self, uid: str, password_hash: str) -> None:
        with self.lock:
            self.db.execute("update users set password_hash=? where id=?", (password_hash, uid))

    def set_totp(self, uid: str, totp_enc: str | None) -> None:
        with self.lock:
            self.db.execute("update users set totp_enc=?, totp_last_step=null, totp_pending_enc=null, "
                            "totp_pending_exp=null where id=?", (totp_enc, uid))

    def set_totp_pending(self, uid: str, sealed: str | None, expires: int | None) -> None:
        with self.lock:
            self.db.execute("update users set totp_pending_enc=?, totp_pending_exp=? where id=?", (sealed, expires, uid))

    # ---- leases (one watch leader across replicas) --------------------------------------
    def try_lease(self, name: str, holder: str, now: int, ttl_ms: int) -> bool:
        """Take or renew a lease. Succeeds when nobody holds it, this holder already does, or it expired."""
        with self.lock:
            cur = self.db.execute(
                "insert into leases(name, holder, expires_at) values(?,?,?) on conflict(name) do update set "
                "holder=excluded.holder, expires_at=excluded.expires_at where leases.holder=excluded.holder "
                "or leases.expires_at<?", (name, holder, now + ttl_ms, now))
            return (cur.rowcount or 0) > 0

    def release_lease(self, name: str, holder: str) -> None:
        with self.lock:
            self.db.execute("delete from leases where name=? and holder=?", (name, holder))

    def lease(self, name: str) -> dict[str, Any] | None:
        with self.lock:
            return self.db.one("select * from leases where name=?", (name,))

    @contextmanager
    def sealing(self, ws: str):
        """Serialise sealing onto a workspace's hash chain across threads AND processes: on PostgreSQL a
        transaction-scoped advisory lock, so two replicas can never seal on the same predecessor (a fork)."""
        with self.lock, self.db as db:
            if db.dialect == "postgres":
                db.execute("select pg_advisory_xact_lock(hashtext(?))", ("jetvo-chain:" + ws,))
            yield

    def use_totp_step(self, uid: str, step: int) -> bool:
        """Accept each 30-second code once (replay protection). True if the step was newer than the last used."""
        with self.lock:
            cur = self.db.execute("update users set totp_last_step=? where id=? and (totp_last_step is null or totp_last_step<?)",
                                  (step, uid, step))
            return (cur.rowcount or 0) > 0

    def set_membership(self, uid: str, ws: str, role: str, now: int) -> None:
        with self.lock:
            self.db.execute("insert into memberships(user_id, workspace, role, created_at) values(?,?,?,?) "
                            "on conflict(user_id, workspace) do update set role=excluded.role", (uid, ws, role, now))

    def remove_membership(self, uid: str, ws: str) -> bool:
        with self.lock:
            return self.db.execute("delete from memberships where user_id=? and workspace=?", (uid, ws)).rowcount > 0

    def role(self, uid: str, ws: str) -> str | None:
        with self.lock:
            r = self.db.one("select role from memberships where user_id=? and workspace=?", (uid, ws))
        return r["role"] if r else None

    def memberships(self, uid: str) -> list[dict[str, Any]]:
        with self.lock:
            return self.db.all("select m.workspace, m.role, w.name from memberships m join workspaces w on w.id=m.workspace "
                               "where m.user_id=? order by w.created_at", (uid,))

    def members(self, ws: str) -> list[dict[str, Any]]:
        with self.lock:
            return self.db.all("select u.id, u.email, u.name, m.role, m.created_at, u.disabled_at from memberships m "
                               "join users u on u.id=m.user_id where m.workspace=? order by m.created_at", (ws,))

    # ---- invites ---------------------------------------------------------------------
    def add_invite(self, token_hash: str, ws: str, email: str, role: str, now: int, expires_at: int, by: str) -> None:
        with self.lock:
            self.db.execute("insert into invites(token_hash, workspace, email, role, created_at, expires_at, created_by) "
                            "values(?,?,?,?,?,?,?)", (token_hash, ws, email.lower(), role, now, expires_at, by))

    def invite(self, token_hash: str, now: int) -> dict[str, Any] | None:
        with self.lock:
            return self.db.one("select * from invites where token_hash=? and accepted_at is null and expires_at>=?",
                               (token_hash, now))

    def accept_invite(self, token_hash: str, now: int) -> None:
        with self.lock:
            self.db.execute("update invites set accepted_at=? where token_hash=?", (now, token_hash))

    def invites(self, ws: str, now: int) -> list[dict[str, Any]]:
        with self.lock:
            return self.db.all("select email, role, created_at, expires_at, created_by from invites where workspace=? "
                               "and accepted_at is null and expires_at>=? order by created_at desc", (ws, now))

    # ---- sessions ------------------------------------------------------------
    def add_session(self, id_hash: str, actor: str, now: int, expires_at: int, user_id: str | None = None) -> None:
        with self.lock:
            self.db.execute("delete from sessions where expires_at < ?", (now,))
            self.db.execute("insert into sessions(id_hash, actor, created_at, expires_at, user_id) values(?,?,?,?,?)",
                            (id_hash, actor, now, expires_at, user_id))

    def session(self, id_hash: str, now: int) -> dict[str, Any] | None:
        with self.lock:
            return self.db.one("select * from sessions where id_hash=? and expires_at>=?", (id_hash, now))

    def drop_session(self, id_hash: str) -> None:
        with self.lock:
            self.db.execute("delete from sessions where id_hash=?", (id_hash,))

    def drop_user_sessions(self, uid: str) -> None:
        with self.lock:
            self.db.execute("delete from sessions where user_id=?", (uid,))

    # ---- admin audit log -------------------------------------------------------
    def audit(self, at: int, actor: str, action: str, target: str | None = None, detail: str | None = None,
              ip: str | None = None, ws: str = DEFAULT_WS) -> None:
        with self.lock:
            self.db.execute("insert into audit_log(at, actor, action, target, detail, ip, workspace) values(?,?,?,?,?,?,?)",
                            (at, actor, action, target, detail, ip, ws))

    def audit_log(self, limit: int = 100, ws: str = DEFAULT_WS) -> list[dict[str, Any]]:
        with self.lock:
            return self.db.all("select * from audit_log where workspace=? order by at desc, id desc limit ?", (ws, limit))

    # ---- alert deliveries ----------------------------------------------------------
    def add_notification(self, row: dict[str, Any], ws: str = DEFAULT_WS) -> None:
        with self.lock:
            self.db.execute(
                "insert into notifications(at, event, flag, channel, target, ok, error, receipt, subject, workspace) "
                "values(?,?,?,?,?,?,?,?,?,?)",
                (row["at"], row["event"], row.get("flag"), row["channel"], row["target"], int(bool(row["ok"])),
                 row.get("error"), row.get("receipt"), row.get("subject"), ws),
            )

    def notifications(self, limit: int = 50, ws: str = DEFAULT_WS) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.all("select * from notifications where workspace=? order by at desc, id desc limit ?", (ws, limit))
        return [{**r, "ok": bool(r["ok"])} for r in rows]

    # ---- watch sessions (process-wide: one Jetvo process watches every workspace) ------------------
    def start_watch_session(self, now: int) -> tuple[int, dict[str, Any] | None]:
        """Open a new watch session. Returns (session id, previous session or None)."""
        with self.lock, self.db as db:
            prev = db.one("select * from watch_sessions order by id desc limit 1")
            gap = (now - prev["last_beat"]) if prev else None
            sid = db.insert_id("insert into watch_sessions(started_at, last_beat, gap_before) values(?,?,?)", (now, now, gap))
            return sid, prev

    def beat_watch_session(self, sid: int, now: int) -> None:
        with self.lock:
            self.db.execute("update watch_sessions set last_beat=? where id=?", (now, sid))

    def stop_watch_session(self, sid: int, now: int) -> None:
        with self.lock:
            self.db.execute("update watch_sessions set last_beat=?, stopped_at=? where id=?", (now, now, sid))

    def watch_sessions(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.lock:
            return self.db.all("select * from watch_sessions order by id desc limit ?", (limit,))
