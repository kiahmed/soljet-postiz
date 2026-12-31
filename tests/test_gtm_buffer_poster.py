"""GTM videos -> Buffer: slots, undo, and never posting twice. Buffer is faked."""
import copy
import io
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bin import gtm_buffer_poster as g  # noqa: E402

WED = datetime(2026, 12, 23, 10, 0, tzinfo=g.ET)
RAW = {"GTM_VIDEO_SPACING_MINUTES": "5",
       "GTM_VIDEO_CHANNELS": "tiktok", "GTM_VIDEO_CLEANUP_HOURS": "24",
       "GTM_VIDEO_SLOTS_TIKTOK": "Mon 09:00, Sat 17:00, Sun 09:00",
       "GTM_VIDEO_SLOTS_LINKEDIN": "daily 10:00", "GTM_VIDEO_SLOTS_X": "daily 13:00"}
SAT_5PM, SUN_9AM, MON_9AM = ("2026-12-26T22:00:00.000Z", "2026-12-27T14:00:00.000Z", "2026-12-28T14:00:00.000Z")


def item(root, n, bucket="proof", at="2026-12-23T10:00:00+00:00", **kw):
    d = root / f"i{n}"
    d.mkdir(exist_ok=True)
    (d / "clip.mp4").write_bytes(b"x")
    return {"item_id": f"reflex:{n}", "bucket": bucket, "approved_at": at, "ai_generated": False,
            "brand_organic": True, "media": {"clip": str(d / "clip.mp4")},
            "channels": {"tiktok": {"text": f"tt {n}", "issues": []},
                         "instagram_reels": {"text": f"ig {n}", "issues": []},
                         "youtube_shorts": {"title": f"yt {n}", "description": "d", "issues": []},
                         "linkedin": {"text": f"li {n} https://reflex.facades.trade/s/1", "issues": []},
                         "x": {"text": f"x {n} +22% (1.29 → 1.57). $SPY", "issues": []}}, **kw}


class Fake:
    def __init__(self):
        self.created, self.deleted, self.calls = [], [], 0
        self.raise_create = self.raise_delete = self.on_upload = self.raise_move = None
        self.posts, self.moved = {}, []         # a post with a state of its own, by id
        self.state = {"status": "scheduled", "externalLink": None, "sentAt": None, "error": None}
        self.services = [("tiktok", "reflex_news_trades"), ("linkedin-page", "Reflex"), ("x", "REFLEX")]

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

    def move(self, pid, due):
        if self.raise_move:
            raise self.raise_move
        self.moved.append((pid, due))
        self.posts[pid] = {**self.posts[pid], "dueAt": due}

    def delete(self, pid):
        if self.raise_delete:
            raise self.raise_delete
        self.deleted.append(pid)

    def post(self, pid):
        self.calls += 1
        return dict(self.posts.get(pid, self.state))


class Env:
    def __init__(self, tmp, mp):
        self.out, self.mails, self.now, self.buf, self.warned = tmp / "outbox", [], WED, Fake(), set()
        self.out.mkdir()
        mp.setattr(g, "FEED", self.out / "feed.json")
        mp.setattr(g, "STATE_DIR", tmp / "state")
        mp.setattr(g, "alert", lambda s, b: self.mails.append(s))
        mp.setattr(g, "_now", lambda: self.now.astimezone(g.timezone.utc))
        self.cfg = g.Settings(RAW)
        self.feed()

    def feed(self, *items):
        g.FEED.write_text(json.dumps({"schema": "gtm.feed/v1", "items": list(items)}))

    def sync(self): g.sync({"buffer": self.buf, "postiz": self.buf}, self.warned, self.cfg)

    def due(self): return [c["dueAt"] for c in self.buf.created]

    def receipt(self, n=1): return g._read("receipts.json", {"items": {}})["items"].get(f"reflex:{n}", {}).get("tiktok")


@pytest.fixture
def e(tmp_path, monkeypatch): return Env(tmp_path, monkeypatch)


def test_approved_videos_take_the_next_free_slots_proof_first(e):
    e.feed(item(e.out, 1), item(e.out, 2, at="2026-12-23T11:00:00+00:00"),
           item(e.out, 3, bucket="other", at="2026-12-24T11:00:00+00:00"))
    for _ in range(3):
        e.sync()
    assert [(c["text"].split("\n")[0], c["dueAt"]) for c in e.buf.created] == [
        ("tt 2", SAT_5PM), ("tt 1", SUN_9AM), ("tt 3", MON_9AM)]
    assert e.buf.created[0]["mode"] == "customScheduled"
    assert e.buf.created[0]["metadata"]["tiktok"] == {"isAiGenerated": False, "isBrandOrganic": True,
                                                      "isBrandedContent": False}
    assert e.receipt(2)["status"] == "scheduled" and not e.mails


def test_slot_too_close_is_skipped_and_summer_time_is_right():
    at = lambda *a: datetime(*a, tzinfo=g.ET)  # noqa: E731
    tt = g.Settings(RAW).slots["tiktok"]
    assert g.next_slot(tt, set(), at(2026, 12, 26, 16, 50)) == SAT_5PM
    assert g.next_slot(tt, set(), at(2026, 12, 26, 16, 51)) == SUN_9AM
    assert g.next_slot(tt, set(), at(2026, 7, 6, 8, 0)) == "2026-07-06T13:00:00.000Z"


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
    assert e.buf.deleted == ["p1"] and [c["text"].split("\n")[0] for c in e.buf.created] == ["tt 1", "new"]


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


def test_refused_when_queueing_is_tried_once_more(e):
    e.feed(item(e.out, 1))
    e.buf.raise_create = g.Rejected("no")
    for _ in range(4):
        e.sync()
    assert len(e.buf.created) == 2 and e.receipt()["status"] == "failed"
    assert e.mails == ["tiktok: posting failed, it is tried again", "tiktok: a video failed twice and was set aside"]


@pytest.mark.parametrize("err,status", [(TimeoutError("t"), "unknown")])
def test_unknown_is_never_sent_again(e, err, status):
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


def test_an_unclear_publish_error_is_mailed_once_and_not_repeated(e):
    e.feed(item(e.out, 1))
    e.sync()
    e.now = datetime(2026, 12, 26, 17, 5, tzinfo=g.ET)
    e.buf.state = {"status": "error", "externalLink": None, "sentAt": None, "error": {"message": "Request timed out"}}
    e.sync()
    e.sync()
    assert e.mails == ["tiktok: check whether a video is out"] and len(e.buf.created) == 1


def test_never_more_than_ten_queued(e):
    e.feed(*[signal(e, n) for n in range(12)])       # live ones may use every place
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


def signal(e, n=1, day="2026-12-23", suffix="", **kw):
    return {**item(e.out, n, **kw), "item_id": f"reflex:signal:ep{n}{suffix}", "day": day,
            "facts": {**FACTS, "headline": f"News number {n}"}}


FACTS = {"headline_time": "9:51:43 AM ET", "ticker": "QQQ", "side": "calls", "direction": "bullish", "gain_value": 268.97,
         "minutes": "17", "call_s": "17", "confirm_s": "57", "entry_premium": "0.29", "peak_premium": "1.07"}


def number(c): return re.search(r"News number (\d+)", c["text"]).group(1)


def test_todays_signal_and_intros_go_out_on_approval(e):
    e.feed(signal(e))
    e.sync()
    assert e.due() == ["2026-12-23T15:02:00.000Z"]            # it is 10:00 ET
    e.buf.created.clear()
    e.feed(signal(e), {**item(e.out, 2), "item_id": "reflex:intro:what", "day": "2026-12-01"})
    e.sync()
    assert e.due() == ["2026-12-23T15:07:00.000Z"]            # five minutes after the other


def test_live_batch_is_spaced_in_approval_order_and_before_past_ones(e):
    e.feed(signal(e, 1, at="2026-12-23T14:59:00+00:00"), signal(e, 2, at="2026-12-23T14:58:00+00:00"),
           signal(e, 3, day="2026-12-22", at="2026-12-23T14:57:00+00:00"))
    e.sync()
    assert [(number(c), c["dueAt"]) for c in e.buf.created] == [
        ("2", "2026-12-23T15:02:00.000Z"), ("1", "2026-12-23T15:07:00.000Z"), ("3", SAT_5PM)]


def test_a_day_later_it_is_past_eastern_time(e):
    i = signal(e)
    assert not g.is_past(i, datetime(2026, 12, 23, 23, 59, tzinfo=g.ET))
    assert g.is_past(i, datetime(2026, 12, 24, 0, 1, tzinfo=g.ET))
    assert g.is_past({"item_id": "reflex:recap:a"}, WED)      # no day given: never rushed out as live


def test_past_signal_says_so_with_its_date(e):
    e.cfg = g.Settings({**RAW, "GTM_VIDEO_CHANNELS": "tiktok,x"})
    e.feed(signal(e, day="2026-12-11"))
    e.sync()
    tt, x = (c["text"] for c in e.buf.created)
    assert tt.startswith("Past Reflex performance\n🟢 Friday, December 11, 9:51 AM ET: News number 1.\n")
    assert x.startswith("Past Reflex performance\n🟢 Dec 11, 9:51 AM ET: News number 1.\n") and e.due()[0] == SAT_5PM


@pytest.mark.parametrize("bad", [{"day": "Dec 11"}, {"day": None}, {"facts": {"headline": "no figures"}}])
def test_a_bad_text_holds_up_nobody_else(e, bad):
    a, b = signal(e, 1, day=bad.get("day", "2026-12-11")), signal(e, 2, day="2026-12-11", at="2026-12-01T00:00:00+00:00")
    a.update(facts=bad.get("facts", a["facts"]))
    e.feed(a, b)
    e.sync()
    e.sync()
    assert [number(c) for c in e.buf.created] == ["2"] and len(e.mails) == 1


def test_midnight_during_the_upload_still_gets_the_date(e):
    e.now = datetime(2026, 12, 23, 23, 58, tzinfo=g.ET)
    e.buf.on_upload = lambda: setattr(e, "now", datetime(2026, 12, 24, 0, 1, tzinfo=g.ET))
    e.feed(signal(e))
    e.sync()
    assert e.buf.created[0]["text"].startswith("Past Reflex performance\n🟢 Wednesday, December 23, ")
    assert e.due() == [SAT_5PM]


def test_two_places_stay_free_for_live_videos(e):
    past = [signal(e, n, day="2026-12-11") for n in range(1, 13)]
    e.feed(*past)
    e.sync()
    assert len(e.buf.created) == 8
    e.feed(*past, *(signal(e, n) for n in range(20, 24)))
    e.sync()
    assert len(e.buf.created) == 10 and e.due()[8] == "2026-12-23T15:02:00.000Z"


def test_approved_text_is_posted_word_for_word(e):
    i = {**signal(e, day="2026-12-11"), "final": {"tiktok": {"text": "Exactly this. #Reflex"}}}
    e.feed(i)
    e.sync()
    assert [c["text"] for c in e.buf.created] == ["Exactly this. #Reflex"]


def test_linkedin_and_x_go_through_postiz(e):
    e.cfg = g.Settings({**RAW, "GTM_VIDEO_CHANNELS": "linkedin,x"})
    e.feed(item(e.out, 1))
    e.sync()
    assert [(c["text"][:4], c["dueAt"], c["media"]) for c in e.buf.created] == [
        ("li 1", "2026-12-24T15:00:00.000Z", "asset"), ("x 1 ", "2026-12-23T18:00:00.000Z", "asset")]
    rs = g._read("receipts.json", {})["items"]["reflex:1"]
    assert {r["via"] for r in rs.values()} == {"postiz"}


@pytest.mark.parametrize("text", ["a" * 281, "see https://a.b/c", "go to reflex.facades.trade now", "see bit.ly/x now", "$SPY and $QQQ up", "🔴" * 141])
def test_x_text_that_is_too_long_or_has_a_link_is_refused(e, text):
    i = item(e.out, 1)
    i["channels"]["x"]["text"] = text
    assert g.problem(i, "x")


def test_clip_is_deleted_a_day_after_the_last_channel_posted(e):
    e.cfg = g.Settings({**RAW, "GTM_VIDEO_CHANNELS": "tiktok,x"})
    e.feed(item(e.out, 1))
    d = e.out / "i1"
    (d / "voiceover.wav").write_bytes(b"w")
    (d / "manifest.json").write_text("{}")
    e.sync()
    e.now = datetime(2026, 12, 24, 14, 0, tzinfo=g.ET)        # x is out, TikTok is not
    e.buf.state = {"status": "sent", "externalLink": "u", "sentAt": None, "error": None}
    e.sync()
    assert (d / "clip.mp4").exists()
    e.now = datetime(2026, 12, 26, 17, 5, tzinfo=g.ET)
    e.sync()
    assert (d / "clip.mp4").exists()
    e.now = datetime(2026, 12, 27, 17, 5, tzinfo=g.ET)
    e.sync()
    e.sync()
    assert sorted(f.name for f in d.iterdir()) == ["manifest.json"] and len(e.buf.created) == 2


def test_failed_channel_keeps_the_clip(e):
    e.feed(item(e.out, 1))
    e.buf.raise_create = g.Rejected("no")
    e.sync()
    e.now = datetime(2027, 2, 1, 9, 0, tzinfo=g.ET)
    e.sync()
    assert (e.out / "i1" / "clip.mp4").exists()


def test_bad_config_is_refused():
    for k, v in (("SPACING_MINUTES", "x"), ("CHANNELS", "myspace"), ("SLOTS_TIKTOK", "")):
        with pytest.raises((RuntimeError, ValueError)):
            g.Settings({**RAW, "GTM_VIDEO_" + k: v})


def test_x_post_has_no_link_reply_when_switched_off():
    from types import SimpleNamespace as NS
    from bin import reflex_poster as rp
    raw = {"REFLEX_CTA_URL": "https://r.t", "REFLEX_X_CTA_POINTER": "Sign-up link in bio", "REFLEX_X_LINK_REPLY": "false"}
    assert rp.with_cta(NS(raw=raw, id="reflex", parent_id=None), "X", "Body #Reflex") == ["Body #Reflex\nSign-up link in bio"]
    assert "https://" in rp.with_cta(NS(raw=raw, id="reflex", parent_id=None), "LINKEDIN", "Body")[0]
    tier = NS(raw={**raw, "REFLEX_CTA_URL": "https://reflex.facades.trade"}, id="reflex", parent_id=None)
    assert "utm_source=linkedin&utm_medium=social&utm_campaign=reflex&utm_content=recap-2026-W53" in \
        rp.with_cta(tier, "LinkedIn", "Body", "recap-2026-W53")[0]
    assert len(rp.with_cta(NS(raw={**raw, "REFLEX_X_LINK_REPLY": "true"}, id="reflex", parent_id=None), "X", "Body")) == 2


def test_an_intro_never_says_today(e):
    i = {**item(e.out, 1), "item_id": "reflex:intro:what", "day": "2026-12-23"}
    i["channels"]["tiktok"]["text"] = "Today's real alert: QQQ calls."
    e.feed(i)
    e.sync()
    assert e.buf.created[0]["text"].startswith("December 23's real alert: QQQ calls.\n\n#Reflex")


def test_stuck_videos_are_listed_until_solved(e):
    e.cfg = g.Settings({**RAW, "GTM_VIDEO_CHANNELS": "tiktok,x"})
    bad, ok = {**signal(e, 1), "facts": {}}, item(e.out, 2)
    ok["channels"]["x"]["text"] = "see bit.ly/x"
    e.buf.services = e.buf.services[1:]                        # TikTok not connected
    e.feed(bad, ok)
    e.sync()
    p = g._read("problems.json", {})["items"]
    assert "text can't be used" in p["reflex:signal:ep1"]["x"] and "link" in p["reflex:2"]["x"]
    assert "not connected" in p["reflex:2"]["tiktok"]
    e.buf.services = Fake().services
    ok["channels"]["x"]["text"] = "fine"
    e.feed(ok)
    e.sync()
    assert g._read("problems.json", {})["items"] == {}


def test_one_a_day_channel(e):
    e.buf.services.append(("youtube", "Reflex Trades"))
    e.cfg = g.Settings({**RAW, "GTM_VIDEO_CHANNELS": "youtube_shorts", "GTM_VIDEO_ONE_A_DAY": "youtube_shorts",
                        "GTM_VIDEO_SLOTS_YOUTUBE_SHORTS": "daily 15:00"})
    past, live = signal(e, 1, day="2026-12-11"), signal(e, 2, at="2026-12-23T14:00:00+00:00")
    e.now = WED.replace(hour=14, minute=17)
    e.feed(past)
    e.sync()
    e.feed(past, live, signal(e, 3, day="2026-12-11", at="2026-12-01T00:00:00+00:00"))
    e.sync()
    assert e.due() == ["2026-12-23T20:00:00.000Z"]              # one queued at a time
    e.now = WED.replace(hour=15, minute=10)
    e.buf.state.update(status="sent", externalLink="u", sentAt="2026-12-23T20:19:00+00:00")   # sent 19 minutes late
    e.sync()
    assert e.due()[1:] == ["2026-12-24T20:00:00.000Z"]          # the live one is next, a day later, and says it is past
    assert number(e.buf.created[1]) == "2" and e.buf.created[1]["text"].startswith("Past Reflex performance")


def test_daily_limit_waits_instead_of_losing_the_video(e):
    e.feed(item(e.out, 1))
    e.buf.raise_create = g.Rejected("LimitReachedError: You have already scheduled the maximum")
    e.sync()
    assert not e.receipt() and "keep trying" in g._read("problems.json", {})["items"]["reflex:1"]["tiktok"] and not e.mails
    g._write("receipts.json", {"items": {"reflex:1": {"tiktok": {"via": "buffer", "status": "failed", "post_id": None,
        "at": "2026-12-23T12:00:00+00:00", "due": "x", "error": "LimitReachedError: full"}}}})   # from before this rule
    e.buf.raise_create = None
    e.sync()
    assert e.receipt()["status"] == "scheduled"


FULL = "This post would go over this channel's daily posting limit, so it wasn't published."


def test_a_post_buffer_had_no_room_for_goes_next_and_the_others_follow(e):
    e.buf.services.append(("youtube", "Reflex Trades"))
    e.cfg = g.Settings({**RAW, "GTM_VIDEO_CHANNELS": "youtube_shorts", "GTM_VIDEO_ONE_A_DAY": "youtube_shorts",
                        "GTM_VIDEO_SLOTS_YOUTUBE_SHORTS": "daily 09:00"})
    first, newer = signal(e, 1, day="2026-12-11"), signal(e, 2, day="2026-12-22", at="2026-12-23T14:00:00+00:00")
    e.now = WED.replace(hour=8, minute=0)
    e.feed(first)
    e.sync()
    e.feed(first, newer)
    e.now = WED.replace(hour=9, minute=30)
    e.buf.state.update(status="error", error={"message": FULL})
    e.buf.raise_create = g.Rejected("LimitReachedError: the maximum number of posts (0)")
    e.sync()
    e.sync()                                    # Buffer stays full until the night
    assert e.buf.deleted == ["p1"] and e.mails == ["youtube_shorts: posting failed, it is tried again"]
    e.now, e.buf.raise_create = WED.replace(hour=23, minute=0), None
    e.sync()
    assert number(e.buf.created[-1]) == "1" and e.due()[-1] == "2026-12-24T14:00:00.000Z"
    e.now = WED.replace(day=24, hour=9, minute=30)
    e.buf.state.update(status="sent", error=None, externalLink="u", sentAt="2026-12-24T14:01:00+00:00")
    e.sync()
    assert number(e.buf.created[-1]) == "2" and e.due()[-1] == "2026-12-25T14:00:00.000Z"


def test_a_failed_post_that_cannot_be_deleted_is_not_queued_again_until_it_is(e):
    e.feed(item(e.out, 1))
    e.sync()
    e.now += g.timedelta(days=5)
    e.buf.state.update(status="error", error={"message": FULL})
    e.buf.raise_delete = RuntimeError("down")
    e.sync()
    assert len(e.buf.created) == 1 and e.receipt()["post_id"] == "p1"
    e.buf.raise_delete = None
    e.sync()
    assert e.buf.deleted == ["p1"] and len(e.buf.created) == 2 and e.receipt()["post_id"] == "p2"


def test_a_channel_outside_buffers_plan_waits_and_uses_up_no_video(e):
    e.buf.services.append(("youtube", "Reflex Trades"))
    e.cfg = g.Settings({**RAW, "GTM_VIDEO_CHANNELS": "youtube_shorts,tiktok", "GTM_VIDEO_ONE_A_DAY": "youtube_shorts",
                        "GTM_VIDEO_SLOTS_YOUTUBE_SHORTS": "daily 09:00"})
    create, off = e.buf.create, [True]

    def only_youtube_is_off(inp):
        if off[0] and inp["channelId"] == "youtube":
            asked.append(e.now)
            raise g.Rejected("InvalidInputError: Automatic publishing to YouTube is not available on the Free plan right now. "
                             "Use notification scheduling (Notify Me) instead, or upgrade your plan.")
        return create(inp)
    asked, e.buf.create = [], only_youtube_is_off
    e.feed(signal(e, 1, day="2026-12-11"), signal(e, 2, day="2026-12-22", at="2026-12-23T14:00:00+00:00"))
    for _ in range(96):                         # two days of passes
        e.sync()
        e.now += timedelta(minutes=30)
    stuck = g._read("problems.json", {})["items"]
    assert len(stuck) == 2 and all(p["youtube_shorts"].startswith("waiting") for p in stuck.values())
    assert 8 <= len(asked) <= 9 and e.mails == ["youtube_shorts: Buffer's plan doesn't post there now"]
    assert len(e.buf.created) == 2              # TikTok goes on
    off[0] = False
    e.now += timedelta(hours=6)
    e.sync()
    assert e.buf.created[-1]["channelId"] == "youtube" and g._read("problems.json", {})["items"] == {}


def test_a_queued_post_that_fails_for_the_plan_uses_up_no_try(e):
    e.feed(item(e.out, 1))
    e.sync()
    e.buf.state.update(status="error", error={"message": "Automatic publishing is not available on the Free plan right now."})
    for _ in range(3):
        e.now += timedelta(days=7)
        e.sync()
    assert len(e.buf.created) == 4 and not any("set aside" in m for m in e.mails)


def test_any_other_failure_is_tried_once_more_then_set_aside(e):
    e.feed(item(e.out, 1))
    e.sync()
    e.buf.state.update(status="error", error={"message": "video too long"})
    for _ in range(4):
        e.now += g.timedelta(days=5)
        e.sync()
    assert e.receipt()["status"] == "failed" and len(e.buf.created) == 2 and e.buf.deleted == ["p1", "p2"]
    assert e.mails == ["tiktok: posting failed, it is tried again", "tiktok: a video failed twice and was set aside"]
    e.feed()                                    # undone on the board, then approved again
    e.sync()
    e.feed(item(e.out, 1))
    e.sync()
    assert e.receipt()["status"] == "scheduled" and len(e.buf.created) == 3


def queue_of(e, n):
    """n videos in Buffer, each with a state of its own; the first one failed at its time."""
    e.feed(*(item(e.out, i, at=f"2026-12-23T{20 - i}:00:00+00:00") for i in range(1, n + 1)))
    e.sync()
    e.buf.posts = {f"p{i}": {"status": "scheduled", "dueAt": e.due()[i - 1], "externalLink": None, "sentAt": None,
                             "error": None} for i in range(1, n + 1)}
    e.now = datetime.fromisoformat(e.due()[0]).astimezone(g.ET) + timedelta(minutes=20)
    e.buf.posts["p1"].update(status="error", error={"message": "Something went wrong"})


def test_the_failed_one_takes_the_next_time_and_the_others_move_back_one(e):
    queue_of(e, 3)
    first, second, third = e.due()
    e.sync()
    after = e.buf.moved[0][1]
    assert e.buf.moved == [("p3", after), ("p2", third)] and after > third
    assert e.due()[3] == second and e.buf.deleted == ["p1"]
    assert [e.receipt(i)["due"] for i in (1, 2, 3)] == [second, third, after]
    moved = list(e.buf.moved)
    e.buf.posts["p4"] = {**e.buf.posts["p2"], "dueAt": second}
    e.sync()
    assert e.buf.moved == moved and len(e.buf.created) == 4     # nothing more on the next pass


def test_moving_back_uses_the_times_in_buffer_and_leaves_drafts_alone(e):
    queue_of(e, 3)
    _, second, third = e.due()
    e.buf.posts["p2"]["dueAt"] = "2026-12-27T17:00:00.000Z"     # moved there by hand
    e.buf.posts["p3"]["status"] = "draft"
    e.sync()
    assert e.buf.moved == [] and e.due()[3] == second           # its old time is free, nobody has to move
    assert e.receipt(2)["due"] == "2026-12-27T17:00:00.000Z"


def test_a_move_that_fails_never_leaves_two_at_one_time_and_goes_on_later(e):
    queue_of(e, 3)
    e.buf.raise_move = RuntimeError("down")
    e.sync()
    assert len(e.buf.created) == 3 and "keep trying" in g._read("problems.json", {})["items"]["reflex:1"]["tiktok"]
    e.buf.raise_move = None
    e.sync()
    dues = [e.due()[3], e.buf.posts["p2"]["dueAt"], e.buf.posts["p3"]["dueAt"]]
    assert dues == sorted(set(dues)) and e.receipt(1)["due"] == dues[0]


@pytest.mark.parametrize("answer,certain", [
    ({"errors": [{"message": "Internal server error"}], "data": None}, False),
    ({"errors": [{"message": "x"}], "data": {"createPost": None}}, False),
    (408, False), (502, False), (400, True),
    ({"data": {"createPost": {"__typename": "InvalidInputError", "message": "no"}}}, True),
    ({"data": {"createPost": {"__typename": "UnexpectedError", "message": "no"}}}, False)])
def test_only_a_certain_no_from_buffer_counts_as_refused(monkeypatch, answer, certain):
    def urlopen(req, timeout):
        if isinstance(answer, int):
            raise g.urllib.error.HTTPError("u", answer, "m", {}, io.BytesIO(b"{}"))
        return io.BytesIO(json.dumps(answer).encode())
    monkeypatch.setattr(g.urllib.request, "urlopen", urlopen)
    with pytest.raises(Exception) as err:
        g.Buffer("k").create({})
    assert isinstance(err.value, g.Rejected) is certain


@pytest.mark.parametrize("code,certain", [(400, True), (408, False), (500, False)])
def test_only_a_certain_no_from_postiz_counts_as_refused(code, certain):
    import requests
    p = g.Postiz.__new__(g.Postiz)
    resp = requests.Response()
    resp.status_code = code

    class C:
        def create_post(self, **kw): raise requests.HTTPError("x", response=resp)
    p.c = C()
    with pytest.raises(Exception) as err:
        p.create({"text": "t", "channelId": "c", "dueAt": "d", "media": "m"})
    assert isinstance(err.value, g.Rejected) is certain


def test_a_post_that_was_sent_is_never_queued_again(e):
    e.feed(item(e.out, 1))
    e.sync()
    e.now = datetime(2026, 12, 26, 17, 5, tzinfo=g.ET)
    e.buf.state.update(status="sent", externalLink=None, sentAt="2026-12-26T22:01:00+00:00")
    e.sync()
    assert e.receipt()["status"] == "published"
    e.buf.state.update(status="error", sentAt=None, error={"message": "video too long"})
    for _ in range(3):
        e.now += timedelta(minutes=30)
        e.sync()
    assert len(e.buf.created) == 1 and not e.buf.deleted and e.mails == ["tiktok: check whether a video is out"]


@pytest.mark.parametrize("why", [None, "", "Internal server error", "502 Bad Gateway", "Connection reset by peer",
                                 "Service unavailable", "Network error"])
def test_an_unclear_reason_is_not_tried_again(e, why):
    e.feed(item(e.out, 1))
    e.sync()
    e.now += timedelta(days=5)
    e.buf.state.update(status="error", error={"message": why} if why is not None else None)
    e.sync()
    e.sync()
    assert len(e.buf.created) == 1 and not e.buf.deleted and e.mails == ["tiktok: check whether a video is out"]


def test_a_post_deleted_by_hand_does_not_block_the_channel(e, monkeypatch):
    queue_of(e, 3)
    second, post = e.due()[1], e.buf.post
    def gone(pid):
        if pid == "p2":
            raise g.Rejected("Post not found")
        return post(pid)
    monkeypatch.setattr(e.buf, "post", gone)
    e.sync()
    assert len(e.buf.created) == 4 and e.receipt(1)["status"] == "scheduled" and e.due()[3] != second


@pytest.mark.parametrize("lost", [1, 2])
def test_a_move_whose_answer_is_lost_never_leaves_two_at_one_time(e, monkeypatch, lost):
    queue_of(e, 3)
    e.feed(*g.load_feed(), item(e.out, 4, at="2026-12-23T01:00:00+00:00"))
    move, create, n = e.buf.move, e.buf.create, []

    def moved_but_no_answer(pid, due):
        move(pid, due)
        n.append(pid)
        if len(n) == lost:
            raise TimeoutError("lost")

    def created(inp):
        pid = create(inp)
        e.buf.posts[pid] = {"status": "scheduled", "dueAt": inp["dueAt"], "externalLink": None, "sentAt": None, "error": None}
        return pid
    monkeypatch.setattr(e.buf, "move", moved_but_no_answer)
    monkeypatch.setattr(e.buf, "create", created)
    e.sync()
    assert len(e.buf.created) == 3              # nothing new before the times are read again
    e.sync()
    e.sync()
    dues = [p["dueAt"] for i, p in e.buf.posts.items() if i not in e.buf.deleted]
    assert len(dues) == len(set(dues)) == 4 and e.receipt(1)["due"] == min(dues)
    assert e.mails.count("tiktok: a failed video can't be queued again yet") == 1


def test_deleted_in_buffer_but_not_noted_is_picked_up(e, monkeypatch):
    queue_of(e, 1)
    drop = g._drop
    monkeypatch.setattr(g, "_drop", lambda *a: (_ for _ in ()).throw(RuntimeError("db down")))
    with pytest.raises(RuntimeError):
        e.sync()
    monkeypatch.setattr(g, "_drop", drop)
    monkeypatch.setattr(e.buf, "post", lambda pid: (_ for _ in ()).throw(g.Rejected("Post not found")))
    e.sync()
    assert len(e.buf.created) == 2 and e.receipt()["post_id"] == "p2" and len(e.mails) == 1


def test_intro_links_say_where_they_came_from(e):
    i = {**item(e.out, 1), "item_id": "reflex:intro:why_reflex", "day": "2026-12-23"}
    i["channels"]["linkedin"]["text"] = "Why Reflex."
    i["channels"]["youtube_shorts"]["description"] = "Why Reflex.\n\nhttps://reflex.facades.trade/\n\n#Reflex"
    text = lambda ch, f: g.worded(i, ch, None, e.cfg, WED)["channels"][ch][f]  # noqa: E731
    tail = "&utm_medium=social&utm_campaign=reflex&utm_content=intro-why_reflex\n\n#Reflex"
    assert "Start free: https://reflex.facades.trade/?utm_source=linkedin" + tail in text("linkedin", "text")
    yt = text("youtube_shorts", "description")
    assert "https://reflex.facades.trade/?utm_source=youtube" + tail in yt and yt.count("https://") == 1
    assert "http" not in text("tiktok", "text") + text("x", "text")


def test_every_link_is_completed_before_it_goes_out(e):
    f = lambda text, iid="reflex:recap:2026-12-21_2026-12-24", ch="youtube_shorts": g.full_links(text, ch, iid)  # noqa: E731
    base = "https://reflex.facades.trade/track?utm_source=youtube&utm_medium=social&utm_campaign=reflex&utm_content="
    assert f(f"See {base}recap-2026-12-.") == f"See {base}recap-2026-12-21."            # cut short by the board
    assert f("https://reflex.facades.trade/track") == base + "recap-2026-12-21"
    done = base + "recap-2026-12-21 and https://www.sec.gov/x and https://notfacades.trade"
    assert f(done) == done
    assert f("https://[facades.trade") == "https://[facades.trade"
    assert f("https://facades.trade/?utm_source=reddit&utm_content=mine").count("utm_source") == 1
    assert "utm_source=reddit&utm_content=mine&" in f("https://facades.trade/?utm_source=reddit&utm_content=mine")
    assert f("https://simmer.facades.trade", "reflex:signal:4052aa89-b426-4ddd", "linkedin").endswith(
        ".trade/?utm_source=linkedin&utm_medium=social&utm_campaign=reflex&utm_content=signal-4052aa89")


def test_an_approved_text_keeps_every_word_and_gets_full_links(e):
    i = {**item(e.out, 1), "item_id": "reflex:intro:why_reflex"}
    i["final"] = {"youtube_shorts": {"description": "Mine. https://reflex.facades.trade/\n\n#Reflex"}}
    i = g.approved_text(i)
    text = g.worded(i, "youtube_shorts", None, e.cfg, WED)["channels"]["youtube_shorts"]["description"]
    assert text == ("Mine. https://reflex.facades.trade/?utm_source=youtube&utm_medium=social&utm_campaign=reflex"
                    "&utm_content=intro-why_reflex\n\n#Reflex")
    assert i["channels"]["youtube_shorts"]["description"] == "Mine. https://reflex.facades.trade/\n\n#Reflex"


def test_a_refused_video_is_shown_and_gets_a_new_try_once_changed(e):
    e.feed(item(e.out, 1))
    e.buf.raise_create = g.Rejected('400 Bad Request for https://p/posts body: {"message":"post is too long, please fix it"}')
    e.sync()
    e.sync()
    e.sync()
    assert len(e.buf.created) == 2 and e.receipt()["status"] == "failed"        # the same text gets one more try
    why = g._read("problems.json", {})["items"]["reflex:1"]["tiktok"]
    assert why.startswith("Buffer refused it twice: post is too long, please fix it.")
    e.buf.raise_create = None
    changed = item(e.out, 1)
    changed["channels"]["tiktok"]["text"] = "shorter"
    e.feed(changed)
    e.sync()
    assert e.receipt()["status"] == "scheduled" and g._read("problems.json", {})["items"] == {}


@pytest.mark.parametrize("post_id,kept", [(None, False), ("p9", True)])
def test_a_withdrawn_video_clears_a_refusal_but_not_a_failed_publish(e, post_id, kept):
    r = {"via": "buffer", "status": "failed", "post_id": post_id, "url": None, "error": "x", "fingerprint": "f",
         "clip": "c", "at": "2026-12-23T10:00:00+00:00", "due": "2026-12-23T10:00:00.000Z"}
    g._write("receipts.json", {"items": {"reflex:1": {"tiktok": r}}})
    e.feed()
    e.sync()
    assert bool(e.receipt()) is kept


def test_a_channel_the_owner_left_out_is_no_alarm_and_can_be_added_later(e):
    e.cfg = g.Settings({**RAW, "GTM_VIDEO_CHANNELS": "tiktok,x"})
    full, held = item(e.out, 1), item(e.out, 1, held={"x": "x: the text is 284 characters, the limit is 280"})
    del held["channels"]["x"]
    e.feed(held)
    e.sync()
    assert [c["channelId"] for c in e.buf.created] == ["tiktok"] and not e.mails
    assert g._read("problems.json", {})["items"] == {}
    e.feed(full)                                # undone and approved again, now with X
    e.sync()
    assert [c["channelId"] for c in e.buf.created] == ["tiktok", "x"] and not e.buf.deleted


@pytest.mark.parametrize("sent, used", [(7000, 7000), (0, 0), (None, 1500), (-1, 1500), (True, 1500), ("7000", 1500), (10**9, 1500)])
def test_every_buffer_post_gets_a_cover_that_is_not_the_empty_first_frame(e, sent, used):
    e.cfg = g.Settings({**RAW, "GTM_VIDEO_CHANNELS": "tiktok,x"})
    e.feed({**item(e.out, 1), "cover_ms": sent})
    e.sync()
    tt, x = e.buf.created
    assert tt["assets"] == [{"video": {"id": "asset", "metadata": {"thumbnailOffset": used}}}] and "assets" not in x


def test_a_later_cover_does_not_move_a_queued_post(e):
    e.feed(item(e.out, 1))
    e.sync()
    e.feed({**item(e.out, 1), "cover_ms": 7000})
    e.sync()
    assert len(e.buf.created) == 1 and not e.buf.deleted


def test_a_post_moved_by_hand_in_buffer_keeps_its_new_time_and_can_still_be_undone(e):
    e.feed(item(e.out, 1))
    e.sync()
    old = datetime.fromisoformat(e.receipt()["at"])
    new = g._iso(old + timedelta(days=3))
    e.buf.state["dueAt"] = new
    e.now = old + timedelta(minutes=5)
    e.sync()
    assert e.receipt()["due"] == new and e.receipt()["status"] == "scheduled" and len(e.buf.created) == 1 and not e.mails
    e.feed()
    e.sync()
    assert e.buf.deleted == ["p1"] and not e.receipt()


def test_undone_after_its_time_is_deleted_only_while_buffer_still_holds_it(e):
    e.feed(item(e.out, 1))
    e.sync()
    e.now = datetime.fromisoformat(e.receipt()["at"]) + timedelta(minutes=5)
    e.feed()
    e.buf.state["status"] = "sending"
    e.sync()
    assert not e.buf.deleted and e.receipt()
    e.buf.state["status"] = "scheduled"
    e.sync()
    assert e.buf.deleted == ["p1"]
