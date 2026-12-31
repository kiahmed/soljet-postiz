#!/usr/bin/env python3
"""Facades traffic report: Google Analytics + post counts -> one JSON file.

    make facades-report [OUT=/abs/file.json] [WEEKS=n]

GTM's board shows it (tab Report); its laptop helper runs this with OUT inside GTM's
data folder. Every week is in the file, so looking back needs no new pull. A run
fetches only the weeks that can still change: Google corrects its numbers for about
two days, so a week is final once it was pulled three days after its end. WEEKS=n
fetches the last n again. Nothing is written unless every week came in.

Host only: a gcloud token (Viewer on the GA property), the Postiz container for posts
made through Postiz, status/posts.json in the videos bucket for the others.
source, campaign, content and path come from visitors' links: untrusted text.
"""
from __future__ import annotations

import argparse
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
from ga_weekly import TEST_SOURCES, _posts, _token  # noqa: E402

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


def cloud_posts() -> list[tuple[date, str]] | None:
    """(day, channel) of each Reflex post that didn't go through Postiz."""
    bucket = os.getenv("GTM_VIDEO_BUCKET") or "marketresearch-agents-gtm-videos"
    try:
        raw = subprocess.run(["gcloud", "storage", "cat", f"gs://{bucket}/status/posts.json"],
                             capture_output=True, text=True, timeout=40, check=True).stdout
        return [(datetime.fromisoformat(p["at"]).astimezone(TZ).date(), CHANNEL.get(p["channel"], p["channel"]))
                for p in json.loads(raw)["posts"] if p["state"] == "published"]
    except (subprocess.SubprocessError, OSError, ValueError, KeyError):
        return None


def count_posts(start: date, end: date, cloud: list | None) -> dict | None:
    """{product: {channel: n}}; None when one of the two places couldn't be read."""
    postiz = _posts(start, end)
    if postiz is None or cloud is None:
        return None
    out: dict = defaultdict(lambda: defaultdict(int))
    for name, chans in postiz.items():
        if name.lower() in POSTIZ:
            for ch, n in chans.items():
                out[POSTIZ[name.lower()]][ch] += n
    for day, ch in cloud:
        if start <= day <= end:
            out["reflex"][ch] += 1
    return {k: dict(v) for k, v in out.items()}


# ---------------------------------------------------------------- one week

def blank() -> dict:
    return {**{k: 0 for k in METRICS}, "posts": 0, **{k: 0 for k in EVENTS.values()}}


def fetch_week(monday: date, now: datetime, batch, cloud: list | None) -> dict:
    today = now.astimezone(TZ).date()
    sunday = monday + timedelta(days=6)
    end, mets = min(sunday, today), list(METRICS.values())
    before = monday - timedelta(days=7)
    qs = [query(monday, end, [], mets),
          query(monday, end, ["hostName"], mets),
          query(monday, end, ["date"], ["activeUsers", "sessions", "engagedSessions"]),
          query(monday, end, ["hostName", "sessionSource", "sessionMedium", "sessionCampaignName", "sessionManualAdContent"],
                ["sessions", "engagedSessions"]),
          query(monday, end, ["hostName", "eventName"], ["eventCount"], events=True),
          query(monday, end, ["hostName", "deviceCategory"], ["sessions", "engagedSessions"]),
          query(monday, end, ["hostName", "pagePath"], ["screenPageViews"])]
    done = end if today > sunday else today - timedelta(days=1)      # finished days only: today would look like a drop
    if before >= SINCE and done >= monday:
        for a, b in ((before, done - timedelta(days=7)), (monday, done)):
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

    posts = count_posts(monday, end, cloud)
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
        span = "Monday" if done == monday else f"Monday to {done:%A}"
        compare = {"label": "the week before" if done == sunday else f"the same days last week ({span})",
                   "from": before.isoformat(), "to": (done - timedelta(days=7)).isoformat(), "totals": sums(*old[:2]),
                   "this": {"from": monday.isoformat(), "to": done.isoformat(), "totals": sums(*old[2:])}}
    by_day = {d: m for (d,), m in days}
    return {"week": monday.isoformat(), "start": monday.isoformat(), "end": end.isoformat(),
            "state": "running" if today <= sunday else "settling" if today < sunday + timedelta(days=3) else "final",
            "pulled_at": now.isoformat(timespec="seconds"), "posts_known": posts is not None,
            "totals": totals, "compare": compare,
            "days": [dict(zip(("date", "visitors", "visits", "engaged"),
                              (d.isoformat(), *by_day.get(f"{d:%Y%m%d}", (0, 0, 0)))))
                     for d in (monday + timedelta(days=i) for i in range((end - monday).days + 1))],
            "products": products, "sources": sorted(merged.values(), key=lambda s: (-s["visits"], -s["engaged"], str(s)))}


# ---------------------------------------------------------------- what it means

def insights(w: dict) -> list[dict]:
    """Rules, not a verdict: what to look at. Small numbers say nothing, so each rule has a minimum."""
    out: list[dict] = []

    def add(level: str, product: str | None, text: str) -> None:
        out.append({"level": level, "product": product, "text": text})

    c = w["compare"]
    was, now = (c["totals"]["visitors"], c["this"]["totals"]["visitors"]) if c else (0, 0)
    if was and max(was, now) >= 10:
        change = (now - was) / was
        if abs(change) >= 0.3:
            add("working" if change > 0 else "attention", None,
                f"Visitors {'up' if change > 0 else 'down'} {abs(change):.0%} against {c['label']}: {was} then, {now} now.")
    real = [s for s in w["sources"] if not s["returning"] and s["source"] not in ("(direct)", "(not set)")]
    early = w["start"] < SINCE.isoformat() or (date.fromisoformat(w["end"]) - date.fromisoformat(w["start"])).days < 2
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

def load(path: Path) -> dict:
    """{week: data} of an earlier pull; an unreadable or older file is fetched again."""
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
        return {w["week"]: w for w in old["weeks"] if not w["compare"] or "this" in w["compare"]} if old["schema"] == SCHEMA else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def wanted(have: dict, today: date, again: int = 0) -> list[date]:
    """The weeks to fetch: missing, not final yet, or asked for."""
    this = today - timedelta(days=today.weekday())
    first = SINCE - timedelta(days=SINCE.weekday())
    weeks = [first + timedelta(weeks=i) for i in range((this - first).days // 7 + 1)]
    return [m for i, m in enumerate(weeks) if i >= len(weeks) - again
            or (w := have.get(m.isoformat())) is None or w["state"] != "final" or not w["posts_known"]]


def pull(path: Path, now: datetime, batch, cloud: list | None, again: int = 0) -> str:
    have = load(path)
    todo = wanted(have, now.astimezone(TZ).date(), again)
    with ThreadPoolExecutor(2) as pool:        # Google answers ten queries at a time per property
        new = list(pool.map(lambda m: fetch_week(m, now, batch, cloud), todo))
    kept = len(have.keys() - {w["week"] for w in new})
    have.update({w["week"]: w for w in new})
    weeks = [{**w, "insights": insights(w)} for w in sorted(have.values(), key=lambda w: w["week"], reverse=True)]
    data = {"schema": SCHEMA, "platform": "facades", "name": "Facades", "pulled_at": now.isoformat(timespec="seconds"),
            "timezone": TZ.key, "tracking_since": SINCE.isoformat(), "product_names": NAMES, "weeks": weeks}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    note = "" if weeks[0]["posts_known"] else "; post counts unknown (Postiz or the videos bucket couldn't be read)"
    return f"Facades report: {len(new)} week(s) fetched, {kept} kept{note}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--weeks", type=int, default=0, help="fetch the last n weeks again")
    a = ap.parse_args()
    if not a.out.is_absolute() or a.out.suffix != ".json":
        sys.exit("OUT must be a full path ending in .json")
    load_dotenv()
    prop = os.getenv("GA_PROPERTY_FACADES", "557273440")
    try:
        headers = {"Authorization": f"Bearer {_token()}",
                   "x-goog-user-project": os.getenv("GA_QUOTA_PROJECT") or os.getenv("GCP_PROJECT") or "marketresearch-agents"}
        print(pull(a.out, datetime.now(timezone.utc), lambda q: ga_batch(q, headers, prop), cloud_posts(), a.weeks))
    except (Exception, SystemExit) as e:  # noqa: BLE001 - the board shows this line
        sys.exit("Facades report not updated: " + (" ".join(str(e).split())[:400] or type(e).__name__))
    return 0


if __name__ == "__main__":
    sys.exit(main())
