-- =============================================================================
-- Read-only queries for the executive summary export (reports/export_summary.py)
-- =============================================================================
-- How this file works:
--   Each block starts with a line "-- name: <query_name>". The Python script reads
--   the blocks one by one, runs them with the BI_READER_ROLE login, and turns the
--   results into reports/summary_metrics.json.
--
-- Why these queries are safe to run:
--   * Every statement is a SELECT. Nothing here creates, changes or deletes data.
--     A unit test checks this on every run of pytest.
--   * They read only the Gold layer (PROD.MARTS), the star schema built by dbt.
--     Gold tables hold counts, not individual passengers or stop-level records.
--   * They filter is_synthetic = false, so the practice dataset never mixes into the
--     headline numbers.
--
-- Bind placeholders such as %(window_start)s are filled in by the Python script
-- (the Snowflake connector swaps them for real dates at run time).
-- =============================================================================;

-- name: daily_totals
-- One row per Berlin date: how many departures there were and how each one ended up.
-- Every departure falls in exactly one bucket: cancelled, no realtime, or rated.
-- delay_minutes_total is a weighted sum (average delay x rated departures) so that
-- the Python side can compute the exact average delay for any group of days.
select
    m.date,
    m.day_type,
    sum(m.scheduled_departures) as scheduled_departures,
    sum(m.cancelled_departures) as cancelled_departures,
    sum(m.no_realtime_departures) as no_realtime_departures,
    sum(m.rated_departures) as rated_departures,
    sum(m.breach_departures) as breach_departures,
    sum(m.avg_delay_minutes * m.rated_departures) as delay_minutes_total
from prod.marts.mart_sla_breach_summary as m
where
    m.is_synthetic = false
    and m.date between %(window_start)s and %(window_end)s
group by
    m.date,
    m.day_type
order by
    m.date;

-- name: daily_coverage
-- Collector coverage per Berlin date, from the data quality mart.
-- A station poll is one question to the timetable API. Expected polls = 96 slots per
-- finished day x number of stations. slot_coverage_pct asks a simpler question: did at
-- least one station answer in each 15-minute slot?
select
    q.date,
    q.is_partial_day,
    q.polls_expected,
    q.polls_ok,
    q.polls_ok_empty,
    q.polls_error,
    q.polls_hit_result_cap,
    q.polls_served_by_fallback,
    q.rows_quarantined,
    q.coverage_pct,
    q.slots_expected,
    q.slots_collected,
    q.slot_coverage_pct
from prod.marts.mart_data_quality as q
where
    q.is_synthetic = false
    and q.date between %(window_start)s and %(window_end)s
order by
    q.date;

-- name: hourly_profile
-- Counts per hour of day, weekday or weekend, and whether the hour is a data-driven peak.
-- Runs on the high-confidence window only, so the hour pattern is not mixed with thin days.
select
    m.hour_of_day,
    m.day_type,
    m.is_peak_hour,
    sum(m.scheduled_departures) as scheduled_departures,
    sum(m.cancelled_departures) as cancelled_departures,
    sum(m.no_realtime_departures) as no_realtime_departures,
    sum(m.rated_departures) as rated_departures,
    sum(m.breach_departures) as breach_departures
from prod.marts.mart_sla_breach_summary as m
where
    m.is_synthetic = false
    and m.date between %(window_start)s and %(window_end)s
group by
    m.hour_of_day,
    m.day_type,
    m.is_peak_hour
order by
    m.day_type,
    m.hour_of_day;

-- name: line_totals
-- Counts per transit line and mode, high-confidence window only.
-- The Python side applies the minimum-sample rule and picks the top 15.
select
    m.line_name,
    m.mode_label,
    sum(m.scheduled_departures) as scheduled_departures,
    sum(m.rated_departures) as rated_departures,
    sum(m.breach_departures) as breach_departures
from prod.marts.mart_sla_breach_summary as m
where
    m.is_synthetic = false
    and m.date between %(window_start)s and %(window_end)s
group by
    m.line_name,
    m.mode_label;

-- name: mode_totals
-- Counts per mode (S-Bahn, U-Bahn, Tram, Bus), high-confidence window only.
select
    m.mode_label,
    sum(m.scheduled_departures) as scheduled_departures,
    sum(m.cancelled_departures) as cancelled_departures,
    sum(m.no_realtime_departures) as no_realtime_departures,
    sum(m.rated_departures) as rated_departures,
    sum(m.breach_departures) as breach_departures
from prod.marts.mart_sla_breach_summary as m
where
    m.is_synthetic = false
    and m.date between %(window_start)s and %(window_end)s
group by
    m.mode_label;

-- name: bezirk_totals
-- Counts per Berlin district (Bezirk) of the stop, high-confidence window only.
-- Stops outside every district outline are labelled Unknown.
select
    m.bezirk_name,
    sum(m.scheduled_departures) as scheduled_departures,
    sum(m.rated_departures) as rated_departures,
    sum(m.breach_departures) as breach_departures
from prod.marts.mart_sla_breach_summary as m
where
    m.is_synthetic = false
    and m.date between %(window_start)s and %(window_end)s
group by
    m.bezirk_name;

-- name: weather_totals
-- Counts per weather bucket of the hour, high-confidence window only.
-- The buckets are snow, rain, windy, clear and unknown (ADR-002 rules).
select
    m.weather_condition,
    sum(m.scheduled_departures) as scheduled_departures,
    sum(m.rated_departures) as rated_departures,
    sum(m.breach_departures) as breach_departures
from prod.marts.mart_sla_breach_summary as m
where
    m.is_synthetic = false
    and m.date between %(window_start)s and %(window_end)s
group by
    m.weather_condition;

-- name: fact_row_count
-- Number of rows in the departure fact table (real data only).
-- One row = one departure seen from one polled station, so this is larger than the
-- number of unique departures.
select count(*) as fct_rows_real
from prod.marts.fct_departures
where
    is_synthetic = false;
