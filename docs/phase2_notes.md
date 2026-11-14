# Phase 2 — Ingestion & Profiling Summary

Chicago Bike-Share Analytics Pipeline · Divvy trip data

## 1. How ingestion connects to the source and handles failures

**Source.** Divvy publishes one zip file per month in a public S3 bucket:
`https://divvy-tripdata.s3.amazonaws.com/YYYYMM-divvy-tripdata.zip`. No API key is needed.

**Code** (`scripts/`, run by the `ingestion` container):

| Module | Job |
|---|---|
| `extract_divvy.py` | Builds the monthly URL, downloads the zip with `requests`, unzips the CSV into `data/raw/` |
| `load_raw.py` | Connects to PostgreSQL, checks the CSV header, loads rows, writes the run log |
| `ingest.py` | Entry point: runs the steps in order and records the result |

**Run flow:** connect to PostgreSQL → create raw tables if missing → insert a `RUNNING` row in `raw.ingestion_log` → download → count rows → load → mark the run `SUCCESS` or `FAILED`.

**Failure handling:**

| Failure | What happens |
|---|---|
| Network error, timeout, HTTP 5xx | Retried 3 times, waiting 2 s then 4 s, then fails |
| HTTP 404 (month not published) | Fails at once, no retry, because retrying cannot help |
| Interrupted download | Written to a `.part` file first, so a half file is never treated as complete |
| Corrupt zip or no CSV inside | Fails with a clear message |
| Source changed its columns | Header is compared with the 13 expected columns; load stops if they differ |
| Rows loaded ≠ rows in the file | Run is marked `FAILED` |
| PostgreSQL not ready yet | Connection retried 5 times, 3 s apart |
| Any failure during the load | The whole load is one transaction, so it rolls back and no partial data is left |

Every failure is written to `raw.ingestion_log` (status `FAILED`, HTTP status, error message), and the container exits with code 1, so Docker or an orchestrator can see it failed.

**Logging.** Each run prints timestamped logs (`time | level | module | message`) to the container output: start, source HTTP status and file size, rows fetched, rows loaded, final status and duration. The same metrics are stored per run in `raw.ingestion_log`.

## 2. Where and how raw data is stored

Raw data is kept in two places, both untouched:

1. **Raw files:** `data/raw/YYYYMM-divvy-tripdata.csv`, mounted from the host into the container. They are git-ignored, so no data reaches GitHub. Re-runs reuse the file unless `--force-download` is passed.
2. **Raw PostgreSQL schema:** table `raw.divvy_trips`.
   - **Every source column is `TEXT`.** A bad value can't break the load and stays visible for profiling.
   - **No primary key and no de-duplication**, so duplicates in the source would be kept.
   - **Three pipeline columns are added**, prefixed with `_`: `_source_file`, `_ingested_at`, `_run_id`. They show where each row came from and which run loaded it.
   - **Re-loading a month replaces that file's earlier rows** in one transaction, so re-runs never double the data.

**Containers:** the `ingestion` service is built from the `Dockerfile` and joins the `divvy_net` network with PostgreSQL. It reaches the database at host `postgres` (the service name, resolved by Docker's DNS), not `localhost`, because inside a container `localhost` is the container itself.

## 3. Data quality issues found (to clean in Phase 3)

Profiled June and July 2024: **1,459,683 rows** (queries in `sql/02_profile_raw.sql`).

**Clean already:** no duplicate `ride_id`s, no fully duplicated rows, all timestamps and coordinates parse, `rideable_type` is only `electric_bike` / `classic_bike`, `member_casual` is only `member` / `casual`, no trips end before they start.

**Issues:**

- **Missing start station** on 280,990 trips (19%) and **missing end station** on 287,251 (20%). Almost all are e-bikes, which can be parked anywhere without a dock (all 280,990 missing starts are e-bikes).
- **Low-precision coordinates:** the same 280,990 station-less trips have coordinates rounded to 2 decimals (about 1 km), so they can't be matched to a station.
- **No end location at all** on 2,215 trips (no end station and no end coordinates). 2,213 of them also last over a day, which suggests lost or stolen bikes or trips never properly closed.
- **Trips longer than 1 day:** 2,300; the longest is 1 day 1 hour. The system seems to cut trips off around 24–25 hours.
- **Very short trips:** 34,064 trips (2.3%) last under 1 minute, likely false starts or a re-docked bike.
- **Coordinates outside Chicago:** 9 end points, including one impossible value (lat 87.96, lng -144.05, which looks like swapped or corrupt values).
- **Station IDs with several names:** 52 IDs. Most are spelling variants ("Lockwood Ave & Grand Ave" vs "Lockwood Ave and Grand Ave"), but some IDs map to different places (ID 514 is both "Ridge Blvd & Howard St" and "Public Rack - Hamlin Ave & Grand Ave").
- **Station names with several IDs:** 7 names.
- **Extra spaces:** 97 rows have station names with leading or trailing spaces.
- **Trips outside the file's month:** 448 trips started in the previous month (211 from May 31 in the June file, 237 from June 29–30 in the July file). They are likely trips that ended after midnight and were filed by end date. Phase 3 should assign trips to months by `started_at`, not by file.
- **Types:** everything is text in the raw layer. Phase 3 must cast to `TIMESTAMP`, `DOUBLE PRECISION`, etc.
