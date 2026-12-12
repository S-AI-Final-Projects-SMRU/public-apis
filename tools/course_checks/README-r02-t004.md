# R02-T004: Check category placement: Environment [README.md]

`r02-t004.py` checks the **Environment** category. It finds the three selected entries
(AirNow, BreezoMeter Pollen, Calendrier Tempo) wherever they appear in the README, checks
that each is under the Environment heading, and checks the Environment heading itself
(appears once, level 3, listed in the Index with the right anchor, in alphabetical order).

## Selected entries

| Entry | URL | Line in README.md |
|---|---|---|
| AirNow | `https://docs.airnowapi.org/` | 1201 |
| BreezoMeter Pollen | `https://docs.breezometer.com/api-documentation/pollen-api/v2/` | 1202 |
| Calendrier Tempo | `https://www.calendrier-tempo.fr/api-tempo` | 1203 |

## How to run

```bash
python3 tools/course_checks/r02-t004.py                              # check README.md
python3 tools/course_checks/r02-t004.py --evidence evidence.json    # allow an evidence-based move proposal
python3 tools/course_checks/r02-t004.py --live                      # read the 3 pages (informational only)
python3 tools/course_checks/r02-t004.py --self-test                 # offline tests, writes work/R02-T004/
```

Exit code `0` means nothing was found. `1` means a placement or heading problem, a bad
evidence record, a move proposal, or a failed self-test assertion.

## Rules

- **Keywords are not evidence.** "Calendrier" in the name suggests the Calendar category, so
  the checker prints a *review-only* hint. The entry is never moved because of a keyword.
- **A move needs evidence.** A proposal is created only when an evidence record gives the
  resource's actual subject, a source, and an existing category. Every proposal has status
  `MANUAL_REVIEW_REQUIRED`.
- **Failed requests change nothing.** `--live` reads each page's title and description for a
  person to read. A failed request is recorded and never removes or moves a link.
- **Fenced code blocks are skipped**, so headings and rows inside them are ignored.

## Tests

| Fixture | What it proves |
|---|---|
| `success_correct_placement.md` | Correct placement and heading pass; the keyword hint is shown but nothing moves |
| `failure_wrong_category.md` | An entry under the wrong heading is flagged, with no move proposed without evidence |
| `failure_wrong_category.md` + `fixtures/r02-t004/evidence_move.json` | The same misplaced entry, with an evidence record that quotes its subject, produces a move proposal awaiting review |
| `failure_wrong_category.md` + `fixtures/r02-t004/evidence_no_subject.json` | The same misplaced entry, with an evidence record that has no quoted subject, is rejected |
| `failure_repeated_heading.md` | A repeated Environment heading is caught |
| `failure_heading_wrong_level.md` | An Environment heading at level 2 is caught |
| `failure_index_missing.md` | A heading missing from the Index is caught |
| `failure_out_of_order.md` | A heading out of alphabetical order is caught |
| `failure_missing_entry.md` | A missing selected entry is caught |
| `success_fenced_heading.md` | A fake heading and row inside a code block are ignored |

The self-test also simulates failed live requests and checks that nothing changes, tests the
page reader against a local server, compares the real README with an independent search, and
confirms README.md and the fixtures are byte-for-byte unchanged afterwards.
