"""Tests for series-aware URL dedup in scripts/events_to_ics.py.

Background: a dedup bug once collapsed a weekly series (every Thursday at one URL) into a single event; these
tests keep every date of a series while still dropping one-off duplicates at any date."""
import json
import re
import sys

import pytest


def run_converter(module, monkeypatch, tmp_path, rows, excluded_url, excluded_day):
    """Run the converter with a JSON input and one existing all-day event in an --exclude ICS."""
    input_path = tmp_path / "input.json"
    exclude_path = tmp_path / "existing.ics"
    output_path = tmp_path / "output.ics"
    input_path.write_text(json.dumps(rows), encoding="utf-8")
    exclude_path.write_bytes("\r\n".join([
        "BEGIN:VCALENDAR", "BEGIN:VEVENT", f"DTSTART;VALUE=DATE:{excluded_day.replace('-', '')}",
        "SUMMARY:x", f"URL:{excluded_url}", "END:VEVENT", "END:VCALENDAR", ""]).encode("utf-8"))
    monkeypatch.setattr(sys, "argv", ["events_to_ics.py", "--in", str(input_path), "--exclude", str(exclude_path),
                                      "--out", str(output_path)])
    module.main()
    return output_path.read_text(encoding="utf-8")


def test_series_excludes_only_existing_occurrence_and_keeps_distinct_uids(ics, monkeypatch, tmp_path):
    """Guard against dropping other dates of a weekly series or assigning them the same UID."""
    url = "https://vivarium.sh/events"
    rows = [{"url": url, "title": "Weekly Session", "start": d, "end": d}
            for d in ("2027-01-07", "2027-01-14", "2027-01-21")]

    calendar = run_converter(ics, monkeypatch, tmp_path, rows, url, "2027-01-14")
    events = re.findall(r"^BEGIN:VEVENT\n(.*?)^END:VEVENT$", calendar, re.M | re.S)
    assert len(events) == 2

    dates, uids = set(), set()
    for event in events:
        start_lines = re.findall(r"^DTSTART;VALUE=DATE:(\d{8})$", event, re.M)
        uid_lines = re.findall(r"^UID:\S+$", event, re.M)
        assert len(start_lines) == 1 and len(uid_lines) == 1
        dates.add(start_lines[0])
        uids.add(uid_lines[0])
    assert dates == {"20270107", "20270121"}
    assert len(uids) == 2


def test_one_off_excludes_normalized_url_on_different_date(ics, monkeypatch, tmp_path):
    """Guard against reimporting a one-off event after its date or Luma domain changes."""
    rows = [{"url": "https://luma.com/abc", "title": "One-off Meetup", "start": "2027-01-14", "end": "2027-01-14"}]

    calendar = run_converter(ics, monkeypatch, tmp_path, rows, "https://lu.ma/abc", "2027-01-20")

    assert "BEGIN:VEVENT" not in calendar.splitlines()


@pytest.mark.parametrize(
    ("days", "expected"),
    [(None, False), ({"2027-01-13"}, True), ({"2027-01-10"}, False), ({""}, True)],
    ids=["unseen-url", "one-day-apart", "four-days-apart", "missing-existing-date"],
)
def test_url_dup_date_matching(ics, days, expected):
    """Guard the one-day tolerance and the fallback for an undated existing entry."""
    assert ics.url_dup(days, "2027-01-14") is expected
