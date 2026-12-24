"""The owner's standard, on every channel's text."""
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.lib import reflex_text as t  # noqa: E402

BENEFIT = ["#AutoNewsTrading", "#TradeTheNews", "#GetTimeBack", "#PowerOfReflex", "#HandsFreeTrading"]


def sig(headline="US and China extend the Busan agreement", **kw):
    return t.Signal(**{**dict(when=datetime(2026, 12, 23, 15, 51, 43, tzinfo=t.ET), headline=headline, ticker="QQQ",
                              side="calls", bullish=True, gain=269, minutes=17, call_s=17, entry=.29, peak=1.07), **kw})


@pytest.mark.parametrize("past", [False, True])
@pytest.mark.parametrize("headline", ["Short", "word " * 60, "Nvidia hires a new CEO - WSJ. $NVDA", "🔴" * 60 + " x"])
def test_x_always_fits_with_date_figures_and_note(headline, past):
    x = t.for_x(sig(headline, past=past), BENEFIT, "Sign-up link in bio")
    assert t.x_len(x) <= 280 and x.count("$") == 1 and "WSJ" not in x and "http" not in x
    assert "Dec 23, 3:51 PM ET" in x and "up 269% at best" in x and "Not investment advice." in x


def test_long_form():
    s = t.long_form(sig(past=True, confirm_s=57), "linkedin", BENEFIT, "Join: https://x.y")
    assert s.startswith("Past Reflex performance\n") and "57 seconds after the news" in s and t.SLOGAN in s
    assert t.NOTE in s and "realized" not in s and sum(b in s for b in BENEFIT) == 4
    assert len(t.tags(sig(), "tiktok", BENEFIT)) == 5


def test_title_keeps_the_date_when_past():
    assert all(len(x) <= 100 for x in (t.title(sig("w " * 90)), t.title(sig("w " * 90, past=True))))
    assert "Dec 23" in t.title(sig("w " * 90, past=True)) and "Dec 23" in t.title(sig(past=True))


def test_a_report_stays_a_report_and_a_miss_is_said():
    assert t.plain_headline("X did Y - WSJ. $NVDA") == "X did Y (reported)"
    assert sig("X did Y - WSJ", news={"line": "X did Y", "tags": []}).what == "X did Y (reported)"
    assert "didn't go our way" in t.for_x(sig(gain=-25), BENEFIT)


def test_no_links_from_a_headline():
    assert t.plain_headline("Amazon.com and C3.ai fall, S.Korea too https://a.b/c") == "Amazon and C3 fall, S. Korea too"


def test_a_quote_keeps_its_speaker():
    h = "US Commerce Secretary Lutnick: You can't let Nvidia off the hook."
    assert sig(h, news={"line": "You can't let Nvidia off the hook", "tags": []}).what.startswith("US Commerce Secretary Lutnick: You")
    assert sig(h, news={"line": "Lutnick: no letup on Nvidia", "tags": []}).what == "Lutnick: no letup on Nvidia"


def test_x_gets_a_benefit_tag_that_fits():
    x = t.for_x(sig("Nvidia gives Amazon a full year to pay for chips", past=True, news=None, extra_tags=["#Nvidia"]),
                ["#AVeryVeryVeryLongBenefitTagThatNeverFits", "#GetTimeBack"], "Sign-up link in bio")
    assert t.x_len(x) <= 280 and x.endswith("#Reflex #Nvidia #GetTimeBack")


@pytest.mark.parametrize("prefix,shown", [
    ("Al Arabiya sources: ", ""), ("Fars News: ", ""), ("Reuters: ", ""), ("US Official to Al Jazeera: ", "US Official: "),
    ("Nvidia $NVDA CEO Huang: ", "Nvidia NVDA CEO Huang: "), ("Fed's Waller: ", "Fed's Waller: ")])
@pytest.mark.parametrize("news", [None, {"line": "Talks will go on", "tags": []}])
def test_speakers_stay_and_news_sources_never_show(prefix, shown, news):
    what = sig(prefix + "Talks will go on.", news=news).what
    assert what == shown + "Talks will go on" + ("" if shown else " (reported)")


def test_sources_at_the_end_or_inside_never_show():
    assert t.plain_headline("Officials debate targets - NBC, citing sources") == "Officials debate targets (reported)"
    assert t.plain_headline("Huang: Found out in NYT news story that X") == "Huang: Found out in news story that X"
    assert t.plain_headline("Trump: Half-point cut - a big one - is coming") == "Trump: Half-point cut - a big one - is coming"
