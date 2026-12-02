"""Phase 3 transform: raw.divvy_trips -> staging -> analytics star schema.

Steps (all database changes happen in ONE transaction: it fully succeeds or leaves
the previous state untouched):
  1. create staging/analytics tables and views if missing          (sql/schema.sql)
  2. read raw.divvy_trips                                           (all months loaded)
  3. clean it in pandas                                             (scripts/clean.py)
  4. empty the staging + analytics tables, load clean + rejected rows
  5. build dim_date, dim_station, fact_trips, refresh the MV        (sql/load_analytics.sql)
  6. reconcile row counts and fail if they don't add up

The whole thing is rebuilt from raw on every run, so it is idempotent and picks up
newly ingested months automatically.

Usage:
    python scripts/transform.py
Exit code is 0 on success and 1 on failure.
"""

import io
import logging
import sys
import time
from pathlib import Path

import pandas as pd

from clean import CLEAN_COLUMNS, RAW_COLUMNS, clean_trips
from load_raw import connect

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


def run() -> int:
    t0 = time.monotonic()
    conn = connect()
    try:
        conn.execute(SCHEMA_SQL.read_text(encoding="utf-8"))
        conn.commit()

        raw = read_raw(conn)
        conn.commit()   # end the read-only transaction; the load below gets its own
        log.info("Read %d rows from raw.divvy_trips", len(raw))
        if raw.empty:
            raise RuntimeError("raw.divvy_trips is empty: run the ingestion first")

        result = clean_trips(raw)
        del raw

        with conn.transaction():
            conn.execute("""TRUNCATE analytics.fact_trips, analytics.dim_station, analytics.dim_date,
                                    staging.trips_clean, staging.rejected_trips""")

            n_clean = copy_frame(conn, result.clean, "staging.trips_clean", CLEAN_COLUMNS)
            rej_cols = ["reject_reason"] + RAW_COLUMNS + ["source_file"]
            rejected = result.rejected.rename(columns={"_source_file": "source_file"})
            n_rej = copy_frame(conn, rejected, "staging.rejected_trips", rej_cols)

            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO staging.transform_log (step, rows_in, rows_out, note) VALUES (%(step)s, %(rows_in)s, %(rows_out)s, %(note)s)",
                    result.steps)

            conn.execute(LOAD_SQL.read_text(encoding="utf-8"))

            # ---- reconciliation: fail (and roll back) if anything doesn't add up
            n_raw = scalar(conn, "SELECT count(*) FROM raw.divvy_trips")
            n_fact = scalar(conn, "SELECT count(*) FROM analytics.fact_trips")
            n_clean_db = scalar(conn, "SELECT count(*) FROM staging.trips_clean")
            n_rej_db = scalar(conn, "SELECT count(*) FROM staging.rejected_trips")
            if n_raw != n_clean_db + n_rej_db:
                raise RuntimeError(f"raw {n_raw} != clean {n_clean_db} + rejected {n_rej_db}")
            if n_clean_db != n_clean or n_rej_db != n_rej:
                raise RuntimeError("rows in database differ from rows sent by pandas")
            if n_fact != n_clean_db:
                raise RuntimeError(f"fact_trips {n_fact} != staging.trips_clean {n_clean_db}")

        log.info("raw=%d  clean=%d  rejected=%d  fact_trips=%d  dim_station=%d  dim_date=%d",
                 n_raw, n_clean_db, n_rej_db, n_fact,
                 scalar(conn, "SELECT count(*) FROM analytics.dim_station"),
                 scalar(conn, "SELECT count(*) FROM analytics.dim_date"))
        log.info("Rejected by reason:\n%s", result.reason_counts().to_string())
        log.info("Transform SUCCESS in %.1fs", time.monotonic() - t0)
        return 0
    except Exception:
        log.exception("Transform FAILED (database left unchanged)")
        conn.rollback()
        return 1
    finally:
        conn.close()


def main() -> None:
    logging.basicConfig(
        stream=sys.stdout, level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)-9s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    sys.exit(run())


if __name__ == "__main__":
    main()
