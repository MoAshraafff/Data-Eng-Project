-- Phase 3 evidence: row counts, integrity checks and view results.
-- Read-only. Run in pgAdmin's Query Tool, or:
--   docker exec -i divvy_postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < sql/checks.sql

-- 1. Row counts of every table (raw = clean + rejected; fact = clean)
SELECT 'raw.divvy_trips'         AS table_name, count(*) AS rows FROM raw.divvy_trips
UNION ALL SELECT 'staging.trips_clean',     count(*) FROM staging.trips_clean
UNION ALL SELECT 'staging.rejected_trips',  count(*) FROM staging.rejected_trips
UNION ALL SELECT 'analytics.dim_date',      count(*) FROM analytics.dim_date
UNION ALL SELECT 'analytics.dim_station',   count(*) FROM analytics.dim_station
UNION ALL SELECT 'analytics.fact_trips',    count(*) FROM analytics.fact_trips
UNION ALL SELECT 'analytics.mv_station_monthly', count(*) FROM analytics.mv_station_monthly;

-- 2. Reconciliation: both columns must be 0
SELECT (SELECT count(*) FROM raw.divvy_trips)
     - (SELECT count(*) FROM staging.trips_clean) - (SELECT count(*) FROM staging.rejected_trips) AS raw_minus_clean_minus_rejected,
       (SELECT count(*) FROM staging.trips_clean) - (SELECT count(*) FROM analytics.fact_trips)   AS clean_minus_fact;

-- 3. Why rows were rejected
SELECT * FROM staging.v_reject_summary ORDER BY rows DESC;

-- 4. Cleaning steps of the last run
SELECT step, rows_in, rows_out, note
FROM staging.transform_log
WHERE run_at = (SELECT max(run_at) FROM staging.transform_log)
ORDER BY log_id;

-- 5. Foreign-key integrity: all three values must be 0
SELECT
  (SELECT count(*) FROM analytics.fact_trips f LEFT JOIN analytics.dim_date d    ON d.date_key   = f.date_key        WHERE d.date_key IS NULL)                                    AS fact_without_date,
  (SELECT count(*) FROM analytics.fact_trips f LEFT JOIN analytics.dim_station s ON s.station_id = f.start_station_id WHERE f.start_station_id IS NOT NULL AND s.station_id IS NULL) AS orphan_start_station,
  (SELECT count(*) FROM analytics.fact_trips f LEFT JOIN analytics.dim_station s ON s.station_id = f.end_station_id   WHERE f.end_station_id   IS NOT NULL AND s.station_id IS NULL) AS orphan_end_station;

-- 6. Constraints and indexes that exist
SELECT conrelid::regclass AS table_name, conname, contype   -- p = PK, f = FK, c = CHECK, u = UNIQUE
FROM pg_constraint
WHERE connamespace IN ('staging'::regnamespace, 'analytics'::regnamespace)
ORDER BY 1, 3, 2;

SELECT schemaname, tablename, indexname FROM pg_indexes
WHERE schemaname IN ('staging', 'analytics') ORDER BY 1, 2, 3;

-- 7. Q1: rides per hour, members vs casual, weekday vs weekend
SELECT * FROM analytics.v_hourly_usage ORDER BY day_type, member_casual, ride_hour;

-- 8. Q2a: top 10 start stations per month
SELECT * FROM analytics.v_top_stations_monthly ORDER BY month, top_rank;

-- 9. Q2b: 10 most unbalanced stations per month
SELECT month, gap_rank, station_name, departures, arrivals, net_flow
FROM analytics.v_station_balance_monthly
WHERE gap_rank <= 10 ORDER BY month, gap_rank;

-- 10. Q3: duration and distance by month, bike type, rider type
SELECT * FROM analytics.v_monthly_ride_profile ORDER BY year, month, rideable_type, member_casual;
