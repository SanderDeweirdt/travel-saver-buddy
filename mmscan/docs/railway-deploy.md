# Deploy mmscan on Railway: step by step

One Railway project, three pieces: **Postgres**, a **scanner** cron service and a **dashboard**
web service. Both services build the same image from `mmscan/Dockerfile`.

> **Config as code is deprecated on Railway.** The docs say `railway.json` files keep working
> only for services that already use them until 2026-12-01, and that new services cannot opt in.
> `mmscan/railway.scanner.json` and `mmscan/railway.web.json` are in the repo and hold the exact
> settings, but treat them as a reference: **set the same values in each service's Settings**
> (below). If you want them enforced as code, Railway's replacement is Infrastructure as Code
> (`.railway/railway.ts`); that is not set up here.

## 1. Project and database

1. Railway dashboard, **New Project**, **Empty project**.
2. **Add**, **Database**, **PostgreSQL**. Railway creates a `Postgres` service with a
   `DATABASE_URL` variable. Nothing else to configure; no volume is needed for mmscan.

## 2. Scanner service (cron)

1. **Add**, **GitHub repo**, pick `SanderDeweirdt/travel-saver-buddy`. Name the service `scanner`.
2. Settings:
   - **Source, Root Directory**: `mmscan`
   - **Build, Builder**: Dockerfile (path `Dockerfile`; auto-detected)
   - **Deploy, Custom Start Command**: `sh deploy/cron.sh`
   - **Deploy, Cron Schedule**: `7 0 * * *` (UTC, daily at 00:07)
   - **Deploy, Restart Policy**: Never (a failed run must not retry and spend API calls)
3. Variables (Variables tab):
   - `DATABASE_URL` = `${{Postgres.DATABASE_URL}}` (reference variable, pick it from the dropdown)
   - `SEATS_AERO_API_KEY` = your key
   - `SLACK_WEBHOOK_URL` = your webhook. `notify.slack` is `true` in the shipped `config.yaml`, so
     without it every scan logs a "notify failed" warning and posts nothing (the scan itself still
     succeeds)

Each run does `mmscan run` (the full daily scan: all `region_pairs` plus the watchlist). Asia to
Asia, the biggest part, runs only on the weekdays in `within_region_days` (Sunday in `config.yaml`);
every other pair runs each night. The scoring and the writes work in batches of a few thousand rows,
because Railway bills the database's memory and a whole-table query fills it for hours. There is no hourly `mmscan watch`; `cron.sh` also checks the hour, so the full scan
runs only at 00 UTC even if the schedule is ever set to hourly.
The one exception is a new deployment: on the first tick after each deploy, `cron.sh` runs the full
scan too (`mmscan deploy-pending` checks `RAILWAY_DEPLOYMENT_ID` against earlier runs). This needs
an hourly schedule (`7 * * * *`); with the daily `7 0 * * *` the first tick after a deploy is the next
00:07 UTC, which scans anyway.

## 3. Dashboard service (web)

1. **Add**, **GitHub repo**, same repo again. Name it `dashboard`.
2. Settings:
   - **Root Directory**: `mmscan`
   - **Deploy, Custom Start Command**: `mmscan web`
   - **Deploy, Healthcheck Path**: `/healthz`
   - **Networking, Generate Domain**
3. Variables:
   - `DATABASE_URL` = `${{Postgres.DATABASE_URL}}`
   - `DASHBOARD_PASSWORD` = a long password
   - `SESSION_SECRET` = random string, for example `openssl rand -hex 32`

The dashboard has no seats.aero key: it cannot call the API.

### Where it lives

The dashboard is at **https://travel-saver-buddy-production.up.railway.app** (the `dashboard` service's
Railway domain). Everything except `/healthz` asks for `DASHBOARD_PASSWORD`. Paths: `/` and `/overview` All flights,
`/watchlist`, `/settings`, `/shortlist` (old bookmarks with `?run=…&verdict=…&sort=verdict` belong
here, not on `/`), `/route/<from>/<to>/<cabin>`, and `/healthz` (`ok`, no login).

Last checked 16 Oct 2026 from outside, without the password: `/healthz` returned 200 and `/shortlist` and
`/data` redirected to the login page, so the v2 build was running. Pages behind the login were not checked.

## 4. Move existing local data (optional)

If `data/mmscan.db` holds history you want (baselines need history), copy it once from your
machine, using the Postgres **public** connection string (Postgres service, Connect tab):

```bash
cd mmscan
DATABASE_URL='postgresql://…public url…' uv run mmscan migrate-sqlite --from data/mmscan.db
```

It prints rows copied per table and is safe to repeat. Skip it to start fresh.

## 4b. Recording price checks

The dashboard's "How far to trust cached miles" table is filled by hand. After comparing a result with
miles-and-more.com, record it with the Postgres **public** connection string:

```bash
cd mmscan
DATABASE_URL='postgresql://…public url…' uv run mmscan verify-add --carrier LH --cached 6000 --live 17000
```

The new `price_checks` table is created automatically the next time either service starts.

## 4c. Keeping the database small

Per-run copies (`availabilities`, `results`) are purged after 14 days, trip details after 30 days and
price history after 90 (`store.HISTORY_DAYS`). Postgres does not hand the freed space back to the volume by itself, so
`deploy/cron.sh` runs `mmscan vacuum` (VACUUM FULL, one table at a time) on the 1st of each month
after the scan. Set `storage.limit_gb` in `config.yaml` to the volume size: the Data page shows the
database against it and Slack warns after a scan once it passes `storage.warn_pct`. To reclaim space
after a cleanup, or when the volume is nearly full, use [`cleanup-db.sql`](cleanup-db.sql).

## 5. Changing `config.yaml`

`config.yaml` is baked into the image. Edit it, commit, push; Railway redeploys both services.
Secrets never go in it.

## First-deploy checklist

- [ ] Both services deployed green; Postgres is running.
- [ ] `https://<dashboard-domain>/healthz` returns `ok`.
- [ ] `/` redirects to the login page; the password logs you in; a wrong one is refused.
- [ ] Verify the key once: on the scanner service use **Run a command** or the Railway CLI
      (`railway run --service scanner mmscan check`). This makes 4 API calls.
- [ ] Trigger one scan: redeploy or wait for the `:07` run; the deploy logs end with
      `Watch ok: …`.
- [ ] Preview the Slack message: `railway run --service scanner mmscan notify --dry-run` (prints it,
      sends nothing). Without `--dry-run` it posts for real.
- [ ] The dashboard shows the run under **Runs** and rows on the **Shortlist** (a watch run only
      covers the watchlist; the daily 11 UTC run is the full picture).
- [ ] **Quota** shows calls today below the cap.
- [ ] **Settings** shows the scanner as Healthy and the USD rate as checked within 30 days (`usd_to_eur_date`).

## Postgres on demand (optional, saves memory cost)

Railway bills memory by the minute, and Postgres is only busy during the nightly scan and while the
dashboard is used. With a Railway project token, mmscan stops the `Postgres` service when idle and
starts it again when something connects:

1. Railway project, **Settings**, **Tokens**, create a **project token** for `production`.
2. On the **dashboard** and **scanner** services add: `RAILWAY_API_TOKEN` = that token and
   `MMSCAN_DB_SERVICE_ID` = the Postgres service's ID (Postgres service, Settings, Service ID).
   `RAILWAY_PROJECT_ID` and `RAILWAY_ENVIRONMENT_ID` are provided by Railway itself.
3. Optional: `MMSCAN_DB_IDLE_MINUTES` (default 15).

The scanner stops Postgres after its run unless the dashboard was used in the last 15 minutes; the
dashboard stops it after 15 minutes without a page view (never while a scan runs). The first page
after a quiet spell waits up to about three minutes while Postgres starts. Without the token
nothing changes. The token can start and stop every service in the environment; keep it private.
Design: `docs/superpowers/specs/2026-12-09-db-wake-on-demand-design.md`.

## Risks

- **Cost:** Railway bills by usage. The cron service runs for a few minutes a day; the
  dashboard and Postgres run all day. Check the usage page after a few days.
- **API cap:** `api.daily_call_cap` (1000) is counted from the `api_calls` table, so it holds across
  runs. The daily `run` costs about 330 calls with Asia to Asia, and takes well over 40 minutes.
- **seats.aero terms:** personal, non-commercial use; do not redistribute data. The dashboard sits
  behind a login on every route except `/healthz`; keep the password private and do not share the
  downloads.
