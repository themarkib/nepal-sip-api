# Nepal SIP API

Tracks every SIP (Systematic Investment Plan) scheme in Nepal. SIPs in Nepal run
through open-ended mutual funds, so the API covers all open-ended schemes, with
data fetched live from [ShareSansar](https://www.sharesansar.com/mutual-fund-navs).

**Live:** https://nepal-sip-api.onrender.com ([docs](https://nepal-sip-api.onrender.com/docs)) —
hosted on a free instance, so the first request after an idle spell can take up to a minute.

> Unofficial project, not affiliated with ShareSansar, SEBON, NEPSE or any fund
> manager. Figures are provided as-is and are not investment advice.

## Deploy

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/themarkib/nepal-sip-api)

`render.yaml` describes a free [Render](https://render.com) web service. Free
instances sleep when idle, so the first request after a pause takes a while.

## Run

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn sipnepal.main:app --port 8000
```

Interactive docs: http://localhost:8000/docs

## Endpoints

| Endpoint | What it returns |
| --- | --- |
| `GET /sips` | All schemes with latest NAV and fund size. `q`, `sort` (`symbol`, `name`, `nav`, `fund_size`, `nav_date`), `order` |
| `GET /sips/{symbol}` | One scheme plus NAV returns (1w, 1m, 3m, 6m, 1y, 3y, 5y, since first NAV) |
| `GET /sips/{symbol}/history` | NAV series. `period` (`daily`, `weekly`, `monthly`), `start`, `end` |
| `GET /sips/{symbol}/calculate` | Back-test of a SIP on real NAVs: `amount`, `start`, `end`, `frequency` (`monthly`, `quarterly`), `include_installments` |
| `GET /health` | Whether the upstream source is reachable |

```bash
curl "localhost:8000/sips?sort=nav"
curl "localhost:8000/sips/SSIS"
curl "localhost:8000/sips/NIBLSF/history?period=weekly&start=2026-01-01"
curl "localhost:8000/sips/SSIS/calculate?amount=1000&start=2023-01-01"
```

## How fresh the data is

- Each request reads from the source; responses are cached for 60 s (scheme list)
  and 15 min (NAV history). Override with `SIP_LIST_TTL` / `SIP_HISTORY_TTL` (seconds).
- Fund managers publish NAV once per business day, and some publish less often.
  `nav_date` on each scheme says which day its NAV is for.
- Every response has `meta.fetched_at`. If the source is down, the last good copy
  is served with `meta.stale: true`; with no copy, the API answers `502`.

## Notes

- Returns are NAV-only. A dividend payout lowers NAV and is not added back, so
  returns for dividend-paying schemes are understated.
- `calculate` buys at the first published NAV on or after each due date, and
  ignores entry/exit loads and taxes. A `start` before the scheme's first NAV is
  moved to that first NAV; see `first_installment_date` in the response.
- The data comes from ShareSansar's site, not a published API. Check their terms
  before using this commercially or at high request volume.

## Tests

```bash
.venv/bin/python -m pytest
```

Tests run offline against a mocked source.
