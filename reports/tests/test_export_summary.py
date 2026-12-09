"""Tests for reports/export_summary.py: read-only SQL, settings handling and the metric arithmetic.

No test connects to Snowflake. The arithmetic is checked on small hand-made rows.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

import export_summary as export

QUERIES_PATH = Path(export.DEFAULT_QUERIES_PATH)
DML_DDL_WORDS = [
    "insert", "update", "delete", "merge", "create", "drop", "alter", "truncate", "grant", "revoke",
]


def strip_comments(sql: str) -> str:
    """Remove -- comments so the check only looks at the SQL that actually runs."""
    return re.sub(r"--[^\n]*", "", sql)


def test_query_file_contains_only_select_statements() -> None:
    """Every named query is a SELECT, and none of them contains a word that changes data."""
    queries = export.load_queries(QUERIES_PATH)
    assert queries, "the query file should contain named queries"
    for name, sql in queries.items():
        active = strip_comments(sql).strip().lower()
        assert active.startswith(("select", "with")), f"{name} does not start with SELECT"
        for word in DML_DDL_WORDS:
            assert not re.search(rf"\b{word}\b", active), f"{name} contains '{word}'"


def test_whole_query_file_has_no_dml_or_ddl_outside_comments() -> None:
    """A plain text scan of the whole file (outside comments) finds no DML or DDL keyword."""
    active = strip_comments(QUERIES_PATH.read_text(encoding="utf-8")).lower()
    for word in DML_DDL_WORDS:
        assert not re.search(rf"\b{word}\b", active), f"the query file contains '{word}'"


def test_query_file_has_every_required_query() -> None:
    """The export needs all of its named queries; a missing one must be caught before login."""
    queries = export.load_queries(QUERIES_PATH)
    assert export.REQUIRED_QUERY_NAMES <= set(queries)
    export.assert_read_only(queries)


def test_read_only_check_rejects_a_change_statement() -> None:
    """The safety net refuses a query that would change data, even if it is hidden after a select."""
    queries = export.load_queries(QUERIES_PATH)
    queries["daily_totals"] = "delete from prod.marts.mart_sla_breach_summary"
    with pytest.raises(export.ExportError):
        export.assert_read_only(queries)


def test_missing_account_variable_gives_clear_message(monkeypatch: pytest.MonkeyPatch,
                                                      capsys: pytest.CaptureFixture[str]) -> None:
    """Without SNOWFLAKE_ACCOUNT the script stops early with a readable message and asks for no password."""
    monkeypatch.delenv("SNOWFLAKE_ACCOUNT", raising=False)

    def fail_if_prompted(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("the password prompt must not appear when the account is missing")

    monkeypatch.setattr(export.getpass, "getpass", fail_if_prompted)
    exit_code = export.main([])
    captured = capsys.readouterr()
    assert exit_code == 2
    assert "SNOWFLAKE_ACCOUNT" in captured.err


def test_percentage_and_rates() -> None:
    """3 late out of 40 rated departures is 7.5 %; an empty denominator gives None, not a crash."""
    assert export.percentage(3, 40) == 7.5
    assert export.percentage(5, 0) is None
    row = export.add_rates({"scheduled_departures": 50, "cancelled_departures": 5, "no_realtime_departures": 5,
                            "rated_departures": 40, "breach_departures": 3, "delay_minutes_total": 80.0})
    assert row["breach_rate_pct"] == 7.5
    assert row["on_time_pct"] == 92.5
    assert row["cancelled_pct"] == 10.0
    assert row["avg_delay_minutes"] == 2.0
    assert "delay_minutes_total" not in row


def test_confidence_labels() -> None:
    """High inside the 3 to 5 Dec core, thin below 30 % coverage, partial otherwise."""
    assert export.confidence_label("2026-12-03", 96.0) == "high"
    assert export.confidence_label("2026-11-25", 3.0) == "thin"
    assert export.confidence_label("2026-12-01", 47.0) == "partial"
    assert export.confidence_label("2026-12-06", None) == "partial"


def _weather_row(condition: str, scheduled: int, share: float) -> dict:
    """A small made-up weather row with only the fields the wording function reads."""
    return {"weather_condition": condition, "scheduled_departures": scheduled, "share_of_scheduled_pct": share}


def test_weather_confidence_no_rows() -> None:
    """With no weather rows at all, the note says there is no weather data."""
    assert export.describe_weather_confidence([]) == "low (no weather data in the window)"


def test_weather_confidence_all_clear() -> None:
    """When clear hours are 100 % of departures, no weather comparison is possible."""
    rows = [_weather_row("clear", 1000, 100.0)]
    assert export.describe_weather_confidence(rows) == (
        "low (every departure in the window fell in a clear hour, so no weather comparison is possible)"
    )


def test_weather_confidence_clear_but_no_other_departures() -> None:
    """A zero-departure rain row does not count as bad weather, so the note still says all clear."""
    rows = [_weather_row("clear", 1000, 95.0), _weather_row("rain", 0, 0.0)]
    assert export.describe_weather_confidence(rows) == (
        "low (every departure in the window fell in a clear hour, so no weather comparison is possible)"
    )


def test_weather_confidence_clear_at_least_90_percent() -> None:
    """Clear hours at 97.37 % stay low confidence and the note quotes the real share."""
    rows = [_weather_row("clear", 40000, 97.37), _weather_row("rain", 900, 2.19)]
    assert export.describe_weather_confidence(rows) == (
        "low (97.37 % of departures in the window fell in clear hours)"
    )


def test_weather_confidence_mixed_weather_is_medium() -> None:
    """Below 90 % clear, the note is medium and lists each other condition with its share."""
    rows = [
        _weather_row("snow", 60, 0.15),
        _weather_row("rain", 900, 22.5),
        _weather_row("windy", 120, 3.0),
        _weather_row("clear", 2920, 74.35),
    ]
    assert export.describe_weather_confidence(rows) == (
        "medium (clear hours were 74.35 % of departures; other conditions: "
        "snow 0.15 %, rain 22.5 %, windy 3 %)"
    )


def test_clean_row_turns_decimals_and_dates_into_plain_values() -> None:
    """Snowflake returns Decimal and date objects; the JSON needs plain numbers and text."""
    cleaned = export.clean_row({"n": Decimal("12"), "share": Decimal("1.25"), "day": date(2026, 12, 3), "none": None})
    assert cleaned == {"n": 12, "share": 1.25, "day": "2026-12-03", "none": None}


def _rows_for_small_example() -> dict[str, list[dict]]:
    """Five made-up daily rows and a few lines, used to check the arithmetic by hand."""
    daily = [
        {"date": date(2026, 11, 25), "day_type": "weekday", "scheduled_departures": 100, "cancelled_departures": 0,
         "no_realtime_departures": 0, "rated_departures": 100, "breach_departures": 10,
         "delay_minutes_total": Decimal("200")},
        {"date": date(2026, 12, 3), "day_type": "weekday", "scheduled_departures": 400, "cancelled_departures": 20,
         "no_realtime_departures": 20, "rated_departures": 360, "breach_departures": 36,
         "delay_minutes_total": Decimal("720")},
        {"date": date(2026, 12, 4), "day_type": "weekday", "scheduled_departures": 400, "cancelled_departures": 0,
         "no_realtime_departures": 0, "rated_departures": 400, "breach_departures": 40,
         "delay_minutes_total": Decimal("800")},
        {"date": date(2026, 12, 5), "day_type": "weekend_or_holiday", "scheduled_departures": 200,
         "cancelled_departures": 0, "no_realtime_departures": 0, "rated_departures": 200,
         "breach_departures": 10, "delay_minutes_total": Decimal("300")},
    ]
    coverage = [
        {"date": date(2026, 11, 25), "is_partial_day": False, "slot_coverage_pct": Decimal("3.0"),
         "coverage_pct": Decimal("3.0"), "polls_expected": 100, "polls_ok": 3, "polls_ok_empty": 0,
         "polls_error": 0, "polls_hit_result_cap": 0, "polls_served_by_fallback": 0, "rows_quarantined": 0,
         "slots_expected": 96, "slots_collected": 3},
        {"date": date(2026, 12, 3), "is_partial_day": False, "slot_coverage_pct": Decimal("96.0"),
         "coverage_pct": Decimal("95.0"), "polls_expected": 100, "polls_ok": 95, "polls_ok_empty": 0,
         "polls_error": 0, "polls_hit_result_cap": 0, "polls_served_by_fallback": 0, "rows_quarantined": 0,
         "slots_expected": 96, "slots_collected": 92},
        {"date": date(2026, 12, 4), "is_partial_day": False, "slot_coverage_pct": Decimal("98.0"),
         "coverage_pct": Decimal("98.0"), "polls_expected": 100, "polls_ok": 98, "polls_ok_empty": 0,
         "polls_error": 0, "polls_hit_result_cap": 0, "polls_served_by_fallback": 0, "rows_quarantined": 0,
         "slots_expected": 96, "slots_collected": 94},
        {"date": date(2026, 12, 5), "is_partial_day": False, "slot_coverage_pct": Decimal("95.0"),
         "coverage_pct": Decimal("95.0"), "polls_expected": 100, "polls_ok": 95, "polls_ok_empty": 0,
         "polls_error": 0, "polls_hit_result_cap": 0, "polls_served_by_fallback": 0, "rows_quarantined": 0,
         "slots_expected": 96, "slots_collected": 91},
    ]
    lines = [
        {"line_name": "S1", "mode_label": "S-Bahn", "scheduled_departures": 900, "rated_departures": 800,
         "breach_departures": 80},
        {"line_name": "M5", "mode_label": "Tram", "scheduled_departures": 500, "rated_departures": 150,
         "breach_departures": 60},
        {"line_name": "U2", "mode_label": "U-Bahn", "scheduled_departures": 300, "rated_departures": 250,
         "breach_departures": 25},
    ]
    hourly = [
        {"hour_of_day": 8, "day_type": "weekday", "is_peak_hour": True, "scheduled_departures": 300,
         "cancelled_departures": 0, "no_realtime_departures": 0, "rated_departures": 300, "breach_departures": 30},
        {"hour_of_day": 13, "day_type": "weekday", "is_peak_hour": False, "scheduled_departures": 100,
         "cancelled_departures": 0, "no_realtime_departures": 0, "rated_departures": 100, "breach_departures": 5},
    ]
    return {
        "daily_totals": daily,
        "daily_coverage": coverage,
        "hourly_profile": hourly,
        "line_totals": lines,
        "mode_totals": [{"mode_label": "S-Bahn", "scheduled_departures": 900, "cancelled_departures": 0,
                         "no_realtime_departures": 0, "rated_departures": 900, "breach_departures": 80}],
        "bezirk_totals": [{"bezirk_name": "Mitte", "scheduled_departures": 500, "rated_departures": 500,
                           "breach_departures": 50}],
        "weather_totals": [{"weather_condition": "clear", "scheduled_departures": 900, "rated_departures": 900,
                            "breach_departures": 90}],
        "fact_row_count": [{"fct_rows_real": 12345}],
    }


def test_build_metrics_arithmetic_and_rules() -> None:
    """Totals, confidence labels, the line sample rule and the weighted average delay work on a small example."""
    metrics = export.build_metrics(_rows_for_small_example(), datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc))

    high = metrics["high_confidence_totals"]
    # High-confidence core = 3, 4 and 5 Dec only.
    assert high["days_included"] == 3
    assert high["scheduled_departures"] == 1000
    assert high["rated_departures"] == 960
    assert high["breach_departures"] == 86
    assert high["breach_rate_pct"] == round(100 * 86 / 960, 2)
    assert high["on_time_pct"] == round(100 * 874 / 960, 2)
    # Weighted average delay over the core days: total delay minutes / rated departures (720 + 800 + 300) / 960.
    assert high["avg_delay_minutes"] == round((720 + 800 + 300) / 960, 2)

    labels = {row["date"]: row["confidence"] for row in metrics["daily"]}
    assert labels == {"2026-11-25": "thin", "2026-12-03": "high", "2026-12-04": "high", "2026-12-05": "high"}

    ranked = [row["line_name"] for row in metrics["top_lines"]]
    # M5 has only 150 rated departures, below the 200 minimum, so it must not be ranked.
    assert "M5" not in ranked
    assert ranked[0] == "S1"

    assert metrics["metadata"]["fct_departures_rows_real"] == 12345
    assert metrics["metadata"]["is_synthetic_included"] is False
    assert metrics["metadata"]["high_confidence_days_by_day_type"] == {"weekday": 2, "weekend_or_holiday": 1}
    peak_flags = {(row["day_type"], row["is_peak_hour"]) for row in metrics["peak_vs_off_peak"]}
    assert peak_flags == {("weekday", True), ("weekday", False)}


def test_write_json_is_sorted_utf8_and_idempotent(tmp_path: Path) -> None:
    """Writing the same summary twice gives byte-identical files, with sorted keys and German umlauts kept."""
    metrics = export.build_metrics(_rows_for_small_example(), datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc))
    metrics["by_bezirk"].append({"bezirk_name": "Schöneberg", "rated_departures": 1, "breach_departures": 0,
                                 "scheduled_departures": 1, "breach_rate_pct": 0.0, "on_time_pct": 100.0,
                                 "cancelled_pct": 0.0})
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    export.write_json(metrics, first)
    export.write_json(metrics, second)
    assert first.read_bytes() == second.read_bytes()
    text = first.read_text(encoding="utf-8")
    assert "Schöneberg" in text
    assert text.endswith("\n")
    loaded = json.loads(text)
    assert list(loaded.keys()) == sorted(loaded.keys())
