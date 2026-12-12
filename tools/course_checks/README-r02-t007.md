# R02-T007: Classify failures correctly: Geocoding [README.md]

`r02-t007.py` gives every selected Geocoding URL one label for its result, so different
problems are never mixed up.

## Selected entries (matched by exact URL)

| Entry | URL | Line in README.md |
|---|---|---|
| 17NAS | `https://17nas.com` | 1553 |
| IPstack | `https://ipstack.com/?utm_source=Github&utm_medium=Referral&utm_campaign=Public-apis-repo-Best-sellers` | 1554 |
| ipapi.com | `https://ipapi.com/?utm_source=Github&utm_medium=Referral&utm_campaign=Public-apis-repo-Best-sellers` | 1555 |

A lower-case `ipstack` row (line 1616) has a different URL and is not one of the selected entries.

## Labels

| Label | Meaning | Removal |
|---|---|---|
| `SUCCESS` | 2xx (HEAD, or GET after HEAD was refused with 405/501) | none |
| `MISSING_RESOURCE` | 404 or 410 | candidate only; a person must confirm it |
| `FORBIDDEN` | 403: access refused, the resource may still exist | none |
| `RATE_LIMITED` | 429: too many requests, try again later | none |
| `SERVER_ERROR` | 5xx | none |
| `TIMEOUT` | the request did not finish in time | none |
| `DNS_FAILURE` | the host name does not resolve | none |
| `CONNECTION_ERROR` | refused, reset or other network error | none |
| `UNEXPECTED_STATUS` | any other status code | none |

## How to run

```bash
python3 tools/course_checks/r02-t007.py               # parse README.md (offline)
python3 tools/course_checks/r02-t007.py --live        # classify the 3 real URLs (needs internet)
python3 tools/course_checks/r02-t007.py --self-test   # offline tests, writes work/R02-T007/
```

## Rules

- HEAD is tried first. GET is used only when HEAD is refused with 405 or 501.
- A single failed request never removes anything. Only `MISSING_RESOURCE` becomes a candidate,
  and a person must confirm it before any change.
- Live checks are sequential, use a 10-second timeout, and cover only the three URLs above.
- README.md is never edited.

## Tests

`scenarios.json` holds 11 scripted cases (one per label, plus the HEAD-to-GET fallback). The
self-test blocks DNS and socket creation while they run, and fails if any attempt is made. It also
checks the three entries in both README fixtures, that a live 404, timeout or DNS failure changes no
entry, and the real request code against a local server (200, 404, 429, 403, 500, HEAD 405 then GET
200, timeout). It then compares the real README with an independent search and confirms that
README.md and the fixtures are unchanged afterwards.
