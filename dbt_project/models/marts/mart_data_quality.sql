/*
    mart_data_quality (Gold mart)

    Grain: one row per Berlin date x data source (is_synthetic).

    This is the "data reliability" scoreboard behind the Before vs After story: did the collector
    show up on time, how many rows were good, and how many were rejected and why.
    Like a school attendance sheet: expected 96 check-ins per station per day, how many arrived?

    Real polls: expected = one poll per station per 15-minute slot, times the number of stations seen
    in the logbook. A finished day has 96 slots; TODAY (Berlin) only counts the slots that have already
    started, so a half-finished day is not judged against a full day.
    coverage_pct = (ok + ok_empty) / expected, so a skipped or late scheduled run shows up as a gap.
    slot_coverage_pct = slots where at least one station answered / slots expected. This is the
    definition used by the pipeline health check (orchestration/coverage_query.sql) and the runbook. An empty poll (ok_empty) is a normal quiet night, not an error.
    Synthetic data has no poll logbook, so its poll columns stay empty; it still reports
    quarantine counts and the number of departures that reached Silver.
    is_partial_day marks today (Berlin), whose coverage is still growing.
*/

with clock as (

    -- Slots that have already started today in Berlin: 00:00 is slot 1, 00:15 is slot 2, and so on.
    select
        cast({{ to_berlin_time(as_utc_timestamp('current_timestamp')) }} as date) as today_berlin,
        cast(
            floor(
                (
                    extract(hour from {{ to_berlin_time(as_utc_timestamp('current_timestamp')) }}) * 60
                    + extract(minute from {{ to_berlin_time(as_utc_timestamp('current_timestamp')) }})
                ) / 15.0
            ) as integer
        ) + 1 as slots_started_today

),

station_count as (

    select count(distinct station_id) as stations
    from {{ ref('stg_poll_runs') }}

),

poll_summary as (

    select
        poll_date_berlin as date_day,
        is_synthetic,
        count(*) as polls_logged,
        sum(case when status = 'ok' then 1 else 0 end) as polls_ok,
        sum(case when status = 'ok_empty' then 1 else 0 end) as polls_ok_empty,
        sum(case when status = 'error' then 1 else 0 end) as polls_error,
        sum(case when status = 'skipped_budget' then 1 else 0 end) as stations_skipped_budget,
        sum(case when api_source = 'fallback' then 1 else 0 end) as polls_served_by_fallback,
        sum(case when hit_result_cap then 1 else 0 end) as polls_hit_result_cap,
        count(distinct case when status in ('ok', 'ok_empty') then poll_slot_utc end) as slots_collected,
        sum(departures_received) as rows_received,
        sum(departures_valid) as rows_valid,
        sum(duplicates_dropped) as duplicates_dropped
    from {{ ref('stg_poll_runs') }}
    group by poll_date_berlin, is_synthetic

),

quarantine_summary as (

    select
        poll_date_berlin as date_day,
        is_synthetic,
        count(*) as rows_quarantined,
        sum(case when reason_category = 'missing_planned_time' then 1 else 0 end) as quarantined_missing_planned_time,
        sum(case when reason_category = 'implausible_delay' then 1 else 0 end) as quarantined_implausible_delay,
        sum(case when reason_category = 'out_of_scope_product' then 1 else 0 end) as quarantined_out_of_scope_product,
        sum(case when reason_category = 'bad_coordinates' then 1 else 0 end) as quarantined_bad_coordinates,
        sum(case when reason_category = 'not_an_object' then 1 else 0 end) as quarantined_not_an_object,
        sum(case when reason_category = 'weather_reading' then 1 else 0 end) as quarantined_weather_reading,
        sum(case when reason_category = 'other' then 1 else 0 end) as quarantined_other
    from {{ ref('stg_quarantine_events') }}
    group by poll_date_berlin, is_synthetic

),

silver_summary as (

    -- Departures that survived cleaning and de-duplication, by the Berlin day they were first polled.
    select
        polled_date_berlin as date_day,
        is_synthetic,
        count(*) as departures_in_silver
    from {{ ref('stg_departures') }}
    group by polled_date_berlin, is_synthetic

),

all_days as (

    select
        date_day,
        is_synthetic
    from poll_summary
    union
    select
        date_day,
        is_synthetic
    from quarantine_summary
    union
    select
        date_day,
        is_synthetic
    from silver_summary

),

days_with_slots as (

    -- Expected slots: 96 for a finished day, only the slots already started for today.
    select
        all_days.date_day,
        all_days.is_synthetic,
        clock.today_berlin,
        case
            when all_days.date_day >= clock.today_berlin then clock.slots_started_today
            else 96
        end as slots_expected
    from all_days
    cross join clock

)

select
    {{ surrogate_key(['all_days.date_day', 'all_days.is_synthetic']) }} as quality_key,
    all_days.date_day as date,
    all_days.is_synthetic,
    all_days.date_day >= all_days.today_berlin as is_partial_day,

    -- Polls: expected versus logged versus outcome (real data only)
    case when not all_days.is_synthetic then station_count.stations * all_days.slots_expected end as polls_expected,
    polls.polls_logged,
    polls.polls_ok,
    polls.polls_ok_empty,
    polls.polls_error,
    polls.stations_skipped_budget,
    polls.polls_served_by_fallback,
    polls.polls_hit_result_cap,
    case
        when not all_days.is_synthetic and station_count.stations > 0
            then round(
                100.0 * (coalesce(polls.polls_ok, 0) + coalesce(polls.polls_ok_empty, 0))
                / (station_count.stations * all_days.slots_expected), 1
            )
    end as coverage_pct,
    case when not all_days.is_synthetic then all_days.slots_expected end as slots_expected,
    polls.slots_collected,
    case
        when not all_days.is_synthetic
            then round(100.0 * coalesce(polls.slots_collected, 0) / all_days.slots_expected, 1)
    end as slot_coverage_pct,

    -- Rows: received, valid, rejected, de-duplicated
    polls.rows_received,
    polls.rows_valid,
    coalesce(quarantine.rows_quarantined, 0) as rows_quarantined,
    polls.duplicates_dropped,
    coalesce(silver.departures_in_silver, 0) as departures_in_silver,

    -- Rejected rows by simplified reason
    coalesce(quarantine.quarantined_missing_planned_time, 0) as quarantined_missing_planned_time,
    coalesce(quarantine.quarantined_implausible_delay, 0) as quarantined_implausible_delay,
    coalesce(quarantine.quarantined_out_of_scope_product, 0) as quarantined_out_of_scope_product,
    coalesce(quarantine.quarantined_bad_coordinates, 0) as quarantined_bad_coordinates,
    coalesce(quarantine.quarantined_not_an_object, 0) as quarantined_not_an_object,
    coalesce(quarantine.quarantined_weather_reading, 0) as quarantined_weather_reading,
    coalesce(quarantine.quarantined_other, 0) as quarantined_other

from days_with_slots as all_days
cross join station_count
left join poll_summary as polls
    on
        all_days.date_day = polls.date_day
        and all_days.is_synthetic = polls.is_synthetic
left join quarantine_summary as quarantine
    on
        all_days.date_day = quarantine.date_day
        and all_days.is_synthetic = quarantine.is_synthetic
left join silver_summary as silver
    on
        all_days.date_day = silver.date_day
        and all_days.is_synthetic = silver.is_synthetic
