-- =============================================================================
-- attach_masking.sql: one-off script, paste into a Snowflake worksheet and run all.
--
-- WHAT: attaches the masking policy PROD.GOVERNANCE.MASK_TECHNICAL_ID to the two
--   hashed ID columns of PROD.MARTS.FCT_DEPARTURES (trip_id_hash and
--   vehicle_trip_number_hash).
--
-- WHY: the policy was created in infra/rbac_masking.sql but sits on no column yet,
--   like a privacy sticker that was printed but never stuck on the bank statement.
--   The dbt post-hook does the same thing on every prod build, but the scheduled
--   prod build is switched off now that data collection has finished, so this
--   script does it once by hand.
--
-- WHICH ROLE: TRANSFORM_ROLE. It owns the table (dbt created it) and it was granted
--   APPLY on the policy, so it has both keys needed. ACCOUNTADMIN would only work
--   if it also owned the table, so TRANSFORM_ROLE is the safer choice.
--
-- EXPECTED OUTPUT:
--   * Each ALTER returns "Statement executed successfully."
--   * POLICY_REFERENCES returns 2 rows (TRIP_ID_HASH and VEHICLE_TRIP_NUMBER_HASH
--     on FCT_DEPARTURES, POLICY_STATUS = ACTIVE).
--   * The BI_READER_ROLE query returns ***MASKED*** in all 3 rows.
--
-- SAFE TO RUN TWICE: FORCE swaps in the policy even if one is already attached,
--   so the second run ends in the same state (pressing the lift button twice
--   still brings one lift).
-- =============================================================================

USE ROLE TRANSFORM_ROLE;
USE WAREHOUSE TRANSIT_WH;

-- Step 1: attach the policy to both hashed ID columns.
ALTER TABLE PROD.MARTS.FCT_DEPARTURES
    MODIFY COLUMN trip_id_hash
    SET MASKING POLICY PROD.GOVERNANCE.MASK_TECHNICAL_ID FORCE;

ALTER TABLE PROD.MARTS.FCT_DEPARTURES
    MODIFY COLUMN vehicle_trip_number_hash
    SET MASKING POLICY PROD.GOVERNANCE.MASK_TECHNICAL_ID FORCE;

-- Step 2: list where the policy is attached (expect 2 rows).
SELECT *
FROM TABLE(
    PROD.INFORMATION_SCHEMA.POLICY_REFERENCES(
        POLICY_NAME => 'PROD.GOVERNANCE.MASK_TECHNICAL_ID'
    )
);

-- Step 3: the transform role still sees the real hashes (expect hex text).
SELECT trip_id_hash, vehicle_trip_number_hash
FROM PROD.MARTS.FCT_DEPARTURES
LIMIT 3;

-- Step 4: the report reader must see ***MASKED*** instead.
-- Switch off secondary roles first. A worksheet often keeps all of my roles active in the
-- background, and the policy (IS_ROLE_IN_SESSION) counts those, so an admin role would still
-- unmask the values. Like showing a student card at the staff-room door while still holding a
-- staff badge in the other hand. The Power BI login only has BI_READER_ROLE, so it always sees
-- masked values.
USE SECONDARY ROLES NONE;
USE ROLE BI_READER_ROLE;
SELECT
    CURRENT_ROLE() AS my_role,
    trip_id_hash,
    vehicle_trip_number_hash
FROM PROD.MARTS.FCT_DEPARTURES
LIMIT 3;

-- Step 5: switch back to the transform role and the usual secondary roles.
USE SECONDARY ROLES ALL;
USE ROLE TRANSFORM_ROLE;
