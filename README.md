# Chicago Bike-Share Analytics Pipeline

Data Engineering course project — Phase 4: Workflow Orchestration & Automation with Kestra.

Dataset: [Divvy Trip Data](https://divvy-tripdata.s3.amazonaws.com/index.html) (Chicago bike-share). See [docs/Phase1_Proposal.pdf](docs/Phase1_Proposal.pdf).

## Team

| Name | ID |
|------|----|
| Mohamed Ashraf Gamal | 692300392 |
| Ahmed Walid | 692300197 |
| Khaled Hossam | 692400463 |
| Mazen Walid | 692300202 |

## Project phases

Each finished phase is tagged, so you can open the repo exactly as it was at that phase: on GitHub, **Tags** (or the branch menu → **Tags**) → pick the phase.

| Phase | Tag | What it added |
|---|---|---|
| 1. Proposal & environment setup | [`phase-1`](../../tree/phase-1) | Proposal, architecture, PostgreSQL + pgAdmin in Docker, folder structure, first extract script, Kestra |
| 2. Ingestion, raw storage & containerization | [`phase-2`](../../tree/phase-2) | Python ingestion pipeline with retries and run logging, raw schema (`raw.divvy_trips`, `raw.ingestion_log`), Dockerfile + `ingestion` service, raw data profiling, [phase 2 notes](docs/phase2_notes.md), [data dictionary](docs/data_dictionary.md) |
| 3. Cleaning, modeling & PostgreSQL storage | [`phase-3`](../../tree/phase-3) | Modular cleaning (`scripts/clean.py`), `scripts/transform.py`, star schema + analytical views (`sql/schema.sql`), row-count checks (`sql/checks.sql`), [phase 3 notes](docs/phase3_notes.md) |
| 4. Orchestration & automation with Kestra | `phase-4` | End-to-end Kestra flow (`flows/main_pipeline.yml`): ingest → clean → load → quality checks, monthly schedule, idempotent re-runs, quality gate (`sql/quality_checks.sql`), [phase 4 notes](docs/phase4_notes.md) |

To see only what changed in a phase: [Phase 1 → Phase 2 changes](../../compare/phase-1...phase-2).

## Structure

```
├── docs/                 # Proposal, architecture, data dictionary, phase notes
├── scripts/              # Python ingestion code + requirements.txt
│   ├── ingest.py         #   entry point: runs the pipeline and logs the run
│   ├── extract_divvy.py  #   downloads a month from the source (with retries)
│   ├── load_raw.py       #   loads the CSV into PostgreSQL untouched
│   ├── clean.py          #   Phase 3: cleaning rules (pandas, no DB code)
│   ├── transform.py      #   raw -> staging (--step clean) -> analytics (--step load)
│   ├── quality_checks.py #   Phase 4: runs sql/quality_checks.sql, exit 1 on any failure
│   └── log_setup.py      #   logging: info to stdout, errors to stderr (ERROR in Kestra)
├── sql/
│   ├── 01_create_tables.sql  # raw schema: raw.divvy_trips, raw.ingestion_log
│   ├── 02_profile_raw.sql    # data quality checks on the raw data
│   ├── schema.sql            # Phase 3: staging + analytics tables, keys, constraints, indexes, views
│   ├── load_analytics.sql    # Phase 3: builds dim_date, dim_station, fact_trips
│   ├── checks.sql            # Phase 3: row counts, integrity checks, view results
│   └── quality_checks.sql    # Phase 4: 14 pass/fail checks, the pipeline's quality gate
├── flows/
│   └── main_pipeline.yml # Phase 4: the end-to-end Kestra flow
├── Dockerfile            # divvy_pipeline image: compose services + every Kestra Python task
├── docker-compose.yml    # postgres, pgadmin, ingestion, transform, kestra on one network
├── .env.example
└── README.md
```

## Services

| Service | URL | Role |
|---|---|---|
| `postgres` | `localhost:5432` | Database; raw data in schema `raw` |
| `pgadmin` | <http://localhost:8080> | Database web UI |
| `ingestion` | — | Python ingestion (built from `Dockerfile`); runs once and exits |
| `transform` | — | Phase 3 clean + load; runs once after `ingestion` and exits |
| `kestra` | <http://localhost:8081> | Orchestrator: runs the whole pipeline (`main_pipeline`) on demand and on a monthly schedule |

All of them are on the `divvy_net` Docker network and reach each other by service name (the ingestion container connects to host `postgres`).

## How to run

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/) installed and running. Run the commands from the project folder.

1. Copy `.env.example` to `.env` and set your own passwords (on Windows PowerShell: `Copy-Item .env.example .env`).

   ```bash
   cp .env.example .env
   ```

2. Start everything. The `ingestion` container builds, loads the month set by `INGEST_YEAR` / `INGEST_MONTH` in `.env`, then exits:

   ```bash
   docker compose up -d --build
   ```

3. Watch the ingestion logs (start time, source status, rows fetched and loaded, final status):

   ```bash
   docker compose logs ingestion
   ```

4. Load another month on demand (here July 2024):

   ```bash
   docker compose run --rm ingestion --year 2024 --month 7
   ```

   Re-loading a month replaces its earlier rows, so nothing is doubled. Add `--force-download` to fetch the file again instead of using the copy in `data/raw/`.

5. Check the results in pgAdmin (<http://localhost:8080>, log in with `PGADMIN_DEFAULT_EMAIL` / `PGADMIN_DEFAULT_PASSWORD`). The first time, register the server: right-click **Servers → Register → Server**, **Connection** tab:
   - Host: `postgres`
   - Port: `5432`
   - Username / Password: `POSTGRES_USER` / `POSTGRES_PASSWORD` from `.env`

   Then open the Query Tool and run:

   ```sql
   SELECT * FROM raw.ingestion_log ORDER BY run_id DESC;
   SELECT _source_file, count(*) FROM raw.divvy_trips GROUP BY 1;
   ```

6. Profile the raw data (the queries behind [docs/phase2_notes.md](docs/phase2_notes.md)): open `sql/02_profile_raw.sql` in the pgAdmin Query Tool and run it.

7. Stop the containers (data is kept in the Docker volumes):

   ```bash
   docker compose down
   ```

## Run the pipeline with Kestra (Phase 4)

Kestra runs every step in order: **ingest → clean → load → quality checks**. Each Python step
runs as a container of the `divvy_pipeline` image on `divvy_net`.

1. Build the image and start everything (step 2 above). The image must exist before the first Kestra run:

   ```bash
   docker compose up -d --build
   ```

2. Open <http://localhost:8081> and log in with `KESTRA_USER` / `KESTRA_PASSWORD` from `.env`.
   The flow is loaded automatically from `flows/main_pipeline.yml`.

3. **Flows → divvy → main_pipeline → Execute**, choose the year and month (default 2024 / 6), then **Execute**.
   Follow the run in the **Gantt** / **Topology** tabs. **Logs** has every step's output, and
   `row_counts` → **Outputs** has the row count of every table.

   Or from a terminal (on Windows PowerShell write `curl.exe`):

   ```bash
   curl -u "admin@example.com:ChangeMe123" -X POST -F year=2024 -F month=7 http://localhost:8081/api/v1/main/executions/divvy/main_pipeline
   ```

4. Run it again with the same month: the row counts stay the same, so nothing is duplicated. See
   [docs/phase4_notes.md](docs/phase4_notes.md) for why and for the proof query.

5. The flow also runs by itself at 06:00 (Cairo time) on the 1st of every month and loads the month two months back.
   Turn it on or off on the flow's **Triggers** tab.

**After editing `flows/main_pipeline.yml`**, reload it with `docker compose restart kestra`, or import it without a restart:

```bash
curl -u "admin@example.com:ChangeMe123" -X POST -F fileUpload=@flows/main_pipeline.yml http://localhost:8081/api/v1/main/flows/import
```

**After changing anything in `scripts/` or `sql/`**, rebuild the image the Kestra tasks use: `docker compose build ingestion`.

## Documentation

- [docs/phase2_notes.md](docs/phase2_notes.md): how ingestion works, where raw data is stored, data quality issues found
- [docs/phase3_notes.md](docs/phase3_notes.md): cleaning decisions, star schema, views, expected row counts
- [docs/phase4_notes.md](docs/phase4_notes.md): Kestra flow, scheduling, idempotency, debugging, test results, demo script
- [docs/data_dictionary.md](docs/data_dictionary.md): every column in the raw tables
