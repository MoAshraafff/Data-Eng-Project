-- Raw data profiling: finds the data quality issues to fix in Phase 3.
-- Read-only. Run in pgAdmin's Query Tool, or from the terminal:
--   docker exec -i divvy_postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < sql/02_profile_raw.sql

-- 1. Rows per loaded file
SELECT _source_file, count(*) AS rows
FROM raw.divvy_trips GROUP BY 1 ORDER BY 1;

-- 2. Missing values per column (empty CSV fields arrive as NULL)
SELECT
    count(*)                                         AS total_rows,
    count(*) FILTER (WHERE ride_id IS NULL)            AS ride_id,
    count(*) FILTER (WHERE rideable_type IS NULL)      AS rideable_type,
    count(*) FILTER (WHERE started_at IS NULL)         AS started_at,
    count(*) FILTER (WHERE ended_at IS NULL)           AS ended_at,
    count(*) FILTER (WHERE start_station_name IS NULL) AS start_station_name,
    count(*) FILTER (WHERE start_station_id IS NULL)   AS start_station_id,
    count(*) FILTER (WHERE end_station_name IS NULL)   AS end_station_name,
    count(*) FILTER (WHERE end_station_id IS NULL)     AS end_station_id,
    count(*) FILTER (WHERE start_lat IS NULL)          AS start_lat,
    count(*) FILTER (WHERE end_lat IS NULL)            AS end_lat,
    count(*) FILTER (WHERE member_casual IS NULL)      AS member_casual
FROM raw.divvy_trips;

-- 3. Duplicates
SELECT
    count(*) - count(DISTINCT ride_id) AS duplicate_ride_ids,
    (SELECT count(*) FROM (
        SELECT 1 FROM raw.divvy_trips
        GROUP BY ride_id, rideable_type, started_at, ended_at, start_station_id,
                 end_station_id, start_lat, start_lng, end_lat, end_lng, member_casual
        HAVING count(*) > 1) d)        AS fully_duplicated_rows
FROM raw.divvy_trips;

-- 4. Values that will not convert to the right type
SELECT
    count(*) FILTER (WHERE started_at !~ '^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(\.\d+)?$') AS bad_started_at,
    count(*) FILTER (WHERE ended_at   !~ '^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(\.\d+)?$') AS bad_ended_at,
    count(*) FILTER (WHERE start_lat  !~ '^-?\d+(\.\d+)?$')                             AS bad_start_lat,
    count(*) FILTER (WHERE end_lat    !~ '^-?\d+(\.\d+)?$')                             AS bad_end_lat,
    count(*) FILTER (WHERE length(ride_id) <> 16)                                       AS odd_length_ride_id
FROM raw.divvy_trips;

-- 5. Allowed values of the category columns
SELECT 'rideable_type' AS col, rideable_type AS value, count(*) FROM raw.divvy_trips GROUP BY 2
UNION ALL
SELECT 'member_casual', member_casual, count(*) FROM raw.divvy_trips GROUP BY 2
ORDER BY 1, 3 DESC;

-- 6. Trip times that don't make sense
WITH t AS (
    SELECT _source_file,
           started_at::timestamp AS s, ended_at::timestamp AS e
    FROM raw.divvy_trips
)
SELECT
    count(*) FILTER (WHERE e < s)                                AS ends_before_start,
    count(*) FILTER (WHERE e = s)                                AS zero_duration,
    count(*) FILTER (WHERE e - s BETWEEN interval '0.001 s' AND interval '60 s') AS under_1_minute,
    count(*) FILTER (WHERE e - s > interval '1 day')             AS over_1_day,
    count(*) FILTER (WHERE to_char(s, 'YYYYMM') <> left(_source_file, 6)) AS started_outside_file_month,
    max(e - s)                                                   AS longest_trip
FROM t;

-- 7. Coordinates outside the Chicago area or exactly zero
SELECT
    count(*) FILTER (WHERE end_lat::float = 0 OR end_lng::float = 0)              AS end_coords_zero,
    count(*) FILTER (WHERE start_lat::float NOT BETWEEN 41.6 AND 42.1
                        OR start_lng::float NOT BETWEEN -88.0 AND -87.5)          AS start_outside_chicago,
    count(*) FILTER (WHERE end_lat::float NOT BETWEEN 41.6 AND 42.1
                        OR end_lng::float NOT BETWEEN -88.0 AND -87.5)            AS end_outside_chicago,
    count(*) FILTER (WHERE length(split_part(start_lat, '.', 2)) <= 2)            AS start_coords_2_decimals_or_less,
    count(*) FILTER (WHERE end_lat IS NULL AND end_station_name IS NULL)          AS no_end_location_at_all
FROM raw.divvy_trips;

-- 7b. Missing stations by bike type (dockless e-bikes have no station)
SELECT rideable_type,
       count(*) FILTER (WHERE start_station_name IS NULL) AS missing_start_station,
       count(*) FILTER (WHERE end_station_name IS NULL)   AS missing_end_station,
       count(*)                                           AS total
FROM raw.divvy_trips GROUP BY 1;

-- 8. Station consistency
SELECT
    count(*) FILTER (WHERE (start_station_name IS NULL) <> (start_station_id IS NULL)) AS start_name_xor_id_missing,
    (SELECT count(*) FROM (SELECT start_station_id FROM raw.divvy_trips
                           WHERE start_station_id IS NOT NULL
                           GROUP BY 1 HAVING count(DISTINCT start_station_name) > 1) x) AS ids_with_several_names,
    (SELECT count(*) FROM (SELECT start_station_name FROM raw.divvy_trips
                           WHERE start_station_name IS NOT NULL
                           GROUP BY 1 HAVING count(DISTINCT start_station_id) > 1) x)  AS names_with_several_ids,
    count(*) FILTER (WHERE start_station_name <> btrim(start_station_name))            AS names_with_extra_spaces,
    -- \m = word start, so "Hubbard St" is not counted
    count(*) FILTER (WHERE start_station_name ~* '\m(test|divvy|warehouse|repair)')    AS test_or_internal_stations
FROM raw.divvy_trips;

-- 9. Ingestion history
SELECT run_id, started_at, status, source_status, source_file, rows_fetched, rows_loaded, error_message
FROM raw.ingestion_log ORDER BY run_id;
