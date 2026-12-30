"""Reflex's own posting to X and LinkedIn: right calls, on time, never twice, keys never shown."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bin import gtm_buffer_poster as g, posts_status as ps, video_cloud as v  # noqa: E402
from src.lib import cloud_keys, direct as d  # noqa: E402
from tests.test_gtm_buffer_poster import RAW, WED  # noqa: E402
from tests.test_video_cloud import World, msg  # noqa: E402

NOW = datetime(2026, 12, 26, 15, 0, tzinfo=timezone.utc)


class R:
    def __init__(self, code=200, data=None, headers=None):
        self.status_code, self.data, self.headers, self.text = code, data, headers or {}, json.dumps(data)

    def json(self):
        if self.data is None:
            raise ValueError
        return self.data

    def raise_for_status(self): assert self.status_code < 400


class K:
    def value(self, name): return f"SECRET-{name}"
    def version(self, name): return "3"


@pytest.fixture
def net(monkeypatch):
    """requests, faked: `answers` are given in order, `calls` are what was asked."""
    class Net:
        calls, answers = [], []
        def __call__(self, method, url, **kw):
            self.calls.append((method, url, kw))
            a = self.answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a
    n = Net()
    n.calls, n.answers = [], []
    monkeypatch.setattr(d.requests, "request", n)
    monkeypatch.setattr(d.requests, "put", lambda url, **kw: n("PUT", url, **kw))
    monkeypatch.setattr(d.requests, "post", lambda url, **kw: n("POST", url, **kw))
    monkeypatch.setattr(d.time, "sleep", lambda s: None)
    return n


def test_x_signature_is_x_own_example(monkeypatch):
    """The worked example in X's "Creating a signature" page."""
    monkeypatch.setattr(cloud_keys.secrets, "token_hex", lambda n: "kYjzVBB8Y0ZFabxSWbWovY3uYSQ2pTgmZeNu2VS4cg")
    monkeypatch.setattr(d.time, "time", lambda: 1318622958)
    x = d.X.__new__(d.X)
    x.k = ["xvz1evFS4wEEPTGEFPHBog", "kAcSOqF21Fu85e7zjz7ZN2U4ZRhfV3WpwPAoE3Z7kBw",
           "370773112-GmHxMAgYyLbNEtIKZeRNFsMKPR9EyMZeS9weJAEb", "LswwdoUaIvS8ltyTt5jkRh4J50vUPVVHtR2YPi5kE"]
    h = x._auth("POST", "https://api.x.com/1.1/statuses/update.json",
                {"include_entities": "true", "status": "Hello Ladies + Gentlemen, a signed OAuth request!"})
    assert 'oauth_signature="Ls93hJiZbQ3akF3HF3x1Bz8%2FzU4%3D"' in h


def test_x_video_then_post(net, monkeypatch):
    monkeypatch.setenv("REFLEX_X_HANDLE", "reflexnewstrade")
    net.answers = [R(data={"data": {"id": "m1"}}), R(), R(),
                   R(data={"data": {"processing_info": {"state": "pending", "check_after_secs": 1}}}),
                   R(data={"data": {"processing_info": {"state": "succeeded"}}}), R(201, {"data": {"id": "99"}})]
    x = d.X(K())
    assert x.post("hi", x.upload(b"v" * (d.CHUNK + 5), "video/mp4")) == ("99", "https://x.com/reflexnewstrade/status/99")
    assert [c[1].removeprefix(d.X_API) for c in net.calls] == [
        "media/upload/initialize", "media/upload/m1/append", "media/upload/m1/append", "media/upload/m1/finalize",
        "media/upload", "tweets"]
    assert net.calls[-1][2]["json"] == {"text": "hi", "made_with_ai": False, "paid_partnership": False, "media": {"media_ids": ["m1"]}}


def test_linkedin_video_then_post(net):
    net.answers = [R(data={"value": {"video": "urn:li:video:1", "uploadToken": "", "uploadInstructions": [
        {"uploadUrl": "https://www.linkedin.com/a", "firstByte": 0, "lastByte": 3},
        {"uploadUrl": "https://www.linkedin.com/b", "firstByte": 4, "lastByte": 5}]}}),
        R(headers={"etag": '"e1"'}), R(headers={"etag": "e2"}), R(), R(data={"status": "PROCESSING"}),
        R(data={"status": "AVAILABLE"}), R(201, headers={"x-restli-id": "urn:li:ugcPost:5"})]
    li = d.LinkedIn(K())
    pid, url = li.post("a (b) #Reflex", li.upload(b"abcdef", "video/mp4"), "alt")
    assert (pid, url) == ("urn:li:ugcPost:5", "https://www.linkedin.com/feed/update/urn:li:ugcPost:5")
    assert [c[2]["data"] for c in net.calls if c[0] == "PUT"] == [b"abcd", b"ef"]
    assert net.calls[3][2]["json"]["finalizeUploadRequest"]["uploadedPartIds"] == ["e1", "e2"]
    body = net.calls[-1][2]["json"]
    assert body["commentary"] == r"a \(b\) \#Reflex" and body["author"] == f"urn:li:organization:{d.LI_ORG}"
    assert body["content"] == {"media": {"id": "urn:li:video:1"}}


def test_linkedin_media_goes_only_to_linkedin(net):
    net.answers = [R(data={"value": {"image": "urn:li:image:1", "uploadUrl": "https://evil.com/linkedin.com/"}})]
    with pytest.raises(RuntimeError):
        d.LinkedIn(K()).upload(b"p", "image/png")
    assert len(net.calls) == 1


def test_linkedin_text_is_escaped_like_postiz():
    t = r"A_b *c* [d] {e} <f> ~g| @h \ @[Nvidia](urn:li:organization:1608) #x"
    assert d.linkedin_text(t) == (r"A\_b \*c\* \[d\] \{e\} \<f\> \~g\| \@h \\ @[Nvidia](urn:li:organization:1608) \#x")


@pytest.mark.parametrize("code,kind", [(400, d.Rejected), (401, d.Rejected), (403, d.Rejected), (429, d.Later),
                                       (408, RuntimeError), (500, RuntimeError), (503, RuntimeError)])
def test_what_an_answer_means(net, code, kind):
    net.answers = [R(code, {"detail": "why"})]
    with pytest.raises(kind) as e:
        d.X(K()).post("t", None)
    assert "why" in str(e.value) and "SECRET" not in str(e.value)


# ----------------------------------------------------------------- credentials
def login(scopes=d.LI_SCOPES, days=30, version="3"):
    return {"secret_version": version, "scopes": sorted(scopes), "expires_at": (NOW + timedelta(days=days)).isoformat()}


@pytest.mark.parametrize("answer,known,status", [
    (R(), login(), "ok"), (R(), login(days=9), "expiring"), (R(401), login(), "expired"), (R(403), login(), "wrong_permissions"),
    (R(), login({"openid"}), "wrong_permissions"), (R(), login(d.LI_SCOPES | {"r_ads"}), "wrong_permissions"),
    (R(), None, "ok"), (R(), login(days=1, version="2"), "ok"), (R(500), login(), "unknown"),
    (TimeoutError("SECRET-x"), login(), "unknown")])
def test_linkedin_login_check(net, monkeypatch, answer, known, status):
    monkeypatch.setattr(d, "Keys", K)
    monkeypatch.setattr(d, "check_youtube", lambda k, n: d._state("ok"))
    net.answers = [answer, R(data={"data": {"id": d.X_USER}}, headers={"x-access-level": "read-write"})]
    out = d.credentials({}, NOW, known)
    assert out["channels"]["linkedin"]["status"] == status and out["channels"]["x"]["status"] == "ok"
    assert "SECRET" not in json.dumps(out)
    net.calls.clear()
    if status != "unknown" and out["channels"]["linkedin"]["expires_at"] or known is None:
        assert d.credentials(out, NOW + timedelta(hours=1), known)["channels"] == out["channels"] and not net.calls   # once a day


def test_introspection(net):
    net.answers = [R(data={"active": True, "scope": ",".join(d.LI_SCOPES), "expires_at": int(NOW.timestamp())}),
                   R(data={"active": False, "status": "expired"})]
    got = d.introspect("i", "s", "t")
    assert d.scope_problem(got["scopes"]) is None and datetime.fromisoformat(got["expires_at"]) == NOW
    with pytest.raises(RuntimeError, match="expired"):
        d.introspect("i", "s", "t")


def test_a_network_error_shows_no_address():
    assert d.said(d.requests.ConnectionError("https://www.linkedin.com/dms-uploads/SECRET")) == "ConnectionError"


def test_x_keys_of_another_account_are_caught(net):
    net.answers = [R(data={"data": {"id": "1"}})]
    assert d.check_x(K(), NOW)["status"] == "wrong_permissions"


# ----------------------------------------------------------------- video queue
class Own:
    """Direct, faked."""
    def __init__(self): self.posts, self.uploads, self.fail_upload, self.fail_post = [], 0, None, None
    def platform(self, ch): return self
    def upload(self, ch, clip, wait_s):
        self.uploads += 1
        if self.fail_upload:
            raise self.fail_upload
        return "m"

    def post(self, text, media):
        self.posts.append(text)
        if self.fail_post:
            raise self.fail_post
        return f"id{len(self.posts)}", f"https://x.com/i/status/{len(self.posts)}"


class W(World):
    def __init__(self, mp):
        super().__init__(mp)
        self.own, self.direct = Own(), "x"
        mp.setattr(g, "backends", lambda: {"buffer": self.buf, "postiz": self.buf, "direct": self.own})
        mp.setattr(g, "settings", lambda: g.Settings({**RAW, "GTM_VIDEO_CHANNELS": "x", "GTM_VIDEO_CLEANUP_HOURS": "0",
                                                      "REFLEX_DIRECT_CHANNELS": self.direct}))
        mp.setattr(ps, "videos", lambda r: None)

    def send(self, **kw):
        m = msg(**kw)
        import base64
        body = json.loads(base64.b64decode(m["message"]["data"]))
        if "item" in body:
            body["item"]["channels"]["x"] = body["item"]["channels"].pop("tiktok")
        m["message"]["data"] = base64.b64encode(json.dumps(body).encode()).decode()
        assert v.handle(m)

    def r(self, n=1): return self.rows[f"video:reflex:clip:{n}"][1].get("receipts", {}).get("x")


@pytest.fixture
def w(monkeypatch): return W(monkeypatch)


DUE = datetime(2026, 12, 23, 13, 0, tzinfo=g.ET)      # the next X slot after WED 10:00


def test_waits_for_its_slot_then_posts_once(w):
    w.send()
    assert w.r()["status"] == "scheduled" and w.r()["via"] == "direct" and w.r()["due"] == "2026-12-23T18:00:00.000Z"
    assert not w.own.posts and not w.buf.created
    text = w.r()["text"]
    w.now = DUE
    v.tick()
    v.tick()
    assert len(w.own.posts) == 1 and w.r()["status"] == "published" and w.r()["url"] and w.own.posts == [text]
    assert w.deleted == ["reflex/i1/clip.mp4"]


def test_withdrawn_before_its_slot_never_posts(w):
    w.send()
    w.send(event="video_withdrawn", at="2026-12-23T15:05:00Z")
    w.now = DUE
    v.tick()
    assert not w.own.posts and not w.r() and not w.buf.deleted


def test_a_refused_video_is_tried_once_more_at_the_next_slot_then_set_aside(w):
    w.send()
    w.now, w.own.fail_post = DUE, d.Rejected("no")
    v.tick()
    assert not w.r() and w.mails == ["x: posting failed, it is tried again"]
    v.tick()
    due = datetime.fromisoformat(w.r()["due"])
    assert w.r()["status"] == "scheduled" and due > w.now and len(w.own.posts) == 1
    w.now = due
    v.tick()
    w.own.fail_post = None
    for _ in range(3):
        w.now += timedelta(days=1)
        v.tick()
    assert len(w.own.posts) == 2 and w.r()["status"] == "failed"
    assert w.mails[1:] == ["x: a video failed twice and was set aside"]


def test_a_text_that_fails_for_the_later_day_does_not_stop_the_pass(w, monkeypatch):
    w.send()
    w.send(n=2, at="2026-12-23T15:00:01Z")
    w.now, w.own.fail_post = DUE, d.Rejected("no")
    v.tick()
    w.own.fail_post, worded = None, g.worded
    def bad(item, ch, news, cfg, when):
        if item["item_id"].endswith(":1") and when > w.now.astimezone(timezone.utc) + timedelta(minutes=1):
            raise ValueError("no text for that day")
        return worded(item, ch, news, cfg, when)
    monkeypatch.setattr(g, "worded", bad)
    before, again = w.r(2)["due"], "x: a failed video can't be queued again yet"
    v.tick()
    v.tick()
    assert not w.r() and w.r(2)["due"] == before        # nobody was moved for nothing
    assert w.mails.count(again) == 1
    w.now = datetime.fromisoformat(before)
    v.tick()
    assert w.r(2)["status"] == "published" and w.mails.count(again) == 2    # the next day
    monkeypatch.setattr(g, "worded", worded)
    v.tick()
    assert w.r()["status"] == "scheduled"


def test_a_video_the_platform_cannot_process_is_set_aside_and_an_ended_login_uses_up_nothing(w):
    w.send()
    w.now, w.own.fail_upload = DUE, d.Rejected("HTTP 401: login ended")
    for _ in range(12):
        v.tick()
        w.now += timedelta(hours=3)
    assert w.r()["status"] == "scheduled" and not any("set aside" in m for m in w.mails)
    w.own.fail_upload = d.Rejected("X could not process the media: bad")
    for _ in range(40):
        w.now += timedelta(minutes=30) * 5
        v.tick()
    assert w.r()["status"] == "failed" and w.mails[-1] == "x: a video failed twice and was set aside" and not w.own.posts


@pytest.mark.parametrize("err,status", [(TimeoutError("t"), "unknown"), (RuntimeError("500"), "unknown")])
def test_an_unclear_answer_is_never_sent_again(w, err, status):
    w.send()
    w.now, w.own.fail_post = DUE, err
    v.tick()
    w.own.fail_post = None
    v.tick()
    assert len(w.own.posts) == 1 and w.r()["status"] == status
    assert w.status["status/problems.json"]["items"]["reflex:clip:1"]["x"]


@pytest.mark.parametrize("where", ["fail_upload", "fail_post"])
def test_too_many_requests_or_a_failed_upload_is_tried_again(w, where):
    w.send()
    w.now = DUE
    setattr(w.own, where, d.Later("429"))
    v.tick()
    assert w.r()["status"] == "scheduled" and "keep trying" in w.status["status/problems.json"]["items"]["reflex:clip:1"]["x"]
    setattr(w.own, where, None)
    w.now += timedelta(minutes=30)
    v.tick()
    assert w.r()["status"] == "published"


def test_a_crash_while_posting_is_not_repeated(w):
    w.send()
    w.now, w.own.fail_post = DUE, KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        v.tick()
    w.own.fail_post = None
    v.tick()
    assert len(w.own.posts) == 1 and w.r()["status"] == "unknown"


def test_no_receipt_no_post(w, monkeypatch):
    w.send()
    w.now = DUE
    real = v.Store.write

    def write(self, name, data):
        if any(r.get("status") == "creating" for c in data["items"].values() for r in c.values()):
            raise RuntimeError("db")
        real(self, name, data)
    monkeypatch.setattr(v.Store, "write", write)
    v.tick()
    assert not w.own.posts


def test_a_long_outage_does_not_end_in_a_burst(w):
    for n in (1, 2, 3):
        w.send(n=n)
    w.now = DUE + timedelta(days=5)
    v.tick()
    v.tick()
    assert not w.own.posts and len({w.r(n)["due"] for n in (1, 2, 3)}) == 3
    assert all(datetime.fromisoformat(w.r(n)["at"]) > w.now for n in (1, 2, 3))


def test_switching_there_and_back_never_doubles(w):
    w.direct = ""
    w.send(n=1)
    assert len(w.buf.created) == 1 and w.r(1)["via"] == "postiz"
    w.direct = "x"
    w.send(n=2)
    assert w.r(1)["via"] == "postiz" and w.r(2)["via"] == "direct" and not w.buf.deleted   # Postiz keeps what it has
    assert w.r(1)["due"] != w.r(2)["due"]
    w.direct = ""
    v.tick()
    v.tick()
    assert w.r(2)["via"] == "postiz" and len(w.buf.created) == 2 and not w.own.posts


def test_only_x_and_linkedin_can_be_direct():
    with pytest.raises(RuntimeError):
        g.Settings({**RAW, "REFLEX_DIRECT_CHANNELS": "tiktok"})


# ----------------------------------------------------------------- image posts
class Tier:
    def __init__(self, on): self.raw = {"REFLEX_DIRECT_CHANNELS": on}


@pytest.fixture
def img(monkeypatch, tmp_path):
    from bin import reflex_poster as rp

    class P:
        made, posts, noted, err = 0, [], [], None
        keys, broken, up_err, postiz_err, tried = set(), False, None, None, 0

        def claim(self, k, meta):
            if self.broken:
                raise ConnectionError
            new = k not in self.keys
            self.keys.add(k)
            return new
        def release(self, k): self.keys.discard(k)
        def upload(self, *a, wait_s=0):
            if self.up_err and len(a) == 2:
                raise self.up_err
            return {"id": "1", "path": "p"} if len(a) == 1 else "m"
        def platform(self, ch): self.ch = ch; return self
        def post(self, text, media, alt="", reply_to=None):
            if self.err:
                raise self.err
            self.posts.append((self.ch, text, media, alt, reply_to))
            return "9", "https://u/9"
        def create_post(self, **kw):
            if self.postiz_err:
                self.tried += 1
                raise self.postiz_err
            self.posts.append(("postiz", kw["integration_ids"][0])); return [{"postId": "z"}]
    p = P()
    p.posts, p.noted, p.keys, p.mails = [], [], set(), []
    monkeypatch.setattr(g, "alert", lambda s, b: p.mails.append(s))

    def client(**kw):
        p.made += 1
        return p
    monkeypatch.setattr(rp, "PostizClient", client)
    monkeypatch.setattr(rp, "Direct", lambda: p)
    monkeypatch.setattr(rp, "channel_label", lambda t, i: i)
    monkeypatch.setattr(rp, "_write_png", lambda *a: tmp_path / "x.png")
    monkeypatch.setattr(rp.posted_log, "mark_posted", lambda **k: None)
    monkeypatch.setattr(ps, "image_post", lambda *a, **k: p.noted.append((a[2], k["state"])))
    p.run = lambda on, mode="now", parts=("body",): rp._publish(
        Tier(on), ["X", "LinkedIn"], source_id="s", png=b"png", alt="alt", parts_for=lambda lbl: list(parts), mode=mode, dedupe=p)
    return p


def test_image_posts_follow_the_switch(img):
    assert img.run("")["status"] == "posted" and [x[0] for x in img.posts] == ["postiz", "postiz"] and not img.noted
    img.posts.clear()
    img.run("x")
    assert [x[0] for x in img.posts] == ["x", "postiz"] and img.noted == [("X", "published")]
    assert img.run("x")["status"] == "duplicate" and len(img.posts) == 2
    img.posts.clear()
    img.keys.clear()
    img.made = 0
    img.run("x,linkedin", parts=("body", "link"))
    assert img.made == 0 and img.posts == [("x", "body", "m", "alt", None), ("x", "link", None, "", "9"),
                                           ("linkedin", "body\n\nlink", "m", "alt", None)]


def test_a_draft_run_never_posts_directly(img):
    img.run("x,linkedin", mode="draft")
    assert [x[0] for x in img.posts] == ["postiz", "postiz"]


def test_an_unclear_image_post_counts_as_posted(img):
    img.err = TimeoutError("t")
    assert img.run("x,linkedin")["status"] == "posted" and len(img.mails) == 2
    assert img.noted == [("X", "unknown"), ("LinkedIn", "unknown")]
    img.err = None
    assert img.run("x,linkedin")["status"] == "duplicate" and not img.posts


@pytest.mark.parametrize("err,up_err", [(d.Rejected("no"), None), (d.Later("429"), None), (None, TimeoutError("t"))])
def test_a_certain_failure_may_be_tried_again(img, err, up_err):
    img.err, img.up_err = err, up_err
    assert img.run("x,linkedin")["status"] == "error" and img.noted == [("X", "failed"), ("LinkedIn", "failed")]
    img.err = img.up_err = None
    assert img.run("x,linkedin")["status"] == "posted"


def test_a_lost_postiz_answer_beside_a_direct_channel_is_not_repeated(img):
    img.err, img.postiz_err = d.Rejected("no"), TimeoutError("t")
    assert img.run("x")["status"] == "posted" and img.run("x")["status"] == "duplicate" and img.tried == 1


def test_a_clear_no_from_postiz_and_x_may_be_tried_again(img):
    img.err, img.postiz_err = d.Rejected("no"), d.requests.HTTPError("400", response=R(400))
    assert img.run("x")["status"] == "error"
    img.err = img.postiz_err = None
    assert img.run("x")["status"] == "posted"


def test_a_crash_while_posting_an_image_is_not_repeated(img):
    img.err = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        img.run("x")
    img.err = None
    assert img.run("x")["status"] == "duplicate"


def test_no_dedupe_key_no_image_post(img):
    img.broken = True
    assert img.run("x")["status"] == "error" and not img.posts


# ------------------------------------------------------------------ posts.json
def test_posts_json(monkeypatch):
    from google.api_core.exceptions import PreconditionFailed
    files, race = {}, [1]

    class Bl:
        def __init__(self, n): self.n, self.generation = n, 4
        def download_as_bytes(self): return files[self.n].encode()

        def upload_from_string(self, s, content_type, if_generation_match=None):
            if self.n == ps.POSTS and race:
                race.pop()
                raise PreconditionFailed("race")
            files[self.n] = s

    class B:
        def get_blob(self, n): return Bl(n) if n in files else None
        def blob(self, n): return Bl(n)
    monkeypatch.setenv("GTM_VIDEO_BUCKET", "b")
    monkeypatch.setattr(v, "_bucket", lambda: B())
    monkeypatch.setattr(ps, "_now", lambda: NOW)
    ps.image_post("sig1", "signal", "X", "text", b"png", state="published", platform_id="9", url="https://x/9")
    base = {"clip": "c", "at": "2026-12-26T10:00:00.5Z", "url": "u", "post_id": "p"}
    ps.videos({"reflex:signal:1": {"x": {**base, "via": "direct", "status": "published", "text": "t"},
                                   "tiktok": {**base, "via": "buffer", "status": "scheduled"},
                                   "linkedin": {**base, "via": "postiz", "status": "published"}}})
    posts = json.loads(files[ps.POSTS])["posts"]
    assert [p["id"] for p in posts] == ["sig1:x", "reflex:signal:1:x"] and files["posts/sig1.png"]
    assert posts[0]["image"] == "gs://b/posts/sig1.png" and posts[1]["platform_id"] == "p"


def test_a_paused_direct_channel_posts_nothing_then_goes_on(w):
    w.send()
    w.pause("x")
    w.now = DUE
    v.tick()
    v.tick()
    assert not w.own.posts and not w.r() and not w.mails
    w.pause()
    v.tick()
    w.now = datetime.fromisoformat(w.r()["due"])
    v.tick()
    assert len(w.own.posts) == 1 and w.r()["status"] == "published"


def test_a_direct_channel_paused_during_the_upload_posts_nothing(w, monkeypatch):
    w.send()
    w.now, upload = DUE, w.own.upload

    def slow(*a):
        w.pause("x")
        return upload(*a)
    monkeypatch.setattr(w.own, "upload", slow)
    v.tick()
    assert w.own.uploads == 1 and not w.own.posts and not w.r() and not w.mails
