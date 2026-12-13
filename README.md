# IrishRacing results archive

Fetches UK and Irish race results from irishracing.com, one page about every 5 seconds,
and stores them in a Supabase Postgres database (schema `racing`, tables `ir_race`,
`ir_runner`, `ir_day`). It never touches any other tables.

Runs on GitHub Actions once a day at 02:05 UTC (`.github/workflows/scrape.yml`): 2:05am Irish
time in winter, 3:05am in summer. Each run fetches yesterday's results, re-fetches the day
before to pick up late corrections, and fills in any earlier day that isn't finished yet. The
backfill from 17 Oct 2021 completed on 29 Nov 2026. If a run is ever cut short it starts the
next one straight away. You can also start a run by hand from the Actions tab.

Setup: add a repository secret `DATABASE_URL` holding the Supabase **Session pooler**
connection string (GitHub's computers can't use the direct connection).

Data source: irishracing.com. Its terms allow free use of the content, with attribution
when republished. This repository contains code only, no race data.

## The Racing API (`racingapi/`)

A second fetcher pulls UK and Irish results, including RPR and Topspeed, from
[The Racing API](https://www.theracingapi.com) (`/v1/results`, Standard plan: last 12 months)
into new tables `racing.tra_race`, `racing.tra_runner` and `racing.tra_day`. Workflow:
`.github/workflows/racingapi.yml`, daily at 06:15 UTC plus manual runs from the Actions tab.
The first run backfills the whole 12 months, newest day first.

Extra secrets: `RACING_API_USERNAME` and `RACING_API_PASSWORD` (from the API dashboard).
