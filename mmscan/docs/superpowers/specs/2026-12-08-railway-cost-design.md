# Keeping the Railway bill under the $10 workspace budget

Date: 2026-12-08. Status: approved by the owner in conversation (short design).

## Why
Railway bills this workspace by usage and the owner has set a hard $10 compute limit for the whole
workspace; the month was heading for about $14. Memory is about 95% of the bill and Postgres is most
of that (about 1.15 GB on average, stepping up to 2.5-3 GB after each nightly scan and draining over
the day). The scanner (15 minutes a day) and the dashboard are small.

## Goals / non-goals
- Goal: bring the projected workspace usage under $10 without raising the limit.
- Goal: the nightly run may be as slow as it likes; nobody waits for it.
- Non-goal: a new database or merging the services (rejected: large rewrite, cron cannot share a
  volume with another service).
- Anti-goal: losing Railway support for the managed Postgres without the owner knowing.

## Approaches considered
1. Let Postgres sleep when idle (Railway Serverless). Biggest possible saving, but Railway's docs do
   not say a database with a volume can sleep, say the first connection may fail, and the Railway
   tool warns that changing a managed Postgres's deploy settings by hand ends Railway support for
   it. Not applied; the code now retries the first connection (`db.PgConnection`) so it is ready.
2. Shrink the database's work (chosen first). In the repo, no Railway setting touched.
3. One service on SQLite, no Postgres. Rejected.

## What option 2 does
- `within_region_days` (config.yaml, `[sun]`): Asia to Asia is scanned on those weekdays only;
  Europe/Asia pairs run nightly. Price history keeps such flights "alive" for the longest gap plus a
  day instead of 72 hours, so the route charts have no holes.
- The nightly write path works in batches of 2000 rows (`offers.BATCH`): lookups of a flight's
  stored state go through the key index instead of reading every flight's state into memory, the
  fresh flights are read 20000 at a time, and `current_offers` is written in batches.
- Price history is kept 90 days instead of 180 (`store.HISTORY_DAYS`).
- Earlier commit: pages read single routes through the route index, page stats are saved at rebuild,
  `TRUNCATE` on Postgres.

## Not shown
A synthetic 744k-row Postgres benchmark showed the old whole-table queries did not spill to disk at
that size either, so the batching is mainly a smaller scanner footprint; the Postgres saving is
expected from the weekly Asia scan and the shorter history, and has to be confirmed on Railway's
memory chart after a week.

## Left to the builder / next
- Measure after a week; if still over budget: cap Postgres memory or try Serverless (both end
  Railway support for the database), or look at the other projects in the workspace.
- Unchanged flights are rewritten (`last_seen`) every night; a separate tiny "last seen" table would
  cut that write volume.
