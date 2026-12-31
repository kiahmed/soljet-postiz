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
are empty since 2026-10-01): src/lib/reflex_text.py words every post from the
row's record; post_text() is the fallback for a row without its times.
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

from bin import drafts, inbox, posts_status, video_cloud  # noqa: E402
from bin._common import integration_ids_for, load_dotenv  # noqa: E402
from src.lib.poster_dedupe import DedupeStore  # noqa: E402
from src.lib.channel_dispatch import channel_label  # noqa: E402
from src.lib.config_loader import load_tier  # noqa: E402
from src.lib.funnel import tag_links  # noqa: E402
from src.lib.postiz_client import PostizClient  # noqa: E402
from src.lib.sources.reflex_posts import ReflexPostsDB  # noqa: E402
from src.lib.thread import max_chars_for_channel  # noqa: E402
from src.lib import news_text, posted_log, reflex_text  # noqa: E402
from src.lib.xlen import x_len  # noqa: E402
from src.lib.direct import Direct, Later, Rejected, said  # noqa: E402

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
    weekly recap's once-per-week key."""

    def __init__(self, tier=None):
        self.store = DedupeStore("reflex")

    def seen(self, k: str) -> bool:
        if not self.store.seen(k):
            return False
        if not self.store.dsn:
            return True
        try:
            return self.store._q(self.RELEASED, (k,), fetch=True) is None
        except Exception:  # noqa: BLE001 - it was seen: the safe side
            return True

    def mark(self, k: str, meta: dict) -> None:
        self.store.mark(k, meta)

    # the poster's database role can't delete, so a released key is a state, not a missing row
    RELEASED = ("select 1 from poster_dedupe.posted where product = 'reflex' and dedupe_key = %s "
                "and state = 'released'")
    CLAIM = ("insert into poster_dedupe.posted as p (product, dedupe_key, state, mode, meta) "
             "values ('reflex', %s, 'claimed', 'now', %s::jsonb) on conflict (product, dedupe_key) do update "
             "set state = 'claimed', posted_at = now() where p.state = 'released' returning 1")
    RELEASE = ("update poster_dedupe.posted set state = 'released' where product = 'reflex' and dedupe_key = %s "
               "and state = 'claimed'")

    def claim(self, k: str, meta: dict) -> bool:
        """Mark BEFORE posting. False when someone else has it; raises when it can't be
        saved: then nothing may be posted."""
        if not self.store.dsn:
            if self.seen(k):
                return False
            self.mark(k, meta)
            return True
        return self.store._q(self.CLAIM, (k, json.dumps(meta)), fetch=True) is not None

    def release(self, k: str) -> None:
        """Every channel refused it for certain: a later try is fine."""
        if self.store.dsn:
            self.store._q(self.RELEASE, (k,))

    # ET calendar periods: "day:2026-09-30", "week:2026-W40" (ISO week,
    # Mon-Sun) — the weekly recap's once-per-week key.
    @staticmethod
    def periods() -> dict[str, str]:
        now = datetime.now(ET)
        y, w, _ = now.isocalendar()
        return {"day": f"day:{now:%Y-%m-%d}", "week": f"week:{y}-W{w:02d}"}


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
    news = (row.get("news") or {}).get("tags")
    if news:
        return news_text.pick_tags(brand[:1], news, promo, [], seed=int(row.get("id") or 0))
    promo = promo[:2]
    out: list[str] = []
    for t in brand + promo + tags[2:]:
        if t.lower() not in {x.lower() for x in out}:
            out.append(t)
    return out


def compose_for_channel(tier, label: str, row: dict) -> str:
    """Body = our wording (post_text) + tags. Reflex supplies the raw fields;
    the wording rules live here. Tag trimming to fit is with_cta's job."""
    text = post_text(tier, row, one_cashtag=label.upper() == "X")
    max_tags = _int_knob(tier, f"REFLEX_MAX_HASHTAGS_{label.upper()}")
    tags = trim_tags(post_tags(tier, row), max_tags=max_tags)
    if label.upper() == "X":
        return f"{text} {' '.join(tags)}".strip()
    line = (row.get("news") or {}).get("line")
    if line:
        text = f"News hit: {line}.\n\n{text}"
    return f"{text}\n\n{' '.join(tags)}" if tags else text


def signal_parts(tier, label: str, row: dict) -> list[str]:
    """The finished post for one channel (src/lib/reflex_text.py has the wording)."""
    p = _premium(row)
    news_at, called = _ts(row.get("published_at")), _ts(row.get("armed_at"))
    mins, gain = _num(row.get("minutes_to_peak")), _num(p.get("gain_pct"))
    move = f"move-{row['id']}" if row.get("id") else "move"      # utm_content: which post a visit came from
    if not news_at or gain is None:             # an old or incomplete row: the plain figures
        return with_cta(tier, label, compose_for_channel(tier, label, row) + f"\n{reflex_text.SHORT_NOTE}", move)
    s = reflex_text.Signal(
        when=news_at, headline=str(row.get("headline") or ""), ticker=_symbol(row), side=_side(row),
        bullish=not _bearish(row), gain=_whole(gain), minutes=max(1, _whole(mins)) if mins is not None else None,
        call_s=max(1, round((called - news_at).total_seconds())) if called and called > news_at else None,
        entry=_num(p.get("entry_premium")), peak=_num(p.get("peak_premium")), news=row.get("news"),
        past=news_at.astimezone(ET).date() < datetime.now(ET).date(), seed=int(row.get("id") or 0),
        extra_tags=[t for t in (row.get("hashtags") or []) if t.lower() not in ("#reflex", "#newsautoreact",
                                                                                "#reflexmoves", "#facadesreflex")])
    benefit = (tier.raw.get("REFLEX_PROMO_TAGS") or "").split()
    if label.upper() == "X":
        return [reflex_text.for_x(s, benefit, tier.raw.get("REFLEX_X_CTA_POINTER"))]
    url = tag_links(tier, label, (tier.raw.get("REFLEX_CTA_URL") or "").strip(), content=move)
    cta = (tier.raw.get("REFLEX_CTA_TEXT") or "{url}").format(url=url) if url else None
    return [reflex_text.long_form(s, "linkedin", benefit, cta)]


def with_news(tier, row: dict) -> dict:
    """The row plus "news" (a headline line and tags from OpenRouter's free models);
    unchanged when it is off or no model gave a usable answer."""
    if str(tier.raw.get("REFLEX_AI_TEXT") or "false").strip().lower() != "true":
        return row
    try:
        news = news_text.describe(str(row.get("headline") or ""), budget_s=240)   # + upload + post < 600 s
    except Exception as e:  # noqa: BLE001 - never lose a post over its wording
        _log("news_text_failed", error=f"{type(e).__name__}: {str(e)[:200]}")
        news = None
    return {**row, "news": news} if news else row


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


# ------------------------------------------------------------ promo gating
# Only the grades in REFLEX_POST_GRADES go out (no cap). Everything else stays
# posted=false in Reflex's table and feeds the weekly scorecard (run_recap).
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


DEFAULT_GRADES = "A,B"


def post_grades(tier) -> set[str]:
    """REFLEX_POST_GRADES, e.g. "A,B" (any of A B C D). Blank = A,B."""
    raw = tier.raw.get("REFLEX_POST_GRADES") or DEFAULT_GRADES
    return {g.strip().upper() for g in re.split(r"[,\s]+", raw) if g.strip()}


def quality_gate(tier, row: dict) -> str | None:
    """None if the row's grade (premium.grade, set by Reflex: A >= +40%,
    B >= +15%, C >= +5%, D below) is in REFLEX_POST_GRADES, else the reason
    it isn't. Never filtered on premium.source."""
    grade = str(_premium(row).get("grade") or "").strip().upper()
    allowed = post_grades(tier)
    if not grade:
        return "no premium.grade on the row"
    if grade not in allowed:
        return f"grade {grade} not in REFLEX_POST_GRADES {','.join(sorted(allowed))}"
    return None


def with_cta(tier, label: str, text: str, content: str = "move") -> list[str]:
    """Post parts: body, then the subscribe link.
    X: the link goes in a self-reply and the first tweet ends with the sign-up
    pointer; to fit 280 non-brand tags drop from the end, then the wording is
    shortened. Other channels: each a paragraph, link last.
    REFLEX_X_LINK_REPLY="false": no self-reply on X, only the pointer (X bills
    a post with a link at 13x a plain one).
    The link is off while REFLEX_CTA_URL is blank."""
    url = tag_links(tier, label, (tier.raw.get("REFLEX_CTA_URL") or "").strip(),
                    content=content)
    cta = ((tier.raw.get("REFLEX_CTA_TEXT") or "Live Reflex calls, as they fire: {url}")
           .format(url=url) if url else None)
    if label.upper() != "X":
        return ["\n\n".join(x for x in (text, cta) if x)]
    pointer = (tier.raw.get("REFLEX_X_CTA_POINTER") or "Sign up link below ↓") if cta else None
    if str(tier.raw.get("REFLEX_X_LINK_REPLY") or "true").strip().lower() == "false":
        cta = None

    def assemble(body):
        return "\n".join(x for x in (body, pointer) if x)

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
    head = reflex_text.plain_headline(str(best.get("headline") or ""))
    tags = " ".join(RECAP_TAGS)

    def build(h: str) -> str:
        return (f"📊 Reflex this week: {len(moves)} move{'s' if len(moves) != 1 else ''} "
                f"called off the headlines, avg {avg:.0f} bps in the called direction. "
                f"Biggest: {_whole(float(best['move_bps']))} bps on {_symbol(best)} "
                f"after “{h}”.{extra} "
                f"{reflex_text.SHORT_NOTE} {tags}")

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
        row = with_news(tier, row)
        png = _write_png(event_id, row.get("image_png"))
        # Preview both standard channels even before any account is connected.
        preview = labels or ["X", "LinkedIn"]
        result.update(status="dry-run", media=str(png) if png else None,
                      grade=_premium(row).get("grade"),
                      would_skip=quality_gate(tier, row),
                      alt=alt_text(tier, row),
                      rendered={lbl: signal_parts(tier, lbl, row) for lbl in preview},
                      x_len=x_len(signal_parts(tier, "X", row)[0]))
        return result

    if not iids:
        result["status"] = "no-channels"
        result["reason"] = "integration_ids_for(reflex) is empty (X id set? LINKEDIN_ENABLED?)"
        return result

    try:
        # Minutes, with slow free models: done before the row is locked.
        draft = db.peek(post_id)
        news = with_news(tier, draft).get("news") if draft and not quality_gate(tier, draft) else None
        with db.claim(post_id) as (row, mark_posted):
            if row and news:
                row = {**row, "news": news}
            if not row:
                result["reason"] = "no unposted row (already posted, missing, or held by another worker)"
                return result
            gated = quality_gate(tier, row)
            if gated:
                # Stays posted=false: the weekly recap still counts it.
                result["reason"] = gated
                return result
            result.update(_publish(
                tier, iids, source_id=event_id, png=row.get("image_png"),
                alt=alt_text(tier, row),
                parts_for=lambda lbl: signal_parts(tier, lbl, row), mode=mode, dedupe=dedupe))
            if result["status"] == "posted":
                dedupe_meta = {"post_id": post_id, "mode": mode}
                if mode == "draft":
                    # A draft isn't a publish: leave posted=false and no dedupe
                    # row, so the real (now) run still goes out.
                    _log("draft_row_left_unposted", event_id=event_id)
                else:
                    dedupe.mark(event_id, dedupe_meta)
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
             parts_for, mode: str, source_type: str = "reflex_post", dedupe: Dedupe | None = None) -> dict:
    """Upload the image once, then post parts_for(label) per channel. With a direct channel the
    dedupe key is written before anything is posted, so a crash can't lead to a second post."""
    event_id = source_id
    raw, png = bytes(png) if png else None, _write_png(source_id, png)
    if not raw:
        # The image IS the post — never publish Reflex text-only.
        return {"status": "error", "reason": "image missing"}
    direct_iids = {i for i in iids if mode == "now" and _direct(tier, channel_label(tier, i))}
    client = PostizClient(api_key=os.environ.get("POSTIZ_API_KEY")) if set(iids) - direct_iids else None
    media: list[dict] = []
    if client:
        try:
            up = _as_obj(client.upload(png))
            if up.get("id") and up.get("path"):
                media.append({"id": up["id"], "path": up["path"], "alt": alt})
        except Exception as e:  # noqa: BLE001
            _log("upload_failed", media=str(png), error=str(e)[:300])
    if client and not media and not direct_iids:
        return {"status": "error", "reason": "image upload failed"}

    if direct_iids:
        try:
            if not dedupe.claim(event_id, {"claimed": True}):
                return {"status": "duplicate"}
        except Exception as e:  # noqa: BLE001
            return {"status": "error", "reason": f"not posted, the dedupe key can't be saved: {type(e).__name__}"}
    posted_channels = []
    own = Direct()
    texts = {}
    for iid in iids:
        lbl = channel_label(tier, iid)
        parts = parts_for(lbl)
        texts[lbl] = "\n\n".join(parts)
        if iid in direct_iids:
            posted_channels.append(_post_direct(own, lbl, parts, raw, alt, event_id,
                                                "recap" if source_type == "reflex_recap" else "signal"))
            continue
        if not media:
            posted_channels.append({"channel": lbl, "state": "ERROR", "error": "image upload failed"})
            continue
        try:
            resp = client.create_post(parts=parts, integration_ids=[iid],
                                      mode=mode, media=media)
            pid = _as_obj(resp).get("id") or _as_obj(resp).get("postId")
            posted_channels.append({"channel": lbl,
                                    "state": "PUBLISHED" if mode == "now" else "DRAFT",
                                    "post_id": pid})
            _log("posted", event_id=event_id, channel=lbl, mode=mode, post_id=pid)
        except Exception as e:  # noqa: BLE001
            # beside a direct channel: only a clear no (4xx) may release the key for a re-run
            code = getattr(getattr(e, "response", None), "status_code", None) or 0
            maybe = direct_iids and not 400 <= code < 500
            posted_channels.append({"channel": lbl, "state": "UNKNOWN" if maybe else "ERROR", "error": str(e)[:300]})
            _log("post_failed", event_id=event_id, channel=lbl, error=str(e)[:300])

    # UNKNOWN may be out, so it counts as posted: never sent again
    ok = [c for c in posted_channels if c["state"] in ("PUBLISHED", "DRAFT", "UNKNOWN")]
    if direct_iids and not ok:
        try:
            dedupe.release(event_id)
        except Exception as e:  # noqa: BLE001 - it stays blocked, the safe side
            _log("release_failed", event_id=event_id, error=type(e).__name__)
    if ok:
        posted_log.mark_posted(source_type=source_type, source_id=event_id, tier=TIER_ID,
                               mode=mode, text=texts.get("X") or next(iter(texts.values())),
                               integration_ids=list(iids),
                               response={"channels": posted_channels})
    return {"status": "posted" if ok else "error", "rendered": texts,
            "result_channels": posted_channels}


def _direct(tier, label: str) -> bool:
    """Does this service post the channel itself (REFLEX_DIRECT_CHANNELS), or Postiz?"""
    names = {c.strip() for c in str(tier.raw.get("REFLEX_DIRECT_CHANNELS") or "").split(",")}
    return {"X": "x", "LinkedIn": "linkedin"}.get(label) in names


def _post_direct(own: Direct, label: str, parts: list[str], png: bytes, alt: str, event_id: str, kind: str) -> dict:
    """One image post straight to X or LinkedIn. Tried once: an unclear answer is never sent again."""
    text, out, sent = "\n\n".join(parts), {"channel": label}, False
    try:
        p = own.platform({"X": "x", "LinkedIn": "linkedin"}[label])
        media = p.upload(png, "image/png", wait_s=45)
        if label != "X":
            parts = [text]
        sent = True
        pid, url = p.post(parts[0], media, alt)
        out.update(state="PUBLISHED", post_id=pid, url=url)
        _log("posted", event_id=event_id, channel=label, mode="now", post_id=pid, url=url, via="direct")
    except Exception as e:  # noqa: BLE001
        maybe = sent and not isinstance(e, (Rejected, Later))
        out.update(state="UNKNOWN" if maybe else "ERROR", error=said(e))
        _log("post_unclear" if maybe else "post_failed", event_id=event_id, channel=label, error=out["error"], via="direct")
        if maybe:
            video_cloud.g.alert(f"{label}: check whether a post is out", f"{event_id}\n{out['error']}\nNot sent again.")
        else:
            video_cloud.g.alert(f"{label}: an image post failed", f"{event_id}\n{out['error']}")
    if out["state"] == "PUBLISHED":
        for reply in parts[1:]:
            try:
                p.post(reply, None, reply_to=out["post_id"])
            except Exception as e:  # noqa: BLE001 - the post itself is out
                _log("reply_failed", event_id=event_id, error=said(e))
    posts_status.image_post(event_id, kind, label, text, png,
                            state={"PUBLISHED": "published", "UNKNOWN": "unknown"}.get(out["state"], "failed"),
                            platform_id=out.get("post_id"), url=out.get("url"), error=out.get("error"))
    return out


def run_recap(tier, dedupe: Dedupe, *, db: ReflexPostsDB | None = None,
              mode: str = "draft", dry_run: bool = False) -> dict:
    """Weekly scorecard post (Cloud Scheduler -> POST /recap, Fri after close).
    Counts every post Reflex made in the last REFLEX_RECAP_DAYS, attaches the
    biggest move's image, and never touches the DB. Once per ISO week."""
    key = f"RFX-RECAP-{dedupe.periods()['week'].split(':', 1)[1]}"
    recap = "recap-" + key.removeprefix("RFX-RECAP-")       # utm_content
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
                      rendered={lbl: with_cta(tier, lbl, text, recap)
                                for lbl in ([channel_label(tier, i) for i in iids] or ["X", "LinkedIn"])})
        return result
    if not iids:
        result.update(status="no-channels", reason="integration_ids_for(reflex) is empty")
        return result
    result.update(_publish(tier, iids, source_id=key, png=(best or {}).get("image_png"),
                           alt=alt, parts_for=lambda lbl: with_cta(tier, lbl, text, recap), mode=mode,
                           source_type="reflex_recap", dedupe=dedupe))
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
        raw = request.get_json(force=True, silent=True) or {}
        if drafts.is_request(raw):              # videos waiting for review on GTM's board
            return "", 204 if not video_cloud.enabled() or drafts.handle(raw) else 503
        if inbox.is_fetch(raw):                 # GTM's board asks for new comments
            return "", 204 if not video_cloud.enabled() or inbox.handle(raw) else 503
        if video_cloud.is_switch(raw):          # a channel was paused or switched on again on GTM's board
            if video_cloud.enabled():
                video_cloud.tick(wait_s=90)
            return "", 204
        if video_cloud.is_video(raw):           # GTM's videos share Reflex's topic
            if not video_cloud.enabled():
                _log("video_ignored", reason="GTM_VIDEO_BUCKET unset")
                return "", 204
            return "", 204 if video_cloud.handle(raw) else 503
        try:
            r = process_event(raw,
                              tier=tier, dedupe=dedupe, mode=mode, dry_run=dry_run)
            _log("processed", **r)
            if r.get("status") == "posted":
                video_cloud.signal_posted()
        except Exception as e:  # noqa: BLE001 — a crash here must still ack
            _log("push_handler_crash", error=str(e)[:400])
        return "", 204

    @app.post("/videos")
    def videos():  # noqa: ANN202 - Cloud Scheduler: links, failures, waiting videos, clips to delete
        if video_cloud.enabled():
            start = time.monotonic()
            video_cloud.tick(wait_s=90)
            posts_status.credentials()
            drafts.tick(540 - (time.monotonic() - start))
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
