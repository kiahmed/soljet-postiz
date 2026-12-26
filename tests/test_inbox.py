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
from src.lib import cloud_keys  # noqa: E402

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
        self.tweets, self.xq = [], []
        mp.setattr(b, "_get_mentions", self.mentions)
        self.li, self.lq = [], []
        mp.setattr(b, "_get_activity", self.activity)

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

    def activity(self, q):
        self.lq.append(q)
        if "li" in self.down:
            raise RuntimeError("LinkedIn answered HTTP 500")
        return {"elements": self.li}

    def mentions(self, q):
        self.xq.append(dict(q))
        if "x" in self.down:
            raise RuntimeError("X answered HTTP 429")
        i = int(q.get("pagination_token", 0))
        more = {"next_token": str(i + 1)} if i + 1 < len(self.tweets) else {}
        return {"data": self.tweets[i], "meta": more, "includes": {"users": [
            {"id": "7", "name": "Sam", "username": "sam"}]}} if self.tweets else {"meta": {"result_count": 0}}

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
    assert st == {"tiktok": "ok", "instagram_reels": "ok", "youtube_shorts": "ok", "x": "ok", "linkedin": "error"}
    assert "read comments" in w.file["channels"]["linkedin"]["reason"]


def tweet(i, parent=None, top=None, to=b.X_USER, by="7", text="a &amp; b"):
    return {"id": str(i), "author_id": by, "created_at": "2026-12-26T14:00:00.000Z", "text": text,
            "conversation_id": str(top or i), **({"in_reply_to_user_id": to, "referenced_tweets": [
                {"type": "replied_to", "id": str(parent)}]} if parent else {})}


def test_x_comments_replies_and_mentions(w):
    w.files["status/receipts.json"]["items"]["reflex:2"] = {"x": {"post_id": "pz", "url": "https://twitter.com/r/status/50"}}
    w.tweets = [[tweet(1, 50, 50), tweet(2, 1, 50, to="7"), tweet(3)], [tweet(4, 60, 60, by=b.X_USER), tweet(5, 9, 8)]]
    b.handle(msg(channels=["x"]))
    i = {i["id"]: i for i in w.file["items"]}
    assert not w.sent and len(w.xq) == 2 and w.xq[0]["start_time"] == "2026-09-27T15:00:00Z"
    assert [i[f"x:{n}"]["kind"] for n in range(1, 6)] == ["comment", "reply", "mention", "comment", "reply"]
    assert (i["x:1"]["text"], i["x:1"]["author_handle"], i["x:1"]["our_post_url"]) == ("a & b", "sam", "https://twitter.com/r/status/50")
    assert i["x:2"]["parent_id"] == "x:1" and i["x:2"]["our_post_id"] == "50" and i["x:3"]["our_post_id"] is None
    assert i["x:4"]["is_own"] and i["x:4"]["our_post_url"] == "https://x.com/i/status/60" and i["x:5"]["our_post_url"] is None


def test_x_down_or_flooded(w):
    w.tweets = [[tweet(n)] for n in range(b.X_PAGES + 1)]
    b.handle(msg())
    assert w.file["channels"]["x"]["truncated"] and len(w.xq) == b.X_PAGES
    w.down.add("x")
    w.now += timedelta(hours=1)
    b.handle(msg("req-00002"))
    assert w.file["channels"]["x"]["reason"] == "X answered HTTP 429" and w.file["channels"]["tiktok"]["status"] == "ok"
    assert sum(i["channel"] == "x" for i in w.file["items"]) == b.X_PAGES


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
    assert {m for m in mods if m.split(".")[0] in ("bin", "src", "requests")} == {"src.lib.cloud_keys"}
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") in ("open", "urlopen", "Request")]
    doors = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ("_send", "_get_mentions", "_get_activity")]
    assert len(calls) == 6 and all(sum(d.lineno <= c.lineno <= d.end_lineno for d in doors) == 1 for c in calls)
    senders = [n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call)
               and getattr(n.func, "id", "") in ("_send", "_get_mentions", "_get_activity")]
    assert sorted(senders) == ["_get_activity", "_get_mentions", "_send"]
    keys = Path(cloud_keys.__file__).read_text(encoding="utf-8")
    assert "api.x.com" not in keys and "linkedin.com" not in keys and "request(" not in keys and ".post(" not in keys


def test_x_only_gets_a_read_of_our_mentions(monkeypatch):
    seen = []

    class K:
        def value(self, n): return "k"

    class A:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, *a): return b"{}"
    monkeypatch.setattr(b, "Keys", K)
    monkeypatch.setattr(b._OPENER, "open", lambda r, timeout: seen.append(r) or A())
    b._get_mentions({"max_results": "5", "expansions": "author_id"})
    r = seen[0]
    assert r.get_method() == "GET" and r.data is None and r.full_url.startswith(b.X_MENTIONS + "?")


def test_a_redirect_never_takes_the_key_along():
    import http.server
    import threading
    hits = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.end_headers()
        def log_message(self, *a): pass
    s = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        with pytest.raises(b.urllib.error.HTTPError):
            b._OPENER.open(f"http://127.0.0.1:{s.server_port}/a", timeout=5)
    finally:
        s.shutdown()
    assert hits == ["/a"]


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


def test_linkedin_says_what_happened_and_where(w):
    ms = int(NOW.timestamp() * 1000)
    w.li = [{"action": "SHARE", "lastModifiedAt": ms - 7_200_000, "sourcePost": "urn:li:activity:5"},
            {"action": "COMMENT", "lastModifiedAt": ms - 3_600_000, "sourcePost": "urn:li:activity:6", "notificationId": 1},
            {"action": "COMMENT", "lastModifiedAt": ms - 9_000_000, "sourcePost": "javascript:x"}]
    b.handle(msg())
    li = w.file["channels"]["linkedin"]
    assert li["status"] == "error" and "read comments" in li["reason"]
    a = li["activity"]
    assert (a["count"], a["latest_at"], a["by_type"], a["truncated"]) == (3, "2026-12-26T14:00:00Z", {"comment": 2, "share": 1}, False)
    assert [e["post_url"] for e in a["events"]] == ["https://www.linkedin.com/feed/update/urn:li:activity:6/",
                                                    "https://www.linkedin.com/feed/update/urn:li:activity:5/", None]
    assert "List(COMMENT,SHARE,SHARE_MENTION)" in w.lq[0] and "organization%3A146668203&" in w.lq[0]


def test_linkedin_nothing_new_is_not_could_not_check(w):
    b.handle(msg())
    a = w.file["channels"]["linkedin"]["activity"]
    assert a["count"] == 0 and a["latest_at"] is None
    w.now += timedelta(minutes=10)
    w.down.add("li")
    b.handle(msg("req-00002"))
    assert "activity" not in w.file["channels"]["linkedin"] and w.file["channels"]["x"]["status"] == "ok"


def test_linkedin_only_gets_a_read_of_our_activity(monkeypatch):
    seen = []

    class A:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def read(self, *a): return b'{"elements": []}'
    monkeypatch.setattr(b, "Keys", lambda: type("K", (), {"value": lambda self, n: "k"})())
    monkeypatch.setattr(b._OPENER, "open", lambda req, timeout: seen.append(req) or A())
    b.linkedin_activity(NOW)
    assert seen[0].get_method() == "GET" and seen[0].data is None
    assert seen[0].full_url.startswith("https://api.linkedin.com/rest/organizationalEntityNotifications?q=criteria&")
