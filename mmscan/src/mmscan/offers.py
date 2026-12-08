"""The current price of every flight, built from observations.

`observations` keeps one row per distinct price state of a flight (`origin|destination|date|cabin`).
`record_observations` adds to it after a scan; `rebuild_current` scores the newest state of every
fresh flight together and writes `current_offers`, the one table every page reads.
"""

from __future__ import annotations

import json
import statistics
from bisect import bisect_right
from collections.abc import Iterable
from datetime import datetime, timedelta

from mmscan.config import Config
from mmscan.fares import FareSource
from mmscan.models import fees_eur
from mmscan.scoring import (
    CURRENT_COLUMNS,
    Scored,
    column_values,
    phase,
    rank_key,
    score_rows,
    total_cost_eur,
)
from mmscan.store import HISTORY_DAYS, Store

_CURRENT_BOOLS = (
    "fee_estimated",
    "expired",
    "route_good",
    "destination_good",
    "ceiling_good",
    "seats_ok",
    "direct",
    "chart_rate",
)

ALIVE_HOURS = 72  # a flight not seen for this long no longer counts as on offer in the history
# Only the columns that decide whether a price changed: a full row of every observation is a lot
# of memory once a run holds hundreds of thousands of flights.
_STATE_COLUMNS = (
    "id, key, run_id, miles, fees_minor, currency, fees_eur, fee_estimated, expired, source"
)
# Flights are looked up, and the table is read, in batches of this many: the whole table (or a
# GROUP BY over all of it) in one query is what made the nightly run spill to disk and fill the
# database's memory on Railway, where memory is the bill.
BATCH = 2000
FRESH_BATCH = 20000


def _batches(items, size: int):
    items = list(items)
    for i in range(0, len(items), size):
        yield items[i : i + size]


def _states_for(store: Store, keys: Iterable[str]) -> dict[str, list]:
    """Every stored state of the given flights, oldest first, read through `observations_key`."""
    out: dict[str, list] = {}
    for chunk in _batches(keys, BATCH):
        marks = ",".join("?" * len(chunk))
        for r in store.conn.execute(
            f"SELECT {_STATE_COLUMNS} FROM observations WHERE key IN ({marks}) ORDER BY key, id",
            chunk,
        ):
            out.setdefault(r["key"], []).append(r)
    return out


def latest_states(store: Store, keys: Iterable[str]) -> dict[str, object]:
    """The newest stored state of each given flight; a flight never seen is left out."""
    return {k: states[-1] for k, states in _states_for(store, keys).items()}


def previous_states(store: Store, keys: Iterable[str]) -> dict[str, object]:
    """The state before the newest one, for flights that have two or more."""
    return {k: states[-2] for k, states in _states_for(store, keys).items() if len(states) > 1}


def flight_key(s: Scored, default_source: str = "lufthansa") -> str:
    """The default program keeps the original key, so history from before programs were stored
    still lines up; any other program's flights are separate keys with its id appended."""
    key = f"{s.origin}|{s.destination}|{s.date}|{s.cabin}"
    return key if s.source in (None, default_source) else f"{key}|{s.source}"


def _same_state(old, s: Scored) -> bool:
    """Did the price change? Compares the raw fee when both sides have it, so a new `usd_to_eur`
    rate does not make every flight look repriced."""
    if (
        old["miles"] != s.miles
        or bool(old["expired"]) != bool(s.expired)
        or bool(old["fee_estimated"]) != bool(s.fee_estimated)
    ):
        return False
    if old["fees_minor"] is not None and s.fees_minor is not None:
        return old["fees_minor"] == s.fees_minor and (old["currency"] or "") == (s.currency or "")
    if old["fees_eur"] is None or s.fees_eur is None:
        return old["fees_eur"] is None and s.fees_eur is None
    return round(old["fees_eur"], 2) == round(s.fees_eur, 2)


_DETAIL = (
    "availability_id",
    "source",
    "origin_region",
    "destination_region",
    "seats",
    "stops",
    "direct",
    "carriers",
    "flight_numbers",
    "departs_at",
    "arrives_at",
    "booking_link",
)
_STATE = ("miles", "fees_minor", "currency", "fees_eur", "fee_estimated", "expired")


def _detail_values(s: Scored) -> tuple:
    return tuple(int(v) if isinstance(v, bool) else v for v in (getattr(s, c) for c in _DETAIL))


def record_observations(
    store: Store,
    run_id: int,
    rows: Iterable[Scored],
    now: datetime,
    default_source: str = "lufthansa",
) -> dict[str, int]:
    """Fold a run's scored rows into `observations`. A flight whose price state is unchanged gets
    `last_seen` (and its details) refreshed; a changed one gets a new row, or, when the run itself
    created the newest row, has that row replaced. Returns counts of new, changed and unchanged.
    Rows are handled `BATCH` at a time (one lookup and one write each), inside one transaction."""
    stamp = now.isoformat()
    counts = {"new": 0, "changed": 0, "unchanged": 0}
    detail_set = ", ".join(f"{c}=?" for c in _DETAIL)
    state_set = ", ".join(f"{c}=?" for c in (*_STATE, "source_updated_at"))
    cols = (
        "key, run_id, first_seen, last_seen, origin, destination, date, cabin, "
        + ", ".join(_DETAIL)
        + ", "
        + ", ".join((*_STATE, "source_updated_at"))
    )
    marks = ",".join("?" * (8 + len(_DETAIL) + len(_STATE) + 1))

    def write(batch: list[tuple[str, Scored]]) -> None:
        latest = latest_states(store, [key for key, _ in batch])
        insert, touch, replace = [], [], []
        for key, s in batch:
            old = latest.get(key)
            if old is not None and _same_state(old, s):
                counts["unchanged"] += 1
                touch.append(
                    (stamp, s.updated_at, *_detail_values(s), s.fees_minor, s.currency, old["id"])
                )
                continue
            counts["new" if old is None else "changed"] += 1
            values = (
                *_detail_values(s),
                s.miles,
                s.fees_minor,
                s.currency,
                s.fees_eur,
                int(s.fee_estimated),
                int(s.expired),
                s.updated_at,
            )
            if old is not None and old["run_id"] == run_id:
                replace.append((stamp, *values, old["id"]))
            else:
                insert.append(
                    (key, run_id, stamp, stamp, s.origin, s.destination, s.date, s.cabin, *values)
                )
        if touch:
            store.conn.executemany(
                f"UPDATE observations SET last_seen=?, source_updated_at=?, {detail_set}, "
                "fees_minor=COALESCE(?, fees_minor), currency=COALESCE(?, currency) WHERE id=?",
                touch,
            )
        if replace:
            store.conn.executemany(
                f"UPDATE observations SET last_seen=?, {detail_set}, {state_set} WHERE id=?",
                replace,
            )
        if insert:
            store.conn.executemany(f"INSERT INTO observations({cols}) VALUES ({marks})", insert)

    with store.conn:
        batch: list[tuple[str, Scored]] = []
        for s in rows:
            if s.miles is None or not s.date:
                continue
            batch.append((flight_key(s, default_source), s))
            if len(batch) >= BATCH:
                write(batch)
                batch = []
        if batch:
            write(batch)
    return counts


def _fees_total(r, cfg: Config) -> tuple[float | None, bool, float | None]:
    """(fees in euro, whether they are estimated, total) of an observation, from the raw fee and
    today's config."""
    if r["fees_minor"] is not None:
        fees = fees_eur(r["fees_minor"], r["currency"] or "", cfg.fx_rates)
        estimated = fees is None
    else:  # backfilled from an older results row: only the converted fee survives
        fees, estimated = r["fees_eur"], bool(r["fee_estimated"])
    miles = r["miles"]
    total = (
        None
        if fees is None or miles is None
        else total_cost_eur(miles, fees, cfg.mile_cents(r["source"]))
    )
    return fees, estimated, total


def _to_scored(r, cfg: Config) -> Scored:
    """An observation as an unscored row. Totals come from the raw fee and today's config."""
    fees, estimated, total = _fees_total(r, cfg)
    miles = r["miles"]
    seats = r["seats"]
    return Scored(
        availability_id=r["availability_id"] or r["key"],
        cabin=r["cabin"],
        date=r["date"],
        origin=r["origin"],
        destination=r["destination"],
        origin_region=r["origin_region"],
        destination_region=r["destination_region"],
        miles=miles,
        fees_eur=fees,
        fee_estimated=estimated,
        total_eur=total,
        seats=seats,
        stops=r["stops"],
        carriers=r["carriers"],
        flight_numbers=r["flight_numbers"],
        departs_at=r["departs_at"],
        arrives_at=r["arrives_at"],
        booking_link=r["booking_link"],
        source=r["source"],
        updated_at=r["source_updated_at"],
        seats_ok=seats is None or seats >= cfg.min_seats,
        direct=None if r["direct"] is None else bool(r["direct"]),
        expired=bool(r["expired"]),
        fees_minor=r["fees_minor"],
        currency=r["currency"],
        first_seen=r["first_seen"],
        last_seen=r["last_seen"],
    )


def _total(r, cfg: Config) -> float | None:
    return _fees_total(r, cfg)[2]


def iter_fresh_observations(store: Store, cfg: Config, now: datetime):
    """Newest state of every flight seen within `relative.history_days`, not yet flown, on a
    program you can book (`bookable_programs`), read `FRESH_BATCH` rows at a time by id. A flight's
    newest state is the row with its highest id, found through `observations_key`; a GROUP BY over
    the whole table would sort and hash all of it at once."""
    cutoff = (now - timedelta(days=cfg.relative.history_days)).isoformat()
    today = now.date().isoformat()
    last_id = 0
    while True:
        batch = store.conn.execute(
            "SELECT * FROM observations o WHERE o.id > ? AND o.last_seen >= ? "
            "AND COALESCE(o.date, '') >= ? "
            "AND o.id = (SELECT max(n.id) FROM observations n WHERE n.key = o.key) "
            "ORDER BY o.id LIMIT ?",
            (last_id, cutoff, today, FRESH_BATCH),
        ).fetchall()
        if not batch:
            return
        last_id = batch[-1]["id"]
        for r in batch:
            if cfg.is_bookable(r["source"]):
                yield r


def fresh_observations(store: Store, cfg: Config, now: datetime) -> list:
    return list(iter_fresh_observations(store, cfg, now))


def _fresh_scored(
    store: Store, cfg: Config, now: datetime, run_id: int
) -> tuple[list[Scored], dict[tuple, float | None] | None]:
    """The fresh flights as unscored rows, and what `diff.change_for` compares against: for a
    flight this run created or repriced, its total before; for every other flight, its own total
    (so it reads as unchanged). A flight with no earlier state is left out, which makes it New.
    The second is None when nothing was observed before this run. One pass, so the raw rows are
    never all in memory next to the scored ones."""
    current: list[Scored] = []
    prev: dict[tuple, float | None] = {}
    touched: dict[str, tuple] = {}  # key of a flight this run created or repriced -> its row key
    for r in iter_fresh_observations(store, cfg, now):
        s = _to_scored(r, cfg)
        current.append(s)
        s_key = (r["origin"], r["destination"], r["date"], r["cabin"], r["source"])
        if r["run_id"] != run_id:
            prev[s_key] = s.total_eur
        else:
            touched[r["key"]] = s_key
    before = store.conn.execute(
        "SELECT 1 FROM observations WHERE run_id < ? LIMIT 1", (run_id,)
    ).fetchone()
    if before is None:
        return current, None
    for key, old in previous_states(store, touched).items():
        prev[touched[key]] = _total(old, cfg)
    return current, prev


def _write_batches(rows: list[Scored], keys: dict, size: int = BATCH):
    for chunk in _batches(rows, size):
        yield [(keys[s.key], *column_values(s, CURRENT_COLUMNS)) for s in chunk]


def rebuild_current(
    store: Store,
    cfg: Config,
    run_id: int,
    now: datetime,
    fares: FareSource | None = None,
) -> list[Scored]:
    """Score every fresh flight together and replace `current_offers` with the result. The usual
    price of a route is the median over the dates currently on offer (across dates)."""
    with phase("fresh observations") as p:
        current, prev = _fresh_scored(store, cfg, now, run_id)
        p["n"] = len(current)
    with phase("score rows") as p:
        scored = score_rows(current, [], cfg, fares, prev)
        p["n"] = len(scored)
    del current, prev
    keys = {s.key: flight_key(s, cfg.source) for s in scored}
    with phase("write current_offers") as p:
        with store.conn:
            # TRUNCATE gives the table a fresh file; DELETE would leave every old row behind as a
            # dead tuple for vacuum and keep the table about twice its live size. Postgres runs it
            # inside the transaction, so readers see the old rows until this commit.
            store.conn.execute(
                "TRUNCATE current_offers" if store.postgres else "DELETE FROM current_offers"
            )
            for chunk in _write_batches(scored, keys):
                store.conn.executemany(
                    f"INSERT INTO current_offers(key, {', '.join(CURRENT_COLUMNS)}) "
                    f"VALUES (?{',?' * len(CURRENT_COLUMNS)})",
                    chunk,
                )
            _write_current_stats(store, scored, now)
        p["n"] = len(scored)
    return scored


STATS_KEY = "current_stats"


def _write_current_stats(store: Store, scored: list[Scored], now: datetime) -> None:
    """The few numbers every page shows about `current_offers`, saved next to it so a page does
    not scan 480k rows for them: when a price was last confirmed, the flights and the routes."""
    stats = {
        "last_update": max((s.last_seen for s in scored if s.last_seen), default=None),
        "flights": len(scored),
        "routes": len({(s.origin, s.destination) for s in scored if s.origin is not None}),
    }
    store.conn.execute("DELETE FROM settings WHERE key = ?", (STATS_KEY,))
    store.conn.execute(
        "INSERT INTO settings(key, value, updated_at) VALUES (?, ?, ?)",
        (STATS_KEY, json.dumps(stats), now.isoformat()),
    )


def current_stats(store: Store) -> dict | None:
    """The numbers `rebuild_current` saved, or None when none were saved yet (a database not
    rebuilt since this was added) or the table is missing in a database not yet migrated."""
    try:
        row = store.conn.execute(
            "SELECT value FROM settings WHERE key = ?", (STATS_KEY,)
        ).fetchone()
    except Exception:
        if store.postgres:
            store.conn.rollback()
        return None
    return json.loads(row[0]) if row else None


def ensure_current(
    store: Store, cfg: Config, now: datetime, fares: FareSource | None = None
) -> bool:
    """Fill `current_offers` from `observations` when it is empty, as after the migration that
    created them: the pages would otherwise show nothing until the next scan. Returns whether it
    rebuilt. Run id 0 means no flight counts as changed by this rebuild."""
    if store.conn.execute("SELECT 1 FROM current_offers LIMIT 1").fetchone():
        return False
    if store.conn.execute("SELECT 1 FROM observations LIMIT 1").fetchone() is None:
        return False
    rebuild_current(store, cfg, 0, now, fares)
    return True


def _from_current_row(r) -> Scored:
    values = {c: r[c] for c in CURRENT_COLUMNS}
    for c in _CURRENT_BOOLS:
        values[c] = None if values[c] is None else bool(values[c])
    return Scored(**values)


def load_current(
    store: Store,
    *,
    origin: str | None = None,
    destination: str | None = None,
    cabin: str | None = None,
) -> list[Scored]:
    """The scored current offers, best first. Pages read this; it takes no run id. Passing an
    airport pair or a cabin reads only those rows, through the `current_offers_route` index."""
    filters = [("origin", origin), ("destination", destination), ("cabin", cabin)]
    given = [(col, v) for col, v in filters if v is not None]
    where = [f"{col} = ?" for col, _ in given]
    args = [v for _, v in given]
    sql = "SELECT * FROM current_offers" + (f" WHERE {' AND '.join(where)}" if where else "")
    rows = store.conn.execute(sql, args).fetchall()
    return sorted((_from_current_row(r) for r in rows), key=rank_key)


def _priced_live(s: Scored) -> bool:
    return s.total_eur is not None and not s.expired and not s.fee_estimated


def legs_as_of(
    store: Store,
    cfg: Config,
    at: datetime,
    freshness_hours: int,
    before_run: int | None = None,
) -> list[Scored]:
    """Every priced, live flight as it stood at `at`: its newest state first seen by then, kept when
    it was seen within `freshness_hours` before. With `before_run`, states that run or a later one
    created are ignored, which gives the picture as it was before that run. Unscored; for trips,
    which only need prices."""
    return legs_history(store, cfg, [at], freshness_hours, before_run)[0]


def legs_history(
    store: Store,
    cfg: Config,
    moments: list[datetime],
    freshness_hours: int,
    before_run: int | None = None,
) -> list[list[Scored]]:
    """`legs_as_of` for several moments with one read of the table."""
    if not moments:
        return []
    window = timedelta(hours=freshness_hours)
    earliest = (min(moments) - window).isoformat()
    by_key: dict[str, list] = {}
    sql, args = "SELECT * FROM observations WHERE last_seen >= ?", [earliest]
    if before_run is not None:
        sql, args = sql + " AND run_id < ?", [*args, before_run]
    for r in store.conn.execute(sql + " ORDER BY key, id", args):
        by_key.setdefault(r["key"], []).append(r)
    out: list[list[Scored]] = []
    for at in moments:
        stamp, oldest = at.isoformat(), (at - window).isoformat()
        legs = []
        for rows in by_key.values():
            i = bisect_right([r["first_seen"] for r in rows], stamp) - 1
            if i < 0 or rows[i]["last_seen"] < oldest:
                continue
            s = _to_scored(rows[i], cfg)
            if _priced_live(s):
                legs.append(s)
        out.append(legs)
    return out


def route_points(
    store: Store,
    cfg: Config,
    origin: str,
    destination: str,
    cabin: str,
    now: datetime,
    days: int = HISTORY_DAYS,
) -> list[dict]:
    """The route's price over time, one point per day: the cheapest and median total across the
    dates that were on offer at the end of that day (the latest state of each by then)."""
    cutoff = (now - timedelta(days=days)).isoformat()
    by_key: dict[str, list] = {}
    for r in store.conn.execute(
        "SELECT * FROM observations WHERE origin=? AND destination=? AND cabin=? "
        "AND last_seen >= ? ORDER BY key, id",
        (origin, destination, cabin, cutoff),
    ):
        by_key.setdefault(r["key"], []).append((r, _total(r, cfg)))
    if not by_key:
        return []
    day = datetime.fromisoformat(min(rows[0][0]["first_seen"] for rows in by_key.values())).date()
    points = []
    while day <= now.date():
        end = min(datetime.combine(day, datetime.max.time(), tzinfo=now.tzinfo), now).isoformat()
        totals = []
        for rows in by_key.values():
            last = rows[-1][0]
            within = last["origin_region"] is not None and (
                last["origin_region"] == last["destination_region"]
            )
            alive = max(ALIVE_HOURS, cfg.within_region_gap_hours()) if within else ALIVE_HOURS
            gone_after = (
                datetime.fromisoformat(last["last_seen"]) + timedelta(hours=alive)
            ).isoformat()
            if not (rows[0][0]["first_seen"] <= end <= gone_after):
                continue  # not seen yet, or not seen for a while by then
            r, total = rows[bisect_right([x["first_seen"] for x, _ in rows], end) - 1]
            if total is not None and not r["expired"]:
                totals.append(total)
        if totals:
            points.append(
                {
                    "ts": end,
                    "low": min(totals),
                    "median": statistics.median(totals),
                    "n": len(totals),
                }
            )
        day += timedelta(days=1)
    return points
