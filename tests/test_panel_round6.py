"""Same-day sessions across time formats (issue #1): sheet text, TZID wall time and UTC starts are comparable.

Test bodies were written by Codex; this header was added for the docs check."""
import sys, pathlib

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import events_to_ics as ics
import merge_ics


PACIFIC = "America/Los_Angeles"
TITLE = "Applied AI Engineering Summit"
SHEET_TIME = "10:00AM - 1:00PM"
SHEET_URL = "https://cerebralvalley.ai/morning-session"
LUMA_URL = "https://lu.ma/engineering-summit"


@pytest.fixture(params=[
    pytest.param(("2027-07-14", 7), id="summer-PDT"),
    pytest.param(("2027-01-14", 8), id="winter-PST"),
])
def season(request):
    return request.param


def utc_start(season, hour, minute=0):
    day, offset = season
    return f"{day.replace('-', '')}T{hour + offset:02d}{minute:02d}00Z"


def event_row(day, source, url, time=""):
    return {
        "kind": "event",
        "start": day,
        "end": day,
        "title": TITLE,
        "time": time,
        "loc": "San Francisco",
        "url": url,
        "source": source,
    }


@pytest.fixture(params=[
    pytest.param((14, 0, SHEET_TIME, SHEET_URL, 0), id="four-hours-apart"),
    pytest.param((12, 0, SHEET_TIME, SHEET_URL, 0), id="exactly-two-hours-apart"),
    pytest.param((11, 59, SHEET_TIME, SHEET_URL, 1), id="just-under-two-hours"),
    pytest.param((10, 0, SHEET_TIME, SHEET_URL, 1), id="same-start"),
    pytest.param((14, 0, "Time TBD", SHEET_URL, 1), id="unreadable-sheet-time"),
    pytest.param((14, 0, SHEET_TIME, "", 1), id="missing-sheet-link"),
])
def event_pair(season, request):
    hour, minute, sheet_time, sheet_url, duplicates = request.param
    day, _ = season
    sheet = event_row(day, "Cerebral Valley", sheet_url, sheet_time)
    luma = event_row(day, "Luma", LUMA_URL)
    luma["start_utc"] = utc_start(season, hour, minute)
    return sheet, luma, duplicates


def render_file(path, row):
    path.write_bytes(ics.render([row]).encode("utf-8"))
    return path


def test_exact_start_converts_pacific_wall_time(season):
    """Guard against leaving a TZID start as wall time or using one offset year-round."""
    day, _ = season
    wall_time = f"{day.replace('-', '')}T100000"

    assert ics.exact_start(wall_time, PACIFIC) == utc_start(season, 10)


def test_row_start_reads_pacific_sheet_time(season):
    """Guard against treating a timed Cerebral Valley row as having no exact start."""
    day, _ = season
    sheet = event_row(day, "Cerebral Valley", SHEET_URL, SHEET_TIME)

    assert ics.row_start(sheet) == utc_start(season, 10)


@pytest.mark.parametrize("luma_first", [False, True], ids=["sheet-first", "luma-first"])
def test_dedup_compares_sheet_and_luma_starts(event_pair, luma_first):
    """Guard against dropping separate sessions or keeping duplicate listings in either order."""
    sheet, luma, duplicates = event_pair
    rows = [luma, sheet] if luma_first else [sheet, luma]

    assert ics.dedup(rows) == (rows[:2 - duplicates], duplicates, 0)


def test_dedup_compares_luma_start_to_excluded_sheet_event(tmp_path, event_pair):
    """Guard against treating every same-title match in an exclude file as a duplicate."""
    sheet, luma, duplicates = event_pair
    excluded = render_file(tmp_path / "imported-sheet.ics", sheet)

    expected_rows = [] if duplicates else [luma]
    assert ics.dedup([luma], [excluded]) == (expected_rows, duplicates, 0)


@pytest.mark.parametrize("luma_first", [False, True], ids=["sheet-first", "luma-first"])
def test_merge_compares_pacific_and_utc_calendar_starts(tmp_path, event_pair, luma_first):
    """Guard against misclassifying mixed TZID and UTC events or losing first-file priority."""
    sheet, luma, duplicates = event_pair
    sheet_path = render_file(tmp_path / "sheet.ics", sheet)
    luma_path = render_file(tmp_path / "luma.ics", luma)
    paths = [luma_path, sheet_path] if luma_first else [sheet_path, luma_path]
    ordered_rows = [luma, sheet] if luma_first else [sheet, luma]

    blocks, actual_duplicates = merge_ics.merge(paths)

    assert actual_duplicates == duplicates
    assert [merge_ics.field(block, "URL") for block in blocks] == [
        row["url"] for row in ordered_rows[:2 - duplicates]
    ]
