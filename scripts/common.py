"""Shared helpers for the bay-area-ai-events pullers: source registry, region matching, Pacific dates.

What it does:
  * load_sources() reads sources.json (the single source registry) from the repo root or a given path.
  * Region builds a matcher from the "regions" block of sources.json: an event is in the region when its
    coordinates fall inside the region box or its address text names one of the region's places.
  * to_pacific() converts an aware UTC datetime to America/Los_Angeles wall time. It uses zoneinfo when the
    tz database is available and falls back to the US DST rule (second Sunday of March to first Sunday of
    November) otherwise, so the scripts stay stdlib-only and still work on Windows without tzdata.
  * zone_to_utc() is the reverse: wall time in a named zone (default California) -> aware UTC.
  * SourceResult is the per-source report row printed by run.py (checked / empty / unavailable).

What it does NOT do: any network access. Pullers own their HTTP calls.
"""
import datetime as dt
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
DEFAULT_SOURCES = os.path.join(REPO_ROOT, "sources.json")


def load_sources(path=None):
    """Return the parsed source registry (dict). path=None means <repo>/sources.json."""
    with open(path or DEFAULT_SOURCES, encoding="utf-8") as f:
        return json.load(f)


class Region:
    """Location filter built from one entry of sources.json "regions".

    places: plain names matched case-insensitively as substrings (\"Palo Alto\").
    patterns: extra regexes (for example a ZIP code prefix).
    geo_box: {"lat": [min, max], "lon": [min, max]} used when an event carries coordinates.
    """

    def __init__(self, key, spec):
        self.key = key
        self.label = spec.get("label", key)
        parts = [re.escape(p) for p in spec.get("places", [])] + list(spec.get("patterns", []))
        self.rx = re.compile("|".join(parts), re.I) if parts else None
        box = spec.get("geo_box") or {}
        self.lat = box.get("lat")
        self.lon = box.get("lon")

    def text(self, s):
        """True if an address/location string names a place of the region."""
        return bool(self.rx and s and self.rx.search(s))

    def geo(self, lat, lon):
        """True if the coordinates are inside the region box (False when the region has no box)."""
        if not (self.lat and self.lon):
            return False
        return self.lat[0] <= lat <= self.lat[1] and self.lon[0] <= lon <= self.lon[1]


def region(key="bay", sources=None):
    """Build the Region named key from the registry; raises KeyError with the known names if missing."""
    regs = (sources or load_sources()).get("regions", {})
    if key not in regs:
        raise KeyError(f"unknown region {key!r}; known: {', '.join(sorted(regs))}")
    return Region(key, regs[key])


try:  # zoneinfo is stdlib from 3.9 but needs a tz database (absent on some Windows installs)
    from zoneinfo import ZoneInfo
    _LA = ZoneInfo("America/Los_Angeles")
except Exception:  # pragma: no cover - depends on the host tz database
    _LA = None


def _us_dst(utc):
    """US Pacific DST rule for an aware UTC datetime (fallback when zoneinfo is unavailable)."""
    y = utc.year
    march = dt.datetime(y, 3, 8, 10, tzinfo=dt.timezone.utc)  # 2:00 PST = 10:00 UTC
    start = march + dt.timedelta(days=(6 - march.weekday()) % 7)
    nov = dt.datetime(y, 11, 1, 9, tzinfo=dt.timezone.utc)  # 2:00 PDT = 9:00 UTC
    end = nov + dt.timedelta(days=(6 - nov.weekday()) % 7)
    return start <= utc < end


def to_pacific(x):
    """Aware UTC datetime -> naive California wall-clock datetime. A date is returned unchanged."""
    if not isinstance(x, dt.datetime):
        return x
    if x.tzinfo is None:
        x = x.replace(tzinfo=dt.timezone.utc)
    if _LA is not None:
        return x.astimezone(_LA).replace(tzinfo=None)
    off = -7 if _us_dst(x.astimezone(dt.timezone.utc)) else -8
    return (x.astimezone(dt.timezone.utc) + dt.timedelta(hours=off)).replace(tzinfo=None)


def zone_to_utc(naive, tzid=None):
    """Wall-clock time in zone tzid (naive datetime) -> aware UTC datetime.

    tzid=None (floating time, RFC 5545) is read as California time: the feeds are Bay Area calendars.
    Uses zoneinfo when it knows tzid; otherwise (no tz database, or an unknown/Windows-style TZID) it falls back to
    the America/Los_Angeles rule above, which is right for every Bay Area feed seen so far. In the fallback an
    ambiguous or skipped DST hour resolves to the offset in force one hour later (rare: 1-3 AM on two nights a year)."""
    if tzid:
        try:
            from zoneinfo import ZoneInfo
            return naive.replace(tzinfo=ZoneInfo(tzid)).astimezone(dt.timezone.utc)
        except Exception:  # unknown zone name or no tz database: use the Pacific rule
            pass
    if _LA is not None:
        return naive.replace(tzinfo=_LA).astimezone(dt.timezone.utc)
    guess = (naive + dt.timedelta(hours=8)).replace(tzinfo=dt.timezone.utc)  # as if PST
    return guess - dt.timedelta(hours=1) if _us_dst(guess) else guess


def pacific_date(x):
    """California calendar date (ISO string) of a UTC datetime or a date."""
    p = to_pacific(x)
    return (p.date() if isinstance(p, dt.datetime) else p).isoformat()


class SourceResult:
    """One row of the per-source report.

    name: human source name; group: sheet | luma | web; total: rows the source returned before the
    window/region filter; rows: rows kept; error: reason string when the source could not be read.
    status is derived: "unavailable" if error, "empty" if nothing kept, otherwise "checked".
    """

    def __init__(self, name, group, rows=None, total=0, error=None):
        self.name = name
        self.group = group
        self.rows = rows or []
        self.total = total
        self.error = error

    @property
    def status(self):
        if self.error:
            return "unavailable"
        return "checked" if self.rows else "empty"

    def line(self):
        """Short human line, e.g. 'source Mox: unavailable (HTTPError: 503)'."""
        if self.error:
            return f"source {self.name}: unavailable ({self.error})"
        return f"source {self.name}: {self.status}, {len(self.rows)} in window of {self.total}"


def reason(ex):
    """Compact reason text for an exception: class name plus the first 80 chars of the message."""
    msg = str(ex).strip()
    return f"{ex.__class__.__name__}: {msg[:80]}" if msg else ex.__class__.__name__
