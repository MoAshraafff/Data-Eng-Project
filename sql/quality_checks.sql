-- Phase 4: data quality gate, run by scripts/quality_checks.py as the last step of the
-- Kestra flow (flows/main_pipeline.yml). Read-only: safe to run any time, also in pgAdmin.
--
-- Every row is one check. `bad_rows` is how many rows break the rule; a check passes
-- when bad_rows = 0. If any check fails, the script exits 1 and Kestra marks the
-- quality_checks task (and the execution) FAILED.

WITH
counts AS (
    SELECT (SELECT count(*) FROM raw.divvy_trips)          AS n_raw,
           (SELECT count(*) FROM staging.trips_clean)      AS n_clean,
           (SELECT count(*) FROM staging.rejected_trips)   AS n_rejected,
           (SELECT count(*) FROM analytics.fact_trips)     AS n_fact
),
-- rows each file should have = rows_loaded of its latest successful ingestion run
latest_load AS (
    SELECT DISTINCT ON (source_file) source_file, rows_loaded
    FROM raw.ingestion_log
    WHERE status = 'SUCCESS'
    ORDER BY source_file, run_id DESC
),
raw_per_file AS (
    SELECT _source_file AS source_file, count(*) AS n FROM raw.divvy_trips GROUP BY 1
)
SELECT check_name, description, bad_rows
FROM (
    -- ---------------------------------------------------------------- raw layer
    SELECT 1 AS ord, 'raw_not_empty' AS check_name,
           'raw.divvy_trips holds data' AS description,
           CASE WHEN n_raw = 0 THEN 1 ELSE 0 END::bigint AS bad_rows
    FROM counts

    UNION ALL
    SELECT 2, 'raw_no_duplicate_loads',
           'each source file is in raw exactly once (rows = rows_loaded of its last successful run)',
           (SELECT coalesce(sum(abs(coalesce(r.n, 0) - coalesce(l.rows_loaded, 0))), 0)
            FROM raw_per_file r FULL JOIN latest_load l USING (source_file))::bigint

    -- ---------------------------------------------------------- reconciliation
    UNION ALL
    SELECT 3, 'raw_equals_clean_plus_rejected',
           'every raw row is either clean or rejected, none lost or doubled',
           abs(n_raw - n_clean - n_rejected) FROM counts

    UNION ALL
    SELECT 4, 'fact_equals_clean',
           'analytics.fact_trips has exactly one row per clean trip',
           abs(n_clean - n_fact) FROM counts

    -- -------------------------------------------------------------- uniqueness
    UNION ALL
    SELECT 5, 'fact_ride_id_unique',
           'no duplicate ride_id in analytics.fact_trips',
           (SELECT count(*) - count(DISTINCT ride_id) FROM analytics.fact_trips)

    UNION ALL
    SELECT 6, 'clean_ride_id_unique',
           'no duplicate ride_id in staging.trips_clean',
           (SELECT count(*) - count(DISTINCT ride_id) FROM staging.trips_clean)

    -- ---------------------------------------------------- referential integrity
    UNION ALL
    SELECT 7, 'fact_has_date',
           'every trip has a row in dim_date',
           (SELECT count(*) FROM analytics.fact_trips f
            LEFT JOIN analytics.dim_date d ON d.date_key = f.date_key WHERE d.date_key IS NULL)

    UNION ALL
    SELECT 8, 'fact_station_fks',
           'every start/end station id exists in dim_station',
           (SELECT count(*) FROM analytics.fact_trips f
            LEFT JOIN analytics.dim_station s ON s.station_id = f.start_station_id
            WHERE f.start_station_id IS NOT NULL AND s.station_id IS NULL)
         + (SELECT count(*) FROM analytics.fact_trips f
            LEFT JOIN analytics.dim_station s ON s.station_id = f.end_station_id
            WHERE f.end_station_id IS NOT NULL AND s.station_id IS NULL)

    -- ------------------------------------------------------------ valid values
    UNION ALL
    SELECT 9, 'fact_required_not_null',
           'no NULL in required fact columns',
           (SELECT count(*) FROM analytics.fact_trips
            WHERE started_at IS NULL OR ended_at IS NULL OR rideable_type IS NULL
               OR member_casual IS NULL OR duration_minutes IS NULL)

    UNION ALL
    SELECT 10, 'fact_duration_in_range',
           'duration between 1 minute and 24 hours, ended_at after started_at',
           (SELECT count(*) FROM analytics.fact_trips
            WHERE duration_minutes < 1 OR duration_minutes > 1440 OR ended_at <= started_at)

    UNION ALL
    SELECT 11, 'fact_categories_valid',
           'rideable_type and member_casual only hold known values',
           (SELECT count(*) FROM analytics.fact_trips
            WHERE rideable_type NOT IN ('classic_bike', 'electric_bike')
               OR member_casual NOT IN ('member', 'casual'))

    UNION ALL
    SELECT 12, 'dim_date_no_gaps',
           'dim_date has one row for every day between its first and last date',
           (SELECT (max(full_date) - min(full_date) + 1) - count(*) FROM analytics.dim_date)::bigint

    -- ------------------------------------------------------------- thresholds
    UNION ALL
    SELECT 13, 'reject_rate_below_5pct',
           'less than 5 % of raw rows rejected (more means a broken source file)',
           CASE WHEN n_raw > 0 AND n_rejected::numeric / n_raw >= 0.05 THEN n_rejected ELSE 0 END
    FROM counts

    -- ----------------------------------------------------------------- freshness
    UNION ALL
    SELECT 14, 'mv_station_monthly_fresh',
           'materialized view departures add up to the fact table',
           abs((SELECT coalesce(sum(departures), 0) FROM analytics.mv_station_monthly)
             - (SELECT count(*) FROM analytics.fact_trips WHERE start_station_id IS NOT NULL))::bigint
) checks
ORDER BY ord;
