"""Tests for the source registry, region/timezone helpers, merge_ics, the skill file and public-text hygiene."""
import datetime as dt
import json
import os
import re

import pytest

from conftest import ROOT, load_script

common = load_script("common")


def test_sources_json_has_required_sources():
    """Guard the registry contents promised in the README: CV sheet id, unique Luma ids, web feeds, 10 spaces."""
    src = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
    assert src["cerebral_valley_sheet"]["sheet_id"] == "1P6ut7vL-gXKbeDeh3nuPqBjoCupjIt87Sw7TnhumBSU"
    ids = [c["id"] for c in src["luma_calendars"]["calendars"]]
    assert len(ids) == len(set(ids)) >= 20 and all(i.startswith("cal-") for i in ids)
    assert {f["key"] for f in src["web_feeds"]} == {"cv", "sfai", "fcal", "devpost"}
    names = {s["name"] for s in src["community_spaces"]}
    assert names >= {"Vivarium", "AGI House", "Mox", "Frontier Tower", "The Kernel", "South Park Commons",
                     "Shack15", "Latent Space", "AI Tinkerers", "The AI Collective"}
    assert all(s["url"].startswith("https://") for s in src["community_spaces"])


def test_unknown_region_names_known_regions():
    """Guard the --region error message: it lists valid keys instead of a bare KeyError."""
    with pytest.raises(KeyError, match="bay"):
        common.region("mars")


def test_sf_region_is_narrower_than_bay():
    """Guard region selection: Palo Alto is in 'bay' but not in 'sf'."""
    assert common.region("bay").text("Palo Alto, CA")
    assert not common.region("sf").text("Palo Alto, CA")
    assert common.region("sf").text("Mission St, San Francisco, CA")


@pytest.mark.parametrize(("utc", "expected"), [
    (dt.datetime(2027, 1, 15, 2, tzinfo=dt.timezone.utc), dt.datetime(2027, 1, 14, 18)),   # PST, UTC-8
    (dt.datetime(2027, 7, 15, 2, tzinfo=dt.timezone.utc), dt.datetime(2027, 7, 14, 19)),   # PDT, UTC-7
    (dt.datetime(2027, 3, 14, 11, tzinfo=dt.timezone.utc), dt.datetime(2027, 3, 14, 4)),   # after DST start
    (dt.datetime(2027, 11, 7, 10, tzinfo=dt.timezone.utc), dt.datetime(2027, 11, 7, 2)),   # after DST end
])
def test_to_pacific_handles_dst(utc, expected):
    """Guard exact California wall time across DST changes (the old month-based guess was wrong in early March)."""
    assert common.to_pacific(utc) == expected


def test_fallback_dst_rule_matches_zoneinfo(monkeypatch):
    """Guard the stdlib fallback used when no tz database exists: it must agree with zoneinfo every 6 hours of 2027."""
    if common._LA is None:
        pytest.skip("no tz database on this host")
    real = [common.to_pacific(dt.datetime(2027, 1, 1, tzinfo=dt.timezone.utc) + dt.timedelta(hours=6 * i))
            for i in range(4 * 365)]
    monkeypatch.setattr(common, "_LA", None)
    fake = [common.to_pacific(dt.datetime(2027, 1, 1, tzinfo=dt.timezone.utc) + dt.timedelta(hours=6 * i))
            for i in range(4 * 365)]
    assert real == fake


def test_merge_ics_drops_cross_file_duplicates_but_keeps_series(tmp_path):
    """Guard merge_ics: same title +-1 day across files is merged, an '/events' series page keeps every date.

    Changed 2026-12-21 (panel round 2): the adjacent-day copy now has no URL. With two different URLs the pair
    is deliberately kept as two events (tests/test_panel_round4.py guards that side of the rule)."""
    ics = load_script("events_to_ics")
    merge = load_script("merge_ics")
    a, b = tmp_path / "a.ics", tmp_path / "b.ics"
    a.write_text(ics.render([
        {"title": "Big Demo Day 2027", "start": "2027-03-10", "end": "2027-03-10", "url": "https://x.invalid/demo"},
        {"title": "Open Lab", "start": "2027-03-04", "end": "2027-03-04", "url": "https://space.invalid/events"},
    ]), encoding="utf-8")
    b.write_text(ics.render([
        {"title": "Big Demo Day", "start": "2027-03-11", "end": "2027-03-11", "url": ""},
        {"title": "Open Lab", "start": "2027-03-11", "end": "2027-03-11", "url": "https://space.invalid/events"},
    ]), encoding="utf-8")

    out, dup = merge.merge([str(a), str(b)], "m")

    assert dup == 1
    assert len(out) == 3
    assert all(re.search(r"^UID:m-", blk, re.M) for blk in out)


def frontmatter(text):
    """Parse the simple 'key: value' YAML frontmatter of a SKILL.md."""
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert m, "SKILL.md must start with YAML frontmatter"
    return dict(line.split(": ", 1) for line in m.group(1).splitlines() if ": " in line)


def test_skill_frontmatter_follows_agent_skills_format():
    """Guard the Agent Skills contract: name equals the folder name, description is 30-400 characters."""
    path = ROOT / "skills" / "bay-area-ai-events" / "SKILL.md"
    fm = frontmatter(path.read_text(encoding="utf-8"))
    assert fm["name"] == "bay-area-ai-events"
    desc = fm["description"].strip().strip('"')
    assert 30 <= len(desc) <= 400


# Generic markers only: local paths, Google account indexes, personal emails, phones. Internal names of your own
# machines or tools must not be written into a public file, so add them at run time instead:
#   BAYAI_PRIVATE_MARKERS="name1,name2" python -m pytest
_EXTRA = [re.escape(x.strip()) for x in os.environ.get("BAYAI_PRIVATE_MARKERS", "").split(",") if x.strip()]
PRIVATE = re.compile("|".join([r"/Users/|/Volumes/|E:\\\\|\bu/\d\b|[\w.+-]+@(gmail|proton|icloud)\.com|\+1 ?\d{3}"]
                              + _EXTRA), re.I)


def test_public_files_contain_no_private_markers():
    """Guard publication hygiene: no local paths, account hints, internal machine/tool names, emails or phones."""
    hits = []
    for p in ROOT.rglob("*"):
        if ".git" in p.parts or ".pytest_cache" in p.parts or "__pycache__" in p.parts or not p.is_file():
            continue
        if p.name == "test_registry_and_skill.py":  # this file holds the patterns themselves
            continue
        for i, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if PRIVATE.search(line):
                hits.append(f"{p.relative_to(ROOT)}:{i}: {line.strip()[:80]}")
    assert hits == []
