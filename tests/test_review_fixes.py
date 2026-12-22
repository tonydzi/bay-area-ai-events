"""Regression tests for bugs found in review (2026-12-21). Each test names the behavior it guards.

No network: the autouse block_network fixture in conftest.py fails any real HTTP call.
"""
import io
import json
import urllib.request
from urllib.error import URLError

import pytest

from conftest import ROOT, load_script

from test_run import base_args, fake_net, run, sources_file, vevents  # noqa: F401  reuse the run.py fixtures


def test_default_reminders_are_14_and_7_days(run, fake_net, sources_file, tmp_path):  # noqa: F811
    """Guard the documented default: without --reminders every event gets a 14-day and a 7-day alarm."""
    run.main(base_args(tmp_path, sources_file))

    events = vevents(tmp_path / "out.ics")
    assert events
    for e in events:
        assert "TRIGGER:-P14D" in e and "TRIGGER:-P7D" in e


def test_all_unavailable_keeps_previous_ics(run, monkeypatch, sources_file, tmp_path):  # noqa: F811
    """Guard against an outage wiping a good calendar: when nothing was readable the old --out file stays as is."""
    out = tmp_path / "out.ics"
    out.write_text("OLD CALENDAR", encoding="utf-8")

    def down(*args, **kwargs):
        raise URLError("offline")

    monkeypatch.setattr(urllib.request, "urlopen", down)
    assert run.main(base_args(tmp_path, sources_file)) == 2
    assert out.read_text(encoding="utf-8") == "OLD CALENDAR"


@pytest.mark.parametrize("extra", [["--region", "atlantis"], ["--exclude", "no-such-file.ics"]])
def test_bad_region_or_exclude_exits_1_without_traceback(run, sources_file, tmp_path, capsys, extra):  # noqa: F811
    """Guard input validation: an unknown region or a missing --exclude file is a one-line error, exit 1."""
    assert run.main(base_args(tmp_path, sources_file, *extra)) == 1
    assert capsys.readouterr().err.startswith("error:")


def test_esc_turns_carriage_returns_into_escaped_newlines():
    """Guard ICS structure: a raw CR inside a title or description must not reach the file."""
    ics = load_script("events_to_ics")
    assert ics.esc("a\r\nb\rc") == "a\\nb\\nc"


@pytest.mark.parametrize(("raw", "start", "end"), [
    ("Feb 27 - Mar 1", "2027-02-27", "2027-03-01"),
    ("Sept 3", "2027-09-03", "2027-09-03"),
    ("December 30 - January 2", "2027-12-30", "2028-01-02"),
])
def test_sheet_dates_abbreviations_and_year_rollover(cv_sheet_pull, raw, start, end):
    """Guard sheet date parsing: short month names work and a range across New Year ends in the next year."""
    a, b = cv_sheet_pull.dates(raw, 2027)
    assert (a.isoformat(), b.isoformat()) == (start, end)


def test_luma_all_day_dtend_is_exclusive(luma):
    """Guard RFC 5545 all-day semantics: DTEND 20270116 for DTSTART 20270115 is a one-day event on the 15th."""
    row = luma.to_row({"DTSTART": "20270115", "DTEND": "20270116", "SUMMARY": "Day"}, "x")
    assert (row["start"], row["end"]) == ("2027-01-15", "2027-01-15")


def test_merge_ics_output_is_crlf_only(tmp_path, monkeypatch):
    """Guard merge_ics line endings: every line of the merged file ends with CRLF, no bare LF."""
    merge = load_script("merge_ics")
    src = tmp_path / "a.ics"
    src.write_bytes(b"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:x\r\nDTSTART:20270115T020000Z\r\n"
                    b"SUMMARY:Agent night\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    out = tmp_path / "m.ics"
    monkeypatch.setattr("sys.argv", ["merge_ics.py", "--in", str(src), "--out", str(out)])
    merge.main()
    data = out.read_bytes()
    assert b"UID:merged-x\r\n" in data
    assert data.count(b"\n") == data.count(b"\r\n")


# ---- Codex review round 2 (2026-12-21): one test per finding, each fails on the pre-fix code. ----

def _uid(ics_text):
    """All UID values of an ICS text (unfolded)."""
    import re
    return re.findall(r"^UID:(\S+)\r?$", re.sub(r"\r?\n[ \t]", "", ics_text), re.M)


def test_uid_does_not_depend_on_other_rows_sharing_the_url(ics):
    """Finding 1: the UID of a row is the same whether its URL appears once or twice in the export, so a
    re-import after the series shrank or grew updates the event instead of duplicating it in Google."""
    a = {"title": "Weekly Lab", "start": "2027-01-07", "end": "2027-01-07", "url": "https://x.invalid/lab"}
    b = dict(a, start="2027-01-14", end="2027-01-14")
    alone = _uid(ics.render([a], reminders=()))
    together = _uid(ics.render([a, b], reminders=()))
    assert alone[0] == together[0]
    assert together[0] != together[1]


def test_last_remaining_series_date_is_kept_after_exclude(ics, tmp_path):
    """Finding 2: the old ICS holds a weekly series on 3 dates; the one new date left in the export is a series
    date, not a moved one-off, so it must be kept."""
    old = tmp_path / "old.ics"
    old.write_text(ics.render([{"title": "Weekly Lab", "start": d, "end": d, "url": "https://x.invalid/lab"}
                               for d in ("2027-01-07", "2027-01-14", "2027-01-21")], reminders=()),
                   encoding="utf-8")
    row = {"title": "Weekly Lab", "start": "2027-01-28", "end": "2027-01-28", "url": "https://x.invalid/lab"}
    kept, dup, _ = ics.dedup([row], [str(old)])
    assert (len(kept), dup) == (1, 0)


def test_one_off_previously_imported_once_still_dedups_at_other_date(ics, tmp_path):
    """Finding 2 counter-check: a URL imported once before is still a one-off; a moved date is a duplicate."""
    old = tmp_path / "old.ics"
    old.write_text(ics.render([{"title": "Summit", "start": "2027-01-07", "end": "2027-01-07",
                                "url": "https://x.invalid/summit"}], reminders=()), encoding="utf-8")
    row = {"title": "Summit", "start": "2027-02-20", "end": "2027-02-20", "url": "https://x.invalid/summit"}
    assert ics.dedup([row], [str(old)])[1] == 1


def test_title_prefix_does_not_merge_adjacent_days(ics):
    """Finding 3: 'Bay Area Demo Day' and 'Bay Area Demo Day Finals' on adjacent days are two events; equal titles one day
    apart and a prefix on the same day are still duplicates."""
    rows = [{"title": "Bay Area Demo Day", "start": "2027-03-10", "end": "2027-03-10"},
            {"title": "Bay Area Demo Day Finals", "start": "2027-03-11", "end": "2027-03-11"}]
    assert len(ics.dedup(rows)[0]) == 2
    same_day = [rows[0], dict(rows[1], start="2027-03-10", end="2027-03-10")]
    assert len(ics.dedup(same_day)[0]) == 1
    next_day_equal = [rows[0], dict(rows[0], start="2027-03-11", end="2027-03-11")]
    assert len(ics.dedup(next_day_equal)[0]) == 1


def test_luma_tzid_local_time_is_converted_to_utc(luma):
    """Finding 4: DTSTART;TZID=America/Los_Angeles:20270114T180000 is 6 PM PST = 02:00 UTC next day, not 18:00 UTC."""
    text = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nDTSTART;TZID=America/Los_Angeles:20270114T180000\r\n"
            "DTEND;TZID=America/Los_Angeles:20270114T200000\r\nSUMMARY:Night\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    [e] = list(luma.events(text))
    row = luma.to_row(e, "x")
    assert (row["start_utc"], row["end_utc"]) == ("20270115T020000Z", "20270115T040000Z")
    assert row["start"] == "2027-01-14"


def test_luma_tzid_summer_uses_daylight_offset(luma):
    """Finding 4: in July the same zone is UTC-7 (PDT)."""
    text = ("BEGIN:VEVENT\r\nDTSTART;TZID=America/Los_Angeles:20270715T180000\r\nSUMMARY:S\r\nEND:VEVENT\r\n")
    [e] = list(luma.events(text))
    assert luma.to_row(e, "x")["start_utc"] == "20270716T010000Z"


def test_zone_to_utc_fallback_rule_matches_zoneinfo(monkeypatch):
    """Finding 4: without a tz database the Pacific fallback gives the same UTC as zoneinfo (winter and summer)."""
    import datetime as dt
    common = load_script("common")
    real = [common.zone_to_utc(dt.datetime(2027, m, 14, 18), None) for m in (1, 7)]
    monkeypatch.setattr(common, "_LA", None)
    fake = [common.zone_to_utc(dt.datetime(2027, m, 14, 18), None) for m in (1, 7)]
    assert real == fake
    assert [x.hour for x in fake] == [2, 1]


def test_render_has_one_la_vtimezone_and_merge_keeps_one(ics, tmp_path, monkeypatch):
    """Finding 5: a calendar using TZID=America/Los_Angeles carries its VTIMEZONE; merging two such files keeps
    exactly one VTIMEZONE block."""
    rows = [{"title": "Sheet talk", "start": "2027-01-12", "end": "2027-01-12", "time": "5:30PM - 8:30PM",
             "url": "https://x.invalid/t"}]
    text = ics.render(rows, reminders=())
    assert "DTSTART;TZID=America/Los_Angeles:20270112T173000" in text
    assert text.count("BEGIN:VTIMEZONE") == 1 and "TZID:America/Los_Angeles" in text
    assert "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU" in text and "RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU" in text
    merge = load_script("merge_ics")
    a, b, out = tmp_path / "a.ics", tmp_path / "b.ics", tmp_path / "m.ics"
    a.write_text(text, encoding="utf-8")
    b.write_text(ics.render([dict(rows[0], title="Other talk", start="2027-02-12", end="2027-02-12",
                                  url="https://x.invalid/o")], reminders=()), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["merge_ics.py", "--in", str(a), str(b), "--out", str(out)])
    merge.main()
    merged = out.read_text(encoding="utf-8")
    assert merged.count("BEGIN:VTIMEZONE") == 1
    assert merged.count("BEGIN:VEVENT") == 2


def test_sources_registry_reaches_web_feeds_and_sheet(run, fake_net, sources_file, tmp_path, monkeypatch):  # noqa: F811
    """Finding 6: --sources must decide the web feed URLs and the sheet id, not the repo sources.json."""
    src = json.loads(sources_file.read_text(encoding="utf-8"))
    src["cerebral_valley_sheet"]["sheet_id"] = "MY-SHEET"
    for f in src["web_feeds"]:
        if f["key"] == "fcal":
            f["url"] = "https://foundercal.com/api/custom.json"
            f["name"] = "my foundercal"
    sources_file.write_text(json.dumps(src), encoding="utf-8")
    seen = []
    real = urllib.request.urlopen

    def spy(req, timeout=None):
        seen.append(req.full_url if hasattr(req, "full_url") else req)
        return real(req, timeout=timeout)

    monkeypatch.setattr(urllib.request, "urlopen", spy)
    run.main(base_args(tmp_path, sources_file))
    assert any("/d/MY-SHEET/" in u for u in seen)
    assert any(u.startswith("https://foundercal.com/api/custom.json") for u in seen)
    assert not any("1P6ut7vL" in u for u in seen)


def test_merge_refolds_long_uid_utf8_safe(tmp_path):
    """Finding 7: after the UID prefix is added, no line of the merged file exceeds 75 octets."""
    merge = load_script("merge_ics")
    uid = "é" * 36  # 72 octets of UTF-8 on one unfolded UID line before the prefix
    src = tmp_path / "a.ics"
    src.write_bytes(("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:" + uid[:30] + "\r\n " + uid[30:] +
                     "\r\nDTSTART:20270115T020000Z\r\nSUMMARY:Agent night\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
                    .encode("utf-8"))
    [blk], _ = merge.merge([str(src)], "a-rather-long-merge-prefix")
    for line in blk.encode("utf-8").split(b"\r\n"):
        assert len(line) <= 75
    assert merge.field(blk, "UID") == "a-rather-long-merge-prefix-" + uid


@pytest.mark.parametrize(("text", "expected"), [("0", [0]), ("14,0", [14, 0]), ("none", []), ("", [])])
def test_reminders_zero_means_at_start_alone_or_in_list(ics, text, expected):
    """Finding 8: '0' is an alarm at the start both alone and in a list; only '' or 'none' mean no alarms."""
    assert ics.parse_reminders(text) == expected
