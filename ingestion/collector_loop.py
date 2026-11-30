"""Keep one collector job alive for about 5.5 hours and poll VBB every 15 minutes.

Why this file exists (plain English):
  The old setup started a fresh, short job every 15 minutes. GitHub often started
  those jobs late or skipped them, and every job woke up the Snowflake warehouse.
  Now one job stays alive and runs its own timing:

  * Polling: it asks VBB for departures every quarter hour. Polls happen at :01, :16,
    :31 and :46, one minute after each quarter-hour slot starts. Like a stopwatch that
    beeps one minute after each quarter-hour mark.
  * Buffering: the rows of each poll go into a bucket in memory. Nothing is sent yet.
  * Flushing: once an hour, at minute 47, the whole bucket is emptied into the warehouse
    in one batch. Like a post office that collects parcels once an hour instead of every
    time one arrives. Fewer batches means Snowflake wakes up fewer times.

  Overlapping jobs: GitHub may run two of these jobs at the same time. Both poll the same
  quarter-hour slots and both flush at :47. The MERGE in the loaders means the second copy
  updates the first one instead of duplicating it (idempotency: pressing the lift button
  twice still calls the lift once).

Run it:
    python -m ingestion.collector_loop --target dev --max-runtime-minutes 330 --poll-interval-minutes 15 --flush-minute 47
"""

from __future__ import annotations

import argparse
import signal
import sys
import time
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from ingestion import vbb_departures, weather
from ingestion.common import apply_local_retention, build_pipeline, today_in_berlin, utc_now
from ingestion.stations import STATIONS

# Defaults match the GitHub workflow. Override them with command-line flags.
DEFAULT_MAX_RUNTIME_MINUTES = 330  # just under the 340-minute job limit
DEFAULT_POLL_INTERVAL_MINUTES = 15
DEFAULT_FLUSH_MINUTE = 47  # one minute after the :46 poll

# A poll starts this many minutes after its quarter-hour slot begins (:01, :16, :31, :46).
POLL_DELAY_MINUTES = 1
# Stop polling this many minutes before the time limit, so the final flush has room.
FINAL_FLUSH_MARGIN_MINUTES = 5
# Do not start a poll if less than this many seconds remain before the stop time.
MIN_POLL_BUDGET_SECONDS = 60
# After this many failed flushes in a row, give up and exit with an error code.
MAX_CONSECUTIVE_FLUSH_FAILURES = 3

# Keys used to remove duplicate rows inside one bucket before it is loaded.
# When the same key appears twice, the newest copy is kept.
DEPARTURE_KEY = ("departure_key", "station_id", "poll_slot_utc")
QUARANTINE_KEY = ("quarantine_id",)
POLL_RUN_KEY = ("station_id", "poll_slot_utc", "run_id")


class ShutdownRequested(BaseException):
    """Raised when GitHub (SIGTERM) or Ctrl+C (SIGINT) asks the job to stop.

    It inherits from BaseException, like KeyboardInterrupt, so ordinary
    `except Exception` blocks do not swallow it by accident.
    """


# -----------------------------------------------------------------------------
# Small time helpers (all times are UTC)
# -----------------------------------------------------------------------------
def floor_to_interval(moment: datetime, interval_minutes: int) -> datetime:
    """Round a time DOWN to the start of its poll slot.

    Example with a 15-minute interval: 08:07 belongs to the 08:00 slot, 08:31 to 08:30.
    """
    utc = moment.astimezone(timezone.utc)
    minute = utc.minute - utc.minute % interval_minutes
    return utc.replace(minute=minute, second=0, microsecond=0)


def next_poll_due(now: datetime, polled_slots: set[datetime], interval_minutes: int,
                  first_poll_of_run: bool) -> datetime:
    """Work out when the next poll should happen.

    Think of a bus timetable: the bus leaves at :01 past each quarter hour.
    * If this run has not polled the current slot yet, poll right away when the run
      starts, or when we are already past the :01 mark. Otherwise wait until :01.
    * If the current slot is already done, wait for the :01 mark of the next slot.
    """
    slot = floor_to_interval(now, interval_minutes)
    slot_poll_time = slot + timedelta(minutes=POLL_DELAY_MINUTES)
    if slot not in polled_slots:
        if first_poll_of_run or now >= slot_poll_time:
            return now
        return slot_poll_time
    return slot + timedelta(minutes=interval_minutes) + timedelta(minutes=POLL_DELAY_MINUTES)


def first_flush_at(start: datetime, flush_minute: int) -> datetime:
    """The first flush time at or after the start: the next time the clock shows `flush_minute`."""
    candidate = start.astimezone(timezone.utc).replace(minute=flush_minute, second=0, microsecond=0)
    if candidate < start:
        candidate += timedelta(hours=1)
    return candidate


def keep_last(rows: list[dict[str, Any]], key_fields: tuple[str, ...]) -> list[dict[str, Any]]:
    """Remove duplicates inside one batch, keeping the newest copy of each key.

    Like a guest list with the same name written twice: count the person once.
    """
    latest: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in rows:
        latest[tuple(row[field] for field in key_fields)] = row
    return list(latest.values())


def stamp(moment: datetime) -> str:
    """A short UTC timestamp for log lines, for example 2026-11-24 08:16:00Z."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


def describe_error(error: BaseException) -> str:
    """A short, safe description of an error: class name plus the first 200 characters."""
    return f"{type(error).__name__}: {str(error)[:200]}"


# -----------------------------------------------------------------------------
# The loop itself
# -----------------------------------------------------------------------------
class CollectorLoop:
    """Poll VBB on the quarter hour, keep a bucket of rows, and flush it once an hour."""

    def __init__(self, *, target: str, max_runtime_minutes: int, poll_interval_minutes: int,
                 flush_minute: int,
                 now: Callable[[], datetime] = utc_now,
                 sleep: Callable[[float], None] = time.sleep,
                 vbb_client: httpx.Client | None = None,
                 weather_client: httpx.Client | None = None,
                 local_db_path: Path | None = None,
                 pipelines_dir: Path | None = None,
                 run_id: str | None = None,
                 fallback_client: httpx.Client | None = None) -> None:
        # Settings from the command line.
        self.target = target
        # One label for the whole run, stamped on every logbook row it writes.
        self.run_id = run_id or vbb_departures.make_run_id()
        self.max_runtime_minutes = max_runtime_minutes
        self.poll_interval_minutes = poll_interval_minutes
        self.flush_minute = flush_minute
        # Clock and sleep are passed in, so tests can fast-forward through hours.
        self.now = now
        self.sleep = sleep
        # Optional HTTP clients and database location (tests use fakes and temp files).
        self.vbb_client = vbb_client
        self.fallback_client = fallback_client
        self.weather_client = weather_client
        self.local_db_path = local_db_path
        self.pipelines_dir = pipelines_dir

        # The bucket: rows waiting for the next flush.
        self.departures: list[dict[str, Any]] = []
        self.quarantine: list[dict[str, Any]] = []
        self.poll_runs: list[dict[str, Any]] = []

        # Bookkeeping for the flush policy and the final summary.
        self.consecutive_failures = 0
        self.gave_up = False
        self.polls_done = 0
        self.rows_loaded = 0
        self.flush_log: list[tuple[str, datetime, bool]] = []  # (reason, time, succeeded)

    # ----- small helpers -----
    def _clock_seconds(self) -> float:
        """The current time as seconds, for the poll budget timer in vbb_departures."""
        return self.now().timestamp()

    def _log(self, message: str) -> None:
        """Print one short line. Flushed at once so GitHub shows it live. Never print secrets."""
        print(f"[{stamp(self.now())}] {message}", flush=True)

    def buffer_size(self) -> int:
        """How many rows are waiting in the bucket."""
        return len(self.departures) + len(self.quarantine) + len(self.poll_runs)

    # ----- one poll -----
    def poll(self, client: httpx.Client, budget_seconds: float,
             fallback: httpx.Client | None = None) -> None:
        """Poll all 24 stations once and put the results into the bucket."""
        polled_at = self.now()
        try:
            departures, quarantine, poll_runs = vbb_departures.collect_once(
                client, STATIONS, polled_at, sleep=self.sleep,
                budget_seconds=budget_seconds, clock=self._clock_seconds,
                run_id=self.run_id, fallback_client=fallback,
            )
        except Exception as error:  # A broken poll must not stop the whole job.
            self._log(f"poll {stamp(polled_at)} FAILED, nothing added: {describe_error(error)}")
            return

        self.polls_done += 1
        self.departures.extend(departures)
        self.quarantine.extend(quarantine)
        self.poll_runs.extend(poll_runs)

        counts = Counter(row["status"] for row in poll_runs)
        self._log(
            f"poll {stamp(polled_at)}: stations ok={counts['ok']} empty={counts['ok_empty']} "
            f"error={counts['error']} skipped={counts['skipped_budget']} "
            f"fallback={sum(1 for row in poll_runs if row['api_source'] == 'fallback')} "
            f"capped={sum(1 for row in poll_runs if row['hit_result_cap'])} | "
            f"departures={len(departures)} quarantined={len(quarantine)} budget={int(budget_seconds)}s"
        )

    # ----- one flush -----
    def flush(self, reason: str) -> bool:
        """Load the bucket into the warehouse, then load today's weather.

        VBB goes first. The bucket is emptied only after the VBB load succeeds, so a
        failed flush keeps everything for the next attempt. Weather goes second: if it
        fails, the VBB rows are already safe.
        Returns True when the VBB part succeeded (or there was nothing to load).
        """
        flushed_at = self.now()

        if self.buffer_size() > 0:
            departures = keep_last(self.departures, DEPARTURE_KEY)
            quarantine = keep_last(self.quarantine, QUARANTINE_KEY)
            poll_runs = keep_last(self.poll_runs, POLL_RUN_KEY)
            try:
                pipeline = build_pipeline(self.target, "vbb_departures", self.local_db_path, self.pipelines_dir)
                vbb_departures.load(pipeline, departures, quarantine, poll_runs)
                if self.target == "dev" and departures:
                    apply_local_retention(pipeline, "vbb_departures", "poll_slot_utc")
            except Exception as error:
                # Keep the bucket. The next flush sends it again; the MERGE makes that safe.
                self.consecutive_failures += 1
                self.flush_log.append((reason, flushed_at, False))
                self._log(
                    f"flush ({reason}) FAILED, {self.buffer_size()} rows kept for the next flush "
                    f"(failure {self.consecutive_failures} of {MAX_CONSECUTIVE_FLUSH_FAILURES}): "
                    f"{describe_error(error)}"
                )
                if self.consecutive_failures >= MAX_CONSECUTIVE_FLUSH_FAILURES:
                    self.gave_up = True
                return False

            self.rows_loaded += len(departures) + len(quarantine) + len(poll_runs)
            self._log(
                f"flush ({reason}) loaded: departures={len(departures)} "
                f"quarantined={len(quarantine)} poll_log_rows={len(poll_runs)}"
            )
            # Empty the bucket only now that the load has succeeded.
            self.departures.clear()
            self.quarantine.clear()
            self.poll_runs.clear()
        else:
            self._log(f"flush ({reason}): nothing buffered from VBB")

        self.consecutive_failures = 0

        # Weather is a separate load, after the VBB data is safe.
        try:
            summary = weather.run(
                self.target, today_in_berlin(), client=self.weather_client,
                local_db_path=self.local_db_path, pipelines_dir=self.pipelines_dir,
            )
            self._log(f"flush ({reason}) weather loaded: hours={summary['hours_loaded']} "
                      f"quarantined={summary['quarantined']}")
        except Exception as error:
            self._log(f"flush ({reason}) weather FAILED, VBB rows are safe; weather is retried at the next flush: "
                      f"{describe_error(error)}")

        self.flush_log.append((reason, flushed_at, True))
        return True

    # ----- the main loop -----
    def run(self) -> int:
        """Run until the time limit, a stop signal or too many failures.

        Returns the exit code: 0 when everything was loaded, 1 when rows were lost
        or the job gave up after repeated flush failures.
        """
        start = self.now()
        # Stop polling early enough that the final flush finishes inside the time limit.
        # Short test runs get a smaller margin (one third of the run) so they still work.
        margin_minutes = min(FINAL_FLUSH_MARGIN_MINUTES, self.max_runtime_minutes // 3)
        stop_at = start + timedelta(minutes=self.max_runtime_minutes - margin_minutes)
        next_flush_at = first_flush_at(start, self.flush_minute)
        polled_slots: set[datetime] = set()
        first_poll = True

        # Primary and fallback API clients. Clients passed in (tests) are not closed here.
        own_client = self.vbb_client is None
        client = self.vbb_client or vbb_departures.make_vbb_client()
        fallback = self.fallback_client
        own_fallback = False
        if fallback is None and own_client:
            fallback = vbb_departures.make_fallback_client()
            own_fallback = True
        self._log(f"collector started: run_id={self.run_id} target={self.target} stop_at={stamp(stop_at)} "
                  f"interval={self.poll_interval_minutes}min flush_minute={self.flush_minute}")
        try:
            while not self.gave_up:
                current = self.now()
                if current >= stop_at:
                    break

                # Time to flush?
                if current >= next_flush_at:
                    self.flush("scheduled")
                    next_flush_at += timedelta(hours=1)
                    continue

                # Time to poll? Only start a poll if it can finish before the stop time.
                due = next_poll_due(current, polled_slots, self.poll_interval_minutes, first_poll)
                if due <= current:
                    budget = min(float(vbb_departures.VBB_POLL_BUDGET_SECONDS),
                                 (stop_at - current).total_seconds())
                    if budget < MIN_POLL_BUDGET_SECONDS:
                        break
                    self.poll(client, budget, fallback)
                    polled_slots.add(floor_to_interval(current, self.poll_interval_minutes))
                    first_poll = False
                    continue

                # Nothing to do until the next poll, flush or stop time: sleep until then.
                wake_at = min(due, next_flush_at, stop_at)
                self.sleep((wake_at - current).total_seconds())
        except ShutdownRequested as note:
            self._log(f"stop requested ({note}): flushing what is buffered")
        finally:
            # Always try one last flush, even after a crash or a stop signal.
            self.flush("final")
            if own_client:
                client.close()
            if own_fallback and fallback is not None:
                fallback.close()

        self._log(f"collector finished: polls={self.polls_done} rows_loaded={self.rows_loaded} "
                  f"rows_still_buffered={self.buffer_size()} gave_up={self.gave_up}")
        return 1 if (self.gave_up or self.buffer_size() > 0) else 0


# -----------------------------------------------------------------------------
# Command line
# -----------------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Read and check the command-line options."""
    parser = argparse.ArgumentParser(
        description="Poll VBB every 15 minutes in one long-running job and flush to the warehouse hourly."
    )
    parser.add_argument("--target", choices=["dev", "prod"], default="dev",
                        help="dev = local DuckDB file, prod = Snowflake (needs SNOWFLAKE_* environment variables)")
    parser.add_argument("--max-runtime-minutes", type=int, default=DEFAULT_MAX_RUNTIME_MINUTES,
                        help="total job length in minutes (default 330)")
    parser.add_argument("--poll-interval-minutes", type=int, default=DEFAULT_POLL_INTERVAL_MINUTES,
                        help="minutes between polls; must divide 60 evenly (default 15)")
    parser.add_argument("--flush-minute", type=int, default=DEFAULT_FLUSH_MINUTE,
                        help="minute of every hour when the buffer is loaded (default 47)")
    args = parser.parse_args(argv)

    if args.max_runtime_minutes < 2:
        parser.error("--max-runtime-minutes must be at least 2")
    if args.poll_interval_minutes < 1 or 60 % args.poll_interval_minutes != 0:
        parser.error("--poll-interval-minutes must divide 60 evenly (1, 2, 3, 4, 5, 6, 10, 12, 15, 20, 30 or 60)")
    if not 0 <= args.flush_minute <= 59:
        parser.error("--flush-minute must be between 0 and 59")
    return args


def install_stop_signal_handlers() -> dict[int, Any]:
    """Turn SIGTERM (GitHub cancel or timeout) and SIGINT (Ctrl+C) into a polite stop.

    The handler raises ShutdownRequested, so the loop stops and runs its final flush.
    A second signal is ignored, so the final flush is never cut off half way.
    Returns the old handlers so they can be put back afterwards.
    """
    state = {"requested": False}

    def on_signal(signum: int, frame: Any) -> None:
        if state["requested"]:
            return
        state["requested"] = True
        raise ShutdownRequested(f"signal {signum}")

    previous: dict[int, Any] = {}
    for name in ("SIGTERM", "SIGINT"):
        signum = getattr(signal, name, None)  # SIGTERM may be missing on some platforms
        if signum is not None:
            previous[signum] = signal.signal(signum, on_signal)
    return previous


def restore_signal_handlers(previous: dict[int, Any]) -> None:
    """Put back the signal handlers that were active before the job started."""
    for signum, handler in previous.items():
        if handler is not None:
            signal.signal(signum, handler)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    previous_handlers = install_stop_signal_handlers()
    try:
        loop = CollectorLoop(
            target=args.target,
            max_runtime_minutes=args.max_runtime_minutes,
            poll_interval_minutes=args.poll_interval_minutes,
            flush_minute=args.flush_minute,
        )
        return loop.run()
    finally:
        restore_signal_handlers(previous_handlers)


if __name__ == "__main__":
    sys.exit(main())
