"""Collect live departures from the public transit API for the 24 sampled stations.

How it works (one run = one "poll"):
  1. For each station, ask the primary API: "what leaves in the next 30 minutes?"
     If the primary is down (timeouts, 503, 5xx), ask the fallback API once.
  2. Check every departure against the data contract (ingestion/models.py).
     Good rows -> vbb_departures, broken rows -> quarantine_events.
  3. Write one logbook row per station into vbb_poll_runs
     (ok / ok_empty / error / skipped_budget), so missing or empty polls are visible.
     Each row also says which API answered (api_source) and whether the answer hit
     the result cap (hit_result_cap), so cut-off departures are visible.
  4. Load everything with a MERGE, so running the same poll twice never creates duplicate rows.

Why two endpoints: both sites run the same software and return the same JSON, but
the primary (BVG) answers faster and includes more operators. The VBB site is kept
as the fallback. The table and column names keep their old "vbb_" prefix so existing
queries and dbt models still work.

The window is 30 minutes while polls run every 15 minutes, so each departure is
usually seen twice. If a scheduled run starts up to 15 minutes late, nothing is missed.

Run it:
    python -m ingestion.vbb_departures --target dev
    python -m ingestion.vbb_departures --target prod
"""

from __future__ import annotations

import os
import sys
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import dlt
import httpx

from ingestion.common import (
    apply_local_retention,
    build_arg_parser,
    build_pipeline,
    to_poll_slot,
    today_in_berlin,
    utc_now,
)
from ingestion.models import validate_departures
from ingestion.stations import STATIONS, Station

# Fallback endpoint (name kept as VBB_BASE_URL for compatibility with older imports).
VBB_BASE_URL = "https://v6.vbb.transport.rest"
FALLBACK_BASE_URL = VBB_BASE_URL
# Primary endpoint. The TRANSIT_API_BASE_URL environment variable can override it.
DEFAULT_PRIMARY_BASE_URL = "https://v6.bvg.transport.rest"

DEPARTURE_WINDOW_MINUTES = 30
# Each request waits at most 15 seconds per phase (connect, read, ...).
REQUEST_TIMEOUT_SECONDS = 15
MAX_ATTEMPTS = 3
PAUSE_BETWEEN_STATIONS_SECONDS = 0.5  # Be polite to the free public API.
USER_AGENT = "berlin-transit-sla-collector/1.0"

# The API returns at most this many departures when asked for `results=500`.
# A station that returns exactly this many may have had more cut off.
RESULTS_LIMIT = 500

# Total time budget for ONE poll (all stations together), like a kitchen timer for the whole
# shopping round rather than for each shop. Stations not reached before the timer runs out
# are logged with status "skipped_budget" instead of blocking the job.
VBB_POLL_BUDGET_SECONDS = 6 * 60

# Worst case for ONE endpoint: 3 attempts x 15 s timeout, plus the 1 s and 2 s pauses.
PER_ENDPOINT_WORST_CASE_SECONDS = MAX_ATTEMPTS * REQUEST_TIMEOUT_SECONDS + sum(
    2**attempt for attempt in range(MAX_ATTEMPTS - 1)
)
# Worst case for ONE station: primary plus fallback. A station is only started when this
# much budget is still left, so a poll never runs past its budget because of one slow station.
WORST_CASE_SECONDS_PER_STATION = 2 * PER_ENDPOINT_WORST_CASE_SECONDS

# Status values written to vbb_poll_runs (one row per station per poll):
#   ok              an API answered and at least one departure was returned
#   ok_empty        an API answered with no departures (normal late at night)
#   error           neither API answered after all retries (network, 5xx, 429 or bad JSON)
#   skipped_budget  the poll budget ran out before this station was reached (not fatal)
# api_source (vbb_poll_runs column): "primary", "fallback", or NULL when no API answered.
# hit_result_cap (vbb_poll_runs column): true when the answer had exactly RESULTS_LIMIT departures.

# Ask the API only for the modes in scope (fewer bytes, fewer rows to filter).
PRODUCT_FILTER = {
    "suburban": "true",
    "subway": "true",
    "tram": "true",
    "bus": "true",
    "ferry": "false",
    "express": "false",
    "regional": "false",
}


class StationFetchError(RuntimeError):
    """A station could not be fetched from one endpoint.

    `transient` is True when trying again or trying another endpoint may help
    (timeouts, network drops, 429, 5xx). It is False for problems like a 404 or bad JSON.
    """

    def __init__(self, message: str, transient: bool) -> None:
        super().__init__(message)
        self.transient = transient


# -----------------------------------------------------------------------------
# Step 1: Fetch one station from one endpoint, with retries
# -----------------------------------------------------------------------------
def primary_base_url() -> str:
    """The primary API address: the TRANSIT_API_BASE_URL variable if set, else the BVG site."""
    override = os.environ.get("TRANSIT_API_BASE_URL", "").strip()
    return override or DEFAULT_PRIMARY_BASE_URL


def fetch_station_departures(client: httpx.Client, station_id: str,
                             sleep: Callable[[float], None] = time.sleep) -> list[dict[str, Any]]:
    """Ask the API for the next departures at one station.

    Retries up to 3 times on network errors, rate limits (HTTP 429) and server
    errors (HTTP 5xx), waiting 1 s, then 2 s between attempts. Like redialling
    a busy phone line, but not forever.
    """
    params = {
        "duration": DEPARTURE_WINDOW_MINUTES,
        "results": RESULTS_LIMIT,
        "remarks": "false",
        "language": "en",
        **PRODUCT_FILTER,
    }
    last_error: Exception | None = None
    transient = False

    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = client.get(f"/stops/{station_id}/departures", params=params)
            if response.status_code == 429 or response.status_code >= 500:
                raise httpx.HTTPStatusError(
                    f"HTTP {response.status_code}", request=response.request, response=response
                )
            response.raise_for_status()
            body = response.json()
            departures = body.get("departures") if isinstance(body, dict) else body
            if not isinstance(departures, list):
                raise ValueError("response has no 'departures' list")
            return departures
        except httpx.TransportError as error:
            last_error, transient = error, True
        except httpx.HTTPStatusError as error:
            last_error = error
            transient = error.response.status_code == 429 or error.response.status_code >= 500
            # A 4xx error other than 429 will not fix itself, so stop retrying.
            if not transient:
                break
        except ValueError as error:
            last_error, transient = error, False
        if attempt < MAX_ATTEMPTS:
            sleep(2 ** (attempt - 1))

    raise StationFetchError(f"station {station_id} failed after retries: {last_error}", transient)


def _fetch_with_fallback(primary: httpx.Client, fallback: httpx.Client | None, station_id: str,
                         sleep: Callable[[float], None], fallback_affordable: Callable[[], bool],
                         ) -> tuple[list[dict[str, Any]] | None, str | None, str | None]:
    """Try the primary endpoint, then the fallback once if the failure looks temporary.

    Returns (departures or None, "primary" / "fallback" / None, error text or None).
    The fallback is skipped when the poll budget cannot cover one more endpoint.
    """
    try:
        return fetch_station_departures(primary, station_id, sleep=sleep), "primary", None
    except StationFetchError as primary_error:
        if fallback is None or not primary_error.transient:
            return None, None, str(primary_error)[:500]
        if not fallback_affordable():
            return None, None, f"{primary_error} (fallback skipped: poll budget used up)"[:500]
        try:
            return fetch_station_departures(fallback, station_id, sleep=sleep), "fallback", None
        except StationFetchError as fallback_error:
            return None, None, f"primary: {primary_error}; fallback: {fallback_error}"[:500]


# -----------------------------------------------------------------------------
# Step 2: Poll all stations once
# -----------------------------------------------------------------------------
def make_run_id() -> str:
    """Name one collector run, so its logbook rows can be told apart from another run's.

    In GitHub Actions the run number and attempt are used (for example "123456-1").
    Anywhere else (laptop, tests) a random UUID is used: a long random code that is
    practically never repeated, like a ticket number at a deli counter.
    """
    run_number = os.environ.get("GITHUB_RUN_ID", "").strip()
    if run_number:
        attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1").strip() or "1"
        return f"{run_number}-{attempt}"
    return uuid.uuid4().hex


def make_vbb_client(base_url: str | None = None) -> httpx.Client:
    """Create an HTTP client for the primary API (or for `base_url` if given)."""
    return httpx.Client(base_url=base_url or primary_base_url(), timeout=REQUEST_TIMEOUT_SECONDS,
                        headers={"User-Agent": USER_AGENT})


def make_fallback_client() -> httpx.Client:
    """Create an HTTP client for the fallback API."""
    return make_vbb_client(FALLBACK_BASE_URL)


def collect_once(client: httpx.Client, stations: tuple[Station, ...], polled_at: datetime,
                 sleep: Callable[[float], None] = time.sleep,
                 budget_seconds: float | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 run_id: str | None = None,
                 fallback_client: httpx.Client | None = None,
                 ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Poll every station once and return (departures, quarantine rows, poll-run log rows).

    client is the primary API. fallback_client (optional) is asked once per station
    when the primary fails temporarily.

    budget_seconds is the total time this poll may use (None = no limit). Before each
    station we check the time left on the kitchen timer; if it is too short for one
    more station, that station is logged as "skipped_budget" and the poll carries on
    to the logbook entries for the rest.

    run_id labels every logbook row with the run that wrote it, so two overlapping
    runs that both poll the same slot keep their own logbook rows.
    """
    run_id = run_id or make_run_id()
    poll_slot = to_poll_slot(polled_at)
    all_departures: list[dict[str, Any]] = []
    all_quarantine: list[dict[str, Any]] = []
    poll_runs: list[dict[str, Any]] = []
    started = clock()

    def budget_left() -> float | None:
        """Seconds left on the poll timer, or None when there is no limit."""
        return None if budget_seconds is None else budget_seconds - (clock() - started)

    def fallback_affordable() -> bool:
        """True when there is time for one more endpoint attempt."""
        left = budget_left()
        return left is None or left >= PER_ENDPOINT_WORST_CASE_SECONDS

    for index, station in enumerate(stations):
        if index > 0:
            sleep(PAUSE_BETWEEN_STATIONS_SECONDS)

        log_row: dict[str, Any] = {
            "station_id": station.station_id,
            "station_name": station.name,
            "poll_slot_utc": poll_slot,
            "polled_at_utc": polled_at,
            "run_id": run_id,
            "status": "ok",
            "api_source": None,
            "hit_result_cap": False,
            "departures_received": 0,
            "departures_valid": 0,
            "departures_quarantined": 0,
            "duplicates_dropped": 0,
            "error_message": None,
        }

        # Budget check: is there still enough time for one full station (worst case)?
        left = budget_left()
        if left is not None and left < WORST_CASE_SECONDS_PER_STATION:
            log_row["status"] = "skipped_budget"
            log_row["error_message"] = "poll time budget used up before this station was reached"
            poll_runs.append(log_row)
            continue

        raw_departures, api_source, error_text = _fetch_with_fallback(
            client, fallback_client, station.station_id, sleep, fallback_affordable)
        if raw_departures is None:
            # Both endpoints failed: log it and carry on with the next station.
            log_row["status"] = "error"
            log_row["error_message"] = error_text
            poll_runs.append(log_row)
            continue

        valid, quarantined, duplicates = validate_departures(
            raw_departures, station.station_id, polled_at, poll_slot
        )
        all_departures.extend(valid)
        all_quarantine.extend(quarantined)

        log_row["api_source"] = api_source
        # Exactly the cap means the list may have been cut off: flag it so it is visible.
        log_row["hit_result_cap"] = len(raw_departures) >= RESULTS_LIMIT
        log_row["departures_received"] = len(raw_departures)
        log_row["departures_valid"] = len(valid)
        log_row["departures_quarantined"] = len(quarantined)
        log_row["duplicates_dropped"] = duplicates
        # At 03:00 many stations have nothing leaving: that is normal, not an error.
        if not raw_departures:
            log_row["status"] = "ok_empty"
        poll_runs.append(log_row)

    return all_departures, all_quarantine, poll_runs


# -----------------------------------------------------------------------------
# Step 3: Load into the warehouse
# -----------------------------------------------------------------------------
def load(pipeline: dlt.Pipeline, departures: list[dict[str, Any]], quarantine: list[dict[str, Any]],
         poll_runs: list[dict[str, Any]]) -> None:
    """Load the three tables with MERGE (update-or-insert) so re-runs never duplicate rows."""
    resources = [
        # run_id is part of the key: two overlapping runs logging the same slot keep both rows,
        # so an "error" from one run never overwrites an "ok" from another.
        dlt.resource(poll_runs, name="vbb_poll_runs", write_disposition="merge",
                     primary_key=["station_id", "poll_slot_utc", "run_id"]),
    ]
    if departures:
        resources.append(dlt.resource(departures, name="vbb_departures", write_disposition="merge",
                                      primary_key=["departure_key", "station_id", "poll_slot_utc"]))
    if quarantine:
        resources.append(dlt.resource(quarantine, name="quarantine_events", write_disposition="merge",
                                      primary_key="quarantine_id"))
    pipeline.run(resources)


def run(target: str, polled_at: datetime | None = None, client: httpx.Client | None = None,
        local_db_path: Path | None = None, pipelines_dir: Path | None = None,
        sleep: Callable[[float], None] = time.sleep, run_id: str | None = None,
        fallback_client: httpx.Client | None = None) -> dict[str, int]:
    """Run one full poll: fetch, validate, load. Returns a small summary.

    When no clients are passed in, the real primary and fallback endpoints are used.
    """
    polled_at = polled_at or utc_now()
    run_id = run_id or make_run_id()
    owned: list[httpx.Client] = []
    if client is None:
        client = make_vbb_client()
        owned.append(client)
        if fallback_client is None:
            fallback_client = make_fallback_client()
            owned.append(fallback_client)
    try:
        departures, quarantine, poll_runs = collect_once(
            client, STATIONS, polled_at, sleep=sleep, run_id=run_id, fallback_client=fallback_client)
    finally:
        for own in owned:
            own.close()

    pipeline = build_pipeline(target, "vbb_departures", local_db_path, pipelines_dir)
    load(pipeline, departures, quarantine, poll_runs)

    deleted = 0
    if target == "dev" and departures:
        deleted = apply_local_retention(pipeline, "vbb_departures", "poll_slot_utc")

    return {
        "stations": len(poll_runs),
        "stations_error": sum(1 for row in poll_runs if row["status"] == "error"),
        "stations_skipped": sum(1 for row in poll_runs if row["status"] == "skipped_budget"),
        "stations_empty": sum(1 for row in poll_runs if row["status"] == "ok_empty"),
        "stations_fallback": sum(1 for row in poll_runs if row["api_source"] == "fallback"),
        "stations_capped": sum(1 for row in poll_runs if row["hit_result_cap"]),
        "departures_loaded": len(departures),
        "quarantined": len(quarantine),
        "duplicates_dropped": sum(row["duplicates_dropped"] for row in poll_runs),
        "rows_deleted_by_retention": deleted,
    }


def main() -> int:
    parser = build_arg_parser("Poll VBB departures for the 24 sampled stations.")
    args = parser.parse_args()

    # VBB only shows live data, so a past date cannot be backfilled.
    # Use ingestion.synthetic_history for historical practice data instead.
    if args.run_date and args.run_date != today_in_berlin():
        print("VBB has no history API: --run-date can only be today. "
              "Use `python -m ingestion.synthetic_history` for past dates.")
        return 2

    summary = run(args.target)
    print(f"VBB poll finished: {summary}")

    # Fail the run only if every station failed (the API is probably down).
    return 1 if summary["stations_error"] == summary["stations"] else 0


if __name__ == "__main__":
    sys.exit(main())
