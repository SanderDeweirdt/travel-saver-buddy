from contextlib import nullcontext
from datetime import UTC, datetime, timedelta

import pytest

from mmscan.idle import IdleStopper, mark_web_use, release_database, scan_running, web_used_within
from mmscan.store import Store

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
IDLE = 15 * 60


class FakeControl:
    def __init__(self, running=True):
        self.running = running
        self.stopped = 0

    def is_running(self):
        return self.running

    def stop(self):
        self.stopped += 1
        self.running = False


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.db")
    yield s
    s.close()


def run(store, status, started):
    store.conn.execute(
        "INSERT INTO runs(kind, started_at, status, config_json) VALUES ('run', ?, ?, '{}')",
        (started.isoformat(), status),
    )
    store.conn.commit()


def test_web_use_marker_is_read_back_within_the_window(store):
    assert not web_used_within(store, NOW, IDLE)
    mark_web_use(store, NOW - timedelta(minutes=5))
    assert web_used_within(store, NOW, IDLE)
    mark_web_use(store, NOW - timedelta(minutes=20))  # replaces the older marker
    assert not web_used_within(store, NOW, IDLE)


def test_scan_running_ignores_finished_and_long_dead_runs(store):
    run(store, "ok", NOW - timedelta(minutes=10))
    run(store, "running", NOW - timedelta(hours=5))  # a crashed run never closed
    assert not scan_running(store, NOW)
    run(store, "running", NOW - timedelta(minutes=30))
    assert scan_running(store, NOW)


def test_release_keeps_postgres_while_a_scan_runs_or_the_dashboard_is_in_use(store):
    control = FakeControl()
    run(store, "running", NOW - timedelta(minutes=5))
    assert release_database(store, control, NOW, IDLE) == "a scan is running"
    store.conn.execute("DELETE FROM runs")
    mark_web_use(store, NOW - timedelta(minutes=2))
    assert release_database(store, control, NOW, IDLE) == "the dashboard is in use"
    assert control.stopped == 0


def test_release_stops_postgres_when_nothing_needs_it(store):
    control = FakeControl()
    assert release_database(store, control, NOW, IDLE) == "stopped"
    assert control.stopped == 1


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def stopper(store, control, clock):
    return IdleStopper(
        control, lambda: nullcontext(store), idle_seconds=IDLE, clock=clock, now=lambda: NOW
    )


def test_idle_stopper_waits_for_the_idle_window_then_stops_once(store):
    clock, control = Clock(), FakeControl()
    s = stopper(store, control, clock)
    s.touch()
    clock.t += IDLE - 1
    assert s.tick() == "in use" and control.stopped == 0
    clock.t += 2
    assert s.tick() == "stopped" and control.stopped == 1
    assert s.tick() == "quiet"  # no more checks, so nothing wakes the database again
    s.touch()
    clock.t += IDLE + 1
    control.running = True
    assert s.tick() == "stopped" and control.stopped == 2


def test_idle_stopper_never_stops_during_a_scan_and_retries_later(store):
    clock, control = Clock(), FakeControl()
    s = stopper(store, control, clock)
    s.touch()
    clock.t += IDLE + 1
    run(store, "running", NOW - timedelta(minutes=5))
    assert s.tick() == "a scan is running" and control.stopped == 0
    store.conn.execute("UPDATE runs SET status = 'ok'")
    store.conn.commit()
    clock.t += 60
    assert s.tick() == "stopped"


def test_idle_stopper_does_not_touch_the_database_when_postgres_is_already_off(store):
    clock, control = Clock(), FakeControl(running=False)

    def no_store():
        raise AssertionError("must not connect: that would wake Postgres")

    s = IdleStopper(control, no_store, idle_seconds=IDLE, clock=clock, now=lambda: NOW)
    s.touch()
    clock.t += IDLE + 1
    assert s.tick() == "quiet"


def test_idle_stopper_records_use_at_most_every_five_minutes(store):
    clock, control = Clock(), FakeControl()
    s = stopper(store, control, clock)
    s.touch()
    assert s.tick() == "in use" and web_used_within(store, NOW, 60)
    store.conn.execute("DELETE FROM settings")
    store.conn.commit()
    clock.t += 60
    s.touch()
    s.tick()
    assert not web_used_within(store, NOW, 60)  # too soon to write again
    clock.t += 300
    s.touch()
    s.tick()
    assert web_used_within(store, NOW, 60)


def test_idle_stopper_skips_the_record_when_postgres_is_off(store):
    clock, control = Clock(), FakeControl(running=False)
    s = stopper(store, control, clock)
    s.touch()
    assert s.tick() == "in use"
    assert not web_used_within(store, NOW, 60)
