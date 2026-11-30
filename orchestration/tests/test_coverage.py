"""Tests for the collector coverage block in orchestration/health.py.

All rows are small and made up. Nothing here connects to Snowflake or DuckDB.
Think of these as a set of practice answer sheets: the expected result is written down, then the code is checked against it.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

from orchestration import health

# 2026-11-24 09:07 UTC is 10:07 in Berlin (winter time, UTC+1). Yesterday is therefore 2026-11-23.
FIXED_NOW = datetime(2026, 11, 24, 9, 7, tzinfo=timezone.utc)
YESTERDAY = "2026-11-23"
GOOD_STEPS = {"dlt_ingest": "not_checked", "dbt_run": "success", "dbt_test": "success"}


def _row(day: str, slots: int) -> dict:
    """One fake row shaped like the output of coverage_query.sql."""
    return {"poll_date_berlin": day, "slots_collected": slots}


def test_full_yesterday_is_green() -> None:
    section = health.build_coverage_section([_row(YESTERDAY, 96)], FIXED_NOW)

    assert section["status"] == "GREEN"
    assert section["last_completed_day"]["coverage_pct"] == 100.0


def test_sixty_of_ninety_six_slots_is_amber() -> None:
    # 60 / 96 = 62.5 %, which is below the 70 % amber line.
    section = health.build_coverage_section([_row(YESTERDAY, 60)], FIXED_NOW)

    assert section["last_completed_day"]["coverage_pct"] == 62.5
    assert section["status"] == "AMBER"


def test_twenty_five_slots_is_red() -> None:
    # 25 / 96 = 26.0 %, which is below the 30 % red line.
    section = health.build_coverage_section([_row(YESTERDAY, 25)], FIXED_NOW)

    assert section["status"] == "RED"


def test_missing_yesterday_counts_as_zero_and_is_red() -> None:
    # No row at all means the collector did not show up that day. That is 0 %, not "unknown".
    section = health.build_coverage_section([], FIXED_NOW)

    assert section["last_completed_day"]["slots_collected"] == 0
    assert section["status"] == "RED"


def test_today_is_measured_against_slots_elapsed_so_far() -> None:
    # 10:07 Berlin: slots 00:00 to 10:00 have started, that is 41 slots (40 full quarter-hours + the 10:00 slot).
    section = health.build_coverage_section([_row("2026-11-24", 41)], FIXED_NOW)

    assert section["today"]["slots_elapsed_so_far"] == 41
    assert section["today"]["coverage_pct_of_elapsed"] == 100.0
    assert section["today"]["is_partial_day"] is True


def test_today_does_not_drive_the_traffic_light() -> None:
    # Today is still filling up, so only the last completed day sets the colour.
    section = health.build_coverage_section([_row(YESTERDAY, 96), _row("2026-11-24", 3)], FIXED_NOW)

    assert section["status"] == "GREEN"


def test_last_seven_completed_days_run_oldest_first_and_end_yesterday() -> None:
    section = health.build_coverage_section([], FIXED_NOW)

    dates = [entry["date"] for entry in section["last_7_completed_days"]]
    assert len(dates) == 7
    assert dates[-1] == YESTERDAY
    assert dates[0] == (date(2026, 11, 23) - timedelta(days=6)).isoformat()


def test_slots_per_berlin_day_follow_the_clock_changes() -> None:
    assert health.slots_in_berlin_day(date(2026, 11, 23)) == 96
    # Spring forward (last Sunday of March 2026): a 23-hour day has 92 slots.
    assert health.slots_in_berlin_day(date(2026, 3, 29)) == 92
    # Autumn back (last Sunday of October 2026): a 25-hour day has 100 slots.
    assert health.slots_in_berlin_day(date(2026, 10, 25)) == 100


def test_poor_coverage_lifts_a_not_checked_ingestion_stage_to_red() -> None:
    # The transform workflow does not look at the collector (NOT_CHECKED), but a bad collector day must still show.
    coverage = health.build_coverage_section([_row(YESTERDAY, 20)], FIXED_NOW)

    report = health.build_health_report(None, GOOD_STEPS, "not_run", now_utc=FIXED_NOW, coverage=coverage)

    assert report["stages"]["upstream_ingestion"]["status"] == "RED"
    assert report["overall_status"] == "RED"


def test_good_coverage_never_improves_a_failed_ingestion() -> None:
    coverage = health.build_coverage_section([_row(YESTERDAY, 96)], FIXED_NOW)
    steps = {"dlt_ingest": "failed", "dbt_run": "success", "dbt_test": "success"}

    report = health.build_health_report(None, steps, "not_run", now_utc=FIXED_NOW, coverage=coverage)

    assert report["stages"]["upstream_ingestion"]["status"] == "RED"
    assert "Ingestion failed" in report["stages"]["upstream_ingestion"]["reason"]


def test_missing_coverage_leaves_the_status_alone() -> None:
    report = health.build_health_report(None, GOOD_STEPS, "not_run", now_utc=FIXED_NOW)

    assert report["coverage"]["status"] == "NOT_CHECKED"
    assert report["stages"]["upstream_ingestion"]["status"] == "NOT_CHECKED"
    assert report["overall_status"] == "GREEN"


def test_parser_finds_the_result_among_dbt_log_lines() -> None:
    text = "\n".join(
        [
            '{"info": {"msg": "Running with dbt=1.10"}}',
            "12:00:01 Some plain log line",
            json.dumps({"node": "mart", "show": [_row(YESTERDAY, 96)]}),
        ]
    )

    rows = health.parse_dbt_show_json(text)

    assert rows == [_row(YESTERDAY, 96)]


def test_parser_accepts_one_clean_json_document() -> None:
    text = json.dumps({"show": [_row(YESTERDAY, 50)]})

    assert health.parse_dbt_show_json(text) == [_row(YESTERDAY, 50)]


def test_parser_returns_none_when_no_result_is_present() -> None:
    assert health.parse_dbt_show_json("Database Error: table not found") is None


def test_main_writes_coverage_block_from_a_saved_query_result(tmp_path) -> None:
    yesterday_berlin = (datetime.now(timezone.utc).astimezone(health.BERLIN_TZ).date() - timedelta(days=1))
    coverage_file = tmp_path / "coverage_raw.json"
    coverage_file.write_text(
        json.dumps({"show": [_row(yesterday_berlin.isoformat(), 96)]}), encoding="utf-8"
    )
    output = tmp_path / "pipeline_health.json"

    exit_code = health.main(
        [
            "--run-results", str(tmp_path / "missing_run_results.json"),
            "--output", str(output),
            "--step", "dlt_ingest=not_checked",
            "--step", "dbt_run=success",
            "--step", "dbt_test=success",
            "--coverage-json", str(coverage_file),
        ]
    )

    assert exit_code == 0
    written = json.loads(output.read_text(encoding="utf-8"))
    assert written["coverage"]["status"] == "GREEN"
    assert written["coverage"]["last_completed_day"]["date"] == yesterday_berlin.isoformat()
    assert len(written["coverage"]["last_7_completed_days"]) == 7
