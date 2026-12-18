#!/usr/bin/env python3
"""Reflex (Facades) publisher — picks up a finished Reflex post and publishes it.

Forked from bin/matrix_poster.py's shell (dedupe, push/pull/event modes,
always-ack), minus everything that composes or renders: Reflex
(facades-news-reactor) already made the image, caption and hashtags. This
process never rewords the text or redraws the image — it reads the row, picks
the right text field per channel, attaches the PNG, posts, and flips `posted`.

Trigger: Reflex's own topic facades.reflex-signal-posts (project
marketresearch-agents). Our subscription: facades.reflex-signal-posts.postiz
(push -> Cloud Run reflex-poster), plus a -local PULL sub for local runs.

Event shape (Pub/Sub message attributes, body is empty):
    product   "reflex"
    event     "post_created"            (the only event today)
    event_id  "RFX-POST-<post_id>"      (deterministic -> our dedupe key)
    post_id   "5"                       (PK in public.best_signal_posts)
    table, symbol, direction, move_bps, minutes_to_peak, armed_at,
    created_at, news_id, episode_id, provider

The post lives in news-reactor's Supabase (NOT EdgeLane's) — see
src/lib/sources/reflex_posts.py. Reflex writes no text (caption/caption_text
are empty since 2026-10-01): post_text() words every post from the row's
graded numbers (docs/reflex_integration.md, "2026-12-18"), then tags.
Tags are only ever trimmed from the END, and #Reflex #FacadesReflex are kept.

Modes:
    --serve            HTTP server for Pub/Sub PUSH delivery  (Cloud Run default)
    --pull [--max N]   pull-drain the subscription once       (local / catch-up)
    --event '<json>'   process one inline event, e.g. '{"post_id":5}'

Safety: --mode defaults to `draft` (lands unpublished in Postiz, and the row is
left posted=false so the real publish still happens). --mode now publishes and
marks the row posted. --dry-run reads the row read-only, writes the PNG + the
per-channel text locally, and never calls Postiz or writes the DB.
"""
from __future__ import annotations

import argparse
import base64
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from bin._common import integration_ids_for, load_dotenv  # noqa: E402
from src.lib.poster_dedupe import DedupeStore  # noqa: E402
from src.lib.channel_dispatch import channel_label  # noqa: E402
from src.lib.config_loader import load_tier  # noqa: E402
from src.lib.funnel import tag_links  # noqa: E402
from src.lib.postiz_client import PostizClient  # noqa: E402
from src.lib.sources.reflex_posts import ReflexPostsDB  # noqa: E402
from src.lib.thread import max_chars_for_channel  # noqa: E402
from src.lib import posted_log  # noqa: E402

TIER_ID = "reflex"
BRAND_TAGS = ("#reflex", "#facadesreflex")      # never trimmed (case-insensitive)
MEDIA_DIR = REPO_ROOT / "data" / "imagery_cache" / "reflex"
ET = ZoneInfo("America/New_York")


def _log(event: str, **kw) -> None:
    print(json.dumps({"ts": datetime.now(timezone.utc).isoformat(),
                      "event": event, **kw}, default=str), flush=True)


def _as_obj(resp):
    """Postiz endpoints return either a dict or a single-element list."""
    if isinstance(resp, list):
        return resp[0] if resp and isinstance(resp[0], dict) else {}
    return resp if isinstance(resp, dict) else {}


def _int_knob(tier, key: str) -> int:
    try:
        return int(float(tier.raw.get(key) or 0))
    except ValueError:
        return 0


# --------------------------------------------------------------------- dedupe
class Dedupe:
    """Idempotency guard keyed on event_id (RFX-POST-<id>), backed by the shared
    Supabase store (src/lib/poster_dedupe.py), local JSON in dev. The DB's own
    `posted` flag + row lock is the second guard; this one also covers a post
    that went out but whose `posted` write failed. Also keeps the per-ET-period
    post counters and the last-post time (drought rule)."""

    def __init__(self, tier=None):
        self.store = DedupeStore("reflex")

    def seen(self, k: str) -> bool:
        return self.store.seen(k)

    def mark(self, k: str, meta: dict) -> None:
        self.store.mark(k, meta)

    # ---- published-post counters (REFLEX_MAX_POSTS_PER_DAY / _WEEK) -------
    # Keys are ET calendar periods: "day:2026-09-30", "week:2026-W40" (ISO
    # week, Mon-Sun). Only signal posts count — the weekly recap doesn't.
    @staticmethod
    def periods() -> dict[str, str]:
        now = datetime.now(ET)
        y, w, _ = now.isocalendar()
        return {"day": f"day:{now:%Y-%m-%d}", "week": f"week:{y}-W{w:02d}"}

    def count(self, key: str) -> int:
        return self.store.count(key)

    def last_post_at(self) -> datetime | None:
        """When the last signal post was published (drought rule)."""
        return self.store.marker("last_post")

    def bump(self) -> None:
        self.store.incr(list(self.periods().values()))
        self.store.set_marker("last_post", datetime.now(timezone.utc))


# ------------------------------------------------------------------- event I/O
def normalize_event(raw: dict) -> dict:
    """Accept either a bare event dict or a Pub/Sub PUSH envelope
    {message:{data:<b64 json>, attributes:{...}}}."""
    msg = raw.get("message") if isinstance(raw, dict) else None
    if isinstance(msg, dict):
        attrs = dict(msg.get("attributes") or {})
        body = {}
        if msg.get("data"):
            try:
                body = json.loads(base64.b64decode(msg["data"]).decode("utf-8"))
            except Exception:  # noqa: BLE001
                body = {}
        merged = {**body, **attrs}          # attributes win (they're the routing keys)
        merged.setdefault("message_id", msg.get("messageId") or msg.get("message_id"))
        return merged
    return dict(raw)


def _post_id(evt: dict) -> int | None:
    for v in (evt.get("post_id"), str(evt.get("event_id") or "").rpartition("RFX-POST-")[2]):
        try:
            return int(str(v).strip())
        except (TypeError, ValueError):
            continue
    return None


# --------------------------------------------------------------- composition
# X's weighted length (twitter-text v3): these code-point ranges weigh 1, all
# else (CJK, emoji, …) weighs 2. Reflex already fits `caption` this way — we
# only re-check it so a trimmed/fallback rebuild can't go over.
_X_LIGHT = ((0, 4351), (8192, 8205), (8208, 8223), (8242, 8247))


def x_len(s: str) -> int:
    return sum(1 if any(a <= ord(ch) <= b for a, b in _X_LIGHT) else 2 for ch in s)


def _is_brand(tag: str) -> bool:
    return tag.lower() in BRAND_TAGS


def trim_tags(tags: list[str], *, max_tags: int = 0, fits=None) -> list[str]:
    """Drop tags from the END (never a brand tag) until len <= max_tags (if set)
    and fits(tags) is true (if given)."""
    out = list(tags)

    def ok(t):
        return (not max_tags or len(t) <= max_tags) and (fits is None or fits(t))

    while not ok(out):
        idx = next((i for i in range(len(out) - 1, -1, -1) if not _is_brand(out[i])), None)
        if idx is None:
            break
        out.pop(idx)
    return out


def _base_text(row: dict) -> str:
    text = (row.get("caption_text") or "").strip()
    if text:
        return text
    # Older rows (pre caption_text): strip the trailing hashtag run off caption.
    return re.sub(r"(\s+#\w+)+\s*$", "", (row.get("caption") or "").strip())


def _truncate(text: str, budget: int, measure) -> str:
    if measure(text) <= budget:
        return text
    while text and measure(text + "…") > budget:
        text = text[:-1]
    return text.rstrip() + "…"


def _ts(v) -> datetime | None:
    if isinstance(v, datetime):
        return v
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")) if v else None
    except ValueError:
        return None


def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _whole(x: float) -> int:
    """Round half away from zero (27.5 -> 28, never banker's 28/26)."""
    n = int(math.floor(abs(x) + 0.5))
    return -n if x < 0 else n


def _premium(row: dict) -> dict:
    p = row.get("premium")
    return p if isinstance(p, dict) else {}


def _bearish(row: dict) -> bool:
    return str(row.get("direction") or "").lower().startswith("bear")


def _symbol(row: dict) -> str:
    """The ticker that was ordered (SPY, QQQ, SMH, XLE, …) — not always SPY."""
    return re.sub(r"[^A-Z0-9.]", "", str(row.get("symbol") or "").upper())[:10] or "SPY"


def _cashtag(sym: str) -> str:
    return f"${sym}" if re.fullmatch(r"[A-Z]{1,6}", sym) else sym


def _side(row: dict) -> str:
    """"puts" / "calls" from premium.type, else from the called direction."""
    kind = str(_premium(row).get("type") or "").lower()
    if kind in ("put", "call"):
        return kind + "s"
    return "puts" if _bearish(row) else "calls"


def _figures(tier, row: dict, ticker: str) -> list[str]:
    """The grade's numbers as clauses, e.g. ["The option moved +27% within 15
    minutes (1.69 → 2.15)", "$QQQ dropped 13 bps"]. premium.gain_pct and
    minutes_to_peak rounded to whole numbers; the premiums (entry -> peak) only
    while REFLEX_SHOW_PREMIUM is on. Never says whether a figure is measured or
    estimated (premium.source / .resolution are Reflex's bookkeeping)."""
    out = []
    p = _premium(row)
    gain = _num(p.get("gain_pct"))
    if gain is not None:
        g = _whole(gain)
        clause = f"The option moved {'+' if g >= 0 else ''}{g}%"
        mins = _num(row.get("minutes_to_peak"))
        if mins is not None:
            m = max(1, _whole(mins))
            clause += f" within {m} minute{'s' if m != 1 else ''}"
        entry, peak = _num(p.get("entry_premium")), _num(p.get("peak_premium"))
        show = str(tier.raw.get("REFLEX_SHOW_PREMIUM") or "true").lower() == "true"
        if show and entry is not None and peak is not None:
            clause += f" ({entry:.2f} → {peak:.2f})"
        out.append(clause)
    bps = _num(row.get("move_bps"))
    if bps is not None:
        n = _whole(bps)          # in the called direction: >0 = went the called way
        if n == 0:
            out.append(f"{ticker} was flat")
        else:
            down = _bearish(row) == (n > 0)
            out.append(f"{ticker} {'dropped' if down else 'rose'} {abs(n)} bps")
    return out


def post_text(tier, row: dict, *, one_cashtag: bool = False) -> str:
    """Our wording from Reflex's graded numbers (owner's spec, 2026-12-18):
    "🔴 Reflex read a headline bearish and flagged $QQQ puts. The option moved
    +27% within 15 minutes (1.69 → 2.15); $QQQ dropped 13 bps."
    one_cashtag (X): the second ticker mention is plain "QQQ" — X rejects a
    post with more than one cashtag. No "0DTE ATM" wording: the contract is
    whatever was ordered."""
    bear = _bearish(row)
    sym = _symbol(row)
    tag = _cashtag(sym)
    lead = (f"{'🔴' if bear else '🟢'} Reflex read a headline "
            f"{'bearish' if bear else 'bullish'} and flagged {tag} {_side(row)}.")
    figs = _figures(tier, row, sym if one_cashtag else tag)
    return f"{lead} {'; '.join(figs)}." if figs else lead


def post_tags(tier, row: dict) -> list[str]:
    """Reflex's tags with REFLEX_PROMO_TAGS slotted in right after the brand
    tags (so they survive end-trimming), no duplicates."""
    tags = [t for t in (row.get("hashtags") or []) if t]
    brand = tags[:2] or ["#Reflex", "#FacadesReflex"]   # Reflex's doc: first two are brand
    promo = (tier.raw.get("REFLEX_PROMO_TAGS") or "").split()
    out: list[str] = []
    for t in brand + promo + tags[2:]:
        if t.lower() not in {x.lower() for x in out}:
            out.append(t)
    return out


def hook_line(tier, row: dict) -> str | None:
    """The promo line, on its own as the last line before the link (X: before
    the sign-up pointer). Rotates through REFLEX_HOOKS ('|'-separated) by post id."""
    hooks = [h.strip() for h in (tier.raw.get("REFLEX_HOOKS") or "").split("|") if h.strip()]
    if not hooks:
        return None
    try:
        return hooks[int(row.get("id") or 0) % len(hooks)]
    except (TypeError, ValueError):
        return hooks[0]


def compose_for_channel(tier, label: str, row: dict) -> str:
    """Body = our wording (post_text) + tags. Reflex supplies the raw fields;
    the wording rules live here. Tag trimming to fit is with_cta's job."""
    text = post_text(tier, row, one_cashtag=label.upper() == "X")
    max_tags = _int_knob(tier, f"REFLEX_MAX_HASHTAGS_{label.upper()}")
    tags = trim_tags(post_tags(tier, row), max_tags=max_tags)
    if label.upper() == "X":
        return f"{text} {' '.join(tags)}".strip()
    return f"{text}\n\n{' '.join(tags)}" if tags else text


def alt_text(tier, row: dict) -> str:
    """Alt text from the row's facts, e.g. "Reflex signal card: QQQ puts after
    the headline '…'. The option moved +27% within 15 minutes (1.69 → 2.15);
    QQQ dropped 13 bps." X caps alt at 1000 chars."""
    sym = _symbol(row)
    figs = _figures(tier, row, sym)
    head = " ".join(str(row.get("headline") or "").split())
    lead = f"Reflex signal card: {sym} {_side(row)}"
    if not head:
        return f"{lead}. {'; '.join(figs)}." if figs else f"{lead}."
    lead += " after the headline '"
    tail = f"'. {'; '.join(figs)}." if figs else "'."
    room = 1000 - len(lead) - len(tail)
    if len(head) > room:
        head = head[:max(0, room - 1)].rstrip() + "…"
    return f"{lead}{head}{tail}"


def _write_png(event_id: str, png: bytes | None) -> Path | None:
    if not png:
        return None
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    p = MEDIA_DIR / f"{event_id}.png"
    p.write_bytes(png)
    return p


def _float_knob(tier, key: str) -> float:
    try:
        return float(tier.raw.get(key) or 0)
    except ValueError:
        return 0.0


# ------------------------------------------------------------ promo gating
# These posts are a promo teaser, not the product: only the standout moves go
# out, and only a few a week. Everything else stays posted=false in Reflex's
# table and feeds the weekly scorecard (run_recap).
def premium_gain(row: dict) -> tuple[str, float] | None:
    """(type, gain_pct) from Reflex's `premium` block — the signal's grade: the
    ordered option's premium at confirmation vs its best within 30 minutes.
    Never computed here, and never filtered on premium.source. None when the
    row carries only a `note` (none left since the 2026-12-18 correction)."""
    p = _premium(row)
    if p.get("note") and p.get("gain_pct") is None:
        return None
    gain = _num(p.get("gain_pct"))
    if gain is None:
        return None
    return str(p.get("type") or "call"), gain


def in_drought(tier, last_post: datetime | None) -> bool:
    """True when nothing has posted for REFLEX_DROUGHT_DAYS (or ever) — the
    bar then drops so the account doesn't go quiet. 0/blank disables."""
    days = _float_knob(tier, "REFLEX_DROUGHT_DAYS")
    if not days:
        return False
    return last_post is None or \
        datetime.now(timezone.utc) - last_post >= timedelta(days=days)


def quality_gate(tier, row: dict, *, drought: bool = False) -> str | None:
    """None if the row is big enough to post, else the reason it isn't.
    Uses the grade's premium.gain_pct when the post has one; a post with
    only a premium `note` falls back to the ticker's move in bps — blank REFLEX_MIN_MOVE_BPS to require a premium.
    In a drought the REFLEX_DROUGHT_* floors apply instead."""
    sfx = "DROUGHT_MIN" if drought else "MIN"
    gain_knob = "REFLEX_DROUGHT_MIN_GAIN_PCT" if drought else "REFLEX_MIN_PREMIUM_GAIN_PCT"
    min_gain = _float_knob(tier, gain_knob)
    pg = premium_gain(row)
    if min_gain and pg:
        return None if pg[1] >= min_gain else \
            f"option ({pg[0]}) {pg[1]:g}% < {min_gain:g}% ({gain_knob})"
    bps_knob = f"REFLEX_{sfx}_MOVE_BPS"
    min_bps = _float_knob(tier, bps_knob)
    if min_gain and not min_bps and not pg:
        return f"no recorded premium and {bps_knob} is blank"
    bps = float(row.get("move_bps") or 0)
    if min_bps and bps < min_bps:
        return f"move {bps:.1f} bps < {min_bps:g} bps ({bps_knob})"
    return None


def cap_reason(tier, dedupe: Dedupe) -> str | None:
    """None if under both caps, else which cap is full. ET calendar day and
    ISO week (Mon-Sun); only published signal posts count."""
    periods = dedupe.periods()
    for per, knob in (("day", "REFLEX_MAX_POSTS_PER_DAY"), ("week", "REFLEX_MAX_POSTS_PER_WEEK")):
        cap = _int_knob(tier, knob)
        if cap:
            n = dedupe.count(periods[per])
            if n >= cap:
                return f"{per} cap: {n}/{cap} already posted ({knob})"
    return None


def with_cta(tier, label: str, text: str, hook: str | None = None) -> list[str]:
    """Post parts: body, then `hook` on its own line, then the subscribe link.
    X: the link goes in a self-reply and the first tweet ends with the sign-up
    pointer; to fit 280 non-brand tags drop from the end, then the wording is
    shortened. Other channels: each a paragraph, link last.
    The link is off while REFLEX_CTA_URL is blank."""
    url = tag_links(tier, label, (tier.raw.get("REFLEX_CTA_URL") or "").strip(),
                    content="move")
    cta = ((tier.raw.get("REFLEX_CTA_TEXT") or "Live Reflex calls, as they fire: {url}")
           .format(url=url) if url else None)
    if label.upper() != "X":
        return ["\n\n".join(x for x in (text, hook, cta) if x)]
    pointer = (tier.raw.get("REFLEX_X_CTA_POINTER") or "Sign up link below ↓") if cta else None

    def assemble(body):
        return "\n".join(x for x in (body, hook, pointer) if x)

    body, reply = text, []
    while x_len(assemble(body)) > 280:
        m = re.search(r"\s(#\w+)$", body)
        if not m or _is_brand(m.group(1)):
            break
        body = body[:m.start()]
    over = x_len(assemble(body)) - 280
    if over > 0:
        m = re.search(r"(\s#\w+)+$", body)
        words, tags = (body[:m.start()], body[m.start():]) if m else (body, "")
        body = _truncate(words, x_len(words) - over, x_len) + tags
    if cta:
        reply.append(cta)
    main = assemble(body)
    return [main, "\n".join(reply)] if reply else [main]


# ------------------------------------------------------------ weekly recap
RECAP_TAGS = ["#Reflex", "#FacadesReflex", "#SPY", "#StockMarket"]


def compose_recap(tier, rows: list[dict]) -> str | None:
    """The scorecard text from every post Reflex made this week (posted or
    not — it's the volume that sells the subscription, not the single call).
    Reflex only stores confirmed moves, so this counts calls that paid, never
    a win rate. None when there are too few to be worth a post. The figures
    are the grade's (corrected on past rows 2026-12-18); tickers vary."""
    moves = [float(r["move_bps"]) for r in rows if r.get("move_bps") is not None]
    if len(moves) < max(1, _int_knob(tier, "REFLEX_RECAP_MIN_POSTS")) or not moves:
        return None
    best = rows[0]                                  # since() sorts by move_bps desc
    avg = sum(moves) / len(moves)
    gains = [g[1] for g in map(premium_gain, rows) if g]
    best_gain = _whole(max(gains)) if gains else None
    extra = (f" Best option move: {'+' if best_gain >= 0 else ''}{best_gain}%."
             if best_gain is not None else "")
    head = " ".join(str(best.get("headline") or "").split())
    tags = " ".join(RECAP_TAGS)

    def build(h: str) -> str:
        return (f"📊 Reflex this week: {len(moves)} move{'s' if len(moves) != 1 else ''} "
                f"called off the headlines, avg {avg:.0f} bps in the called direction. "
                f"Biggest: {_whole(float(best['move_bps']))} bps on {_symbol(best)} "
                f"after “{h}”.{extra} "
                f"Subscribers got every call live. {tags}")

    if x_len(build(head)) > 280:
        while head and x_len(build(head.rstrip() + "…")) > 280:
            head = head[:-1]
        head = head.rstrip() + "…"
    return build(head)


# --------------------------------------------------------------------- publish
def process_event(raw_evt: dict, *, tier, dedupe: Dedupe, db: ReflexPostsDB | None = None,
                  mode: str = "draft", dry_run: bool = False) -> dict:
    evt = normalize_event(raw_evt)
    product = (evt.get("product") or "").lower()
    event = (evt.get("event") or "post_created").lower()
    post_id = _post_id(evt)
    event_id = str(evt.get("event_id") or (f"RFX-POST-{post_id}" if post_id is not None else ""))
    result = {"event_id": event_id, "post_id": post_id, "status": "skipped"}

    if product and product != TIER_ID:
        result["reason"] = f"product={product!r}"
        return result
    allowed = {s.strip() for s in (tier.raw.get("POST_ON_EVENTS") or "").split(",") if s.strip()}
    if allowed and event not in allowed:
        result["reason"] = f"event {event!r} not in POST_ON_EVENTS {sorted(allowed)}"
        return result
    if post_id is None:
        result["status"] = "error"
        result["reason"] = "no post_id"
        return result

    # Stale-message guard — only when the event carries created_at (an inline
    # --event '{"post_id":N}' has none, which is how you push an old post by hand).
    max_age = _int_knob(tier, "REFLEX_MAX_AGE_MINUTES")
    if max_age and evt.get("created_at"):
        try:
            created = datetime.fromisoformat(str(evt["created_at"]).replace("Z", "+00:00"))
            age = datetime.now(timezone.utc) - created
            if age > timedelta(minutes=max_age):
                result["reason"] = (f"stale: created {age.total_seconds() / 60:.0f} min ago, "
                                    f"floor is {max_age} (REFLEX_MAX_AGE_MINUTES)")
                return result
        except ValueError:
            pass

    if dedupe.seen(event_id):
        result["status"] = "duplicate"
        return result

    capped = cap_reason(tier, dedupe)
    drought = in_drought(tier, dedupe.last_post_at())
    if drought:
        result["drought"] = True
    if capped and not dry_run:
        result["reason"] = capped
        return result

    db = db or ReflexPostsDB(table=tier.raw.get("DATA_SOURCE_1_TABLE") or "public.best_signal_posts")
    if not db.enabled:
        result["status"] = "error"
        result["reason"] = "REFLEX_POSTER_DEDUPE_DB_URL unset"
        return result

    iids = integration_ids_for(tier)
    labels = [channel_label(tier, i) for i in iids]
    result["channels"] = labels

    if dry_run:
        try:
            row = db.peek(post_id)
        except Exception as e:  # noqa: BLE001
            result.update(status="error", reason=f"db: {str(e)[:200]}")
            return result
        if not row:
            result["reason"] = "no unposted row (already posted or missing)"
            return result
        png = _write_png(event_id, row.get("image_png"))
        # Preview both standard channels even before any account is connected.
        preview = labels or ["X", "LinkedIn"]
        result.update(status="dry-run", media=str(png) if png else None,
                      drought=drought,
                      would_skip=quality_gate(tier, row, drought=drought) or capped,
                      alt=alt_text(tier, row),
                      rendered={lbl: with_cta(tier, lbl, compose_for_channel(tier, lbl, row),
                                               hook_line(tier, row))
                                for lbl in preview},
                      x_len=x_len(compose_for_channel(tier, "X", row)))
        return result

    if not iids:
        result["status"] = "no-channels"
        result["reason"] = "integration_ids_for(reflex) is empty (X id set? LINKEDIN_ENABLED?)"
        return result

    try:
        with db.claim(post_id) as (row, mark_posted):
            if not row:
                result["reason"] = "no unposted row (already posted, missing, or held by another worker)"
                return result
            gated = quality_gate(tier, row, drought=drought)
            if gated:
                # Stays posted=false: the weekly recap still counts it.
                result["reason"] = gated
                return result
            result.update(_publish(
                tier, iids, source_id=event_id, png=row.get("image_png"),
                alt=alt_text(tier, row),
                text_for=lambda lbl: compose_for_channel(tier, lbl, row),
                hook=hook_line(tier, row), mode=mode))
            if result["status"] == "posted":
                dedupe_meta = {"post_id": post_id, "mode": mode}
                if mode == "draft":
                    # A draft isn't a publish: leave posted=false and no dedupe
                    # row, so the real (now) run still goes out.
                    _log("draft_row_left_unposted", event_id=event_id)
                else:
                    dedupe.mark(event_id, dedupe_meta)
                    dedupe.bump()
                    mark_posted()
                    _log("row_marked_posted", event_id=event_id, post_id=post_id)
    except Exception as e:  # noqa: BLE001
        # DB trouble after a successful publish: the dedupe row (written before
        # the commit) still blocks a repost.
        if result["status"] != "posted":
            result["status"] = "error"
        result["reason"] = f"db: {str(e)[:200]}"
    return result


def _publish(tier, iids: list[str], *, source_id: str, png: bytes | None, alt: str,
             text_for, mode: str, source_type: str = "reflex_post",
             hook: str | None = None) -> dict:
    """Upload the image once, then post text_for(label) (+ CTA) per channel."""
    event_id = source_id
    png = _write_png(source_id, png)
    client = PostizClient(api_key=os.environ.get("POSTIZ_API_KEY"))
    media: list[dict] = []
    if png:
        try:
            up = _as_obj(client.upload(png))
            if up.get("id") and up.get("path"):
                media.append({"id": up["id"], "path": up["path"], "alt": alt})
        except Exception as e:  # noqa: BLE001
            _log("upload_failed", media=str(png), error=str(e)[:300])
    if not media:
        # The image IS the post — never publish Reflex text-only.
        return {"status": "error", "reason": "image missing or upload failed"}

    posted_channels = []
    texts = {}
    for iid in iids:
        lbl = channel_label(tier, iid)
        parts = with_cta(tier, lbl, text_for(lbl), hook)
        texts[lbl] = "\n\n".join(parts)
        try:
            resp = client.create_post(parts=parts, integration_ids=[iid],
                                      mode=mode, media=media)
            pid = _as_obj(resp).get("id") or _as_obj(resp).get("postId")
            posted_channels.append({"channel": lbl,
                                    "state": "PUBLISHED" if mode == "now" else "DRAFT",
                                    "post_id": pid})
            _log("posted", event_id=event_id, channel=lbl, mode=mode, post_id=pid)
        except Exception as e:  # noqa: BLE001
            posted_channels.append({"channel": lbl, "state": "ERROR", "error": str(e)[:300]})
            _log("post_failed", event_id=event_id, channel=lbl, error=str(e)[:300])

    ok = [c for c in posted_channels if c["state"] in ("PUBLISHED", "DRAFT")]
    if ok:
        posted_log.mark_posted(source_type=source_type, source_id=event_id, tier=TIER_ID,
                               mode=mode, text=texts.get("X") or next(iter(texts.values())),
                               integration_ids=list(iids),
                               response={"channels": posted_channels})
    return {"status": "posted" if ok else "error", "rendered": texts,
            "result_channels": posted_channels}


def run_recap(tier, dedupe: Dedupe, *, db: ReflexPostsDB | None = None,
              mode: str = "draft", dry_run: bool = False) -> dict:
    """Weekly scorecard post (Cloud Scheduler -> POST /recap, Fri after close).
    Counts every post Reflex made in the last REFLEX_RECAP_DAYS, attaches the
    biggest move's image, and never touches the DB. Once per ISO week."""
    key = f"RFX-RECAP-{dedupe.periods()['week'].split(':', 1)[1]}"
    result = {"event_id": key, "status": "skipped"}
    if dedupe.seen(key) and not dry_run:
        result["status"] = "duplicate"
        return result
    db = db or ReflexPostsDB(table=tier.raw.get("DATA_SOURCE_1_TABLE") or "public.best_signal_posts")
    if not db.enabled:
        result.update(status="error", reason="REFLEX_POSTER_DEDUPE_DB_URL unset")
        return result
    try:
        rows = db.since(_int_knob(tier, "REFLEX_RECAP_DAYS") or 7)
        text = compose_recap(tier, rows)
        best = db.peek(int(rows[0]["id"]), include_posted=True) if (text and rows) else None
    except Exception as e:  # noqa: BLE001
        result.update(status="error", reason=f"db: {str(e)[:200]}")
        return result
    result["posts_in_window"] = len(rows)
    if not text:
        result["reason"] = f"only {len(rows)} post(s) this week (REFLEX_RECAP_MIN_POSTS)"
        return result
    alt = alt_text(tier, best) if best else ""
    iids = integration_ids_for(tier)
    if dry_run:
        png = _write_png(key, (best or {}).get("image_png"))
        result.update(status="dry-run", media=str(png) if png else None, x_len=x_len(text),
                      rendered={lbl: with_cta(tier, lbl, text)
                                for lbl in ([channel_label(tier, i) for i in iids] or ["X", "LinkedIn"])})
        return result
    if not iids:
        result.update(status="no-channels", reason="integration_ids_for(reflex) is empty")
        return result
    result.update(_publish(tier, iids, source_id=key, png=(best or {}).get("image_png"),
                           alt=alt, text_for=lambda _lbl: text, mode=mode,
                           source_type="reflex_recap"))
    if result["status"] == "posted" and mode != "draft":
        dedupe.mark(key, {"mode": mode, "posts": len(rows)})
    return result


# ----------------------------------------------------------------------- modes
def run_pull(tier, dedupe, *, mode, dry_run, max_msgs, timeout, sub=None):
    """Drain the subscription once (local / catch-up). An empty subscription
    surfaces as DeadlineExceeded = "nothing to pull", exit 0. Every message is
    ACKED, errors included — same never-retry rule as the push handler."""
    sub = (sub or tier.raw.get("REFLEX_PUBSUB_SUBSCRIPTION")
           or os.getenv("REFLEX_PUBSUB_SUBSCRIPTION") or "").strip()
    project = (tier.raw.get("REFLEX_PUBSUB_PROJECT") or os.getenv("GCP_PROJECT") or "").strip()
    if not sub or not project:
        _log("pull_misconfigured", subscription=sub, project=project)
        return 2

    from google.api_core import exceptions as gexc
    from google.cloud import pubsub_v1

    client = pubsub_v1.SubscriberClient()
    path = client.subscription_path(project, sub)
    _log("pull_start", subscription=path, max=max_msgs, budget_s=timeout)

    got = errors = 0
    deadline = time.time() + timeout
    while got < max_msgs and time.time() < deadline:
        rpc_timeout = max(2.0, min(10.0, deadline - time.time()))
        try:
            resp = client.pull(
                request={"subscription": path,
                         "max_messages": min(10, max_msgs - got)},
                timeout=rpc_timeout,
                retry=None,
            )
        except gexc.NotFound:
            _log("pull_no_such_subscription", subscription=path)
            return 2
        except (gexc.DeadlineExceeded, gexc.RetryError, gexc.ServiceUnavailable):
            break                    # empty / quiet subscription — normal
        except Exception as e:       # noqa: BLE001
            _log("pull_rpc_error", error=str(e)[:300])
            return 3

        if not resp.received_messages:
            break

        ack = []
        for rm in resp.received_messages:
            env = {"message": {"data": base64.b64encode(rm.message.data).decode(),
                               "attributes": dict(rm.message.attributes),
                               "messageId": rm.message.message_id}}
            r = process_event(env, tier=tier, dedupe=dedupe, mode=mode, dry_run=dry_run)
            _log("processed", **{k: v for k, v in r.items() if k != "rendered"})
            got += 1
            if r.get("status") == "error":
                errors += 1
            ack.append(rm.ack_id)
        if ack:
            client.acknowledge(request={"subscription": path, "ack_ids": ack})

    _log("pull_done", processed=got, errors=errors)
    return 1 if errors else 0


def build_app(tier, dedupe, *, mode, dry_run):
    """Flask app for Pub/Sub PUSH delivery (gunicorn create_app / --serve).
    ALWAYS acks (204): the outcome of a delivered message is final — a retry
    can't fix a provider-side rejection, it only multiplies duplicate posts.
    An unposted row stays posted=false, so `make reflex-event` can re-fire it."""
    from flask import Flask, request
    app = Flask(__name__)

    @app.get("/healthz")
    def health():  # noqa: ANN202
        return "ok", 200

    @app.post("/")
    def push():  # noqa: ANN202
        try:
            r = process_event(request.get_json(force=True, silent=True) or {},
                              tier=tier, dedupe=dedupe, mode=mode, dry_run=dry_run)
            _log("processed", **r)
        except Exception as e:  # noqa: BLE001 — a crash here must still ack
            _log("push_handler_crash", error=str(e)[:400])
        return "", 204

    @app.post("/recap")
    def recap():  # noqa: ANN202 — Cloud Scheduler (OIDC as facades-poster-sa)
        try:
            r = run_recap(tier, dedupe, mode=mode, dry_run=dry_run)
            _log("recap", **{k: v for k, v in r.items() if k != "rendered"})
        except Exception as e:  # noqa: BLE001 — never make Scheduler retry a post
            _log("recap_crash", error=str(e)[:400])
        return "", 204

    return app


def create_app():
    """gunicorn app factory:  gunicorn 'bin.reflex_poster:create_app()'
    Config from the environment (Cloud Run --set-env-vars / --set-secrets):
    REFLEX_POSTER_MODE (default 'now'), REFLEX_POSTER_DRY_RUN."""
    load_dotenv()
    tier = load_tier(TIER_ID)
    dedupe = Dedupe(tier)
    mode = os.environ.get("REFLEX_POSTER_MODE", "now")
    dry_run = os.environ.get("REFLEX_POSTER_DRY_RUN", "").lower() in ("1", "true", "yes")
    _log("serve_start", entrypoint="gunicorn", mode=mode, dry_run=dry_run)
    return build_app(tier, dedupe, mode=mode, dry_run=dry_run)


def run_serve(tier, dedupe, *, mode, dry_run, port):
    _log("serve_start", entrypoint="flask", port=port, mode=mode, dry_run=dry_run)
    build_app(tier, dedupe, mode=mode, dry_run=dry_run).run(host="0.0.0.0", port=port)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--serve", action="store_true", help="HTTP server for Pub/Sub push (Cloud Run)")
    g.add_argument("--pull", action="store_true", help="pull-drain the subscription once")
    g.add_argument("--event", help="process one inline event (JSON string or @file), "
                   "e.g. '{\"post_id\":5}'")
    g.add_argument("--recap", action="store_true", help="post the weekly scorecard now")
    ap.add_argument("--mode", choices=["draft", "now"], default="draft",
                    help="Postiz post mode (default: draft — safe, row stays unposted)")
    ap.add_argument("--dry-run", action="store_true",
                    help="read the row read-only, write PNG + text locally, never post")
    ap.add_argument("--max", type=int, default=50, help="--pull: max messages")
    ap.add_argument("--timeout", type=int, default=30, help="--pull: seconds")
    ap.add_argument("--sub", help="--pull: subscription name override "
                    "(else REFLEX_PUBSUB_SUBSCRIPTION / tier.config)")
    ap.add_argument("--port", type=int, default=int(os.getenv("PORT", "8080")))
    args = ap.parse_args()

    load_dotenv()
    tier = load_tier(TIER_ID)
    dedupe = Dedupe(tier)

    if args.event:
        payload = args.event
        if payload.startswith("@"):
            payload = Path(payload[1:]).read_text()
        r = process_event(json.loads(payload), tier=tier, dedupe=dedupe,
                          mode=args.mode, dry_run=args.dry_run)
        print(json.dumps(r, indent=2, default=str, ensure_ascii=False))
        return 0 if r.get("status") in ("posted", "dry-run", "duplicate", "skipped") else 1

    if args.recap:
        r = run_recap(tier, dedupe, mode=args.mode, dry_run=args.dry_run)
        print(json.dumps(r, indent=2, default=str, ensure_ascii=False))
        return 0 if r.get("status") != "error" else 1

    if args.pull:
        return run_pull(tier, dedupe, mode=args.mode, dry_run=args.dry_run,
                        max_msgs=args.max, timeout=args.timeout, sub=args.sub)

    run_serve(tier, dedupe, mode=args.mode, dry_run=args.dry_run, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
