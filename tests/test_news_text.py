"""Headline wording from OpenRouter: patience, checks, and the fixed wording as the way out."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bin import gtm_buffer_poster as g, reflex_poster as rp  # noqa: E402
from src.lib import news_text as nt, openrouter as o  # noqa: E402

HEAD = "Treasury Secretary Bessent: tariffs on China chips to rise 25%"
NEWS = {"line": "Bessent says China chip tariffs to rise 25%", "tags": ["#TreasurySecretary", "#Tariffs", "#China"]}
PROMO = ["#GetTimeBack", "#DontMissAMove", "#AutomaticNewsTrading", "#AutoReactToNews"]


def ans(line=NEWS["line"], tags=(("#TreasurySecretary", "Treasury Secretary"), ("#Tariffs", "tariffs"),
                                 ("#China", "China"))):
    return "Sure:\n```json\n" + json.dumps({"line": line, "tags": [{"tag": t, "from": f} for t, f in tags]}) + "\n```"


def test_good_answer():
    assert nt.check(ans(), HEAD) == NEWS


@pytest.mark.parametrize("line", ["Bessent says China chip tariffs to rise 40%", "Buy calls as China chip tariffs rise",
                                  "See reflex.trade on China chip tariffs", "Short", "Powell warns on China chip tariffs",
                                  "Markets crash hard as investors panic everywhere", "x" * 90,
                                  "China chip tariffs to rise, see bit.ly/fedx", "China chip tariffs t.co", "China chips a/b",
                                  "Powell: tariffs on China chips to rise 25%", "Tariffs on China chips to rise 25%, rally coming", "NVDA tariffs on China chips to rise"])
def test_bad_line_refused(line):
    with pytest.raises(ValueError):
        nt.check(ans(line), HEAD)


@pytest.mark.parametrize("tag", ["#BuyNow", "#GuaranteedReturns", "#ElonMusk", "#TSLA", "#TariffsBuy", "#ChinaCollapse",
                                 "#buychinachips", "#YoY"])
def test_a_tag_needs_more_than_a_quoted_source(tag):
    assert not nt._tag_ok(tag, HEAD)


@pytest.mark.parametrize("tag,head", [("#FOMC", "Fed minutes show a split"), ("#AIChipExportControls", "AI chip export controls"),
                                      ("#USTreasury", "U.S. Treasury's Bessent"), ("#FedWilliams", "Fed's Williams: x"),
                                      ("#BusanAgreement", "the Busan agreement"), ("#ChinaTrade", "China")])
def test_good_tags(tag, head):
    assert nt._tag_ok(tag, head)


def test_us_and_percent_are_not_links():
    assert nt.check(ans("U.S. tariffs on China chips to rise 25%"), HEAD.replace("tariffs", "U.S. tariffs"))["line"]


def test_an_answer_of_the_wrong_shape_moves_on(clock, monkeypatch):
    monkeypatch.setattr(o, "_ask", lambda k, m, *a: [].get("x") if m == "a" else "fine")
    assert o.chat("s", "u") == "fine"


def test_a_long_decimal_may_be_rounded():
    head = "US Core PCE Price Index YoY Actual 3.413079% (Forecast 3.3%)"
    tags = (("#CorePCE", "Core PCE"), ("#Inflation", "Price Index"))
    assert nt.check(ans("US Core PCE Price Index at 3.4%, forecast 3.3%", tags), head)["line"]
    with pytest.raises(ValueError):
        nt.check(ans("US Core PCE Price Index at 3.5%, forecast 3.3%", tags), head)


def test_tags_must_come_from_the_headline():
    got = nt.check(ans(tags=(("#Tariffs", "tariffs"), ("#China", "China"), ("#Powell", "Powell"),
                             ("#GetRich", "rise"), ("#Bad-Tag", "chips"))), HEAD)
    assert got["tags"] == ["#Tariffs", "#China"]
    with pytest.raises(ValueError):
        nt.check(ans(tags=(("#Powell", "Powell"), ("#China", "China"))), HEAD)


@pytest.fixture
def clock(monkeypatch):
    t = {"now": 0.0, "slept": []}
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("OPENROUTER_MODELS", "a,b")
    monkeypatch.setattr(o.time, "monotonic", lambda: t["now"])
    monkeypatch.setattr(o.time, "sleep", lambda s: (t["slept"].append(s), t.update(now=t["now"] + s)))
    return t


def test_retries_three_more_times_then_gives_up(clock, monkeypatch):
    asked = []
    monkeypatch.setattr(o, "_ask", lambda k, m, *a: asked.append(m) or (_ for _ in ()).throw(RuntimeError("429")))
    assert o.chat("s", "u") is None
    assert asked == ["a", "b"] * 4 and clock["slept"] == [10, 30, 60]


def test_bad_answer_moves_to_the_next_model(clock, monkeypatch):
    monkeypatch.setattr(o, "_ask", lambda k, m, *a: "no json" if m == "a" else ans())
    assert nt.describe(HEAD) == NEWS and clock["slept"] == []


def test_budget_ends_it(clock, monkeypatch):
    def slow(*a):
        clock["now"] += 150
        raise RuntimeError("slow")
    monkeypatch.setattr(o, "_ask", slow)
    assert o.chat("s", "u") is None and clock["now"] <= 570


def test_no_key(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    assert o.chat("s", "u") is None


class Resp:
    status_code = 200
    def __init__(self, chunks, clock): self.chunks, self.clock = chunks, clock
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def iter_content(self, _):
        for c in self.chunks:
            self.clock["now"] += 20
            yield c


def test_keepalive_bytes_do_not_beat_the_deadline(clock, monkeypatch):
    monkeypatch.setattr(o.requests, "post", lambda *a, **k: Resp([b" "] * 100, clock))
    with pytest.raises(RuntimeError, match="no full answer"):
        o._ask("k", "m", "s", "u", 60, 10)
    body = json.dumps({"choices": [{"message": {"content": " hi "}}]}).encode()
    monkeypatch.setattr(o.requests, "post", lambda *a, **k: Resp([b"  ", body], clock))
    assert o._ask("k", "m", "s", "u", 60, 10) == "hi"


# ------------------------------------------------------------------ the posts
def gtm(tmp_path, monkeypatch):
    d = tmp_path / "out" / "i1"
    d.mkdir(parents=True)
    (d / "clip.mp4").write_bytes(b"x")
    (d / "manifest.json").write_text(json.dumps({"facts": {"headline": HEAD}}))
    monkeypatch.setattr(g, "FEED", tmp_path / "out" / "feed.json")
    monkeypatch.setattr(g, "STATE_DIR", tmp_path / "state")
    body = "SPY puts: +65% in 14 minutes.\n\nReflex flagged SPY puts.\n\nNot investment advice.\n\n#Reflex #SPY #AI"
    x = ("🔴 Reflex read a headline bearish and flagged $QQQ puts. The option moved +246% within 4 minutes (0.53 → 1.83)."
         "\n\nConfirmed 65s after the headline.\n\nOption figures: best premium within 30 min, not a realized profit. "
         "Not investment advice. #Reflex #QQQ")
    return {"item_id": "reflex:signal:1", "ai_generated": False, "media": {"clip": str(d / "clip.mp4")},
            "channels": {"tiktok": {"text": body}, "linkedin": {"text": body}, "instagram_reels": {"text": body},
                         "youtube_shorts": {"title": "SPY puts: +65% in 14 minutes.", "description": body},
                         "x": {"text": x}}}


def test_gtm_texts_lose_the_realized_line_and_keep_the_disclaimer(tmp_path, monkeypatch):
    it = gtm(tmp_path, monkeypatch)
    it["item_id"] = "reflex:recap:1"
    cfg = g.Settings({"GTM_VIDEO_SPACING_MINUTES": "5", "GTM_VIDEO_CHANNELS": "x", "GTM_VIDEO_SLOTS_X": "daily 13:00",
                      "REFLEX_PROMO_TAGS": " ".join(PROMO)})
    for ch in it["channels"]:
        new = g.worded(it, ch, None, cfg, g._now())
        text = new["channels"][ch].get("description") or new["channels"][ch]["text"]
        assert g.problem(new, ch) is None and "realized" not in text
        assert "not investment advice" in text.lower() and text.count("#Reflex") == 1


def test_asked_once_per_headline_and_not_again_after_a_failure(tmp_path, monkeypatch):
    it, asked = gtm(tmp_path, monkeypatch), []
    monkeypatch.setattr(nt, "describe", lambda h, **k: asked.append(h))
    seen = {}
    assert g.news_for(it, seen) is None and g.news_for(it, seen) is None and len(asked) == 1
    monkeypatch.setattr(nt, "describe", lambda h, **k: asked.append(h) or NEWS)
    assert g.news_for(it, {}) == NEWS and g.news_for(it, {}) == NEWS and len(asked) == 2


class Tier:
    id, parent_id = "reflex", None
    raw = {"REFLEX_PROMO_TAGS": " ".join(PROMO), "REFLEX_AI_TEXT": "true", "REFLEX_X_LINK_REPLY": "false",
           "REFLEX_X_CTA_POINTER": "Sign-up link in bio", "REFLEX_CTA_URL": "https://reflex.facades.trade"}


ROW = {"id": 7, "headline": HEAD, "direction": "bearish", "symbol": "SPY", "move_bps": 21, "minutes_to_peak": 14,
       "hashtags": ["#Reflex", "#NewsAutoReact", "#SPY"],
       "premium": {"type": "put", "gain_pct": 65, "entry_premium": 1.42, "peak_premium": 2.35, "grade": "A"}}


def test_reflex_post(monkeypatch):
    monkeypatch.setattr(nt, "describe", lambda h, **k: NEWS)
    row = rp.with_news(Tier, ROW)
    li = rp.compose_for_channel(Tier, "LinkedIn", row)
    assert li.startswith("News hit: " + NEWS["line"]) and "+65%" in li and "#Tariffs" in li
    x = rp.signal_parts(Tier, "X", {**row, "published_at": "2026-12-23T20:51:43+00:00", "armed_at": "2026-12-23T20:52:00+00:00"})
    assert len(x) == 1 and rp.x_len(x[0]) <= 280 and "http" not in x[0] and "#TreasurySecretary" in x[0]
    assert "up 65% at best" in x[0] and "Dec 23, 3:51 PM ET" in x[0]
    old = rp.signal_parts(Tier, "X", ROW)                       # no news time on the row
    assert "ot investment advice" in old[0] and rp.x_len(old[0]) <= 280


def test_reflex_post_survives_a_broken_model(monkeypatch):
    monkeypatch.setattr(nt, "describe", lambda h, **k: 1 / 0)
    assert rp.with_news(Tier, ROW) is ROW
    assert "#Reflex" in rp.compose_for_channel(Tier, "X", ROW)
