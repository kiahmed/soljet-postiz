#!/usr/bin/env python3
"""One-off, for the switch of GTM's videos from the laptop to Cloud Run: copy the
laptop's receipts into poster_dedupe, so nothing that is posted or queued goes out
again. Run it with the laptop poster off (make gtm-buffer-down), before GTM's
`make cloud-sync`. Videos the database already knows are left alone.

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
        now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        for item_id, new in rows(g._read("receipts.json", {"items": {}}), os.environ["GTM_VIDEO_BUCKET"]):
            print(item_id, {ch: r["status"] for ch, r in new.items()})
            if apply:
                n = v._sql("insert into poster_dedupe.posted (product, dedupe_key, state, meta) "
                           "values ('reflex', %s, 'imported', %s::jsonb) on conflict (product, dedupe_key) do nothing",
                           (f"video:{item_id}", json.dumps({"at": now, "seen_at": now, "receipts": new})))
                print("   copied" if n else "   ALREADY THERE, not changed")


if __name__ == "__main__":
    main("--apply" in sys.argv[1:])
