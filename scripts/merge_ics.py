#!/usr/bin/env python3
"""Merge several ICS files you already imported into one deduplicated calendar.

Why: after a few runs the same event (a conference, a demo day, a mixer) can sit in 3-4 files and 2-3 Google
calendars. Google cannot merge calendars, so rebuild one ICS and import it into a fresh calendar.

Input: --in ICS files in priority order (the first copy of an event wins, so put the richest file first).
Dedup: same normalized title (events_to_ics.norm_title) within +-1 day, or the same URL within +-1 day.
A URL ending in "/events" is treated as a series listing page and never dedups by itself.
Output: --out ICS. Every UID becomes <prefix>-<old uid> so Google does not reject the event as one that
already exists in the old calendar. VALARM blocks are copied unchanged.
Does NOT touch any calendar account; importing is a separate manual step.
"""
import argparse
import datetime as dt
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from events_to_ics import norm_title, nurl  # noqa: E402  one source of truth for title/url normalization


def blocks(path):
    """Yield raw VEVENT blocks (folded lines kept) from an ICS file."""
    with open(path, encoding="utf-8") as f:
        t = f.read()
    for m in re.finditer(r"BEGIN:VEVENT\r?\n.*?END:VEVENT\r?\n?", t, re.S):
        yield m.group(0)


def field(block, name):
    """Value of the first property `name` (parameters ignored) in an unfolded VEVENT block, or ''."""
    un = re.sub(r"\r?\n[ \t]", "", block)
    m = re.search(rf"^{name}[^:\r\n]*:(.*?)\r?$", un, re.M)
    return m.group(1) if m else ""


def merge(paths, prefix="merged"):
    """Return (list of re-UID'd VEVENT blocks, number of duplicates removed)."""
    seen_t, seen_u, out, dup = {}, {}, [], 0
    for p in paths:
        for b in blocks(p):
            d = field(b, "DTSTART")[:8]
            if not d:
                continue
            day = dt.date(int(d[:4]), int(d[4:6]), int(d[6:8]))
            t = norm_title(field(b, "SUMMARY").replace("\\,", ","))
            u = nurl(field(b, "URL"))
            near = [day + dt.timedelta(k) for k in (-1, 0, 1)]
            if any(t and t in seen_t.get(x, ()) for x in near) or (
                    u and not u.endswith("/events") and any(x in seen_u.get(u, ()) for x in near)):
                dup += 1
                continue
            seen_t.setdefault(day, set()).add(t)
            if u:
                seen_u.setdefault(u, set()).add(day)
            out.append(re.sub(r"^UID:", f"UID:{prefix}-", b, count=1, flags=re.M))
    return out, dup


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--in", dest="inp", nargs="+", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--prefix", default="merged")
    a = ap.parse_args()
    out, dup = merge(a.inp, a.prefix)
    head = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Palo Alto AI Research Lab//merge_ics//EN\r\n"
            "CALSCALE:GREGORIAN\r\nMETHOD:PUBLISH\r\n")
    with open(a.out, "w", encoding="utf-8", newline="") as f:
        f.write(head + "".join(x if x.endswith("\n") else x + "\r\n" for x in out) + "END:VCALENDAR\r\n")
    print(f"{a.out}: events {len(out)}, duplicates removed {dup}")


if __name__ == "__main__":
    main()
