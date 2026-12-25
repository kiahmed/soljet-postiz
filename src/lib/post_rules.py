"""What each platform accepts, in one place. Checked 2026-12-25 against:
  X          docs.x.com/fundamentals/counting-characters; one cashtag per post and the price of a
             link are X's API rules for our plan (not on that page: seen in its refusals and bills)
  Postiz     posts.service.ts validatePosts: X 280, LinkedIn 3000, measured by xlen.postiz_len
  Instagram  developers.facebook.com .../ig-user/media: 2200 characters, 20 @ tags;
             support.buffer.com "How hashtags work in Buffer": over 5 hashtags is refused
  TikTok     developers.tiktok.com direct-post: 2200 UTF-16 units; its app takes 5 hashtags
             (the API page gives no number)
  YouTube    developers.google.com/youtube/v3/docs/videos: title 100, description 5000, no < or >;
             support.google.com/youtube/answer/6390658: over 60 hashtags, all are ignored
  LinkedIn   3000 characters (Buffer and Postiz); no hashtag limit published
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from src.lib.xlen import postiz_len, utf16_len, x_len

_LINK = re.compile(r"https?://|www\.|\b[\w-]+\.[^\W\d_]{2,}\b", re.I)


@dataclass(frozen=True)
class Rules:
    text: int                           # YouTube: the description
    count: object = utf16_len           # how the text is measured
    title: int | None = None
    hashtags: int | None = None
    mentions: int | None = None
    cashtags: int | None = None
    links: bool = True
    angle: bool = True                  # < and > allowed


RULES = {
    "x": Rules(280, x_len, cashtags=1, links=False, angle=False),
    "linkedin": Rules(3000, postiz_len, angle=False),       # Postiz reads "<b" as a web page tag
    "tiktok": Rules(2200, hashtags=5),
    "instagram_reels": Rules(2200, hashtags=5, mentions=20),
    "youtube_shorts": Rules(5000, title=100, hashtags=60, angle=False),
}


def broken(ch: str, text: str | None, title: str | None = None) -> str | None:
    """Why the platform (or Buffer / Postiz in front of it) would refuse this text; None = fine."""
    r, out = RULES[ch], []
    text = text or ""
    if not text.strip():
        out.append("the text is missing")
    if (n := r.count(text)) > r.text:
        out.append(f"the text is {n} characters, the limit is {r.text}")
    if r.title:
        if not (title or "").strip():
            out.append("the title is missing")
        elif (n := utf16_len(title)) > r.title:
            out.append(f"the title is {n} characters, the limit is {r.title}")
    if not r.angle and re.search("[<>]", text + (title or "")):
        out.append("< and > are not allowed")
    for name, limit, found in (("hashtags", r.hashtags, re.findall(r"(?<![\w&])#\w+", text)),
                               ("mentions", r.mentions, re.findall(r"(?<!\w)@\w", text)),
                               ("cashtags", r.cashtags, re.findall(r"\$[A-Za-z]{1,6}\b", text))):
        if limit is not None and len(found) > limit:
            out.append(f"{len(found)} {name}, the limit is {limit}")
    if not r.links and _LINK.search(text):
        out.append("a link is not allowed (X charges 13x for it)")
    return f"{ch}: {'; '.join(out)}" if out else None
