"""Per-channel dispatch helpers shared by bin/daily.py and bin/post.py.

Implements the per-channel imagery policy from docs/robotics.md:
each channel a post fans out to can attach a different `image[]` (or none),
while the composed text is identical. Content is composed once; only media
differs per Postiz call.
"""
from __future__ import annotations

import re
from pathlib import Path

from .config_loader import Tier, load_tier
from .funnel import tag_links
from .handles import resolve_handle
from .imagery import auto_media
from .recipes import PostBundle
from .sources.factory import build_source
from .thread import length_fn_for_channel, max_chars_for_channel

_URL_RE = re.compile(r"https?://\S+")


def channel_label(tier: Tier, iid: str) -> str:
    """Human channel name ("X", "LinkedIn") for an integration id. Branch tiers
    inherit channels from the parent, so walk up the parent chain to resolve."""
    t: Tier | None = tier
    while t is not None:
        raw = t.raw
        if iid == raw.get("CHANNEL_X_PRIMARY"):
            return "X"
        if iid == raw.get("CHANNEL_LINKEDIN"):
            return "LinkedIn"
        for k, v in raw.items():
            if k.startswith("CHANNEL_") and v == iid:
                return k.replace("CHANNEL_", "").replace("_", " ").title()
        t = load_tier(t.parent_id) if t.parent_id else None
    return f"channel:{iid[:8]}"


def deep_link_from_text(text: str) -> str | None:
    """Find the funnel deep link in the post text. Prefer an arboryx.ai URL (the
    funnel destination) over any other URL an LLM rewrite may have slipped in;
    fall back to the last URL, since the deep link is appended last."""
    urls = [u.rstrip(").,") for u in _URL_RE.findall(text or "")]
    for u in urls:
        if "arboryx.ai" in u:
            return u
    return urls[-1] if urls else None


def attach_media(client, tier, source_type: str, source_id: str,
                 parts: list[str], text: str, *, kind: str = "card"
                 ) -> tuple[list[dict], list[Path]]:
    """Media for an 'attach' channel (e.g. LinkedIn): run the imagery ladder in
    force-attach mode — prefers the destination's per-card og:image PNG, falling
    back to the entity graph — then upload to Postiz. Returns (uploaded, local
    paths); the caller deletes the local paths after a successful post. ([], [])
    if nothing resolves (caller degrades to link_card). Never raises.

    kind="graph" (docs/robotics.md) routes to the standalone catalyst-graph
    image instead of the card — see imagery.auto_media."""
    ctx: dict = {}
    dl = deep_link_from_text(text)
    if dl:
        ctx["deep_link"] = dl
    if source_type in ("cards_json", "firestore_cards", "simmer_api", "ripple") and tier.sources:
        try:
            ctx["card"] = build_source(tier.sources[0], tier).get(source_id)
        except Exception:  # noqa: BLE001
            pass
    bundle = PostBundle(text=text, source_type=source_type, source_id=source_id,
                        parts=parts, context=ctx)
    try:
        paths = auto_media(tier, bundle, "single", force_attach=True, kind=kind)
    except Exception:  # noqa: BLE001
        return [], []
    out, locals_ = [], []
    for p in paths:
        try:
            up = client.upload(Path(p))
            if up.get("id") and up.get("path"):
                out.append({"id": up["id"], "path": up["path"]})
                locals_.append(Path(p))
        except Exception:  # noqa: BLE001
            pass
    return out, locals_


def channel_media(client, tier, label: str, *, source_type: str, source_id: str,
                  parts: list[str], text: str, base_media: list[dict],
                  attach_cache, kind: str = "card"):
    """Resolve the media list for ONE channel per its imagery policy.

    Returns (media_list, attach_cache). attach_cache (a dict {media, paths})
    memoizes the upload across channels — pass it back in. Shared across
    channels because the resolved image never depends on WHICH channel is
    asking, only on `kind` (card vs. graph — docs/robotics.md), and a run
    only ever processes one kind at a time.
    `cleanup_attach(attach_cache)` deletes the downloaded local files after a
    successful post.
    """
    policy = tier.imagery_policy.get(label.lower())
    if policy == "link_card" and deep_link_from_text(text) is None:
        policy = "attach"  # never post a naked link_card with no link
    if policy == "link_card":
        return [], attach_cache
    if policy == "attach":
        if attach_cache is None:
            media, locals_ = attach_media(client, tier, source_type, source_id,
                                          parts, text, kind=kind)
            attach_cache = {"media": media, "paths": locals_}
        return (attach_cache.get("media") or []), attach_cache
    return base_media, attach_cache  # legacy single-decision behavior


def cleanup_attach(attach_cache) -> None:
    """Delete the local attach images downloaded for this post (call after a
    successful publish so data/imagery_cache doesn't accumulate one-shot PNGs)."""
    if isinstance(attach_cache, dict):
        for p in attach_cache.get("paths") or []:
            try:
                Path(p).unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass


def tier_has_channel_policy(tier) -> bool:
    return bool(getattr(tier, "imagery_policy", None))


_ctx_cache: dict[str, str] = {}   # source_id → card context text (for handle guard)


def _card_context(card: dict) -> str:
    """Compact domain-signal text for a card: headline + subtitle + every entity
    name + relationship verbs. Used to sanity-check a resolved LinkedIn org
    against what the card is actually about."""
    bits = [str(card.get("headline") or ""), str(card.get("subtitle") or "")]
    bits += [str(e.get("name") or "") for e in (card.get("entities") or [])
             if isinstance(e, dict)]
    for r in (card.get("relationships") or []):
        if isinstance(r, dict):
            bits += [str(r.get("rel") or ""), str(r.get("to") or "")]
    return " ".join(b for b in bits if b)


def _entities_for(tier, source_type: str, source_id: str) -> list:
    """Primary subject entities of the item (relationship-weighted), so @mentions
    feature the event's actual subject rather than whichever entity is listed
    first. Side effect: memoizes the card's context text for the handle guard."""
    if source_type not in ("cards_json", "firestore_cards", "simmer_api", "ripple") or not tier.sources:
        return []
    try:
        from .composer import primary_entities
        card = build_source(tier.sources[0], tier).get(source_id)
        _ctx_cache[source_id] = _card_context(card)
        if source_type == "ripple":      # the chain's companies (far one only if reported/cited)
            from .ripple import tag_entities
            return tag_entities(card)
        return primary_entities(card)
    except Exception:  # noqa: BLE001
        return []


def _tier_cfg(tier, key: str, default: str) -> str:
    """Read a tier.config value, walking up the parent chain (like imagery_policy)."""
    t = tier
    while t is not None:
        if key in t.raw and t.raw[key] != "":
            return t.raw[key]
        t = load_tier(t.parent_id) if t.parent_id else None
    return default


def entity_tags(tier, label: str, entities: list, *, context: str = "") -> list[str]:
    """Per-channel tags for the subject entities, per ENTITY_TAG_MODE:
    prefer_handle (default) | handle_only | cashtag_only | both.
      - @handle: resolved via handles.resolve_handle (card-embedded → endpoint →
        store), gated by HANDLE_INJECTION. Per channel.
      - $TICKER cashtag: gated by CASHTAGS_ENABLED, and ONLY for entities that
        carry a stock ticker (public companies) — never a $ before every name.
    """
    mode = str(_tier_cfg(tier, "ENTITY_TAG_MODE", "prefer_handle")).lower()
    handles_on = str(_tier_cfg(tier, "HANDLE_INJECTION", "false")).lower() == "true"
    cash_on = str(_tier_cfg(tier, "CASHTAGS_ENABLED", "true")).lower() == "true"
    try:
        max_tags = int(_tier_cfg(tier, "MAX_ENTITY_TAGS", "2"))
    except ValueError:
        max_tags = 2

    tags: list[str] = []
    for e in entities:
        if len(tags) >= max_tags:
            break
        h = resolve_handle(e, label, tier=tier) if handles_on else None
        # LinkedIn only renders a REAL mention from the URN token
        # `@[Name](urn:li:organization:<id>)`; a bare `@slug` is dead text. Turn
        # the verified slug into that token via the LinkedIn API. Fail closed:
        # no URN → drop the tag (never emit a broken/dead mention). X keeps @slug.
        if h and label.lower() == "linkedin":
            from .linkedin_urn import to_mention
            ename = e.get("name") if isinstance(e, dict) else None
            h = to_mention(h, ename, context=context, entity_name=ename)
        ticker = e.get("ticker") if isinstance(e, dict) else None
        # Cashtags only work for US-style ALPHA tickers ($NVDA, $SHA). Skip
        # numeric/foreign codes like FANUC's TSE 6954 → "$6954" is meaningless.
        cash = (f"${ticker.upper()}"
                if (cash_on and ticker and re.fullmatch(r"[A-Za-z]{1,6}", ticker))
                else None)
        if mode == "handle_only":
            candidates = [h]
        elif mode == "cashtag_only":
            candidates = [cash]
        elif mode == "both":
            candidates = [h, cash]
        else:  # prefer_handle
            candidates = [h or cash]
        for c in candidates:
            if c and c not in tags and len(tags) < max_tags:
                tags.append(c)
    return tags


def channel_parts(tier, label: str, *, source_type: str, source_id: str,
                  parts: list[str], entities_cache):
    """Per-channel post parts: the body is identical across channels; we append
    the channel's entity tags (@handles and/or $cashtags per ENTITY_TAG_MODE)
    right after the hashtags — whichever paragraph of parts[0] carries them,
    not necessarily the first. A card post's body+hashtags IS paragraph 0; a
    graph post's dependency-map has an extra entity-list paragraph before its
    hashtag/outlook line, so anchoring on "first paragraph" landed tags before
    the hashtags instead of after. parts[0] also has a hook paragraph and (if a
    deep link was appended) a link paragraph AFTER the hashtags, so anchoring
    on "last paragraph" is equally wrong — hence finding the hashtag paragraph
    itself rather than guessing a fixed position.

    parts[0] already arrived pre-sized to the channel's limit (split_for_
    thread ran before this). Tags are added ONE AT A TIME, only if the result
    still fits that same limit — otherwise a tag pushes an already-at-budget
    X part over 280 and X rejects the whole post with "post is too long"
    (real incident: a 256-char part + " @SchaefflerGroup @HexagonAB" landed
    at 284). LinkedIn's 3000-char ceiling means this never bites there; the
    per-tag check just costs nothing when there's plenty of headroom.

    X's own HTML round-trip inflates a `\n\n` paragraph break into extra
    blank lines somewhere in Postiz's editor pipeline (LinkedIn doesn't show
    this) — collapse to a single `\n` for X specifically rather than try to
    fix a third party's converter.

    Returns (parts, entities_cache) — entities_cache memoizes the subject-
    entity lookup across channels."""
    if entities_cache is None:
        entities_cache = _entities_for(tier, source_type, source_id)
    ctx = _ctx_cache.get(source_id, "")
    tags = entity_tags(tier, label, entities_cache, context=ctx) if entities_cache else []
    new_parts = list(parts)
    if tags and parts:
        limit = max_chars_for_channel(label)
        lf = length_fn_for_channel(label)   # X: Postiz's own counter (emoji, ↳ →, full URL)
        # The hashtag paragraph is usually in part 0, but a thread split (X's
        # 280) can push it into a later part — tag whichever part carries it.
        pi = next((n for n, p in enumerate(parts)
                   if any("#" in q for q in p.split("\n\n"))), 0)
        pt = parts[pi]
        paras = pt.split("\n\n")
        idx = next((i for i, p in enumerate(paras) if "#" in p), 0)
        fitted: list[str] = []
        for t in tags:
            if lf(pt + "".join(" " + x for x in fitted + [t])) <= limit:
                fitted.append(t)
        if fitted:
            paras[idx] = f"{paras[idx].rstrip()} {' '.join(fitted)}"
            new_parts[pi] = "\n\n".join(paras)
    # UTM-tag our own links AFTER tag fitting: fitting measures raw length and
    # X counts any URL as 23 chars, so the longer URL can't break that budget.
    lf, limit = length_fn_for_channel(label), max_chars_for_channel(label)
    tagged = [tag_links(tier, label, p, content=source_type) for p in new_parts]
    # Postiz counts a link's FULL raw length (UTM query included) on X, not t.co's
    # 23 — a part that fit before tagging can land over 280 ("post is too long",
    # real incident: 211 -> 321). Keep the plain link for any part the UTM pushes over.
    new_parts = [t if lf(t) <= limit else p for t, p in zip(tagged, new_parts)]
    if label.upper() == "X":
        new_parts = [re.sub(r"\n{2,}", "\n", p) for p in new_parts]
    return reply_link_parts(tier, label, new_parts), entities_cache


def reply_link_parts(tier, label: str, parts: list[str]) -> list[str]:
    """X growth pattern: main tweet = native text+image (no URL), deep link goes
    in a self-reply. External-link posts are X's weakest format; a native image
    with the link one reply down keeps distribution AND the click path.

    Gated per tier by X_REPLY_LINK="true" and applied to the X channel only.
    COSTS A SECOND X WRITE (~$0.20) — the reply is its own API call. No-op when
    the text has no deep link or the post is already a thread."""
    if label.lower() != "x":
        return parts
    if str(_tier_cfg(tier, "X_REPLY_LINK", "false")).lower() != "true":
        return parts
    if not parts or len(parts) != 1:
        return parts
    link = deep_link_from_text(parts[0])
    if not link:
        return parts
    body = parts[0].replace(link, "").rstrip()
    if not body:
        return parts
    return [body, link]
