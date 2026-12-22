#!/usr/bin/env python3
"""One command: pull every Bay Area AI event source, dedup, and write one ICS calendar file.

Usage:
  python run.py --from 2027-01-01 --to 2027-03-31 --out events.ics \
      [--exclude old.ics ...] [--reminders 14,7] [--region bay] [--json rows.json] [--only sheet,luma,web]

What it does:
  1. Runs the pullers in priority order: Cerebral Valley sheet, Luma community calendars, web feeds.
     The source list comes from sources.json (one source of truth).
  2. Degrades gracefully: a dead source prints "source X: unavailable (reason)" and the rest continues.
     Even a crash of a whole puller group is caught and reported as that group being unavailable.
  3. Dedups with events_to_ics.dedup(): junk filter, series-aware URL dedup (weekly series sharing one URL keep
     every date; a one-off URL is a duplicate at any date), near-duplicate titles within +-1 day, and the same
     checks against every --exclude ICS you imported before.
  4. Writes one ICS with the configured reminders (default 14 and 7 days before) and optionally the rows as JSON.
  5. Prints a per-source table (checked N / empty / unavailable) and a summary line.

Exit code: 0 if at least one source was read (checked or empty), 2 if every source was unavailable (the --out file
is then left unchanged) or if --from is later than --to (nothing is fetched or written), 1 on other bad input
(malformed dates, reminders, region, missing --exclude file).
Does NOT: register for events, log in anywhere, bypass bot protection, or touch your calendar account.
Python 3.9+, standard library only.
"""
import argparse
import datetime as dt
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "scripts"))

import common  # noqa: E402
import cv_sheet_pull  # noqa: E402
import events_to_ics  # noqa: E402
import luma_feeds_pull  # noqa: E402
import web_feeds_pull  # noqa: E402

GROUPS = ("sheet", "luma", "web")  # priority order: the first copy of a duplicate wins


def _group_pullers():
    """Map group -> callable(since, until, region, sources) returning [SourceResult]. Looked up at call time
    so tests can monkeypatch the modules."""
    return {
        "sheet": lambda s, u, r, src: cv_sheet_pull.pull(s, u, r, sources=src),
        "luma": lambda s, u, r, src: luma_feeds_pull.pull(s, u, r, sources=src),
        "web": lambda s, u, r, src: web_feeds_pull.pull(s, u, r, sources=src),
    }


def collect(since, until, region="bay", groups=GROUPS, sources=None, log=print):
    """Run the selected puller groups; return a flat list of SourceResult (never raises for a source failure)."""
    sources = sources or common.load_sources()
    reg = common.region(region, sources)
    pullers = _group_pullers()
    results = []
    for g in groups:
        try:
            got = pullers[g](since, until, reg, sources)
        except Exception as ex:  # a whole group crashed (bad registry entry, import-time bug): report, continue
            got = [common.SourceResult(f"{g} (all)", g, error=common.reason(ex))]
        for res in got:
            if res.status == "unavailable":
                log(res.line())
        results += got
    return results


def table(results):
    """Per-source report as text: one row per source plus a summary line."""
    w = max([len(r.name) for r in results] + [6])
    lines = [f"{'Source':<{w}}  {'Group':<5}  {'Status':<11}  {'In window':>9}  {'Total':>6}  Note",
             f"{'-' * w}  {'-' * 5}  {'-' * 11}  {'-' * 9}  {'-' * 6}  ----"]
    for r in results:
        lines.append(f"{r.name:<{w}}  {r.group:<5}  {r.status:<11}  {len(r.rows):>9}  {r.total:>6}  {r.error or ''}")
    n = {s: sum(1 for r in results if r.status == s) for s in ("checked", "empty", "unavailable")}
    lines.append(f"sources: checked {n['checked']} / empty {n['empty']} / unavailable {n['unavailable']}")
    return "\n".join(lines)


def build_parser():
    """CLI definition (kept separate so tests and --help share it)."""
    ap = argparse.ArgumentParser(description="Pull Bay Area AI events from all sources into one ICS file.")
    today = dt.date.today()
    ap.add_argument("--from", dest="since", default=today.isoformat(), help="first date, YYYY-MM-DD (default today)")
    ap.add_argument("--to", dest="until", default=(today + dt.timedelta(days=90)).isoformat(),
                    help="last date, YYYY-MM-DD (default today+90)")
    ap.add_argument("--out", default="events.ics", help="ICS file to write")
    ap.add_argument("--exclude", nargs="*", default=[], help="ICS files already imported; their events are skipped")
    ap.add_argument("--reminders", default="14,7", help="reminder days before each event, e.g. 14,7; 0 = at the start; 'none' or empty = no alarms")
    ap.add_argument("--region", default="bay", help="region key from sources.json (bay, sf)")
    ap.add_argument("--json", dest="json_out", default=None, help="also dump the deduplicated rows to this JSON file")
    ap.add_argument("--only", default=",".join(GROUPS), help="comma list of source groups: sheet,luma,web")
    ap.add_argument("--sources", default=None, help="path to an alternative sources.json")
    ap.add_argument("--prefix", default="bayai", help="UID prefix for the ICS events")
    return ap


def main(argv=None):
    """CLI entry point; returns the process exit code (see the module docstring for the codes).

    Validates all arguments first. A reversed range (--from later than --to) prints an error to stderr and
    returns 2 before any source is fetched and without creating or changing --out."""
    a = build_parser().parse_args(argv)
    # Validate every argument before any network call: a typo must fail fast with exit code 1.
    try:
        dt.date.fromisoformat(a.since)
        dt.date.fromisoformat(a.until)
        reminders = events_to_ics.parse_reminders(a.reminders)
    except ValueError as ex:
        print(f"error: {ex}", file=sys.stderr)
        return 1
    # ISO dates compare correctly as text. A reversed window would silently produce an empty calendar.
    if a.since > a.until:
        print(f"error: --from {a.since} is later than --to {a.until}; swap the dates", file=sys.stderr)
        return 2
    groups = [g.strip() for g in a.only.split(",") if g.strip()]
    bad = [g for g in groups if g not in GROUPS]
    if bad:
        print(f"error: unknown group(s) {', '.join(bad)}; use {','.join(GROUPS)}", file=sys.stderr)
        return 1
    try:
        sources = common.load_sources(a.sources)
        common.region(a.region, sources)
        for p in a.exclude:
            with open(p, encoding="utf-8"):
                pass
    except (OSError, ValueError, KeyError) as ex:
        print(f"error: {ex}", file=sys.stderr)
        return 1
    print(f"window {a.since}..{a.until}, region {a.region}, groups {','.join(groups)}")
    results = collect(a.since, a.until, a.region, groups, sources)
    data = [r for res in results for r in res.rows]
    # If no source answered at all, keep the previous output file instead of overwriting it with an
    # empty calendar; exit code 2 tells the caller apart from a bad argument (1).
    if not any(r.status != "unavailable" for r in results):
        print(table(results))
        print(f"every source unavailable: {a.out} left unchanged", file=sys.stderr)
        return 2
    rows, dup, junk = events_to_ics.dedup(data, a.exclude)
    rows.sort(key=lambda r: (r["start"], r.get("start_utc") or "", r["title"]))
    events_to_ics.write(a.out, events_to_ics.render(rows, a.prefix, reminders))
    if a.json_out:
        with open(a.json_out, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=1)
    print()
    print(table(results))
    print(f"rows {len(data)}, duplicates removed {dup}, junk removed {junk}, written {len(rows)} -> {a.out}"
          + (f" (+ {a.json_out})" if a.json_out else ""))
    reminder_text = ", ".join(f"{d}d" for d in reminders) or "none"
    print(f"reminders: {reminder_text}. Import into a separate Google Calendar: Settings > Import & export > Import.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
