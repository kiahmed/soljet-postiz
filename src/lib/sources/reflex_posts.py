"""Reflex post store — public.best_signal_posts in news-reactor's Supabase.

Reflex (facades-news-reactor) writes a FINISHED post here (image, caption,
hashtags) and announces it on Pub/Sub; bin/reflex_poster.py reads it back at
publish time and flips `posted`. That flag is the ONLY column we may write.

Connection (RLS is on — the anon key sees nothing): ONLY the least-privilege
$REFLEX_POSTER_DEDUPE_DB_URL (Secret Manager `poster-dedupe-db-url-reflex` on
Cloud Run) — role poster_dedupe_rw: SELECT + UPDATE(posted) on this table,
granted by ops/dedupe/reflex_posts_grants.sql. The poster never uses the owner
DSN, same as Matrix and Simmer. This is a
different Supabase project from EdgeLane's SUPABASE_URL — never mix them.

Always read the row at publish time: a Reflex re-render updates the row in
place and sends no new message.

Rows come back as dicts via to_jsonb, so a column Reflex adds later (e.g.
option_gain_pct) shows up without a change here. Numbers arrive as float,
timestamps as ISO strings; the heavy blobs are dropped except image_png.
"""
from __future__ import annotations

import os
from contextlib import contextmanager

_ROW = ("to_jsonb(t) - 'image_png' - 'card_png' - 'card_html' - 'chart_data' as j, "
        "t.image_png")


def _row(rec) -> dict | None:
    if rec is None:
        return None
    d = dict(rec[0])
    d["image_png"] = bytes(rec[1]) if rec[1] is not None else None
    return d


class ReflexPostsDB:
    def __init__(self, url: str | None = None, table: str = "public.best_signal_posts"):
        self.url = (url or os.getenv("REFLEX_POSTER_DEDUPE_DB_URL") or "").strip()
        self.table = table

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    def _connect(self):
        import psycopg2
        return psycopg2.connect(self.url, connect_timeout=10, sslmode="require",
                                application_name="reflex-poster")

    def _read(self, sql: str, args: tuple) -> list:
        conn = self._connect()
        try:
            # Per-transaction (BEGIN READ ONLY), never session-level: the pooler
            # (transaction mode) would leak a session setting to other clients.
            conn.set_session(readonly=True)
            with conn.cursor() as cur:
                cur.execute(sql, args)
                return cur.fetchall()
        finally:
            conn.close()

    def peek(self, post_id: int, *, include_posted: bool = False) -> dict | None:
        """Read-only fetch (dry runs, inspection). Takes no lock, writes nothing."""
        where = "" if include_posted else " and not t.posted"
        rows = self._read(f"select {_ROW} from {self.table} t where t.id = %s{where}",
                          (post_id,))
        return _row(rows[0]) if rows else None

    def since(self, days: int) -> list[dict]:
        """Every post (posted or not) created in the last `days` days, biggest
        move first, without images — the weekly scorecard's input."""
        rows = self._read(
            f"select to_jsonb(t) - 'image_png' - 'card_png' - 'card_html' - 'chart_data' "
            f"from {self.table} t where t.created_at >= now() - make_interval(days => %s) "
            f"order by t.move_bps desc nulls last", (days,))
        return [dict(r[0]) for r in rows]

    def posted_at(self, episode_ids: list[str]) -> dict:
        """{episode_id: time} for the signals already posted. The poster runs
        within a minute of created_at, so that is the time given."""
        rows = self._read(f"select episode_id::text, max(created_at) from {self.table} "
                          "where posted and episode_id::text = any(%s) group by 1", (episode_ids,))
        return dict(rows)

    def posted_since(self, days: int) -> dict:
        """{episode_id: time} for every signal posted in the last `days` days."""
        rows = self._read(f"select episode_id::text, max(created_at) from {self.table} "
                          "where posted and episode_id is not null "
                          "and created_at >= now() - make_interval(days => %s) group by 1", (days,))
        return dict(rows)

    @contextmanager
    def claim(self, post_id: int):
        """Yield (row, mark_posted) with the row locked for this transaction.

        `select ... for update skip locked` so a concurrent redelivery of the
        same message sees None instead of double-posting. The lock is held while
        the caller publishes (a few seconds); call mark_posted() once published
        — it's committed on a clean exit, rolled back if the block raises.
        row is None when the post is already posted, missing, or held elsewhere.
        """
        conn = self._connect()
        conn.set_session(readonly=False)    # explicit BEGIN READ WRITE (pooler-safe)
        try:
            with conn.cursor() as cur:
                cur.execute(f"select {_ROW} from {self.table} t "
                            "where t.id = %s and not t.posted for update of t skip locked",
                            (post_id,))
                row = _row(cur.fetchone())

                def mark_posted() -> None:
                    cur.execute(f"update {self.table} set posted = true where id = %s",
                                (post_id,))

                yield row, mark_posted
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
