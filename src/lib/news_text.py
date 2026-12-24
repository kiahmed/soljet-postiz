"""Headline -> one short "news hit" line and hashtags about that news.

The model only says what the headline is about. Everything it returns is checked
against the headline: each tag must name the headline words it comes from, and
the line may not bring in a name or number the headline does not have. Figures,
tickers and claims stay with the poster's own fixed wording.
"""
from __future__ import annotations

import re

from src.lib import openrouter

LINE_MAX = 70
BANNED_TAGS = {"passiveincome", "makemoney", "makemoneyonline", "getrich", "financialfreedom", "moneymaking",
               "forexsignals", "guaranteedprofit", "0dte", "fyp", "foryou", "viral", "followme", "breaking",
               "breakingnews", "us", "usa", "yoy", "mom", "qoq", "actual", "forecast", "previous", "news", "stocks",
               "trading"}
BANNED_WORDS = re.compile(r"guarantee|risk.?free|can'?t lose|easy money|free money|get rich|passive income|"
                          r"sure thing|to the moon|0dte|\bbuy\b|\bsell\b|\byou should\b|profit", re.I)
COMMON = {"a", "an", "the", "and", "or", "of", "in", "on", "to", "for", "with", "as", "by", "at", "from", "its",
          "is", "are", "was", "after", "over", "than", "us", "u.s", "news", "hit", "hits", "market", "markets"}

SYSTEM = f"""You label market news for social posts. Given one headline, return ONLY this JSON:
{{"line": "...", "tags": [{{"tag": "#...", "from": "..."}}]}}

line: the news itself, short and punchy, at most {LINE_MAX} characters, in the headline's own words.
 Do not say what the market did, do not advise, no hype. No hashtags, links, emoji, or final period.
 Use a number only if it is in the headline; round long decimals to one place (3.413079% -> 3.4%).
tags: 3 to 5 hashtags people really search or follow for THIS news, best known first. Name the event,
 the institution, the person speaking and the topic: Fed minutes -> #FOMC #FederalReserve #InterestRates;
 the Treasury Secretary on tariffs -> #TreasurySecretary #Tariffs #TradePolicy; Trump on chips -> #Trump #Chips.
 A surname that could be anyone gets the institution in front: #FedWilliams, not #Williams.
 Letters and digits only, CamelCase. No general tags (#Stocks, #Trading, #News), no tickers.
 "from" is the exact words copied from the headline that justify the tag."""


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("’", "'")).strip().lower()


def _stems(s: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[a-z]{2,}", _norm(s))}


def check(answer: str, headline: str) -> dict:
    """{"line", "tags"} or ValueError. A bad tag is dropped; too few left, or a bad line, refuses it all."""
    d = openrouter.parse_json(answer)
    head = _norm(headline)
    tags: list[str] = []
    for t in d.get("tags") or []:
        tag, src = "#" + str(t["tag"]).lstrip("#").strip(), _norm(str(t["from"]))
        ok = (re.fullmatch(r"#[A-Za-z][A-Za-z0-9]{1,24}", tag) and tag[1:].lower() not in BANNED_TAGS
              and len(src) > 1 and src in head and tag.lower() not in {x.lower() for x in tags})
        if ok:
            tags.append(tag)
    if len(tags) < 2:
        raise ValueError("fewer than 2 usable tags")
    line = re.sub(r"\s+", " ", str(d.get("line") or "")).strip().rstrip(".")
    if not 10 <= len(line) <= LINE_MAX:
        raise ValueError(f"line length {len(line)}")
    if re.search(r"[#@$]|https?:|www\.|\w\.(com|ai|io|net|org|trade)\b", line, re.I) or BANNED_WORDS.search(line):
        raise ValueError(f"line not allowed: {line!r}")
    nums = re.findall(r"\d+(?:\.\d+)?", headline)
    nums += [f"{float(n):.{p}f}" for n in nums if "." in n for p in (1, 2)]
    if set(re.findall(r"\d+(?:\.\d+)?", line)) - set(nums):
        raise ValueError(f"number not in the headline: {line!r}")
    words = _stems(line) - {c[:5] for c in COMMON}
    if not words or len(words - _stems(headline)) > len(words) / 3:
        raise ValueError(f"line strays from the headline: {line!r}")
    known = _stems(headline) | {c[:5] for c in COMMON}
    for name in re.findall(r"(?<=\s)[A-Z][a-z]{2,}", line):
        if name.lower()[:5] not in known:
            raise ValueError(f"name not in the headline: {name!r}")
    return {"line": line, "tags": tags[:5]}


def describe(headline: str, *, budget_s: float | None = None) -> dict | None:
    headline = " ".join((headline or "").split())
    if not headline:
        return None
    return openrouter.chat(SYSTEM, f"Headline: {headline}", accept=lambda t: check(t, headline), budget_s=budget_s)


def pick_tags(brand: list[str], news: list[str], promo: list[str], rest: list[str], *, seed: int = 0) -> list[str]:
    """Brand first, then news and promo tags in turn, so trimming from the end keeps
    both kinds. Two promo tags a post, rotating by seed."""
    k = seed % len(promo) if promo else 0
    promo = (promo[k:] + promo[:k])[:2]
    mixed = [t for i in range(max(len(news), len(promo))) for t in news[i:i + 1] + promo[i:i + 1]]
    out: list[str] = []
    for t in brand + mixed + rest:
        if t.lower() not in {x.lower() for x in out}:
            out.append(t)
    return out
