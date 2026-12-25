"""The text of every Reflex post, image or video, on every channel.

Owner's standard (2026-12-24, GTM-platfrom/docs/reference/quality_standard.md):
real facts from the signal's record, in full sentences: when the news broke,
what it said, what Reflex did within seconds, how the market moved ("at best"),
and what Reflex does for you: it trades the news automatically, it is not just a
signal app. Always "Not investment advice", never a promise of profit, never the
news source, and always the date, so a text stays true whenever it posts.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from src.lib.news_text import pick_tags
from src.lib.xlen import x_len

ET = ZoneInfo("America/New_York")
SLOGAN = "News breaks. Reflex flexes."
SHORT_NOTE = "Not investment advice."
NOTE = ("Information only, not investment advice. Trading involves risk. "
        "Past results don't guarantee future ones.")
BENEFITS = (
    "Reflex is more than a signal app. It reads breaking news, places the trade for you automatically and can "
    "manage it with your take profit and stop loss, while you're away from the screen.",
    "You didn't have to be watching. Reflex reads the news the second it breaks, waits for the market to agree and "
    "places the trade for you, automatically.",
    "Nobody can watch every headline all day. Reflex does, and it trades the news for you: it enters when the market "
    "agrees and can exit at your take profit or stop loss.",
)
# TikTok and Instagram take five hashtags; X takes what fits.
MAX_TAGS = {"tiktok": 5, "instagram_reels": 5, "linkedin": 8, "youtube_shorts": 9, "x": 5}

# Never name the news source (owner's standard).
_OUTLET = re.compile(
    r"\b(?:reuters|bloomberg|cnbc|wsj|wall street journal|nyt|new york times|washington post|wapo|ft|financial times|"
    r"axios|politico|semafor|punchbowl|the information|barron'?s|marketwatch|business insider|associated press|ap|afp|"
    r"cnn|nbc|abc|cbs|msnbc|fox(?: news| business)?|bbc|sky(?: news)?|nikkei|kyodo|yonhap|xinhua|global times|cctv|caixin|scmp|"
    r"al arabiya|al jazeera|al hadath|al mayadeen|fars|tasnim|irna|isna|mehr|spa|wam|tass|interfax|ria|ifx|n12|kan|ynet|"
    r"haaretz|channel \d+|sources?|news)\b", re.I)
_WHO = re.compile(r"([A-Z][^:.]{1,60}): (?=\S)")


@dataclass
class Signal:
    when: datetime              # when the news broke
    headline: str
    ticker: str
    side: str                   # calls | puts
    bullish: bool
    gain: int                   # the option's best, percent
    minutes: int | None
    call_s: int | None          # news -> Reflex's call
    confirm_s: int | None = None
    entry: float | None = None
    peak: float | None = None
    news: dict | None = None    # {"line", "tags"} from news_text
    past: bool = False
    seed: int = 0
    extra_tags: list[str] = field(default_factory=list)

    @property
    def what(self) -> str:
        """The news in one line: the model's, else the headline itself."""
        line = (self.news or {}).get("line")
        if not line:
            return plain_headline(self.headline)
        whole = plain_headline(self.headline, limit=1000)
        line, who = plain_headline(line), _WHO.match(whole)
        if who and who[1].split()[-1].lower() not in line.lower():
            line = f"{who[1]}: {line}"          # a quote always says whose it is
        return line + (" (reported)" if whole.endswith("(reported)") and not line.endswith("(reported)") else "")


def plain_headline(h: str, limit: int = 110) -> str:
    """The headline without its trailing tickers and news source, and without cashtags
    (X takes one per post, and that one is the trade's)."""
    h = re.sub(r"https?://\S+|www\.\S+", "", h)          # X charges 13x for a post with a link
    h = re.sub(r"\b([\w-]+)\.(?:com|trade|ai|io|net|org|co)\b(?:/\S*)?", r"\1", h, flags=re.I)
    h = re.sub(r"\b([\w-]+)\.(?=[^\W\d_]{2,}\b)", r"\1. ", h)
    h = re.sub(r"\s*[-=]+>\s*", " to ", h)                # YouTube and Postiz take no < or >
    h = re.sub(r"<\s*(?=[$\d])", "under ", h)
    h = re.sub(r">\s*(?=[$\d])", "over ", h)
    h = " ".join(re.sub("[<>]", " ", h).split())
    h = re.sub(r"(?:[\s,]*\$[A-Z]{1,6}\b\.?)+$", "", h).rstrip(" .")
    who, sourced = _WHO.match(h), False
    if who:
        name = re.sub(r" to (.+)$", lambda m: "" if _OUTLET.search(m[1]) else m[0], who[1])
        sourced = bool(_OUTLET.search(name))    # "Reuters: …", "Al Arabiya sources: …"
        rest = h[who.end():]
        h = rest[:1].upper() + rest[1:] if sourced else f"{name}: {rest}"
    tail = re.search(r"\s+[-–—]\s+([^-–—]{2,60})$", h)
    if tail and _OUTLET.search(tail[1]):        # "… - NBC, citing sources"
        h, sourced = h[:tail.start()], True
    h = re.sub(rf"(?!news|source){_OUTLET.pattern}(?:'s)?\s+(?=(?:news\s+)?(?:story|report|article|interview)\b)", "", h, flags=re.I)
    h, cut = re.subn(r"\s+[-–—]\s*[A-Z][\w.&' ]{1,30}$", "", h)               # "… - Some Outlet"
    h = re.sub(r"\$(?=[A-Z])", "", h).rstrip(" .")
    h = re.sub(r"\d+\.\d{3,}", lambda m: f"{float(m.group()):.1f}", h)
    if len(h) > limit:
        h = h[:limit].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"
    return h + (" (reported)" if cut or sourced else "")   # a report must not read as a fact


def _stop(line: str) -> str:
    return line if line.endswith(("…", "!", "?")) else line + "."


def _clock(t: datetime) -> str:
    t = t.astimezone(ET)
    return f"{t.strftime('%I:%M %p').lstrip('0')} ET"


def _n(n: int, unit: str) -> str:
    return f"{n} {unit}{'' if n == 1 else 's'}"


def _move(s: Signal) -> str:
    """"up 269% at best within 17 minutes"; a miss is said plainly."""
    if s.gain <= 0:
        return f"didn't go our way, {s.gain}% at best".replace("-", "−")
    return f"up {s.gain}% at best" + (f" within {_n(s.minutes, 'minute')}" if s.minutes else "")


def tags(s: Signal, channel: str, benefit: list[str]) -> list[str]:
    brand = ["#Reflex"] + (["#Shorts"] if channel == "youtube_shorts" else [])
    news = (s.news or {}).get("tags") or s.extra_tags
    out = pick_tags(brand, news, benefit, [], seed=s.seed, promo_max=4)
    return out[:MAX_TAGS[channel]]


def for_x(s: Signal, benefit: list[str], pointer: str | None = None) -> str:
    """One post, no link, one cashtag, at most 280."""
    t = s.when.astimezone(ET)
    head = f"{'🟢' if s.bullish else '🔴'} {t:%b} {t.day}, {_clock(t)}: {_stop(s.what)}"
    if s.past:
        head = "Past Reflex performance\n" + head
    view = "bullish" if s.bullish else "bearish"
    fast = f" in {_n(s.call_s, 'second')}" if s.call_s else ""
    long = (f"Reflex read it as {view}{fast} and the market agreed. ${s.ticker} {s.side}: {_move(s)}. "
            "It trades the news for you, automatically.")
    short = f"Reflex read it as {view}{fast} and the market agreed. ${s.ticker} {s.side}: {_move(s)}."
    end = " ".join(x for x in (SHORT_NOTE, pointer) if x)
    if pointer and x_len(f"{head}\n{short}\n{end}\n{' '.join(tags(s, 'x', benefit)[:3])}") > 280:
        end = f"{SHORT_NOTE} Link in bio"       # room for a third hashtag
        short = short.replace(" and the market agreed.", "; the market agreed.")
    all_tags = tags(s, "x", benefit)

    def build(h, body, k):
        return f"{h}\n{body}\n{end}" + (f"\n{' '.join(all_tags[:k])}" if k else "")

    bare = head.split("\n")[-1]                     # still dated
    tries = [(head, long, k) for k in (5, 4, 3)] + [(head, short, k) for k in (5, 4, 3, 2)]
    tries += [(bare, short, k) for k in (4, 3, 2)]
    for h, body, k in tries:
        text = build(h, body, k)
        if x_len(text) <= 280:
            if not set(all_tags[:k]) & set(benefit):    # always say what Reflex does for you, if any tag fits
                text += next((f" {b}" for b in benefit if x_len(f"{text} {b}") <= 280), "")
            return text
    for k in (3, 2, 1, 0):                      # a long headline: shorten it, never the date, figures or note
        over = x_len(build(bare, short, k)) - 280
        cut = s.what if over <= 0 else s.what[:max(0, len(s.what) - over - 1)].rsplit(" ", 1)[0].rstrip(" ,;:.…") + "…"
        text = build(bare.replace(_stop(s.what), _stop(cut)), short, k)
        if x_len(text) <= 280 and (len(cut) >= 60 or k == 0):
            return text
    return build(bare.replace(_stop(s.what), "breaking news."), short, 0)


def long_form(s: Signal, channel: str, benefit: list[str], cta: str | None) -> str:
    t = s.when.astimezone(ET)
    head = f"{'🟢' if s.bullish else '🔴'} {t:%A}, {t:%B} {t.day}, {_clock(t)}: {_stop(s.what)}"
    if s.past:
        head = "Past Reflex performance\n" + head
    view = "bullish" if s.bullish else "bearish"
    fast = f"within {_n(s.call_s, 'second')}" if s.call_s else "as it landed"
    agreed = f"It did, {_n(s.confirm_s, 'second')} after the news." if s.confirm_s else "It did."
    prices = f" went from {s.entry:.2f} to {s.peak:.2f}," if s.entry and s.peak and s.gain > 0 else ":"
    story = (f"Reflex read the headline {fast}, took it as {view} and waited for the market to agree. {agreed} "
             f"{s.ticker} {s.side}{prices} {_move(s)}.")
    return "\n\n".join(x for x in (head, story, BENEFITS[s.seed % len(BENEFITS)], SLOGAN, cta, NOTE,
                                   " ".join(tags(s, channel, benefit))) if x)


def title(s: Signal) -> str:
    """YouTube, at most 100."""
    t = s.when.astimezone(ET)
    move = f"{s.ticker} {s.side} {_move(s)}"
    day = f"{t:%b} {t.day}"
    tries = [f"{s.what} | {move}", f"{s.what} | {move.split(' within ')[0]}", f"{s.what} | {s.ticker} {s.side}",
             f"{day}: {move}"]
    if s.past:
        tries = [f"Past Reflex performance, {day}: {s.what}", f"{day}: {s.what}", f"Past Reflex performance, {day}: {move}",
                 f"{day}: {move}"]
    return next(x for x in tries if len(x) <= 100)
