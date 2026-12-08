"""Read-only queries for the dashboard. Nothing here writes or calls the API."""

from __future__ import annotations

import json
import statistics
from datetime import datetime, timedelta

from mmscan.baseline import baseline_for, build_baselines, thin_routes
from mmscan.config import Config
from mmscan.deals import rank_deals, saving_verdict
from mmscan.offers import current_stats, load_current, route_points
from mmscan.overview import directions, in_regions, matches_place, place_options
from mmscan.report import _age_hours
from mmscan.scoring import rank_key
from mmscan.store import Store

SORTS = {
    "verdict": rank_key,
    "total": lambda s: (s.total_eur is None, s.total_eur),
    "miles": lambda s: (s.miles is None, s.miles),
    "date": lambda s: (s.date is None, s.date),
    "saving": lambda s: (s.saving_eur is None, -(s.saving_eur or 0)),
}


def recent_runs(store: Store, limit: int = 100) -> list[dict]:
    rows = store.conn.execute(
        "SELECT r.id, r.kind, r.started_at, r.finished_at, r.status, r.stats_json, "
        "r.warnings_json, (SELECT count(*) FROM api_calls c WHERE c.run_id = r.id) AS calls "
        "FROM runs r ORDER BY r.id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [
        {
            "id": r["id"],
            "kind": r["kind"],
            "started_at": r["started_at"],
            "finished_at": r["finished_at"],
            "status": r["status"],
            "calls": r["calls"],
            "stats": json.loads(r["stats_json"] or "{}"),
            "warnings": json.loads(r["warnings_json"] or "[]"),
        }
        for r in rows
    ]


def last_update(store: Store) -> str | None:
    """When a price on the pages was last confirmed by a scan; None before the first one."""
    stats = current_stats(store)
    if stats is not None:
        return stats["last_update"]
    row = store.conn.execute("SELECT max(last_seen) FROM current_offers").fetchone()
    return row[0]


def _item_matches(item: dict, s) -> bool:
    return (
        s.origin == item["origin"]
        and s.destination == item["destination"]
        and s.date is not None
        and item["date_from"] <= s.date <= item["date_to"]
        and not s.expired
        and s.total_eur is not None
    )


WATCH_SORTS = {"date": "Earliest date", "total": "Lowest price"}


def watch_items_view(
    store: Store,
    cfg: Config,
    items: list[dict],
    today: str,
    *,
    cabin: str = "",
    origin: str = "",
    destination: str = "",
    pax: int = 1,
    sort: str = "date",
) -> dict:
    """Each watchlist item with how many flights fit it now and the cheapest of them, after the
    filters. Cabin and travellers narrow the flights counted (seats below `pax` hide a flight,
    unknown seats stay); origin and destination narrow the items themselves."""
    results = load_current(store)
    regions: dict[str, str | None] = {}
    for s in results:
        regions.setdefault(s.origin, s.origin_region)
        regions.setdefault(s.destination, s.destination_region)
    out = []
    for item in items:
        if not matches_place(origin, item["origin"], regions.get(item["origin"]), cfg):
            continue
        if not matches_place(
            destination, item["destination"], regions.get(item["destination"]), cfg
        ):
            continue
        fits = [
            s
            for s in results
            if _item_matches(item, s)
            and (not cabin or s.cabin == cabin)
            and not (s.seats and s.seats < pax)
        ]
        cheapest = min(fits, key=lambda s: s.total_eur, default=None)
        out.append(
            {
                **item,
                "flights": len(fits),
                "cheapest": cheapest,
                "party_cheapest": None if cheapest is None else cheapest.total_eur * pax,
                "past": item["date_to"] < today,
            }
        )
    if sort == "total":
        out.sort(key=lambda i: (i["cheapest"] is None, i["party_cheapest"] or 0))
    else:
        out.sort(key=lambda i: (i["date_from"], i["id"]))
    return {"items": out, "places": place_options(results, cfg)}


def watch_item_view(store: Store, cfg: Config, item: dict, now: datetime) -> dict:
    """The flights that fit one watchlist item: its airports, any cabin, inside its dates."""
    fits = [
        s
        for s in load_current(store, origin=item["origin"], destination=item["destination"])
        if _item_matches(item, s)
    ]
    fits.sort(key=lambda s: (s.date or "", s.total_eur))
    rows = [
        {
            "s": s,
            "age_h": _age_hours(s.updated_at, now),
            "pricing": cfg.pricing_model(s.carriers),
        }
        for s in fits
    ]
    return {"rows": rows, "updated": last_update(store)}


def deals_view(store: Store, cfg: Config, now: datetime, direction: str = "", **filters) -> dict:
    """Every route on offer, one row per flight at its latest price; `filters` go to rank_deals."""
    everything = load_current(store)
    results = in_regions(everything, cfg, direction)
    baselines = build_baselines(everything, cfg)
    out = rank_deals(results, baselines, cfg, now, **filters)
    out["total"] = len(results)
    out["thin_routes"] = thin_routes(baselines)
    out["directions"] = directions(cfg)
    out["places"] = place_options(results, cfg)
    return out


def route_history(
    store: Store, cfg: Config, origin: str, destination: str, cabin: str, now: datetime
) -> dict:
    points = route_points(store, cfg, origin, destination, cabin, now)
    current = load_current(store, origin=origin, destination=destination, cabin=cabin)
    baselines = build_baselines(current, cfg)
    here = list(baselines.values())  # one per pricing group
    usual = max((b for b in here if b.ready), key=lambda b: b.n, default=None)
    rows = []
    for s in sorted(current, key=rank_key):
        b = baseline_for(baselines, cfg, s)
        save = b.median - s.total_eur if b and s.total_eur is not None else None
        rows.append(
            {
                "s": s,
                "usual": b.median if b else None,
                "save": save,
                "pct": save / b.median * 100 if save is not None else None,
                "verdict": saving_verdict(save / b.median * 100, cfg) if save is not None else None,
                "pricing": cfg.pricing_model(s.carriers),
            }
        )
    priced = [r for r in rows if r["save"] is not None and r["s"].expired is False]
    best = max(priced, key=lambda r: r["pct"], default=None)
    return {
        "points": points,
        "rows": rows,
        "usual": usual,
        "samples_seen": max((b.n for b in here), default=0),
        "min_samples": cfg.relative.min_samples,
        "best": best,
    }


def carrier_trust(checks: list[dict], cfg: Config) -> list[dict]:
    """Live-to-cached mile ratio per carrier from the manual checks. Dynamic carriers are always
    listed, even before a first check; fixed-chart carriers only once they have one."""
    by: dict[str, list[float]] = {}
    for c in checks:
        if c["cached_miles"]:
            by.setdefault(c["carrier"], []).append(c["live_miles"] / c["cached_miles"])
    dynamic = {c.upper() for c in cfg.dynamic_airlines}
    out = []
    for carrier in sorted(dynamic | set(by)):
        r = by.get(carrier, [])
        out.append(
            {
                "carrier": carrier,
                "basis": "dynamic" if carrier in dynamic else "fixed",
                "n": len(r),
                "median": statistics.median(r) if r else None,
                "lo": min(r) if r else None,
                "hi": max(r) if r else None,
            }
        )
    return out


def routes_view(store: Store) -> dict:
    """How much the pages cover: airport-to-airport routes with a current price, and the flights
    (route, date, cabin) on offer."""
    stats = current_stats(store)
    if stats is not None:
        return {"routes": stats["routes"], "flights": stats["flights"]}
    routes = store.conn.execute(
        "SELECT count(*) FROM (SELECT DISTINCT origin, destination FROM current_offers "
        "WHERE origin IS NOT NULL) AS pairs"
    ).fetchone()[0]
    flights = store.conn.execute("SELECT count(*) FROM current_offers").fetchone()[0]
    return {"routes": routes, "flights": flights}


def data_view(store: Store, cfg: Config, now: datetime) -> dict:
    runs = recent_runs(store, 30)
    week = (now - timedelta(days=7)).isoformat()
    last_watch = next((r for r in runs if r["kind"] == "watch"), None)
    last_full = next((r for r in runs if r["kind"] == "run"), None)
    age = cfg.usd_rate_age_days(now.date())
    watch_age_h = (
        (now - datetime.fromisoformat(last_watch["started_at"])).total_seconds() / 3600
        if last_watch
        else None
    )
    return {
        "quota": quota_view(store, cfg.api.daily_call_cap, now),
        "coverage": routes_view(store),
        "runs": runs[:10],
        "last_watch": last_watch,
        "last_full": last_full,
        "watch_age_h": watch_age_h,
        "failed_week": sum(
            1 for r in runs if r["status"] in ("failed", "partial") and r["started_at"] >= week
        ),
        "storage": _storage_view(store, cfg),
        "fx": {"rate": cfg.usd_to_eur, "age_days": age, "stale": age is None or age > 30},
        "trust": carrier_trust(store.price_checks(), cfg),
    }


def _storage_view(store: Store, cfg: Config) -> dict | None:
    from mmscan.notify import storage_usage

    try:
        return storage_usage(store.size_report(), cfg)
    except Exception:  # the page must load even if the size query is refused
        return None


def quota_view(store: Store, cap: int, now: datetime) -> dict:
    days = store.conn.execute(
        "SELECT substr(ts, 1, 10) AS day, count(*) AS n FROM api_calls "
        "GROUP BY substr(ts, 1, 10) ORDER BY day DESC LIMIT 7"
    ).fetchall()
    used = store.calls_today(now)
    return {
        "used": used,
        "cap": cap,
        "pct": min(100, round(used / cap * 100)) if cap else 0,
        "remaining_header": store.last_rate_remaining(),
        "days": [(d["day"], d["n"]) for d in days],
    }
