"""Facades traffic report: only what changed is fetched, and an old file is never lost."""
import json
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bin import traffic_report as t  # noqa: E402

NOW = datetime(2026, 12, 31, 20, 0, tzinfo=timezone.utc)      # a Thursday
D = date(2026, 12, 31)
POSTS = {"postiz": [("2026-12-29", "reflex", "x", 2), ("2026-12-29", "reflex", "linkedin", 3)],
         "cloud": [("2026-12-29", "reflex", "youtube", 1), ("2026-12-29", "reflex", "x", 1), ("2026-12-24", "reflex", "x", 1)]}
LOG = t.remember({}, POSTS, D)


@pytest.fixture
def ga():
    seen, spans = [], []

    def batch(qs):
        r = qs[0]["dateRanges"][0]
        (seen if r["endDate"] <= f"{date.fromisoformat(r['startDate']) + timedelta(days=6)}" else spans).append(r["startDate"])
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
    batch.seen, batch.spans = seen, spans
    return batch


def test_only_weeks_that_can_change_are_fetched(ga, tmp_path):
    out = tmp_path / "in" / "facades.json"
    assert t.pull(out, NOW, ga, POSTS).startswith("Facades report: 14 week(s) and 3 ranges fetched, 0 week(s) kept")
    ga.seen.clear()
    t.pull(out, NOW, ga, POSTS)
    assert ga.seen == ["2026-12-28"]
    ga.seen.clear()
    t.pull(out, NOW + timedelta(days=5), ga, POSTS)               # Tuesday: last week may still be corrected
    ga.seen.remove("2027-01-01")
    assert sorted(ga.seen) == ["2026-12-28", "2027-01-04"]
    ga.seen.clear()
    t.pull(out, NOW + timedelta(days=7), ga, POSTS)               # Thursday: final from this pull on
    t.pull(out, NOW + timedelta(days=7), ga, POSTS, again=3)
    ga.seen[:] = [d for d in ga.seen if d != "2027-01-01"]        # "this month", a week long
    assert sorted(ga.seen) == ["2026-12-21"] + ["2026-12-28"] * 2 + ["2027-01-04"] * 2
    weeks = json.loads(out.read_text())["weeks"]
    assert [w["week"] for w in weeks] == sorted((w["week"] for w in weeks), reverse=True) and len(weeks) == 15
    assert [p.name for p in out.parent.iterdir()] == ["facades.json"]


def test_a_failed_pull_leaves_the_old_file(ga, tmp_path):
    out = tmp_path / "facades.json"
    t.pull(out, NOW, ga, POSTS)
    was = out.read_bytes()
    with pytest.raises(RuntimeError):
        t.pull(out, NOW, lambda qs: (_ for _ in ()).throw(RuntimeError("429")), POSTS)
    assert out.read_bytes() == was
    out.write_text(json.dumps({**json.loads(was), "post_log": {"from": "2026-11-03"}}))     # written by an older version
    assert "14 week(s) and 3 ranges fetched" in t.pull(out, NOW, ga, POSTS)
    out.write_text("{broken")
    assert "14 week(s) and 3 ranges fetched" in t.pull(out, NOW, ga, POSTS)


def test_the_numbers_of_a_week(ga):
    w = t.fetch_week(date(2026, 12, 28), NOW, ga, LOG)
    assert w["state"] == "running" and w["end"] == "2026-12-31" and [d["visits"] for d in w["days"]] == [16, 0, 0, 0]
    assert w["totals"]["visitors"] == 29 and w["totals"]["signups"] == 1 and w["totals"]["posts"] == 7
    assert w["products"]["reflex"]["posts_by_channel"] == {"x": 3, "linkedin": 3, "youtube": 1}      # no older day
    assert w["products"]["home"]["visits"] == 5 and w["products"]["other"]["visits"] == 5
    assert w["compare"]["from"] == "2026-12-21" and w["compare"]["to"] == "2026-12-23"
    assert w["compare"]["this"]["to"] == "2026-12-30" and w["compare"]["this"]["totals"]["visitors"] == 22
    monday = t.fetch_week(date(2026, 12, 28), NOW - timedelta(days=3), ga, LOG)
    assert monday["compare"] is None                                                              # no finished day yet
    full = t.fetch_week(date(2026, 12, 21), NOW, ga, LOG)["compare"]
    assert full["label"] == "the week before" and full["to"] == "2026-12-20" and full["this"]["to"] == "2026-12-27"
    assert w["compare"]["totals"]["contacts"] == 2 and "posts" not in w["compare"]["totals"]
    back = [s for s in w["sources"] if s["returning"]]
    assert len(back) == 1 and back[0]["visits"] == 7 and back[0]["content"] == "(not set)"
    assert t.fetch_week(date(2026, 10, 5), NOW, ga, LOG)["compare"] is None                      # tracking began mid-week


def test_insights(ga):
    said = {(i["level"], i["text"].split(".")[0]) for i in t.insights(t.fetch_week(date(2026, 12, 28), NOW, ga, LOG))}
    assert ("attention", "Visitors down 45% against the same days last week (Monday to Wednesday): 40 then, 22 now") in said
    assert ("attention", "Reflex: 4 of 5 sign-ups were started but not finished") in said
    assert ("attention", "Reflex: phone visitors leave almost at once (1 of 10 stayed)") in said
    assert ("working", "Reflex: best post was signal-4052aa89 on linkedin (4 visits, 3 stayed)") in said
    assert not any("snaptrade" in text for _, text in said)       # a login page is never "a good source"
    assert ("info", "Reflex: 7 visits are people coming back from a login or broker page, not new traffic") in said


def test_unknown_post_counts_are_not_zero(ga, tmp_path):
    out = tmp_path / "facades.json"
    assert "post counts unknown" in t.pull(out, NOW, ga, {**POSTS, "postiz": None})
    ga.seen.clear()
    assert "unknown" not in t.pull(out, NOW, ga, POSTS)
    assert sorted(ga.seen) == ["2026-12-21", "2026-12-28"]        # asked again while the posts are still on record
    weeks = {w["week"]: w for w in json.loads(out.read_text())["weeks"]}
    assert weeks["2026-12-21"]["totals"]["posts"] == 1
    old = weeks["2026-11-09"]                                     # Postiz has deleted those
    assert old["totals"]["posts"] is None and old["products"]["reflex"]["posts"] is None and not old["posts_known"]


def test_a_failure_is_one_plain_line(monkeypatch, tmp_path):
    class No:
        status_code, text = 403, "{}"

        def json(self): return {"error": {"message": "No access\nto this property"}}
    monkeypatch.setattr(t, "_token", lambda: "secret-token")
    monkeypatch.setattr(t, "cloud_posts", lambda: None)
    monkeypatch.setattr(t, "postiz_posts", lambda since: None)
    monkeypatch.setattr(t.requests, "post", lambda *a, **k: No())
    monkeypatch.setattr(sys, "argv", ["x", "--out", str(tmp_path / "f.json")])
    with pytest.raises(SystemExit) as e:
        t.main()
    assert e.value.code == "Facades report not updated: Google Analytics said 403: No access to this property"


def test_ranges(ga, tmp_path):
    out = tmp_path / "facades.json"
    ask = lambda a, b: t.pull(out, NOW, ga, POSTS, asked=t.span(a, b, date(2026, 12, 31)))  # noqa: E731
    ask("2026-11-01", "2026-11-15")
    got = json.loads(out.read_text())["ranges"]
    assert [(r["preset"], r["from"], r["to"], r["state"]) for r in got] == [
        ("month", "2026-12-01", "2026-12-31", "running"), ("3m", "2026-10-01", "2026-12-31", "running"),
        ("6m", "2026-07-01", "2026-12-31", "running"), (None, "2026-11-01", "2026-11-15", "final")]
    month, three, _, mine = got
    assert month["compare"]["label"] == "the same days last month (Nov 1 to 30)" and month["compare"]["to"] == "2026-11-30"
    assert month["compare"]["this"]["to"] == "2026-12-30" and len(month["days"]) == 31 and "week" not in month
    assert three["compare"] is None                               # those days start before tracking did
    assert mine["compare"]["label"] == "the 15 days before" and mine["compare"]["from"] == "2026-10-17"
    ask("2026-11-02", "2026-11-02")
    ask("2026-11-01", "2026-11-15")                               # asked again: replaced, and first
    asked = [(r["from"], r["to"]) for r in json.loads(out.read_text())["ranges"][3:]]
    assert asked == [("2026-11-01", "2026-11-15"), ("2026-11-02", "2026-11-02")]
    for d in range(3, 15):
        ask(f"2026-11-{d:02}", "2026-11-20")
    t.pull(out, NOW, ga, POSTS)                                   # a plain refresh keeps them
    got = json.loads(out.read_text())["ranges"]
    assert len(got) == 13 and [r["from"] for r in got[3:5]] == ["2026-11-14", "2026-11-13"]


def test_range_starts():
    assert t.preset_start("3m", date(2027, 1, 1)) == date(2026, 10, 2)
    assert t.preset_start("6m", date(2027, 8, 31)) == date(2027, 3, 1)      # there is no February 31
    a, b, label = t.earlier("month", date(2027, 3, 1), date(2027, 3, 30))
    assert (a, b) == (date(2027, 2, 1), date(2027, 2, 28)) and label.endswith("(Feb 1 to 28)")


@pytest.mark.parametrize("a, b", [("2026-11-01", None), (None, "2026-11-01"), ("2026-11-05", "2026-11-01"), ("20261101", "20261102"),
                                  ("2026-12-30", "2027-01-01"), ("1999-01-01", "2026-11-01"), ("2026-02-30", "2026-11-01"), ("$(id)", "x")])
def test_bad_dates_are_refused(a, b):
    with pytest.raises(ValueError):
        t.span(a, b, date(2026, 12, 31))


def test_posts_are_remembered_after_both_places_forget_them():
    assert LOG["postiz"]["from"] == "2026-12-18" and LOG["cloud"]["from"] == "2026-11-03"
    log = t.remember(LOG, {"postiz": [("2027-01-08", "matrix", "linkedin", 1)], "cloud": []}, date(2027, 1, 12))
    assert t.count_posts(date(2026, 12, 28), date(2027, 1, 12), log) == {"reflex": {"x": 2, "linkedin": 3}, "matrix": {"linkedin": 1}}
    again = t.remember(log, {"postiz": [("2027-01-08", "matrix", "linkedin", 1)], "cloud": []}, date(2027, 1, 12))
    assert again == log                                           # nothing counted twice
    late = t.remember(log, {"postiz": [], "cloud": None}, date(2027, 2, 10))
    assert late["postiz"]["from"] == "2027-01-28" and late["cloud"] == log["cloud"]      # three weeks without a pull: a gap


def test_a_count_that_misses_days_is_unknown():
    assert t.count_posts(date(2026, 12, 17), D, LOG) is None                            # Postiz: from the 18th
    assert t.count_posts(date(2026, 12, 18), D, LOG) == {"reflex": {"x": 4, "linkedin": 3, "youtube": 1}}
    assert t.count_posts(D, date(2027, 1, 1), LOG) is None                              # tomorrow isn't read yet
    assert t.count_posts(date(2026, 12, 18), date(2026, 12, 20), {"postiz": LOG["postiz"]}) == {}    # nothing went direct yet
    assert t.count_posts(date(2026, 12, 28), D, {"postiz": LOG["postiz"]}) is None


def test_months_of_different_length_are_compared_fairly(ga):
    now = datetime(2027, 3, 31, 16, 0, tzinfo=timezone.utc)
    c = t.fetch_range("month", date(2027, 3, 1), date(2027, 3, 31), now, ga, LOG)["compare"]
    assert (c["from"], c["to"], c["this"]["from"], c["this"]["to"]) == ("2027-02-01", "2027-02-28", "2027-03-01", "2027-03-28")


@pytest.mark.parametrize("name", ["FROM", "TO", "OUT"])
@pytest.mark.parametrize("bad", ['x";touch$${IFS}MARK;"', "`touch${IFS}MARK`", "$$(touch$${IFS}MARK)", "$(shell touch MARK)", 'x";>MARK;"'])
def test_make_never_runs_a_value(tmp_path, name, bad):
    mark = tmp_path / "ran"
    r = subprocess.run(["make", "--no-print-directory", "facades-report", f"{name}={bad.replace('MARK', str(mark))}"],
                       cwd=Path(__file__).resolve().parents[1], capture_output=True)
    assert not mark.exists() and r.returncode      # refused before anything is fetched
