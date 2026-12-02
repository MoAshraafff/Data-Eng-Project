"""Phase 3 cleaning module: raw Divvy trips (all TEXT) -> typed, validated trips.

Pure pandas, no database code, so every step can be tested on its own.

Design rules
  * Nothing disappears silently. A row is either KEPT (clean) or REJECTED with
    exactly one reason, so   raw rows = clean rows + rejected rows.
  * Rules run in a fixed order; a rejected row is tagged with the FIRST rule
    that caught it and is not seen by later rules.
  * Every step records rows_in / rows_out in a log (returned to the caller).
  * Thresholds are constants at the top, so they can be defended and changed
    in one place.

Entry point: clean_trips(raw_df) -> CleanResult
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

log = logging.getLogger("clean")

# ---------------------------------------------------------------- thresholds
MIN_DURATION_S = 60            # Divvy treats <60 s as false starts / re-docks
MAX_DURATION_MIN = 24 * 60     # >24 h = lost, stolen or never-closed trips
CHICAGO_LAT = (41.6, 42.1)     # same bounding box as sql/02_profile_raw.sql
CHICAGO_LNG = (-88.0, -87.5)
RIDEABLE_TYPES = {"classic_bike", "electric_bike"}
MEMBER_TYPES = {"member", "casual"}

RAW_COLUMNS = [
    "ride_id", "rideable_type", "started_at", "ended_at",
    "start_station_name", "start_station_id", "end_station_name", "end_station_id",
    "start_lat", "start_lng", "end_lat", "end_lng", "member_casual",
]

# Final column order of staging.trips_clean (must match sql/schema.sql)
CLEAN_COLUMNS = [
    "ride_id", "rideable_type", "member_casual", "started_at", "ended_at",
    "ride_date", "ride_hour", "day_of_week", "is_weekend", "duration_minutes",
    "start_station_id", "start_station_name", "end_station_id", "end_station_name",
    "start_lat", "start_lng", "end_lat", "end_lng",
    "distance_km", "distance_is_approx", "source_file",
]


@dataclass
class CleanResult:
    clean: pd.DataFrame
    rejected: pd.DataFrame            # raw columns + reject_reason + source_file
    steps: list[dict] = field(default_factory=list)

    def reason_counts(self) -> pd.Series:
        return self.rejected["reject_reason"].value_counts()


# ------------------------------------------------------------------ helpers
def _log_step(steps: list[dict], name: str, rows_in: int, rows_out: int, note: str = "") -> None:
    steps.append({"step": name, "rows_in": rows_in, "rows_out": rows_out, "note": note})
    log.info("%-28s %9d -> %9d  %s", name, rows_in, rows_out, note)


def _reject(df: pd.DataFrame, mask: pd.Series, reason: str,
            rejected: list[pd.DataFrame], steps: list[dict]) -> pd.DataFrame:
    """Move rows where mask is True to the rejected list; return the survivors."""
    bad = df[mask].copy()
    bad["reject_reason"] = reason
    rejected.append(bad)
    out = df[~mask]
    _log_step(steps, f"reject:{reason}", len(df), len(out))
    return out


# ------------------------------------------------------- 1. text normalising
def normalize_text(df: pd.DataFrame) -> pd.DataFrame:
    """Trim and collapse whitespace in every text column; blank -> NULL.

    Fixes the 'leading/trailing spaces' anomaly. Casing of enum columns is
    lower-cased so 'Member' and 'member' can't become two categories.
    """
    df = df.copy()
    text_cols = [c for c in RAW_COLUMNS if c not in ("start_lat", "start_lng", "end_lat", "end_lng")]
    for c in text_cols:
        s = df[c].astype("string").str.strip().str.replace(r"\s+", " ", regex=True)
        df[c] = s.mask(s == "", pd.NA)
    for c in ("rideable_type", "member_casual"):
        df[c] = df[c].str.lower()
    df["ride_id"] = df["ride_id"].str.upper()
    return df


# ----------------------------------------------------------- 2. type casting
def cast_types(df: pd.DataFrame) -> pd.DataFrame:
    """Cast text to strict types. Unparseable values become NaT/NaN (not guessed);
    a later rule rejects rows where a required value failed to parse."""
    df = df.copy()
    for c in ("started_at", "ended_at"):
        df[c] = pd.to_datetime(df[c], format="%Y-%m-%d %H:%M:%S.%f", errors="coerce") \
                  .fillna(pd.to_datetime(df[c], format="%Y-%m-%d %H:%M:%S", errors="coerce"))
    for c in ("start_lat", "start_lng", "end_lat", "end_lng"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


# ------------------------------------------------------- 3. station cleaning
def unify_station_names(df: pd.DataFrame) -> pd.DataFrame:
    """One station_id -> exactly one station_name.

    Profiling found 52 IDs with several names (mostly 'X Ave & Y St' vs
    'X Ave and Y St'). A blanket ' and ' -> ' & ' replace would corrupt real
    names ('Griffin Museum of Science and Industry'), so instead each ID gets
    its MOST FREQUENT name (over start and end columns) everywhere.
    Ties are broken alphabetically so the result is deterministic.
    """
    df = df.copy()
    pairs = pd.concat([
        df[["start_station_id", "start_station_name"]].set_axis(["id", "name"], axis=1),
        df[["end_station_id", "end_station_name"]].set_axis(["id", "name"], axis=1),
    ]).dropna()
    counts = pairs.groupby(["id", "name"]).size().reset_index(name="n")
    canon = (counts.sort_values(["id", "n", "name"], ascending=[True, False, True])
                   .drop_duplicates("id").set_index("id")["name"])
    for side in ("start", "end"):
        mapped = df[f"{side}_station_id"].map(canon)
        df[f"{side}_station_name"] = mapped.where(df[f"{side}_station_id"].notna(), pd.NA)
    return df


def fix_half_stations(df: pd.DataFrame) -> pd.DataFrame:
    """Station id and name must be both present or both NULL (checked in profiling:
    0 violations in Jun-Jul 2024). If a future file breaks this, null both so the
    fact table never holds a station it can't describe."""
    df = df.copy()
    for side in ("start", "end"):
        half = df[f"{side}_station_id"].isna() != df[f"{side}_station_name"].isna()
        df.loc[half, [f"{side}_station_id", f"{side}_station_name"]] = pd.NA
    return df


# ------------------------------------------------------------ 4. derived cols
def haversine_km(lat1, lng1, lat2, lng2) -> np.ndarray:
    """Great-circle distance in km (NaN where any input is NaN)."""
    r = 6371.0088
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dphi = p2 - p1
    dlmb = np.radians(lng2) - np.radians(lng1)
    a = np.sin(dphi / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dlmb / 2) ** 2
    return 2 * r * np.arcsin(np.sqrt(a))


def add_derived(df: pd.DataFrame) -> pd.DataFrame:
    """Time parts, duration and straight-line distance.

    distance_km is the straight line start->end, NOT the ridden path (a round trip
    is ~0 km). distance_is_approx = True when either end has no station: those
    coordinates are rounded to 2 decimals (~1 km), so the distance is only rough.
    """
    df = df.copy()
    df["ride_date"] = df["started_at"].dt.date
    df["ride_hour"] = df["started_at"].dt.hour.astype("int16")
    df["day_of_week"] = df["started_at"].dt.dayofweek.astype("int16") + 1   # ISO: 1=Mon .. 7=Sun
    df["is_weekend"] = df["day_of_week"] >= 6
    df["duration_minutes"] = ((df["ended_at"] - df["started_at"]).dt.total_seconds() / 60).round(2)
    df["distance_km"] = np.round(
        haversine_km(df["start_lat"], df["start_lng"], df["end_lat"], df["end_lng"]), 3)
    df["distance_is_approx"] = df["start_station_id"].isna() | df["end_station_id"].isna()
    return df


# ------------------------------------------------------------------ pipeline
def clean_trips(raw: pd.DataFrame, source_file_col: str = "_source_file") -> CleanResult:
    """Run every step. `raw` has the 13 source columns (all text) + _source_file."""
    steps: list[dict] = []
    rejected: list[pd.DataFrame] = []
    raw = raw.reset_index(drop=True)
    n_raw = len(raw)
    _log_step(steps, "raw_input", n_raw, n_raw)

    df = raw[RAW_COLUMNS + [source_file_col]].rename(columns={source_file_col: "source_file"})
    original = df.copy()                 # untouched copy, used to write the rejects table

    df = normalize_text(df)
    df = cast_types(df)
    _log_step(steps, "normalize_and_cast", n_raw, len(df))

    # --- required keys / values --------------------------------------------
    df = _reject(df, df["ride_id"].isna() | (df["ride_id"].str.len() != 16),
                 "bad_ride_id", rejected, steps)
    df = _reject(df, df["ride_id"].duplicated(keep="first"),
                 "duplicate_ride_id", rejected, steps)
    df = _reject(df, df["started_at"].isna() | df["ended_at"].isna(),
                 "unparseable_timestamp", rejected, steps)
    df = _reject(df, ~df["rideable_type"].isin(RIDEABLE_TYPES) | ~df["member_casual"].isin(MEMBER_TYPES),
                 "invalid_category", rejected, steps)

    # --- time logic ---------------------------------------------------------
    dur_s = (df["ended_at"] - df["started_at"]).dt.total_seconds()
    df = _reject(df, dur_s < 0, "ends_before_start", rejected, steps)
    dur_s = (df["ended_at"] - df["started_at"]).dt.total_seconds()
    df = _reject(df, dur_s < MIN_DURATION_S, "duration_under_60s", rejected, steps)

    # --- location logic -----------------------------------------------------
    start_bad = (df["start_lat"].isna() | df["start_lng"].isna()
                 | ~df["start_lat"].between(*CHICAGO_LAT) | ~df["start_lng"].between(*CHICAGO_LNG))
    df = _reject(df, start_bad, "start_location_invalid", rejected, steps)

    # Trips with no end station AND no end coordinates have no destination at all.
    no_end = df["end_station_id"].isna() & df["end_lat"].isna() & df["end_lng"].isna()
    df = _reject(df, no_end, "no_end_location", rejected, steps)

    dur_min = (df["ended_at"] - df["started_at"]).dt.total_seconds() / 60
    df = _reject(df, dur_min > MAX_DURATION_MIN, "duration_over_24h", rejected, steps)

    # End coordinates outside Chicago (incl. lat 87.96 corrupt value): the trip is
    # real and its start is valid, so KEEP the trip but blank the bad end point.
    end_bad = df["end_lat"].notna() & (
        ~df["end_lat"].between(*CHICAGO_LAT) | ~df["end_lng"].between(*CHICAGO_LNG)
        | df["end_lng"].isna())
    df = df.copy()
    df.loc[end_bad, ["end_lat", "end_lng"]] = np.nan
    _log_step(steps, "null_bad_end_coords", len(df), len(df), f"{int(end_bad.sum())} end points blanked, trips kept")

    # --- stations -----------------------------------------------------------
    df = fix_half_stations(df)
    df = unify_station_names(df)
    _log_step(steps, "unify_station_names", len(df), len(df))

    # --- months not loaded --------------------------------------------------
    # A trip is filed by END date, so a June file holds trips that started May 31.
    # If May's file isn't loaded, May would show 211 rides - a misleading partial month.
    # These rows return automatically once that month is ingested (clean is rebuilt
    # from raw on every run).
    loaded_months = df["source_file"].str[:6].unique()
    start_month = df["started_at"].dt.strftime("%Y%m")
    df = _reject(df, ~start_month.isin(loaded_months), "start_month_not_loaded", rejected, steps)

    df = add_derived(df)
    out = df[CLEAN_COLUMNS].reset_index(drop=True)
    for c in ("rideable_type", "member_casual"):
        out[c] = out[c].astype("string")

    # --- rejects keep the ORIGINAL raw text, so nothing is altered or lost ----
    rej = (pd.concat(rejected) if rejected else pd.DataFrame(columns=["reject_reason"]))
    rej = original.loc[rej.index, :].assign(reject_reason=rej["reject_reason"].values) \
        if len(rej) else original.iloc[0:0].assign(reject_reason=pd.Series(dtype="string"))

    if len(out) + len(rej) != n_raw:
        raise AssertionError(f"Reconciliation failed: {n_raw} raw != {len(out)} clean + {len(rej)} rejected")
    _log_step(steps, "final", n_raw, len(out), f"{len(rej)} rejected")
    return CleanResult(clean=out, rejected=rej, steps=steps)
