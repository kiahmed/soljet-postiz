"""Comments for GTM's Inbox tab: merged, never silent about a gap, and never able to post."""
import ast
import base64
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bin import inbox as b  # noqa: E402

NOW = datetime(2026, 12, 26, 15, 0, tzinfo=timezone.utc)


def msg(rid="req-00001", **body):
    data = {"schema": "gtm.inbox_fetch/v1", "request_id": rid, **body}
    return {"message": {"attributes": {"product": "reflex", "event": "inbox_fetch", "request_id": rid},
                        "data": base64.b64encode(json.dumps(data).encode()).decode()}}


def comment(i, text="hi", at="2026-12-26T14:00:00.000Z", **kw):
    return {"id": f"c{i}", "isOwnEngagement": False, "publicUrl": "", "parentId": None, "publishedAt": at, "createdAt": at,
            "text": text, "author": {"name": None, "username": "sam"}, "postId": "p1", "isDeleted": False, **kw}


class World:
    def __init__(self, mp):
        self.now, self.files, self.gen, self.sent, self.down = NOW, {}, 7, [], set()
        self.comments = {"tt": [comment(1)], "ig": [], "yt": []}
        self.files["status/receipts.json"] = {"items": {"reflex:1": {"tiktok": {"post_id": "p1", "url": "https://t/1"}}}}
        mp.setattr(b, "_now", lambda: self.now)
        mp.setattr(b, "_bucket", lambda: self)
        mp.setattr(b, "_send", self.send)

    def send(self, body):
        q = json.loads(body)
        self.sent.append(q)
        if "organizations{" in q["query"]:
            return {"data": {"account": {"organizations": [{"id": "o"}]}}}
        if "engagementInbox" not in q["query"]:
            chans = [("tt", "reflex_news_trades", "tiktok"), ("ig", "r", "instagram"), ("yt", "r", "youtube")]
            return {"data": {"channels": [{"id": i, "name": n, "service": s, "isDisconnected": False}
                                          for i, n, s in chans]}}
        ch = q["variables"]["i"]["channelIds"][0]
        if ch in self.down:
            return {"errors": [{"message": "boom"}]}
        start = int(q["variables"]["after"] or 0)
        part = self.comments[ch][start:start + q["variables"]["n"]]
        end = start + len(part)
        return {"data": {"engagementInboxByChannelIds": {"edges": [{"node": c} for c in part], "pageInfo": {
            "hasNextPage": end < len(self.comments[ch]), "endCursor": str(end)}}}}

    def get_blob(self, name): return self.blob(name) if name in self.files else None

    def blob(self, name):
        w = self

        class Blob:
            generation = w.gen
            def download_as_bytes(self): return json.dumps(w.files[name]).encode()

            def upload_from_string(self, s, content_type, if_generation_match):
                assert name == b.FILE and if_generation_match == (w.gen if name in w.files else 0)
                w.files[name] = json.loads(s)
        return Blob()

    @property
    def file(self): return self.files.get(b.FILE)


@pytest.fixture
def w(monkeypatch): return World(monkeypatch)


def test_first_fetch(w):
    assert b.is_fetch(msg()) and b.handle(msg())
    i = w.file["items"][0]
    assert w.file["request_id"] == "req-00001" and i["id"] == "tiktok:c1" and i["our_post_url"] == "https://t/1"
    assert (i["url"], i["author_handle"], i["kind"], i["edited_at"]) == (None, "sam", "comment", None)
    st = {c: v["status"] for c, v in w.file["channels"].items()}
    assert st == {"tiktok": "ok", "instagram_reels": "ok", "youtube_shorts": "ok", "x": "error", "linkedin": "error"}
    assert w.file["channels"]["x"]["reason"] == "not set up yet"


def test_only_new_ones_are_asked_for_and_merged(w):
    b.handle(msg())
    first = w.file["items"][0]["first_seen_at"]
    w.now += timedelta(days=1)
    w.comments["tt"] = [comment(1, "edited"), comment(2, parentId="c1", isDeleted=True)]
    b.handle(msg("req-00002"))
    asked = [q["variables"]["i"]["filters"]["publishedAt"]["from"] for q in w.sent if q["variables"].get("i")]
    assert asked[0] == "2026-09-27T15:00:00Z" and asked[-1] == "2026-12-23T15:00:00Z"
    by = {i["id"]: i for i in w.file["items"]}
    assert by["tiktok:c1"]["first_seen_at"] == first and by["tiktok:c1"]["edited_at"] == "2026-12-27T15:00:00Z"
    assert by["tiktok:c2"]["parent_id"] == "tiktok:c1" and by["tiktok:c2"]["is_deleted"] and len(by) == 2


def test_an_early_press_keeps_the_real_times_and_a_repeat_does_nothing(w):
    b.handle(msg())
    before, calls = json.loads(json.dumps(w.file)), len(w.sent)
    w.now += timedelta(seconds=60)
    b.handle(msg("req-00002"))
    assert w.file == {**before, "request_id": "req-00002"} and len(w.sent) == calls
    w.now += timedelta(hours=1)
    b.handle(msg("req-00002"))
    assert len(w.sent) == calls


def test_a_failed_channel_keeps_its_items_and_catches_up_later(w):
    b.handle(msg())
    w.down.add("tt")
    w.now += timedelta(days=10)
    b.handle(msg("req-00002"))
    c = w.file["channels"]["tiktok"]
    assert (c["status"], c["reason"], c["fetched_at"]) == ("error", "Buffer: boom", "2026-12-26T15:00:00Z")
    assert len(w.file["items"]) == 1 and w.file["channels"]["youtube_shorts"]["status"] == "ok"
    w.down.clear()
    w.now += timedelta(days=1)
    b.handle(msg("req-00003", channels=["tiktok"]))
    assert w.sent[-1]["variables"]["i"]["filters"]["publishedAt"]["from"] == "2026-12-23T15:00:00Z"


def test_too_many_is_said_and_old_ones_leave(w):
    w.comments["tt"] = [comment(i) for i in range(b.PAGE * b.PAGES + 1)]
    b.handle(msg())
    assert w.file["channels"]["tiktok"]["truncated"] and len(w.file["items"]) == b.PAGE * b.PAGES
    w.comments["tt"] = []
    w.now += timedelta(days=91)
    b.handle(msg("req-00002"))
    assert w.file["items"] == [] and not w.file["channels"]["tiktok"]["truncated"]


@pytest.mark.parametrize("raw", [msg("short"), msg(channels=["reddit"]), msg(since="yesterday"), msg(schema="x"),
                                 msg(since="2026-12-20T00:00:00"), {"message": {"attributes": {}, "data": "!"}}])
def test_a_bad_message_is_dropped(w, raw):
    assert b.handle(raw) is True and not w.sent and not w.file


def test_a_write_that_lost_the_race_is_sent_again(w, monkeypatch):
    monkeypatch.setattr(b, "_save", lambda *a: (_ for _ in ()).throw(RuntimeError("412")))
    assert b.handle(msg()) is False


def test_it_can_never_post(w):
    """Only fixed read queries leave this module, through one door, and it knows no posting code."""
    for q in b.READS.values():
        assert q.startswith("query") and "mutation" not in q.lower()
    with pytest.raises(KeyError):
        b._buffer("mutation{createPost}")
    b.handle(msg())
    assert w.sent and {q["query"] for q in w.sent} <= set(b.READS.values())
    tree = ast.parse(Path(b.__file__).read_text(encoding="utf-8"))
    mods = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names} \
        | {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert not {m for m in mods if m.split(".")[0] in ("bin", "src", "requests")}
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") in ("urlopen", "Request")]
    door = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_send")
    assert len(calls) == 2 and all(door.lineno <= c.lineno <= door.end_lineno for c in calls)
    senders = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "_send"]
    assert len(senders) == 1


def test_route(w, monkeypatch):
    from bin import reflex_poster as rp
    monkeypatch.setenv("GTM_VIDEO_BUCKET", "b")
    monkeypatch.setattr(rp, "process_event", lambda *a, **k: pytest.fail("treated as a post"))
    c = rp.build_app(None, None, mode="now", dry_run=False).test_client()
    assert c.post("/", json=msg()).status_code == 204 and w.file["items"]


def test_strangers_input_is_harmless_and_a_deleted_comment_loses_its_words(w):
    w.comments["tt"] = [comment(1), comment(2, author=None, publicUrl="javascript:alert(1)"),
                        comment(3, publicUrl="https://t/3")]
    b.handle(msg())
    assert [i["url"] for i in w.file["items"]] == ["https://t/3", None, None]
    w.comments["tt"] = [comment(1, isDeleted=True)]
    w.now += timedelta(hours=1)
    b.handle(msg("req-00002"))
    i = next(i for i in w.file["items"] if i["id"] == "tiktok:c1")
    assert (i["is_deleted"], i["text"], i["author_handle"], i["edited_at"]) == (True, "", None, None)
