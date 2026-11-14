# Data Dictionary

Source: [Divvy trip data](https://divvy-tripdata.s3.amazonaws.com/index.html), one CSV per month, one row per bike trip.

## raw.divvy_trips

All source columns are stored as `TEXT` in the raw layer. "Phase 3 type" is the type they will be cast to when cleaned.

| Column | Phase 3 type | Description | Example |
|---|---|---|---|
| `ride_id` | TEXT | Unique trip ID, 16 hex characters | `CDE6023BE6B11D2F` |
| `rideable_type` | TEXT | Bike type: `classic_bike` or `electric_bike` | `electric_bike` |
| `started_at` | TIMESTAMP | Trip start, Chicago local time | `2024-06-11 17:20:06.289` |
| `ended_at` | TIMESTAMP | Trip end, Chicago local time | `2024-06-11 17:21:39.464` |
| `start_station_name` | TEXT | Start station; empty when an e-bike was unlocked away from a dock | `Wells St & Hubbard St` |
| `start_station_id` | TEXT | Start station ID; empty together with the name | `TA1307000151` |
| `end_station_name` | TEXT | End station; empty when parked away from a dock | |
| `end_station_id` | TEXT | End station ID | |
| `start_lat` | DOUBLE PRECISION | Start latitude | `41.89` |
| `start_lng` | DOUBLE PRECISION | Start longitude | `-87.65` |
| `end_lat` | DOUBLE PRECISION | End latitude; empty if the trip has no end location | `41.89` |
| `end_lng` | DOUBLE PRECISION | End longitude | `-87.65` |
| `member_casual` | TEXT | Rider type: `member` (annual pass) or `casual` (single ride / day pass) | `casual` |
| `_source_file` | — | Added by the pipeline: file the row came from | `202406-divvy-tripdata.csv` |
| `_ingested_at` | — | Added by the pipeline: when the row was loaded | |
| `_run_id` | — | Added by the pipeline: run in `raw.ingestion_log` that loaded the row | `1` |

## raw.ingestion_log

One row per ingestion run.

| Column | Type | Description |
|---|---|---|
| `run_id` | BIGSERIAL | Run number |
| `started_at` / `finished_at` | TIMESTAMPTZ | When the run started and ended |
| `source_url` | TEXT | File URL requested |
| `source_status` | TEXT | HTTP code from the source (`200`, `404`, …) or `cached` when the file was already downloaded |
| `source_file` | TEXT | CSV file name |
| `rows_fetched` | BIGINT | Data rows in the CSV |
| `rows_loaded` | BIGINT | Rows inserted into `raw.divvy_trips` |
| `status` | TEXT | `RUNNING`, `SUCCESS` or `FAILED` |
| `error_message` | TEXT | Why the run failed |
