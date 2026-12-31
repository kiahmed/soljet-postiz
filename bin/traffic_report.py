#!/usr/bin/env python3
"""Facades traffic report: Google Analytics + post counts -> one JSON file.

    make facades-report [OUT=/abs/file.json] [FROM=2026-11-01 TO=2026-11-15] [WEEKS=n]

GTM's board shows it (tab Report); its laptop helper runs this with OUT inside GTM's
data folder. Every week is in the file, so looking back needs no new pull. A run
fetches only the weeks that can still change: Google corrects its numbers for about
two days, so a week is final once it was pulled three days after its end. WEEKS=n
fetches the last n again. Nothing is written unless everything came in.

Visitors can't be added up over weeks (Google counts people once), so longer spans are
fetched as such: "ranges" has this month, the last 3 and 6 months, made again on every
run, and the last 10 spans asked for with FROM and TO.

Host only: a gcloud token (Viewer on the GA property), the Postiz container for posts
made through Postiz, status/posts.json in the videos bucket for the others.
source, campaign, content and path come from visitors' links: untrusted text.
"""
from __future__ import annotations

import argparse
import calendar
import json
import os
import subprocess
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "bin"))

from _common import load_dotenv  # noqa: E402
from ga_weekly import TEST_SOURCES, _token  # noqa: E402

SCHEMA = "soljet.traffic/v1"
TZ = ZoneInfo("America/New_York")
OUT = REPO_ROOT / "data" / "reports" / "facades.json"
SINCE = date(2026, 10, 3)                       # first GA data on *.facades.trade
HOSTS = {"simmer.facades.trade": "simmer", "matrix.facades.trade": "matrix", "reflex.facades.trade": "reflex",
         "facades.trade": "home", "www.facades.trade": "home"}
NAMES = {"simmer": "Simmer", "matrix": "Matrix", "reflex": "Reflex", "home": "facades.trade", "other": "Other sites"}
POSTIZ = {"simmer": "simmer", "matrix": "matrix", "reflex": "reflex", "facades.trade": "home"}
CHANNEL = {"youtube_shorts": "youtube", "instagram_reels": "instagram"}
RETURNING = {"app.snaptrade.com", "accounts.google.com"}     # back from a login page, not a traffic source
METRICS = {"visitors": "activeUsers", "new_visitors": "newUsers", "visits": "sessions", "engaged": "engagedSessions",
           "seconds": "userEngagementDuration", "views": "screenPageViews"}
EVENTS = {"sign_up_start": "signup_starts", "sign_up": "signups", "contact": "contacts"}
CLOUD_FIRST = date(2026, 12, 23)                # before this, every post went through Postiz
# whole days still on record: Postiz is pruned after 14 days (bin/prune.py), posts.json after 60 (bin/posts_status.py)
KEEPS = {"postiz": timedelta(days=13), "cloud": timedelta(days=58)}
PRESETS = {"month": 0, "3m": 3, "6m": 6}
KEEP_ASKED, MAX_DAYS = 10, 731
API = "https://analyticsdata.googleapis.com/v1beta/properties"


# ---------------------------------------------------------------- fetching

def query(start: date, end: date, dims: list[str], mets: list[str], events: bool = False) -> dict:
    flt = {"notExpression": {"filter": {"fieldName": "sessionSource", "inListFilter": {"values": sorted(TEST_SOURCES)}}}}
    if events:
        flt = {"andGroup": {"expressions": [flt, {"filter": {"fieldName": "eventName",
                                                            "inListFilter": {"values": sorted(EVENTS)}}}]}}
    return {"dateRanges": [{"startDate": start.isoformat(), "endDate": end.isoformat()}],
            "dimensions": [{"name": d} for d in dims], "metrics": [{"name": m} for m in mets],
            "dimensionFilter": flt, "limit": 5000}


def ga_batch(queries: list[dict], headers: dict, prop: str) -> list[list[tuple[list[str], list[int]]]]:
    """One list of (dimensions, metrics) rows per query."""
    out = []
    for i in range(0, len(queries), 5):         # Google takes five at a time
        for wait in (3, 8, None):
            r = requests.post(f"{API}/{prop}:batchRunReports", headers=headers, json={"requests": queries[i:i + 5]}, timeout=45)
            if r.status_code not in (429, 503) or wait is None:
                break
            time.sleep(wait)
        if r.status_code != 200:
            try:
                why = r.json()["error"]["message"]
            except (ValueError, KeyError, TypeError):
                why = "no reason given"
            raise RuntimeError(f"Google Analytics said {r.status_code}: {why[:300]}")
        out += [[([d["value"] for d in row.get("dimensionValues", [])], [round(float(m["value"])) for m in row["metricValues"]])
                 for row in rep.get("rows", [])] for rep in r.json()["reports"]]
    return out


def postiz_posts(since: date) -> list[tuple[str, str, str, int]] | None:
    """(day, product, channel, how many) of the posts made through Postiz."""
    sql = ("select (p.\"publishDate\" at time zone 'UTC' at time zone 'America/New_York')::date, i.name, i.\"providerIdentifier\", count(*) "
           "from \"Post\" p join \"Integration\" i on i.id = p.\"integrationId\" "
           "where p.state = 'PUBLISHED' and p.\"deletedAt\" is null and p.\"parentPostId\" is null "
           f"and (p.\"publishDate\" at time zone 'UTC' at time zone 'America/New_York')::date >= '{since}' group by 1, 2, 3")
    try:
        out = subprocess.run(["docker", "exec", os.getenv("POSTIZ_PG_CONTAINER", "postiz-postgres"), "psql",
                              "-U", os.getenv("POSTIZ_PG_USER", "postiz-user"), "-d", os.getenv("POSTIZ_PG_DB", "postiz-db-local"),
                              "-At", "-F", "\t", "-c", sql], capture_output=True, text=True, timeout=20, check=True).stdout
    except (subprocess.SubprocessError, OSError):
        return None
    rows = [line.split("\t") for line in out.splitlines()]
    return [(d, POSTIZ[name.lower()], prov.split("-")[0], int(n)) for d, name, prov, n in rows if name.lower() in POSTIZ]


def cloud_posts() -> list[tuple[str, str, str, int]] | None:
    """The same for Reflex posts that didn't go through Postiz."""
    bucket = os.getenv("GTM_VIDEO_BUCKET") or "marketresearch-agents-gtm-videos"
    try:
        raw = subprocess.run(["gcloud", "storage", "cat", f"gs://{bucket}/status/posts.json"],
                             capture_output=True, text=True, timeout=40, check=True).stdout
        return [(datetime.fromisoformat(p["at"]).astimezone(TZ).date().isoformat(), "reflex", CHANNEL.get(p["channel"], p["channel"]), 1)
                for p in json.loads(raw)["posts"] if p["state"] == "published"]
    except (subprocess.SubprocessError, OSError, ValueError, KeyError):
        return None


def remember(log: dict | None, posts: dict, today: date) -> dict:
    """Posts per day, kept in the report because both places forget. posts: {place: rows or None}."""
    log = dict(log or {})
    for place, rows in posts.items():
        if rows is None:                        # couldn't be read: what we had, complete until then
            continue
        old, fresh = log.get(place), (today - KEEPS[place]).isoformat()
        joined = old and old["until"] >= fresh  # no days missed in between
        days = {d: v for d, v in old["days"].items() if d < fresh} if joined else {}
        for day, product, ch, n in rows:
            if day >= fresh:
                chans = days.setdefault(day, {}).setdefault(product, {})
                chans[ch] = chans.get(ch, 0) + n
        log[place] = {"from": min(old["from"], fresh) if joined else fresh, "until": today.isoformat(), "days": dict(sorted(days.items()))}
    return log


def count_posts(start: date, end: date, log: dict) -> dict | None:
    """{product: {channel: n}}; None (unknown) when a day of it isn't on record."""
    out: dict = defaultdict(lambda: defaultdict(int))
    for place, first in (("postiz", start), ("cloud", max(start, CLOUD_FIRST))):
        kept, a, b = log.get(place), first.isoformat(), end.isoformat()
        if a > b:
            continue
        if not kept or kept["from"] > a or kept["until"] < b:
            return None
        for day, products in kept["days"].items():
            if a <= day <= b:
                for product, chans in products.items():
                    for ch, n in chans.items():
                        out[product][ch] += n
    return {k: dict(v) for k, v in out.items()}


# ---------------------------------------------------------------- one week or range

def blank() -> dict:
    return {**{k: 0 for k in METRICS}, "posts": 0, **{k: 0 for k in EVENTS.values()}}


def months_back(d: date, n: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 - n, 12)
    return date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1]))


def preset_start(preset: str, today: date) -> date:
    return today.replace(day=1) if preset == "month" else months_back(today, PRESETS[preset]) + timedelta(days=1)


def earlier(kind: str, start: date, done: date) -> tuple[date, date, str]:
    """What to compare start..done with, and what to call it."""
    n = (done - start).days + 1
    if kind == "week":
        a, b = start - timedelta(days=7), done - timedelta(days=7)
        return a, b, "the week before" if n == 7 else f"the same days last week ({'Monday' if n == 1 else f'Monday to {done:%A}'})"
    if kind == "month":
        a, b = months_back(start, 1), months_back(done, 1)
        return a, b, f"the same days last month ({a:%b} {a.day}{'' if a == b else f' to {b.day}'})"
    return start - timedelta(days=n), start - timedelta(days=1), "the day before" if n == 1 else f"the {n} days before"


def fetch(kind: str, start: date, last: date, now: datetime, batch, log: dict) -> dict:
    """Everything about one span. kind: "week", "month" or "days", for what it's compared with."""
    today = now.astimezone(TZ).date()
    end, mets = min(last, today), list(METRICS.values())
    qs = [query(start, end, [], mets),
          query(start, end, ["hostName"], mets),
          query(start, end, ["date"], ["activeUsers", "sessions", "engagedSessions"]),
          query(start, end, ["hostName", "sessionSource", "sessionMedium", "sessionCampaignName", "sessionManualAdContent"],
                ["sessions", "engagedSessions"]),
          query(start, end, ["hostName", "eventName"], ["eventCount"], events=True),
          query(start, end, ["hostName", "deviceCategory"], ["sessions", "engagedSessions"]),
          query(start, end, ["hostName", "pagePath"], ["screenPageViews"])]
    done = end if today > last else today - timedelta(days=1)      # finished days only: today would look like a drop
    before, until, label = earlier(kind, start, max(done, start))
    done = min(done, start + (until - before))  # March 1-30 against February 1-28: 28 days each
    if before >= SINCE and done >= start:
        for a, b in ((before, until), (start, done)):
            qs += [query(a, b, [], mets), query(a, b, ["eventName"], ["eventCount"], events=True)]
    total, hosts, days, sources, events, devices, pages, *old = batch(qs)

    totals, products = blank(), {}
    for _, m in total:
        totals.update(zip(METRICS, m))

    def product(host: str) -> dict:
        return products.setdefault(HOSTS.get(host.lower(), "other"),
                                   {**blank(), "posts_by_channel": {}, "devices": {}, "pages": defaultdict(int)})

    for (host,), m in hosts:
        p = product(host)
        for k, v in zip(METRICS, m):
            p[k] += v
    for (host, name), (n,) in events:
        product(host)[EVENTS[name]] += n
        totals[EVENTS[name]] += n
    for (host, dev), (n, eng) in devices:
        d = product(host)["devices"].setdefault(dev, {"device": dev, "visits": 0, "engaged": 0})
        d["visits"] += n
        d["engaged"] += eng
    for (host, path), (n,) in pages:
        product(host)["pages"][path[:200]] += n
    merged: dict = {}
    for (host, src, med, camp, cont), (n, eng) in sources:
        key = (HOSTS.get(host.lower(), "other"), src[:100], med[:60], camp[:100], cont[:100] or "(not set)")
        s = merged.setdefault(key, {**dict(zip(("product", "source", "medium", "campaign", "content"), key)),
                                    "visits": 0, "engaged": 0, "returning": src.lower() in RETURNING})
        s["visits"] += n
        s["engaged"] += eng

    posts = count_posts(start, end, log)
    for k, chans in (posts or {}).items():
        p = products.setdefault(k, {**blank(), "posts_by_channel": {}, "devices": {}, "pages": {}})
        p.update(posts_by_channel=chans, posts=sum(chans.values()))
        totals["posts"] += p["posts"]
    for p in products.values():
        p["devices"] = sorted(p["devices"].values(), key=lambda d: -d["visits"])
        p["pages"] = [{"path": k, "views": v} for k, v in sorted(p["pages"].items(), key=lambda x: -x[1])[:10]]
        if posts is None:
            p.update(posts=None, posts_by_channel=None)
    if posts is None:
        totals["posts"] = None

    compare = None
    if old:
        def sums(rows: list, names: list) -> dict:
            out = {k: v for k, v in blank().items() if k != "posts"}
            for _, m in rows:
                out.update(zip(METRICS, m))
            for (name,), (n,) in names:
                out[EVENTS[name]] += n
            return out
        compare = {"label": label, "from": before.isoformat(), "to": until.isoformat(), "totals": sums(*old[:2]),
                   "this": {"from": start.isoformat(), "to": done.isoformat(), "totals": sums(*old[2:])}}
    by_day = {d: m for (d,), m in days}
    return {"start": start.isoformat(), "end": end.isoformat(),
            "state": "running" if today <= last else "settling" if today < last + timedelta(days=3) else "final",
            "pulled_at": now.isoformat(timespec="seconds"), "posts_known": posts is not None,
            "totals": totals, "compare": compare,
            "days": [dict(zip(("date", "visitors", "visits", "engaged"),
                              (d.isoformat(), *by_day.get(f"{d:%Y%m%d}", (0, 0, 0)))))
                     for d in (start + timedelta(days=i) for i in range((end - start).days + 1))],
            "products": products, "sources": sorted(merged.values(), key=lambda s: (-s["visits"], -s["engaged"], str(s)))}


def fetch_week(monday: date, now: datetime, batch, log: dict) -> dict:
    return {"week": monday.isoformat(), **fetch("week", monday, monday + timedelta(days=6), now, batch, log)}


def fetch_range(preset: str | None, start: date, end: date, now: datetime, batch, log: dict) -> dict:
    r = fetch("month" if preset == "month" else "days", start, end, now, batch, log)
    return {"preset": preset, "from": r.pop("start"), "to": r.pop("end"), **r}


# ---------------------------------------------------------------- what it means

def insights(w: dict) -> list[dict]:
    """Rules, not a verdict: what to look at. Small numbers say nothing, so each rule has a minimum."""
    out: list[dict] = []

    def add(level: str, product: str | None, text: str) -> None:
        out.append({"level": level, "product": product, "text": text})

    c, start, end = w["compare"], w.get("start") or w["from"], w.get("end") or w["to"]
    was, now = (c["totals"]["visitors"], c["this"]["totals"]["visitors"]) if c else (0, 0)
    if was and max(was, now) >= 10:
        change = (now - was) / was
        if abs(change) >= 0.3:
            add("working" if change > 0 else "attention", None,
                f"Visitors {'up' if change > 0 else 'down'} {abs(change):.0%} against {c['label']}: {was} then, {now} now.")
    real = [s for s in w["sources"] if not s["returning"] and s["source"] not in ("(direct)", "(not set)")]
    early = start < SINCE.isoformat() or (date.fromisoformat(end) - date.fromisoformat(start)).days < 2
    holds = None
    for key, p in w["products"].items():
        name = NAMES[key]
        clicks = [s for s in real if s["product"] == key]
        social = sum(s["visits"] for s in clicks if s["medium"] == "social")
        if p["posts"] and p["posts"] >= 5 and social / p["posts"] < 0.2 and not early:
            add("opportunity", key, f"{name}: {p['posts']} posts brought {social or 'no'} visit{'' if social == 1 else 's'} we can trace. "
                "Give people a reason to click, and keep a tagged link in each profile.")
        mob = next((d for d in p["devices"] if d["device"] == "mobile"), None)
        if mob and mob["visits"] >= 5 and mob["engaged"] / mob["visits"] < 0.25:
            add("attention", key, f"{name}: phone visitors leave almost at once ({mob['engaged']} of {mob['visits']} stayed). "
                "Open the site on a phone and check how it looks and how fast it loads.")
        lost = p["signup_starts"] - p["signups"]
        if lost >= 3:
            add("attention", key, f"{name}: {lost} of {p['signup_starts']} sign-ups were started but not finished. "
                "Try the form on a phone.")
        if p["signups"]:
            add("working", key, f"{name}: {p['signups']} sign-up{'' if p['signups'] == 1 else 's'}.")
        direct = sum(s["visits"] for s in w["sources"] if s["product"] == key and s["source"] in ("(direct)", "(not set)"))
        back = sum(s["visits"] for s in w["sources"] if s["product"] == key and s["returning"])
        rest = p["visits"] - back
        if rest >= 10 and direct / rest > 0.6:
            add("info", key, f"{name}: {direct} of {rest} visits have no known source. They typed the address, or came from an app or link that doesn't say where it is.")
        if back >= 3:
            add("info", key, f"{name}: {back} visits are people coming back from a login or broker page, not new traffic.")
        by: dict = defaultdict(lambda: [0, 0])
        for s in clicks:
            by[s["source"]][0] += s["visits"]
            by[s["source"]][1] += s["engaged"]
        if by:
            src, (n, eng) = max(by.items(), key=lambda x: (x[1][1], x[1][0]))
            if eng >= 2:
                add("working", key, f"{name}: {src} brought the most interested visitors ({n} visits, {eng} stayed).")
        tagged = [s for s in clicks if s["content"] != "(not set)" and s["engaged"] >= 2]
        if tagged:
            s = max(tagged, key=lambda s: (s["engaged"], s["visits"]))
            add("working", key, f"{name}: best post was {s['content']} on {s['source']} ({s['visits']} visits, {s['engaged']} stayed).")
        stayed = sum(s["engaged"] for s in w["sources"] if s["product"] == key and not s["returning"])
        if rest >= 5 and stayed / rest >= 0.4 and (not holds or stayed / rest > holds[1]):
            holds = (key, stayed / rest, rest)
    if holds:
        add("working", holds[0], f"{NAMES[holds[0]]} holds visitors best: {holds[1]:.0%} of {holds[2]} new visits stayed.")
    order = ("attention", "opportunity", "working", "info")
    return sorted(out, key=lambda i: order.index(i["level"]))


# ---------------------------------------------------------------- the file

def load(path: Path) -> tuple[dict, list, dict]:
    """({week: data}, ranges asked for, post log) of an earlier pull; an unreadable or older file is fetched again."""
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
        log = old["post_log"]
        if old["schema"] != SCHEMA or not log.keys() <= KEEPS.keys():
            return {}, [], {}
        return {w["week"]: w for w in old["weeks"]}, [r for r in old["ranges"] if not r["preset"]], log
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}, [], {}


def span(first: str | None, last: str | None, today: date) -> tuple[date, date] | None:
    """FROM and TO, checked."""
    if not first and not last:
        return None
    try:
        a, b = date.fromisoformat(first or ""), date.fromisoformat(last or "")
        ok = (a.isoformat(), b.isoformat()) == (first, last)
    except ValueError:
        ok = False
    if not ok:
        raise ValueError("FROM and TO must both be dates like 2026-11-01")
    if not a <= b <= today:
        raise ValueError("FROM must not be after TO, and TO not after today")
    if (b - a).days >= MAX_DAYS:
        raise ValueError("a range can be two years at most")
    return a, b


def wanted(have: dict, today: date, again: int = 0) -> list[date]:
    """The weeks to fetch: missing, not final yet, or asked for."""
    this = today - timedelta(days=today.weekday())
    first = SINCE - timedelta(days=SINCE.weekday())
    weeks = [first + timedelta(weeks=i) for i in range((this - first).days // 7 + 1)]
    return [m for i, m in enumerate(weeks) if i >= len(weeks) - again
            or (w := have.get(m.isoformat())) is None or w["state"] != "final" or not w["posts_known"] and m >= today - KEEPS["postiz"]]


def pull(path: Path, now: datetime, batch, posts: dict, again: int = 0,
         asked: tuple[date, date] | None = None) -> str:
    have, ranges, log = load(path)
    today = now.astimezone(TZ).date()
    log, todo = remember(log, posts, today), wanted(have, today, again)
    spans = [(p, preset_start(p, today), today) for p in PRESETS] + ([(None, *asked)] if asked else [])
    with ThreadPoolExecutor(2) as pool:        # Google answers ten queries at a time per property
        jobs = [pool.submit(fetch_range, *s, now, batch, log) for s in spans]
        new = list(pool.map(lambda m: fetch_week(m, now, batch, log), todo))
        made = [j.result() for j in jobs]
    kept = len(have.keys() - {w["week"] for w in new})
    have.update({w["week"]: w for w in new})
    weeks = [{**w, "insights": insights(w)} for w in sorted(have.values(), key=lambda w: w["week"], reverse=True)]
    fresh = [r for r in made if not r["preset"]]
    ranges = fresh + [r for r in ranges if not asked or (r["from"], r["to"]) != tuple(d.isoformat() for d in asked)]
    ranges = [{**r, "insights": insights(r)} for r in [r for r in made if r["preset"]] + ranges[:KEEP_ASKED]]
    data = {"schema": SCHEMA, "platform": "facades", "name": "Facades", "pulled_at": now.isoformat(timespec="seconds"),
            "timezone": TZ.key, "tracking_since": SINCE.isoformat(), "product_names": NAMES, "weeks": weeks,
            "ranges": ranges, "post_log": log}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    note = "" if weeks[0]["posts_known"] else "; post counts unknown (Postiz or the videos bucket couldn't be read)"
    return f"Facades report: {len(new)} week(s) and {len(made)} ranges fetched, {kept} week(s) kept{note}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    env = os.environ                            # make passes its options this way, never in a shell command
    ap.add_argument("--out", type=Path, default=Path(env.get("OUT") or OUT))
    ap.add_argument("--weeks", type=int, default=env.get("WEEKS") or 0, help="fetch the last n weeks again")
    ap.add_argument("--from", dest="first", default=env.get("FROM"), help="with --to: also fetch this span")
    ap.add_argument("--to", dest="last", default=env.get("TO"))
    a = ap.parse_args()
    if not a.out.is_absolute() or a.out.suffix != ".json":
        sys.exit("OUT must be a full path ending in .json")
    load_dotenv()
    prop = os.getenv("GA_PROPERTY_FACADES", "557273440")
    now = datetime.now(timezone.utc)
    try:
        asked = span(a.first, a.last, now.astimezone(TZ).date())
        posts = {"postiz": postiz_posts(now.astimezone(TZ).date() - KEEPS["postiz"]), "cloud": cloud_posts()}
        headers = {"Authorization": f"Bearer {_token()}",
                   "x-goog-user-project": os.getenv("GA_QUOTA_PROJECT") or os.getenv("GCP_PROJECT") or "marketresearch-agents"}
        print(pull(a.out, now, lambda q: ga_batch(q, headers, prop), posts, a.weeks, asked))
    except (Exception, SystemExit) as e:  # noqa: BLE001 - the board shows this line
        sys.exit("Facades report not updated: " + (" ".join(str(e).split())[:400] or type(e).__name__))
    return 0


if __name__ == "__main__":
    sys.exit(main())
