# Maintenance report: Events

## Before (README, as written)

| Entry | README line | Row |
|---|---|---|
| Eventbrite | 1244 | `| [Eventbrite](https://www.eventbrite.com/platform/api/) | Find events | `OAuth` | Yes | Unknown |` |
| FindLocal | 1245 | `| [FindLocal](https://findlocal.community/docs) | Hyper-local US events: concerts, trivia, open mics, readings, storytimes | `apiKey` | Yes | Yes |` |
| SeatGeek | 1248 | `| [SeatGeek](https://platform.seatgeek.com/) | Search events, venues and performers | `apiKey` | Yes | Unknown |` |

## Observed facts (from the README)

- Eventbrite (line 1244): Auth `OAuth`, HTTPS `Yes`, CORS `Unknown`; no problems
- FindLocal (line 1245): Auth `apiKey`, HTTPS `Yes`, CORS `Yes`; no problems
- SeatGeek (line 1248): Auth `apiKey`, HTTPS `Yes`, CORS `Unknown`; no problems

## Recommendations (recorded decisions only, not applied to README.md)

- none recorded: every entry is kept as it is
