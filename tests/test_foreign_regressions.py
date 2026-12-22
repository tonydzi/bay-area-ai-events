"""Regression tests for the 8 review fixes of 2026-12-21, written by a different model family (OpenAI Codex)
than the code author (Claude), so the fix author does not grade its own work.

Each test docstring names the behavior it guards: deterministic per-row UID, series evidence from --exclude files,
same-day-only title prefix match, Luma TZID/floating times, the America/Los_Angeles VTIMEZONE, --sources registry
use by the web and sheet pullers, UTF-8 safe UID re-folding in merge_ics, and the '' / 'none' / '0' reminder rules.
Each fix was reverted one at a time (8 mutants) and at least one test here failed for every mutant.
No network: HTTP is faked per test, and conftest.py blocks any real urlopen call.
"""
import datetime as dt
import hashlib
import importlib.util
import io
import json
import re
import sys
import urllib.request
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

LA = "America/Los_Angeles"


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def row(title, start, url="", **fields):
    return {"title": title, "start": start, "end": start, "url": url, **fields}


def unfold(text):
    return re.sub(r"\r?\n[ \t]", "", text)


def assert_la_timezone(text):
    lines = unfold(text).splitlines()
    assert lines.count("BEGIN:VTIMEZONE") == 1
    assert lines.count("END:VTIMEZONE") == 1
    start = lines.index("BEGIN:VTIMEZONE")
    end = lines.index("END:VTIMEZONE")
    zone = lines[start + 1:end]
    assert f"TZID:{LA}" in zone
    for component, month, day in (("DAYLIGHT", "3", "2SU"), ("STANDARD", "11", "1SU")):
        first = zone.index(f"BEGIN:{component}")
        last = zone.index(f"END:{component}")
        rule, = [line for line in zone[first + 1:last] if line.startswith("RRULE:")]
        assert {"FREQ=YEARLY", f"BYMONTH={month}", f"BYDAY={day}"} <= set(rule[6:].split(";"))


def test_uid_uses_normalized_url_or_title_and_start():
    """Guard the 16-character SHA-1 UID based on the normalized URL or title and the start date."""
    ics = load_script("events_to_ics")
    linked = row("Weekly Builders", "2027-01-14", "https://WWW.LU.MA/Builders/?src=feed#about")
    unlinked = row("Builders' Meetup", "2027-01-14")
    for event, key in (
        (linked, "luma.com/builders|2027-01-14"),
        (unlinked, "Builders' Meetup|2027-01-14"),
    ):
        assert ics.uid_for(event) == hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def test_export_uid_is_stable_when_other_series_dates_are_added():
    """Guard stable rendered UIDs across export sizes and distinct UIDs for different series dates."""
    ics = load_script("events_to_ics")
    first = row("Weekly Builders", "2027-01-14", "https://luma.com/builders")
    second = row("Weekly Builders", "2027-01-21", first["url"])

    def rendered_uids(rows):
        return [
            line for line in unfold(ics.render(rows)).splitlines()
            if line.startswith("UID:")
        ]

    first_uid, = rendered_uids([first])
    second_uid, = rendered_uids([second])
    assert first_uid != second_uid
    assert rendered_uids([second, first]) == [second_uid, first_uid]


def test_exclude_recognizes_a_series_from_two_imported_dates(tmp_path):
    """Guard retaining a lone future series date while still dropping a moved one-off by URL."""
    ics = load_script("events_to_ics")
    series_url = "https://lu.ma/builders"
    one_off_url = "https://example.test/workshop"
    previous = tmp_path / "imported.ics"
    previous.write_text(
        ics.render([
            row("Weekly Builders", "2027-01-07", series_url),
            row("Weekly Builders", "2027-01-14", series_url),
            row("Hardware Workshop", "2027-01-14", one_off_url),
        ]),
        encoding="utf-8",
    )
    remaining = row("Weekly Builders", "2027-01-21", "https://luma.com/builders?from=feed")
    moved = row("Hardware Workshop", "2027-02-14", one_off_url)

    assert ics.dedup([remaining, moved], [previous]) == ([remaining], 1, 0)


@pytest.mark.parametrize(
    ("title", "day_offset", "duplicate"),
    [
        ("Big AI Demo Day 2027 - Livestream", -1, True),
        ("Big AI Demo Day 2027 - Livestream", 1, True),
        ("Big AI Demo Day 2027 - Livestream", 2, False),
        ("Big AI Demo Day Finals", 0, True),
        ("Big AI Demo Day Finals", -1, False),
        ("Big AI Demo Day Finals", 1, False),
    ],
)
def test_title_dedup_date_window(title, day_offset, duplicate):
    """Guard the one-day window for equal normalized titles and same-day-only matching for prefixes."""
    ics = load_script("events_to_ics")
    day = dt.date(2027, 1, 14)
    first = row("Big AI Demo Day", day.isoformat())
    second = row(title, (day + dt.timedelta(days=day_offset)).isoformat())

    expected = [first] if duplicate else [first, second]
    assert ics.dedup([first, second]) == (expected, int(duplicate), 0)


@pytest.mark.parametrize("parameter", [f";TZID={LA}", ""])
def test_luma_reads_pacific_tzid_and_floating_wall_times(parameter):
    """Guard plain DTSTART keys, retained TZID parameters, and Pacific conversion of named and floating times."""
    luma = load_script("luma_feeds_pull")
    event, = luma.events(
        "BEGIN:VEVENT\r\n"
        f"DTSTART{parameter}:20270114T180000\r\n"
        "END:VEVENT\r\n"
    )

    assert dict(event) == {"DTSTART": "20270114T180000"}
    if parameter:
        assert event.params["DTSTART"] == parameter[1:]
    converted = luma.to_row(event, "Fixture calendar")
    assert converted["start_utc"] == "20270115T020000Z"
    assert converted["start"] == "2027-01-14"


@pytest.mark.parametrize(("month", "utc_hour"), [(1, 2), (7, 1)])
def test_zone_to_utc_falls_back_to_pacific_without_zoneinfo(monkeypatch, month, utc_hour):
    """Guard Pacific winter and summer offsets when a TZID cannot be resolved and zoneinfo is unavailable."""
    monkeypatch.setitem(sys.modules, "zoneinfo", None)
    common = load_script("common")

    result = common.zone_to_utc(dt.datetime(2027, month, 14, 18), "Unknown/Calendar_Zone")
    assert result == dt.datetime(2027, month, 15, utc_hour, tzinfo=dt.timezone.utc)


@pytest.mark.parametrize("include_event", [False, True])
def test_render_includes_one_la_timezone(include_event):
    """Guard the single Los Angeles timezone and its daylight-saving rules in empty and timed exports."""
    ics = load_script("events_to_ics")
    events = [row("Evening Meetup", "2027-01-14", time="6:00PM - 7:00PM")] if include_event else []
    text = ics.render(events)

    assert_la_timezone(text)
    if include_event:
        assert f"DTSTART;TZID={LA}:20270114T180000" in text.splitlines()


def test_merge_timezones_keeps_first_block_for_each_tzid(tmp_path):
    """Guard retaining the first timezone definition per TZID while preserving distinct TZIDs."""
    merge = load_script("merge_ics")
    ics = load_script("events_to_ics")
    first = tmp_path / "first.ics"
    second = tmp_path / "second.ics"
    calendar = ics.render([])
    first.write_text(calendar, encoding="utf-8")
    second.write_text(
        calendar.replace("TZNAME:PDT", "TZNAME:Later-PDT").replace(
            "END:VCALENDAR",
            "BEGIN:VTIMEZONE\r\n"
            "TZID:Etc/UTC\r\n"
            "BEGIN:STANDARD\r\n"
            "DTSTART:19700101T000000\r\n"
            "TZOFFSETFROM:+0000\r\n"
            "TZOFFSETTO:+0000\r\n"
            "END:STANDARD\r\n"
            "END:VTIMEZONE\r\n"
            "END:VCALENDAR",
        ),
        encoding="utf-8",
    )

    zones = merge.timezones([first, second])
    assert set(zones) == {LA, "Etc/UTC"}
    assert_la_timezone(zones[LA])
    assert "TZNAME:PDT" in zones[LA].splitlines()
    assert "TZNAME:Later-PDT" not in zones[LA].splitlines()
    assert zones["Etc/UTC"].splitlines().count("BEGIN:VTIMEZONE") == 1
    assert "TZID:Etc/UTC" in zones["Etc/UTC"].splitlines()


def test_merge_cli_adds_missing_la_timezone(tmp_path, monkeypatch):
    """Guard adding a Los Angeles timezone to merged output when a retained event uses it without a definition."""
    merge = load_script("merge_ics")
    source = tmp_path / "legacy.ics"
    output = tmp_path / "merged.ics"
    source.write_bytes(
        (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"
            "BEGIN:VEVENT\r\nUID:legacy\r\n"
            f"DTSTART;TZID={LA}:20270114T180000\r\n"
            "SUMMARY:Evening Meetup\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
        ).encode("utf-8")
    )
    monkeypatch.setattr(sys, "argv", ["merge_ics.py", "--in", str(source), "--out", str(output)])

    merge.main()

    text = output.read_text(encoding="utf-8")
    assert_la_timezone(text)
    assert f"DTSTART;TZID={LA}:20270114T180000" in text.splitlines()


def test_web_feeds_reads_the_supplied_registry_on_each_call():
    """Guard reading current web feed entries from the caller's registry on every call."""
    web = load_script("web_feeds_pull")
    original = {"key": "sfai", "name": "First feed", "url": "https://feeds.example.test/first"}
    replacement = {"key": "sfai", "name": "Next feed", "url": "https://feeds.example.test/next"}
    registry = {"web_feeds": [original]}

    assert web.feeds(registry) == {"sfai": original}
    registry["web_feeds"] = [replacement]
    assert web.feeds(registry) == {"sfai": replacement}


def test_web_pull_fetches_the_supplied_feed_url(monkeypatch):
    """Guard fetching and parsing the custom web feed URL supplied through the registry."""
    web = load_script("web_feeds_pull")
    url = "https://feeds.example.test/custom.json"
    registry = {
        "regions": {"bay": {"places": ["Palo Alto"]}},
        "web_feeds": [{"key": "sfai", "name": "Custom feed", "url": url}],
    }
    payload = {
        "items": [{
            "title": "Custom Feed Meetup",
            "_event": {"starts_at": "2027-01-15T02:00:00Z", "venue_city": "Palo Alto"},
        }],
    }
    requested = []

    def fake_urlopen(request, **kwargs):
        requested.append(request.full_url)
        return io.BytesIO(json.dumps(payload).encode("utf-8"))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    result, = web.pull("2027-01-14", "2027-01-14", sources=registry, only=["sfai"])

    assert requested == [url]
    assert result.name == "Custom feed"
    assert result.status == "checked"
    event, = result.rows
    assert event["title"] == "Custom Feed Meetup"
    assert event["start"] == "2027-01-14"


def test_sheet_pull_uses_supplied_sheet_id_export_template_tabs_and_top_year(monkeypatch):
    """Guard using the supplied sheet ID, CSV URL template, tab GID and year for rows above a separator."""
    sheet = load_script("cv_sheet_pull")
    registry = {
        "regions": {"bay": {"places": ["Palo Alto"]}},
        "cerebral_valley_sheet": {
            "sheet_id": "custom-sheet",
            "csv_export": "https://docs.google.com/spreadsheets/d/{sheet_id}/export?gid={gid}&format=csv",
            "tabs": {"hack": {"gid": "987654321"}},
            "top_year": 2042,
        },
    }
    requested = []

    def fake_urlopen(request, **kwargs):
        requested.append(request.full_url)
        return io.BytesIO(
            b",Event,Date,Time,Location,URL\n"
            b",Custom Sheet Hackathon,January 14,6:00PM,Palo Alto,https://events.example.test/hack\n"
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    result, = sheet.pull("2042-01-14", "2042-01-14", sources=registry)

    assert requested == [
        "https://docs.google.com/spreadsheets/d/custom-sheet/export?gid=987654321&format=csv"
    ]
    assert result.status == "checked"
    event, = result.rows
    assert (event["kind"], event["title"], event["start"]) == (
        "hack", "Custom Sheet Hackathon", "2042-01-14",
    )


def test_reuid_refolds_an_existing_folded_unicode_uid():
    """Guard refolding a prefixed UID within 75 UTF-8 bytes per line and preserving its unfolded value."""
    merge = load_script("merge_ics")
    prefix = "a" * 67
    old_uid = "📅" * 12 + "é" * 20 + "@example.test"
    block = f"BEGIN:VEVENT\r\nUID:{old_uid[:12]}\r\n {old_uid[12:]}\r\nEND:VEVENT\r\n"

    rewritten = merge.reuid(block, prefix)

    physical_lines = rewritten.encode("utf-8").split(b"\r\n")
    assert all(len(line) <= 75 for line in physical_lines)
    assert all(line.decode("utf-8") is not None for line in physical_lines)
    assert unfold(rewritten) == f"BEGIN:VEVENT\r\nUID:{prefix}-{old_uid}\r\nEND:VEVENT\r\n"


@pytest.mark.parametrize(
    ("raw", "days", "triggers"),
    [
        ("", [], []),
        ("none", [], []),
        ("0", [0], ["TRIGGER:-P0D"]),
        ("14,0", [14, 0], ["TRIGGER:-P14D", "TRIGGER:-P0D"]),
    ],
)
def test_reminders_parse_and_render_disabled_and_zero_day_alarms(raw, days, triggers):
    """Guard disabled alarms for empty and none, and at-start alarms for zero alone or in a list."""
    ics = load_script("events_to_ics")
    reminders = ics.parse_reminders(raw)
    assert reminders == days

    lines = unfold(ics.render([row("Evening Meetup", "2027-01-14")], reminders=reminders)).splitlines()
    assert lines.count("BEGIN:VALARM") == len(triggers)
    assert lines.count("END:VALARM") == len(triggers)
    assert [line for line in lines if line.startswith("TRIGGER:")] == triggers


def test_reminders_reject_negative_days():
    """Guard rejecting a negative reminder offset even when another offset is valid."""
    ics = load_script("events_to_ics")
    with pytest.raises(ValueError):
        ics.parse_reminders("14,-1")
