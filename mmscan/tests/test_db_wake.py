import psycopg
import pytest

from mmscan import db


class FakeControl:
    def __init__(self):
        self.started = 0

    def start(self):
        self.started += 1


@pytest.fixture
def attempts(monkeypatch):
    """psycopg.connect that fails `fail` times, then returns a marker object."""
    state = {"calls": 0, "fail": 0}

    def connect(url, **kw):
        state["calls"] += 1
        if state["calls"] <= state["fail"]:
            raise psycopg.OperationalError("down")
        return "conn"

    monkeypatch.setattr(db.psycopg, "connect", connect)
    monkeypatch.setattr(db.time, "sleep", lambda s: None)
    return state


def test_a_failed_connect_starts_postgres_once_and_keeps_trying(attempts, monkeypatch):
    control = FakeControl()
    monkeypatch.setattr(db, "wake_control", lambda: control)
    attempts["fail"] = 9
    assert db._connect("postgresql://x") == "conn"
    assert control.started == 1 and attempts["calls"] == 10


def test_waits_about_three_minutes_for_a_database_that_is_starting(attempts, monkeypatch):
    monkeypatch.setattr(db, "wake_control", lambda: FakeControl())
    attempts["fail"] = 99
    with pytest.raises(psycopg.OperationalError):
        db._connect("postgresql://x")
    assert attempts["calls"] == db.WAKE_ATTEMPTS == 18


def test_without_a_control_the_old_short_retry_applies(attempts, monkeypatch):
    monkeypatch.setattr(db, "wake_control", lambda: None)
    attempts["fail"] = 99
    with pytest.raises(psycopg.OperationalError):
        db._connect("postgresql://x")
    assert attempts["calls"] == db.CONNECT_ATTEMPTS


def test_a_failing_wake_up_does_not_hide_the_connection_error(attempts, monkeypatch):
    class Broken:
        def start(self):
            raise RuntimeError("api down")

    monkeypatch.setattr(db, "wake_control", lambda: Broken())
    attempts["fail"] = 99
    with pytest.raises(psycopg.OperationalError):
        db._connect("postgresql://x")
