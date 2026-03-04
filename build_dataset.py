#!/usr/bin/env python3
"""
Build unified analytics-ready datasets from extracted GIGA data.

Reads:
  - data/extracted/elite/ (elite_results_wide.csv, elite_results_long.csv)
  - data/extracted/ncaa/ (ncaa_meet_results_wide.csv, ncaa_meet_results_long.csv)
    Note: NCAA roster is NOT included in unified output.

Writes two separate datasets:
  - data/unified/elite/ (events, athletes, scores, elite_unified)
  - data/unified/ncaa/ (events, athletes, scores, ncaa_unified)

Run after: python giga_elite_extractor.py
           python giga_ncaa_meet_extractor.py (optional, for NCAA)
"""

from __future__ import annotations

import re
from pathlib import Path

import pandas as pd


def slugify(text: str) -> str:
    s = (text or "").strip().lower()
    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")
    return s or "unknown"


def normalize_athlete_name(raw: str) -> str:
    """Strip common club/school suffixes for matching."""
    if pd.isna(raw):
        return ""
    s = str(raw).strip()
    for suffix in [
        " WOGA", " U of Arkansas", " U of Florida", " Metroplex",
        " World Champions", " Pacific Reign", " Twin City Twisters",
        " GAGE", " Love Gym", " RGA", " Airborne", " Gym X-Treme",
        " San Mateo", " Hills",
    ]:
        if s.endswith(suffix):
            s = s[: -len(suffix)].strip()
            break
    return s


def classify_event_scope(event_category: str) -> str:
    """Classify event as international, continental, or national."""
    if pd.isna(event_category):
        return "national"
    cat = str(event_category).lower()
    if any(x in cat for x in ["world", "olympics", "fisu", "world cup", "world challenge"]):
        return "international"
    if any(x in cat for x in ["pan am", "european", "continental"]):
        return "continental"
    return "national"


def build_events(wide: pd.DataFrame) -> pd.DataFrame:
    """Extract unique events from result data."""
    cols = ["dataset", "event_category", "event_name", "page_type", "source_url", "page_slug"]
    keep = [c for c in cols if c in wide.columns]
    events = wide[keep].drop_duplicates()
    events["event_id"] = events.apply(
        lambda r: slugify(f"{r.get('dataset','')}_{r.get('event_category','')}_{r.get('event_name','')}"),
        axis=1,
    )
    events["year"] = events["event_name"].str.extract(r"(\d{4})")[0].astype("Int64")
    events["event_scope"] = events["event_category"].map(classify_event_scope)
    return events[["event_id", "dataset", "event_category", "event_name", "event_scope", "year", "page_type", "source_url", "page_slug"]]


def build_athletes(long: pd.DataFrame) -> pd.DataFrame:
    """Derive athlete list with normalized names."""
    sub = long[["gymnast", "country", "province"]].drop_duplicates()
    sub = sub[sub["gymnast"].notna() & (sub["gymnast"].astype(str).str.len() > 0)]
    sub["name_normalized"] = sub["gymnast"].map(normalize_athlete_name)
    sub["athlete_id"] = sub["name_normalized"].map(slugify)
    sub["athlete_id"] = sub["athlete_id"].replace("", pd.NA)
    sub = sub[sub["athlete_id"].notna()]
    return sub[["athlete_id", "gymnast", "name_normalized", "country", "province"]].drop_duplicates("athlete_id")


def build_scores(long: pd.DataFrame) -> pd.DataFrame:
    """Produce normalized scores fact table."""
    score_cols = [
        "dataset", "event_category", "event_name", "page_type", "page_slug", "source_url",
        "extracted_at", "place", "country", "province", "gymnast",
        "apparatus", "score_total", "D", "E",
        "aa_total", "aa_total_2day", "team_total", "individual_total",
        "nd", "bonus", "VT1_D", "VT1_E", "VT2_D", "VT2_E",
    ]
    keep = [c for c in score_cols if c in long.columns]
    out = long[keep].copy()
    out = out[out["apparatus"].notna()]
    out = out[out["score_total"].notna() | out["D"].notna() | out["E"].notna()]
    return out


def build_one_dataset(
    wide: pd.DataFrame,
    long: pd.DataFrame,
    out_dir: Path,
    prefix: str,
) -> None:
    """Build events, athletes, scores, and unified CSV for one dataset (elite or NCAA)."""
    out_dir.mkdir(parents=True, exist_ok=True)

    events = build_events(wide)
    athletes = build_athletes(long)
    scores = build_scores(long)

    events.to_csv(out_dir / "events.csv", index=False)
    athletes.to_csv(out_dir / "athletes.csv", index=False)
    scores.to_csv(out_dir / "scores.csv", index=False)

    unified = long.copy()
    unified["athlete_id"] = unified["gymnast"].map(
        lambda x: slugify(normalize_athlete_name(x)) if pd.notna(x) else ""
    )
    unified_fn = f"{prefix}_unified.csv"
    unified.to_csv(out_dir / unified_fn, index=False)

    parquet_ok = False
    try:
        unified.to_parquet(out_dir / unified_fn.replace(".csv", ".parquet"), index=False)
        parquet_ok = True
    except ImportError:
        pass

    print(f"  [{prefix.upper()}]")
    print(f"    - events.csv      ({len(events)} event-page combos)")
    print(f"    - athletes.csv    ({len(athletes)} athletes)")
    print(f"    - scores.csv      ({len(scores)} score rows)")
    print(f"    - {unified_fn} ({len(unified)} rows)")
    if parquet_ok:
        print(f"    - {unified_fn.replace('.csv', '.parquet')}")


def main():
    base = Path(__file__).parent
    ext_dir = base / "data" / "extracted"
    unified_dir = base / "data" / "unified"

    built_any = False

    # ---- Elite ----
    elite_wide = ext_dir / "elite" / "elite_results_wide.csv"
    elite_long = ext_dir / "elite" / "elite_results_long.csv"
    # Fallback: legacy paths at extracted/ root
    if not elite_long.exists():
        elite_wide = ext_dir / "elite_results_wide.csv"
        elite_long = ext_dir / "elite_results_long.csv"

    if elite_long.exists():
        wide = pd.read_csv(elite_wide)
        long = pd.read_csv(elite_long)
        build_one_dataset(wide, long, unified_dir / "elite", "elite")
        built_any = True
    else:
        print("Elite: No data. Run giga_elite_extractor.py first.")

    # ---- NCAA (meet results only; roster excluded) ----
    ncaa_wide = ext_dir / "ncaa" / "ncaa_meet_results_wide.csv"
    ncaa_long = ext_dir / "ncaa" / "ncaa_meet_results_long.csv"

    if ncaa_long.exists():
        wide = pd.read_csv(ncaa_wide)
        long = pd.read_csv(ncaa_long)
        build_one_dataset(wide, long, unified_dir / "ncaa", "ncaa")
        built_any = True
    else:
        print("NCAA: No meet results. Run giga_ncaa_meet_extractor.py (roster is not included).")

    if built_any:
        print("\nBuilt datasets in data/unified/elite/ and/or data/unified/ncaa/")


if __name__ == "__main__":
    main()
