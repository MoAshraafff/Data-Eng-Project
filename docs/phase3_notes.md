# Phase 3 — Cleaning, Modeling & PostgreSQL Storage

Chicago Bike-Share Analytics Pipeline · Divvy trip data

## 1. Flow

```
raw.divvy_trips ──(scripts/clean.py, pandas)──► staging.trips_clean      cleaned, strictly typed
   (all TEXT)                                    staging.rejected_trips   removed rows, 1 reason each
                                                 staging.transform_log    rows in/out per step
staging.trips_clean ──(sql/load_analytics.sql)──► analytics.dim_date
                                                  analytics.dim_station
                                                  analytics.fact_trips ──► views for Q1–Q3
```

`scripts/transform.py` runs it. It rebuilds staging and analytics **from raw on every run**
(idempotent, picks up newly ingested months), inside one transaction, and fails and rolls back
if the row counts do not reconcile.

## 2. Cleaning decisions

Each row is kept, or rejected with **one** reason (the first rule that catches it).
`raw rows = clean rows + rejected rows` is checked in Python and again in the database.
Thresholds are constants at the top of `scripts/clean.py`.

| # | Issue found in Phase 2 | Decision | Why |
|---|---|---|---|
| 1 | Station names with extra spaces | Trim and collapse whitespace in every text column; blank → NULL | Same station must not be two groups |
| 2 | Everything is text | Cast to `TIMESTAMP`, `DOUBLE PRECISION`; unparseable values become NULL, then the row is rejected (`unparseable_timestamp`) | Never guess a date |
| 3 | 52 station IDs with several names, 7 names with several IDs | Each ID gets its most frequent name everywhere (ties alphabetical). Names are **not** unique in `dim_station`; IDs are | A blanket `and` → `&` replace would corrupt "Griffin Museum of Science and Industry" (3,257 rides). ID 514 (two different places) keeps its dominant name, so a small number of trips are labelled with the wrong place |
| 4 | Trips under 1 minute (34,064) | **Reject** (`duration_under_60s`) | Divvy itself treats them as false starts/re-docks. Threshold is `MIN_DURATION_S` |
| 5 | Trips with no end station and no end coordinates (2,215) | **Reject** (`no_end_location`) | No destination, so no distance and no arrival; nearly all are also > 24 h |
| 6 | Trips over 24 h | **Reject** (`duration_over_24h`) | Lost, stolen or never-closed bikes would distort every average. `MAX_DURATION_MIN` |
| 7 | 9 end points outside Chicago (one is lat 87.96) | **Keep the trip**, set end coordinates to NULL | The trip and its start are valid; only the end point is corrupt. Distance becomes NULL |
| 8 | Missing station on dockless e-bike trips (19–20 %) | **Keep, leave NULL** in the fact table (nullable FK) | It means "not at a dock", not "unknown". A fake "Unknown" station would pollute station rankings |
| 9 | Dockless coordinates rounded to 2 decimals (~1 km) | Add `distance_is_approx` (TRUE if either side has no station) | Distances for these trips are rough; the views report an exact-only average next to the overall one |
| 10 | Trips started in a month whose file is not loaded (448 in the profile) | Reject (`start_month_not_loaded`) until that month is ingested | A June file holds trips that started May 31, so May would appear as a fake 211-ride month. They return automatically when May is loaded |
| – | Duplicate / malformed `ride_id`, bad categories, end before start | Rules exist (`duplicate_ride_id`, `bad_ride_id`, `invalid_category`, `ends_before_start`); 0 hits in Jun–Jul 2024 | The checks stay so a future month cannot slip through |

Derived columns: `ride_date`, `ride_hour`, `day_of_week` (ISO, 1 = Monday), `is_weekend`,
`duration_minutes`, `distance_km` (**straight line** start→end, not the ridden path; a round trip is ~0 km).

### Expected counts for June + July 2024
Reproduced by running `clean.py` on the two CSVs. The database must show the same numbers.

| | rows |
|---|---|
| raw | 1,459,683 |
| rejected: `duration_under_60s` | 34,059 |
| rejected: `no_end_location` | 2,215 |
| rejected: `duration_over_24h` | 85 |
| rejected: `start_month_not_loaded` | 168 |
| **clean = fact_trips** | **1,423,156** |
| distinct stations (`dim_station`) | 1,469 |

The `start_month_not_loaded` count is lower than the 448 in the profile because many of those
trips were already rejected by an earlier rule.

## 3. Data model (star schema)

```
dim_date (date_key PK) ◄────┐
                            ├── fact_trips (ride_id PK) ──► dim_station (station_id PK)   [start_station_id, end_station_id]
```

- **Grain of `fact_trips`:** one valid trip.
- **Why a star:** all three questions slice the same trip facts by time, station, bike type and rider type.
- `rideable_type` and `member_casual` have two values each, so they stay as columns with `CHECK`
  constraints instead of tiny dimension tables.
- **Keys:** PKs on every table, FKs from the fact table to both dimensions, the two station FKs nullable.
- **Constraints:** `CHECK`s on enumerations, hour 0–23, duration 1–1440 min, Chicago coordinate box,
  `ended_at > started_at`, and "station id and name are both NULL or both set".
- **Indexes:** on the fact table's date, start station, end station (the last two partial: `WHERE ... IS NOT NULL`)
  and `(member_casual, ride_hour)`. Not every column is indexed on purpose: each index slows the reload.

## 4. Analytical views

| View | Question | Notes |
|---|---|---|
| `analytics.v_hourly_usage` | Q1 hour of day × rider type × weekday/weekend | `avg_rides_per_day` corrects for 5 weekdays vs 2 weekend days; public holidays count as weekdays |
| `analytics.mv_station_monthly` (materialized) | base for Q2 | Departures by month of `started_at`, arrivals by month of `ended_at`; refreshed by the transform |
| `analytics.v_top_stations_monthly` | Q2 top 10 stations by departures per month | |
| `analytics.v_station_balance_monthly` | Q2 largest departure/arrival gap | `net_flow = arrivals − departures`; positive = bikes pile up |
| `analytics.v_monthly_ride_profile` | Q3 duration, distance by month × bike × rider | Median next to mean (skewed durations); exact-only distance column |
| `staging.v_reject_summary` | data quality report | |

## 5. How to run and check

```bash
docker compose up -d --build          # ingestion, then transform, once postgres is healthy
docker compose logs transform         # step log, reconciliation, rejected-by-reason
docker compose run --rm transform     # run the transform again (e.g. after ingesting another month)
```

Then run `sql/checks.sql` in pgAdmin and capture the result grids for the submission.

## 6. Known limitations

- Two months only (June, July 2024). The proposal says 2026 files; the Phase 2 data is 2024. Ingest the months you
  will actually report on before taking the final screenshots, because every number above changes.
- Straight-line distance understates real distance, and for dockless trips it is only accurate to about a kilometre.
- Months are assigned by `started_at`; a trip crossing midnight at month end is counted as an arrival in the next month.
