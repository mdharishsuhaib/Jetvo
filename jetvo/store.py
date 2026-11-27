"""SQLite persistence: guard registry + verification audit trail."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any

SCHEMA = """
create table if not exists instances (
  instance_id   text primary key,
  service       text not null,
  url           text not null,
  guards        text not null,      -- json [{name, flag}]
  started_at    integer,
  registered_at integer not null,
  last_seen     integer not null
);
create table if not exists sweeps (
  id         text primary key,
  flag       text not null,
  verdict    text not null,
  created_at integer not null,
  incident   text,
  sha256     text not null,
  receipt    text not null
);
create index if not exists sweeps_by_time on sweeps(created_at desc);
"""


class Store:
    def __init__(self, path: str | os.PathLike | None = None) -> None:
        p = str(path or os.environ.get("JETVO_DB", "reports/jetvo.db"))
        if p != ":memory:":
            Path(p).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(p, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.db.executescript(SCHEMA)

    # ---- registry --------------------------------------------------------
    def register(self, reg: dict[str, Any], now: int) -> None:
        with self.lock, self.db:
            # One instance per URL: a restarted container replaces its predecessor's registration.
            self.db.execute("delete from instances where url=? and instance_id<>?", (reg["url"], reg["instance_id"]))
            self.db.execute(
                """insert into instances(instance_id, service, url, guards, started_at, registered_at, last_seen)
                   values(?,?,?,?,?,?,?)
                   on conflict(instance_id) do update set
                     service=excluded.service, url=excluded.url, guards=excluded.guards, last_seen=excluded.last_seen""",
                (reg["instance_id"], reg["service"], reg["url"], json.dumps(reg.get("guards", [])),
                 reg.get("started_at"), now, now),
            )

    def instances(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute("select * from instances order by service, registered_at").fetchall()
        return [{**dict(r), "guards": json.loads(r["guards"])} for r in rows]

    def forget(self, instance_id: str) -> bool:
        with self.lock, self.db:
            return self.db.execute("delete from instances where instance_id=?", (instance_id,)).rowcount > 0

    # ---- audit -----------------------------------------------------------
    def save_sweep(self, receipt: dict[str, Any]) -> None:
        with self.lock, self.db:
            self.db.execute(
                "insert into sweeps(id, flag, verdict, created_at, incident, sha256, receipt) values(?,?,?,?,?,?,?)",
                (receipt["id"], receipt["flag"], receipt["verdict"], receipt["created_at"],
                 receipt.get("incident_id"), receipt["integrity"]["sha256"], json.dumps(receipt)),
            )

    def sweeps(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute(
                "select id, flag, verdict, created_at, incident, sha256, receipt from sweeps order by created_at desc limit ?",
                (limit,),
            ).fetchall()
        out = []
        for r in rows:
            rec = json.loads(r["receipt"])
            out.append({"id": r["id"], "flag": r["flag"], "verdict": r["verdict"], "created_at": r["created_at"],
                        "incident_id": r["incident"], "sha256": r["sha256"], "summary": rec.get("summary"),
                        "requested": rec.get("requested")})
        return out

    def sweep(self, sweep_id: str) -> dict[str, Any] | None:
        with self.lock:
            r = self.db.execute("select receipt from sweeps where id=?", (sweep_id,)).fetchone()
        return json.loads(r["receipt"]) if r else None
