"""Tests for the Cerebral Valley sheet parser (scripts/cv_sheet_pull.py) with local CSV rows only."""
import json
import sys

import pytest


def sheet(*data_rows):
    """Build CSV rows with the preamble and header found on both tabs."""
    return [
        ["Cerebral Valley calendar"],
        ["Dates are listed in descending order"],
        ["Month", "Event", "Date", "Time (PST)", "Location", "Link"],
        *data_rows,
    ]


def event(title, date, location="San Francisco, CA"):
    """Build a six-column CSV row with a fixed time and a synthetic URL."""
    return ["", title, date, "6:00 PM", location, "https://example.invalid/event"]


def test_year_separators_close_the_named_year(cv_sheet_pull, monkeypatch):
    """Guard against putting December 31 in the year named by either separator."""
    data = sheet(
        event("Current year", "January 12"),
        ["2027", ""],
        event("Previous year", "December 31"),
        ["", "2026"],
        event("Two years back", "December 31"),
    )
    monkeypatch.setattr(cv_sheet_pull, "fetch", lambda gid: data)

    parsed = list(cv_sheet_pull.rows("event", "events", 2027))

    assert [(row["title"], row["start"], row["end"]) for row in parsed] == [
        ("Current year", "2027-01-12", "2027-01-12"),
        ("Previous year", "2026-12-31", "2026-12-31"),
        ("Two years back", "2025-12-31", "2025-12-31"),
    ]


@pytest.mark.parametrize(
    ("kind", "date", "start", "end"),
    [
        pytest.param("event", "February 9-11", "2027-02-09", "2027-02-11", id="range"),
        pytest.param("hack", "14 January", "2027-01-14", "2027-01-14", id="hackathon"),
    ],
)
def test_supported_date_formats(cv_sheet_pull, monkeypatch, kind, date, start, end):
    """Guard both ends of an event range and the hackathon tab's day-first format."""
    data = sheet(event("Sample event", date, "Palo Alto, CA"))
    monkeypatch.setattr(cv_sheet_pull, "fetch", lambda gid: data)

    [row] = cv_sheet_pull.rows(kind, "test-tab", 2027)

    assert row["kind"] == kind
    assert (row["start"], row["end"]) == (start, end)
    assert row["title"] == "Sample event"
    assert row["loc"] == "Palo Alto, CA"
    assert row["url"] == "https://example.invalid/event"


def test_invalid_date_is_skipped(cv_sheet_pull, monkeypatch):
    """Guard against an impossible date aborting iteration over later valid rows."""
    data = sheet(
        event("Impossible date", "February 30"),
        event("Valid date", "February 28"),
    )
    monkeypatch.setattr(cv_sheet_pull, "fetch", lambda gid: data)

    parsed = list(cv_sheet_pull.rows("event", "events", 2027))

    assert [(row["title"], row["start"]) for row in parsed] == [("Valid date", "2027-02-28")]


def test_missing_header_names_the_gid_fix(cv_sheet_pull, monkeypatch):
    """Guard the actionable error when a tab id points at a sheet without the 'Event' header (new-year gid change)."""
    monkeypatch.setattr(cv_sheet_pull, "fetch", lambda gid: [["something else"], ["a", "b"]])

    with pytest.raises(ValueError, match="update the gid in sources.json"):
        list(cv_sheet_pull.rows("event", "stale-gid", 2027))


def test_main_keeps_only_bay_area_events_overlapping_window(cv_sheet_pull, monkeypatch, tmp_path):
    """Guard inclusive date overlap and Bay Area filtering in the written JSON."""
    tabs = {
        "events": sheet(
            event("After window", "February 16"),
            event("Starts on upper bound", "February 15-17", "Menlo Park, CA"),
            event("Remote event", "February 13", "Remote"),
            event("Los Angeles event", "February 12", "Los Angeles, CA"),
            event("Ends on lower bound", "February 9-11", "San Jose, CA"),
            event("Before window", "February 8-10"),
        ),
        "hackathons": sheet(event("Bay Area hackathon", "14 February", "Berkeley, CA")),
    }
    output = tmp_path / "events.json"
    monkeypatch.setattr(cv_sheet_pull, "fetch", tabs.__getitem__)
    monkeypatch.setattr(cv_sheet_pull, "TABS", {"event": "events", "hack": "hackathons"})
    monkeypatch.setattr(sys, "argv", ["cv_sheet_pull.py", "--since", "2027-02-11", "--until", "2027-02-15",
                                      "--year0", "2027", "--out", str(output)])

    cv_sheet_pull.main()

    parsed = json.loads(output.read_text(encoding="utf-8"))
    assert sorted((row["title"], row["kind"], row["start"], row["end"]) for row in parsed) == [
        ("Bay Area hackathon", "hack", "2027-02-14", "2027-02-14"),
        ("Ends on lower bound", "event", "2027-02-09", "2027-02-11"),
        ("Starts on upper bound", "event", "2027-02-15", "2027-02-17"),
    ]


def test_pull_reports_failing_tab_and_keeps_the_other(cv_sheet_pull, monkeypatch):
    """Guard graceful degradation: one unreadable tab becomes 'unavailable' while the other tab is still read."""
    def fetch(gid):
        if gid == "hackathons":
            raise OSError("tab gone")
        return sheet(event("Readable", "February 12"))

    monkeypatch.setattr(cv_sheet_pull, "fetch", fetch)
    monkeypatch.setattr(cv_sheet_pull, "TABS", {"event": "events", "hack": "hackathons"})

    results = cv_sheet_pull.pull("2027-02-01", "2027-02-28", year0=2027)

    assert [(r.status, len(r.rows)) for r in results] == [("checked", 1), ("unavailable", 0)]
    assert "OSError: tab gone" in results[1].line()
