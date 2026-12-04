# Cleaning rules (ordered; implemented in scripts/s3_clean.py)

Principle: **flag, don't delete**, unless the task or a documented rule says so. Every rule
writes one ledger record (`logs/ledger.jsonl`) and one row in `tables/rules_table.csv` with
rows before/after, cells changed and affected `_row_id`s (1-based data row in the raw file).
An invariant check fails the stage if `rows_raw − Σ removed ≠ rows_clean`.

| id | rule | default | alternatives |
|---|---|---|---|
| R0 | import as raw strings; encoding/delimiter/header detected and recorded | – | `tables.<t>.sep/header/columns` |
| C1 | group labels differing only in case/whitespace are unified | on | – |
| C2 | missing tokens → NaN | list in plan_reference | `missing_tokens` |
| C3 | numeric coercion; non-numeric cells → NaN, raw values kept in `tables/coercion_failures.csv` | on | `numeric_cols` |
| C4 | range / plausibility check (dictionary min/max, `ranges`, `nonnegative_cols`) | flag | `range_action=set_nan` |
| C5 | duplicate rows (all columns or `dedup.keys`) | flag + keep | `dedup.mode=drop_exact` |
| C6 | Tukey IQR outliers (k=1.5) per numeric column; robust z (MAD) > 3.5 reported | flag + keep | `outlier.action=drop`, `outlier.k` |
| C7 | missing values | keep; each test uses available cases, n reported | `impute.strategy` |

Why these defaults: in experimental data, exact duplicate rows are often genuine
replicates (identical mix designs, repeated measurements) and outliers may be real
extremes. Removing them changes results, so the default keeps them, flags them in
`tables/row_flags.csv`, and the robustness section shows whether conclusions change
without them. A human decision is requested in `needs_human_review`.

Source variants: any other table with the same number of columns and ±5% rows (e.g. a
SQLite copy or an older version of the file) is compared cell by cell with the primary
table (`tables/variant_diff__*.csv`); differences are reported, never silently merged.
