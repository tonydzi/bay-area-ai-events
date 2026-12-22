#!/usr/bin/env python3
"""Merge several ICS files you already imported into one deduplicated calendar.

Why: after a few runs the same event (a conference, a demo day, a mixer) can sit in 3-4 files and 2-3 Google
calendars. Google cannot merge calendars, so rebuild one ICS and import it into a fresh calendar.

Input: --in ICS files in priority order (the first copy of an event wins, so put the richest file first).
Dedup: same normalized title (events_to_ics.norm_title) on the same day; on an adjacent day (+-1) the equal
title counts only when the URLs are equal or one side has no URL (events_to_ics.links_allow_merge, the same
rule as the main dedup); or the same URL within +-1 day. Same title on the same day is NOT a duplicate when
both events have an exact DTSTART time 2+ hours apart and two different URLs (events_to_ics.distinct_sessions).
A URL ending in "/events" is treated as a series listing page and never dedups by itself.
Output: --out ICS. Every UID becomes <prefix>-<old uid> so Google does not reject the event as one that
already exists in the old calendar. VALARM blocks are copied unchanged. A UID line that grows past 75 octets
is re-folded (RFC 5545, UTF-8 safe). VTIMEZONE: one block per TZID is kept (the first one found in the inputs;
the standard America/Los_Angeles block if an event uses that TZID and no input carried one).
Does NOT touch any calendar account; importing is a separate manual step.
"""
import argparse
import datetime as dt
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from events_to_ics import VTIMEZONE_LA, distinct_sessions, exact_start, fold, links_allow_merge, norm_title, nurl  # noqa: E402  one source of truth


def blocks(path):
    """Yield raw VEVENT blocks (folded lines kept) from an ICS file."""
    with open(path, encoding="utf-8", newline="") as f:  # newline="" keeps CRLF, so the output stays CRLF
        t = f.read()
    for m in re.finditer(r"BEGIN:VEVENT\r?\n.*?END:VEVENT\r?\n?", t, re.S):
        yield m.group(0)


def timezones(paths):
    """Return {TZID: raw VTIMEZONE block} with the first block per TZID across the input files."""
    out = {}
    for p in paths:
        with open(p, encoding="utf-8", newline="") as f:
            t = f.read()
        for m in re.finditer(r"BEGIN:VTIMEZONE\r?\n.*?END:VTIMEZONE\r?\n?", t, re.S):
            tz = field(m.group(0), "TZID").strip()
            if tz and tz not in out:
                out[tz] = m.group(0) if m.group(0).endswith("\n") else m.group(0) + "\r\n"
    return out


def reuid(block, prefix):
    """Prefix the first UID of a VEVENT block and re-fold that property to <= 75 octets per line.

    The UID may already be folded in the input, so it is unfolded first; the rest of the block is untouched."""
    m = re.search(r"^UID:.*?\r?\n(?:[ \t].*?\r?\n)*", block, re.M)
    if not m:
        return block
    value = re.sub(r"\r?\n[ \t]", "", m.group(0)).rstrip("\r\n")
    return block[:m.start()] + fold(f"UID:{prefix}-{value[4:]}") + "\r\n" + block[m.end():]


def field(block, name):
    """Value of the first property `name` (parameters ignored) in an unfolded VEVENT block, or ''."""
    un = re.sub(r"\r?\n[ \t]", "", block)
    m = re.search(rf"^{name}[^:\r\n]*:(.*?)\r?$", un, re.M)
    return m.group(1) if m else ""


def merge(paths, prefix="merged"):
    """Return (list of re-UID'd VEVENT blocks, number of duplicates removed).

    A block is a duplicate when an earlier block has the same normalized title on the same day (unless the two
    are separate sessions: exact start times 2+ hours apart and two different URLs), or on an
    adjacent day with compatible links (equal URLs, or a URL missing on either side), or the same non-listing
    URL within +-1 day. Different URLs + equal title on adjacent days are two events and both stay.
    Skips blocks without DTSTART; does not compare descriptions or locations."""
    # seen_t: day -> {normalized title: URLs of the kept events}; seen_u: normalized URL -> days. Both are
    # checked within +-1 day, because feeds convert UTC to a local date differently. The first file wins.
    # seen_s: (day, title) -> {(URL, exact_start() text)} of the kept events, for the same-day session rule.
    seen_t, seen_u, seen_s, out, dup = {}, {}, {}, [], 0
    for p in paths:
        for b in blocks(p):
            when = field(b, "DTSTART").strip()
            d = when[:8]
            if not d:
                continue
            day = dt.date(int(d[:4]), int(d[4:6]), int(d[6:8]))
            t = norm_title(field(b, "SUMMARY").replace("\\,", ","))
            u = nurl(field(b, "URL"))
            near = [day + dt.timedelta(k) for k in (-1, 0, 1)]
            # Compare starts in UTC: one file may write TZID wall time and another UTC for the same evening.
            zone = re.search(r"^DTSTART[^:\r\n]*;TZID=\"?([^;\":\r\n]+)", re.sub(r"\r?\n[ \t]", "", b), re.M)
            when = exact_start(when, zone.group(1) if zone else "")
            # Title rule: the same day always matches; an adjacent day only when the links do not contradict.
            same_title = bool(t) and any(
                t in seen_t.get(x, {}) and (
                    not distinct_sessions(u, when, seen_s.get((x, t))) if x == day
                    else links_allow_merge(u, seen_t[x][t])) for x in near)
            # A URL ending in /events is a shared listing page for many events, so it never proves a duplicate.
            if same_title or (
                    u and not u.endswith("/events") and any(x in seen_u.get(u, ()) for x in near)):
                dup += 1
                continue
            seen_t.setdefault(day, {}).setdefault(t, set()).add(u)
            seen_s.setdefault((day, t), set()).add((u, when))
            if u:
                seen_u.setdefault(u, set()).add(day)
            out.append(reuid(b, prefix))
    return out, dup


def main():
    """CLI: merge the VEVENTs of several ICS files (--in) into one calendar (--out), dropping repeats.

    Earlier input files win over later ones. Every kept event gets `--prefix-` in front of its UID, and the
    VTIMEZONE blocks found in the inputs are carried over once per TZID. Prints the kept and dropped counts.
    Does not fetch anything, does not validate the events and skips VEVENTs without DTSTART."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--in", dest="inp", nargs="+", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--prefix", default="merged")
    a = ap.parse_args()
    out, dup = merge(a.inp, a.prefix)
    head = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Palo Alto AI Research Lab//merge_ics//EN\r\n"
            "CALSCALE:GREGORIAN\r\nMETHOD:PUBLISH\r\n")
    tzs = timezones(a.inp)
    # Events that reference the Los Angeles zone need its definition in the same file; add the built-in
    # one when no input supplied it, otherwise some calendar apps read those times as floating.
    if "America/Los_Angeles" not in tzs and any("TZID=America/Los_Angeles" in b for b in out):
        tzs["America/Los_Angeles"] = "\r\n".join(VTIMEZONE_LA) + "\r\n"
    head += "".join(tzs.values())
    with open(a.out, "w", encoding="utf-8", newline="") as f:
        f.write(head + "".join(x if x.endswith("\n") else x + "\r\n" for x in out) + "END:VCALENDAR\r\n")
    print(f"{a.out}: events {len(out)}, duplicates removed {dup}")


if __name__ == "__main__":
    main()
