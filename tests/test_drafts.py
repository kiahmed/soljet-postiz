"""Caption drafts for GTM's board, written in the cloud: same text as the post, right list, never a post."""
import base64
import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bin import drafts as d, gtm_buffer_poster as g, video_cloud as v  # noqa: E402
from tests.test_gtm_buffer_poster import FACTS, RAW, WED  # noqa: E402

AT = "2026-12-23T15:00:0{}Z"
LINE = {"line": "House passes the chip bill", "tags": ["#Chips", "#House"]}


def one(n=1, day="2026-12-23", headline="House passes the chip bill.", **kw):
    facts = {**FACTS, "day": day, "headline": headline, "script": "You're at lunch."}
    return {"item_id": f"reflex:signal:m{n}", "day": day, "facts": facts,
            "channels": {"tiktok": {"text": "gtm", "issues": []}, "x": {"text": "gtm x", "issues": []}}, **kw}


def msg(*items, at=1, **kw):
    body = {"schema": "gtm.drafts/v1", "at": AT.format(at), "items": list(items), **kw}
    return {"message": {"attributes": {"product": "reflex", "event": "drafts"},
                        "data": base64.b64encode(json.dumps(body).encode()).decode()}}


class W:
    def __init__(self, mp):
        self.files, self.gen, self.asked, self.answer, self.now, self.on_ask = {}, {}, [], LINE, WED, None
        mp.setenv("GTM_VIDEO_BUCKET", "b")
        mp.setattr(v, "_bucket", lambda: self)
        mp.setattr(g, "STORE", None)
        mp.setattr(g, "_now", lambda: self.now.astimezone(g.timezone.utc))
        mp.setattr(g, "settings", lambda: g.Settings({**RAW, "GTM_VIDEO_CHANNELS": "tiktok,x", "REFLEX_AI_TEXT": "true"}))
        mp.setattr(d.news_text, "describe", self.describe)

    def describe(self, head, budget_s):
        self.asked.append(head)
        if self.on_ask:
            self.on_ask, f = None, self.on_ask
            f()
        return self.answer

    def get_blob(self, name): return self.blob(name) if name in self.files else None

    def blob(self, name):
        w = self

        class B:
            generation = w.gen.get(name, 0)
            def download_as_bytes(self): return w.files[name].encode()

            def upload_from_string(self, s, content_type, if_generation_match=None):
                assert if_generation_match in (None, w.gen.get(name, 0)), "raced"
                w.files[name], w.gen[name] = s, w.gen.get(name, 0) + 1
        return B()

    @property
    def items(self): return json.loads(self.files[d.DRAFTS])["items"]


@pytest.fixture
def w(monkeypatch): return W(monkeypatch)


def test_the_draft_is_what_would_be_posted(w):
    assert d.is_request(msg()) and d.handle(msg(one()))
    text = w.items["reflex:signal:m1"]["channels"]["tiktok"]["text"]
    approved = {**one(), "ai_generated": False, "headline": "House passes the chip bill.", "draft": True}
    assert text == g.worded(approved, "tiktok", LINE, g.settings(), g._now())["channels"]["tiktok"]["text"]
    assert "#Chips" in text and "gtm" not in text and "lunch" not in text
    assert json.loads(w.files[d.DRAFTS])["request_at"].startswith("2026-12-23T15:00:01")


def test_the_list_is_followed_and_each_headline_asked_once(w):
    d.handle(msg(one(1), one(2)))
    first = w.items
    w.now += timedelta(minutes=5)
    d.handle(msg(one(2), one(3), at=2))
    assert set(w.items) == {"reflex:signal:m2", "reflex:signal:m3"} and len(w.asked) == 1
    assert w.items["reflex:signal:m2"] == first["reflex:signal:m2"]     # unchanged text keeps its time
    d.handle(msg(one(1), at=1))                                         # late: an older list
    assert set(w.items) == {"reflex:signal:m2", "reflex:signal:m3"}
    d.handle(msg(at=3))
    assert w.items == {}


def test_a_new_list_during_the_work_wins(w):
    newer = d.parse(msg(one(2, headline="Other news."), at=2))
    w.on_ask = lambda: d._put(d.REQUEST, newer)
    d.handle(msg(one(1), one(3), at=1))
    assert set(w.items) == {"reflex:signal:m2"}


def test_no_answer_gives_the_fixed_wording_and_is_asked_again_after_an_hour(w):
    w.answer = None
    d.handle(msg(one()))
    before = w.items["reflex:signal:m1"]["channels"]["tiktok"]["text"]
    d.tick(300)
    assert before and len(w.asked) == 1
    w.answer, w.now = LINE, w.now + timedelta(hours=2)
    d.tick(300)
    assert len(w.asked) == 2 and "#Chips" in w.items["reflex:signal:m1"]["channels"]["tiktok"]["text"]


def test_a_day_later_the_draft_says_past(w):
    d.handle(msg(one()))
    assert "Past Reflex" not in w.items["reflex:signal:m1"]["channels"]["tiktok"]["text"]
    w.now += timedelta(days=1)
    d.tick(300)
    assert "Past Reflex" in w.items["reflex:signal:m1"]["channels"]["tiktok"]["text"]


def test_a_text_that_cannot_be_used_says_why(w):
    bad = one(1)
    bad["facts"] = {"headline": "no figures", "day": "2026-12-23"}
    d.handle(msg(bad, one(2)))
    assert set(w.items["reflex:signal:m1"]["errors"]) == {"tiktok", "x"} and w.items["reflex:signal:m2"]["channels"]["x"]


@pytest.mark.parametrize("raw", [msg(schema="x"), msg(items="no"), msg({"item_id": "../x", "channels": {}}), msg(at="?"),
                                 msg(*[one(n) for n in range(101)]), {"message": {"attributes": {}, "data": "!"}}])
def test_a_bad_message_is_dropped(w, raw):
    assert d.handle(raw) is True and not w.files


def test_an_outage_asks_for_redelivery(w, monkeypatch):
    monkeypatch.setattr(d, "_put", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("503")))
    assert d.handle(msg(one())) is False


def test_the_approved_video_reuses_the_draft_line(w, monkeypatch):
    d.handle(msg(one()))
    monkeypatch.setattr(v, "_sql", lambda *a, **k: [])
    assert v.Store().read("news_text.json", {}) == {"House passes the chip bill.": LINE}


def test_route_never_posts(w, monkeypatch):
    from bin import reflex_poster as rp
    for name in ("process_event",):
        monkeypatch.setattr(rp, name, lambda *a, **k: pytest.fail("posted"))
    monkeypatch.setattr(g, "backends", lambda: pytest.fail("posted"))
    c = rp.build_app(None, None, mode="now", dry_run=False).test_client()
    assert c.post("/", json=msg(one())).status_code == 204 and w.items


def test_a_draft_names_the_version_it_was_written_from(w):
    d.handle(msg(one(1, rev="a"), one(2, rev="a")))
    first, seen = w.items, []
    w.now += timedelta(minutes=5)
    def ask():
        seen.append(w.items)
        w.answer = {"line": "Other news today", "tags": ["#Fed", "#Economy"]}
    w.on_ask = ask
    d.handle(msg(one(2, rev="b"), one(1, rev="b", headline="Other news."), at=2))
    assert seen[0]["reflex:signal:m1"] == first["reflex:signal:m1"]         # not its turn yet: the old text, the old rev
    now = w.items
    assert {i: x["rev"] for i, x in now.items()} == {"reflex:signal:m1": "b", "reflex:signal:m2": "b"}
    assert now["reflex:signal:m2"]["at"] == first["reflex:signal:m2"]["at"] and now["reflex:signal:m1"]["at"] != first["reflex:signal:m1"]["at"]


def test_a_list_during_a_model_call_never_waits(w):
    """In real threads: the second message is answered while the first still waits for the model."""
    import threading
    asking, go = threading.Event(), threading.Event()

    def slow():
        asking.set()
        assert go.wait(10)
    w.on_ask = slow
    first = threading.Thread(target=d.handle, args=(msg(one(1), at=1),))
    first.start()
    assert asking.wait(10)
    second = threading.Thread(target=d.handle, args=(msg(one(2, headline="Other news."), at=2),))
    second.start()
    second.join(5)
    free = not second.is_alive()
    go.set()
    first.join(10)
    second.join(10)
    assert free and not first.is_alive() and set(w.items) == {"reflex:signal:m2"}


def test_a_list_saved_just_before_a_busy_answer_is_not_lost(w, monkeypatch):
    """It arrives after the running write's last look and before it lets go."""
    real, late = d._write, [msg(one(2), at=2)]

    def write(end):
        out = real(end)
        if late:
            assert d.handle(late.pop())
        return out
    monkeypatch.setattr(d, "_write", write)
    d.handle(msg(one(1), at=1))
    assert set(w.items) == {"reflex:signal:m2"}
