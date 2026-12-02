"""Phase 3/4 transform: raw.divvy_trips -> staging -> analytics star schema.

Two stages, which Kestra runs as separate tasks (Phase 4) and docker compose runs
back to back (`--step all`, the default):

  clean  raw.divvy_trips --(scripts/clean.py)--> staging.trips_clean
                                                 staging.rejected_trips
                                                 staging.transform_log
  load   staging.trips_clean --(sql/load_analytics.sql)--> analytics.dim_date,
         analytics.dim_station, analytics.fact_trips, refresh the materialized view

Idempotent: every stage empties the tables it owns (TRUNCATE) and rebuilds them from
the layer below, inside ONE transaction. A re-run on the same data gives the same row
counts, and a failed run rolls back and leaves the previous state untouched. With
`--step all` both stages share one transaction.

Each stage reconciles its row counts and fails (and rolls back) if they don't add up:
  clean: raw = clean + rejected, and the database holds exactly what pandas sent
  load:  fact_trips = staging.trips_clean

Usage:
    python scripts/transform.py                 # clean + load
    python scripts/transform.py --step clean
    python scripts/transform.py --step load
Exit code is 0 on success and 1 on failure.
"""

import argparse
import io
import logging
import sys
import time
from pathlib import Path

import pandas as pd

from clean import CLEAN_COLUMNS, RAW_COLUMNS, clean_trips
from load_raw import connect
from log_setup import setup_logging

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_SQL = ROOT / "sql" / "schema.sql"
LOAD_SQL = ROOT / "sql" / "load_analytics.sql"
CHUNK_ROWS = 200_000

log = logging.getLogger("transform")


def read_raw(conn) -> pd.DataFrame:
    """Read the whole raw table as text (nothing is converted yet)."""
    cols = ", ".join(RAW_COLUMNS + ["_source_file"])
    buf = io.BytesIO()
    with conn.cursor() as cur, cur.copy(f"COPY (SELECT {cols} FROM raw.divvy_trips) TO STDOUT WITH (FORMAT csv, HEADER true)") as copy:
        for data in copy:
            buf.write(data)
    buf.seek(0)
    return pd.read_csv(buf, dtype=str, keep_default_na=False, na_values=[""])


def copy_frame(conn, df: pd.DataFrame, table: str, columns: list[str]) -> int:
    """Bulk-load a DataFrame with COPY, in chunks to keep memory flat."""
    stmt = f"COPY {table} ({', '.join(columns)}) FROM STDIN (FORMAT csv)"
    with conn.cursor() as cur, cur.copy(stmt) as copy:
        for start in range(0, len(df), CHUNK_ROWS):
            chunk = df.iloc[start:start + CHUNK_ROWS][columns]
            copy.write(chunk.to_csv(index=False, header=False, na_rep=""))
    return len(df)


def scalar(conn, sql: str) -> int:
    return conn.execute(sql).fetchone()[0]


def clean_stage(conn, raw: pd.DataFrame) -> None:
    """raw -> staging. Call inside a transaction."""
    result = clean_trips(raw)

    conn.execute("TRUNCATE staging.trips_clean, staging.rejected_trips")
    n_clean = copy_frame(conn, result.clean, "staging.trips_clean", CLEAN_COLUMNS)
    rej_cols = ["reject_reason"] + RAW_COLUMNS + ["source_file"]
    rejected = result.rejected.rename(columns={"_source_file": "source_file"})
    n_rej = copy_frame(conn, rejected, "staging.rejected_trips", rej_cols)

    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO staging.transform_log (step, rows_in, rows_out, note) VALUES (%(step)s, %(rows_in)s, %(rows_out)s, %(note)s)",
            result.steps)

    n_raw = scalar(conn, "SELECT count(*) FROM raw.divvy_trips")
    n_clean_db = scalar(conn, "SELECT count(*) FROM staging.trips_clean")
    n_rej_db = scalar(conn, "SELECT count(*) FROM staging.rejected_trips")
    if n_raw != n_clean_db + n_rej_db:
        raise RuntimeError(f"raw {n_raw} != clean {n_clean_db} + rejected {n_rej_db}")
    if n_clean_db != n_clean or n_rej_db != n_rej:
        raise RuntimeError("rows in database differ from rows sent by pandas")

    log.info("CLEAN  raw=%d  clean=%d  rejected=%d", n_raw, n_clean_db, n_rej_db)
    log.info("Rejected by reason:\n%s", result.reason_counts().to_string())


def load_stage(conn) -> None:
    """staging -> analytics star schema. Call inside a transaction."""
    n_clean = scalar(conn, "SELECT count(*) FROM staging.trips_clean")
    if n_clean == 0:
        raise RuntimeError("staging.trips_clean is empty: run the clean step first")

    # Fact first in the list: it references both dimensions.
    conn.execute("TRUNCATE analytics.fact_trips, analytics.dim_station, analytics.dim_date")
    conn.execute(LOAD_SQL.read_text(encoding="utf-8"))

    n_fact = scalar(conn, "SELECT count(*) FROM analytics.fact_trips")
    if n_fact != n_clean:
        raise RuntimeError(f"fact_trips {n_fact} != staging.trips_clean {n_clean}")

    log.info("LOAD   fact_trips=%d  dim_station=%d  dim_date=%d  mv_station_monthly=%d",
             n_fact,
             scalar(conn, "SELECT count(*) FROM analytics.dim_station"),
             scalar(conn, "SELECT count(*) FROM analytics.dim_date"),
             scalar(conn, "SELECT count(*) FROM analytics.mv_station_monthly"))


def run(step: str) -> int:
    t0 = time.monotonic()
    conn = connect()
    try:
        conn.execute(SCHEMA_SQL.read_text(encoding="utf-8"))
        conn.commit()

        raw = None
        if step in ("clean", "all"):
            raw = read_raw(conn)
            conn.commit()   # end the read-only transaction; the writes below get their own
            log.info("Read %d rows from raw.divvy_trips", len(raw))
            if raw.empty:
                raise RuntimeError("raw.divvy_trips is empty: run the ingestion first")

        with conn.transaction():
            if step in ("clean", "all"):
                clean_stage(conn, raw)
                del raw
            if step in ("load", "all"):
                load_stage(conn)

        log.info("Transform step '%s' SUCCESS in %.1fs", step, time.monotonic() - t0)
        return 0
    except Exception:
        log.exception("Transform step '%s' FAILED (database left unchanged)", step)
        conn.rollback()
        return 1
    finally:
        conn.close()


def main() -> None:
    setup_logging()
    parser = argparse.ArgumentParser(description="Build staging and analytics from raw.divvy_trips.")
    parser.add_argument("--step", choices=["all", "clean", "load"], default="all",
                        help="clean = raw -> staging, load = staging -> analytics, all = both (default)")
    sys.exit(run(parser.parse_args().step))


if __name__ == "__main__":
    main()
