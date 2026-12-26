"""The caption drafts on GTM's board, written by the cloud: status/drafts.json.

GTM sends the whole list of videos waiting for review whenever it changes (Reflex's
topic, product=reflex, event=drafts). This writes each one's text per channel with the
same functions that write the posts, so what the owner sees is what goes out. Nothing
here posts. The last list is kept (drafts/request.json), and so are the headline lines
(drafts/news.json): an approved video uses the line its draft had.
"""
from __future__ import annotations

import base64
import json
import threading
import time
from datetime import datetime, timedelta, timezone

from bin import gtm_buffer_poster as g, video_cloud as v
from src.lib import news_text

REQUEST, NEWS, DRAFTS = "drafts/request.json", "drafts/news.json", "status/drafts.json"
SCHEMA = "gtm.drafts/v1"
WORK_S = 420                            # one message's work, inside Cloud Run's 600 s
ASK_AGAIN = timedelta(hours=1)          # a headline no model answered for
KEEP_NEWS, MAX_ITEMS = 200, 100
_HERE = threading.Lock()


def is_request(raw) -> bool:
    msg = raw.get("message") if isinstance(raw, dict) else None
    return isinstance(msg, dict) and (msg.get("attributes") or {}).get("event") == "drafts"


def _get(name: str) -> tuple[dict, int]:
    """(content, generation); ({}, 0) when there is none."""
    blob = v._bucket().get_blob(name)
    return (json.loads(blob.download_as_bytes()), blob.generation) if blob else ({}, 0)


def _put(name: str, data: dict, generation: int | None = None) -> None:
    blob = v._bucket().blob(name)
    blob.cache_control = "no-store"
    blob.upload_from_string(json.dumps(data, indent=1, ensure_ascii=False), content_type="application/json",
                            **({} if generation is None else {"if_generation_match": generation}))


def parse(raw: dict) -> dict:
    body = json.loads(base64.b64decode(raw["message"]["data"]))
    items = body["items"]
    if body.get("schema") != SCHEMA or not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise ValueError("unknown drafts message")
    at = datetime.fromisoformat(body["at"].replace("Z", "+00:00"))
    if at.tzinfo is None:
        raise ValueError("no time zone in at")
    for i in items:
        if not v.ITEM_ID.fullmatch(i["item_id"]) or not isinstance(i["channels"], dict) \
                or not isinstance(i.get("facts") or {}, dict) or len(str(i.get("rev") or "")) > 100:
            raise ValueError("bad item")
    return {"at": at.astimezone(timezone.utc).isoformat(timespec="microseconds"),
            "items": [{k: i.get(k) for k in ("item_id", "rev", "day", "facts", "channels")} for i in items]}


def headline(item: dict) -> str:
    return " ".join(str((item.get("facts") or {}).get("headline") or "").split())


def draft(item: dict, news: dict | None, cfg, now: datetime) -> dict:
    """{"channels": {ch: texts}, "errors": {ch: why}} for one video."""
    item = {**item, "facts": item.get("facts") or {}, "ai_generated": False, "draft": True}
    chans, errors = {}, {}
    for ch in cfg.channels:
        if ch not in item["channels"]:
            continue
        try:
            c = g.worded(item, ch, news, cfg, now)["channels"][ch]
            chans[ch] = {k: c[k] for k in ("title", "text", "description") if k in c}
        except Exception as e:  # noqa: BLE001 - shown on the board
            errors[ch] = f"{type(e).__name__}: {str(e)[:200]}"
    return {"channels": chans, **({"errors": errors} if errors else {})}


def news_lines() -> dict:
    """headline -> {"line", "tags"}: what the drafts were written with."""
    return {h: n for h, n in _get(NEWS)[0].items() if "line" in n}


def _news(head: str, cfg, end: float) -> dict | None:
    if not head or not cfg.ai_text:
        return None
    known, _ = _get(NEWS)
    was = known.get(head) or {}
    if "line" in was:
        return was
    left = end - time.monotonic()
    if left < 30 or (was and g._now() - datetime.fromisoformat(was["failed_at"]) < ASK_AGAIN):
        return None                             # the fixed wording for now; tick() asks again
    got = news_text.describe(head, budget_s=left - 10)
    known, gen = _get(NEWS)                     # it took a while
    known.pop(head, None)
    known[head] = got or {"failed_at": g._now().isoformat(timespec="seconds")}
    _put(NEWS, dict(list(known.items())[-KEEP_NEWS:]), gen)
    return got


def write(budget_s: float) -> str:
    """Bring status/drafts.json up to the last list. Never waits for a write that is running:
    the list is saved, and that one looks once more after it lets go. So captions hold one
    thread, and signals and approvals always find a free one."""
    end = time.monotonic() + budget_s
    while True:
        if not _HERE.acquire(blocking=False):
            return "busy"
        try:
            gen, done = _write(end)
        finally:
            _HERE.release()
        if _get(REQUEST)[1] == gen:
            return done


def _write(end: float) -> tuple[int, str]:
    """(generation of the list that was answered, what was done). Each finished draft shows at once."""
    while True:
        request, gen = _get(REQUEST)
        if not gen:
            return 0, "nothing asked"
        cfg, now = g.settings(), g._now()
        old = _get(DRAFTS)[0].get("items") or {}
        new: dict = {}
        waiting = [i["item_id"] for i in request["items"]]

        def save() -> bool:                 # False: a newer list came in, start again with that
            if _get(REQUEST)[1] != gen:
                return False
            _put(DRAFTS, {"schema": "soljet.gtm_drafts/v1", "request_at": request["at"],
                          "items": {i: x for i in waiting if (x := new.get(i) or old.get(i))}})
            return True
        current = True
        for item in request["items"]:
            made = draft(item, _news(headline(item), cfg, end), cfg, now)
            was = old.get(item["item_id"]) or {}
            same = {k: x for k, x in was.items() if k not in ("at", "rev")} == made
            # rev: the item this text was written from; the board hides a draft with an older one
            new[item["item_id"]] = {"at": was["at"] if same else now.isoformat(timespec="seconds"),
                                    "rev": item.get("rev"), **made}
            if new[item["item_id"]] != was and not (current := save()):
                break
        if current and save():
            return gen, f"{len(new)} drafts"


def handle(raw: dict) -> bool:
    """False = Pub/Sub should send it again."""
    try:
        request = parse(raw)
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        g._log("drafts_message_refused", error=f"{type(e).__name__}: {str(e)[:200]}")
        return True
    try:
        old, gen = _get(REQUEST)
        if request["at"] > (old.get("at") or ""):
            _put(REQUEST, request, gen)
        g._log("drafts", result=write(WORK_S))
        return True
    except Exception as e:  # noqa: BLE001
        g._log("drafts_failed", error=f"{type(e).__name__}: {str(e)[:300]}")
        return False


def tick(budget_s: float) -> None:
    """From the scheduled pass: a day later a text says "Past Reflex performance", and a
    headline still without a line is asked for again."""
    if budget_s < 60:
        return
    try:
        if _get(REQUEST)[0].get("items"):
            g._log("drafts", result=write(budget_s))
    except Exception as e:  # noqa: BLE001
        g._log("drafts_failed", error=f"{type(e).__name__}: {str(e)[:300]}")
