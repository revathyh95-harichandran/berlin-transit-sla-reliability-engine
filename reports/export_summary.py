"""Export summary numbers from the Gold layer into reports/summary_metrics.json.

What this script does (plain English):
  It is a librarian who reads the totals from the daily sales report, never the individual
  receipts. It logs in with the read-only reporting badge (BI_READER_ROLE), runs a fixed list
  of SELECT statements from reports/summary_queries.sql, does the arithmetic, and writes one
  small JSON file with the totals.

What it never does:
  * It never writes to Snowflake. Every statement is a SELECT, and a unit test checks that.
  * It never stores the password. The password is typed at a hidden prompt (getpass) and is
    kept only in memory while the script runs.
  * It never exports row-level data, hashes, stop names or stop IDs. Only counts and rates.
  * It never includes the practice (synthetic) dataset in the headline numbers.

How to run it (PowerShell, from the project folder):
  $env:SNOWFLAKE_ACCOUNT = "<your-account-identifier>"
  .venv\\Scripts\\python.exe reports\\export_summary.py
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import sys
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

# -----------------------------------------------------------------------------
# Fixed settings: where the data lives and who may read it
# -----------------------------------------------------------------------------
REPORTS_DIR = Path(__file__).resolve().parent
DEFAULT_QUERIES_PATH = REPORTS_DIR / "summary_queries.sql"
DEFAULT_OUTPUT_PATH = REPORTS_DIR / "summary_metrics.json"

# The read-only reporting login from infra/bi_reader_login.sql.
REPORTING_USER = "BI_READER_USER"
REPORTING_ROLE = "BI_READER_ROLE"
REPORTING_WAREHOUSE = "TRANSIT_WH"
REPORTING_DATABASE = "PROD"
REPORTING_SCHEMA = "MARTS"

# The whole collection window (the first and last Berlin day with data).
DATA_WINDOW_START = date(2026, 11, 24)
DATA_WINDOW_END = date(2026, 12, 8)

# The high-confidence core: three full days with 95 % or more slot coverage.
HIGH_CONFIDENCE_START = date(2026, 12, 3)
HIGH_CONFIDENCE_END = date(2026, 12, 5)

# ADR-002: a day whose slot coverage is below 30 % is "thin". Below 70 % it is "partial".
THIN_COVERAGE_BELOW_PERCENT = 30.0

# A departure is an SLA breach when it is more than 300 seconds (5 minutes) late.
SLA_BREACH_SECONDS = 300

# Line ranking rules: a line needs at least 200 rated departures to be ranked,
# so a line with 3 departures and 2 breaches cannot top the list by luck.
MIN_RATED_FOR_LINE_RANKING = 200
TOP_LINES_COUNT = 15

# Weather buckets in the order the report shows them.
WEATHER_ORDER = ["snow", "rain", "windy", "clear", "unknown"]

# Queries that look at the root causes (lines, hours, districts, weather, modes).
# They use the high-confidence window only.
HIGH_CONFIDENCE_QUERIES = {
    "hourly_profile",
    "line_totals",
    "mode_totals",
    "bezirk_totals",
    "weather_totals",
}

REQUIRED_QUERY_NAMES = {
    "daily_totals",
    "daily_coverage",
    "fact_row_count",
} | HIGH_CONFIDENCE_QUERIES

# Words that would change data. The read-only check looks for them in every query.
FORBIDDEN_SQL_WORDS = (
    "insert", "update", "delete", "merge", "create", "drop", "alter", "truncate",
    "grant", "revoke", "copy", "put", "remove", "call", "execute", "commit",
    "rollback", "replace",
)


class ExportError(Exception):
    """A clear, user-facing problem (for example a missing environment variable)."""


# -----------------------------------------------------------------------------
# Step 1: read the settings the user provides
# -----------------------------------------------------------------------------
def read_account_from_env() -> str:
    """Read the Snowflake account identifier from SNOWFLAKE_ACCOUNT.

    The account identifier is kept out of the code on purpose, so the public repository
    never shows the Snowflake host. Think of it as the postcode on an envelope: the
    script looks it up at runtime instead of printing it on the letter.
    """
    account = os.environ.get("SNOWFLAKE_ACCOUNT", "").strip()
    if not account:
        raise ExportError(
            "SNOWFLAKE_ACCOUNT is not set. Set it for this PowerShell window first, for example:\n"
            '  $env:SNOWFLAKE_ACCOUNT = "<your-account-identifier>"\n'
            "Then run the export again."
        )
    return account


# -----------------------------------------------------------------------------
# Step 2: load the SQL and check that it only reads
# -----------------------------------------------------------------------------
def load_queries(path: Path) -> dict[str, str]:
    """Split the SQL file into named queries.

    Each block starts with a line such as "-- name: daily_totals". Think of a recipe book
    where every recipe has a title: the script finds the title and copies the steps below it.
    """
    text = path.read_text(encoding="utf-8")
    queries: dict[str, str] = {}
    current_name: str | None = None
    lines: list[str] = []

    for line in text.splitlines():
        match = re.match(r"^--\s*name:\s*([a-z_]+)\s*$", line)
        if match:
            if current_name is not None:
                queries[current_name] = "\n".join(lines).strip()
            current_name = match.group(1)
            lines = []
        elif current_name is not None:
            lines.append(line)

    if current_name is not None:
        queries[current_name] = "\n".join(lines).strip()
    return queries


def strip_sql_comments(sql: str) -> str:
    """Remove every '-- comment' so that words inside comments are not checked."""
    return re.sub(r"--.*", "", sql)


def assert_read_only(queries: dict[str, str]) -> None:
    """Refuse to run anything that is not a plain SELECT.

    This is a second safety net on top of the database role. The role can only read, but
    the check also makes sure the script itself never sends a change by mistake.
    """
    missing = REQUIRED_QUERY_NAMES - set(queries)
    if missing:
        raise ExportError(f"Query file is missing these named queries: {sorted(missing)}")

    for name, sql in queries.items():
        active_sql = strip_sql_comments(sql).strip().lower()
        if not (active_sql.startswith("select") or active_sql.startswith("with")):
            raise ExportError(f"Query '{name}' does not start with SELECT. Refusing to run it.")
        for word in FORBIDDEN_SQL_WORDS:
            if re.search(rf"\b{word}\b", active_sql):
                raise ExportError(f"Query '{name}' contains the word '{word}'. Only SELECT is allowed.")


# -----------------------------------------------------------------------------
# Step 3: connect and run the queries
# -----------------------------------------------------------------------------
def open_connection(account: str, password: str) -> Any:
    """Open a Snowflake connection with the reporting role, warehouse and database."""
    # Imported here so that the pure calculations can be tested without a Snowflake login.
    import snowflake.connector

    return snowflake.connector.connect(
        account=account,
        user=REPORTING_USER,
        password=password,
        role=REPORTING_ROLE,
        warehouse=REPORTING_WAREHOUSE,
        database=REPORTING_DATABASE,
        schema=REPORTING_SCHEMA,
    )


def run_query(connection: Any, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    """Run one SELECT and return its rows as dictionaries (column name -> value)."""
    cursor = connection.cursor()
    try:
        cursor.execute(sql, params)
        columns = [column[0].lower() for column in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]
    finally:
        cursor.close()


def query_params(query_name: str) -> dict[str, Any]:
    """Pick the date window a query should use.

    Root-cause queries use the high-confidence window. Everything else uses the full window.
    """
    if query_name in HIGH_CONFIDENCE_QUERIES:
        return {"window_start": HIGH_CONFIDENCE_START, "window_end": HIGH_CONFIDENCE_END}
    return {"window_start": DATA_WINDOW_START, "window_end": DATA_WINDOW_END}


# -----------------------------------------------------------------------------
# Step 4: turn raw numbers into a clean, small summary (pure functions, easy to test)
# -----------------------------------------------------------------------------
def to_plain_number(value: Any) -> Any:
    """Convert Snowflake's Decimal and date values into plain Python and JSON-friendly values."""
    if value is None:
        return None
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def clean_row(row: dict[str, Any]) -> dict[str, Any]:
    """Apply to_plain_number to every value in one row."""
    return {key: to_plain_number(value) for key, value in row.items()}


def percentage(part: float | int | None, whole: float | int | None, digits: int = 2) -> float | None:
    """Return 100 x part / whole, rounded, or None when there is nothing to divide by.

    Example: 3 late trains out of 40 rated trains gives 7.5 (per cent).
    """
    if part is None or not whole:
        return None
    return round(100.0 * part / whole, digits)


def confidence_label(day: str, slot_coverage_pct: float | None) -> str:
    """Label one day as high, partial or thin.

    high    = inside the high-confidence core (3 to 5 Dec)
    thin    = slot coverage below 30 %
    partial = everything else (the collector answered only some of the 15-minute slots)
    """
    day_value = date.fromisoformat(day)
    if HIGH_CONFIDENCE_START <= day_value <= HIGH_CONFIDENCE_END:
        return "high"
    if slot_coverage_pct is not None and slot_coverage_pct < THIN_COVERAGE_BELOW_PERCENT:
        return "thin"
    return "partial"


def describe_weather_confidence(by_weather: list[dict[str, Any]]) -> str:
    """Describe how much the weather breakdown can be trusted, using the real shares.

    Plain English: if almost every departure happened on a dry, calm hour, there is nothing to
    compare against, so the weather finding is weak. The more departures fall in bad weather,
    the more useful the comparison becomes.

    Example: if 97.37 % of departures were in clear hours, the note says so in the text.
    """
    # Case 1: the weather table is empty, so there is nothing to describe.
    if not by_weather:
        return "low (no weather data in the window)"

    # Find the share of departures in clear hours (0 if no clear row exists).
    clear_row = next((row for row in by_weather if row.get("weather_condition") == "clear"), None)
    clear_share = float((clear_row or {}).get("share_of_scheduled_pct") or 0)

    # List the other weather conditions that actually had departures.
    other_rows = [
        row for row in by_weather
        if row.get("weather_condition") != "clear" and (row.get("scheduled_departures") or 0) > 0
    ]

    # Case 2: every departure was in a clear hour, or no other weather had any departures.
    if clear_share >= 100 or not other_rows:
        return (
            "low (every departure in the window fell in a clear hour, "
            "so no weather comparison is possible)"
        )

    # Case 3: clear hours dominate (90 % or more), so the comparison is still weak.
    if clear_share >= 90:
        return f"low ({clear_share:g} % of departures in the window fell in clear hours)"

    # Case 4: enough bad-weather departures to compare. List each one with its share.
    other_text = ", ".join(
        f"{row['weather_condition']} {float(row.get('share_of_scheduled_pct') or 0):g} %"
        for row in other_rows
    )
    return f"medium (clear hours were {clear_share:g} % of departures; other conditions: {other_text})"


def add_rates(counts: dict[str, Any]) -> dict[str, Any]:
    """Add the percentage columns to a block of counts.

    Breach rate = breaches / rated departures (the denominator excludes cancelled
    departures and departures without a live delay value).
    On-time share = (rated - breaches) / rated.
    """
    rated = counts.get("rated_departures")
    breaches = counts.get("breach_departures")
    scheduled = counts.get("scheduled_departures")
    result = dict(counts)
    # The delay total is only used to compute the average, so it is not kept in the output.
    delay_total = result.pop("delay_minutes_total", None)
    result["breach_rate_pct"] = percentage(breaches, rated)
    result["on_time_pct"] = percentage((rated or 0) - (breaches or 0), rated)
    result["cancelled_pct"] = percentage(counts.get("cancelled_departures"), scheduled)
    if "delay_minutes_total" in counts:
        result["avg_delay_minutes"] = round(delay_total / rated, 2) if delay_total is not None and rated else None
    return result


def sum_counts(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Add up the count columns of several rows (exact, because counts are additive)."""
    keys = [
        "scheduled_departures", "cancelled_departures", "no_realtime_departures",
        "rated_departures", "breach_departures",
    ]
    totals: dict[str, Any] = {key: sum(row.get(key) or 0 for row in rows) for key in keys}
    delay_values = [row.get("delay_minutes_total") for row in rows if row.get("delay_minutes_total") is not None]
    if delay_values:
        totals["delay_minutes_total"] = sum(delay_values)
    return totals


def build_daily(totals_rows: list[dict[str, Any]], coverage_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per Berlin date: departure outcomes next to the collector coverage for that day."""
    coverage_by_day = {row["date"]: row for row in coverage_rows}
    days: list[dict[str, Any]] = []

    for row in sorted(totals_rows, key=lambda item: item["date"]):
        day = row["date"]
        coverage = coverage_by_day.get(day, {})
        slot_coverage = coverage.get("slot_coverage_pct")
        entry = add_rates(
            {
                "date": day,
                "day_type": row.get("day_type"),
                "scheduled_departures": row.get("scheduled_departures"),
                "cancelled_departures": row.get("cancelled_departures"),
                "no_realtime_departures": row.get("no_realtime_departures"),
                "rated_departures": row.get("rated_departures"),
                "breach_departures": row.get("breach_departures"),
                "delay_minutes_total": row.get("delay_minutes_total"),
            }
        )
        entry["confidence"] = confidence_label(day, slot_coverage)
        entry["is_partial_day"] = bool(coverage.get("is_partial_day", False))
        entry["polls_expected"] = coverage.get("polls_expected")
        entry["polls_ok"] = coverage.get("polls_ok")
        entry["polls_ok_empty"] = coverage.get("polls_ok_empty")
        entry["polls_error"] = coverage.get("polls_error")
        entry["polls_hit_result_cap"] = coverage.get("polls_hit_result_cap")
        entry["polls_served_by_fallback"] = coverage.get("polls_served_by_fallback")
        entry["rows_quarantined"] = coverage.get("rows_quarantined")
        entry["coverage_pct"] = coverage.get("coverage_pct")
        entry["slots_expected"] = coverage.get("slots_expected")
        entry["slots_collected"] = coverage.get("slots_collected")
        entry["slot_coverage_pct"] = slot_coverage
        days.append(entry)
    return days


def build_metrics(results: dict[str, list[dict[str, Any]]], exported_at: datetime) -> dict[str, Any]:
    """Turn the query results into the final JSON structure. Pure function: no database access."""
    cleaned = {name: [clean_row(row) for row in rows] for name, rows in results.items()}

    daily = build_daily(cleaned["daily_totals"], cleaned["daily_coverage"])

    # High-confidence totals are added up from the daily rows of the core window.
    high_day_rows = [
        row for row in cleaned["daily_totals"]
        if HIGH_CONFIDENCE_START.isoformat() <= row["date"] <= HIGH_CONFIDENCE_END.isoformat()
    ]
    high_totals = add_rates(sum_counts(high_day_rows))
    high_totals["days_included"] = len(high_day_rows)
    high_totals["window_start"] = HIGH_CONFIDENCE_START.isoformat()
    high_totals["window_end"] = HIGH_CONFIDENCE_END.isoformat()

    days_by_type: dict[str, int] = {}
    for row in high_day_rows:
        days_by_type[row["day_type"]] = days_by_type.get(row["day_type"], 0) + 1

    # Hour of day: keep the peak flag, group by day type and hour.
    by_hour = []
    for row in sorted(cleaned["hourly_profile"], key=lambda item: (item["day_type"], item["hour_of_day"])):
        counts = {key: row.get(key) for key in (
            "scheduled_departures", "cancelled_departures", "no_realtime_departures",
            "rated_departures", "breach_departures")}
        entry = add_rates(counts)
        entry.update({
            "hour_of_day": row["hour_of_day"],
            "day_type": row["day_type"],
            "is_peak_hour": bool(row["is_peak_hour"]),
        })
        by_hour.append(entry)

    peak_groups: dict[tuple[str, bool], list[dict[str, Any]]] = {}
    for row in by_hour:
        peak_groups.setdefault((row["day_type"], row["is_peak_hour"]), []).append(row)
    peak_vs_off_peak = []
    for (day_type, is_peak), rows in sorted(peak_groups.items()):
        entry = add_rates(sum_counts(rows))
        entry.update({"day_type": day_type, "is_peak_hour": is_peak, "hours_in_group": len(rows)})
        peak_vs_off_peak.append(entry)

    # Lines: minimum sample, then rank by breach rate.
    ranked_lines = []
    for row in cleaned["line_totals"]:
        if (row.get("rated_departures") or 0) < MIN_RATED_FOR_LINE_RANKING:
            continue
        entry = add_rates(
            {
                "line_name": row["line_name"],
                "mode_label": row["mode_label"],
                "scheduled_departures": row.get("scheduled_departures"),
                "rated_departures": row.get("rated_departures"),
                "breach_departures": row.get("breach_departures"),
            }
        )
        ranked_lines.append(entry)
    ranked_lines.sort(key=lambda item: (-item["breach_rate_pct"], -item["rated_departures"],
                                        item["line_name"], item["mode_label"]))
    top_lines = []
    for position, entry in enumerate(ranked_lines[:TOP_LINES_COUNT], start=1):
        top_lines.append({"rank": position, **entry})

    by_mode = sorted(
        (
            add_rates(
                {
                    "mode_label": row["mode_label"],
                    "scheduled_departures": row.get("scheduled_departures"),
                    "cancelled_departures": row.get("cancelled_departures"),
                    "no_realtime_departures": row.get("no_realtime_departures"),
                    "rated_departures": row.get("rated_departures"),
                    "breach_departures": row.get("breach_departures"),
                }
            )
            for row in cleaned["mode_totals"]
        ),
        key=lambda item: item["mode_label"],
    )

    by_bezirk = sorted(
        (
            add_rates(
                {
                    "bezirk_name": row["bezirk_name"],
                    "scheduled_departures": row.get("scheduled_departures"),
                    "rated_departures": row.get("rated_departures"),
                    "breach_departures": row.get("breach_departures"),
                }
            )
            for row in cleaned["bezirk_totals"]
        ),
        key=lambda item: item["bezirk_name"],
    )

    weather_rows = {row["weather_condition"]: row for row in cleaned["weather_totals"]}
    by_weather = []
    total_scheduled_in_window = sum(row.get("scheduled_departures") or 0 for row in cleaned["weather_totals"])
    for condition in WEATHER_ORDER:
        if condition not in weather_rows:
            continue
        row = weather_rows[condition]
        entry = add_rates(
            {
                "weather_condition": condition,
                "scheduled_departures": row.get("scheduled_departures"),
                "rated_departures": row.get("rated_departures"),
                "breach_departures": row.get("breach_departures"),
            }
        )
        entry["share_of_scheduled_pct"] = percentage(row.get("scheduled_departures"), total_scheduled_in_window)
        entry["confidence"] = "low"
        by_weather.append(entry)

    fact_rows = cleaned["fact_row_count"][0]["fct_rows_real"] if cleaned["fact_row_count"] else None

    metadata = {
        "export_timestamp_utc": exported_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "PROD.MARTS (Gold layer) via the read-only reporting role",
        "is_synthetic_included": False,
        "data_window": {"start": DATA_WINDOW_START.isoformat(), "end": DATA_WINDOW_END.isoformat()},
        "high_confidence_window": {
            "start": HIGH_CONFIDENCE_START.isoformat(),
            "end": HIGH_CONFIDENCE_END.isoformat(),
            "label": "high",
        },
        "high_confidence_days_by_day_type": dict(sorted(days_by_type.items())),
        "confidence_rule": (
            "high = inside the high-confidence window; thin = slot coverage below "
            f"{THIN_COVERAGE_BELOW_PERCENT:g} %; partial = all other days"
        ),
        "sla_breach_threshold_seconds": SLA_BREACH_SECONDS,
        "breach_rate_definition": "breach departures / rated departures (not cancelled, has a live delay value)",
        "on_time_definition": "(rated departures - breach departures) / rated departures",
        "root_cause_window": "high-confidence window only (lines, hours, districts, modes, weather)",
        "line_ranking": {
            "min_rated_departures": MIN_RATED_FOR_LINE_RANKING,
            "top_n": TOP_LINES_COUNT,
            "order": "breach rate, then rated departures, then line name",
        },
        "peak_hour_definition": "data-driven: top 25 % of hours per day type (PERCENT_RANK >= 0.75) in dim_hour_profile",
        "weather_definition": "snow if snowfall > 0 cm; rain if precipitation >= 0.5 mm; windy if wind >= 30 km/h; else clear",
        "weather_confidence": describe_weather_confidence(by_weather),
        "slot_length_minutes": 15,
        "slots_per_finished_day": 96,
        "fct_departures_rows_real": fact_rows,
        "days_in_daily_table": len(daily),
    }

    return {
        "metadata": metadata,
        "high_confidence_totals": high_totals,
        "daily": daily,
        "by_hour": by_hour,
        "peak_vs_off_peak": peak_vs_off_peak,
        "top_lines": top_lines,
        "by_mode": by_mode,
        "by_bezirk": by_bezirk,
        "by_weather": by_weather,
    }


def write_json(metrics: dict[str, Any], output_path: Path) -> None:
    """Write the summary as pretty JSON, sorted keys, UTF-8, Unix line endings.

    Same input gives the same file, so running the export twice only changes the timestamp.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(metrics, indent=2, sort_keys=True, ensure_ascii=False)
    with open(output_path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text + "\n")


# -----------------------------------------------------------------------------
# Command line
# -----------------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Read the optional command-line settings."""
    parser = argparse.ArgumentParser(
        description="Export aggregate summary metrics from PROD.MARTS to a small JSON file (read-only)."
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help="Where to write the JSON (default: reports/summary_metrics.json)",
    )
    parser.add_argument(
        "--queries",
        type=Path,
        default=DEFAULT_QUERIES_PATH,
        help="SQL file with the named SELECT statements (default: reports/summary_queries.sql)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the export. Returns 0 on success, 2 on a settings problem, 1 on a database problem."""
    args = parse_args(argv)

    try:
        account = read_account_from_env()
        queries = load_queries(args.queries)
        assert_read_only(queries)
    except ExportError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2

    # The password is typed at a hidden prompt. It is not printed, saved or passed as an argument.
    password = getpass.getpass(f"Password for {REPORTING_USER} (typing is hidden): ")

    try:
        connection = open_connection(account, password)
    except Exception as error:  # noqa: BLE001 - any login problem is reported in one clear line
        print(f"Error: could not log in as {REPORTING_USER} with {REPORTING_ROLE} ({type(error).__name__}).",
              file=sys.stderr)
        print("Check the password, and that infra/bi_reader_login.sql has been run in Snowflake.", file=sys.stderr)
        return 1
    finally:
        del password

    try:
        results = {name: run_query(connection, sql, query_params(name)) for name, sql in queries.items()}
    except Exception as error:  # noqa: BLE001
        print(f"Error: a query failed ({type(error).__name__}). Nothing was written.", file=sys.stderr)
        return 1
    finally:
        connection.close()

    metrics = build_metrics(results, datetime.now(timezone.utc))
    write_json(metrics, args.output)
    print(f"Wrote {args.output} ({len(metrics['daily'])} daily rows, "
          f"{len(metrics['top_lines'])} ranked lines). Aggregates only.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
