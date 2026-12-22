"""Tests for the Luma and web pullers and the ICS builder, with faked HTTP only."""
import datetime as dt
import io
import json
import re
import sys
import urllib.request
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest


def test_luma_unfold(luma):
    """Guard RFC 5545 unfolding for space and tab continuations."""
    assert luma.unfold("SUMMARY:Bay Area\r\n  Builders\r\n\t Meetup\r\nLOCATION:Oakland\r\n") == [
        "SUMMARY:Bay Area Builders Meetup", "LOCATION:Oakland"]


def test_luma_events_strip_property_parameters(luma):
    """Guard parsing of parameterized VEVENT keys and values containing colons."""
    text = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
            "DTSTART;TZID=America/Los_Angeles:20270114T180000\r\n"
            "SUMMARY;LANGUAGE=en:Builders: Winter Meetup\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")

    assert list(luma.events(text)) == [{"DTSTART": "20270114T180000", "SUMMARY": "Builders: Winter Meetup"}]


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        ({"GEO": "37.77;-122.42"}, True),
        ({"LOCATION": "Palo Alto, CA"}, True),
        ({"GEO": "40.7;-74.0", "LOCATION": "New York"}, False),
        ({"LOCATION": "https://luma.com/event/evt-x"}, False),
    ],
)
def test_luma_in_bay(luma, event, expected):
    """Guard Bay Area recognition by coordinates or address and rejection of URL-only locations."""
    assert luma.in_bay(event) is expected


def test_luma_main_filters_events_and_survives_http_error(luma, monkeypatch, tmp_path, capsys):
    """Guard date and location filtering and continued processing after a failed feed."""
    feeds = tmp_path / "feeds.json"
    feeds.write_text(json.dumps({"cal-broken": "Broken feed", "cal-working": "Working feed"}), encoding="utf-8")
    out = tmp_path / "luma.json"
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0"]
    for title, day, location in [
        ("First day meetup", "20270114", "Palo Alto, CA"),
        ("Last day meetup", "20270116", "Oakland, CA"),
        ("Too early", "20270113", "Palo Alto, CA"),
        ("Too late", "20270117", "Palo Alto, CA"),
        ("Out of area", "20270115", "New York"),
        ("Online only", "20270115", "https://luma.com/event/evt-x"),
    ]:
        lines += ["BEGIN:VEVENT", f"DTSTART;VALUE=DATE:{day}", f"SUMMARY:{title}", f"LOCATION:{location}",
                  "END:VEVENT"]
    lines.append("END:VCALENDAR")
    payload = ("\r\n".join(lines) + "\r\n").encode("utf-8")
    requested = []

    def fake_urlopen(request, timeout):
        calendar_id = parse_qs(urlsplit(request.full_url).query)["id"][0]
        requested.append(calendar_id)
        if calendar_id == "cal-broken":
            raise HTTPError(request.full_url, 503, "Unavailable", None, None)
        assert calendar_id == "cal-working"
        return io.BytesIO(payload)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(sys, "argv", ["luma_feeds_pull.py", "--feeds", str(feeds), "--since", "2027-01-14",
                                      "--until", "2027-01-16", "--out", str(out)])

    luma.main()

    assert requested == ["cal-broken", "cal-working"]
    rows = json.loads(out.read_text(encoding="utf-8"))
    assert [(row["title"], row["start"], row["source"]) for row in rows] == [
        ("First day meetup", "2027-01-14", "Working feed"),
        ("Last day meetup", "2027-01-16", "Working feed"),
    ]
    assert "source Broken feed: unavailable (HTTPError" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("value", "year", "month", "day"),
    [
        ("2026-12-22T02:00:00.000Z", 2026, 12, 22),
        ("2027-01-15 02:00:00", 2027, 1, 15),
        ("2027-01-15T02:00:00+00:00", 2027, 1, 15),
    ],
)
def test_web_iso_accepts_feed_formats(web, value, year, month, day):
    """Guard parsing of UTC timestamps with milliseconds, a space, or an explicit offset."""
    assert web.iso(value) == dt.datetime(year, month, day, 2, tzinfo=dt.timezone.utc)


def test_web_row_uses_california_date(web):
    """Guard the previous-day California date while preserving the original UTC timestamp.

    Expectation changed 2026-12-21 (panel round 2): with no end from the feed, end_utc stays "" instead of
    copying the start, so the ICS writer omits DTEND; the "end" date still falls back to the start date."""
    start = dt.datetime(2027, 1, 15, 2, tzinfo=dt.timezone.utc)

    row = web.row("example.test", "Evening meetup", start, None, "Oakland", "")

    assert row["start"] == row["end"] == "2027-01-14"
    assert row["start_utc"] == "20270115T020000Z"
    assert row["end_utc"] == ""


def test_web_pull_fcal_keeps_events_from_wrapped_response(web, monkeypatch):
    """Guard extraction of FounderCal rows from its events object, including millisecond dates."""
    def fake_get(url):
        assert urlsplit(url).hostname == "foundercal.com"
        return {"events": [
            {"title": "Founder meetup", "start_at": "2026-12-22T02:00:00.000Z", "venue": "San Francisco",
             "event_url": "https://foundercal.com/founder-meetup"},
            {"title": "Weekend hackathon", "start_at": "2026-12-23T18:00:00.000Z", "type": "hackathon",
             "register_url": "https://foundercal.com/weekend-hackathon"},
        ]}

    monkeypatch.setattr(web, "get", fake_get)

    rows = web.pull_fcal("2026-12-21")

    assert [(row["title"], row["start"], row["kind"], row["url"]) for row in rows] == [
        ("Founder meetup", "2026-12-21", "event", "https://foundercal.com/founder-meetup"),
        ("Weekend hackathon", "2026-12-23", "hack", "https://foundercal.com/weekend-hackathon"),
    ]


def test_web_main_continues_after_one_puller_raises(web, monkeypatch, tmp_path, capsys):
    """Guard writing results from a later puller when the first puller fails."""
    out = tmp_path / "web.json"

    def broken_puller(since, region=None):
        raise RuntimeError("feed is down")

    def fake_get(url):
        assert urlsplit(url).hostname == "foundercal.com"
        return {"events": [{"title": "Still available", "start_at": "2027-01-15T02:00:00Z"}]}

    monkeypatch.setitem(web.PULLERS, "cv", broken_puller)
    monkeypatch.setattr(web, "get", fake_get)
    monkeypatch.setattr(sys, "argv", ["web_feeds_pull.py", "--only", "cv,fcal", "--since", "2027-01-14",
                                      "--until", "2027-01-14", "--out", str(out)])

    web.main()

    rows = json.loads(out.read_text(encoding="utf-8"))
    assert [(row["title"], row["start"], row["source"]) for row in rows] == [
        ("Still available", "2027-01-14", "foundercal.com")]
    assert "source cerebralvalley.ai API: unavailable (RuntimeError: feed is down)" in capsys.readouterr().out


@pytest.mark.parametrize(
    "title",
    [
        "AI Engineer World's Fair 2027",
        "AI Engineer World's Fair 2027 - Workshop Track",
        "AI Engineer World's Fair 2027 | Community Calendar",
    ],
)
def test_ics_norm_title_strips_year_and_tail(ics, title):
    """Guard normalization of a title with a year and optional trailing label."""
    assert ics.norm_title(title) == ics.norm_title("AI Engineer World's Fair")


@pytest.mark.parametrize(
    ("day", "expected"),
    [("2027-01-12", False), ("2027-01-14", True), ("2027-01-15", True), ("2027-01-16", True),
     ("2027-01-18", False)],
)
def test_ics_near_dup_checks_both_sides_of_date(ics, day, expected):
    """Guard matching on the same or adjacent dates and rejection three days away."""
    title = "AI Engineer World's Fair"
    seen = {"2027-01-15": {ics.norm_title(title)}}

    assert ics.near_dup(title, day, seen) is expected


def event_blocks(path):
    """Read unfolded VEVENT blocks as lists of calendar property lines."""
    text = re.sub(r"\r?\n[ \t]", "", path.read_text(encoding="utf-8"))
    return [event.split("END:VEVENT\n", 1)[0].splitlines() for event in text.split("BEGIN:VEVENT\n")[1:]]


def test_ics_main_filters_rows_and_writes_alarms_utc_and_stable_uids(ics, monkeypatch, tmp_path):
    """Guard URL-based exclusion, placeholder filtering, per-event alarms, UTC starts, and stable UIDs."""
    source = tmp_path / "rows.json"
    exclude = tmp_path / "previous.ics"
    first = tmp_path / "first.ics"
    second = tmp_path / "second.ics"
    source.write_text(json.dumps([
        {"title": "Imported from another feed", "start": "2027-01-14", "end": "2027-01-14",
         "url": "https://luma.com/already-imported"},
        {"title": "Venue Placeholder", "start": "2027-01-14", "end": "2027-01-14",
         "url": "https://luma.com/placeholder"},
        {"title": "Agent Builders Meetup", "start": "2027-01-14", "end": "2027-01-14",
         "start_utc": "20270115T020000Z", "end_utc": "20270115T030000Z", "url": "https://luma.com/agent-builders"},
        {"title": "Research Office Hours", "start": "2027-01-15", "end": "2027-01-15",
         "start_utc": "20270115T180000Z", "url": ""},
    ]), encoding="utf-8")
    # A different title and date make the URL the only link to the excluded row.
    exclude.write_text(
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:previous@example.test\r\n"
        "DTSTAMP:20261221T000000Z\r\nDTSTART;VALUE=DATE:20270120\r\nSUMMARY:Earlier listing name\r\n"
        "URL:https://lu.ma/already-imported?ref=calendar\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n", encoding="utf-8")

    class Clock(dt.datetime):
        """Give each export a different generation time without waiting."""
        current = dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc)

        @classmethod
        def now(cls, tz=None):
            """Return the chosen generation time in the requested timezone."""
            return cls.current.astimezone(tz)

    monkeypatch.setattr(ics, "dt", SimpleNamespace(datetime=Clock, date=dt.date, timedelta=dt.timedelta,
                                                   timezone=dt.timezone))

    for target in (first, second):
        monkeypatch.setattr(sys, "argv", ["events_to_ics.py", "--in", str(source), "--exclude", str(exclude),
                                          "--out", str(target)])
        ics.main()
        Clock.current += dt.timedelta(seconds=1)

    events = event_blocks(first)
    assert [([ln for ln in e if ln.startswith("SUMMARY:")], [ln for ln in e if ln.startswith("DTSTART")])
            for e in events] == [
        (["SUMMARY:Agent Builders Meetup"], ["DTSTART:20270115T020000Z"]),
        (["SUMMARY:Research Office Hours"], ["DTSTART:20270115T180000Z"]),
    ]
    for event in events:
        assert event.count("BEGIN:VALARM") == event.count("END:VALARM") == 2
        alarms = "\n".join(event).split("BEGIN:VALARM\n")[1:]
        triggers = [[ln for ln in a.split("END:VALARM", 1)[0].splitlines() if ln.startswith("TRIGGER:")]
                    for a in alarms]
        assert sorted(triggers) == [["TRIGGER:-P14D"], ["TRIGGER:-P7D"]]
        assert sum(ln.startswith("TRIGGER:") for ln in event) == 2

    uid_runs = []
    for path in (first, second):
        uids = [[ln for ln in e if ln.startswith("UID:")] for e in event_blocks(path)]
        assert len(uids) == 2
        assert all(len(lines) == 1 and lines[0] != "UID:" for lines in uids)
        assert uids[0] != uids[1]
        uid_runs.append(uids)
    assert uid_runs[0] == uid_runs[1]


def test_ics_exclude_reads_link_line_from_description(ics, tmp_path):
    """Guard dedup against our own earlier exports, which carry the event URL in a 'Link:' description line."""
    old = tmp_path / "old.ics"
    old.write_text(ics.render([{"title": "Prior Event", "start": "2027-02-01", "end": "2027-02-01",
                                "url": "https://example.invalid/prior"}]), encoding="utf-8")
    rows = [{"title": "Renamed Prior Event", "start": "2027-02-03", "end": "2027-02-03",
             "url": "https://example.invalid/prior/"}]

    kept, dup, junk = ics.dedup(rows, [str(old)])

    assert (kept, dup, junk) == ([], 1, 0)


@pytest.mark.parametrize(("text", "expected"), [("14,7", [14, 7]), ("3", [3]), ("none", []), ("", [])])
def test_ics_parse_reminders(ics, text, expected):
    """Guard the --reminders syntax: comma-separated days, 'none' or empty for no alarms."""
    assert ics.parse_reminders(text) == expected


def test_ics_parse_reminders_rejects_garbage(ics):
    """Guard that a typo in --reminders fails loudly instead of silently writing no alarms."""
    with pytest.raises(ValueError):
        ics.parse_reminders("14,soon")
