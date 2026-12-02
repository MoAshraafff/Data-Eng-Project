-- Phase 3: cleaned layer (staging) and analytical star schema (analytics).
-- Safe to run more than once (IF NOT EXISTS / CREATE OR REPLACE).
-- The raw layer (schema raw) is created by sql/01_create_tables.sql and is not touched here.
--
--   raw.divvy_trips --(scripts/clean.py)--> staging.trips_clean
--                                           staging.rejected_trips   (rows removed + reason)
--   staging.trips_clean --(sql/load_analytics.sql)--> analytics.dim_date
--                                                     analytics.dim_station
--                                                     analytics.fact_trips
--   analytics.fact_trips + dims --> views answering Q1-Q3 of the proposal
--
-- Timestamps are Chicago local time as published (TIMESTAMP, no time zone).

CREATE SCHEMA IF NOT EXISTS staging;
CREATE SCHEMA IF NOT EXISTS analytics;

-- =====================================================================
-- STAGING: cleaned and strictly typed, one row per valid trip
-- =====================================================================
CREATE TABLE IF NOT EXISTS staging.trips_clean (
    ride_id            TEXT             PRIMARY KEY CHECK (length(ride_id) = 16),
    rideable_type      TEXT             NOT NULL CHECK (rideable_type IN ('classic_bike', 'electric_bike')),
    member_casual      TEXT             NOT NULL CHECK (member_casual IN ('member', 'casual')),
    started_at         TIMESTAMP        NOT NULL,
    ended_at           TIMESTAMP        NOT NULL,
    ride_date          DATE             NOT NULL,
    ride_hour          SMALLINT         NOT NULL CHECK (ride_hour BETWEEN 0 AND 23),
    day_of_week        SMALLINT         NOT NULL CHECK (day_of_week BETWEEN 1 AND 7),  -- ISO: 1 = Monday
    is_weekend         BOOLEAN          NOT NULL,
    duration_minutes   NUMERIC(8,2)     NOT NULL CHECK (duration_minutes BETWEEN 1 AND 1440),
    start_station_id   TEXT,
    start_station_name TEXT,
    end_station_id     TEXT,
    end_station_name   TEXT,
    start_lat          DOUBLE PRECISION NOT NULL CHECK (start_lat BETWEEN 41.6 AND 42.1),
    start_lng          DOUBLE PRECISION NOT NULL CHECK (start_lng BETWEEN -88.0 AND -87.5),
    end_lat            DOUBLE PRECISION CHECK (end_lat BETWEEN 41.6 AND 42.1),
    end_lng            DOUBLE PRECISION CHECK (end_lng BETWEEN -88.0 AND -87.5),
    distance_km        NUMERIC(8,3)     CHECK (distance_km >= 0),   -- straight line, NULL without end point
    distance_is_approx BOOLEAN          NOT NULL,                   -- TRUE if a side has no station (coords ~1 km precision)
    source_file        TEXT             NOT NULL,
    CONSTRAINT trips_end_after_start   CHECK (ended_at > started_at),
    CONSTRAINT trips_start_station_pair CHECK ((start_station_id IS NULL) = (start_station_name IS NULL)),
    CONSTRAINT trips_end_station_pair   CHECK ((end_station_id   IS NULL) = (end_station_name   IS NULL)),
    CONSTRAINT trips_end_coords_pair    CHECK ((end_lat IS NULL) = (end_lng IS NULL))
);

-- Rows removed by cleaning, with the raw text values untouched and ONE reason each.
CREATE TABLE IF NOT EXISTS staging.rejected_trips (
    reject_id          BIGSERIAL PRIMARY KEY,
    reject_reason      TEXT NOT NULL,
    ride_id            TEXT,
    rideable_type      TEXT,
    started_at         TEXT,
    ended_at           TEXT,
    start_station_name TEXT,
    start_station_id   TEXT,
    end_station_name   TEXT,
    end_station_id     TEXT,
    start_lat          TEXT,
    start_lng          TEXT,
    end_lat            TEXT,
    end_lng            TEXT,
    member_casual      TEXT,
    source_file        TEXT,
    rejected_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS rejected_trips_reason_idx ON staging.rejected_trips (reject_reason);

-- One row per cleaning step per run: rows in, rows out.
CREATE TABLE IF NOT EXISTS staging.transform_log (
    log_id    BIGSERIAL PRIMARY KEY,
    run_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    step      TEXT   NOT NULL,
    rows_in   BIGINT NOT NULL,
    rows_out  BIGINT NOT NULL,
    note      TEXT
);

-- =====================================================================
-- ANALYTICS: star schema (grain of the fact table = one valid trip)
-- =====================================================================
CREATE TABLE IF NOT EXISTS analytics.dim_date (
    date_key     INTEGER  PRIMARY KEY,                  -- yyyymmdd, e.g. 20240611
    full_date    DATE     NOT NULL UNIQUE,
    year         SMALLINT NOT NULL,
    month        SMALLINT NOT NULL CHECK (month BETWEEN 1 AND 12),
    month_name   TEXT     NOT NULL,
    day_of_week  SMALLINT NOT NULL CHECK (day_of_week BETWEEN 1 AND 7),   -- ISO: 1 = Monday
    day_name     TEXT     NOT NULL,
    is_weekend   BOOLEAN  NOT NULL
);

-- One row per station id. Latitude/longitude = median of the trip coordinates seen
-- at that station (robust to GPS jitter). NULL only if a station never has a valid point.
CREATE TABLE IF NOT EXISTS analytics.dim_station (
    station_id    TEXT PRIMARY KEY,
    station_name  TEXT NOT NULL,                        -- not UNIQUE: 7 names are shared by several ids
    latitude      DOUBLE PRECISION CHECK (latitude  BETWEEN 41.6 AND 42.1),
    longitude     DOUBLE PRECISION CHECK (longitude BETWEEN -88.0 AND -87.5)
);

-- Station columns are NULL for dockless e-bike trips (no station at that end). That is
-- real information, not missing data, so it is kept as NULL instead of a fake station.
CREATE TABLE IF NOT EXISTS analytics.fact_trips (
    ride_id            TEXT          PRIMARY KEY,
    date_key           INTEGER       NOT NULL REFERENCES analytics.dim_date (date_key),
    started_at         TIMESTAMP     NOT NULL,
    ended_at           TIMESTAMP     NOT NULL,
    ride_hour          SMALLINT      NOT NULL CHECK (ride_hour BETWEEN 0 AND 23),
    start_station_id   TEXT          REFERENCES analytics.dim_station (station_id),
    end_station_id     TEXT          REFERENCES analytics.dim_station (station_id),
    rideable_type      TEXT          NOT NULL CHECK (rideable_type IN ('classic_bike', 'electric_bike')),
    member_casual      TEXT          NOT NULL CHECK (member_casual IN ('member', 'casual')),
    duration_minutes   NUMERIC(8,2)  NOT NULL CHECK (duration_minutes BETWEEN 1 AND 1440),
    distance_km        NUMERIC(8,3)  CHECK (distance_km >= 0),
    distance_is_approx BOOLEAN       NOT NULL,
    CONSTRAINT fact_end_after_start CHECK (ended_at > started_at)
);

-- Indexes follow the joins/filters of the views below (PK and UNIQUE already have one).
CREATE INDEX IF NOT EXISTS fact_trips_date_idx          ON analytics.fact_trips (date_key);
CREATE INDEX IF NOT EXISTS fact_trips_start_station_idx ON analytics.fact_trips (start_station_id) WHERE start_station_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS fact_trips_end_station_idx   ON analytics.fact_trips (end_station_id)   WHERE end_station_id   IS NOT NULL;
CREATE INDEX IF NOT EXISTS fact_trips_rider_hour_idx    ON analytics.fact_trips (member_casual, ride_hour);

-- =====================================================================
-- ANALYTICAL VIEWS
-- =====================================================================

-- Q1. When do members and casual riders ride? Rides per hour, weekday vs weekend.
-- Raw counts mislead (5 weekdays vs 2 weekend days per week), so avg_rides_per_day
-- divides by the number of such days present in the data. Public holidays count as weekdays.
CREATE OR REPLACE VIEW analytics.v_hourly_usage AS
WITH day_counts AS (
    SELECT d.is_weekend, COUNT(DISTINCT f.date_key) AS n_days
    FROM analytics.fact_trips f
    JOIN analytics.dim_date d ON d.date_key = f.date_key
    GROUP BY d.is_weekend
)
SELECT CASE WHEN d.is_weekend THEN 'weekend' ELSE 'weekday' END AS day_type,
       f.ride_hour,
       f.member_casual,
       COUNT(*)                                          AS rides,
       ROUND(COUNT(*)::numeric / dc.n_days, 1)           AS avg_rides_per_day
FROM analytics.fact_trips f
JOIN analytics.dim_date  d  ON d.date_key = f.date_key
JOIN day_counts          dc ON dc.is_weekend = d.is_weekend
GROUP BY d.is_weekend, dc.n_days, f.ride_hour, f.member_casual;

-- Q2 (base). Departures and arrivals per station per month. Materialized because it
-- scans the whole fact table; refreshed by the transform step. Departures are counted
-- in the month of started_at and arrivals in the month of ended_at. Dockless trips
-- have no station, so they are not in this view.
CREATE MATERIALIZED VIEW IF NOT EXISTS analytics.mv_station_monthly AS
WITH dep AS (
    SELECT start_station_id AS station_id,
           date_trunc('month', started_at)::date AS month,
           COUNT(*) AS departures
    FROM analytics.fact_trips
    WHERE start_station_id IS NOT NULL
    GROUP BY 1, 2
), arr AS (
    SELECT end_station_id AS station_id,
           date_trunc('month', ended_at)::date AS month,
           COUNT(*) AS arrivals
    FROM analytics.fact_trips
    WHERE end_station_id IS NOT NULL
    GROUP BY 1, 2
)
SELECT COALESCE(dep.station_id, arr.station_id) AS station_id,
       COALESCE(dep.month, arr.month)           AS month,
       COALESCE(dep.departures, 0)              AS departures,
       COALESCE(arr.arrivals, 0)                AS arrivals
FROM dep
FULL OUTER JOIN arr ON arr.station_id = dep.station_id AND arr.month = dep.month;

CREATE INDEX IF NOT EXISTS mv_station_monthly_month_idx ON analytics.mv_station_monthly (month, station_id);

-- Q2a. The 10 stations with the most departures in each month.
CREATE OR REPLACE VIEW analytics.v_top_stations_monthly AS
SELECT month, top_rank, station_id, station_name, departures
FROM (
    SELECT m.month, s.station_id, s.station_name, m.departures,
           RANK() OVER (PARTITION BY m.month ORDER BY m.departures DESC) AS top_rank
    FROM analytics.mv_station_monthly m
    JOIN analytics.dim_station s ON s.station_id = m.station_id
) t
WHERE top_rank <= 10;

-- Q2b. Stations out of balance: net_flow = arrivals - departures.
-- Positive = bikes pile up (remove some); negative = bikes run out (refill).
-- gap_rank 1 = largest absolute gap in that month.
CREATE OR REPLACE VIEW analytics.v_station_balance_monthly AS
SELECT m.month, s.station_id, s.station_name, m.departures, m.arrivals,
       m.arrivals - m.departures AS net_flow,
       RANK() OVER (PARTITION BY m.month ORDER BY ABS(m.arrivals - m.departures) DESC) AS gap_rank
FROM analytics.mv_station_monthly m
JOIN analytics.dim_station s ON s.station_id = m.station_id;

-- Q3. Ride length, distance and volume by month, bike type and rider type.
-- Durations are skewed by long casual rides, so the median is shown beside the mean.
-- distance_km is straight-line start->end. avg_distance_km_exact leaves out rides where
-- a side has no station (coordinates rounded to ~1 km), which are the unreliable ones.
CREATE OR REPLACE VIEW analytics.v_monthly_ride_profile AS
SELECT d.year, d.month, d.month_name,
       f.rideable_type, f.member_casual,
       COUNT(*)                                                                   AS rides,
       ROUND(AVG(f.duration_minutes), 2)                                          AS avg_duration_min,
       ROUND((percentile_cont(0.5) WITHIN GROUP (ORDER BY f.duration_minutes))::numeric, 2) AS median_duration_min,
       ROUND(AVG(f.distance_km), 3)                                               AS avg_distance_km,
       ROUND(AVG(f.distance_km) FILTER (WHERE NOT f.distance_is_approx), 3)       AS avg_distance_km_exact
FROM analytics.fact_trips f
JOIN analytics.dim_date d ON d.date_key = f.date_key
GROUP BY d.year, d.month, d.month_name, f.rideable_type, f.member_casual;

-- Data quality: why rows were rejected (for the report).
CREATE OR REPLACE VIEW staging.v_reject_summary AS
SELECT reject_reason,
       COUNT(*) AS rows,
       ROUND(100.0 * COUNT(*) / NULLIF((SELECT COUNT(*) FROM raw.divvy_trips), 0), 2) AS pct_of_raw
FROM staging.rejected_trips
GROUP BY reject_reason;
