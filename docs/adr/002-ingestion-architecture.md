# ADR-002: 24/7 transit collection with GitHub Actions into Snowflake, rush hour defined from data

- **Status:** Accepted
- **Date:** 2026-11-24
- **Author:** Revathy Harichandran

## 1. Context: what problem am I solving?

Berlin transit operations lose commuter trust when weather and rush hours cause cascading delays across S-Bahn,
U-Bahn, Tram and Bus. Today nobody can answer three simple questions: **where** (which Bezirk and line),
**when** (which hours), and **why** (weather or everyday operations).

The data exists but is scattered:

| Source | What it gives | Limitation |
|--------|---------------|------------|
| VBB REST API (`v6.vbb.transport.rest`) | Live departures with planned time, predicted time, delay, line, mode, cancellations | Only the next minutes; **no history** |
| Open-Meteo | Hourly rain, snowfall, wind, temperature for Berlin | Hourly, city-wide |
| Berlin Geoportal WFS (`alkis_bezirke`) | Official boundaries of the 12 Bezirke | Static |

Because VBB has no history, I must **collect it myself** on a schedule.

## 2. Everyday analogy

It is like counting traffic for a city study. I can't rewind last month, so I put a volunteer with a clipboard at
24 street corners and ask them to write down every bus every 15 minutes, day and night. Afterwards I look at the
clipboards to see when the queues are longest, instead of guessing "it's probably 8 am".

## 3. Options I considered

| Option | How it works | Pros | Cons |
|--------|--------------|------|------|
| A. Scheduled task on my laptop → local DuckDB | Windows Task Scheduler runs the collector every 15 min | No cloud setup | Laptop must stay on and awake; gaps whenever it sleeps |
| B. Rush-hour-only polling in the cloud | Poll only at assumed peak times | Fewer runs | Assumes the answer; no off-peak baseline to compare against |
| **C. GitHub Actions every 15 min, 24/7 → Snowflake RAW** | A scheduled workflow polls VBB and loads straight into Snowflake | Runs while my laptop sleeps; full-day baseline; free compute on a public repo | Needs Snowflake from day one; GitHub may start scheduled runs late or skip some |
| D. Apache Airflow on a server | Airflow schedules the collector | Production-grade orchestration | Needs an always-on server, which is overkill for one small collector |

## 4. Decision

I chose **Option C** for collection and keep **Airflow (D)** as the production design for the full pipeline.
The Airflow DAG is written and validated in CI. GitHub Actions is the lightweight collector: the right tool for
the size of the job.

- **Schedule:** one cron, `*/15 * * * *` (every 15 minutes, every day, UTC).
- **Stations:** 24 stations, 2 per Bezirk, covering S-Bahn, U-Bahn, Tram and Bus.
- **Each poll** asks for departures in the next 15 minutes, so consecutive polls cover the timeline without gaps.
- **Login:** a Snowflake service user `SVC_INGEST` with key-pair authentication (no password, no MFA prompt).
  The private key and account identifier live only in GitHub Secrets.
- **Local development** and CI use DuckDB; Snowflake is the production target.

## 5. Definitions

| Term | Definition |
|------|-----------|
| **Departure event** | One planned departure of one trip from one stop (`tripId` + stop + planned time). |
| **Latest prediction wins** | A departure is seen in several polls; I keep the reading from the **latest** poll before departure, because it is closest to what really happened. |
| **SLA breach** | Departure delay **> 300 seconds (more than 5 minutes)**. |
| **Cancelled** | VBB marks the departure `cancelled = true`. Counted separately, not as a breach. |
| **No realtime** | `delay` is empty (no live data). Counted, but excluded from the breach rate. |
| **Breach rate** | Breaches ÷ departures that have realtime data and are not cancelled. |
| **Weather condition** (per hour, first match wins) | Snow = snowfall > 0 cm · Rain = precipitation ≥ 0.5 mm · Windy = wind speed ≥ 30 km/h · Clear = everything else. |
| **Peak (rush) hour** | Computed from data, separately for **weekdays** and **weekends**: an hour of the day is a peak hour when its average number of scheduled departures is in the **top 25 %** of hours for that day type. |
| **Day type** | `is_weekend` (Saturday/Sunday) and `is_public_holiday` (Berlin public holidays from a fixed reference list). |
| **Empty poll** | A poll that succeeds but returns 0 departures (normal at night). Logged as `ok_empty`, not as an error. |
| **Coverage** | Successful polls ÷ expected polls (96 per station per day). It shows late or skipped scheduled runs. |
| **Synthetic data** | A generated 14-day practice dataset, flagged `is_synthetic = true` and always reported separately from real data. |

## 6. Trade-offs

- **Gain:** a continuous, unbiased record where rush hour is measured rather than assumed, collected without my
  laptop.
- **Give up:**
  - **A sample, not a census:** 24 stations, not every stop.
  - **Predictions, not certified actual times.**
  - **Short history:** the sprint ends Thursday, so the first real weekend data arrives on 28–29 November.
    Until then, weekend comparisons use the labelled synthetic set.

## 7. Cost & GDPR impact

- **Cost:**
  - 96 runs a day wake the XSMALL warehouse for about a minute each, roughly **1.5–2 credits per day** of trial credit.
  - A daily resource monitor (`TRANSIT_DAILY_CAP`) suspends the warehouse if usage goes above the daily budget.
  - GitHub Actions is free for public repositories. Out-of-pocket cost: **€0**.
- **GDPR / DSGVO:**
  - The data has **no personal data**: timetables, delays and weather, with no passengers or staff.
  - Trip and vehicle IDs are still SHA-256 hashed with a salt in Silver. A masking policy for them is defined, but not yet attached to a column.
  - All storage stays in the EU: Snowflake AWS eu-central-1 (Frankfurt), and DuckDB locally.

## 8. Consequences & follow-ups

- **`raw.poll_runs`:** every poll writes one row per station (`polled_at_utc`, status, number of departures),
  so gaps are visible.
- **Default branch:** GitHub only runs scheduled workflows from the default branch, so the workflow is enabled
  after merging to `main`.
- **Monday 30 November:** re-run the weekend comparison on real weekend data.
- **After the trial:** if collection continues past the Snowflake trial, revisit the 15-minute frequency, or
  batch several polls per warehouse wake-up.

## 9. Update (2026-11-30): overlapping collector shifts and a healthier API endpoint

After the first week in production I found three problems:

- **Dropped schedules.** GitHub started only 2–4 of the 96 planned 15-minute runs per day. Free scheduled
  workflows are best effort, and busy minutes such as `:00` are often skipped.
- **An overloaded endpoint.** `v6.vbb.transport.rest` answered half of my test requests with HTTP 503 after
  30 seconds. The sister endpoint `v6.bvg.transport.rest` (same open-source project, same JSON shape, same stop
  IDs, S-Bahn included) answered in about 0.2 seconds.
- **A hidden result cap.** Both endpoints return at most 50 departures unless `results` is set. At
  Alexanderplatz the next 30 minutes hold about 110 departures, so busy stations were truncated before this
  date. Real data collected before 2026-11-30 under-counts departures at the busiest stations.

What I changed:

- **Overlapping shifts.** A new run starts every 2 hours at minute `:07` and keeps polling every 15 minutes for
  about 5.5 hours. Two to three runs overlap, like shift workers whose shifts overlap, so a dropped start or a
  crashed run is covered by the others. Duplicate polls are harmless because the MERGE key keeps one row.
- **Hourly saves.** Each run buffers its polls and loads them once per hour at minute `:47`, so overlapping runs
  share one warehouse wake-up (about 24 instead of 96 per day). A crash or cancellation still saves the buffer.
- **Primary and fallback endpoint.** BVG is the primary endpoint and VBB is the fallback. Requests ask for
  `results=500`, each request times out after 15 seconds, and one poll has a 6-minute budget.
- **Logbook additions.** `vbb_poll_runs` gained `run_id` (part of the key, so overlapping runs keep their own
  rows), `api_source` (`primary`/`fallback`) and `hit_result_cap`. There is also a new status, `skipped_budget`,
  for a station that was not reached within the poll budget.
- **Coverage metric.** Coverage is the share of planned 15-minute slots with at least one successful poll,
  per Berlin day. Below 70 % the health status turns AMBER, and below 30 % it turns RED.
- **End of collection.** Collection stops on 2026-12-07, when I disable both workflows. The Snowflake trial has
  no payment method attached, so it cannot incur charges.

## 10. Update (2026-12-09): masking policy is attached

The GDPR note in section 7 described the masking policy as defined but not yet attached. That was true when the
decision was written, and the original wording stays above. As of 2026-12-09 the policy is attached to
`PROD.MARTS.FCT_DEPARTURES.trip_id_hash` and `vehicle_trip_number_hash`. Queried as `BI_READER_ROLE`, both columns
return `***MASKED***`, and `TRANSFORM_ROLE` sees the real hashes. A dbt post-hook re-attaches the policy on every
Snowflake build. The policy checks the roles active in the session, so a session that also holds an admin role as a
secondary role would still see the values; the Power BI login holds only `BI_READER_ROLE`.
