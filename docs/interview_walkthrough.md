# Interview walkthrough: Berlin Transit SLA Reliability Engine

This page is my own script for explaining the project in an interview. It is written in plain English. Every
technical term has an everyday example next to it. The three problems below are the ones I solved myself, and
the numbers come from the project's own logs, commits and documents.

## 1. The 2-minute pitch

"Berlin's trains, trams and buses publish live departure times, but no public history. Once a departure has
passed, it is gone. So I built a pipeline that records every departure at 24 stations every 15 minutes, adds the
weather for each hour, and loads it into Snowflake in Frankfurt. dbt turns the raw records into a clean
star schema, with tests that stop the pipeline before a bad number reaches the report. The Power BI report
shows where, when and why departures run more than five minutes late. I collected data from 24 November to
8 December 2026. The most reliable core is 3 to 5 December, with collector coverage of 95 to 98 %, and on those
days 4.4 % of rated departures were more than five minutes late. The result I am most careful about is the
weather finding: every departure in the window fell in a clear hour, so I cannot compare rain or snow at all,
and I label it low confidence instead of over-selling it. The collection ran on free tiers and a Snowflake trial, all data stays in the EU,
and no personal data is stored."

Everyday version for a non-technical listener: "It is like counting buses at 24 bus stops every quarter hour,
day and night, and then checking which lines are most often late."

## 2. Problem 1: the collector kept missing its own schedule

**Situation.** The collector ran on GitHub Actions with one short job every 15 minutes. That should have given
96 polls per station per day. In practice GitHub started only 2 to 4 of the 96 scheduled runs per day, because
free scheduled workflows are best effort. Overnight from 30 November to 1 December about 13 hours of shifts were
dropped. The public API also answered slowly under load (half of my test requests returned HTTP 503 after 30
seconds). And before 30 November the API returned at most 50 departures per request, so the busiest stations
(Alexanderplatz, for example, has about 110 departures in the next 30 minutes) were cut off.

**Task.** Make the collection reliable enough that the rush-hour numbers can be trusted, and measure how
complete each day is, so that a gap is visible instead of silent.

**Action.**
- I replaced the one-job-per-slot design with overlapping shifts. A new run starts every two hours
  (cron `7 */2 * * *`) and keeps polling for about 5.5 hours. Two or three shifts overlap, so one dropped start is
  covered by the next. Duplicate polls are harmless because the load uses a MERGE on a fixed key.
- I changed the save pattern to one batch per hour at minute 47, so overlapping shifts share one warehouse wake-up.
- I made BVG the primary endpoint and VBB the fallback. The two services share the same data format and stop IDs.
  Requests ask for `results=500`, each request times out after 15 seconds, and each poll has a six-minute budget.
- I extended the logbook with a run ID, the source that answered (`api_source`), a flag for "the answer hit the
  result cap" (`hit_result_cap`) and a status for "skipped because the budget ran out" (`skipped_budget`).
- I added a slot coverage metric: a 15-minute slot counts as collected when at least one station answered. The
  health check turns AMBER below 70 % and RED below 30 %.
- For the gaps, I ran a laptop fallback collector from 1 December with the same code, and wrote a runbook for it.

**Result.** Coverage went from 1 to 4 % in the first week to 47 % on 1 December, 74 % on 2 December, and 96, 98
and 95 % on 3, 4 and 5 December. Coverage on the other days shows the gaps honestly: 68 % on 6 December, 65 % on
7 December. The report labels every day with its coverage, so a gap cannot pass as a full day.

**Everyday analogy.** A fire station does not rely on one person starting a shift on time. Shifts overlap, so
if one person is late or sick, the next one is already on duty. And the station keeps a daily log of who was on
duty, so a missing shift shows up in the log instead of going unnoticed.

The export counts two things: 15-minute slots with at least one answer, and individual station polls. Slot
coverage per day, from `reports/summary_metrics.json`: 3 December 96 % (92 of 96 slots), 4 December 98 %
(94 of 96), 5 December 95 % (91 of 96). Station polls answered on those days: 2,205, 2,242 and 2,184 out of
2,304 scheduled (24 stations times 96 polls). The fallback source answered 5 polls on 3 December and 23 on
4 December, and 3 and 14 polls failed on those days. The 8 December figure (47 %) is measured against the
49 slots that had elapsed when the export ran, because the day was still running.

## 3. Problem 2: the circuit breaker stopped the pipeline on 5 December

**Situation.** On 5 December the production transform (`transform-prod`) failed four runs in a row. The failing
check was a singular dbt test, `assert_mart_totals_match_fact`. It compares the number of rows in the fact table
with the sum of the scheduled departures in the summary mart. The difference was one row.

**Task.** Find the root cause, fix it so the pipeline heals itself, and check that the fix really works in
production, without touching the raw data.

**Action.**
- I traced the cause. The summary mart only rebuilt dates polled within the six-hour lookback window of the
  newest poll. But the gap between two successful runs was 6 hours 27 minutes (22:37 UTC on 4 December to 08:04
  UTC on 5 December). Late rows for 4 December entered the fact table during that gap, and the mart never rebuilt
  that date.
- The fix (pull request #4, merged on 6 December) makes the mart compare, for every date, the fact row count with
  the mart total. Any date where they disagree is rebuilt, including dates that exist only on one side.
- I then tidied the reconciliation SQL into named CTEs so that the sqlfluff style check passes.
- I ran `transform-prod` manually on 6 December. It was green. RAW was never affected, because the fault sat
  between the fact and the mart.

**Result.** The circuit breaker did its job: the failing test stopped the stale numbers from being published, and
the fix removed the cause, not just the symptom. I documented the one known limitation in the model: a date that
exists only in the mart needs a full refresh to be removed, and peak-hour flags of old days are refreshed only on
a full refresh.

**Everyday analogy.** A café keeps a daily tally sheet of till receipts. One afternoon, a receipt arrives after
the sheet was closed. The new rule is: every evening, compare each day's receipt total with the tally, and
re-count any day where the two differ. The fuse box (the circuit breaker) cut power before the wrong total went
on the wall.

Since the fix was merged on 6 December, the status I can point to is this. The manual production transform
on 6 December at 13:45 Berlin time finished green. The final manual run (number 32) on 8 December at
12:10 Berlin time also succeeded. These two results come from my project tracker. I did not re-check the
GitHub run history for this page.

## 4. Problem 3: the CI tests started failing with the calendar

**Situation.** On 9 December the continuous integration checks went red. The failing tests were the
double-run tests for the ingestion layer. They run each loader twice and check for zero duplicate rows. Nothing in
the code had changed. The test data was dated 24 November, and the production retention rule keeps only the
last 14 days on the laptop copy. Once today's date moved past 8 December, the rule treated the test data as too
old and removed it.

**Task.** Make the tests give the same answer on any day of the year, without weakening the retention rule
that protects the laptop file.

**Action.**
- I did not touch the retention rule. It is correct for production and the laptop.
- I pinned the clock for the tests: an autouse fixture in the ingestion test setup sets the "current time" used
  by the retention check to 25 November 2026. The test data stays inside its window every time the tests run.
- I committed the fix on its own, with a message that says what changed and why (commit `62a9098`).

**Result.** The checks are green again and stay green on any future date. The lesson I took away: a test must not
depend on today's date, just as a food product should not be judged by a "best before" label that someone has
moved.

**Everyday analogy.** A school photo is marked "valid for 14 days", and the test is a check that a photo is
still valid. If the test checks the photo against today's date, every photo fails a year later, even though the
photo was never wrong. The fix is to test the photo against the date the photo was taken.

## 5. Questions I expect, and my answers

**What is the grain of the fact table?**
One row = one planned departure of one trip from one stop, seen from one polled station, for one data source
(real or practice). Think of it as one line on a café receipt: one item sold, at one till, on one day.

**What does idempotent mean here, and how do you guarantee it?**
Running the same load twice gives the same table. It works like pressing a lift button twice: the lift still
comes once. The collector loads with a MERGE on a fixed key (departure ID plus station ID plus source), so a
second run updates the row instead of adding a copy. My double-run tests check exactly this, and they assert
zero duplicate rows after two runs.

**Why Power BI Import Mode and not DirectQuery?**
Import copies the Gold tables into the report, like writing the menu on the board in the morning. Every visual
is then fast and cheap, and the report only ever shows data that passed the dbt tests. DirectQuery would send a
new query to Snowflake on every click, which wakes the warehouse and can show half-loaded data. The trade-off is
that the report is only as fresh as the last refresh.

**Why DuckDB for development and Snowflake for production?**
DuckDB is a single file on my laptop, so development and CI cost nothing and need no account. Snowflake is the
production warehouse in the EU region. The same dbt models run on both, so I can test changes locally before they
reach production. The differences between the two are documented in the profile file.

**How does GDPR apply to this project?**
The data holds no personal data: timetables, delays and weather. I still treat the trip and vehicle IDs as
identifiers. They are replaced with salted SHA-256 hashes in the Silver layer. A hash is a fingerprint: the same
ID always gives the same code, but nobody can read the ID back from the code. The data stays in AWS eu-central-1
(Frankfurt). The reporting login is read-only and can see only the Gold layer. The laptop copy keeps a 14-day
rolling window, and production keeps the full history.

Governance talking point: in Snowflake a masking policy is attached to the two hashed ID columns. The reporting role
sees `***MASKED***` in those columns, like a visitor who only sees the stars on a bank statement. I would be careful
to say that the policy checks the roles active in the session, so a session that also holds an admin role as a
secondary role would still see the values.

**What would you change if this went to production for real?**
GitHub Actions did the real scheduling. My Airflow DAG is written and validated in CI, but it is a design that
has not yet run in production. In a production setup I would run the DAG as the scheduler, and I would run the
coverage status check after every run, so a drop below 70 % is seen the same day. I would also
add a second data window to confirm the weekend pattern.

## 6. What I would do next

1. Collect a second window that includes two full weekends, so the weekend comparison is no longer based on one day.
2. Collect more rainy and snowy hours before I say anything about weather.
3. Move the schedule from GitHub Actions to the Airflow DAG and add a coverage alert.
4. Add a per-stop view to the report. Stops are public places, so the privacy risk is low, but I would still
   review that view for personal data before publishing it.
5. Archive a copy of the Power BI report before the Snowflake trial ends, so it stays readable afterwards.
