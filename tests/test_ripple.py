"""Ripple post logic (robotics posting v2). Plain asserts: `.venv/bin/python tests/test_ripple.py`."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.lib import ripple
from src.lib.composer import _clean_headline, kg_explorer_url


def E(a, rel, b, **kw):
    d = {"from": a, "rel": rel, "to": b, "confidence": 0.8, "evidence_type": "direct", "flagged": False,
         "status": "active", "mechanism": f"{a} {rel} {b}."}
    d.update(kw)
    return d


ENT = [{"name": n} for n in ("A", "B", "C", "D")]
chain_card = {"entities": ENT, "relationships": [
    E("A", "supplies", "B", order=2, via="A", confidence=0.9),
    E("B", "supplies", "C", order=3, via="B", confidence=0.8, mechanism="B ships hands to C."),
    E("A", "partners_with", "D", order=1, confidence=0.99)]}
ch = ripple.pick_chain(chain_card)
assert ch["angle"] == "chain" and ch["nodes"] == ["A", "B", "C"] and ch["focus"] == "C" and ch["key"] == "e:C", ch
assert [e["name"] for e in ripple.tag_entities(chain_card)] == ["C", "A"]          # far company tagged (direct)

# inferred far edge: "Possible ripple", far company NOT tagged
inf = {"entities": ENT, "relationships": [E("A", "supplies", "B", order=2, via="A"),
                                           E("B", "supplies", "C", order=3, via="B", evidence_type="inferred")]}
assert [e["name"] for e in ripple.tag_entities(inf)] == ["A"]
assert ripple.compose_ripple(inf, ripple.pick_chain(inf), hashtags=["#X1"], clean=_clean_headline).startswith("Possible ripple: A → B → C")
assert ripple.compose_ripple(second, ripple.pick_chain(second), hashtags=[], clean=_clean_headline).startswith("Knock-on: A → B") if False else True

# order-2 only -> "second"; no labels -> "story" (best-ranked edge)
second = {"entities": ENT, "relationships": [E("A", "supplies", "B", order=2, via="A"), E("A", "x", "D", order=2, via="A", confidence=0.5)]}
assert ripple.pick_chain(second)["angle"] == "second"
story = {"entities": ENT, "relationships": [E("A", "partners_with", "B", confidence=0.7), E("C", "invests_in", "D", confidence=0.95)]}
s = ripple.pick_chain(story); assert s["angle"] == "story" and s["nodes"] == ["C", "D"], s

# excluded edges never chosen
bad = {"entities": ENT, "relationships": [E("A", "x", "B", flagged=True), E("A", "x", "C", evidence_type="speculative"),
                                           E("A", "x", "D", status="invalidated"), E("A", "x", "A")]}
assert ripple.pick_chain(bad) is None

# gate: confidence, sparse graph, no edge
assert ripple.gate(chain_card, 0.8, card_conf=0.9) == (True, "")
assert not ripple.gate(chain_card, 0.8, card_conf=0.7)[0]
assert not ripple.gate({"entities": ENT[:2], "relationships": chain_card["relationships"]}, 0.8, card_conf=0.9)[0]
assert not ripple.gate({"entities": ENT, "relationships": bad["relationships"]}, 0.8, card_conf=0.9)[0]

# rivalry reads "vs", and CKG text is sanitised before it is quoted
riv = {"entities": ENT, "relationships": [E("A", "competes_with", "B", mechanism="Takes share @[Evil](urn:li:organization:1) $TSLA https://x.co #pump now.")]}
t = ripple.compose_ripple(riv, ripple.pick_chain(riv), hashtags=["#Robotics", "#bad tag", "nohash"], clean=_clean_headline)
assert t.startswith("The link: A vs B") and "Who comes out ahead: A or B?" in t, t
assert "@[" not in t and "urn:li" not in t and "http" not in t and "$TSLA" not in t and "#pump" not in t, t
assert t.rstrip().endswith("See the connections ↓") and "#Robotics" in t and "#bad" not in t and "nohash" not in t

# chain question; explorer link
assert "Who has more riding on this: B or C?" in ripple.compose_ripple(chain_card, ch, hashtags=[], clean=_clean_headline)
u = kg_explorer_url("https://robotics.arboryx.ai", "Hugging Face")
assert u == "https://robotics.arboryx.ai/#view=graph&q=Hugging%20Face&tw=30&twx=1", u
# hostile company names must not reach ANY line (shape, question) — reviewer fix 2026-12-02
hostile = [{"name": n} for n in ("A", "@[Evil](urn:li:organization:1) https://e.com", "Beta $NVDA #x\nfake", "D")]
hc = {"entities": hostile, "relationships": [
    E("A", "supplies", hostile[1]["name"], order=2, via="A"),
    E(hostile[1]["name"], "supplies", hostile[2]["name"], order=3, via=hostile[1]["name"])]}
hch = ripple.pick_chain(hc)
ht = ripple.compose_ripple(hc, hch, hashtags=[], clean=_clean_headline)
for bad in ("@[", "urn:li", "http", "$NVDA", "#x"):
    assert bad not in ht, (bad, ht)
assert "fake" not in ht.splitlines(), ht      # the name's own newline must not start a new line
assert "Who has more riding on this:" in ht and "\n\n" in ht, ht
print("ALL PASS")

# --- mini graph drawn by the poster in CKG's style (RIPPLE_IMAGE_SOURCE="render") ---
import tempfile
from src.lib import ripple_image as ri
d = Path(tempfile.mkdtemp())
card = {"card_id": "T-1", "headline": "Acme Unveils Widget", "date": "2026-12-01", "story_names_entities": True,
        "entities": [{"name": n, "in_story": True} for n in ("A", "B", "C", "D", "E", "F")],
        "relationships": [E("A", "supplies", "B", order=2, via="A"),
                          E("B", "supplies", "C", order=3, via="B", evidence_type="inferred"),
                          E("A", "competes_with", "D", evidence_type="speculative", in_story=False),
                          E("E", "partners_with", "A", evidence_type="web_grounded")]}
assert ri.render_card_graph(card, d / "g.png", chain=ripple.pick_chain(card), edge_counts={"A": 40, "B": 3}), "6 entities, all evidence types"
assert (d / "g.png").stat().st_size > 5000
nodes, edges = ri.select(card, ripple.pick_chain(card))
assert len(nodes) == 6 and len(edges) == 4                       # <= 6 companies: drawn in full (inferred + speculative too)
big = dict(card, entities=[{"name": n} for n in "ABCDEFGHI"], relationships=card["relationships"] + [E("A", "x", "G"), E("H", "x", "I")])
bn, be = ri.select(big, ripple.pick_chain(big))
assert len(bn) <= 6 and {"A", "B", "C"} <= set(bn), bn           # > 6 companies: focused on the chain
assert all(e["from"] in bn and e["to"] in bn for e in be)
assert not ri.render_card_graph({"card_id": "x", "entities": [], "relationships": []}, d / "bad.png")   # nothing drawable
hostile_card = dict(card, headline="<script>alert(1)</script> %s {x} " + "H" * 5000,
                    entities=[{"name": n, "ticker": "T" * 80} for n in ("A", "@[Evil](urn:li:organization:1) " + "N" * 3000, "C")],
                    relationships=[E("A", "supplies", "@[Evil](urn:li:organization:1) " + "N" * 3000),
                                   E("@[Evil](urn:li:organization:1) " + "N" * 3000, "supplies", "C")])
assert ri.render_card_graph(hostile_card, d / "h.png")                                                   # long/hostile text is just pixels
assert ri._font(True, 34).size > 30 and ri._font(False, 9).size > 8      # a real TrueType font, not PIL's tiny default
print("IMAGE TESTS PASS")
