#!/usr/bin/env python3
"""Daily auto-poster — one post per enabled tier, published + confirmed.

Run once a day (cron / Windows Task Scheduler). For every enabled tier it:
  1. picks the newest *unposted* catalyst from that tier's data sources,
  2. composes the post text + auto-selected imagery (same pipeline as post.py),
  3. publishes to each of the tier's channels SEPARATELY, and
  4. polls Postiz until each post is PUBLISHED / ERROR — never fire-and-forget.

Resilience is the whole point:
  - Channels are dispatched one at a time, so a failing channel (e.g. X with
    depleted API credits) can't take down LinkedIn or crash the run.
  - A channel that ERRORs or gets stuck in QUEUE is appended to
    `data/manual-post-queue.md` with the exact text + image path, so a human
    can post it by hand. The same failure is also visible in the Postiz UI.
  - When X credits are topped up (or workers come back), the next run just
    succeeds — no code change, no toggle.

Preview by default; pass --push to actually publish (mirrors post.py).

Usage:
  bin/daily.py                 # preview all enabled tiers (no publish)
  bin/daily.py --push          # publish (this is the cron entry)
  bin/daily.py --tier arboryx --push
  bin/daily.py --check         # health only: worker pollers + channels, no post
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from _common import REPO_ROOT, build_source, integration_ids_for, load_dotenv, parse_since
from src.lib import card_images, content_cache
from src.lib.channel_dispatch import (
    channel_label, channel_media, channel_parts, cleanup_attach, deep_link_from_text)
from src.lib.config_loader import Tier, known_tiers, load_tier
from src.lib.imagery import auto_media, ripple_image_source
from src.lib import posted_log
from src.lib.posted_log import mark_posted, pending_ids_for, posted_ids_for
from src.lib.postiz_client import PostizClient
from src.lib.composer import card_confidence
from src.lib import ripple
from src.lib.recipes import PostBundle, recipe_graph, recipe_ripple, recipe_single, ripple_min_conf
from src.lib.thread import length_fn_for_channel, max_chars_for_channel, split_for_thread

# Postgres/Temporal live in docker on the same host as this script.
PG_CONTAINER = os.getenv("POSTIZ_PG_CONTAINER", "postiz-postgres")
PG_USER = os.getenv("POSTIZ_PG_USER", "postiz-user")
PG_DB = os.getenv("POSTIZ_PG_DB", "postiz-db-local")
TEMPORAL_CONTAINER = os.getenv("POSTIZ_TEMPORAL_CONTAINER", "temporal-admin-tools")

MANUAL_QUEUE = REPO_ROOT / "data" / "manual-post-queue.md"
POLL_TIMEOUT = int(os.getenv("DAILY_POLL_TIMEOUT", "120"))  # seconds per channel
POLL_INTERVAL = 8
BACKLOG_LIMIT = int(os.getenv("DAILY_BACKLOG_LIMIT", "5000"))  # items the picker scans


# ---------------------------------------------------------------- infra probes

def _psql(sql: str) -> str:
    """Run a query in the Postiz postgres container; return raw stdout ('' on error)."""
    try:
        out = subprocess.check_output(
            ["docker", "exec", PG_CONTAINER, "psql", "-U", PG_USER, "-d", PG_DB,
             "-At", "-F", "\t", "-c", sql],
            text=True, stderr=subprocess.DEVNULL, timeout=20,
        )
        return out.strip()
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError):
        return ""


def workers_alive(taskqueue: str = "linkedin") -> bool:
    """True if the Temporal worker layer is actually polling. Dead pollers are
    the #1 cause of posts silently stuck in QUEUE (orchestrator can show
    'online' while polling nothing — restart postiz to fix)."""
    try:
        out = subprocess.check_output(
            ["docker", "exec", TEMPORAL_CONTAINER, "tctl", "--address",
             "temporal:7233", "taskqueue", "describe", "--taskqueue", taskqueue,
             "--taskqueuetype", "workflow"],
            text=True, stderr=subprocess.DEVNULL, timeout=20,
        )
        return "@" in out  # poller identity rows contain an @host
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError):
        return False


def poll_publish(post_id: str) -> tuple[str, str, str]:
    """Poll Post row until terminal. Returns (state, releaseURL, error).
    state is PUBLISHED | ERROR | QUEUE (QUEUE == still stuck at timeout)."""
    deadline = time.time() + POLL_TIMEOUT
    state, url, err = "QUEUE", "", ""
    while time.time() < deadline:
        row = _psql(
            f"SELECT state, coalesce(\"releaseURL\",''), coalesce(left(error,240),'') "
            f"FROM \"Post\" WHERE id='{post_id}';"
        )
        if row:
            parts = row.split("\t")
            state = parts[0] if parts else "QUEUE"
            url = parts[1] if len(parts) > 1 else ""
            err = parts[2] if len(parts) > 2 else ""
            if state in ("PUBLISHED", "ERROR"):
                return state, url, err
        time.sleep(POLL_INTERVAL)
    return state, url, err


def heal_workers() -> bool:
    """Re-register dead Temporal pollers by restarting postiz. Returns True if
    healthy afterwards. Dead pollers strand posts in QUEUE, and a QUEUE'd post
    that later publishes out of band is how duplicates happen — so it's worth
    fixing BEFORE composing anything."""
    script = REPO_ROOT / "bin" / "heal.sh"
    if not script.exists():
        return False
    try:
        subprocess.run([str(script)], timeout=300, check=False)
    except (subprocess.TimeoutExpired, OSError) as e:  # noqa: BLE001
        print(f"[preflight] heal failed: {e}", file=sys.stderr)
        return False
    return workers_alive()


def reconcile_pending(tier_id: str) -> None:
    """Settle posts left in QUEUE by a previous run.

    A timed-out post is IN FLIGHT, not failed: when the workers come back,
    Temporal publishes that same post with nobody watching. Reconciling first
    means we record it as posted instead of composing the item again — the exact
    bug that duplicated CRY-031126-001 and ROB-031226-005 on LinkedIn."""
    for row in posted_log.all_pending(tier_id):
        sid, pid = row["source_id"], row["post_id"]
        r = _psql("SELECT state, coalesce(\"releaseURL\",'') "
                  f"FROM \"Post\" WHERE id='{pid}';")
        state = (r.split("\t")[0] if r else "")
        url = (r.split("\t")[1] if r and "\t" in r else "")
        if state == "PUBLISHED":
            try:
                ids = json.loads(row.get("integration_ids") or "[]")
            except (json.JSONDecodeError, TypeError):
                ids = []
            mark_posted(source_type=row["source_type"], source_id=sid,
                        tier=tier_id, mode="now", text=row.get("text") or "",
                        integration_ids=ids, postiz_post_id=url,
                        response={"reconciled": True, "channel": row.get("channel")})
            posted_log.clear_pending(tier_id, sid, pid)
            print(f"    [reconciled] {sid} published while we weren't watching "
                  f"→ marked posted ({url or 'no url'})")
        elif state in ("ERROR", ""):
            # Definitive failure, or the row is gone — let it be picked up again.
            posted_log.clear_pending(tier_id, sid, pid)
            print(f"    [reconciled] {sid} {state or 'missing'} → cleared, eligible for retry")
        else:
            print(f"    [reconciled] {sid} still {state} — leaving in flight (not re-posting)")


# ---------------------------------------------------------------- helpers

def _bk(tier_id: str, kind: str) -> str:
    """Bookkeeping key for posted_log/content_cache — the SAME card posts as a
    card and (later, separately) as a graph, and each must be tracked
    independently so posting one doesn't mark the other as done. kind="card"
    (the default, pre-existing behavior) maps to the bare tier id so every
    existing row keeps working unchanged; any other kind gets a distinct
    suffix. See docs/robotics.md."""
    return tier_id if kind == "card" else f"{tier_id}:{kind}"


def _ready(tier: Tier, source_id: str, kind: str) -> bool:
    """Does this item have the image its kind needs? card -> rendered card
    PNG; graph -> rendered entity-subgraph PNG. Fails closed either way."""
    if kind == "ripple":
        # RIPPLE_IMAGE_SOURCE="render": the poster draws the image from the card's chain
        # (the picker already required a usable chain), so no bucket object is needed.
        return True if ripple_image_source(tier) == "render" else card_images.has_mini(tier, source_id)
    return card_images.has_graph(tier, source_id) if kind == "graph" \
        else card_images.has_render(tier, source_id)


def _requires_ready(tier: Tier, kind: str) -> bool:
    return True if kind in ("graph", "ripple") else card_images.requires_render(tier)


def _kind_channel_enabled(tier: Tier, kind: str, label: str) -> bool:
    """Per-kind, per-channel kill switch (docs/robotics.md), e.g.
    GRAPH_POST_X_ENABLED="false" turns X off for kind="graph" ONLY — that
    channel's card-post schedule is untouched, and no live GCP Cloud
    Scheduler job needs to change to flip this. Card kind is never gated
    here (unchanged, pre-existing behavior)."""
    if kind == "card":
        return True
    key = f"{kind.upper()}_POST_{label.upper()}_ENABLED"
    return str(tier.raw.get(key, "true")).strip().lower() != "false"


def _portable_path(p: str) -> Path:
    """A staged media path as seen from THIS process. Staging on the host stores a host-absolute
    path; the scheduler container sees the same folder at /app, so remap `.../data/...` onto REPO_ROOT."""
    path = Path(p)
    if path.exists():
        return path
    s = str(p).replace("\\", "/")
    if "/data/" in s:
        base = (REPO_ROOT / "data").resolve()
        cand = (base / s.split("/data/", 1)[1]).resolve()
        if cand.exists() and cand.is_relative_to(base):     # a ".." suffix must not leave data/
            return cand
    return path


def _ripple_replaces(tier: Tier) -> set[str]:
    """Scheduled kinds that post the ripple (mini-graph) format instead —
    RIPPLE_REPLACES="card,graph" in tier.config. Empty/unset = old behaviour
    for every slot (also the instant rollback)."""
    return {k.strip() for k in str(tier.raw.get("RIPPLE_REPLACES", "") or "").split(",") if k.strip()}


def _run_labels(tier: Tier, channel: str | None) -> list[str]:
    ids = integration_ids_for(tier)
    labs = [channel_label(tier, i) for i in ids]
    return [l for l in labs if not channel or l.lower() == channel.lower()]


def _ripple_cooled(tkey: str, tier: Tier, want_channels: set[str] | None = None) -> set[str]:
    """Companies featured by a ripple post within RIPPLE_COOLDOWN_DAYS (default 21) —
    same rule as the weekly digest, so one company isn't the subject every week.
    PER CHANNEL: a row only cools the channels it actually went out on, so a LinkedIn post about
    a company never stops X from posting that catalyst (and vice versa). Rows with no channel
    info (older records) cool every channel."""
    import json
    try:
        days = int(str(tier.raw.get("RIPPLE_COOLDOWN_DAYS", "21")))
    except ValueError:
        days = 21
    cut = datetime.now(timezone.utc) - timedelta(days=days)
    out: set[str] = set()
    for k in {tkey, _bk(tier.id, "card"), _bk(tier.id, "graph"), _bk(tier.id, "ripple")}:
        for row in posted_log.all_entries(k):
            try:
                when = datetime.fromisoformat(row["posted_at"])
                resp = json.loads(row.get("response") or "{}") or {}
                keys = resp.get("keys") or []
            except (ValueError, TypeError, json.JSONDecodeError):
                continue
            if when < cut:
                continue
            chans = {c.get("channel") for c in (resp.get("channels") or []) if isinstance(c, dict)
                     and c.get("state") in ("PUBLISHED", "QUEUE", "SCHEDULE")}
            if want_channels and chans and not want_channels <= chans:
                continue                      # that post went out elsewhere: it doesn't cool THIS channel
            out.update(keys)
    return out


def _thread_lead_in(text: str, max_chars: int = 50) -> str:
    """First line of the composed text, trimmed — passed as
    split_for_thread()'s continuation_prefix so a thread's 2nd+ part still
    says what it's about if seen out of context (a quote-tweet, a direct
    permalink), instead of reading as an orphaned fragment (the failure mode
    docs/robotics.md warns about — "never post the graph alone"; long
    graph posts already threading via split_for_thread was the path that
    warning didn't anticipate). Works from `text` alone (not the PostBundle),
    so it applies whether the content came fresh or from the staged cache,
    which carries text/parts but not the bundle's `context` dict."""
    first_line = (text or "").strip().split("\n", 1)[0].strip()
    # Trim trailing dash/colon/punctuation left dangling by the hard cut at
    # max_chars (e.g. "...behind ABB —") so it doesn't collide with
    # split_for_thread's own " — " joiner ("ABB — — Net headwind").
    return first_line[:max_chars].rstrip(" -—:;,")


def _x_min_confidence(tier) -> float:
    """X_MIN_CONFIDENCE from tier.config ('' = gate off). X posts cost real
    money and land on a curated channel; LinkedIn takes everything."""
    raw = str(tier.raw.get("X_MIN_CONFIDENCE", "") or "").strip()
    try:
        return float(raw) if raw else 0.0
    except ValueError:
        return 0.0


def pick_unposted(tier: Tier, since, *, oldest: bool = False,
                  ready_only: bool = False,
                  exclude: set[str] | None = None,
                  want_channels: set[str] | None = None,
                  kind: str = "card", track_kind: str | None = None) -> str | None:
    """Newest (default) or oldest unposted item from the tier's PRIMARY source.

    Each tier's DATA_SOURCE_1 is its intended daily feed (arboryx→firestore
    findings, arboryx.robotics→firestore_cards). We deliberately do NOT mix in
    inherited/secondary sources: their ids belong to a different resolver and a
    cross-source id would misfire in recipe_single().

    oldest=True walks the backlog forward from the earliest unposted entry —
    used while per-card images are still being generated oldest-first, so the
    posts stay in step with what already has an image.

    kind ("card" | "graph", see docs/robotics.md) tracks its own posted/
    pending set via _bk() — a card already posted as a card post is still
    eligible for a graph post, and vice versa."""
    from _common import build_source  # local import keeps module load cheap
    if not tier.sources:
        return None
    tkey = _bk(tier.id, track_kind or kind)
    # in-flight (QUEUE'd, not yet terminal) items count as taken — re-posting
    # them is how duplicates happen once the workers recover.
    # Channel-aware 'done': a card is only finished when every channel we'd post
    # it to has PUBLISHED. A card whose X failed but LinkedIn succeeded stays
    # eligible so the missing channel can be filled in later — it used to look
    # done and was stranded forever.
    # failed_map: channels already given up on (no-auto-retry DLQ) — a card
    # whose only wanted channel already REJECTED/ERRORed counts as done too,
    # so the picker doesn't reselect it every fire. See posted_log's `failed`
    # table comment.
    failed_map = posted_log.failed_channels(tkey)
    done: set[str] = set()
    for sid, chans in posted_log.published_channels(tkey).items():
        if chans is None:            # pre-channel-tracking row → treat as handled
            done.add(sid); continue
        got = {ch for ch, st in chans.items() if st == 'PUBLISHED'} | failed_map.get(sid, set())
        if not want_channels or want_channels <= got:
            done.add(sid)
    for sid, chs in failed_map.items():   # cards that only ever failed (no posted row at all)
        if sid not in done and (not want_channels or want_channels <= chs):
            done.add(sid)
    posted = done | pending_ids_for(tkey) | (exclude or set())
    cooled: set[str] = set()
    if kind == "ripple":
        # The new format covers catalysts NOT yet posted in ANY format (card, graph,
        # ripple) — never re-post a catalyst that already went out — and a company
        # that was a ripple subject recently sits out RIPPLE_COOLDOWN_DAYS.
        # CHANNEL-AWARE: a catalyst that went out on LinkedIn must still be postable to X (and vice
        # versa) — it only counts as taken for the channels THIS run wants, as with card posts.
        for k in ("card", "graph", "ripple"):
            ok_ = _bk(tier.id, k)
            if ok_ != tkey:
                for sid_, chans in posted_log.published_channels(ok_).items():
                    if chans is None:                       # pre-channel-tracking row -> handled
                        posted.add(sid_)
                        continue
                    got = {ch for ch, st in chans.items() if st == "PUBLISHED"}
                    if not want_channels or want_channels <= got:
                        posted.add(sid_)
                posted |= pending_ids_for(ok_)
        for sid_, chs in posted_log.failed_channels(_bk(tier.id, "ripple")).items():     # NO_IMAGE parks
            if not want_channels or want_channels <= chs:
                posted.add(sid_)
        cooled = _ripple_cooled(tkey, tier, want_channels)
    # A card tier must never surface an item without the image its kind needs:
    # an `attach` channel would publish it imageless. Not optional for
    # kind="graph" — --ready-only only ADDS to this for kind="card".
    ready_only = ready_only or _requires_ready(tier, kind)
    items: list[dict] = []
    ds = tier.sources[0]
    try:
        src = build_source(ds, tier)
        # High cap so the WHOLE backlog is reachable — the picker takes the
        # newest unposted, so a low cap (was 25) would strand older items once
        # the newest N are all posted (e.g. 200 robotics cards).
        for it in src.list_recent(since=since, limit=BACKLOG_LIMIT):
            sid = str(it.get("id") or it.get("catalyst_id")
                      or it.get("card_id") or it.get("_id") or "")
            if sid and sid not in posted:
                if ready_only and not _ready(tier, sid, kind):
                    continue   # no image yet for this kind — would post imageless
                if kind == "ripple":
                    # robotics v2: only cards that clear the ripple gate (confidence,
                    # >=3 entities, a usable chain), with their company on cooldown.
                    ok, _why = ripple.gate(it, ripple_min_conf(tier), card_conf=card_confidence(it))
                    if not ok:
                        continue
                    ch = ripple.pick_chain(it)
                    if ch["key"] in cooled:
                        continue
                    it["_score"] = ripple.edge_rank(ch["edges"][-1]) + (0.15 if ch["angle"] == "chain" else 0)
                # X-only run: skip cards below the conviction gate. A filter,
                # not a quota — COUNT posts however many pass, maybe zero.
                if want_channels == {"X"}:
                    thr = _x_min_confidence(tier)
                    if thr and card_confidence(it) < thr:
                        continue
                it["_id"] = sid
                it["_when"] = str(it.get("timestamp") or it.get("date")
                                  or it.get("created_at") or "")
                items.append(it)
    except Exception as e:  # noqa: BLE001 — a bad source shouldn't kill the run
        print(f"    [warn] primary source {ds.type} failed: {e}", file=sys.stderr)
        return None
    if not items:
        return None
    # OLDEST_INTERLEAVE_EVERY (docs/robotics.md Part 2 §5): the
    # daily run always drains oldest-first (run-daily.sh hardcodes OLDEST=1),
    # which is correct for completeness but means "Back in <when>:" opens
    # nearly every post while a large backlog drains — the feed reads as
    # permanently behind. Unset (default) = byte-identical to today. Set to
    # N>0: every Nth pick (by how many of this tkey are already fully done)
    # takes the newest-ready item instead of the oldest, so a live item
    # surfaces periodically without abandoning the drain.
    eff_oldest = oldest
    if oldest and done:
        try:
            interleave_n = int(str(tier.raw.get("OLDEST_INTERLEAVE_EVERY", "") or "0"))
        except ValueError:
            interleave_n = 0
        if interleave_n > 0 and len(done) % interleave_n == 0:
            eff_oldest = False
    if kind == "ripple":
        # New catalysts first (last 3 days, best score), then the backlog by score.
        recent_cut = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%d")
        items.sort(key=lambda it: (it["_when"][:10] >= recent_cut, it["_score"]), reverse=True)
        return items[0]["_id"]
    items.sort(key=lambda it: it["_when"], reverse=not eff_oldest)
    return items[0]["_id"]


def queue_manual(tier: Tier, label: str, parts: list[str], media: list[Path], reason: str) -> None:
    MANUAL_QUEUE.parent.mkdir(exist_ok=True)
    new_file = not MANUAL_QUEUE.exists()
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    body = "\n\n".join(parts)
    img = str(media[0]) if media else "(none)"
    with MANUAL_QUEUE.open("a", encoding="utf-8") as f:
        if new_file:
            f.write("# Manual post queue\n\n"
                    "Posts the daily job could not publish automatically. "
                    "Post each by hand, then delete its block.\n\n---\n\n")
        f.write(f"## {stamp} — {tier.id} — {label}\n\n"
                f"**Reason:** {reason}\n\n"
                f"**Image:** `{img}`\n\n"
                f"**Text:**\n\n```\n{body}\n```\n\n---\n\n")
    print(f"    [manual] appended to {MANUAL_QUEUE.relative_to(REPO_ROOT)}")


# Per-channel imagery helpers live in src/lib/channel_dispatch (shared with
# bin/post.py): deep_link_from_text, attach_media, channel_media.


# ---------------------------------------------------------------- per-tier run



def _parse_duration(s: str) -> int:
    """'90' | '30m' | '2h' | '1d' -> seconds. Raises SystemExit on garbage."""
    s = str(s).strip().lower()
    m = re.fullmatch(r"(\d+)([smhd]?)", s)
    if not m:
        raise SystemExit(f"can't read duration {s!r} (try 45m, 2h, 3600)")
    n = int(m.group(1))
    return n * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]


def _hms(secs: int) -> str:
    """Compact remaining-time label: 2h5m / 45m / 30s."""
    h, m, s = secs // 3600, (secs % 3600) // 60, secs % 60
    return f"{h}h{m}m" if h else (f"{m}m" if m else f"{s}s")


def run_tier_watch(tier_id: str, *, watch_secs: int, poll: int, count: int,
                   delay: int, **kw) -> list[dict]:
    """Keep posting for a window, waiting for new ready cards to appear.

    Ad-hoc drain tool, NOT the scheduler: run it while the KG renders a batch of
    card PNGs and it publishes each one as it becomes postable, then idles until
    the next appears.

    `count` is a hard ceiling on posts for the whole window — X bills per post,
    so an unattended loop must not be unbounded. Stops early on throttling or a
    worker stall, exactly like a batch."""
    deadline = time.time() + watch_secs
    out: list[dict] = []
    skip: set[str] = set()   # cards that failed this session — don't spin on them
    n = 0
    while time.time() < deadline:
        left = int(deadline - time.time())
        if n >= count:
            print(f"[{tier_id}] watch: post cap {count} reached — stopping")
            break
        r = run_tier(tier_id, exclude=skip, **kw)
        out.append(r)
        st, sid = r.get("status"), r.get("source_id") or ""
        if st == "throttled":
            print(f"[{tier_id}] watch: STOPPING — Postiz API cap hit "
                  f"(raise API_LIMIT). {n} posted.")
            break
        if st in ("stuck", "error"):
            print(f"[{tier_id}] watch: STOPPING — {st}. {n} posted.")
            break
        if st == "posted":
            n += 1
            wait = min(delay, max(0, int(deadline - time.time())))
            if n < count and wait:
                print(f"[{tier_id}] watch: {n}/{count} posted, {left//60}m left "
                      f"— pausing {wait}s")
                time.sleep(wait)
            continue
        if st == "failed" and sid:
            skip.add(sid)          # move past a card that won't publish
            continue
        # nothing-new: idle until a fresh card (or PNG) shows up
        wait = min(poll, max(0, int(deadline - time.time())))
        if not wait:
            break
        print(f"[{tier_id}] watch: nothing ready — checking again in {wait}s "
              f"({_hms(left)} left, {n}/{count} posted)")
        time.sleep(wait)
    else:
        print(f"[{tier_id}] watch: window ended. {n} posted.")
    return out


def run_tier_batch(tier_id: str, *, count: int, delay: int, **kw) -> list[dict]:
    """Post up to `count` items for a tier, pausing `delay`s between successful
    cards so we don't hammer the platform APIs (X rate-limits hard).

    Stops early on: nothing left to post, a load error, or a card that stuck in
    QUEUE — a stall means the workers are down, and piling more posts onto a dead
    queue just creates a backlog of in-flight items to reconcile later."""
    out: list[dict] = []
    seen: set[str] = set()   # advance within the run (preview records nothing)
    for n in range(1, max(1, count) + 1):
        if count > 1:
            print(f"\n--- [{tier_id}] card {n}/{count} ---")
        r = run_tier(tier_id, exclude=seen, **kw)
        out.append(r)
        if r.get('source_id'):
            seen.add(r['source_id'])
        status = r.get("status")
        if status in ("nothing-new", "error", "skipped"):
            if count > 1 and status == "nothing-new":
                print(f"[{tier_id}] backlog exhausted after {n - 1} post(s)")
            break
        if status == "throttled":
            print(f"[{tier_id}] STOPPING batch — Postiz API hourly cap reached "
                  f"(limit resets on a rolling 1h window; raise API_LIMIT in .env "
                  f"to lift it). {n - 1} card(s) posted.")
            break
        if status == "stuck":
            print(f"[{tier_id}] STOPPING batch — card {n} stuck in QUEUE "
                  f"(workers down; remaining cards left for the next run)")
            break
        if status == "preview":
            continue          # nothing published, no need to pace
        if n < count and delay > 0 and status == "posted":
            print(f"[{tier_id}] pausing {delay}s before the next card…")
            time.sleep(delay)
    return out


def run_tier(tier_id: str, *, push: bool, since, regenerate: bool = False,
             oldest: bool = False, channel: str | None = None,
             ready_only: bool = False,
             exclude: set[str] | None = None, kind: str = "card") -> dict:
    """Process ONE item for a tier. Returns a small summary dict. Never raises.

    kind ("card" | "graph", docs/robotics.md): "graph" composes and posts
    the standalone entity-dependency-map post (recipe_graph + the graph PNG)
    instead of the usual card post — tracked independently in posted_log/
    content_cache via _bk() so the two never step on each other. Meant to run
    on its OWN schedule (a separate cron entry with --kind graph), not mixed
    into the same invocation as the card run."""
    result = {"tier": tier_id, "status": "skipped", "channels": [], "source_id": "", "kind": kind}
    try:
        tier = load_tier(tier_id)
    except Exception as e:  # noqa: BLE001
        print(f"[{tier_id}] load failed: {e}", file=sys.stderr)
        result["status"] = "error"
        return result

    # RIPPLE_REPLACES (tier.config): the existing card/graph schedule slots post the
    # ripple format instead — bookkeeping stays under the slot's own key (track_kind)
    # so the DLQ/pending/content-cache semantics are unchanged. Falls back to the old
    # format if the ripple switch is off for a channel (= instant rollback).
    track_kind = kind
    if kind in _ripple_replaces(tier):
        labs = _run_labels(tier, channel)
        if labs and all(_kind_channel_enabled(tier, "ripple", l) for l in labs):
            kind = "ripple"
            result["kind"] = "ripple"
    tkey = _bk(tier.id, track_kind)
    if push:
        reconcile_pending(tkey)   # settle in-flight posts BEFORE picking

    iids = integration_ids_for(tier)
    if channel:  # restrict to one channel (e.g. --channel linkedin)
        iids = [i for i in iids if channel_label(tier, i).lower() == channel.lower()]
        if not iids:
            print(f"[{tier_id}] no channel matching '{channel}' — skip")
            result["status"] = "nothing-new"
            return result
    if not iids:
        print(f"[{tier_id}] disabled (no channels) — skip")
        return result

    iids = [i for i in iids if _kind_channel_enabled(tier, kind, channel_label(tier, i))]
    if not iids:
        print(f"[{tier_id}] {kind} disabled for every channel (GRAPH_POST_*_ENABLED) — skip")
        result["status"] = "nothing-new"
        return result

    want = {channel_label(tier, i) for i in iids}
    source_id = pick_unposted(tier, since, oldest=oldest, ready_only=ready_only,
                              exclude=exclude, want_channels=want, kind=kind, track_kind=track_kind)
    if not source_id:
        # Distinguish 'backlog empty' from 'every card filtered out because the
        # renders are unreachable' — otherwise a broken KG mount looks identical
        # to having nothing to post, and the daily job goes quiet for days.
        if _requires_ready(tier, kind) and not card_images.renders_available(tier):
            print(f"[{tier_id}] NOTHING POSTABLE — {kind} renders unreachable: "
                  f"{card_images.explain_missing(tier, '<any>')}", file=sys.stderr)
        print(f"[{tier_id}] nothing new since window — skip")
        result["status"] = "nothing-new"
        return result

    result["source_id"] = source_id

    # Belt-and-braces: refuse to compose a post with no image for its kind,
    # however the id was chosen. Composition is skipped entirely, not just
    # the image.
    if _requires_ready(tier, kind) and not _ready(tier, source_id, kind):
        print(f"[{tier_id}] {source_id} SKIPPED — {kind} image required but absent "
              f"({card_images.explain_missing(tier, source_id)})")
        result["status"] = "nothing-new"
        return result

    # Reuse staged content if we've already generated this post (preview or a
    # prior run) — so the push publishes exactly what was previewed and never
    # silently re-composes different text. --regenerate forces a fresh compose.
    cached = None if regenerate else content_cache.load(tkey, source_id)
    # The slot's cache key is shared by the card/graph and ripple formats (RIPPLE_REPLACES):
    # never replay text staged in the other format (a failed run, or a rollback).
    if cached and (cached.get("source_type") == "ripple") != (kind == "ripple"):
        cached = None
    if cached:
        source_type = cached.get("source_type", "")
        text = cached["text"]
        parts = cached["parts"]
        media_paths = [_portable_path(p) for p in cached["media_paths"]]
        staged = True
    else:
        try:
            bundle = (recipe_graph(tier, source_id) if kind == "graph"
                      else recipe_ripple(tier, source_id) if kind == "ripple"
                      else recipe_single(tier, source_id))
        except Exception as e:  # noqa: BLE001
            print(f"[{tier_id}] compose failed for {source_id}: {e}", file=sys.stderr)
            result["status"] = "error"
            return result
        source_type = bundle.source_type
        text = bundle.text
        parts = bundle.parts if bundle.parts else split_for_thread(bundle.text)
        media_paths = auto_media(tier, bundle, "single", kind=kind)
        if kind == "ripple" and not media_paths:
            # A ripple post IS its picture: no image -> skip this catalyst (and, on a real run,
            # park it in the failure log so the slot does not pick the same card every fire).
            if bundle.context.get("_render_error"):
                # The renderer CRASHED (missing PIL/fonts, a bug): a system fault, not a bad card —
                # don't burn the catalyst into the failure log; skip loudly and let the next fire retry.
                print(f"[{tier_id}] {source_id} SKIPPED — ripple renderer crashed: "
                      f"{bundle.context['_render_error']} (not parked; fix the renderer)", file=sys.stderr)
            else:
                # The card is simply undrawable: park it under the RIPPLE key (not the slot's), so a
                # rollback to the old format never inherits it; the ripple picker skips these.
                print(f"[{tier_id}] {source_id} SKIPPED — ripple image could not be produced", file=sys.stderr)
                if push:
                    for i in iids:
                        posted_log.mark_failed(_bk(tier.id, "ripple"), source_id, channel_label(tier, i),
                                               "NO_IMAGE: ripple image could not be produced")
            result["status"] = "failed"
            return result
        content_cache.save(tkey, source_id, source_type=source_type, text=text,
                           parts=parts, media_paths=[str(m) for m in media_paths])
        staged = False

    print(f"[{tier_id}] {source_id} → {len(iids)} channel(s)"
          f"{'  [reusing staged content]' if staged else ''}")

    if not push:
        # Render the EXACT per-channel text (@handles/$cashtags differ per
        # channel) so preview == publish.
        result["status"] = "preview"
        entities_cache = None
        for i in iids:
            lbl = channel_label(tier, i)
            pol = tier.imagery_policy.get(lbl.lower(), "legacy")
            note = (f" → attaches the {kind} image" if pol == "attach"
                    else " → no media; platform renders the link card" if pol == "link_card"
                    else f" → {media_paths[0] if media_paths else 'no media'}")
            ch_base_parts = split_for_thread(text, max_chars=max_chars_for_channel(lbl), length_fn=length_fn_for_channel(lbl),
                                             continuation_prefix=_thread_lead_in(text))
            ch_parts, entities_cache = channel_parts(
                tier, lbl, source_type=source_type, source_id=source_id,
                parts=ch_base_parts, entities_cache=entities_cache)
            print(f"  --- [{lbl}]  imagery: {pol}{note} ---")
            for line in "\n\n".join(ch_parts).splitlines():
                print(f"  {line}")
            result["channels"].append({"channel": lbl, "state": "preview", "imagery": pol})
        return result

    print("  " + "\n  ".join(parts[0].splitlines()))
    print(f"  [media] {media_paths[0] if media_paths else 'none'}")

    # Upload media once; reuse the ids across channels.
    client = PostizClient(api_key=os.environ.get("POSTIZ_API_KEY"))
    media: list[dict] = []
    for m in media_paths:
        if not m.exists():
            print(f"    [warn] media missing: {m}", file=sys.stderr)
            continue
        try:
            up = client.upload(m)
            if up.get("id") and up.get("path"):
                media.append({"id": up["id"], "path": up["path"]})
        except Exception as e:  # noqa: BLE001
            print(f"    [warn] upload failed ({m}): {e}", file=sys.stderr)

    if kind == "ripple" and not media:
        # A ripple post IS its picture. Never publish it imageless (a staged image whose path the
        # container could not read once did). Drop the staged copy so the next fire re-composes
        # (and re-renders) fresh instead of replaying the same broken staging.
        print(f"[{tier_id}] {source_id} NOT POSTED — ripple image missing/unuploadable; staged copy dropped, "
              f"will re-compose next fire", file=sys.stderr)
        content_cache.delete(tkey, source_id)
        result["status"] = "failed"
        return result

    any_published = any_stuck = any_throttled = False
    # channels this card already got — a retry must not double-post them
    already_done = posted_log.published_channels_for(tkey, source_id)
    # channels already given up on (no-auto-retry DLQ) — a provider-side
    # rejection (e.g. depleted X credits) won't be fixed by trying again.
    already_failed = posted_log.failed_channels_for(tkey, source_id)
    # Manual both-channels run: the picker only gates X-ONLY selection, so a
    # below-gate card picked for LinkedIn must still skip the X channel here.
    # Scheduled fires are per-channel and never reach this.
    x_gate_skip = False
    thr = _x_min_confidence(tier)
    if thr and not channel and "X" in {channel_label(tier, i) for i in iids}:
        try:
            from _common import build_source
            card = build_source(tier.sources[0], tier).get(source_id)
            conf = card_confidence(card)
            if conf < thr:
                x_gate_skip = True
                print(f"    [X] below conviction gate ({conf:.2f} < {thr}) — "
                      f"LinkedIn only for this card")
        except Exception:  # noqa: BLE001 — can't score -> don't block the post
            pass
    if already_done:
        print(f"    [retry] already published: {', '.join(sorted(already_done))}")
    if already_failed:
        print(f"    [dlq] not retrying (already failed): {', '.join(sorted(already_failed))}")
    attach_cache = None  # memoized attach media, reused across 'attach' channels
    entities_cache = None  # memoized entity list for per-channel @handles
    for iid in iids:
        label = channel_label(tier, iid)
        # Per-channel imagery policy (robotics.md). Absent →
        # legacy: use whatever the single-decision ladder already produced.
        ch_media, attach_cache = channel_media(
            client, tier, label, source_type=source_type, source_id=source_id,
            parts=parts, text=text, base_media=media, attach_cache=attach_cache,
            kind=kind)
        # Per-channel @handles (Figure → @figure on LinkedIn, @Figure_robots on X),
        # and a per-channel thread split — X's 280-char cap needs one, LinkedIn's
        # ~3000-char cap doesn't, so applying the shared `parts` (X-sized) to
        # every channel used to turn a >280-char post into two LinkedIn posts.
        ch_base_parts = split_for_thread(text, max_chars=max_chars_for_channel(label), length_fn=length_fn_for_channel(label),
                                         continuation_prefix=_thread_lead_in(text))
        ch_parts, entities_cache = channel_parts(
            tier, label, source_type=source_type, source_id=source_id,
            parts=ch_base_parts, entities_cache=entities_cache)
        policy = tier.imagery_policy.get(label.lower(), "legacy")
        needs_image = kind == "ripple" or (policy == "attach" and card_images.on_demand(tier))
        if needs_image and not ch_media and label not in already_done and label not in already_failed:
            # The base-media check above looks at the single-decision list; the CHANNEL's list (attach
            # policy re-resolves the image) is what actually gets posted. A ripple post is its picture.
            # (Not for a channel already published/given up on: NO_IMAGE would overwrite its recorded state.)
            print(f"    [{label}] NOT POSTED — no image for this channel (fetch retried; will try again next fire)", file=sys.stderr)
            result["channels"].append({"channel": label, "state": "NO_IMAGE"})
            continue
        if policy == "attach" and not ch_media:
            print(f"    [{label}] no attach image — degrading to link_card")
        if label == "X" and x_gate_skip:
            result["channels"].append({"channel": label, "state": "GATED"})
            continue
        if label in already_done:
            print(f"    [{label}] already published for this card — skipping")
            result["channels"].append({"channel": label, "state": "PUBLISHED",
                                       "url": "(previously)"})
            any_published = True
            continue
        if label in already_failed:
            # No-auto-retry DLQ (matches the simmer/matrix poster fix): this
            # channel already REJECTED/ERRORed for this card and was logged
            # once — don't attempt it again on every subsequent fire. Manual
            # recovery: `bin/post.py --recipe single --source-id <id> --push
            # --force` once the underlying issue (e.g. X credits) is fixed.
            print(f"    [{label}] already failed for this card — not retrying (DLQ)")
            result["channels"].append({"channel": label, "state": "SKIPPED_FAILED"})
            continue
        print(f"    [{label}] imagery: {policy} → {len(ch_media)} media")
        pol_note = f" [imagery: {policy}]"
        try:
            res = client.create_post(parts=ch_parts, integration_ids=[iid],
                                     mode="now", media=ch_media or None)
            post_id = res[0]["postId"] if isinstance(res, list) and res else ""
        except Exception as e:  # noqa: BLE001 — isolate one channel's failure
            print(f"    [{label}] push failed: {e}")
            throttled = "429" in str(e) or "Too Many Requests" in str(e) or "Throttler" in str(e)
            if throttled:
                any_throttled = True   # Postiz's own API cap; every later card will fail too
            queue_manual(tier, label, ch_parts, media_paths, f"Postiz rejected the post: {e}{pol_note}")
            # A 429 is OUR batch hitting Postiz's rate cap, not a problem with
            # this specific card — it deserves a retry next fire. Anything
            # else (a provider-side rejection) doesn't get fixed by retrying.
            if not throttled:
                posted_log.mark_failed(tkey, source_id, label, f"REJECTED: {e}")
            result["channels"].append({"channel": label, "state": "REJECTED"})
            continue

        state, url, err = poll_publish(post_id)
        if state == "PUBLISHED":
            any_published = True
            print(f"    [{label}] PUBLISHED → {url}")
        elif state == "ERROR":
            print(f"    [{label}] ERROR: {err or 'unknown'}")
            queue_manual(tier, label, ch_parts, media_paths,
                         f"Publish failed: {err or 'unknown'} — see Postiz UI; "
                         f"for X this is usually depleted API credits. Won't "
                         f"auto-retry this channel for this card.{pol_note}")
            posted_log.mark_failed(tkey, source_id, label, f"ERROR: {err or 'unknown'}")
        else:  # QUEUE at timeout — workers likely down
            any_stuck = True
            print(f"    [{label}] STUCK in QUEUE after {POLL_TIMEOUT}s "
                  f"— worker pollers may be down (restart postiz).")
            # In flight, NOT failed: once the workers recover Temporal publishes
            # this very post. Remember it so the next run reconciles instead of
            # composing a duplicate.
            if post_id:
                posted_log.add_pending(
                    tier=tkey, source_id=source_id, source_type=source_type,
                    post_id=post_id, channel=label, text=text, integration_ids=iids)
            queue_manual(tier, label, ch_parts, media_paths,
                         "Stuck in QUEUE — Temporal workers likely down. "
                         f"Run `docker compose restart postiz`, then retry in the Postiz UI.{pol_note}")
        result["channels"].append({"channel": label, "state": state, "url": url})

    if any_published:  # posted → drop the one-shot image + the staged content JSON
        cleanup_attach(attach_cache)
        content_cache.delete(tkey, source_id)

    # Mark handled ONLY if something actually reached a platform. Anything else
    # (all channels stuck, throttled, or rejected before Postiz accepted them)
    # means the card was never published, so it must stay in the backlog.
    #
    # This used to read `any_published or not any_stuck`, which marked a card
    # posted when every channel was REJECTED — a 429 batch silently consumed 9
    # cards that never went anywhere and could never be retried.
    if any_published:
        resp = {"channels": result["channels"]}
        if kind == "ripple":     # the company in focus -> 21-day cooldown (read by _ripple_cooled)
            try:
                resp["keys"] = [ripple.pick_chain(build_source(tier.sources[0], tier).get(source_id))["key"]]
            except Exception:  # noqa: BLE001 — never lose the posted record over the cooldown key
                pass
        mark_posted(source_type=source_type, source_id=source_id,
                    tier=tkey, mode="now", text=text,
                    integration_ids=iids,
                    postiz_post_id=",".join(c.get("url", "") for c in result["channels"]),
                    response=resp)
        result["status"] = "posted"
    elif any_throttled:
        print(f"    [{tier_id}] left UNPOSTED — Postiz API rate limit hit "
              f"(nothing published).")
        result["status"] = "throttled"
    elif any_stuck:
        print(f"    [{tier_id}] left UNPOSTED for retry (all channels stuck).")
        result["status"] = "stuck"
    else:
        print(f"    [{tier_id}] left UNPOSTED for retry (no channel published).")
        result["status"] = "failed"
    return result


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--tier", help="run just one tier id (default: all enabled)")
    p.add_argument("--push", action="store_true", help="actually publish (default: preview)")
    p.add_argument("--since", default="3650d",
                   help="how far back to look for items (default ~all; the "
                        "posted-log prevents repeats, so backlogs drip one/day)")
    p.add_argument("--regenerate", action="store_true",
                   help="re-compose text/imagery even if staged content exists")
    p.add_argument("--oldest", action="store_true",
                   help="pick the OLDEST unposted item instead of the newest "
                        "(walk the backlog forward, e.g. while card images catch up)")
    p.add_argument("--channel", help="publish to ONE channel only (e.g. linkedin, x)")
    p.add_argument("--count", type=int, default=1,
                   help="post up to N items per tier this run (default 1). "
                        "Use to drain a backlog in one go.")
    p.add_argument("--delay", type=_parse_duration, default=90, metavar="DURATION",
                   help="pause between successful cards when --count > 1 "
                        "(90, 60m, 2h; bare number = seconds; default 90) — "
                        "keeps platform APIs happy and spreads posts across the day")
    p.add_argument("--ready-only", action="store_true",
                   help="skip cards whose KG card PNG isn't rendered yet "
                        "(otherwise an attach channel posts with no image)")
    p.add_argument("--watch", metavar="DURATION",
                   help="keep polling for newly-postable cards for this long "
                        "(45m, 2h, 3600). Requires --push and an explicit "
                        "--count as a spend ceiling.")
    p.add_argument("--poll", default="5m", metavar="DURATION",
                   help="how often to re-check for new cards while idle in "
                        "--watch (default 5m)")
    p.add_argument("--no-heal", action="store_true",
                   help="skip the pre-flight worker check/heal before publishing")
    p.add_argument("--check", action="store_true",
                   help="health check only (worker pollers + channels), no posting")
    p.add_argument("--kind", choices=["card", "graph", "ripple"], default="card",
                   help="'card' (default): the usual catalyst-card post. "
                        "'graph': the standalone entity-dependency-map post "
                        "(docs/robotics.md) — a separate post, own image, "
                        "own posted-log/content-cache tracking. Run this as a "
                        "SECOND cron entry on its own schedule, never mixed "
                        "into the same invocation as --kind card.")
    args = p.parse_args()

    load_dotenv()

    if args.check:
        alive = workers_alive()
        print(f"Temporal workers polling: {'YES' if alive else 'NO — run: docker compose restart postiz'}")
        for tid in ([args.tier] if args.tier else known_tiers()):
            try:
                t = load_tier(tid)
                iids = integration_ids_for(t)
                labels = [channel_label(t, i) for i in iids] or ["(disabled)"]
                print(f"  {tid:<20} → {', '.join(labels)}")
            except Exception as e:  # noqa: BLE001
                print(f"  {tid:<20} → error: {e}")
        return 0 if alive else 1

    # A posting/preview/regenerate run ALWAYS targets exactly one named tier —
    # never "all". Bare `make post` used to sweep every tier; that's rejected now
    # (a mis-set default publishing to live accounts is not a failure mode worth
    # keeping). The scheduler passes TIER= per channels.conf row; humans pass it
    # too. `--check` is the tier-less "show me everything" path. Checked before
    # the Temporal pre-flight so it fails fast.
    if not args.tier:
        raise SystemExit(
            "refusing: no tier selected. Pass TIER=<id> — e.g.\n"
            "  make post TIER=arboryx.robotics\n"
            "  make post-preview TIER=arboryx\n"
            f"Known tiers: {', '.join(known_tiers())}\n"
            "(`make check` lists every tier and its channels without composing.)")

    # Pre-flight: dead pollers strand posts in QUEUE, and a QUEUE'd post that
    # publishes later out of band is how duplicates happen. Fix it BEFORE
    # composing rather than discovering it at the 120s poll timeout.
    if args.push and not args.no_heal:
        if workers_alive():
            print('[preflight] Temporal workers polling: YES')
        else:
            print('[preflight] Temporal workers NOT polling — healing before posting...')
            print('[preflight] workers healthy' if heal_workers()
                  else '[preflight] heal did NOT restore pollers — posts may stick in QUEUE')

    since = parse_since(args.since)
    if args.push and not workers_alive():
        print("WARNING: Temporal workers are not polling — posts will queue and not "
              "publish. Run `docker compose restart postiz` first.", file=sys.stderr)

    tiers = [args.tier]
    if args.watch:
        if not args.push:
            raise SystemExit("--watch needs --push (preview would re-show the same card forever)")
        if args.count <= 1:
            raise SystemExit("--watch needs an explicit --count as a spend ceiling "
                             "(X bills per post), e.g. --count 20")
        watch_secs, poll_secs = _parse_duration(args.watch), _parse_duration(args.poll)
        summaries = []
        for t in tiers:
            summaries.extend(run_tier_watch(
                t, watch_secs=watch_secs, poll=poll_secs, count=args.count,
                delay=args.delay, push=args.push, since=since,
                regenerate=args.regenerate, oldest=args.oldest,
                channel=args.channel, ready_only=args.ready_only, kind=args.kind))
    else:
        summaries = []
        for t in tiers:
            summaries.extend(run_tier_batch(
                t, count=args.count, delay=args.delay, push=args.push, since=since,
                regenerate=args.regenerate, oldest=args.oldest,
                channel=args.channel, ready_only=args.ready_only, kind=args.kind))

    print("\n==== summary ====")
    for s in summaries:
        chans = ", ".join(
            f"{c['channel']}:{c['state']}" for c in s["channels"]
        ) if s["channels"] else "-"
        print(f"  {s['tier']:<20} [{s.get('kind', 'card')}] {s['status']:<12} {chans}")
    # Non-zero exit if anything needs a human (stuck) so cron logs flag it.
    return 1 if any(s["status"] == "stuck" for s in summaries) else 0


if __name__ == "__main__":
    sys.exit(main())
