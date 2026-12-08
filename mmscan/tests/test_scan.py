import json
from datetime import date
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from mmscan.cli import app
from mmscan.client import Client
from mmscan.config import Config, Program
from mmscan.scan import (
    item_requests,
    paginate,
    planned_requests,
    region_requests,
    run_scan,
    scan_regions,
    scan_watchlist,
)
from mmscan.store import Store

KEY = "pro_SECRETKEY123"
SYN = Path(__file__).parent / "fixtures" / "synthetic"
TODAY = date(2026, 10, 11)


def make(tmp_path, handler, cap=300):
    store = Store(tmp_path / "db.sqlite")
    client = Client(
        KEY, store, None, cap, transport=httpx.MockTransport(handler), sleep=lambda s: None
    )
    return client, store


def page(ids, has_more, cursor=None):
    body = {"data": [{"ID": i} for i in ids], "count": len(ids), "hasMore": has_more}
    if cursor is not None:
        body["cursor"] = cursor
    return httpx.Response(200, json=body, headers={"X-RateLimit-Remaining": "900"})


def cfg_from(default_config_dict, **overrides) -> Config:
    return Config.model_validate({**default_config_dict, **overrides})


def test_paginate_dedupes_and_follows_cursor(tmp_path):
    pages = [page(["a", "b"], True, "c1"), page(["b", "c"], False)]
    seen = []

    def handler(req):
        seen.append(dict(req.url.params))
        return pages.pop(0)

    client, _ = make(tmp_path, handler)
    items, warnings = paginate(client, "availability", {"source": "lufthansa"}, take=2)
    assert [i["ID"] for i in items] == ["a", "b", "c"]
    assert warnings == []
    assert "skip" not in seen[0] and "cursor" not in seen[0]
    assert seen[1]["skip"] == "2" and seen[1]["cursor"] == "c1"


def test_paginate_stops_on_no_new_ids(tmp_path):
    calls = []

    def handler(req):
        calls.append(1)
        return page(["a", "b"], True, "c1")

    client, _ = make(tmp_path, handler)
    items, warnings = paginate(client, "availability", {}, take=2)
    assert [i["ID"] for i in items] == ["a", "b"]
    assert len(calls) == 2
    assert len(warnings) == 1 and "no new ID" in warnings[0]


def test_two_cabins_send_no_cabin_param(tmp_path, default_config_dict):
    sent = []

    def handler(req):
        sent.append(dict(req.url.params))
        return page([], False)

    client, store = make(tmp_path, handler)
    run = store.start_run("scan", "{}")
    cfg = cfg_from(default_config_dict)
    scan_regions(client, store, cfg, run, TODAY)
    assert len(sent) == 2
    assert all("cabin" not in p for p in sent)
    assert sent[0]["origin_region"] == "Europe" and sent[0]["destination_region"] == "Asia"
    assert sent[0]["start_date"] == "2026-10-11" and sent[0]["end_date"] == "2027-04-09"
    assert sent[0]["include_filtered"] == "false" and sent[0]["min_cabin_pct"] == "100"

    sent.clear()
    scan_regions(client, store, cfg_from(default_config_dict, cabins=["business"]), run, TODAY)
    assert all(p["cabin"] == "business" for p in sent)


def test_watchlist_stores_trips_with_fees(tmp_path, default_config_dict):
    body = json.loads((SYN / "search.json").read_text())
    sent = []

    def handler(req):
        sent.append(dict(req.url.params))
        return httpx.Response(200, json=body, headers={"X-RateLimit-Remaining": "900"})

    client, store = make(tmp_path, handler)
    run = store.start_run("scan", "{}")
    cfg = cfg_from(default_config_dict)
    assert scan_watchlist(client, store, cfg, run, TODAY)["watchlist_results"] == 0  # no items
    assert sent == []
    store.add_watch_item("MUC", "SIN", "2026-12-01", "2026-12-31")
    stats = scan_watchlist(client, store, cfg, run, TODAY)
    assert len(sent) == 1
    assert (sent[0]["origin_airport"], sent[0]["destination_airport"]) == ("MUC", "SIN")
    assert sent[0]["order_by"] == "lowest_mileage" and sent[0]["include_trips"] == "true"
    assert stats["watchlist_results"] == 1
    rows = store.conn.execute(
        "SELECT cabin, mileage_cost, total_taxes, taxes_currency FROM trips ORDER BY id"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        ("business", 60000, 39850, "EUR"),
        ("economy", 35000, 12900, ""),
    ]
    fetch = store.conn.execute("SELECT status, updated_at FROM trip_fetches").fetchone()
    assert tuple(fetch) == ("ok", "2026-10-10T08:00:00Z")
    kind = store.conn.execute("SELECT origin_kind FROM availabilities").fetchone()[0]
    assert kind == "watchlist"


def test_dry_run_sends_nothing_and_lists_requests(tmp_path, monkeypatch, default_config_dict):
    reqs = planned_requests(cfg_from(default_config_dict), TODAY)
    assert [p for p, _ in reqs] == ["availability", "availability"]
    assert all(params["take"] == 1000 for _, params in reqs)

    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.yaml").write_text(json.dumps(default_config_dict))
    result = CliRunner().invoke(app, ["scan", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "Would start with 2 requests" in result.output
    assert not (tmp_path / "data").exists()


def test_cap_mid_scan_marks_run_partial(tmp_path, default_config_dict):
    pages = [page(["a", "b"], True, "c1"), page(["c"], True)]

    def handler(req):
        return pages.pop(0)

    client, store = make(tmp_path, handler, cap=2)
    run = store.start_run("scan", "{}")
    status, stats = run_scan(client, store, cfg_from(default_config_dict), run, TODAY)
    assert status == "partial"
    assert stats["region_results"] == 3  # both pages kept
    assert stats["calls"] == 2
    row = store.conn.execute("SELECT status, warnings_json FROM runs WHERE id=?", (run,)).fetchone()
    assert row["status"] == "partial"
    assert "daily_call_cap" in row["warnings_json"]


def test_quota_reads_last_header(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    store = Store(tmp_path / "data" / "mmscan.db")
    store.record_call(None, "/availability", {}, 200, 5, 10, 812)
    store.close()
    result = CliRunner().invoke(app, ["quota"])
    assert result.exit_code == 0, result.output
    assert "812" in result.output
    assert "1 of cap 300" in result.output


def test_repo_config_also_scans_flights_within_asia():
    from pathlib import Path

    from mmscan.config import load_config

    cfg = load_config(Path(__file__).resolve().parents[1] / "config.yaml")
    pairs = {(p["origin_region"], p["destination_region"]) for _, p in region_requests(cfg, TODAY)}
    assert pairs == {("Europe", "Asia"), ("Asia", "Europe"), ("Asia", "Asia")}


def test_repo_config_scans_the_enabled_programs():
    from pathlib import Path

    from mmscan.config import load_config

    cfg = load_config(Path(__file__).resolve().parents[1] / "config.yaml")
    all_reqs = [p for _, p in region_requests(cfg, TODAY)]
    within = [p["source"] for p in all_reqs if p["origin_region"] == p["destination_region"]]
    between = [p["source"] for p in all_reqs if p["origin_region"] != p["destination_region"]]
    enabled = {k for k, p in cfg.programs.items() if p.enabled}
    # Within Asia only partner programs answer (Miles & More returns nothing there).
    assert "singapore" in within and "lufthansa" not in within and set(within) <= enabled
    # Between regions: Miles & More and every enabled program, once per direction.
    assert set(between) == {cfg.source} | enabled and len(between) == 2 * len(set(between))
    assert "flyingblue" in between and "emirates" not in between  # Emirates is switched off


def test_config_rejects_a_source_the_docs_do_not_list(default_config_dict):
    with pytest.raises(ValueError, match="unknown seats.aero source"):
        cfg_from(default_config_dict, programs={"lifemiles": {"enabled": True}})


def test_bad_source_is_skipped_not_fatal(tmp_path, default_config_dict):
    def handler(req):
        if req.url.params["source"] == "nope":
            return httpx.Response(400, json={"error": True, "code": "invalid_source"})
        source = req.url.params["source"]
        return page([f"{source}-a", f"{source}-b"], False)

    cfg = cfg_from(
        default_config_dict,
        region_pairs=[{"origin": "Europe", "destination": "Asia"}],
        programs={"united": {"enabled": True}},
    )
    # Config loading rejects unknown sources, so slip one in afterwards: the API can still answer
    # 400 for a source the docs list (for example one it has retired).
    cfg.programs["nope"] = Program(enabled=True)
    client, store = make(tmp_path, handler)
    run = store.start_run("scan", "{}")
    status, stats = run_scan(client, store, cfg, run, TODAY)
    assert status == "ok"
    assert stats["region_results"] == 4  # Miles & More and united ran, nope was skipped
    assert any("skipped source nope" in w for w in stats["warnings"])


def test_only_enabled_programs_are_requested(default_config_dict):
    cfg = cfg_from(
        default_config_dict,
        region_pairs=[
            {"origin": "Europe", "destination": "Asia"},
            {"origin": "Asia", "destination": "Asia"},
        ],
        programs={
            "singapore": {"enabled": True, "within_region": True},
            "flyingblue": {"enabled": True},
            "united": {"enabled": False, "within_region": True},
        },
    )
    long_haul, asia = cfg.region_pairs
    assert cfg.sources_for(long_haul) == ["lufthansa", "singapore", "flyingblue"]
    assert cfg.sources_for(asia) == ["singapore"]  # flyingblue is not within_region
    assert cfg.is_bookable(None) and cfg.is_bookable("flyingblue") and not cfg.is_bookable("united")
    assert not cfg.is_bookable("not-a-program")


def test_watchlist_items_become_narrow_searches(default_config_dict):
    cfg = cfg_from(default_config_dict)
    items = [
        {"origin": "FRA", "destination": "SIN", "date_from": "2026-12-01", "date_to": "2026-12-20"},
        {"origin": "MUC", "destination": "BKK", "date_from": "2026-01-01", "date_to": "2026-01-05"},
    ]
    reqs = item_requests(cfg, TODAY, items)
    assert len(reqs) == 1  # the second window has passed
    path, params = reqs[0]
    assert path == "search"
    assert params["origin_airport"] == "FRA" and params["destination_airport"] == "SIN"
    assert params["start_date"] == max(date(2026, 12, 1), TODAY).isoformat()
    assert params["end_date"] == "2026-12-20"
    assert params["sources"].split(",")[0] == cfg.source


def test_within_region_pairs_follow_their_weekdays(default_config_dict):
    pairs = [
        {"origin": "Europe", "destination": "Asia"},
        {"origin": "Asia", "destination": "Asia"},
    ]
    cfg = cfg_from(
        default_config_dict,
        region_pairs=pairs,
        programs={"singapore": {"enabled": True, "within_region": True}},
        within_region_days=["sun"],
    )
    sunday, monday = date(2026, 10, 11), date(2026, 10, 12)

    def regions(day):
        return {(p["origin_region"], p["destination_region"]) for _, p in region_requests(cfg, day)}

    assert regions(sunday) == {("Europe", "Asia"), ("Asia", "Asia")}
    assert regions(monday) == {("Europe", "Asia")}  # Asia to Asia waits for Sunday
    assert cfg.within_region_gap_hours() == 8 * 24  # a week between scans, plus a day
    every_day = cfg_from(
        default_config_dict,
        region_pairs=pairs,
        within_region_days=["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
    )
    assert every_day.within_region_gap_hours() == 2 * 24
    assert every_day.pair_due(every_day.region_pairs[1], monday)
