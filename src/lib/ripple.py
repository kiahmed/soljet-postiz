"""Ripple posts — a catalyst's mini graph + what it means for the companies around it.

Robotics posting v2 (docs/open_items.md, Robotics §B). Instead of posting a card,
post that catalyst's mini graph with a short, deterministic takeaway: the chain
"A → B → C" (the story, a company it hits, a company reached only through that
one), the mechanism CKG wrote for the far edge, and an either/or question.

Everything here is DETERMINISTIC and quotes CKG's own words (the edge
`mechanism`, the card `hashtags`); nothing is re-derived from numbers. CKG's edge
labels (`order` 1/2/3 and `via`, soljet_postiz_posters_updates.md 2026-12-01) are
used when a card has them; cards without them (most, until CKG's backfill) fall
back to the card's best-ranked edge — the same edge the card post already leads with.

Companies are tagged only when their edge is reported/cited (direct/web_grounded);
inferred links read "Possible ripple" and never tag the far company.
"""
from __future__ import annotations

import re

EVIDENCE_W = {"direct": 1.0, "web_grounded": 0.9, "inferred": 0.6}   # speculative: never used
TAGGABLE = ("direct", "web_grounded")
RIVAL_RELS = ("competes_with", "displaces")
MIN_ENTITIES = 3        # fewer -> the graph is empty; the card post is the better image


def _num(v, default=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _edge_ok(e) -> bool:
    if not isinstance(e, dict) or e.get("flagged"):
        return False
    if e.get("evidence_type") not in EVIDENCE_W:
        return False
    if e.get("status") in ("invalidated", "stale"):
        return False
    a, b = (e.get("from") or "").strip(), (e.get("to") or "").strip()
    return bool(a and b and a != b)


def edge_rank(e: dict) -> float:
    """Evidence weight x confidence x impact (impact absent -> 1.0)."""
    impact = e.get("impact_magnitude")
    return EVIDENCE_W.get(e.get("evidence_type"), 0.0) * _num(e.get("confidence")) \
        * (_num(impact, 1.0) if impact is not None else 1.0)


def _other(e: dict, name: str) -> str:
    return e["to"] if e["from"] == name else e["from"]


def pick_chain(card: dict) -> dict | None:
    """The card's best ripple, or None. Angles, best first:
      chain  — an order-3 edge plus the order-2 edge that reaches its `via` company
      second — the strongest order-2 edge
      story  — no order labels (older cards): the best-ranked edge, as the card post does
    Returns {angle, nodes[names in chain order], origin, hub, focus, rel, edges[], evidence, key}."""
    rels = [e for e in (card.get("relationships") or []) if _edge_ok(e)]
    if not rels:
        return None
    by_rank = lambda es: max(es, key=edge_rank)   # noqa: E731
    o3 = [e for e in rels if e.get("order") == 3 and e.get("via")]
    if o3:
        far = by_rank(o3)
        hub = far["via"]
        near = [e for e in rels if e.get("order") == 2 and hub in (e["from"], e["to"])
                and e.get("via") and e["via"] != hub]
        if near:
            n = by_rank(near)
            origin = n["via"]
            focus = _other(far, hub)
            if len({origin, hub, focus}) == 3:
                return _chain("chain", [origin, hub, focus], far, [n, far])
    o2 = [e for e in rels if e.get("order") == 2 and e.get("via")]
    if o2:
        n = by_rank(o2)
        origin = n["via"]
        focus = _other(n, origin)
        if origin != focus and origin in (n["from"], n["to"]):
            return _chain("second", [origin, focus], n, [n])
    best = by_rank(rels)
    return _chain("story", [best["from"], best["to"]], best, [best])


def _chain(angle: str, nodes: list[str], far: dict, edges: list[dict]) -> dict:
    ev = [e.get("evidence_type") for e in edges]
    return {
        "angle": angle, "nodes": nodes, "origin": nodes[0],
        "hub": nodes[1] if len(nodes) == 3 else "", "focus": nodes[-1],
        "rel": far.get("rel") or "", "edges": edges,
        "evidence": "inferred" if "inferred" in ev else (ev[-1] or "direct"),
        "far_evidence": far.get("evidence_type"),
        "key": f"e:{nodes[-1]}",          # 21-day cooldown subject (same shape as the digest's)
    }


def gate(card: dict, min_conf: float, *, card_conf: float) -> tuple[bool, str]:
    """May this card be posted as a ripple (mini graph)? (ok, reason-if-not)."""
    if card_conf < min_conf:
        return False, f"confidence {card_conf:.2f} < {min_conf:.2f}"
    ents = [e for e in (card.get("entities") or []) if isinstance(e, dict) and e.get("name")]
    if len(ents) < MIN_ENTITIES:
        return False, f"only {len(ents)} entities (graph too sparse — card post instead)"
    if pick_chain(card) is None:
        return False, "no usable edge (all flagged/speculative/invalidated)"
    return True, ""


def tag_entities(card: dict) -> list[dict]:
    """Companies to @tag, in priority order: the far company (only if its edge is
    reported/cited), then the origin. channel_parts caps the count and resolves
    the per-channel handle / LinkedIn mention."""
    ch = pick_chain(card)
    if not ch:
        return []
    out: list[dict] = []
    if ch["far_evidence"] in TAGGABLE and ch["focus"] != ch["origin"]:
        out.append({"name": ch["focus"]})
    out.append({"name": ch["origin"]})
    return out


def _sentence(text: str, max_chars: int) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    stop = max(cut.rfind(". "), cut.rfind("; "))
    return (cut[:stop + 1] if stop > 80 else cut.rsplit(" ", 1)[0].rstrip(",;:") + "…")


def compose_ripple(card: dict, chain: dict, *, hashtags: list[str], clean) -> str:
    """The post body (link appended by the caller). `clean` = composer._clean_headline
    (strips mention tokens/URLs/#/$/bidi from CKG text before it is quoted)."""
    sep = " vs " if chain["rel"] in RIVAL_RELS else " → "
    nm = lambda n: clean(n, max_len=60) or "a company"   # noqa: E731 — names are CKG text too
    shape = sep.join(nm(n) for n in chain["nodes"])
    base = {"chain": "Ripple", "second": "Knock-on"}.get(chain["angle"], "The link")
    lead = f"Possible {base[0].lower()}{base[1:]}" if chain["evidence"] == "inferred" else base
    mech = clean(chain["edges"][-1].get("mechanism") or "", max_len=400)
    mech = _sentence(mech, 230)
    a, b, c = nm(chain["origin"]), (nm(chain["hub"]) if chain["hub"] else ""), nm(chain["focus"])
    if chain["rel"] in RIVAL_RELS:
        q = f"Who comes out ahead: {a} or {c}?" if not b else f"Who comes out ahead: {b} or {c}?"
    elif b:
        q = f"Who has more riding on this: {b} or {c}?"
    else:
        q = f"Who has more riding on this: {a} or {c}?"
    lines = [f"{lead}: {shape}"]
    if mech:
        lines += ["", mech]
    lines += ["", q]
    tags = " ".join(t for t in hashtags if isinstance(t, str) and re.fullmatch(r"#[A-Za-z0-9_]{2,30}", t))
    if tags:
        lines += ["", tags]
    lines += ["", "See the connections ↓"]
    return "\n".join(lines)
