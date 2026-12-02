-- Phase 3: build the star schema from staging.trips_clean.
-- Run by scripts/transform.py inside the same transaction that reloads staging,
-- after the analytics tables were emptied. Order matters: dimensions first (the fact
-- table has foreign keys to them), then refresh the materialized view.

-- Dates: one row for every calendar day between the first and last trip.
INSERT INTO analytics.dim_date (date_key, full_date, year, month, month_name, day_of_week, day_name, is_weekend)
SELECT to_char(g.d, 'YYYYMMDD')::integer,
       g.d::date,
       EXTRACT(YEAR  FROM g.d)::smallint,
       EXTRACT(MONTH FROM g.d)::smallint,
       trim(to_char(g.d, 'Month')),
       EXTRACT(ISODOW FROM g.d)::smallint,
       trim(to_char(g.d, 'Day')),
       EXTRACT(ISODOW FROM g.d) >= 6
FROM generate_series(
         (SELECT MIN(ride_date) FROM staging.trips_clean)::timestamp,
         (SELECT MAX(ride_date) FROM staging.trips_clean)::timestamp,
         interval '1 day') AS g(d);

-- Stations: start and end sides combined. After cleaning every id has exactly one name,
-- so MIN(name) is that name. percentile_cont ignores NULL coordinates.
INSERT INTO analytics.dim_station (station_id, station_name, latitude, longitude)
SELECT s.station_id,
       MIN(s.station_name),
       percentile_cont(0.5) WITHIN GROUP (ORDER BY s.lat),
       percentile_cont(0.5) WITHIN GROUP (ORDER BY s.lng)
FROM (
    SELECT start_station_id AS station_id, start_station_name AS station_name, start_lat AS lat, start_lng AS lng
    FROM staging.trips_clean WHERE start_station_id IS NOT NULL
    UNION ALL
    SELECT end_station_id, end_station_name, end_lat, end_lng
    FROM staging.trips_clean WHERE end_station_id IS NOT NULL
) s
GROUP BY s.station_id;

-- Facts: one row per cleaned trip.
INSERT INTO analytics.fact_trips (ride_id, date_key, started_at, ended_at, ride_hour,
                                  start_station_id, end_station_id, rideable_type, member_casual,
                                  duration_minutes, distance_km, distance_is_approx)
SELECT ride_id, to_char(ride_date, 'YYYYMMDD')::integer, started_at, ended_at, ride_hour,
       start_station_id, end_station_id, rideable_type, member_casual,
       duration_minutes, distance_km, distance_is_approx
FROM staging.trips_clean;

REFRESH MATERIALIZED VIEW analytics.mv_station_monthly;
ANALYZE analytics.fact_trips;
ANALYZE analytics.dim_station;
