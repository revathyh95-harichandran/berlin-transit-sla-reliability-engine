# Before and after: what the reliability view changes

This page compares the situation before and after the reliability engine. Every number comes from
`reports/summary_metrics.json`, which holds real data only and was exported on 9 December 2026 at 10:28 UTC.
Headline numbers use the high-confidence core, **3 to 5 December 2026** (three days: two weekdays and one
Saturday). Each table states its window and its confidence.

## 1. The question

"Which lines, districts and hours miss the five-minute promise, and does weather change that?" Every number in
this page answers that question.

Plain-English definition: a **breach** is a departure more than 5 minutes after its planned time. The **breach
rate** is the number of breaches divided by the departures that had a live delay value and were not cancelled.
Think of a bakery that promises a 5-minute pickup: a breach is a loaf collected more than 5 minutes late.

## 2. Before: no history, no reliability view

- The public API shows only live departures for the next few minutes. Once a train has left, its record is gone.
- Nobody could answer "is the S41 late more often at 17:00 than at 11:00?" from data, only from memory or
  anecdotes.
- Hourly weather data for Berlin existed, but nothing joined it to the departures.
- Collector reliability was unknown. A gap in the schedule would have been silent.

## 3. After: a per-line, per-district and per-hour view

| Question | Where the answer lives | Answer in the high-confidence window (3 to 5 Dec, confidence high) |
|----------|------------------------|------------------------------------------------------------------|
| Which lines are late most often? | Power BI, Lines and stops page; `top_lines` | Line 147 (bus) 30.8 % (119 of 387 rated). Line 240 (bus) 21.4 %. Line 101 (bus) 19.9 % |
| Which districts? | Power BI, Time of day and Bezirk page; `by_bezirk` | Steglitz-Zehlendorf 7.9 % (highest). Friedrichshain-Kreuzberg 2.0 % (lowest) |
| Which hours? | Power BI, Time of day page; `by_hour` and `peak_vs_off_peak` | Busiest weekday hours 6.5 % versus 3.5 % for the 18 quieter hours. Worst weekday hour 16:00 at 12.7 % |
| Does weather matter? | Power BI, Weather page (low confidence); `by_weather` | Cannot say yet. All 128,242 departures fell in clear hours, so there is no rain or snow group to compare |
| Can I trust a given day? | Power BI, Data Quality page; `daily` with the confidence label | Per-day coverage table in section 4 |

## 4. Collector coverage per Berlin day

Slot coverage is the share of the 96 fifteen-minute slots in a day in which at least one station answered. A day
with 100 % would mean the collector answered in every slot. The label on each day comes from this number:
high (inside the core window), partial (above 30 % but outside the core window), or thin (below 30 %).

| Berlin day | Day type | Slots answered | Slot coverage | Breach rate (rated, same day) | Confidence label |
|------------|----------|----------------|---------------|-------------------------------|------------------|
| 24 Nov 2026 | weekday | 1 of 96 | 1 % | 0.65 % | thin |
| 25 Nov 2026 | weekday | 2 of 96 | 2 % | 3.15 % | thin |
| 26 Nov 2026 | weekday | 3 of 96 | 3 % | 6.57 % | thin |
| 27 Nov 2026 | weekday | 3 of 96 | 3 % | 4.36 % | thin |
| 28 Nov 2026 | weekend | 4 of 96 | 4 % | 4.67 % | thin |
| 29 Nov 2026 | weekend | 3 of 96 | 3 % | 0.80 % | thin |
| 30 Nov 2026 | weekday | 2 of 96 | 2 % | 1.54 % | thin |
| 1 Dec 2026 | weekday | 45 of 96 | 47 % | 5.70 % | partial coverage |
| 2 Dec 2026 | weekday | 71 of 96 | 74 % | 3.88 % | partial coverage |
| 3 Dec 2026 | weekday | 92 of 96 | 96 % | 5.03 % | high |
| 4 Dec 2026 | weekday | 94 of 96 | 98 % | 3.95 % | high |
| 5 Dec 2026 | weekend (Saturday) | 91 of 96 | 95 % | 4.11 % | high |
| 6 Dec 2026 | weekend (Sunday) | 65 of 96 | 68 % | 1.84 % | partial coverage |
| 7 Dec 2026 | weekday | 62 of 96 | 65 % | 4.03 % | partial coverage |
| 8 Dec 2026 | weekday | 23 of 49 elapsed | 47 % | 4.68 % | partial, day still in progress at export |

How to read this table:

- The breach rates on thin and partial days are shown for completeness only. With 1 to 4 % of slots collected,
  a daily breach rate is not evidence.
- 8 December is measured against the 49 slots that had elapsed when the export ran, not against a full day.
- The export holds two coverage figures. Slot coverage (above) drives the labels. Station-poll coverage (answered
  polls out of 24 stations times 96 polls) is close to it on most days, but differs by up to 3.6 points on
  2 December (74 % versus 70.4 %).

## 5. Headline metrics (high-confidence window, 3 to 5 December, confidence high)

| Metric | Value | Definition |
|--------|-------|------------|
| Scheduled departures | 128,242 | Every planned departure the collector saw |
| On-time share | 95.6 % (109,683 of 114,711 rated) | Rated departures no more than 5 minutes late |
| SLA breach rate | 4.4 % (5,028 departures) | More than 5 minutes late, out of rated departures |
| Cancelled | 1.6 % (2,046 departures) | Marked cancelled, kept out of the breach rate |
| No live delay value | 9.0 % (11,485 departures) | Timetable only, kept out of the breach rate |
| Average delay (rated) | 0.89 min | Average minutes late across rated departures |

Weekday versus weekend, same window: the two weekdays (3 and 4 Dec) show a combined breach rate of 4.5 %
(3,729 of 83,105 rated departures). The one Saturday (5 Dec) shows 4.1 % (1,299 of 31,606 rated departures).
That gap is small, and one Saturday cannot establish a weekend pattern.

## 6. Caveats I keep on every chart and page

- **Collector cap before 30 November.** Before that date the API returned at most 50 departures per request, so
  the busiest stations were under-counted. Those days are thin anyway.
- **Weather is low confidence.** Every departure in the window fell in a clear hour, and the export holds no
  rain, snow or strong-wind rows. So rain and snow effects cannot be measured. (The export's metadata line
  "almost every hour was clear" is a fixed sentence and is not calculated from the data. It should be made
  data-driven at the next export.)
- **Weekend evidence is thin.** The core window holds one weekend day, so no weekend pattern is proven.
- **Peak means busy, not late.** The peak hours are the busiest 25 % of hours by scheduled departures. The
  busiest hour is not always the latest one: 17:00 has a breach rate of 10.6 % but is not flagged as a peak hour.
- **Districts rest on two stations each.** The collector polls 24 stations, two per district. A district figure is
  a sample, not a census of every stop.
- **Partial and in-progress days are hatched.** They are shown, but labelled, so they are never read as complete.
- **Real and practice data are kept apart.** The export is real-only, so no practice rows are in these numbers.
- **Short window, correlations only.** Three high-confidence days show where delays cluster. They do not prove why.

## 7. Recommendations

These are grounded in the three high-confidence days. Each one is a step to test, not a conclusion.

1. **Start the line review with 147, 240 and 101 (all buses).** Together they hold 1,485 rated departures
   (1.3 % of rated departures in the window) and 349 breaches (6.9 % of all breaches). A short look at their
   timetables and stop sequences is a low-cost first step.
2. **Test extra timetable buffer or vehicles between 14:00 and 17:00 on weekdays.** The breach rates there are
   6.5 % at 14:00, 9.8 % at 15:00, 12.7 % at 16:00 and 10.6 % at 17:00, against 3.5 % across the 18 quieter hours.
   Check the plan on the next weekday window before changing service.
3. **Ask the operator to check Steglitz-Zehlendorf (7.9 %) before judging the district.** Each district rests on two
   polled stations, so first confirm the two stations are representative, then review their lines.
4. **Do not act on weather yet.** Collect a second window that includes rainy and snowy days before deciding
   anything about weather.
5. **Do not change weekend service on this evidence.** There is one Saturday in the high-confidence window.
   Wait for a second weekend.
6. **Keep the coverage label on every daily figure.** A reader should never see a thin or in-progress day
   presented as a complete one.

## 8. How to reproduce the numbers

1. Run the export: `python reports\export_summary.py` (see the README for the password and account settings).
2. Rebuild the charts and the deck: `python reports\build_report.py`.
3. Compare the numbers in this page with `reports/summary_metrics.json`. The JSON file is the single source.
