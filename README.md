# Berlin Transit SLA Reliability Engine

Berlin's S-Bahn, U-Bahn, trams and buses publish live departure times, but nobody publishes the history.
Once a departure has passed, it is gone. So I built a small, cost-free data pipeline that records every
departure in 24 Berlin stations every 15 minutes, adds the weather for each hour, and turns the result into a
Power BI report. The report answers three questions: **where** (which line and district), **when** (which
hour, weekday or weekend) and **why** (is the weather a factor?). The pipeline runs on the free tiers of
GitHub Actions and Snowflake, keeps all data in the EU (AWS Frankfurt), and checks its own data quality
before any number reaches the report.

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
- **Partial coverage:** 1, 2, 6, 7 and 8 December. Coverage was 47 % on 1 December, 74 % on 2 December,
  and 65 to 68 % on 6 and 7 December. 8 December was still partial when collection ended. Charts hatch these
  days and label them.
- **Thin:** 24 to 30 November. Only 1 to 4 % of slots were collected, because the collector was still being
  built. Use these days as a test run, not as evidence.
- **Weather is low confidence.** Almost every hour in the window was clear, so rain and snow cannot yet be
  compared fairly.
- **Weekend evidence is thin.** The core window holds one weekend day (Saturday 5 December).
- **Real and practice data are kept apart.** A generated practice dataset exists for testing. It is flagged
  and never mixed into the headline numbers.
- **Caveat on the early days.** Before 30 November the API returned at most 50 departures per request, so the
  busiest stations were under-counted. Results from that period are marked in the data.

## Key results

Final numbers come from the export in `reports/summary_metrics.json`, which the report and deck are built from.

- Scheduled departures in the core window: <!-- RESULT: total scheduled departures, 3 to 5 Dec -->
- On-time share (within 5 minutes): <!-- RESULT: on-time % in the core window -->
- SLA breach rate: <!-- RESULT: breach rate % in the core window -->
- Worst line by breach rate: <!-- RESULT: top line, mode and breach rate -->
- Worst district by breach rate: <!-- RESULT: Bezirk with the highest breach rate -->
- Weekday peak hours versus off-peak: <!-- RESULT: peak vs off-peak breach rate -->
- Weather effect: <!-- RESULT: keep as "low confidence" unless the sample grows -->

## Access control

The Power BI report connects with a read-only reporting login. Its role can read the Gold layer and nothing
else. Trip and vehicle IDs are replaced by salted SHA-256 hashes in the data, and a masking policy
(`infra/rbac_masking.sql`) is defined to hide them from report readers. Row-level security lets a district
manager see only their own district. The screenshots below show a district manager's
view (demo role limited to one district).

![Overview page as seen by a district manager](docs/images/rls_bezirk_manager_mitte_overview.png)

![Time-of-day page as seen by a district manager](docs/images/rls_bezirk_manager_mitte_time_of_day.png)

## Executive outputs

- `reports/executive_briefing.pptx`: an 11-slide, 16:9 briefing with speaker notes.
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
docs/                  Architecture decision records, data dictionary, runbook, walkthroughs
```

## Documentation

- [Architecture decisions](docs/adr/) (ADR-001 Power BI refresh, ADR-002 ingestion and rush-hour definition)
- [Data dictionary](docs/data_dictionary.md): the grain and every column of the star schema
- [Cost and performance scorecard](docs/cost_performance_scorecard.md)
- [Collection runbook](docs/runbook_collection.md)
- [Power BI guide](bi/README_POWERBI.md)
- [Before and after impact](docs/before_after_impact.md)
- [Interview walkthrough](docs/interview_walkthrough.md): the three hardest problems and how I solved them
