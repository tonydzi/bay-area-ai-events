#!/usr/bin/env python3
"""Pull public Luma calendar ICS feeds of Bay Area communities into JSON rows of in-person events.

Why: the Cerebral Valley sheet does not cover community calendars (Bond AI, AI Tinkerers, Mox, Frontier Tower,
South Park Commons, Latent Space, The AI Collective). Every public Luma calendar has an ICS feed that needs no
login and is not subject to the ~50-call rate limit (HTTP 429) of the api.lu.ma/url lookup.

Input: the calendar list from sources.json (luma_calendars) or a --feeds file, --since/--until, --region, --out.
Output: JSON list in the same shape as cv_sheet_pull.py: {kind, start, end, start_utc, end_utc, title, time,
loc, url, source}. In-region = coordinates (GEO) inside the region box, or a region place named in LOCATION.
Online events whose location is only a URL are dropped.

Does NOT: register, write calendars, or check registration status. Far-future calendars are often empty:
communities publish a few weeks ahead, so re-run closer to the dates.
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402

ICS_URL = "https://api.lu.ma/ics/get?entity=calendar&id={id}"
UA = {"User-Agent": "curl/8.7.1"}  # Luma answers 403 to urllib's default User-Agent


def unfold(text):
    """Join ICS continuation lines (RFC 5545: a line starting with space or tab continues the previous one)."""
    return re.sub(r"\r?\n[ \t]", "", text).splitlines()


def unesc(s):
    """Undo ICS text escaping (\\n, \\, , \\; , \\\\)."""
    return s.replace("\\n", "\n").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")


def parse_dt(v):
    """'20270115T020000Z' -> aware UTC datetime; '20270115' -> date (all-day)."""
    if "T" in v:
        return dt.datetime.strptime(v.rstrip("Z"), "%Y%m%dT%H%M%S").replace(tzinfo=dt.timezone.utc)
    return dt.datetime.strptime(v, "%Y%m%d").date()


def events(ics_text):
    """Yield VEVENTs as dicts; property parameters are dropped from keys (DTSTART;TZID=... -> DTSTART)."""
    cur = None
    for line in unfold(ics_text):
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT" and cur is not None:
            yield cur
            cur = None
        elif cur is not None and ":" in line:
            k, v = line.split(":", 1)
            cur[k.split(";")[0]] = v


_DEFAULT_REGION = None


def in_bay(e, region=None):
    """True if the event is in person inside the region (default: bay), judged by GEO or by address."""
    global _DEFAULT_REGION
    if region is None:
        if _DEFAULT_REGION is None:
            _DEFAULT_REGION = common.region("bay")
        region = _DEFAULT_REGION
    g = e.get("GEO")
    if g and ";" in g:
        try:
            lat, lon = map(float, g.split(";"))
            if region.geo(lat, lon):
                return True
        except ValueError:
            pass
    return region.text(unesc(e.get("LOCATION", "")))


def to_row(e, source):
    """VEVENT -> common row; start/end dates are California dates, exact UTC kept in start_utc/end_utc."""
    s, en = parse_dt(e["DTSTART"]), parse_dt(e.get("DTEND", e["DTSTART"]))
    url = e.get("URL") or (re.search(r"https://(?:luma\.com|lu\.ma)/\S+", unesc(e.get("DESCRIPTION", ""))) or [""])[0]
    utc = isinstance(s, dt.datetime)
    return {"kind": "event", "start": common.pacific_date(s), "end": common.pacific_date(en),
            "start_utc": e["DTSTART"] if utc else "", "end_utc": e.get("DTEND", "") if utc else "",
            "title": unesc(e.get("SUMMARY", "")).strip(), "time": "",
            "loc": unesc(e.get("LOCATION", "")).strip()[:200], "url": url.strip(), "source": source}


def load_calendars(path=None, sources=None):
    """Return [(id, name)]. Accepts sources.json (luma_calendars.calendars) or a plain {"cal-...": name} map."""
    data = common.load_sources(path) if path else (sources or common.load_sources())
    if "luma_calendars" in data:
        return [(c["id"], c["name"]) for c in data["luma_calendars"]["calendars"]]
    return [(k, v) for k, v in data.items() if k.startswith("cal-")]


def pull_calendar(cid, name, since, until, region):
    """Fetch one calendar; return a common.SourceResult (error set instead of raising)."""
    try:
        req = urllib.request.Request(ICS_URL.format(id=cid), headers=UA)
        with urllib.request.urlopen(req, timeout=60) as r:
            txt = r.read().decode("utf-8", "ignore")
    except Exception as ex:  # one dead feed must not stop the others, but it is reported by name
        return common.SourceResult(name, "luma", error=common.reason(ex))
    total, keep = 0, []
    for e in events(txt):
        if "DTSTART" not in e:
            continue
        total += 1
        try:
            row = to_row(e, name)
        except ValueError:  # malformed date in the feed: skip the event, keep the feed
            continue
        if since <= row["end"] and row["start"] <= until and in_bay(e, region):
            keep.append(row)
    return common.SourceResult(name, "luma", keep, total)


def pull(since, until, region="bay", sources=None, feeds=None):
    """Fetch every calendar; return a list of common.SourceResult, one per calendar."""
    reg = region if isinstance(region, common.Region) else common.region(region, sources)
    return [pull_calendar(cid, name, since, until, reg) for cid, name in load_calendars(feeds, sources)]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--since", default=dt.date.today().isoformat())
    ap.add_argument("--until", default=(dt.date.today() + dt.timedelta(days=183)).isoformat())
    ap.add_argument("--feeds", default=None, help="sources.json or a {cal-id: name} JSON (default: repo sources.json)")
    ap.add_argument("--region", default="bay")
    ap.add_argument("--out", default="luma.json")
    a = ap.parse_args()
    results = pull(a.since, a.until, a.region, feeds=a.feeds)
    out, seen = [], set()
    for res in results:
        for r in res.rows:  # exact (url, date) duplicates across calendars; series dedup is run.py's job
            key = (r["url"] or r["title"].lower(), r["start"])
            if key not in seen:
                seen.add(key)
                out.append(r)
        print(res.line())
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"total {len(out)} -> {a.out}")


if __name__ == "__main__":
    main()
