# R02-T005: Verify entry metadata: Photography [README.md]

`r02-t005.py` checks the metadata that this catalogue stores for three Photography entries:
description, Auth, HTTPS and CORS. It builds an evidence table that gives, for each value, the
README value, the source URL, the observed value, the proposed value and a status.

## Selected entries

| Entry | URL | Line in README.md |
|---|---|---|
| Screenshotlayer | `https://screenshotlayer.com?utm_source=...` | 2284 |
| APITemplate.io | `https://apitemplate.io` | 2286 |
| CheetahO | `https://cheetaho.com/docs/getting-started/` | 2287 |

## How to run

```bash
python3 tools/course_checks/r02-t005.py                              # check README.md and print the table
python3 tools/course_checks/r02-t005.py --evidence evidence.json    # add evidence and proposals
python3 tools/course_checks/r02-t005.py --live                      # record page status (informational)
python3 tools/course_checks/r02-t005.py --self-test                 # offline tests, writes work/R02-T005/
```

Exit code `0` means nothing was found. `1` means a missing field, a bad value, bad evidence,
a proposed change, or a failed self-test assertion.

## Evidence file

```json
{
  "https://apitemplate.io": {
    "source_url": "https://<official documentation page>",
    "auth": "apiKey",
    "https": "Yes",
    "cors": "Yes"
  }
}
```

Each observed value needs the `source_url` it came from. Records without one are rejected.
Values must use the CONTRIBUTING.md vocabulary (Auth: `No`, `OAuth`, `apiKey`, `X-Mashape-Key`,
`User-Agent`; HTTPS: `Yes`/`No`; CORS: `Yes`/`No`/`Unknown`).

## Rules

- **Every change is reviewed by a person.** Each proposal is marked `MANUAL_REVIEW_REQUIRED`.
  The script never edits the README.
- **Live mode cannot decide the metadata.** It records the page's status and title for a person to
  read. Auth and CORS are not read automatically, and a failed request never changes anything.
- **Fenced code blocks are skipped**, so rows inside them are ignored.

## Tests

| Fixture | What it proves |
|---|---|
| `success_fields_complete.md` | All fields present and valid; the table shows NOT VERIFIED where no evidence exists |
| `failure_missing_field.md` | A row with no CORS column fails with `MISSING_FIELD:cors` |
| `failure_bad_value.md` | A CORS value of `Maybe` fails with `BAD_VALUE:cors` |
| `success_fenced_row.md` | A fake row inside a code block is ignored |
| `success_evidence_change.md` + `evidence_change.json` | A cited value that differs produces a proposal with its source |
| `failure_evidence_no_source.md` + `evidence_no_source.json` | Evidence without a source URL is rejected |

The self-test also simulates failed live requests (404, timeout, a page with a different claim)
and checks that nothing changes, tests the page reader against a local server, checks the real
README against an independent split of the same rows, and confirms that the README and fixtures
are unchanged afterwards.
