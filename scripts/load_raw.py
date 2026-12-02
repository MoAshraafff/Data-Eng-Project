"""Database module: connect to PostgreSQL, load raw CSVs, record each run."""

import csv
import logging
import os
import time
from pathlib import Path

import psycopg

log = logging.getLogger("load")

# Columns of the Divvy trip files (2020 onward), in file order.
EXPECTED_COLUMNS = [
    "ride_id", "rideable_type", "started_at", "ended_at",
    "start_station_name", "start_station_id", "end_station_name", "end_station_id",
    "start_lat", "start_lng", "end_lat", "end_lng", "member_casual",
]


def connect(retries: int = 5) -> psycopg.Connection:
    """Connect using the POSTGRES_* environment variables, retrying while the DB starts."""
    params = dict(
        host=os.environ.get("POSTGRES_HOST", "localhost"),
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        user=os.environ["POSTGRES_USER"],
        password=os.environ["POSTGRES_PASSWORD"],
        dbname=os.environ["POSTGRES_DB"],
    )
    for attempt in range(1, retries + 1):
        try:
            conn = psycopg.connect(**params, connect_timeout=10)
            log.info("Connected to PostgreSQL at %s:%s/%s",
                     params["host"], params["port"], params["dbname"])
            return conn
        except psycopg.OperationalError as e:
            if attempt == retries:
                raise
            log.warning("Database not reachable (attempt %d/%d): %s", attempt, retries, e)
            time.sleep(3)
    raise AssertionError("unreachable")


def ensure_tables(conn: psycopg.Connection, ddl_path: Path) -> None:
    """Create the raw schema and tables if they don't exist yet."""
    conn.execute(ddl_path.read_text(encoding="utf-8"))
    conn.commit()


def start_run(conn: psycopg.Connection, source_url: str) -> int:
    """Insert a RUNNING row in raw.ingestion_log and return its run_id."""
    run_id = conn.execute(
        "INSERT INTO raw.ingestion_log (source_url, status) VALUES (%s, 'RUNNING') RETURNING run_id",
        (source_url,),
    ).fetchone()[0]
    conn.commit()
    return run_id


def finish_run(conn: psycopg.Connection, run_id: int, status: str, **fields) -> None:
    """Close a run with its final status and metrics."""
    conn.execute(
        """UPDATE raw.ingestion_log
           SET finished_at = now(), status = %s, source_status = %s, source_file = %s,
               rows_fetched = %s, rows_loaded = %s, error_message = %s
           WHERE run_id = %s""",
        (status, fields.get("source_status"), fields.get("source_file"),
         fields.get("rows_fetched"), fields.get("rows_loaded"),
         fields.get("error_message"), run_id),
    )
    conn.commit()


def count_csv_rows(csv_path: Path) -> int:
    """Check the header matches the expected columns and count the data rows."""
    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if header != EXPECTED_COLUMNS:
            raise ValueError(f"Unexpected columns in {csv_path.name}: {header}")
        return sum(1 for _ in reader)


def load_csv(conn: psycopg.Connection, csv_path: Path, run_id: int) -> int:
    """Load a CSV into raw.divvy_trips exactly as it is. Returns rows loaded.

    Every value is stored as text, and duplicates are kept, so the raw
    layer is an untouched copy of the source. Re-loading the same file
    replaces that file's earlier rows, all in one transaction: if anything
    fails, the old rows stay and nothing half-loaded is left behind.
    """
    cols = ", ".join(EXPECTED_COLUMNS)
    with conn.transaction():
        # Two loads of the same file at the same time (e.g. the compose `ingestion`
        # container and a Kestra run) could each delete, then each insert: duplicates.
        # This lock makes the second load wait until the first has committed.
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('raw.divvy_trips:' || %s))", (csv_path.name,))
        deleted = conn.execute(
            "DELETE FROM raw.divvy_trips WHERE _source_file = %s", (csv_path.name,)
        ).rowcount
        if deleted:
            log.info("Replacing %d rows from an earlier load of %s", deleted, csv_path.name)

        conn.execute(f"CREATE TEMP TABLE incoming ({', '.join(c + ' TEXT' for c in EXPECTED_COLUMNS)}) ON COMMIT DROP")
        with conn.cursor() as cur, open(csv_path, "rb") as f:
            with cur.copy("COPY incoming FROM STDIN (FORMAT csv, HEADER true)") as copy:
                while data := f.read(1 << 20):
                    copy.write(data)

        loaded = conn.execute(
            f"""INSERT INTO raw.divvy_trips ({cols}, _source_file, _run_id)
                SELECT {cols}, %s, %s FROM incoming""",
            (csv_path.name, run_id),
        ).rowcount
    return loaded
