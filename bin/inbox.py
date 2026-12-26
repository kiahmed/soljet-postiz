"""Comments on Reflex's posts, for the Inbox tab of GTM's board. It only reads.

GTM publishes on Reflex's topic (product=reflex, event=inbox_fetch, request_id);
this fetches what is new per channel and overwrites status/engagement.json in the
private bucket: the last 90 days, merged by id. A channel that fails keeps its old
items and says why. Nothing here can reply, like, post or delete: Buffer gets one of
the READS below, X gets a GET of our mentions, LinkedIn a GET of our page's activity,
and nothing else (tests/test_inbox.py holds that). LinkedIn refuses to list comments with
our access (403, 2026-12-25), so its channel only says how many there were and where.
"""
from __future__ import annotations

import base64
import html
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from src.lib.cloud_keys import LI_KEY, LI_ORG, LI_VERSION, X_KEYS, X_USER, Keys, oauth1

FILE = "status/engagement.json"
SCHEMA = "soljet.engagement/v1"
WINDOW = timedelta(days=90)
OVERLAP = timedelta(days=3)             # fetched again: late, edited and deleted comments
MIN_GAP = timedelta(minutes=2)          # an earlier press gets the file as it is
PAGE, PAGES = 50, 6
REQUEST_ID = re.compile(r"[\w-]{8,64}")
API = "https://api.buffer.com"
# channel -> Buffer's service and the account it must be (None = the only one)
BUFFER = {"tiktok": ("tiktok", "reflex_news_trades"), "instagram_reels": ("instagram", None),
          "youtube_shorts": ("youtube", None)}
CHANNELS = (*BUFFER, "x", "linkedin")
X_MENTIONS = f"https://api.x.com/2/users/{X_USER}/mentions"     # replies to us, and posts naming us; paid per item
X_PAGE, X_PAGES = 100, 3
LI_ACTIVITY = "https://api.linkedin.com/rest/organizationalEntityNotifications"    # kept 60 days there
LI_ACTIONS = {"COMMENT": "comment", "SHARE": "share", "SHARE_MENTION": "mention"}   # likes need no answer
LI_WINDOW, LI_MAX = timedelta(days=30), 100
LI_PAGE = f"https://www.linkedin.com/company/{LI_ORG}/admin/notifications/all/"     # for the page's admins
READS = {
    "organizations": "query{account{organizations{id}}}",
    "channels": "query($o:OrganizationId!){channels(input:{organizationId:$o}){id name service isDisconnected}}",
    "comments": "query($i:EngagementInboxByChannelIdsInput!,$n:Int!,$after:String){engagementInboxByChannelIds("
                "input:$i,first:$n,after:$after){pageInfo{hasNextPage endCursor} edges{node{id isOwnEngagement publicUrl "
                "parentId publishedAt createdAt text author{name username} ... on Comment{postId isDeleted}}}}}",
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would take the key along to another address: it is an error instead."""
    def redirect_request(self, *a, **kw):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _time(s) -> datetime:
    t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError(f"no time zone in {str(s)[:40]!r}")
    return t


def _log(event: str, **kw) -> None:
    print(json.dumps({"ts": _iso(_now()), "event": event, **kw}, default=str), flush=True)


def _bucket():
    from google.cloud import storage
    return storage.Client().bucket(os.environ["GTM_VIDEO_BUCKET"])


def _send(body: bytes) -> dict:
    req = urllib.request.Request(API, body, {"Authorization": f"Bearer {os.environ['BUFFER_KEY']}",
                                             "Content-Type": "application/json", "User-Agent": "python-client"})
    try:
        with _OPENER.open(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Buffer answered HTTP {e.code}") from None


def _buffer(read: str, variables: dict | None = None) -> dict:
    out = _send(json.dumps({"query": READS[read], "variables": variables or {}}).encode())
    if out.get("errors"):
        raise RuntimeError("Buffer: " + "; ".join(str(e.get("message")) for e in out["errors"])[:200])
    return out["data"]


def _get_mentions(query: dict) -> dict:
    keys = Keys()
    auth = oauth1([keys.value(n) for n in X_KEYS], "GET", X_MENTIONS, query)
    req = urllib.request.Request(X_MENTIONS + "?" + urllib.parse.urlencode(query, quote_via=urllib.parse.quote),
                                 headers={"Authorization": auth, "User-Agent": "python-client"}, method="GET")
    try:
        with _OPENER.open(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"X answered HTTP {e.code}") from None


def _get_activity(query: str) -> dict:
    req = urllib.request.Request(f"{LI_ACTIVITY}?{query}", method="GET", headers={
        "Authorization": f"Bearer {Keys().value(LI_KEY)}", "LinkedIn-Version": LI_VERSION,
        "X-Restli-Protocol-Version": "2.0.0", "User-Agent": "python-client"})
    try:
        with _OPENER.open(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"LinkedIn answered HTTP {e.code}") from None


def linkedin_activity(now: datetime) -> dict:
    """Comments, shares and mentions on our page in the last 30 days: what, when, on which post. No text, no names."""
    start, end = (int(t.timestamp() * 1000) for t in (now - LI_WINDOW, now))
    got = _get_activity(f"q=criteria&actions=List({','.join(LI_ACTIONS)})&organizationalEntity=urn%3Ali%3Aorganization%3A{LI_ORG}"
                        f"&timeRange=(start:{start},end:{end})&count={LI_MAX}")["elements"]
    events = []
    for e in got:
        post = str(e.get("sourcePost") or "")
        events.append({"type": LI_ACTIONS[e["action"]], "at": _iso(datetime.fromtimestamp(e["lastModifiedAt"] / 1000, timezone.utc)),
                       "post_url": f"https://www.linkedin.com/feed/update/{post}/"
                       if re.fullmatch(r"urn:li:(activity|share|ugcPost):\d+", post) else None})
    events.sort(key=lambda e: e["at"], reverse=True)
    types = [e["type"] for e in events]
    return {"count": len(events), "latest_at": events[0]["at"] if events else None, "url": LI_PAGE,
            "by_type": {t: types.count(t) for t in dict.fromkeys(types)}, "events": events,
            "window_days": LI_WINDOW.days, "truncated": len(events) >= LI_MAX}


def x_comments(since: datetime, ours: dict) -> tuple[list[dict], bool]:
    """Replies to our posts and posts that name us. X never tells us about deleted ones."""
    out, query = [], {"max_results": str(X_PAGE), "start_time": _iso(since), "expansions": "author_id",
                      "tweet.fields": "created_at,author_id,conversation_id,in_reply_to_user_id,referenced_tweets",
                      "user.fields": "name,username"}
    for _ in range(X_PAGES):
        got = _get_mentions(query)
        people = {u["id"]: u for u in (got.get("includes") or {}).get("users") or []}
        for t in got.get("data") or []:
            who = people.get(t["author_id"]) or {}
            parent = next((r["id"] for r in t.get("referenced_tweets") or [] if r["type"] == "replied_to"), None)
            top = t.get("conversation_id")
            to_us = bool(parent) and t.get("in_reply_to_user_id") == X_USER
            kind = "mention" if not parent else "comment" if to_us and parent == top else "reply"
            post = top if kind == "comment" or top in ours else None
            out.append({
                "channel": "x", "id": f"x:{t['id']}", "kind": kind, "author_name": who.get("name"),
                "author_handle": who.get("username"), "text": html.unescape(t.get("text") or ""),
                "published_at": _iso(_time(t["created_at"])), "url": f"https://x.com/i/status/{t['id']}",
                "parent_id": f"x:{parent}" if kind == "reply" else None, "our_post_id": post,
                "our_post_url": ours.get(post) or (f"https://x.com/i/status/{post}" if post else None),
                "is_own": t["author_id"] == X_USER, "is_deleted": False})
        after = (got.get("meta") or {}).get("next_token")
        if not after:
            return out, False
        query["pagination_token"] = after
    return out, True


def _accounts() -> dict[str, tuple[str, str]]:
    """channel -> (organization id, Buffer channel id)."""
    out = {}
    for org in _buffer("organizations")["account"]["organizations"]:
        connected = _buffer("channels", {"o": org["id"]})["channels"]
        for ch, (service, account) in BUFFER.items():
            hits = [c for c in connected if c["service"] == service and not c["isDisconnected"]
                    and account in (None, c["name"])]
            if len(hits) == 1:
                out[ch] = org["id"], hits[0]["id"]
    return out


def buffer_comments(ch: str, account: tuple[str, str], since: datetime, ours: dict) -> tuple[list[dict], bool]:
    """New comments on one channel, and whether some were left out."""
    org, channel_id = account
    out, after = [], None
    for _ in range(PAGES):
        got = _buffer("comments", {"n": PAGE, "after": after, "i": {
            "organizationId": org, "channelIds": [channel_id], "engagementType": "comment",
            "filters": {"publishedAt": {"from": _iso(since)}}}})["engagementInboxByChannelIds"]
        for n in (e["node"] for e in got["edges"]):
            gone, who = bool(n.get("isDeleted")), n.get("author") or {}     # deleted there: its words go here too
            out.append({
                "channel": ch, "id": f"{ch}:{n['id']}", "kind": "reply" if n.get("parentId") else "comment",
                "author_name": None if gone else who.get("name"),
                "author_handle": None if gone else who.get("username"), "text": "" if gone else n.get("text") or "", "published_at": _iso(_time(n.get("publishedAt") or n["createdAt"])),
                "url": n["publicUrl"] if str(n.get("publicUrl")).startswith("https://") else None,
                "parent_id": f"{ch}:{n['parentId']}" if n.get("parentId") else None,
                "our_post_id": n.get("postId"), "our_post_url": ours.get(n.get("postId")),
                "is_own": bool(n.get("isOwnEngagement")), "is_deleted": gone})
        if not got["pageInfo"]["hasNextPage"]:
            return out, False
        after = got["pageInfo"]["endCursor"]
    return out, True


def merge(old: list[dict], new: list[dict], now: datetime) -> list[dict]:
    """By id, newest first, 90 days. first_seen_at stays; a changed text gets edited_at."""
    items = {i["id"]: i for i in old}
    for i in new:
        was = items.get(i["id"])
        items[i["id"]] = {**i, "first_seen_at": was["first_seen_at"] if was else _iso(now),
                          "edited_at": (_iso(now) if was["text"] != i["text"] and not i["is_deleted"] else was.get("edited_at")) if was else None}
    keep = [i for i in items.values() if _time(i["published_at"]) > now - WINDOW]
    return sorted(keep, key=lambda i: (i["published_at"], i["id"]), reverse=True)


def our_posts() -> dict[str, str]:
    """Buffer's post id, or X's own id -> the post's link, from the video receipts."""
    blob = _bucket().get_blob("status/receipts.json")
    items = json.loads(blob.download_as_bytes())["items"] if blob else {}
    out = {r["post_id"]: r["url"] for c in items.values() for r in c.values() if r.get("post_id") and r.get("url")}
    return out | {u.rsplit("/", 1)[1]: u for c in items.values() if (u := (c.get("x") or {}).get("url"))}


def fetch(request: dict) -> str:
    """One press of Resync. "done" | "early" | "repeat"."""
    bucket, now = _bucket(), _now()
    blob = bucket.get_blob(FILE)
    old = json.loads(blob.download_as_bytes()) if blob else {}
    if old.get("request_id") == request["request_id"]:
        return "repeat"                     # Pub/Sub delivered it twice
    if old.get("at") and now - _time(old["at"]) < MIN_GAP:
        _save(bucket, blob, {**old, "request_id": request["request_id"]})
        return "early"
    channels, items = dict(old.get("channels") or {}), list(old.get("items") or [])
    accounts, broken, ours = {}, None, {}
    try:
        accounts = _accounts() if set(BUFFER) & set(request["channels"]) else {}
    except Exception as e:  # noqa: BLE001 - shown per channel
        broken = str(e)[:200]
    try:
        ours = our_posts()
    except Exception as e:  # noqa: BLE001 - comments without a link to our post are still worth showing
        _log("inbox_receipts_failed", error=f"{type(e).__name__}: {str(e)[:200]}")
    for ch in request["channels"]:
        was, activity = channels.get(ch) or {}, None
        try:
            if ch == "linkedin":
                try:
                    activity = linkedin_activity(now)
                except Exception as e:  # noqa: BLE001 - left out: "couldn't check" is not "nothing new"
                    _log("inbox_activity_failed", error=f"{type(e).__name__}: {str(e)[:200]}")
                raise RuntimeError("LinkedIn doesn't let our app read comments")
            if ch in BUFFER and (broken or ch not in accounts):
                raise RuntimeError(broken or "not connected in Buffer")
            last = _time(was["ok_at"]) - OVERLAP if was.get("ok_at") else now - WINDOW
            since = max(request["since"] or last, now - WINDOW)
            new, more = x_comments(since, ours) if ch == "x" else buffer_comments(ch, accounts[ch], since, ours)
            items = merge(items, new, now)
            channels[ch] = {"status": "ok", "fetched_at": _iso(now), "ok_at": _iso(now), "reason": None,
                            "truncated": more, "dms": "not available"}
        except Exception as e:  # noqa: BLE001 - one channel never hides the others
            channels[ch] = {"status": "error", "fetched_at": was.get("fetched_at"), "ok_at": was.get("ok_at"),
                            "reason": str(e)[:200] or type(e).__name__, "truncated": was.get("truncated", False),
                            "dms": "not available", **({"activity": activity} if activity else {})}
            _log("inbox_channel_failed", channel=ch, error=f"{type(e).__name__}: {str(e)[:200]}")
    _save(bucket, blob, {"schema": SCHEMA, "request_id": request["request_id"], "at": _iso(now),
                         "window_days": WINDOW.days, "channels": channels, "items": merge(items, [], now)})
    return "done"


def _save(bucket, was, data: dict) -> None:
    """Fails when another fetch wrote meanwhile; Pub/Sub then sends the message again."""
    blob = bucket.blob(FILE)
    blob.cache_control = "no-store"
    blob.upload_from_string(json.dumps(data, indent=1, ensure_ascii=False), content_type="application/json",
                            if_generation_match=was.generation if was else 0)


def is_fetch(raw) -> bool:
    msg = raw.get("message") if isinstance(raw, dict) else None
    return isinstance(msg, dict) and (msg.get("attributes") or {}).get("event") == "inbox_fetch"


def parse(raw: dict) -> dict:
    msg = raw["message"]
    body = json.loads(base64.b64decode(msg["data"]))
    rid = body.get("request_id")
    if body.get("schema") != "gtm.inbox_fetch/v1" or not REQUEST_ID.fullmatch(str(rid)) \
            or rid != msg["attributes"].get("request_id"):
        raise ValueError("unknown inbox message")
    wanted = body.get("channels") or list(CHANNELS)
    if not isinstance(wanted, list) or set(wanted) - set(CHANNELS):
        raise ValueError("unknown channel")
    return {"request_id": rid, "since": _time(body["since"]) if body.get("since") else None,
            "channels": [c for c in CHANNELS if c in wanted]}


def handle(raw: dict) -> bool:
    """False = Pub/Sub should send it again."""
    try:
        request = parse(raw)
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        _log("inbox_message_refused", error=f"{type(e).__name__}: {str(e)[:200]}")
        return True
    try:
        _log("inbox", request_id=request["request_id"], result=fetch(request))
        return True
    except Exception as e:  # noqa: BLE001
        _log("inbox_failed", request_id=request["request_id"], error=f"{type(e).__name__}: {str(e)[:300]}")
        return False
