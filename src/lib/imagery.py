"""Auto-imagery — decide and produce a post image automatically.

Strategy ladder (first hit wins):

1. **Explicit media** — frontmatter `media:` or `--media` flag from the user.
   Never overridden.

2. **KG card screenshot** — when `tier.config` sets `KG_CARD_URL_TEMPLATE`
   (e.g. `https://robotics.arboryx.ai/cards/{source_id}`) and Playwright is
   installed. Captures the rendered card from the branch's frontend. Best
   for catalyst-anchored posts.

3. **Branded PIL card** — for `sector-digest` and `event` recipes (and any
   `single` post where we infer a sector). Renders a 1200×675 JPEG with
   sector color band, headline, sector tag, and `arboryx.ai` footer.

4. **Skip-because-X-renders-link-card** — if the post text contains a non-
   arboryx URL, X already auto-renders the link's og:image as a card on the
   tweet itself. Returning [] here avoids fighting that.

5. **LLM-generated image** (DALL-E 3) — opt-in via `IMAGERY_GENERATE=true`.
   Uses an LLM-derived prompt from the post text. Cached by prompt hash.

6. **No image** — better than a wrong image.

Optionally an LLM router runs ahead of the rules to bump priority based on
the post's content (set `IMAGERY_LLM_ROUTER=true`). The router only reorders
or skips strategies — it doesn't bypass user-supplied media.

All generated/downloaded images cache to `data/imagery_cache/` keyed on
content hashes so repeated calls are free.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests
from PIL import Image, ImageDraw, ImageFont

from . import card_images
from .card_to_graph import card_to_graph_spec
from .config_loader import Tier
from .funnel import let_platform_render_link_card
from .imagery_graph import GraphSpec, extract_graph, render_graph
from .llm import chat as llm_chat, generate_image as llm_generate_image
from .recipes import PostBundle
from .watermark import apply_watermark


REPO_ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = REPO_ROOT / "data" / "imagery_cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# Sector → (background hex, accent hex). Used for branded cards.
SECTOR_PALETTE: dict[str, tuple[str, str]] = {
    "Robotics":            ("#1F2937", "#5A8DEE"),
    "Crypto":              ("#1A1A2E", "#F4B400"),
    "AI Stack":            ("#1B1538", "#A06FE3"),
    "Space & Defense":     ("#0E1A3A", "#7AA8FF"),
    "Power & Energy":      ("#0F2A1F", "#2BB673"),
    "Strategic Minerals":  ("#2A1A0E", "#C16A3F"),
}
DEFAULT_PALETTE = ("#0F1B2D", "#3F8AF0")
TEXT_COLOR = "#F5F7FA"
SUB_COLOR = "#A8B0BD"

# Domains whose URLs in post text should NOT trigger the "X auto-card"
# skip — they're our own and X won't render a useful card for them.
OWN_DOMAINS = {"arboryx.ai", "robotics.arboryx.ai"}


def auto_media(tier: Tier, bundle: PostBundle, recipe_name: str,
               *, force_attach: bool = False, kind: str = "card") -> list[Path]:
    """Pick imagery for a bundle. Returns [] if no good option.

    force_attach=True is used by the per-channel policy (e.g. LinkedIn 'attach'):
    it skips the link-card decision and, for a card-anchored post, prefers the
    destination's server-rendered og:image (the per-card PNG) over the entity
    graph — the same image the link card would show, downloaded and attached.

    kind="graph" (docs/robotics.md) is a STANDALONE post about the entity
    dependency map — never the card image, never a fallback branded card. It
    short-circuits the whole ladder: no graph rendered yet -> no image -> the
    caller (bin/daily.py --kind graph) skips the post, same fail-closed
    contract as a card tier requires_render()."""
    # 1. Explicit media wins
    if bundle.media_paths:
        return bundle.media_paths

    ctx = bundle.context or {}

    if kind == "ripple" and ripple_image_source(tier) == "render":
        try:
            img = _ripple_chain_image(tier, ctx)
        except Exception as e:  # noqa: BLE001 — a failed drawing must not abort the run
            print(f"    [warn] ripple image render CRASHED (systemic?): {e}", file=sys.stderr)
            ctx["_render_error"] = str(e)      # daily.py: a crash is a system fault, not a bad card
            img = None
        return [img] if img else []
    if kind in ("graph", "ripple"):
        graph = _og_graph_image(tier, bundle.source_id, ctx, kind=kind)
        return [graph] if graph else []

    # 1b. Simmer (Facades): the per-product Cloud Run screenshot service is the
    #     ONLY image source for a simmer_api post. It either snaps the live board
    #     crop or the post goes out text-only — never the KG-graph / LLM ladder
    #     below (wrong content, and slow).
    if bundle.source_type == "simmer_api":
        snap = _simmer_snap(tier, bundle, ctx)
        return [snap] if snap else []

    # 1c. Matrix (Facades): same rule, its own per-product Cloud Run screenshot
    #     service, but multi-view (engine_pick/strategy_grid/bias_chip/
    #     walls_chip/win_eval_grid) since Matrix has several post moments.
    if bundle.source_type == "matrix_api":
        snap = _matrix_snap(tier, bundle, ctx)
        return [snap] if snap else []

    # 2. Deep-link funnel — when a deep link was injected into the post text
    #    and the tier opts in to LET_PLATFORM_RENDER_LINK_CARD (default true),
    #    skip our image entirely so the platform (X) auto-renders the
    #    destination's og:image as a clickable link card. Skipped when a channel
    #    policy forces attach (LinkedIn — link previews don't get the big view).
    if not force_attach and ctx.get("deep_link") and let_platform_render_link_card(tier):
        return []

    # 2b. Attach path — prefer the destination's own per-card og:image PNG.
    if force_attach and ctx.get("deep_link"):
        og = _og_card_image(ctx, tier)
        if og:
            return [og]
        if card_images.on_demand(tier):
            return []        # on-demand tier: the REAL card image or nothing — no substitute ladder

    # Optional LLM router — reorders strategies, doesn't bypass user media
    forced_strategy = _llm_pick_strategy(bundle, recipe_name) if _llm_router_on() else None
    if forced_strategy == "none":
        return []

    # 3. KG card screenshot — content-anchored, beats X's link card
    #    (Playwright; dormant unless KG_CARD_URL_TEMPLATE + Playwright wired)
    kg = _kg_card(tier, bundle.source_id, ctx)
    if kg:
        return [kg]

    # 4. Structured-card → entity graph (NO LLM; cheap path).
    #    For tier-2 catalyst posts where cards.json carries entities + relationships.
    if recipe_name in ("single", "event"):
        struct = _entity_graph_from_card_data(tier, bundle, ctx)
        if struct:
            return [struct]

    # 5. LLM-extracted entity graph — fallback when no structured card found.
    if recipe_name in ("single", "event"):
        graph = _entity_graph(tier, bundle, ctx)
        if graph:
            return [graph]

    # 4. External URL present → let X auto-render the source's link card
    #    (its og:image + headline is more informative than a generic brand card).
    if _has_external_url(bundle.text):
        return []

    # 5. Branded card for digests / events without graph-worthy structure /
    #    sector-tagged singles where the graph extractor declined.
    if recipe_name in ("sector-digest", "event") or _has_sector(ctx, bundle.text):
        card = _branded_card(tier, bundle, ctx)
        if card:
            return [card]

    # 6. LLM-generated (Gemini, default-on; disable with IMAGERY_GENERATE=false).
    #    Only reached when nothing earlier fired — most posts won't get here.
    if os.getenv("IMAGERY_GENERATE", "true").lower() == "true":
        gen = _generate_image(bundle, ctx)
        if gen:
            return [gen]

    # 7. None
    return []


def _simmer_snap(tier: Tier, bundle: PostBundle, ctx: dict) -> Path | None:
    """POST {symbol, expiry, state} to the per-product screenshot Cloud Run
    (CARD_RENDER_PROVIDER=simmer_snap, SIMMER_SNAP_URL) and cache the PNG crop
    of the Simmer board. Private service → OIDC token from
    GOOGLE_APPLICATION_CREDENTIALS for a *.run.app host. Never raises; None on
    any failure so the post still goes out (text-only) rather than being lost."""
    raw = getattr(tier, "raw", {}) or {}
    if str(raw.get("CARD_RENDER_PROVIDER", "")).strip().lower() != "simmer_snap":
        return None
    url = str(raw.get("SIMMER_SNAP_URL") or os.getenv("SIMMER_SNAP_URL") or "").strip()
    card = ctx.get("card") or {}
    symbol = (card.get("symbol") or "").upper()
    if not url or not symbol:
        return None
    out = CACHE_DIR / f"simmer_snap_{_hash(bundle.source_id or symbol)}.png"
    if out.is_file() and out.stat().st_size > 0:
        return out
    payload = {
        "symbol": symbol,
        "expiry": card.get("expiry") or "",
        "state": card.get("state") or "",
    }
    # Ledger path: EdgeLane froze the card's HTML at event time. The snap service
    # renders THAT with set_content (no callback into EdgeLane, no chance of
    # photographing a later state). Legacy path (no html): it loads /simmer/snap.
    html = card.get("_snap_html") or ""
    if html:
        payload["html"] = html
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "simmer-poster/1.0"}
    try:
        from .sources.simmer_source import _oidc_token
        from urllib.parse import urlsplit
        if ".run.app" in url:
            p = urlsplit(url)
            tok = _oidc_token(f"{p.scheme}://{p.netloc}")
            if tok:
                headers["Authorization"] = f"Bearer {tok}"
        r = requests.post(url, data=body, headers=headers, timeout=45)
        if r.status_code >= 400 or not r.content:
            return None
        out.write_bytes(r.content)
        return out
    except Exception:  # noqa: BLE001
        return None


def _matrix_snap(tier: Tier, bundle: PostBundle, ctx: dict) -> Path | None:
    """POST {symbol, expiry, state, view} to the per-product screenshot Cloud
    Run (CARD_RENDER_PROVIDER=matrix_snap, MATRIX_SNAP_URL) and cache the PNG
    crop for the given moment's view (src/lib/sources/matrix_source.py::
    STATE_VIEW maps state -> view). Private service -> OIDC token, same as
    _simmer_snap. Never raises; None on any failure so the post still goes out
    (text-only) rather than being lost."""
    raw = getattr(tier, "raw", {}) or {}
    if str(raw.get("CARD_RENDER_PROVIDER", "")).strip().lower() != "matrix_snap":
        return None
    url = str(raw.get("MATRIX_SNAP_URL") or os.getenv("MATRIX_SNAP_URL") or "").strip()
    card = ctx.get("card") or {}
    symbol = (card.get("symbol") or "").upper()
    if not url or not symbol:
        return None
    from .sources.matrix_source import STATE_VIEW
    state = card.get("state") or ""
    html = card.get("_snap_html") or ""
    if html:
        # Ledger path: EdgeLane froze the card's HTML at the moment of the event
        # (including pick_result / daily_recap, carded from THAT pick). The snap
        # service renders it as-is — it never calls back into EdgeLane.
        view = card.get("_snap_view") or STATE_VIEW.get(state) or "engine_pick"
    elif state in STATE_VIEW:
        view = STATE_VIEW[state]          # legacy: snap service loads /matrix/snap
    else:
        # No stored HTML and no live crop for this state (e.g. pick_result):
        # defaulting to "engine_pick" would attach the CURRENT pick to a post
        # about a different, already-closed one — worse than no image.
        return None
    key = (card.get("event_id") or bundle.source_id or symbol) + view
    out = CACHE_DIR / f"matrix_snap_{_hash(key)}.png"
    if out.is_file() and out.stat().st_size > 0:
        return out
    payload = {
        "symbol": symbol,
        "expiry": card.get("expiry") or "",
        "state": card.get("state") or "",
        "view": view,
    }
    if html:
        payload["html"] = html
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "matrix-poster/1.0"}
    try:
        from .sources.simmer_source import _oidc_token  # shared OIDC helper
        from urllib.parse import urlsplit
        if ".run.app" in url:
            p = urlsplit(url)
            tok = _oidc_token(f"{p.scheme}://{p.netloc}")
            if tok:
                headers["Authorization"] = f"Bearer {tok}"
        r = requests.post(url, data=body, headers=headers, timeout=45)
        if r.status_code >= 400 or not r.content:
            return None
        out.write_bytes(r.content)
        return out
    except Exception:  # noqa: BLE001
        return None


def _og_card_image(ctx: dict, tier: Tier | None = None) -> Path | None:
    """Download the deep-link page's og:image (the destination's server-rendered
    per-card PNG) into the imagery cache and return its path, or None.

    The page's og:image URL carries a `?g=<generation>` cache-buster, so we fetch
    the page first to read the *current* URL rather than guessing the path (the
    bare `/card-img/<id>.png` without the buster 404s). Cached by the full URL, so
    a regenerated card (new generation) re-downloads automatically."""
    link = ctx.get("deep_link")
    if not link:
        return None
    try:
        import re as _re
        from .ckg_image import fetch_bytes, fetch_png

        # CKG draws /card-img/<id>.png ON DEMAND now (cold ~13-15 s, then cached): ask for it by id
        # when the tier gives the URL template, and wait/retry instead of giving up on one slow reply.
        card = ctx.get("card") if isinstance(ctx.get("card"), dict) else {}
        cid = (card.get("card_id") or card.get("id") or "") or link.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
        template = str((tier.raw if tier is not None else {}).get("KG_CARD_IMG_URL_TEMPLATE", "") or "").strip()
        if template and cid and _re.fullmatch(r"[A-Za-z0-9_-]{1,80}", str(cid)):   # id goes into a URL path
            img_url = template.format(card_id=cid)
            # the route always serves CURRENT data: key the local copy by hour, never forever
            out = CACHE_DIR / f"card_og_{_hash(img_url)}_{datetime.now(timezone.utc):%Y%m%d%H}.png"
        else:
            html = (fetch_bytes(link, attempts=3, timeout=30, label="card page") or b"").decode("utf-8", "ignore")
            m = _re.search(r'property=["\']og:image["\']\s+content=["\']([^"\']+)["\']', html)
            if not m:
                return None
            img_url = m.group(1)
            # Backup path only: follow the page's image link ONLY if it stays on our own site
            # (https, same host as the card link or an arboryx.ai host) — never an arbitrary/internal URL.
            from urllib.parse import urlparse
            host, link_host = (urlparse(img_url).hostname or "").lower(), (urlparse(link).hostname or "").lower()
            if urlparse(img_url).scheme != "https" or not (host == link_host or host == "arboryx.ai" or host.endswith(".arboryx.ai")):
                return None
            out = CACHE_DIR / f"card_og_{_hash(img_url)}.png"
        if out.exists() and out.stat().st_size > 1000:
            return out
        data = fetch_png(img_url, label="card image")
        if data is None:
            return None  # every attempt failed: the caller must NOT post imageless
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        return out
    except Exception:  # noqa: BLE001 — degrade to the next ladder step / skip
        return None


def ripple_image_source(tier: Tier) -> str:
    """RIPPLE_IMAGE_SOURCE: "bucket" (default — CKG's pre-rendered poster under
    RENDER_GCS_MINI_PREFIX) or "render" (the poster draws a chain-only mini graph itself)."""
    return str(tier.raw.get("RIPPLE_IMAGE_SOURCE", "bucket") or "bucket").strip().lower()


def _ripple_chain_image(tier: Tier, ctx: dict) -> Path | None:
    """Draw the catalyst's mini graph in CKG's poster style (src/lib/ripple_image.py);
    None if the card has nothing drawable."""
    from . import ripple
    from .ripple_image import RENDER_VERSION, render_card_graph
    card = ctx.get("card")
    if not isinstance(card, dict):
        return None
    chain = ripple.pick_chain(card)
    counts: dict = {}
    try:   # node size = connections, from the sector graph doc (same source as the site)
        from .sources.factory import build_source
        src = build_source(tier.sources[0], tier)
        counts = src.graph_edge_counts() if hasattr(src, "graph_edge_counts") else {}
    except Exception:  # noqa: BLE001 — fall back to the card's own degree
        counts = {}
    names = [e.get("name") for e in (card.get("entities") or []) if isinstance(e, dict)]
    key = _hash(json.dumps([RENDER_VERSION, card.get("card_id"), card.get("headline"), card.get("date"),
                            [(e.get("from"), e.get("to"), e.get("rel"), round(ripple._num(e.get("confidence")), 2),
                              e.get("evidence_type"), e.get("status"), e.get("in_story"))
                             for e in (card.get("relationships") or []) if isinstance(e, dict)],
                            [(n, counts.get(n)) for n in names]], sort_keys=True, default=str))
    out = CACHE_DIR / f"ripple_{key}.png"
    if out.exists() and out.stat().st_size > 5000:
        return out
    ok = render_card_graph(card, out, chain=chain, edge_counts=counts,
                           sector=(tier.raw.get("SECTORS", "").split(",")[0].strip() or "Robotics").title())
    return out if ok else None


def _og_graph_image(tier: Tier, card_id: str, ctx: dict, kind: str = "graph") -> Path | None:
    """Download the entity-subgraph PNG for this card (docs/robotics.md) —
    the second image attached alongside the card on channels whose
    GRAPH_IMAGE_POLICY is "second_image". None if the graph isn't rendered yet
    (fail closed, same contract as card_images.has_graph — never an error) or
    if the card is too sparse to draw a useful graph (<3 entities, per the
    doc's recommended floor)."""
    card = ctx.get("card")
    if isinstance(card, dict) and len(card.get("entities") or []) < 3:
        return None
    ripple = kind == "ripple"          # mini-graph poster (RENDER_GCS_MINI_PREFIX)
    if not (card_images.has_mini(tier, card_id) if ripple else card_images.has_graph(tier, card_id)):
        return None
    template = (tier.raw.get("KG_MINI_URL_TEMPLATE") or tier.raw.get("KG_GRAPH_URL_TEMPLATE", "")).strip() \
        if ripple else tier.raw.get("KG_GRAPH_URL_TEMPLATE", "").strip()
    if not template:
        return None
    try:
        url = template.format(card_id=card_id)
    except (KeyError, IndexError):
        return None
    # The graph URL is stable per card_id and the object is overwritten in
    # place on every re-render, so a URL-keyed cache serves stale images
    # forever (ROB-101726-005 went out edge-less). Key on the GCS generation,
    # and read the bytes from GCS pinned to that generation (not the cacheable
    # public URL). GCS unreachable -> fall back to the URL, never cached.
    base = f"{'mini' if ripple else 'graph'}_og_{_hash(url)}"
    blob = card_images.graph_blob(tier, card_id, kind="minis" if ripple else "graphs")
    gen, fetch = blob if blob else (None, None)
    out = CACHE_DIR / f"{base}_{gen or 'nogen'}.png"
    if gen and out.exists() and out.stat().st_size > 1000:
        return out
    try:
        data = fetch() if fetch else None
        if data is None:
            from .ckg_image import fetch_png     # CKG draws it on demand: wait + retry (cold start ~15 s)
            data = fetch_png(url, label="graph image")
            if data is None:
                return None
        if not (data[:8].startswith(b"\x89PNG") or data[:2] == b"\xff\xd8"):
            return None  # not a real image (e.g. a "not found" html body)
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        for old in CACHE_DIR.glob(f"{base}*.png"):  # stale generations + legacy un-versioned file
            if old != out:
                old.unlink(missing_ok=True)
        out.write_bytes(data)
        return out
    except Exception:  # noqa: BLE001 — degrade to card-only attach
        return None


# ---------- Strategy: KG screenshot ----------

def _kg_card(tier: Tier, source_id: str, ctx: dict) -> Path | None:
    template = tier.raw.get("KG_CARD_URL_TEMPLATE", "").strip()
    if not template:
        return None
    try:
        url = template.format(source_id=source_id, **ctx)
    except (KeyError, IndexError):
        return None
    out = CACHE_DIR / f"kg_{_hash(url)}.jpg"
    if out.exists():
        return out
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        if _debug():
            print("[imagery] Playwright not installed; KG screenshot skipped", file=sys.stderr)
        return None
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                page = browser.new_page(viewport={"width": 1200, "height": 675})
                page.goto(url, wait_until="networkidle", timeout=15000)
                page.screenshot(path=str(out), type="jpeg", quality=88)
            finally:
                browser.close()
        return out
    except Exception as e:
        if _debug():
            print(f"[imagery] KG screenshot failed for {url}: {e}", file=sys.stderr)
        return None


# ---------- Strategy: structured card → entity graph (no LLM) ----------

def _entity_graph_from_card_data(tier: Tier, bundle: PostBundle, ctx: dict) -> Path | None:
    """Render an entity-impact graph from a curated card dict (cards.json
    shape) carried in `ctx['card']`. Skips the LLM extraction step entirely.
    Returns None when no card data is present so the caller can fall through.
    """
    card = ctx.get("card")
    if not isinstance(card, dict):
        return None
    cache_key = _hash(f"struct|{tier.id}|{bundle.source_id}")
    out = CACHE_DIR / f"graph_{cache_key}.jpg"
    if out.exists():
        return out
    sector = ctx.get("sector") or _infer_sector(bundle.text) or ""
    spec = card_to_graph_spec(card, sector=sector)
    if not spec:
        return None
    palette = SECTOR_PALETTE.get(sector, DEFAULT_PALETTE)
    if not render_graph(spec, palette, out):
        return None
    return out


# ---------- Strategy: entity-impact graph (LLM-extracted fallback) ----------

def _entity_graph(tier: Tier, bundle: PostBundle, ctx: dict) -> Path | None:
    """Extract primary + direct/indirect impact entities from the post and
    render them as an edge-drawn graph. Returns None if the LLM can't extract
    a meaningful spec, in which case the caller falls through."""
    cache_key = _hash(f"graph|{bundle.source_id}|{bundle.text[:300]}")
    out = CACHE_DIR / f"graph_{cache_key}.jpg"
    if out.exists():
        return out
    spec = extract_graph(bundle.text, ctx)
    if not spec:
        return None
    sector = ctx.get("sector") or _infer_sector(bundle.text) or _llm_infer_sector(bundle.text) or ""
    palette = SECTOR_PALETTE.get(sector, DEFAULT_PALETTE)
    spec.sector = sector or spec.sector
    if not render_graph(spec, palette, out):
        return None
    return out


# ---------- Strategy: branded PIL card ----------

def _branded_card(tier: Tier, bundle: PostBundle, ctx: dict) -> Path | None:
    sector = (
        ctx.get("sector")
        or _infer_sector(bundle.text)
        or _llm_infer_sector(bundle.text)
        or ""
    )
    bg, accent = SECTOR_PALETTE.get(sector, DEFAULT_PALETTE)

    title = (ctx.get("title") or _first_sentence(bundle.text) or "Arboryx").strip()
    subtitle = (ctx.get("subtitle") or sector or "Arboryx · deep-tech catalysts").strip()
    headlines = ctx.get("headlines") or []

    cache_key = _hash(f"{sector}|{title}|{subtitle}|{'|'.join(headlines)}")
    out = CACHE_DIR / f"card_{cache_key}.jpg"
    if out.exists():
        return out

    W, H = 1200, 675
    img = Image.new("RGB", (W, H), bg)
    draw = ImageDraw.Draw(img)

    # Left accent band
    band_w = 16
    draw.rectangle([0, 0, band_w, H], fill=accent)

    fonts = _load_fonts()
    margin = 80
    left = band_w + margin
    max_text_w = W - left - margin

    # Sector tag (small caps, top)
    tag = (sector or "ARBORYX").upper()
    draw.text((left, margin), tag, fill=accent, font=fonts["tag"])

    # Headline (wrapped, large)
    head_y = margin + 64
    wrapped = _wrap(title, fonts["head"], max_text_w, draw)
    for line in wrapped[:3]:
        draw.text((left, head_y), line, fill=TEXT_COLOR, font=fonts["head"])
        head_y += 70

    # Subtitle (wrapped, dimmer)
    if subtitle and subtitle != title:
        sub_lines = _wrap(subtitle, fonts["sub"], max_text_w, draw)
        head_y += 12
        for line in sub_lines[:2]:
            draw.text((left, head_y), line, fill=SUB_COLOR, font=fonts["sub"])
            head_y += 36

    # Headlines bullet list (digest only)
    if headlines:
        bullet_y = head_y + 30
        for h in headlines[:3]:
            line = f"·  {h}"[:90]
            draw.text((left, bullet_y), line, fill=SUB_COLOR, font=fonts["body"])
            bullet_y += 36

    # Footer brand
    footer = "arboryx.ai"
    fbbox = draw.textbbox((0, 0), footer, font=fonts["foot"])
    fw = fbbox[2] - fbbox[0]
    draw.text((W - margin - fw, H - margin), footer, fill=SUB_COLOR, font=fonts["foot"])

    apply_watermark(img).save(out, "JPEG", quality=90, optimize=True, progressive=True)
    return out


def _load_fonts() -> dict:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/Library/Fonts/Arial.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ]
    bold = None
    regular = None
    for c in candidates:
        if Path(c).exists():
            if "Bold" in c and bold is None:
                bold = c
            elif regular is None:
                regular = c
    bold = bold or regular
    regular = regular or bold
    if not regular:
        d = ImageFont.load_default()
        return {"tag": d, "head": d, "sub": d, "body": d, "foot": d}
    try:
        return {
            "tag":  ImageFont.truetype(regular, 22),
            "head": ImageFont.truetype(bold, 56),
            "sub":  ImageFont.truetype(regular, 28),
            "body": ImageFont.truetype(regular, 26),
            "foot": ImageFont.truetype(regular, 24),
        }
    except Exception:
        d = ImageFont.load_default()
        return {"tag": d, "head": d, "sub": d, "body": d, "foot": d}


# ---------- Strategy: LLM-generated image (opt-in) ----------

def _generate_image(bundle: PostBundle, ctx: dict) -> Path | None:
    """Gemini-only generation (gemini-3-pro-image-preview by default).

    The prompt is built from the post's sector + headline so the image is
    contextually relevant. Output is validated by `llm.generate_image`
    (decodable, reasonable size + dimensions); if validation fails the file
    is removed and we return None — never a half-baked card on disk.
    """
    prompt = _make_image_prompt(bundle.text, ctx)
    out = CACHE_DIR / f"gen_{_hash(prompt)}.png"
    if out.exists():
        return out
    if not llm_generate_image(prompt, out):
        return None
    # Re-encode to JPEG and apply watermark — we paid Gemini credits for this
    # bitmap, so it doesn't leave the cache without our brand stamp on it.
    try:
        jpg = out.with_suffix(".jpg")
        with Image.open(out) as img:
            apply_watermark(img.convert("RGB")).save(
                jpg, "JPEG", quality=90, optimize=True, progressive=True
            )
        out.unlink(missing_ok=True)
        return jpg
    except Exception as e:
        if _debug():
            print(f"[imagery] re-encode generated image failed: {e}", file=sys.stderr)
        return out  # PNG fallback (no watermark, but still usable)


def _make_image_prompt(text: str, ctx: dict) -> str:
    sector = ctx.get("sector") or _infer_sector(text) or "deep tech"
    title = ctx.get("title") or _first_sentence(text) or text[:200]
    return (
        f"Editorial cover image for a {sector.lower()} news brief. "
        f"Subject inspired by: '{title[:200]}'. "
        f"Clean, abstract, photographic with subtle depth, muted color palette, "
        f"no text, no logos, no people, no UI elements, 16:9 aspect."
    )


# ---------- Optional LLM router ----------

def _llm_router_on() -> bool:
    return os.getenv("IMAGERY_LLM_ROUTER", "false").lower() == "true"


def _llm_pick_strategy(bundle: PostBundle, recipe_name: str) -> str | None:
    """Pick an imagery strategy via the unified LLM router. Returns one of
    'kg_card' | 'branded_card' | 'skip_url_card' | 'generate' | 'none' | None
    (None = LLM declined; let rules decide)."""
    sys_msg = (
        "You pick the imagery strategy for a social post. "
        "Choose ONE of: kg_card, branded_card, skip_url_card, generate, none. "
        "Return ONLY the chosen strategy as a single word, no punctuation."
    )
    user_msg = (
        f"Recipe: {recipe_name}\n"
        f"Sector: {bundle.context.get('sector') or 'unknown'}\n"
        f"Has external URL: {_has_external_url(bundle.text)}\n"
        f"Text: {bundle.text[:600]}"
    )
    response = llm_chat(sys_msg, user_msg, max_tokens=8)
    if not response:
        return None
    choice = response.strip().lower().split()[0]
    if choice in {"kg_card", "branded_card", "skip_url_card", "generate", "none"}:
        return choice
    return None


# ---------- helpers ----------

def _hash(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:16]


def _debug() -> bool:
    return os.getenv("IMAGERY_DEBUG", "false").lower() == "true"


def _wrap(text: str, font, max_w: int, draw) -> list[str]:
    words = text.split()
    if not words:
        return [text]
    lines, line = [], ""
    for w in words:
        cand = f"{line} {w}".strip()
        bbox = draw.textbbox((0, 0), cand, font=font)
        if bbox[2] - bbox[0] <= max_w:
            line = cand
        else:
            if line:
                lines.append(line)
            line = w
    if line:
        lines.append(line)
    return lines


def _first_sentence(text: str) -> str:
    m = re.search(r"^.+?[.!?](?:\s|$)", text.strip(), re.DOTALL)
    return (m.group(0) if m else text[:120]).strip()


def _infer_sector(text: str) -> str | None:
    t = text.lower()
    for sector in SECTOR_PALETTE:
        canon = sector.lower()
        compact = sector.replace(" & ", "").replace(" ", "").lower()
        hashtag = "#" + sector.split()[0].lower()
        if canon in t or compact in t or hashtag in t:
            return sector
    return None


_SECTOR_INFER_CACHE: dict[str, str] = {}


def _llm_infer_sector(text: str) -> str | None:
    """Infer the closest Arboryx sector via the unified LLM router when the
    regex misses. Default-on; disable with IMAGERY_LLM_INFER=false. Cost is
    negligible — falls through OpenAI to Gemini Flash Lite if needed.
    """
    if os.getenv("IMAGERY_LLM_INFER", "true").lower() != "true":
        return None
    key = _hash(text[:600])
    if key in _SECTOR_INFER_CACHE:
        return _SECTOR_INFER_CACHE[key] or None
    sectors = list(SECTOR_PALETTE.keys())
    sys_msg = (
        "Classify a deep-tech post into ONE Arboryx sector. "
        f"Return EXACTLY one of: {', '.join(sectors)}, or NONE. "
        "Output only the sector name with nothing else."
    )
    response = llm_chat(sys_msg, text[:600], max_tokens=12)
    if not response:
        _SECTOR_INFER_CACHE[key] = ""
        return None
    choice = response.strip().strip(".").strip()
    match = next((s for s in sectors if s.lower() == choice.lower()), None)
    _SECTOR_INFER_CACHE[key] = match or ""
    return match


def _has_sector(ctx: dict, text: str) -> bool:
    return bool(ctx.get("sector")) or _infer_sector(text) is not None


def _has_external_url(text: str) -> bool:
    for m in re.finditer(r"https?://([^\s)]+)", text):
        host = m.group(1).lower().split("/")[0]
        # strip leading 'www.'
        host = host[4:] if host.startswith("www.") else host
        if host not in OWN_DOMAINS:
            return True
    return False
