#!/usr/bin/env python3
"""Merge JSON rows from the pullers into one deduplicated ICS file for import into Google Calendar.

Rules:
  * Every event gets the configured reminders (default 14 and 7 days before: VALARM -P14D, -P7D).
  * The description carries an auto tag (from the title), status, source, next step and the link.
  * Junk rows (placeholder / cancelled / test event) are dropped.
  * Dedup (dedup()):
      - URL, series-aware: a URL shared by several input rows is a SERIES (one page for every Thursday), so a
        row is a duplicate only if the same URL already exists within +-1 day. A URL seen in one input row is a
        ONE-OFF event: any existing copy of that URL is a duplicate at any date (organizers move dates).
        lu.ma and luma.com count as one host; query strings and fragments are ignored.
      - A URL also counts as a series when an --exclude file already holds it on 2+ different dates, so the last
        remaining date of a weekly series is not mistaken for a moved one-off after the others were imported.
      - Title: same normalized title (year and " - tail" removed, >= 12 chars) within +-1 day. +-1 day because
        feeds convert UTC to the California date differently. On an ADJACENT day the equal title counts only
        when the two URLs are equal or at least one side has no URL: two links mean two different events.
        A prefix match ("Demo Day" vs "Demo Day Finals") counts only on the SAME day, so two different events
        on adjacent days are not merged.
        On the SAME day an equal title is a duplicate unless both events have an exact start time, the times
        are 2 hours or more apart AND both have links that differ (distinct_sessions): a 10:00 and an 18:00
        session with their own pages are two events. Two sources listing one event have different links but
        the same time, so they still merge; a missing time or link keeps the old "duplicate" answer.
        Sheet times (Pacific text) and TZID wall times are converted to UTC before the comparison.
      - Both checks also run against already imported ICS files (--exclude), so re-runs add only new events.
  * UID is deterministic: sha1(normalized URL + "|" + start date), or sha1(title + "|" + start date) without a
    URL. It depends only on the row itself, never on how many rows of the current export share the URL, so a
    re-import updates instead of duplicating, and series dates get distinct UIDs (Google would otherwise merge
    them). Tradeoff: a one-off event whose date moves gets a NEW UID, so its old copy stays in the calendar until
    you delete it (the --exclude dedup still stops the moved copy from being re-added on the next run).
  * A feed event with an exact start but no known end is written with DTSTART only (no DTEND, RFC 5545 allows
    it), instead of a zero-length DTEND equal to DTSTART. An end equal to the start counts as unknown too.
  * Timed sheet rows use TZID=America/Los_Angeles, and the calendar carries the matching VTIMEZONE block.

Input: --in a.json b.json ... [--exclude old.ics ...] --out new.ics [--prefix tag] [--reminders 14,7]
Does NOT: verify dates with organizers (the status line says so) or touch any calendar account.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402  time-zone conversion lives in one place

TAGS = [
    (r"anthropic|claude|openai|codex|gemini|deepmind|\bxai\b|grok|\bmeta\b|llama|nvidia|gtc",
     "Frontier lab or vendor event: their engineers and DevRel are in the room."),
    (r"hack|build night|buildathon|\bjam\b", "Hackathon: build in public, meet engineers."),
    (r"agent|mcp|context|memory|llm|\brl\b|reinforcement|eval|paper|research|frontier",
     "Agents, LLMs and research: technical crowd."),
    (r"founder|\bvc\b|investor|pitch|capital|demo day|demo night", "Founders and investors."),
    (r"jpm|health|pharma|\bbio|clinical|drug|medic|physician|omics", "Healthcare and bio AI."),
    (r"physical ai|robot|autonom|embodied", "Physical AI and robotics."),
    (r"security|secure|safety|threat", "AI security and safety."),
    (r"engineer|devrel|platform|developer|devworld|opsworld|productworld", "Engineering audience."),
    (r"gtm|marketing|\bcmo|sales|b2b|saas|customer|\bcx\b", "Go-to-market: buyers of AI products."),
]
JUNK = re.compile(r"placeholder|\bcancel+ed\b|\btest event\b", re.I)


def why(t):
    """Auto tag from the first matching title rule (keyword guess, not a human judgement; the ICS says so)."""
    for p, x in TAGS:
        if re.search(p, t or "", re.I):
            return x
    return "General AI networking."


def nurl(u):
    """URL without scheme, www, query, fragment and trailing slash; lu.ma == luma.com."""
    u = re.sub(r"^https?://(www\.)?", "", (u or "").strip().lower()).split("?")[0].split("#")[0].rstrip("/")
    return u.replace("lu.ma/", "luma.com/")


def norm_title(t):
    """Title without year, punctuation and tail after ' - ' / ' | ': 'AI Engineer World's Fair 2027' == 'AI Engineer World's Fair'."""
    t = re.split(r"\s[-\u2013|@]\s", (t or "").lower())[0]
    return re.sub(r"[^a-z0-9]+", "", re.sub(r"\b20\d\d\b", "", t))


def links_allow_merge(url, theirs):
    """True if two same-title events on ADJACENT days may be one event, judged by their links.

    url: normalized URL of the new event ("" = none). theirs: set of normalized URLs of the event already kept
    ("" in it, an empty set or None = that event has no known URL). They may merge when at least one side has
    no URL or the URLs are equal; two different links mean two different events. Shared by near_dup() here and
    by merge_ics.merge(), so both tools apply one rule. Does not normalize: pass nurl() values."""
    theirs = theirs or {""}
    return not url or "" in theirs or url in theirs


SESSION_GAP = dt.timedelta(hours=2)  # same title, same day, starts at least this far apart = separate sessions


def start_instant(value):
    """Exact start text -> (is_utc, naive datetime), or None when there is no usable time.

    Accepts the two forms this project writes and reads: '20270115T020000Z' (UTC) and '20270114T180000' (wall
    time of a TZID). A date only ('20270114'), '' or anything else is None: the time is unknown."""
    m = re.fullmatch(r"(\d{8}T\d{6})(Z?)", (value or "").strip())
    if not m:
        return None
    try:
        return bool(m.group(2)), dt.datetime.strptime(m.group(1), "%Y%m%dT%H%M%S")
    except ValueError:  # 8+6 digits that are not a real date-time
        return None


def exact_start(value, tzid=""):
    """DTSTART text plus its TZID -> start text that can be compared: wall time in a named zone becomes UTC.

    '20270114T100000' with tzid 'America/Los_Angeles' -> '20270114T180000Z'. UTC text, a date only, text that is
    not a real time, and wall time without a zone are returned unchanged. Without this step a sheet event
    (written with TZID) and a Luma event (written in UTC) could not be compared at all (updated: 2026-12-22)."""
    t = start_instant(value)
    if t is None or t[0] or not tzid:
        return value or ""
    return common.zone_to_utc(t[1], tzid).strftime("%Y%m%dT%H%M%SZ")


def row_start(row):
    """Exact UTC start text of an input row, or "" when the row has no usable start time.

    Feed rows carry start_utc. Sheet rows carry only a Pacific time range as text ('10:00AM - 1:00PM'); it is
    read with parse_time() under the same condition render() uses: a one-day event."""
    if row.get("start_utc"):
        return row["start_utc"]
    tm = parse_time(row.get("time"))
    if not tm or row["start"] != row.get("end", row["start"]):
        return ""
    return exact_start(f"{row['start'].replace('-', '')}T{tm[0]}", LA_TZID)


def distinct_sessions(url, when, others):
    """True if a same-title event on the SAME day is a separate session from every event already kept.

    url: normalized URL of the new event; when: its exact start text (see start_instant). others: iterable of
    (normalized URL, start text) of the kept events with that title on that day.
    Separate means, against EACH kept event: both starts are known and of the same kind (both UTC or both wall
    time; a mixed pair cannot be compared), they are >= 2 hours apart, and both links exist and differ.
    Anything less (a missing time or link, equal links, closer starts, no kept events) is False, so the caller
    keeps treating the pair as one event listed twice. Shared by near_dup() and merge_ics.merge()."""
    a = start_instant(when)
    others = list(others or ())
    if not url or a is None or not others:
        return False
    for other_url, other_when in others:
        b = start_instant(other_when)
        if not other_url or other_url == url or b is None or a[0] != b[0] or abs(a[1] - b[1]) < SESSION_GAP:
            return False
    return True


def near_dup(title, start, seen, url="", seen_urls=None, start_utc="", seen_times=None):
    """True if a near-duplicate title is already seen.

    seen: {ISO date: {normalized titles}}. url: this row's URL (any form, normalized here with nurl()).
    seen_urls: {(ISO date, normalized title): {normalized URLs, "" for an event without one}} or None.
    start_utc: this row's exact start ('20270115T020000Z') or "". seen_times: {(ISO date, normalized title):
    {(normalized URL, start text)}} of the kept events, or None.

    Equal normalized titles (>= 12 chars) match on the same day, except separate sessions: both starts known,
    >= 2 hours apart and two different links (distinct_sessions(); without start_utc/seen_times, the old answer
    "duplicate" stays). On an adjacent day (+-1, feeds disagree
    on the California date) they match only when the URLs are equal after nurl() or at least one side has no
    URL: two different links are two different events, e.g. a two-evening programme with one title (review
    finding 2026-12-21). Without seen_urls, or for a title missing from it, the seen side counts as "no URL".
    A prefix match ("bigdemoday" vs "bigdemodayfinals") matches only on the same day: across adjacent days it
    merged different events of one organizer (review finding 2026-12-21)."""
    n = norm_title(title)
    if len(n) < 12:
        return False
    u = nurl(url)
    d = dt.date.fromisoformat(start)
    for k in (-1, 0, 1):
        day = (d + dt.timedelta(days=k)).isoformat()
        for m in seen.get(day, ()):
            if k == 0:
                if m == n:
                    # Same title, same day: one event listed twice, unless time AND link say "another session".
                    if not distinct_sessions(u, start_utc, (seen_times or {}).get((day, m))):
                        return True
                elif len(m) >= 12 and (m.startswith(n) or n.startswith(m)):
                    return True
            elif m == n:
                # Adjacent day: compare links. No record for the seen title means its URL is unknown -> match.
                if links_allow_merge(u, (seen_urls or {}).get((day, m))):
                    return True
    return False


def url_dup(days, start):
    """True if the same URL already exists within +-1 day of start.

    days: set of ISO dates for this URL, or None. An empty date (old ICS without DTSTART) counts as a duplicate."""
    if not days:
        return False
    d0 = dt.date.fromisoformat(start)
    for d in days:
        if not d or abs((dt.date.fromisoformat(d) - d0).days) <= 1:
            return True
    return False


def esc(s):
    """ICS text escaping. CR/CRLF become \\n too: a raw CR would end the content line early."""
    s = (s or "").replace("\r\n", "\n").replace("\r", "\n")
    return s.replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", "\\n")


def fold(line):
    """Fold an ICS line at 73 UTF-8 bytes without splitting a character."""
    out, cur = [], b""
    for ch in line:
        b = ch.encode()
        if len(cur) + len(b) > 73:
            out.append(cur.decode())
            cur = b" " + b
        else:
            cur += b
    out.append(cur.decode())
    return "\r\n".join(out)


def parse_time(raw):
    """'5:30PM - 8:30PM' (sheet time, Pacific) -> ('173000', '203000') or None."""
    m = re.match(r"(\d{1,2}):(\d{2})\s*([AP]M)\s*-\s*(\d{1,2}):(\d{2})\s*([AP]M)", (raw or "").strip(), re.I)
    if not m:
        return None

    def hm(h, mi, ap):
        return f"{int(h) % 12 + (12 if ap.upper() == 'PM' else 0):02d}{mi}00"
    return hm(*m.group(1, 2, 3)), hm(*m.group(4, 5, 6))


def existing_keys(paths):
    """Read already imported ICS files -> (urls {url: {dates}}, titles {date: {norm titles}}, title_urls,
    title_times).

    Dates matter for URLs because a weekly series shares one URL: only the same URL within +-1 day is a dup.
    title_urls is {(date, norm title): {normalized URLs of that event, "" when it has none}}; near_dup() needs
    it to tell two different same-title events on adjacent days apart. title_times is {(date, norm title):
    {(normalized URL or "", exact_start() text)}} for the same-day session rule (distinct_sessions)."""
    urls, tks, turls, ttimes = {}, {}, {}, {}
    for p in paths:
        with open(p, encoding="utf-8") as f:
            t = re.sub(r"\r?\n[ \t]", "", f.read())
        for ev in t.split("BEGIN:VEVENT")[1:]:
            s = re.search(r"^SUMMARY[^:\r\n]*:(.*?)\r?$", ev, re.M)
            d = re.search(r"^DTSTART([^:]*):(\d{8})(T\d{6}Z?)?", ev, re.M)
            day = f"{d.group(2)[:4]}-{d.group(2)[4:6]}-{d.group(2)[6:]}" if d else ""
            u = re.search(r"^URL[^:\r\n]*:(.*?)\r?$", ev, re.M)
            mine = set()  # every URL this event carries: the URL property and "Link:" lines of the description
            if u and u.group(1).strip():
                mine.add(nurl(u.group(1)))
            for m in re.finditer(r"Link: (\S+?)(\\n|\r?$)", ev, re.M):
                mine.add(nurl(m.group(1)))
            mine.discard("")
            for x in mine:
                urls.setdefault(x, set()).add(day)
            if s and day:
                n = norm_title(s.group(1).replace("\\,", ","))
                tks.setdefault(day, set()).add(n)
                turls.setdefault((day, n), set()).update(mine or {""})
                zone = re.search(r";TZID=\"?([^;\":]+)", d.group(1))
                # Date only when the event has no exact time; a TZID wall time is stored as UTC.
                when = exact_start(d.group(2) + (d.group(3) or ""), zone.group(1) if zone else "")
                ttimes.setdefault((day, n), set()).update((x, when) for x in (mine or {""}))
    return urls, tks, turls, ttimes


def dedup(data, exclude_paths=()):
    """Apply junk filter and series-aware URL + near-title dedup. Returns (kept_rows, n_dup, n_junk)."""
    urls, tks, turls, ttimes = existing_keys(exclude_paths)
    in_count = {}
    for r in data:
        k = nurl(r.get("url"))
        in_count[k] = in_count.get(k, 0) + 1
    # Series evidence from earlier imports: the same URL on 2+ different dates in the --exclude files. Without it
    # a weekly series reduced to one remaining row by --exclude looked like a one-off and was dropped at any date.
    # Taken before the loop, so rows kept in this run do not turn a one-off into a "series".
    old_series = {u for u, days in urls.items() if len({d for d in days if d}) > 1}
    rows, dup, junk = [], 0, 0
    for r in data:
        u = nurl(r.get("url"))
        if JUNK.search(r.get("title") or ""):
            junk += 1
            continue
        series = bool(u) and (in_count.get(u, 0) > 1 or u in old_series)
        if (u and (url_dup(urls.get(u), r["start"]) if series else u in urls)) or near_dup(
                r["title"], r["start"], tks, u, turls, row_start(r), ttimes):
            dup += 1
            continue
        if u:
            urls.setdefault(u, set()).add(r["start"])
        tks.setdefault(r["start"], set()).add(norm_title(r["title"]))
        # Remember the kept row's link ("" = none) so a same-title row on an adjacent day can be compared by URL.
        turls.setdefault((r["start"], norm_title(r["title"])), set()).add(u)
        ttimes.setdefault((r["start"], norm_title(r["title"])), set()).add((u, row_start(r)))
        rows.append(r)
    return rows, dup, junk


def parse_reminders(s):
    """Parse --reminders into a list of whole days before the event.

    '' or 'none' -> [] (no alarms). '14,7' -> [14, 7]. A 0 means an alarm AT the start (TRIGGER:-P0D), the same
    whether it is alone ('0' -> [0]) or in a list ('14,0' -> [14, 0]); before 2026-12-21 a lone '0' silently meant
    "no alarms" while '14,0' kept the 0. Raises ValueError on negative or non-numeric days."""
    s = (s or "").strip().lower()
    if s in ("", "none"):
        return []
    days = [int(x) for x in s.split(",") if x.strip()]
    if any(d < 0 for d in days):
        raise ValueError("reminder days must be >= 0")
    return days


# Standard VTIMEZONE for America/Los_Angeles (US rules since 2007: PDT from the 2nd Sunday of March, PST from
# the 1st Sunday of November). RFC 5545 requires a VTIMEZONE for every TZID a calendar uses; Google tolerates its
# absence, stricter clients (Outlook, some CalDAV servers) do not. merge_ics reuses this block.
LA_TZID = "America/Los_Angeles"
VTIMEZONE_LA = ["BEGIN:VTIMEZONE", f"TZID:{LA_TZID}", "X-LIC-LOCATION:America/Los_Angeles",
                "BEGIN:DAYLIGHT", "TZOFFSETFROM:-0800", "TZOFFSETTO:-0700", "TZNAME:PDT",
                "DTSTART:19700308T020000", "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU", "END:DAYLIGHT",
                "BEGIN:STANDARD", "TZOFFSETFROM:-0700", "TZOFFSETTO:-0800", "TZNAME:PST",
                "DTSTART:19701101T020000", "RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU", "END:STANDARD",
                "END:VTIMEZONE"]


def uid_for(row):
    """Deterministic 16-hex UID body for a row: sha1(normalized URL|start), or sha1(title|start) without a URL.

    Depends only on the row (not on the rest of the export), see the module docstring for the tradeoff."""
    u = nurl(row.get("url"))
    key = f"{u}|{row['start']}" if u else f"{row['title']}|{row['start']}"
    return hashlib.sha1(key.encode()).hexdigest()[:16]


def render(rows, prefix="bayai", reminders=(14, 7)):
    """Rows -> ICS text (CRLF, folded), with the America/Los_Angeles VTIMEZONE. One VALARM per reminder day.

    A row with start_utc but no end_utc (end time unknown), or with end_utc equal to start_utc (how older
    pullers filled a missing end), gets DTSTART only: no DTEND is written, because a DTEND equal to DTSTART
    claims a zero-length event. Does not validate the rows or sort them."""
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    rem_text = ", ".join(f"{d} days" for d in reminders) + " before" if reminders else "none"
    L = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Palo Alto AI Research Lab//bay-area-ai-events//EN",
         "CALSCALE:GREGORIAN", "METHOD:PUBLISH"] + VTIMEZONE_LA
    for r in rows:
        uid = uid_for(r)
        src = r.get("source") or "unknown source"
        desc = (f"Tag (auto, from title): {why(r['title'])}\n"
                f"Status: not registered. Source: {src}; date not verified with the organizer.\n"
                f"Next step: open the link, confirm the date, register if it fits your goals.\n"
                f"Link: {r.get('url', '')}\nReminders: {rem_text}.\n"
                f"source_event_key={prefix}-{uid}")
        L += ["BEGIN:VEVENT", f"UID:{prefix}-{uid}@bay-area-ai-events", f"DTSTAMP:{now}"]
        tm = parse_time(r.get("time")) if not r.get("start_utc") else None
        # Three time shapes, most precise first: exact UTC instants from the feed (DTEND only when the end
        # is known); a one-day event with a parsed local time (ends 23:59 when the end is not after the start); otherwise an all-day event,
        # where DTEND is exclusive and therefore the day after the last day.
        if r.get("start_utc"):
            end = r.get("end_utc")  # "" / missing / same as the start all mean "end unknown"
            L += [f"DTSTART:{r['start_utc']}"] + ([f"DTEND:{end}"] if end and end != r["start_utc"] else [])
        elif tm and r["start"] == r["end"]:
            d = r["start"].replace("-", "")
            st, en = tm
            L += [f"DTSTART;TZID=America/Los_Angeles:{d}T{st}",
                  f"DTEND;TZID=America/Los_Angeles:{d}T{en if en > st else '235900'}"]
        else:
            e = (dt.date.fromisoformat(r["end"]) + dt.timedelta(days=1)).strftime("%Y%m%d")
            L += [f"DTSTART;VALUE=DATE:{r['start'].replace('-', '')}", f"DTEND;VALUE=DATE:{e}"]
        L += [f"SUMMARY:{esc(r['title'])}", f"DESCRIPTION:{esc(desc)}", f"URL:{r.get('url', '')}",
              f"LOCATION:{esc(r.get('loc', ''))}", "TRANSP:TRANSPARENT"]
        for days in reminders:
            L += ["BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{esc(r['title'])}", f"TRIGGER:-P{days}D",
                  "END:VALARM"]
        L.append("END:VEVENT")
    L.append("END:VCALENDAR")
    return "\r\n".join(fold(x) for x in L) + "\r\n"


def write(path, text):
    """Write ICS text with CRLF preserved."""
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def main():
    """CLI: read event rows from JSON files (--in), deduplicate them and write one ICS file (--out).

    Rows already present in the --exclude ICS files, repeated in the input, or marked as junk
    (placeholder/cancelled) are dropped by dedup(). --prefix goes into every UID, --reminders sets the
    alarm days. Prints the counts of new, duplicate and junk rows.
    Does not fetch any feed and does not sort the rows; an invalid --reminders value raises ValueError."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--in", dest="inp", nargs="+", required=True)
    ap.add_argument("--exclude", nargs="*", default=[])
    ap.add_argument("--out", required=True)
    ap.add_argument("--prefix", default="bayai")
    ap.add_argument("--reminders", default="14,7", help="days before, comma separated; 0 = at the start; 'none' or empty = no alarms")
    a = ap.parse_args()
    data = []
    for p in a.inp:
        with open(p, encoding="utf-8") as f:
            data += json.load(f)
    rows, dup, junk = dedup(data, a.exclude)
    write(a.out, render(rows, a.prefix, parse_reminders(a.reminders)))
    print(f"{a.out}: new {len(rows)}, duplicates {dup}, junk (placeholder/cancelled) {junk}")


if __name__ == "__main__":
    main()
