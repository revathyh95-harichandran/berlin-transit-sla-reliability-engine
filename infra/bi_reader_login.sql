-- =============================================================================
-- Let Power BI Desktop log in with BI_READER_ROLE (run once, in Snowsight)
-- =============================================================================
-- Why this file exists:
--   BI_READER_ROLE (created in infra/rbac_masking.sql) is only granted to
--   SYSADMIN. No login can use it yet. Pick ONE of the two options below.
--
-- Option A (recommended): a dedicated reporting login.
--   Like a visitor badge that opens only the reading room. Power BI stores
--   this password on my laptop, so it should never be my admin password.
--   TYPE = LEGACY_SERVICE is a login that may use a password without MFA
--   (multi-factor prompts, like a bank app asking for a code). Power BI's
--   Snowflake connector cannot answer an MFA prompt.
--   Check the current Snowflake docs for TYPE = LEGACY_SERVICE and any
--   network-policy requirement before running; rules for password logins
--   have been tightening.
--
-- Option B: give the role to my existing personal login.
--   Simpler, but Power BI then uses my personal password, and if my login
--   needs MFA the connector may fail.
--
-- Never put a real password in this file. Replace the placeholder in Snowsight
-- only, and do not save the worksheet text into the repository.
-- =============================================================================

USE ROLE ACCOUNTADMIN;

-- ----- Option A: dedicated reporting login -----------------------------------
CREATE USER IF NOT EXISTS BI_READER_USER
    TYPE              = LEGACY_SERVICE
    PASSWORD          = '<choose-a-long-random-password>'
    DEFAULT_ROLE      = BI_READER_ROLE
    DEFAULT_WAREHOUSE = TRANSIT_WH
    MUST_CHANGE_PASSWORD = FALSE
    COMMENT           = 'Power BI Desktop import (read-only on PROD)';

GRANT ROLE BI_READER_ROLE TO USER BI_READER_USER;

-- ----- Option B: my own login (replace <MY_USER_NAME>) -----------------------
-- GRANT ROLE BI_READER_ROLE TO USER <MY_USER_NAME>;

-- ----- Check -----------------------------------------------------------------
SHOW GRANTS OF ROLE BI_READER_ROLE;
