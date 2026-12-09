# Berlin Transit SLA Reliability Engine

[![CI](https://github.com/revathyh95-harichandran/berlin-transit-sla-reliability-engine/actions/workflows/ci.yml/badge.svg)](https://github.com/revathyh95-harichandran/berlin-transit-sla-reliability-engine/actions/workflows/ci.yml)
![Snowflake](https://img.shields.io/badge/Snowflake-EU%20Frankfurt-29B5E8) ![dbt](https://img.shields.io/badge/dbt-incremental-FF694B) ![Power BI](https://img.shields.io/badge/Power%20BI-RLS-F2C811)

**Berlin's live departure API forgets every departure once it has left. I built a pipeline that
keeps them, so you can finally see which lines, districts and hours miss the 5-minute promise.**

| Power BI report (district manager view, row-level security) | Where the delays are (real data, 3–5 Dec 2026) |
|---|---|
| ![Power BI overview](docs/images/rls_bezirk_manager_mitte_overview.png) | ![Top lines by breach rate](reports/charts/02_top_lines_breach_rate.png) |

| Before | After |
|---|---|
| Live API only: a departure is gone once it leaves | 128,242 departures stored, every 15 min, 24 stations |
| "Is the 147 always late?" answered from memory | Line 147: 30.8 % late. Buses = 46 % of departures, 71 % of breaches |
| No data checks | dbt tests block the Power BI refresh if a number is wrong |
| Full rebuild on every run | Incremental fact build: 0.17 s instead of 0.77 s, CI cost €0 |

**Stack:** Python (dlt, Pydantic) · Snowflake (AWS eu-central-1) · dbt · DuckDB · Airflow DAG ·
Power BI (DAX, RLS) · GitHub Actions (pytest, bandit, sqlfluff)

**Privacy:** salted SHA-256 trip IDs, Snowflake masking policy, EU-only storage.

Built by **Revathy Harichandran** · [LinkedIn](https://www.linkedin.com/in/revathy-harichandran) · [GitHub](https://github.com/revathyh95-harichandran)

<details><summary>Full story: what the pipeline does and why</summary>

Berlin's S-Bahn, U-Bahn, trams and buses publish live departure times, but nobody publishes the
history. This pipeline records every departure in 24 Berlin stations every 15 minutes, adds the
weather for each hour, and turns the result into a Power BI report that answers **where**,
**when** and **why**. It runs on the free tiers of GitHub Actions and Snowflake, keeps all data
in the EU, and checks its own data quality before any number reaches the report.
</details>

## Key terms in plain English

| Term | Everyday example |
|------|------------------|
| **SLA breach** (service-level breach) | A bus that arrives more than 5 minutes after its published time is like a bakery that promised a 5-minute pickup and was late. |
| **Rated departure** | A departure that has a live delay value and was not cancelled. Only these count in the breach rate. |
| **Breach rate** | Late departures divided by rated departures. 8 late out of 100 rated = 8 %. |
| **Coverage** | Did the collector answer in each 15-minute slot? Like a shop counting how many of its 96 daily opening checks actually happened. |
| **Watermark / lookback** | A bookmark in a novel: the next run starts where the last one stopped, plus a small overlap for safety. |
| **Idempotent load** | Pressing a lift button twice still calls one lift: running the same load twice never creates duplicate rows. |
| **Circuit breaker** | A fuse box: when a data test fails, the pipeline stops before a bad number reaches the report. |
| **Star schema** | A café receipt roll (one line per item sold) surrounded by small menu tables that explain the codes. |
| **Row-level security (RLS)** | A staff badge that opens only one floor of the building: a district manager sees only their district. |

## Architecture

```mermaid
flowchart LR
    subgraph Sources
        A["VBB / BVG departures API"]
        B["Open-Meteo hourly weather API"]
        C["Berlin district outlines (WFS)"]
    end

    subgraph Collection
        D["dlt collectors (Python)<br/>GitHub Actions shifts<br/>+ laptop fallback"]
        L["Local DuckDB file<br/>(development and CI)"]
    end

    subgraph Snowflake["Snowflake, AWS eu-central-1"]
        E[("RAW<br/>raw API loads")]
        F[("STAGING<br/>dbt Silver<br/>cleaned, hashed IDs")]
        G[("PROD<br/>dbt Gold<br/>star schema")]
    end

    H{"dbt tests<br/>circuit breaker"}
    I["Power BI<br/>Import Mode + RLS"]
    J["Airflow DAG (design)<br/>runs the steps in order"]
    K["GitHub Actions CI<br/>pytest, bandit, sqlfluff,<br/>dbt build on DuckDB"]

    A --> D
    B --> D
    C --> E
    D --> E
    E --> F
    F --> G
    G --> H
    H -- "all tests pass" --> I
    D -. "dev target" .-> L
    L -. "same models" .-> F
    J -. "schedules" .-> D
    J -. "schedules" .-> H
    K -. "checks every change" .-> F
```

- **Collection.** A collector asks the API for departures every 15 minutes. Shifts overlap, so one dropped
  run is covered by the next. Rows are saved once an hour to save warehouse wake-ups.
- **Storage layers.** RAW keeps the data as it arrived. STAGING (Silver) removes duplicates, converts times to
  Berlin time and replaces trip IDs with salted SHA-256 hashes. PROD (Gold) is a star schema for reporting.
- **Quality gate.** The dbt tests run before the Power BI refresh. A failing test stops the refresh.
- **Reporting.** Power BI Import Mode copies the Gold tables into the report. Row-level security limits each
  viewer to their district.
- **Development path.** The same dbt models run on a local DuckDB file for development and in CI, at no cost.

## Tech stack

| Layer | Tool | Why this choice |
|-------|------|-----------------|
| Ingestion | Python, dlt, Pydantic | Typed records, a quarantine table for bad rows, retries |
| Warehouse (prod) | Snowflake XSMALL, AWS eu-central-1 | EU region, auto-suspend after 60 s, key-pair login |
| Warehouse (dev, CI) | DuckDB | A single local file, no account needed |
| Transform | dbt (Silver and Gold, incremental models) | Tested SQL with documented grains |
| Orchestration | Apache Airflow DAG (design, checked in CI) | Standard scheduler for the full run order |
| Reporting | Power BI Desktop, Import Mode, DAX, RLS | Fast visuals and tested data only |
| CI | GitHub Actions | pytest, bandit, sqlfluff and a dbt build on every change |
| Executive output | matplotlib, python-pptx | Charts and a 16:9 briefing built from one summary file |

## Data window and confidence

- **Collected:** 24 November to 8 December 2026, Berlin time.
- **High-confidence core:** Thursday 3 to Saturday 5 December. Collector coverage was 95 to 98 % on these days.
- **Partial coverage:** 1, 2, 6 and 7 December. Slot coverage was 47 % on 1 December, 74 % on 2 December,
  and 65 to 68 % on 6 and 7 December. Charts hatch these days and label them.
- **In progress:** 8 December was still running at export time. Its 47 % is 23 of the 49 slots that had
  elapsed so far, not of a full 96-slot day.
- **Thin:** 24 to 30 November. Only 1 to 4 % of slots were collected, because the collector was still being
  built. Use these days as a test run, not as evidence.
- **Weather is low confidence.** All 128,242 scheduled departures in the core window fell in hours the weather
  rule calls clear. The export contains no rain, snow or strong-wind hours in the window, so rain and snow
  cannot be compared at all.
- **Weekend evidence is thin.** The core window holds one weekend day (Saturday 5 December).
- **Real data only.** The export reads real rows only (`is_synthetic = false`). Synthetic test data is never in
  the numbers in this README.
- **Caveat on the early days.** Before 30 November the API returned at most 50 departures per request, so the
  busiest stations were under-counted. Results from that period are marked in the data.

## Key results

Headline numbers use the high-confidence core, **3 to 5 December 2026** (three days: two weekdays and one
Saturday, confidence high). They come from `reports/summary_metrics.json`, the same file the charts and deck
are built from. Real data only. These are correlations in a short window: they show where to look, not why.

- Scheduled departures: **128,242**
- On-time share (no more than 5 minutes late): **95.6 %** of 114,711 rated departures
- SLA breach rate (more than 5 minutes late): **4.4 %**, which is 5,028 departures
- Worst line by breach rate: **line 147 (bus), 30.8 %** (119 of 387 rated departures). Next come line 240
  (bus) at 21.4 % and line 101 (bus) at 19.9 %. Buses are 46 % of rated departures but 71 % of breaches.
- Worst district by breach rate: **Steglitz-Zehlendorf, 7.9 %** (718 of 9,065 rated). The lowest is
  Friedrichshain-Kreuzberg at 2.0 %. Each district is judged from only two polled stations.
- Weekday peak hours versus off-peak: **6.5 %** versus **3.5 %**. "Peak" means one of the busiest 25 % of hours
  by scheduled departures, which is about volume, not lateness. The worst single weekday hour is 16:00 at 12.7 %.
- Weather effect: **low confidence**. Every departure in the window fell in a clear hour, so no comparison
  with rain or snow is possible yet.

![On-time share and collector coverage per day](reports/charts/01_on_time_and_coverage_by_day.png)

![Top 15 lines by breach rate](reports/charts/02_top_lines_breach_rate.png)

![Breach rate by hour of day, weekday versus weekend](reports/charts/03_breach_rate_by_hour_weekday_weekend.png)

## Access control

The Power BI report connects with a read-only reporting login. Its role can read the Gold layer and nothing
else. Trip and vehicle IDs are replaced by salted SHA-256 hashes in the data. A masking policy
(`PROD.GOVERNANCE.MASK_TECHNICAL_ID`, created in `infra/rbac_masking.sql`) is attached to the two hashed ID columns
in `PROD.MARTS.FCT_DEPARTURES`. Like a privacy sticker on a bank statement, it shows the real hash to the pipeline
role and `***MASKED***` to the reporting login, which holds only the reader role. (The policy checks every role
in the session, so a person who also has an admin role active in the background still sees values.) A dbt
post-hook re-attaches it whenever the fact table is built in Snowflake.
Row-level security lets a district
manager see only their own district. The screenshots below show a district manager's
view (demo role limited to one district).

![Overview page as seen by a district manager](docs/images/rls_bezirk_manager_mitte_overview.png)

![Time-of-day page as seen by a district manager](docs/images/rls_bezirk_manager_mitte_time_of_day.png)

## Executive outputs

- `reports/build_report.py`: builds the charts and a briefing deck from the summary file (the deck stays on my machine).
- `reports/charts/`: five PNG charts (on-time and coverage by day, top lines, hour of day, districts, weather).
- `reports/summary_metrics.json`: the aggregate-only summary the charts and deck are built from.

## How to run

These steps work on Windows PowerShell with Python 3.11 and need no cloud account.

```powershell
# 1. Create a virtual environment and install the pinned packages
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

# 2. Run the Python tests (synthetic data only, no network)
python -m pytest

# 3. Collect a short sample into the local DuckDB file (about 5 minutes, needs internet)
python -m ingestion.collector_loop --target dev --max-runtime-minutes 5

# 4. Build the Gold layer on DuckDB (copy the example profile first)
copy dbt_project\profiles.yml.example dbt_project\profiles.yml
cd dbt_project
dbt build --target dev --profiles-dir .
cd ..

# 5. Rebuild the charts and the deck from the summary file (offline, needs reports\summary_metrics.json
#    from the export step below)
python reports\build_report.py
```

The export step (`reports/export_summary.py`) reads the Gold layer in Snowflake with a read-only login. It
asks for the password at a hidden prompt and never stores it. It needs the account identifier in an
environment variable, set for the current window only:

```powershell
$env:SNOWFLAKE_ACCOUNT = "<your-account-identifier>"
python reports\export_summary.py
```

## Repository map

```
infra/                 Snowflake setup SQL: warehouse, roles, masking, reporting login
ingestion/             Collectors, Pydantic models, quarantine, Faker-based tests
dbt_project/           dbt Silver (staging) and Gold (marts), tests, seed data
orchestration/         Airflow DAG, health check, local runner, coverage query
.github/workflows/     CI, collection schedule and the production transform
bi/                    Power BI project (TMDL semantic model, six report pages)
reports/               Summary export, offline chart and deck builder, tests
finops/                Cost checks and the ad-hoc versus Gold benchmark
docs/                  Architecture decision records, data dictionary, runbook, impact analysis
```

## Documentation

- [Architecture decisions](docs/adr/) (ADR-001 Power BI refresh, ADR-002 ingestion and rush-hour definition)
- [Data dictionary](docs/data_dictionary.md): the grain and every column of the star schema
- [Cost and performance scorecard](docs/cost_performance_scorecard.md)
- [Collection runbook](docs/runbook_collection.md)
- [Power BI guide](bi/README_POWERBI.md)
- [Before and after impact](docs/before_after_impact.md)
