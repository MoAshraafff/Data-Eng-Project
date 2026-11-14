-- Raw landing layer. The ingestion script runs this file on every start,
-- so everything here must be safe to run more than once.

CREATE SCHEMA IF NOT EXISTS raw;

-- One row per ingestion run: when it ran, what the source answered,
-- how many rows came in, and whether it worked.
CREATE TABLE IF NOT EXISTS raw.ingestion_log (
    run_id         BIGSERIAL PRIMARY KEY,
    started_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at    TIMESTAMPTZ,
    source_url     TEXT NOT NULL,
    source_status  TEXT,            -- HTTP code (e.g. 200, 404) or 'cached'
    source_file    TEXT,
    rows_fetched   BIGINT,          -- data rows in the downloaded CSV
    rows_loaded    BIGINT,          -- rows inserted into raw.divvy_trips
    status         TEXT NOT NULL,   -- RUNNING, SUCCESS or FAILED
    error_message  TEXT
);

-- Divvy trips exactly as they appear in the monthly CSV files.
-- Every column is TEXT and there is no primary key on purpose: the raw
-- layer keeps bad values and duplicates so they can be found and fixed
-- in Phase 3 instead of breaking the load or disappearing.
CREATE TABLE IF NOT EXISTS raw.divvy_trips (
    ride_id             TEXT,
    rideable_type       TEXT,
    started_at          TEXT,
    ended_at            TEXT,
    start_station_name  TEXT,
    start_station_id    TEXT,
    end_station_name    TEXT,
    end_station_id      TEXT,
    start_lat           TEXT,
    start_lng           TEXT,
    end_lat             TEXT,
    end_lng             TEXT,
    member_casual       TEXT,
    -- Added by the pipeline (not from the source), prefixed with _
    _source_file        TEXT NOT NULL,
    _ingested_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    _run_id             BIGINT REFERENCES raw.ingestion_log (run_id)
);

CREATE INDEX IF NOT EXISTS divvy_trips_source_file_idx ON raw.divvy_trips (_source_file);
