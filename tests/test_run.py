"""End-to-end tests for run.py with every HTTP call routed to local fixtures (no network).

Fixture world (window 2027-01-01..2027-01-31, region bay):
  * sheet: tab "event" reads tests/fixtures/cv_sheet_events.csv (2 Bay Area rows in window of 4),
           tab "hack" fails with HTTP 503.
  * luma:  calendar cal-good reads tests/fixtures/luma_calendar.ics (weekly series x2 + one event that the sheet
           also lists, under a lu.ma URL), calendar cal-dead raises a connection error.
  * web:   foundercal returns two events (one is a near-duplicate title of a sheet row), the other feeds fail.
Expected after dedup: 5 events (both series dates kept, 2 duplicates removed).
"""
import io
import json
import re
import urllib.request
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import pytest

from conftest import FIXTURES, ROOT, load_script


@pytest.fixture
def run(monkeypatch):
    """Fresh run.py module."""
    return load_script("run", ROOT / "run.py")


@pytest.fixture
def sources_file(tmp_path):
    """A registry with the real regions and feeds but only two Luma calendars and fixture sheet tabs."""
    src = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
    src["cerebral_valley_sheet"]["tabs"] = {"event": {"gid": "111"}, "hack": {"gid": "222"}}
    src["luma_calendars"]["calendars"] = [{"id": "cal-good", "name": "Good calendar"},
                                          {"id": "cal-dead", "name": "Dead calendar"}]
    path = tmp_path / "sources.json"
    path.write_text(json.dumps(src), encoding="utf-8")
    return path


@pytest.fixture
def fake_net(monkeypatch):
    """Route urlopen by host to fixtures; unknown hosts fail like a dead feed."""
    csv_bytes = (FIXTURES / "cv_sheet_events.csv").read_bytes()
    ics_bytes = (FIXTURES / "luma_calendar.ics").read_bytes()
    fcal = {"events": [
        {"title": "Founders Breakfast", "start_at": "2027-01-15T16:00:00Z", "venue": "Palo Alto",
         "event_url": "https://foundercal.com/e/breakfast"},
        {"title": "Robotics Demo Night", "start_at": "2027-01-26T02:00:00Z", "venue": "San Francisco",
         "event_url": "https://foundercal.com/e/robotics"},
    ]}

    def urlopen(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else req
        parts = urlsplit(url)
        q = parse_qs(parts.query)
        if parts.hostname == "docs.google.com":
            if q.get("gid") == ["111"]:
                return io.BytesIO(csv_bytes)
            raise HTTPError(url, 503, "Service Unavailable", None, None)
        if parts.hostname == "api.lu.ma":
            if q.get("id") == ["cal-good"]:
                return io.BytesIO(ics_bytes)
            raise URLError("connection refused")
        if parts.hostname == "foundercal.com":
            return io.BytesIO(json.dumps(fcal).encode())
        raise URLError(f"no route to {parts.hostname}")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)


def vevents(path):
    """Unfolded VEVENT blocks of an ICS file."""
    text = re.sub(r"\r?\n[ \t]", "", path.read_text(encoding="utf-8"))
    return [b.split("END:VEVENT", 1)[0] for b in text.split("BEGIN:VEVENT")[1:]]


def base_args(tmp_path, sources_file, *extra):
    """Common CLI arguments for the fixture window."""
    return ["--from", "2027-01-01", "--to", "2027-01-31", "--out", str(tmp_path / "out.ics"),
            "--sources", str(sources_file), *extra]


def test_dead_sources_are_reported_and_the_rest_still_writes(run, fake_net, sources_file, tmp_path, capsys):
    """Guard graceful degradation: dead sources print 'source X: unavailable (reason)', live ones still reach the ICS."""
    code = run.main(base_args(tmp_path, sources_file))

    out = capsys.readouterr().out
    assert code == 0
    assert "source Cerebral Valley sheet (hack): unavailable (HTTPError" in out
    assert "source Dead calendar: unavailable (URLError" in out
    assert "source devpost.com (in-person hackathons): unavailable (URLError" in out
    titles = sorted(re.search(r"^SUMMARY:(.*)$", e, re.M).group(1) for e in vevents(tmp_path / "out.ics"))
    assert titles == ["Agent Evals Night", "Founders Breakfast", "Robotics Demo Night",
                      "Weekly Builders Night", "Weekly Builders Night"]
    assert "rows 7, duplicates removed 2, junk removed 0, written 5" in out


def test_per_source_table_counts_checked_empty_unavailable(run, fake_net, sources_file, tmp_path, capsys):
    """Guard the end-of-run table: one row per source with status and counts, plus the summary line."""
    run.main(base_args(tmp_path, sources_file))

    out = capsys.readouterr().out
    table = out[out.index("Source "):]
    row = {ln.split("  ")[0].strip(): re.split(r"\s{2,}", ln.strip()) for ln in table.splitlines()[2:]
           if not ln.startswith("sources:") and not ln.startswith("rows ") and not ln.startswith("reminders")}
    assert row["Cerebral Valley sheet (event)"][1:5] == ["sheet", "checked", "2", "4"]
    assert row["Good calendar"][1:5] == ["luma", "checked", "3", "5"]
    assert row["foundercal.com"][1:5] == ["web", "checked", "2", "2"]
    assert row["Dead calendar"][2] == "unavailable"
    # 3 checked (sheet event, good calendar, foundercal); 0 empty; 5 unavailable (hack tab, dead calendar, 3 web)
    assert "sources: checked 3 / empty 0 / unavailable 5" in out


def test_empty_source_is_reported_as_empty(run, fake_net, sources_file, tmp_path, capsys):
    """Guard the 'empty' status: a source that answered but had nothing in the window is not 'unavailable'."""
    run.main(["--from", "2027-06-01", "--to", "2027-06-30", "--out", str(tmp_path / "o.ics"),
              "--sources", str(sources_file), "--only", "luma"])

    out = capsys.readouterr().out
    assert re.search(r"Good calendar\s+luma\s+empty\s+0\s+5", out)
    assert "sources: checked 0 / empty 1 / unavailable 1" in out


@pytest.mark.parametrize(("flag", "triggers"), [("14,7", ["-P14D", "-P7D"]), ("3", ["-P3D"]), ("none", [])])
def test_reminders_flag_sets_alarms_on_every_event(run, fake_net, sources_file, tmp_path, flag, triggers):
    """Guard --reminders: every event gets exactly one VALARM per requested day, and 'none' writes no alarms."""
    run.main(base_args(tmp_path, sources_file, "--reminders", flag))

    events = vevents(tmp_path / "out.ics")
    assert events
    for e in events:
        assert re.findall(r"^TRIGGER:(.*)$", e, re.M) == triggers


def test_bad_reminders_value_exits_with_error(run, sources_file, tmp_path, capsys):
    """Guard input validation: an unparseable --reminders value exits 1 before any network call."""
    code = run.main(base_args(tmp_path, sources_file, "--reminders", "soon"))

    assert code == 1
    assert "error:" in capsys.readouterr().err


def test_json_dump_matches_ics_rows(run, fake_net, sources_file, tmp_path):
    """Guard --json: the dumped rows are the deduplicated rows written to the ICS, sorted by date."""
    dump = tmp_path / "rows.json"
    run.main(base_args(tmp_path, sources_file, "--json", str(dump)))

    rows = json.loads(dump.read_text(encoding="utf-8"))
    assert len(rows) == len(vevents(tmp_path / "out.ics")) == 5
    assert [r["start"] for r in rows] == sorted(r["start"] for r in rows)
    assert {r["source"] for r in rows} == {"Cerebral Valley sheet", "Good calendar", "foundercal.com"}


def test_exclude_skips_previously_imported_events(run, fake_net, sources_file, tmp_path, capsys):
    """Guard re-runs: passing the previous output as --exclude adds nothing new."""
    run.main(base_args(tmp_path, sources_file))
    first = tmp_path / "out.ics"
    old = tmp_path / "old.ics"
    old.write_bytes(first.read_bytes())
    capsys.readouterr()

    run.main(base_args(tmp_path, sources_file, "--exclude", str(old)))

    assert vevents(first) == []
    assert "written 0" in capsys.readouterr().out


def test_all_sources_unavailable_exits_2(run, monkeypatch, sources_file, tmp_path, capsys):
    """Guard the exit code when nothing could be read, so a scheduled run can alert instead of reporting success."""
    def down(*args, **kwargs):
        raise URLError("offline")

    monkeypatch.setattr(urllib.request, "urlopen", down)

    code = run.main(base_args(tmp_path, sources_file))

    assert code == 2
    assert "sources: checked 0 / empty 0 / unavailable" in capsys.readouterr().out


def test_crashing_puller_group_is_contained(run, fake_net, sources_file, tmp_path, monkeypatch, capsys):
    """Guard against one puller group bug (exception outside per-source handling) killing the whole run."""
    def boom(*args, **kwargs):
        raise KeyError("luma_calendars")

    monkeypatch.setattr(run.luma_feeds_pull, "pull", boom)

    code = run.main(base_args(tmp_path, sources_file))

    out = capsys.readouterr().out
    assert code == 0
    assert "source luma (all): unavailable (KeyError" in out
    assert "Robotics Demo Night" in (tmp_path / "out.ics").read_text(encoding="utf-8")
