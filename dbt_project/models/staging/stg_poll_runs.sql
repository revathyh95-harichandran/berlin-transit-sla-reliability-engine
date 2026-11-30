/*
    stg_poll_runs (Silver)

    Grain: one row per station per 15-minute poll slot (station_id, poll_slot_utc).

    The collector runs as overlapping shifts, so several runs can log the same station and slot.
    I keep ONE row per station and slot, preferring the best outcome, like keeping the best of
    several attempts at the same exam question: ok, then ok_empty, then skipped_budget (the shift ran
    out of time before reaching this station), then error. Ties go to the latest poll.

    This is the collector logbook, like a security guard patrol sheet: for every round
    it says whether the guard checked in (ok), found nothing to report (ok_empty), or
    could not complete the round (error). Only real polls exist; synthetic data has no logbook.
*/

select
    station_id,
    station_name,
    {{ as_utc_timestamp('poll_slot_utc') }} as poll_slot_utc,
    {{ to_berlin_time(as_utc_timestamp('poll_slot_utc')) }} as poll_slot_berlin,
    cast({{ to_berlin_time(as_utc_timestamp('poll_slot_utc')) }} as date) as poll_date_berlin,
    {{ as_utc_timestamp('polled_at_utc') }} as polled_at_utc,
    status,
    coalesce(run_id, 'legacy') as run_id,
    api_source,
    hit_result_cap,
    departures_received,
    departures_valid,
    departures_quarantined,
    duplicates_dropped,
    false as is_synthetic
from {{ source('transit', 'vbb_poll_runs') }}
qualify row_number() over (
    partition by station_id, poll_slot_utc
    order by
        case status
            when 'ok' then 1
            when 'ok_empty' then 2
            when 'skipped_budget' then 3
            else 4
        end,
        polled_at_utc desc
) = 1
