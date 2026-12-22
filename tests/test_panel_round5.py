"""Regression tests for deduplicating same-day calendar sessions."""

from datetime import datetime

import pytest

from conftest import load_script


DAY = "2027-01-14"
TITLE = "Founders Office Hours Session"
FIRST_START = "20270114T100000Z"
LATER_START = "20270114T180000Z"
FIRST_URL = "https://luma.com/morning-session"
SECOND_URL = "https://luma.com/evening-session"
FIRST_URL_ALIAS = "https://lu.ma/morning-session/?ref=feed#details"
FIRST_KEY = "luma.com/morning-session"
SECOND_KEY = "luma.com/evening-session"


def _row(start_utc, url):
    """Build a calendar row for the shared title and date."""
    return {
        "kind": "event",
        "start": DAY,
        "end": DAY,
        "start_utc": start_utc,
        "end_utc": "",
        "title": TITLE,
        "time": "",
        "loc": "",
        "url": url,
        "source": "fixture",
    }


def _write_calendar(path, dtstart, url, uid):
    """Write a one-event calendar with the supplied DTSTART property."""
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Calendar Test Fixture//EN",
        "BEGIN:VEVENT",
        f"UID:{uid}@example.test",
        "DTSTAMP:20270101T000000Z",
        dtstart,
        f"SUMMARY:{TITLE}",
        f"URL:{url}",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(FIRST_START, (True, datetime(2027, 1, 14, 10)), id="utc"),
        pytest.param("20270114T100000", (False, datetime(2027, 1, 14, 10)), id="wall"),
        pytest.param("20270114", None, id="date-only"),
        pytest.param("", None, id="empty"),
        pytest.param(None, None, id="missing"),
        pytest.param("morning", None, id="malformed"),
        pytest.param("20270230T100000Z", None, id="invalid-date"),
    ],
)
def test_start_instant(ics, value, expected):
    """Guard against treating unknown starts as exact or confusing UTC and wall time."""
    assert ics.start_instant(value) == expected


@pytest.mark.parametrize(
    ("url", "when", "others", "expected"),
    [
        pytest.param(
            SECOND_KEY, LATER_START, [(FIRST_KEY, FIRST_START)], True, id="eight-hours"
        ),
        pytest.param(
            SECOND_KEY, "20270114T120000Z", [(FIRST_KEY, FIRST_START)], True,
            id="exactly-two-hours",
        ),
        pytest.param(
            SECOND_KEY, FIRST_START, [(FIRST_KEY, "20270114T120000Z")], True,
            id="earlier-start",
        ),
        pytest.param(
            SECOND_KEY, "20270114T115900Z", [(FIRST_KEY, FIRST_START)], False,
            id="under-two-hours",
        ),
        pytest.param(
            SECOND_KEY, FIRST_START, [(FIRST_KEY, FIRST_START)], False, id="equal-start"
        ),
        pytest.param(
            FIRST_KEY, LATER_START, [(FIRST_KEY, FIRST_START)], False, id="equal-link"
        ),
        pytest.param("", LATER_START, [(FIRST_KEY, FIRST_START)], False, id="missing-link"),
        pytest.param(SECOND_KEY, LATER_START, [("", FIRST_START)], False, id="no-prior-link"),
        pytest.param(SECOND_KEY, "", [(FIRST_KEY, FIRST_START)], False, id="missing-start"),
        pytest.param(SECOND_KEY, LATER_START, [(FIRST_KEY, "")], False, id="no-prior-start"),
        pytest.param(
            SECOND_KEY, LATER_START, [(FIRST_KEY, "20270114T100000")], False,
            id="mixed-time-kinds",
        ),
        pytest.param(
            SECOND_KEY, "20270114T180000", [(FIRST_KEY, "20270114T100000")], True,
            id="two-wall-times",
        ),
        pytest.param(SECOND_KEY, LATER_START, [], False, id="no-prior-sessions"),
        pytest.param(
            SECOND_KEY,
            LATER_START,
            [(FIRST_KEY, FIRST_START), ("luma.com/other-session", "20270114T170000Z")],
            False,
            id="must-differ-from-every-prior-session",
        ),
    ],
)
def test_distinct_sessions(ics, url, when, others, expected):
    """Guard against splitting duplicates or dropping distinct sessions at the time boundary."""
    assert ics.distinct_sessions(url, when, iter(others)) is expected


def test_near_dup_legacy_calls(ics):
    """Guard against losing same-day title deduplication for callers without start times."""
    normalized_title = "foundersofficehourssession"
    seen = {DAY: {normalized_title}}
    seen_urls = {(DAY, normalized_title): {FIRST_KEY}}
    title = "Founders Office Hours Session 2027"

    assert ics.near_dup(title, DAY, seen) is True
    assert ics.near_dup(title, DAY, seen, SECOND_URL) is True
    assert ics.near_dup(title, DAY, seen, SECOND_URL, seen_urls) is True


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        pytest.param(SECOND_URL, False, id="distinct-page"),
        pytest.param(FIRST_URL_ALIAS, True, id="alias-query-fragment-trailing-slash"),
    ],
)
def test_near_dup_normalizes_session_links(ics, url, expected):
    """Guard against dropping a separate session or splitting aliases of the same page."""
    normalized_title = "foundersofficehourssession"
    seen = {DAY: {normalized_title}}
    seen_times = {(DAY, normalized_title): {(FIRST_KEY, FIRST_START)}}

    assert ics.near_dup(
        TITLE,
        DAY,
        seen,
        url=url,
        start_utc=LATER_START,
        seen_times=seen_times,
    ) is expected


@pytest.mark.parametrize(
    ("first_start", "second_start", "first_url", "second_url", "expected_dup"),
    [
        pytest.param(FIRST_START, LATER_START, FIRST_URL, SECOND_URL, 0, id="eight-hours"),
        pytest.param(
            FIRST_START, "20270114T120000Z", FIRST_URL, SECOND_URL, 0, id="exactly-two-hours"
        ),
        pytest.param(FIRST_START, FIRST_START, FIRST_URL, SECOND_URL, 1, id="same-time"),
        pytest.param(
            FIRST_START, "20270114T115900Z", FIRST_URL, SECOND_URL, 1, id="under-two-hours"
        ),
        pytest.param("", LATER_START, FIRST_URL, SECOND_URL, 1, id="missing-first-time"),
        pytest.param(FIRST_START, "", FIRST_URL, SECOND_URL, 1, id="missing-second-time"),
        pytest.param(FIRST_START, LATER_START, "", SECOND_URL, 1, id="missing-first-link"),
        pytest.param(FIRST_START, LATER_START, FIRST_URL, "", 1, id="missing-second-link"),
        pytest.param(
            FIRST_START, LATER_START, FIRST_URL, FIRST_URL_ALIAS, 1, id="same-normalized-link"
        ),
    ],
)
def test_dedup_same_day_sessions(ics, first_start, second_start, first_url, second_url, expected_dup):
    """Guard against dropping separate sessions or keeping two copies of one session."""
    first = _row(first_start, first_url)
    second = _row(second_start, second_url)
    second["source"] = "another fixture"

    expected_rows = [first] if expected_dup else [first, second]
    assert ics.dedup([first, second]) == (expected_rows, expected_dup, 0)


@pytest.mark.parametrize(
    ("second_start", "expected_dup"),
    [
        pytest.param("20270114T220000Z", 0, id="separate-session"),
        pytest.param("20270114T180000Z", 1, id="already-imported-session"),
    ],
)
def test_dedup_with_exclude_calendar(ics, tmp_path, second_start, expected_dup):
    """Guard against losing imported start times when deduplicating against an exclude file."""
    first = _row("20270114T180000Z", FIRST_URL)
    second = _row(second_start, SECOND_URL)
    path = tmp_path / "imported.ics"
    path.write_bytes(ics.render([first], reminders=()).encode("utf-8"))

    assert ics.dedup([second], [path]) == (
        [] if expected_dup else [second],
        expected_dup,
        0,
    )


@pytest.mark.parametrize(
    ("first_dtstart", "second_dtstart", "expected_dup"),
    [
        pytest.param(
            "DTSTART:20270114T100000Z", "DTSTART:20270114T180000Z", 0, id="eight-hours"
        ),
        pytest.param(
            "DTSTART:20270114T100000Z", "DTSTART:20270114T120000Z", 0, id="exactly-two-hours"
        ),
        pytest.param(
            "DTSTART:20270114T100000Z", "DTSTART:20270114T100000Z", 1, id="same-time"
        ),
        pytest.param(
            "DTSTART;VALUE=DATE:20270114", "DTSTART;VALUE=DATE:20270114", 1, id="all-day"
        ),
        pytest.param(
            "DTSTART:20270114T180000Z",
            "DTSTART;TZID=America/Los_Angeles:20270114T100000",
            1,
            id="utc-and-wall-time",
        ),
    ],
)
def test_merge_same_day_sessions(tmp_path, first_dtstart, second_dtstart, expected_dup):
    """Guard against dropping separate timed sessions or splitting duplicates across files."""
    first_path = tmp_path / "first.ics"
    second_path = tmp_path / "second.ics"
    _write_calendar(first_path, first_dtstart, FIRST_URL, "first")
    _write_calendar(second_path, second_dtstart, SECOND_URL, "second")

    merge_ics = load_script("merge_ics")
    blocks, dup = merge_ics.merge([first_path, second_path], prefix="fixture")

    assert dup == expected_dup
    assert len(blocks) == 2 - expected_dup
    expected_urls = [FIRST_URL] if expected_dup else [FIRST_URL, SECOND_URL]
    assert [merge_ics.field(block, "URL") for block in blocks] == expected_urls
