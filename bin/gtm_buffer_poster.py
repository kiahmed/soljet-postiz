#!/usr/bin/env python3
"""Schedule the GTM platform's approved Reflex videos. Runs in the cloud: bin/video_cloud.py
(Cloud Run reflex-poster) sets STORE and calls sync(); bin/drafts.py uses the same text
functions for the drafts on GTM's board. Nothing on the laptop posts or drafts videos.

TikTok, Instagram Reels and YouTube Shorts go through Buffer; LinkedIn and X go direct
(REFLEX_DIRECT_CHANNELS) or through Postiz. Undoing or changing an approval deletes the
queued post again.

Posting time (GTM_VIDEO_* in products/facades/reflex_tier.config):
  live  today's signal, or an intro: right after the approval, videos
        GTM_VIDEO_SPACING_MINUTES apart
  past  a signal or recap from an earlier day: its channel's next free slot,
        and its text says it is past performance
The text is src/lib/reflex_text.py's; the text the owner approved comes back as `final`.

Never posts twice: the receipt is written BEFORE the post is created, and an
unknown outcome (timeout, crash) is reported, not retried.

Without STORE the state is files in data/gtm_buffer/ (the tests use that).
`make gtm-buffer-check` shows which accounts are connected.
"""
from __future__ import annotations

import base64
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
from src.lib.direct import Later, MissingKey, Rejected, said  # noqa: E402,F401  (Rejected: refused, nothing was posted)
from src.lib.post_rules import broken  # noqa: E402

ET = ZoneInfo("America/New_York")
FEED = Path("/mnt/c/soljet_dev/GTM-platfrom/outbox/reflex/feed.json")
STATE_DIR = REPO_ROOT / "data" / "gtm_buffer"
API = "https://api.buffer.com"
UPLOADS = "https://uploads.buffer.com/uploads"
MAX_CLIP = 100 * 1024 * 1024          # Buffer's limit for a one-request upload
COVERS = ("tiktok", "instagram_reels")          # where Buffer can choose the cover
COVER_MS, MAX_COVER_MS = 1500, 60_000
MIN_LEAD = timedelta(minutes=10)      # never aim at a slot closer than this
LIVE_LEAD = timedelta(minutes=2)      # same, for a live video
PAUSE_LEAD = timedelta(minutes=2)     # a post due sooner than this is left to go out
MAX_QUEUED = 10                       # Buffer free plan, per channel
LIVE_ROOM = 2                         # of those, kept free for live videos
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

# feed channel -> who posts it, the service there, and the account it must be
# (None = the only one connected). Slots and timing are in the tier config.
CHANNELS = {
    "tiktok": {"via": "buffer", "service": "tiktok", "account": "reflex_news_trades"},
    "instagram_reels": {"via": "buffer", "service": "instagram", "account": None},
    "youtube_shorts": {"via": "buffer", "service": "youtube", "account": None},
    "linkedin": {"via": "postiz", "service": "linkedin-page", "account": "Reflex"},
    "x": {"via": "postiz", "service": "x", "account": "REFLEX"},
}
# channels the cloud can post itself (REFLEX_DIRECT_CHANNELS): the receipt holds the slot and
# publish_due() posts it then; the others are handed to Buffer or Postiz ahead of time
DIRECT = {"x", "linkedin", "youtube_shorts"}
DUE_LEAD = timedelta(minutes=3)
PLAN_FIXED = timedelta(hours=1)
YT_CATEGORIES = {"Education": "27", "People & Blogs": "22", "News & Politics": "25"}


# None = GTM's outbox folder and data/gtm_buffer/ on this machine. In the cloud
# bin/video_cloud.py puts its bucket + Supabase store here; the rules are the same.
STORE = None


class Settings:
    """GTM_VIDEO_* from the Reflex tier config; read on every pass, so edits need no restart."""
    def __init__(self, raw: dict):
        get = lambda k: str(raw.get("GTM_VIDEO_" + k) or "").strip()  # noqa: E731
        self.channels = [c.strip() for c in get("CHANNELS").split(",") if c.strip()]
        self.ai_text = str(raw.get("REFLEX_AI_TEXT") or "").strip().lower() == "true"
        self.promo = str(raw.get("REFLEX_PROMO_TAGS") or "").split()
        self.pointer = raw.get("REFLEX_X_CTA_POINTER")
        self.spacing = timedelta(minutes=int(get("SPACING_MINUTES")))
        self.cleanup = timedelta(hours=float(get("CLEANUP_HOURS"))) if get("CLEANUP_HOURS") else None
        self.one_a_day = {c.strip() for c in get("ONE_A_DAY").split(",") if c.strip()}
        self.direct = {c.strip() for c in str(raw.get("REFLEX_DIRECT_CHANNELS") or "").split(",") if c.strip()}
        if self.direct - DIRECT:
            raise RuntimeError(f"REFLEX_DIRECT_CHANNELS: only {sorted(DIRECT)}")
        self.slots = {c: self._slots(get("SLOTS_" + c.upper())) for c in self.channels}
        bad = [c for c in self.channels if c not in CHANNELS or not self.slots[c]]
        if bad:
            raise RuntimeError(f"bad GTM_VIDEO_ config: channels {bad}")

    @staticmethod
    def _slots(text: str) -> list[tuple[int, time]]:
        """'Mon 09:00, Sat 17:00' or 'daily 12:00', Eastern time."""
        out = []
        for part in filter(None, (x.strip() for x in text.split(","))):
            day, at = part.split()
            days = range(7) if day.lower() == "daily" else [DAYS.index(day.lower()[:3])]
            out += [(d, time.fromisoformat(at)) for d in days]
        return sorted(out)


def via_of(ch: str, cfg: Settings) -> str:
    return "direct" if ch in cfg.direct and STORE else CHANNELS[ch]["via"]


def _who(r: dict, ch: str) -> str:
    return {"x": "X", "linkedin": "LinkedIn", "youtube_shorts": "YouTube"}[ch] if r["via"] == "direct" else r["via"].title()


def _tier() -> dict:
    from src.lib.config_loader import load_tier
    return load_tier("reflex").raw


def settings() -> Settings:
    return Settings(_tier())


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _log(event: str, **kw) -> None:
    print(json.dumps({"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                      "event": event, **kw}, default=str), flush=True)


def _read(name: str, default: dict) -> dict:
    if STORE:
        return STORE.read(name, default)
    p = STATE_DIR / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def _write(name: str, data: dict) -> None:
    if STORE:
        return STORE.write(name, data)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_DIR / (name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(STATE_DIR / name)


def _watchdog():
    """ops/scheduler/watchdog.py: the Postiz failure emails (.env reader, sender)."""
    spec = importlib.util.spec_from_file_location("watchdog", REPO_ROOT / "ops/scheduler/watchdog.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _env() -> dict:
    """.env here; the service's own environment on Cloud Run."""
    return {**os.environ, **_watchdog()._dotenv()}


def alert(subject: str, body: str) -> None:
    """Same mailbox as the Postiz failure emails. Never breaks the run."""
    _log("alert", subject=subject, body=body)
    try:
        wd = _watchdog()
        env = _env()
        wd._send(env, _tier().get("REFLEX_ALERT_TO") or wd._recipient("reflex", env), f"[Reflex poster] {subject}", body)
    except Exception as e:  # noqa: BLE001
        _log("alert_failed", error=type(e).__name__)


# --------------------------------------------------------------------- Buffer
class Unanswered(Rejected):
    """Buffer answered with an error instead of a result. Nothing to read; whether it wrote is not certain."""


class Buffer:
    def __init__(self, key: str):
        self.key = key

    def _http(self, url: str, body: bytes, headers: dict, timeout: int):
        req = urllib.request.Request(url, body, {"Authorization": f"Bearer {self.key}",
                                                 "User-Agent": "python-client", **headers}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            detail = e.read()[:300].decode("utf-8", "replace")
            if 400 <= e.code < 500 and e.code != 408:
                raise Rejected(f"HTTP {e.code}: {detail}") from None
            raise RuntimeError(f"HTTP {e.code}: {detail}") from None

    def gql(self, query: str, variables: dict | None = None) -> dict:
        out = self._http(API, json.dumps({"query": query, "variables": variables or {}}).encode(),
                         {"Content-Type": "application/json"}, 60)
        if out.get("errors"):
            msg = "; ".join(str(e.get("message")) for e in out["errors"])[:300]
            # data present = part of it ran, so the outcome is not certain
            raise (RuntimeError if out.get("data") else Unanswered)(msg)
        return out["data"]

    def org(self) -> str:
        orgs = self.gql("{account{organizations{id}}}")["account"]["organizations"]
        if len(orgs) != 1:
            raise RuntimeError(f"expected one Buffer organization, found {len(orgs)}")
        return orgs[0]["id"]

    def channels(self, org: str) -> list[dict]:
        return self.gql("query($o:OrganizationId!){channels(input:{organizationId:$o})"
                        "{id name service type isDisconnected}}", {"o": org})["channels"]

    def upload(self, org: str, clip: Path) -> str:
        b64 = lambda s: base64.b64encode(s.encode()).decode()  # noqa: E731
        data = clip.read_bytes()
        a = self._http(UPLOADS, data, {
            "Tus-Resumable": "1.0.0", "Content-Type": "application/offset+octet-stream",
            "Upload-Length": str(len(data)),
            "Upload-Metadata": f"filename {b64(clip.name)},organizationId {b64(org)}"}, 180)
        if a.get("status") != "ready":
            raise RuntimeError(f"upload status {a.get('status')}")
        return a["id"]

    def create(self, inp: dict) -> str:
        try:
            r = self.gql("mutation($i:CreatePostInput!){createPost(input:$i){__typename "
                         "... on PostActionSuccess{post{id}} ... on MutationError{message}}}", {"i": inp})["createPost"]
        except Unanswered as e:                 # e.g. "Internal server error": the post may be there
            raise RuntimeError(str(e)) from None
        if r["__typename"] == "PostActionSuccess":
            return r["post"]["id"]
        if r["__typename"] in ("UnexpectedError", "RestProxyError"):
            raise RuntimeError(f"{r['__typename']}: {r.get('message')}")   # may have gone out
        raise Rejected(f"{r['__typename']}: {r.get('message')}")

    def delete(self, post_id: str) -> None:
        r = self.gql("mutation($i:DeletePostInput!){deletePost(input:$i){__typename "
                     "... on MutationError{message}}}", {"i": {"id": post_id}})["deletePost"]
        if r["__typename"] != "DeletePostSuccess":
            raise RuntimeError(f"{r['__typename']}: {r.get('message')}")

    def move(self, post_id: str, due: str) -> None:
        r = self.gql("mutation($i:EditPostInput!){editPost(input:$i){__typename ... on MutationError{message}}}",
                     {"i": {"id": post_id, "mode": "customScheduled", "dueAt": due}})["editPost"]
        if r["__typename"] != "PostActionSuccess":
            raise RuntimeError(f"{r['__typename']}: {r.get('message')}")

    def post(self, post_id: str) -> dict:
        return self.gql("query($p:PostId!){post(input:{id:$p}){status dueAt externalLink sentAt error{message}}}",
                        {"p": post_id})["post"]


class Postiz:
    """LinkedIn and X, through our own Postiz. Same methods as Buffer."""
    STATUS = {"QUEUE": "scheduled", "PUBLISHED": "sent", "ERROR": "error"}

    def __init__(self, env: dict):
        from src.lib.postiz_client import PostizClient
        self.c = PostizClient(env["POSTIZ_API_KEY"], env.get("POSTIZ_API_URL"))

    def _call(self, method: str, path: str, **kw):
        import requests
        r = requests.request(method, f"{self.c.base}/api/public/v1/{path}", headers=self.c.h, timeout=30, **kw)
        r.raise_for_status()
        return r.json()

    def org(self) -> None:
        return None

    def channels(self, org) -> list[dict]:
        return [{"id": i["id"], "name": i["name"], "service": i["identifier"], "isDisconnected": bool(i["disabled"])}
                for i in self._call("GET", "integrations")]

    def upload(self, org, clip: Path) -> dict:
        up = self.c.upload(clip)
        return {"id": up["id"], "path": up["path"]}

    def create(self, inp: dict) -> str:
        import requests
        try:
            out = self.c.create_post(text=inp["text"], integration_ids=[inp["channelId"]], mode="schedule",
                                     publish_date=inp["dueAt"], media=[inp["media"]])
        except requests.HTTPError as e:
            if 400 <= e.response.status_code < 500 and e.response.status_code != 408:
                raise Rejected(str(e)[:300]) from None
            raise
        return out[0]["postId"]

    def delete(self, post_id: str) -> None:
        self._call("DELETE", f"posts/{post_id}")

    def post(self, post_id: str) -> dict:
        now, iso = _now(), "%Y-%m-%dT%H:%M:%S.000Z"
        for p in self._call("GET", "posts", params={"startDate": (now - timedelta(days=30)).strftime(iso),
                                                    "endDate": (now + timedelta(days=30)).strftime(iso)})["posts"]:
            if p["id"] == post_id:
                return {"status": self.STATUS.get(p["state"], p["state"]), "externalLink": p["releaseURL"],
                        "sentAt": None, "error": {"message": "see the Postiz failure email"}}
        raise RuntimeError("post not found in Postiz")


def find_channel(chans: list[dict], ch: str) -> dict | None:
    cfg = CHANNELS[ch]
    hits = [c for c in chans if c["service"] == cfg["service"] and not c["isDisconnected"]
            and cfg["account"] in (None, c["name"])]
    if len(hits) > 1:
        raise RuntimeError(f"{len(hits)} {cfg['service']} accounts connected; set the account in CHANNELS")
    return hits[0] if hits else None


# ----------------------------------------------------------------- feed / pick
def load_feed() -> list[dict]:
    if STORE:
        return [approved_text(i) for i in STORE.items()]
    f = json.loads(FEED.read_text(encoding="utf-8"))
    if f.get("schema") != "gtm.feed/v1":
        raise RuntimeError(f"unknown feed schema {f.get('schema')!r}")
    return [approved_text(i) for i in f["items"]]


def approved_text(item: dict) -> dict:
    """GTM sends back, as `final`, the text the owner saw on the board (our draft)
    when they approved: it is posted word for word."""
    final = item.get("final")
    if not final:
        return item
    chans = {ch: {**c, **{k: v for k, v in (final.get(ch) or {}).items() if k in ("text", "title", "description")}}
             for ch, c in item["channels"].items()}
    return {**item, "channels": chans}


def problem(item: dict, ch: str) -> str | None:
    """Why this item can't go to this channel (None = it can)."""
    c = (item.get("channels") or {}).get(ch)
    if not c:
        return "no text for this channel"
    if c.get("issues"):
        return "open compliance issues"
    if not isinstance(item.get("ai_generated"), bool):
        return "ai_generated missing"
    if ch == "youtube_shorts" and (c.get("category") or "Education") not in YT_CATEGORIES:
        return f"unknown YouTube category {c['category']!r}"
    why = broken(ch, c.get("description" if ch == "youtube_shorts" else "text"), c.get("title"))
    if why or item.get("draft"):                # a draft (bin/drafts.py) has no clip yet
        return why
    if STORE:
        return STORE.clip_problem(item)
    clip = Path((item.get("media") or {}).get("clip") or "/nonexistent").resolve()
    if clip.suffix != ".mp4" or FEED.parent.resolve() not in clip.parents or not clip.is_file():
        return "clip missing"
    if not 0 < clip.stat().st_size <= MAX_CLIP:
        return "clip empty or over 100 MB"
    return None


def candidates(items: list[dict], ch: str, receipts: dict) -> list[dict]:
    """Not yet sent to this channel. Live ones first, in the order they were approved;
    then past ones, Proof bucket first, newest approval first."""
    ok = [i for i in items if ch not in receipts["items"].get(i["item_id"], {}) and not problem(i, ch)]
    live = sorted((i for i in ok if not is_past(i, _now())), key=lambda i: i.get("approved_at") or "")
    ok = [i for i in ok if is_past(i, _now())]
    return live + sorted(ok, key=lambda i: (i.get("bucket") == "proof", i.get("approved_at") or ""), reverse=True)


def next_slot(slots: list, taken: set[str], now: datetime) -> str:
    """The first slot at least MIN_LEAD away that no other video holds (UTC, ISO)."""
    day = now.astimezone(ET).date()
    for n in range(366):
        d = day + timedelta(days=n)
        for wd, at in slots:
            due = datetime.combine(d, at, ET)
            if d.weekday() == wd and due >= now + MIN_LEAD and _iso(due) not in taken:
                return _iso(due)
    raise RuntimeError("no free slot in a year")


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def signal_id(item: dict) -> str | None:
    kind = item["item_id"].split(":")       # reflex:signal:<episode id>[:skit-...]
    return kind[2] if len(kind) > 2 and kind[1] == "signal" else None


def _reflex_db():
    from src.lib.sources.reflex_posts import ReflexPostsDB
    return ReflexPostsDB(_env().get("REFLEX_POSTER_DEDUPE_DB_URL"))


def is_past(item: dict, now: datetime) -> bool:
    """About an earlier day. Intros are about no day at all, so never past."""
    if item["item_id"].startswith("reflex:intro:"):
        return False
    return item.get("day") != now.astimezone(ET).date().isoformat()


def due_time(item: dict, ch: str, cfg: Settings, taken: set[str], now: datetime) -> str:
    """Live: now, spaced from the channel's other videos. Past: the next free slot.
    A one-a-day channel: always a slot, a day after its latest video."""
    if ch in cfg.one_a_day:                     # Buffer counts 24 hours; the same time every day is fine
        last = max((datetime.fromisoformat(t) for t in taken), default=now)
        if taken and via_of(ch, cfg) == "direct":       # our own app: the next day is enough
            return next_slot(cfg.slots[ch], taken, max(now, datetime.combine(
                last.astimezone(ET).date() + timedelta(days=1), time(0), ET)))
        return next_slot(cfg.slots[ch], taken, max(now, last + timedelta(hours=23)) if taken else now)
    if is_past(item, now):
        return next_slot(cfg.slots[ch], taken, now)
    due = now + LIVE_LEAD
    while any(abs(datetime.fromisoformat(t) - due) < cfg.spacing for t in taken):
        due += timedelta(minutes=1)
    return _iso(due)


def fingerprint(item: dict, ch: str) -> str:
    """Changes when anything that would be posted changes (text, flags, clip)."""
    if STORE:
        mark = [item["media"]["clip"], item["media"]["generation"]]
    else:
        clip = Path(item["media"]["clip"])
        st = clip.stat()
        mark = [str(clip), st.st_size, int(st.st_mtime)]
    return hashlib.sha256(json.dumps([post_input(item, ch, "", ""), *mark],
                                     sort_keys=True).encode()).hexdigest()[:16]


def cover_ms(item: dict) -> int:
    """The moment of the video that becomes its cover: GTM's `cover_ms` (a signal's headline, else the
    title), or a moment when the title is up. Without one Buffer takes the first frame, which is empty."""
    ms = item.get("cover_ms")
    return ms if type(ms) is int and 0 <= ms <= MAX_COVER_MS else COVER_MS


def post_input(item: dict, ch: str, channel_id: str, asset) -> dict:
    c, ai = item["channels"][ch], item["ai_generated"]
    if CHANNELS[ch]["via"] == "postiz":
        return {"channelId": channel_id, "text": c["text"], "media": asset}
    if ch == "tiktok":
        meta = {"tiktok": {"isAiGenerated": ai, "isBrandOrganic": bool(item.get("brand_organic", True)),
                           "isBrandedContent": False}}
    elif ch == "instagram_reels":
        meta = {"instagram": {"type": "reel", "shouldShareToFeed": True, "isAiGenerated": ai}}
    else:
        meta = {"youtube": {"type": "short", "title": c["title"], "privacy": "public", "madeForKids": False,
                            "categoryId": YT_CATEGORIES[c.get("category") or "Education"], "isAiGenerated": ai}}
    return {"channelId": channel_id, "text": c["description" if ch == "youtube_shorts" else "text"],
            "schedulingType": "automatic", "needsApproval": False, "tagIds": [],
            "assets": [{"video": {"id": asset}}], "metadata": meta}


# ------------------------------------------------------------- headline wording
def facts(item: dict) -> dict:
    """The signal's record: in the feed entry, or (older entries) in GTM's manifest."""
    if item.get("facts") or STORE:
        return item.get("facts") or {}
    p = Path(item["media"]["clip"]).parent / "manifest.json"
    return json.loads(p.read_text(encoding="utf-8")).get("facts") or {} if p.exists() else {}


def news_for(item: dict, seen: dict) -> dict | None:
    """{"line", "tags"} for the item's headline: one question per headline, kept in
    news_text.json. `seen` lasts one sync: once every model has failed, the other
    videos in it keep GTM's wording instead of waiting again."""
    try:
        head = " ".join(str(facts(item).get("headline") or item.get("headline") or "").split())
        if not head:
            return None
        saved = _read("news_text.json", {})
        if head in saved or seen.get("failed"):
            return saved.get(head)
        from src.lib import news_text
        key = _env().get("OPENROUTER_API_KEY")
        if key:
            os.environ.setdefault("OPENROUTER_API_KEY", key)
        news = news_text.describe(head, budget_s=STORE.seconds_left() - 60 if STORE else None)
        if news:
            _write("news_text.json", {**saved, head: news})
        else:
            seen["failed"] = True
        return news
    except Exception as e:  # noqa: BLE001 - GTM's own wording is always good enough
        _log("news_text_failed", item=item["item_id"], error=f"{type(e).__name__}: {str(e)[:200]}")
        return None


def _signal(item: dict, news: dict | None, now: datetime):
    from src.lib.reflex_text import Signal
    f, day = facts(item), date.fromisoformat(str(item.get("day")))
    at = datetime.strptime(f["headline_time"].replace(" ET", ""), "%I:%M:%S %p").time()
    num = lambda k: float(f[k]) if f.get(k) else None  # noqa: E731
    return Signal(when=datetime.combine(day, at, ET), headline=f["headline"], ticker=f["ticker"], side=f["side"],
                  bullish=f["direction"] == "bullish", gain=round(float(f["gain_value"])),
                  minutes=int(f["minutes"]) if f.get("minutes") else None,
                  call_s=int(f["call_s"]) if f.get("call_s") else None,
                  confirm_s=int(f["confirm_s"]) if f.get("confirm_s") else None,
                  entry=num("entry_premium"), peak=num("peak_premium"), news=news, past=is_past(item, now),
                  seed=int(hashlib.sha256(item["item_id"].encode()).hexdigest(), 16), extra_tags=["#" + f["ticker"]])


# GTM's own texts (intros, recaps) say this; the owner dropped it on 2026-12-24
_REALIZED = re.compile(r"Option figures(?: are the premium's best|: best premium) within 30 min(?:utes)?"
                       r"(?: of the alert)?, not a realized profit\.\s*")


SITE = "https://reflex.facades.trade"


def compose(item: dict, ch: str, news: dict | None, cfg: Settings, now: datetime) -> dict:
    """{text} or {title, description} for one channel. Raises when a signal's record
    is incomplete: it is never posted without its date and figures."""
    from src.lib import reflex_text as t
    from src.lib.news_text import pick_tags
    c = item["channels"][ch]
    field = "description" if ch == "youtube_shorts" else "text"
    if signal_id(item):
        s = _signal(item, news, now)
        if ch == "x":
            return {"text": t.for_x(s, cfg.promo, cfg.pointer)}
        cta = (f"Check this one on the public record: {c['link']}" if ch in ("linkedin", "youtube_shorts") and c.get("link")
               else "Sign-up link in bio.")
        out = {field: t.long_form(s, ch, cfg.promo, cta)}
        return {"title": t.title(s), **out} if ch == "youtube_shorts" else out
    m = re.search(r"(?:\s+#\w+)+\s*$", c[field])
    body, old = (c[field][:m.start()], m.group().split()) if m else (c[field], [])
    brand = ["#Reflex"] + (["#Shorts"] if ch == "youtube_shorts" else [])
    seed = int(hashlib.sha256(item["item_id"].encode()).hexdigest(), 16)
    tags = pick_tags(brand, [x for x in old if x not in brand], cfg.promo, [], seed=seed, promo_max=4)[:t.MAX_TAGS[ch]]
    body = _REALIZED.sub("", body).strip()
    if item.get("day"):                         # it may post on a later day
        d = date.fromisoformat(item["day"])
        body = re.sub(r"\bToday's\b", f"{d:%B} {d.day}'s", body)
    if ch in ("linkedin", "youtube_shorts"):    # the channels whose text carries a link
        url = f"{SITE}/?" + urllib.parse.urlencode({
            "utm_source": ch.split("_")[0], "utm_medium": "social", "utm_campaign": "reflex",
            "utm_content": re.sub(r"[^\w]+", "-", item["item_id"].removeprefix("reflex:"))})
        body, n = re.subn(re.escape(SITE) + r"/?(?=\s|$)", lambda _: url, body)
        if not n and SITE not in body:
            body += f"\n\nStart free: {url}"
    texts = [body + (" " if ch == "x" else "\n\n") + " ".join(tags[:k]) for k in range(len(tags), 0, -1)] + [body]
    text = next((x for x in texts if not broken(ch, x, c.get("title"))), body)     # worded() says what is wrong
    return {"title": c["title"], field: text} if ch == "youtube_shorts" else {field: text}


def worded(item: dict, ch: str, news: dict | None, cfg: Settings, now: datetime) -> dict:
    """The item with the text that goes out on this channel."""
    if (item.get("final") or {}).get(ch):
        return item                             # approved word for word
    new = {**item, "channels": {**item["channels"], ch: {**item["channels"][ch], **compose(item, ch, news, cfg, now)}}}
    why = problem(new, ch)
    if why:
        raise RuntimeError(why)
    return new


# ------------------------------------------------------------------------ sync
def follow_up(backs: dict, receipts: dict, now: datetime, warned) -> None:
    """After its slot, turn a 'scheduled' receipt into published (with the link), or see to it that
    one that failed is tried once more (back_in_line)."""
    for item_id, chans in list(receipts["items"].items()):
        for ch, r in list(chans.items()):
            due = datetime.fromisoformat(r["at"])
            if r["status"] == "creating":       # crashed between the receipt and Buffer's answer
                r.update(status="unknown", error=f"stopped while sending to {_who(r, ch)}")
                _write("receipts.json", receipts)
                alert(f"{ch}: check {_who(r, ch)} for a video", f"{item_id}\nStopped while sending it. "
                      "It may be queued there; it will not be sent again.")
            elif r["via"] == "direct":
                continue                        # publish_due() has the answer itself
            elif now > due and (r["status"] == "scheduled" or (
                    r["status"] == "published" and not r["url"] and now < due + timedelta(days=1))):
                try:
                    p = backs[r["via"]].post(r["post_id"])
                except Exception as e:  # noqa: BLE001
                    if r.get("back") and "Post not found" in str(e):     # deleted last time, but not noted
                        _drop(receipts, item_id, ch)
                        continue
                    _log("status_check_failed", item=item_id, channel=ch, error=str(e)[:200])
                    continue
                if p["status"] == "sent":
                    r.update(status="published", url=p["externalLink"], at=p["sentAt"] or r["at"])
                    _write("receipts.json", receipts)
                    _log("published", item=item_id, channel=ch, url=r["url"])
                elif p["status"] == "error":
                    why = (p["error"] or {}).get("message") or "no reason given"
                    if (r["status"] != "scheduled" or r["via"] != "buffer" or p["externalLink"] or p["sentAt"]
                            or UNCLEAR.search(why)):    # only a certain "not posted" is ever tried again
                        r.update(status="failed", error=why)
                        _write("receipts.json", receipts)
                        alert(f"{ch}: check whether a video is out", f"{item_id}\n{why}\nNot sent again.")
                        continue
                    back = r.get("back") or back_in_line(item_id, ch, r, why, warned, now)
                    if back:
                        r["back"] = True        # saved first: a crash after the delete is picked up above
                        _write("receipts.json", receipts)
                    gone = True
                    try:                        # out of Buffer: "Retry" there would post it a second time
                        backs[r["via"]].delete(r["post_id"])
                    except Exception as e:  # noqa: BLE001
                        gone = False
                        _log("delete_failed", item=item_id, channel=ch, error=str(e)[:200])
                    if back and gone:           # not gone: tried again on the next pass
                        _drop(receipts, item_id, ch)
                    elif not back:              # without a post_id a new approval gets a new try (cancel_undone)
                        r.update(status="failed", error=why, post_id=None if gone else r["post_id"])
                        _write("receipts.json", receipts)
                elif p["status"] == "scheduled" and p.get("dueAt") and datetime.fromisoformat(p["dueAt"]) > now:
                    r.update(at=p["dueAt"].replace("Z", "+00:00"), due=_iso(datetime.fromisoformat(p["dueAt"])))
                    _write("receipts.json", receipts)       # moved by hand in Buffer: its slot is the new one
                    _log("moved", item=item_id, channel=ch, due=r["due"])
                elif now > due + timedelta(hours=2) and not r.get("late_alert"):
                    r["late_alert"] = True
                    _write("receipts.json", receipts)
                    alert(f"{ch}: video still not published", f"{item_id}\nStatus: {p['status']}")


def paused_now(ch: str) -> bool:
    """Read again just before a post is made: the switch may have changed during the upload."""
    if not STORE:
        return False
    off = STORE.paused()
    return off is None or ch in off


def pause(backs: dict, receipts: dict, paused: set[str], now: datetime, warned) -> None:
    """Channels the owner paused: what still waits there is taken out of Buffer and its receipt dropped,
    so the video is simply not sent yet and gets the next free time once the channel is on again."""
    for item_id, chans in list(receipts["items"].items()):
        for ch, r in list(chans.items()):
            if ch not in paused or r["status"] != "scheduled":
                continue
            if r["via"] != "direct":            # a direct one is only a plan
                try:
                    p = backs[r["via"]].post(r["post_id"])
                    due = datetime.fromisoformat(p.get("dueAt") or r["at"])
                    if p["status"] not in ("scheduled", "draft") or p["status"] == "scheduled" and due <= _now() + PAUSE_LEAD:
                        continue                # out, or going out this minute: follow_up records it
                    r["back"] = True            # saved first: only a post we took out ourselves goes back in line
                    _write("receipts.json", receipts)
                    backs[r["via"]].delete(r["post_id"])
                except Exception as e:  # noqa: BLE001
                    if "Post not found" in str(e):
                        if not r.get("back"):   # the owner removed it, maybe after posting it by hand: leave it
                            _log("pause_not_found", item=item_id, channel=ch)
                            continue
                    else:                       # tried again on the next pass
                        _log("pause_failed", item=item_id, channel=ch, error=str(e)[:200])
                        mail_once(warned, ch, "pause", now, f"{ch}: a post could not be paused",
                                  f"{item_id}\n{str(e)[:200]}\nIt may still go out at {r['at']}. It is tried again.")
                        continue
            _drop(receipts, item_id, ch)
            _log("paused", item=item_id, channel=ch)


def cancel_undone(backs: dict, items: list[dict], receipts: dict, now: datetime, cfg: Settings) -> None:
    """Approval undone, or the item changed: take the queued post out of Buffer."""
    by_id = {i["item_id"]: i for i in items}
    for item_id, chans in list(receipts["items"].items()):
        for ch, r in list(chans.items()):
            if r["status"] == "failed" and not r["post_id"]:    # refused, so never posted: a withdrawn or
                item = by_id.get(item_id)                       # changed video gets a new try
                if not item or not problem(item, ch) and fingerprint(item, ch) != r.get("fingerprint"):
                    _drop(receipts, item_id, ch)
                    _log("refusal_cleared", item=item_id, channel=ch, undone=item is None)
                continue
            item = by_id.get(item_id)
            if r["via"] == "direct" and r["status"] == "scheduled":     # only a plan: nothing to delete anywhere
                if not item or problem(item, ch) or fingerprint(item, ch) != r["fingerprint"] or ch not in cfg.direct:
                    _drop(receipts, item_id, ch)
                    _log("cancelled", item=item_id, channel=ch, undone=item is None)
                continue
            # past its time too: it may have been moved by hand; Buffer is asked below before anything is deleted
            if r["status"] != "scheduled" or r.get("imported") and now > datetime.fromisoformat(r["at"]):
                continue
            if r.get("imported"):               # queued by the laptop before the switch to the cloud
                if item and not problem(item, ch):      # GTM sent the video here: from now on as usual
                    del r["imported"]
                    r["fingerprint"] = fingerprint(item, ch)
                    _write("receipts.json", receipts)
                continue
            if item and not problem(item, ch) and fingerprint(item, ch) == r["fingerprint"]:
                continue
            try:
                if backs[r["via"]].post(r["post_id"])["status"] != "scheduled":
                    continue                    # already going out; follow_up records it
                backs[r["via"]].delete(r["post_id"])
            except Exception as e:  # noqa: BLE001 - keep the receipt: tried again on the next pass
                _log("cancel_failed", item=item_id, channel=ch, error=str(e)[:300])
                if not r.get("cancel_alert"):
                    r["cancel_alert"] = True
                    _write("receipts.json", receipts)
                    alert(f"{ch}: could not cancel a video", f"{item_id}\nDelete it in {r['via'].title()} before {r['at']}.")
                continue
            del chans[ch]
            if not chans:
                del receipts["items"][item_id]
            _write("receipts.json", receipts)
            _log("cancelled", item=item_id, channel=ch, undone=item is None)


def plan_days(items: list[dict], receipts: dict, ch: str, cfg: Settings, warned, problems: dict) -> None:
    """A one-a-day channel we post ourselves: every waiting video gets its day now, live ones first. The
    receipts are only plans, so the days are laid out again on every pass; what is due within the hour stays."""
    now, seen = _now(), {}
    old = {i: c[ch] for i, c in receipts["items"].items() if ch in c and c[ch]["status"] == "scheduled"
           and c[ch]["via"] == "direct" and datetime.fromisoformat(c[ch]["at"]) > now + PLAN_FIXED}
    for i in old:
        del receipts["items"][i][ch]
        if not receipts["items"][i]:
            del receipts["items"][i]
    line = candidates(items, ch, receipts)
    failed = {i["item_id"] for i in line if (i["item_id"], ch, "again") in warned}
    line.sort(key=lambda i: i["item_id"] not in failed)
    for item in line:
        if STORE.seconds_left() < 120:
            _log("out_of_time", note="the rest get their day on the next pass")
            break
        due = due_time(item, ch, cfg, {c[ch]["due"] for c in receipts["items"].values() if ch in c}, now)
        was, mark = old.get(item["item_id"]), fingerprint(item, ch)
        if not was or was["due"] != due or was["fingerprint"] != mark:
            try:
                news = news_for(item, seen) if cfg.ai_text and not item.get("final") else None
                text = _text(worded(item, ch, news, cfg, datetime.fromisoformat(due)), ch)
            except Exception as e:  # noqa: BLE001 - this video only; the ones behind it still go
                problems.setdefault(item["item_id"], {})[ch] = f"text can't be used: {type(e).__name__}: {str(e)[:200]}"
                _log("wording_failed", item=item["item_id"], channel=ch, error=str(e)[:300])
                if (item["item_id"], ch, "text") not in warned:
                    warned.add((item["item_id"], ch, "text"))
                    alert(f"{ch}: a video's text can't be used", f"{item['item_id']}\n{str(e)[:300]}")
                continue
            was = {"via": "direct", "clip": item["media"]["clip"], "status": "scheduled", "post_id": None, "url": None,
                   "at": due.replace(".000Z", "+00:00"), "due": due, "fingerprint": mark, "text": text}
            _log("scheduled", item=item["item_id"], channel=ch, due=due, via="direct")
        receipts["items"].setdefault(item["item_id"], {})[ch] = was
    _write("receipts.json", receipts)


def queue_new(backs: dict, items: list[dict], receipts: dict, now: datetime, warned: set, cfg: Settings,
              problems: dict, paused: set[str] = frozenset()) -> None:
    """`problems` is filled with {item_id: {channel: why}} for each approved video that is stuck now."""
    accounts: dict[str, tuple] = {}
    seen: dict = {}
    for item in items:                          # an approved video must never be skipped silently
        why = {ch: p for ch in cfg.channels     # "held": the owner approved it without this channel
               if ch not in (item.get("held") or {}) and ch not in receipts["items"].get(item["item_id"], {}) and (p := problem(item, ch))}
        if why:
            problems[item["item_id"]] = dict(why)
        key = (item["item_id"], hashlib.sha256(json.dumps(why).encode()).hexdigest()[:8])
        if why and key not in warned:
            warned.add(key)
            alert("approved video can't be posted", item["item_id"] + "\n"
                  + "\n".join(f"{ch}: {p}" for ch, p in why.items()))
    for ch in cfg.channels:
        if ch in paused:
            continue
        via = via_of(ch, cfg)
        if via == "direct" and ch in cfg.one_a_day:
            plan_days(items, receipts, ch, cfg, warned, problems)
            continue
        line = candidates(items, ch, receipts)
        failed = {i["item_id"] for i in line if (i["item_id"], ch, "again") in warned}
        line.sort(key=lambda i: i["item_id"] not in failed)     # one that failed goes first
        if line and via == "buffer" and _plan_key(ch, now) in warned:
            for i in line:
                problems.setdefault(i["item_id"], {})[ch] = "waiting: Buffer's plan doesn't post to this channel by itself now"
            continue
        for item in line:
            if STORE and STORE.seconds_left() < 120:
                _log("out_of_time", note="the rest go in on the next pass")
                return
            mine = [c[ch] for c in receipts["items"].values() if ch in c]
            if sum(r["status"] in ("scheduled", "creating", "unknown") and datetime.fromisoformat(r["at"]) > now
                   for r in mine) >= (
                    1 if ch in cfg.one_a_day else MAX_QUEUED - (LIVE_ROOM if is_past(item, _now()) else 0)):
                break                           # the rest go in as slots free up
            try:
                news = news_for(item, seen) if cfg.ai_text and not item.get("final") else None
                first = worded(item, ch, news, cfg, _now())    # usable? before the upload
            except Exception as e:  # noqa: BLE001 - this video only; the ones behind it still go
                problems.setdefault(item["item_id"], {})[ch] = f"text can't be used: {type(e).__name__}: {str(e)[:200]}"
                _log("wording_failed", item=item["item_id"], channel=ch, error=str(e)[:300])
                if (item["item_id"], ch, "text") not in warned:
                    warned.add((item["item_id"], ch, "text"))
                    alert(f"{ch}: a video's text can't be used", f"{item['item_id']}\n{str(e)[:300]}")
                continue
            again = item["item_id"] in failed and ch not in cfg.one_a_day   # (there only one is queued at a time)

            def no_room(e: Exception) -> None:  # nothing sent yet: tried again on the next pass
                why = f"{type(e).__name__}: {str(e)[:200]}"
                problems.setdefault(item["item_id"], {})[ch] = f"no time found for it yet, it will keep trying: {why}"
                _log("make_room_failed", item=item["item_id"], channel=ch, error=why)
                mail_once(warned, ch, "no room", _now(), f"{ch}: a failed video can't be queued again yet",
                          f"{item['item_id']}\n{why}\nIt keeps trying.")
            if via == "direct":                 # publish_due() uploads and posts it at its time
                now = _now()
                if again:
                    try:                        # its text for that day first, then the others move
                        due, moves = plan_room(backs, items, receipts, ch, cfg, now)
                        first = worded(item, ch, news, cfg, datetime.fromisoformat(due))
                        make_room(backs, receipts, ch, moves)
                    except Exception as e:  # noqa: BLE001
                        no_room(e)
                        continue
                else:
                    due = due_time(item, ch, cfg, {r["due"] for r in mine}, now)
                receipts["items"].setdefault(item["item_id"], {})[ch] = {
                    "via": via, "clip": item["media"]["clip"], "status": "scheduled", "post_id": None, "url": None,
                    "at": due.replace(".000Z", "+00:00"), "due": due, "fingerprint": fingerprint(item, ch),
                    "text": _text(first, ch)}   # fixed now, as it is when Postiz queues a post
                _write("receipts.json", receipts)
                _log("scheduled", item=item["item_id"], channel=ch, due=due, via=via)
                continue
            try:
                if via not in accounts:
                    org = backs[via].org()
                    accounts[via] = org, backs[via].channels(org)
                org, chans = accounts[via]
                target = find_channel(chans, ch)
                if not target:
                    _log("not_connected", channel=ch)
                    mail_once(warned, ch, "not connected", now, f"{ch}: not connected in {via.title()}",
                              f"Videos for {ch} wait until it is connected again.")
                    for i in candidates(items, ch, receipts):
                        problems.setdefault(i["item_id"], {})[ch] = f"{ch} is not connected in {via.title()}"
                    break
                mark = fingerprint(item, ch)
                asset = backs[via].upload(org, STORE.clip_file(item) if STORE else Path(item["media"]["clip"]))
            except Exception as e:  # noqa: BLE001 - nothing sent yet: tried again on the next pass
                problems.setdefault(item["item_id"], {})[ch] = f"upload failed, it will keep trying: {str(e)[:200]}"
                _log("prepare_failed", item=item["item_id"], channel=ch, error=str(e)[:300])
                if (item["item_id"], ch) not in warned:
                    warned.add((item["item_id"], ch))
                    alert(f"{ch}: could not upload a video",
                          f"{item['item_id']}\n{str(e)[:300]}\nIt will keep trying.")
                break
            # the upload took time: the owner may have undone or changed it meanwhile
            fresh = next((i for i in load_feed() if i["item_id"] == item["item_id"]), None)
            if not fresh or problem(fresh, ch) or fingerprint(fresh, ch) != mark:
                _log("changed_before_sending", item=item["item_id"], channel=ch)
                continue
            if paused_now(ch):
                _log("paused_before_sending", item=item["item_id"], channel=ch)
                break
            now = _now()                        # one clock for text and time: midnight may have passed
            try:
                due, moves = (plan_room(backs, items, receipts, ch, cfg, now) if again
                              else (due_time(item, ch, cfg, {r["due"] for r in mine}, now), []))
            except Exception as e:  # noqa: BLE001
                no_room(e)
                continue
            try:                                # a one-a-day channel may post it on a later day
                ready = worded(item, ch, news, cfg, datetime.fromisoformat(due) if again or ch in cfg.one_a_day else now)
            except Exception as e:  # noqa: BLE001 - the next pass mails it
                problems.setdefault(item["item_id"], {})[ch] = f"text can't be used: {type(e).__name__}: {str(e)[:200]}"
                _log("wording_failed", item=item["item_id"], channel=ch, error=str(e)[:300])
                if again:
                    no_room(e)
                continue
            try:
                make_room(backs, receipts, ch, moves)
            except Exception as e:  # noqa: BLE001
                no_room(e)
                break                           # Buffer may have moved it all the same: read the times again first
            inp = post_input(ready, ch, target["id"], asset)
            text = _text(ready, ch)
            inp.update(mode="customScheduled", dueAt=due)
            if ch in COVERS:                    # not part of the fingerprint: a queued post keeps its place
                inp["assets"][0]["video"]["metadata"] = {"thumbnailOffset": cover_ms(ready)}
            r = {"via": via, "clip": item["media"]["clip"], "status": "creating", "post_id": None, "url": None,
                 "at": due.replace(".000Z", "+00:00"), "due": due, "fingerprint": mark, "text": text}
            receipts["items"].setdefault(item["item_id"], {})[ch] = r
            _write("receipts.json", receipts)
            try:
                r.update(post_id=backs[via].create(inp), status="scheduled")
                _log("scheduled", item=item["item_id"], channel=ch, due=due, post_id=r["post_id"])
            except Rejected as e:
                if str(e).startswith(LIMIT):    # nothing was posted: its turn comes later
                    _drop(receipts, item["item_id"], ch)
                    problems.setdefault(item["item_id"], {})[ch] = f"waiting, it will keep trying: {str(e)[:200]}"
                    _log("daily_limit", item=item["item_id"], channel=ch, error=str(e)[:200])
                    break
                if NOT_IN_PLAN.search(str(e)):  # says nothing about the video: all of them wait
                    _drop(receipts, item["item_id"], ch)
                    for i in line:
                        problems.setdefault(i["item_id"], {})[ch] = f"waiting: {str(e)[:200]}"
                    _log("not_in_plan", item=item["item_id"], channel=ch, error=str(e)[:200])
                    warned.add(_plan_key(ch, now))
                    week = "not in plan, week " + "-".join(map(str, now.astimezone(ET).isocalendar()[:2]))
                    if (ch, week) not in warned:
                        warned.add((ch, week))
                        alert(f"{ch}: Buffer's plan doesn't post there now", f"{str(e)[:300]}\n{len(line)} videos wait, none is lost. "
                              "They go out again when Buffer allows it.")
                    break
                if back_in_line(item["item_id"], ch, r, str(e), warned, now):
                    _drop(receipts, item["item_id"], ch)
                    problems.setdefault(item["item_id"], {})[ch] = f"refused, tried once more: {str(e)[:200]}"
                    break
                r.update(status="failed", error=str(e)[:300])
            except Exception as e:  # noqa: BLE001 - it may be queued: never retry
                r.update(status="unknown", error=str(e)[:300])
            _write("receipts.json", receipts)
            if r["status"] == "failed":
                break
            if r["status"] == "unknown":
                alert(f"{ch}: check {via.title()} for a video", f"{item['item_id']}\n{r['error']}\n"
                      "It may be queued there; it will not be sent again.")
                break


def _text(item: dict, ch: str) -> str:
    c = item["channels"][ch]
    return "\n\n".join(c[k] for k in ("title", "text", "description") if c.get(k))


def publish_due(backs: dict, receipts: dict, cfg: Settings, problems: dict, warned, paused: set[str] = frozenset()) -> None:
    """Direct channels: upload and post what is due now. The receipt is saved as "creating"
    before the post is made, so a crash or an unclear answer never leads to a second one."""
    waiting = sorted((r["due"], item_id, ch) for item_id, c in receipts["items"].items() for ch, r in c.items()
                     if r["via"] == "direct" and r["status"] == "scheduled" and ch not in paused
                     and datetime.fromisoformat(r["at"]) <= _now() + DUE_LEAD)
    stop: set[str] = set()                      # a channel that says no to one is left alone until the next pass
    for _, item_id, ch in waiting:
        r = receipts["items"][item_id][ch]
        if ch in stop:
            continue
        if STORE.seconds_left() < 150:
            _log("out_of_time", note="the rest go out on the next pass")
            return

        if _now() > datetime.fromisoformat(r["at"]) + timedelta(hours=2):
            # e.g. a login that had ended: late videos take new slots instead of going out all at once
            alert(f"{ch}: a video missed its time", f"{item_id}\n{r.get('error') or 'no pass ran then'}\nIt goes out next on this channel.")
            warned.add((item_id, ch, "again"))
            _drop(receipts, item_id, ch)
            _log("missed_slot", item=item_id, channel=ch, due=r["due"])
            continue

        def later(why: str) -> None:
            problems.setdefault(item_id, {})[ch] = f"{why[:200]}; it will keep trying"
            _log("post_delayed", item=item_id, channel=ch, error=why[:300])
            mail_once(warned, ch, "delayed", _now(), f"{ch}: posting is failing", f"{item_id}\n{why[:300]}\nIt keeps trying.")
            stop.add(ch)
            r["error"] = why[:300]
            _write("receipts.json", receipts)

        def current() -> dict | None:           # None: undone or changed meanwhile; the next pass drops it
            item = next((i for i in load_feed() if i["item_id"] == item_id), None)
            return item if item and not problem(item, ch) and fingerprint(item, ch) == r["fingerprint"] else None
        item = current()
        if not item:
            continue
        try:
            media = backs["direct"].upload(ch, STORE.clip_file(item), STORE.seconds_left() - 90)
        except MissingKey as e:
            later(f"{_who(r, ch)} can't be reached: {e}")
            continue
        except Exception as e:  # noqa: BLE001 - nothing is public yet
            if isinstance(e, Rejected) and NO_MEDIA in str(e):      # this video, not the login or the line
                stop.add(ch)
                if back_in_line(item_id, ch, r, str(e), warned, _now()):
                    _drop(receipts, item_id, ch)
                else:
                    r.update(status="failed", error=str(e)[:300])
                    _write("receipts.json", receipts)
                continue
            later(f"upload failed: {said(e)}")
            continue
        if not current():
            _log("changed_before_sending", item=item_id, channel=ch)
            continue
        if paused_now(ch):
            _log("paused_before_sending", item=item_id, channel=ch)
            stop.add(ch)
            continue
        more, note = {}, None
        if ch == "youtube_shorts":
            more = {"category": YT_CATEGORIES[item["channels"][ch].get("category") or "Education"], "ai": item["ai_generated"]}
        r["status"] = "creating"
        _write("receipts.json", receipts)
        try:
            pid, url = backs["direct"].platform(ch).post(r["text"], media, **more)
            r.pop("error", None)
            r.update(status="published", post_id=pid, url=url, at=_now().isoformat(timespec="seconds"))
            _log("published", item=item_id, channel=ch, url=url, via="direct")
            if ch == "youtube_shorts":
                note = backs["direct"].platform(ch).note()
        except Later as e:
            r["status"] = "scheduled"
            later(str(e))
            continue
        except Rejected as e:
            stop.add(ch)
            if back_in_line(item_id, ch, r, str(e), warned, _now()):
                _drop(receipts, item_id, ch)
                continue
            r.update(status="failed", error=str(e)[:300])
        except Exception as e:  # noqa: BLE001 - it may be out: never retry
            r.update(status="unknown", error=said(e))
        _write("receipts.json", receipts)
        if note and r["status"] == "published":     # its receipt is saved: it is not sent again
            stop.add(ch)
            _log("not_public", item=item_id, channel=ch, note=note)
            alert(f"{ch}: a video is up but not public", f"{item_id}\n{r['url']}\n{note}. Change it in YouTube Studio. It is not sent again.")
        if r["status"] == "unknown":
            stop.add(ch)
            alert(f"{ch}: check {_who(r, ch)} for a video", f"{item_id}\n{r['error']}\nIt may be out; not sent again.")


LIMIT = "LimitReachedError"                     # Buffer's answer when a channel is full for the day


UNCLEAR = re.compile(r"no reason given|tim(e|ed)[ -]?out|may (already )?(have|be)|still processing|unknown|unexpected"
                     r"|internal|server|gateway|network|unavailable|socket|econn|connection (was |is )?(reset|closed|refused"
                     r"|lost|aborted|error|failed)|\b5\d\d\b", re.I)
# Buffer about the account, not the video: YouTube is off for its Free plan (since 2026-12-29)
NOT_IN_PLAN = re.compile(r"automatic publishing\b.{0,40}\bnot available", re.I)
NO_MEDIA = "could not process the media"         # X or LinkedIn about the video itself, before any post


def back_in_line(item_id: str, ch: str, r: dict, why: str, warned, now: datetime) -> bool:
    """The channel said no and nothing was posted. The first time the video goes back in line, ahead of
    the others; the second time it is set aside. A channel that is full for the day does not count:
    that says nothing about the video. One email either way."""
    full, used = "daily posting limit" in why or bool(NOT_IN_PLAN.search(why)), (item_id, ch, "retried", str(r.get("fingerprint")))
    if not full and used in warned:
        _log("set_aside", item=item_id, channel=ch, error=why[:300])
        alert(f"{ch}: a video failed twice and was set aside", f"{item_id}\n{why[:300]}\n"
              "The next videos go on. To try it again: Undo it on the board, then approve it.")
        return False
    warned.add((item_id, ch, "again"))
    if not full:
        warned.add(used)
    _log("requeued", item=item_id, channel=ch, error=why[:300])
    mail_once(warned, ch, "full" if full else item_id, now, f"{ch}: posting failed, it is tried again",
              f"{item_id}\n{why[:300]}\nIt goes out next on this channel; the ones after it move back.")
    return True


def _plan_key(ch: str, now: datetime) -> tuple:
    """A channel Buffer's plan doesn't post to is asked again every six hours, not on every pass."""
    t = now.astimezone(ET)
    return ch, "not in plan", f"{t.date().isoformat()}-{t.hour // 6}"


def mail_once(warned, ch: str, what: str, now: datetime, subject: str, body: str) -> None:
    """At most one email a day about the same thing on one channel."""
    key = (ch, what, now.astimezone(ET).date().isoformat())
    if key not in warned:
        warned.add(key)
        alert(subject, body)


def plan_room(backs: dict, items: list[dict], receipts: dict, ch: str, cfg: Settings, now: datetime) -> tuple[str, list]:
    """The channel's next time, for a video that failed, and who has to move for it: those queued
    before the first free slot, back one each. Nothing is moved yet. Buffer is asked first: a post
    may have been moved there by hand, deleted, or be a draft."""
    today = now.astimezone(ET).date().isoformat()
    live = {i["item_id"] for i in items if i.get("day") == today and not i["item_id"].startswith("reflex:intro:")}
    line = []
    for item_id, c in receipts["items"].items():
        r = c.get(ch)
        if not r or r["status"] != "scheduled" or r["via"] == "postiz" or r.get("back"):
            continue
        if r["via"] == "buffer":
            try:
                p = backs["buffer"].post(r["post_id"])
            except Rejected as e:
                if "Post not found" in str(e):  # deleted there by hand
                    continue
                raise
            if p["status"] != "scheduled" or not p.get("dueAt"):
                continue
            due = datetime.fromisoformat(p["dueAt"])
            r.update(due=_iso(due), at=due.isoformat())
        if item_id not in live:
            line.append(r)
    _write("receipts.json", receipts)
    free = next_slot(cfg.slots[ch], {c[ch]["due"] for c in receipts["items"].values() if c.get(ch, {}).get("due")}, now)
    moves = []
    for r in sorted(line, key=lambda r: r["due"], reverse=True):
        if now + MIN_LEAD <= datetime.fromisoformat(r["due"]) < datetime.fromisoformat(free):
            moves.append((r, free))
            free = r["due"]
    return free, moves


def make_room(backs: dict, receipts: dict, ch: str, moves: list) -> None:
    """The last one first, each into a free time: no two ever share one, and a stop halfway leaves
    a gap that the next pass uses."""
    for r, due in moves:
        if r["via"] == "buffer":
            backs["buffer"].move(r["post_id"], due)
        _log("moved_back", channel=ch, due=due, was=r["due"])
        r.update(due=due, at=due.replace(".000Z", "+00:00"))
        _write("receipts.json", receipts)


def _stuck(r: dict, ch: str) -> str:
    """A receipt that will not move by itself, in words for the owner."""
    who, why = _who(r, ch), re.sub(r"\s+", " ", str(r.get("error") or "no reason given"))
    said = re.search(r'"(?:message|msg|error)"\s*:\s*"([^"]+)"', why)
    why = (said[1] if said else why)[:200]
    if r["status"] == "unknown":
        return f"check {who}: it may be {'posted' if r['via'] == 'direct' else 'queued'} there, so it is not sent again ({why})"
    if r["post_id"]:
        return f"failed while publishing, not posted again: {why}"
    return f"{who} refused it twice: {why}. Undo the approval, then approve it again (with a new text if that was the reason)"


def _drop(receipts: dict, item_id: str, ch: str) -> None:
    del receipts["items"][item_id][ch]
    if not receipts["items"][item_id]:
        del receipts["items"][item_id]
    _write("receipts.json", receipts)


def clean_up(receipts: dict, now: datetime, cfg: Settings) -> None:
    """Delete a clip once it is published on every channel. Text, cover and manifest stay."""
    if cfg.cleanup is None:
        return
    for item_id, chans in receipts["items"].items():
        done = [chans.get(ch) for ch in cfg.channels]
        if any(not r or r["status"] != "published" or r.get("cleaned") for r in done):
            continue
        if now < max(datetime.fromisoformat(r["at"]) for r in done) + cfg.cleanup:
            continue
        if STORE:
            STORE.delete_clip(done[0]["clip"])
            for r in done:
                r["cleaned"] = True
            _write("receipts.json", receipts)
            _log("cleaned", item=item_id)
            continue
        clip = Path(done[0]["clip"]).resolve()
        if clip.name != "clip.mp4" or clip.parent.parent != FEED.parent.resolve():
            _log("cleanup_refused", item=item_id, clip=str(clip))
            continue
        clip.unlink(missing_ok=True)
        clip.with_name("voiceover.wav").unlink(missing_ok=True)
        for r in done:
            r["cleaned"] = True
        _write("receipts.json", receipts)
        _log("cleaned", item=item_id)


def sync(backs: dict, warned: set, cfg: Settings) -> None:
    """Make Buffer and Postiz match the feed. No calls to either when there is nothing to do."""
    if STORE:                                   # bin/video_cloud.py holds its own lock
        return _sync(backs, warned, cfg)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(STATE_DIR / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _sync(backs, warned, cfg)


def _sync(backs: dict, warned, cfg: Settings) -> None:
    receipts = _read("receipts.json", {"schema": "soljet.gtm_receipts/v1", "items": {}})
    for item_id, ch in [(i, ch) for i, c in receipts["items"].items() for ch, r in c.items()
                        if r["status"] == "failed" and not r["post_id"]
                        and (str(r.get("error")).startswith(LIMIT) or NOT_IN_PLAN.search(str(r.get("error"))))]:
        _drop(receipts, item_id, ch)            # refused for that day only, or for the account: not the video
    paused = STORE.paused() if STORE else set()
    if paused is None:                          # the list can't be read: send nothing rather than too much
        mail_once(warned, "all channels", "pause list", _now(), "the list of paused channels can't be read",
                  "Nothing new is sent to any channel until it can. Posts already waiting in Buffer still go out.")
        paused = set(cfg.channels)
    else:
        pause(backs, receipts, paused, _now(), warned)
    follow_up(backs, receipts, _now(), warned)
    items = load_feed()
    cancel_undone(backs, items, receipts, _now(), cfg)
    problems: dict = {}
    try:
        queue_new(backs, items, receipts, _now(), warned, cfg, problems, paused)
        if STORE:
            publish_due(backs, receipts, cfg, problems, warned, paused)
    finally:                                    # rebuilt on every pass: solved ones drop out
        for i in items:
            for ch, r in receipts["items"].get(i["item_id"], {}).items():
                if r["status"] in ("failed", "unknown") and ch not in (i.get("held") or {}):
                    problems.setdefault(i["item_id"], {})[ch] = _stuck(r, ch)
        data = {"schema": "soljet.gtm_problems/v1", "at": _now().isoformat(timespec="seconds"), "items": problems}
        if STORE:
            STORE.problems = data
        else:
            _write("problems.json", data)
    clean_up(receipts, _now(), cfg)


# ------------------------------------------------------------------------- CLI
def backends() -> dict:
    env = _env()
    if not env.get("BUFFER_KEY"):
        raise RuntimeError("BUFFER_KEY is not set")
    from src.lib.direct import Direct
    return {"buffer": Buffer(env["BUFFER_KEY"].strip()), "postiz": Postiz(env), "direct": Direct()}


def check() -> None:
    cfg, backs = settings(), backends()
    chans = {via: b.channels(b.org()) for via, b in backs.items() if via != "direct"}
    for ch in cfg.channels:
        via = CHANNELS[ch]["via"]
        hit = find_channel(chans[via], ch)
        print(f"{ch:16} {via:7} {'connected: ' + hit['name'] if hit else 'NOT connected'}")


if __name__ == "__main__":
    check()
