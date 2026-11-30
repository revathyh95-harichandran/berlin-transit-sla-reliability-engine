-- Collector coverage per Berlin day, used by orchestration/health.py.
--
-- Think of a bus timetable on a 15-minute line. Each 15-minute slot is one "departure of the
-- collector". A slot counts as collected when at least one station answered in that slot
-- (status ok or ok_empty). Because the shifts overlap, several polls can cover the same slot,
-- so we count DISTINCT slots. That way a slot that was polled twice still counts once.
--
-- The source is the cleaned collector logbook (stg_poll_runs), which already keeps one row per
-- station and slot. Real data only: synthetic practice data has no logbook.
--
-- Run it with dbt show, which reads the table and changes nothing:
--   dbt show --inline "$(cat ../orchestration/coverage_query.sql)" --output json --limit 500

select
    poll_date_berlin,
    count(distinct poll_slot_utc) as slots_collected
from {{ ref('stg_poll_runs') }}
where
    status in ('ok', 'ok_empty')
    and is_synthetic = false
group by poll_date_berlin
order by poll_date_berlin
