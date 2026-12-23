#!/usr/bin/env python3
"""Post the GTM platform's approved Reflex videos through Buffer.

TikTok, Instagram Reels and YouTube Shorts go straight from here to Buffer's
API; Postiz is not involved. There is no scheduler or polling: cron starts this
(--due) 3 minutes before each slot. It reads GTM's feed.json (only owner-approved
items), picks one, uploads its clip, gives Buffer the exact posting time, waits
for the link and exits. Undoing an approval before that run stops the post.

Never posts twice: the receipt is written BEFORE createPost, and an unknown
outcome (timeout, crash) is reported by email, not retried.

Files, all in data/gtm_buffer/: receipts.json (GTM reads it), state.json, cron.log.
Make targets: gtm-buffer-check / -preview / -up / -status / -down.
"""
from __future__ import annotations

import argparse
import base64
import importlib.util
import json
import os
import subprocess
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
CRON_TAG = "# gtm-buffer"
API = "https://api.buffer.com"
UPLOADS = "https://uploads.buffer.com/uploads"
MAX_CLIP = 100 * 1024 * 1024          # Buffer's limit for a one-request upload
LEAD = timedelta(minutes=3)           # cron starts this long before a slot
WINDOW = timedelta(minutes=60)        # a slot missed by more than this is skipped
TRIES = 5                             # upload attempts, a minute apart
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


def pick(items: list[dict], ch: str, receipts: dict) -> dict | None:
    """Proof bucket first, then the newest approval; one try per item and channel."""
    ok = [i for i in items if ch not in receipts["items"].get(i["item_id"], {}) and not problem(i, ch)]
    ok.sort(key=lambda i: (i.get("bucket") == "proof", i.get("approved_at") or ""), reverse=True)
    return ok[0] if ok else None


def open_slot(ch: str, now: datetime) -> str | None:
    now = now.astimezone(ET)
    for day, at in CHANNELS[ch]["slots"]:
        start = datetime.combine(now.date(), at, ET)
        if now.weekday() == day and start - LEAD <= now < start + WINDOW:
            return start.isoformat()
    return None


def when(slot: str, now: datetime) -> dict:
    """Buffer posts at the slot itself, or at once if we are running late."""
    due = datetime.fromisoformat(slot).astimezone(timezone.utc)
    if due - now < timedelta(seconds=30):
        return {"mode": "shareNow"}
    return {"mode": "customScheduled", "dueAt": due.strftime("%Y-%m-%dT%H:%M:%S.000Z")}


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


# ------------------------------------------------------------------------ tick
def follow_up(buf: Buffer, receipts: dict, now: datetime) -> None:
    """Turn 'sending' receipts into published (with the link) or failed."""
    for item_id, chans in receipts["items"].items():
        for ch, r in chans.items():
            age = now - datetime.fromisoformat(r["at"])
            if r["status"] == "creating":       # crashed between the receipt and Buffer's answer
                r.update(status="unknown", error="stopped while posting")
                _write("receipts.json", receipts)
                alert(f"{ch}: check whether a video posted",
                      f"{item_id}\nThe poster stopped mid-post. Look in Buffer; it will not be retried.")
            elif r["status"] == "sending" or (r["status"] == "published" and not r["url"]
                                              and age < timedelta(days=1)):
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
                elif age > timedelta(hours=2) and not r.get("late_alert"):
                    r["late_alert"] = True
                    _write("receipts.json", receipts)
                    alert(f"{ch}: video still not published", f"{item_id}\nBuffer status: {p['status']}")


def tick(buf: Buffer, now: datetime) -> bool:
    """One pass over the channels. True = an upload failed, worth another try."""
    again = False
    receipts = _read("receipts.json", {"schema": "soljet.gtm_receipts/v1", "items": {}})
    state = _read("state.json", {"slots": {}, "alerted": {}})
    follow_up(buf, receipts, now)
    org = chans = None
    for ch in CHANNELS:
        slot = open_slot(ch, now)
        if not slot or state["slots"].get(ch) == slot:
            continue
        item = pick(load_feed(), ch, receipts)
        if not item:
            continue
        try:
            org = org or buf.org()
            chans = chans if chans is not None else buf.channels(org)
            target = find_channel(chans, ch)
            if not target:
                _log("not_connected", channel=ch)
                continue
            inp = post_input(item, ch, target["id"],
                             buf.upload(org, Path(item["media"]["clip"])))
        except Exception as e:  # noqa: BLE001 - nothing posted yet: retry next tick
            again = True
            _log("prepare_failed", item=item["item_id"], channel=ch, error=str(e)[:300])
            if state["alerted"].get(ch) != slot:
                state["alerted"][ch] = slot
                _write("state.json", state)
                alert(f"{ch}: could not prepare a video",
                      f"{item['item_id']}\n{str(e)[:300]}\nTrying a few more times.")
            continue
        # the upload took time: the owner may have undone or changed it meanwhile
        fresh = next((i for i in load_feed() if i["item_id"] == item["item_id"]), None)
        if fresh != item:
            _log("changed_before_posting", item=item["item_id"], channel=ch)
            continue

        r = {"via": "buffer", "status": "creating", "post_id": None, "url": None, "at": now.isoformat()}
        receipts["items"].setdefault(item["item_id"], {})[ch] = r
        _write("receipts.json", receipts)
        state["slots"][ch] = slot
        _write("state.json", state)
        try:
            inp.update(when(slot, _now()))
            r.update(post_id=buf.create(inp), status="sending")
            _log("sent_to_buffer", item=item["item_id"], channel=ch, post_id=r["post_id"])
        except Rejected as e:
            r.update(status="failed", error=str(e)[:300])
        except Exception as e:  # noqa: BLE001 - it may have gone out: never retry
            r.update(status="unknown", error=str(e)[:300])
        _write("receipts.json", receipts)
        if r["status"] == "failed":
            alert(f"{ch}: Buffer refused a video", f"{item['item_id']}\n{r['error']}\nNot retried.")
        elif r["status"] == "unknown":
            alert(f"{ch}: check whether a video posted",
                  f"{item['item_id']}\n{r['error']}\nLook in Buffer; it will not be retried.")
    return again


def run(buf: Buffer) -> None:
    """What cron starts: post, then stay until Buffer reports the links (15 min at most)."""
    for n in range(TRIES):
        if n:
            clock.sleep(60)
        if not tick(buf, _now()):
            break
    for _ in range(15):
        receipts = _read("receipts.json", {"items": {}})
        if not any(r["status"] == "sending" for c in receipts["items"].values() for r in c.values()):
            return
        clock.sleep(60)
        follow_up(buf, receipts, _now())


# ------------------------------------------------------------------------- CLI
def _crontab() -> list[str]:
    out = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    return out.stdout.splitlines() if out.returncode == 0 else []


def cron_times() -> list[str]:
    """One crontab time per distinct slot time, LEAD earlier (no slot is near midnight)."""
    days: dict[time, set[int]] = {}
    for cfg in CHANNELS.values():
        for day, at in cfg["slots"]:
            days.setdefault((datetime.combine(datetime.min.date() + timedelta(1), at) - LEAD).time(),
                            set()).add((day + 1) % 7)          # cron: Sunday = 0
    return [f"{t.minute} {t.hour} * * {'*' if len(d) == 7 else ','.join(map(str, sorted(d)))}"
            for t, d in sorted(days.items())]


def set_cron(on: bool) -> None:
    lines = [ln for ln in _crontab() if CRON_TAG not in ln]
    if on:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        py = REPO_ROOT / ".venv" / "bin" / "python3"
        if datetime.now().astimezone().utcoffset() != datetime.now(ET).utcoffset():
            raise SystemExit("this machine's clock is not on Eastern time; cron would miss the slots")
        lines += [f"{t} cd {REPO_ROOT} && flock -w 1200 {STATE_DIR}/.lock {py} {Path(__file__).resolve()} "
                  f"--due >> {STATE_DIR}/cron.log 2>&1 {CRON_TAG}" for t in cron_times()]
    subprocess.run(["crontab", "-"], input="\n".join(lines) + "\n", text=True, check=True)
    print("cron", "ON" if on else "OFF")


def check(buf: Buffer) -> None:
    chans = buf.channels(buf.org())
    for ch in CHANNELS:
        hit = find_channel(chans, ch)
        print(f"{ch:16} {'connected: ' + hit['name'] if hit else 'NOT connected in Buffer'}")


def preview() -> None:
    items = load_feed()
    receipts = _read("receipts.json", {"items": {}})
    print(f"{len(items)} approved item(s) in GTM's feed")
    for ch in CHANNELS:
        nxt = pick(items, ch, receipts)
        print(f"\n== {ch}: next is {nxt['item_id'] if nxt else 'nothing'}")
        if nxt:
            print(json.dumps(post_input(nxt, ch, "<channel>", "<clip>"), indent=1, ensure_ascii=False))
        for i in items:
            why = problem(i, ch)
            if why:
                print(f"   skipped {i['item_id']}: {why}")


def status() -> None:
    print("cron", "ON" if any(CRON_TAG in ln for ln in _crontab()) else "OFF")
    live = {i["item_id"] for i in load_feed()}
    for item_id, chans in _read("receipts.json", {"items": {}})["items"].items():
        for ch, r in chans.items():
            print(f"{r['at'][:16]}  {ch:16} {r['status']:10} {item_id}  {r['url'] or r.get('error') or ''}"
                  + ("" if item_id in live else "  (approval since undone)"))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = ap.add_mutually_exclusive_group(required=True)
    for a in ("due", "check", "preview", "status", "cron-install", "cron-remove"):
        g.add_argument(f"--{a}", action="store_true")
    a = ap.parse_args()
    if a.preview:
        return preview()
    if a.status:
        return status()
    if a.cron_remove:
        return set_cron(False)
    key = _watchdog()._dotenv().get("BUFFER_KEY")
    if not key:
        raise SystemExit("BUFFER_KEY is not set in .env")
    buf = Buffer(key)
    if a.check:
        return check(buf)
    if a.cron_install:
        check(buf)
        return set_cron(True)
    run(buf)


if __name__ == "__main__":
    main()
