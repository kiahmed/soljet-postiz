#!/usr/bin/env python3
"""One-off, for the switch of GTM's videos from the laptop to Cloud Run: copy the
laptop's receipts into poster_dedupe, so nothing that is posted or queued goes out
again. Run it with the laptop poster off (make gtm-buffer-down), before GTM's
`make cloud-sync`. Receipts the database already has are never overwritten.

    python3 ops/reflex/import_receipts.py            what it would copy
    python3 ops/reflex/import_receipts.py --apply
"""
from __future__ import annotations

import fcntl
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from bin import gtm_buffer_poster as g, video_cloud as v  # noqa: E402


def rows(receipts: dict, bucket: str) -> list[tuple[str, dict]]:
    """(item_id, receipts per channel) as the cloud keeps them."""
    out = []
    for item_id, chans in receipts["items"].items():
        new = {}
        for ch, r in chans.items():
            if r["status"] == "creating":
                raise RuntimeError(f"{item_id} {ch}: the laptop stopped while sending it; look at it first")
            clip = f"gs://{bucket}/reflex/{Path(r['clip']).parent.name}/clip.mp4"
            new[ch] = {**r, "clip": clip, **({"imported": True} if r["status"] == "scheduled" else {})}
        out.append((item_id, new))
    return out


def main(apply: bool) -> None:
    if (g.STATE_DIR / "enabled").exists():
        sys.exit("The laptop poster is still on: make gtm-buffer-down first.")
    with open(g.STATE_DIR / ".lock", "w") as lock:      # waits for a pass that is still running
        fcntl.flock(lock, fcntl.LOCK_EX)
        now, failed = datetime.now(timezone.utc).isoformat(timespec="microseconds"), 0
        for item_id, new in rows(g._read("receipts.json", {"items": {}}), os.environ["GTM_VIDEO_BUCKET"]):
            print(item_id, {ch: r["status"] for ch, r in new.items()})
            if apply:
                # the oldest "at" there is: any message from GTM is newer
                n = v._sql("insert into poster_dedupe.posted as p (product, dedupe_key, state, meta) "
                           "values ('reflex', %s, 'imported', %s::jsonb) on conflict (product, dedupe_key) do update "
                           "set meta = p.meta || jsonb_build_object('receipts', excluded.meta->'receipts') "
                           "where p.meta->'receipts' is null",
                           (f"video:{item_id}", json.dumps({"at": "1970-01-01T00:00:00.000000+00:00", "seen_at": now,
                                                            "receipts": new})))
                print("   copied" if n else "   NOT COPIED: the cloud already has receipts for it")
                failed += not n
        if failed:
            sys.exit(f"{failed} video(s) not copied: look at them before going on")


if __name__ == "__main__":
    main("--apply" in sys.argv[1:])
