"""Source module: download one month of Divvy trip data.

Can be used on its own:
    python scripts/extract_divvy.py 2024 6
    python scripts/extract_divvy.py 2024 6 --out-dir some/folder

or imported by ingest.py. The CSV lands in data/raw/ by default
(ignored by git, so raw data is never pushed).
"""

import argparse
import logging
import sys
import time
import zipfile
from pathlib import Path

import requests

BASE_URL = "https://divvy-tripdata.s3.amazonaws.com"
DEFAULT_RAW_DIR = Path(__file__).resolve().parent.parent / "data" / "raw"

log = logging.getLogger("extract")


class SourceError(Exception):
    """The source could not provide the file. `status` is the HTTP code if known."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def month_name(year: int, month: int) -> str:
    return f"{year}{month:02d}-divvy-tripdata"


def month_url(year: int, month: int) -> str:
    return f"{BASE_URL}/{month_name(year, month)}.zip"


def _download(url: str, dest: Path, retries: int, timeout: int) -> int:
    """Download url to dest, retrying network errors and 5xx responses.

    Returns the HTTP status code. Raises SourceError when it gives up.
    """
    for attempt in range(1, retries + 1):
        try:
            with requests.get(url, stream=True, timeout=timeout) as resp:
                if resp.status_code == 404:
                    # Not a temporary problem: the month is not published.
                    raise SourceError(f"File not found at source: {url}", status=404)
                if resp.status_code >= 500:
                    raise requests.HTTPError(f"server error {resp.status_code}")
                resp.raise_for_status()

                # Write to a .part file first, so a broken download never
                # looks like a finished one.
                part = dest.with_suffix(".part")
                with open(part, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=1 << 20):
                        f.write(chunk)
                part.replace(dest)
                return resp.status_code
        except SourceError:
            raise
        except requests.RequestException as e:
            if attempt == retries:
                status = getattr(getattr(e, "response", None), "status_code", None)
                raise SourceError(f"Download failed after {retries} attempts: {e}", status) from e
            wait = 2 ** attempt
            log.warning("Attempt %d/%d failed (%s). Retrying in %ds", attempt, retries, e, wait)
            time.sleep(wait)
    raise AssertionError("unreachable")


def download_month(
    year: int,
    month: int,
    raw_dir: Path = DEFAULT_RAW_DIR,
    retries: int = 3,
    timeout: int = 60,
    force: bool = False,
) -> tuple[Path, str]:
    """Download and unzip one monthly file.

    Returns (csv_path, source_status). source_status is the HTTP code,
    or "cached" when the CSV was already downloaded and force is False.
    """
    name = month_name(year, month)
    raw_dir.mkdir(parents=True, exist_ok=True)
    csv_path = raw_dir / f"{name}.csv"

    if csv_path.exists() and not force:
        log.info("Using cached file %s (pass --force-download to fetch again)", csv_path.name)
        return csv_path, "cached"

    url = month_url(year, month)
    zip_path = raw_dir / f"{name}.zip"
    log.info("Downloading %s", url)
    status = _download(url, zip_path, retries, timeout)
    log.info("Source responded HTTP %d, %.1f MB", status, zip_path.stat().st_size / 1e6)

    try:
        with zipfile.ZipFile(zip_path) as zf:
            # Keep only the trip CSV; skip macOS metadata folders in the zip.
            members = [m for m in zf.namelist()
                       if m.endswith(".csv") and not m.startswith("__MACOSX")]
            if not members:
                raise SourceError(f"No CSV inside {zip_path.name}", status)
            with zf.open(members[0]) as src, open(csv_path, "wb") as dst:
                while chunk := src.read(1 << 20):
                    dst.write(chunk)
    except zipfile.BadZipFile as e:
        raise SourceError(f"Downloaded file is not a valid zip: {e}", status) from e
    finally:
        zip_path.unlink(missing_ok=True)  # keep only the CSV

    log.info("Saved %s", csv_path)
    return csv_path, str(status)


def main() -> None:
    parser = argparse.ArgumentParser(description="Download one month of Divvy trips.")
    parser.add_argument("year", type=int, help="e.g. 2024")
    parser.add_argument("month", type=int, choices=range(1, 13), help="1-12")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_RAW_DIR,
                        help="folder for the CSV (default: data/raw)")
    args = parser.parse_args()
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
    download_month(args.year, args.month, args.out_dir, force=True)


if __name__ == "__main__":
    main()
