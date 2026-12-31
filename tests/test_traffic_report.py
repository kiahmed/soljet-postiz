"""Facades traffic report: only what changed is fetched, and an old file is never lost."""
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bin import traffic_report as t  # noqa: E402

NOW = datetime(2026, 12, 31, 20, 0, tzinfo=timezone.utc)      # a Thursday
CLOUD = [(date(2026, 12, 29), "youtube"), (date(2026, 12, 29), "x"), (date(2026, 12, 20), "x")]


@pytest.fixture
def ga(monkeypatch):
    seen = []

    def batch(qs):
        seen.append(qs[0]["dateRanges"][0]["startDate"])
        rows = [[([], [29, 28, 50, 24, 5488, 158])],
                [(["reflex.facades.trade"], [14, 13, 30, 9, 9, 19]), (["www.facades.trade"], [1, 1, 1, 0, 0, 1]),
                 (["facades.trade"], [3, 2, 4, 4, 62, 9]), (["x.pages.dev"], [5, 5, 5, 0, 2, 5])],
                [(["20261228"], [9, 16, 10])],
                [(["reflex.facades.trade", "linkedin", "social", "reflex", "signal-4052aa89"], [4, 3]),
                 (["reflex.facades.trade", "app.snaptrade.com", "referral", "(referral)", ""], [6, 6]),
                 (["reflex.facades.trade", "app.snaptrade.com", "referral", "(referral)", "(not set)"], [1, 0]),
                 (["reflex.facades.trade", "(direct)", "(none)", "(direct)", "(not set)"], [19, 0])],
                [(["reflex.facades.trade", "sign_up_start"], [5]), (["reflex.facades.trade", "sign_up"], [1])],
                [(["reflex.facades.trade", "mobile"], [10, 1])],
                [(["reflex.facades.trade", "/"], [9])],
                [([], [40, 1, 1, 1, 1, 1])], [(["contact"], [2])], [([], [22, 1, 1, 1, 1, 1])], []]
        return rows[:len(qs)]
    monkeypatch.setattr(t, "_posts", lambda a, b: {"REFLEX": {"x": 2}, "Reflex": {"linkedin": 3}, "Arboryx.ai": {"linkedin": 9}})
    batch.seen = seen
    return batch


def test_only_weeks_that_can_change_are_fetched(ga, tmp_path):
    out = tmp_path / "in" / "facades.json"
    assert t.pull(out, NOW, ga, CLOUD).startswith("Facades report: 14 week(s) fetched, 0 kept")
    ga.seen.clear()
    t.pull(out, NOW, ga, CLOUD)
    assert ga.seen == ["2026-12-28"]
    ga.seen.clear()
    t.pull(out, NOW + timedelta(days=5), ga, CLOUD)               # Tuesday: last week may still be corrected
    assert sorted(ga.seen) == ["2026-12-28", "2027-01-04"]
    ga.seen.clear()
    t.pull(out, NOW + timedelta(days=7), ga, CLOUD)               # Thursday: final from this pull on
    t.pull(out, NOW + timedelta(days=7), ga, CLOUD, again=3)
    assert sorted(ga.seen) == ["2026-12-21"] + ["2026-12-28"] * 2 + ["2027-01-04"] * 2
    weeks = json.loads(out.read_text())["weeks"]
    assert [w["week"] for w in weeks] == sorted((w["week"] for w in weeks), reverse=True) and len(weeks) == 15
    assert [p.name for p in out.parent.iterdir()] == ["facades.json"]


def test_a_failed_pull_leaves_the_old_file(ga, tmp_path):
    out = tmp_path / "facades.json"
    t.pull(out, NOW, ga, CLOUD)
    was = out.read_bytes()
    with pytest.raises(RuntimeError):
        t.pull(out, NOW, lambda qs: (_ for _ in ()).throw(RuntimeError("429")), CLOUD)
    assert out.read_bytes() == was
    out.write_text("{broken")
    assert "14 week(s) fetched" in t.pull(out, NOW, ga, CLOUD)


def test_the_numbers_of_a_week(ga):
    w = t.fetch_week(date(2026, 12, 28), NOW, ga, CLOUD)
    assert w["state"] == "running" and w["end"] == "2026-12-31" and [d["visits"] for d in w["days"]] == [16, 0, 0, 0]
    assert w["totals"]["visitors"] == 29 and w["totals"]["signups"] == 1 and w["totals"]["posts"] == 7
    assert w["products"]["reflex"]["posts_by_channel"] == {"x": 3, "linkedin": 3, "youtube": 1}      # no Arboryx, no older day
    assert w["products"]["home"]["visits"] == 5 and w["products"]["other"]["visits"] == 5
    assert w["compare"]["from"] == "2026-12-21" and w["compare"]["to"] == "2026-12-23"
    assert w["compare"]["this"]["to"] == "2026-12-30" and w["compare"]["this"]["totals"]["visitors"] == 22
    monday = t.fetch_week(date(2026, 12, 28), NOW - timedelta(days=3), ga, CLOUD)
    assert monday["compare"] is None                                                              # no finished day yet
    full = t.fetch_week(date(2026, 12, 21), NOW, ga, CLOUD)["compare"]
    assert full["label"] == "the week before" and full["to"] == "2026-12-20" and full["this"]["to"] == "2026-12-27"
    assert w["compare"]["totals"]["contacts"] == 2 and "posts" not in w["compare"]["totals"]
    back = [s for s in w["sources"] if s["returning"]]
    assert len(back) == 1 and back[0]["visits"] == 7 and back[0]["content"] == "(not set)"
    assert t.fetch_week(date(2026, 10, 5), NOW, ga, CLOUD)["compare"] is None                      # tracking began mid-week


def test_insights(ga):
    said = {(i["level"], i["text"].split(".")[0]) for i in t.insights(t.fetch_week(date(2026, 12, 28), NOW, ga, CLOUD))}
    assert ("attention", "Visitors down 45% against the same days last week (Monday to Wednesday): 40 then, 22 now") in said
    assert ("attention", "Reflex: 4 of 5 sign-ups were started but not finished") in said
    assert ("attention", "Reflex: phone visitors leave almost at once (1 of 10 stayed)") in said
    assert ("working", "Reflex: best post was signal-4052aa89 on linkedin (4 visits, 3 stayed)") in said
    assert not any("snaptrade" in text for _, text in said)       # a login page is never "a good source"
    assert ("info", "Reflex: 7 visits are people coming back from a login or broker page, not new traffic") in said


def test_unknown_post_counts_are_not_zero(ga, monkeypatch, tmp_path):
    monkeypatch.setattr(t, "_posts", lambda a, b: None)
    out = tmp_path / "facades.json"
    assert "post counts unknown" in t.pull(out, NOW, ga, CLOUD)
    w = json.loads(out.read_text())["weeks"][3]
    assert w["totals"]["posts"] is None and w["products"]["reflex"]["posts"] is None and not w["posts_known"]
    ga.seen.clear()
    t.pull(out, NOW, ga, CLOUD)
    assert len(ga.seen) == 14                                     # asked again until the counts are there


def test_a_failure_is_one_plain_line(monkeypatch, tmp_path):
    class No:
        status_code, text = 403, "{}"

        def json(self): return {"error": {"message": "No access\nto this property"}}
    monkeypatch.setattr(t, "_token", lambda: "secret-token")
    monkeypatch.setattr(t, "cloud_posts", lambda: CLOUD)
    monkeypatch.setattr(t.requests, "post", lambda *a, **k: No())
    monkeypatch.setattr(sys, "argv", ["x", "--out", str(tmp_path / "f.json")])
    with pytest.raises(SystemExit) as e:
        t.main()
    assert e.value.code == "Facades report not updated: Google Analytics said 403: No access to this property"
