# bay-area-ai-events

The Bay Area has hundreds of AI events a quarter, spread across a Google Sheet, 20+ Luma calendars and community sites.
This tool pulls them all into one calendar.

One command pulls every source, removes duplicates and writes a single `.ics` file. You import that file into
Google Calendar, Outlook or Apple Calendar. It also ships as an agent skill, so Claude Code, Codex, Cursor or Gemini CLI can find events,
rank them against your goals and hand you the calendar file.

- Python 3.9+, standard library only, no API keys, no logins.
- A dead source does not stop the run. It is reported by name with the reason.
- Re-runs add only new events (`--exclude` your earlier imports).

## Quickstart

```sh
git clone https://github.com/tonydzi/bay-area-ai-events
cd bay-area-ai-events
python run.py --from 2027-01-01 --to 2027-03-31 --out events.ics
```

Then in Google Calendar: create a new calendar (Settings → Add calendar → Create new calendar), and
Settings → Import & export → Import → `events.ics` → choose that new calendar. A separate calendar lets you
hide or remove the whole batch in one click.

Options:

| Flag | Meaning |
|---|---|
| `--from`, `--to` | Date window, inclusive (default: today to today+90) |
| `--out events.ics` | Calendar file to write |
| `--exclude old.ics ...` | ICS files you already imported; their events are skipped (series-aware) |
| `--reminders 14,7` | Reminder days before each event (default 14 and 7); `none` for no alarms |
| `--region bay` | `bay` (whole Bay Area, default) or `sf` (San Francisco city); defined in `sources.json` |
| `--json rows.json` | Also dump the deduplicated rows for ranking or your own scripts |
| `--only sheet,luma,web` | Run only some source groups |

At the end you get a per-source table:

```
Source                          Group  Status       In window   Total  Note
Cerebral Valley sheet (event)   sheet  checked              N       N
Mox (luma.com/mox)              luma   empty                0       N
devpost.com (in-person ...)     web    unavailable          0       0  HTTPError: ...
sources: checked N / empty N / unavailable N
```

Exit code is 0 if at least one source was read and 2 if every source was unavailable.

## Sources

All sources live in [`sources.json`](sources.json). Every puller reads that file. To add a Luma calendar, add one line.

| Group | Source | How it is read |
|---|---|---|
| sheet | Cerebral Valley public Google Sheet (`1P6ut7vL-gXKbeDeh3nuPqBjoCupjIt87Sw7TnhumBSU`), events and hackathons tabs | CSV export, no login |
| luma | 22 community calendars: Bond AI, AI Tinkerers, Frontier Tower, Latent Space, South Park Commons, Mox, The AI Collective, AGI House, SF Hackathon Collection, AI Council, Homebrew and more | Public Luma ICS feeds, no login |
| web | api.cerebralvalley.ai, sanfranciscoaievents.com (JSON Feed), foundercal.com, Devpost in-person hackathons | Public JSON endpoints, no key |
| manual | Community spaces: Vivarium, AGI House, Mox, Frontier Tower, The Kernel, South Park Commons, Shack15, Latent Space, AI Tinkerers, The AI Collective; plus cerebralvalley.ai/events, Luma discover, Partiful, Meetup, Eventbrite, vendor event pages | Listed with URLs for a human or an agent to open; not scraped |

Three of the web endpoints are undocumented. If one suddenly shows `unavailable` or 0 rows, its parser probably needs a fix.
Bot-protected pages are never bypassed.

## How dedup works

- **One-off events:** the same URL is a duplicate at any date (organizers move dates; `lu.ma` = `luma.com`).
- **Series:** when several rows share one URL (a weekly meetup page), each date is kept. A row is a duplicate only if
  the same URL is already within ±1 day.
- **Near-duplicate titles:** the same title without the year and trailing labels, within ±1 day, because feeds convert UTC to
  the California date differently.
- **Earlier imports:** the same checks run against every `--exclude` file.
- **Stable UIDs:** re-importing updates events and does not duplicate them.

## Why this exists (numbers from one real run)

- On 2026-12-21 the Cerebral Valley sheet had **180** future in-person Bay Area rows, and **145** of them were
  missing from a Luma-only search.
- Merging 4 feeds gave **462** unique events after removing **11** duplicates.
- A dedup bug that collapsed weekly series (every Thursday at one URL) into a single event was caught by tests.
  The series tests now guard against it.

## Use as an agent skill

The skill lives in [`skills/bay-area-ai-events/SKILL.md`](skills/bay-area-ai-events/SKILL.md) in the open Agent Skills
format (YAML frontmatter `name` + `description`). It covers when to use the skill, the steps, a ranking rubric (goal fit, who
attends, cost, distance, deadline), the checks to run before saying done, and the known failure modes.

- **Claude Code:** copy `skills/bay-area-ai-events` to `~/.claude/skills/` (personal) or `.claude/skills/` in a project.
- **Codex / Cursor / Gemini CLI / other agents:** copy the folder to the skills directory your agent reads, or point the agent at
  `SKILL.md` ("follow skills/bay-area-ai-events/SKILL.md").
- The skill calls `run.py`. Keep the repository checked out, or let the agent clone it.

## Other scripts

- `scripts/cv_sheet_pull.py`, `scripts/luma_feeds_pull.py`, `scripts/web_feeds_pull.py` run one source group each and write JSON.
- `scripts/events_to_ics.py` turns JSON rows into an ICS file (`--in a.json b.json --exclude old.ics --out new.ics`).
- `scripts/merge_ics.py` merges several ICS files you already imported into one deduplicated calendar.

## Tests

```sh
python -m pytest -q
```

The tests run without network: HTTP is faked with local fixtures, and any real `urlopen` call fails the test.

## License

MIT, see [LICENSE.md](LICENSE.md). Copyright 2026 Anton Dziatkovskii ([github.com/tonydzi](https://github.com/tonydzi)),
Palo Alto AI Research Lab.
