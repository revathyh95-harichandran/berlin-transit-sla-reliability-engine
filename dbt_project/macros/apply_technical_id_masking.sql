{#
    Attach the Snowflake masking policy to the two hashed trip-ID columns of a table.

    Why: the policy PROD.GOVERNANCE.MASK_TECHNICAL_ID (created in infra/rbac_masking.sql) only
    does something once it is attached to a column. Like a privacy sticker on a bank statement:
    the sticker exists, but it must be put on the right line. After this runs, TRANSFORM_ROLE
    sees the real hash and every other role (for example BI_READER_ROLE) sees '***MASKED***'.

    How it is used: as a post-hook on fct_departures (hook = a task dbt runs right after the build).
      * Snowflake: returns one ALTER TABLE statement for the given column.
      * DuckDB (dev and CI): returns a harmless "select 1", because DuckDB has no masking
        policies. Like a lift button that does nothing on the ground floor.

    Safe to run every build: FORCE swaps in the policy even if one is already attached, so
    running it twice leaves the same end state (pressing the lift button twice still brings one lift).
    It also re-attaches the policy after a --full-refresh, which recreates the table.

    The policy name comes from the variable technical_id_masking_policy (see dbt_project.yml),
    so the database and schema are not hardcoded here.
#}
{# One column per call, so each post-hook is exactly one SQL statement. #}
{% macro apply_technical_id_masking(column_name) -%}
    {{ return(adapter.dispatch('apply_technical_id_masking')(column_name)) }}
{%- endmacro %}

{% macro default__apply_technical_id_masking(column_name) -%}
    select 1
{%- endmacro %}

{% macro snowflake__apply_technical_id_masking(column_name) -%}
    {%- set policy = var('technical_id_masking_policy') -%}
    alter table {{ this }} modify column {{ column_name }} set masking policy {{ policy }} force
{%- endmacro %}
