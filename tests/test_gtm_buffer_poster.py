"""GTM videos -> Buffer: slots, undo, and never posting twice. Buffer is faked."""
import copy
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bin import gtm_buffer_poster as g  # noqa: E402

WED = datetime(2026, 12, 23, 10, 0, tzinfo=g.ET)
SAT_5PM, SUN_9AM, MON_9AM = ("2026-12-26T22:00:00.000Z", "2026-12-27T14:00:00.000Z", "2026-12-28T14:00:00.000Z")


def item(root, n, bucket="proof", at="2026-12-23T10:00:00+00:00", **kw):
    d = root / f"i{n}"
    d.mkdir(exist_ok=True)
    (d / "clip.mp4").write_bytes(b"x")
    return {"item_id": f"reflex:{n}", "bucket": bucket, "approved_at": at, "ai_generated": False,
            "brand_organic": True, "media": {"clip": str(d / "clip.mp4")},
            "channels": {"tiktok": {"text": f"tt {n}", "issues": []},
                         "instagram_reels": {"text": f"ig {n}", "issues": []},
                         "youtube_shorts": {"title": f"yt {n}", "description": "d", "issues": []}}, **kw}


class Fake:
    def __init__(self):
        self.created, self.deleted, self.calls = [], [], 0
        self.raise_create = self.raise_delete = self.on_upload = None
        self.state = {"status": "scheduled", "externalLink": None, "sentAt": None, "error": None}
        self.services = [("tiktok", "reflex_news_trades")]

    def org(self):
        self.calls += 1
        return "o"

    def channels(self, org):
        return [{"id": s, "name": n, "service": s, "type": "account", "isDisconnected": False}
                for s, n in self.services]

    def upload(self, org, clip):
        if self.on_upload:
            self.on_upload()
        return "asset"

    def create(self, inp):
        self.created.append(inp)
        if self.raise_create:
            raise self.raise_create
        return f"p{len(self.created)}"

    def delete(self, pid):
        if self.raise_delete:
            raise self.raise_delete
        self.deleted.append(pid)

    def post(self, pid):
        self.calls += 1
        return dict(self.state)


class Env:
    def __init__(self, tmp, mp):
        self.out, self.mails, self.now, self.buf, self.warned = tmp / "outbox", [], WED, Fake(), set()
        self.out.mkdir()
        mp.setattr(g, "FEED", self.out / "feed.json")
        mp.setattr(g, "STATE_DIR", tmp / "state")
        mp.setattr(g, "alert", lambda s, b: self.mails.append(s))
        mp.setattr(g, "_now", lambda: self.now.astimezone(g.timezone.utc))
        self.feed()

    def feed(self, *items):
        g.FEED.write_text(json.dumps({"schema": "gtm.feed/v1", "items": list(items)}))

    def sync(self): g.sync(self.buf, self.warned)

    def due(self): return [c["dueAt"] for c in self.buf.created]

    def receipt(self, n=1): return g._read("receipts.json", {"items": {}})["items"].get(f"reflex:{n}", {}).get("tiktok")


@pytest.fixture
def e(tmp_path, monkeypatch): return Env(tmp_path, monkeypatch)


def test_approved_videos_take_the_next_free_slots_proof_first(e):
    e.feed(item(e.out, 1), item(e.out, 2, at="2026-12-23T11:00:00+00:00"),
           item(e.out, 3, bucket="other", at="2026-12-24T11:00:00+00:00"))
    for _ in range(3):
        e.sync()
    assert [(c["text"], c["dueAt"]) for c in e.buf.created] == [
        ("tt 2", SAT_5PM), ("tt 1", SUN_9AM), ("tt 3", MON_9AM)]
    assert e.buf.created[0]["mode"] == "customScheduled"
    assert e.buf.created[0]["metadata"]["tiktok"] == {"isAiGenerated": False, "isBrandOrganic": True,
                                                      "isBrandedContent": False}
    assert e.receipt(2)["status"] == "scheduled" and not e.mails


def test_slot_too_close_is_skipped_and_summer_time_is_right():
    at = lambda *a: datetime(*a, tzinfo=g.ET)  # noqa: E731
    assert g.next_slot("tiktok", set(), at(2026, 12, 26, 16, 50)) == SAT_5PM
    assert g.next_slot("tiktok", set(), at(2026, 12, 26, 16, 51)) == SUN_9AM
    assert g.next_slot("tiktok", set(), at(2026, 7, 6, 8, 0)) == "2026-07-06T13:00:00.000Z"


def test_undo_deletes_it_and_reapproving_schedules_again(e):
    e.feed(item(e.out, 1))
    e.sync()
    e.feed()
    e.sync()
    assert e.buf.deleted == ["p1"] and e.receipt() is None
    e.feed(item(e.out, 1))
    e.sync()
    assert e.due() == [SAT_5PM, SAT_5PM]


def test_changed_text_replaces_the_queued_post(e):
    i = item(e.out, 1)
    e.feed(i)
    e.sync()
    i["channels"]["tiktok"]["text"] = "new"
    e.feed(i)
    e.sync()
    assert e.buf.deleted == ["p1"] and [c["text"] for c in e.buf.created] == ["tt 1", "new"]


def test_failed_cancel_keeps_the_receipt_and_mails_once(e):
    e.feed(item(e.out, 1))
    e.sync()
    e.feed()
    e.buf.raise_delete = RuntimeError("no")
    e.sync()
    e.sync()
    assert e.receipt()["status"] == "scheduled" and len(e.mails) == 1


def test_undo_while_buffer_is_already_sending_leaves_it(e):
    e.feed(item(e.out, 1))
    e.sync()
    e.feed()
    e.buf.state["status"] = "sending"
    e.sync()
    assert not e.buf.deleted and e.receipt()


@pytest.mark.parametrize("err,status", [(g.Rejected("no"), "failed"), (TimeoutError("t"), "unknown")])
def test_refused_or_unknown_is_never_sent_again(e, err, status):
    e.feed(item(e.out, 1))
    e.buf.raise_create = err
    e.sync()
    e.buf.raise_create = None
    e.sync()
    assert len(e.buf.created) == 1 and len(e.mails) == 1 and e.receipt()["status"] == status


def test_crash_while_creating_is_not_sent_again(e):
    e.feed(item(e.out, 1))
    e.buf.raise_create = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        e.sync()
    e.buf.raise_create = None
    e.sync()
    assert len(e.buf.created) == 1 and e.mails == ["tiktok: check Buffer for a video"]


def test_undo_during_upload_sends_nothing(e):
    e.feed(item(e.out, 1))
    e.buf.on_upload = e.feed
    e.sync()
    assert not e.buf.created and e.receipt() is None


def test_upload_failure_is_retried_and_mailed_once(e):
    e.feed(item(e.out, 1))

    def boom(): raise OSError("net")
    e.buf.on_upload = boom
    e.sync()
    e.sync()
    assert len(e.mails) == 1 and not e.buf.created
    e.buf.on_upload = None
    e.sync()
    assert len(e.buf.created) == 1


def test_wrong_or_missing_account_sends_nothing(e):
    e.feed(item(e.out, 1))
    for e.buf.services in ([], [("tiktok", "productiva.us")]):
        e.sync()
    assert not e.buf.created


def test_link_is_recorded_after_the_slot_and_then_buffer_is_left_alone(e):
    i = item(e.out, 1)
    i["channels"] = {"tiktok": i["channels"]["tiktok"]}
    e.feed(i)
    e.sync()
    n = e.buf.calls
    e.sync()
    assert e.buf.calls == n                                   # nothing to do = no requests
    e.now = datetime(2026, 12, 26, 17, 5, tzinfo=g.ET)
    e.buf.state = {"status": "sent", "externalLink": "https://t/1", "sentAt": "2026-12-26T22:00:09Z", "error": None}
    e.sync()
    assert (e.receipt()["status"], e.receipt()["url"]) == ("published", "https://t/1")
    e.feed()                                                  # undone after it is live: left alone
    n = e.buf.calls
    e.sync()
    assert not e.buf.deleted and e.receipt() and e.buf.calls == n and not e.mails


def test_publish_error_is_mailed_once(e):
    e.feed(item(e.out, 1))
    e.sync()
    e.now = datetime(2026, 12, 26, 17, 5, tzinfo=g.ET)
    e.buf.state = {"status": "error", "externalLink": None, "sentAt": None, "error": {"message": "bad"}}
    e.sync()
    e.sync()
    assert e.mails == ["tiktok: video failed to publish"] and len(e.buf.created) == 1


def test_never_more_than_ten_queued(e):
    e.feed(*[item(e.out, n) for n in range(12)])
    e.sync()
    e.sync()
    assert len(e.buf.created) == 10 and len(set(e.due())) == 10


def test_unreadable_feed_cancels_nothing(e):
    e.feed(item(e.out, 1))
    e.sync()
    g.FEED.write_text("{")
    with pytest.raises(ValueError):
        e.sync()
    assert not e.buf.deleted and e.receipt()


def test_watch_only_acts_when_on_and_when_the_feed_changed(e, monkeypatch):
    syncs, naps = [], []
    monkeypatch.setattr(g, "_key", lambda: "k")
    monkeypatch.setattr(g, "sync", lambda b, w: syncs.append(1))

    def nap(_):
        naps.append(len(syncs))
        if len(naps) == 2:
            g.STATE_DIR.mkdir(parents=True)
            (g.STATE_DIR / "enabled").touch()
        if len(naps) == 5:
            e.feed(item(e.out, 1))
            g.os.utime(g.FEED, (1, 1))
        if len(naps) == 7:
            raise KeyboardInterrupt
    monkeypatch.setattr(g.clock, "sleep", nap)
    with pytest.raises(KeyboardInterrupt):
        g.watch()
    assert naps == [0, 0, 1, 1, 1, 2, 2]


def test_problems(e):
    good = item(e.out, 1)
    assert not any(g.problem(good, c) for c in g.CHANNELS)

    def bad(ch, **kw):
        i = copy.deepcopy(good)
        i["channels"][ch].update(kw)
        return g.problem(i, ch)
    assert bad("tiktok", issues=["x"]) and bad("tiktok", text="a" * 2201)
    assert bad("youtube_shorts", title="a<b") and bad("youtube_shorts", title="a" * 101)
    assert g.problem({**good, "media": {"clip": "/etc/passwd"}}, "tiktok")
    assert g.problem({**good, "media": {"clip": str(e.out / "../x.mp4")}}, "tiktok")
    assert g.problem({**good, "ai_generated": None}, "tiktok")


def test_youtube_and_instagram_input(e):
    i = item(e.out, 1)
    y = g.post_input(i, "youtube_shorts", "c", "a")
    assert y["metadata"]["youtube"]["categoryId"] == "27" and y["text"] == "d"
    assert g.post_input({**i, "ai_generated": True}, "instagram_reels", "c", "a")["metadata"]["instagram"] == {
        "type": "reel", "shouldShareToFeed": True, "isAiGenerated": True}
