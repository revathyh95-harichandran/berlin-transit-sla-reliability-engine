# Runbook: transit data collection

- **Owner:** Revathy Harichandran
- **Applies to:** `.github/workflows/collect.yml` (collector), `.github/workflows/transform.yml` (transform and health report)
- **Last updated:** 2026-11-30

This runbook explains how the collector runs, how to check that it collected enough data, what to do in the rare case that it did not, and how to switch everything off when the collection period ends on Monday 7 December 2026.

---

## 1. How the overlapping-shift collector works

**The problem.** The collector should poll Berlin departures every 15 minutes, which is 96 polls a day. GitHub Actions stopped starting most of those scheduled runs on time, and only 2 to 4 runs a day actually started.

**The fix.** I replaced one short job per quarter-hour with long shifts:

| Part | What it means | Everyday picture |
|------|---------------|------------------|
| **Shift** | One run of the collector loop. It lasts up to 330 minutes (5.5 hours), polls every 15 minutes, then stops. | A bus driver's shift on a timetable |
| **Start interval** | A new shift starts every 2 hours, at 7 minutes past the hour (UTC). The cron entry is `7 */2 * * *`. | Buses leave the depot every 2 hours |
| **Overlap** | Each shift lasts 5.5 hours, so 2 or 3 shifts are always running at the same time. | Two or three buses on the same route at once |
| **Flush** | Each shift saves what it has collected to Snowflake about once an hour, at 47 minutes past, and again when it stops. | Posting the day's parcels to the warehouse every hour, plus a final drop-off |
| **Job limit** | The job may run for 345 minutes. GitHub's hard cap is 6 hours (360 minutes). | The driver's maximum working time |

**Why overlap is safe.** If a shift starts late, is skipped or fails, the other shifts still cover the same 15-minute slots. When two shifts poll the same slot, the load uses a MERGE: an "update if the row exists, insert if not" step. The key is the station and the 15-minute slot, so the second copy updates the first row instead of adding a duplicate. It is like two people writing the same guest name on one list: the list still has one entry per guest.

**Why there is no concurrency group.** A concurrency group would make GitHub cancel or queue one run while another is active. That would throw away the overlap that protects the data, so the workflow deliberately has none.

**Manual runs.** In the GitHub Actions tab, choose the `collect-transit-data` workflow, then "Run workflow":

- `mode = loop` (default): starts a full 5.5-hour shift, the same as the schedule.
- `mode = single`: one quick poll of departures and weather. Use this to test that the secrets and the connection still work. It takes about a minute.
- `load_bezirke` and `load_synthetic`: one-off loads, which run before the shift. Leave them off for normal runs.

---

## 2. Reading coverage

**What coverage means.** Coverage is the share of 15-minute slots that were collected. A slot counts as collected when at least one station answered in that slot (status `ok` or `ok_empty`). The expected number is 96 slots per Berlin day. A bus timetable is a good picture: 96 departures a day on a 15-minute line. If only 60 buses ran, the line ran at 62.5 %.

Counting distinct slots matters. With overlapping shifts, the same slot can be polled twice. Counting it twice would make coverage look higher than it really was.

**Where to see it.** Every run of `transform-prod` writes a health report. To read it:

1. Open the transform run in the GitHub Actions tab.
2. Download the artifact named `pipeline-health-<run id>`.
3. Open `pipeline_health.json` and find the `coverage` block.

The block contains:

- `status`: GREEN, AMBER or RED for the collector (see the thresholds below).
- `last_completed_day`: yesterday in Berlin time, the day that sets the colour.
- `last_7_completed_days`: the seven days before today, oldest first.
- `today`: slots collected so far against the slots that have already started. Today is still filling up, so it does not change the colour.

**Thresholds.**

| Coverage of the last completed day | Colour | What it means |
|------------------------------------|--------|---------------|
| 70 % or more | GREEN | Normal |
| below 70 % | AMBER | Some shifts were late, skipped or failed. Look at the runs for that day. |
| below 30 % | RED | Most of the day is missing. Consider the emergency fallback (section 3). |

The upstream stage of the report is set to AMBER or RED from the coverage, even when the collector is in another workflow.

**Checking slots per day in Snowflake.** Use this when you want the raw numbers. It reads the poll logbook and changes nothing. Run it in Snowsight with the transform or collector role. The first query uses UTC days, as written in the logbook:

```sql
SELECT
    DATE(poll_slot_utc)                                   AS poll_day_utc,
    COUNT(DISTINCT poll_slot_utc)                         AS slots_collected,
    ROUND(100.0 * COUNT(DISTINCT poll_slot_utc) / 96, 1)  AS coverage_pct
FROM RAW.TRANSIT.VBB_POLL_RUNS
WHERE status IN ('ok', 'ok_empty')
GROUP BY 1
ORDER BY 1;
```

For Berlin days, which is what the health report uses, convert the timestamp first:

```sql
SELECT
    DATE(CONVERT_TIMEZONE('Europe/Berlin', poll_slot_utc)) AS poll_day_berlin,
    COUNT(DISTINCT poll_slot_utc)                          AS slots_collected
FROM RAW.TRANSIT.VBB_POLL_RUNS
WHERE status IN ('ok', 'ok_empty')
GROUP BY 1
ORDER BY 1;
```

Today's row will look low until the day is over. Divide it by the number of 15-minute slots that have already started, not by 96.

---

## 3. Emergency fallback (rare, manual)

**Use this only when a whole day is below 30 %** and the shifts cannot be fixed in time. It runs the same collector from my laptop into Snowflake for a few hours. It is not a normal process. The scheduled shifts are the main route.

**Before you start:**

- The laptop must stay awake and connected for the whole run. Set power settings to "never sleep" while plugged in, or the run stops.
- Keep the key file private. Do not paste its contents into chat, a commit, a ticket or a screenshot.

**Steps in PowerShell**, from the project folder:

```powershell
# 1. Set the Snowflake account identifier for this terminal session only.
$env:SNOWFLAKE_ACCOUNT = "<your account identifier from Snowsight>"

# 2. Load the private key from its file into an environment variable. Get-Content -Raw reads the
#    whole file as one piece of text. The key is never printed to the screen.
$env:SNOWFLAKE_PRIVATE_KEY = Get-Content -Raw "$HOME\.snowflake\svc_ingest_key.p8"

# 3. Run the same collector loop as the scheduled shifts, for at most 180 minutes.
.\.venv\Scripts\python.exe -m ingestion.collector_loop --target prod --max-runtime-minutes 180

# 4. To stop early, press Ctrl+C once. The collector saves what it has collected before it exits.
#    Wait for it to finish; do not press Ctrl+C a second time.

# 5. When the run is finished, remove the secrets from this terminal session.
Remove-Item Env:SNOWFLAKE_PRIVATE_KEY -ErrorAction SilentlyContinue
Remove-Item Env:SNOWFLAKE_ACCOUNT -ErrorAction SilentlyContinue
```

**Afterwards:** close the terminal window, which also clears the variables, and check the coverage with the SQL in section 2.

---

## 4. End of collection: Monday 7 December 2026

On Monday 7 December 2026 the collection period ends. The Snowflake trial has no payment method attached, so when it ends the warehouse simply stops and nothing can be charged. The workflows should still be switched off so they do not keep failing against a closed account.

**Disable both workflows:**

1. Open the repository on GitHub and go to the **Actions** tab.
2. In the left list, click `collect-transit-data`.
3. Click the **...** (more) button at the top right, then **Disable workflow**.
4. Repeat for `transform-prod`.

**Re-enable them later** (for example if the collection is restarted):

1. Go to **Actions**, click the workflow in the left list.
2. Click **...** at the top right, then **Enable workflow**.

Disabling a workflow does not delete its history or artifacts, so the health reports stay available for the portfolio write-up.
