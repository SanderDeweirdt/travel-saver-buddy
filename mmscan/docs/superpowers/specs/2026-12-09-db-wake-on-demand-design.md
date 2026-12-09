# Postgres on demand (design)

## Why
Railway bills memory per minute and the workspace has a hard $10 budget. Postgres averaged about
1.1 GB all day for a database that is only busy during the nightly scan and when the dashboard is
used. Railway's own Serverless sleep did not trigger for this service (it has a volume), so mmscan
starts and stops the Postgres service itself through Railway's public API.

## Goals
- Postgres runs for the nightly scan and while the dashboard is in use, and is stopped otherwise.
- Every dashboard page keeps working; the first page after a quiet spell is slow (about a minute).
- Off by default: with no token configured nothing changes.

## Non-goals / anti-goals
- No saved copy of the data for the dashboard (considered, rejected: see Approaches).
- A stop must never cut off a running scan or a person using the dashboard.

## Approaches
1. **Start on failed connect, stop when idle (chosen).** The code that connects already retries; on
   the first failure it asks Railway to start Postgres and keeps retrying (about 3 minutes).
2. Serve a saved copy while Postgres is off: instant, but writes, history and settings still need
   the database, and the copy is about 400 MB that cannot be shared between services.
3. Railway Serverless sleep: tried, never slept.

## Design
- `mmscan/railway.py`: `RailwayControl` (httpx against `https://backboard.railway.com/graphql/v2`,
  header `Project-Access-Token`). It finds the Postgres service's newest deployment, `start()`
  redeploys it when it is not running (`deploymentRedeploy`), `stop()` stops it when it is running
  (`deploymentStop`). `RailwayControl.from_env()` returns None unless `RAILWAY_API_TOKEN`,
  `RAILWAY_PROJECT_ID`, `RAILWAY_ENVIRONMENT_ID` and `MMSCAN_DB_SERVICE_ID` are all set.
- `db._connect`: when control exists, the first failed attempt calls `start()` once and the retry
  window grows to 18 attempts of 10 s.
- `mmscan/idle.py` + dashboard: every non-health request marks the dashboard as used (in memory). A
  daemon thread checks each minute; after `MMSCAN_DB_IDLE_MINUTES` (15) without use, if no scan is
  running (`runs.status = 'running'` started in the last 3 h), it calls `stop()` and then stays
  quiet until the next request, so the check never wakes the database by itself. While the
  dashboard is in use it also writes `settings.last_web_use` (at most every 5 minutes).
- `mmscan release-db` (last line of `deploy/cron.sh`): stops Postgres unless `last_web_use` is newer
  than the idle window. Failure never fails the scan.

## Constraints and risks
- The project token is scoped to one environment and can start and stop all its services; the user
  creates it and stores it as `RAILWAY_API_TOKEN` on the scanner and the dashboard.
- Not in Railway's docs: whether `deploymentRedeploy` works on a deployment that was stopped. To be
  verified live once the token exists; `start()` falls back to `environmentTriggersDeploy`.
- Two actors can race (stop just as a scan starts); the scan then simply wakes the database again.
