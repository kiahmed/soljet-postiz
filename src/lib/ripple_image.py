"""Chain-only mini graph for ripple posts, drawn by the poster itself.

Optional alternative to CKG's pre-rendered `graphs/`/`minis/` posters
(RIPPLE_IMAGE_SOURCE="render" in tier.config; default "bucket"). It draws ONLY
the chain the post text is about — 2 or 3 companies, arrows pointing the way
the link really goes, the relationship on each arrow, solid = reported /
dashed = inferred — so the picture can never be busier than the sentence. The
chain comes from ripple.pick_chain() (CKG's own edges); nothing is re-derived.

2400x1260 PNG (CKG's poster size, light theme like the site and recap cards).
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

RENDER_VERSION = "1"   # bump when the drawing changes: it is part of the imagery cache key
W, H = 2400, 1260
BG, INK, MUTED, LINE = "#F4F1EC", "#1B1A17", "#7A756B", "#D9D4C9"
ACCENT = "#0E7490"                       # focus company
EVIDENCE_COLOR = {"direct": "#1B1A17", "web_grounded": "#0F9D73", "inferred": "#D97706"}
RIVAL_RELS = ("competes_with", "displaces")
ROLE = {3: ("THE STORY", "HIT BY IT", "REACHED THROUGH IT"), 2: ("THE STORY", "HIT BY IT")}


def _fonts():
    reg = next((p for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                            "/Library/Fonts/Arial.ttf", "C:/Windows/Fonts/arial.ttf") if Path(p).exists()), None)
    bold = next((p for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",) if Path(p).exists()), reg)
    if not reg:
        d = ImageFont.load_default()
        return {k: d for k in ("tag", "name", "role", "verb", "small")}
    return {"tag": ImageFont.truetype(bold, 40), "name": ImageFont.truetype(bold, 62),
            "role": ImageFont.truetype(bold, 32), "verb": ImageFont.truetype(reg, 40),
            "small": ImageFont.truetype(reg, 34)}


def _wrap(draw, text: str, font, max_w: int, max_lines: int = 2) -> list[str]:
    words, lines, cur = text[:160].split(), [], ""      # CKG text: bound the work, never trust its length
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
        while draw.textlength(lines[-1] + "…", font=font) > max_w and len(lines[-1]) > 1:
            lines[-1] = lines[-1][:-1]
        lines[-1] += "…"
    return lines


def _arrow(draw, x0, x1, y, color, *, dashed, head, label, font, verb_font):
    """Line from x0 to x1 at height y; arrowhead at the `head` end ('right'|'left'|None)."""
    lo, hi = sorted((x0, x1))
    if dashed:
        x = lo
        while x < hi:
            draw.line([(x, y), (min(x + 34, hi), y)], fill=color, width=10)
            x += 58
    else:
        draw.line([(lo, y), (hi, y)], fill=color, width=10)
    if head == "right":
        draw.polygon([(hi, y), (hi - 44, y - 28), (hi - 44, y + 28)], fill=color)
    elif head == "left":
        draw.polygon([(lo, y), (lo + 44, y - 28), (lo + 44, y + 28)], fill=color)
    tw = draw.textlength(label, font=verb_font)
    draw.text(((lo + hi) / 2 - tw / 2, y - 78), label, fill=color, font=verb_font)


def render_chain(chain: dict, out: Path, *, n_entities: int = 0, sector: str = "Robotics") -> bool:
    """Draw the chain to `out` (PNG). False if there is nothing drawable."""
    nodes = list(chain.get("nodes") or [])
    if len(nodes) not in (2, 3):
        return False
    edges = chain.get("edges") or []
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    f = _fonts()
    d.text((120, 90), f"{sector.upper()} · RIPPLE", fill=ACCENT, font=f["tag"])

    n = len(nodes)
    box_w = 520 if n == 3 else 760
    box_h = 230
    margin = 120
    gap = (W - 2 * margin - n * box_w) / (n - 1)
    cy = 600
    xs = [margin + i * (box_w + gap) for i in range(n)]

    for i, name in enumerate(nodes):
        x0, y0, x1, y1 = xs[i], cy - box_h / 2, xs[i] + box_w, cy + box_h / 2
        origin, focus = i == 0, i == n - 1
        fill, txt, border = (INK, "#FFFFFF", INK) if origin else (ACCENT, "#FFFFFF", ACCENT) if focus else ("#FFFFFF", INK, INK)
        d.rounded_rectangle([x0, y0, x1, y1], radius=36, fill=fill, outline=border, width=6)
        lines = _wrap(d, name, f["name"], int(box_w - 70))
        lh = 76
        ty = cy - lh * len(lines) / 2 + 6
        for ln in lines:
            d.text((x0 + box_w / 2 - d.textlength(ln, font=f["name"]) / 2, ty), ln, fill=txt, font=f["name"])
            ty += lh
        role = ROLE[n][i]
        d.text((x0 + box_w / 2 - d.textlength(role, font=f["role"]) / 2, y0 - 62), role, fill=MUTED, font=f["role"])

    used = set()
    for i in range(n - 1):
        a, b = nodes[i], nodes[i + 1]
        e = next((e for e in edges if {e.get("from"), e.get("to")} == {a, b}), {})
        ev = e.get("evidence_type") or "direct"
        used.add(ev)
        rel = str(e.get("rel") or "").replace("_", " ")[:40]
        rival = e.get("rel") in RIVAL_RELS
        head = None if rival else ("right" if e.get("from") == a else "left")
        _arrow(d, xs[i] + box_w + 40, xs[i + 1] - 40, cy, EVIDENCE_COLOR.get(ev, INK),
               dashed=(ev == "inferred"), head=head, label=rel, font=f["small"], verb_font=f["verb"])

    # legend + footer
    lx, ly = 120, 880
    names = {"direct": "reported", "web_grounded": "cited", "inferred": "model-inferred"}
    for ev in ("direct", "web_grounded", "inferred"):
        if ev not in used:
            continue
        d.line([(lx, ly + 22), (lx + 90, ly + 22)], fill=EVIDENCE_COLOR[ev], width=10)
        d.text((lx + 110, ly), names[ev], fill=MUTED, font=f["small"])
        lx += 110 + int(d.textlength(names[ev], font=f["small"])) + 70
    more = max(0, n_entities - n)
    if more:
        t = f"+{more} more compan{'y' if more == 1 else 'ies'} in this story — see the full graph"
        d.text((W - 120 - d.textlength(t, font=f["small"]), 880), t, fill=MUTED, font=f["small"])
    d.line([(120, 1110), (W - 120, 1110)], fill=LINE, width=3)
    d.text((120, 1146), "robotics.arboryx.ai", fill=MUTED, font=f["small"])
    foot = "Information only — not investment advice"
    d.text((W - 120 - d.textlength(foot, font=f["small"]), 1146), foot, fill=MUTED, font=f["small"])
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, "PNG", optimize=True)
    return out.exists() and out.stat().st_size > 5000
