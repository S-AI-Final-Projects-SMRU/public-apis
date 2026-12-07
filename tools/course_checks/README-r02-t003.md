# R02-T003: Detect probable duplicates: Continuous Integration [README.md]

`r02-t003.py` reads the **Continuous Integration** section of the repository `README.md`
and groups rows that point to the same URL. It never edits the README and never deletes
anything: every possible deletion is only a *proposal* that must be reviewed by a person.

## The three selected entries

| Entry | URL | Line in README.md |
|---|---|---|
| Azure DevOps Health | `https://docs.microsoft.com/en-us/rest/api/resourcehealth` | 549 |
| Bitrise | `https://api-docs.bitrise.io/` | 550 |
| Buddy | `https://buddy.works/docs/api/getting-started/overview` | 551 |

Line numbers are those of the README at the time of writing; the checker always reports the
current line numbers of the file it reads.

## How to run

Run everything from the repository root. Only Python 3 is needed (standard library only).

```bash
python3 tools/course_checks/r02-t003.py              # analyse README.md, print the result
python3 tools/course_checks/r02-t003.py --json       # same result as JSON
python3 tools/course_checks/r02-t003.py --live       # also request the 3 selected URLs (informational only)
python3 tools/course_checks/r02-t003.py --self-test  # offline tests, writes evidence to work/R02-T003/
```

Exit code `0` means no problem and no duplicate was found. Exit code `1` means a parsing
problem, a duplicate group, or a failed self-test assertion.

## How duplicates are decided

| Kind | Rule |
|---|---|
| `EXACT` | the URL strings are identical |
| `NORMALIZED` | equal after: lower-case scheme and host, leading `www.` removed, `http` treated as `https`, default port (`:80`/`:443`) removed, empty path = `/`, trailing slash removed, **empty** fragment (`#`) removed |

**Kept distinct, never merged:** query strings (`?id=1` vs `?id=2`, and different parameter
order) and non-empty fragments (`#intro` vs `#setup`). Rows that differ only in a query or
fragment are listed as `RELATED` so a person can look at them.

## Safety rules

- **Manual review for every deletion.** Each duplicate group produces a proposal that pairs the
  row to keep with the row to delete, with status `MANUAL_REVIEW_REQUIRED`.
- **A failed request never removes a link.** `--live` uses a 10-second timeout, one request at
  a time and only the three selected URLs. Its result is recorded and never changes the
  proposals.
- **Fenced code blocks are skipped.** Lines starting with three backticks open and close a
  block; anything between them is ignored and does not change line numbers.
- **Cross-section matches** (the same URL in a different category) are only printed as notes.

## Tests

`--self-test` uses the offline fixtures in `tools/course_checks/fixtures/r02-t003/`:

| Fixture | What it proves |
|---|---|
| `success_no_duplicates.md` | A clean section reports no duplicate and the right line numbers |
| `failure_exact_duplicate.md` | An identical repeated row is grouped as `EXACT` with a keep/delete proposal |
| `failure_normalized_duplicate.md` | `http://www.` + trailing slash, `:443`, and `#` variants are grouped as `NORMALIZED` |
| `success_distinct_query_fragment.md` | Different queries and fragments are NOT merged and keep their full URL |
| `success_fenced_duplicate.md` | Duplicates inside a ``` block are not reported and do not shift line numbers |
| `success_cross_section_note.md` | The same URL in another category is a note, not a duplicate |
| `failure_missing_entry.md`, `failure_bad_columns.md` | Parsing problems make the check fail |

It also simulates failed live requests (404, timeout, 503) and asserts that no proposal is
created, tests the real request function against a local server, compares the real README
with an independent search, and asserts that README.md is byte-for-byte unchanged afterwards.
The inputs, expected versus actual results and tool versions are saved in `work/R02-T003/`.
