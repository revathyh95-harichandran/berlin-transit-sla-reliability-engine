"""Tests for the long-running collector loop, using a fake clock.

The fake clock only moves when the loop sleeps, so a simulated 2-hour window runs in
well under a second. Nothing calls the real VBB, Open-Meteo or Snowflake: every HTTP
request is answered by a fake transport, and every table lives in a temporary DuckDB file.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import duckdb
import httpx
import pytest

from ingestion import collector_loop, vbb_departures
from ingestion.collector_loop import CollectorLoop, ShutdownRequested, first_flush_at, next_poll_due
from ingestion.stations import STATIONS
from ingestion.tests.conftest import FakeClock, json_response, make_mock_client

WEATHER_HOURS = 24


@pytest.fixture
def window_start() -> datetime:
    """The top of the current UTC hour.

    The real current time keeps the 14-day local retention from deleting the test rows.
    """
    return datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)


@pytest.fixture
def vbb_client(make_raw_departure: Callable[..., dict[str, Any]], window_start: datetime) -> httpx.Client:
    """A fake VBB: every station returns two departures that leave five minutes after the window start."""
    planned = window_start + timedelta(minutes=5)

    def handler(request: httpx.Request) -> httpx.Response:
        station_id = request.url.path.split("/")[2]  # path looks like /stops/<id>/departures
        departures = [
            make_raw_departure(
                tripId=f"trip-{station_id}-{number}",
                plannedWhen=planned.isoformat(),
                when=planned.isoformat(),
                delay=0,
            )
            for number in range(2)
        ]
        return json_response({"departures": departures})

    return make_mock_client(handler)


@pytest.fixture
def weather_client(window_start: datetime) -> httpx.Client:
    """A fake Open-Meteo answer with 24 hours of weather on the window's day."""
    day = window_start.date().isoformat()
    n = WEATHER_HOURS
    payload = {"hourly": {
        "time": [f"{day}T{hour:02d}:00" for hour in range(n)],
        "temperature_2m": [4.0] * n,
        "precipitation": [0.0] * n,
        "rain": [0.0] * n,
        "snowfall": [0.0] * n,
        "wind_speed_10m": [10.0] * n,
        "wind_gusts_10m": [20.0] * n,
        "weather_code": [1] * n,
    }}
    return make_mock_client(lambda request: json_response(payload), base_url="https://api.open-meteo.com")


def run_loop(clock: FakeClock, tmp_db: Path, pipelines_dir: Path, vbb: httpx.Client, weather_client: httpx.Client,
             max_runtime_minutes: int = 120, sleep: Callable[[float], None] | None = None,
             run_id: str = "test-run", **extra: Any) -> tuple[int, CollectorLoop]:
    """Build a loop on top of the fake clock and run it. Returns (exit code, loop object)."""
    loop = CollectorLoop(
        target="dev",
        max_runtime_minutes=max_runtime_minutes,
        poll_interval_minutes=15,
        flush_minute=47,
        now=clock.now,
        sleep=sleep or clock.sleep,
        vbb_client=vbb,
        weather_client=weather_client,
        local_db_path=tmp_db,
        pipelines_dir=pipelines_dir,
        run_id=run_id,
        **extra,
    )
    return loop.run(), loop


def table_count(db: Path, table: str) -> int:
    with duckdb.connect(str(db), read_only=True) as con:
        return con.execute(f"SELECT COUNT(*) FROM transit.{table}").fetchone()[0]  # nosec B608


def duplicate_departure_keys(db: Path) -> int:
    with duckdb.connect(str(db), read_only=True) as con:
        return con.execute(
            "SELECT COUNT(*) FROM (SELECT departure_key, station_id, poll_slot_utc FROM transit.vbb_departures "
            "GROUP BY ALL HAVING COUNT(*) > 1)"
        ).fetchone()[0]


# -----------------------------------------------------------------------------
# Scheduling rules (pure functions, no I/O)
# -----------------------------------------------------------------------------
def test_polls_land_one_minute_after_each_quarter_hour(window_start):
    slot = window_start  # the :00 slot
    # Slot :00 already polled: the next poll is at :16 (slot :15 plus one minute).
    assert next_poll_due(slot + timedelta(seconds=30), {slot}, 15, False) == slot + timedelta(minutes=16)
    # Slot :00 not polled yet, and it is 30 seconds in (before the :01 mark): wait for :01.
    assert next_poll_due(slot + timedelta(seconds=30), set(), 15, False) == slot + timedelta(minutes=1)
    # Slot not polled and already past the :01 mark: poll right away.
    assert next_poll_due(slot + timedelta(minutes=10), set(), 15, False) == slot + timedelta(minutes=10)
    # First poll of a run is always immediate.
    assert next_poll_due(slot + timedelta(seconds=5), set(), 15, True) == slot + timedelta(seconds=5)


def test_first_flush_is_the_next_47_minute_mark():
    start = datetime(2026, 11, 24, 8, 30, tzinfo=timezone.utc)
    assert first_flush_at(start, 47) == datetime(2026, 11, 24, 8, 47, tzinfo=timezone.utc)
    late = datetime(2026, 11, 24, 8, 50, tzinfo=timezone.utc)
    assert first_flush_at(late, 47) == datetime(2026, 11, 24, 9, 47, tzinfo=timezone.utc)


def test_cli_defaults_match_the_workflow_contract():
    args = collector_loop.parse_args([])
    assert (args.target, args.max_runtime_minutes, args.poll_interval_minutes, args.flush_minute) == ("dev", 330, 15, 47)


def test_cli_rejects_a_flush_minute_outside_the_hour():
    with pytest.raises(SystemExit):
        collector_loop.parse_args(["--flush-minute", "60"])


# -----------------------------------------------------------------------------
# (a) Two simulated hours: 8 polls, flushes at :47 and at the end
# -----------------------------------------------------------------------------
def test_two_hour_window_polls_eight_times_and_flushes_at_47_and_at_the_end(
        window_start, vbb_client, weather_client, tmp_db, pipelines_dir):
    clock = FakeClock(window_start)
    exit_code, loop = run_loop(clock, tmp_db, pipelines_dir, vbb_client, weather_client)

    assert exit_code == 0
    assert loop.polls_done == 8
    # Two scheduled flushes at :47 (one per hour), then one final flush at the stop time (:55).
    assert [(reason, moment.minute) for reason, moment, _ in loop.flush_log] == [
        ("scheduled", 47), ("scheduled", 47), ("final", 55)]
    assert all(succeeded for _, _, succeeded in loop.flush_log)

    stations = len(STATIONS)
    assert table_count(tmp_db, "vbb_departures") == 8 * stations * 2
    assert table_count(tmp_db, "vbb_poll_runs") == 8 * stations
    assert table_count(tmp_db, "weather_hourly") == WEATHER_HOURS
    assert duplicate_departure_keys(tmp_db) == 0


# -----------------------------------------------------------------------------
# (b) A stop signal or a crash still flushes what is in the bucket
# -----------------------------------------------------------------------------
def _sleep_that_fails_at(clock: FakeClock, moment: datetime, failure: BaseException) -> Callable[[float], None]:
    """Behaves like the real sleep, but raises `failure` once the fake time passes `moment`.

    This simulates a SIGTERM arriving while the job is waiting, or a sudden crash.
    """
    def sleep(seconds: float) -> None:
        clock.sleep(seconds)
        if clock.now() >= moment:
            raise failure
    return sleep


def test_sigterm_stop_still_flushes_the_buffer(window_start, vbb_client, weather_client, tmp_db, pipelines_dir):
    clock = FakeClock(window_start)
    stop_at = window_start + timedelta(minutes=10)
    exit_code, _ = run_loop(clock, tmp_db, pipelines_dir, vbb_client, weather_client,
                            sleep=_sleep_that_fails_at(clock, stop_at, ShutdownRequested("SIGTERM")))
    # The one poll that finished before the stop (at :00) must be in the warehouse.
    assert exit_code == 0
    assert table_count(tmp_db, "vbb_departures") == len(STATIONS) * 2
    assert table_count(tmp_db, "vbb_poll_runs") == len(STATIONS)


def test_crash_still_flushes_the_buffer_before_the_error_surfaces(
        window_start, vbb_client, weather_client, tmp_db, pipelines_dir):
    clock = FakeClock(window_start)
    stop_at = window_start + timedelta(minutes=10)
    with pytest.raises(RuntimeError, match="simulated crash"):
        run_loop(clock, tmp_db, pipelines_dir, vbb_client, weather_client,
                 sleep=_sleep_that_fails_at(clock, stop_at, RuntimeError("simulated crash")))
    assert table_count(tmp_db, "vbb_departures") == len(STATIONS) * 2


# -----------------------------------------------------------------------------
# (c) A failing flush keeps the buffer; the next flush loads everything exactly once
# -----------------------------------------------------------------------------
def test_failed_flush_keeps_buffer_and_next_flush_loads_everything_once(
        window_start, vbb_client, weather_client, tmp_db, pipelines_dir, monkeypatch):
    real_load = vbb_departures.load
    calls = {"count": 0}

    def flaky_load(*args: Any, **kwargs: Any) -> None:
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("simulated Snowflake hiccup")
        return real_load(*args, **kwargs)

    monkeypatch.setattr(vbb_departures, "load", flaky_load)

    clock = FakeClock(window_start)
    exit_code, loop = run_loop(clock, tmp_db, pipelines_dir, vbb_client, weather_client)

    assert exit_code == 0
    assert [succeeded for _, _, succeeded in loop.flush_log] == [False, True, True]
    stations = len(STATIONS)
    assert table_count(tmp_db, "vbb_departures") == 8 * stations * 2
    assert table_count(tmp_db, "vbb_poll_runs") == 8 * stations
    assert duplicate_departure_keys(tmp_db) == 0


def test_three_failed_flushes_in_a_row_give_up_with_exit_code_1(
        window_start, vbb_client, weather_client, tmp_db, pipelines_dir, monkeypatch):
    def always_failing_load(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("simulated Snowflake outage")

    monkeypatch.setattr(vbb_departures, "load", always_failing_load)

    clock = FakeClock(window_start)
    exit_code, loop = run_loop(clock, tmp_db, pipelines_dir, vbb_client, weather_client, max_runtime_minutes=240)

    assert exit_code == 1
    assert loop.gave_up is True
    # Three scheduled flushes failed (00:47, 01:47, 02:47), then one final attempt also failed.
    assert [succeeded for _, _, succeeded in loop.flush_log] == [False, False, False, False]
    assert loop.buffer_size() > 0


# -----------------------------------------------------------------------------
# (d) Two runs over the same slots: departures are not duplicated, logbook keeps both runs
# -----------------------------------------------------------------------------
def test_two_runs_over_the_same_slots_do_not_duplicate_departures(
        window_start, vbb_client, weather_client, tmp_db, pipelines_dir):
    clock_a = FakeClock(window_start)
    run_loop(clock_a, tmp_db, pipelines_dir, vbb_client, weather_client, run_id="run-A")
    clock_b = FakeClock(window_start)
    run_loop(clock_b, tmp_db, pipelines_dir, vbb_client, weather_client, run_id="run-B")

    stations = len(STATIONS)
    # Same departures seen by both runs: stored once.
    assert table_count(tmp_db, "vbb_departures") == 8 * stations * 2
    assert duplicate_departure_keys(tmp_db) == 0
    # Each run keeps its own logbook rows (labelled with its run_id).
    assert table_count(tmp_db, "vbb_poll_runs") == 2 * 8 * stations
    assert table_count(tmp_db, "weather_hourly") == WEATHER_HOURS


# -----------------------------------------------------------------------------
# Overlap check at the logbook level: an "ok" and an "error" for the same slot both survive
# -----------------------------------------------------------------------------
def test_overlapping_runs_logging_the_same_slot_keep_both_logbook_rows(
        window_start, tmp_db, pipelines_dir):
    polled_at = window_start + timedelta(minutes=1)
    no_sleep = lambda _seconds: None  # noqa: E731 - keeps the retry pauses out of the test

    healthy = make_mock_client(lambda request: json_response({"departures": []}))
    broken = make_mock_client(lambda request: httpx.Response(503))
    _, _, runs_ok = vbb_departures.collect_once(healthy, STATIONS[:1], polled_at, sleep=no_sleep, run_id="run-ok")
    _, _, runs_error = vbb_departures.collect_once(broken, STATIONS[:1], polled_at, sleep=no_sleep, run_id="run-error")

    pipeline = vbb_departures.build_pipeline("dev", "vbb_departures", tmp_db, pipelines_dir)
    vbb_departures.load(pipeline, [], [], runs_ok + runs_error)

    with duckdb.connect(str(tmp_db), read_only=True) as con:
        rows = con.execute("SELECT run_id, status FROM transit.vbb_poll_runs ORDER BY run_id").fetchall()
    assert rows == [("run-error", "error"), ("run-ok", "ok_empty")]


# -----------------------------------------------------------------------------
# Budget and buffer rules
# -----------------------------------------------------------------------------
def test_poll_slot_repeated_inside_one_buffer_is_kept_once(window_start, tmp_db, pipelines_dir):
    """Smoke runs with a 1-minute interval can poll one 15-minute slot several times; only one row must survive."""
    clock = FakeClock(window_start)
    vbb = make_mock_client(lambda request: json_response({"departures": []}))
    # A 404 is not retried, so the weather step fails instantly instead of sleeping through backoff.
    weather_client = make_mock_client(lambda request: httpx.Response(404), base_url="https://api.open-meteo.com")
    loop = CollectorLoop(target="dev", max_runtime_minutes=60, poll_interval_minutes=1, flush_minute=47,
                         now=clock.now, sleep=clock.sleep, vbb_client=vbb, weather_client=weather_client,
                         local_db_path=tmp_db, pipelines_dir=pipelines_dir, run_id="smoke")
    loop.poll_runs.extend([{"station_id": "s", "poll_slot_utc": window_start, "run_id": "smoke", "status": "ok"},
                           {"station_id": "s", "poll_slot_utc": window_start, "run_id": "smoke", "status": "error"}])
    assert loop.flush("test") is True
    assert table_count(tmp_db, "vbb_poll_runs") == 1
