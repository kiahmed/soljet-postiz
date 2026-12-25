"""One set of limits per platform, measured the way Postiz and Buffer measure."""
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.lib import reflex_text as t  # noqa: E402
from src.lib.post_rules import RULES, broken  # noqa: E402
from src.lib.xlen import postiz_len, x_len  # noqa: E402

# refused by Postiz on 2026-12-25 ("post is too long"): 280 characters, 284 for Postiz
REFUSED = ("Past Reflex performance\n🔴 Dec 22, 12:03 PM ET: S&P downgrades Nvidia to AA-; outlook negative.\n"
           "Reflex read it as bearish in 17 seconds and the market agreed. $QQQ puts: up 27% at best within 26 minutes.\n"
           "Not investment advice. Sign-up link in bio\n#Reflex #Nvidia #HandsFreeTrading")


def test_x_is_counted_like_postiz():
    assert x_len(REFUSED) == 284 and "284 characters, the limit is 280" in broken("x", REFUSED)
    assert x_len(REFUSED.replace("S&P", "SP")) == 279
    assert x_len("AT&T <5% > 3%\u00a0x") == 30 and x_len("🔴→") == 4      # Postiz's own functions: 30 and 4
    assert postiz_len("S&P") == 7


@pytest.mark.parametrize("past", [False, True])
@pytest.mark.parametrize("pad", range(0, 60, 3))
def test_an_ampersand_headline_always_fits_x(pad, past):
    s = t.Signal(when=datetime(2026, 12, 22, 12, 3, tzinfo=t.ET), ticker="QQQ", side="puts", bullish=False, gain=27,
                 minutes=26, call_s=17, headline="S&P downgrades AT&T and P&G" + " w" * (pad // 2), past=past)
    x = t.for_x(s, ["#HandsFreeTrading", "#GetTimeBack"], "Sign-up link in bio")
    assert broken("x", x) is None and "S&P" in x and "&amp;" not in x


@pytest.mark.parametrize("ch,text,title,why", [
    ("x", "up $SPY $QQQ", None, "2 cashtags"), ("x", "see reflex.trade", None, "a link"),
    ("x", "", None, "missing"), ("linkedin", "&" * 601, None, "3005 characters"), ("linkedin", "a <b", None, "< and >"),
    ("tiktok", "😀" * 1101, None, "2202 characters"), ("tiktok", "#a #b #c #d #e #f", None, "6 hashtags"),
    ("instagram_reels", "#a #b #c #d #e #f", None, "6 hashtags"), ("instagram_reels", "@a " * 21, None, "21 mentions"),
    ("youtube_shorts", "d", "", "title is missing"), ("youtube_shorts", "d", "t" * 101, "title is 101"),
    ("youtube_shorts", "Fed > 4%", "t", "< and >"), ("youtube_shorts", "d" * 5001, "t", "5001 characters")])
def test_each_platforms_limits(ch, text, title, why):
    assert why in broken(ch, text, title)


def test_texts_inside_the_limits_pass_and_our_tag_counts_fit():
    ok = "S&P up. $SPY calls\n#a #b #c"
    assert not any(broken(ch, ok, "S&P") for ch in RULES)
    assert all(t.MAX_TAGS[ch] <= (r.hashtags or 99) for ch, r in RULES.items())


def test_angle_brackets_in_a_headline_become_words():
    assert t.plain_headline("US CPI <3%, core >$2; A -> B <b>x") == "US CPI under 3%, core over $2; A to B b x"
