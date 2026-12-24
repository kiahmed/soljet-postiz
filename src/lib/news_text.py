"""Headline -> one short "news hit" line and hashtags about that news.

The model only says what the headline is about. Everything it returns is checked
against the headline: every word in a tag must be in the headline (or the tag is
a known topic), and the line may not bring in a name or number the headline does not have. Figures,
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
# Topic tags that are fine without their words being in the headline.
TOPICS = {t.lower() for t in """FOMC Fed FederalReserve InterestRates MonetaryPolicy CentralBank CentralBanks Inflation
 CPI PPI PCE CorePCE JobsReport JobsData Payrolls Unemployment Economy USEconomy GDP Tariffs TradePolicy TradeTalks
 TradeWar USChina USChinaTrade Treasury USTreasury TreasurySecretary Treasuries BondMarket Bonds WhiteHouse Congress
 Senate Geopolitics MiddleEast Oil OilPrices CrudeOil OPEC Energy AI ArtificialIntelligence AIChips Chips ChipStocks
 Semiconductors ExportControls TechStocks BigTech Earnings Banks Housing RetailSales ConsumerSpending""".split()}
# Neutral words a tag may add to words that are in the headline (#BusanTradeDeal).
FILLER = {"us", "trade", "policy", "secretary", "president", "economy", "talks", "data", "the", "of", "and"}
# Market calls and predictions: only if the headline says it itself.
CALLS = re.compile(r"\b(rall|crash|soar|surg|plung|tank|boom|jump|spik|slump|tumbl|coming|will\b|expect|imminent|"
                   r"bull|bear)\w*", re.I)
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
    return re.sub(r"\s+", " ", re.sub(r"\bU\.S\.?", "US", s.replace("’", "'"))).strip().lower()


def _stems(s: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[a-z]{2,}", _norm(s))}


def _tag_ok(tag: str, headline: str) -> bool:
    """Our own test of the tag's text; the model's word for where it came from is not enough."""
    name = tag[1:]
    parts = [p.lower() for p in re.findall(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+", name)]
    if name.lower() in BANNED_TAGS or BANNED_WORDS.search(" ".join(parts)) or BANNED_WORDS.search(name):
        return False
    if name.lower() in TOPICS:
        return True
    words = _stems(headline) | set(re.findall(r"\d+", headline))
    own = [p for p in parts if p not in FILLER]
    return bool(own) and all(p[:5] in words for p in own)


def check(answer: str, headline: str) -> dict:
    """{"line", "tags"} or ValueError. A bad tag is dropped; too few left, or a bad line, refuses it all."""
    d = openrouter.parse_json(answer)
    head = _norm(headline)
    tags: list[str] = []
    for t in d.get("tags") or []:
        tag, src = "#" + str(t["tag"]).lstrip("#").strip(), _norm(str(t["from"]))
        ok = (re.fullmatch(r"#[A-Za-z][A-Za-z0-9]{1,24}", tag) and _tag_ok(tag, headline)
              and len(src) > 1 and src in head and tag.lower() not in {x.lower() for x in tags})
        if ok:
            tags.append(tag)
    if len(tags) < 2:
        raise ValueError("fewer than 2 usable tags")
    line = re.sub(r"\s+", " ", str(d.get("line") or "")).strip().rstrip(".")
    if not 10 <= len(line) <= LINE_MAX:
        raise ValueError(f"line length {len(line)}")
    # plain characters only, and nothing shaped like a web address ("U.S." and "3.4%" are fine)
    if (re.search(r"[^\w\s.,:;'’\"“”%&()+\-–—−?!]|\b[\w-]+\.[^\W\d_]{2,}", line) or BANNED_WORDS.search(line)):
        raise ValueError(f"line not allowed: {line!r}")
    nums = re.findall(r"\d+(?:\.\d+)?", headline)
    nums += [f"{float(n):.{p}f}" for n in nums if "." in n for p in (1, 2)]
    if set(re.findall(r"\d+(?:\.\d+)?", line)) - set(nums):
        raise ValueError(f"number not in the headline: {line!r}")
    for m in CALLS.finditer(line):
        if m.group(1).lower() not in head:
            raise ValueError(f"market call not in the headline: {m.group()!r}")
    words = _stems(line) - {c[:5] for c in COMMON}
    if not words or len(words - _stems(headline)) > len(words) / 3:
        raise ValueError(f"line strays from the headline: {line!r}")
    known = _stems(headline) | {c[:5] for c in COMMON}
    for name in re.findall(r"\b(?:[A-Z][a-z]{2,}|[A-Z]{2,})", line):
        if name.lower()[:5] not in known:
            raise ValueError(f"name not in the headline: {name!r}")
    return {"line": line, "tags": tags[:5]}


def describe(headline: str, *, budget_s: float | None = None) -> dict | None:
    headline = " ".join((headline or "").split())
    if not headline:
        return None
    return openrouter.chat(SYSTEM, f"Headline: {headline}", accept=lambda t: check(t, headline), budget_s=budget_s)


def pick_tags(brand: list[str], news: list[str], promo: list[str], rest: list[str], *, seed: int = 0,
              promo_max: int = 2) -> list[str]:
    """Brand first, then news and promo tags in turn, so trimming from the end keeps
    both kinds. promo_max promo tags a post, rotating by seed."""
    k = seed % len(promo) if promo else 0
    promo = (promo[k:] + promo[:k])[:promo_max]
    mixed = [t for i in range(max(len(news), len(promo))) for t in news[i:i + 1] + promo[i:i + 1]]
    out: list[str] = []
    for t in brand + mixed + rest:
        if t.lower() not in {x.lower() for x in out}:
            out.append(t)
    return out
