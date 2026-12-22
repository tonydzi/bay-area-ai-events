"""Regression tests for nested ICS components, deduplication, and date ranges."""

import pytest

from conftest import ROOT, load_script


TITLE = "Bay Area Robotics Workshop"
DAY = "2027-01-14"
URL = "https://luma.com/robotics-workshop"
OTHER_URL = "https://luma.com/robotics-workshop-second-session"


def make_row(day=DAY, title=TITLE, url=URL):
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
        "source": "Fixture calendar",
    }


@pytest.mark.parametrize(
    "nested_lines",
    [
        [
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            "TRIGGER:-PT15M",
            "DESCRIPTION:Reminder",
            "END:VALARM",
        ],
        [
            "BEGIN:X-OUTER",
            "BEGIN:X-INNER",
            "SUMMARY:Nested title",
            "URL:https://example.com/nested",
            "END:X-INNER",
            "DESCRIPTION:Still inside the outer component",
            "END:X-OUTER",
        ],
    ],
    ids=["alarm", "two-level-custom-component"],
)
def test_luma_ignores_nested_event_properties(luma, nested_lines):
    """Guard the event description and its Luma link against nested properties."""
    description = f"Register at {URL}"
    calendar = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "BEGIN:VEVENT",
            "DTSTART:20270115T020000Z",
            f"SUMMARY:{TITLE}",
            f"DESCRIPTION:{description}",
            *nested_lines,
            "LOCATION:San Francisco",
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ]
    )

    (event,) = luma.events(calendar)
    assert event == {
        "DTSTART": "20270115T020000Z",
        "SUMMARY": TITLE,
        "DESCRIPTION": description,
        "LOCATION": "San Francisco",
    }
    assert luma.to_row(event, "Fixture calendar")["url"] == URL


@pytest.mark.parametrize("other_day", ["2027-01-13", "2027-01-15"])
@pytest.mark.parametrize(
    ("first_url", "second_url", "duplicate"),
    [
        pytest.param(URL, OTHER_URL, False, id="different-links"),
        pytest.param(URL, "", True, id="second-link-missing"),
        pytest.param("", OTHER_URL, True, id="first-link-missing"),
        pytest.param("", "", True, id="both-links-missing"),
    ],
)
def test_dedup_adjacent_equal_titles(ics, other_day, first_url, second_url, duplicate):
    """Guard both day offsets and both sides of the missing-link rule."""
    first = make_row(url=first_url)
    second = make_row(other_day, f"{TITLE} 2027 - Evening session", second_url)

    expected = ([first], 1, 0) if duplicate else ([first, second], 0, 0)
    assert ics.dedup([first, second]) == expected


def test_near_dup_matches_normalized_links_on_adjacent_days(ics):
    """Guard link normalization in title matching independently of URL dedup."""
    normalized_title = ics.norm_title(TITLE)
    seen = {DAY: {normalized_title}}
    seen_urls = {(DAY, normalized_title): {"luma.com/robotics-workshop"}}

    assert ics.near_dup(
        TITLE,
        "2027-01-15",
        seen,
        "https://www.lu.ma/robotics-workshop/?ref=calendar#details",
        seen_urls,
    )
    assert not ics.near_dup(TITLE, "2027-01-15", seen, OTHER_URL, seen_urls)


def test_near_dup_three_argument_call_keeps_adjacent_match(ics):
    """Guard adjacent-day title matching for callers that supply no URL data."""
    seen = {DAY: {ics.norm_title(TITLE)}}

    assert ics.near_dup(f"{TITLE} 2027", "2027-01-13", seen)
    assert ics.near_dup(TITLE, "2027-01-15", seen)
    assert not ics.near_dup(TITLE, "2027-01-16", seen)


@pytest.mark.parametrize(
    ("other_day", "other_title", "duplicate"),
    [
        pytest.param(DAY, f"{TITLE} 2027", True, id="same-day-equal-title"),
        pytest.param(DAY, f"{TITLE} Finals", True, id="same-day-prefix"),
        pytest.param("2027-01-15", f"{TITLE} Finals", False, id="adjacent-day-prefix"),
    ],
)
def test_dedup_preserves_same_day_title_rules(ics, other_day, other_title, duplicate):
    """Guard same-day equal and prefix matches and keep adjacent prefixes distinct."""
    first = make_row()
    second = make_row(other_day, other_title, OTHER_URL)

    expected = ([first], 1, 0) if duplicate else ([first, second], 0, 0)
    assert ics.dedup([first, second]) == expected


@pytest.mark.parametrize(
    ("imported_url", "incoming_url", "duplicate"),
    [
        pytest.param(URL, OTHER_URL, False, id="different-links"),
        pytest.param(URL, "", True, id="incoming-link-missing"),
        pytest.param("", OTHER_URL, True, id="imported-link-missing"),
        pytest.param(
            URL,
            "https://lu.ma/robotics-workshop?ref=calendar",
            True,
            id="same-normalized-link",
        ),
    ],
)
def test_dedup_adjacent_titles_from_excluded_calendar(
    ics, tmp_path, imported_url, incoming_url, duplicate
):
    """Guard adjacent-day link rules when the first event comes from an exclude file."""
    excluded = tmp_path / "imported.ics"
    excluded.write_text(
        ics.render([make_row(url=imported_url)], reminders=()), encoding="utf-8"
    )
    incoming = make_row("2027-01-15", f"{TITLE} 2027", incoming_url)

    expected = ([], 1, 0) if duplicate else ([incoming], 0, 0)
    assert ics.dedup([incoming], exclude_paths=[excluded]) == expected


@pytest.mark.parametrize(
    "end_utc",
    [
        pytest.param(None, id="missing-key"),
        pytest.param("", id="empty-value"),
        pytest.param("20270115T033000Z", id="known-end"),
    ],
)
def test_render_timed_event_end(ics, end_utc):
    """Guard against writing a zero-length DTEND and preserve real end times."""
    row = make_row()
    row["start_utc"] = "20270115T020000Z"
    if end_utc is None:
        del row["end_utc"]
    else:
        row["end_utc"] = end_utc

    calendar = ics.render([row], reminders=())
    _, begin, after_begin = calendar.partition("BEGIN:VEVENT\r\n")
    event, end, _ = after_begin.partition("END:VEVENT\r\n")
    assert begin and end

    date_lines = [
        line for line in event.splitlines() if line.startswith(("DTSTART", "DTEND"))
    ]
    expected = ["DTSTART:20270115T020000Z"]
    if end_utc:
        expected.append(f"DTEND:{end_utc}")
    assert date_lines == expected


@pytest.mark.parametrize("existing", [False, True], ids=["new-output", "existing-output"])
def test_run_rejects_reversed_range(monkeypatch, capsys, tmp_path, existing):
    """Guard early rejection before collection or any creation or change of output."""
    run = load_script("run", ROOT / "run.py")
    output = tmp_path / "events.ics"
    original = b"previous calendar contents\r\n"
    if existing:
        output.write_bytes(original)
        original_mtime = output.stat().st_mtime_ns

    def unexpected_collect(*args, **kwargs):
        pytest.fail("A reversed date range must be rejected before collecting sources")

    monkeypatch.setattr(run, "collect", unexpected_collect)

    assert run.main(["--from", "2027-01-15", "--to", DAY, "--out", str(output)]) == 2

    stderr = capsys.readouterr().err
    assert "error:" in stderr
    assert "--from 2027-01-15" in stderr
    assert f"--to {DAY}" in stderr
    assert "later than" in stderr
    if existing:
        assert output.read_bytes() == original
        assert output.stat().st_mtime_ns == original_mtime
    else:
        assert not output.exists()


@pytest.mark.parametrize("until", [DAY, "2027-01-15"], ids=["same-day", "multi-day"])
def test_run_accepts_valid_range(monkeypatch, capsys, tmp_path, until):
    """Guard accepted single-day and multi-day ranges against overstrict validation."""
    run = load_script("run", ROOT / "run.py")
    output = tmp_path / "events.ics"
    calls = []

    def fake_collect(since, until, *args, **kwargs):
        calls.append((since, until))
        return [
            run.common.SourceResult("Fixture calendar", "luma", [make_row()], total=1)
        ]

    monkeypatch.setattr(run, "collect", fake_collect)

    assert run.main(["--from", DAY, "--to", until, "--out", str(output)]) == 0
    assert calls == [(DAY, until)]
    assert capsys.readouterr().err == ""
    lines = output.read_text(encoding="utf-8").splitlines()
    assert "BEGIN:VCALENDAR" in lines
    assert "BEGIN:VEVENT" in lines
    assert "DTSTART;VALUE=DATE:20270114" in lines
    assert f"SUMMARY:{TITLE}" in lines
