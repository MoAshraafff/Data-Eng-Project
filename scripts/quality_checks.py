"""Phase 4 data quality gate: run sql/quality_checks.sql and fail if any check fails.

Last step of the Kestra flow. Every check returns `bad_rows`; 0 means PASS.
Results are printed as a table, stored in staging.quality_check_log (one row per
check per run, so the history of every run is kept), and, with --kestra, sent to
Kestra as task outputs and metrics (shown in the execution's Outputs / Metrics tabs).

Usage:
    python scripts/quality_checks.py [--kestra]
Exit code is 0 when every check passes and 1 otherwise.
"""

import argparse
import json
import logging
import sys
from pathlib import Path

from load_raw import connect
from log_setup import setup_logging

CHECKS_SQL = Path(__file__).resolve().parent.parent / "sql" / "quality_checks.sql"

LOG_DDL = """
CREATE SCHEMA IF NOT EXISTS staging;
CREATE TABLE IF NOT EXISTS staging.quality_check_log (
    log_id      BIGSERIAL PRIMARY KEY,
    checked_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    run_label   TEXT,                 -- Kestra execution id, or 'manual'
    check_name  TEXT    NOT NULL,
    bad_rows    BIGINT  NOT NULL,
    passed      BOOLEAN NOT NULL
);
"""

log = logging.getLogger("quality")


def kestra_emit(payload: dict) -> None:
    """Kestra script tasks read lines of the form ::{json}:: from stdout."""
    print("::" + json.dumps(payload) + "::", flush=True)


def run(args: argparse.Namespace) -> int:
    conn = connect()
    try:
        rows = conn.execute(CHECKS_SQL.read_text(encoding="utf-8")).fetchall()
        conn.execute(LOG_DDL)
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO staging.quality_check_log (run_label, check_name, bad_rows, passed) VALUES (%s, %s, %s, %s)",
                [(args.run_label, name, bad, bad == 0) for name, _, bad in rows])
        conn.commit()
    finally:
        conn.close()

    failed = [(name, desc, bad) for name, desc, bad in rows if bad != 0]
    width = max(len(name) for name, _, _ in rows)
    log.info("%-4s  %-*s  %10s  %s", "", width, "check", "bad_rows", "rule")
    for name, desc, bad in rows:
        log.info("%-4s  %-*s  %10d  %s", "PASS" if bad == 0 else "FAIL", width, name, bad, desc)

    if args.kestra:
        kestra_emit({
            "outputs": {
                "checks_total": len(rows),
                "checks_failed": len(failed),
                "failed_checks": [name for name, _, _ in failed],
                "results": {name: bad for name, _, bad in rows},
            },
            "metrics": [
                {"name": "checks_total", "type": "counter", "value": len(rows)},
                {"name": "checks_failed", "type": "counter", "value": len(failed)},
            ],
        })

    if failed:
        for name, desc, bad in failed:
            log.error("Quality check FAILED: %s (%d bad rows): %s", name, bad, desc)
        log.error("%d of %d quality checks failed", len(failed), len(rows))
        return 1
    log.info("All %d quality checks passed", len(rows))
    return 0


def main() -> None:
    setup_logging()
    parser = argparse.ArgumentParser(description="Run the data quality checks.")
    parser.add_argument("--kestra", action="store_true", help="also emit Kestra outputs and metrics")
    parser.add_argument("--run-label", default="manual", help="stored with the results (e.g. Kestra execution id)")
    try:
        sys.exit(run(parser.parse_args()))
    except Exception:
        log.exception("Quality checks could not run")
        sys.exit(1)


if __name__ == "__main__":
    main()
