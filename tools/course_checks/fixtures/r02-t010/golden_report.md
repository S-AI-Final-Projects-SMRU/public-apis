# Maintenance report: Events

## Before (README, as written)

| Entry | README line | Row |
|---|---|---|
| Eventbrite | 9 | `| [Eventbrite](https://www.eventbrite.com/platform/api/) | Find events | `OAuth` | Yes | Unknown |` |
| FindLocal | 10 | `| [FindLocal](https://findlocal.community/docs) | Hyper-local US events: concerts, trivia, open mics, readings, storytimes | `apiKey` | Yes | Yes |` |
| SeatGeek | 12 | `| [SeatGeek](https://platform.seatgeek.com/) | Search events, venues and performers | `apiKey` | Yes | Unknown |` |

## Observed facts (from the README)

- Eventbrite (line 9): Auth `OAuth`, HTTPS `Yes`, CORS `Unknown`; no problems
- FindLocal (line 10): Auth `apiKey`, HTTPS `Yes`, CORS `Yes`; no problems
- SeatGeek (line 12): Auth `apiKey`, HTTPS `Yes`, CORS `Unknown`; no problems

## Recommendations (recorded decisions only, not applied to README.md)

- none recorded: every entry is kept as it is
