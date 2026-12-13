# R02-T006: Make checks work offline: Transportation [README.md]

`r02-t006.py` parses and validates the **Transportation** list in `README.md`. Its test suite
runs with network access disabled. Live availability checks are optional and never change a result.

## Selected entries (matched by exact URL)

| Entry | URL | Line in README.md |
|---|---|---|
| ADS-B Exchange | `https://www.adsbexchange.com/data/` | 2787 |
| Aether-X Port Congestion | `https://aether-x-oracle-production.up.railway.app/docs` | 2788 |
| AirportMiles | `https://airportmiles.com/api` | 2789 |

Matching is by URL, not name: "Aether-X Port Congestion Oracle" (line 2791) is a different entry.

## How to run

```bash
python3 tools/course_checks/r02-t006.py               # offline check of README.md
python3 tools/course_checks/r02-t006.py --json        # same result as JSON
python3 tools/course_checks/r02-t006.py --live        # optional: record page status (informational)
python3 tools/course_checks/r02-t006.py --self-test   # offline test suite, writes work/R02-T006/
```

Exit code `0` means nothing was found. `1` means a malformed row, a selected-entry problem, or a
failed self-test assertion.

## What is checked

- **Malformed rows:** not a `[Name](url)` link (`BAD_TITLE_SYNTAX`), wrong number of columns
  (`BAD_COLUMNS`), or a URL that is not http(s) or contains a space (`BAD_URL`).
- **Selected entries:** a missing field (`MISSING_FIELD:<field>`), a value outside the
  CONTRIBUTING.md vocabulary (`BAD_VALUE:<field>`), or no row with that URL (`MISSING_ENTRY`).
- **Unusual but valid URLs** (query strings, `%`-encoding, fragments, non-ASCII letters) are
  kept exactly as written.
- **Fenced code blocks** are skipped.

## Known finding in the current README (reported, not changed)

Line 2857 (`Transport for Finland`) has a space before the closing bracket of its URL:
`https://digitransit.fi/en/developers/ )`. It is not one of the three selected entries, so this
task does not change it. Mention it in the PR and let the reviewer decide.

## Tests

| Fixture | What it proves |
|---|---|
| `success_valid_rows.md` | The three entries are found by URL, with the right line numbers; the similar name is noted, not matched |
| `success_unusual_url.md` | Query strings, encoded characters, fragments and non-ASCII paths are valid and not flagged |
| `failure_missing_field.md` | An empty CORS cell fails with `MISSING_FIELD:cors` |
| `failure_bad_value.md` | An Auth value of `Required` fails with `BAD_VALUE:auth` |
| `failure_bad_url.md` | A URL with a space is malformed and the entry is missing |
| `failure_malformed_rows.md` | A row without a link, and rows with too few or too many cells, are reported |
| `failure_missing_entry.md` | A selected entry removed from the list fails with `MISSING_ENTRY` |
| `success_fenced_row.md` | A fake row inside a code block is ignored |

The self-test blocks DNS lookups and socket creation while the fixtures run, and fails if any
attempt is made. It then checks the optional live function against a local server (200, 404,
timeout), checks that a live response cannot change any result, compares the real README with an
independent search, and confirms that README.md and the fixtures are unchanged afterwards.
