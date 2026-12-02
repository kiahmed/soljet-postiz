"""Catalyst mini graph drawn by the poster, in CKG's poster style.

Optional alternative to CKG's pre-rendered `graphs/` posters (RIPPLE_IMAGE_SOURCE=
"render" in tier.config; default "bucket"). It mirrors catalyst-knowledge-graph's
templates/cards/graph.html (read-only reference, same constants): light page, card
headline on top, "<date> · <sector> catalyst graph", circles sized by connections and
filled on the heat ramp, arrows coloured by evidence (solid black / green / orange,
red dashed = speculative), faded = background research, legend + card id in the
footer. 2400x1260 (CKG's viewport 1200x630 at device scale 2, graph scale 1.7).

Differences from CKG's Chromium/Cytoscape render: the layout is our own deterministic
force-directed pass (Cytoscape's cose-bilkent is JS-only), and the font is
Liberation Sans/DejaVu rather than Inter.

ALL evidence types are drawn — inferred and speculative links are the product's edge.
Cards with MORE than MAX_NODES companies are focused on the ripple chain plus its
strongest neighbours so the picture stays readable; smaller cards are drawn in full.
CKG text only ever becomes pixels (no path, shell or markup).
"""
from __future__ import annotations

import colorsys
import hashlib
import math
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

RENDER_VERSION = "6"      # bump when the drawing changes: it is part of the imagery cache key
MAX_EDGES = 200           # CKG cards carry a handful; bound the drawing work regardless
MAX_NODES = 6             # cards with more companies are focused (the chain + strongest neighbours)

VW, VH, DSF, SCALE = 1200, 630, 2, 1.7            # CKG: viewport, device scale factor, GRAPH_SCALE
SS = 2                                             # supersampling for smooth edges
U = DSF * SS                                       # css px -> drawing px
BG, TEXT, MUTED, BORDER, NOTE = "#F0EDE7", "#1C1917", "#57534E", "#DDD8CF", "#8A857C"
EVIDENCE = {"direct": "#1C1917", "web_grounded": "#10B981", "inferred": "#D97706", "speculative": "#EF4444"}
HEAT_W = {"direct": 1.0, "web_grounded": 0.85, "inferred": 0.6, "speculative": 0.3}
NO_HEAT = {"competes_with", "benchmarks_against"}
SYMMETRIC = {"partners_with", "competes_with", "benchmarks_against"}
# Poster-only: a brighter, more saturated cool end than the site's (173,207,225) so pale circles read well in a feed.
COOL, WARM = (120, 190, 240), (255, 102, 71)


# ------------------------------------------------------------------ helpers

_FONTS = Path(__file__).resolve().parents[2] / "assets" / "fonts"   # shipped with the repo: the scheduler container has NO system fonts


def _font(bold: bool, css_px: float):
    paths = ((str(_FONTS / "LiberationSans-Bold.ttf"), "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf") if bold else
             (str(_FONTS / "LiberationSans-Regular.ttf"), "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"))
    for p in paths:
        if Path(p).exists():
            return ImageFont.truetype(p, max(8, int(round(css_px * U))))
    # PIL's built-in font is a ~10px bitmap: an unreadable image must never go out. Raising makes the
    # run skip this catalyst (renderer crash path: logged, not parked).
    raise RuntimeError("ripple_image: no TrueType font available (assets/fonts missing?)")


def _lerp(a, b, t):
    return a + (b - a) * t


def _rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _mix(fg, bg, a: float):
    return tuple(int(round(f * a + b * (1 - a))) for f, b in zip(fg, bg))


def _f(v, default: float = 0.0) -> float:
    """Finite float or `default` — CKG numbers are never trusted to be numbers."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    return x if math.isfinite(x) else default


def _clip(s, n: int) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def card_heat(edges: list[dict]) -> dict[str, float]:
    """Port of graph.html cardHeat(): per-card node heat on [0,1]."""
    best: dict = {}
    for e in edges:
        a, b = e.get("from"), e.get("to")
        if not a or not b or a == b or e.get("rel") in NO_HEAT or e.get("status") == "invalidated":
            continue
        w = _f(e.get("confidence")) * HEAT_W.get(e.get("evidence_type"), 0.6)
        if w <= 0:
            continue
        if e.get("rel") in SYMMETRIC and b < a:
            a, b = b, a
        k = (a, e.get("rel"), b)
        if k not in best or w > best[k][2]:
            best[k] = (a, b, w)
    raw: dict[str, float] = {}
    for a, b, w in best.values():
        raw[a] = raw.get(a, 0) + w
        raw[b] = raw.get(b, 0) + w
    top = max(raw.values(), default=0)
    return {n: (v / top) ** 0.7 for n, v in raw.items()} if top else {}


def _heat_rgb(h: float):
    t = max(0.0, min(1.0, h or 0.0))
    rgb = [_lerp(COOL[i], WARM[i], t) / 255 for i in range(3)]
    # A straight blue->coral blend goes dull mauve in the middle; lift saturation there (poster-only).
    hh, ll, ss = colorsys.rgb_to_hls(*rgb)
    ss = min(1.0, ss * (1 + 0.9 * 4 * t * (1 - t)))
    return tuple(int(round(c * 255)) for c in colorsys.hls_to_rgb(hh, ll, ss))


# ------------------------------------------------------------------ selection

def select(card: dict, chain: dict | None = None, max_nodes: int = MAX_NODES) -> tuple[list[str], list[dict]]:
    """(node names, edges) to draw: every non-invalidated edge of the card; when the card has
    more than `max_nodes` companies, only the chain's companies plus the strongest neighbours."""
    edges = [e for e in (card.get("relationships") or [])
             if isinstance(e, dict) and e.get("from") and e.get("to") and e["from"] != e["to"]
             and e.get("status") != "invalidated"][:MAX_EDGES]
    names: list[str] = []
    for n in [x.get("name") for x in (card.get("entities") or []) if isinstance(x, dict)] + \
             [v for e in edges for v in (e["from"], e["to"])]:
        if n and n not in names:
            names.append(n)
    if len(names) <= max_nodes:
        return names, edges
    keep: list[str] = [n for n in ((chain or {}).get("nodes") or []) if n in names]
    rank = lambda e: HEAT_W.get(e.get("evidence_type"), 0.3) * _f(e.get("confidence"))   # noqa: E731
    for e in sorted(edges, key=rank, reverse=True):
        for n in (e["from"], e["to"]):
            if n not in keep and len(keep) < max_nodes and (not keep or e["from"] in keep or e["to"] in keep):
                keep.append(n)
    if not keep:
        keep = names[:max_nodes]
    return keep, [e for e in edges if e["from"] in keep and e["to"] in keep]


# ------------------------------------------------------------------ layout

def _layout(names: list[str], edges: list[dict], seed: str, box_w: float, box_h: float) -> dict[str, tuple[float, float]]:
    """Deterministic force-directed layout, stretched toward the frame's aspect (like graph.html)."""
    rnd = random.Random(int(hashlib.sha1(seed.encode()).hexdigest()[:8], 16))
    n = len(names)
    pos = {nm: [math.cos(2 * math.pi * i / max(n, 1)) * 100 + rnd.uniform(-8, 8),
                math.sin(2 * math.pi * i / max(n, 1)) * 100 + rnd.uniform(-8, 8)] for i, nm in enumerate(names)}
    pairs = {tuple(sorted((e["from"], e["to"]))) for e in edges}
    linked = {x for p in pairs for x in p}
    k = 120.0
    for it in range(260):
        disp = {nm: [0.0, 0.0] for nm in names}
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                dx, dy = pos[a][0] - pos[b][0], pos[a][1] - pos[b][1]
                dd = math.hypot(dx, dy) or 0.01
                f = k * k / dd
                disp[a][0] += dx / dd * f
                disp[a][1] += dy / dd * f
                disp[b][0] -= dx / dd * f
                disp[b][1] -= dy / dd * f
        for a, b in pairs:
            dx, dy = pos[a][0] - pos[b][0], pos[a][1] - pos[b][1]
            dd = math.hypot(dx, dy) or 0.01
            f = dd * dd / k
            disp[a][0] -= dx / dd * f
            disp[a][1] -= dy / dd * f
            disp[b][0] += dx / dd * f
            disp[b][1] += dy / dd * f
        temp = 30.0 * (1 - it / 260) + 0.5
        for nm in names:
            dd = math.hypot(*disp[nm]) or 0.01
            step = min(dd, temp)
            pos[nm][0] += disp[nm][0] / dd * step
            pos[nm][1] += disp[nm][1] / dd * step
    iso = [nm for nm in names if nm not in linked]
    core = [nm for nm in names if nm in linked] or names
    xs = [pos[nm][0] for nm in core]
    ys = [pos[nm][1] for nm in core]
    w, h = max(1.0, max(xs) - min(xs)), max(1.0, max(ys) - min(ys))
    cx = (max(xs) + min(xs)) / 2
    kx = min(2.5, max(1.0, (box_w / box_h) / (w / h)))            # spreadToAspect (wider cap than CKG's 1.9)
    for nm in core:
        pos[nm][0] = cx + (pos[nm][0] - cx) * kx
    if iso and core != names:                                      # placeIsolated: under the cluster
        y = max(pos[nm][1] for nm in core) + 60
        for i, nm in enumerate(iso):
            pos[nm] = [cx + (i - (len(iso) - 1) / 2) * 120, y]
    return {nm: (p[0], p[1]) for nm, p in pos.items()}


# ------------------------------------------------------------------ drawing

def _wrap(draw, text: str, font, max_w: float, max_lines: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        t = f"{cur} {w}".strip()
        if draw.textlength(t, font=font) <= max_w or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip(".…") + "…"
    return lines


def _curve(a, b, bend: float, n: int = 40):
    (x0, y0), (x1, y1) = a, b
    dx, dy = x1 - x0, y1 - y0
    dist = math.hypot(dx, dy) or 1.0
    nx, ny = -dy / dist, dx / dist
    cx, cy = (x0 + x1) / 2 + nx * bend * dist, (y0 + y1) / 2 + ny * bend * dist
    return [((1 - t) ** 2 * x0 + 2 * (1 - t) * t * cx + t * t * x1,
             (1 - t) ** 2 * y0 + 2 * (1 - t) * t * cy + t * t * y1) for t in (i / n for i in range(n + 1))]


def render_card_graph(card: dict, out: Path, *, chain: dict | None = None,
                      edge_counts: dict[str, int] | None = None, sector: str = "Robotics") -> bool:
    """Draw the card's mini graph to `out` (PNG, 2400x1260). False if nothing drawable."""
    names, edges = select(card, chain)
    if len(names) < 2 or not edges:
        return False
    cid = _clip(card.get("card_id") or card.get("id") or "", 40)
    ents = {e.get("name"): e for e in (card.get("entities") or []) if isinstance(e, dict)}
    story = {n for n, e in ents.items() if e.get("in_story")} if any("in_story" in e for e in ents.values()) else None
    no_story = card.get("story_names_entities") is False
    counts = edge_counts or {}
    deg = {n: sum(1 for e in edges if n in (e["from"], e["to"])) for n in names}
    ec = {n: max(1, int(counts.get(n) or deg.get(n) or 1)) for n in names}
    max_ec = max(ec.values())
    heat = card_heat(edges)

    W, H = VW * U, VH * U
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    bg = _rgb(BG)

    # header: headline, then "<date> · <sector> catalyst graph"
    f_head, f_meta = _font(True, 34), _font(False, 18)
    head = _wrap(d, _clip(card.get("headline"), 300), f_head, (VW - 112) * U, 3)
    y = 30 * U
    for ln in head:
        d.text((56 * U, y), ln, fill=_rgb(TEXT), font=f_head)
        y += int(34 * 1.2 * U)
    y += 10 * U
    d.text((56 * U, y), f"{_clip(card.get('date'), 20)}  ·  {sector} catalyst graph", fill=_rgb(MUTED), font=f_meta)
    cy_top = y + int(18 * 1.3 * U) + 6 * U
    box = (28 * U, cy_top, W - 28 * U, H - 70 * U)
    bw, bh = box[2] - box[0], box[3] - box[1]

    # layout, then fit the nodes (plus radius + label room) into the box
    pos0 = _layout(names, edges, cid or "x", bw, bh)
    size = {n: _lerp(18, 42, min(1.0, (ec[n] - 1) / max(1, max_ec - 1))) * SCALE * U for n in names}
    xs = [p[0] for p in pos0.values()]
    ys = [p[1] for p in pos0.values()]
    pad_x, pad_y = 90 * U, 56 * U
    sx = (bw - 2 * pad_x) / (max(xs) - min(xs)) if max(xs) > min(xs) else 1e9
    sy = (bh - 2 * pad_y) / (max(ys) - min(ys)) if max(ys) > min(ys) else 1e9
    s_y = min(sy, 6.0)
    s_x = min(sx, s_y * 2.2)                      # use the frame's width, like CKG's wide posters
    mx, my = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
    pos = {n: (box[0] + bw / 2 + (p[0] - mx) * s_x, box[1] + bh / 2 + (p[1] - my) * s_y) for n, p in pos0.items()}

    # edges first (under the nodes); parallel edges between a pair are curved apart
    seen: dict = {}
    arrows: list = []                                        # drawn LAST so a label never hides a direction
    for e in edges:
        a, b = e["from"], e["to"]
        conf = max(0.0, min(1.0, _f(e.get("confidence"))))
        ev = e.get("evidence_type")
        op = 0.4 if e.get("status") == "stale" else 1.0
        if e.get("in_story") is False and not no_story:
            op *= 0.45
        col = _mix(_rgb(EVIDENCE.get(ev, EVIDENCE["direct"])), bg, op)
        wd = max(2, int(_lerp(1, 4, conf) * SCALE * U))
        key = tuple(sorted((a, b)))
        idx = seen.get(key, 0)
        seen[key] = idx + 1
        bend = 0.0 if idx == 0 else (1 if idx % 2 else -1) * ((idx + 1) // 2) * 0.22
        ra, rb = size[a] / 2 + 3 * U, size[b] / 2 + 3 * U
        full = _curve(pos[a], pos[b], bend)
        pts = [p for p in full if math.hypot(p[0] - pos[a][0], p[1] - pos[a][1]) >= ra
               and math.hypot(p[0] - pos[b][0], p[1] - pos[b][1]) >= rb]
        if len(pts) < 2:
            continue
        arrow = e.get("rel") not in ("partners_with", "competes_with", "benchmarks_against")
        tip = pts[-1]
        al = wd * 3.2 + 6 * U if arrow else 0
        if arrow:
            while len(pts) > 2 and math.hypot(pts[-1][0] - tip[0], pts[-1][1] - tip[1]) < al * 0.9:
                pts.pop()
        if ev == "speculative":
            acc, on = 0.0, True
            for p0, p1 in zip(pts, pts[1:]):
                if on:
                    d.line([p0, p1], fill=col, width=wd)
                acc += math.hypot(p1[0] - p0[0], p1[1] - p0[1])
                if acc >= (wd * 2.2 if on else wd * 1.8):
                    acc, on = 0.0, not on
        else:
            d.line(pts, fill=col, width=wd, joint="curve")
        if arrow:
            tdx, tdy = tip[0] - pts[-1][0], tip[1] - pts[-1][1]
            tl = math.hypot(tdx, tdy) or 1.0
            ux, uy = tdx / tl, tdy / tl
            bx, by = tip[0] - ux * al, tip[1] - uy * al
            hw = al * 0.42
            arrows.append(([tip, (bx - uy * hw, by + ux * hw), (bx + uy * hw, by - ux * hw)], col))

    # nodes (heat fill, border) + labels with a halo so they stay legible over edges
    f_lab = _font(False, 9 * SCALE)
    for n in names:
        x, y = pos[n]
        r = size[n] / 2
        fade = 0.88 if (story is not None and not no_story and n not in story) else 1.0
        d.ellipse([x - r, y - r, x + r, y + r], fill=_mix(_heat_rgb(heat.get(n, 0.0)), bg, fade),
                  outline=_mix(_rgb(BORDER), bg, fade), width=max(2, int(1.5 * SCALE * U)))
        tk = (ents.get(n) or {}).get("ticker")
        lines = _wrap(d, _clip(f"{n} ({tk})" if tk else n, 60), f_lab, 100 * SCALE * U, 2)
        ty = y + r + 3.5 * SCALE * U
        pad = 3 * SCALE * U
        for ln in lines:
            tw = d.textlength(ln, font=f_lab)
            d.rounded_rectangle([x - tw / 2 - pad, ty - pad * 0.4, x + tw / 2 + pad, ty + f_lab.size * 1.12 + pad * 0.4],
                                radius=pad, fill=_mix(bg, bg, 1))
            d.text((x - tw / 2, ty), ln, fill=_mix(_rgb(MUTED), bg, fade), font=f_lab)
            ty += f_lab.size * 1.18

    for poly, col in arrows:
        d.polygon(poly, fill=col)

    # footer: brand + card id on the left, legend on the right
    f_foot, f_leg = _font(False, 17), _font(False, 15)
    fy = H - 20 * U - int(17 * 1.3 * U)
    d.text((56 * U, fy), f"robotics.arboryx.ai  ·  {cid}", fill=_rgb(MUTED), font=f_foot)
    bgkey = any(e.get("in_story") is False for e in edges) and not no_story
    tail = "faded = not in this news" if bgkey else "no company named · links from research" if no_story \
        else "node size = connections · fill = heat"
    items = [("direct", "direct"), ("web_grounded", "web-grounded"), ("inferred", "inferred"),
             ("speculative", "speculative"), ("note", tail)]
    total = sum((28 * U if c != "note" else 0) + d.textlength(t, font=f_leg) + 18 * U for c, t in items) - 18 * U
    x = W - 56 * U - total
    ly = fy + int(1.5 * U)
    for c, t in items:
        if c != "note":
            col = _rgb(EVIDENCE[c])
            if c == "speculative":
                for k in range(0, 22, 10):
                    d.rounded_rectangle([x + k * U, ly + 6 * U, x + min(k + 6, 22) * U, ly + 10 * U], radius=U, fill=col)
            else:
                d.rounded_rectangle([x, ly + 6 * U, x + 22 * U, ly + 10 * U], radius=2 * U, fill=col)
            x += 28 * U
            d.text((x, ly), t, fill=_rgb(MUTED), font=f_leg)
        else:
            d.text((x, ly), t, fill=_rgb(NOTE), font=f_leg)
        x += d.textlength(t, font=f_leg) + 18 * U

    out.parent.mkdir(parents=True, exist_ok=True)
    img.resize((VW * DSF, VH * DSF), Image.LANCZOS).save(out, "PNG", optimize=True)
    return out.exists() and out.stat().st_size > 5000
