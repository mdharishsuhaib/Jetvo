"""Database adapter: the same Store code runs on SQLite (single host, default) or PostgreSQL (production).

  JETVO_DATABASE_URL=postgresql://user:pass@host:5432/jetvo   -> PostgreSQL (psycopg 3)
  JETVO_DB=reports/jetvo.db (or unset)                         -> SQLite file

SQL is written once with `?` placeholders. Schema DDL uses two tokens so it is valid on both:
  {ID}   auto-incrementing primary key
  {INT}  64-bit integer (millisecond timestamps overflow a 32-bit int on PostgreSQL)

Schema changes are versioned migrations (see store.MIGRATIONS), applied once each and recorded in
`schema_migrations`. A lost PostgreSQL connection is re-opened and the statement retried once, so a
database restart does not take the watch down with it.
"""

from __future__ import annotations

import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable, Iterable

_QMARK = re.compile(r"\?")


class DB:
    def __init__(self, url: str | None = None, sqlite_path: str | os.PathLike | None = None) -> None:
        url = url if url is not None else os.environ.get("JETVO_DATABASE_URL", "").strip()
        self.dialect = "postgres" if url.startswith(("postgres://", "postgresql://")) else "sqlite"
        self.url = url
        self.sqlite_path = str(sqlite_path or os.environ.get("JETVO_DB", "reports/jetvo.db"))
        self.conn: Any = None
        self._in_tx = False
        self._down_until = 0.0      # runtime circuit breaker: after a failed reconnect, fail fast for a moment
        self.connect()

    # ---- connection ------------------------------------------------------------
    def connect(self, attempts: int = 30) -> None:
        """At start-up the database may still be booting (compose, reboot): wait for it. At runtime
        (attempts=1) a reconnect is ONE quick try, so a database outage makes requests fail in seconds
        (health -> 503) instead of every caller queueing behind minutes of retries."""
        if self.dialect == "postgres":
            import psycopg
            from psycopg.rows import dict_row

            last: Exception | None = None
            for i in range(attempts):
                try:
                    self.conn = psycopg.connect(self.url, row_factory=dict_row, autocommit=True,
                                                connect_timeout=3 if attempts == 1 else 5,
                                                keepalives=1, keepalives_idle=10, keepalives_interval=5,
                                                keepalives_count=2)
                    self._down_until = 0.0
                    return
                except psycopg.OperationalError as exc:
                    last = exc
                    if i + 1 < attempts:
                        time.sleep(min(5, 0.5 * (i + 1)))
            raise RuntimeError(f"cannot connect to PostgreSQL: {last}")
        p = self.sqlite_path
        if p != ":memory:":
            Path(p).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(p, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("pragma journal_mode=wal" if p != ":memory:" else "pragma journal_mode=memory")
        self.conn.execute("pragma busy_timeout=5000")

    def describe(self) -> str:
        if self.dialect == "postgres":
            m = re.match(r"postgres(?:ql)?://(?:[^@/]*@)?([^/?]+)/?([^?]*)", self.url)
            return f"postgresql://{m.group(1)}/{m.group(2)}" if m else "postgresql"
        return f"sqlite:{self.sqlite_path}"

    # ---- SQL -----------------------------------------------------------------------
    def ddl(self, sql: str) -> str:
        if self.dialect == "postgres":
            return sql.replace("{ID}", "bigserial primary key").replace("{INT}", "bigint")
        return sql.replace("{ID}", "integer primary key autoincrement").replace("{INT}", "integer")

    def _sql(self, sql: str) -> str:
        return _QMARK.sub("%s", sql) if self.dialect == "postgres" else sql

    def _run(self, fn: Callable[[], Any]) -> Any:
        if self.dialect != "postgres":
            return fn()
        import psycopg

        if self._down_until and time.monotonic() < self._down_until:
            raise RuntimeError("PostgreSQL unavailable (reconnect failed moments ago; retrying shortly)")
        try:
            return fn()
        except (psycopg.OperationalError, psycopg.InterfaceError):
            if self._in_tx:
                raise
            try:
                self.connect(attempts=1)    # connection dropped (database restarted): reopen and retry once
            except RuntimeError:
                self._down_until = time.monotonic() + 5.0
                raise
            return fn()

    def execute(self, sql: str, params: Iterable[Any] = ()) -> Any:
        q, p = self._sql(sql), tuple(params)
        return self._run(lambda: self.conn.execute(q, p))

    def all(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        return [dict(r) for r in self.execute(sql, params).fetchall()]

    def one(self, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        r = self.execute(sql, params).fetchone()
        return dict(r) if r else None

    def insert_id(self, sql: str, params: Iterable[Any] = ()) -> int:
        """INSERT ... returning the new auto-increment id."""
        r = self.execute(sql + " returning id", params).fetchone()
        return int(r["id"] if isinstance(r, dict) or hasattr(r, "keys") else r[0])

    def script(self, sql: str) -> None:
        # Statement by statement on both dialects: sqlite3.executescript() would COMMIT the open migration transaction.
        for stmt in [s.strip() for s in self.ddl(sql).split(";") if s.strip()]:
            self.execute(stmt)

    def columns(self, table: str) -> set[str]:
        if self.dialect == "postgres":
            rows = self.all("select column_name from information_schema.columns where table_name=?", (table,))
            return {r["column_name"] for r in rows}
        return {r["name"] for r in self.all(f"pragma table_info({table})")}

    def add_column(self, table: str, col: str, typ: str) -> None:
        if col not in self.columns(table):
            self.execute(f"alter table {table} add column {col} {self.ddl(typ)}")

    # ---- transactions --------------------------------------------------------------------
    def __enter__(self) -> "DB":
        if self.dialect == "postgres":
            self._run(lambda: self.conn.execute("begin"))
        else:
            self.conn.execute("begin")
        self._in_tx = True
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._in_tx = False
        self.conn.execute("rollback" if exc_type else "commit")
