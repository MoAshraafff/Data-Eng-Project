"""Shared logging setup for the pipeline scripts.

INFO and below go to stdout, WARNING and above to stderr. Kestra shows stdout lines as
INFO and stderr lines as ERROR, so a failing step's real cause appears at ERROR level
in the execution logs (filter Logs by level ERROR to find it), and normal progress
lines are never shown as errors.
"""

import logging
import sys

FORMAT = "%(asctime)s | %(levelname)-7s | %(name)-9s | %(message)s"
DATEFMT = "%Y-%m-%d %H:%M:%S"


def setup_logging(level: int = logging.INFO) -> None:
    formatter = logging.Formatter(FORMAT, DATEFMT)

    out = logging.StreamHandler(sys.stdout)
    out.setLevel(logging.DEBUG)
    out.addFilter(lambda record: record.levelno < logging.WARNING)
    out.setFormatter(formatter)

    err = logging.StreamHandler(sys.stderr)
    err.setLevel(logging.WARNING)
    err.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers[:] = [out, err]
    root.setLevel(level)
