#!/usr/bin/env python3
"""Pull the public Cerebral Valley Google Sheet into JSON rows of in-person events in a region.

Why: the sheet is the largest single list of Bay Area AI events, and a Luma-only search misses most of it
(on 2026-12-21 145 of its 180 future in-person Bay Area rows were missing from a Luma-only search).

Input: --since YYYY-MM-DD --until YYYY-MM-DD (inclusive overlap window), --region (from sources.json), --out file.
Output: JSON list of {kind: event|hack, start, end, title, time, loc, url, source}; prints counts.

How it reads: the CSV export per tab gid (the gviz endpoint merges header cells, do not use it).
The header is the row whose second cell is "Event". The sheet is in DESCENDING date order: rows above the
first year separator belong to top_year (sources.json), and a separator row "Y" closes the block of year Y,
so the rows under it belong to Y-1 (checked 2026-12-21: under "2027" the first row is "December 31" of 2026).

Does NOT: verify dates with organizers (the sheet can be stale), write calendars, call any host
other than docs.google.com.
"""
import argparse
import csv
import datetime as dt
import io
import json
import os
import re
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402

# Defaults from the repo sources.json, used when no registry is passed (direct script runs, tests).
# pull(sources=...) (run.py --sources) reads sheet_id, csv_export, tabs and top_year from the given registry.
_SRC = common.load_sources()["cerebral_valley_sheet"]
SHEET = _SRC["sheet_id"]
TABS = {kind: t["gid"] for kind, t in _SRC["tabs"].items()}  # kind -> gid
TOP_YEAR = int(_SRC.get("top_year") or dt.date.today().year + 1)
MON = {m: i for i, m in enumerate(
    "january february march april may june july august september october november december".split(), 1)}


def fetch(gid, src=None):
    """Download one tab as a list of CSV rows. src: the cerebral_valley_sheet block (default: repo sources.json)."""
    src = src or _SRC
    url = src["csv_export"].format(sheet_id=src["sheet_id"], gid=gid)
    req = urllib.request.Request(url, headers={"User-Agent": "bay-area-ai-events/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return list(csv.reader(io.StringIO(r.read().decode("utf-8"))))


def dates(raw, year):
    """'January 12' / 'February 9-11' / 'Feb 27 - Mar 1' / '14 January' -> (date, date) or None.

    Raises ValueError for impossible dates (February 30); rows() skips those."""
    s = raw.strip().replace("–", "-")
    s = re.sub(r"\b(jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\.?(?=\s|$)",
               lambda m: next(k for k in MON if k.startswith(m.group(1).lower()[:3])), s, flags=re.I)
    m = re.match(r"(\d{1,2}) ([A-Za-z]+)", s)
    if m and m.group(2).lower() in MON:
        d = dt.date(year, MON[m.group(2).lower()], int(m.group(1)))
        return d, d
    m = re.match(r"([A-Za-z]+) (\d{1,2})(?:\s*-\s*(?:([A-Za-z]+) )?(\d{1,2}))?", s)
    if not m or m.group(1).lower() not in MON:
        return None
    a = dt.date(year, MON[m.group(1).lower()], int(m.group(2)))
    if not m.group(4):
        return a, a
    mon2 = next((v for k, v in MON.items() if m.group(3) and k.startswith(m.group(3).lower()[:3])), a.month)
    b = dt.date(year, mon2, int(m.group(4)))
    return a, (b if b >= a else dt.date(year + 1, mon2, int(m.group(4))))  # 'December 30 - January 2' ends next year


def rows(kind, gid, year0, src=None):
    """Yield dict rows of one tab; the year comes from separator rows (see module docstring).

    src: registry block passed on to fetch(); None keeps the one-argument fetch(gid) call."""
    data = fetch(gid) if src is None else fetch(gid, src)
    hdr = next((i for i, r in enumerate(data) if len(r) > 1 and r[1].strip() == "Event"), None)
    if hdr is None:
        raise ValueError(f"no header row with 'Event' in tab gid={gid} (new year? update the gid in sources.json)")
    year = year0
    for r in data[hdr + 1:]:
        cell = (r[0] or r[1]).strip() if len(r) > 1 else ""
        if re.fullmatch(r"20\d\d", cell):
            year = int(cell) - 1  # separator "2027" CLOSES the 2027 block; rows below are 2026
            continue
        if len(r) < 6 or not r[1].strip():
            continue
        try:
            d = dates(r[2], year)
        except ValueError:  # bad date in the sheet (e.g. February 29 in a non-leap year)
            d = None
        if d:
            yield {"kind": kind, "start": d[0].isoformat(), "end": d[1].isoformat(), "title": r[1].strip(),
                   "time": r[3].strip(), "loc": r[4].strip(), "url": r[5].strip(),
                   "source": "Cerebral Valley sheet"}


def pull(since, until, region="bay", year0=None, sources=None):
    """Read every tab; return one common.SourceResult per tab (a failing tab does not stop the others).

    sources=None uses the module-level TABS, SHEET and TOP_YEAR (from the repo sources.json); a registry dict
    overrides all of them: tabs, sheet_id, csv_export and top_year."""
    reg = region if isinstance(region, common.Region) else common.region(region, sources)
    src = None if sources is None else sources["cerebral_valley_sheet"]
    tabs = TABS if src is None else {k: t["gid"] for k, t in src["tabs"].items()}
    top = TOP_YEAR if src is None or not src.get("top_year") else int(src["top_year"])
    out = []
    for kind, gid in tabs.items():
        name = f"Cerebral Valley sheet ({kind})"
        try:
            all_rows = list(rows(kind, gid, year0 or top, src))
        except Exception as ex:
            out.append(common.SourceResult(name, "sheet", error=common.reason(ex)))
            continue
        keep = [r for r in all_rows if since <= r["end"] and r["start"] <= until and reg.text(r["loc"])]
        out.append(common.SourceResult(name, "sheet", keep, len(all_rows)))
    return out


def main():
    """CLI: fetch the public events sheet and write the rows inside the window to a JSON file (--out).

    --since/--until give the date window (default: today plus 183 days), --year0 sets the year of the rows
    above the first separator, --region picks the location filter. Prints one status line per source and
    the total. Does not deduplicate against other sources and does not write ICS."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--since", default=dt.date.today().isoformat())
    ap.add_argument("--until", default=(dt.date.today() + dt.timedelta(days=183)).isoformat())
    ap.add_argument("--year0", type=int, default=None, help="year of the rows above the first separator")
    ap.add_argument("--region", default="bay")
    ap.add_argument("--out", default="cv_sheet.json")
    a = ap.parse_args()
    results = pull(a.since, a.until, a.region, a.year0)
    out = [r for res in results for r in res.rows]
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    for res in results:
        print(res.line())
    print(f"total {len(out)} in window {a.since}..{a.until} -> {a.out}")


if __name__ == "__main__":
    main()
