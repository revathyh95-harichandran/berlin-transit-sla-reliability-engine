# Before and after: what the reliability view changes

This page compares the situation before and after the reliability engine. It is a skeleton. The numbers in
angle brackets come from `reports/summary_metrics.json` and will be filled in after the export runs. Nothing in
this page is typed in by hand from memory.

## 1. The question

"Which lines, districts and hours miss the five-minute promise, and does weather change that?" Every number in
this page answers that question.

Plain-English definition: a **breach** is a departure more than 5 minutes after its planned time. The **breach
rate** is the number of breaches divided by the departures that had a live delay value and were not cancelled.

## 2. Before: no history, no reliability view

- The public API shows only live departures for the next few minutes. Once a train has left, its record is gone.
- Nobody could answer "is the S41 late more often at 17:00 than at 11:00?" from data, only from memory or
  anecdotes.
- Hourly weather data for Berlin existed, but nothing joined it to the departures.
- Collector reliability was unknown. A gap in the schedule would have been silent.

## 3. After: a per-line, per-district and per-hour view

| Question | Where the answer lives | Example output |
|----------|------------------------|----------------|
| Which lines are late most often? | Power BI, Lines & stops page; `top_lines` in the summary | <!-- RESULT: top line and rate --> |
| Which districts? | Power BI, Time of day and Bezirk page; `by_bezirk` | <!-- RESULT: highest district and rate --> |
| Which hours? | Power BI, Time of day page; `by_hour` and `peak_vs_off_peak` | <!-- RESULT: weekday peak vs off-peak --> |
| Does weather matter? | Power BI, Weather page (low confidence); `by_weather` | <!-- RESULT: clear vs rain vs snow, with counts --> |
| Can I trust a given day? | Power BI, Data Quality page; `daily` with the confidence label | Per-day coverage table below |

## 4. Collector coverage per Berlin day

Coverage is the share of the 96 fifteen-minute slots in a day in which at least one station answered. A day with
100 % would mean the collector answered in every slot.

| Berlin day | Slot coverage | Confidence label |
|------------|---------------|------------------|
| 24 to 30 Nov 2026 | 1 to 4 % | thin |
| 1 Dec 2026 | 47 % | partial coverage |
| 2 Dec 2026 | 74 % | partial coverage |
| 3 Dec 2026 | 96 % | high |
| 4 Dec 2026 | 98 % | high |
| 5 Dec 2026 | 95 % | high |
| 6 Dec 2026 | 68 % | partial coverage |
| 7 Dec 2026 | 65 % | partial coverage |
| 8 Dec 2026 | partial (day still in progress at collection end) | partial coverage |

These figures are from the project's coverage log. The final export in `reports/summary_metrics.json` replaces
them, and the table will be regenerated from that file.

## 5. Headline metrics (high-confidence window, 3 to 5 December)

| Metric | Value | Definition |
|--------|-------|------------|
| Scheduled departures | <!-- RESULT: scheduled --> | Every planned departure the collector saw |
| On-time share | <!-- RESULT: on-time % --> | Rated departures no more than 5 minutes late |
| SLA breach rate | <!-- RESULT: breach % --> | More than 5 minutes late, out of rated departures |
| Cancelled | <!-- RESULT: cancelled % --> | Marked cancelled, kept out of the breach rate |
| No live delay value | <!-- RESULT: no-realtime % --> | Timetable only, kept out of the breach rate |
| Average delay (rated) | <!-- RESULT: avg delay min --> | Minutes late, weighted by rated departures |

## 6. Caveats I keep on every chart

- **Collector cap before 30 November.** Before that date the API returned at most 50 departures per request, so
  the busiest stations are under-counted in the early days. Those days are thin anyway.
- **Weather is low confidence.** Almost every hour in the window was clear, so rain and snow groups are small.
  The report shows the counts next to each bar, so thin groups are visible.
- **Weekend evidence is thin.** The core window holds one weekend day.
- **Real and practice data are kept apart.** The practice dataset is generated and flagged. It is never part of
  the headline numbers.
- **Partial days are hatched.** A day with partial coverage is shown, but labelled, so it is not read as complete.

## 7. How to reproduce the numbers

1. Run the export: `python reports\export_summary.py` (see the README for the password and account settings).
2. Rebuild the charts and the deck: `python reports\build_report.py`.
3. Compare the numbers in this page with `reports/summary_metrics.json`. The JSON file is the single source.
