"""GTM's approved videos on Cloud Run, inside the reflex-poster service.

GTM uploads a clip to the private bucket GTM_VIDEO_BUCKET and publishes on
Reflex's topic (product=reflex, event=video_approved | video_withdrawn). The
message is saved first, then one pass of bin/gtm_buffer_poster.py's rules
(slots, undo, never twice) hands everything waiting to Buffer and Postiz.
Cloud Scheduler calls the same pass every few minutes for what no message
announces: links, failures, freed queue places, clips to delete.

State: one row per video in poster_dedupe.posted (Supabase), dedupe_key
"video:<item_id>": state approved | withdrawn, meta {at, seen_at, item,
receipts, news}. GTM reads status/*.json in the bucket.
"""
from __future__ import annotations

import base64
import json
import os
import re
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from bin import gtm_buffer_poster as g

PASS_S = 420                        # one request's work, inside Cloud Run's 600 s
PAUSED = "control/channels.json"
CLIP = re.compile(r"reflex/[\w.-]+/clip\.mp4")
ITEM_ID = re.compile(r"reflex:[\w:.-]{1,150}")
_ME = "product = 'reflex' and dedupe_key like 'video:%%'"


def enabled() -> bool:
    return bool(os.getenv("GTM_VIDEO_BUCKET"))


def _db():
    import psycopg2
    return psycopg2.connect(os.environ["REFLEX_POSTER_DEDUPE_DB_URL"], connect_timeout=10, sslmode="require",
                            application_name="reflex-videos")


def _sql(sql: str, args: tuple = (), fetch: bool = False):
    conn = _db()
    try:
        with conn, conn.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchall() if fetch else cur.rowcount
    finally:
        conn.close()


def _bucket():
    from google.cloud import storage
    return storage.Client().bucket(os.environ["GTM_VIDEO_BUCKET"])


def _blob_name(uri: str) -> str:
    """The object behind a gs:// address, only if it is a clip in our own bucket."""
    head = f"gs://{os.environ['GTM_VIDEO_BUCKET']}/"
    if not str(uri).startswith(head) or not CLIP.fullmatch(uri[len(head):]):
        raise ValueError(f"not a clip in our bucket: {str(uri)[:120]!r}")
    return uri[len(head):]


def publish_status(name: str, data: dict) -> None:
    """status/<name> for GTM. Never breaks a pass."""
    try:
        blob = _bucket().blob(f"status/{name}")
        blob.cache_control = "no-store"
        blob.upload_from_string(json.dumps(data, indent=2, ensure_ascii=False), content_type="application/json")
    except Exception as e:  # noqa: BLE001
        g._log("status_write_failed", name=name, error=f"{type(e).__name__}: {str(e)[:200]}")


class Store:
    """What gtm_buffer_poster reads and writes, for one pass."""
    def __init__(self):
        self.end = time.monotonic() + PASS_S
        self.news: dict[str, dict] = {}
        self.saved: dict[str, dict] = {}        # item_id -> receipts as they are in the database
        self.file: tuple[str, Path] | None = None
        self.off: dict | None = None            # the paused channels this pass worked with
        self.problems: dict | None = None       # approved videos that are stuck, for GTM's board

    def seconds_left(self) -> float:
        return self.end - time.monotonic()

    def items(self) -> list[dict]:
        return [r[0] for r in _sql(f"select meta->'item' from poster_dedupe.posted where {_ME} "
                                   "and state = 'approved'", (), fetch=True)]

    def read(self, name: str, default: dict) -> dict:
        rows = _sql(f"select substr(dedupe_key, 7), meta from poster_dedupe.posted where {_ME}", (), fetch=True)
        if name == "news_text.json":
            from bin import drafts
            try:
                drafted = drafts.news_lines()   # the line the owner saw in the draft
            except Exception as e:  # noqa: BLE001 - then it is asked for again
                drafted = {}
                g._log("draft_lines_failed", error=type(e).__name__)
            self.news = drafted | {m["item"]["headline"]: m["news"] for _, m in rows if m.get("news")}
            return dict(self.news)
        self.saved = {i: m["receipts"] for i, m in rows if m.get("receipts")}
        return {**default, "items": json.loads(json.dumps(self.saved))}

    def write(self, name: str, data: dict) -> None:
        """Raises when the database can't take it, or when another pass changed the same
        receipts since we read them: a post is only created after its receipt is saved,
        so two passes at once still can't create it twice."""
        if name == "news_text.json":
            for head, news in data.items():
                if self.news.get(head) == news:
                    continue
                _sql(f"update poster_dedupe.posted set meta = meta || jsonb_build_object('news', %s::jsonb) "
                     f"where {_ME} and meta->'item'->>'headline' = %s", (json.dumps(news), head))
            return
        for i in set(self.saved) | set(data["items"]):
            new = data["items"].get(i) or {}
            if new == self.saved.get(i, {}):
                continue
            if _sql(f"update poster_dedupe.posted set meta = meta || jsonb_build_object('receipts', %s::jsonb) "
                    f"where {_ME} and dedupe_key = %s and coalesce(meta->'receipts', '{{}}'::jsonb) = %s::jsonb",
                    (json.dumps(new), f"video:{i}", json.dumps(self.saved.get(i, {})))) != 1:
                raise RuntimeError(f"receipt not saved for {i}: missing, or changed by another pass")
            self.saved[i] = json.loads(json.dumps(new))

    def paused(self) -> set[str] | None:
        """Channels switched off on GTM's board (control/channels.json, written by GTM), read on every
        pass: no redeploy. No file = none. None = it can't be read."""
        try:
            blob = _bucket().get_blob(PAUSED)
            data = json.loads(blob.download_as_bytes()) if blob else {"schema": "gtm.channels/v1", "paused": []}
            off = data["paused"]
            if data["schema"] != "gtm.channels/v1" or not isinstance(off, list) or set(off) - set(g.CHANNELS):
                raise ValueError("not a list of channels")
        except Exception as e:  # noqa: BLE001
            g._log("paused_unreadable", error=f"{type(e).__name__}: {str(e)[:200]}")
            return None
        if self.off is None:                    # what this pass started with is what it reports
            self.off = {"at": data.get("at"), "paused": sorted(set(off))}
        return set(off)

    def clip_problem(self, item: dict) -> str | None:
        size = item["media"].get("size")
        if not size:
            return "clip missing"
        return "clip over 100 MB" if size > g.MAX_CLIP else None

    def clip_file(self, item: dict) -> Path:
        """One clip on disk at a time: Cloud Run's /tmp is memory."""
        uri = item["media"]["clip"]
        if not self.file or self.file[0] != uri:
            self.close()
            fd, name = tempfile.mkstemp(suffix=".mp4")
            os.close(fd)
            self.file = uri, Path(name)
            try:
                _bucket().blob(_blob_name(uri), generation=item["media"]["generation"]).download_to_filename(name)
            except BaseException:
                self.close()
                raise
        return self.file[1]

    def delete_clip(self, uri: str) -> None:
        from google.api_core.exceptions import NotFound
        try:
            _bucket().blob(_blob_name(uri)).delete()
        except NotFound:
            pass

    def close(self) -> None:
        if self.file:
            self.file[1].unlink(missing_ok=True)
            self.file = None


class Warned:
    """The "already mailed" set, kept across restarts (poster_dedupe.markers)."""
    @staticmethod
    def _name(key) -> str:
        return "videowarn:" + ":".join(key)

    def __contains__(self, key) -> bool:
        return bool(_sql("select 1 from poster_dedupe.markers where product = 'reflex' and name = %s",
                         (self._name(key),), fetch=True))

    def add(self, key) -> None:
        _sql("insert into poster_dedupe.markers (product, name, at) values ('reflex', %s, now()) "
             "on conflict (product, name) do update set at = excluded.at", (self._name(key),))


def save(raw: dict) -> str:
    """Store one GTM message. The newest decision per video wins, whatever order they arrive in."""
    msg = raw["message"]
    attrs = msg["attributes"]
    body = json.loads(base64.b64decode(msg["data"]))
    item_id, event = attrs["item_id"], attrs["event"]
    if body.get("schema") != "gtm.video/v1" or not ITEM_ID.fullmatch(item_id):
        raise ValueError(f"unknown message {body.get('schema')!r} for {item_id[:80]!r}")
    at = datetime.fromisoformat(body["at"].replace("Z", "+00:00")).astimezone(timezone.utc).isoformat(
        timespec="microseconds")
    meta = {"at": at, "seen_at": datetime.now(timezone.utc).isoformat(timespec="microseconds")}
    if event == "video_approved":
        item = body["item"]
        if item["item_id"] != item_id or not isinstance(item.get("channels"), dict):
            raise ValueError("item does not match its message")
        item.pop("draft", None)                 # only bin/drafts.py sets it
        clip = item["media"]["clip"]
        blob = _bucket().get_blob(_blob_name(clip))
        item["media"] = {"clip": clip, "size": blob.size if blob else 0,
                         "generation": blob.generation if blob else 0}
        item["headline"] = " ".join(str(item.get("headline") or "").split())
        meta["item"] = item
    elif event != "video_withdrawn":
        raise ValueError(f"unknown event {event!r}")
    n = _sql("insert into poster_dedupe.posted as p (product, dedupe_key, state, meta) "
             "values ('reflex', %s, %s, %s::jsonb) on conflict (product, dedupe_key) do update "
             "set state = excluded.state, meta = p.meta || excluded.meta, posted_at = now() "
             "where p.meta->>'at' < excluded.meta->>'at'",
             (f"video:{item_id}", event.removeprefix("video_"), json.dumps(meta)))
    if n and event == "video_approved" and not meta["item"]["media"]["size"]:
        g.alert("approved video has no clip", f"{item_id}\nNothing at {meta['item']['media']['clip']}. Approve it again.")
    return "saved" if n else "older"


def _version() -> tuple:
    """Changes when a video arrives or a channel is paused or switched on: then the pass looks once more."""
    try:
        blob = _bucket().get_blob(PAUSED)
        switch = blob.generation if blob else None
    except Exception as e:  # noqa: BLE001 - the pass itself reads the list, and stops when it can't
        g._log("switch_version_failed", error=type(e).__name__)
        switch = None
    return _sql(f"select max(meta->>'seen_at') from poster_dedupe.posted where {_ME}", (), fetch=True)[0][0], switch


_HERE = threading.Lock()
_BUSY = object()


def _pass(end: float):
    """One pass under the database lock; the version it started from, or _BUSY."""
    lock = _db()
    try:
        with lock, lock.cursor() as cur:        # released when this transaction ends
            cur.execute("select pg_try_advisory_xact_lock(hashtext('reflex-videos'))")
            if not cur.fetchone()[0]:
                return _BUSY
            before = _version()
            store = g.STORE = Store()
            store.end = end
            try:
                g.sync(g.backends(), Warned(), g.settings())
            finally:
                store.close()
                publish_status("receipts.json", {"schema": "soljet.gtm_receipts/v1", "items": store.saved})
                if store.problems is not None:
                    publish_status("problems.json", store.problems)
                if store.off is not None:       # so the board can show that the switch has arrived
                    left = {ch: sum(c.get(ch, {}).get("status") == "scheduled" for c in store.saved.values())
                            for ch in store.off["paused"]}
                    publish_status("channels.json", {"schema": "soljet.gtm_channels/v1", "applied_at": datetime.now(
                        timezone.utc).isoformat(timespec="seconds"), **store.off, "still_waiting_there": left})
                from bin import posts_status
                posts_status.videos(store.saved)
            return before
    finally:
        lock.close()


def run() -> str:
    """One pass at a time (the lock saves work; Store.write is what prevents doubles).
    A message that finds a pass running has already saved its video, and the running
    pass looks once more after it lets go."""
    end = time.monotonic() + PASS_S
    while True:
        # g.STORE is one per process, so two passes must never overlap in here,
        # even if the database lock's connection drops.
        if not _HERE.acquire(blocking=False):
            return "busy"
        try:
            before = _pass(end)
        finally:
            _HERE.release()
        if before is _BUSY:
            return "busy"
        if _version() == before or end - time.monotonic() < 150:
            return "done"


def is_switch(raw) -> bool:
    """GTM changed control/channels.json: apply it now instead of at the next half hour."""
    msg = raw.get("message") if isinstance(raw, dict) else None
    return isinstance(msg, dict) and (msg.get("attributes") or {}).get("event") == "channels"


def is_video(raw) -> bool:
    msg = raw.get("message") if isinstance(raw, dict) else None
    return isinstance(msg, dict) and str((msg.get("attributes") or {}).get("event") or "").startswith("video_")


def handle(raw: dict) -> bool:
    """False = not saved because of us (database, bucket): Pub/Sub should send it again."""
    try:
        g._log("video_message", item=raw["message"]["attributes"].get("item_id"), result=save(raw))
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        why = f"{type(e).__name__}: {str(e)[:300]}"
        g.alert("unreadable video message", why)
        attrs = raw["message"].get("attributes") or {}
        publish_status("unreadable.json", {"schema": "soljet.gtm_unreadable/v1", "reason": why,
                                           "item_id": str(attrs.get("item_id"))[:200],
                                           "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        return True                             # sending it again can't help
    except Exception as e:  # noqa: BLE001
        g._log("video_save_failed", error=f"{type(e).__name__}: {str(e)[:300]}")
        return False
    tick()
    return True


def tick(wait_s: float = 0) -> None:
    """wait_s: for the scheduled pass, which posts what is due now: when another pass is
    running, try again until then instead of leaving it for the next half hour."""
    end = time.monotonic() + wait_s
    try:
        while (result := run()) == "busy" and time.monotonic() < end:
            time.sleep(15)
        g._log("video_pass", result=result)
    except Exception as e:  # noqa: BLE001 - the next pass picks it up
        g._log("video_pass_failed", error=f"{type(e).__name__}: {str(e)[:300]}")


def signal_posted() -> None:
    """After a Reflex post: tell GTM which signals are out, so it can make their videos."""
    if not enabled():
        return
    try:
        posted = g._reflex_db().posted_since(3)
        publish_status("posted_signals.json", {
            "schema": "soljet.posted_signals/v1",
            "items": {i: {"posted_at": t.isoformat()} for i, t in sorted(posted.items())}})
    except Exception as e:  # noqa: BLE001
        g._log("signals_failed", error=f"{type(e).__name__}: {str(e)[:200]}")
