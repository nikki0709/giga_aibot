# GIGA Data Catalog (Table of Contents)

**Web pages = raw data**. These CSVs index which pages exist and what to extract.

---

## Data Index Files

| File | Purpose | Key Columns |
|------|---------|-------------|
| **results_web_pgs.csv** | Elite result pages (Event Radar) | Data Set, Event Category, Event Name, Page Type, Page Link URL |
| **meet_results_pgs.csv** | NCAA meet result pages | Meet page name, Page Link URL, Teams |
| **NCAA_roster_pgs.csv** | NCAA team roster pages | Team name, Page Link URL |
| **Team_pg_count+roster_url.csv** | Team → roster/meet count | Team name, Roster pages, Meet result pages |
| **Elite_GIGA_bot.csv** | Bot validation notes | Page metadata, parsing notes |

---

## Page Type → Schema Mapping

### Elite (results_web_pgs.csv)

| Page Type | Result Shape | Extractor |
|-----------|--------------|-----------|
| AA Day 1, AA Day 2 Final | 1 row/gymnast, VT/UB/BB/FX cols | parse_elite_aa |
| AA Final, All-Around | Same | parse_elite_aa |
| AA Qualifications | Same | parse_elite_aa |
| Event Finals, Event Finals Day 1/2 | Rows per apparatus | parse_elite_team_or_combined |
| Team Qualifications, Team Finals | Team + gymnast rows | parse_elite_team_or_combined |
| Bars/Beam/Floor Qualifications | 1 row/gymnast, single apparatus | parse_elite_single_apparatus |
| Vault Qualifications | 1 row/gymnast, VT1/VT2 | parse_elite_vault_quals |
| Recap | — | (skipped) |

### NCAA (meet_results_pgs.csv)

| Meet Type | Result Shape | Extractor |
|-----------|--------------|-----------|
| Dual | ~24 rows (both teams) | giga_ncaa_meet_extractor |
| Tri | ~36 rows | giga_ncaa_meet_extractor |
| Quad | ~48 rows | giga_ncaa_meet_extractor |

---

## Extraction Status

| Status | Elite | NCAA |
|--------|-------|------|
| **Indexed** | 75 pages | ~36 meets, ~86 rosters |
| **Extracted** | 56 pages (cached) | meets on demand |
| **In wide/long** | ~54 pages | ncaa_meet_results_* |
| **Errors** | 2 (Paris team) | — |

Note: NCAA roster (ncaa_roster_athletes.csv) is extracted separately and excluded from unified output.

---

## File Layout

```
giga/
├── data/
│   ├── index/               # Table of contents (inputs)
│   │   ├── results_web_pgs.csv   # Elite page index
│   │   ├── meet_results_pgs.csv  # NCAA meet index
│   │   ├── NCAA_roster_pgs.csv
│   │   ├── Team_pg_count+roster_url.csv
│   │   └── Elite_GIGA_bot.csv
│   ├── extracted/
│   │   ├── elite/           # Output from giga_elite_extractor
│   │   │   ├── elite_results_wide.csv
│   │   │   ├── elite_results_long.csv
│   │   │   └── elite_extract_errors.csv
│   │   └── ncaa/            # Output from giga_ncaa_meet_extractor
│   │       ├── ncaa_meet_results_wide.csv
│   │       ├── ncaa_meet_results_long.csv
│   │       └── ncaa_roster_*.csv  # (excluded from unified)
│   ├── unified/             # Analytics-ready (from build_dataset)
│   │   ├── elite/           # Elite-only dataset
│   │   │   ├── events.csv, athletes.csv, scores.csv, elite_unified.csv
│   │   └── ncaa/            # NCAA meet results only (no roster)
│   │       ├── events.csv, athletes.csv, scores.csv, ncaa_unified.csv
│   └── INDEX.md             # This file
├── cache_html/              # Raw HTML
├── schema.md
├── giga_elite_extractor.py  # Elite HTML → extracted
├── giga_ncaa_meet_extractor.py  # NCAA meet HTML → extracted
└── build_dataset.py         # extracted → unified (2 datasets)
```
