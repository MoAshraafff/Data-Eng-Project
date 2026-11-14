"""Ingestion pipeline: download one month of Divvy trips and store it raw.

Steps:
  1. connect to PostgreSQL and create the raw tables if needed
  2. record the run in raw.ingestion_log (status RUNNING)
  3. download the monthly file from the source          (extract_divvy.py)
  4. load it untouched into raw.divvy_trips              (load_raw.py)
  5. record the result: SUCCESS or FAILED, rows, errors

Usage:
    python scripts/ingest.py --year 2024 --month 6
Year and month can also come from INGEST_YEAR / INGEST_MONTH.
Exit code is 0 on success and 1 on failure.
"""

import argparse
import logging
import os
import sys
import time
from pathlib import Path

from extract_divvy import DEFAULT_RAW_DIR, SourceError, download_month, month_url
from load_raw import connect, count_csv_rows, ensure_tables, finish_run, load_csv, start_run

DDL_PATH = Path(__file__).resolve().parent.parent / "sql" / "01_create_tables.sql"

log = logging.getLogger("ingest")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Ingest one month of Divvy trips into the raw layer.")
    parser.add_argument("--year", type=int, default=int(os.environ.get("INGEST_YEAR", 2024)))
    parser.add_argument("--month", type=int, default=int(os.environ.get("INGEST_MONTH", 6)),
                        choices=range(1, 13))
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_RAW_DIR,
                        help="where raw CSV files are kept (default: data/raw)")
    parser.add_argument("--force-download", action="store_true",
                        help="download again even if the CSV is already in data-dir")
    return parser.parse_args()


def run(args: argparse.Namespace) -> int:
    started = time.monotonic()
    url = month_url(args.year, args.month)
    log.info("Ingestion started for %d-%02d", args.year, args.month)

    conn = connect()
    ensure_tables(conn, DDL_PATH)
    run_id = start_run(conn, url)
    log.info("Run id %d recorded in raw.ingestion_log", run_id)

    result = {}
    try:
        csv_path, result["source_status"] = download_month(
            args.year, args.month, args.data_dir, force=args.force_download)
        result["source_file"] = csv_path.name

        result["rows_fetched"] = count_csv_rows(csv_path)
        log.info("Rows fetched from source: %d", result["rows_fetched"])

        result["rows_loaded"] = load_csv(conn, csv_path, run_id)
        log.info("Rows loaded into raw.divvy_trips: %d", result["rows_loaded"])

        if result["rows_loaded"] != result["rows_fetched"]:
            raise RuntimeError(
                f"Row count mismatch: fetched {result['rows_fetched']}, loaded {result['rows_loaded']}")
    except Exception as e:
        if isinstance(e, SourceError) and e.status:
            result["source_status"] = str(e.status)
        conn.rollback()
        finish_run(conn, run_id, "FAILED", error_message=str(e), **result)
        log.error("Ingestion FAILED (run %d): %s", run_id, e)
        conn.close()
        return 1

    finish_run(conn, run_id, "SUCCESS", **result)
    conn.close()
    log.info("Ingestion SUCCESS (run %d): %d rows in %.1fs",
             run_id, result["rows_loaded"], time.monotonic() - started)
    return 0


def main() -> None:
    logging.basicConfig(
        stream=sys.stdout,  # stdout, so tools like Kestra don't show INFO lines as errors
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)-7s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    try:
        sys.exit(run(parse_args()))
    except Exception:
        # Failures before the run was recorded (e.g. database unreachable).
        log.exception("Ingestion FAILED before it could be recorded")
        sys.exit(1)


if __name__ == "__main__":
    main()
