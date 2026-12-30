"""YouTube through our own app: one video per approval, unclear answers looked up, never guessed."""
import base64
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bin import gtm_buffer_poster as g, posts_status as ps, video_cloud as v  # noqa: E402
from ops import youtube_login as login  # noqa: E402
from src.lib import cloud_keys as ck, direct as d, youtube as y  # noqa: E402
from tests.test_gtm_buffer_poster import RAW  # noqa: E402
from tests.test_video_cloud import World, msg  # noqa: E402

CLIP = b"0123456789"


class R:
    def __init__(self, code=200, data=None, headers=None):
        self.status_code, self.data, self.headers = code, data, headers or {}

    def json(self):
        if self.data is None:
            raise ValueError("no json")
        return self.data


def err(code, reason): return R(code, {"error": {"message": "m", "errors": [{"reason": reason}]}})


class K:
    def value(self, name):
        return json.dumps({"client_id": "i", "client_secret": "SECRET"} if name == ck.YT_APP else
                          {"channel_id": ck.YT_CHANNEL, "refresh_token": "SECRET"})
    def version(self, name): return "1"


@pytest.fixture
def net(monkeypatch):
    class Net:
        channel, token, start, puts, calls = ck.YT_CHANNEL, R(200, {"access_token": "SECRET", "expires_in": 3600}), None, [], []
        def get(self, url, **kw): return R(200, {"items": [{"id": self.channel}]})
        def post(self, url, **kw):
            if url == y.TOKEN:
                return self.token
            self.calls.append(kw["json"])
            a = self.start or R(200, {}, {"Location": "https://www.googleapis.com/up/1"})
            if isinstance(a, Exception):
                raise a
            return a
        def put(self, url, data=None, headers=None, **kw):
            self.calls.append((headers["Content-Range"], data))
            a = self.puts.pop(0)
            if isinstance(a, Exception):
                raise a
            return a
    n = Net()
    n.puts, n.calls = [], []
    for name in ("get", "post", "put"):
        monkeypatch.setattr(y.requests, name, getattr(n, name))
    clock = [0.0]
    monkeypatch.setattr(y.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(y.time, "monotonic", lambda: clock[0])
    return n


def send(): return y.Shorts(K()).post("Title\n\nLine one\n\nLine two", CLIP, category="27", ai=True)


DONE = R(200, {"id": "V"})


def test_text_and_labels_arrive_as_approved(net):
    net.puts = [DONE]
    assert send() == ("V", "https://www.youtube.com/shorts/V")
    assert net.calls[0] == {"snippet": {"title": "Title", "description": "Line one\n\nLine two", "categoryId": "27"},
                            "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False, "containsSyntheticMedia": True}}
    assert net.calls[1:] == [("bytes 0-9/10", CLIP)]


@pytest.mark.parametrize("puts,ranges", [
    ([y.requests.ConnectionError("x"), DONE], ["bytes 0-9/10", "bytes */10"]),                     # it had arrived
    ([R(503), R(308, None, {"Range": "bytes=0-3"}), DONE], ["bytes 0-9/10", "bytes */10", "bytes 4-9/10"]),
    ([y.requests.Timeout(), R(308), DONE], ["bytes 0-9/10", "bytes */10", "bytes 0-9/10"]),
    ([R(308, None, {"Range": "bytes=0-9"}), DONE], ["bytes 0-9/10", "bytes */10"])])
def test_a_lost_answer_is_looked_up(net, puts, ranges):
    net.puts = puts
    assert send()[0] == "V" and [c[0] for c in net.calls[1:]] == ranges and len([c for c in net.calls if isinstance(c, dict)]) == 1


@pytest.mark.parametrize("puts", [[y.requests.Timeout()] * 99, [y.requests.Timeout(), R(404)], [R(500)] * 99, [R(200, None)] * 99])
def test_without_a_clear_answer_it_is_unknown_and_shows_no_address(net, puts):
    net.puts = list(puts)
    with pytest.raises(RuntimeError, match="no clear answer") as e:
        send()
    assert not isinstance(e.value, (d.Later, d.Rejected)) and "up/1" not in str(e.value)


@pytest.mark.parametrize("answer,kind", [
    (err(400, "invalidTitle"), d.Rejected), (err(400, "uploadLimitExceeded"), d.Later), (err(403, "quotaExceeded"), d.Later),
    (err(403, "forbidden"), d.Later), (err(401, "authError"), y.LoginEnded), (R(429), d.Later), (R(500), d.Later),
    (y.requests.ConnectionError("https://SECRET"), d.Later)])
def test_before_the_clip_is_sent_nothing_is_unclear(net, answer, kind):
    net.start = answer
    with pytest.raises(kind) as e:
        send()
    assert "SECRET" not in str(e.value) and len(net.calls) == 1


def test_a_clip_refused_at_once_is_a_refusal(net):
    net.puts = [err(400, "invalidVideo")]
    with pytest.raises(d.Rejected):
        send()


def test_another_channel_or_an_ended_login_uploads_nothing(net):
    net.channel = "UCother"
    with pytest.raises(y.LoginEnded):
        y.Shorts(K()).upload(CLIP, "video/mp4")
    assert d.check_youtube(K(), None)["status"] == "expired"
    net.channel, net.token = ck.YT_CHANNEL, R(400, {"error": "invalid_grant"})
    assert d.check_youtube(K(), None)["status"] == "expired"
    net.token = R(200, {"access_token": "a", "expires_in": 3600})
    assert d.check_youtube(K(), None)["status"] == "ok" and not net.calls


# ----------------------------------------------------------------- in the queue
class Own:
    def __init__(self): self.posts, self.fail, self.said = [], None, None
    def platform(self, ch): return self
    def note(self): return self.said
    def upload(self, ch, clip, wait_s): return b"clip"
    def post(self, text, media, **kw):
        if self.fail:
            raise self.fail
        self.posts.append((text, kw))
        return f"V{len(self.posts)}", "u"


class W(World):
    def __init__(self, mp):
        super().__init__(mp)
        self.own = Own()
        mp.setattr(g, "backends", lambda: {"buffer": self.buf, "direct": self.own})
        mp.setattr(g, "settings", lambda: g.Settings({**RAW, "GTM_VIDEO_CHANNELS": "youtube_shorts", "GTM_VIDEO_ONE_A_DAY": "youtube_shorts",
                                                      "GTM_VIDEO_SLOTS_YOUTUBE_SHORTS": "daily 09:00", "GTM_VIDEO_CLEANUP_HOURS": "0",
                                                      "REFLEX_DIRECT_CHANNELS": "youtube_shorts"}))
        mp.setattr(ps, "videos", lambda r: None)

    def send(self, n=1):
        m = msg(n)
        body = json.loads(base64.b64decode(m["message"]["data"]))
        body["item"]["channels"] = {"youtube_shorts": {"title": f"T{n}", "description": "D", "category": "Education", "issues": []}}
        m["message"]["data"] = base64.b64encode(json.dumps(body).encode()).decode()
        assert v.handle(m)

    def r(self, n=1): return self.rows[f"video:reflex:clip:{n}"][1].get("receipts", {}).get("youtube_shorts")


@pytest.fixture
def w(monkeypatch): return W(monkeypatch)


def run(w, until):
    while w.now < until:
        w.now += timedelta(minutes=30)
        v.tick()


def test_old_ones_go_out_one_a_morning_each_once(w):
    for n in (1, 2, 3):
        w.send(n)
    plan = {n: w.r(n)["due"] for n in (1, 2, 3)}
    assert len(set(plan.values())) == 3 and {w.r(n)["status"] for n in plan} == {"scheduled"} and not w.buf.created
    run(w, w.now + timedelta(days=4))
    assert sorted(t.split("\n")[0] for t, _ in w.own.posts) == ["T1", "T2", "T3"]
    due = sorted(datetime.fromisoformat(w.r(n)["due"]).astimezone(g.ET) for n in (1, 2, 3))
    assert plan == {n: w.r(n)["due"] for n in plan} and [x.hour for x in due] == [9, 9, 9] and (due[2].date() - due[0].date()).days == 2
    assert all(k == {"category": "27", "ai": False} for _, k in w.own.posts) and not w.buf.created


def test_an_ended_login_keeps_the_video_and_mails(w):
    w.send()
    w.own.fail = y.LoginEnded("HTTP 400: invalid_grant")
    w.now = datetime.fromisoformat(w.r()["due"])
    v.tick()
    v.tick()
    assert w.r()["status"] == "scheduled" and len(w.mails) == 1
    w.own.fail = None
    v.tick()
    assert w.r()["status"] == "published" and len(w.own.posts) == 1


def test_an_unclear_answer_is_never_sent_again(w):
    w.send()
    w.own.fail = RuntimeError("no clear answer from YouTube (Timeout)")
    w.now = datetime.fromisoformat(w.r()["due"])
    v.tick()
    w.own.fail = None
    run(w, w.now + timedelta(days=2))
    assert w.r()["status"] == "unknown" and not w.own.posts


# --------------------------------------------------------------------- sign-in
def test_the_answer_must_belong_to_the_link():
    assert login.code_from("http://localhost/?state=s&code=4%2F1", "s") == "4/1"
    with pytest.raises(ValueError):
        login.code_from("http://localhost/?state=x&code=1", "s")
    with pytest.raises(PermissionError):
        login.code_from("http://localhost/?state=s&error=access_denied", "s")


@pytest.mark.parametrize("scope,handle,ok", [(" ".join(login.SCOPES), "@Reflex", True), (" ".join(login.SCOPES), "@other", False),
                                             (login.SCOPES[0], "@reflex", False)])
def test_only_the_right_channel_with_both_rights_is_kept(monkeypatch, scope, handle, ok):
    monkeypatch.setattr(login.requests, "post", lambda *a, **k: R(200, {"scope": scope, "refresh_token": "r", "access_token": "a"}))
    monkeypatch.setattr(login.requests, "get", lambda *a, **k: R(200, {"items": [{"id": "C", "snippet": {"title": "t", "customUrl": "@reflex"}}]}))
    if ok:
        assert login.finish({"client_id": "i", "client_secret": "s"}, "c", "v", handle)["channel_id"] == "C"
    else:
        with pytest.raises(PermissionError):
            login.finish({"client_id": "i", "client_secret": "s"}, "c", "v", handle)


def test_the_boards_switch_works_with_our_app_too_and_buffer_gets_nothing(w):
    w.send()
    w.pause("youtube_shorts")
    run(w, w.now + timedelta(days=2))
    assert not w.own.posts and not w.r() and not w.mails
    w.pause()
    run(w, w.now + timedelta(days=2))
    assert len(w.own.posts) == 1 and w.r()["status"] == "published" and w.r()["via"] == "direct" and not w.buf.created


def test_the_live_config_posts_youtube_only_through_our_app(monkeypatch):
    from src.lib.config_loader import load_tier
    monkeypatch.setattr(g, "STORE", object())
    cfg = g.Settings(load_tier("reflex").raw)
    assert {c: g.via_of(c, cfg) for c in cfg.channels} == {
        "tiktok": "buffer", "instagram_reels": "buffer", "youtube_shorts": "direct", "linkedin": "direct", "x": "direct"}


def test_a_video_youtube_made_private_is_mailed_and_not_sent_again(w):
    w.send()
    w.own.said = "YouTube set it to private, so nobody can find it"
    w.now = datetime.fromisoformat(w.r()["due"])
    run(w, w.now + timedelta(days=2))
    assert len(w.own.posts) == 1 and w.r()["status"] == "published" and w.mails == ["youtube_shorts: a video is up but not public"]


@pytest.mark.parametrize("status,note", [("public", None), (None, None), ("private", "YouTube set it to private, so nobody can find it")])
def test_the_visibility_youtube_answers_with(net, status, note):
    net.puts = [R(200, {"id": "V", **({"status": {"privacyStatus": status}} if status else {})})]
    s = y.Shorts(K())
    assert s.post("T\n\nD", CLIP, category="27", ai=False)[0] == "V" and s.note() == note


@pytest.mark.parametrize("to", ["http://www.googleapis.com/x", "https://googleapis.com.evil.example/x", "https://evilgoogleapis.com/x"])
def test_the_clip_only_goes_to_google(net, to):
    net.start = R(200, {}, {"Location": to})
    with pytest.raises(d.Later):
        send()
    assert len(net.calls) == 1


def days(w, *ns): return [datetime.fromisoformat(w.r(n)["due"]).astimezone(g.ET).strftime("%m-%d %H:%M") for n in ns]


def test_a_live_one_goes_right_away_and_the_old_ones_keep_their_mornings(w, monkeypatch):
    monkeypatch.setattr(g, "is_past", lambda i, now: i["item_id"] not in ("reflex:clip:20", "reflex:clip:21"))
    for n in range(1, 14):                      # more than Buffer's ten
        w.send(n)
    plan = days(w, *range(1, 14))
    assert len(set(plan)) == 13 and {x[-5:] for x in plan} == {"09:00"}
    w.send(20)
    w.send(21)
    a, b = (datetime.fromisoformat(w.r(n)["due"]) for n in (20, 21))
    assert a - w.now <= timedelta(minutes=3) and b - a == g.settings().spacing and days(w, *range(1, 14)) == plan
    run(w, w.now + timedelta(minutes=30))
    assert [t.split("\n")[0] for t, _ in w.own.posts] == ["T20", "T21"] and not w.buf.created


def test_marks_from_buffers_refusals_move_nothing_and_cost_no_retry(w):
    for n in (1, 2, 3):
        w.send(n)
    plan = days(w, 1, 2, 3)
    first = min((1, 2, 3), key=lambda n: w.r(n)["due"])
    mark = str(w.r(first)["fingerprint"])
    for n in (1, 2, 3):
        for key in ((f"reflex:clip:{n}", "youtube_shorts", "again"), (f"reflex:clip:{n}", "youtube_shorts", "retried", mark)):
            v.Warned().add(key)
    w.pause("youtube_shorts")
    v.tick()
    w.pause()
    v.tick()
    assert sorted(days(w, 1, 2, 3)) == sorted(plan)
    first = min((1, 2, 3), key=lambda n: w.r(n)["due"])
    w.now = datetime.fromisoformat(w.r(first)["due"])
    w.own.fail = d.Rejected("HTTP 400: invalidVideo")
    v.tick()                                    # refused: back in line
    v.tick()
    assert w.r(first)["status"] == "scheduled"  # it still has its one retry
    w.own.fail = None
    run(w, w.now + timedelta(days=4))
    assert sorted(t.split("\n")[0] for t, _ in w.own.posts) == ["T1", "T2", "T3"]
