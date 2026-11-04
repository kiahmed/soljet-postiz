"""Shared dedupe / gating store for the Matrix, Simmer and Reflex posters.

Postgres (Supabase, schema ``poster_dedupe`` — see ops/dedupe/schema.sql)
when a DSN is configured, else local JSON files under ``data/``. Either way
the posters get the same three primitives:

  seen / mark          one post per dedupe key (the idempotency guard)
  marker / set_marker  a named last-time marker ('gap:<state>', 'last_post')
  count / incr         per-period published-post counters ('day:…', 'week:…')

DSN: each poster reads its OWN ``<PRODUCT>_POSTER_DEDUPE_DB_URL``
(MATRIX_/SIMMER_/REFLEX_) — the least-privilege ``poster_dedupe_rw`` role
(ops/dedupe/schema.sql) in that product's database. There is deliberately no
shared URL and no fallback to an owner DSN: these are internet-facing
services. Set
``<PRODUCT>_DEDUPE_BACKEND=local`` to force the JSON files (dev / e2e).

Failure semantics match the old Firestore backend: a failed read is treated
as "not seen" / "no marker" / 0, and a failed write falls back to the local
file so the post is at least remembered on this instance.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
_COLUMNS = ("symbol", "state", "card_id", "mode")


def _log(event: str, **kw) -> None:
    print(json.dumps({"event": event, "component": "poster_dedupe", **kw}), flush=True)


def dsn_from_env(product: str) -> str:
    return (os.getenv(f"{product.upper()}_POSTER_DEDUPE_DB_URL") or "").strip()


class DedupeStore:
    def __init__(self, product: str, *, dsn: str | None = None, data_dir: Path | None = None):
        self.product = product
        backend = os.getenv(f"{product.upper()}_DEDUPE_BACKEND", "auto").strip().lower()
        self.dsn = "" if backend == "local" else (dsn if dsn is not None else dsn_from_env(product))
        d = data_dir or DATA_DIR
        self._seen_path = d / f"{product}_poster_dedupe.json"     # sorted list of keys
        self._state_path = d / f"{product}_poster_state.json"     # {"markers":{}, "counters":{}}
        self._lock = threading.Lock()

    @property
    def backend(self) -> str:
        return "postgres" if self.dsn else "local"

    # ------------------------------------------------------------ postgres
    def _connect(self):
        import psycopg2
        return psycopg2.connect(self.dsn, connect_timeout=10, sslmode="require",
                                application_name=f"{self.product}_poster_dedupe")

    def _q(self, sql: str, args: tuple, *, fetch: bool = False):
        conn = self._connect()
        try:
            with conn, conn.cursor() as cur:
                cur.execute(sql, args)
                return cur.fetchone() if fetch else None
        finally:
            conn.close()

    # --------------------------------------------------------------- local
    def _read_json(self, path: Path, default):
        try:
            return json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            return default

    def _write_json(self, path: Path, value) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))

    def _local_state(self) -> dict:
        st = self._read_json(self._state_path, {})
        if not isinstance(st, dict):
            st = {}
        st.setdefault("markers", {})
        st.setdefault("counters", {})
        return st

    # ------------------------------------------------------------- posted
    def seen(self, key: str) -> bool:
        if self.dsn:
            try:
                return self._q("select 1 from poster_dedupe.posted where product=%s and dedupe_key=%s",
                               (self.product, key), fetch=True) is not None
            except Exception as e:  # noqa: BLE001
                _log("dedupe_read_failed", product=self.product, error=str(e)[:200])
                return False
        return key in set(self._read_json(self._seen_path, []))

    def mark(self, key: str, meta: dict | None = None) -> None:
        meta = dict(meta or {})
        if self.dsn:
            cols = {c: (str(meta.pop(c)) if meta.get(c) is not None else None) for c in _COLUMNS}
            try:
                self._q(
                    "insert into poster_dedupe.posted"
                    " (product, dedupe_key, symbol, state, card_id, mode, meta)"
                    " values (%s,%s,%s,%s,%s,%s,%s::jsonb)"
                    " on conflict (product, dedupe_key) do update set"
                    "  symbol=excluded.symbol, state=excluded.state, card_id=excluded.card_id,"
                    "  mode=excluded.mode, meta=excluded.meta, posted_at=now()",
                    (self.product, key, cols["symbol"], cols["state"], cols["card_id"],
                     cols["mode"], json.dumps(meta, default=str)))
                return
            except Exception as e:  # noqa: BLE001
                _log("dedupe_write_failed", product=self.product, error=str(e)[:200])
        with self._lock:
            cur = set(self._read_json(self._seen_path, []))
            cur.add(key)
            self._write_json(self._seen_path, sorted(cur))

    # ------------------------------------------------------------ markers
    def marker(self, name: str) -> datetime | None:
        at = None
        if self.dsn:
            try:
                row = self._q("select at from poster_dedupe.markers where product=%s and name=%s",
                              (self.product, name), fetch=True)
                return row[0] if row else None
            except Exception as e:  # noqa: BLE001
                _log("marker_read_failed", product=self.product, name=name, error=str(e)[:200])
                return None
        at = self._local_state()["markers"].get(name)
        try:
            return datetime.fromisoformat(at) if at else None
        except ValueError:
            return None

    def set_marker(self, name: str, when: datetime) -> None:
        if self.dsn:
            try:
                self._q("insert into poster_dedupe.markers (product, name, at) values (%s,%s,%s)"
                        " on conflict (product, name) do update set at=excluded.at",
                        (self.product, name, when))
                return
            except Exception as e:  # noqa: BLE001
                _log("marker_write_failed", product=self.product, name=name, error=str(e)[:200])
        with self._lock:
            st = self._local_state()
            st["markers"][name] = when.isoformat()
            self._write_json(self._state_path, st)

    # ----------------------------------------------------------- counters
    def count(self, period: str) -> int:
        if self.dsn:
            try:
                row = self._q("select count from poster_dedupe.counters where product=%s and period=%s",
                              (self.product, period), fetch=True)
                return int(row[0]) if row else 0
            except Exception as e:  # noqa: BLE001
                _log("count_read_failed", product=self.product, period=period, error=str(e)[:200])
                return 0
        try:
            return int(self._local_state()["counters"].get(period, 0))
        except (TypeError, ValueError):
            return 0

    def incr(self, periods: list[str]) -> None:
        if self.dsn:
            try:
                conn = self._connect()
                try:
                    with conn, conn.cursor() as cur:
                        for p in periods:
                            cur.execute("insert into poster_dedupe.counters (product, period, count)"
                                        " values (%s,%s,1) on conflict (product, period)"
                                        " do update set count = poster_dedupe.counters.count + 1",
                                        (self.product, p))
                finally:
                    conn.close()
                return
            except Exception as e:  # noqa: BLE001
                _log("count_write_failed", product=self.product, error=str(e)[:200])
        with self._lock:
            st = self._local_state()
            # Only the current periods matter locally — drop stale ones.
            st["counters"] = {p: int(st["counters"].get(p, 0)) + 1 for p in periods}
            self._write_json(self._state_path, st)
