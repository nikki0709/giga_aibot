# GIGA Unified Data Schema

> **Goal**: Transform scattered HTML tables across Event Radar pages into an analytics-ready, normalized dataset.

---

## 1. Schema Overview

| Entity | Description | Primary Key |
|--------|-------------|-------------|
| **events** | Competition metadata (name, category, dates) | `event_id` |
| **result_pages** | Source page registry (URL, type, extraction status) | `page_slug` |
| **athletes** | Gymnast identity (normalized name, country) | `athlete_id` |
| **scores** | Individual apparatus or AA scores with D/E breakdown | `(page_slug, row_id, apparatus)` |

---

## 2. Entity Definitions

### 2.1 `events`

| Column | Type | Description |
|--------|------|-------------|
| `event_id` | str | `{dataset}_{event_category}_{event_name}` slug |
| `dataset` | str | Elite, NCAA |
| `event_category` | str | e.g. US National Champs, World Cup Series |
| `event_name` | str | e.g. 2025 US National Championships (Senior) |
| `year` | int | Extracted from event name |
| `competition_type` | str | AA, Team, Event Finals, Qualifications |

### 2.2 `result_pages`

| Column | Type | Description |
|--------|------|-------------|
| `page_slug` | str | URL path slug (e.g. `results_aa_day_1_xfinity_us_championships_2025`) |
| `source_url` | str | Full gigaprogym.com URL |
| `event_id` | str | FK → events |
| `page_type` | str | AA Day 1, Event Finals, Team Qualifications, etc. |
| `page_title` | str | Page display title |
| `extracted_at` | datetime | Last extraction timestamp |
| `extract_status` | str | success, error, pending |

### 2.3 `athletes` (derived/normalized)

| Column | Type | Description |
|--------|------|-------------|
| `athlete_id` | str | Normalized ID (e.g. `hezly_rivera`) |
| `display_name` | str | As shown on result page (may include club/school) |
| `name_normalized` | str | Cleaned name for matching |
| `country` | str | ISO or display (USA, GBR, etc.) |
| `province` | str | Canada/regional (e.g. Ontario) |
| `club_or_school` | str | Parsed from display_name if present |

### 2.4 `scores` (core fact table)

| Column | Type | Description |
|--------|------|-------------|
| `page_slug` | str | FK → result_pages |
| `row_id` | int | Row index within page extract |
| `place` | float | Rank/position (1, 2, 3, …) |
| `country` | str | Athlete country |
| `province` | str | Athlete province |
| `gymnast` | str | Raw display name |
| `apparatus` | str | VT, UB, BB, FX |
| `score_total` | float | E.g. 14.35 |
| `D` | float | D-score (difficulty) |
| `E` | float | E-score (execution) |
| `aa_total` | float | All-around total (if AA page) |
| `aa_total_2day` | float | 2-day combined (if applicable) |
| `team_total` | float | Team score (team pages) |
| `individual_total` | float | Individual contribution (team pages) |
| `nd` | float | Neutral deduction |
| `bonus` | float | Bonus points |
| `VT1_D`, `VT1_E`, `VT2_D`, `VT2_E` | float | Vault 1/2 breakdown (VT quals) |

---

## 3. Page Type → Parser Mapping

| Page Type | Parser | Output Shape |
|-----------|--------|--------------|
| AA Day 1/2, All-Around, AA Final | `parse_elite_aa` | 1 row per gymnast, 4 apparatus cols |
| Event Finals | `parse_elite_team_or_combined`* | Rows per gymnast per apparatus |
| Team Qualifications/Final | `parse_elite_team_or_combined` | Team + individual totals |
| Bars/Beam/Floor Qualifications | `parse_elite_single_apparatus` | 1 row per gymnast |
| Vault Qualifications | `parse_elite_vault_quals` | VT1/VT2 D-E |
| Recap | *(skipped)* | No tabular data |

\* Team pages with "Team" column need `Team`→`gymnast` mapping (e.g. Paris 2024 team final).

---

## 4. Current Data Sources (Table of Contents)

| File | Rows | Description |
|------|------|-------------|
| `data/index/results_web_pgs.csv` | 75 | Elite event result pages |
| `data/index/meet_results_pgs.csv` | ~40 | NCAA meet result pages |
| `data/index/NCAA_roster_pgs.csv` | ~86 | NCAA team rosters |
| `data/index/Team_pg_count+roster_url.csv` | ~87 | Team page counts |

---

## 5. Extracted Outputs

| File | Rows | Schema |
|------|------|--------|
| `data/extracted/elite_results_wide.csv` | 1,388 | One row per gymnast per page (wide VT/UB/BB/FX) |
| `data/extracted/elite_results_long.csv` | 5,132 | One row per gymnast per apparatus per page |
| `data/extracted/elite_extract_errors.csv` | 2 | Paris 2024 team pages (Team vs Gymnast column) |

---

## 6. Known Gaps & Fixes

1. **Paris 2024 Team pages**: HTML uses `Team` column (country name) instead of `Gymnast`. Add `Team`→`gymnast` alias in normalizer.
2. **Event Finals**: Table has 4 blocks (VT/UB/BB/FX finals). Verify parser produces correct apparatus-per-row.
3. **NCAA**: No extractor yet. `meet_results_pgs.csv` and `NCAA_roster_pgs.csv` are indexes only.
4. **Gymnast normalization**: Club/school suffixes (e.g. "Hezly Rivera WOGA") need consistent parsing for athlete deduplication.
