"""Regression tests for feed end times, calendar merging, and unavailable Luma feeds."""

import io
import json
import re
import urllib.request
from urllib.parse import parse_qs, urlsplit

import pytest

from conftest import ROOT, load_script


SINCE = "2027-01-01"
UNTIL = "2027-01-31"
HTML_BODY = b"<html><body>Please sign in to continue.</body></html>"
EMPTY_CALENDAR = b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"


def _serve_calendar(monkeypatch, body):
    """Serve a fresh in-memory response for each request and record the requested URLs."""
    requested = []

    def fake_urlopen(request, timeout=None):
        """Record the URL and return the supplied body as a successful response."""
        requested.append(request.full_url)
        return io.BytesIO(body)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return requested


def _event_time_lines(calendar):
    """Read DTSTART and DTEND lines from VEVENT blocks, excluding VTIMEZONE."""
    blocks = re.findall(r"^BEGIN:VEVENT\r?\n(.*?)^END:VEVENT\r?$", calendar, re.M | re.S)
    return [
        [line for line in block.splitlines() if re.match(r"^DT(?:START|END)[:;]", line)]
        for block in blocks
    ]


def _assert_feed_end_times(ics, rows):
    """Check that the date falls back to the start and only the known end reaches ICS."""
    assert sorted(
        (row["start"], row["end"], row["start_utc"], row["end_utc"]) for row in rows
    ) == [
        ("2027-01-14", "2027-01-14", "20270115T020000Z", ""),
        ("2027-01-15", "2027-01-15", "20270116T020000Z", "20270116T040000Z"),
    ]
    assert sorted(_event_time_lines(ics.render(rows, reminders=()))) == [
        ["DTSTART:20270115T020000Z"],
        ["DTSTART:20270116T020000Z", "DTEND:20270116T040000Z"],
    ]


def _all_day_row(day, title, url):
    """Build a single-day event row for a local calendar fixture."""
    return {
        "kind": "event",
        "start": day,
        "end": day,
        "start_utc": "",
        "end_utc": "",
        "title": title,
        "time": "",
        "loc": "San Francisco",
        "url": url,
        "source": "Example calendar",
    }


def test_luma_feed_preserves_unknown_and_known_ends(monkeypatch, luma, ics):
    """Guard against Luma filling an absent DTEND or dropping an explicit end."""
    body = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:open-workshop@example.test\r\n"
        "DTSTART:20270115T020000Z\r\n"
        "SUMMARY:Open Workshop\r\n"
        "LOCATION:San Francisco\\, CA\r\n"
        "URL:https://luma.com/open-workshop\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evening-workshop@example.test\r\n"
        "DTSTART:20270116T020000Z\r\n"
        "DTEND:20270116T040000Z\r\n"
        "SUMMARY:Evening Workshop\r\n"
        "LOCATION:San Francisco\\, CA\r\n"
        "URL:https://luma.com/evening-workshop\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    ).encode("ascii")
    _serve_calendar(monkeypatch, body)

    result = luma.pull_calendar(
        "cal-example", "Example calendar", SINCE, UNTIL, luma.common.region("bay")
    )

    assert result.status == "checked"
    _assert_feed_end_times(ics, result.rows)


def test_web_feed_preserves_unknown_and_known_ends(monkeypatch, web, ics):
    """Guard against the web puller inventing an end for a missing end_at field."""
    feed = {"name": "Example feed", "url": "https://example.test/meetups.json"}
    payload = {
        "events": [
            {
                "title": "Open Workshop",
                "start_at": "2027-01-15T02:00:00Z",
                "venue": "San Francisco",
                "event_url": "https://example.test/open-workshop",
            },
            {
                "title": "Evening Workshop",
                "start_at": "2027-01-16T02:00:00Z",
                "end_at": "2027-01-16T04:00:00Z",
                "venue": "San Francisco",
                "event_url": "https://example.test/evening-workshop",
            },
        ]
    }

    def fake_get(url):
        """Return the local JSON fixture for the configured feed URL."""
        assert url == feed["url"]
        return payload

    monkeypatch.setattr(web, "get", fake_get)

    rows = web.pull_fcal(SINCE, region=web.common.region("bay"), feed=feed)

    _assert_feed_end_times(ics, rows)


def test_render_omits_end_when_legacy_row_repeats_start(ics):
    """Guard against exporting a zero-length event from a legacy row."""
    row = _all_day_row("2027-01-14", "Open Workshop", "https://example.test/open-workshop")
    row.update(start_utc="20270115T020000Z", end_utc="20270115T020000Z")

    assert _event_time_lines(ics.render([row], reminders=())) == [
        ["DTSTART:20270115T020000Z"]
    ]


@pytest.mark.parametrize(
    ("second_day", "first_url", "second_url", "duplicates"),
    [
        pytest.param(
            "2027-01-14", "https://luma.com/first", "https://luma.com/second", 1,
            id="same-day-different-links",
        ),
        pytest.param(
            "2027-01-15", "https://luma.com/first", "https://luma.com/second", 0,
            id="next-day-different-links",
        ),
        pytest.param(
            "2027-01-13", "https://luma.com/first", "https://luma.com/second", 0,
            id="previous-day-different-links",
        ),
        pytest.param(
            "2027-01-15", "https://luma.com/first/?ref=feed", "https://lu.ma/first#details", 1,
            id="next-day-equal-normalized-links",
        ),
        pytest.param(
            "2027-01-15", "", "https://luma.com/second", 1,
            id="next-day-first-link-missing",
        ),
        pytest.param(
            "2027-01-13", "https://luma.com/first", "", 1,
            id="previous-day-second-link-missing",
        ),
    ],
)
def test_merge_same_title_respects_day_and_links(
    tmp_path, ics, second_day, first_url, second_url, duplicates
):
    """Guard against collapsing adjacent events with distinct links or keeping true duplicates."""
    merge_ics = load_script("merge_ics")
    rows = [
        _all_day_row("2027-01-14", "Weekly AI Builders Meetup", first_url),
        _all_day_row(second_day, "Weekly AI Builders Meetup 2027 - Session", second_url),
    ]
    paths = [tmp_path / "first.ics", tmp_path / "second.ics"]
    for path, row in zip(paths, rows):
        path.write_bytes(ics.render([row], reminders=()).encode("utf-8"))

    blocks, dup = merge_ics.merge(paths, prefix="combined")

    assert dup == duplicates
    expected = rows[:1] if duplicates else rows
    assert [
        (merge_ics.field(block, "SUMMARY"), merge_ics.field(block, "URL"))
        for block in blocks
    ] == [(row["title"], row["url"]) for row in expected]


@pytest.mark.parametrize(
    ("body", "status"),
    [
        pytest.param(HTML_BODY, "unavailable", id="html-response"),
        pytest.param(EMPTY_CALENDAR, "empty", id="valid-empty-calendar"),
    ],
)
def test_luma_distinguishes_html_from_an_empty_calendar(monkeypatch, luma, body, status):
    """Guard against calling an HTML response empty or rejecting a valid empty calendar."""
    _serve_calendar(monkeypatch, body)

    result = luma.pull_calendar(
        "cal-example", "Example calendar", SINCE, UNTIL, luma.common.region("bay")
    )

    assert result.status == status
    assert result.rows == []
    if status == "unavailable":
        assert isinstance(result.error, str)
        assert result.error.strip()
    else:
        assert not result.error


def test_run_preserves_existing_output_when_only_source_returns_html(monkeypatch, tmp_path, ics):
    """Guard against an HTML response causing run.py to overwrite the last good calendar."""
    run = load_script("run", ROOT / "run.py")
    sources = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
    sources["luma_calendars"]["calendars"] = [
        {"id": "cal-example", "name": "Example calendar"}
    ]
    sources_path = tmp_path / "sources.json"
    sources_path.write_text(json.dumps(sources), encoding="utf-8")

    out_path = tmp_path / "events.ics"
    previous_row = _all_day_row(
        "2027-01-14", "Open Workshop", "https://example.test/open-workshop"
    )
    previous = ics.render([previous_row], reminders=()).encode("utf-8")
    out_path.write_bytes(previous)
    requested = _serve_calendar(monkeypatch, HTML_BODY)

    status = run.main([
        "--only", "luma",
        "--sources", str(sources_path),
        "--from", SINCE,
        "--to", UNTIL,
        "--out", str(out_path),
    ])

    assert [parse_qs(urlsplit(url).query).get("id") for url in requested] == [["cal-example"]]
    assert status == 2
    assert out_path.read_bytes() == previous
