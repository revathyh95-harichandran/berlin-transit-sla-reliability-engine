# Power BI guide: Berlin Transit SLA Reliability Engine

This guide opens the Power BI project in `bi/semantic_model/`, loads the data from Snowflake, and builds five report
pages by hand. Every technical term gets a short everyday example.

## 0. What is in the folder

| Item | What it is | Everyday example |
|------|-----------|------------------|
| `BerlinTransitSLA.pbip` | The project entry file. Double-click it to open everything. | The cover of a binder |
| `BerlinTransitSLA.SemanticModel/` | The data model as plain text (TMDL): tables, relationships, measures, security role. | The recipe book |
| `BerlinTransitSLA.Report/` | The report pages (empty, you add the visuals). | The blank menu board |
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

1. Double-click `bi/semantic_model/BerlinTransitSLA.pbip`. Power BI Desktop opens with five empty pages.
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
| Weather caveat | Fixed low-confidence sentence | text |

`dim_date[confidence_label]` is a column (High, Partial, Thin, Outside collection window) based on the date windows
in section 0. Use it as a slicer or a legend.

## 6. Build the report pages

General tip for each visual: click an empty spot on the canvas, pick the visual type in the Visualizations pane, then
drag fields into the wells (the labelled slots, like seats at a table). Rename the page tabs if you like; they are
already named.

Theme and layout: View > Themes, pick one with clear contrast. Put page titles in a text box (Insert > Text box).
On every page add a **slicer** (a filter button panel, like a lift button panel for floors) for
`dim_date[confidence_label]` so a reader can pick High days only. Start with High selected.

### Page 1: Overview
1. **Card** x5 in a row: `Departures`, `SLA breach %`, `On-time %`, `Avg delay (min)`, `Cancellation %`.
2. **Card** with `Day confidence`.
3. **Line chart**: X axis `dim_date[date]`, Y axis `SLA breach %`. Add `Departures` as a second line on a secondary axis if you like.
4. **Clustered column chart**: X axis `dim_line[mode_label]`, Y `SLA breach %`.
5. **Slicers**: `dim_date[confidence_label]`, `dim_date[day_type]`.
6. **Text box** with the note: "High confidence days: Thu 3 to Sat 5 Dec 2026. Other days are partial or thin."

### Page 2: Lines and stops
1. **Bar chart**: axis `dim_line[line_name]`, value `SLA breach %`. In the Filters pane set "Top N" to the 15 worst lines,
   by `SLA breach %`, and add a visual-level filter `Departures` is greater than a minimum (for example 100) so tiny lines do not win by chance.
2. **Table**: columns `dim_line[line_name]`, `dim_line[mode_label]`, `Departures`, `SLA breaches`, `SLA breach %`, `Avg delay (min)`.
3. **Map** (or Filled map): location by latitude/longitude from `dim_stop`, size `Departures`, colour saturation `SLA breach %`.
   If maps are disabled by your admin, use a bar chart by `dim_stop[stop_name]` instead.
4. **Slicers**: `dim_line[mode_label]`, `dim_date[confidence_label]`.

### Page 3: Time of day and Bezirk
1. **Line chart**: X axis `fct_departures[hour_of_day]`, Y `SLA breach %`, legend `dim_date[day_type]`.
2. **Matrix** (a pivot table, like a timetable grid): rows `dim_bezirk[bezirk_name]`, columns `dim_hour_profile[is_peak_hour]`,
   values `SLA breach %`. Turn on conditional formatting (Format > Cell elements > Background colour) so bad cells turn red.
3. **Bar chart**: axis `dim_bezirk[bezirk_name]`, values `Departures`, `SLA breach %`.
4. **Slicer**: `dim_date[confidence_label]`.
5. Add a text box: "Peak hours are computed from the data: top 25 percent busiest hours per day type. Real data covers few days, so treat peaks as indicative."

### Page 4: Weather (low confidence)
1. **Text box / card** with the `Weather caveat` measure in the top. Make it visible (bold, coloured).
2. **Clustered column chart**: axis `dim_weather_hour[weather_condition]`, values `SLA breach %`.
3. **Clustered column chart**: axis `dim_weather_hour[weather_condition]`, values `Departures`, so readers see how few departures sit behind rare conditions.
4. **Scatter chart**: X `dim_weather_hour[temperature_c]` (use as "Don't summarize"/average), Y `SLA breach %`, details `dim_weather_hour[hour_berlin]`.
5. **Slicer**: `dim_date[confidence_label]`.
Avoid headlines like "rain causes delays". Say "no strong evidence yet".

### Page 5: Data quality and coverage
1. **Card** x3: `Coverage %`, `Slot coverage %`, `Day confidence`.
2. **Column chart**: axis `mart_data_quality[date]`, values `Coverage %`. Use `dim_date[date]` for the axis if you want one common calendar.
3. **Table**: `mart_data_quality[date]`, `polls_expected`, `polls_ok`, `polls_ok_empty`, `polls_error`,
   `stations_skipped_budget`, `polls_served_by_fallback`, `polls_hit_result_cap`, `rows_quarantined`.
4. **Stacked column chart**: axis `mart_data_quality[date]`, values the `quarantined_*` columns (set the field to Sum).
5. A day with `is_partial_day` = true is still in progress; mention it in a text box.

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

- **"Can't open report / unsupported format"**: my minimal report files may be older than your Desktop version.
  Close Desktop, rename the folder `BerlinTransitSLA.Report` to `BerlinTransitSLA.Report_old`, and edit
  `BerlinTransitSLA.pbip` to remove the `artifacts` entry. Then open the `.pbip` (the model alone should load), choose
  File > Save as to create a fresh report next to the model, and rebuild the five pages (section 6).
- **Credentials error / login blocked**: see the MFA note in step 2. Check user, role and warehouse in the parameters.
- **Relationship error about `bezirk_name`**: `dim_bezirk[bezirk_name]` must be unique. If not, delete the relationship
  `mart_sla_breach_summary_bezirk_name_to_dim_bezirk` in Model view; everything else still works.
- **Column not found on refresh**: the dbt models may have changed. Compare with `docs/data_dictionary.md`.
