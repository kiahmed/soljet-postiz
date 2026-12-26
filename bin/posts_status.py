"""status/posts.json and status/credentials.json, for GTM's board.

posts.json: every Reflex post this service made itself or through Buffer, for 60 days.
Posts that went through Postiz are not in it (GTM reads those from Postiz), so nothing
shows twice. credentials.json: whether each key still works and until when; never a key.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from bin import video_cloud as v
from src.lib import direct

KEEP = timedelta(days=60)
POSTS = "status/posts.json"
_CHANNEL = {"X": "x", "LinkedIn": "linkedin"}


def _log(event: str, **kw) -> None:
    v.g._log(event, **kw)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def record(entries: list[dict]) -> None:
    """Add or replace by id. Two writers at once: the later one reads again."""
    from google.api_core.exceptions import PreconditionFailed
    for _ in range(5):
        bucket = v._bucket()
        blob = bucket.get_blob(POSTS)
        old = json.loads(blob.download_as_bytes())["posts"] if blob else []
        posts = {p["id"]: p for p in old}
        posts.update({e["id"]: e for e in entries})
        since = (_now() - KEEP).isoformat()
        new = sorted((p for p in posts.values() if p["at"] > since), key=lambda p: (p["at"], p["id"]), reverse=True)
        if new == old and blob:
            return
        out = bucket.blob(POSTS)
        out.cache_control = "no-store"
        try:
            out.upload_from_string(json.dumps({"schema": "soljet.posts/v1", "at": _now().isoformat(timespec="seconds"),
                                               "posts": new}, indent=1, ensure_ascii=False),
                                   content_type="application/json", if_generation_match=blob.generation if blob else 0)
            return
        except PreconditionFailed:
            continue
    raise RuntimeError("posts.json kept changing")


def videos(receipts: dict) -> None:
    """From the receipts, after each pass."""
    try:
        record([{"id": f"{i}:{ch}", "kind": "recap" if i.startswith("reflex:recap:") else "video", "item_id": i,
                 "channel": ch, "via": r["via"], "state": r["status"], "text": r.get("text"), "image": None,
                 "at": datetime.fromisoformat(r["at"].replace("Z", "+00:00")).isoformat(), "url": r.get("url"),
                 "platform_id": r["post_id"] if r["via"] == "direct" else None, "error": r.get("error")}
                for i, chans in receipts.items() for ch, r in chans.items()
                if r["via"] != "postiz" and r["status"] in ("published", "failed", "unknown")])
    except Exception as e:  # noqa: BLE001 - a status file never breaks a pass
        _log("posts_status_failed", error=f"{type(e).__name__}: {str(e)[:200]}")


def image_post(source_id: str, kind: str, label: str, text: str, png: bytes | None, *, state: str,
               platform_id: str | None = None, url: str | None = None, error: str | None = None) -> None:
    try:
        image = None
        if png:
            blob = v._bucket().blob(f"posts/{source_id}.png")
            blob.upload_from_string(png, content_type="image/png")
            image = f"gs://{v.os.environ['GTM_VIDEO_BUCKET']}/posts/{source_id}.png"
        record([{"id": f"{source_id}:{_CHANNEL[label]}", "kind": kind, "item_id": source_id, "channel": _CHANNEL[label],
                 "via": "direct", "state": state, "text": text, "image": image, "at": _now().isoformat(timespec="seconds"),
                 "url": url, "platform_id": platform_id, "error": error}])
    except Exception as e:  # noqa: BLE001 - the post itself is out
        _log("posts_status_failed", source_id=source_id, error=f"{type(e).__name__}: {str(e)[:200]}")


def credentials() -> None:
    try:
        blob = v._bucket().get_blob("status/credentials.json")
        old = json.loads(blob.download_as_bytes()) if blob else {}
        blob = v._bucket().get_blob("status/linkedin_login.json")       # from ops/reflex/copy_keys.py
        login = json.loads(blob.download_as_bytes()) if blob else None
        v.publish_status("credentials.json", direct.credentials(old, _now(), login))
    except Exception as e:  # noqa: BLE001
        _log("credentials_check_failed", error=type(e).__name__)
