"""GTM videos -> Buffer: slots, picking, and never posting twice. Buffer is faked."""
import copy
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bin import gtm_buffer_poster as g  # noqa: E402

MON_9 = datetime(2026, 12, 28, 9, 5, tzinfo=g.ET)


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
        self.created, self.uploads, self.raise_create, self.on_upload = [], 0, None, None
        self.state = {"status": "sent", "externalLink": "https://t/1", "sentAt": "2026-12-28T14:06:00Z", "error": None}
        self.services = [("tiktok", "reflex_news_trades")]

    def org(self): return "o"

    def channels(self, org):
        return [{"id": s, "name": n, "service": s, "type": "account", "isDisconnected": False}
                for s, n in self.services]

    def upload(self, org, clip):
        self.uploads += 1
        if self.on_upload:
            self.on_upload()
        return "asset"

    def create(self, inp):
        self.created.append(inp)
        if self.raise_create:
            raise self.raise_create
        return f"p{len(self.created)}"

    def post(self, pid): return copy.deepcopy(self.state)


@pytest.fixture
def env(tmp_path, monkeypatch):
    out = tmp_path / "outbox"
    out.mkdir()
    monkeypatch.setattr(g, "FEED", out / "feed.json")
    monkeypatch.setattr(g, "STATE_DIR", tmp_path / "state")
    mails = []
    monkeypatch.setattr(g, "_now", lambda: MON_9)
    monkeypatch.setattr(g, "alert", lambda s, b: mails.append(s))

    def feed(*items):
        g.FEED.write_text(json.dumps({"schema": "gtm.feed/v1", "items": list(items)}))
    feed()
    return out, feed, mails


def receipts():
    return g._read("receipts.json", {"items": {}})["items"]


def test_slots():
    assert g.open_slot("tiktok", MON_9) and g.open_slot("tiktok", MON_9.replace(hour=8, minute=57))
    assert not g.open_slot("tiktok", MON_9.replace(hour=8, minute=56))
    assert not g.open_slot("tiktok", MON_9.replace(hour=10, minute=0))
    assert not g.open_slot("tiktok", datetime(2026, 12, 29, 9, 5, tzinfo=g.ET))      # Tuesday
    assert g.open_slot("tiktok", datetime(2026, 12, 26, 17, 5, tzinfo=g.ET))         # Saturday
    assert g.open_slot("tiktok", datetime(2026, 7, 6, 13, 5, tzinfo=g.timezone.utc))  # 9:05 EDT


def test_posts_once_per_slot_then_records_link(env):
    out, feed, mails = env
    feed(item(out, 1), item(out, 2, at="2026-12-23T11:00:00+00:00"),
         item(out, 3, bucket="other", at="2026-12-24T11:00:00+00:00"))
    b = Fake()
    for m in (5, 10, 15):
        g.tick(b, MON_9.replace(minute=m))
    assert [c["text"] for c in b.created] == ["tt 2"]          # proof first, newest approval
    assert b.created[0]["mode"] == "shareNow"
    assert b.created[0]["metadata"]["tiktok"] == {"isAiGenerated": False, "isBrandOrganic": True,
                                                  "isBrandedContent": False}
    r = receipts()["reflex:2"]["tiktok"]
    assert (r["status"], r["url"], r["post_id"]) == ("published", "https://t/1", "p1") and not mails


@pytest.mark.parametrize("err,status", [(g.Rejected("no"), "failed"), (TimeoutError("t"), "unknown")])
def test_failed_or_unknown_is_never_retried(env, err, status):
    out, feed, mails = env
    feed(item(out, 1))
    b = Fake()
    b.raise_create = err
    g.tick(b, MON_9)
    b.raise_create = None
    g.tick(b, MON_9.replace(minute=10))
    g.tick(b, datetime(2027, 1, 4, 9, 5, tzinfo=g.ET))
    assert len(b.created) == 1 and len(mails) == 1
    assert receipts()["reflex:1"]["tiktok"]["status"] == status


def test_crash_after_receipt_is_not_reposted(env):
    out, feed, mails = env
    feed(item(out, 1))
    b = Fake()
    b.raise_create = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        g.tick(b, MON_9)
    b.raise_create = None
    g.tick(b, MON_9.replace(minute=10))
    assert len(b.created) == 1 and mails == ["tiktok: check whether a video posted"]


def test_undo_during_upload_stops_the_post(env):
    out, feed, mails = env
    feed(item(out, 1))
    b = Fake()
    b.on_upload = feed
    g.tick(b, MON_9)
    assert not b.created and not receipts()


def test_upload_failure_retries_and_mails_once(env):
    out, feed, mails = env
    feed(item(out, 1))
    b = Fake()

    def boom(): raise OSError("net")
    b.on_upload = boom
    g.tick(b, MON_9)
    g.tick(b, MON_9.replace(minute=10))
    assert len(mails) == 1 and not b.created
    b.on_upload = None
    g.tick(b, MON_9.replace(minute=15))
    assert len(b.created) == 1


def test_wrong_or_missing_account_posts_nothing(env):
    out, feed, mails = env
    feed(item(out, 1))
    for services in ([], [("tiktok", "productiva.us")]):
        b = Fake()
        b.services = services
        g.tick(b, MON_9)
        assert not b.created and not b.uploads


def test_publish_error_is_mailed(env):
    out, feed, mails = env
    feed(item(out, 1))
    b = Fake()
    b.state = {"status": "error", "externalLink": None, "sentAt": None, "error": {"message": "bad"}}
    for m in (5, 10, 15):
        g.tick(b, MON_9.replace(minute=m))
    assert mails == ["tiktok: video failed to publish"] and len(b.created) == 1


def test_problems(env):
    out, _, _ = env
    good = item(out, 1)
    assert not any(g.problem(good, c) for c in g.CHANNELS)

    def bad(ch, **kw):
        i = copy.deepcopy(good)
        i["channels"][ch].update(kw)
        return g.problem(i, ch)
    assert bad("tiktok", issues=["x"]) and bad("tiktok", text="a" * 2201)
    assert bad("youtube_shorts", title="a<b") and bad("youtube_shorts", title="a" * 101)
    assert g.problem({**good, "media": {"clip": "/etc/passwd"}}, "tiktok")
    assert g.problem({**good, "media": {"clip": str(out / "../x.mp4")}}, "tiktok")
    assert g.problem({**good, "ai_generated": None}, "tiktok")


def test_youtube_and_instagram_input(env):
    out, _, _ = env
    i = item(out, 1)
    y = g.post_input(i, "youtube_shorts", "c", "a")
    assert y["metadata"]["youtube"]["categoryId"] == "27" and y["text"] == "d"
    assert g.post_input({**i, "ai_generated": True}, "instagram_reels", "c", "a")["metadata"]["instagram"] == {
        "type": "reel", "shouldShareToFeed": True, "isAiGenerated": True}


def test_buffer_gets_the_exact_slot_time(env, monkeypatch):
    out, feed, _ = env
    feed(item(out, 1))
    early = MON_9.replace(hour=8, minute=57)
    monkeypatch.setattr(g, "_now", lambda: early)
    b = Fake()
    g.tick(b, early)
    assert b.created[0]["mode"] == "customScheduled" and b.created[0]["dueAt"] == "2026-12-28T14:00:00.000Z"


def test_cron_times():
    assert g.cron_times() == ["57 8 * * 0,1", "57 11 * * *", "57 16 * * 6", "57 17 * * *"]


def test_run_retries_then_waits_for_the_link(env, monkeypatch):
    out, feed, mails = env
    feed(item(out, 1))
    b = Fake()
    sleeps = []
    monkeypatch.setattr(g.clock, "sleep", sleeps.append)

    def flaky():
        if b.uploads < 3:
            raise OSError("net")
    b.on_upload = flaky
    g.run(b)
    assert len(b.created) == 1 and sleeps == [60] * 3 and len(mails) == 1
    assert receipts()["reflex:1"]["tiktok"]["url"] == "https://t/1"


def test_run_with_nothing_approved_exits_at_once(env, monkeypatch):
    monkeypatch.setattr(g.clock, "sleep", lambda s: pytest.fail("slept"))
    g.run(Fake())
