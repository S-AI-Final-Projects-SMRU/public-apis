# R02-T001: Parse the entries: Cryptocurrency [README.md]

`r02-t001.py` reads three selected entries from the **Cryptocurrency** section of the
repository `README.md` and extracts, for each one, the display name, URL, category,
description, Auth, HTTPS and CORS values together with the **original README line number**
(1-based, the same number an editor or `grep -n` shows).

## The three selected entries

| Entry | URL | Line in README.md |
|---|---|---|
| Coinlayer | `https://coinlayer.com?utm_source=Github&utm_medium=Referral&utm_campaign=Public-apis-repo-Best-sellers` | 562 |
| 0x | `https://docs.0x.org/` | 563 |
| 1inch | `https://business.1inch.com/portal/documentation` | 564 |

Line numbers are those of the README at the time of writing; the checker always reports the
current line numbers of the file it reads.

## How to run

Run everything from the repository root. Only Python 3 is needed (standard library only).

```bash
python3 tools/course_checks/r02-t001.py              # check README.md, print one line per entry
python3 tools/course_checks/r02-t001.py --json       # same result as JSON
python3 tools/course_checks/r02-t001.py --live       # also request each URL (10 s timeout, 2 workers)
python3 tools/course_checks/r02-t001.py --self-test  # offline tests, writes evidence to work/R02-T001/
```

Exit code `0` means every assertion passed; `1` means a problem was found or a self-test
assertion failed. Live-request failures and alphabetical-order findings are printed as
warnings and do not change the exit code.

## What the parser does

- Looks only inside the `### Cryptocurrency` section.
- **Skips fenced code blocks.** Lines that start with three backticks open and close a
  block; table rows (and headings) between the fences are ignored, so a sample link inside
  a code block is never reported and never changes line numbers.
- **Keeps URLs whole**, including query strings and `#fragments`.
- Checks each entry against the CONTRIBUTING.md rules (five columns, `[Name](url)` title,
  description length and wording, Auth / HTTPS / CORS values).

## Tests

`--self-test` uses the offline fixtures in `tools/course_checks/fixtures/r02-t001/`:

| Fixture | What it proves |
|---|---|
| `success.md` | Correct entries parse, with the right line numbers |
| `success_fenced_block.md` | A fake row (and a fake heading) inside a code block is not reported and does not shift line numbers |
| `success_fragment.md` | A URL such as `https://example.com/docs#section` keeps its full fragment |
| `failure_only_in_fence.md` | An entry that exists only inside a code block counts as missing |
| `failure_*.md` (6 more) | Bad Auth, bad CORS, missing entry, missing column, title ending in "API", description too long are all caught |

It also compares the real README results against an independent line search and tests the
live-request function against a local server. The inputs, expected versus actual results and
tool versions are saved in `work/R02-T001/`.
