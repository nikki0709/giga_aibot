#!/usr/bin/env python3
"""
Extract NCAA meet results from gigaprogym.com collegiate meet pages.

Reads: data/index/meet_results_pgs.csv
Writes: data/extracted/ncaa/ncaa_meet_results_wide.csv, ncaa_meet_results_long.csv

Run: python giga_ncaa_meet_extractor.py
"""

from __future__ import annotations

import argparse
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import pandas as pd
import requests

APPARATUS = ["VT", "UB", "BB", "FX"]


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def slugify(text: str) -> str:
    s = (text or "").strip().lower()
    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")
    return s or "page"


def slug_from_url(url: str) -> str:
    path = urlparse(url).path.strip("/")
    return slugify(path)


def to_num(x):
    if pd.isna(x):
        return pd.NA
    s = str(x).replace("\xa0", " ").replace("–", "-").replace("—", "-").strip()
    if s in {"", "-"}:
        return pd.NA
    try:
        return float(s)
    except ValueError:
        pass
    s2 = re.sub(r"[^0-9.\-]+", "", s)
    if not s2:
        return pd.NA
    try:
        return float(s2)
    except ValueError:
        return pd.NA


@dataclass
class MeetMeta:
    dataset: str
    meet_name: str
    meet_type: str
    url: str
    team_1: str
    team_2: str
    team_3: str
    team_4: str

    @property
    def page_slug(self) -> str:
        return slug_from_url(self.url)


def fetch_html_with_cache(
    url: str,
    cache_dir: Path,
    force_refresh: bool = False,
    timeout: int = 30,
    max_retries: int = 5,
):
    cache_dir.mkdir(parents=True, exist_ok=True)
    slug = slug_from_url(url)
    cache_path = cache_dir / f"{slug}.html"

    if cache_path.exists() and not force_refresh:
        return cache_path.read_text(encoding="utf-8", errors="ignore")

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }

    last_err = None
    for attempt in range(max_retries):
        try:
            resp = requests.get(url, headers=headers, timeout=timeout)
            if resp.status_code == 200:
                html = resp.text
                cache_path.write_text(html, encoding="utf-8")
                time.sleep(1.0)
                return html
            if resp.status_code in (429, 503):
                time.sleep(2.0 * (2 ** attempt))
                last_err = f"HTTP {resp.status_code}"
                continue
            last_err = f"HTTP {resp.status_code}"
            time.sleep(1.0)
        except Exception as e:
            last_err = str(e)
            time.sleep(2.0 * (2 ** attempt))

    raise RuntimeError(f"Failed to fetch: {url} ({last_err})")


def _normalize_name(s: str) -> str:
    """Fix concatenated names like 'AlyssaArana' -> 'Alyssa Arana'."""
    if pd.isna(s) or not s:
        return ""
    s = str(s).strip()
    # Insert space before uppercase letters that follow lowercase
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", s)
    s = re.sub(r"([A-Z])([A-Z][a-z])", r"\1 \2", s)
    return s.strip() or str(s).strip()


def _find_col(df: pd.DataFrame, candidates: list[str]) -> str | None:
    cols = [str(c).lower() for c in df.columns]
    for cand in candidates:
        cand_l = cand.lower()
        for i, c in enumerate(df.columns):
            if cand_l in str(c).lower():
                return df.columns[i]
    return None


def parse_ncaa_meet(meta: MeetMeta, html: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Parse NCAA meet page. Table structure: Rank | VT | UB | BB | FX | AA.
    Team rows: 1, Florida, 49.375, 49.600, ...
    Gymnast rows: AlyssaArana, 9.850, ...
    """
    tables = pd.read_html(html)
    if not tables:
        raise ValueError("No tables found in HTML.")

    df = None
    for t in tables:
        t = t.copy()
        t.columns = [str(c).strip() for c in t.columns]
        # Look for VT/UB/BB/FX/AA columns
        has_vt = any("vt" in str(c).lower() for c in t.columns)
        has_ub = any("ub" in str(c).lower() or "bar" in str(c).lower() for c in t.columns)
        if has_vt or has_ub:
            df = t
            break

    if df is None:
        df = tables[0].copy()
        df.columns = [str(c).strip() for c in df.columns]

    # Normalize column names: ensure Rank, VT, UB, BB, FX, AA exist
    col_map = {}
    for c in df.columns:
        lc = str(c).lower()
        if lc in {"rank", "place", "pos"}:
            col_map[c] = "rank"
        elif "vt" in lc or "vault" in lc:
            col_map[c] = "VT"
        elif "ub" in lc or "bar" in lc or "uneven" in lc:
            col_map[c] = "UB"
        elif "bb" in lc or "beam" in lc:
            col_map[c] = "BB"
        elif "fx" in lc or "floor" in lc:
            col_map[c] = "FX"
        elif lc == "aa" or "total" in lc or "all" in lc:
            col_map[c] = "AA"
    df = df.rename(columns=col_map)

    # NCAA table: Rank | Name/Team | VT | UB | BB | FX | AA
    # Team rows: Rank=1/2/3/4, col1=team name
    # Gymnast rows: Rank=NaN, col1=gymnast name
    # Some pages use Unnamed: 0, Unnamed: 1 instead of Rank
    rank_col = "rank" if "rank" in df.columns else df.columns[0]
    name_col = "Unnamed: 1" if "Unnamed: 1" in df.columns else df.columns[1]
    for c in df.columns:
        if str(c).lower() == "rank":
            rank_col = c
            break
    for c in df.columns:
        if "unnamed" in str(c).lower() and c != rank_col:
            name_col = c
            break

    # Parse rows: team rows have rank 1-4, gymnast rows have name in col1
    current_team = ""
    current_place = None
    all_athletes = []

    for _, row in df.iterrows():
        rank_val = row.get(rank_col, row.iloc[0] if len(row) > 0 else None)
        name_val = row.get(name_col, row.iloc[1] if len(row) > 1 else None)

        # Team row: Rank is 1, 2, 3, or 4
        try:
            rn = int(float(rank_val)) if pd.notna(rank_val) else None
        except (ValueError, TypeError):
            rn = None
        if rn in (1, 2, 3, 4):
            current_place = rn
            if pd.notna(name_val) and str(name_val).strip():
                s = str(name_val).strip()
                if "[" in s:
                    s = s.split("[")[-1].replace("]", "").strip()
                current_team = s
            continue

        # Gymnast row: name in name_col
        name_raw = str(name_val).strip() if pd.notna(name_val) else ""
        if not name_raw or len(name_raw) < 2:
            continue
        if re.match(r"^[\d.]+$", name_raw):
            continue

        name = _normalize_name(name_raw)
        if not name:
            continue

        # Get scores from VT, UB, BB, FX columns
        scores = {}
        for ap in ["VT", "UB", "BB", "FX"]:
            if ap in row.index:
                v = to_num(row[ap])
                if pd.notna(v) and 0 < v <= 10.0:
                    scores[ap] = v

        aa_val = to_num(row["AA"]) if "AA" in row.index else pd.NA

        for ap, sc in scores.items():
            all_athletes.append({
                "dataset": meta.dataset,
                "event_category": "NCAA",
                "event_name": meta.meet_name,
                "page_type": meta.meet_type,
                "page_title": meta.meet_name,
                "source_url": meta.url,
                "page_slug": meta.page_slug,
                "extracted_at": now_iso(),
                "place": current_place,
                "country": current_team,  # Use team as country for NCAA
                "province": pd.NA,
                "gymnast": name,
                "aa_total": aa_val,
                "aa_total_2day": pd.NA,
                "nd": pd.NA,
                "bonus": pd.NA,
                "apparatus": ap,
                "score_total": sc,
                "D": pd.NA,
                "E": pd.NA,
                "team_total": pd.NA,
                "individual_total": pd.NA,
                "VT1_D": pd.NA,
                "VT1_E": pd.NA,
                "VT2_D": pd.NA,
                "VT2_E": pd.NA,
            })

    if not all_athletes:
        raise ValueError(f"[NCAA Meet] No athlete rows parsed. Columns={list(df.columns)}")

    long_df = pd.DataFrame(all_athletes)

    # Build wide format
    wide_df = long_df.groupby(
        ["dataset", "event_category", "event_name", "page_type", "page_slug", "source_url",
         "extracted_at", "place", "country", "province", "gymnast", "aa_total"],
        dropna=False
    ).agg({
        "apparatus": "first",
        "score_total": lambda x: dict(zip(
            long_df.loc[x.index, "apparatus"],
            long_df.loc[x.index, "score_total"]
        )),
    }).reset_index()

    # Flatten score_total dict into VT_total, UB_total, etc.
    wide_df = long_df.drop_duplicates(
        subset=["page_slug", "gymnast"],
        keep="first"
    )[["dataset", "event_category", "event_name", "page_type", "page_title", "source_url",
      "page_slug", "extracted_at", "place", "country", "province", "gymnast", "aa_total",
      "aa_total_2day", "nd", "bonus"]].copy()

    for ap in APPARATUS:
        ap_rows = long_df[long_df["apparatus"] == ap][["page_slug", "gymnast", "score_total"]]
        ap_map = ap_rows.set_index(["page_slug", "gymnast"])["score_total"].to_dict()
        wide_df[f"{ap}_total"] = wide_df.apply(
            lambda r: ap_map.get((r["page_slug"], r["gymnast"]), pd.NA),
            axis=1
        )
        wide_df[f"{ap}_D"] = pd.NA
        wide_df[f"{ap}_E"] = pd.NA

    return wide_df, long_df


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--index", default="data/index/meet_results_pgs.csv")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--force-refresh", action="store_true")
    args = parser.parse_args()

    idx = pd.read_csv(args.index)
    idx.columns = [str(c).strip() for c in idx.columns]

    col_url = "Page Link URL" if "Page Link URL" in idx.columns else "GIGA webpage url slug"
    if col_url not in idx.columns:
        col_url = idx.columns[2] if len(idx.columns) > 2 else idx.columns[0]

    meet_name_col = "Meet page name" if "Meet page name" in idx.columns else idx.columns[1]
    meet_type_col = "Meet type" if "Meet type" in idx.columns else "Dual"

    base = Path(__file__).parent
    cache_dir = base / "cache_html"
    out_dir = base / "data" / "extracted" / "ncaa"
    out_dir.mkdir(parents=True, exist_ok=True)

    rows = idx.to_dict("records")
    if args.limit:
        rows = rows[: args.limit]

    all_wide = []
    all_long = []
    errors = []

    for r in rows:
        url = str(r.get(col_url, "")).strip()
        if not url or url.lower() in {"nan", "none"}:
            continue
        if not url.startswith("http"):
            url = "https://gigaprogym.com" + (url if url.startswith("/") else "/" + url)

        meta = MeetMeta(
            dataset="NCAA",
            meet_name=str(r.get(meet_name_col, "Unknown")),
            meet_type=str(r.get(meet_type_col, "Dual")),
            url=url,
            team_1=str(r.get("Team 1", "")),
            team_2=str(r.get("Team 2", "")),
            team_3=str(r.get("Team 3", "")),
            team_4=str(r.get("Team 4", "")),
        )

        try:
            html = fetch_html_with_cache(url, cache_dir, force_refresh=args.force_refresh)
            wide, long = parse_ncaa_meet(meta, html)
            all_wide.append(wide)
            all_long.append(long)
            print(f"OK  [{meta.meet_type}] {meta.meet_name[:50]}...")
        except Exception as e:
            errors.append({"url": url, "meet": meta.meet_name, "error": str(e)})
            print(f"ERR [{meta.meet_type}] {meta.meet_name[:50]} -> {e}")

    if all_wide:
        wide_out = pd.concat(all_wide, ignore_index=True)
        long_out = pd.concat(all_long, ignore_index=True)
        wide_out.to_csv(out_dir / "ncaa_meet_results_wide.csv", index=False)
        long_out.to_csv(out_dir / "ncaa_meet_results_long.csv", index=False)
        print(f"\nSaved {len(wide_out)} wide rows, {len(long_out)} long rows to data/extracted/ncaa/")
    if errors:
        pd.DataFrame(errors).to_csv(out_dir / "ncaa_meet_extract_errors.csv", index=False)
        print(f"Errors: {len(errors)} -> ncaa_meet_extract_errors.csv")


if __name__ == "__main__":
    main()
