"""Tests for the resilience changes: the VBB total poll budget and the weather retries.

Pauses are replaced by a fake clock or by a list that records them, so no test waits in real time.
"""

from __future__ import annotations

from datetime import date

import httpx
import pytest

from ingestion import vbb_departures, weather
from ingestion.stations import STATIONS
from ingestion.tests.conftest import FakeClock, json_response, make_mock_client


def _weather_client(handler) -> httpx.Client:
    return make_mock_client(handler, base_url="https://api.open-meteo.com")


# -----------------------------------------------------------------------------
# VBB: total poll budget
# -----------------------------------------------------------------------------
def test_stations_past_the_poll_budget_are_logged_as_skipped(polled_at):
    """With a 103-second budget and 0.5 s pauses, the first 15 stations fit and the last 9 are skipped.

    A station is started only if 96 s (the worst case for one station, primary plus
    fallback) is still left. Station k starts at 0.5 * k seconds, so
    103 - 0.5 * k >= 96 holds for k = 0..14.
    """
    clock = FakeClock(polled_at)
    requests_made = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        requests_made["count"] += 1
        return json_response({"departures": []})

    client = make_mock_client(handler)
    _, _, poll_runs = vbb_departures.collect_once(
        client, STATIONS, polled_at, sleep=clock.sleep, budget_seconds=103, clock=clock.seconds)

    statuses = [row["status"] for row in poll_runs]
    assert len(poll_runs) == len(STATIONS)
    assert statuses.count("ok_empty") == 15
    assert statuses.count("skipped_budget") == len(STATIONS) - 15
    assert requests_made["count"] == 15  # skipped stations are never called


# -----------------------------------------------------------------------------
# VBB: primary and fallback endpoints, result cap
# -----------------------------------------------------------------------------
def _two_endpoints(primary_handler, fallback_handler):
    """A primary and a fallback fake API, told apart by their host name."""
    primary = make_mock_client(primary_handler, base_url="https://primary.test")
    fallback = make_mock_client(fallback_handler, base_url="https://fallback.test")
    return primary, fallback


def _no_sleep(_seconds: float) -> None:
    """Skip the retry pauses in tests."""


def test_primary_503_falls_back_and_is_marked_fallback(polled_at):
    primary_calls: list[int] = []
    fallback_calls: list[int] = []

    def primary_handler(request: httpx.Request) -> httpx.Response:
        primary_calls.append(1)
        return httpx.Response(503)

    def fallback_handler(request: httpx.Request) -> httpx.Response:
        fallback_calls.append(1)
        return json_response({"departures": []})

    primary, fallback = _two_endpoints(primary_handler, fallback_handler)
    _, _, poll_runs = vbb_departures.collect_once(primary, STATIONS[:1], polled_at, sleep=_no_sleep,
                                                  fallback_client=fallback)
    row = poll_runs[0]
    assert row["status"] == "ok_empty"
    assert row["api_source"] == "fallback"
    assert len(primary_calls) == vbb_departures.MAX_ATTEMPTS
    assert len(fallback_calls) == 1


def test_healthy_primary_is_marked_primary_and_fallback_is_not_called(polled_at):
    fallback_calls: list[int] = []

    def fallback_handler(request: httpx.Request) -> httpx.Response:
        fallback_calls.append(1)
        return json_response({"departures": []})

    primary, fallback = _two_endpoints(lambda request: json_response({"departures": []}), fallback_handler)
    _, _, poll_runs = vbb_departures.collect_once(primary, STATIONS[:1], polled_at, sleep=_no_sleep,
                                                  fallback_client=fallback)
    assert poll_runs[0]["api_source"] == "primary"
    assert fallback_calls == []


def test_both_endpoints_failing_is_an_error_with_no_source(polled_at):
    primary, fallback = _two_endpoints(lambda request: httpx.Response(503), lambda request: httpx.Response(500))
    _, _, poll_runs = vbb_departures.collect_once(primary, STATIONS[:1], polled_at, sleep=_no_sleep,
                                                  fallback_client=fallback)
    row = poll_runs[0]
    assert row["status"] == "error"
    assert row["api_source"] is None
    assert "fallback" in row["error_message"]


def test_client_error_on_primary_does_not_fall_back(polled_at):
    fallback_calls: list[int] = []

    def fallback_handler(request: httpx.Request) -> httpx.Response:
        fallback_calls.append(1)
        return json_response({"departures": []})

    primary, fallback = _two_endpoints(lambda request: httpx.Response(404), fallback_handler)
    _, _, poll_runs = vbb_departures.collect_once(primary, STATIONS[:1], polled_at, sleep=_no_sleep,
                                                  fallback_client=fallback)
    assert poll_runs[0]["status"] == "error"
    assert fallback_calls == []


def test_departure_request_asks_for_500_results(polled_at):
    seen_params: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_params.append(request.url.params["results"])
        return json_response({"departures": []})

    vbb_departures.collect_once(make_mock_client(handler), STATIONS[:1], polled_at, sleep=_no_sleep)
    assert seen_params == ["500"]


def test_station_returning_exactly_the_cap_sets_hit_result_cap(make_raw_departure, polled_at):
    capped = [make_raw_departure(tripId=f"trip-{number}") for number in range(vbb_departures.RESULTS_LIMIT)]
    client = make_mock_client(lambda request: json_response({"departures": capped}))
    _, _, poll_runs = vbb_departures.collect_once(client, STATIONS[:1], polled_at, sleep=_no_sleep)
    assert poll_runs[0]["hit_result_cap"] is True


def test_station_below_the_cap_does_not_set_hit_result_cap(make_raw_departure, polled_at):
    few = [make_raw_departure(tripId=f"trip-{number}") for number in range(3)]
    client = make_mock_client(lambda request: json_response({"departures": few}))
    _, _, poll_runs = vbb_departures.collect_once(client, STATIONS[:1], polled_at, sleep=_no_sleep)
    assert poll_runs[0]["hit_result_cap"] is False


def test_primary_base_url_can_be_overridden_by_environment(monkeypatch):
    monkeypatch.delenv("TRANSIT_API_BASE_URL", raising=False)
    assert vbb_departures.primary_base_url() == "https://v6.bvg.transport.rest"
    monkeypatch.setenv("TRANSIT_API_BASE_URL", "https://example.test")
    assert vbb_departures.primary_base_url() == "https://example.test"


def test_skipped_budget_is_not_fatal_and_does_not_count_as_error(polled_at):
    clock = FakeClock(polled_at)
    client = make_mock_client(lambda request: json_response({"departures": []}))
    _, _, poll_runs = vbb_departures.collect_once(
        client, STATIONS, polled_at, sleep=clock.sleep, budget_seconds=40, clock=clock.seconds)
    assert all(row["status"] != "error" for row in poll_runs)
    assert all(row["error_message"] for row in poll_runs if row["status"] == "skipped_budget")


def test_every_logbook_row_carries_the_run_id(polled_at):
    client = make_mock_client(lambda request: json_response({"departures": []}))
    _, _, poll_runs = vbb_departures.collect_once(
        client, STATIONS[:2], polled_at, sleep=lambda _s: None, run_id="run-42")
    assert [row["run_id"] for row in poll_runs] == ["run-42", "run-42"]


def test_make_run_id_prefers_github_run_number(monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "9876")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    assert vbb_departures.make_run_id() == "9876-2"


def test_make_run_id_without_github_is_unique(monkeypatch):
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    assert vbb_departures.make_run_id() != vbb_departures.make_run_id()


# -----------------------------------------------------------------------------
# Weather: retries with backoff
# -----------------------------------------------------------------------------
def _empty_weather_payload() -> dict:
    return {"hourly": {"time": []}}


def test_weather_retries_a_503_and_then_succeeds():
    calls: list[int] = []
    pauses: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503) if len(calls) < 3 else json_response(_empty_weather_payload())

    payload = weather.fetch_weather(_weather_client(handler), date(2026, 11, 23), date(2026, 11, 24),
                                    sleep=pauses.append)
    assert payload == _empty_weather_payload()
    assert len(calls) == 3
    assert pauses == [1, 2]


def test_weather_retries_a_429_rate_limit():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(429) if len(calls) == 1 else json_response(_empty_weather_payload())

    weather.fetch_weather(_weather_client(handler), date(2026, 11, 23), date(2026, 11, 24), sleep=lambda _s: None)
    assert len(calls) == 2


def test_weather_retries_a_network_error():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("connection dropped")
        return json_response(_empty_weather_payload())

    weather.fetch_weather(_weather_client(handler), date(2026, 11, 23), date(2026, 11, 24), sleep=lambda _s: None)
    assert len(calls) == 2


def test_weather_gives_up_after_three_attempts_with_a_clear_message():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(500)

    with pytest.raises(RuntimeError, match="failed after 3 attempt"):
        weather.fetch_weather(_weather_client(handler), date(2026, 11, 23), date(2026, 11, 24),
                              sleep=lambda _s: None)
    assert len(calls) == 3


def test_weather_does_not_retry_a_client_error():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(400)

    with pytest.raises(RuntimeError, match="failed after 1 attempt"):
        weather.fetch_weather(_weather_client(handler), date(2026, 11, 23), date(2026, 11, 24),
                              sleep=lambda _s: None)
    assert len(calls) == 1
