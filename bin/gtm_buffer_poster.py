#!/usr/bin/env python3
"""Queue the GTM platform's approved Reflex videos in Buffer.

TikTok, Instagram Reels and YouTube Shorts go straight from here to Buffer's
API; Postiz is not involved. When the owner approves a video, GTM rewrites
feed.json; watch() (a thread in the always-on ops/scheduler/trigger.py) sees the
change, uploads the clip and gives Buffer the channel's next free slot. Buffer
holds the post and publishes it. Undoing or changing an approval deletes the
queued post again.

Never posts twice: the receipt is written BEFORE createPost, and an unknown
outcome (timeout, crash) is reported by email, not retried.

Files, all in data/gtm_buffer/: receipts.json (GTM reads it), enabled (the
on/off switch). Make targets: gtm-buffer-check / -preview / -up / -status / -down.
"""
from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import importlib.util
import json
import os
import time as clock
import urllib.error
import urllib.request
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[1]
ET = ZoneInfo("America/New_York")
FEED = Path("/mnt/c/soljet_dev/GTM-platfrom/outbox/reflex/feed.json")
STATE_DIR = REPO_ROOT / "data" / "gtm_buffer"
API = "https://api.buffer.com"
UPLOADS = "https://uploads.buffer.com/uploads"
MAX_CLIP = 100 * 1024 * 1024          # Buffer's limit for a one-request upload
MIN_LEAD = timedelta(minutes=10)      # never aim at a slot closer than this
MAX_QUEUED = 10                       # Buffer free plan, per channel
WATCH_S = 10                          # how often the feed file's timestamp is looked at
REFRESH_S = 1800                      # links, failures, newly connected accounts, retries
DAILY = range(7)
MON, SAT, SUN = 0, 5, 6

# feed channel -> Buffer service, the account it must be (None = the only one
# connected), and its slots in ET. TikTok's are the owner's; the rest are daily.
CHANNELS = {
    "tiktok": {"service": "tiktok", "account": "reflex_news_trades",
               "slots": [(MON, time(9)), (SAT, time(17)), (SUN, time(9))]},
    "instagram_reels": {"service": "instagram", "account": None,
                        "slots": [(d, time(12)) for d in DAILY]},
    "youtube_shorts": {"service": "youtube", "account": None,
                       "slots": [(d, time(18)) for d in DAILY]},
}
YT_CATEGORIES = {"Education": "27", "People & Blogs": "22", "News & Politics": "25"}


class Rejected(Exception):
    """Buffer answered and refused: nothing was posted."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _log(event: str, **kw) -> None:
    print(json.dumps({"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                      "event": event, **kw}, default=str), flush=True)


def _read(name: str, default: dict) -> dict:
    p = STATE_DIR / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def _write(name: str, data: dict) -> None:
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


def alert(subject: str, body: str) -> None:
    """Same mailbox as the Postiz failure emails. Never breaks the run."""
    _log("alert", subject=subject, body=body)
    try:
        wd = _watchdog()
        env = wd._dotenv()
        wd._send(env, wd._recipient("reflex", env), f"[Reflex videos] {subject}", body)
    except Exception as e:  # noqa: BLE001
        _log("alert_failed", error=type(e).__name__)


# --------------------------------------------------------------------- Buffer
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
            if 400 <= e.code < 500:
                raise Rejected(f"HTTP {e.code}: {detail}") from None
            raise RuntimeError(f"HTTP {e.code}: {detail}") from None

    def gql(self, query: str, variables: dict | None = None) -> dict:
        out = self._http(API, json.dumps({"query": query, "variables": variables or {}}).encode(),
                         {"Content-Type": "application/json"}, 60)
        if out.get("errors"):
            msg = "; ".join(str(e.get("message")) for e in out["errors"])[:300]
            # data present = part of it ran, so the outcome is not certain
            raise (RuntimeError if out.get("data") else Rejected)(msg)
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
        r = self.gql("mutation($i:CreatePostInput!){createPost(input:$i){__typename "
                     "... on PostActionSuccess{post{id}} ... on MutationError{message}}}", {"i": inp})["createPost"]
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

    def post(self, post_id: str) -> dict:
        return self.gql("query($p:PostId!){post(input:{id:$p}){status externalLink sentAt error{message}}}",
                        {"p": post_id})["post"]


def find_channel(chans: list[dict], ch: str) -> dict | None:
    cfg = CHANNELS[ch]
    hits = [c for c in chans if c["service"] == cfg["service"] and not c["isDisconnected"]
            and cfg["account"] in (None, c["name"])]
    if len(hits) > 1:
        raise RuntimeError(f"{len(hits)} {cfg['service']} accounts in Buffer; set the account in CHANNELS")
    return hits[0] if hits else None


# ----------------------------------------------------------------- feed / pick
def load_feed() -> list[dict]:
    f = json.loads(FEED.read_text(encoding="utf-8"))
    if f.get("schema") != "gtm.feed/v1":
        raise RuntimeError(f"unknown feed schema {f.get('schema')!r}")
    return f["items"]


def problem(item: dict, ch: str) -> str | None:
    """Why this item can't go to this channel (None = it can)."""
    c = (item.get("channels") or {}).get(ch)
    if not c:
        return "no text for this channel"
    if c.get("issues"):
        return "open compliance issues"
    if not isinstance(item.get("ai_generated"), bool):
        return "ai_generated missing"
    if ch == "youtube_shorts":
        title = c.get("title") or ""
        if not title or len(title) > 100 or "<" in title or ">" in title:
            return "bad YouTube title"
        if not c.get("description") or len(c["description"]) > 5000:
            return "bad YouTube description"
        if (c.get("category") or "Education") not in YT_CATEGORIES:
            return f"unknown YouTube category {c['category']!r}"
    elif not c.get("text") or len(c["text"]) > 2200:
        return "text missing or over 2,200 characters"
    clip = Path((item.get("media") or {}).get("clip") or "/nonexistent").resolve()
    if clip.suffix != ".mp4" or FEED.parent.resolve() not in clip.parents or not clip.is_file():
        return "clip missing"
    if not 0 < clip.stat().st_size <= MAX_CLIP:
        return "clip empty or over 100 MB"
    return None


def candidates(items: list[dict], ch: str, receipts: dict) -> list[dict]:
    """Not yet sent to this channel; Proof bucket first, then the newest approval."""
    ok = [i for i in items if ch not in receipts["items"].get(i["item_id"], {}) and not problem(i, ch)]
    return sorted(ok, key=lambda i: (i.get("bucket") == "proof", i.get("approved_at") or ""), reverse=True)


def next_slot(ch: str, taken: set[str], now: datetime) -> str:
    """The first slot at least MIN_LEAD away that no other video holds (UTC, Buffer's format)."""
    day = now.astimezone(ET).date()
    for n in range(366):
        d = day + timedelta(days=n)
        for wd, at in sorted(CHANNELS[ch]["slots"]):
            due = datetime.combine(d, at, ET).astimezone(timezone.utc)
            iso = due.strftime("%Y-%m-%dT%H:%M:%S.000Z")
            if d.weekday() == wd and due >= now + MIN_LEAD and iso not in taken:
                return iso
    raise RuntimeError("no free slot in a year")


def fingerprint(item: dict, ch: str) -> str:
    """Changes when anything that would be posted changes (text, flags, clip)."""
    clip = Path(item["media"]["clip"])
    st = clip.stat()
    return hashlib.sha256(json.dumps([post_input(item, ch, "", ""), str(clip), st.st_size, int(st.st_mtime)],
                                     sort_keys=True).encode()).hexdigest()[:16]


def post_input(item: dict, ch: str, channel_id: str, asset: str) -> dict:
    c, ai = item["channels"][ch], item["ai_generated"]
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


# ------------------------------------------------------------------------ sync
def follow_up(buf: Buffer, receipts: dict, now: datetime) -> None:
    """After its slot, turn a 'scheduled' receipt into published (with the link) or failed."""
    for item_id, chans in receipts["items"].items():
        for ch, r in chans.items():
            due = datetime.fromisoformat(r["at"])
            if r["status"] == "creating":       # crashed between the receipt and Buffer's answer
                r.update(status="unknown", error="stopped while sending to Buffer")
                _write("receipts.json", receipts)
                alert(f"{ch}: check Buffer for a video", f"{item_id}\nStopped while sending it. "
                      "It may be queued in Buffer; it will not be sent again.")
            elif now > due and (r["status"] == "scheduled" or (
                    r["status"] == "published" and not r["url"] and now < due + timedelta(days=1))):
                try:
                    p = buf.post(r["post_id"])
                except Exception as e:  # noqa: BLE001
                    _log("status_check_failed", item=item_id, channel=ch, error=str(e)[:200])
                    continue
                if p["status"] == "sent":
                    r.update(status="published", url=p["externalLink"], at=p["sentAt"] or r["at"])
                    _write("receipts.json", receipts)
                    _log("published", item=item_id, channel=ch, url=r["url"])
                elif p["status"] == "error":
                    r.update(status="failed", error=(p["error"] or {}).get("message"))
                    _write("receipts.json", receipts)
                    alert(f"{ch}: video failed to publish", f"{item_id}\n{r['error']}\nNot retried.")
                elif now > due + timedelta(hours=2) and not r.get("late_alert"):
                    r["late_alert"] = True
                    _write("receipts.json", receipts)
                    alert(f"{ch}: video still not published", f"{item_id}\nBuffer status: {p['status']}")


def cancel_undone(buf: Buffer, items: list[dict], receipts: dict, now: datetime) -> None:
    """Approval undone, or the item changed: take the queued post out of Buffer."""
    by_id = {i["item_id"]: i for i in items}
    for item_id, chans in list(receipts["items"].items()):
        for ch, r in list(chans.items()):
            if r["status"] != "scheduled" or now > datetime.fromisoformat(r["at"]):
                continue
            item = by_id.get(item_id)
            if item and not problem(item, ch) and fingerprint(item, ch) == r["fingerprint"]:
                continue
            try:
                if buf.post(r["post_id"])["status"] != "scheduled":
                    continue                    # already going out; follow_up records it
                buf.delete(r["post_id"])
            except Exception as e:  # noqa: BLE001 - keep the receipt: tried again on the next pass
                _log("cancel_failed", item=item_id, channel=ch, error=str(e)[:300])
                if not r.get("cancel_alert"):
                    r["cancel_alert"] = True
                    _write("receipts.json", receipts)
                    alert(f"{ch}: could not cancel a video", f"{item_id}\nDelete it in Buffer before {r['at']}.")
                continue
            del chans[ch]
            if not chans:
                del receipts["items"][item_id]
            _write("receipts.json", receipts)
            _log("cancelled", item=item_id, channel=ch, undone=item is None)


def queue_new(buf: Buffer, items: list[dict], receipts: dict, now: datetime, warned: set) -> None:
    org = chans = None
    for ch in CHANNELS:
        for item in candidates(items, ch, receipts):
            mine = [c[ch] for c in receipts["items"].values() if ch in c]
            if sum(r["status"] in ("scheduled", "creating", "unknown") and datetime.fromisoformat(r["at"]) > now
                   for r in mine) >= MAX_QUEUED:
                break                           # the rest go in as slots free up
            try:
                org = org or buf.org()
                chans = chans if chans is not None else buf.channels(org)
                target = find_channel(chans, ch)
                if not target:
                    _log("not_connected", channel=ch)
                    break
                mark = fingerprint(item, ch)
                inp = post_input(item, ch, target["id"], buf.upload(org, Path(item["media"]["clip"])))
            except Exception as e:  # noqa: BLE001 - nothing sent yet: tried again on the next pass
                _log("prepare_failed", item=item["item_id"], channel=ch, error=str(e)[:300])
                if (item["item_id"], ch) not in warned:
                    warned.add((item["item_id"], ch))
                    alert(f"{ch}: could not upload a video",
                          f"{item['item_id']}\n{str(e)[:300]}\nTrying again every 30 minutes.")
                break
            # the upload took time: the owner may have undone or changed it meanwhile
            fresh = next((i for i in load_feed() if i["item_id"] == item["item_id"]), None)
            if not fresh or problem(fresh, ch) or fingerprint(fresh, ch) != mark:
                _log("changed_before_sending", item=item["item_id"], channel=ch)
                continue
            due = next_slot(ch, {r["due"] for r in mine}, _now())
            inp.update(mode="customScheduled", dueAt=due)
            r = {"via": "buffer", "status": "creating", "post_id": None, "url": None,
                 "at": due.replace(".000Z", "+00:00"), "due": due, "fingerprint": mark}
            receipts["items"].setdefault(item["item_id"], {})[ch] = r
            _write("receipts.json", receipts)
            try:
                r.update(post_id=buf.create(inp), status="scheduled")
                _log("scheduled", item=item["item_id"], channel=ch, due=due, post_id=r["post_id"])
            except Rejected as e:
                r.update(status="failed", error=str(e)[:300])
            except Exception as e:  # noqa: BLE001 - it may be queued: never retry
                r.update(status="unknown", error=str(e)[:300])
            _write("receipts.json", receipts)
            if r["status"] == "failed":
                alert(f"{ch}: Buffer refused a video", f"{item['item_id']}\n{r['error']}\nNot retried.")
                break
            if r["status"] == "unknown":
                alert(f"{ch}: check Buffer for a video", f"{item['item_id']}\n{r['error']}\n"
                      "It may be queued in Buffer; it will not be sent again.")
                break


def sync(buf: Buffer, warned: set) -> None:
    """Make Buffer match the feed. No Buffer calls when there is nothing to do."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(STATE_DIR / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        receipts = _read("receipts.json", {"schema": "soljet.gtm_receipts/v1", "items": {}})
        follow_up(buf, receipts, _now())
        items = load_feed()
        cancel_undone(buf, items, receipts, _now())
        queue_new(buf, items, receipts, _now(), warned)


def watch() -> None:
    """Runs forever inside trigger.py. Looks at the feed's timestamp; syncs when it changed."""
    seen, last, warned = None, 0.0, set()
    while True:
        try:
            if (STATE_DIR / "enabled").exists() and FEED.exists():
                stamp = FEED.stat().st_mtime_ns
                if stamp != seen or clock.monotonic() - last > REFRESH_S:
                    seen, last = stamp, clock.monotonic()
                    sync(Buffer(_key()), warned)
            else:
                seen = None                     # switched back on: look at everything again
        except Exception as e:  # noqa: BLE001 - must never take trigger.py down
            _log("sync_failed", error=f"{type(e).__name__}: {str(e)[:300]}")
        clock.sleep(WATCH_S)


# ------------------------------------------------------------------------- CLI
def _key() -> str:
    key = _watchdog()._dotenv().get("BUFFER_KEY")
    if not key:
        raise RuntimeError("BUFFER_KEY is not set in .env")
    return key


def switch(on: bool) -> None:
    flag = STATE_DIR / "enabled"
    if on:
        check()
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        flag.touch()
        print("ON: approved videos go to Buffer within seconds")
    else:
        flag.unlink(missing_ok=True)
        print("OFF: nothing new goes to Buffer. Videos already queued there will still post; delete them in Buffer.")


def check() -> None:
    buf = Buffer(_key())
    chans = buf.channels(buf.org())
    for ch in CHANNELS:
        hit = find_channel(chans, ch)
        print(f"{ch:16} {'connected: ' + hit['name'] if hit else 'NOT connected in Buffer'}")


def preview() -> None:
    items, receipts, now = load_feed(), _read("receipts.json", {"items": {}}), _now()
    print(f"{len(items)} approved item(s) in GTM's feed")
    for ch in CHANNELS:
        taken = {c[ch]["due"] for c in receipts["items"].values() if ch in c}
        print(f"\n== {ch}: next free slot {next_slot(ch, taken, now)}")
        for i in candidates(items, ch, receipts):
            due = next_slot(ch, taken, now)
            taken.add(due)
            print(due, i["item_id"], json.dumps(post_input(i, ch, "<channel>", "<clip>"), indent=1, ensure_ascii=False))
        for i in items:
            why = problem(i, ch)
            if why:
                print(f"   skipped {i['item_id']}: {why}")


def status() -> None:
    print("ON" if (STATE_DIR / "enabled").exists() else "OFF")
    for item_id, chans in _read("receipts.json", {"items": {}})["items"].items():
        for ch, r in chans.items():
            at = datetime.fromisoformat(r["at"]).astimezone(ET).strftime("%a %b %d %H:%M ET")
            print(f"{at}  {ch:16} {r['status']:10} {item_id}  {r['url'] or r.get('error') or ''}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = ap.add_mutually_exclusive_group(required=True)
    todo = {"check": check, "preview": preview, "status": status,
            "on": lambda: switch(True), "off": lambda: switch(False)}
    for a in todo:
        g.add_argument(f"--{a}", action="store_const", dest="do", const=todo[a])
    ap.parse_args().do()


if __name__ == "__main__":
    main()
