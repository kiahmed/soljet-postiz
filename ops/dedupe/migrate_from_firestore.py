#!/usr/bin/env python3
"""One-off: copy the Firestore poster-dedupe collections into Supabase.

  matrix_poster_dedupe / simmer_poster_dedupe / reflex_poster_dedupe
    <event id>          -> poster_dedupe.posted   (product, dedupe_key, …)
    __gap__:<state>     -> poster_dedupe.markers  name 'gap:<state>'
    __last_post__       -> poster_dedupe.markers  name 'last_post'
    __count__:<period>  -> poster_dedupe.counters period '<period>'

Applies ops/dedupe/schema.sql first. Idempotent — re-run it after the posters
are redeployed to pick up anything the old Firestore-backed revisions wrote in
between (posted rows keep the newest posted_at; counters/markers take the max).

  .venv/bin/python ops/dedupe/migrate_from_firestore.py --project <gcp-project> \
      [--product matrix|simmer|reflex ...] [--dsn-env VAR] [--dry-run]

--product limits the copy to those products (default: all three); --dsn-env
names the env var (read from .env) holding the OWNER DSN of the database to
write (default REFLEX_SUPABASE_DB_URL = news-reactor's; use EdgeLane's owner
DSN var for matrix/simmer). The owner DSN applies the schema/role and is used
only here; the posters use their own least-privilege <PRODUCT>_POSTER_DEDUPE_DB_URL.
Needs google-cloud-firestore + gcloud ADC with Firestore read on the project.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from bin._common import load_dotenv  # noqa: E402

PRODUCTS = ("matrix", "simmer", "reflex")
COLUMNS = ("symbol", "state", "card_id", "mode")


def _ts(v, fallback: datetime) -> datetime:
    if isinstance(v, datetime):
        return v
    if isinstance(v, str) and v:
        try:
            return datetime.fromisoformat(v)
        except ValueError:
            pass
    return fallback


def read_firestore(project: str, products=PRODUCTS) -> dict[str, list]:
    from google.cloud import firestore
    fs = firestore.Client(project=project)
    out = {}
    for p in products:
        docs = []
        for snap in fs.collection(f"{p}_poster_dedupe").stream():
            docs.append((snap.id, snap.to_dict() or {}, snap.create_time))
        out[p] = docs
    return out


def plan(data: dict[str, list]):
    posted, markers, counters = [], [], []
    for p, docs in data.items():
        for doc_id, f, created in docs:
            created = created if isinstance(created, datetime) else datetime.now(timezone.utc)
            if doc_id.startswith("__gap__:"):
                markers.append((p, "gap:" + doc_id[len("__gap__:"):], _ts(f.get("at"), created)))
            elif doc_id == "__last_post__":
                markers.append((p, "last_post", _ts(f.get("at"), created)))
            elif doc_id.startswith("__count__:"):
                counters.append((p, doc_id[len("__count__:"):], int(f.get("count") or 0)))
            else:
                meta = {k: v for k, v in f.items() if k not in COLUMNS and k != "at"}
                cols = [str(f[c]) if f.get(c) is not None else None for c in COLUMNS]
                posted.append((p, doc_id, *cols, json.dumps(meta, default=str),
                               _ts(f.get("at"), created)))
    return posted, markers, counters


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--project", default=os.getenv("GCP_PROJECT"), help="GCP project with the collections")
    ap.add_argument("--product", action="append", choices=PRODUCTS,
                    help="product to copy (repeatable; default: all)")
    ap.add_argument("--dsn-env", default="REFLEX_SUPABASE_DB_URL",
                    help="env var holding the OWNER DSN of the target database")
    ap.add_argument("--dry-run", action="store_true", help="read + report, write nothing")
    a = ap.parse_args()
    load_dotenv()
    if not a.project:
        ap.error("--project (or GCP_PROJECT) is required")
    products = tuple(a.product or PRODUCTS)
    dsn = os.getenv(a.dsn_env, "").strip()
    if not dsn and not a.dry_run:
        ap.error(f"{a.dsn_env} (owner DSN) is unset")

    data = read_firestore(a.project, products)
    posted, markers, counters = plan(data)
    for p in products:
        print(f"firestore {p}_poster_dedupe: {len(data[p])} docs")
    print(f"plan: posted={len(posted)} markers={len(markers)} counters={len(counters)}")
    if a.dry_run:
        return 0

    import psycopg2
    from psycopg2.extras import execute_values
    conn = psycopg2.connect(dsn, connect_timeout=10, sslmode="require")
    try:
        with conn, conn.cursor() as cur:
            cur.execute((Path(__file__).parent / "schema.sql").read_text())
            if posted:
                execute_values(cur,
                    "insert into poster_dedupe.posted"
                    " (product, dedupe_key, symbol, state, card_id, mode, meta, posted_at)"
                    " values %s on conflict (product, dedupe_key) do update set"
                    "  symbol=excluded.symbol, state=excluded.state, card_id=excluded.card_id,"
                    "  mode=excluded.mode, meta=excluded.meta,"
                    "  posted_at=greatest(poster_dedupe.posted.posted_at, excluded.posted_at)",
                    posted, template="(%s,%s,%s,%s,%s,%s,%s::jsonb,%s)")
            if markers:
                execute_values(cur,
                    "insert into poster_dedupe.markers (product, name, at) values %s"
                    " on conflict (product, name) do update set"
                    "  at=greatest(poster_dedupe.markers.at, excluded.at)", markers)
            if counters:
                execute_values(cur,
                    "insert into poster_dedupe.counters (product, period, count) values %s"
                    " on conflict (product, period) do update set"
                    "  count=greatest(poster_dedupe.counters.count, excluded.count)", counters)
            for t in ("posted", "markers", "counters"):
                cur.execute(f"select product, count(*) from poster_dedupe.{t} group by 1 order by 1")
                print(f"supabase poster_dedupe.{t}: {dict(cur.fetchall())}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
