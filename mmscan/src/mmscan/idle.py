"""Stop the Postgres service when nothing needs it, so Railway stops billing its memory.

The dashboard keeps track of its own use in memory (asking the database would wake it) and the
scanner stops the database after a scan unless the dashboard is in use. Both look at the
`runs` table first: a scan in progress is never interrupted.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime, timedelta

from mmscan.store import Store

log = logging.getLogger("mmscan.idle")

WEB_USE_KEY = "last_web_use"
SCAN_MAX_HOURS = 3  # a run still "running" after this long crashed without closing itself
MARK_EVERY_SECONDS = 300


def mark_web_use(store: Store, now: datetime) -> None:
    store.conn.execute("DELETE FROM settings WHERE key = ?", (WEB_USE_KEY,))
    store.conn.execute(
        "INSERT INTO settings(key, value, updated_at) VALUES (?, ?, ?)",
        (WEB_USE_KEY, now.isoformat(), now.isoformat()),
    )
    store.conn.commit()


def web_used_within(store: Store, now: datetime, seconds: float) -> bool:
    row = store.conn.execute("SELECT value FROM settings WHERE key = ?", (WEB_USE_KEY,)).fetchone()
    if not row:
        return False
    return now - datetime.fromisoformat(row[0]) < timedelta(seconds=seconds)


def scan_running(store: Store, now: datetime) -> bool:
    since = (now - timedelta(hours=SCAN_MAX_HOURS)).isoformat()
    row = store.conn.execute(
        "SELECT count(*) FROM runs WHERE status = 'running' AND started_at > ?", (since,)
    ).fetchone()
    return row[0] > 0


def release_database(store: Store, control, now: datetime, idle_seconds: float) -> str:
    """Stop Postgres unless a scan is running or the dashboard was used recently. Returns what
    happened, in words."""
    if scan_running(store, now):
        return "a scan is running"
    if web_used_within(store, now, idle_seconds):
        return "the dashboard is in use"
    control.stop()
    return "stopped"


class IdleStopper:
    """Dashboard side: `touch()` on every real request; `tick()` once a minute from a thread."""

    def __init__(
        self,
        control,
        open_store: Callable[[], AbstractContextManager[Store]],
        idle_seconds: float,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] | None = None,
    ):
        self._control = control
        self._open = open_store
        self._idle = idle_seconds
        self._clock = clock
        self._now = now or (lambda: datetime.now().astimezone())
        self._last_touch = clock()
        self._touched = False
        self._asleep = True  # nothing to check until the first request
        self._last_mark: float | None = None

    def touch(self) -> None:
        self._last_touch = self._clock()
        self._touched = True
        self._asleep = False

    def tick(self) -> str:
        if self._asleep or not self._touched:
            return "quiet"
        idle_for = self._clock() - self._last_touch
        if idle_for < self._idle:
            self._mark_use()
            return "in use"
        if not self._control.is_running():
            self._asleep = True  # already off (the scanner stopped it): do not wake it to look
            return "quiet"
        with self._open() as store:
            if scan_running(store, self._now()):
                return "a scan is running"
        self._control.stop()
        self._asleep = True
        return "stopped"

    def _mark_use(self) -> None:
        now = self._clock()
        if self._last_mark is not None and now - self._last_mark < MARK_EVERY_SECONDS:
            return
        if not self._control.is_running():
            return
        with self._open() as store:
            mark_web_use(store, self._now())
        self._last_mark = now

    def run_forever(self, every: float = 60) -> None:
        while True:
            time.sleep(every)
            try:
                self.tick()
            except Exception as e:  # a failed check must not end the thread; try again next minute
                log.warning("idle check failed: %s", e)

    def start(self) -> None:
        threading.Thread(target=self.run_forever, name="idle-stopper", daemon=True).start()
