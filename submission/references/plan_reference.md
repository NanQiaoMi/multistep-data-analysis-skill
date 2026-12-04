# plan.json reference

`plan.json` (in the work dir) holds every decision that changes results. Edit it only via
`run_pipeline.py set key=value ...`; keys you set are listed in `_user_set` and are never
overwritten by heuristics. A copy ships in `output/code/plan.json` so `reproduce.sh` replays
exactly the same analysis.

| key | default | meaning |
|---|---|---|
| `primary_table` | largest non-DB table | table analysed. Names: file stem in snake_case (`bezdekIris.data` → `bezdekiris`); Excel sheets `file__sheet`; SQLite `db_<file>__<table>` |
| `tables.<t>.columns` | header / dictionary / `col_1..n` | column names for a header-less file, in file order. Re-run `from import` |
| `tables.<t>.sep` | sniffed | delimiter (`,` `\t` `;` `|` or `whitespace`) |
| `tables.<t>.header` | `auto` | `true` / `false` to override header detection |
| `group_col` | categorical column whose name looks like class/species/group… | grouping for comparisons |
| `target_col` | numeric column named like strength/target/outcome…, else last numeric if no group | outcome for correlation + OLS |
| `id_col` | column named id/sample/no | excluded from statistics; duplicate ids reported |
| `predictors` | all other numeric | OLS predictors |
| `analysis_cols` | all numeric | restrict group tests / correlations |
| `regression` | `true` | `false` disables OLS |
| `missing_tokens` | `"" ? NA N/A NaN NULL None - -- . #N/A missing 缺失 无` | strings treated as missing |
| `numeric_cols` | inferred (≥95% numeric) | force columns to be numeric (non-numeric → NaN, logged) |
| `ranges` | from dictionary min/max | `{"col": [lo, hi]}` plausibility limits (null = open) |
| `nonnegative_cols` | none | shortcut for `[0, null]` ranges |
| `range_action` | `flag` | `set_nan` blanks out-of-range cells |
| `dedup.mode` | `flag` | `drop_exact` removes later copies of exact duplicate rows |
| `dedup.keys` | all columns | columns defining a duplicate (e.g. sample id + time) |
| `outlier.k` | `1.5` | Tukey fence multiplier |
| `outlier.action` | `flag` | `drop` removes rows outside fences of any numeric column (rarely justified) |
| `impute.strategy` | `none` | `drop_rows` / `median` / `mean` |
| `alpha` | `0.05` | significance level |
| `sql_queries` | `[]` | `[{"name": "...", "sql": "SELECT ...", "db": "optional rel path"}]` |
| `max_panels` | `16` | max panels per figure |
