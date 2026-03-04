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

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None

APPARATUS = ["VT", "UB", "BB", "FX"]

# ------------------ helpers ------------------

def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def slugify(text: str) -> str:
    s = (text or "").strip().lower()
    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")
    return s or "page"


def slug_from_url(url: str) -> str:
    path = urlparse(url).path.strip("/")
    return slugify(path)


def clean_str(x):
    if pd.isna(x):
        return pd.NA
    s = str(x).strip()
    return s if s else pd.NA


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


# D/E pattern like "5.0 / 9.100*"
DE_RE = re.compile(r"([0-9.]+)\s*/\s*([0-9.]+)")

# first float anywhere (used for totals)
TOTAL_RE = re.compile(r"([0-9]+\.[0-9]+)")


def parse_total_and_de(cell):
    """
    Elite AA pages often store both total and D/E in the SAME cell, e.g.
      '13.800\\n5.0 / 9.100*'
    Return: (total, D, E)
    """
    if pd.isna(cell):
        return pd.NA, pd.NA, pd.NA

    s = str(cell).replace("\xa0", " ").strip()
    if s in {"", "-", "—", "–"}:
        return pd.NA, pd.NA, pd.NA

    m = TOTAL_RE.search(s)
    total = float(m.group(1)) if m else pd.NA

    d = e = pd.NA
    m2 = DE_RE.search(s)
    if m2:
        d = float(m2.group(1))
        e = float(m2.group(2))

    return total, d, e


def find_col(df: pd.DataFrame, candidates: list[str]) -> str | None:
    cols = list(df.columns)
    lower_map = {c.lower(): c for c in cols}
    for cand in candidates:
        if cand.lower() in lower_map:
            return lower_map[cand.lower()]
    return None


def find_col_contains(df: pd.DataFrame, substr: str) -> str | None:
    """First column whose name contains substr (case-insensitive)."""
    for c in df.columns:
        if substr.lower() in str(c).lower():
            return c
    return None


# Place cell may be "1 AIN" (number + country) or just "1" / 1.0
PLACE_COUNTRY_RE = re.compile(r"^(\d+)\s+([A-Z]{2,4})$", re.IGNORECASE)


def _split_place_country(place_val, country_val):
    """
    If place is '1 AIN', return (1, 'AIN').
    If place is numeric (1, 1.0), return (int, country_val).
    """
    if pd.isna(place_val) or str(place_val).strip() == "":
        return pd.NA, country_val
    s = str(place_val).replace("\xa0", " ").strip()
    m = PLACE_COUNTRY_RE.match(s)
    if m:
        return int(m.group(1)), m.group(2).upper()
    num_m = re.match(r"^(\d+)(?:\.0)?$", s)
    if num_m:
        return int(num_m.group(1)), country_val
    return place_val, country_val


def normalize_common(df: pd.DataFrame) -> pd.DataFrame:
    rename = {}
    for c in df.columns:
        lc = str(c).strip().lower()
        if lc in {"place", "rank"}:
            rename[c] = "place"
        elif lc in {"gymnast", "gymnast name", "name"}:
            rename[c] = "gymnast"
        elif lc == "country":
            rename[c] = "country"
        elif lc == "province":
            rename[c] = "province"
        elif lc in {"nd", "neutral deductions", "neutral deduction"}:
            rename[c] = "nd"
        elif lc == "bonus":
            rename[c] = "bonus"
        elif lc in {"aa", "aa total", "total"}:
            rename[c] = "aa_total"
        elif lc in {"2-day aa total", "2 day aa total", "2-day total"}:
            rename[c] = "aa_total_2day"
        elif lc == "team total":
            rename[c] = "team_total"
        elif lc == "individual total":
            rename[c] = "individual_total"

    df = df.rename(columns=rename)

    for col in ["gymnast", "country", "province"]:
        if col in df.columns:
            df[col] = df[col].map(clean_str)

    # Split "1 AIN" -> place=1, country=AIN; normalize numeric place to int
    if "place" in df.columns:
        country_series = df["country"] if "country" in df.columns else pd.Series([pd.NA] * len(df))
        places, countries = zip(
            *[_split_place_country(p, c) for p, c in zip(df["place"], country_series)]
        )
        df["place"] = list(places)
        if "country" not in df.columns:
            df["country"] = list(countries)
        else:
            # Use extracted country when original was empty
            df["country"] = [
                co if (pd.notna(co) and str(co).strip()) else c
                for c, co in zip(df["country"], countries)
            ]

    return df


# ------------------ HTTP fetch with caching + retry ------------------

def fetch_html_with_cache(
    url: str,
    cache_dir: Path,
    force_refresh: bool = False,
    timeout: int = 30,
    max_retries: int = 7,
    base_sleep: float = 2.0,
    success_sleep: float = 1.2,
):
    """
    - Cache each page html to cache_html/<slug>.html
    - Retry on 429/503 with exponential backoff
    - Add browser-like User-Agent
    """
    cache_dir.mkdir(parents=True, exist_ok=True)
    slug = slug_from_url(url)
    cache_path = cache_dir / f"{slug}.html"

    if cache_path.exists() and not force_refresh:
        return cache_path.read_text(encoding="utf-8", errors="ignore")

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/123.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Connection": "keep-alive",
    }

    session = requests.Session()
    last_err = None

    for attempt in range(max_retries):
        try:
            resp = session.get(url, headers=headers, timeout=timeout)
            if resp.status_code == 200:
                html = resp.text
                cache_path.write_text(html, encoding="utf-8")
                time.sleep(success_sleep)
                return html

            if resp.status_code in (429, 503):
                sleep_s = base_sleep * (2 ** attempt)
                ra = resp.headers.get("Retry-After")
                if ra and ra.isdigit():
                    sleep_s = max(sleep_s, int(ra))
                time.sleep(sleep_s)
                last_err = f"HTTP {resp.status_code}: rate limited"
                continue

            last_err = f"HTTP {resp.status_code}"
            time.sleep(base_sleep)

        except Exception as e:
            last_err = str(e)
            time.sleep(base_sleep * (2 ** attempt))

    raise RuntimeError(f"Failed to fetch after retries: {url} ({last_err})")


def read_first_table_from_html(html: str) -> pd.DataFrame:
    tables = pd.read_html(html)
    if not tables:
        raise ValueError("No tables found in HTML.")
    df = tables[0].copy()
    df.columns = [str(c).strip() for c in df.columns]
    return df


def read_all_tables_from_html(html: str) -> list[pd.DataFrame]:
    """Return all HTML tables as a list of DataFrames."""
    tables = pd.read_html(html)
    out = []
    for t in tables:
        df = t.copy()
        df.columns = [str(c).strip() for c in df.columns]
        out.append(df)
    return out


# ------------------ meta ------------------

@dataclass
class PageMeta:
    dataset: str
    event_category: str
    event_name: str
    page_type: str
    page_title: str
    url: str

    @property
    def page_slug(self) -> str:
        return slug_from_url(self.url)


# ------------------ parsers ------------------

# 2-day AA finals use a continuation row: second row has "112.000 Final" (total) in Gymnast column.
# Filter these out—they are score labels, not gymnasts.
SCORE_FINAL_RE = re.compile(r"^\d+\.?\d*\s*Final$", re.IGNORECASE)


def parse_elite_aa(meta: PageMeta, html: str):
    """
    Handles Elite AA pages like your screenshot:
    Columns include:
      Gymnast | AA Total | VT D / E | UB D / E | BB D / E | FX D / E | ND
    Each VT/UB/BB/FX cell contains:
      total (line1)
      D / E (line2)
    2-day finals: second row per gymnast has "112.000 Final" in Gymnast column—we filter those.
    """
    df = normalize_common(read_first_table_from_html(html))

    if "gymnast" not in df.columns:
        for c in df.columns:
            if "gymnast" in str(c).lower():
                df = df.rename(columns={c: "gymnast"})
                break
    if "gymnast" not in df.columns:
        raise ValueError(f"[AA] No gymnast column. Columns={list(df.columns)}")

    df = df[df["gymnast"].notna()].copy()
    # Drop continuation rows where Gymnast column holds "112.000 Final" etc. (score label, not name)
    df = df[~df["gymnast"].astype(str).str.strip().str.match(SCORE_FINAL_RE)].copy()

    base = pd.DataFrame({
        "dataset": meta.dataset,
        "event_category": meta.event_category,
        "event_name": meta.event_name,
        "page_type": meta.page_type,
        "page_title": meta.page_title,
        "source_url": meta.url,
        "page_slug": meta.page_slug,
        "extracted_at": now_iso(),
        "place": df["place"] if "place" in df.columns else pd.NA,
        "country": df["country"] if "country" in df.columns else pd.NA,
        "province": df["province"] if "province" in df.columns else pd.NA,
        "gymnast": df["gymnast"],
        "aa_total": df["aa_total"].map(to_num) if "aa_total" in df.columns else pd.NA,
        "aa_total_2day": df["aa_total_2day"].map(to_num) if "aa_total_2day" in df.columns else pd.NA,
        "nd": df["nd"].map(to_num) if "nd" in df.columns else pd.NA,
        "bonus": df["bonus"].map(to_num) if "bonus" in df.columns else pd.NA,
    })

    wide = base.copy()

    for ap in APPARATUS:
        # Many Elite AA pages do NOT have ap total column; they have only "<ap> D / E"
        total_col = ap if ap in df.columns else None

        de_col = None
        for c in df.columns:
            sc = str(c)
            if ap in sc and ("D / E" in sc or "d / e" in sc.lower()):
                de_col = c
                break

        if total_col:
            # uncommon
            wide[f"{ap}_total"] = df[total_col].map(to_num)
            wide[f"{ap}_D"] = pd.NA
            wide[f"{ap}_E"] = pd.NA
            if de_col:
                parsed = df[de_col].map(lambda x: parse_total_and_de(x)[1:])
                wide[f"{ap}_D"] = [p[0] for p in parsed]
                wide[f"{ap}_E"] = [p[1] for p in parsed]
        else:
            if not de_col:
                wide[f"{ap}_total"] = pd.NA
                wide[f"{ap}_D"] = pd.NA
                wide[f"{ap}_E"] = pd.NA
            else:
                parsed = df[de_col].map(parse_total_and_de)
                wide[f"{ap}_total"] = [p[0] for p in parsed]
                wide[f"{ap}_D"] = [p[1] for p in parsed]
                wide[f"{ap}_E"] = [p[2] for p in parsed]

    # long format
    long_rows = []
    for _, r in wide.iterrows():
        for ap in APPARATUS:
            long_rows.append({
                **{k: r.get(k) for k in base.columns},
                "apparatus": ap,
                "score_total": r.get(f"{ap}_total", pd.NA),
                "D": r.get(f"{ap}_D", pd.NA),
                "E": r.get(f"{ap}_E", pd.NA),
            })
    long = pd.DataFrame(long_rows)
    return wide, long


def parse_elite_single_apparatus(meta: PageMeta, html: str):
    """
    Bars/Beam/Floor quals:
      Place, Country, Gymnast, <AP> Score, D-score, E-score, Bonus, ND
    """
    df = normalize_common(read_first_table_from_html(html))

    if "gymnast" not in df.columns:
        col = find_col(df, ["Gymnast"])
        if col:
            df = df.rename(columns={col: "gymnast"})
    if "gymnast" not in df.columns:
        raise ValueError(f"[Single apparatus] No gymnast column. Columns={list(df.columns)}")

    df = df[df["gymnast"].notna()].copy()

    text = f"{meta.page_type} {meta.page_title} {meta.url}".lower()
    if "bars" in text or "ub" in text:
        ap = "UB"
    elif "beam" in text or "bb" in text:
        ap = "BB"
    elif "floor" in text or "fx" in text:
        ap = "FX"
    else:
        ap = "UNK"

    score_col = None
    for c in df.columns:
        if "score" in str(c).lower():
            score_col = c
            break

    d_col = find_col(df, ["D-score", "D score", "D"])
    e_col = find_col(df, ["E-score", "E score", "E"])

    wide = pd.DataFrame({
        "dataset": meta.dataset,
        "event_category": meta.event_category,
        "event_name": meta.event_name,
        "page_type": meta.page_type,
        "page_title": meta.page_title,
        "source_url": meta.url,
        "page_slug": meta.page_slug,
        "extracted_at": now_iso(),
        "place": df["place"] if "place" in df.columns else pd.NA,
        "country": df["country"] if "country" in df.columns else pd.NA,
        "gymnast": df["gymnast"],
        "apparatus": ap,
        "score_total": df[score_col].map(to_num) if score_col else pd.NA,
        "D": df[d_col].map(to_num) if d_col else pd.NA,
        "E": df[e_col].map(to_num) if e_col else pd.NA,
        "bonus": df["bonus"].map(to_num) if "bonus" in df.columns else pd.NA,
        "nd": df["nd"].map(to_num) if "nd" in df.columns else pd.NA,
    })
    return wide, wide.copy()


def parse_elite_vault_quals(meta: PageMeta, html: str):
    """
    Vault quals:
      Place, Country, Gymnast, VT Score, VT1 D-E, VT2 D-E, Bonus, ND
    VT1/VT2 cells often look like "5.4 / 8.800*"
    """
    df = normalize_common(read_first_table_from_html(html))

    if "gymnast" not in df.columns:
        col = find_col(df, ["Gymnast"])
        if col:
            df = df.rename(columns={col: "gymnast"})
    if "gymnast" not in df.columns:
        raise ValueError(f"[Vault] No gymnast column. Columns={list(df.columns)}")

    df = df[df["gymnast"].notna()].copy()

    score_col = None
    for c in df.columns:
        if "score" in str(c).lower():
            score_col = c
            break

    vt1_col = None
    vt2_col = None
    for c in df.columns:
        lc = str(c).lower()
        if "vt1" in lc:
            vt1_col = c
        if "vt2" in lc:
            vt2_col = c

    def parse_de_only(cell):
        if pd.isna(cell):
            return pd.NA, pd.NA
        s = str(cell).replace("\xa0", " ").strip()
        m = DE_RE.search(s)
        if not m:
            return pd.NA, pd.NA
        return float(m.group(1)), float(m.group(2))

    vt1_parsed = df[vt1_col].map(parse_de_only) if vt1_col else [(pd.NA, pd.NA)] * len(df)
    vt2_parsed = df[vt2_col].map(parse_de_only) if vt2_col else [(pd.NA, pd.NA)] * len(df)

    wide = pd.DataFrame({
        "dataset": meta.dataset,
        "event_category": meta.event_category,
        "event_name": meta.event_name,
        "page_type": meta.page_type,
        "page_title": meta.page_title,
        "source_url": meta.url,
        "page_slug": meta.page_slug,
        "extracted_at": now_iso(),
        "place": df["place"] if "place" in df.columns else pd.NA,
        "country": df["country"] if "country" in df.columns else pd.NA,
        "gymnast": df["gymnast"],
        "apparatus": "VT",
        "score_total": df[score_col].map(to_num) if score_col else pd.NA,
        "VT1_D": [p[0] for p in vt1_parsed],
        "VT1_E": [p[1] for p in vt1_parsed],
        "VT2_D": [p[0] for p in vt2_parsed],
        "VT2_E": [p[1] for p in vt2_parsed],
        "bonus": df["bonus"].map(to_num) if "bonus" in df.columns else pd.NA,
        "nd": df["nd"].map(to_num) if "nd" in df.columns else pd.NA,
    })
    return wide, wide.copy()


# Paris-style team tables use "Team" for both country (header row) and gymnast names (nested rows).
# Filter out team summary rows so we keep only individual gymnast rows.
TEAM_HEADER_VALUES = frozenset({
    "usa", "italy", "brazil", "great britain", "canada", "china", "france", "japan",
    "netherlands", "spain", "germany", "australia", "belgium", "romania", "korea",
    "great britian", "united states",
})

# Map data-team codes to display names for consistency with other pages
TEAM_CODE_TO_COUNTRY = {
    "USA": "United States", "ITA": "Italy", "BRA": "Brazil", "GBR": "Great Britain",
    "CAN": "Canada", "CHN": "China", "FRA": "France", "JPN": "Japan",
    "NED": "Netherlands", "ESP": "Spain", "GER": "Germany", "AUS": "Australia",
    "BEL": "Belgium", "ROU": "Romania", "KOR": "South Korea",
}


def _parse_gymnast_rows_with_team(html: str) -> list[tuple[str, str]] | None:
    """Extract (country, gymnast) from tr.gymnast-row data attributes. Returns None if no BS4."""
    if BeautifulSoup is None:
        return None
    soup = BeautifulSoup(html, "html.parser")
    rows = soup.find_all("tr", class_="gymnast-row")
    if not rows:
        return None
    result = []
    for tr in rows:
        team = tr.get("data-team", "")
        athlete = tr.get("data-athlete", "")
        if not athlete:
            tds = tr.find_all("td")
            if len(tds) >= 2:
                athlete = " ".join(tds[1].get_text(strip=True).split())
        country = TEAM_CODE_TO_COUNTRY.get(team.upper(), team) if team else ""
        result.append((country, athlete))
    return result if result else None


def parse_elite_team_or_combined(meta: PageMeta, html: str):
    """
    Team quals/finals and some combined qualification pages:
      Place, Country, Team Total, Gymnast, Individual Total, VT/UB/BB/FX D-E, ND
    Paris 2024 style: "Team" column has country (header) and gymnast names (nested rows).
    Cells for VT/UB/BB/FX may be like '5.4 / 8.800*' OR sometimes contain totals too.
    """
    df = normalize_common(read_first_table_from_html(html))

    if "gymnast" not in df.columns:
        for c in df.columns:
            if "gymnast" in str(c).lower():
                df = df.rename(columns={c: "gymnast"})
                break
    team_source = False  # Paris-style: Team column used for gymnast names
    if "gymnast" not in df.columns:
        team_col = find_col(df, ["Team"])
        if team_col:
            df = df.rename(columns={team_col: "gymnast"})
            df = df[~df["gymnast"].fillna("").astype(str).str.strip().str.lower().isin(TEAM_HEADER_VALUES)]
            team_source = True
        else:
            raise ValueError(f"[Team/Combined] No gymnast column. Columns={list(df.columns)}")

    df = df[df["gymnast"].notna()].copy()

    country_vals = pd.NA
    if team_source and BeautifulSoup:
        parsed = _parse_gymnast_rows_with_team(html)
        if parsed and len(parsed) == len(df):
            country_vals = pd.Series([r[0] for r in parsed], index=df.index)
    if country_vals is pd.NA and "country" in df.columns:
        country_vals = df["country"]

    base = pd.DataFrame({
        "dataset": meta.dataset,
        "event_category": meta.event_category,
        "event_name": meta.event_name,
        "page_type": meta.page_type,
        "page_title": meta.page_title,
        "source_url": meta.url,
        "page_slug": meta.page_slug,
        "extracted_at": now_iso(),
        "place": df["place"] if "place" in df.columns else pd.NA,
        "country": country_vals,
        "gymnast": df["gymnast"],
        "team_total": df["team_total"].map(to_num) if "team_total" in df.columns else pd.NA,
        "individual_total": df["individual_total"].map(to_num) if "individual_total" in df.columns else pd.NA,
        "nd": df["nd"].map(to_num) if "nd" in df.columns else pd.NA,
        "bonus": df["bonus"].map(to_num) if "bonus" in df.columns else pd.NA,
    })

    def parse_cell_total_and_de(cell):
        """Extract (total, D, E). Paris-style cells have '14.9\\n5.6/9.3'; others may have only D/E."""
        total, d, e = parse_total_and_de(cell)
        # If total looks like D-score (typical 4-7), treat as D/E-only cell
        if total is not pd.NA and total < 10:
            total = pd.NA
        return total, d, e

    wide = base.copy()
    for ap in APPARATUS:
        de_col = None
        for c in df.columns:
            sc = str(c)
            if ap in sc and ("D / E" in sc or "d / e" in sc.lower()):
                de_col = c
                break

        if de_col:
            parsed = df[de_col].map(parse_cell_total_and_de)
            wide[f"{ap}_total"] = [p[0] for p in parsed]
            wide[f"{ap}_D"] = [p[1] for p in parsed]
            wide[f"{ap}_E"] = [p[2] for p in parsed]
        else:
            wide[f"{ap}_total"] = pd.NA
            wide[f"{ap}_D"] = pd.NA
            wide[f"{ap}_E"] = pd.NA

    long_rows = []
    for _, r in wide.iterrows():
        for ap in APPARATUS:
            long_rows.append({
                **{k: r.get(k) for k in base.columns},
                "apparatus": ap,
                "score_total": r.get(f"{ap}_total", pd.NA),
                "D": r.get(f"{ap}_D", pd.NA),
                "E": r.get(f"{ap}_E", pd.NA),
            })
    long = pd.DataFrame(long_rows)
    return wide, long


def _parse_bonus_nd(cell):
    """Parse combined Bonus+ND cell e.g. '+0.2\\n' or '+0.2\\n–0.1'."""
    bonus = nd = pd.NA
    if pd.isna(cell) or str(cell).strip() == "":
        return bonus, nd
    s = str(cell).replace("\xa0", " ").replace("–", "-").strip()
    m = re.search(r"\+\s*([0-9.]+)", s)
    if m:
        bonus = float(m.group(1))
    m2 = re.search(r"-\s*([0-9.]+)", s)
    if m2:
        nd = -float(m2.group(1))
    return bonus, nd


def parse_elite_event_finals_multi_table(meta: PageMeta, html: str):
    """
    Paris World Challenge Cup style: 4 separate tables (Vault, UB, BB, FX).
    Vault: Place+Country, Gymnast, Score (avg), VT 1 D/E, VT 2 D/E, Bonus ND
    UB/BB/FX: Place+Country, Gymnast, Score (D/E), ND
    """
    tables = read_all_tables_from_html(html)
    long_rows = []
    non_vault_idx = 0

    for df_raw in tables:
        df = normalize_common(df_raw.copy())
        if "gymnast" not in df.columns:
            for c in df.columns:
                if "gymnast" in str(c).lower():
                    df = df.rename(columns={c: "gymnast"})
                    break
        if "gymnast" not in df.columns or len(df) < 2:
            continue
        df = df[df["gymnast"].notna()].copy()

        is_vault = any("vt 1" in str(c).lower() or "vt1" in str(c).lower() for c in df.columns)

        if is_vault:
            ap = "VT"
            score_col = find_col_contains(df, "score")
            vt1_col = find_col_contains(df, "vt 1") or find_col_contains(df, "vt1")
            vt2_col = find_col_contains(df, "vt 2") or find_col_contains(df, "vt2")
            bonus_nd_col = find_col_contains(df, "bonus")

            score_total = df[score_col].map(to_num) if score_col else pd.Series([pd.NA] * len(df))
            vt1_parsed = df[vt1_col].map(parse_total_and_de) if vt1_col else [(pd.NA, pd.NA, pd.NA)] * len(df)
            vt2_parsed = df[vt2_col].map(parse_total_and_de) if vt2_col else [(pd.NA, pd.NA, pd.NA)] * len(df)
            bonus_nd = df[bonus_nd_col].map(_parse_bonus_nd) if bonus_nd_col else [(pd.NA, pd.NA)] * len(df)

            for i in range(len(df)):
                r = df.iloc[i]
                vt1 = vt1_parsed[i] if isinstance(vt1_parsed, list) else vt1_parsed.iloc[i]
                vt2 = vt2_parsed[i] if isinstance(vt2_parsed, list) else vt2_parsed.iloc[i]
                bn = bonus_nd[i] if isinstance(bonus_nd, list) else bonus_nd.iloc[i]
                long_rows.append({
                    "dataset": meta.dataset,
                    "event_category": meta.event_category,
                    "event_name": meta.event_name,
                    "page_type": meta.page_type,
                    "page_title": meta.page_title,
                    "source_url": meta.url,
                    "page_slug": meta.page_slug,
                    "extracted_at": now_iso(),
                    "place": r.get("place", pd.NA),
                    "country": r.get("country", pd.NA),
                    "province": pd.NA,
                    "gymnast": r["gymnast"],
                    "aa_total": pd.NA,
                    "aa_total_2day": pd.NA,
                    "nd": bn[1],
                    "bonus": bn[0],
                    "apparatus": "VT",
                    "score_total": score_total.iloc[i] if score_col else pd.NA,
                    "D": vt1[1] if vt1 else pd.NA,
                    "E": vt1[2] if vt1 else pd.NA,
                    "team_total": pd.NA,
                    "individual_total": pd.NA,
                    "VT1_D": vt1[1] if vt1 else pd.NA,
                    "VT1_E": vt1[2] if vt1 else pd.NA,
                    "VT2_D": vt2[1] if vt2 else pd.NA,
                    "VT2_E": vt2[2] if vt2 else pd.NA,
                })
        else:
            if non_vault_idx >= 3:
                continue
            ap = ["UB", "BB", "FX"][non_vault_idx]
            non_vault_idx += 1
            score_col = find_col_contains(df, "score")
            nd_col = find_col_contains(df, "nd")
            parsed = df[score_col].map(parse_total_and_de) if score_col else [(pd.NA, pd.NA, pd.NA)] * len(df)

            for i in range(len(df)):
                r = df.iloc[i]
                p = parsed[i] if isinstance(parsed, list) else parsed.iloc[i]
                nd_val = df[nd_col].map(to_num).iloc[i] if nd_col else pd.NA
                long_rows.append({
                    "dataset": meta.dataset,
                    "event_category": meta.event_category,
                    "event_name": meta.event_name,
                    "page_type": meta.page_type,
                    "page_title": meta.page_title,
                    "source_url": meta.url,
                    "page_slug": meta.page_slug,
                    "extracted_at": now_iso(),
                    "place": r.get("place", pd.NA),
                    "country": r.get("country", pd.NA),
                    "province": pd.NA,
                    "gymnast": r["gymnast"],
                    "aa_total": pd.NA,
                    "aa_total_2day": pd.NA,
                    "nd": nd_val,
                    "bonus": pd.NA,
                    "apparatus": ap,
                    "score_total": p[0] if p else pd.NA,
                    "D": p[1] if p else pd.NA,
                    "E": p[2] if p else pd.NA,
                    "team_total": pd.NA,
                    "individual_total": pd.NA,
                    "VT1_D": pd.NA,
                    "VT1_E": pd.NA,
                    "VT2_D": pd.NA,
                    "VT2_E": pd.NA,
                })

    long = pd.DataFrame(long_rows)
    return long, long


# ------------------ router ------------------

def choose_parser(meta: PageMeta):
    pt = (meta.page_type or "").lower()
    title = (meta.page_title or "").lower()
    url = (meta.url or "").lower()

    # skip recap
    if "recap" in pt or "recap" in title or "/recap" in url:
        return None

    if "vault" in pt or "vault" in title:
        return parse_elite_vault_quals

    if any(k in pt for k in ["bars", "beam", "floor"]):
        return parse_elite_single_apparatus

    if "aa" in pt or "all-around" in pt or "all around" in pt:
        return parse_elite_aa

    # Paris World Challenge Cup style: 4 separate tables (Vault, UB, BB, FX)
    if ("event finals" in pt or "event final" in pt) and "paris" in url and "challenge" in url:
        return parse_elite_event_finals_multi_table

    if "team" in pt or "qualifications" in pt or "finals" in pt:
        return parse_elite_team_or_combined

    return parse_elite_aa


# ------------------ main ------------------

def load_index(path: str) -> pd.DataFrame:
    idx = pd.read_csv(path)
    idx.columns = [str(c).strip() for c in idx.columns]
    return idx


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--index", default="data/index/results_web_pgs.csv", help="CSV file with Page Link URL etc.")
    parser.add_argument("--limit", type=int, default=0, help="0=all rows, otherwise run first N")
    parser.add_argument("--force-refresh", action="store_true", help="Ignore cache and refetch")
    args = parser.parse_args()

    idx = load_index(args.index)

    col_dataset = find_col(idx, ["Data Set", "Dataset"]) or "Data Set"
    col_cat = find_col(idx, ["Event Category"]) or "Event Category"
    col_event = find_col(idx, ["Event Name"]) or "Event Name"
    col_type = find_col(idx, ["Page Type"]) or "Page Type"
    col_title = find_col(idx, ["Page Title"]) or "Page Title"
    col_url = find_col(idx, ["Page Link URL", "Page Link Url", "URL"]) or "Page Link URL"

    rows = idx.to_dict("records")
    if args.limit and args.limit > 0:
        rows = rows[: args.limit]

    cache_dir = Path("cache_html")

    all_wide = []
    all_long = []
    errors = []

    for r in rows:
        meta = PageMeta(
            dataset=str(r.get(col_dataset, "Elite")),
            event_category=str(r.get(col_cat, "")),
            event_name=str(r.get(col_event, "")),
            page_type=str(r.get(col_type, "")),
            page_title=str(r.get(col_title, "")),
            url=str(r.get(col_url, "")),
        )

        if not meta.url or meta.url.lower() in {"nan", "none"}:
            continue

        chosen = choose_parser(meta)
        if chosen is None:
            continue

        try:
            html = fetch_html_with_cache(meta.url, cache_dir, force_refresh=args.force_refresh)
            wide, long = chosen(meta, html)
            all_wide.append(wide)
            all_long.append(long)
            print(f"OK  [{meta.page_type}] {meta.url}")
        except Exception as e:
            errors.append({"url": meta.url, "page_type": meta.page_type, "error": str(e)})
            print(f"ERR [{meta.page_type}] {meta.url} -> {e}")

    wide_out = pd.concat(all_wide, ignore_index=True) if all_wide else pd.DataFrame()
    long_out = pd.concat(all_long, ignore_index=True) if all_long else pd.DataFrame()

    out_dir = Path("data/extracted")
    out_dir.mkdir(parents=True, exist_ok=True)
    wide_out.to_csv(out_dir / "elite_results_wide.csv", index=False)
    long_out.to_csv(out_dir / "elite_results_long.csv", index=False)
    pd.DataFrame(errors).to_csv(out_dir / "elite_extract_errors.csv", index=False)

    print("\nSaved:")
    print(" - data/extracted/elite_results_wide.csv rows =", len(wide_out))
    print(" - data/extracted/elite_results_long.csv rows =", len(long_out))
    if errors:
        print(" - data/extracted/elite_extract_errors.csv (check remaining issues)")


if __name__ == "__main__":
    main()
