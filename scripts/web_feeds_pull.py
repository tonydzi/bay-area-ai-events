#!/usr/bin/env python3
"""Pull structured public web feeds of Bay Area events (no login, no key) into the common JSON row shape.

Feeds (registry: sources.json "web_feeds"; checked 2026-12-21):
  cv      api.cerebralvalley.ai/v1/public/event/pull     newer version of the Cerebral Valley list (worldwide, paged)
  sfai    sanfranciscoaievents.com/api/events/feed.json  JSON Feed 1.1
  fcal    foundercal.com/api/events.json?city=sf         startup and founder events
  devpost devpost.com/api/hackathons                     in-person hackathons, filtered by region
Output rows: {kind, start, end, start_utc, end_utc, title, time, loc, url, source}.
One failing feed is reported ("source X: unavailable (reason)") and does not stop the others.

Does NOT: register or write calendars. The cerebralvalley, foundercal and devpost endpoints are undocumented,
so their shape can change: "unavailable" or a sudden zero means fix the parser, not stay silent.
It never tries to get around bot protection: a 403/Cloudflare challenge is reported as unavailable.
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402

UA = {"User-Agent": "Mozilla/5.0 (compatible) bay-area-ai-events/1.0"}
FEEDS = {f["key"]: f for f in common.load_sources()["web_feeds"]}
_BAY = None


def _region(region):
    """Resolve None -> default bay Region (built once)."""
    global _BAY
    if region is not None:
        return region
    if _BAY is None:
        _BAY = common.region("bay")
    return _BAY


def get(url):
    """HTTP GET -> parsed JSON."""
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def iso(s):
    """'2027-01-15 02:00:00' / '2027-01-15T02:00:00Z' / '...+00:00' / '...000Z' -> aware UTC datetime or None."""
    if not s:
        return None
    s = re.sub(r"\.\d+", "", s.strip().replace(" ", "T").replace("Z", "+00:00"))  # milliseconds broke 3.9 parsing
    try:
        d = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    return d.astimezone(dt.timezone.utc) if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def row(source, title, s, e, loc, url, kind="event"):
    """Common row; start/end are California dates (for the window and display), exact UTC kept for the ICS."""
    e = e or s
    return {"kind": kind, "start": common.pacific_date(s), "end": common.pacific_date(e),
            "start_utc": s.strftime("%Y%m%dT%H%M%SZ"), "end_utc": e.strftime("%Y%m%dT%H%M%SZ"),
            "title": (title or "").strip(), "time": "", "loc": (loc or "").strip()[:200],
            "url": (url or "").strip(), "source": source}


def pull_cv(since, region=None):
    """Cerebral Valley API, 200 per page, starting at `since`."""
    reg, off, out = _region(region), 0, []
    while True:
        q = urllib.parse.urlencode({"approved": "true", "startDateTime": f"{since}T00:00:00.000Z",
                                    "limit": 200, "offset": off})
        d = get(f"{FEEDS['cv']['url']}?{q}")
        for ev in d.get("events", []):
            s = iso(ev.get("startDateTime"))
            if s and reg.text(ev.get("location") or ""):
                out.append(row(FEEDS["cv"]["name"], ev.get("name"), s, iso(ev.get("endDateTime")),
                               f"{ev.get('venue') or ''}, {ev.get('location')}".strip(", "), ev.get("url"),
                               "hack" if (ev.get("type") or "").upper() == "HACKATHON" else "event"))
        off += 200
        if off >= d.get("totalCount", 0) or not d.get("events"):
            return out


def pull_sfai(since, region=None):
    """sanfranciscoaievents.com JSON Feed; online events are dropped."""
    reg, out = _region(region), []
    for it in get(FEEDS["sfai"]["url"]).get("items", []):
        ev = it.get("_event") or {}
        s = iso(ev.get("starts_at"))
        if not s or ev.get("is_online"):
            continue
        loc = ", ".join(x for x in [ev.get("location_name"), ev.get("venue_address"), ev.get("venue_city")] if x)
        if reg.text(loc):
            out.append(row(FEEDS["sfai"]["name"], it.get("title"), s, iso(ev.get("ends_at")), loc,
                           ev.get("registration_url") or ev.get("official_url") or it.get("url"),
                           "hack" if "hack" in (ev.get("event_type") or "").lower() else "event"))
    return out


def pull_fcal(since, region=None):
    """foundercal.com (city=sf); a missing venue counts as San Francisco; event_url preferred."""
    reg, out = _region(region), []
    d = get(FEEDS["fcal"]["url"])
    for ev in (d.get("events") if isinstance(d, dict) else d) or []:
        s = iso(ev.get("start_at"))
        loc = ev.get("venue") or "San Francisco"
        if s and reg.text(loc):
            out.append(row(FEEDS["fcal"]["name"], ev.get("title"), s, iso(ev.get("end_at")), loc,
                           ev.get("event_url") or ev.get("register_url"),
                           "hack" if ev.get("type") == "hackathon" else "event"))
    return out


MON = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


def pull_devpost(since, region=None):
    """Devpost: upcoming/open in-person hackathons, at most 19 pages, filtered by region text."""
    reg, out, page = _region(region), [], 1
    while page < 20:
        d = get(f"{FEEDS['devpost']['url']}?status[]=upcoming&status[]=open&challenge_type[]=in-person&page={page}")
        hs = d.get("hackathons", [])
        for h in hs:
            loc = (h.get("displayed_location") or {}).get("location", "")
            m = re.match(r"([A-Za-z]{3}) (\d{1,2})(?:, (\d{4}))?\s*-\s*(?:([A-Za-z]{3}) )?(\d{1,2}), (\d{4})",
                         h.get("submission_period_dates", ""))
            if not (reg.text(loc) and m):
                continue
            y2 = int(m.group(6))
            y1 = int(m.group(3) or y2)
            a = dt.datetime(y1, MON[m.group(1).lower()], int(m.group(2)), 17, tzinfo=dt.timezone.utc)
            b = dt.datetime(y2, MON[(m.group(4) or m.group(1)).lower()], int(m.group(5)), 17, tzinfo=dt.timezone.utc)
            out.append(row(FEEDS["devpost"]["name"], h.get("title"), a, b, loc, h.get("url"), "hack"))
        if not hs or page * 9 >= (d.get("meta") or {}).get("total_count", 0):
            break
        page += 1
    return out


PULLERS = {"cv": pull_cv, "sfai": pull_sfai, "fcal": pull_fcal, "devpost": pull_devpost}


def pull(since, until, region="bay", sources=None, only=None):
    """Run the selected feeds; return one common.SourceResult per feed."""
    reg = region if isinstance(region, common.Region) else common.region(region, sources)
    results = []
    for key in only or list(PULLERS):
        name = FEEDS.get(key, {}).get("name", key)
        try:
            got = PULLERS[key](since, reg)
        except Exception as ex:
            results.append(common.SourceResult(name, "web", error=common.reason(ex)))
            continue
        keep = [r for r in got if since <= r["end"] and r["start"] <= until]
        results.append(common.SourceResult(name, "web", keep, len(got)))
    return results


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--since", default=dt.date.today().isoformat())
    ap.add_argument("--until", default=(dt.date.today() + dt.timedelta(days=183)).isoformat())
    ap.add_argument("--only", default=",".join(PULLERS), help="comma list of feed keys")
    ap.add_argument("--region", default="bay")
    ap.add_argument("--out", default="web.json")
    a = ap.parse_args()
    results = pull(a.since, a.until, a.region, only=a.only.split(","))
    out = [r for res in results for r in res.rows]
    for res in results:
        print(res.line())
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"total {len(out)} -> {a.out}")


if __name__ == "__main__":
    main()
