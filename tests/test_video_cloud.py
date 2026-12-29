"""Approved videos on Cloud Run: messages, order, locking, receipts. Database, bucket, Buffer are faked."""
import base64
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bin import gtm_buffer_poster as g, video_cloud as v  # noqa: E402
from tests.test_gtm_buffer_poster import RAW, SAT_5PM, WED, Fake  # noqa: E402

URI = "gs://b/reflex/i1/clip.mp4"


def msg(n=1, event="video_approved", at="2026-12-23T15:00:00.000001Z", clip=URI, text="hello", **data):
    item = {"item_id": f"reflex:clip:{n}", "bucket": "proof", "approved_at": at, "ai_generated": False,
            "media": {"clip": clip}, "channels": {"tiktok": {"text": text, "issues": []}}}
    body = {"schema": "gtm.video/v1", "at": at, **({"item": item} if event == "video_approved" else {}), **data}
    return {"message": {"attributes": {"product": "reflex", "event": event, "item_id": f"reflex:clip:{n}"},
                        "data": base64.b64encode(json.dumps(body).encode()).decode()}}


class Blob:
    def __init__(self, w, name): self.w, self.name, self.size, self.generation = w, name, 5, w.gen if name == v.PAUSED else 1
    def download_to_filename(self, p): Path(p).write_bytes(b"x")
    def delete(self): self.w.deleted.append(self.name)
    def download_as_bytes(self): return self.w.control
    def upload_from_string(self, s, content_type): self.w.status[self.name] = json.loads(s)


class World:
    """The few SQL statements video_cloud uses, on a dict."""
    def __init__(self, mp):
        self.rows, self.marks, self.deleted, self.status, self.mails = {}, set(), [], {}, []
        self.control, self.gen = None, 1
        self.locked, self.missing, self.buf, self.now, self.down = False, False, Fake(), WED, False
        mp.setenv("GTM_VIDEO_BUCKET", "b")
        mp.setattr(v, "_sql", self.sql)
        mp.setattr(v, "_db", lambda: self)
        mp.setattr(v, "_bucket", lambda: self)
        mp.setattr(g, "STORE", None)
        mp.setattr(g, "alert", lambda s, b: self.mails.append(s))
        mp.setattr(g, "_now", lambda: self.now.astimezone(g.timezone.utc))
        mp.setattr(g, "backends", lambda: {"buffer": self.buf, "postiz": self.buf})
        mp.setattr(g, "settings", lambda: g.Settings({**RAW, "GTM_VIDEO_CLEANUP_HOURS": "0"}))
    # bucket
    def blob(self, name, generation=None): return Blob(self, name)
    def get_blob(self, name):
        if name == v.PAUSED:
            return Blob(self, name) if self.control is not None else None
        return None if self.missing else Blob(self, name)

    def pause(self, *chans):
        self.gen += 1
        self.control = json.dumps({"schema": "gtm.channels/v1", "at": "t", "paused": list(chans)}).encode()
    # connection holding the lock
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def cursor(self): return self
    def close(self): pass
    def execute(self, sql, args=()): assert "advisory" in sql
    def fetchone(self): return (not self.locked,)

    def sql(self, sql, args=(), fetch=False):
        if self.down:
            raise ConnectionError("db down")
        if "markers" in sql:
            if fetch:
                return [(1,)] if args[0] in self.marks else []
            return self.marks.add(args[0])
        if sql.startswith("insert"):
            key, state, meta = args[0], args[1], json.loads(args[2])
            old = self.rows.get(key)
            if old and not old[1]["at"] < meta["at"]:
                return 0
            self.rows[key] = (state, {**(old[1] if old else {}), **meta})
            return 1
        if "max(meta" in sql:
            return [(max((m["seen_at"] for _, m in self.rows.values()), default=None),)]
        if "'approved'" in sql:
            return [(json.loads(json.dumps(m["item"])),) for s, m in self.rows.values() if s == "approved"]
        if sql.startswith("select substr"):
            return [(k[6:], json.loads(json.dumps(m))) for k, (_, m) in self.rows.items()]
        assert "'receipts'" in sql, sql
        if args[1] not in self.rows or self.rows[args[1]][1].get("receipts", {}) != json.loads(args[2]):
            return 0
        self.rows[args[1]][1]["receipts"] = json.loads(args[0])
        return 1

    def receipt(self, n=1): return self.rows[f"video:reflex:clip:{n}"][1].get("receipts", {}).get("tiktok")


@pytest.fixture
def w(monkeypatch): return World(monkeypatch)


def test_approval_schedules_and_redelivery_does_not_repeat_it(w):
    assert v.is_video(msg()) and v.handle(msg()) and v.handle(msg())
    assert [c["dueAt"] for c in w.buf.created] == [SAT_5PM]
    assert w.receipt()["status"] == "scheduled"
    assert w.status["status/receipts.json"]["items"]["reflex:clip:1"]["tiktok"]["status"] == "scheduled"


def test_batch_gets_one_slot_each(w):
    for n in (1, 2, 3):
        v.handle(msg(n))
    assert len({c["dueAt"] for c in w.buf.created}) == 3


def test_withdrawn_deletes_and_an_older_approval_stays_ignored(w):
    v.handle(msg())
    v.handle(msg(event="video_withdrawn", at="2026-12-23T15:05:00Z"))
    assert w.buf.deleted == ["p1"] and not w.receipt()
    v.handle(msg(at="2026-12-23T15:04:00Z"))
    assert len(w.buf.created) == 1
    v.handle(msg(at="2026-12-23T15:06:00Z"))
    assert len(w.buf.created) == 2


def test_changed_text_replaces_the_queued_post(w):
    v.handle(msg())
    v.handle(msg(at="2026-12-23T15:05:00Z", text="new"))
    assert w.buf.deleted == ["p1"] and [c["text"].split("\n")[0] for c in w.buf.created] == ["hello", "new"]


def test_message_during_a_pass_is_saved_and_left_to_it(w):
    w.locked = True
    assert v.handle(msg()) and not w.buf.created
    w.locked = False
    v.tick()
    assert len(w.buf.created) == 1


def test_running_pass_looks_again_for_what_arrived_meanwhile(w):
    late = []
    def upload():
        if not late:
            late.append(1)
            v.save(msg(2))
    w.buf.on_upload = upload
    v.handle(msg(1))
    assert len(w.buf.created) == 2


@pytest.mark.parametrize("clip", ["gs://other/reflex/i1/clip.mp4", "gs://b/status/receipts.json", "/etc/passwd",
                                  "gs://b/reflex/../x/clip.mp4", "gs://b/reflex/a/b/clip.mp4"])
def test_only_clips_in_our_bucket(w, clip):
    assert v.handle(msg(clip=clip)) and not w.rows and w.mails == ["unreadable video message"]
    assert w.status["status/unreadable.json"]["item_id"] == "reflex:clip:1"


def test_bad_message_is_mailed_not_retried(w):
    assert v.handle(msg(schema="x")) and v.handle({"message": {"attributes": {"event": "video_approved"}}})
    assert len(w.mails) == 2


def test_database_down_asks_for_redelivery(w):
    w.down = True
    assert v.handle(msg()) is False and not w.buf.created


def test_no_receipt_saved_means_nothing_is_created(w, monkeypatch):
    real = w.sql
    def sql(q, args=(), fetch=False):
        if "'receipts'" in q:
            raise ConnectionError("gone")
        return real(q, args, fetch)
    monkeypatch.setattr(v, "_sql", sql)
    v.handle(msg())
    assert not w.buf.created


def test_two_servers_at_once_create_it_only_once(w):
    """The lock connection dropped: another server queues the video while this one uploads it."""
    theirs = {"tiktok": {"status": "scheduled", "post_id": "theirs"}}
    w.buf.on_upload = lambda: w.rows["video:reflex:clip:1"][1].update(receipts=theirs)
    v.handle(msg())
    assert not w.buf.created and w.receipt() == theirs["tiktok"]


def test_passes_never_overlap_in_one_server(w):
    results = []
    w.buf.on_upload = lambda: results.append(v.run())
    v.handle(msg())
    assert results == ["busy"] and len(w.buf.created) == 1
    assert v.run() == "done"                    # and the guard is let go


def test_a_stale_pass_cannot_overwrite_receipts(w):
    v.save(msg())
    a, b = v.Store(), v.Store()
    ra, rb = a.read("receipts.json", {"items": {}}), b.read("receipts.json", {"items": {}})
    ra["items"]["reflex:clip:1"] = {"tiktok": {"status": "creating"}}
    a.write("receipts.json", ra)
    rb["items"]["reflex:clip:1"] = {"tiktok": {"status": "creating"}}
    with pytest.raises(RuntimeError):
        b.write("receipts.json", rb)


def test_one_clip_on_disk_at_a_time(w):
    s = v.Store()
    item = lambda n: {"media": {"clip": f"gs://b/reflex/i{n}/clip.mp4", "generation": 1}}  # noqa: E731
    p1 = s.clip_file(item(1))
    assert p1.exists() and s.clip_file(item(1)) == p1
    p2 = s.clip_file(item(2))
    assert p2.exists() and not p1.exists()
    s.close()
    assert not p2.exists()


def test_missing_clip_is_mailed_once(w):
    w.missing = True
    v.handle(msg())
    v.tick()
    assert not w.buf.created and len(w.mails) == len(set(w.mails))


def test_clip_is_deleted_once_posted(w):
    v.handle(msg())
    assert not w.deleted
    w.buf.state.update(status="sent", externalLink="https://t/1", sentAt="2026-12-26T22:00:05+00:00")
    w.now = datetime(2026, 12, 26, 17, 2, tzinfo=g.ET)
    v.tick()
    assert w.deleted == ["reflex/i1/clip.mp4"] and w.receipt()["url"] == "https://t/1"
    v.tick()
    assert len(w.deleted) == 1 and len(w.buf.created) == 1


def test_routes(w, monkeypatch):
    pytest.importorskip("flask")
    from bin import reflex_poster as rp
    c = rp.build_app(None, None, mode="now", dry_run=False).test_client()
    assert c.post("/", json=msg()).status_code == 204 and len(w.buf.created) == 1
    w.down = True
    assert c.post("/", json=msg(2)).status_code == 503
    monkeypatch.delenv("GTM_VIDEO_BUCKET")
    assert c.post("/", json=msg(2)).status_code == 204


def test_a_stuck_video_shows_in_the_bucket(w):
    w.missing = True
    v.handle(msg())
    assert w.status["status/problems.json"]["items"] == {"reflex:clip:1": {"tiktok": "clip missing"}}
    w.missing = False
    v.handle(msg(at="2026-12-23T15:05:00Z"))
    assert w.status["status/problems.json"]["items"] == {}


def test_switch_from_the_laptop_keeps_what_is_queued(w):
    from ops.reflex.import_receipts import rows
    r = {"via": "buffer", "clip": "/app/outbox/reflex/i1/clip.mp4", "status": "scheduled", "post_id": "laptop", "url": None,
         "at": "2026-12-23T18:00:00+00:00", "due": "2026-12-23T18:00:00.000Z", "fingerprint": "other"}
    old = "2026-12-23T14:00:00.000000+00:00"
    for item_id, new in rows({"items": {"reflex:clip:1": {"tiktok": r}}}, "b"):
        w.rows["video:" + item_id] = ("imported", {"at": old, "seen_at": old, "receipts": new})
    v.tick()                                                   # before GTM's cloud-sync: untouched
    assert not w.buf.deleted and not w.buf.created
    v.handle(msg())                                            # the sync: adopted, not sent again
    assert not w.buf.deleted and not w.buf.created
    got = w.receipt()
    assert got["post_id"] == "laptop" and "imported" not in got and got["clip"] == URI
    v.handle(msg(event="video_withdrawn", at="2026-12-23T15:05:00Z"))
    assert w.buf.deleted == ["laptop"]                         # and undoing it works as usual


def test_held_channels_are_released_by_undo_and_approve_without_posting_the_others_again(w, monkeypatch):
    monkeypatch.setattr(g, "settings", lambda: g.Settings({**RAW, "GTM_VIDEO_CHANNELS": "tiktok,x"}))

    def send(at, held=False, event="video_approved"):
        m = msg(at=at, event=event)
        if event == "video_approved":
            body = json.loads(base64.b64decode(m["message"]["data"]))
            ch = body["item"]["channels"]
            ch["x"] = {"text": "x text", "issues": []}
            if held:
                del ch["tiktok"]
                body["item"]["held"] = {"tiktok": "On hold"}
            m["message"]["data"] = base64.b64encode(json.dumps(body).encode()).decode()
        assert v.handle(m)
    send("2026-12-23T15:00:00Z", held=True)
    assert [c["text"][:6] for c in w.buf.created] == ["x text"] and not w.receipt()
    assert w.status["status/problems.json"]["items"] == {}
    w.now += timedelta(days=2)
    w.buf.state.update(status="sent", externalLink="https://x.com/1", sentAt="2026-12-24T15:00:00Z")
    v.tick()
    w.buf.state.update(status="scheduled", externalLink=None, sentAt=None)
    send("2026-12-26T15:00:00Z", event="video_withdrawn")
    send("2026-12-26T15:00:05Z")
    assert len(w.buf.created) == 2 and w.receipt()["status"] == "scheduled" and not w.buf.deleted
    assert w.rows["video:reflex:clip:1"][1]["receipts"]["x"]["url"] == "https://x.com/1"


def test_a_paused_channel_sends_nothing_and_goes_on_later(w):
    w.buf.state.update(status="scheduled", dueAt=SAT_5PM)
    v.handle(msg())
    w.pause("tiktok")
    v.tick()
    v.handle(msg(2))
    assert w.buf.deleted == ["p1"] and len(w.buf.created) == 1 and not w.receipt() and not w.receipt(2)
    assert w.status["status/channels.json"]["paused"] == ["tiktok"]
    assert w.status["status/channels.json"]["still_waiting_there"] == {"tiktok": 0}
    assert not w.mails and not w.deleted and w.status["status/problems.json"]["items"] == {}
    w.pause()
    v.tick()
    v.tick()
    assert len(w.buf.created) == 3 and w.receipt()["due"] != w.receipt(2)["due"]


@pytest.mark.parametrize("status,due,out", [("draft", SAT_5PM, True), ("draft", "2026-12-20T10:00:00.000Z", True),
                                            ("scheduled", SAT_5PM, True), ("sending", SAT_5PM, False), ("sent", SAT_5PM, False)])
def test_pausing_takes_out_drafts_and_waiting_posts_but_never_one_that_is_going_out(w, status, due, out):
    v.handle(msg())
    w.buf.state.update(status=status, dueAt=due, externalLink=None, sentAt=None)
    w.pause("tiktok")
    v.tick()
    assert (w.buf.deleted == ["p1"]) is out and (w.receipt() is None) is out


def test_a_post_due_this_minute_is_left_and_recorded(w):
    v.handle(msg())
    w.now = datetime.fromisoformat(SAT_5PM) - timedelta(minutes=1)
    w.buf.state.update(status="scheduled", dueAt=SAT_5PM)
    w.pause("tiktok")
    v.tick()
    assert not w.buf.deleted
    w.now += timedelta(minutes=5)
    w.buf.state.update(status="sent", externalLink="u", sentAt=SAT_5PM)
    v.tick()
    w.pause()
    v.tick()
    assert w.receipt()["status"] == "published" and len(w.buf.created) == 1


def test_a_post_that_cannot_be_paused_is_mailed_once_and_tried_again(w):
    w.buf.state.update(status="scheduled", dueAt=SAT_5PM)
    v.handle(msg())
    w.buf.raise_delete = RuntimeError("down")
    w.pause("tiktok")
    v.tick()
    v.tick()
    assert w.mails == ["tiktok: a post could not be paused"] and w.receipt()["status"] == "scheduled"
    w.buf.raise_delete = None
    v.tick()
    assert not w.receipt()


@pytest.mark.parametrize("bad", [b"{", b"[]", b'{"schema": "x", "paused": []}', b'{"schema": "gtm.channels/v1", "paused": ["tictoc"]}',
                                 b'{"schema": "gtm.channels/v1", "paused": "tiktok"}'])
def test_an_unreadable_pause_list_sends_nothing_new_and_deletes_nothing(w, bad):
    v.handle(msg())
    w.control = bad
    v.handle(msg(2))
    v.tick()
    assert len(w.buf.created) == 1 and not w.buf.deleted and w.receipt()["status"] == "scheduled"
    assert w.mails == ["the list of paused channels can't be read"]


def test_videos_set_aside_because_of_buffers_plan_come_back(w):
    v.handle(msg())
    w.rows["video:reflex:clip:1"][1]["receipts"]["tiktok"].update(status="failed", post_id=None, error=(
        "InvalidInputError: Automatic publishing to YouTube is not available on the Free plan right now."))
    v.tick()
    assert w.receipt()["status"] == "scheduled" and len(w.buf.created) == 2


def test_the_switch_message_is_told_apart():
    assert v.is_switch({"message": {"attributes": {"event": "channels"}}}) and not v.is_video({"message": {"attributes": {"event": "channels"}}})
    assert not v.is_switch(msg()) and not v.is_switch({}) and not v.is_switch(None)


def not_found(*a): raise g.Rejected("Post not found")


def test_one_the_owner_removed_from_buffer_is_not_queued_again_after_a_pause(w, monkeypatch):
    v.handle(msg())                             # posted by hand, then deleted in Buffer by the owner
    monkeypatch.setattr(w.buf, "post", not_found)
    w.pause("tiktok")
    v.tick()
    w.pause()
    v.tick()
    assert len(w.buf.created) == 1 and w.receipt()["post_id"] == "p1"


@pytest.mark.parametrize("still_paused", [True, False])
def test_a_delete_whose_answer_is_lost_ends_with_one_post(w, monkeypatch, still_paused):
    w.buf.state.update(status="scheduled", dueAt=SAT_5PM)
    v.handle(msg())
    post, w.buf.raise_delete = w.buf.post, TimeoutError("lost")
    w.pause("tiktok")
    v.tick()
    w.buf.raise_delete = None
    monkeypatch.setattr(w.buf, "post", lambda pid: not_found() if pid == "p1" else post(pid))
    if still_paused:
        v.tick()
        assert not w.receipt()
    w.pause()
    w.now = datetime.fromisoformat(SAT_5PM) + timedelta(minutes=5)
    v.tick()
    v.tick()
    assert len(w.buf.created) == 2 and w.receipt()["post_id"] == "p2"


def test_the_two_minutes_are_counted_when_buffer_has_answered(w, monkeypatch):
    v.handle(msg())
    w.now = datetime.fromisoformat(SAT_5PM) - timedelta(minutes=3)

    def slow(pid):
        w.now += timedelta(seconds=100)
        return {"status": "scheduled", "dueAt": SAT_5PM, "externalLink": None, "sentAt": None, "error": None}
    monkeypatch.setattr(w.buf, "post", slow)
    w.pause("tiktok")
    v.tick()
    assert not w.buf.deleted and w.receipt()["status"] == "scheduled"


def test_only_the_accounts_plan_makes_a_channel_wait():
    assert g.NOT_IN_PLAN.search("InvalidInputError: Automatic publishing to YouTube is not available on the Free plan right now.")
    assert not g.NOT_IN_PLAN.search("Videos over 60 seconds: upgrade your plan")


def test_a_pause_during_the_upload_stops_that_video(w):
    w.buf.on_upload = lambda: w.pause("tiktok")
    v.handle(msg())
    assert not w.buf.created and not w.receipt() and not w.mails
    assert w.status["status/channels.json"]["paused"] == ["tiktok"]     # the pass looked once more
    w.buf.on_upload = None
    w.pause()
    v.tick()
    assert len(w.buf.created) == 1


def test_a_pause_list_that_breaks_during_the_upload_stops_that_video(w):
    def broken(): w.control = b"{"
    w.buf.on_upload = broken
    v.handle(msg())
    assert not w.buf.created and not w.receipt()


def test_a_pause_while_the_post_is_being_made_is_applied_by_the_same_pass(w, monkeypatch):
    w.buf.state.update(status="scheduled", dueAt=SAT_5PM)
    create = w.buf.create

    def slow(inp):
        w.pause("tiktok")
        return create(inp)
    monkeypatch.setattr(w.buf, "create", slow)
    v.handle(msg())
    assert len(w.buf.created) == 1 and w.buf.deleted == ["p1"] and not w.receipt()


def test_an_unreachable_bucket_does_not_stop_the_version_check(w, monkeypatch):
    monkeypatch.setattr(v, "_bucket", lambda: (_ for _ in ()).throw(OSError("down")))
    assert v._version()[1] is None
