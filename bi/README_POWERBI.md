# Power BI guide: Berlin Transit SLA Reliability Engine

This guide opens the Power BI project in `bi/semantic_model/`, loads the data from Snowflake, and opens the pre-built report pages. Every technical term gets a short everyday example.

## 0. What is in the folder

| Item | What it is | Everyday example |
|------|-----------|------------------|
| `BerlinTransitSLA.pbip` | The project entry file. Double-click it to open everything. | The cover of a binder |
| `BerlinTransitSLA.SemanticModel/` | The data model as plain text (TMDL): tables, relationships, measures, security role. | The recipe book |
| `BerlinTransitSLA.Report/` | The report pages (six pages, pre-built in `report.json`). | The blank menu board |
| `infra/bi_reader_login.sql` | SQL that gives Power BI a read-only Snowflake login. | Cutting a visitor badge |

Key words:

- **Import Mode**: Power BI copies the data into the file and visuals read the copy. Like writing the menu on the
  board in the morning instead of asking the kitchen on every order. This freezes the numbers at refresh time.
- **Semantic model**: tables plus the rules between them. Like a café menu plus the price list.
- **Star schema**: one big table of events (the fact) surrounded by small lookup tables (dimensions). Like receipt
  lines (fact) and the menu (dimension).
- **Measure**: a formula that recalculates for whatever you filter. Like "total of this receipt pile", whichever pile you hold.
- **RLS (row-level security)**: one report, different rows per person. Like a staff badge that opens only your floor.

The import is a **frozen snapshot**. The Snowflake trial ends around 24 December, so after that the model keeps its
last imported data but cannot refresh. Save a copy of the finished `.pbix` (File > Save as) before then if you want
the report to stay readable.

Data confidence (used in the report, from my analysis plan):

| Days | Confidence |
|------|-----------|
| Thu 3 to Sat 5 Dec 2026 | High |
| 1, 2, 6, 7 Dec 2026 | Partial coverage |
| 24 to 30 Nov 2026 | Thin |
| Weather effect | Low confidence |

## 1. Prerequisites

1. Windows with the current **Power BI Desktop** (Microsoft Store or download). Check Help > About for a recent release.
2. Turn on the project formats if they are not on by default: File > Options and settings > Options > Preview features.
   Tick **Power BI Project (.pbip) save option** and **Store semantic model using TMDL format**. Restart Desktop.
   (TMDL = the model saved as readable text files; a .pbip project = a folder of text files instead of one blob.
   These options have moved from preview to default in recent releases, so you may not see them. That is fine.)
3. A Snowflake login that can use `BI_READER_ROLE` (step 2).
4. The Snowflake account host name, for example `myorg-myaccount.snowflakecomputing.com` (Snowsight: click your name
   at the bottom left > Account > View account details). Check the exact form there.

## 2. Give Power BI a Snowflake login (once)

`infra/rbac_masking.sql` created `BI_READER_ROLE` and gave it read-only access to the PROD database and USAGE on
the warehouse `TRANSIT_WH`. But it only granted that role to `SYSADMIN`. No person or user can use it yet.

1. Open Snowsight and log in as the account owner.
2. Open a new SQL worksheet and paste `infra/bi_reader_login.sql`.
3. Choose one option:
   - **Option A (recommended): dedicated user `BI_READER_USER`.** Replace the password placeholder with a long random
     password (do not save it in the repo). It is a visitor badge: if the laptop is lost, I disable only this user.
   - **Option B: grant the role to your own user.** Uncomment the `GRANT ROLE ... TO USER` line and put your user name in.
     Simple, but Power BI then stores your personal password.
4. Run it, and check that the last query shows the role granted to the user.

About MFA (multi-factor authentication, like a bank app asking for a code after the password): Snowflake has been
requiring MFA for password logins of normal human users. The Power BI Snowflake connector has a username and
password box and no place to type a code, so a human user with MFA enforced may fail to connect. That is why Option A
uses `TYPE = LEGACY_SERVICE`, a login type for tools that cannot do MFA. Please verify these points in the current
Snowflake documentation, because the rules change: (a) whether `LEGACY_SERVICE` is still allowed for password
logins on your account, (b) whether your account forces a network policy on password logins, (c) whether the
Power BI connector supports Microsoft Entra ID single sign-on for your trial (usually not on a trial). If password
login is refused, the fallback is to run the import on a day when the account still accepts it, or to export the
PROD tables to CSV and point the queries at the CSV files (the model stays the same).

## 3. Open the project and refresh

1. Double-click `bi/semantic_model/BerlinTransitSLA.pbip`. Power BI Desktop opens with six report pages.
   If it complains about the report, see "If something fails" at the end.
2. Home > Transform data > **Edit parameters** (a parameter is a setting box the queries read, like the address line
   on an envelope). Set:
   - `SnowflakeServer`: your host name from step 1.4
   - `SnowflakeWarehouse`: `TRANSIT_WH`
   - `SnowflakeRole`: `BI_READER_ROLE`
   Click OK, then Apply changes.
3. When asked for credentials choose **Database** (user name and password). Enter `BI_READER_USER` and its password
   (or your own user under Option B). Privacy level: Organizational. The credentials are stored by Power BI on this
   computer, not in the project files.
4. Click **Refresh**. The first load reads about 268 thousand departures, so wait a minute or two. The XSMALL warehouse
   wakes up, serves the query and sleeps again after 60 seconds.
5. In Model view check: the arrows in the star run from the dimension (one side) to the fact (many side), single
   direction. `dim_date` is the marked date table (it shows a small calendar icon).

The import keeps real data only. The practice (synthetic) dataset is filtered out in each table's query, and the
trip and vehicle hash columns are not imported.

## 4. Check the numbers against Snowflake

In Snowsight (role `BI_READER_ROLE`, warehouse `TRANSIT_WH`) run:

```sql
USE ROLE BI_READER_ROLE;
USE WAREHOUSE TRANSIT_WH;

SELECT 'fct_departures'          AS table_name, COUNT(*) AS row_count FROM PROD.MARTS.FCT_DEPARTURES          WHERE COALESCE(IS_SYNTHETIC, FALSE) = FALSE
UNION ALL SELECT 'dim_date',                 COUNT(*) FROM PROD.MARTS.DIM_DATE
UNION ALL SELECT 'dim_line',                 COUNT(*) FROM PROD.MARTS.DIM_LINE
UNION ALL SELECT 'dim_stop',                 COUNT(*) FROM PROD.MARTS.DIM_STOP
UNION ALL SELECT 'dim_bezirk',               COUNT(*) FROM PROD.MARTS.DIM_BEZIRK
UNION ALL SELECT 'dim_weather_hour',         COUNT(*) FROM PROD.MARTS.DIM_WEATHER_HOUR      WHERE WEATHER_HOUR_KEY = '-1' OR COALESCE(IS_SYNTHETIC, FALSE) = FALSE
UNION ALL SELECT 'dim_hour_profile',         COUNT(*) FROM PROD.MARTS.DIM_HOUR_PROFILE      WHERE COALESCE(IS_SYNTHETIC, FALSE) = FALSE
UNION ALL SELECT 'mart_sla_breach_summary',  COUNT(*) FROM PROD.MARTS.MART_SLA_BREACH_SUMMARY WHERE COALESCE(IS_SYNTHETIC, FALSE) = FALSE
UNION ALL SELECT 'mart_data_quality',        COUNT(*) FROM PROD.MARTS.MART_DATA_QUALITY     WHERE COALESCE(IS_SYNTHETIC, FALSE) = FALSE
ORDER BY 1;
```

In Power BI create a temporary **Table visual** or use Table view (a quick way: Modeling > New table with
`ROW("rows", COUNTROWS(fct_departures))`, then delete it afterwards). Each count must match. Also compare the headline
numbers (like a till total against the receipts):

```sql
SELECT COUNT(*)                                             AS departures,
       SUM(IFF(IS_SLA_BREACH, 1, 0))                        AS sla_breaches,
       SUM(IFF(IS_CANCELLED, 1, 0))                         AS cancelled,
       SUM(IFF(NOT IS_CANCELLED AND HAS_REALTIME, 1, 0))    AS rated
FROM PROD.MARTS.FCT_DEPARTURES
WHERE COALESCE(IS_SYNTHETIC, FALSE) = FALSE;
```

These should equal the cards `Departures`, `SLA breaches`, `Cancelled departures`, `Rated departures`.
If a count differs, do not build visuals yet: check that the refresh finished and that the filters in step 3 are the same.

## 5. The measures

All measures live in the `_Measures` table (a box that holds only formulas, like a calculator next to the menu).
Drag them from there; do not drag raw number columns, because implicit sums are switched off on purpose.

| Measure | What it answers | Format |
|---------|-----------------|--------|
| Departures | How many departure events | 12,345 |
| Rated departures | Not cancelled and with realtime data (the fair denominator) | 12,345 |
| SLA breaches | Delay over 300 seconds, not cancelled | 12,345 |
| SLA breach % | Breaches / rated departures | 12.3% |
| On-time % | 1 minus breach %, so delay of 300 seconds or less | 12.3% |
| Avg delay (min) | Average delay in minutes, rated departures only | 1.23 |
| Cancelled departures / Cancellation % | Cancelled, and cancelled / all departures | 12.3% |
| Coverage % | Successful polls / expected polls | 12.3% |
| Slot coverage % | Collected 15 minute slots / expected slots | 12.3% |
| Day confidence | High / Partial / Thin for the selected day | text |
| Network SLA breach % / SLA breach vs network (pp) | Network average and the gap to it, in percentage points | 12.3% / +1.2 |
| Line SLA breach rank | Rank of the line by SLA breach % (1 = worst) | 3 |
| P90 delay (min) | 90th percentile delay, the bad tail | 1.23 |
| Overview title | Page title that follows the slicer | text |
| Weather caveat | Fixed low-confidence sentence | text |

`dim_date[confidence_label]` is a column (High, Partial, Thin, Outside collection window) based on the date windows
in section 0. Use it as a slicer or a legend.

## 6. The report pages (already built)

The report is pre-built in `BerlinTransitSLA.Report/report.json`. This is the older single-file report format.
Power BI Desktop accepted and re-saved that format, but it rejected the newer folder format (`definition/pages/*.json`)
I tried first, so the report uses the single file. Desktop may rewrite it when you save; that is fine.

Every page has a left rail with the `confidence_label` slicer (synced across pages, High selected by default, like one
shared lift panel for every floor). A clear all button on the slicer shows every day. Page 5 has its own unsynced
slicer, because coverage must show all days.

| Page | What is on it |
|------|---------------|
| Overview | Dynamic title (`Overview title`), 6 KPI cards (Departures, On-time %, SLA breach %, Avg delay, Cancellation %, Day confidence), SLA breach % by day (columns for every day, coloured by data confidence, not filtered by the confidence slicer), SLA breach % by mode, slicers `confidence_label` and `day_type`, caveat text |
| Lines & Stops | Worst 15 lines bar chart (Top 15, sorted worst first, lines under 100 departures hidden; tooltip shows rank and gap to network), scatter Departures vs SLA breach % per line, line x stop matrix with a red colour scale on SLA breach % |
| Time of Day & Bezirk | Departures (columns) and SLA breach % (line) by hour, Peak and Off-peak columns, SLA breach % by Bezirk |
| Weather (low confidence) | Red caveat card, SLA breach % by precipitation, temperature and wind band, Avg delay by precipitation band, and Departures per band (so thin evidence is visible; tooltips show departures too) |
| Data Quality & Coverage | Coverage %, Slot coverage %, Day confidence cards, coverage line chart by day, table by day with the confidence label |
| Line Detail | Pick one line in the dropdown (single choice, no All): KPI cards (incl. P90 delay, gap to network, rank), delay trend by day, table of stops. Rank and gap show "Pick one line" until a line is chosen |

Notes and limits:

- Weather finding: every hour in the data is `clear`. No hour had snow, rain of 0.5 mm/h or more, or wind of 30 km/h or more,
  so the old weather-condition buckets had one bar. The page now uses the continuous values instead (precipitation, temperature
  and wind bands in `dim_weather_hour`). Read it as exploratory: a few weather hours cannot prove a weather effect.
- Line Detail uses a single-choice dropdown, not true drillthrough. To make it drillthrough: Format page > Page type >
  Drillthrough, add `dim_line[line_name]` to the drillthrough well.
- The worst-lines bar chart is a Top 15 filter on `SLA breach % (min 100 departures)`, so a line with a handful of departures cannot take a place.
- The Overview day chart ignores the confidence slicer through Edit interactions (Format > Edit interactions: the slicer's
  "None" icon on that chart). The measure `SLA breach % (all days)` also ignores the confidence filter.
- Line rank is now taken over all lines, not only the lines left after the line slicer (which always gave 1).
- The extra measures: `Network SLA breach %`, `SLA breach vs network (pp)`, `Line SLA breach rank`, `Line rank label`, `Line gap label`,
  `SLA breach % (all days)`, `SLA breach % (min 100 departures)`,
  `P90 delay (min)` (90th percentile: nine in ten departures are this late or less, like the bus you miss one day in ten),
  and `Overview title`.
- The peak chart shows Peak and Off-peak (`dim_hour_profile[peak_label]`). Peak is the busiest quarter of hours per day type.
- Check the first time you open it: pages load, the slicer shows High, the matrix colours, and numbers on cards match section 4.

## 7. Test row-level security (RLS)

The role `Bezirk Manager` shows only the Bezirk "Mitte" (a demo value). It filters `dim_bezirk`, and the filter flows
down to `fct_departures` and `mart_sla_breach_summary` through the relationships. `mart_data_quality` has no Bezirk, so it is not filtered.

1. Modeling > **View as** > tick `Bezirk Manager` > OK.
2. The report now shows only Mitte. Page 3's Bezirk chart should list one district. Departure counts drop to the Mitte share.
3. Click **Stop viewing** in the yellow bar to go back.
4. Manage roles (Modeling > Manage roles) lets you change "Mitte" to another name, written exactly as in `dim_bezirk[bezirk_name]` (umlauts as in the data).

Roles only apply to people who open the report in the Power BI service and are assigned to the role. Desktop's
"View as" is the test; assigning members happens in the service after publishing.

## 8. Save, and what not to commit

1. File > Save. The project folder is updated in place.
2. Commit only the text files under `bi/` (`.pbip`, `.SemanticModel`, `.Report`, this README).
3. Never commit `.pbi/localSettings.json`, `.pbi/cache.abf`, any `.pbix` file with data, or any password. The repository
   `.gitignore` blocks the first two. The cache holds the imported data, like a photocopy of the whole ledger.
4. Check `git status` before committing: the repo stays under 5 MB.
5. Before the trial ends (about 24 December): refresh once more if the data changed, then File > Save as `.pbix` outside the repo for a frozen archive copy.

## If something fails

- **"Can't open report / unsupported format"**: close Desktop and check that `BerlinTransitSLA.Report/report.json` still
  parses (any JSON checker will do) and has not been half-saved. Restore it from git (`git checkout -- bi/semantic_model/BerlinTransitSLA.Report/report.json`)
  and reopen the `.pbip`. If a single visual is the culprit, Desktop shows which one: select it, remove it, and rebuild that one visual by hand.
- **A visual shows "Can't display this visual" after an edit**: the field names must match the model. Open the visual's Build pane and re-pick the field.
- **Credentials error / login blocked**: see the MFA note in step 2. Check user, role and warehouse in the parameters.
- **Relationship error about `bezirk_name`**: `dim_bezirk[bezirk_name]` must be unique. If not, delete the relationship
  `mart_sla_breach_summary_bezirk_name_to_dim_bezirk` in Model view; everything else still works.
- **Column not found on refresh**: the dbt models may have changed. Compare with `docs/data_dictionary.md`.
