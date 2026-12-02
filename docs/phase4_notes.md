# Phase 4: Workflow Orchestration & Automation with Kestra

Chicago Bike-Share Analytics Pipeline · Divvy trip data

One Kestra flow, [`flows/main_pipeline.yml`](../flows/main_pipeline.yml), runs the whole pipeline in
strict order with no manual steps: **Ingestion → Cleaning → PostgreSQL loading → SQL quality checks**.
You can run it again as often as you like without duplicating data. It runs on a schedule, and when
it fails, the logs name the step that failed and why.

## 1. Architecture

```
                         ┌──────────────── docker compose, network divvy_net ────────────────┐
                         │                                                                    │
  Divvy S3 bucket        │   kestra (UI :8081)                                                │
  (monthly zip) ◄────────┼─── │  starts one container per Python task (Docker socket)         │
                         │    │                                                               │
                         │    ├─► [ingest]          divvy_pipeline image ──┐                   │
                         │    ├─► [clean]           divvy_pipeline image ──┤                   │
                         │    ├─► [load]            divvy_pipeline image ──┼──► postgres:5432  │
                         │    ├─► [quality_checks]  divvy_pipeline image ──┤    raw / staging /│
                         │    └─► [row_counts]      Kestra JDBC plugin ────┘    analytics      │
                         │                                                                    │
                         │   pgadmin (:8080) ─────────────────────────────────► postgres      │
                         └────────────────────────────────────────────────────────────────────┘
```

### How Kestra connects to Python and PostgreSQL

| Connection | How |
|---|---|
| Kestra → Python | Every Python task uses the **Docker task runner** and runs as a new container of `divvy_pipeline:latest`. That is the same image docker compose builds from our `Dockerfile` for the `ingestion` and `transform` services, so the code and dependencies are identical. Kestra starts the containers through the Docker socket (`/var/run/docker.sock` is mounted into the Kestra container). After the task ends, the container is removed. |
| Python → PostgreSQL | The task containers join `divvy_net` (`networkMode: divvy_net`) and connect to host `postgres`, port 5432, the same as the compose services. Credentials come from `.env` through Kestra environment variables (`ENV_POSTGRES_USER` → `{{ envs.postgres_user }}`). They are never written in the flow. |
| Kestra → PostgreSQL directly | The `row_counts` task uses Kestra's PostgreSQL JDBC plugin (`io.kestra.plugin.jdbc.postgresql.Query`, URL `jdbc:postgresql://postgres:5432/divvy`). It returns the row count of every table as task outputs. |
| Raw file cache | The task containers mount the named volume `divvy_raw_data` at `/app/data`, so each month is downloaded only once. Later runs reuse the file (`source_status = cached` in `raw.ingestion_log`). |
| Flow definitions | `./flows` is mounted into Kestra at `/app/flows`. Local flow sync loads every flow file there when Kestra starts, so a fresh `docker compose up` already has `main_pipeline`. |

## 2. Flow structure

Namespace `divvy`, flow id `main_pipeline`. Tasks run one after the other. If one fails, the tasks
after it do not run.

| # | Task | Type | What it does | Safety |
|---|---|---|---|---|
| 0 | `start` | Log | Logs the month being processed and whether a person or the schedule started the run | |
| 1 | `ingest` | Shell in Docker | `scripts/ingest.py`: downloads the month, checks the header, loads it untouched into `raw.divvy_trips`, and records the run in `raw.ingestion_log` | timeout 30 min, **retry** 2 attempts 20 s apart (the script already retries network errors 3 times) |
| 2 | `clean` | Shell in Docker | `transform.py --step clean`: `raw` → `staging.trips_clean` + `staging.rejected_trips` using the rules in `scripts/clean.py`, and checks that raw = clean + rejected | timeout 30 min, 1 transaction |
| 3 | `load` | Shell in Docker | `transform.py --step load`: `staging` → `analytics.dim_date`, `dim_station`, `fact_trips` (`sql/load_analytics.sql`), refreshes `mv_station_monthly`, and checks that fact = clean | timeout 30 min, 1 transaction |
| 4 | `quality_checks` | Shell in Docker | `scripts/quality_checks.py` runs the 14 checks in `sql/quality_checks.sql`. **Exit code 1 if any check fails**, which fails the task and the execution. Results go to the task outputs and metrics and to `staging.quality_check_log` | timeout 10 min |
| 5 | `row_counts` | JDBC PostgreSQL | Row count of every table plus the number of duplicate `ride_id`s, as outputs (used to prove idempotency) | |
| 6 | `summary` | Log | One message with the period, the number of checks passed and every row count | |
| err | `report_failure` | Log (ERROR) | Runs **only if a task failed**: logs the period, the failed task's id and its error lines (`errorLogs()`) | |

Other flow settings:

- **Inputs** `year` (default 2024) and `month` (default 6), checked by Kestra: the month must be 1–12 and the year 2020–2100.
- **`concurrency: limit 1, behavior QUEUE`**: if a run is started while another one is running, it waits in the `QUEUED` state and starts when the first finishes. Two runs never write to the same tables at the same time.
- **`pluginDefaults`** sets the Docker runner, image, network, volume and database variables once for every Python task.
- **Labels** `project: divvy-bike-share`, `phase: 4`, for filtering the Executions page.

### The quality gate (`sql/quality_checks.sql`)

| Check | Rule (bad_rows must be 0) |
|---|---|
| `raw_not_empty` | raw has data |
| `raw_no_duplicate_loads` | every file's rows in raw = `rows_loaded` of its last successful ingestion run (catches a file loaded twice) |
| `raw_equals_clean_plus_rejected` | no raw row lost or doubled by cleaning |
| `fact_equals_clean` | one fact row per clean trip |
| `fact_ride_id_unique`, `clean_ride_id_unique` | no duplicate trips |
| `fact_has_date`, `fact_station_fks` | referential integrity to `dim_date` / `dim_station` |
| `fact_required_not_null`, `fact_duration_in_range`, `fact_categories_valid` | valid values |
| `dim_date_no_gaps` | one row per calendar day |
| `reject_rate_below_5pct` | a broken source file is caught (normal is 2.5 %) |
| `mv_station_monthly_fresh` | the materialized view matches the fact table |

## 3. Scheduling

```yaml
triggers:
  - id: monthly_schedule
    type: io.kestra.plugin.core.trigger.Schedule
    cron: "0 6 1 * *"          # 06:00 on the 1st of every month
    timezone: Africa/Cairo
```

- Divvy publishes a month's file during the next month. On 2 Dec 2026, October 2026 was online and November returned 404. So a scheduled run loads the month **two months before** the schedule date. This is calculated in the flow's `variables` from `trigger.date` (`dateAdd(-2, 'MONTHS')`), so a backfill of a past schedule date also gets the correct month. A manual run uses the `year`/`month` inputs.
- Each scheduled run adds the new month to raw and rebuilds staging and analytics from all of raw.
- The schedule can be turned off on the flow's **Triggers** tab (toggle) without editing the YAML. You can also re-run past schedule dates there with **Backfill executions**.
- Tested: a copy of this logic with `cron: "* * * * *"` ran on 2026-12-02 14:02 Cairo time and computed `2026-10`. A manual run of the same copy used its inputs (`2024-07`).

## 4. Idempotency: why re-runs never duplicate data

Each layer is written in the same way: **delete what this step owns, then rebuild it, in one
transaction**. A failed step rolls back and leaves the previous data untouched.

| Layer | Mechanism | Where |
|---|---|---|
| `raw.divvy_trips` | `DELETE WHERE _source_file = <file>` then `INSERT`, in **one transaction**. A transaction-level **advisory lock** on the file name makes two simultaneous loads of the same file wait for each other instead of both inserting | `scripts/load_raw.py` |
| `staging.trips_clean`, `staging.rejected_trips` | `TRUNCATE` + `COPY` from a full re-clean of raw, in one transaction. `ride_id` is the primary key | `transform.py --step clean` |
| `analytics.*` | `TRUNCATE fact_trips, dim_station, dim_date` + `INSERT … SELECT`, then `REFRESH MATERIALIZED VIEW`, in one transaction. `ride_id`, `station_id` and `date_key` are primary keys | `transform.py --step load` |
| Whole flow | `concurrency: limit 1` (QUEUE): runs never overlap | `flows/main_pipeline.yml` |
| Proof | `quality_checks` fails the run if anything is duplicated; `row_counts` shows the counts after every run | |

Append-only on purpose: `raw.ingestion_log`, `staging.transform_log` and `staging.quality_check_log` keep one
row per run. They are the audit trail, not data.

Why not `UPSERT / ON CONFLICT`: the raw layer has no key, because duplicates in the source must be kept
and found in Phase 3. The lower layers are rebuilt from raw, so a cleaning rule that changes is applied
to every row on the next run. An upsert would leave rows that were cleaned with the old rule.

## 5. Test results (2 Dec 2026, run locally with Docker Desktop)

| Test | Result |
|---|---|
| Run 1, June 2024 | **SUCCESS** in 4 min 37 s, all 7 tasks green. File downloaded (HTTP 200, 28.8 MB). 14/14 checks passed |
| Run 2, same month | **SUCCESS** in 3 min 09 s. File reused (`cached`). Row counts **identical** to run 1 (table below) |
| Unpublished month (2030-01) | **FAILED** at `ingest` after 2 attempts (retry worked). The ERROR log says `File not found at source: …/203001-divvy-tripdata.zip`, `report_failure` names `[ingest]`, the run is recorded as FAILED in `raw.ingestion_log`, and nothing in the database changed |
| Quality gate | One June row copied by hand into raw, then the flow run for July: `clean` already rejected the copy (`duplicate_ride_id`), so the fact table stayed clean, and `quality_checks` **FAILED** on `raw_no_duplicate_loads (1 bad rows)`. Running June again replaced June's rows → **SUCCESS**, 14/14 |
| Two runs started 1 s apart | The second waited as **QUEUED** until the first finished |
| Two simultaneous loads of the same file (compose) | The second waited for the lock. Raw still holds 710,721 rows for June |
| `docker compose run --rm transform` (no Kestra) | **SUCCESS**, same counts. The Phase 3 path still works |

Row counts after run 1, run 2 and the final run (identical each time):

| table | rows |
|---|---|
| raw.divvy_trips | 1,459,683 |
| staging.trips_clean | 1,423,156 |
| staging.rejected_trips | 36,527 |
| analytics.dim_date | 61 |
| analytics.dim_station | 1,469 |
| analytics.fact_trips | 1,423,156 |
| analytics.mv_station_monthly | 2,713 |
| duplicate ride_ids in fact_trips | 0 |

## 6. Debugging a failed run

1. **Executions** → click the red run. The **Gantt** tab shows the red task. Tasks after it are not run.
2. **Logs** tab → set the level filter to **ERROR**. Our scripts send warnings and errors to stderr, so
   Kestra shows the real cause at ERROR level (for example `Ingestion FAILED (run 17): File not found at source`),
   followed by Kestra's `Command failed with exit code 1`. The `report_failure` task repeats the failed task's id and its error lines.
3. Look at the database if needed: `SELECT * FROM raw.ingestion_log ORDER BY run_id DESC;` (every ingestion attempt,
   with `status` and `error_message`) and `SELECT * FROM staging.quality_check_log ORDER BY log_id DESC;`.
4. Fix the cause, then either **Replay** the failed task (Gantt → task → Replay; the earlier green tasks are not
   re-run) or start a new run. Both are safe because every step is idempotent.
5. A retried task shows its attempts in the Gantt bar. A run that is waiting for another one shows `QUEUED`.

## 7. Live demo script (lab session)

| # | Speaker | What to show |
|---|---|---|
| 1 | Member 1 | `docker compose ps`: postgres, pgadmin and kestra on `divvy_net`. Open `flows/main_pipeline.yml` in the Kestra editor and walk through the tasks, `pluginDefaults` and the trigger |
| 2 | Member 2 | **Execute** with 2024 / 6 → watch the Gantt / topology turn green → `summary` log and `row_counts` outputs |
| 3 | Member 3 | **Execute again** with the same inputs → in pgAdmin run the queries below → same numbers, 0 duplicates. Explain the idempotency table (section 4) |
| 4 | Member 4 | **Execute** with 2030 / 1 → red `ingest` → Logs filtered on ERROR → `report_failure` names the task → `raw.ingestion_log` shows FAILED. Explain the schedule and the debugging steps |

Proof query for step 3 (pgAdmin Query Tool):

```sql
SELECT 'raw' AS layer, count(*) AS rows, count(*) - count(DISTINCT ride_id) AS duplicate_ids FROM raw.divvy_trips
UNION ALL SELECT 'clean', count(*), count(*) - count(DISTINCT ride_id) FROM staging.trips_clean
UNION ALL SELECT 'fact',  count(*), count(*) - count(DISTINCT ride_id) FROM analytics.fact_trips;
SELECT run_id, started_at, status, source_status, rows_loaded FROM raw.ingestion_log ORDER BY run_id DESC LIMIT 5;
```

## 8. Screenshots

All taken from the Kestra UI (<http://localhost:8081>) on 2 Dec 2026.

### Successful run: topology and Gantt

Execution `6mP4o6Fazypz4QgwKgOYst` (June 2024). All 7 tasks are green. The Gantt shows them running one
after the other, about 3 minutes in total.

![Successful execution, Topology tab](screenshots/01_topology_success.png)

![Successful execution, Gantt tab](screenshots/02_gantt_success.png)

### Idempotency: two runs of the same month, same row counts

The `summary` task log of two runs on June 2024: `39KAIiIq0hkuMYiTvoMbkn` (run 1) and `6mP4o6Fazypz4QgwKgOYst`
(run 2). The counts are identical and `duplicate ride_ids in fact_trips = 0`.

![Run 1 row counts](screenshots/03_row_counts_run1.png)

![Run 2 row counts](screenshots/04_row_counts_run2.png)

### Failed run: Gantt and ERROR logs

Execution `4FhPkprzyiDRIfaXzyJ8d9` (2030-01, a month that is not published). `ingest` is red: it failed after
2 attempts (warning icon = retried). `clean`, `load` and the rest never ran, and `report_failure` ran instead.
With the logs filtered on ERROR, the cause is the first line: `File not found at source`. `report_failure`
repeats it under the name of the failed task, `[ingest]`.

![Failed execution, Gantt tab](screenshots/05_failed_gantt.png)

![Failed execution, Logs filtered on ERROR](screenshots/06_failed_logs.png)

### Schedule

The flow's **Triggers** tab: `monthly_schedule` is enabled and the next run is 1 Jan 2027 06:00 (Cairo).

![Triggers tab](screenshots/07_triggers.png)

## 9. Known limitations

- Flow edits made in the repo on Windows/macOS are not picked up live: the file watcher does not receive events through
  Docker Desktop bind mounts. Run `docker compose restart kestra`, or use the import command in the README. Flows
  created in the Kestra UI are written as files into `./flows` (seen during testing), so check `git status` before committing.
- The clean step reads all of raw into pandas (about 1.5 M rows: fine for a few months). For years of data it would
  need to process month by month.
- The Kestra container runs as root and has access to the Docker socket. This is normal for a local setup, but on a
  shared server Kestra should use a remote Docker host or the Kubernetes task runner instead.
- The database password is passed as a Kestra environment variable, not a Kestra secret. Secrets need base64
  values in `.env` and add a step for the team. For a production setup, use secrets.
